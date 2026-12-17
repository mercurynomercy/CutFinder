"""Messages sent while a rough-cut turn is still running: queued, not interleaved."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.api.cut_routes import _build_router
from cutfinder.cutplan.director import CutDirectorResult
from cutfinder.domain.models import CutEvent, PendingClarification
from cutfinder.pipeline.cutplan_service import CutPlanService


class _Queue:
    def __init__(self) -> None:
        self.jobs: list[tuple[int, str, Any]] = []

    async def enqueue_cutplan(self, session_id: int, text: str, request: Any = None) -> int:
        self.jobs.append((session_id, text, request))
        return len(self.jobs)


class _Director:
    """Each turn runs the next scripted hook (e.g. "the user types now")."""

    def __init__(self) -> None:
        self.hooks: list[Any] = []
        self.histories: list[list[str]] = []
        self.texts: list[str] = []

    def generate(self, request: Any, history: list[Any], user_text: str, **kw: Any) -> CutDirectorResult:
        self.texts.append(user_text)
        self.histories.append([m.content for m in history])
        result = self.hooks.pop(0)(kw) if self.hooks else None
        return result or CutDirectorResult(f"reply {len(self.texts)}", None)

    def resume_day(self, request: Any, state: Any, user_text: str, **kw: Any) -> CutDirectorResult:
        self.texts.append(user_text)
        return CutDirectorResult("resumed", None)


class _Rig:
    def __init__(self) -> None:
        self.store = MemoryCutSessionStore()
        self.queue = _Queue()
        self.director = _Director()
        self.service = CutPlanService(self.store, self.director)
        app = FastAPI()
        app.include_router(_build_router(SimpleNamespace(cut_store=self.store, worker_queue=self.queue)))
        self.client = TestClient(app)
        self.sid = self.store.create_session().id

    def send(self, text: str) -> None:
        assert self.client.post(f"/api/cut/sessions/{self.sid}/messages", json={"text": text}).status_code == 200

    def work(self) -> None:
        """Run the oldest queued job, as the worker would."""
        self.service.handle(*self.queue.jobs.pop(0))

    def view(self) -> dict[str, Any]:
        return self.client.get(f"/api/cut/sessions/{self.sid}").json()

    def chat(self) -> list[tuple[str, bool]]:
        return [(m["content"], m["queued"]) for m in self.view()["messages"]]

    @property
    def status(self) -> str:
        return self.view()["session"]["status"]


def test_mid_turn_message_is_queued_and_the_trace_stays_with_the_running_turn() -> None:
    rig = _Rig()
    seen: dict[str, Any] = {}

    def first(kw: Any) -> None:
        rig.send("second")
        kw["on_event"](CutEvent(kind="step", text="still turn one"))
        seen["chat"] = rig.chat()

    rig.director.hooks = [first]
    rig.send("first")
    rig.work()

    assert seen["chat"] == [("first", False), ("second", True)]
    assert [e["turn"] for e in rig.view()["events"]] == [1]
    assert rig.status == "running"  # "second" is still waiting
    assert rig.chat() == [("first", False), ("reply 1", False), ("second", True)]


def test_several_queued_messages_run_in_order_each_stored_once() -> None:
    rig = _Rig()
    rig.director.hooks = [lambda kw: (rig.send("two"), rig.send("two")) and None]
    rig.send("one")
    rig.work()
    rig.work()
    assert rig.status == "running"
    rig.work()

    assert rig.status == "idle"
    assert rig.chat() == [(t, False) for t in ("one", "reply 1", "two", "reply 2", "two", "reply 3")]
    assert rig.director.histories == [[], ["one", "reply 1"], ["one", "reply 1", "two", "reply 2"]]


def test_running_turn_history_excludes_later_messages() -> None:
    rig = _Rig()
    rig.send("one")
    rig.send("two")
    rig.work()
    assert rig.director.histories == [[]]
    assert rig.director.texts == ["one"]


def test_message_sent_before_a_question_does_not_answer_it() -> None:
    rig = _Rig()

    def ask(kw: Any) -> CutDirectorResult:
        rig.send("also this")
        return CutDirectorResult("which one?", None, pending=PendingClarification(
            kind="day", question="which one?", resume_state={}))

    rig.director.hooks = [ask]
    rig.send("one")
    rig.work()
    rig.work()  # the job for "also this"

    assert rig.status == "waiting_for_input"
    assert rig.chat() == [("one", False), ("which one?", False), ("also this", True)]
    assert rig.director.texts == ["one"]

    rig.send("the first")
    rig.work()

    assert rig.director.texts == ["one", "the first", "also this"]
    assert rig.status == "idle"
    assert [c for c, q in rig.chat() if not q] == [
        "one", "which one?", "the first", "resumed", "also this", "reply 3"]


def test_failed_turn_stays_running_while_messages_wait() -> None:
    rig = _Rig()

    def boom(kw: Any) -> None:
        rig.send("two")
        raise RuntimeError("boom")

    rig.director.hooks = [boom]
    rig.send("one")
    try:
        rig.work()
    except RuntimeError:
        pass
    assert rig.status == "running"
    rig.work()
    assert rig.status == "idle"


def test_restart_releases_queued_messages_with_a_note() -> None:
    rig = _Rig()
    rig.send("one")
    rig.send("two")

    rig.store.reset_interrupted_sessions("not processed, send again")

    assert rig.status == "idle"
    assert rig.chat() == [("one", False), ("two", False), ("not processed, send again", False)]
