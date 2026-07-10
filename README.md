# 互动播客 MVP

上传资料 → 生成双人对话播客 → 实时收听，**随时提问打断**：主持人停下、基于资料即时回答，并按你的问题**动态重排后续内容**（保持主线），然后接着播。全链路流式。

技术选型：

- **LLM**：DeepSeek `deepseek-v4-flash`（OpenAI 兼容协议，关闭思考模式以降低延迟）
- **ASR**：阿里云百炼 `qwen3-asr-flash-realtime`（server_vad 实时识别）
- **TTS**：阿里云百炼 CosyVoice `cosyvoice-v3-flash`（两个单人音色分别扮演两位主持人）

---

## 目录结构

```
interactive_podcast_mvp/
├── server.py          # ★ Web 后端：FastAPI + WebSocket（推荐入口）
├── web/index.html     # ★ Web 前端（单页：资料管理 + 播放 + 三种提问入口 + 通话条）
├── web_session.py     # 服务端编排：状态机 / 打断 / 语音暂停 / 动态重排 / ASR 自愈
├── main.py            # CLI 入口：摄取 → 生成脚本 → 进入交互
├── orchestrator.py    # CLI 状态机（常驻开麦实时模式）
├── config.py          # 读取 .env，集中配置
├── prompts.py         # 脚本生成 / 实时问答 / 重排（主线约束）提示词
├── ingest.py          # 摄取：链接/txt/md/pdf/图片 OCR/音视频转写 → 纯文本
├── podcast.py         # 生成双人脚本 + replan_remaining()（动态重排）
├── llm_deepseek.py    # DeepSeek 流式封装
├── tts_cosyvoice.py   # CosyVoice 流式 TTS（限速 + 退避重试）
├── asr_qwen.py        # Qwen-ASR-Realtime 流式识别（含存活标记）
├── filters.py         # 语气词过滤 + 回声过滤
├── audio_io.py        # CLI 用：扬声器播放 + 麦克风采集
├── push.sh            # 一键推送（密钥闸门 + 语法自检 + rebase）
├── workspace/         # 用户上传的资料（已 gitignore）
├── requirements.txt
├── .env.example       # 配置模板
└── .env               # 你的密钥（已被 .gitignore 忽略，绝不入库）
```

## 🌐 快速开始（Web）

```bash
bash run.sh                 # 自动建 venv + 装依赖 + 起服务
# 或手动：
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python server.py            # 打开 http://127.0.0.1:8000（改动后浏览器强刷）
```

1. 左侧添加资料：粘贴链接（网页/公众号/B站/YouTube）、拖拽文件（图片→OCR、音视频→转写、PDF）、或直接贴文本；可多选合并；
2. 选时长，点 **① 生成播客**；
3. 点 **② 开始播放**（默认不开麦，只出声）。

> 需要 Python 3.9+；音视频转写依赖 `ffmpeg`，平台视频链接依赖 `yt-dlp`。麦克风权限仅在 localhost / HTTPS 下可用，推荐 Chrome / Edge。

## 三种提问方式

| 入口 | 交互 | 收音方式 | 适用 |
|---|---|---|---|
| 文本框 | 打字，回车发送 | 无 | 无麦/安静环境 |
| 🎙️ 单轮语音 | 点击开始，**再点停止** | 手动开止，无 VAD 截断，停止后整段转录送 LLM | 问一句、想说完整 |
| 📞 实时通话 | 点击接通，**挂断才结束** | 持续收音，VAD 自动断句，开口即打断 | 边听边聊（务必戴耳机） |

任何入口提问后的统一链路：**打断当前播报 → 基于资料流式回答 → 后台并行重排剩余脚本 → 从重排后的内容继续播**（被打断的半行不重播；脚本区会出现紫色「重规划」标记）。

## 机制要点

- **语音输入时自动暂停播放**：🎙️ 点击开始即暂停；📞 中检测到「非回声的识别中间结果」（确认是人在说话）即暂停。识别无效（语气词/回声/空）自动恢复播放，8 秒无识别结果由看门狗兜底恢复。
- **打断判定**：VAD 的 speech_started 不打断（防噪声误触发），识别出**有意义的最终文本**才打断；语气词与回声（外放被麦克风拾取）会被过滤。
- **动态重排的主线约束**：提问只是插曲——重排会先顺着问题做简短延伸，然后**绕回既定主线**，按原顺序讲完未播要点；不复述刚说过的回答，不因一个问题改变整期方向（`prompts.REPLAN_SYSTEM`）。
- **稳定性**：`gen` 代号使被打断段的残留音频永久失效（防新旧音频叠播）；TTS 全局限速 + 指数退避；ASR 连接静默断开后自动重建（3s 节流），保证通话持续收音。

## WebSocket 协议（`/ws`）

- 上行：二进制帧 = 麦克风 16k 单声道 PCM；文本帧 = JSON 控制：
  `generate / start / pause / resume / stop / text_question / mic_mode(call|off) / ptt_start / ptt_stop / ptt_cancel`
- 下行：二进制帧 = TTS 24k 单声道 PCM；文本帧 = JSON 事件：
  `status / script / now_playing / caption / question / answer_delta / answer_done / replanning / replan / flush / note / done / error / mic_mode / ptt_ready`

## 配置（.env 常用项）

| 变量 | 默认 | 说明 |
|---|---|---|
| `VAD_THRESHOLD` | 0.7 | 越高越不灵敏（误打断多→调高） |
| `VAD_SILENCE_MS` | 700 | 断句静音阈值；🎙️ 松开出字慢→调小 |
| `TTS_MIN_INTERVAL` | 0.8 | TTS 限速间隔；被限流→调大 |
| `ENABLE_REPLAN` | true | 关闭则打断后不重排 |
| `REPLAN_MINUTES` | 2 | 重排后剩余内容目标时长 |
| `VOICE_A` / `VOICE_B` | longxiaochun_v3 / longcheng_v3 | 需为 CosyVoice 官方音色 |

> ⚠️ `.env` 为明文密钥，已被 `.gitignore` 忽略；`push.sh` 有闸门双重校验。

## CLI（可选）

```bash
python main.py --source sample_source.md --minutes 4 --text-mode   # 纯文本验证链路
python main.py --source sample_source.md --minutes 4               # 实时语音（常驻开麦，请戴耳机）
```

## 提交推送

```bash
bash push.sh "提交说明"    # 密钥闸门 → Python/JS 语法自检 → add/commit → pull --rebase → push
```

## 排错

- **点了没声音**：浏览器强刷（旧前端缓存）；看服务端终端是否有 `[TTS]` 限流日志。
- **📞 不识别**：确认已授权麦克风、网络可达 `dashscope.aliyuncs.com`；看终端 `[ASR] closed / 连接已重建` 日志。
- **误打断/一顿一顿**：戴耳机（外放回声）；调高 `VAD_THRESHOLD`。
- **音色报错**：按官方「CosyVoice 音色列表」更换 v3-flash 支持的音色名。
- **git index.lock**：确认无 git 进程后 `rm -f .git/index.lock`。
