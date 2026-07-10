"""Qwen-ASR-Realtime 流式语音识别封装（DashScope OmniRealtime，server_vad）。

关键事件：
- input_audio_buffer.speech_started   -> 用户开始说话（打断信号 / barge-in）
- conversation.item.input_audio_transcription.text       -> 中间结果（stash）
- conversation.item.input_audio_transcription.completed  -> 最终识别文本（transcript）
"""
import base64

import dashscope
from dashscope.audio.qwen_omni import (
    OmniRealtimeConversation,
    OmniRealtimeCallback,
    MultiModality,
)

# TranscriptionParams 在 dashscope 1.25.x 未从 qwen_omni 顶层导出，需从子模块导入；
# 未来版本若顶层导出则优先用顶层。
try:
    from dashscope.audio.qwen_omni import TranscriptionParams
except ImportError:
    from dashscope.audio.qwen_omni.omni_realtime import TranscriptionParams

import config

dashscope.api_key = config.DASHSCOPE_API_KEY


class QwenASR:
    """实时 ASR 会话。通过回调把事件抛给上层 orchestrator。"""

    def __init__(self, on_speech_start=None, on_final=None, on_partial=None):
        self.on_speech_start = on_speech_start
        self.on_final = on_final
        self.on_partial = on_partial
        self._conv = None
        self.alive = False          # 连接存活标记：断开后由上层决定是否重连
        outer = self

        class _CB(OmniRealtimeCallback):
            def on_open(self):
                print("[ASR] connected")

            def on_close(self, close_status_code, close_msg):
                outer.alive = False
                print(f"[ASR] closed: {close_status_code} {close_msg}")

            def on_event(self, message: dict):
                try:
                    t = message.get("type")
                    if t == "input_audio_buffer.speech_started":
                        if outer.on_speech_start:
                            outer.on_speech_start()
                    elif t == "conversation.item.input_audio_transcription.completed":
                        if outer.on_final:
                            outer.on_final(message.get("transcript", ""))
                    elif t == "conversation.item.input_audio_transcription.text":
                        if outer.on_partial:
                            outer.on_partial(message.get("stash", ""))
                except Exception as e:  # noqa: BLE001
                    print(f"[ASR event error] {e}")

        self._callback = _CB()

    def start(self):
        self._conv = OmniRealtimeConversation(
            model=config.ASR_MODEL,
            url=config.ASR_URL,
            callback=self._callback,
        )
        self._conv.connect()
        self._conv.update_session(
            output_modalities=[MultiModality.TEXT],
            enable_turn_detection=True,
            turn_detection_type="server_vad",
            turn_detection_threshold=config.VAD_THRESHOLD,
            turn_detection_silence_duration_ms=config.VAD_SILENCE_MS,
            enable_input_audio_transcription=True,
            transcription_params=TranscriptionParams(
                language=config.ASR_LANG,
                sample_rate=config.MIC_SAMPLE_RATE,
                input_audio_format="pcm",
            ),
        )
        self.alive = True

    def feed(self, pcm_bytes: bytes):
        """送入一段 16k 单声道 PCM（base64 编码后追加到云端缓冲）。"""
        if self._conv and pcm_bytes:
            try:
                self._conv.append_audio(base64.b64encode(pcm_bytes).decode("ascii"))
            except Exception:  # noqa: BLE001  连接已断：标记失活，交由上层重连
                self.alive = False

    def stop(self):
        self.alive = False
        try:
            if self._conv:
                self._conv.close()
        except Exception as e:  # noqa: BLE001
            print(f"[ASR stop] {e}")
        finally:
            self._conv = None
