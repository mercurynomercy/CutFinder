"""Per-day director notes and the persisted generation trace.

Covers two bugs in the rough-cut screen: notes from a superseded version of a
day (critic redo, refine) piling up in ``CutPlan.note``, and the generation
steps only living in an in-memory "latest progress" string.
"""

from __future__ import annotations

import json
from typing import Any

from cutfinder.cutplan.director import CutDirector
from cutfinder.cutplan.format import to_shotlist_markdown
from cutfinder.domain.models import (
    ClipBrief,
    ClipDetail,
    CutEvent,
    CutPlan,
    DayNote,
    RoughCutRequest,
    Shot,
)
from cutfinder.ports.cutplan import AgentStep, ToolCall


class _Retriever:
    def __init__(self, briefs: list[ClipBrief], details: dict[int, ClipDetail]) -> None:
        self._briefs = briefs
        self._details = details

    def search_footage(self, **_kw: Any) -> list[ClipBrief]:
        return self._briefs

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        return self._details.get(clip_id)


def _day(cid: int, day: str) -> tuple[ClipBrief, ClipDetail]:
    return (
        ClipBrief(clip_id=cid, roll="a", has_transcript=True, capture_time=f"{day}T09:00:00"),
        ClipDetail(clip_id=cid, roll="a", duration_s=60.0, capture_time=f"{day}T09:00:00"),
    )


def _retriever(*days: tuple[int, str]) -> _Retriever:
    pairs = [_day(cid, d) for cid, d in days]
    return _Retriever([b for b, _ in pairs], {d.clip_id: d for _, d in pairs})


def _raw(cid: int, out_s: float, note: str = "", todo: list[str] | None = None) -> str:
    body: dict[str, Any] = {"shots": [{"clip_id": cid, "roll": "a", "in_s": 0, "out_s": out_s}]}
    if note:
        body["note"] = note
    if todo is not None:
        body["todo"] = todo
    return json.dumps(body, ensure_ascii=False)


class _CriticLLM:
    """Per-day completions in order, the critic verdict, then redo completions."""

    def __init__(self, day_raws: list[str], critic_raw: str, redo_raws: list[str]) -> None:
        self._day_raws = list(day_raws)
        self._critic_raw = critic_raw
        self._redo_raws = list(redo_raws)
        self.critic_seen = False

    def run(self, messages: Any, tools: Any) -> AgentStep:
        return AgentStep(content="")

    def complete(self, messages: list[dict[str, Any]]) -> str:
        if messages and "审片" in str(messages[0].get("content", "")):
            self.critic_seen = True
            return self._critic_raw
        if self.critic_seen:
            return self._redo_raws.pop(0) if self._redo_raws else "{}"
        return self._day_raws.pop(0) if self._day_raws else "{}"


# ── notes: one current note per day ──────────────────────────────

def test_day_notes_are_keyed_by_date_not_joined() -> None:
    llm = _CriticLLM([_raw(1, 10, "第一天笔记"), _raw(2, 10, "第二天笔记")], "{}", [])
    director = CutDirector(llm, _retriever((1, "2026-04-25"), (2, "2026-04-26")), mode="staged")

    plan = director.generate(RoughCutRequest(), [], "剪一条").plan

    assert plan is not None
    assert [(n.date, n.text) for n in plan.day_notes] == [
        ("2026-04-25", "第一天笔记"), ("2026-04-26", "第二天笔记"),
    ]
    assert plan.note == ""  # no more one-blob note


def test_critic_redo_replaces_the_days_note_instead_of_appending() -> None:
    llm = _CriticLLM(
        [_raw(1, 30, "旧版：共 72 镜", todo=["旧的待办"])],
        '{"revisions": [{"date": "2026-04-25", "issue": "节奏拖沓", "action": "剪短"}]}',
        [_raw(1, 12, "新版：共 32 镜", todo=["补拍食物特写"])],
    )
    director = CutDirector(llm, _retriever((1, "2026-04-25")), mode="staged", critic_enabled=True)
    events: list[CutEvent] = []

    plan = director.generate(RoughCutRequest(), [], "剪一条", on_event=events.append).plan

    assert plan is not None
    assert plan.day_notes == [DayNote(
        date="2026-04-25", text="新版：共 32 镜", todo=["旧的待办", "补拍食物特写"], revised=True,
    )]
    assert "旧版" not in plan.note
    # The superseded note is kept as history in the trace, not in the plan.
    replaced = [e for e in events if e.kind == "note_replaced"]
    assert [(e.day, e.text, e.data.get("todo")) for e in replaced] == [
        ("2026-04-25", "旧版：共 72 镜", ["旧的待办"]),
    ]
    issue = next(e for e in events if e.kind == "critic_issue")
    assert issue.day == "2026-04-25"
    assert issue.data == {"issue": "节奏拖沓", "action": "剪短", "rows": [1], "spans": [[0.0, 30.0]]}


def _redone_todo(redo_todo: list[str], resolved: Any = None) -> tuple[list[str], str]:
    """The reminders left after a redo of a day that had two, and what the redo was asked."""
    redo = json.loads(_raw(1, 12, "新版", todo=redo_todo))
    if resolved is not None:
        redo["resolved"] = resolved
    llm = _CriticLLM(
        [_raw(1, 30, "旧版", todo=["#1 的许愿画面没用上", "缺海边空镜"])],
        '{"revisions": [{"date": "2026-04-25", "issue": "x", "action": "y"}]}',
        [json.dumps(redo, ensure_ascii=False)],
    )
    asked: list[str] = []
    complete = llm.complete

    def spy(messages: Any) -> str:
        asked.append(str(messages[-1]["content"]))
        return complete(messages)

    llm.complete = spy  # type: ignore[method-assign]
    director = CutDirector(llm, _retriever((1, "2026-04-25")), mode="staged", critic_enabled=True)
    plan = director.generate(RoughCutRequest(), [], "剪一条").plan
    assert plan is not None
    assert "resolved" not in plan.model_dump()["day_notes"][0]
    return plan.day_notes[0].todo, asked[-1]


def test_a_redo_keeps_the_reminders_it_did_not_settle() -> None:
    todo, asked = _redone_todo(["补拍特写"])
    assert todo == ["#1 的许愿画面没用上", "缺海边空镜", "补拍特写"]
    assert "1. #1 的许愿画面没用上\n2. 缺海边空镜" in asked and '"resolved"' in asked
    assert _redone_todo(["缺海边空镜"], ["x", 9, None])[0] == ["#1 的许愿画面没用上", "缺海边空镜"]


def test_a_reminder_the_redo_settled_goes() -> None:
    assert _redone_todo([], [2])[0] == ["#1 的许愿画面没用上"]
    assert _redone_todo([], ["1", 2])[0] == []


def test_redone_day_with_empty_note_drops_the_stale_note() -> None:
    llm = _CriticLLM(
        [_raw(1, 30, "旧笔记")],
        '{"revisions": [{"date": "2026-04-25", "issue": "x", "action": "y"}]}',
        [_raw(1, 12)],
    )
    director = CutDirector(llm, _retriever((1, "2026-04-25")), mode="staged", critic_enabled=True)

    plan = director.generate(RoughCutRequest(), [], "剪一条").plan

    assert plan is not None
    assert plan.day_notes == []


def test_refine_keeps_notes_of_untouched_days_and_replaces_redone_ones() -> None:
    prior = CutPlan(
        shots=[
            Shot(clip_id=1, roll="a", in_s=0, out_s=12, chapter="2026-04-25"),
            Shot(clip_id=2, roll="a", in_s=0, out_s=8, chapter="2026-04-26"),
        ],
        day_notes=[
            DayNote(date="2026-04-25", text="25 号旧笔记"),
            DayNote(date="2026-04-26", text="26 号笔记"),
        ],
    )
    llm = _CriticLLM([_raw(1, 10, "25 号新笔记")], "{}", [])
    director = CutDirector(llm, _retriever((1, "2026-04-25")), mode="staged")

    plan = director.generate(
        RoughCutRequest(date_from="2026-04-25", date_to="2026-04-25"), [], "重做 4/25",
        prior_plan=prior,
    ).plan

    assert plan is not None
    assert [(n.date, n.text) for n in plan.day_notes] == [
        ("2026-04-25", "25 号新笔记"), ("2026-04-26", "26 号笔记"),
    ]


def test_todo_from_emit_plan_tool_call() -> None:
    class _Agent:
        def run(self, messages: Any, tools: Any) -> AgentStep:
            return AgentStep(tool_calls=[ToolCall(id="c1", name="emit_plan", arguments={
                "shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 10}],
                "note": "结构说明", "todo": ["缺晚餐 B-roll", "  ", 7],
            })])

        def complete(self, messages: Any) -> str:
            return "{}"

    director = CutDirector(_Agent(), _retriever((1, "2026-04-25")))

    plan = director.generate(RoughCutRequest(), [], "剪一条").plan

    assert plan is not None
    assert plan.day_notes == [DayNote(date="2026-04-25", text="结构说明", todo=["缺晚餐 B-roll", "7"])]


def test_emit_plan_schema_offers_todo() -> None:
    from cutfinder.cutplan.prompts import DAY_TOOLS

    emit = next(t for t in DAY_TOOLS if t["function"]["name"] == "emit_plan")
    props = emit["function"]["parameters"]["properties"]
    assert props["todo"]["type"] == "array"
    assert "todo" not in emit["function"]["parameters"]["required"]


def test_legacy_resume_state_notes_still_resume() -> None:
    """A turn paused before this change stored notes as a list of strings."""
    class _Agent:
        def run(self, messages: Any, tools: Any) -> AgentStep:
            return AgentStep(tool_calls=[ToolCall(id="c2", name="emit_plan", arguments={
                "shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 10}], "note": "续上",
            })])

        def complete(self, messages: Any) -> str:
            return "{}"

    director = CutDirector(_Agent(), _retriever((1, "2026-04-25")))
    state = {
        "day": "2026-04-25", "messages": [], "round_i": 0, "tool_call_id": "c1",
        "vision_used": 0, "notes": ["老版本笔记"], "n_days": 1, "day_idx": 1,
    }

    plan = director.resume_day(RoughCutRequest(), state, "好").plan

    assert plan is not None
    assert [n.text for n in plan.day_notes] == ["续上"]


# ── the generation trace ─────────────────────────────────────────

def test_generate_emits_structured_events_for_every_step() -> None:
    llm = _CriticLLM([_raw(1, 10), _raw(2, 10)], "{}", [])
    director = CutDirector(llm, _retriever((1, "2026-04-25"), (2, "2026-04-26")), mode="staged")
    events: list[CutEvent] = []
    progress: list[str] = []

    director.generate(RoughCutRequest(), [], "剪一条", on_progress=progress.append, on_event=events.append)

    kinds = [(e.kind, e.day) for e in events]
    assert kinds == [
        ("step", ""), ("step", ""),
        ("day_start", "2026-04-25"), ("day_done", "2026-04-25"),
        ("day_start", "2026-04-26"), ("day_done", "2026-04-26"),
    ]
    assert events[3].data["shots"] == 1  # this day's shots, not the running total
    # Every event's text still drives the live progress line.
    assert progress == [e.text for e in events]


def test_resume_day_reports_per_clip_steps() -> None:
    class _Agent:
        def __init__(self) -> None:
            self.n = 0

        def run(self, messages: Any, tools: Any) -> AgentStep:
            self.n += 1
            if self.n == 1:
                return AgentStep(tool_calls=[ToolCall(id="c2", name="get_clip_detail", arguments={"clip_id": 1})])
            return AgentStep(tool_calls=[ToolCall(id="c3", name="emit_plan", arguments={
                "shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 10}],
            })])

        def complete(self, messages: Any) -> str:
            return "{}"

    director = CutDirector(_Agent(), _retriever((1, "2026-04-25")))
    state = {
        "day": "2026-04-25", "messages": [], "round_i": 0, "tool_call_id": "c1",
        "vision_used": 0, "notes": [], "n_days": 1, "day_idx": 1,
    }
    events: list[CutEvent] = []

    director.resume_day(RoughCutRequest(), state, "好", on_event=events.append)

    steps = [e for e in events if e.kind == "step" and e.day == "2026-04-25"]
    assert steps and "detail" in steps[0].data


def test_markdown_lists_notes_by_day() -> None:
    plan = CutPlan(
        shots=[Shot(clip_id=1, roll="a", in_s=0, out_s=10, chapter="2026-04-25")],
        day_notes=[DayNote(date="2026-04-25", text="结构", todo=["补拍"])],
    )
    md = to_shotlist_markdown(plan)
    assert "2026-04-25" in md and "结构" in md and "补拍" in md


def test_old_plan_json_without_day_notes_still_loads() -> None:
    plan = CutPlan(**{"shots": [], "note": "旧的整段备注"})
    assert plan.day_notes == [] and plan.note == "旧的整段备注"
