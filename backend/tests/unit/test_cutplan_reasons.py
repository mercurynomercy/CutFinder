"""Why narration was left out: asked clip by clip once the cut is final."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.cutplan.director import CutDirectorResult
from cutfinder.cutplan.reasons import Spoken, read_reasons, reasons_prompt
from cutfinder.domain.models import ChatMessage, ClipBrief, ClipDetail, CutPlan, DayNote, Segment, Shot
from cutfinder.pipeline.cutplan_service import CutPlanService
from cutfinder.pipeline.unused_service import UnusedService

DAY = "2026-04-25"
SOUP, QUEUE = "这家店的拉面汤头很浓很香" * 6, "排队排了一个小时才进来坐下" * 6


def _clip(cid: int, name: str, minute: int, *said: str) -> ClipDetail:
    return ClipDetail(
        clip_id=cid, roll="a", duration_s=60.0, capture_time=f"{DAY}T09:{minute:02d}:00", library_path=f"/lib/{name}.MP4",
        segments=[Segment(start_s=10 * i, end_s=10 * i + 9, text=text) for i, text in enumerate(said)])


CLIPS = [_clip(5, "A-0001", 1, "留用的第一句", "没有用上的第二句"), _clip(7, "A-0002", 2, SOUP), _clip(9, "A-0003", 3, "嗯"),
         _clip(12, "A-0004", 4, QUEUE), _clip(15, "A-0005", 5)]


class _Retriever:
    def search_footage(self, **_kw: Any) -> list[ClipBrief]:
        return [ClipBrief(clip_id=c.clip_id, roll="a", capture_time=c.capture_time, duration_s=60.0) for c in CLIPS]

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        return next((c for c in CLIPS if c.clip_id == clip_id), None)


class _Model:
    """Answers with the next of *replies*: clips as the model would write them, or an error."""

    def __init__(self, *replies: list[dict[str, Any]] | Exception) -> None:
        self.replies = list(replies)
        self.asked: list[str] = []

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.asked.append(messages[1]["content"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return json.dumps({"clips": reply}, ensure_ascii=False)


def _soup(**kw: Any) -> dict[str, Any]:
    return {"clip": "A-0002", "says": "夸汤头", "kind": "repeat", "same_as": ["A-0001"], "reason": "和 A-0001 一样夸汤头", **kw}


_WAIT = {"clip": "A-0004", "says": "排队", "kind": "pacing", "reason": "只说排了一个小时", "look": True}


def _service(model: _Model, note: DayNote | None = None) -> tuple[UnusedService, MemoryCutSessionStore, int]:
    store = MemoryCutSessionStore()
    sid = store.create_session().id
    assert sid is not None
    shot = Shot(clip_id=5, roll="a", in_s=0, out_s=9, chapter=DAY, clip_date=DAY)
    store.save_plan(sid, CutPlan(shots=[shot], chapters=[DAY], total_s=9, day_notes=[note] if note else []))
    return UnusedService(store, _Retriever(), llm=model), store, sid  # type: ignore[arg-type]


def test_every_clip_gets_a_reason_of_its_own() -> None:
    model = _Model([_soup(), _WAIT])
    service, store, sid = _service(model, DayNote(date=DAY, text="结构", todo=["补拍"]))
    before = store.get_latest_plan(sid)
    steps: list[str] = []
    service.write_reasons(sid, steps.append)

    # The model gets all that is said in the unused clips, and of a kept one only what is used.
    assert len(model.asked) == 1 and SOUP in model.asked[0] and "留用的第一句" in model.asked[0]
    assert "没有用上的第二句" not in model.asked[0] and "A-0003" not in model.asked[0]
    assert steps and DAY in steps[0]
    plan = store.get_latest_plan(sid)
    assert before is not None and plan is not None and plan.shots == before.shots
    assert (plan.day_notes[0].text, plan.day_notes[0].todo) == ("结构", ["补拍"])

    [day] = service.days(sid)
    clips = {c.name: c for c in day.clips}
    assert day.missing == 0 and not day.later
    soup = clips["A-0002"]
    assert (soup.kind, soup.reason, soup.says, soup.group) == ("repeat", "和 A-0001 一样夸汤头", "夸汤头", "other")
    assert [(s.name, s.path, s.start_s) for s in soup.same_as] == [("A-0001", "/lib/A-0001.MP4", 0)] and not soup.doubtful
    assert clips["A-0004"].group == "look"
    assert (clips["A-0003"].kind, clips["A-0003"].reason, clips["A-0003"].group) == ("silent", "几乎没说话。", "silent")
    assert clips["A-0005"].reason == "没有识别到台词。"

    service.write_reasons(sid, steps.append)         # nothing is missing any more
    assert len(model.asked) == 1


def test_a_clip_the_model_skips_is_asked_about_once_more() -> None:
    model = _Model([_soup()], [])
    service, _, sid = _service(model)
    service.write_reasons(sid, lambda _t: None, later=True)
    assert len(model.asked) == 2 and SOUP not in model.asked[1] and QUEUE in model.asked[1]
    [day] = service.days(sid)
    assert day.missing == 1 and day.later
    assert next(c for c in day.clips if c.name == "A-0004").reason == ""


def test_a_reason_that_does_not_fit_is_marked() -> None:
    for wrong in ({"same_as": []}, {"same_as": ["A-0004"]}, {"kind": "silent"}, {"kind": "other", "reason": "无实质台词"},
                  {"kind": "other", "reason": "A-0004 说得更完整"}):
        service, _, sid = _service(_Model([_soup(**wrong), _WAIT]))
        service.write_reasons(sid, lambda _t: None)
        soup = next(c for c in service.days(sid)[0].clips if c.name == "A-0002")
        assert soup.doubtful and soup.group == "look", wrong


def test_reasons_refer_to_clips_by_id() -> None:
    unused = [Spoken(7, "A-0002", SOUP)]
    data = {"clips": ["?", {"clip": "[A-0002]", "reason": "和 A-0001 重复，不是 A-9999", "kind": "?", "same_as": "A-0001"},
                      {"clip": "A-0002", "reason": "第二次"}, {"clip": "A-0001", "reason": "没有问它"}]}
    [reason] = read_reasons(data, unused, {"A-0001": 5, "A-0002": 7})
    assert (reason.clip_id, reason.reason, reason.kind, reason.same_as) == (7, "和 #5 重复，不是 A-9999", "other", [])
    assert read_reasons(None, unused, {}) == [] and read_reasons({"clips": None}, unused, {}) == []


def test_length_is_only_a_reason_when_there_is_a_target() -> None:
    free = reasons_prompt([], [], None, "zh")[0]["content"]
    limited = reasons_prompt([], [], (120, 180), "en")[0]["content"]
    assert "成片时长不限" in free and "2.0–3.0 minutes" in limited


class _Director:
    def generate(self, *_a: Any, **_kw: Any) -> CutDirectorResult:
        shot = Shot(clip_id=5, roll="a", in_s=0, out_s=9, chapter=DAY, clip_date=DAY)
        return CutDirectorResult("好", CutPlan(shots=[shot], chapters=[DAY], total_s=9))


def test_a_new_cut_is_finished_even_without_reasons() -> None:
    for model, missing in ((_Model([_soup(), _WAIT]), 0), (_Model(RuntimeError("offline")), 2)):
        unused, store, sid = _service(model)
        CutPlanService(store, _Director(), unused=unused).handle(sid, "重新剪一版")  # type: ignore[arg-type]
        session = store.get_session(sid)
        assert session is not None and session.status == "idle" and not session.progress
        assert unused.days(sid)[0].missing == missing
        assert [m.content for m in store.get_messages(sid)] == ["重新剪一版", "好"]


def test_what_changed_meanwhile_is_not_overwritten() -> None:
    model = _Model([_soup(), _WAIT])
    unused, store, sid = _service(model)
    answer = model.complete

    def add_back_first(messages: list[dict[str, Any]]) -> str:
        unused.set_added(sid, 7, True)
        return answer(messages)

    model.complete = add_back_first  # type: ignore[method-assign]
    unused.write_reasons(sid, lambda _t: None)
    plan = store.get_latest_plan(sid)
    assert plan is not None and plan.added == [7] and len(plan.day_notes[0].unused) == 4

    def cut_again_first(messages: list[dict[str, Any]]) -> str:
        store.save_plan(sid, other)
        return answer(messages)

    other = CutPlan(shots=[Shot(clip_id=7, roll="a", in_s=0, out_s=9, clip_date=DAY)], chapters=[DAY])
    unused, store, sid = _service(model := _Model([_soup(), _WAIT]))
    answer, model.complete = model.complete, cut_again_first  # type: ignore[method-assign]
    unused.write_reasons(sid, lambda _t: None)
    assert store.get_latest_plan(sid) == other


def test_a_waiting_message_goes_first() -> None:
    model = _Model([_soup(), _WAIT])
    unused, store, sid = _service(model)
    unused.write_reasons(sid, lambda _t: None, stop=lambda: True)
    assert not model.asked and unused.days(sid)[0].missing == 4
    store.append_message(sid, ChatMessage(role="user", content="再短一点", queued=True))
    CutPlanService(store, _Director(), unused=unused).write_reasons(sid)  # type: ignore[arg-type]
    session = store.get_session(sid)
    assert not model.asked and session is not None and session.status == "running"


def test_reasons_for_an_older_cut_are_written_on_request() -> None:
    model = _Model(RuntimeError("offline"), [_soup(), _WAIT])
    unused, store, sid = _service(model)
    service = CutPlanService(store, _Director(), unused=unused)  # type: ignore[arg-type]
    calls: list[Any] = []

    async def enqueue(session_id: int, text: str, *, action: str) -> int:
        calls.append((session_id, action))
        return 1

    from cutfinder.api.cut_routes import _build_router

    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(
        cut_store=store, unused=unused, worker_queue=SimpleNamespace(enqueue_cutplan=enqueue))))
    client, url = TestClient(app), f"/api/cut/sessions/{sid}/unused/reasons"
    assert client.post(url).json()["job_id"] == 1 and calls == [(sid, "write_reasons")]
    assert client.post(url).status_code == 409           # it is running now
    assert client.post("/api/cut/sessions/99/unused/reasons").status_code == 404

    service.write_reasons(sid)
    assert "offline" in store.get_messages(sid)[-1].content
    assert unused.days(sid)[0].missing == 2
    service.write_reasons(sid)
    session = store.get_session(sid)
    assert session is not None and session.status == "idle" and unused.days(sid)[0].missing == 0
    assert len(store.get_messages(sid)) == 1
    assert "unused" not in client.get(f"/api/cut/sessions/{sid}").json()["plan"]["day_notes"][0]


def test_the_app_can_tell_that_only_the_reasons_are_left() -> None:
    from cutfinder.api.cut_routes import _build_router

    seen: list[tuple[Any, Any]] = []

    class _Watched(_Model):
        def complete(self, messages: Any) -> str:
            session = client.get(f"/api/cut/sessions/{sid}").json()["session"]
            seen.append((session["reasons_done"], session["reasons_total"]))
            return super().complete(messages)

    unused, store, sid = _service(_Watched([_soup()], [_WAIT]))
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(cut_store=store, unused=unused)))
    client = TestClient(app)
    store.set_session_day_progress(sid, 5, 5)
    CutPlanService(store, _Director(), unused=unused).write_reasons(sid)  # type: ignore[arg-type]
    assert seen == [(2, 4), (3, 4)]                      # two clips are silent and need no model
    session = client.get(f"/api/cut/sessions/{sid}").json()["session"]
    assert session["reasons_total"] is None and session["reasons_done"] is None
