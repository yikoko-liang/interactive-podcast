"""ASR 结果过滤：① 去掉短语气词；② 识别出的“回声”（播客自己的声音被麦克风录回）。"""
import re
import difflib

_FILLERS = {
    "嗯", "嗯嗯", "嗯呢", "嗯啊", "嗯嗯嗯", "唔", "呣",
    "啊", "哦", "噢", "喔", "哦哦", "额", "呃", "唉", "诶", "哎",
    "对", "对对", "对啊", "好", "好的", "哈", "哈哈", "呵", "呵呵",
}


def _norm(text: str) -> str:
    return re.sub(r"[\s，。、！？,.!?…~·\"'“”‘’—\-]+", "", text or "")


def is_meaningful(text: str) -> bool:
    """长度≥2 且不是纯语气词，才认为是一句真正的提问。"""
    s = _norm(text)
    return len(s) >= 2 and s not in _FILLERS


def is_echo(recog: str, recent_texts) -> bool:
    """识别文本是否是“刚播过的台词”的回声（未戴耳机时扬声器声音被录回）。

    判据：识别文本的大部分字符能在最近播过的某句里连续匹配到，即判为回声。
    既能挡住回声，又不会误伤与台词不同的真实提问。
    """
    r = _norm(recog)
    if len(r) < 4:
        return False
    for t in recent_texts or ():
        tt = _norm(t)
        if len(tt) < 4:
            continue
        m = difflib.SequenceMatcher(None, r, tt).find_longest_match(0, len(r), 0, len(tt))
        if m.size >= max(4, int(0.6 * len(r))):
            return True
    return False
