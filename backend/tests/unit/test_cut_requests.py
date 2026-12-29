"""Reading replies to a list of cuts, and placing cuts on the timeline."""

from __future__ import annotations

from fractions import Fraction

import pytest

from cutfinder.cutplan.assist_parse import fine_clock, parse_choice
from cutfinder.cutplan.cut_requests import as_model, from_model, resolve
from cutfinder.cutplan.fcp_cut import Delete, Move, Split
from cutfinder.ports.assist import CutRequest
from tests.unit.fcp_sample import F, sample


@pytest.mark.parametrize(("text", "choice"), [
    ("应用", ("apply", [0, 1, 2])), ("应用：1、3", ("apply", [0, 2])), ("好的", ("apply", [0, 1, 2])), ("OK", ("apply", [0, 1, 2])),
    ("Apply: 1, 3", ("apply", [0, 2])), ("取消", ("cancel", [])), ("不用", ("cancel", [])), ("cancel", ("cancel", [])),
    ("第 2 条不要", ("drop", [1])), ("第1条和第3条不要了", ("drop", [0, 2])), ("去掉第 2 条", ("drop", [1])), ("without 2", ("drop", [1])),
    ("应用：7", None), ("第 2 条改成到 0:09", None), ("删掉 0:05 到 0:06", None), ("去掉 2:21 的特效", None), ("去掉 2:21", None),
])
def test_replies(text: str, choice: tuple[str, list[int]] | None) -> None:
    assert parse_choice(text, 3) == choice


def test_fine_clock() -> None:
    assert [fine_clock(s) for s in (0, 59.96, 93.42, 3600.5)] == ["0:00.0", "1:00.0", "1:33.4", "1:00:00.5"]


def test_places() -> None:
    timeline = sample()
    a = 300 * F                                          # the first clip ends at 10.01 s
    assert resolve(timeline, [
        CutRequest("delete", 5, 10.2), CutRequest("delete", 9.95, 10.1), CutRequest("trim", clip=1, keep_s=float(a) - 2),
        CutRequest("split", 10), CutRequest("move", clip=1, to="before", to_clip=0), CutRequest("move", 1, 2, to="end"),
    ]) == [
        Delete(Fraction(5), a),                          # no sliver of the next clip
        Delete(Fraction(995, 100), Fraction(101, 10)),   # shorter than that: taken as said
        Delete(2 * a - 2, 2 * a), Split(Fraction(10)), Move(a, 2 * a, Fraction(0)), Move(Fraction(1), Fraction(2), timeline.end)]


def test_times_as_final_cut_shows_them() -> None:
    timeline = sample()
    timeline.sequence.set("tcStart", "3600s")
    expected = [Delete(Fraction(3), Fraction(5))]
    assert resolve(timeline, [CutRequest("delete", 3603, 3605)]) == resolve(timeline, [CutRequest("delete", 3, 5)]) == expected


def test_keeps_the_frame_through_the_store() -> None:
    for edit in (Delete(7 * F, 991 * F, True), Move(3 * F, 5 * F, 900 * F), Split(77 * F)):
        back = from_model(as_model(edit), lambda edit: pytest.fail("no card"))
        assert type(back) is type(edit) and all(
            abs(getattr(back, n) - getattr(edit, n)) < Fraction(1, 10**6) for n in edit.__dataclass_fields__)
