"""服务端会话编排（供 Web 前端使用）。

与 CLI 版 orchestrator 等价，但音频不走本地扬声器/麦克风，而是通过回调
（emit_json / emit_audio）经 WebSocket 与浏览器交换：
  - 浏览器上行：16k 单声道 PCM（喂给 Qwen-ASR）
  - 服务端下行：24k 单声道 PCM（CosyVoice 合成的音频）+ JSON 事件

全链路流式；打断由 Qwen-ASR 的 speech_started 触发，立即通知前端 flush 播放缓冲。
回答结束后按提问做动态重规划（Phase 2）。
"""
import os
import queue
import threading
import time
from collections import deque

import config
import prompts
import ingest
import podcast
import llm_deepseek
from asr_qwen import QwenASR
from tts_cosyvoice import speak, TtsStream
from filters import is_meaningful, is_echo


class _EmitSink:
    """把 TTS 回调 PCM 发往浏览器；只转发“当前代(gen)”音频。

    打断/换段时 session._gen 会自增，旧段的 sink 因 gen 不匹配而永久丢弃残留音频，
    避免上一段被打断后又“复活”和新音频叠在一起（各说各的）。
    """

    def __init__(self, session, gen: int):
        self._s = session
        self._gen = gen

    def write(self, data: bytes):
        s = self._s
        if s._stop.is_set() or s._gen != self._gen:
            return
        s._bytes_this_seg += len(data)
        s.emit_audio(data)


class WebSession:
    def __init__(self, emit_json, emit_audio):
        # emit_json(dict) / emit_audio(bytes)：均需线程安全（由 server 提供）
        self.emit_json = emit_json
        self.emit_audio = emit_audio

        self.source = ""
        self.script = []
        self.history = []

        self.state = "IDLE"
        self.interrupt = threading.Event()
        self.q_ready = threading.Event()
        self.user_question = None
        self._bytes_this_seg = 0

        self._gen = 0                      # 音频“代号”：换段/打断/回答时自增
        self._gen_lock = threading.Lock()
        self._cur_idx = 0                  # 当前正在播报的脚本行下标
        self._recent = deque(maxlen=5)     # 最近播过的台词/回答，用于回声过滤

        self.asr = None
        self._mic_q = queue.Queue(maxsize=200)
        self._stop = threading.Event()
        self._paused = threading.Event()   # 置位=暂停（保留进度/历史）
        self._feeder = None
        self._worker = None

    # ---------- 工具 ----------
    def set_state(self, s):
        self.state = s
        self.emit_json({"type": "status", "state": s})

    def _bump_gen(self) -> int:
        with self._gen_lock:
            self._gen += 1
            return self._gen

    def _interruptible_sleep(self, secs):
        end = time.time() + secs
        while time.time() < end:
            if self.interrupt.is_set() or self._stop.is_set():
                return
            time.sleep(0.03)

    # ---------- 1) 生成播客 ----------
    def generate(self, source: str = "", files=None, minutes: int = 4):
        try:
            self.set_state("GENERATING")
            parts = []
            ws_dir = os.path.abspath(config.WORKSPACE_DIR)

            # ① 勾选的工作空间文件：逐个摄取（图片→OCR / 音视频→转写 / pdf / 文本）
            for nm in (files or []):
                base = os.path.basename(nm)
                path = os.path.join(config.WORKSPACE_DIR, base)
                if not (os.path.abspath(path).startswith(ws_dir) and os.path.isfile(path)):
                    continue
                self.emit_json({"type": "note", "text": f"📥 正在处理：{base}"})
                try:
                    content = ingest.load_source(path)
                    if content.strip():
                        parts.append(f"【文件：{base}】\n{content}")
                except Exception as e:  # noqa: BLE001
                    self.emit_json({"type": "note", "text": f"⚠️ {base} 解析失败：{e}"})

            # ② 没勾文件时，用粘贴的文字/链接
            if not parts:
                src = (source or "").strip()
                if src.startswith(("http://", "https://")):
                    parts.append(ingest.load_source(src))
                elif src:
                    parts.append(src)

            text = "\n\n".join(parts)[: config.MAX_SOURCE_CHARS]
            if not text.strip():
                raise RuntimeError("没有可用资料：请勾选文件，或粘贴文字/链接。")

            self.source = text
            self.script = podcast.generate_script(text, minutes=minutes, stream_log=False)
            self.emit_json({"type": "script", "lines": self.script})
            self.set_state("READY")
        except Exception as e:  # noqa: BLE001
            self.emit_json({"type": "error", "message": f"生成失败：{e}"})
            self.set_state("IDLE")

    # ---------- ASR / 麦克风 ----------
    def _start_asr(self):
        self.asr = QwenASR(
            on_speech_start=self._on_barge_in,
            on_final=self._on_final,
            on_partial=self._on_partial,
        )
        self.asr.start()
        self._feeder = threading.Thread(target=self._feed_loop, daemon=True)
        self._feeder.start()

    def feed_mic(self, pcm: bytes):
        try:
            self._mic_q.put_nowait(pcm)
        except queue.Full:
            pass

    def _feed_loop(self):
        while not self._stop.is_set():
            try:
                pcm = self._mic_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if self.asr:
                self.asr.feed(pcm)

    def _on_barge_in(self):
        # speech_started 只作“在听”提示，绝不打断播放——
        # 真正的打断改到“识别出有意义的问题”时（见 _on_final）。
        # 否则噪声/高灵敏 VAD 会不断让当前段音频失效，导致完全听不到声音。
        if self.state == "PLAYING":
            self.emit_json({"type": "caption", "text": "🎙️ 在听…"})

    def _on_partial(self, text):
        if text:
            self.emit_json({"type": "caption", "text": text})

    def _on_final(self, text):
        if self._paused.is_set():
            return   # 暂停期间不处理提问
        text = (text or "").strip()
        if not (text and is_meaningful(text)):
            print(f"[ASR] 忽略(噪声/语气词): {text!r}")
            self.emit_json({"type": "caption", "text": ""})
            return
        if is_echo(text, list(self._recent)):
            print(f"[ASR] 忽略(回声·与已播台词重合): {text!r}  ← 建议戴耳机")
            self.emit_json({"type": "caption", "text": ""})
            return
        # 识别到有意义的问题 —— 此时才真正打断当前播报
        print(f"[ASR] 提问: {text!r} -> 打断")
        self.user_question = text
        self.q_ready.set()
        self.emit_json({"type": "question", "text": text})
        if self.state in ("PLAYING", "ANSWERING"):
            self._bump_gen()
            self.interrupt.set()
            self.emit_json({"type": "flush"})
            self.set_state("LISTENING")

    # ---------- 文字打断（无麦兜底）----------
    def text_question(self, text):
        """打字提问：播放中等效于一次语音打断；空闲时直接起一次问答。"""
        text = (text or "").strip()
        if not text:
            return
        self.emit_json({"type": "question", "text": text})
        if self._worker and self._worker.is_alive():
            # 注入正在进行的播放循环
            self.user_question = text
            self.q_ready.set()
            if self.state in ("PLAYING", "ANSWERING"):
                self._bump_gen()
                self.interrupt.set()
                self.emit_json({"type": "flush"})
                self.set_state("LISTENING")
        else:
            # 未在播放：直接起一次性问答（不改动脚本）
            threading.Thread(target=self._answer_once, args=(text,), daemon=True).start()

    def _answer_once(self, text):
        self.interrupt.clear()
        self._answer(text)
        self.set_state("IDLE")

    # ---------- 2) 开始播放 + 进入实时 ----------
    def start(self):
        if not self.script or (self._worker and self._worker.is_alive()):
            return
        self._stop.clear()
        self._paused.clear()
        self._start_asr()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    # ---------- 暂停 / 继续（保留进度与历史）----------
    def pause(self):
        if self.state in ("IDLE",) or self._paused.is_set():
            return
        self._paused.set()
        self._bump_gen()                      # 当前段音频失效
        self.interrupt.set()                  # 让正在播报的段立即返回
        self.emit_json({"type": "flush"})     # 前端清空播放缓冲、停声
        self.set_state("PAUSED")
        print("[暂停] 保留进度，可继续")

    def resume(self):
        if not self._paused.is_set():
            return
        self.interrupt.clear()
        self._paused.clear()
        self.set_state("PLAYING")
        print(f"[继续] 从第 {self._cur_idx} 段继续")

    def _wait_if_paused(self):
        while self._paused.is_set() and not self._stop.is_set():
            time.sleep(0.05)

    def _speak_segment(self, text, voice) -> bool:
        """合成并下发一段音频；按时长节奏等待（期间可被打断）。返回 True=正常播完。"""
        gen = self._bump_gen()
        self.interrupt.clear()
        self._bytes_this_seg = 0
        sink = _EmitSink(self, gen)
        done = threading.Event()
        result = {"ok": True}

        def _worker():
            try:
                result["ok"] = speak(text, voice, sink, self.interrupt)
            except Exception as e:  # noqa: BLE001
                result["ok"] = False
                self.emit_json({"type": "error", "message": f"TTS：{e}"})
            finally:
                done.set()

        start_t = time.time()
        threading.Thread(target=_worker, daemon=True).start()
        while not done.wait(0.05):
            if self.interrupt.is_set() or self._stop.is_set():
                return False
        if not result["ok"]:
            # 该段被限流/失败：提示并跳过（已在 TTS 层退避重试过）
            self.emit_json({"type": "note",
                            "text": "⚠️ 该段语音被限流跳过；如频繁出现，把 .env 的 TTS_MIN_INTERVAL 调大"})
            return not (self.interrupt.is_set() or self._stop.is_set())
        # 浏览器在合成期间已边收边播；只需再等“剩余播放时长”≈音频时长−合成耗时
        dur = self._bytes_this_seg / (config.SPK_SAMPLE_RATE * 2)
        print(f"[TTS] #{self._cur_idx} 下发 {self._bytes_this_seg} 字节 ≈ {dur:.1f}s 音频")
        self._interruptible_sleep(max(0.0, dur - (time.time() - start_t)))
        return not (self.interrupt.is_set() or self._stop.is_set())

    def _answer(self, question: str, on_text_done=None):
        gen = self._bump_gen()
        self.set_state("ANSWERING")
        self.interrupt.clear()
        self._bytes_this_seg = 0
        messages = [{"role": "system", "content": prompts.QA_SYSTEM.format(source=self.source)}]
        messages += self.history[-6:]
        messages.append({"role": "user", "content": question})

        tts = TtsStream(config.VOICE_A, _EmitSink(self, gen), self.interrupt)
        chunks = []
        start_t = time.time()
        try:
            for delta in llm_deepseek.stream_chat(messages, thinking=False):
                if self.interrupt.is_set() or self._stop.is_set():
                    break
                chunks.append(delta)
                self.emit_json({"type": "answer_delta", "text": delta})
                tts.feed(delta)
        finally:
            tts.finish()

        answer = "".join(chunks)
        # 回答文本已生成完（音频还在播）→ 此刻带着“问题+回答”去后台重排，
        # 既保持与播放并行，又能让编剧知道哪些内容已经答过、不要复述。
        if on_text_done and answer:
            on_text_done(answer)

        dur = self._bytes_this_seg / (config.SPK_SAMPLE_RATE * 2)
        self._interruptible_sleep(max(0.0, dur - (time.time() - start_t)))
        if answer:
            self.history.append({"role": "user", "content": question})
            self.history.append({"role": "assistant", "content": answer})
            self._recent.append(answer)   # 回答也纳入回声过滤
        self.emit_json({"type": "answer_done"})
        return answer

    def _bg_replan(self, question, answer, idx, holder):
        """后台：据“提问 + 刚说完的回答”重排后续脚本；与回答音频播放并行。"""
        next_idx = idx + 1
        remaining = self.script[next_idx:]
        if not remaining:
            return
        self.emit_json({"type": "replanning",
                        "text": "正在根据你的问题重新编排后续播客…"})
        covered = "；".join(l["text"] for l in self.script[:next_idx][-6:])
        new_remaining = podcast.replan_remaining(
            self.source, covered, remaining, question,
            answer=answer, minutes=config.REPLAN_MINUTES,
        )
        holder["script"] = self.script[:next_idx] + new_remaining

    def _qna_loop(self):
        while True:
            if not self.q_ready.wait(timeout=6.0):
                break
            question = self.user_question or ""
            self.q_ready.clear()
            self.user_question = None
            if not question:
                break

            # 口头回答；回答文本一生成完就立刻起后台重排（此时音频还在播 → 仍然并行）
            holder = {}
            box = {"rp": None}
            idx_at_ask = self._cur_idx

            def _kick_replan(answer_text):
                if not config.ENABLE_REPLAN:
                    return
                t = threading.Thread(
                    target=self._bg_replan,
                    args=(question, answer_text, idx_at_ask, holder),
                    daemon=True,
                )
                t.start()
                box["rp"] = t

            self._answer(question, on_text_done=_kick_replan)

            # 回答播完，若新脚本还没生成完，显示 REPLAN 状态并等它完成，再切换播放
            rp = box["rp"]
            if rp is not None:
                if rp.is_alive():
                    self.set_state("REPLAN")
                rp.join()
                new_script = holder.get("script")
                if new_script and not self._stop.is_set():
                    self.script = new_script
                    self.emit_json({
                        "type": "replan",
                        "from_index": idx_at_ask + 1,
                        "lines": self.script,
                    })

            time.sleep(0.15)
            if not self.q_ready.is_set():
                break

    def _run(self):
        try:
            idx = 0
            while idx < len(self.script) and not self._stop.is_set():
                self._wait_if_paused()            # 暂停点：恢复后从本行继续
                if self._stop.is_set():
                    break
                self._cur_idx = idx
                line = self.script[idx]
                self._recent.append(line["text"])     # 供回声过滤匹配
                self.set_state("PLAYING")
                self.emit_json({
                    "type": "now_playing",
                    "index": idx,
                    "speaker": line["speaker"],
                    "text": line["text"],
                })
                print(f"[播报] #{idx} {line['speaker']}: {line['text'][:24]}…")
                voice = config.VOICE_A if line["speaker"] == "A" else config.VOICE_B
                finished = self._speak_segment(line["text"], voice)
                if self._paused.is_set():
                    continue                      # 被暂停：保持 idx，恢复后重播本行
                if (not finished) or self.q_ready.is_set():
                    if self._stop.is_set():
                        break
                    # 处理打断：回答 + 并行重排后续脚本（_qna_loop 内已更新 self.script）
                    self._qna_loop()
                    idx += 1
                    continue
                idx += 1
            if not self._stop.is_set():
                self.set_state("IDLE")
                self.emit_json({"type": "done"})
        except Exception as e:  # noqa: BLE001
            self.emit_json({"type": "error", "message": f"运行出错：{e}"})

    # ---------- 停止 ----------
    def stop(self):
        self._stop.set()
        self._paused.clear()
        self.interrupt.set()
        self.emit_json({"type": "flush"})
        try:
            if self.asr:
                self.asr.stop()
        except Exception:  # noqa: BLE001
            pass
        self.asr = None
