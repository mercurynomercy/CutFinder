"""Unit tests for deterministic rough-cut request parsing."""

from __future__ import annotations

import datetime as _dt

import pytest

from cutfinder.cutplan.request_parse import parse_request_fields


def test_full_dates_with_year() -> None:
    out = parse_request_fields(
        "我想要生成一个初剪，用2026/4/25 到 2026/5/11的素材剪成一条 vlog"
    )
    assert out["date_from"] == "2026-04-25"
    assert out["date_to"] == "2026-05-11"


def test_month_day_borrows_current_year() -> None:
    out = parse_request_fields("用 4/25-5/11 的素材剪一条 vlog")
    year = _dt.date.today().year
    assert out["date_from"] == f"{year:04d}-04-25"
    assert out["date_to"] == f"{year:04d}-05-11"


def test_duration_range_minutes() -> None:
    out = parse_request_fields("剪成一条【15~20分钟】的 vlog")
    assert out["target_min_s"] == 15 * 60
    assert out["target_max_s"] == 20 * 60


def test_duration_single_minutes() -> None:
    out = parse_request_fields("大概 10 分钟就好")
    assert out["target_min_s"] == 600
    assert out["target_max_s"] == 600


def test_aspect_ratio() -> None:
    out = parse_request_fields("视屏比例默认【16:9】")
    assert out["aspect_ratio"] == "16:9"


def test_full_message_all_fields() -> None:
    out = parse_request_fields(
        "我想要生成一个初剪，用2026/4/25 到 2026/5/11的素材剪成一条【15～20分钟】的 "
        "vlog，视屏比例默认【16:9】，整体希望风格是【叙述/轻快/有节奏】"
    )
    assert out == {
        "date_from": "2026-04-25",
        "date_to": "2026-05-11",
        "target_min_s": 900.0,
        "target_max_s": 1200.0,
        "aspect_ratio": "16:9",
        "dates": [],
        "duration_unlimited": False,
        "video_type": "vlog",
    }


def test_duration_range_does_not_match_as_date() -> None:
    # "15-20分钟" must not be misread as a month/day pair (month 15 is invalid).
    out = parse_request_fields("剪一条 15-20分钟 的片子")
    assert "date_from" not in out


def test_empty_text() -> None:
    assert parse_request_fields("") == {}
    assert parse_request_fields("随便剪一下") == {}


@pytest.mark.parametrize(("text", "expected"), [
    ("帮我剪一条vlog", "vlog"),
    ("剪一条口播", "talking"),
    ("口播vlog", "talking"),
    ("Talking head please", "talking"),
    ("不要口播，剪 vlog", "vlog"),
    ("vlog，口播部分快一点", "vlog"),
    ("随便剪一下", None),
])
def test_video_type(text: str, expected: str | None) -> None:
    assert parse_request_fields(text).get("video_type") == expected


def test_refine_changes_type_only_on_explicit_switch() -> None:
    assert "video_type" not in parse_request_fields("口播再紧凑一点", has_plan=True)
    assert parse_request_fields("改成口播", has_plan=True)["video_type"] == "talking"
    assert parse_request_fields("换成 vlog 吧", has_plan=True)["video_type"] == "vlog"


def test_enumerated_days_are_not_a_range() -> None:
    out = parse_request_fields("2026-05-02、2026-04-28")
    assert out["dates"] == ["2026-04-28", "2026-05-02"]
    assert (out["date_from"], out["date_to"]) == ("2026-04-28", "2026-05-02")
    assert parse_request_fields("2026-04-28 到 2026-05-02")["dates"] == []


def test_minute_range_is_not_read_as_a_date() -> None:
    out = parse_request_fields("剪 3-5分钟")
    assert "date_from" not in out
    assert (out["target_min_s"], out["target_max_s"]) == (180.0, 300.0)


def test_card_answers_round_trip_in_both_languages() -> None:
    assert parse_request_fields("时长不限")["duration_unlimited"] is True
    assert parse_request_fields("Unlimited length")["duration_unlimited"] is True
    assert parse_request_fields("5 minutes")["target_max_s"] == 300.0


def test_broll_only_when_asked_for() -> None:
    assert parse_request_fields("口播，加一点空镜")["include_broll"] is True
    assert "include_broll" not in parse_request_fields("口播，不要加空镜")
    assert "include_broll" not in parse_request_fields("剪口播")


@pytest.mark.parametrize(("text", "expected"), [
    ("口播，按顺序", "strict"),
    ("按拍摄时间剪", "strict"),
    ("按照时间顺序", "strict"),
    ("按话题重排", "topic"),
    ("按内容来组织", "topic"),
    ("可以打乱顺序", "topic"),
    ("不要打乱顺序", "strict"),
    ("不要按时间顺序", "topic"),
    ("帮我剪一条口播", None),
    ("按话题分章", None),
])
def test_order_stated_in_chat(text: str, expected: str | None) -> None:
    assert parse_request_fields(text).get("order") == expected


@pytest.mark.parametrize(("text", "seconds"), [
    ("时长：2 分钟", 120), ("时长：90 秒", 90), ("时长：1分30秒", 90),
    ("时长：2", 120), ("Length: 90 seconds", 90),
])
def test_length_box(text: str, seconds: int) -> None:
    out = parse_request_fields(text)
    assert (out["target_min_s"], out["target_max_s"]) == (seconds, seconds)


def test_length_box_leaves_words_to_the_model_and_seconds_in_chat_alone() -> None:
    assert "target_max_s" not in parse_request_fields("时长：两分钟")
    assert "target_max_s" not in parse_request_fields("每个空镜 3 秒")
