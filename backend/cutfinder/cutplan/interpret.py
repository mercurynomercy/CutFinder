"""Ask the local model to read phrases the regex parser can't (上周末, 两三分钟).

The model only proposes; every date and number is validated here. It is
consulted only for a field the message actually talks about, so a bare
"帮我剪一条 vlog" can't come back with invented dates.
"""

from __future__ import annotations

import datetime as _dt
import logging
import math
import re
from typing import Any

from ..adapters._jsonparse import parse_json_object

logger = logging.getLogger(__name__)

_DATE_CUE = re.compile(
    r"周|星期|礼拜|天|月|号|日|年|最近|昨|前|今|上次|这次|那次|刚拍|春节|国庆|五一|元旦|圣诞|假"
    r"|week|day|month|year|yesterday|today|last|recent|latest|trip|holiday"
    r"|\b(jan|feb|mar|apr|may|june?|july?|aug|sep|oct|nov|dec)",
    re.I,
)
_DURATION_CUE = re.compile(r"分钟|分半|小时|钟头|时长|长度|多长|不限|min|hour|length|long", re.I)

_MIN_TARGET_S = 10.0
_MAX_TARGET_S = 6 * 3600.0

_SYSTEM_PROMPT = """You extract rough-cut settings from a video editor user's message (usually Chinese).
Today is {today} ({weekday}). Weeks start on Monday; 上周末 means Saturday and Sunday of last week.
Days that have footage, newest first: {days}

Return only JSON:
{{"date_from": "YYYY-MM-DD" or null, "date_to": "YYYY-MM-DD" or null,
 "min_minutes": number or null, "max_minutes": number or null, "unlimited": true or false}}

- date_from/date_to: only if the message says which footage to use, by shooting date.
- min_minutes/max_minutes: only if it says how long the whole video should be
  (两三分钟 -> 2 and 3; 一分半左右 -> 1.5 and 1.5).
- unlimited: true only if it says any length is fine.
- Never guess. Anything the message does not say is null / false.
  Words about pacing, order or a particular shot are not dates or lengths."""


def fields_mentioned(text: str, *, has_plan: bool = False) -> set[str]:
    """Which of ``"date"`` / ``"duration"`` *text* seems to talk about."""
    found = set()
    if _DATE_CUE.search(text):
        found.add("date")
    # "秒" counts only before a plan exists; later it is usually about one shot.
    if _DURATION_CUE.search(text) or (not has_plan and "秒" in text):
        found.add("duration")
    return found


def interpret_request(
    llm: Any,
    text: str,
    wanted: set[str],
    days: list[str],
    *,
    today: _dt.date | None = None,
) -> dict[str, Any]:
    """Validated params for the *wanted* fields; ``{}`` if the model can't help."""
    today = today or _dt.date.today()
    system = _SYSTEM_PROMPT.format(
        today=today.isoformat(), weekday=today.strftime("%A"), days=", ".join(days[:60]) or "none",
    )
    try:
        raw = llm.complete([
            {"role": "system", "content": system},
            {"role": "user", "content": text},
        ])
    except Exception:  # noqa: BLE001 — unreadable phrases just get asked about
        logger.warning("cutplan: request interpretation failed", exc_info=True)
        return {}
    data = parse_json_object(raw) if raw else None
    if not isinstance(data, dict):
        return {}

    out: dict[str, Any] = {}
    if "date" in wanted:
        out.update(_valid_dates(data.get("date_from"), data.get("date_to"), today))
    if "duration" in wanted:
        out.update(_valid_duration(data))
    return out


def _valid_dates(start: Any, end: Any, today: _dt.date) -> dict[str, Any]:
    days = []
    for value in (start, end):
        try:
            days.append(_dt.date.fromisoformat(value))
        except (TypeError, ValueError):
            continue
    if not days:
        return {}
    lo, hi = min(days), max(days)
    if lo > today or lo.year < 2000:
        return {}
    return {"date_from": lo.isoformat(), "date_to": min(hi, today).isoformat(), "dates": []}


def _valid_duration(data: dict[str, Any]) -> dict[str, Any]:
    seconds = [
        float(v) * 60.0
        for v in (data.get("min_minutes"), data.get("max_minutes"))
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    ]
    seconds = [s for s in seconds if _MIN_TARGET_S <= s <= _MAX_TARGET_S]
    if seconds:
        return {
            "target_min_s": min(seconds), "target_max_s": max(seconds),
            "duration_unlimited": False,
        }
    if data.get("unlimited") is True:
        return {"target_min_s": None, "target_max_s": None, "duration_unlimited": True}
    return {}
