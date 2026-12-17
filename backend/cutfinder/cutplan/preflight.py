"""Deterministic pre-flight clarification card (§3.15, B1).

Runs before the director's per-day generation loop starts. Three parameters
have no safe default — footage dates (no range means "search the whole
library"), target length (no target means no duration check) and video type
(vlog and 口播 are cut differently). Every missing one is asked at once.
"""

from __future__ import annotations

import datetime as _dt
from collections import Counter

from ..domain.models import (
    ClipBrief,
    PendingClarification,
    QuestionField,
    QuestionOption,
    RoughCutRequest,
)
from ..localdate import local_day
from .prompts import message

_DURATION_MINUTES = (3, 5, 10)


def check_preflight(
    request: RoughCutRequest,
    retriever: object,
    lang: str = "zh",
    *,
    today: _dt.date | None = None,
) -> PendingClarification | None:
    """Return one card covering everything *request* is missing, else None."""
    fields: list[QuestionField] = []

    if request.date_from is None and request.date_to is None:
        date_field = _date_field(retriever, lang, today or _dt.date.today())
        if date_field is not None:
            fields.append(date_field)

    if (
        request.target_min_s is None
        and request.target_max_s is None
        and not request.duration_unlimited
    ):
        options = [message("duration_opt", lang, n=n) for n in _DURATION_MINUTES]
        options.append(message("duration_opt_unlimited", lang))
        fields.append(QuestionField(
            key="duration", title=message("field_duration", lang),
            options=[QuestionOption(label=o, value=o) for o in options],
        ))

    if request.video_type is None:
        fields.append(QuestionField(
            key="type", title=message("field_type", lang),
            options=[
                QuestionOption(label=message(k, lang), value=message(k, lang))
                for k in ("type_opt_vlog", "type_opt_talking")
            ],
        ))

    if not fields:
        return None
    sep = ", " if lang == "en" else "、"
    question = message("preflight_question", lang, missing=sep.join(f.title for f in fields))
    if any(f.key == "date" for f in fields):
        question += (" " if lang == "en" else "") + message("preflight_date_hint", lang)
    return PendingClarification(kind="preflight", question=question, fields=fields)


def shooting_days(retriever: object) -> list[tuple[str, int]]:
    """``(day, clip count)`` for every shooting day, newest first."""
    briefs: list[ClipBrief] = retriever.search_footage()  # type: ignore[attr-defined]
    counts = Counter(d for d in (local_day(b.capture_time) for b in briefs) if d)
    return sorted(counts.items(), reverse=True)


def _date_field(retriever: object, lang: str, today: _dt.date) -> QuestionField | None:
    days = shooting_days(retriever)
    if len(days) <= 1:  # nothing to choose between
        return None
    latest, latest_n = days[0]
    options = [QuestionOption(
        label=message("date_opt_latest", lang, day=latest, n=latest_n), value=latest,
    )]
    since = (today - _dt.timedelta(days=6)).isoformat()
    week_n = sum(n for d, n in days if since <= d <= today.isoformat())
    if week_n:
        options.append(QuestionOption(
            label=message("date_opt_week", lang, n=week_n),
            value=message("date_range_value", lang, df=since, dt=today.isoformat()),
        ))
    options += [
        QuestionOption(label=message("date_opt_day", lang, day=d, n=n), value=d, multi=True)
        for d, n in days
    ]
    return QuestionField(key="date", title=message("field_date", lang), options=options)
