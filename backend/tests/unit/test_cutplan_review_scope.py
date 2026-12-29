"""The review changes only what its feedback mentions.

A day was redone from scratch after a review, so narration the feedback never
spoke of was silently swapped for other clips.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from cutfinder.cutplan.director import CutDirector
from cutfinder.domain.models import ClipBrief, ClipDetail, CutPlan, RoughCutRequest
from cutfinder.ports.cutplan import AgentStep, ToolCall

DAY = "2026-04-25"
ROLLS = {1: "a", 2: "a", 3: "a", 4: "a", 5: "a", 11: "b", 12: "b"}


class _Retriever:
    def search_footage(self, **_kw: Any) -> list[ClipBrief]:
        return [
            ClipBrief(clip_id=c, roll=r, has_transcript=r == "a", capture_time=f"{DAY}T09:{c:02d}:00")
            for c, r in ROLLS.items()
        ]

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        if clip_id not in ROLLS:
            return None
        return ClipDetail(
            clip_id=clip_id, roll=ROLLS[clip_id], duration_s=60.0, capture_time=f"{DAY}T09:{clip_id:02d}:00",
            library_path=f"/lib/{ROLLS[clip_id].upper()}-{clip_id:04d}.MP4",
        )


class _LLM:
    """First the day, then the review, then the day again."""

    def __init__(self, first: list[dict[str, Any]], revision: dict[str, Any], redo: list[dict[str, Any]]) -> None:
        self._replies = [
            json.dumps({"shots": first}),
            json.dumps({"revisions": [{"date": DAY, **revision}]}, ensure_ascii=False),
            json.dumps({"shots": redo, "note": "新"}),
        ]
        self.seen: list[list[dict[str, Any]]] = []

    def run(self, messages: Any, tools: Any) -> AgentStep:
        return AgentStep(content="")

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.seen.append(messages)
        return self._replies.pop(0)


def _a(cid: int, out: float = 10, start: float = 0) -> dict[str, Any]:
    return {"clip_id": cid, "roll": "a", "in_s": start, "out_s": out}


def _b(cid: int, at: float | None = None) -> dict[str, Any]:
    shot: dict[str, Any] = {"clip_id": cid, "roll": "b", "in_s": 0, "out_s": 3}
    return shot | ({"placement": "standalone"} if at is None else {"placement": "cover", "cover_at_s": at})


def _review(
    first: list[dict[str, Any]], revision: dict[str, Any], redo: list[dict[str, Any]], order: str = "strict",
) -> tuple[CutPlan, _LLM]:
    llm = _LLM(first, revision, redo)
    director = CutDirector(llm, _Retriever(), mode="staged", critic_enabled=True)
    plan = director.generate(RoughCutRequest(video_type="other", order=order), [], "剪一条").plan
    assert plan is not None
    return plan, llm


def _spans(plan: CutPlan) -> list[tuple[int, float, float]]:
    return [(s.clip_id, s.in_s, s.out_s) for s in plan.shots]


def test_narration_the_feedback_does_not_mention_stays() -> None:
    plan, _ = _review(
        [_a(1), _a(2), _a(3)],
        {"issue": "#1 没有画面", "action": "给 #1 加 cover"},
        [_a(1), _b(11, 2), _a(4)],           # lost 2 and 3, brought in 4
    )
    assert _spans(plan) == [(1, 0, 10), (11, 0, 3), (2, 0, 10), (3, 0, 10)]


def test_unmentioned_shots_keep_their_in_and_out() -> None:
    plan, _ = _review(
        [_a(1), _a(2)], {"issue": "#1 太长", "action": "剪短 #1", "change": [1]}, [_a(1, 6), _a(2, 4)],
    )
    assert _spans(plan) == [(1, 0, 6), (2, 0, 10)]


def test_only_shots_the_review_asks_to_drop_go() -> None:
    plan, _ = _review(
        [_a(1), _a(2), _a(3)],
        {"issue": "#2 重复", "action": "删掉 #2", "change": [], "drop": [2]},
        [_a(1)],
    )
    assert _spans(plan) == [(1, 0, 10), (3, 0, 10)]


def test_general_feedback_may_trim_but_not_drop_narration() -> None:
    plan, _ = _review([_a(1), _a(2)], {"issue": "节奏拖沓", "action": "剪短"}, [_a(1, 5)])
    assert _spans(plan) == [(1, 0, 5), (2, 0, 10)]


def test_a_mentioned_cover_can_be_replaced() -> None:
    plan, _ = _review(
        [_a(1), _b(11, 2), _a(2)], {"issue": "#2 画面不对", "action": "换掉 #2"}, [_a(1), _b(12, 2), _a(2)],
    )
    assert [c for c, _, _ in _spans(plan)] == [1, 12, 2]


def test_a_moved_shot_takes_its_cover_along() -> None:
    plan, _ = _review(
        [_a(1), _b(11, 2), _a(2), _a(3)],
        {"issue": "顺序", "action": "把 #1 移到 #3 之后", "change": [1]},
        [_a(2), _a(1), _a(3)],               # the model lost the cover
        order="topic",
    )
    assert [c for c, _, _ in _spans(plan)] == [2, 1, 11, 3]


def test_new_narration_only_when_the_review_asks_for_it() -> None:
    plan, _ = _review(
        [_a(1), _a(2)], {"issue": "缺开场", "action": "补一句到场", "add_speech": True}, [_a(1), _a(2), _a(5)],
    )
    assert [c for c, _, _ in _spans(plan)] == [1, 2, 5]


def test_the_redo_sees_the_cut_that_was_reviewed() -> None:
    _, llm = _review([_a(1), _a(2, 33)], {"issue": "#2 太长", "action": "剪短"}, [_a(1), _a(2, 20)])
    prompt = str(llm.seen[2][-1]["content"])
    assert '"clip_id": 2' in prompt and '"out_s": 33' in prompt


def test_remarks_on_the_same_day_are_worked_in_together() -> None:
    """Their rows all count the reviewed list, so a second redo would hit the wrong shots."""
    llm = _LLM([_a(1), _a(2), _a(3)], {}, [_a(1, 5), _a(2)])
    llm._replies[1] = json.dumps({"revisions": [
        {"date": DAY, "issue": "#1 太长", "action": "剪短"},
        {"date": DAY, "issue": "#3 重复", "action": "删掉", "drop": [3]},
    ]})
    director = CutDirector(llm, _Retriever(), mode="staged", critic_enabled=True)
    plan = director.generate(RoughCutRequest(), [], "剪一条").plan
    assert plan is not None and _spans(plan) == [(1, 0, 5), (2, 0, 10)]
    assert len(llm.seen) == 3


def test_the_review_sees_clip_names_and_times() -> None:
    _, llm = _review(
        [_b(11) | {"in_s": 0.5, "out_s": 4.5, "content": "拍手"}, _b(11) | {"in_s": 4.5, "out_s": 8}, _a(1)],
        {"issue": "#3 太长", "action": "剪短 #3"}, [_a(1, 6)],
    )
    digest = llm.seen[1][1]["content"]
    assert "#1 B-0011 0.5–4.5s b-roll 4s 拍手" in digest
    # Two halves of one take look like a repeat when only their contents are listed.
    assert "#2 B-0011 4.5–8s b-roll 4s （与 #1 是同一条素材里相连的一段）" in digest
    assert "#3 A-0001 0–10s a-roll 10s" in digest and digest.count("相连的一段）") == 1
    assert "不算重复" in digest


def test_a_dropped_shot_goes_even_when_the_redo_returns_it() -> None:
    plan, _ = _review(
        [_a(1), _a(2, 20), _a(2, 60, 30)],
        {"issue": "#3 重复", "action": "删掉 #3，剪短 #2", "change": [2], "drop": [3]},
        [_a(1), _a(2, 15), _a(2, 60, 30)],
    )
    assert _spans(plan) == [(1, 0, 10), (2, 0, 15)]


def test_a_dropped_shot_does_not_come_back_trimmed_or_inside_its_neighbour() -> None:
    first = [_a(1), _a(2, 20), _a(2, 60, 30)]
    drop = {"issue": "#3 重复", "action": "删掉 #3，把 #2 后移", "change": [2], "drop": [3]}
    trimmed, _ = _review(first, drop, [_a(1), _a(2, 20), _a(2, 40, 30)])
    joined, _ = _review(first, drop, [_a(1), _a(2, 60)])
    assert _spans(trimmed) == _spans(joined) == [(1, 0, 10), (2, 0, 20)]


def test_a_dropped_shot_can_be_replaced_from_the_same_clip() -> None:
    plan, _ = _review(
        [_a(1), _a(2, 20)], {"issue": "#2 没内容", "action": "删掉 #2，换这条里后面那句", "drop": [2]},
        [_a(1), _a(2, 50, 30)],
    )
    assert _spans(plan) == [(1, 0, 10), (2, 30, 50)]


def test_covers_go_with_the_dropped_shot_they_lie_over() -> None:
    first = [_a(1), _a(2), _b(11, 2), _a(3)]
    drop = {"issue": "#2 重复", "action": "删掉 #2", "drop": [2]}
    plan, _ = _review(first, drop, first)
    assert [c for c, _, _ in _spans(plan)] == [1, 3]
    moved, _ = _review(first, drop, [_a(1), _b(11, 2), _a(3)])
    assert [c for c, _, _ in _spans(moved)] == [1, 11, 3]


def test_of_two_equal_shots_the_one_to_keep_stays() -> None:
    plan, _ = _review(
        [_b(11), _a(1), _b(11)], {"issue": "#1 和 #3 一样", "action": "删掉 #3，#1 可调整", "change": [1], "drop": [3]},
        [_a(1), _b(11)],
    )
    assert sorted(c for c, _, _ in _spans(plan)) == [1, 11]


@pytest.mark.parametrize("action", ["删掉 #2", "整条删掉 #2，让 #1 直接接 #3", "把 #2 整条删除", "删掉 #2 和 #4", "Delete #2"])
def test_narration_the_text_says_to_delete_goes_when_the_redo_left_it_out(action: str) -> None:
    """The review does not always repeat the row in its ``drop`` field."""
    plan, _ = _review([_a(1), _a(2), _a(3)], {"issue": "重复", "action": action, "change": [2]}, [_a(1), _a(3)])
    assert _spans(plan) == [(1, 0, 10), (3, 0, 10)]


@pytest.mark.parametrize("action", ["剪短 #2", "不要删掉 #2，只剪短", "删掉 #2 的后半句", "删掉 #1 里和 #2 重复的话"])
def test_narration_the_text_does_not_say_to_delete_is_put_back(action: str) -> None:
    plan, _ = _review([_a(1), _a(2), _a(3)], {"issue": "太长", "action": action, "change": [2]}, [_a(1), _a(3)])
    assert _spans(plan) == [(1, 0, 10), (2, 0, 10), (3, 0, 10)]


def test_a_day_is_never_emptied() -> None:
    plan, _ = _review([_a(1), _a(2)], {"issue": "没内容", "action": "全删", "drop": [1, 2]}, [_a(1), _a(2)])
    assert _spans(plan) == [(1, 0, 10), (2, 0, 10)]


def test_a_redo_whose_plan_has_no_shots_is_asked_for_directly() -> None:
    """An ``emit_plan`` that arrived empty counted as the redone day, so the redo failed."""
    class _EmptyPlan(_LLM):
        def run(self, messages: Any, tools: Any) -> AgentStep:
            return AgentStep(content="", tool_calls=[ToolCall(id="1", name="emit_plan", arguments={})])

    llm = _EmptyPlan([_a(1), _a(2)], {"issue": "#2 重复", "action": "删掉 #2", "drop": [2]}, [_a(1)])
    plan = CutDirector(llm, _Retriever(), mode="agent", critic_enabled=True).generate(
        RoughCutRequest(), [], "剪一条",
    ).plan
    assert plan is not None and _spans(plan) == [(1, 0, 10)]
