"""CosyVoice 流式 TTS 封装（DashScope tts_v2），统一走双向流式 + 限速 + 退避重试。

要点：
- 一律用 streaming_call + streaming_complete（双向流式）。实测 call()（单向）在 v3-flash 上
  会强制 enable_ssml 并返回 0 字节，故弃用。
- 用回调实际收到的“音频字节数”判断成功；单向 call() 失败时连 on_error 都不回调，
  无法用错误对象判断，因此以字节数为准。
- 全局限速 + 退避重试，避免突发把 DashScope 限流打爆。
"""
import threading
import time

import dashscope
from dashscope.audio.tts_v2 import SpeechSynthesizer, ResultCallback, AudioFormat

import config

dashscope.api_key = config.DASHSCOPE_API_KEY

_AUDIO_FORMAT = AudioFormat.PCM_24000HZ_MONO_16BIT

_MIN_INTERVAL = float(getattr(config, "TTS_MIN_INTERVAL", 0.8))
_MAX_RETRIES = int(getattr(config, "TTS_MAX_RETRIES", 3))
_throttle_lock = threading.Lock()
_last_start = [0.0]


def _throttle():
    with _throttle_lock:
        wait = _MIN_INTERVAL - (time.time() - _last_start[0])
        if wait > 0:
            time.sleep(wait)
        _last_start[0] = time.time()


class _PlayerCallback(ResultCallback):
    """把 PCM 写入播放器（被打断则丢弃）；统计字节数与错误。"""

    def __init__(self, player, interrupt=None):
        self.player = player
        self.interrupt = interrupt
        self.error = None
        self.bytes = 0

    def on_open(self):
        pass

    def on_complete(self):
        pass

    def on_error(self, message):
        self.error = str(message)

    def on_close(self):
        pass

    def on_data(self, data: bytes) -> None:
        if self.interrupt is not None and self.interrupt.is_set():
            return
        self.bytes += len(data)
        if self.player is not None:
            self.player.write(data)


def _synth_once(text, voice, player, interrupt, model):
    """一次双向流式合成；返回回调（含 bytes / error）。"""
    cb = _PlayerCallback(player, interrupt)
    syn = SpeechSynthesizer(
        model=model or config.TTS_MODEL, voice=voice,
        format=_AUDIO_FORMAT, callback=cb,
    )
    _throttle()
    try:
        syn.streaming_call(text)
        syn.streaming_complete()
    except Exception as e:  # noqa: BLE001
        cb.error = cb.error or str(e)
    return cb


def speak(text: str, voice: str, player, interrupt=None, model=None) -> bool:
    """合成整段文本并流式播放。成功（收到音频字节）返回 True，否则退避重试，最终 False。"""
    if not text:
        return True
    for attempt in range(_MAX_RETRIES):
        if interrupt is not None and interrupt.is_set():
            return False
        cb = _synth_once(text, voice, player, interrupt, model)
        if cb.bytes > 0:
            return True
        if interrupt is not None and interrupt.is_set():
            return False
        if attempt < _MAX_RETRIES - 1:
            time.sleep(1.0 * (2 ** attempt))   # 退避重试，覆盖限流等瞬时失败
            continue
        print(f"[TTS 放弃] bytes=0 err={cb.error}")
        return False
    return False


class TtsStream:
    """双向流式会话：feed() 多次送入文本片段（如 LLM token 流），finish() 结束。"""

    def __init__(self, voice: str, player, interrupt=None, model=None):
        self.cb = _PlayerCallback(player, interrupt)
        _throttle()
        self._synth = SpeechSynthesizer(
            model=model or config.TTS_MODEL, voice=voice,
            format=_AUDIO_FORMAT, callback=self.cb,
        )
        self._finished = False
        self._started = False

    def feed(self, text: str) -> None:
        if text and not self._finished:
            try:
                self._synth.streaming_call(text)
                self._started = True
            except Exception as e:  # noqa: BLE001
                print(f"[TTS stream] {e}")

    def finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        if not self._started:
            return
        try:
            self._synth.streaming_complete()
        except Exception as e:  # noqa: BLE001
            print(f"[TTS finish] {e}")
