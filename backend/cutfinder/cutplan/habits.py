"""What the user wants remembered, and what the remembered habits mean for a request."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from ..domain.models import EffectDef
from .request_parse import parse_request_fields

_START = r"(?:^|(?<=[，,。;；！!？?\n]))\s*"
_REMEMBER = re.compile(
    _START + r"(?:请|麻烦)?你?(?:帮我)?(?:要)?(?:记住|记一下|记下来)(?!了|吗|的)(?:一下)?[，,：:\s]*|"
    + _START + r"(?:please\s+)?remember\b(?:\s+that\b)?[,:\s]*", re.I)
_STANDING = re.compile(_START + r"(?=(?:以后|今后|从现在起|从今以后|from now on\b))", re.I)
_SENTENCE_END = re.compile(r"[。;；！!\n]")
_QUESTION = re.compile(r"[?？]|吗|呢\s*$")
_CLOCK = re.compile(r"(?!9[:：]16\b)(?<!\d)\d{1,3}[:：]\d\d")   # a time, not an aspect ratio
_EMPTY = re.compile(r"^(?:这个|这点|这些|这一点|刚才(?:说的|的)?|it|this|that)?$", re.I)
_EDGES = " \t\n，,。;；、：:.！!"

_ABOUT_VIDEO = re.compile(r"vlog|视频|片子|成片|粗剪|口播|video|\bcuts?\b|film", re.I)
_ABOUT_EFFECTS = re.compile(r"特效|花字|音效|effect|caption", re.I)
_DEFAULTS = ("video_type", "target_min_s", "target_max_s", "duration_unlimited", "order", "aspect_ratio", "include_broll")

_DISLIKE = re.compile(r"不喜欢|不爱|讨厌|别|不要|不用|不想|\bnever\b|\bdon'?t\b|dislike|hate|avoid|\bno\b", re.I)
_EXCEPT = re.compile(r"除了|只|except|only|but", re.I)


def to_remember(text: str) -> tuple[str | None, str]:
    """What the user asks to remember in *text*, and the rest of the message.

    ``None`` when they ask nothing of the kind; ``""`` when they do without saying what.
    """
    match = _REMEMBER.search(text) or _STANDING.search(text)
    if match is None:
        return None, text
    end = _SENTENCE_END.search(text, match.end())
    said = text[match.end():end.start() if end else len(text)]
    if _QUESTION.search(text[match.end():end.end() if end else len(text)]):
        return None, text
    # An instruction for a place in the video is not a habit.
    kept: list[str] = []
    parts = re.split(r"(?<=[，,])", said)
    while parts and not _CLOCK.search(parts[0]):
        kept.append(parts.pop(0))
    rest = "".join([text[:match.start()], *parts, text[end.start():] if end else ""]).strip(_EDGES)
    memory = "".join(kept).strip(_EDGES)
    if _EMPTY.match(memory):         # "…，记住这个": it is what was said before
        return ("", rest) if not rest or _CLOCK.search(rest) else (rest, "")
    return memory, rest


def habit_defaults(habits: Iterable[str], video_type: str | None) -> tuple[dict[str, Any], list[str]]:
    """Request fields the *habits* settle, and the habits used.

    Habits for another type than *video_type* don't count; a field two habits disagree on is left to be asked.
    """
    found: dict[str, Any] = {}
    unclear: set[str] = set()
    used = []
    for habit in habits:
        if not _ABOUT_VIDEO.search(habit) or _ABOUT_EFFECTS.search(habit) or _DISLIKE.search(habit):
            continue
        fields = {k: v for k, v in parse_request_fields(habit).items() if k in _DEFAULTS}
        if not fields or (video_type and fields.get("video_type", video_type) != video_type):
            continue
        used.append(habit)
        unclear |= {k for k, v in fields.items() if found.get(k, v) != v}
        found.update(fields)
    if unclear & {"target_min_s", "target_max_s", "duration_unlimited"}:
        unclear |= {"target_min_s", "target_max_s", "duration_unlimited"}
    if "video_type" in unclear:      # each habit is for its own type
        return {}, []
    return {k: v for k, v in found.items() if k not in unclear}, used


def disliked(habits: Iterable[str], effects: Iterable[EffectDef]) -> set[str]:
    """Ids of the *effects* the habits say not to use, by name."""
    clauses = [c.lower() for habit in habits for c in re.split(r"[，,。;；！!\n]", habit)
               if _DISLIKE.search(c) and not _EXCEPT.search(c)]
    out = set()
    for effect in effects:
        names = {re.sub(r"（.*?）", "", effect.name).lower(), effect.id.lower(), effect.id.replace("-", " ").lower()}
        if any(name and name in clause for name in names for clause in clauses):
            out.add(effect.id)
    return out


def habits_note(habits: list[str], language: str) -> str:
    """The habits as a paragraph for a prompt; ``""`` when there are none."""
    if not habits:
        return ""
    head = ("\n\nWhat the user asked to be remembered (follow it; this request wins where they differ):\n"
            if language == "en" else "\n\n用户让你记住的习惯和偏好（要遵守；和这次的要求不一致时，以这次的要求为准）：\n")
    return head + "\n".join(f"- {h}" for h in habits)
