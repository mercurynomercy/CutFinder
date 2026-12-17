"""Deterministic pre-flight clarification card (§3.15, B1).

Runs before the director's per-day generation loop starts. Three parameters
have no safe default — footage dates (no range means "search the whole
library"), target length (no target means no duration check) and video type
(it picks the cutting style). Every missing one is asked at once, plus the shot
order for the types where it is a choice (口播 and 其他).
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
_ORDER_DEFAULTS = {"talking": "topic", "other": "strict"}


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
        fields.append(_duration_field(lang))

    if request.video_type is None:
        fields.append(_type_field(lang))

    # With the type still open the app shows the order only once one that has it is picked.
    if request.order is None and request.video_type != "vlog":
        fields.append(_order_field(lang, _ORDER_DEFAULTS.get(request.video_type or "", "")))

    if not fields:
        return None
    sep = ", " if lang == "en" else "、"
    hidden = {"order"} if request.video_type is None else set()
    question = message(
        "preflight_question", lang, missing=sep.join(f.title for f in fields if f.key not in hidden),
    )
    if any(f.key == "date" for f in fields):
        question += (" " if lang == "en" else "") + message("preflight_date_hint", lang)
    return PendingClarification(kind="preflight", question=question, fields=fields)


def _duration_field(lang: str) -> QuestionField:
    values = [message("duration_opt", lang, n=n) for n in _DURATION_MINUTES]
    values.append(message("duration_opt_unlimited", lang))
    return QuestionField(
        key="duration", title=message("field_duration", lang),
        options=[QuestionOption(label=v, value=v) for v in values],
        input_template=message("duration_template", lang),
        input_hint=message("duration_hint", lang),
    )


def _type_field(lang: str) -> QuestionField:
    vlog, talking = message("type_opt_vlog", lang), message("type_opt_talking", lang)
    return QuestionField(
        key="type", title=message("field_type", lang),
        options=[
            QuestionOption(label=vlog, value=vlog),
            QuestionOption(label=talking, value=talking, order_default=_order_value("talking", lang)),
            QuestionOption(
                label=message("type_opt_other", lang), value=message("type_other_value", lang),
                input_template=message("type_other_template", lang),
                order_default=_order_value("other", lang),
            ),
        ],
        input_hint=message("type_other_hint", lang),
    )


def _order_value(video_type: str, lang: str) -> str:
    return message(f"order_opt_{_ORDER_DEFAULTS[video_type]}", lang)


def _order_field(lang: str, default: str) -> QuestionField:
    return QuestionField(
        key="order", title=message("field_order", lang),
        options=[
            QuestionOption(
                label=message(f"order_label_{k}", lang), value=message(f"order_opt_{k}", lang),
            )
            for k in ("strict", "topic")
        ],
        selected=message(f"order_opt_{default}", lang) if default else "",
    )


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
