"""The persisted generation trace (cut_events): store + service wiring.

Before this, the director's steps only lived in an in-memory "latest progress"
string that the UI sampled every 1.5 s, so fast steps were missed and the whole
trace vanished on session switch or restart.
"""

from __future__ import annotations

from typing import Any

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.domain.models import ChatMessage, CutEvent, CutPlan, RoughCutRequest


def test_store_events_persist_per_turn_and_survive_a_new_store() -> None:
    import sqlite3

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    from cutfinder.adapters.sqlite_cutplan import SqliteCutSessionStore

    store = SqliteCutSessionStore(conn)
    s = store.create_session()
    store.append_message(s.id, ChatMessage(role="user", content="剪一条"))
    a = store.append_event(s.id, CutEvent(kind="step", text="正在检索素材…"))
    store.append_event(s.id, CutEvent(kind="step", text="正在检索素材…"))  # repeat → dropped
    store.append_message(s.id, ChatMessage(role="assistant", content="好"))
    store.append_message(s.id, ChatMessage(role="user", content="再剪短点"))
    b = store.append_event(s.id, CutEvent(kind="day_start", day="2026-04-25", text="第 1/1 天", data={"clips": 3}))

    # A restart builds a fresh store over the same DB; the trace is still there.
    reopened = SqliteCutSessionStore(conn)
    events = reopened.get_events(s.id)
    assert [(e.turn, e.kind, e.text) for e in events] == [
        (1, "step", "正在检索素材…"), (2, "day_start", "第 1/1 天"),
    ]
    assert events[1].data == {"clips": 3} and events[1].day == "2026-04-25"
    assert events[0].created_at
    assert [e.id for e in reopened.get_events(s.id, after=a.id)] == [b.id]

    reopened.delete_session(s.id)
    assert reopened.get_events(s.id) == []


def test_service_persists_every_director_event() -> None:
    from cutfinder.cutplan.director import CutDirectorResult
    from cutfinder.pipeline.cutplan_service import CutPlanService

    class _Director:
        def generate(self, request: Any, history: Any, user_text: str, **kw: Any) -> CutDirectorResult:
            for i in range(5):  # fast steps a 1.5 s poll would have missed
                kw["on_event"](CutEvent(kind="step", text=f"步骤 {i}"))
            return CutDirectorResult("好了", CutPlan())

    store = MemoryCutSessionStore()
    s = store.create_session()
    CutPlanService(store, _Director()).handle(s.id, "剪一条", RoughCutRequest(date_from="2026-04-25"))  # type: ignore[arg-type]

    assert [e.text for e in store.get_events(s.id)] == [f"步骤 {i}" for i in range(5)]
