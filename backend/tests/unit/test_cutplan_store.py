"""Unit tests for SqliteCutSessionStore (in-memory) — sessions/messages/plans."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore, SqliteCutSessionStore
from cutfinder.adapters.sqlite_repo import open_catalog
from cutfinder.domain.models import ChatMessage, CutPlan, FcpTarget, Shot


def test_create_list_get_session() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session(title="周末 vlog")
    assert s.id is not None
    assert s.status == "idle"

    listed = store.list_sessions()
    assert [x.id for x in listed] == [s.id]
    assert store.get_session(s.id).title == "周末 vlog"
    assert store.get_session(9999) is None


def test_messages_roundtrip_and_order() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    store.append_message(s.id, ChatMessage(role="user", content="剪一条"))
    store.append_message(s.id, ChatMessage(role="assistant", content="好的"))
    msgs = store.get_messages(s.id)
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[0].content == "剪一条"


def test_save_and_get_latest_plan() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    p1 = CutPlan(shots=[Shot(clip_id=1, roll="a", in_s=0, out_s=10)], total_s=10.0)
    p2 = CutPlan(shots=[Shot(clip_id=2, roll="b", in_s=0, out_s=5)], total_s=5.0)
    store.save_plan(s.id, p1)
    store.save_plan(s.id, p2)
    latest = store.get_latest_plan(s.id)
    assert latest is not None
    assert latest.total_s == 5.0
    assert latest.shots[0].clip_id == 2


def test_delete_cascades_messages_and_plans() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    store.append_message(s.id, ChatMessage(role="user", content="x"))
    store.save_plan(s.id, CutPlan(total_s=1.0))

    store.delete_session(s.id)

    assert store.get_session(s.id) is None
    assert store.get_messages(s.id) == []
    assert store.get_latest_plan(s.id) is None


def test_reset_interrupted_sessions() -> None:
    store = MemoryCutSessionStore()
    a = store.create_session()
    b = store.create_session()
    store.set_session_status(a.id, "running")
    store.set_session_status(b.id, "idle")

    n = store.reset_interrupted_sessions()

    assert n == 1
    assert store.get_session(a.id).status == "idle"
    assert store.get_session(b.id).status == "idle"


def test_status_and_request_updates() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    store.set_session_status(s.id, "running")
    assert store.get_session(s.id).status == "running"
    store.set_session_request(s.id, '{"date_from":"2026-04-25"}')
    # request_json isn't surfaced on CutSession; just assert no error + still gettable.
    assert store.get_session(s.id) is not None


def test_threads_can_share_the_catalog(tmp_path: Path) -> None:
    """The app polls a session while the worker runs its turn, on one connection."""
    store = SqliteCutSessionStore(open_catalog(tmp_path / "c.sqlite"))
    sid = store.create_session("x").id
    assert sid is not None
    target = FcpTarget(library="/a.fcpbundle", event="e", project="p")
    store.set_target(sid, target)
    with ThreadPoolExecutor(3) as pool:
        assert all(found == target for found in pool.map(lambda _: store.get_target(sid), range(6000)))
