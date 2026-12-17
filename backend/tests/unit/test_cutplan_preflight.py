"""Unit tests for the pre-flight clarification card (§3.15 B1)."""

from __future__ import annotations

import datetime as _dt
from typing import Any

import pytest

from cutfinder.cutplan.preflight import check_preflight
from cutfinder.cutplan.request_parse import parse_request_fields
from cutfinder.domain.models import ClipBrief, PendingClarification, RoughCutRequest

_TODAY = _dt.date(2026, 4, 28)


class FakeRetriever:
    def __init__(self, days: list[str]) -> None:
        self._briefs = [
            ClipBrief(clip_id=i, roll="a", capture_time=f"{day}T09:00:00")
            for i, day in enumerate(days)
        ]

    def search_footage(self, **kwargs: Any) -> list[ClipBrief]:
        return self._briefs


def _card(request: RoughCutRequest, days: list[str], lang: str = "zh") -> PendingClarification | None:
    return check_preflight(request, FakeRetriever(days), lang, today=_TODAY)


def test_asks_all_three_at_once() -> None:
    card = _card(RoughCutRequest(), ["2026-04-25", "2026-04-26"])
    assert card is not None and card.kind == "preflight"
    assert [f.key for f in card.fields] == ["date", "duration", "type", "order"]
    assert [o.value for o in card.fields[1].options] == ["3 分钟", "5 分钟", "10 分钟", "时长不限"]
    assert [o.label for o in card.fields[2].options] == ["vlog", "口播", "其他"]
    assert [o.order_default for o in card.fields[2].options] == ["", "顺序：按话题重排", "顺序：按拍摄时间"]
    assert card.fields[3].selected == ""  # follows the type picked on the card
    assert "镜头顺序" not in card.question


def test_date_options_are_newest_first_with_counts_and_not_truncated() -> None:
    days = [f"2026-03-{d:02d}" for d in range(1, 13)] + ["2026-04-25", "2026-04-25"]
    card = _card(RoughCutRequest(), days)
    assert card is not None
    latest, week, *specific = card.fields[0].options
    assert (latest.value, latest.label) == ("2026-04-25", "最近一次拍摄 2026-04-25（2 个片段）")
    assert (week.value, week.label) == ("2026-04-22 到 2026-04-28", "最近 7 天（2 个片段）")
    assert [o.value for o in specific][:2] == ["2026-04-25", "2026-03-12"]
    assert len(specific) == 13 and all(o.multi for o in specific)


def test_no_last_week_option_when_nothing_was_shot_then() -> None:
    card = _card(RoughCutRequest(), ["2026-01-01", "2026-01-02"])
    assert card is not None
    assert [o.multi for o in card.fields[0].options] == [False, True, True]


def test_only_missing_fields_are_asked() -> None:
    card = _card(RoughCutRequest(date_from="2026-04-25", video_type="vlog"), ["2026-04-25"])
    assert card is not None
    assert [f.key for f in card.fields] == ["duration"]


def test_one_shooting_day_needs_no_date_question() -> None:
    card = _card(RoughCutRequest(), ["2026-04-25"])
    assert card is not None
    assert [f.key for f in card.fields] == ["duration", "type", "order"]


def test_unlimited_duration_counts_as_answered() -> None:
    req = RoughCutRequest(
        date_from="2026-04-25", duration_unlimited=True, video_type="talking", order="topic",
    )
    assert _card(req, ["2026-04-25"]) is None


def test_english_card() -> None:
    card = _card(RoughCutRequest(), ["2026-04-25", "2026-04-26"], lang="en")
    assert card is not None
    assert card.question.startswith("Before I start")
    assert card.fields[2].options[1].value == "Talking head"


@pytest.mark.parametrize(("video_type", "default"), [
    ("talking", "顺序：按话题重排"), ("other", "顺序：按拍摄时间"),
])
def test_known_type_asks_only_its_order_preselected(video_type: str, default: str) -> None:
    req = RoughCutRequest(date_from="2026-04-25", duration_unlimited=True, video_type=video_type)
    card = _card(req, ["2026-04-25"])
    assert card is not None
    assert [(f.key, f.selected) for f in card.fields] == [("order", default)]


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_everything_the_app_sends_back_parses_to_its_field(lang: str) -> None:
    # The app sends option values and filled-in templates back as message text.
    card = _card(RoughCutRequest(), ["2026-04-25", "2026-04-26"], lang=lang)
    assert card is not None
    fields = {f.key: f for f in card.fields}
    for option in fields["date"].options:
        assert "date_from" in parse_request_fields(option.value), option.value
    for option in fields["duration"].options:
        assert "duration_unlimited" in parse_request_fields(option.value), option.value
    custom = parse_request_fields(fields["duration"].input_template.format("90 秒"))
    assert custom["target_max_s"] == 90
    for option, name in zip(fields["type"].options, ("vlog", "talking", "other"), strict=True):
        assert parse_request_fields(option.value)["video_type"] == name, option.value
    other = fields["type"].options[2].input_template.format("产品开箱 vlog，3分钟 4/5")
    assert parse_request_fields(other) == {
        "video_type": "other", "type_description": "产品开箱 vlog，3分钟 4/5",
    }
    for option, order in zip(fields["order"].options, ("strict", "topic"), strict=True):
        assert parse_request_fields(option.value) == {"order": order}, option.value
