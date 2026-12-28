"""Times and short requests read without the model."""

from __future__ import annotations

import pytest

from cutfinder.cutplan.assist_parse import clock, is_another, parse_range, wants_new_cut


@pytest.mark.parametrize(("text", "expected"), [
    ("1:30–1:46 加个特效", (90, 106)),
    ("在1：30到1：46加一个", (90, 106)),
    ("1:30-46 加个特效", (90, 106)),
    ("1分30秒到1分46秒", (90, 106)),
    ("90-106秒 加", (90, 106)),
    ("第2分钟那里", (120, 120)),
    ("1分半左右加一个", (90, 90)),
    ("去掉 0:01:30.5 的特效", (90.5, 90.5)),
    ("3:10 到 2:50", (170, 190)),
    ("1:30 加一个 3 秒的特效", (90, 90)),
    ("add an effect at 1m30s", (90, 90)),
    ("from 90 to 106 seconds", (106, 106)),        # the model fills in what this misses
    ("加三个特效", None),
    ("换一个", None),
])
def test_times(text: str, expected: tuple[float, float] | None) -> None:
    assert parse_range(text) == expected


def test_short_requests() -> None:
    for text in ("换一个", "换个别的", "再换一个吧", "换一个特效！", "换一下", "another one", "Try another"):
        assert is_another(text), text
    for text in ("1:30 换一个", "把那个大头换成冒火", "换一个项目", "加一个"):
        assert not is_another(text), text
    for text in ("生成第一版粗剪", "重新生成粗剪：短一点", "重剪一版", "make a new rough cut", "再做一版粗剪"):
        assert wants_new_cut(text), text
    for text in ("1:30 加个特效", "粗剪里 1:30 加特效", "剪短一点", "去掉特效"):
        assert not wants_new_cut(text), text


def test_clock() -> None:
    assert [clock(s) for s in (5.9, 93.4, 3725)] == ["0:05", "1:33", "1:02:05"]
