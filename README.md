<<<<<<< HEAD
# 互动播客 MVP

上传资料 → 生成双人播客 → **实时语音、可随时打断提问**。全链路流式。

技术选型（按你的要求）：
- **LLM**：DeepSeek `deepseek-v4-flash`（OpenAI 兼容协议，默认关闭思考模式以降低延迟）
- **ASR**：阿里云百炼 `qwen3-asr-flash-realtime`（server_vad，自动检测打断）
- **TTS**：阿里云百炼 CosyVoice `cosyvoice-v3.5-flash`（**两个单人音色**分别扮演两位主持人，不用多人 TTS）

---

## 目录结构

```
interactive_podcast_mvp/
├── server.py          # ★ Web 后端：FastAPI + WebSocket（推荐入口）
├── web/index.html     # ★ Web 前端体验台（单页，麦克风采集 + 流式播放 + 打断）
├── web_session.py     # 服务端编排（含动态重规划 Phase 2）
├── main.py            # CLI 入口：摄取 → 生成脚本 → 进入交互
├── config.py          # 读取 .env，集中配置
├── prompts.py         # 脚本生成 / 实时问答 / 重规划 提示词
├── ingest.py          # 摄取：链接 / txt / md / pdf → 纯文本
├── podcast.py         # 生成双人脚本 + replan_remaining()（动态重规划）
├── llm_deepseek.py    # DeepSeek 流式封装
├── tts_cosyvoice.py   # CosyVoice 流式 TTS（speak / TtsStream）
├── asr_qwen.py        # Qwen-ASR-Realtime 流式识别（含 VAD 打断事件）
├── audio_io.py        # CLI 用：扬声器播放（可清缓冲）+ 麦克风采集
├── orchestrator.py    # CLI 状态机 + 打断 + 重规划
├── sample_source.md   # 示例资料
├── requirements.txt
├── .env.example       # 配置模板
└── .env               # 你的密钥（已被 .gitignore 忽略）
```

数据流见方案文档中的「MVP Harness 运行时结构」图。

## 🌐 Web 体验台（推荐，最直观）

浏览器里完成「填资料 → 生成播客 → 播放 → 开口打断 → 实时回答 → 动态重排后续」全流程。

```bash
# 一键：自动建 venv + 装依赖 + 起服务
bash run.sh

# 或手动（macOS 用 Homebrew Python 时必须用 venv，否则报 externally-managed）：
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python server.py            # 或 uvicorn server:app --host 127.0.0.1 --port 8000
```

> macOS 注意：系统只有 `python3` 没有 `python`（直接敲 `python` 会弹 Xcode 安装，可取消）；
> 进入 venv 后 `python` 即可用。若 `sounddevice` 安装失败（仅 CLI 语音模式需要，Web 端不需要），
> 可 `brew install portaudio` 后重装，或先从 requirements 注释掉它。

打开 **http://127.0.0.1:8000** ：

1. 左侧粘贴一段资料（或填 `https://` 链接），选时长，点 **① 生成播客**；
2. 右侧出现脚本后，点 **② 开始播放 · 进入实时**（会请求麦克风权限）；
3. 念播客时 **直接开口说话即可打断**，主持人停下→基于资料即时回答→并按你的问题
   **重写后续脚本**（右侧脚本会出现紫色「重规划」标记）。

**无麦兜底 · 文字打断**：右下角有文字输入框，不开麦也能直接打字提问（回车发送）。播放中打字会像语音一样打断并触发动态重规划；空闲时则直接发起一次问答。无音频/无麦环境也能体验完整链路。

> 🎧 **务必戴耳机**。浏览器虽开启了回声消除，但外放仍可能被麦克风拾取造成误打断。
> 浏览器建议 Chrome / Edge（需要 AudioWorklet）。前端用 `ws://`，本机访问即可；
> 若部署到远程，需置于 HTTPS 并改用 `wss://`（麦克风权限要求安全上下文）。

---

## 安装

需要 Python 3.9+。实时语音依赖系统级 PortAudio：

```bash
# macOS
brew install portaudio
# Debian/Ubuntu
sudo apt-get install -y libportaudio2

# 安装 Python 依赖
pip install -r requirements.txt
```

配置密钥：`.env` 已为你填好（DeepSeek + DashScope）。如要改音色等，编辑 `.env`。

> ⚠️ 安全：`.env` 内是明文密钥，已被 `.gitignore` 忽略，不会进版本库。由于这两个 Key 曾在对话中以明文出现，**建议到控制台轮换/重置后再长期使用**。

---

## 运行

### 1) 文本模式（推荐先跑通，不需要麦克风/扬声器）

验证「摄取 → 脚本生成 → 实时问答」链路是否打通：

```bash
python main.py --source sample_source.md --minutes 4 --text-mode
```

逐段打印脚本；在 `你（回车继续）>` 处输入问题并回车即可看到流式回答；直接回车继续；输入 `q` 退出。

### 2) 实时语音模式（完整体验，需音频设备）

```bash
python main.py --source sample_source.md --minutes 4
```

开始播报后，**直接开口说话即可打断**，主持人会停下并基于资料实时回答，然后继续。
也可以用链接作为资料：`--source https://example.com/article`。

> 🎧 **请戴耳机**。MVP 未做回声消除（AEC），外放时扬声器声音会被麦克风拾取，导致 VAD 误判打断。

---

## 打断（barge-in）是怎么实现的

1. 麦克风以 16k 单声道 PCM 持续推流给 Qwen-ASR（`append_audio`）。
2. ASR 的 server_vad 检测到你开口，下发 `input_audio_buffer.speech_started` 事件。
3. 编排器收到该事件 → 置 `interrupt` 标志 → `Player.flush()` 立即清空播放缓冲（停声）。
4. ASR 给出最终文本（`...transcription.completed`）→ 作为问题送入 DeepSeek 流式生成。
5. DeepSeek 的 token 流实时喂给 CosyVoice `streaming_call` → 音频边合成边播放。
6. 若回答途中你再次开口，重复 2–5。

VAD 灵敏度可在 `.env` 调：`VAD_THRESHOLD`（默认 0.0，越低越灵敏）、`VAD_SILENCE_MS`（默认 400ms，断句静音阈值）。

---

## MVP 范围与已知限制

- **音色名**：`.env` 中 `VOICE_A/VOICE_B` 需是 CosyVoice 官方音色列表中、且 `cosyvoice-v3.5-flash` 支持的音色；默认填了 `longxiaochun`/`longwan`，如报音色不存在请按官方列表替换。
- **动态重规划（已实现，Phase 2）**：每次打断回答后，会用 DeepSeek 依据你的提问**重写“接下来还没播的脚本”**（`podcast.replan_remaining()`），Web 端脚本会标紫「重规划」。可在 `.env` 用 `ENABLE_REPLAN=false` 关闭、`REPLAN_MINUTES` 调整重写后的目标时长。
- **回声消除**：未做 AEC，请戴耳机；后续可接 WebRTC AEC 或 RNNoise。
- **摄取**：MVP 覆盖链接/txt/md/pdf；图片 OCR/VLM、音视频 ASR 见方案文档子系统①。
- 单文件进程、本地运行；并发/服务化见方案文档 Phase 3。

---

## 排错

- `无法加载 sounddevice/PortAudio`：先装 PortAudio（见上）。先用 `--text-mode` 验证非音频链路。
- ASR 无反应：确认 `dashscope>=1.25.6`、麦克风权限、网络可达 `dashscope.aliyuncs.com`。
- 音色报错：到官方「CosyVoice 音色列表」换一个 v3.5-flash 支持的音色名。
- DeepSeek 报错：确认模型名 `deepseek-v4-flash` 与余额；低延迟已默认关闭思考模式。
=======
# interact-demo



## Getting started

To make it easy for you to get started with GitLab, here's a list of recommended next steps.

Already a pro? Just edit this README.md and make it your own. Want to make it easy? [Use the template at the bottom](#editing-this-readme)!

## Add your files

- [ ] [Create](https://docs.gitlab.com/ee/user/project/repository/web_editor.html#create-a-file) or [upload](https://docs.gitlab.com/ee/user/project/repository/web_editor.html#upload-a-file) files
- [ ] [Add files using the command line](https://docs.gitlab.com/ee/gitlab-basics/add-file.html#add-a-file-using-the-command-line) or push an existing Git repository with the following command:

```
cd existing_repo
git remote add origin https://git.bilibili.co/liangyihuang/interact-demo.git
git branch -M main
git push -uf origin main
```

## Integrate with your tools

- [ ] [Set up project integrations](https://git.bilibili.co/liangyihuang/interact-demo/-/settings/integrations)

## Collaborate with your team

- [ ] [Invite team members and collaborators](https://docs.gitlab.com/ee/user/project/members/)
- [ ] [Create a new merge request](https://docs.gitlab.com/ee/user/project/merge_requests/creating_merge_requests.html)
- [ ] [Automatically close issues from merge requests](https://docs.gitlab.com/ee/user/project/issues/managing_issues.html#closing-issues-automatically)
- [ ] [Enable merge request approvals](https://docs.gitlab.com/ee/user/project/merge_requests/approvals/)
- [ ] [Automatically merge when pipeline succeeds](https://docs.gitlab.com/ee/user/project/merge_requests/merge_when_pipeline_succeeds.html)

## Test and Deploy

Use the built-in continuous integration in GitLab.

- [ ] [Get started with GitLab CI/CD](https://docs.gitlab.com/ee/ci/quick_start/index.html)
- [ ] [Analyze your code for known vulnerabilities with Static Application Security Testing(SAST)](https://docs.gitlab.com/ee/user/application_security/sast/)
- [ ] [Deploy to Kubernetes, Amazon EC2, or Amazon ECS using Auto Deploy](https://docs.gitlab.com/ee/topics/autodevops/requirements.html)
- [ ] [Use pull-based deployments for improved Kubernetes management](https://docs.gitlab.com/ee/user/clusters/agent/)
- [ ] [Set up protected environments](https://docs.gitlab.com/ee/ci/environments/protected_environments.html)

***

# Editing this README

When you're ready to make this README your own, just edit this file and use the handy template below (or feel free to structure it however you want - this is just a starting point!).  Thank you to [makeareadme.com](https://www.makeareadme.com/) for this template.

## Suggestions for a good README
Every project is different, so consider which of these sections apply to yours. The sections used in the template are suggestions for most open source projects. Also keep in mind that while a README can be too long and detailed, too long is better than too short. If you think your README is too long, consider utilizing another form of documentation rather than cutting out information.

## Name
Choose a self-explaining name for your project.

## Description
Let people know what your project can do specifically. Provide context and add a link to any reference visitors might be unfamiliar with. A list of Features or a Background subsection can also be added here. If there are alternatives to your project, this is a good place to list differentiating factors.

## Badges
On some READMEs, you may see small images that convey metadata, such as whether or not all the tests are passing for the project. You can use Shields to add some to your README. Many services also have instructions for adding a badge.

## Visuals
Depending on what you are making, it can be a good idea to include screenshots or even a video (you'll frequently see GIFs rather than actual videos). Tools like ttygif can help, but check out Asciinema for a more sophisticated method.

## Installation
Within a particular ecosystem, there may be a common way of installing things, such as using Yarn, NuGet, or Homebrew. However, consider the possibility that whoever is reading your README is a novice and would like more guidance. Listing specific steps helps remove ambiguity and gets people to using your project as quickly as possible. If it only runs in a specific context like a particular programming language version or operating system or has dependencies that have to be installed manually, also add a Requirements subsection.

## Usage
Use examples liberally, and show the expected output if you can. It's helpful to have inline the smallest example of usage that you can demonstrate, while providing links to more sophisticated examples if they are too long to reasonably include in the README.

## Support
Tell people where they can go to for help. It can be any combination of an issue tracker, a chat room, an email address, etc.

## Roadmap
If you have ideas for releases in the future, it is a good idea to list them in the README.

## Contributing
State if you are open to contributions and what your requirements are for accepting them.

For people who want to make changes to your project, it's helpful to have some documentation on how to get started. Perhaps there is a script that they should run or some environment variables that they need to set. Make these steps explicit. These instructions could also be useful to your future self.

You can also document commands to lint the code or run tests. These steps help to ensure high code quality and reduce the likelihood that the changes inadvertently break something. Having instructions for running tests is especially helpful if it requires external setup, such as starting a Selenium server for testing in a browser.

## Authors and acknowledgment
Show your appreciation to those who have contributed to the project.

## License
For open source projects, say how it is licensed.

## Project status
If you have run out of energy or time for your project, put a note at the top of the README saying that development has slowed down or stopped completely. Someone may choose to fork your project or volunteer to step in as a maintainer or owner, allowing your project to keep going. You can also make an explicit request for maintainers.
>>>>>>> a88b46c2f92bd03b582ab6ac10adcf451668de51
