"""互动播客 MVP 入口。

用法：
  # 1) 实时语音模式（需要麦克风/扬声器，建议戴耳机）
  python main.py --source sample_source.md --minutes 4

  # 2) 文本模式（不依赖音频设备，用键盘提问，验证摄取/脚本/问答链路）
  python main.py --source sample_source.md --minutes 4 --text-mode

  --source 可为本地文件（.md/.txt/.pdf）或 http(s) 链接。
"""
import argparse
import sys

import config
import ingest
import podcast
import llm_deepseek
import prompts


def run_text_mode(source_text, script):
    """无音频依赖：打印脚本，回车继续，输入问题则流式回答。"""
    history = []
    print("\n===== 文本模式（输入问题回车=提问；直接回车=继续；q=退出）=====\n")
    for line in script:
        who = "主持人甲" if line["speaker"] == "A" else "主持人乙"
        print(f"{who}：{line['text']}")
        try:
            user = input("  你（回车继续）> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if user.lower() == "q":
            break
        if not user:
            continue
        messages = [{"role": "system", "content": prompts.QA_SYSTEM.format(source=source_text)}]
        messages += history[-6:]
        messages.append({"role": "user", "content": user})
        print("  主持人回答：", end="", flush=True)
        ans = []
        for delta in llm_deepseek.stream_chat(messages, thinking=False):
            ans.append(delta)
            print(delta, end="", flush=True)
        print("\n")
        history.append({"role": "user", "content": user})
        history.append({"role": "assistant", "content": "".join(ans)})
    print("结束。")


def main():
    ap = argparse.ArgumentParser(description="互动播客 MVP")
    ap.add_argument("--source", required=True, help="本地文件路径或 http(s) 链接")
    ap.add_argument("--minutes", type=int, default=4, help="目标播客时长（分钟）")
    ap.add_argument("--text-mode", action="store_true", help="文本模式，不使用麦克风/扬声器")
    ap.add_argument("--max-chars", type=int, default=None, help="送入 LLM 的资料最大字符数")
    args = ap.parse_args()

    print(f"[1/3] 摄取资料：{args.source}")
    source_text = ingest.load_source(args.source, max_chars=args.max_chars)
    print(f"      资料长度：{len(source_text)} 字\n")

    print(f"[2/3] 生成 {args.minutes} 分钟双人脚本（DeepSeek 流式）…")
    script = podcast.generate_script(source_text, minutes=args.minutes, stream_log=False)
    print(f"      共 {len(script)} 段。\n")

    print("[3/3] 进入交互。")
    if args.text_mode:
        run_text_mode(source_text, script)
    else:
        from orchestrator import InteractiveSession  # 延迟导入，避免文本模式加载音频库
        InteractiveSession(source_text, script).run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
