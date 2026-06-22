"""内容摄取：链接 / 文本 / PDF / 图片(OCR) / 音视频(ASR 转写) → 纯文本。

- 图片：Qwen-VL（DashScope MultiModalConversation）做 OCR + 图表简述。
- 音视频文件 / 直链：ffmpeg 抽 16k 单声道音频 → Qwen/Paraformer 文件识别转写。
- 视频平台链接（YouTube/B站/抖音…）：用 yt-dlp 下载音频后再转写（需另装 yt-dlp）。
- 微信公众号：专门取正文，抓不到则提示粘贴。
"""
import os
import re
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlparse

import config

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
}
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff"}
_AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".amr"}
_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".flv", ".m4v", ".ts"}
_PLATFORM_HOSTS = (
    "youtube.com", "youtu.be", "bilibili.com", "b23.tv",
    "douyin.com", "iesdouyin.com", "ixigua.com", "v.qq.com", "weibo.com",
)


def _clean(text: str) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def _http_get_text(url: str, timeout: int = 25, retries: int = 2) -> str:
    """稳健抓取网页 HTML：关闭 keep-alive、对连接中断/不完整读取重试，避免 IncompleteRead。"""
    import requests

    headers = dict(_HEADERS)
    headers["Connection"] = "close"            # 避免 keep-alive 复用导致的截断
    headers["Accept-Encoding"] = "identity"    # 不压缩，规避 gzip 流被截断
    last = None
    for attempt in range(retries + 1):
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            content = resp.content                       # 完整读取（失败会抛 IncompleteRead/ChunkedEncodingError）
            enc = (resp.encoding or "").lower()
            if not enc or enc == "iso-8859-1":
                enc = "utf-8"
            return content.decode(enc, errors="ignore")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(
        f"抓取链接失败（连接被中断或不稳定）：{last}。可稍后重试；"
        "若是微信公众号，建议直接在浏览器复制正文后粘贴到“资料”框。"
    )


# ---------------- 图片 OCR ----------------
def _mm_text(resp) -> str:
    """从 MultiModalConversation 响应里提取文本（兼容 dict/对象、content 为 str/list）。"""
    try:
        out = getattr(resp, "output", None) or (resp.get("output") if isinstance(resp, dict) else None)
        choices = out.get("choices") if isinstance(out, dict) else getattr(out, "choices", None)
        msg = choices[0]["message"] if isinstance(choices[0], dict) else choices[0].message
        content = msg["content"] if isinstance(msg, dict) else msg.content
        if isinstance(content, str):
            return content
        parts = []
        for c in content or []:
            if isinstance(c, dict):
                parts.append(c.get("text", ""))
            elif isinstance(c, str):
                parts.append(c)
        return "\n".join(p for p in parts if p)
    except Exception:  # noqa: BLE001
        return ""


def _ocr_images(srcs, instruction: str = None) -> str:
    """对一张或多张图片做 OCR（一次请求可含多张图，省调用）。srcs 为 file://路径 或 URL。"""
    import dashscope
    from dashscope import MultiModalConversation

    dashscope.api_key = config.DASHSCOPE_API_KEY
    content = [{"image": s} for s in srcs]
    content.append({"text": instruction or (
        "请提取图片中的所有文字，按阅读顺序输出；若包含图表或示意图，再用一两句话简要说明其内容。"
        "只输出内容本身，不要额外说明。"
    )})
    resp = MultiModalConversation.call(
        api_key=config.DASHSCOPE_API_KEY, model=config.OCR_MODEL,
        messages=[{"role": "user", "content": content}],
    )
    return _mm_text(resp).strip()


def _from_image(path: str) -> str:
    src = path if path.startswith(("http://", "https://")) else "file://" + os.path.abspath(path)
    text = _ocr_images([src])
    if not text:
        raise RuntimeError("图片没识别出文字（可能是纯图无文字，或模型/网络问题）。")
    return _clean(text)


# ---------------- 音视频 ASR ----------------
def _extract_audio_wav(src: str) -> str:
    """用 ffmpeg 把本地音视频文件或直链 URL 抽成 16k 单声道 wav。"""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("缺少 ffmpeg：请先安装（mac: brew install ffmpeg），再处理音视频。")
    out = tempfile.mktemp(suffix=".wav")
    cmd = ["ffmpeg", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", out]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) == 0:
        tail = r.stderr.decode("utf-8", "ignore")[-300:]
        raise RuntimeError(f"ffmpeg 抽取音频失败：{tail}")
    return out


def _transcribe_wav(wav: str) -> str:
    import dashscope
    from dashscope.audio.asr import Recognition, RecognitionCallback

    dashscope.api_key = config.DASHSCOPE_API_KEY
    rec = Recognition(
        model=config.ASR_FILE_MODEL, format="wav", sample_rate=16000,
        callback=RecognitionCallback(),
    )
    result = rec.call(file=wav)
    sentences = result.get_sentence() or []
    if isinstance(sentences, dict):
        sentences = [sentences]
    text = "".join(s.get("text", "") for s in sentences if isinstance(s, dict))
    return _clean(text)


def _is_platform_video(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(h in host for h in _PLATFORM_HOSTS)


def _download_with_ytdlp(url: str) -> str:
    if not shutil.which("yt-dlp"):
        raise RuntimeError(
            "视频平台链接需要 yt-dlp：pip install yt-dlp（或 brew install yt-dlp）；"
            "或先手动下载视频/音频，再用本地文件。"
        )
    out = tempfile.mktemp(suffix=".m4a")
    cmd = ["yt-dlp", "-f", "bestaudio/best", "-o", out, "--no-playlist", url]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0 or not os.path.exists(out):
        tail = r.stderr.decode("utf-8", "ignore")[-300:]
        raise RuntimeError(f"yt-dlp 下载失败：{tail}")
    return out


def _from_media(src: str) -> str:
    """音视频文件 / 直链 / 平台链接 → ASR 转写文本。"""
    cleanup = []
    try:
        if src.startswith(("http://", "https://")) and _is_platform_video(src):
            audio = _download_with_ytdlp(src)
            cleanup.append(audio)
            wav = _extract_audio_wav(audio)
        else:
            # 本地文件或直链：ffmpeg 直接读取
            wav = _extract_audio_wav(src)
        cleanup.append(wav)
        text = _transcribe_wav(wav)
        if not text.strip():
            raise RuntimeError("没转写出文字（音频可能无人声、过长或网络问题）。")
        return text
    finally:
        for f in cleanup:
            try:
                os.remove(f)
            except Exception:  # noqa: BLE001
                pass


# ---------------- 网页 / 微信 ----------------
def _from_wechat(url: str) -> str:
    from bs4 import BeautifulSoup

    html = _http_get_text(url, timeout=25)
    soup = BeautifulSoup(html, "html.parser")
    title = ""
    el = soup.select_one("#activity-name")
    if el:
        title = el.get_text(strip=True)
    if not title:
        og = soup.find("meta", attrs={"property": "og:title"})
        if og and og.get("content"):
            title = og["content"].strip()
    body_el = (soup.select_one("#js_content")
               or soup.select_one(".rich_media_content")
               or soup.select_one("#img-content"))
    body = body_el.get_text("\n") if body_el else ""
    text = _clean(f"{title}\n\n{body}")
    # 只要抽到了正文就算成功；不再用关键词扫描整页 HTML（微信 JS 模板自带这些词，会误判）
    if len(re.sub(r"\s+", "", text)) >= 60:
        return text
    raise RuntimeError(
        "这篇公众号文章服务端抓不到正文：微信对非浏览器请求会下发校验/需要登录态，"
        "所以即使你浏览器能打开，程序抓取也可能拿到空白校验页。"
        "最稳：浏览器打开文章 → 全选正文复制 → 直接粘贴到“资料”框。"
    )


def _from_url(url: str) -> str:
    if "mp.weixin.qq.com" in url:
        return _from_wechat(url)
    from bs4 import BeautifulSoup

    html = _http_get_text(url, timeout=20)
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    text = _clean(f"{title}\n\n{soup.get_text(chr(10))}")
    if len(re.sub(r"\s+", "", text)) < 30:
        raise RuntimeError(
            "该链接没抓到正文（可能需要登录、动态渲染或反爬）。"
            "可改为：浏览器打开 → 复制正文 → 粘贴到“资料”框。"
        )
    return text


def _from_pdf(path: str) -> str:
    """文本型 PDF 直接抽文字；扫描/图片型 PDF 渲染页面做 OCR。"""
    text = ""
    try:
        from pypdf import PdfReader
        reader = PdfReader(path)
        text = _clean("\n".join((page.extract_text() or "") for page in reader.pages))
    except Exception:  # noqa: BLE001
        text = ""
    if len(re.sub(r"\s+", "", text)) >= 100:
        return text   # 文本型 PDF

    # 文字很少 → 扫描/图片型 PDF，渲染页面 OCR
    try:
        import fitz  # PyMuPDF
    except ImportError:
        if text.strip():
            return text
        raise RuntimeError("这份 PDF 像是扫描件，需要 OCR：先 pip install pymupdf 再重试。")

    doc = fitz.open(path)
    pages = min(len(doc), 15)   # 限制页数，控制成本与时延
    tmpfiles, srcs = [], []
    try:
        for i in range(pages):
            pix = doc[i].get_pixmap(dpi=150)
            p = tempfile.mktemp(suffix=".png")
            pix.save(p)
            tmpfiles.append(p)
            srcs.append("file://" + p)
        parts = []
        for k in range(0, len(srcs), 8):   # 每次最多 8 页
            parts.append(_ocr_images(
                srcs[k:k + 8], "请按页面顺序提取这些 PDF 页中的所有文字，只输出文字内容。"))
        result = _clean("\n".join(p for p in parts if p))
    finally:
        doc.close()
        for p in tmpfiles:
            try:
                os.remove(p)
            except Exception:  # noqa: BLE001
                pass
    if not result.strip():
        raise RuntimeError("PDF OCR 没识别出文字。")
    return result


def _from_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return _clean(f.read())


def _media_url(low: str) -> bool:
    base = low.split("?")[0]
    return _is_platform_video(low) or any(base.endswith(e) for e in (_AUDIO_EXT | _VIDEO_EXT))


def load_source(source: str, max_chars: int = None) -> str:
    """source 可为链接（网页/媒体/平台视频）或本地文件（图片/音视频/pdf/文本）。"""
    max_chars = max_chars or config.MAX_SOURCE_CHARS
    s = source.strip()
    low = s.lower()

    if low.startswith(("http://", "https://")):
        text = _from_media(s) if _media_url(low) else _from_url(s)
    elif os.path.isfile(s):
        ext = os.path.splitext(low)[1]
        if ext in _IMAGE_EXT:
            text = _from_image(s)
        elif ext in (_AUDIO_EXT | _VIDEO_EXT):
            text = _from_media(s)
        elif ext == ".pdf":
            text = _from_pdf(s)
        else:
            text = _from_text(s)
    else:
        raise FileNotFoundError(f"找不到输入源：{source}")

    if len(text) > max_chars:
        text = text[:max_chars]
    return text
