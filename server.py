"""FastAPI + WebSocket 后端：浏览器音频经 WS 进出，后端编排三家流式 API。

启动：
    python server.py
    # 或： uvicorn server:app --host 127.0.0.1 --port 8000
然后浏览器打开 http://127.0.0.1:8000

协议：
  上行：二进制帧 = 麦克风 16k 单声道 PCM；文本帧 = JSON 控制
        （generate/start/pause/resume/stop/text_question/mic_mode/ptt_start/ptt_stop）
  下行：二进制帧 = TTS 24k 单声道 PCM；文本帧 = JSON 事件（status/script/now_playing/
        caption/question/answer_delta/replan/flush/done/error/mic_mode/ptt_ready）

交互入口（三种）：
  ① 文本框输入 → text_question
  ② 🎙️ 单轮语音 → ptt_start + 音频 → ptt_stop（点击开始/再点停止；整段转录送 LLM）；ptt_cancel=取消
  ③ 📞 实时通话 → mic_mode=call（持续收音，VAD 判停自动打断，挂断 mic_mode=off 才停）
"""
import asyncio
import json
import os
import re
import shutil
import threading

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Response, UploadFile, File, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

import config
import ingest
from web_session import WebSession

app = FastAPI(title="互动播客 MVP")

_WEB_DIR = os.path.join(os.path.dirname(__file__), "web")

_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff"}
_AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".amr"}
_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".flv", ".m4v", ".ts"}


def _kind(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    if ext in _IMAGE_EXT:
        return "image"
    if ext in _AUDIO_EXT:
        return "audio"
    if ext in _VIDEO_EXT:
        return "video"
    if ext == ".pdf":
        return "pdf"
    return "text"


def _safe_name(name: str) -> str:
    name = os.path.basename(name or "file")
    name = re.sub(r"[^\w.\-一-鿿]+", "_", name)
    return name or "file"


def _unique_path(name: str) -> str:
    base, ext = os.path.splitext(name)
    p = os.path.join(config.WORKSPACE_DIR, name)
    i = 1
    while os.path.exists(p):
        p = os.path.join(config.WORKSPACE_DIR, f"{base}_{i}{ext}")
        i += 1
    return p


def _title_from(text: str) -> str:
    line = next((l.strip() for l in (text or "").splitlines() if l.strip()), "")
    return (line[:24] or "未命名")


def _save_text_item(display_title: str, text: str) -> str:
    name = _safe_name(display_title)[:50] + ".txt"
    path = _unique_path(name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return os.path.basename(path)


class LinkBody(BaseModel):
    url: str


class TextBody(BaseModel):
    text: str


@app.get("/")
def index():
    path = os.path.join(_WEB_DIR, "index.html")
    if os.path.exists(path):
        return FileResponse(path)
    return HTMLResponse("<h1>缺少 web/index.html</h1>", status_code=500)


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)   # 静默浏览器对 favicon 的请求


@app.post("/upload")
async def upload(file: UploadFile = File(...)):
    """接收拖拽上传的文件，存入工作空间（持久），返回文件名供勾选。"""
    dst = _unique_path(_safe_name(file.filename))
    try:
        with open(dst, "wb") as f:
            shutil.copyfileobj(file.file, f)
    finally:
        await file.close()
    name = os.path.basename(dst)
    return {"ok": True, "name": name, "size": os.path.getsize(dst), "kind": _kind(name)}


@app.get("/files")
def list_files():
    """列出工作空间里的文件。"""
    out = []
    for f in sorted(os.listdir(config.WORKSPACE_DIR)):
        p = os.path.join(config.WORKSPACE_DIR, f)
        if os.path.isfile(p):
            out.append({"name": f, "size": os.path.getsize(p), "kind": _kind(f)})
    return {"files": out}


@app.post("/delete")
async def delete_file(request: Request):
    """从工作空间删除一个文件。"""
    data = await request.json()
    name = os.path.basename(data.get("name", ""))
    p = os.path.join(config.WORKSPACE_DIR, name)
    ws = os.path.abspath(config.WORKSPACE_DIR)
    if name and os.path.abspath(p).startswith(ws) and os.path.isfile(p):
        os.remove(p)
        return {"ok": True}
    return {"ok": False}


@app.post("/add_link")
def add_link(body: LinkBody):
    """把链接抓取/转写为文本，作为一个条目存入工作空间。（sync def → 线程池，避免阻塞事件循环）"""
    url = (body.url or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "请输入有效的 http(s) 链接"}
    try:
        text = ingest.load_source(url)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    if not text.strip():
        return {"ok": False, "error": "链接没抓到内容"}
    name = _save_text_item("链接-" + _title_from(text), text)
    p = os.path.join(config.WORKSPACE_DIR, name)
    return {"ok": True, "name": name, "size": os.path.getsize(p), "kind": _kind(name)}


@app.post("/add_text")
def add_text(body: TextBody):
    """把粘贴的文本作为一个条目存入工作空间。"""
    text = (body.text or "").strip()
    if not text:
        return {"ok": False, "error": "文本为空"}
    name = _save_text_item("文本-" + _title_from(text), text)
    p = os.path.join(config.WORKSPACE_DIR, name)
    return {"ok": True, "name": name, "size": os.path.getsize(p), "kind": _kind(name)}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    loop = asyncio.get_running_loop()
    out: asyncio.Queue = asyncio.Queue()

    # 线程安全的下行入队（供后台工作线程/SDK 回调调用）
    def emit_json(d):
        loop.call_soon_threadsafe(out.put_nowait, ("json", d))

    def emit_audio(b):
        loop.call_soon_threadsafe(out.put_nowait, ("bin", b))

    session = WebSession(emit_json, emit_audio)

    async def sender():
        while True:
            kind, payload = await out.get()
            if kind == "json":
                await ws.send_json(payload)
            else:
                await ws.send_bytes(payload)

    send_task = asyncio.create_task(sender())
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            data_bytes = msg.get("bytes")
            data_text = msg.get("text")
            if data_bytes is not None:
                session.feed_mic(data_bytes)              # 麦克风 PCM
            elif data_text is not None:
                try:
                    payload = json.loads(data_text)
                except json.JSONDecodeError:
                    continue
                typ = payload.get("type")
                if typ == "generate":
                    threading.Thread(
                        target=session.generate,
                        kwargs={
                            "source": payload.get("source", ""),
                            "files": payload.get("files") or [],
                            "minutes": int(payload.get("minutes", 4)),
                        },
                        daemon=True,
                    ).start()
                elif typ == "start":
                    session.start()
                elif typ == "pause":
                    session.pause()
                elif typ == "resume":
                    session.resume()
                elif typ == "stop":
                    session.stop()
                elif typ == "text_question":
                    threading.Thread(
                        target=session.text_question,
                        args=(payload.get("text", ""),),
                        daemon=True,
                    ).start()
                elif typ == "mic_mode":
                    # 通话模式开关（call=持续开麦实时打断 / off）
                    threading.Thread(
                        target=session.set_mic_mode,
                        args=(payload.get("mode", "off"),),
                        daemon=True,
                    ).start()
                elif typ == "ptt_start":
                    threading.Thread(target=session.ptt_start, daemon=True).start()
                elif typ == "ptt_stop":
                    threading.Thread(target=session.ptt_stop, daemon=True).start()
                elif typ == "ptt_cancel":
                    threading.Thread(target=session.ptt_cancel, daemon=True).start()
    except WebSocketDisconnect:
        pass
    finally:
        session.stop()
        send_task.cancel()


if __name__ == "__main__":
    import uvicorn

    print(f"打开 http://{config.SERVER_HOST}:{config.SERVER_PORT}")
    uvicorn.run(app, host=config.SERVER_HOST, port=config.SERVER_PORT)
