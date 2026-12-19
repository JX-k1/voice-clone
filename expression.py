"""Expression presets and punctuation-aware PCM joins. No inference imports."""

import re
from array import array

EMOTIONS = {
    "natural": ("自然", "自然放松，语调有起伏"),
    "happy": ("开心", "愉快地说，带着笑意"),
    "excited": ("兴奋", "兴奋而充满活力，突出重点"),
    "gentle": ("温柔", "温柔轻声地说，语调柔和"),
    "sad": ("悲伤", "悲伤低沉，语速略慢"),
    "angry": ("生气", "带着怒气，咬字有力度"),
    "surprised": ("惊讶", "惊讶地说，语调突然上扬"),
    "serious": ("严肃", "严肃沉稳，清晰有力"),
    "calm": ("平静", "平静舒缓，气息平稳"),
    "comforting": ("安慰", "体贴而耐心地安慰对方"),
    "questioning": ("疑问", "带着疑惑，期待对方回答"),
    "custom": ("自定义", ""),
}
STYLES = {
    "chat": ("日常聊天", "像面对面聊天一样自然，不要播音腔"),
    "friend": ("朋友交流", "像在和老朋友分享近况，亲切随意"),
    "video": ("短视频解说", "用节奏明快、重点突出的短视频解说口吻"),
    "news": ("新闻播报", "像新闻主播一样客观清晰地播报"),
    "story": ("故事讲述", "娓娓道来，像在讲故事，注意轻重缓急"),
    "monologue": ("情感独白", "像在倾诉内心感受，真挚有感染力"),
    "advertising": ("广告营销", "用富有感染力的广告口吻，强调关键词"),
    "service": ("客服服务", "像专业客服一样礼貌耐心"),
    "education": ("知识讲解", "像老师讲课一样，层次分明，重点清楚"),
    "whisper": ("轻声耳语", "用轻柔的耳语，保持发音清晰"),
}
LEVELS = {
    "low": "情绪轻微而克制",
    "medium": "情绪自然适中",
    "high": "情绪强烈且富有表现力",
}


def directive(opts):
    emotion = opts.get("emotion", "original")
    style = opts.get("style", "default")
    parts = []
    if emotion != "original":
        parts += [EMOTIONS[emotion][1], LEVELS[opts["emotion_level"]]]
    if style != "default":
        parts.append(STYLES[style][1])
    if opts.get("instruction"):
        parts.append(opts["instruction"])
    if not parts:
        return ""
    return (
        "You are a helpful assistant. 请"
        + "，".join(filter(None, parts))
        + "。<|endofprompt|>"
    )


# Preserve paragraph boundaries and short clauses, avoid splitting decimal numbers.
BOUNDARY = re.compile(r'(?:[。！？!?；;…]+|(?<!\d)\.(?!\d)|\.(?=\s|$))[”’」』"）)]*')


def split_text(text):
    result = []
    for paragraph in re.split(r"\n+", text):
        rest = paragraph.strip()
        if not rest:
            continue
        while len(rest) > 75:
            ends = [m.end() for m in BOUNDARY.finditer(rest[:150]) if m.end() >= 22]
            if ends:
                n = min(ends, key=lambda x: abs(x - 78))
            elif len(rest) <= 150:
                break
            else:
                soft = list(re.finditer("[，、,:： ]", rest[:150]))
                n = soft[-1].end() if soft and soft[-1].end() > 30 else 150
            result.append(rest[:n].rstrip())
            rest = rest[n:].lstrip()
        if rest:
            result.append(rest)
        if result:
            result[-1] += "\n"
    if result:
        result[-1] = result[-1].rstrip()
    return result


def pause_ms(text):
    if text.endswith("\n"):
        return 650
    text = text.rstrip('”’」』"）) ')
    if text.endswith(("…", "...")):
        return 560
    for marks, ms in [
        ("？！!?", 400),
        ("。.", 340),
        ("；;：:", 250),
        ("，,", 180),
        ("、", 100),
    ]:
        if text and text[-1] in marks:
            return ms
    return 80


def silence(path, sr, tail=False):
    # Inspect at most 750 ms, using 10 ms windows and a low peak threshold.
    with path.open("rb") as f:
        size = sr * 3 // 4 * 2
        if tail:
            f.seek(max(0, path.stat().st_size - size))
        samples = array("h", f.read(size))
    if tail:
        samples.reverse()
    step = sr // 100
    for i in range(0, len(samples), step):
        if max(map(abs, samples[i : i + step])) > 180:
            return i
    return len(samples)


def gap(left, right, text, sr, speed):
    target = round(sr * pause_ms(text) * speed / 1000)
    return max(0, target - silence(left, sr, True) - silence(right, sr))
