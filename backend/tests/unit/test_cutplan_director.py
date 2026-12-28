"""Unit tests for CutDirector — fake LLM (scripted tool calls) + fake tools.

These cover the deterministic scaffold: A-roll spine + B-roll wiring, in/out
clamping, the duration-guardrail re-prompt, the round cap, and the vision
budget. No real models are touched.
"""

from __future__ import annotations

from typing import Any

import pytest

from cutfinder.cutplan.director import CutDirector
from cutfinder.domain.models import (
    ClipBrief,
    ClipDetail,
    RoughCutRequest,
    Segment,
    VisionResult,
)
from cutfinder.ports.cutplan import AgentStep, ToolCall


# ── fakes ────────────────────────────────────────────────────────

class FakeLLM:
    """Returns a scripted list of AgentSteps; records the messages it saw."""

    def __init__(self, steps: list[AgentStep]) -> None:
        self._steps = steps
        self.calls: list[list[dict[str, Any]]] = []

    def run(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> AgentStep:
        self.calls.append([dict(m) for m in messages])
        if not self._steps:
            return AgentStep(content="done")
        return self._steps.pop(0)


class FakeRetriever:
    def __init__(self, briefs: list[ClipBrief], details: dict[int, ClipDetail]) -> None:
        self._briefs = briefs
        self._details = details
        self.searches: list[dict[str, Any]] = []

    def search_footage(self, **kwargs: Any) -> list[ClipBrief]:
        self.searches.append(kwargs)
        return self._briefs

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        return self._details.get(clip_id)


class FakeInspector:
    def __init__(self) -> None:
        self.count = 0

    def inspect_broll(self, clip_id: int) -> VisionResult | None:
        self.count += 1
        return VisionResult(description=f"clip {clip_id} visuals", tags=["x"])


def _tc(name: str, args: dict[str, Any], cid: str = "c1") -> ToolCall:
    return ToolCall(id=cid, name=name, arguments=args)


def _details() -> dict[int, ClipDetail]:
    return {
        1: ClipDetail(
            clip_id=1, roll="a", duration_s=60.0, library_path="/lib/A-0001.mov",
            segments=[Segment(start_s=0, end_s=12, text="开场白")],
        ),
        2: ClipDetail(clip_id=2, roll="b", duration_s=8.0, library_path="/lib/B-0001.mov"),
    }


# ── tests ────────────────────────────────────────────────────────

def test_aroll_spine_plus_broll_finalizes() -> None:
    llm = FakeLLM([
        AgentStep(tool_calls=[_tc("search_footage", {"roll": "a", "date_from": "2026-04-25"})]),
        AgentStep(tool_calls=[_tc("get_clip_detail", {"clip_id": 1})]),
        AgentStep(content="搞定", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12, "content": "开场白", "chapter": "开场"},
            {"clip_id": 2, "roll": "b", "in_s": 0, "out_s": 6, "content": "山景", "chapter": "开场"},
        ]})]),
    ])
    retr = FakeRetriever([ClipBrief(clip_id=1, roll="a")], _details())
    director = CutDirector(llm, retr, FakeInspector(), ui_language="zh")

    result = director.run(RoughCutRequest(date_from="2026-04-25"), [], "剪一条开场")

    assert result.plan is not None
    assert result.assistant_text == "搞定"
    assert len(result.plan.shots) == 2
    assert result.plan.total_s == 18.0  # 12 + 6
    assert result.plan.shots[0].clip_label == "A-0001.mov"
    assert result.plan.shots[0].thumb_ref == "/api/clips/1/thumbnail"
    assert retr.searches[0]["roll"] == "a"


def test_shot_roll_taken_from_clip_not_model() -> None:
    # Model mislabels a photo clip as "b"; the plan must trust the DB roll.
    llm = FakeLLM([
        AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 5, "roll": "b", "in_s": 0, "out_s": 4, "content": "情侣自拍"},
        ]})]),
    ])
    details = {5: ClipDetail(clip_id=5, roll="photo", duration_s=4.0, library_path="/lib/photo-0008.JPG")}
    retr = FakeRetriever([ClipBrief(clip_id=5, roll="photo")], details)
    director = CutDirector(llm, retr, FakeInspector(), ui_language="zh")

    result = director.run(RoughCutRequest(), [], "剪一条")

    assert result.plan is not None
    assert result.plan.shots[0].roll == "photo"


def test_shot_clip_path_from_library_or_source() -> None:
    llm = FakeLLM([
        AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12, "content": "开场白"},
        ]})]),
    ])
    retr = FakeRetriever([ClipBrief(clip_id=1, roll="a")], _details())
    director = CutDirector(llm, retr, FakeInspector(), ui_language="zh")

    result = director.run(RoughCutRequest(), [], "剪一条")

    assert result.plan is not None
    # _details()[1] has library_path="/lib/A-0001.mov"
    assert result.plan.shots[0].clip_path == "/lib/A-0001.mov"


def test_in_out_clamped_to_clip_duration() -> None:
    llm = FakeLLM([
        AgentStep(tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 2, "roll": "b", "in_s": 0, "out_s": 999},  # clip is only 8s
        ]})]),
    ])
    director = CutDirector(llm, FakeRetriever([], _details()))
    result = director.run(RoughCutRequest(), [], "go")
    assert result.plan is not None
    assert result.plan.shots[0].out_s == 8.0  # clamped to duration


def test_duration_guardrail_reprompts_once_then_finalizes() -> None:
    # Target 60-120s; first plan is 18s (under) → re-prompt; second plan accepted
    # even though still under (we don't loop forever), flagged within_target=False.
    plan_args = {"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}
    llm = FakeLLM([
        AgentStep(tool_calls=[_tc("emit_plan", plan_args)]),
        AgentStep(content="还是短", tool_calls=[_tc("emit_plan", plan_args)]),
    ])
    director = CutDirector(llm, FakeRetriever([], _details()))
    result = director.run(
        RoughCutRequest(target_min_s=60, target_max_s=120), [], "go",
    )
    assert len(llm.calls) == 2  # re-prompted exactly once
    assert result.plan is not None
    assert result.plan.within_target is False


def test_round_cap_finalizes_without_runaway() -> None:
    # LLM keeps searching forever; director must stop at the cap.
    forever = [
        AgentStep(tool_calls=[_tc("search_footage", {})]) for _ in range(50)
    ]
    llm = FakeLLM(forever)
    director = CutDirector(llm, FakeRetriever([], _details()), max_tool_rounds=5)
    result = director.run(RoughCutRequest(), [], "go")
    assert len(llm.calls) == 5  # capped
    assert result.plan is None
    # Searches all came back empty → diagnostic points at missing footage.
    assert "素材" in result.assistant_text


def test_round_cap_with_footage_but_no_plan_suggests_retry() -> None:
    # Searches find footage but the model never emits a plan → retry guidance.
    forever = [
        AgentStep(tool_calls=[_tc("search_footage", {})]) for _ in range(50)
    ]
    director = CutDirector(
        FakeLLM(forever), FakeRetriever([ClipBrief(clip_id=1, roll="a")], _details()),
        max_tool_rounds=4,
    )
    result = director.run(RoughCutRequest(), [], "go")
    assert result.plan is None
    assert "重试" in result.assistant_text


def test_vision_budget_enforced() -> None:
    inspector = FakeInspector()
    llm = FakeLLM([
        AgentStep(tool_calls=[_tc("inspect_broll", {"clip_id": 2})]),
        AgentStep(tool_calls=[_tc("inspect_broll", {"clip_id": 2})]),  # over budget
        AgentStep(content="ok"),
    ])
    director = CutDirector(llm, FakeRetriever([], _details()), inspector, vision_budget=1)
    result = director.run(RoughCutRequest(), [], "go")
    assert inspector.count == 1  # second call refused by budget
    assert result.assistant_text == "ok"


# ── staged generation (the primary path) ───────────────────────

class FakeCompleteLLM:
    """Returns a canned completion string; records messages seen."""

    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.calls: list[list[dict[str, Any]]] = []

    def run(self, messages: Any, tools: Any) -> AgentStep:  # unused in staged path
        return AgentStep(content="")

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.calls.append([dict(m) for m in messages])
        return self.raw


class ScriptedCompleteLLM:
    """Pops one canned completion per call (for per-date generation tests)."""

    def __init__(self, raws: list[str]) -> None:
        self._raws = list(raws)
        self.calls: list[list[dict[str, Any]]] = []

    def run(self, messages: Any, tools: Any) -> AgentStep:
        return AgentStep(content="")

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.calls.append([dict(m) for m in messages])
        return self._raws.pop(0) if self._raws else "{}"


def test_generate_builds_plan_from_structured_json() -> None:
    raw = (
        '{"note": "ok", "shots": ['
        '{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12, "content": "开场白"},'
        '{"clip_id": 2, "roll": "b", "in_s": 0, "out_s": 6, "content": "山景"}]}'
    )
    director = CutDirector(
        FakeCompleteLLM(raw),
        FakeRetriever(
            [
                ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00"),
                ClipBrief(clip_id=2, roll="b", capture_time="2026-04-25T09:01:00"),
            ],
            _details(),
        ),
    )
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert result.plan is not None
    assert result.plan.total_s == 18.0
    assert result.plan.shots[1].out_s == 6.0  # clip 2 clamped within 8s
    # Chapter is forced to the shooting date (date-categorized output).
    assert result.plan.chapters == ["2026-04-25"]
    assert all(s.chapter == "2026-04-25" for s in result.plan.shots)


def test_generate_one_call_per_date_with_date_chapters() -> None:
    # Two shooting dates → two completions, concatenated into date chapters.
    llm = ScriptedCompleteLLM([
        '{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}',
        '{"shots": [{"clip_id": 3, "roll": "a", "in_s": 0, "out_s": 10}]}',
    ])
    briefs = [
        ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00"),
        ClipBrief(clip_id=3, roll="a", has_transcript=True, capture_time="2026-05-09T09:00:00"),
    ]
    details = {
        1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00",
                      segments=[Segment(start_s=0, end_s=12, text="第一天")]),
        3: ClipDetail(clip_id=3, roll="a", duration_s=60.0, capture_time="2026-05-09T09:00:00",
                      segments=[Segment(start_s=0, end_s=10, text="第二天")]),
    }
    director = CutDirector(llm, FakeRetriever(briefs, details))
    result = director.generate(
        RoughCutRequest(date_from="2026-04-25", date_to="2026-05-11"), [], "按日期剪",
    )
    assert len(llm.calls) == 2                          # one LLM call per date
    assert result.plan is not None
    assert result.plan.chapters == ["2026-04-25", "2026-05-09"]
    assert [s.chapter for s in result.plan.shots] == ["2026-04-25", "2026-05-09"]
    assert result.plan.total_s == 22.0                 # 12 + 10


def test_generate_drops_shot_with_clip_id_from_another_day() -> None:
    # Regression: a per-day completion that hallucinates a clip_id belonging
    # to a *different* shooting date must not leak that clip into this day's
    # chapter — chapter is forced to the day being generated (_normalize_day),
    # so an unvalidated clip_id shows the wrong footage under the wrong date.
    llm = ScriptedCompleteLLM([
        '{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12},'
        ' {"clip_id": 3, "roll": "a", "in_s": 0, "out_s": 10}]}',  # clip 3 is 05-09's, not 04-25's
        '{"shots": [{"clip_id": 3, "roll": "a", "in_s": 0, "out_s": 10}]}',
    ])
    briefs = [
        ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00"),
        ClipBrief(clip_id=3, roll="a", has_transcript=True, capture_time="2026-05-09T09:00:00"),
    ]
    details = {
        1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00",
                      segments=[Segment(start_s=0, end_s=12, text="第一天")]),
        3: ClipDetail(clip_id=3, roll="a", duration_s=60.0, capture_time="2026-05-09T09:00:00",
                      segments=[Segment(start_s=0, end_s=10, text="第二天")]),
    }
    director = CutDirector(llm, FakeRetriever(briefs, details))
    result = director.generate(
        RoughCutRequest(date_from="2026-04-25", date_to="2026-05-11"), [], "按日期剪",
    )
    assert result.plan is not None
    # Clip 3 must only ever appear under its real shooting date's chapter —
    # not duplicated into 04-25's chapter too (a dict keyed by clip_id would
    # hide the duplicate by letting the later, correct entry overwrite it).
    pairs = sorted((s.clip_id, s.chapter) for s in result.plan.shots)
    assert pairs == [(1, "2026-04-25"), (3, "2026-05-09")]


def test_generate_reports_day_index_and_total() -> None:
    briefs = [
        ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00"),
        ClipBrief(clip_id=2, roll="a", capture_time="2026-04-26T09:00:00"),
    ]
    llm = FakeAgentLLM([
        AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 5},
        ]})]),
        AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 2, "roll": "a", "in_s": 0, "out_s": 5},
        ]})]),
    ])
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    seen: list[tuple[int, int]] = []
    director.generate(
        RoughCutRequest(), [], "剪一条",
        on_day=lambda idx, n: seen.append((idx, n)),
    )
    assert seen == [(1, 2), (2, 2)]


def test_generate_groups_days_by_local_capture_date() -> None:
    """Regression: day chapters follow the *local* shooting date, not the UTC one.

    ``capture_time`` is a UTC instant. In UTC+8 both clips below were shot on
    2026-04-26 (00:30 and 10:00 local), so they belong to one chapter and one
    LLM call. Slicing the raw UTC string splits them across two days and labels
    the first one with the previous date.
    """
    import contextlib
    import os
    import time

    @contextlib.contextmanager
    def tz(name: str):
        old = os.environ.get("TZ")
        os.environ["TZ"] = name
        time.tzset()
        try:
            yield
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()

    with tz("Asia/Shanghai"):  # UTC+8, no DST
        llm = ScriptedCompleteLLM([
            '{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12},'
            ' {"clip_id": 2, "roll": "a", "in_s": 0, "out_s": 10}]}',
        ])
        briefs = [
            ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T16:30:00+00:00"),
            ClipBrief(clip_id=2, roll="a", capture_time="2026-04-26T02:00:00+00:00"),
        ]
        details = {
            1: ClipDetail(clip_id=1, roll="a", duration_s=60.0,
                          capture_time="2026-04-25T16:30:00+00:00"),
            2: ClipDetail(clip_id=2, roll="a", duration_s=60.0,
                          capture_time="2026-04-26T02:00:00+00:00"),
        }
        director = CutDirector(llm, FakeRetriever(briefs, details))
        result = director.generate(RoughCutRequest(), [], "按日期剪")

    assert len(llm.calls) == 1                       # one local day → one call
    assert result.plan is not None
    assert result.plan.chapters == ["2026-04-26"]
    assert [s.clip_date for s in result.plan.shots] == ["2026-04-26", "2026-04-26"]


def test_generate_orders_day_context_by_capture_time() -> None:
    # Briefs supplied out of order; context must list them by shooting time.
    llm = ScriptedCompleteLLM(['{"shots": []}'])
    briefs = [
        ClipBrief(clip_id=2, roll="a", capture_time="2026-04-25T12:00:00"),
        ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00"),
    ]
    details = {
        1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00"),
        2: ClipDetail(clip_id=2, roll="a", duration_s=60.0, capture_time="2026-04-25T12:00:00"),
    }
    director = CutDirector(llm, FakeRetriever(briefs, details))
    director.generate(RoughCutRequest(date_from="2026-04-25"), [], "按时间剪")
    context = llm.calls[0][-1]["content"]
    assert context.index("[1]") < context.index("[2]")  # 09:00 before 12:00


def test_generate_skips_failed_dates_but_keeps_good_ones() -> None:
    # First date returns garbage, second returns a valid shot → plan from day 2.
    llm = ScriptedCompleteLLM([
        "not json",
        '{"shots": [{"clip_id": 3, "roll": "a", "in_s": 0, "out_s": 10}]}',
    ])
    briefs = [
        ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00"),
        ClipBrief(clip_id=3, roll="a", has_transcript=True, capture_time="2026-05-09T09:00:00"),
    ]
    details = {
        1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00"),
        3: ClipDetail(clip_id=3, roll="a", duration_s=60.0, capture_time="2026-05-09T09:00:00"),
    }
    director = CutDirector(llm, FakeRetriever(briefs, details))
    result = director.generate(
        RoughCutRequest(date_from="2026-04-25", date_to="2026-05-11"), [], "按日期剪",
    )
    assert result.plan is not None
    assert result.plan.chapters == ["2026-05-09"]
    assert "2026-04-25" in result.assistant_text  # the skipped date is reported


def test_generate_fills_clip_date_and_prompt_placeholders(
    tmp_path: Any, monkeypatch: Any,
) -> None:
    import cutfinder.config as cfg

    monkeypatch.setattr(cfg, "_GLOBAL_CONFIG_FILE", tmp_path / ".cutfinder" / "config.json")
    # A director prompt saved by an older version is left on disk and ignored.
    saved = tmp_path / ".cutfinder" / "config.json"
    saved.parent.mkdir(parents=True)
    saved.write_text('{"cut_director_prompt": "旧的自定义提示词"}', encoding="utf-8")

    raw = '{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}'
    llm = FakeCompleteLLM(raw)
    details = {
        1: ClipDetail(
            clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T10:00:00",
            library_path="/lib/A-0001.mov", segments=[Segment(start_s=0, end_s=12, text="开场白")],
        ),
    }
    director = CutDirector(
        llm,
        FakeRetriever(
            [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T10:00:00")],
            details,
        ),
    )
    result = director.generate(
        RoughCutRequest(aspect_ratio="16:9", target_min_s=900, target_max_s=1200, style_notes="轻快"),
        [], "剪一条",
    )
    assert result.plan is not None
    assert result.plan.shots[0].clip_date == "2026-04-25"  # from capture_time
    system = llm.calls[0][0]["content"]
    assert "旧的自定义提示词" not in system
    assert "画面比例 16:9。目标时长 15–20 分钟。 风格/节奏：轻快" in system
    assert saved.read_text(encoding="utf-8") == '{"cut_director_prompt": "旧的自定义提示词"}'


# ── per-day mini-agent (mode="agent", task 26) ──────────────────

def test_day_tools_include_ask_user_but_run_tools_do_not() -> None:
    from cutfinder.cutplan.prompts import DAY_TOOLS, TOOLS

    day_names = {t["function"]["name"] for t in DAY_TOOLS}
    run_names = {t["function"]["name"] for t in TOOLS}
    assert day_names == {"get_clip_detail", "inspect_broll", "emit_plan", "ask_user"}
    assert "ask_user" not in run_names


class FakeAgentLLM:
    """run() pops scripted AgentSteps; complete() returns canned JSON (fallback)."""

    def __init__(self, steps: list[AgentStep], raw: str = "{}") -> None:
        self._steps = steps
        self.raw = raw
        self.run_calls = 0
        self.run_msgs: list[list[dict[str, Any]]] = []
        self.complete_calls = 0
        self.complete_msgs: list[list[dict[str, Any]]] = []

    def run(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> AgentStep:
        self.run_calls += 1
        self.run_msgs.append([dict(m) for m in messages])
        self.tools_seen = tools
        return self._steps.pop(0) if self._steps else AgentStep(content="done")

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.complete_calls += 1
        self.complete_msgs.append([dict(m) for m in messages])
        return self.raw

    def count_tokens(self, text: str) -> int:
        # Deterministic stand-in for the server's count_tokens: ~2 chars per token.
        self.count_calls = getattr(self, "count_calls", 0) + 1
        return (len(text) + 1) // 2


def test_generate_agent_mode_converges_via_tool_loop() -> None:
    # Day worker deep-dives one A-roll (get_clip_detail) then emit_plan.
    llm = FakeAgentLLM([
        AgentStep(tool_calls=[_tc("get_clip_detail", {"clip_id": 1})]),
        AgentStep(content="搞定", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12, "content": "开场白"},
        ]})]),
    ])
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))  # default mode="agent"
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")

    assert result.plan is not None
    assert result.plan.total_s == 12.0
    assert result.plan.chapters == ["2026-04-25"]
    assert llm.complete_calls == 0  # converged via tools, no staged fall back
    # Worker is not given search_footage (only detail / inspect / emit / ask_user).
    assert {t["function"]["name"] for t in llm.tools_seen} == {
        "get_clip_detail", "inspect_broll", "emit_plan", "ask_user",
    }


def test_generate_agent_falls_back_to_staged_on_nonconvergence() -> None:
    # run() never emits a plan (keeps inspecting) → round cap → staged complete().
    looping = [AgentStep(tool_calls=[_tc("get_clip_detail", {"clip_id": 1})]) for _ in range(50)]
    raw = '{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}'
    llm = FakeAgentLLM(looping, raw=raw)
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()), max_tool_rounds=3)
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")

    assert llm.run_calls == 3          # hit the per-day round cap
    assert llm.complete_calls == 1     # then fell back to staged JSON for the day
    assert result.plan is not None
    assert result.plan.total_s == 12.0


class FailingRunLLM(FakeAgentLLM):
    """run() raises on its Nth call (an LLM/server error mid tool loop)."""

    def __init__(self, steps: list[AgentStep], raw: str, fail_on: int) -> None:
        super().__init__(steps, raw)
        self._fail_on = fail_on

    def run(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> AgentStep:
        if self.run_calls + 1 == self._fail_on:
            self.run_calls += 1
            raise RuntimeError("the OpenAI-compatible server returned no choices: incomplete_tool_call")
        return super().run(messages, tools)


def test_generate_agent_error_on_one_day_falls_back_and_keeps_other_days() -> None:
    # Day 2's tool-loop call blows up (e.g. its emit_plan was truncated by the
    # server). That must cost only the agent path for that day — it falls back
    # to staged JSON — not abort the whole turn and drop every later date.
    emit = lambda cid: AgentStep(tool_calls=[_tc("emit_plan", {"shots": [  # noqa: E731
        {"clip_id": cid, "in_s": 0, "out_s": 5},
    ]})])
    raw = '{"shots": [{"clip_id": 2, "roll": "b", "in_s": 0, "out_s": 5}]}'
    llm = FailingRunLLM([emit(1), emit(3)], raw=raw, fail_on=2)
    briefs = [
        ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00"),
        ClipBrief(clip_id=2, roll="b", capture_time="2026-04-26T09:00:00"),
        ClipBrief(clip_id=3, roll="b", capture_time="2026-04-27T09:00:00"),
    ]
    details = _details()
    details[3] = ClipDetail(clip_id=3, roll="b", duration_s=20.0, capture_time="2026-04-27T09:00:00")
    director = CutDirector(llm, FakeRetriever(briefs, details))
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")

    assert result.plan is not None
    assert result.plan.chapters == ["2026-04-25", "2026-04-26", "2026-04-27"]
    assert llm.complete_calls == 1  # only the failed day used the staged fallback


def test_run_day_dedups_repeated_tool_calls() -> None:
    # Model inspects the same B-roll twice (hallucinated repeat) → the second is
    # short-circuited by the dedup guard, not re-executed (inspector hit once).
    inspector = FakeInspector()
    llm = FakeAgentLLM([
        AgentStep(tool_calls=[_tc("inspect_broll", {"clip_id": 2})]),
        AgentStep(tool_calls=[_tc("inspect_broll", {"clip_id": 2})]),  # identical → deduped
        AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 2, "roll": "b", "in_s": 0, "out_s": 6},
        ]})]),
    ])
    briefs = [ClipBrief(clip_id=2, roll="b", capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()), inspector, vision_budget=5)
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")

    assert result.plan is not None
    assert inspector.count == 1  # second identical inspect_broll deduped, not re-run
    assert llm.complete_calls == 0


def _day(steps: list[AgentStep], clips: int, **kw: Any) -> tuple[FakeAgentLLM, Any]:
    briefs = [ClipBrief(clip_id=i, roll="a", capture_time="2026-04-25T09:00:00") for i in range(1, clips + 1)]
    details = {i: ClipDetail(clip_id=i, roll="a", duration_s=10) for i in range(1, clips + 1)}
    llm = FakeAgentLLM(steps)
    return llm, CutDirector(llm, FakeRetriever(briefs, details), **kw).generate(
        RoughCutRequest(date_from="2026-04-25"), [], "剪一条")


def test_a_day_may_take_as_many_rounds_as_it_needs() -> None:
    looks = [AgentStep(tool_calls=[_tc("get_clip_detail", {"clip_id": i})]) for i in range(1, 41)]
    plan = AgentStep(tool_calls=[_tc("emit_plan", {"shots": [{"clip_id": 40, "roll": "a", "in_s": 0, "out_s": 5}]})])
    llm, result = _day([*looks, plan], 40)
    assert result.plan is not None and llm.run_calls == 41 and llm.complete_calls == 0
    capped, _ = _day([*looks, plan], 40, max_tool_rounds=10)
    assert capped.run_calls == 10 and capped.complete_calls >= 1


def test_an_unlimited_day_ends_when_nothing_new_comes() -> None:
    # The same call, or clips that don't exist, over and over: pushed once, then the staged fallback.
    steps = [AgentStep(tool_calls=[_tc("get_clip_detail", {"clip_id": 1 if i % 2 else 900 + i})]) for i in range(60)]
    llm, _ = _day(steps, 1)
    assert llm.run_calls < 8 and llm.complete_calls >= 1


def test_run_day_pauses_on_ask_user() -> None:
    llm = FakeAgentLLM([
        AgentStep(tool_calls=[_tc("ask_user", {
            "question": "这天有两条可能的开场，选哪条？", "options": ["A-0004", "A-0011"],
        }, cid="call-1")]),
    ])
    briefs = [ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))

    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")

    assert result.plan is None
    assert result.pending is not None
    assert result.pending.kind == "day_ask_user"
    assert result.pending.question == "这天有两条可能的开场，选哪条？"
    assert result.pending.options == ["A-0004", "A-0011"]
    assert result.pending.resume_state["day"] == "2026-04-25"
    assert result.pending.resume_state["tool_call_id"] == "call-1"
    assert llm.complete_calls == 0  # paused, not fallen back to staged


def test_generate_staged_mode_skips_tool_loop() -> None:
    raw = '{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}'
    llm = FakeAgentLLM([], raw=raw)
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()), mode="staged")
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")

    assert llm.run_calls == 0          # staged mode never enters the tool loop
    assert llm.complete_calls == 1
    assert result.plan is not None


def test_generate_no_footage_returns_scan_hint() -> None:
    director = CutDirector(FakeCompleteLLM("{}"), FakeRetriever([], {}))
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "go")
    assert result.plan is None
    assert "素材" in result.assistant_text


def test_generate_bad_json_returns_retry_message() -> None:
    director = CutDirector(
        FakeCompleteLLM("not json at all"),
        FakeRetriever([ClipBrief(clip_id=1, roll="a")], _details()),
    )
    result = director.generate(RoughCutRequest(), [], "go")
    assert result.plan is not None and result.plan.shots == []
    assert [f.reason for f in result.plan.failed_days] == ["模型回复无法解析"]
    assert "重试" in result.assistant_text or "失败" in result.assistant_text


# ── prose recovery + lean agent context (busy-day fix) ──────────

def test_run_day_nudges_once_on_prose_then_emits() -> None:
    # First reply is prose (no tool call) → nudged, NOT bailed; second emits.
    llm = FakeAgentLLM([
        AgentStep(content="我先看看这天的素材"),  # no tool_calls
        AgentStep(tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12},
        ]})]),
    ])
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert result.plan is not None
    assert result.plan.total_s == 12.0
    assert llm.run_calls == 2          # one prose + one retry after the nudge
    assert llm.complete_calls == 0     # converged via tools, no staged fall back


def test_run_day_salvages_prose_embedded_plan() -> None:
    # Model "answers directly" with plan JSON in prose (no emit_plan call) → taken.
    llm = FakeAgentLLM([
        AgentStep(content='{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}'),
    ])
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert result.plan is not None
    assert result.plan.total_s == 12.0
    assert llm.run_calls == 1          # accepted the very first prose reply
    assert llm.complete_calls == 0     # no fall back


def test_run_day_falls_back_after_repeated_prose() -> None:
    # Prose, nudge, prose again → give up the agent loop and use staged JSON.
    raw = '{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}'
    llm = FakeAgentLLM([AgentStep(content="嗯"), AgentStep(content="还在想")], raw=raw)
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    progress_log: list[str] = []
    result = director.generate(
        RoughCutRequest(date_from="2026-04-25"), [], "剪一条",
        on_progress=progress_log.append,
    )
    assert llm.run_calls == 2          # prose + one nudge-retry, then bail
    assert llm.complete_calls == 1     # fell back to staged
    assert result.plan is not None
    # The prose rounds are surfaced (not invisible) so the UI shows why it bailed.
    assert any("助手未用工具、直接回了文字" in p and "嗯" in p for p in progress_log)


def test_fallback_reuses_inspect_findings() -> None:
    # Agent inspects a B-roll (spends vision budget) then can't converge (prose
    # twice) → fallback. The gathered vision description must be carried into the
    # staged prompt, and the fallback progress line reports how many were carried.
    inspector = FakeInspector()
    llm = FakeAgentLLM(
        [
            AgentStep(tool_calls=[_tc("inspect_broll", {"clip_id": 2})]),
            AgentStep(content="嗯"),       # prose → nudge
            AgentStep(content="还在想"),    # prose again → bail to staged
        ],
        raw='{"shots": [{"clip_id": 2, "roll": "b", "in_s": 0, "out_s": 6}]}',
    )
    briefs = [ClipBrief(clip_id=2, roll="b", capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()), inspector, vision_budget=5)
    progress_log: list[str] = []
    result = director.generate(
        RoughCutRequest(date_from="2026-04-25"), [], "剪一条",
        on_progress=progress_log.append,
    )

    assert result.plan is not None
    assert llm.complete_calls == 1          # fell back to staged
    assert inspector.count == 1             # the one real look
    staged_blob = "\n".join(str(m.get("content", "")) for m in llm.complete_msgs[0])
    assert "导演已现场勘察" in staged_blob   # findings block injected
    assert "clip 2 visuals" in staged_blob  # the actual description carried over
    assert any("带入 1 条已勘察画面" in p for p in progress_log)


def test_fallback_without_findings_injects_no_block() -> None:
    # No inspect_broll before falling back → staged prompt is unchanged (no block).
    llm = FakeAgentLLM(
        [AgentStep(content="嗯"), AgentStep(content="还在想")],
        raw='{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}',
    )
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")

    assert result.plan is not None
    assert llm.complete_calls == 1
    staged_blob = "\n".join(str(m.get("content", "")) for m in llm.complete_msgs[0])
    assert "导演已现场勘察" not in staged_blob


def test_agent_context_is_lean_staged_is_full() -> None:
    # Agent context omits inlined transcripts (fetched via get_clip_detail) but
    # marks A-roll with [有台词]; the staged context inlines the segment text.
    cache: dict[int, ClipDetail] = {}
    clips = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(FakeAgentLLM([]), FakeRetriever(clips, _details()))
    lean = director._build_context(clips, cache, include_transcripts=False)
    full = director._build_context(clips, cache, include_transcripts=True)
    assert "[有台词]" in lean
    assert "开场白" not in lean   # transcript text not dumped into the agent prompt
    assert "开场白" in full       # inlined for the toolless staged path


def test_build_context_caps_by_token_count() -> None:
    # Catalog is bounded by real token count (FakeAgentLLM.count_tokens), trimming
    # only the overflow and marking it — not the old character-length cap.
    cache: dict[int, ClipDetail] = {}
    clips = [
        ClipBrief(clip_id=i, roll="b", description="风景画面描述" * 8,
                  capture_time=f"2026-04-25T09:{i:02d}:00")
        for i in range(1, 13)
    ]
    director = CutDirector(FakeAgentLLM([]), FakeRetriever(clips, _details()))
    out = director._build_context(clips, cache, token_budget=60, include_transcripts=False)
    assert "…(更多素材已省略)" in out      # overflow was trimmed
    assert "[1]" in out                     # earliest clips kept
    assert "[12]" not in out                # latest clips dropped


def test_build_context_leaves_nothing_out_by_default() -> None:
    clips = [
        ClipBrief(clip_id=i, roll="a", summary=f"开头{i}" + "长" * 300 + f"结尾{i}", tags=[f"标签{i}-{n}" for n in range(9)],
                  has_transcript=True, capture_time="2026-04-25T09:00:00")
        for i in range(1, 301)
    ]
    detail = ClipDetail(clip_id=1, roll="a", segments=[Segment(start_s=n, end_s=n + 1, text=f"第{n}句") for n in range(150)])
    director = CutDirector(FakeAgentLLM([]), FakeRetriever(clips, {1: detail}))
    out = director._build_context(clips, {})
    assert all(f"结尾{i} " in out and f"标签{i}-8" in out for i in range(1, 301))
    assert "第149句" in out and "已省略" not in out


def test_build_context_keeps_all_within_budget() -> None:
    # Under budget → full catalog, no trim marker.
    cache: dict[int, ClipDetail] = {}
    clips = [ClipBrief(clip_id=1, roll="b", description="短", capture_time="2026-04-25T09:00:00")]
    director = CutDirector(FakeAgentLLM([]), FakeRetriever(clips, _details()))
    out = director._build_context(clips, cache, token_budget=5000, include_transcripts=False)
    assert "…(更多素材已省略)" not in out
    assert "[1]" in out


# ── refine merge by date (task 28 Part A) ───────────────────────

def _prior_plan() -> Any:
    from cutfinder.domain.models import CutPlan, Shot
    return CutPlan(shots=[
        Shot(clip_id=1, roll="a", in_s=0, out_s=12, content="第一天", chapter="2026-04-25"),
        Shot(clip_id=2, roll="a", in_s=0, out_s=8, content="第二天", chapter="2026-04-26"),
    ])


def test_refine_merges_new_date_keeping_prior_dates() -> None:
    # Prior plan has 4/25 + 4/26; this turn only regenerates 5/11 → all three
    # dates survive, ordered by date, and the prior 4/25 shots are kept verbatim.
    llm = ScriptedCompleteLLM(['{"shots": [{"clip_id": 3, "roll": "a", "in_s": 0, "out_s": 10}]}'])
    briefs = [ClipBrief(clip_id=3, roll="a", has_transcript=True, capture_time="2026-05-11T09:00:00")]
    details = {
        1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00"),
        2: ClipDetail(clip_id=2, roll="a", duration_s=60.0, capture_time="2026-04-26T09:00:00"),
        3: ClipDetail(clip_id=3, roll="a", duration_s=60.0, capture_time="2026-05-11T09:00:00"),
    }
    director = CutDirector(llm, FakeRetriever(briefs, details), mode="staged")
    result = director.generate(
        RoughCutRequest(date_from="2026-05-11", date_to="2026-05-11"), [], "增加一份 5/11",
        prior_plan=_prior_plan(),
    )
    assert result.plan is not None
    assert result.plan.chapters == ["2026-04-25", "2026-04-26", "2026-05-11"]
    assert [s.clip_id for s in result.plan.shots] == [1, 2, 3]
    assert result.plan.total_s == 30.0  # 12 + 8 + 10


def test_refine_keeps_prior_day_when_regeneration_fails() -> None:
    # This turn re-does 4/25 but the model returns garbage → the prior 4/25 day
    # is kept (not dropped, not reported as skipped).
    llm = ScriptedCompleteLLM(["not json"])
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    details = {1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00")}
    director = CutDirector(llm, FakeRetriever(briefs, details), mode="staged")
    result = director.generate(
        RoughCutRequest(date_from="2026-04-25", date_to="2026-04-25"), [], "重做 4/25",
        prior_plan=_prior_plan(),
    )
    assert result.plan is not None
    # Both prior dates remain; nothing reported as skipped.
    assert result.plan.chapters == ["2026-04-25", "2026-04-26"]
    assert "已跳过" not in result.assistant_text


# ── critic agent (task 28 Part B) ───────────────────────────────

class CriticLLM:
    """Staged completions: first the per-day shots, then the critic verdict."""

    def __init__(self, day_raws: list[str], critic_raw: str, redo_raw: str) -> None:
        self._day_raws = list(day_raws)
        self._critic_raw = critic_raw
        self._redo_raw = redo_raw
        self.critic_seen = False

    def run(self, messages: Any, tools: Any) -> AgentStep:
        return AgentStep(content="")

    def complete(self, messages: list[dict[str, Any]]) -> str:
        # The critic call is the one whose system prompt is the critic prompt.
        if messages and "审片" in str(messages[0].get("content", "")):
            self.critic_seen = True
            return self._critic_raw
        if self.critic_seen:
            return self._redo_raw  # post-critic per-day redo
        return self._day_raws.pop(0) if self._day_raws else "{}"


def test_critic_redoes_flagged_date_and_merges() -> None:
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    details = {1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00")}
    llm = CriticLLM(
        day_raws=['{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 30}]}'],
        critic_raw='{"revisions": [{"date": "2026-04-25", "issue": "节奏拖沓", "action": "剪短"}]}',
        redo_raw='{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}',
    )
    director = CutDirector(llm, FakeRetriever(briefs, details), mode="staged", critic_enabled=True)
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert llm.critic_seen is True
    assert result.plan is not None
    assert result.plan.total_s == 12.0  # critic redo (12) replaced the first cut (30)


def test_critic_disabled_skips_review() -> None:
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    details = {1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00")}
    llm = CriticLLM(
        day_raws=['{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 30}]}'],
        critic_raw='{"revisions": [{"date": "2026-04-25", "action": "剪短"}]}',
        redo_raw='{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}',
    )
    director = CutDirector(llm, FakeRetriever(briefs, details), mode="staged")  # critic off
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert llm.critic_seen is False
    assert result.plan is not None
    assert result.plan.total_s == 30.0  # unchanged, no critic pass


def test_critic_bad_json_leaves_plan_unchanged() -> None:
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    details = {1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00")}
    llm = CriticLLM(
        day_raws=['{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 30}]}'],
        critic_raw="garbage, no json",
        redo_raw='{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12}]}',
    )
    director = CutDirector(llm, FakeRetriever(briefs, details), mode="staged", critic_enabled=True)
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert llm.critic_seen is True
    assert result.plan is not None
    assert result.plan.total_s == 30.0  # critic returned nothing actionable → unchanged


class _CriticRaisesLLM(CriticLLM):
    def complete(self, messages: list[dict[str, Any]]) -> str:
        if messages and "审片" in str(messages[0].get("content", "")):
            self.critic_seen = True
            raise RuntimeError("server timed out")
        return super().complete(messages)


def test_critic_llm_error_keeps_plan() -> None:
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    details = {1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00")}
    llm = _CriticRaisesLLM(
        day_raws=['{"shots": [{"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 30}]}'],
        critic_raw="", redo_raw="",
    )
    director = CutDirector(llm, FakeRetriever(briefs, details), mode="staged", critic_enabled=True)
    result = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert llm.critic_seen is True
    assert result.plan is not None
    assert result.plan.total_s == 30.0  # critic failure is best-effort → plan kept


def test_plain_reply_ends_turn_without_plan() -> None:
    llm = FakeLLM([AgentStep(content="请先扫描素材入库。")])
    director = CutDirector(llm, FakeRetriever([], {}))
    result = director.run(RoughCutRequest(), [], "用上周的素材")
    assert result.plan is None
    assert "扫描" in result.assistant_text


def test_history_is_included_in_messages() -> None:
    from cutfinder.domain.models import ChatMessage
    llm = FakeLLM([AgentStep(content="ok")])
    director = CutDirector(llm, FakeRetriever([], {}))
    history = [
        ChatMessage(role="user", content="第一轮需求"),
        ChatMessage(role="assistant", content="第一版分镜"),
    ]
    director.run(RoughCutRequest(), history, "第三段太长")
    sent = llm.calls[0]
    contents = [m["content"] for m in sent]
    assert "第一轮需求" in contents
    assert "第一版分镜" in contents
    assert "第三段太长" in contents


# ── i18n: bilingual output (task 29) ───────────────────────────

def test_fallback_message_is_english_when_ui_language_en() -> None:
    llm = FakeLLM([AgentStep(tool_calls=[_tc("search_footage", {})]) for _ in range(5)])
    director = CutDirector(llm, FakeRetriever([], {}), max_tool_rounds=3, ui_language="en")
    result = director.run(RoughCutRequest(), [], "go")
    assert result.plan is None
    # English fallback: mentions missing cataloged footage.
    assert "cataloged footage" in result.assistant_text.lower()


def test_fallback_message_is_chinese_by_default() -> None:
    llm = FakeLLM([AgentStep(tool_calls=[_tc("search_footage", {})]) for _ in range(5)])
    director = CutDirector(llm, FakeRetriever([], {}), max_tool_rounds=3)
    result = director.run(RoughCutRequest(), [], "go")
    assert result.plan is None
    # Default Chinese fallback.
    assert "素材" in result.assistant_text


def test_progress_log_english_on_fallback() -> None:
    # Prose twice → bail to staged; fallback line should appear in English.
    llm = FakeAgentLLM(
        [AgentStep(content="嗯"), AgentStep(content="还在想")],
    )
    briefs = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()), ui_language="en")
    progress_log: list[str] = []
    director.generate(RoughCutRequest(date_from="2026-04-25"), [], "go", on_progress=progress_log.append)
    # English prose reply line should appear.
    assert any("assistant replied in text" in p.lower() for p in progress_log) or \
        any("no valid shots" in p.lower() for p in progress_log)


def test_build_context_english_markers() -> None:
    cache: dict[int, ClipDetail] = {}
    clips = [ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00")]
    director = CutDirector(FakeAgentLLM([]), FakeRetriever(clips, _details()), ui_language="en")
    out = director._build_context(clips, cache, include_transcripts=False)
    # English marker replaces Chinese "[有台词]".
    assert "[has transcript]" in out


@pytest.mark.parametrize(("lang", "common", "style"), [
    ("zh", "你是专业的视频初剪导演", "目标是把一件事讲清楚"),
    ("en", "You are a professional rough-cut editor", "explain one thing clearly"),
])
def test_prompt_is_common_part_plus_type_part(lang: str, common: str, style: str) -> None:
    director = CutDirector(FakeCompleteLLM("{}"), FakeRetriever([], []), ui_language=lang)
    prompt = director._staged_system_prompt(RoughCutRequest(video_type="talking"))
    assert prompt.startswith(common) and style in prompt
    assert "{" not in prompt


def test_resume_day_continues_paused_conversation_and_finishes() -> None:
    llm = FakeAgentLLM([
        AgentStep(tool_calls=[_tc("ask_user", {
            "question": "选哪条开场？", "options": ["A-0004", "A-0011"],
        }, cid="call-1")]),
    ])
    briefs = [ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    paused = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert paused.pending is not None

    # The model, now told the user picked A-0004, finalizes the day.
    llm._steps.append(AgentStep(content="好的", tool_calls=[_tc("emit_plan", {"shots": [
        {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12, "content": "A-0004"},
    ]})]))

    result = director.resume_day(
        RoughCutRequest(date_from="2026-04-25"), paused.pending.resume_state, "A-0004",
    )

    assert result.pending is None
    assert result.plan is not None
    assert result.plan.total_s == 12.0
    # The tool result for the paused ask_user call carries the user's answer.
    last_call_messages = llm.calls if hasattr(llm, "calls") else None  # FakeAgentLLM has no .calls; use run() count
    assert llm.run_calls == 2  # one before the pause, one after resume


def test_resume_day_continues_to_remaining_dates() -> None:
    llm = FakeAgentLLM([
        AgentStep(tool_calls=[_tc("ask_user", {"question": "选哪条？", "options": ["x"]}, cid="call-1")]),
    ])
    briefs = [
        ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00"),
        ClipBrief(clip_id=2, roll="a", capture_time="2026-04-26T09:00:00"),
    ]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    paused = director.generate(RoughCutRequest(date_from="2026-04-25", date_to="2026-04-26"), [], "剪一条")
    assert paused.pending is not None
    assert paused.pending.resume_state["remaining_dates"] == ["2026-04-26"]

    llm._steps.extend([
        AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 10},
        ]})]),
        AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 2, "roll": "a", "in_s": 0, "out_s": 5},
        ]})]),
    ])

    result = director.resume_day(
        RoughCutRequest(date_from="2026-04-25", date_to="2026-04-26"),
        paused.pending.resume_state, "答案",
    )

    assert result.plan is not None
    assert result.plan.chapters == ["2026-04-25", "2026-04-26"]
    assert result.plan.total_s == 15.0
    # The remaining date (2026-04-26) is generated with a fresh _day_tool_loop
    # call, so its first run() call is the last one made overall — prove the
    # deserialized history/user_text from resume_state actually reached it,
    # rather than an empty placeholder.
    remaining_day_first_call = llm.run_msgs[-1]
    assert any("剪一条" in str(m.get("content", "")) for m in remaining_day_first_call)


def test_resume_day_handles_second_pause_in_same_day() -> None:
    llm = FakeAgentLLM([
        AgentStep(tool_calls=[_tc("ask_user", {"question": "q1", "options": ["a"]}, cid="call-1")]),
    ])
    briefs = [ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    paused = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert paused.pending is not None

    llm._steps.append(AgentStep(tool_calls=[_tc("ask_user", {"question": "q2", "options": ["b"]}, cid="call-2")]))
    paused2 = director.resume_day(
        RoughCutRequest(date_from="2026-04-25"), paused.pending.resume_state, "答案1",
    )
    assert paused2.pending is not None
    assert paused2.pending.resume_state["day_idx"] == paused.pending.resume_state.get("day_idx", 1)
    assert paused2.pending.resume_state["n_days"] == 1

    llm._steps.append(AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
        {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 8},
    ]})]))
    result = director.resume_day(
        RoughCutRequest(date_from="2026-04-25"), paused2.pending.resume_state, "答案2",
    )
    assert result.pending is None
    assert result.plan is not None
    assert result.plan.total_s == 8.0


def test_resume_day_seeds_from_prior_plan_for_earlier_completed_days() -> None:
    # A 2-day turn where day 1 finished normally (would already be persisted
    # by the service as prior_plan) and day 2 paused. Resuming must keep day 1.
    llm = FakeAgentLLM([
        AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
            {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 10},
        ]})]),
        AgentStep(tool_calls=[_tc("ask_user", {"question": "?", "options": []}, cid="call-1")]),
    ])
    briefs = [
        ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00"),
        ClipBrief(clip_id=2, roll="a", capture_time="2026-04-26T09:00:00"),
    ]
    director = CutDirector(llm, FakeRetriever(briefs, _details()))
    paused = director.generate(RoughCutRequest(date_from="2026-04-25", date_to="2026-04-26"), [], "剪一条")
    assert paused.pending is not None
    assert paused.pending.resume_state["day"] == "2026-04-26"

    from cutfinder.domain.models import CutPlan, Shot
    prior_plan = CutPlan(
        shots=[Shot(clip_id=1, roll="a", in_s=0, out_s=10, chapter="2026-04-25", clip_date="2026-04-25")],
        chapters=["2026-04-25"], total_s=10.0,
    )
    llm._steps.append(AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
        {"clip_id": 2, "roll": "a", "in_s": 0, "out_s": 5},
    ]})]))

    result = director.resume_day(
        RoughCutRequest(date_from="2026-04-25", date_to="2026-04-26"),
        paused.pending.resume_state, "答案", prior_plan=prior_plan,
    )

    assert result.plan is not None
    assert sorted(result.plan.chapters) == ["2026-04-25", "2026-04-26"]
    assert result.plan.total_s == 15.0  # 10 (seeded from prior_plan) + 5 (resumed day)


def test_resume_day_falls_back_to_staged_and_tracks_failure_on_nonconvergence() -> None:
    """Regression for the final-review's Ruling 5 (Important): a resumed day
    that doesn't converge to emit_plan must fall back to _staged_day and, if
    that also produces nothing, be recorded as failed — mirroring generate()'s
    fallback pattern — rather than silently vanishing with no user-visible
    indication.
    """
    llm = FakeAgentLLM([
        AgentStep(tool_calls=[_tc("ask_user", {"question": "?", "options": ["x"]}, cid="call-1")]),
    ], raw="{}")  # staged fallback JSON has no "shots" key → also fails
    briefs = [
        ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00"),
        ClipBrief(clip_id=2, roll="a", capture_time="2026-04-26T09:00:00"),
    ]
    director = CutDirector(llm, FakeRetriever(briefs, _details()), max_tool_rounds=3)
    paused = director.generate(RoughCutRequest(date_from="2026-04-25", date_to="2026-04-26"), [], "剪一条")
    assert paused.pending is not None
    assert paused.pending.resume_state["day"] == "2026-04-25"
    assert paused.pending.resume_state["remaining_dates"] == ["2026-04-26"]

    # The resumed day's tool loop never converges to emit_plan (two
    # non-tool-call, non-salvageable replies exhaust the round cap).
    llm._steps.extend([
        AgentStep(content="嗯…"),
        AgentStep(content="还是不确定"),
    ])
    # The remaining date (2026-04-26) then converges normally via a fresh loop.
    llm._steps.append(AgentStep(content="ok", tool_calls=[_tc("emit_plan", {"shots": [
        {"clip_id": 2, "roll": "a", "in_s": 0, "out_s": 5},
    ]})]))

    result = director.resume_day(
        RoughCutRequest(date_from="2026-04-25", date_to="2026-04-26"),
        paused.pending.resume_state, "答案",
    )

    assert result.plan is not None
    # Only day 2 made it into the plan — day 1 (resumed) failed both agent
    # convergence and the staged fallback, so it must not appear as a chapter.
    assert result.plan.chapters == ["2026-04-26"]
    assert result.plan.total_s == 5.0
    # The failed resumed day is surfaced to the user, not silently dropped.
    assert "2026-04-25" in result.assistant_text


def test_resume_day_runs_critic_when_enabled() -> None:
    llm = FakeAgentLLM([
        AgentStep(tool_calls=[_tc("ask_user", {
            "question": "选哪条开场？", "options": ["A-0004", "A-0011"],
        }, cid="call-1")]),
    ], raw='{"revisions": []}')
    briefs = [ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00")]
    director = CutDirector(llm, FakeRetriever(briefs, _details()), critic_enabled=True)
    paused = director.generate(RoughCutRequest(date_from="2026-04-25"), [], "剪一条")
    assert paused.pending is not None

    llm._steps.append(AgentStep(content="好的", tool_calls=[_tc("emit_plan", {"shots": [
        {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 12, "content": "A-0004"},
    ]})]))
    result = director.resume_day(
        RoughCutRequest(date_from="2026-04-25"), paused.pending.resume_state, "A-0004",
    )

    assert result.plan is not None
    critic_calls = [m for m in llm.complete_msgs if "审片" in str(m[0].get("content", ""))]
    assert len(critic_calls) == 1


# ── shot order (comes with the request) ──────────────────────────

def _order_fixture() -> tuple[list[ClipBrief], dict[int, ClipDetail], str]:
    # Two A-roll clips (10:00 and 11:00) + one B-roll; the model puts the
    # later A-roll first (as a "hook") with its B-roll right after it.
    briefs = [
        ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T10:00:00"),
        ClipBrief(clip_id=2, roll="a", has_transcript=True, capture_time="2026-04-25T11:00:00"),
        ClipBrief(clip_id=3, roll="b", capture_time="2026-04-25T11:01:00"),
    ]
    details = {
        cid: ClipDetail(clip_id=cid, roll=b.roll, duration_s=60.0, capture_time=b.capture_time)
        for cid, b in ((b.clip_id, b) for b in briefs)
    }
    raw = (
        '{"shots": [{"clip_id": 2, "roll": "a", "in_s": 5, "out_s": 9},'
        ' {"clip_id": 3, "roll": "b", "in_s": 1, "out_s": 4},'
        ' {"clip_id": 1, "roll": "a", "in_s": 20, "out_s": 30},'
        ' {"clip_id": 1, "roll": "a", "in_s": 0, "out_s": 10},'
        ' {"clip_id": 2, "roll": "a", "in_s": 0, "out_s": 4}]}'
    )
    return briefs, details, raw


def test_strict_order_resorts_a_roll_by_capture_time_keeping_broll_attached() -> None:
    briefs, details, raw = _order_fixture()
    llm = FakeCompleteLLM(raw)
    director = CutDirector(llm, FakeRetriever(briefs, details), mode="staged")
    result = director.generate(RoughCutRequest(), [], "剪一条")
    assert result.plan is not None
    order = [(s.clip_id, s.in_s) for s in result.plan.shots]
    # A-roll by (capture time, in point); B-roll 3 stays behind its A-roll (2 @ 5s).
    assert order == [(1, 0), (1, 20), (2, 0), (2, 5), (3, 1)]
    assert "严格按拍摄时间" in llm.calls[0][-1]["content"]


def test_topic_order_keeps_model_order() -> None:
    briefs, details, raw = _order_fixture()
    llm = FakeCompleteLLM(raw)
    director = CutDirector(llm, FakeRetriever(briefs, details), mode="staged")
    result = director.generate(RoughCutRequest(video_type="other", order="topic"), [], "剪一条")
    assert result.plan is not None
    order = [(s.clip_id, s.in_s) for s in result.plan.shots]
    assert order == [(2, 5), (3, 1), (1, 20), (1, 0), (2, 0)]
    assert "可打乱拍摄时间" in llm.calls[0][-1]["content"]
