"""本地音频 IO：扬声器播放（可即时清空缓冲以支持打断）+ 麦克风采集。

依赖 sounddevice（底层 PortAudio）。回调中只做轻量内存操作，网络发送放到上层的独立线程。
"""
import threading

try:
    import sounddevice as sd
except OSError as e:  # PortAudio 未安装时给出友好提示
    raise RuntimeError(
        "无法加载 sounddevice/PortAudio。macOS: brew install portaudio; "
        "Debian/Ubuntu: sudo apt-get install libportaudio2，然后 pip install sounddevice。"
    ) from e

import config


class Player:
    """基于回调的播放器：write() 追加 PCM，flush() 立即清空（打断时停播）。"""

    def __init__(self, samplerate: int = None):
        self.sr = samplerate or config.SPK_SAMPLE_RATE
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._stream = sd.RawOutputStream(
            samplerate=self.sr,
            channels=1,
            dtype="int16",
            callback=self._cb,
        )

    def _cb(self, outdata, frames, time_info, status):  # noqa: D401
        need = frames * 2  # int16 单声道 => 2 字节/帧
        with self._lock:
            if len(self._buf) >= need:
                chunk = bytes(self._buf[:need])
                del self._buf[:need]
            else:
                chunk = bytes(self._buf) + b"\x00" * (need - len(self._buf))
                self._buf.clear()
        outdata[:] = chunk

    def start(self):
        self._stream.start()

    def write(self, pcm: bytes):
        with self._lock:
            self._buf.extend(pcm)

    def flush(self):
        """打断时调用：清空待播缓冲，几乎立即停声。"""
        with self._lock:
            self._buf.clear()

    def pending_bytes(self) -> int:
        with self._lock:
            return len(self._buf)

    def close(self):
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:  # noqa: BLE001
            pass


class MicStream:
    """麦克风采集：每 block 调一次 on_audio(pcm_bytes)。"""

    def __init__(self, on_audio, samplerate: int = None, block_ms: int = None):
        self.on_audio = on_audio
        self.sr = samplerate or config.MIC_SAMPLE_RATE
        block = int(self.sr * (block_ms or config.MIC_BLOCK_MS) / 1000)
        self._stream = sd.RawInputStream(
            samplerate=self.sr,
            channels=1,
            dtype="int16",
            blocksize=block,
            callback=self._cb,
        )

    def _cb(self, indata, frames, time_info, status):
        # indata 是只读缓冲，转 bytes 后交给上层（上层应尽快返回，勿阻塞音频线程）
        self.on_audio(bytes(indata))

    def start(self):
        self._stream.start()

    def close(self):
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:  # noqa: BLE001
            pass
