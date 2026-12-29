"""Unit tests for CutPlanService — persistence + director orchestration."""

from __future__ import annotations

from typing import Any

import pytest

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.cutplan.director import CutDirectorResult
from cutfinder.domain.models import (
    ChatMessage,
    ClipBrief,
    CutPlan,
    PendingClarification,
    RoughCutRequest,
    Shot,
)
from cutfinder.pipeline.cutplan_service import CutPlanService


def test_store_pending_round_trips() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    pending = PendingClarification(
        kind="preflight_date", question="请指定日期范围", options=["2026-04-25", "2026-04-26"],
    )

    store.set_session_pending(s.id, pending)
    store.set_session_status(s.id, "waiting_for_input")

    got = store.get_session(s.id)
    assert got.status == "waiting_for_input"
    assert got.pending == pending

    store.clear_session_pending(s.id)
    assert store.get_session(s.id).pending is None


def test_reset_interrupted_sessions_skips_waiting_for_input() -> None:
    store = MemoryCutSessionStore()
    s1 = store.create_session()
    s2 = store.create_session()
    store.set_session_status(s1.id, "running")
    store.set_session_status(s2.id, "waiting_for_input")

    n = store.reset_interrupted_sessions()

    assert n == 1
    assert store.get_session(s1.id).status == "idle"
    assert store.get_session(s2.id).status == "waiting_for_input"


class FakeDirector:
    """Records (request, history, user_text) and returns a canned result.

    Optionally emits scripted progress strings / partial plans through the
    callbacks the service passes, to exercise the live-progress wiring.
    """

    def __init__(
        self,
        result: CutDirectorResult,
        progress_steps: list[str] | None = None,
        partial_plans: list[CutPlan] | None = None,
        day_steps: list[tuple[int, int]] | None = None,
        resume_result: CutDirectorResult | None = None,
    ) -> None:
        self.result = result
        self.calls: list[tuple[RoughCutRequest, list[Any], str]] = []
        self.prior_plans: list[CutPlan | None] = []
        self._progress_steps = progress_steps or []
        self._partial_plans = partial_plans or []
        self._day_steps = day_steps or []
        self._resume_result = resume_result
        self.resume_calls: list[tuple[RoughCutRequest, dict[str, Any], str, CutPlan | None]] = []

    def generate(
        self,
        request: RoughCutRequest,
        history: list[Any],
        user_text: str,
        *,
        prior_plan: CutPlan | None = None,
        on_progress: Any = None,
        on_partial: Any = None,
        on_day: Any = None,
        on_event: Any = None,
    ) -> CutDirectorResult:
        self.calls.append((request, list(history), user_text))
        self.prior_plans.append(prior_plan)
        for s in self._progress_steps:
            if on_progress:
                on_progress(s)
        for p in self._partial_plans:
            if on_partial:
                on_partial(p)
        for idx, n in self._day_steps:
            if on_day:
                on_day(idx, n)
        return self.result

    def resume_day(
        self,
        request: RoughCutRequest,
        resume_state: dict[str, Any],
        answer_text: str,
        *,
        prior_plan: CutPlan | None = None,
        on_progress: Any = None,
        on_partial: Any = None,
        on_day: Any = None,
        on_event: Any = None,
    ) -> CutDirectorResult:
        self.resume_calls.append((request, resume_state, answer_text, prior_plan))
        assert self._resume_result is not None
        return self._resume_result


def _plan() -> CutPlan:
    return CutPlan(shots=[Shot(clip_id=1, roll="a", in_s=0, out_s=10)], total_s=10.0)


def test_handle_persists_messages_and_plan() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    director = FakeDirector(CutDirectorResult("这是分镜", _plan()))
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    result = svc.handle(s.id, "剪一条", RoughCutRequest(date_from="2026-04-25"))

    assert result.plan is not None
    msgs = store.get_messages(s.id)
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[0].content == "剪一条"
    assert msgs[1].content == "这是分镜"
    assert store.get_latest_plan(s.id).total_s == 10.0
    assert store.get_session(s.id).status == "idle"
    # The explicit request was passed through and remembered.
    assert director.calls[0][0].date_from == "2026-04-25"


def test_handle_saves_partial_plan_and_clears_progress() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    partial = CutPlan(shots=[Shot(clip_id=9, roll="b", in_s=0, out_s=5)], total_s=5.0)
    # Final result carries no plan → the last saved plan is the partial one,
    # proving on_partial reached the store mid-run.
    director = FakeDirector(
        CutDirectorResult("生成中", None),
        progress_steps=["正在生成第 1/2 天（2026-04-25）…"],
        partial_plans=[partial],
    )
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    svc.handle(s.id, "剪一条", RoughCutRequest())

    assert store.get_latest_plan(s.id).total_s == 5.0   # partial plan persisted
    assert store.get_session(s.id).progress == ""        # progress cleared at end


def test_handle_forwards_day_progress_to_store() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    director = FakeDirector(CutDirectorResult("ok", _plan()), day_steps=[(1, 3), (2, 3)])
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    calls: list[tuple[int, int]] = []
    orig = store.set_session_day_progress

    def spy(session_id: int, day_index: int, day_total: int) -> None:
        calls.append((day_index, day_total))
        orig(session_id, day_index, day_total)

    store.set_session_day_progress = spy  # type: ignore[method-assign]

    svc.handle(s.id, "剪一条", RoughCutRequest())

    assert calls == [(1, 3), (2, 3)]
    # Progress is cleared once the turn finishes (same lifecycle as `progress`).
    session = store.get_session(s.id)
    assert session.day_index is None
    assert session.day_total is None


def test_refine_reuses_stored_request() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    director = FakeDirector(CutDirectorResult("v1", _plan()))
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    svc.handle(s.id, "第一轮", RoughCutRequest(target_min_s=60, target_max_s=120))
    # Second turn with no request → should reuse the stored params.
    svc.handle(s.id, "第三段太长")

    assert director.calls[1][0].target_min_s == 60
    # History on the refine turn includes the prior exchange.
    history_roles = [m.role for m in director.calls[1][1]]
    assert history_roles == ["user", "assistant"]


def test_handle_auto_titles_from_first_message() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()  # created untitled (via "新建对话")
    director = FakeDirector(CutDirectorResult("ok", _plan()))
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    svc.handle(s.id, "我想要生成一个初剪，用2026/4/25 到 2026/5/11的素材")

    title = store.get_session(s.id).title
    assert title and title != "未命名"
    assert title.startswith("我想要生成一个初剪")
    # A second turn must not overwrite the established title.
    svc.handle(s.id, "再短一点")
    assert store.get_session(s.id).title == title


def test_handle_parses_request_from_message_text() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    director = FakeDirector(CutDirectorResult("ok", _plan()))
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    # No explicit request object — scoping comes from the message itself.
    svc.handle(s.id, "用2026/4/25 到 2026/5/11的素材剪成一条 15~20 分钟、16:9 的 vlog")

    req = director.calls[0][0]
    assert req.date_from == "2026-04-25"
    assert req.date_to == "2026-05-11"
    assert req.target_min_s == 900.0
    assert req.target_max_s == 1200.0
    assert req.aspect_ratio == "16:9"
    # A refine turn with no new dates keeps the original scope.
    svc.handle(s.id, "第三段太长，整体再紧凑一点")
    assert director.calls[1][0].date_from == "2026-04-25"


def test_handle_drops_remembered_dates_when_prior_turn_made_no_plan() -> None:
    """A date range that produced nothing must not poison every follow-up.

    Turn 1 scoped to a range with no footage → no plan. Turn 2 mentions no date,
    so inheriting turn 1's range would just repeat "no footage in that range";
    clear it instead and let the director search the whole library.
    """
    store = MemoryCutSessionStore()
    s = store.create_session()
    director = FakeDirector(CutDirectorResult("没有在该日期范围找到已编目的素材。", None))
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    svc.handle(s.id, "用 2026/8/31 的素材剪一个 10 分钟的 vlog")
    assert director.calls[0][0].date_from == "2026-08-31"

    svc.handle(s.id, "帮我剪一个 vlog 10 分钟的")
    assert director.calls[1][0].date_from is None
    assert director.calls[1][0].date_to is None
    # Non-date scoping is still remembered.
    assert director.calls[1][0].target_min_s == 600.0


def test_refine_passes_prior_plan_as_merge_base() -> None:
    # The latest stored plan is handed to the director as prior_plan so a refine
    # turn merges over it instead of replacing the whole timeline (task 28).
    store = MemoryCutSessionStore()
    s = store.create_session()
    director = FakeDirector(CutDirectorResult("v1", _plan()))
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    svc.handle(s.id, "第一轮", RoughCutRequest())
    assert director.prior_plans[0] is None          # no plan yet on the first turn
    svc.handle(s.id, "增加一份 2026-05-11")
    assert director.prior_plans[1] is not None        # the v1 plan is the merge base
    assert director.prior_plans[1].total_s == 10.0


def test_handle_marks_error_on_director_failure() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()

    class Boom:
        def generate(self, *_a: Any, **_k: Any) -> CutDirectorResult:
            raise RuntimeError("model down")

    svc = CutPlanService(store, Boom())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError):
        svc.handle(s.id, "go")
    assert store.get_session(s.id).status == "error"
    # The user message is still recorded even though the turn failed.
    assert [m.role for m in store.get_messages(s.id)] == ["user"]


def test_handle_unknown_session_raises() -> None:
    store = MemoryCutSessionStore()
    svc = CutPlanService(store, FakeDirector(CutDirectorResult("x", None)))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        svc.handle(999, "go")


class FakePreflightRetriever:
    def __init__(self, briefs: list[Any]) -> None:
        self._briefs = briefs

    def search_footage(self, **kwargs: Any) -> list[Any]:
        return self._briefs

    def get_clip_detail(self, clip_id: int) -> Any:
        return None


_TWO_DAYS = [
    ClipBrief(clip_id=1, roll="a", capture_time="2026-04-25T09:00:00"),
    ClipBrief(clip_id=2, roll="a", capture_time="2026-04-26T09:00:00"),
]


class FakeLLM:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[list[dict[str, Any]]] = []

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.calls.append(messages)
        return self.reply


def _card_service(llm: Any = None) -> tuple[MemoryCutSessionStore, int, FakeDirector, CutPlanService]:
    store = MemoryCutSessionStore()
    s = store.create_session()
    director = FakeDirector(CutDirectorResult("生成完成", _plan()))
    svc = CutPlanService(
        store, director, retriever=FakePreflightRetriever(_TWO_DAYS), llm=llm,  # type: ignore[arg-type]
    )
    assert s.id is not None
    return store, s.id, director, svc


def _keys(result: CutDirectorResult) -> list[str]:
    assert result.pending is not None
    return [f.key for f in result.pending.fields]


def test_first_message_asks_everything_missing_on_one_card() -> None:
    llm = FakeLLM('{"date_from": "2026-04-25", "min_minutes": 3}')
    store, sid, director, svc = _card_service(llm)

    result = svc.handle(sid, "帮我剪一条vlog")

    assert director.calls == []  # never reached the (expensive) director
    assert llm.calls == []  # nothing to interpret, so nothing can be invented
    assert _keys(result) == ["date", "duration"]  # "vlog" settled the type and its order
    session = store.get_session(sid)
    assert session.status == "waiting_for_input"
    assert session.pending == result.pending
    msgs = store.get_messages(sid)
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[1].content == result.pending.question


def test_card_answer_reaches_director_with_all_fields() -> None:
    _, sid, director, svc = _card_service()
    assert _keys(svc.handle(sid, "帮我剪一条片子")) == ["date", "duration", "type", "order"]

    result = svc.handle(sid, "2026-04-26、2026-04-25；5 分钟；口播；顺序：按话题重排")

    assert result.pending is None
    req = director.calls[0][0]
    assert req.dates == ["2026-04-25", "2026-04-26"]
    assert req.target_min_s == 300.0
    assert req.video_type == "talking"
    # The original request reaches the director together with the answers.
    assert director.calls[0][2] == "帮我剪一条片子\n2026-04-26、2026-04-25；5 分钟；口播；顺序：按话题重排"


def test_order_stated_up_front_is_not_asked_again() -> None:
    _, sid, director, svc = _card_service()
    assert _keys(svc.handle(sid, "口播，按顺序")) == ["date", "duration"]
    assert svc.handle(sid, "2026-04-25；5 分钟").pending is None
    assert director.calls[0][0].order == "strict"
    assert director.calls[0][2].startswith("口播，按顺序\n")


def test_order_stated_before_the_type_is_kept() -> None:
    _, sid, director, svc = _card_service()
    assert "order" not in _keys(svc.handle(sid, "按顺序剪一条片子"))
    assert svc.handle(sid, "2026-04-25；5 分钟；口播").pending is None
    assert director.calls[0][0].order == "strict"


def test_type_typed_on_the_card_then_shows_the_order_it_was_hiding() -> None:
    _, sid, director, svc = _card_service()
    svc.handle(sid, "帮我剪一条片子")

    assert _keys(svc.handle(sid, "2026-04-25；5 分钟；口播")) == ["order"]
    assert director.calls == []


def test_order_only_card_is_asked_once() -> None:
    _, sid, director, svc = _card_service()
    assert _keys(svc.handle(sid, "2026-04-25 剪 5 分钟口播")) == ["order"]
    assert svc.handle(sid, "随便").pending is None
    assert director.calls[0][0].order is None  # the type's default applies


def test_partial_answer_asks_only_the_rest_and_keeps_the_date() -> None:
    _, sid, director, svc = _card_service()
    svc.handle(sid, "帮我剪一条vlog")

    assert _keys(svc.handle(sid, "2026-04-25")) == ["duration"]
    assert director.calls == []

    assert svc.handle(sid, "时长不限").pending is None
    req = director.calls[0][0]
    assert req.date_from == "2026-04-25"
    assert req.duration_unlimited is True


def test_answer_that_settles_nothing_goes_ahead() -> None:
    _, sid, director, svc = _card_service()
    svc.handle(sid, "帮我剪一条vlog")

    result = svc.handle(sid, "随便")

    assert result.pending is None
    assert director.calls


def test_loose_phrases_are_interpreted_by_the_model() -> None:
    llm = FakeLLM(
        '{"date_from": "2026-04-25", "date_to": "2026-04-26", "min_minutes": 2, "max_minutes": 3}'
    )
    _, sid, director, svc = _card_service(llm)

    result = svc.handle(sid, "把上周末的剪成两三分钟长的vlog")

    assert result.pending is None
    req = director.calls[0][0]
    assert (req.date_from, req.date_to) == ("2026-04-25", "2026-04-26")
    assert (req.target_min_s, req.target_max_s) == (120.0, 180.0)


def test_refine_does_not_reopen_the_card() -> None:
    _, sid, director, svc = _card_service()
    svc.handle(sid, "帮我剪一条", RoughCutRequest(target_min_s=60, target_max_s=60))
    # The explicit request had no date or type, so the card was shown.
    svc.handle(sid, "随便")

    result = svc.handle(sid, "口播部分再紧凑一点")

    assert result.pending is None
    assert director.calls[-1][0].video_type is None  # not an explicit switch


def test_handle_skips_preflight_when_no_retriever_wired() -> None:
    # Backward-compat default: retriever=None means pre-flight is disabled,
    # matching every pre-existing CutPlanService(store, director) call site.
    store = MemoryCutSessionStore()
    s = store.create_session()
    director = FakeDirector(CutDirectorResult("ok", _plan()))
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    result = svc.handle(s.id, "帮我剪个 vlog")

    assert result.pending is None
    assert director.calls  # director was actually called


def test_handle_resumes_day_ask_user_via_resume_day() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    pending = PendingClarification(
        kind="day_ask_user", question="选哪条开场？", options=["A-0004", "A-0011"],
        resume_state={"day": "2026-04-25", "messages": [], "round_i": 0, "tool_call_id": "call-1"},
    )
    store.set_session_pending(s.id, pending)
    store.set_session_status(s.id, "waiting_for_input")
    store.append_message(s.id, ChatMessage(role="assistant", content="选哪条开场？"))
    resume_result = CutDirectorResult("好的", _plan())
    director = FakeDirector(CutDirectorResult("不应该被调用", None), resume_result=resume_result)
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    result = svc.handle(s.id, "A-0004")

    assert result is resume_result
    assert director.resume_calls[0][1] == pending.resume_state
    assert director.resume_calls[0][2] == "A-0004"
    session = store.get_session(s.id)
    assert session.status == "idle"
    assert session.pending is None
    msgs = store.get_messages(s.id)
    assert [m.role for m in msgs] == ["assistant", "user", "assistant"]
    assert msgs[1].content == "A-0004"
    assert msgs[2].content == "好的"


def test_handle_resumes_via_real_production_sequence() -> None:
    """Regression for the final-review Finding 1 (Critical): the resume gate
    must not depend on session.status.

    cut_routes.send_message persists the user message and flips status to
    "running" *synchronously*, before enqueueing the worker job — so by the
    time the worker calls handle(), status is already "running", not
    "waiting_for_input" (every other pause/resume test in this file sets
    status directly to "waiting_for_input" and so never exercises this path).
    Gating _resume on session.pending alone (not status) is what makes this
    work; and since the route already appended the user message, handle()
    must not duplicate it.
    """
    store = MemoryCutSessionStore()
    s = store.create_session()
    pending = PendingClarification(
        kind="day_ask_user", question="选哪条开场？", options=["A-0004", "A-0011"],
        resume_state={"day": "2026-04-25", "messages": [], "round_i": 0, "tool_call_id": "call-1"},
    )
    store.set_session_pending(s.id, pending)
    store.set_session_status(s.id, "waiting_for_input")
    store.append_message(s.id, ChatMessage(role="assistant", content="选哪条开场？"))

    # Mirror cut_routes.send_message exactly: append the user message via the
    # store, then flip status to "running" synchronously — BEFORE handle() runs.
    store.append_message(s.id, ChatMessage(role="user", content="A-0004", queued=True))
    store.set_session_status(s.id, "running")

    resume_result = CutDirectorResult("好的", _plan())
    director = FakeDirector(CutDirectorResult("不应该被调用", None), resume_result=resume_result)
    svc = CutPlanService(store, director)  # type: ignore[arg-type]

    result = svc.handle(s.id, "A-0004")

    assert result is resume_result
    assert director.calls == []  # generate() must NOT fire — this is a resume
    assert director.resume_calls  # resume_day fired instead
    assert director.resume_calls[0][1] == pending.resume_state
    assert director.resume_calls[0][2] == "A-0004"
    # The route already appended the user message — handle() must not duplicate it.
    msgs = store.get_messages(s.id)
    assert [m.role for m in msgs] == ["assistant", "user", "assistant"]
    assert msgs[1].content == "A-0004"
    session = store.get_session(s.id)
    assert session.status == "idle"
    assert session.pending is None


def test_resumes_a_pause_saved_by_the_old_one_question_flow() -> None:
    store, sid, director, svc = _card_service()
    store.set_session_pending(sid, PendingClarification(kind="preflight_date", question="日期？"))

    result = svc.handle(sid, "2026-04-25 10 分钟 vlog")

    assert result.pending is None
    assert director.calls[0][0].date_from == "2026-04-25"


class FakeEffects:
    def __init__(self, store: MemoryCutSessionStore) -> None:
        self.store = store
        self.plans: list[CutPlan] = []
        self.status: str | None = None

    def update(self, session_id: int, plan: CutPlan, on_step: Any) -> None:
        self.plans.append(plan)
        self.status = self.store.get_session(session_id).status
        on_step("1/2", False)
        on_step("done\n00:05 x", True)


def test_effects_run_on_the_finished_plan_before_the_turn_ends() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    plan = CutPlan(shots=[Shot(clip_id=1, roll="a", in_s=0, out_s=5)])
    effects = FakeEffects(store)
    CutPlanService(store, FakeDirector(CutDirectorResult("好了", plan)), effects=effects).handle(s.id, "剪一条")

    assert effects.plans == [plan] and effects.status == "running"
    assert [e.text for e in store.get_events(s.id)][-1] == "done\n00:05 x"
    assert store.get_session(s.id).status == "idle"


def test_no_plan_means_no_effects() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    effects = FakeEffects(store)
    CutPlanService(store, FakeDirector(CutDirectorResult("没有素材", None)), effects=effects).handle(s.id, "剪一条")
    assert effects.plans == []


def test_a_finished_cut_goes_straight_to_the_chosen_library() -> None:
    from types import SimpleNamespace

    from cutfinder.domain.models import FcpTarget
    from cutfinder.pipeline.cut_export import ExportError, SentCut

    store = MemoryCutSessionStore()
    sent: list[int] = []

    def send(session_id: int) -> SentCut:
        sent.append(session_id)
        if len(sent) == 2:
            raise ExportError(409, "Final Cut Pro 没有导入")
        return SentCut("周末 1", 2, ["少了音效"], ["插件"])

    service = CutPlanService(store, FakeDirector(CutDirectorResult("好", _plan())), exporter=SimpleNamespace(send=send))  # type: ignore[arg-type]
    sid = store.create_session().id
    assert sid is not None
    service.handle(sid, "剪一条")
    assert sent == []                 # nothing chosen: it stays a shot list
    store.set_target(sid, FcpTarget(library="/x/a.fcpbundle", event="事件"))
    service.handle(sid, "再剪一条")
    text = store.get_messages(sid)[-1].content
    assert "事件“事件”里的新项目“周末 1”" in text and "少了音效" in text and "插件" in text
    service.handle(sid, "再剪一条")
    assert store.get_messages(sid)[-1].content == "Final Cut Pro 没有导入"
    session = store.get_session(sid)
    assert session is not None and session.status == "idle"


def test_a_conversation_with_a_project_talks_to_the_assistant() -> None:
    from types import SimpleNamespace

    from cutfinder.domain.models import FcpTarget

    store = MemoryCutSessionStore()
    asked: list[str] = []
    question = PendingClarification(kind="assist_ask", question="想改哪一段？", resume_state={"text": "加个特效"})

    def handle(session_id: int, text: str, on_step: Any, pictures: Any = None) -> Any:
        asked.append(text)
        on_step("正在读取…")
        return question if text == "加个特效" else "加好了"

    assist = SimpleNamespace(handle=handle, answered=lambda sid, pending, text: f"{pending.resume_state['text']} {text}",
                             is_effect_sound=lambda text: "乌云" in text, set_effect_sound=lambda text: "好，以后都用它")
    director = FakeDirector(CutDirectorResult("好", _plan()))
    service = CutPlanService(store, director, assist=assist)  # type: ignore[arg-type]
    sid = store.create_session().id
    assert sid is not None
    store.set_target(sid, FcpTarget(library="/x/a.fcpbundle", event="事件"))
    service.handle(sid, "剪一条")
    assert asked == [] and len(director.calls) == 1        # no project yet: the director makes the cut
    service.handle(sid, "以后乌云都用偷袭的声音")              # needs neither a project nor the director
    assert asked == [] and len(director.calls) == 1 and store.get_messages(sid)[-1].content == "好，以后都用它"
    store.set_target(sid, FcpTarget(library="/x/a.fcpbundle", event="事件", project="项目"))

    service.handle(sid, "加个特效")
    session = store.get_session(sid)
    assert session is not None and session.status == "waiting_for_input"
    service.handle(sid, "1:30")
    assert asked == ["加个特效", "加个特效 1:30"]
    assert [m.content for m in store.get_messages(sid)][-3:] == ["想改哪一段？", "1:30", "加好了"]
    session = store.get_session(sid)
    assert session is not None and session.status == "idle" and session.pending is None
    assert [e.text for e in store.get_events(sid)].count("正在读取…") == 2

    service.handle(sid, "重新生成粗剪：短一点")
    assert len(director.calls) == 2
