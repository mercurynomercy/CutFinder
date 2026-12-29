"""A review that said nothing usable is not a review that passed the cut."""

from __future__ import annotations

import json
from typing import Any

import pytest

from cutfinder.cutplan.director import CutDirector
from cutfinder.domain.models import ClipBrief, ClipDetail, CutEvent, RoughCutRequest
from cutfinder.ports.cutplan import AgentStep

DAY = "2026-04-25"
NONE = '{"revisions": []}'
REMARK = json.dumps({"revisions": [{"date": DAY, "issue": "#1 太长", "action": "剪短 #1"}]}, ensure_ascii=False)


class _Retriever:
    def search_footage(self, **_kw: Any) -> list[ClipBrief]:
        return [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time=f"{DAY}T09:00:00")]

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        return ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time=f"{DAY}T09:00:00") if clip_id == 1 else None


class _LLM:
    def __init__(self, reviews: list[str | Exception]) -> None:
        self.reviews = reviews
        self.out = 30

    def run(self, messages: Any, tools: Any) -> AgentStep:
        return AgentStep(content="")

    def complete(self, messages: list[dict[str, Any]]) -> str:
        if "审片" in str(messages[0]["content"]):
            reply = self.reviews.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        shots = [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": self.out}]
        self.out = 12                        # a redo is shorter
        return json.dumps({"shots": shots})


def _review(*reviews: str | Exception) -> tuple[float, list[str], _LLM]:
    llm, events = _LLM(list(reviews)), list[CutEvent]()
    director = CutDirector(llm, _Retriever(), mode="staged", critic_enabled=True)
    plan = director.generate(RoughCutRequest(), [], "剪一条", on_event=events.append).plan
    assert plan is not None
    return plan.total_s, [e.kind for e in events if e.kind.startswith(("review_", "critic_issue"))], llm


UNUSABLE = [
    "", "看完了，整体不错", '{"revisions": [{"date": "2026-04-25", "issue": "没写完', '{"notes": []}',
    '{"revisions": [{"date": "", "issue": "哪天？"}]}', '{"revisions": [{"date": "2030-01-01", "issue": "没有这天"}]}',
]


@pytest.mark.parametrize("reply", UNUSABLE)
def test_a_reply_without_a_result_is_asked_for_again(reply: str) -> None:
    assert _review(reply, REMARK)[:2] == (12, ["critic_issue"])
    assert _review(reply, NONE)[:2] == (30, ["review_ok"])


@pytest.mark.parametrize("reply", UNUSABLE)
def test_no_result_twice_is_not_a_pass(reply: str) -> None:
    assert _review(reply, reply)[:2] == (30, ["review_failed"])


def test_an_error_is_not_a_pass() -> None:
    length, kinds, llm = _review(RuntimeError("offline"), REMARK)
    assert (length, kinds) == (30, ["review_failed"])
    assert len(llm.reviews) == 1             # the client has tried several times already
