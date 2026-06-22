"""DeepSeek-v4-flash 流式封装（OpenAI 兼容协议）。

默认关闭“思考模式”以降低首字延迟（语音场景关键）。
"""
from openai import OpenAI
import config

_client = OpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL)


def stream_chat(messages, model=None, thinking=False, temperature=0.7):
    """流式对话：逐段 yield 文本增量（content delta）。"""
    model = model or config.DEEPSEEK_MODEL
    kwargs = dict(
        model=model,
        messages=messages,
        stream=True,
        extra_body={"thinking": {"type": "enabled" if thinking else "disabled"}},
    )
    # 思考模式下 temperature 不生效；非思考模式可传
    if not thinking:
        kwargs["temperature"] = temperature
    resp = _client.chat.completions.create(**kwargs)
    for chunk in resp:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta and getattr(delta, "content", None):
            yield delta.content


def chat(messages, model=None, thinking=False, temperature=0.7) -> str:
    """非流式（内部用流式拼接）。"""
    return "".join(stream_chat(messages, model=model, thinking=thinking, temperature=temperature))
