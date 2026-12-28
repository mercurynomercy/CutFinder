"""What the code can read in an instruction by itself: times, and the shortest requests."""

from __future__ import annotations

import re

_CLOCK = r"(?:(\d{1,2})[:：])?(\d{1,3})[:：](\d{2}(?:\.\d+)?)"
_WORDS = r"(?:(\d+)\s*(?:分钟|分|minutes?|mins?|m)\s*)?(\d+(?:\.\d+)?)\s*(?:秒钟?|seconds?|secs?|s\b)(?!\s*(?:的|长|long))"
_MINUTES = r"第?(\d+)\s*(?:分钟|分|minutes?|mins?)(半)?(?!\s*(?:的|长|long))"
_TIME = re.compile(f"{_CLOCK}|{_WORDS}|{_MINUTES}", re.I)
# "1:30-46", "90-106 秒": one end borrows from the other.
_SHORT_END = re.compile(r"([:：])(\d{2})\s*[-–—~～到至]\s*(\d{2})(?![\d:：分秒.])")
_SHORT_START = re.compile(r"(?<![\d:：.])(\d+)\s*[-–—~～到至]\s*(\d+)\s*(秒|s\b)", re.I)

_ANOTHER = re.compile(r"^\W*(?:再|重新)?换(?:一|1)?(?:个|下|种)?(?:别的|其他的?)?(?:特效)?(?:吧|试试|看看)?\W*$|"
                      r"^\W*(?:try |use )?another(?: one)?\W*$", re.I)
_NEW_CUT = re.compile(r"(?:重新|再|生成|做|剪).{0,8}粗剪|重新(?:生成|剪)|重剪|"
                      r"\b(?:make|create|generate|new)\b.{0,20}\brough cut\b|\bregenerate\b", re.I)


def is_another(text: str) -> bool:
    """"换一个": the last effect, but a different one."""
    return bool(_ANOTHER.match(text))


def wants_new_cut(text: str) -> bool:
    """The user asks for a rough cut, not for a change of the project."""
    return bool(_NEW_CUT.search(text))


def parse_range(text: str) -> tuple[float, float] | None:
    """The first time or range of times in *text*, in seconds; a single time is its own end."""
    text = _SHORT_END.sub(lambda m: _borrow(text, m), text)
    text = _SHORT_START.sub(r"\1\3-\2\3", text)
    times = [_seconds(m) for m in _TIME.finditer(text)]
    if not times:
        return None
    first, second = times[0], times[1] if len(times) > 1 else times[0]
    return min(first, second), max(first, second)


def _borrow(text: str, m: re.Match[str]) -> str:
    minute = re.search(r"(\d{1,3})$", text[:m.start()])
    return f"{m[1]}{m[2]}-{minute[1]}{m[1]}{m[3]}" if minute else m[0]


def _seconds(m: re.Match[str]) -> float:
    hours, minutes, secs, word_minutes, word_seconds, only_minutes, half = m.groups()
    if secs is not None:
        return int(hours or 0) * 3600 + int(minutes) * 60 + float(secs)
    if word_seconds is not None:
        return int(word_minutes or 0) * 60 + float(word_seconds)
    return int(only_minutes) * 60 + (30 if half else 0)


def clock(seconds: float) -> str:
    """``93.4`` → ``"1:33"``."""
    whole = int(seconds)
    if whole >= 3600:
        return f"{whole // 3600}:{whole // 60 % 60:02d}:{whole % 60:02d}"
    return f"{whole // 60}:{whole % 60:02d}"
