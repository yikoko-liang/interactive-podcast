"""实时交互编排器（状态机 + 打断）。

状态：PLAYING（播报初版） -> LISTENING（检测到打断/收音） -> ANSWERING（流式回答） -> 回到 PLAYING。
打断信号来自 Qwen-ASR 的 input_audio_buffer.speech_started 事件：立即清空播放缓冲并进入收音。
全链路流式：ASR 增量识别、DeepSeek token 流、CosyVoice 边收边出音频。
"""
import queue
import threading
import time
from collections import deque

import config
import prompts
import llm_deepseek
import podcast
from filters import is_meaningful, is_echo
from audio_io import Player, MicStream
from asr_qwen import QwenASR
from tts_cosyvoice import speak, TtsStream


class InteractiveSession:
    def __init__(self, source_text: str, script):
        self.source = source_text
        self.script = script
        self.history = []  # [{"role":"user"/"assistant","content":...}]

        self.state = "IDLE"
        self.interrupt = threading.Event()      # 用户打断标志
        self.q_ready = threading.Event()         # 已拿到最终问题文本
        self.user_question = None

        self.player = Player()
        self.asr = QwenASR(
            on_speech_start=self._on_barge_in,
            on_final=self._on_final,
            on_partial=self._on_partial,
        )

        self._mic_q = queue.Queue(maxsize=50)
        self._stop = threading.Event()
        self._mic = None
        self._feeder = None
        self._recent = deque(maxlen=5)   # 最近播过的台词，用于回声过滤

    # ---------- ASR 回调 ----------
    def _on_barge_in(self):
        # 不在 speech_started 打断（噪声会误触发）；改到识别出有意义问题时（见 _on_final）
        pass

    def _on_partial(self, text):
        if text:
            print(f"\r[听写] {text}", end="", flush=True)

    def _on_final(self, text):
        text = (text or "").strip()
        if not (text and is_meaningful(text)):
            return   # 噪声/语气词：忽略，不打断
        if is_echo(text, list(self._recent)):
            print(f"\n[忽略回声] {text}（建议戴耳机）")
            return
        self.user_question = text
        self.q_ready.set()
        print(f"\n[听众提问] {text}")
        if self.state in ("PLAYING", "ANSWERING"):
            self.interrupt.set()
            self.player.flush()
            self.state = "LISTENING"

    # ---------- 麦克风 ----------
    def _on_mic(self, pcm: bytes):
        try:
            self._mic_q.put_nowait(pcm)
        except queue.Full:
            pass  # 丢弃，避免积压（实时优先）

    def _mic_feeder(self):
        while not self._stop.is_set():
            try:
                pcm = self._mic_q.get(timeout=0.1)
            except queue.Empty:
                continue
            self.asr.feed(pcm)

    # ---------- 播报一行（可被打断） ----------
    def _play_line(self, line) -> bool:
        """返回 True=正常播完，False=被打断。"""
        self.interrupt.clear()
        voice = config.VOICE_A if line["speaker"] == "A" else config.VOICE_B
        done = threading.Event()

        def _worker():
            try:
                speak(line["text"], voice, self.player, self.interrupt)
            except Exception as e:  # noqa: BLE001
                print(f"[TTS speak error] {e}")
            finally:
                done.set()

        threading.Thread(target=_worker, daemon=True).start()
        # 等待播完或被打断
        while not done.wait(0.05):
            if self.interrupt.is_set():
                return False
        # 等播放缓冲基本排空，避免句子之间黏连
        while self.player.pending_bytes() > 0 and not self.interrupt.is_set():
            time.sleep(0.03)
        return not self.interrupt.is_set()

    # ---------- 实时问答 ----------
    def _answer(self, question: str):
        self.state = "ANSWERING"
        self.interrupt.clear()
        messages = [{"role": "system", "content": prompts.QA_SYSTEM.format(source=self.source)}]
        messages += self.history[-6:]
        messages.append({"role": "user", "content": question})

        tts = TtsStream(config.VOICE_A, self.player, self.interrupt)
        chunks = []
        print("[主持人回答] ", end="", flush=True)
        try:
            for delta in llm_deepseek.stream_chat(messages, thinking=False):
                if self.interrupt.is_set():
                    break  # 用户再次打断
                chunks.append(delta)
                print(delta, end="", flush=True)
                tts.feed(delta)
        finally:
            tts.finish()
            print()
        answer = "".join(chunks)
        if answer:
            self.history.append({"role": "user", "content": question})
            self.history.append({"role": "assistant", "content": answer})

    def _qna_loop(self):
        """处理一次或多次连续打断提问，直到没有新问题。"""
        while True:
            got = self.q_ready.wait(timeout=6.0)
            if not got:
                break  # 有打断但没识别出文本，放弃，回到播报
            question = self.user_question or ""
            self.q_ready.clear()
            self.user_question = None
            if not question:
                break
            self._answer(question)
            time.sleep(0.2)
            if not self.q_ready.is_set():
                break

    # ---------- 动态重规划（Phase 2）----------
    def _replan(self, idx):
        """据最近一次提问重写 idx 之后的剩余脚本；失败或关闭则只前进一行。"""
        next_idx = idx + 1
        if not config.ENABLE_REPLAN or not self.history:
            return next_idx
        remaining = self.script[next_idx:]
        if not remaining:
            return next_idx
        covered = "；".join(l["text"] for l in self.script[: next_idx][-6:])
        last_q = next((m["content"] for m in reversed(self.history) if m["role"] == "user"), "")
        last_a = next((m["content"] for m in reversed(self.history) if m["role"] == "assistant"), "")
        print("[重规划] 正在根据你的提问调整后续内容…")
        new_remaining = podcast.replan_remaining(
            self.source, covered, remaining, last_q,
            answer=last_a, minutes=config.REPLAN_MINUTES,
        )
        self.script = self.script[:next_idx] + new_remaining
        return next_idx

    # ---------- 主循环 ----------
    def run(self):
        print("启动实时会话：开始播报初版播客，随时开口即可打断提问（建议戴耳机以避免回声）。\n")
        self.asr.start()
        self._mic = MicStream(self._on_mic)
        self._feeder = threading.Thread(target=self._mic_feeder, daemon=True)
        self._feeder.start()
        self.player.start()
        self._mic.start()

        try:
            idx = 0
            while idx < len(self.script):
                line = self.script[idx]
                self._recent.append(line["text"])   # 供回声过滤
                self.state = "PLAYING"
                who = "主持人甲" if line["speaker"] == "A" else "主持人乙"
                print(f"{who}：{line['text']}")
                finished = self._play_line(line)
                if (not finished) or self.q_ready.is_set():
                    self._qna_loop()
                    idx = self._replan(idx)   # Phase 2：按提问重写后续脚本
                    continue
                idx += 1
        except KeyboardInterrupt:
            print("\n[退出] 收到中断信号。")
        finally:
            self.cleanup()

    def cleanup(self):
        self.state = "IDLE"
        self._stop.set()
        try:
            if self._mic:
                self._mic.close()
        except Exception:  # noqa: BLE001
            pass
        self.asr.stop()
        self.player.close()
        print("会话已结束。")
