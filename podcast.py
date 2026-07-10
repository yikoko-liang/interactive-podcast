"""基于资料用 DeepSeek 生成双人播客脚本（流式生成，结尾解析为逐行脚本）。"""
import json
import re

import llm_deepseek
import prompts


def _extract_json(raw: str) -> dict:
    """从模型输出中稳健提取 JSON（容忍可能的代码块包裹）。"""
    raw = raw.strip()
    # 去掉 ```json ... ``` 包裹
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.S)
    if fence:
        raw = fence.group(1)
    else:
        # 取第一个 { 到最后一个 }
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end != -1:
            raw = raw[start : end + 1]
    return json.loads(raw)


def generate_script(source_text: str, minutes: int = 5, stream_log=True):
    """返回 [{"speaker": "A"/"B", "text": "..."}, ...]。"""
    messages = [
        {"role": "system", "content": prompts.SCRIPT_SYSTEM.format(minutes=minutes)},
        {"role": "user", "content": f"【资料】\n{source_text}"},
    ]
    buf = []
    for delta in llm_deepseek.stream_chat(messages, thinking=False, temperature=0.8):
        buf.append(delta)
        if stream_log:
            print(delta, end="", flush=True)
    if stream_log:
        print()
    raw = "".join(buf)

    data = _extract_json(raw)
    script = data.get("script", [])
    # 规整：speaker 只允许 A/B，text 非空
    cleaned = []
    for line in script:
        spk = str(line.get("speaker", "")).strip().upper()
        txt = str(line.get("text", "")).strip()
        if spk in ("A", "B") and txt:
            cleaned.append({"speaker": spk, "text": txt})
    if not cleaned:
        raise ValueError("脚本解析为空，请检查模型输出或重试。原始输出：\n" + raw[:500])
    return cleaned


def _normalize_lines(script):
    out = []
    for line in script or []:
        spk = str(line.get("speaker", "")).strip().upper()
        txt = str(line.get("text", "")).strip()
        if spk in ("A", "B") and txt:
            out.append({"speaker": spk, "text": txt})
    return out


def replan_remaining(source_text, covered_text, remaining, question, answer="", minutes=2):
    """根据听众的提问 + 主持人刚才的回答，重写“接下来还没播的脚本”。

    传入 answer 是关键：否则模型不知道已经答过什么，会把回答又复述一遍。
    解析失败时回退为原 remaining，保证流程不中断。
    """
    if not remaining:
        return remaining
    messages = [
        {"role": "system", "content": prompts.REPLAN_SYSTEM.format(minutes=minutes)},
        {
            "role": "user",
            "content": (
                f"【资料】\n{source_text}\n\n"
                f"【已播内容摘要】\n{covered_text}\n\n"
                f"【听众的问题】\n{question}\n\n"
                f"【主持人刚才已经说完的回答（不要重复这些内容）】\n{answer or '（无）'}\n\n"
                f"【原剩余脚本（这是既定主线：保留其核心要点与顺序，插曲后要绕回来讲完）】\n"
                f"{json.dumps(remaining, ensure_ascii=False)}"
            ),
        },
    ]
    try:
        raw = llm_deepseek.chat(messages, thinking=False, temperature=0.7)
        data = _extract_json(raw)
        new_lines = _normalize_lines(data.get("script", []))
        return new_lines or remaining
    except Exception as e:  # noqa: BLE001
        print(f"[replan 失败，沿用原脚本] {e}")
        return remaining
