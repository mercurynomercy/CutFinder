"""Unit tests for model-assisted phrase reading and its validation."""

from __future__ import annotations

import datetime as _dt
from typing import Any

import pytest

from cutfinder.cutplan.interpret import fields_mentioned, interpret_request

_TODAY = _dt.date(2026, 4, 28)


class FakeLLM:
    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply

    def complete(self, messages: list[dict[str, Any]]) -> str:
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _read(reply: str | Exception, wanted: set[str] | None = None) -> dict[str, Any]:
    return interpret_request(
        FakeLLM(reply), "x", wanted or {"date", "duration"}, ["2026-04-26"], today=_TODAY,
    )


def test_cues() -> None:
    assert fields_mentioned("帮我剪一条vlog") == set()
    assert fields_mentioned("上周末的素材") == {"date"}
    assert fields_mentioned("两三分钟") == {"duration"}


def test_accepts_valid_values_and_orders_them() -> None:
    out = _read('{"date_from": "2026-04-26", "date_to": "2026-04-25", "min_minutes": 3, "max_minutes": 2}')
    assert out["date_from"] == "2026-04-25" and out["date_to"] == "2026-04-26"
    assert out["target_min_s"] == 120.0 and out["target_max_s"] == 180.0


@pytest.mark.parametrize("reply", [
    "not json",
    '{"date_from": "last weekend", "min_minutes": "two"}',
    '{"date_from": "2027-01-01", "min_minutes": -1, "max_minutes": 100000}',
    '{"date_from": null, "unlimited": "yes", "min_minutes": NaN}',
    RuntimeError("server down"),
])
def test_rejects_bad_values(reply: str | Exception) -> None:
    assert _read(reply) == {}


def test_only_returns_wanted_fields() -> None:
    assert _read('{"date_from": "2026-04-26", "unlimited": true}', {"duration"}) == {
        "target_min_s": None, "target_max_s": None, "duration_unlimited": True,
    }
