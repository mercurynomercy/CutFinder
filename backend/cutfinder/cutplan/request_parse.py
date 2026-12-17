"""Deterministic extraction of rough-cut parameters from a Chinese message.

The chat UI only sends free text (e.g. "用 2026/4/25 到 2026/5/11 的素材剪一条
15~20 分钟、16:9 的 vlog"). The director needs structured scoping — without a
date range it searches the *entire* library, overflowing the local model's
context so it returns truncated/invalid JSON. This parser pulls the fields out
in plain Python (date math must be correct), returning only the keys it found
so callers can merge it over remembered params on refine turns.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any

# Full date with a year: 2026/4/25, 2026-04-25, 2026年4月25日.
_FULL_DATE = re.compile(r"(\d{4})\s*[./年-]\s*(\d{1,2})\s*[./月-]\s*(\d{1,2})\s*日?")
# Month/day without a year: 4/25, 5-11, 4月25日. Year borrowed from context.
_MD_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*[/.\-月]\s*(\d{1,2})\s*日?(?!\d)")
# Duration range / single value, in 分钟 (minutes).
_NUM = r"(\d+(?:\.\d+)?)"
_MINUTES = r"(?:分钟|min(?:ute)?s?\b)"
_DUR_RANGE = re.compile(_NUM + r"\s*(?:[~～〜\-－—到至]|to\b)\s*" + _NUM + r"\s*(?:分钟?|min(?:ute)?s?\b)")
_DUR_SINGLE = re.compile(_NUM + r"\s*" + _MINUTES)
_UNLIMITED = re.compile(r"不限(?:时长|长度)|(?:时长|长度)不限|不限时|unlimited|no (?:length|time) limit", re.I)
# Only enumeration punctuation between two days → those days, not a range.
_DAY_LIST_SEP = re.compile(r"\s*[、，,]\s*")
# Video type. "口播部分/镜头" is about A-roll inside a vlog, not the video type.
_TALKING = re.compile(r"口播(?!部分|镜头|片段|内容|素材)|talking[ -]?head", re.I)
_VLOG = re.compile(r"vlog", re.I)
# Once a plan exists, only an explicit switch changes its type.
_SWITCH = r"(?:改成|改为|换成|做成|剪成|改剪|switch to|make it)[^，。,.]{0,6}?"
_NEGATED = re.compile(r"(?:不要|不是|别|不用|不加|无需|no|without)\s*(?:剪|做|加|任何)?\s*$", re.I)
_BROLL = re.compile(r"(?:加|插|配|穿插|带上?|include|add)[^，。,.]{0,6}?(?:b[ -]?roll|空镜)", re.I)
# Aspect ratio: 16:9, 9:16, 2.35:1 (full-width colon tolerated).
_ASPECT = re.compile(r"(?<!\d)(\d{1,2}(?:\.\d+)?)\s*[:：]\s*(\d{1,2})(?!\d)")


def parse_request_fields(text: str, *, has_plan: bool = False) -> dict[str, Any]:
    """Return rough-cut params found in *text* (only the keys present).

    With *has_plan* (a refine turn) the video type only changes on an explicit
    switch, because "口播" then usually refers to the narrated shots.
    """
    if not text:
        return {}
    out: dict[str, Any] = {}

    # Drop durations first so "3-5分钟" isn't also read as March 5th.
    date_from, date_to, dates = _parse_dates(_DUR_SINGLE.sub(" ", _DUR_RANGE.sub(" ", text)))
    if date_from is not None:
        out.update(date_from=date_from, date_to=date_to, dates=dates)

    lo, hi = _parse_duration(text)
    if lo is not None:
        out.update(target_min_s=lo, target_max_s=hi, duration_unlimited=False)
    elif _UNLIMITED.search(text):
        out.update(target_min_s=None, target_max_s=None, duration_unlimited=True)

    video_type = _parse_video_type(text, has_plan)
    if video_type is not None:
        out["video_type"] = video_type

    broll = _BROLL.search(text)
    if broll and not _NEGATED.search(text[: broll.start()]):
        out["include_broll"] = True

    aspect = _parse_aspect(text)
    if aspect is not None:
        out["aspect_ratio"] = aspect

    return out


def _parse_dates(text: str) -> tuple[str | None, str | None, list[str]]:
    """Extract ``(from, to, specific_days)``, normalised to ISO ``YYYY-MM-DD``.

    *specific_days* is filled only for an enumeration ("5/1、5/3"); otherwise
    the days are the ends of a range.
    """
    full = list(_FULL_DATE.finditer(text))
    fallback_year = int(full[0].group(1)) if full else _dt.date.today().year
    found: list[tuple[int, int, _dt.date]] = []
    for m in full:
        day = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if day is not None:
            found.append((m.start(), m.end(), day))
    # Blank out full dates (keeping offsets) so their month/day aren't re-parsed.
    remainder = _FULL_DATE.sub(lambda m: " " * len(m.group()), text)
    for m in _MD_DATE.finditer(remainder):
        day = _safe_date(fallback_year, int(m.group(1)), int(m.group(2)))
        if day is not None:
            found.append((m.start(), m.end(), day))

    if not found:
        return None, None, []
    found.sort()
    listed = len(found) > 1 and all(
        _DAY_LIST_SEP.fullmatch(text[prev[1] : nxt[0]]) for prev, nxt in zip(found, found[1:])
    )
    days = sorted(day.isoformat() for _, _, day in found)
    return days[0], days[-1], days if listed else []


def _parse_duration(text: str) -> tuple[float | None, float | None]:
    """Extract a target duration in seconds (min, max)."""
    m = _DUR_RANGE.search(text)
    if m:
        lo, hi = sorted((float(m.group(1)), float(m.group(2))))
    else:
        m = _DUR_SINGLE.search(text)
        if not m:
            return None, None
        lo = hi = float(m.group(1))
    if hi <= 0:
        return None, None
    return lo * 60.0, hi * 60.0


def _parse_video_type(text: str, has_plan: bool) -> str | None:
    for name, word in (("talking", _TALKING), ("vlog", _VLOG)):
        pattern = re.compile(_SWITCH + f"(?:{word.pattern})", re.I) if has_plan else word
        for m in pattern.finditer(text):
            if not _NEGATED.search(text[: m.start()]):
                return name
    return None


def _parse_aspect(text: str) -> str | None:
    m = _ASPECT.search(text)
    if not m:
        return None
    w, h = m.group(1), m.group(2)
    # Drop a trailing ".0" so "16.0" → "16".
    if w.endswith(".0"):
        w = w[:-2]
    return f"{w}:{h}"


def _safe_date(year: int, month: int, day: int) -> _dt.date | None:
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    try:
        return _dt.date(year, month, day)
    except ValueError:
        return None
