"""集中配置：从 .env 读取密钥与模型/音频参数。"""
import os
import tempfile
from dotenv import load_dotenv

load_dotenv()

# 工作空间：持久存放用户上传的文件（生成时勾选其中 1 个或多个）。
# Web 端只允许读取此目录内的文件，防越权读盘。
_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_DIR = os.environ.get("WORKSPACE_DIR") or os.path.join(_PKG_DIR, "workspace")
os.makedirs(WORKSPACE_DIR, exist_ok=True)


def _get(key, default=None, required=False):
    v = os.environ.get(key, default)
    if required and not v:
        raise RuntimeError(f"缺少必要环境变量 {key}，请在 .env 中配置。")
    return v

# ---- DeepSeek (LLM) ----
DEEPSEEK_API_KEY = _get("DEEPSEEK_API_KEY", required=True)
DEEPSEEK_BASE_URL = _get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = _get("DEEPSEEK_MODEL", "deepseek-v4-flash")

# ---- DashScope (CosyVoice TTS + Qwen-ASR) ----
DASHSCOPE_API_KEY = _get("DASHSCOPE_API_KEY", required=True)

TTS_MODEL = _get("TTS_MODEL", "cosyvoice-v3-flash")
VOICE_A = _get("VOICE_A", "longxiaochun_v3")   # 主持人甲（知性女）
VOICE_B = _get("VOICE_B", "longcheng_v3")      # 主持人乙（青年男）
# TTS 限速：相邻合成发起的最小间隔（秒）。被 Throttling.RateQuota 限流时调大。
TTS_MIN_INTERVAL = float(_get("TTS_MIN_INTERVAL", "0.8"))
TTS_MAX_RETRIES = int(_get("TTS_MAX_RETRIES", "3"))

ASR_MODEL = _get("ASR_MODEL", "qwen3-asr-flash-realtime")
ASR_URL = _get("ASR_URL", "wss://dashscope.aliyuncs.com/api-ws/v1/realtime")
ASR_LANG = _get("ASR_LANG", "zh")

# ---- 多模态摄取：图片 OCR / 文件 ASR ----
OCR_MODEL = _get("OCR_MODEL", "qwen-vl-max-latest")        # 图片 OCR/理解（Qwen-VL）
ASR_FILE_MODEL = _get("ASR_FILE_MODEL", "paraformer-realtime-v2")  # 本地音视频转写

# ---- VAD / 打断 ----
VAD_THRESHOLD = float(_get("VAD_THRESHOLD", "0.7"))   # [-1,1]，越高越不灵敏；0.7 进一步降低误触发
VAD_SILENCE_MS = int(_get("VAD_SILENCE_MS", "700"))

# ---- 音频参数 ----
MIC_SAMPLE_RATE = 16000          # Qwen-ASR 要求 16k 单声道 PCM
MIC_BLOCK_MS = 200               # 每 200ms 推一次音频
SPK_SAMPLE_RATE = 24000          # 与 CosyVoice 输出 PCM_24000HZ 对齐

# ---- 动态重规划（Phase 2）----
ENABLE_REPLAN = _get("ENABLE_REPLAN", "true").lower() in ("1", "true", "yes")
REPLAN_MINUTES = float(_get("REPLAN_MINUTES", "2"))   # 重写后续脚本的目标时长

# ---- Web 服务 ----
SERVER_HOST = _get("SERVER_HOST", "127.0.0.1")
SERVER_PORT = int(_get("SERVER_PORT", "8000"))

# ---- 其它 ----
MAX_SOURCE_CHARS = int(_get("MAX_SOURCE_CHARS", "8000"))
