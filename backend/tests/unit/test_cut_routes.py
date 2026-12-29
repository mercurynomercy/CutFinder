"""Tests for the rough-cut director routes (api/cut_routes.py)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.domain.models import ChatMessage, CutPlan, Shot


class _FakeQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def enqueue_cutplan(
        self, session_id: int, text: str, request: Any = None, job_id: int | None = None,
    ) -> int:
        self.calls.append((session_id, text, request))
        return 42


def _client(store: Any, queue: Any = None) -> TestClient:
    from cutfinder.api.cut_routes import _build_router

    ctx = SimpleNamespace(cut_store=store, worker_queue=queue or _FakeQueue())
    app = FastAPI()
    app.include_router(_build_router(ctx))
    return TestClient(app, raise_server_exceptions=False)


def test_create_and_list_sessions() -> None:
    store = MemoryCutSessionStore()
    client = _client(store)

    resp = client.post("/api/cut/sessions", json={"title": "周末"})
    assert resp.status_code == 200
    sid = resp.json()["id"]

    listed = client.get("/api/cut/sessions").json()["sessions"]
    assert [s["id"] for s in listed] == [sid]
    assert listed[0]["title"] == "周末"


def test_get_session_returns_messages_and_plan() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    store.append_message(s.id, ChatMessage(role="user", content="剪一条"))
    store.append_message(s.id, ChatMessage(role="assistant", content="好"))
    store.save_plan(s.id, CutPlan(
        shots=[Shot(clip_id=1, roll="a", in_s=0, out_s=12, chapter="开场", clip_label="A-0001.mov")],
        chapters=["开场"], total_s=12.0,
    ))
    client = _client(store)

    body = client.get(f"/api/cut/sessions/{s.id}").json()
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["plan"]["total_s"] == 12.0
    assert "## 开场" in body["plan"]["markdown"]


def test_get_session_includes_day_progress_fields() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    store.set_session_day_progress(s.id, 2, 5)
    client = _client(store)

    body = client.get(f"/api/cut/sessions/{s.id}").json()
    assert body["session"]["day_index"] == 2
    assert body["session"]["day_total"] == 5


def test_get_session_404() -> None:
    client = _client(MemoryCutSessionStore())
    assert client.get("/api/cut/sessions/999").status_code == 404


def test_send_message_enqueues_with_request() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    queue = _FakeQueue()
    client = _client(store, queue)

    resp = client.post(
        f"/api/cut/sessions/{s.id}/messages",
        json={
            "text": "剪 15-20 分钟",
            "request": {"date_from": "2026-04-25", "date_to": "2026-05-11",
                        "target_min_s": 900, "target_max_s": 1200, "style_notes": "轻快"},
        },
    )
    assert resp.status_code == 200
    assert resp.json()["job_id"] == 42
    sid, text, req = queue.calls[0]
    assert sid == s.id and text == "剪 15-20 分钟"
    assert req.date_from == "2026-04-25" and req.target_max_s == 1200

    # The user message + running status are persisted synchronously, so a
    # reopen/restart before the worker finishes still shows the message.
    msgs = store.get_messages(s.id)
    assert [m.role for m in msgs] == ["user"]
    assert msgs[0].content == "剪 15-20 分钟"
    assert store.get_session(s.id).status == "running"


def test_send_message_404_unknown_session() -> None:
    client = _client(MemoryCutSessionStore())
    resp = client.post("/api/cut/sessions/999/messages", json={"text": "hi"})
    assert resp.status_code == 404


def test_send_message_422_empty_text() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    resp = _client(store).post(f"/api/cut/sessions/{s.id}/messages", json={"text": ""})
    assert resp.status_code == 422


def test_delete_session() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    store.append_message(s.id, ChatMessage(role="user", content="x"))
    client = _client(store)

    resp = client.delete(f"/api/cut/sessions/{s.id}")
    assert resp.status_code == 200
    assert store.get_session(s.id) is None
    # Deleting again → 404.
    assert client.delete(f"/api/cut/sessions/{s.id}").status_code == 404


def test_get_plan_endpoint() -> None:
    store = MemoryCutSessionStore()
    s = store.create_session()
    client = _client(store)
    # No plan yet.
    assert client.get(f"/api/cut/sessions/{s.id}/plan").json()["plan"] is None
    store.save_plan(s.id, CutPlan(total_s=5.0))
    assert client.get(f"/api/cut/sessions/{s.id}/plan").json()["plan"]["total_s"] == 5.0


def test_503_when_store_unavailable() -> None:
    client = _client(store=None)
    assert client.get("/api/cut/sessions").status_code == 503


def test_get_session_includes_pending_question() -> None:
    from cutfinder.domain.models import PendingClarification

    store = MemoryCutSessionStore()
    s = store.create_session()
    store.set_session_pending(
        s.id,
        PendingClarification(
            kind="preflight_date", question="请指定日期范围",
            options=["2026-04-25", "2026-04-26"],
            resume_state={"secret": "should not reach the client"},
        ),
    )
    store.set_session_status(s.id, "waiting_for_input")
    client = _client(store)

    body = client.get(f"/api/cut/sessions/{s.id}").json()
    assert body["session"]["status"] == "waiting_for_input"
    assert body["session"]["pending"] == {
        "kind": "preflight_date",
        "question": "请指定日期范围",
        "options": ["2026-04-25", "2026-04-26"],
        "fields": [],
        "edits": [],
    }
    assert "resume_state" not in body["session"]["pending"]
    assert "secret" not in str(body["session"]["pending"])


def test_sent_cut_carries_the_effects(tmp_path: Any, monkeypatch: Any) -> None:
    import xml.etree.ElementTree as ET

    from cutfinder.adapters.ffmpeg_probe import FfmpegProbe
    from cutfinder.api.cut_routes import _build_router
    from cutfinder.cutplan.fcpxml import EffectClip

    for name in ("a.mov", "fx.mov", "hit.caf"):
        (tmp_path / name).write_bytes(b"x")
    video = {"codec_type": "video", "width": 1920, "height": 1080, "duration": "10",
             "r_frame_rate": "30/1", "avg_frame_rate": "30/1"}
    audio = {"codec_type": "audio", "channels": 2, "sample_rate": "48000", "duration": "1"}
    monkeypatch.setattr(FfmpegProbe, "probe_json",
                        lambda self, path: {"streams": [audio if path.suffix == ".caf" else video]})
    effect = EffectClip(0, 1.0, 1.0, str(tmp_path / "fx.mov"), [], [(str(tmp_path / "hit.caf"), 0.0, -6)])
    exported: list[Any] = []
    service = SimpleNamespace(for_export=lambda sid, plan: ([effect], ["note"]), mark_exported=exported.append)
    store = MemoryCutSessionStore()
    s = store.create_session()
    store.save_plan(s.id, CutPlan(shots=[Shot(clip_id=1, roll="a", in_s=0, out_s=5, clip_path=str(tmp_path / "a.mov"))]))
    app = FastAPI()
    documents: list[ET.Element] = []

    def send(document: ET.Element, library: Any, workdir: Any) -> ET.Element:
        documents.append(document)
        return document

    app.include_router(_build_router(SimpleNamespace(
        cut_store=store, worker_queue=None, effects=service, fcp=SimpleNamespace(send=send))))
    client = TestClient(app)
    client.put(f"/api/cut/sessions/{s.id}/target", json={"library": "/x/a.fcpbundle", "event": "事件", "project": ""})

    sent = client.post(f"/api/cut/sessions/{s.id}/send").json()
    assert (sent["effects"], sent["notes"]) == (1, ["note"])
    xml = ET.tostring(documents[0], encoding="unicode")
    assert 'lane="2"' in xml and 'audioRole="effects"' in xml and (tmp_path / "a.mov").as_uri() in xml
    assert exported == [[effect]]


def test_send_adds_the_cut_to_the_chosen_library(tmp_path: Any, monkeypatch: Any) -> None:
    import xml.etree.ElementTree as ET
    from pathlib import Path

    from cutfinder.adapters.ffmpeg_probe import FfmpegProbe
    from cutfinder.api.cut_routes import _build_router
    from cutfinder.ports.fcp import FcpError

    (tmp_path / "a.mov").write_bytes(b"x")
    monkeypatch.setattr(FfmpegProbe, "probe_json", lambda self, path: {"streams": [
        {"codec_type": "video", "width": 1920, "height": 1080, "duration": "10",
         "r_frame_rate": "30/1", "avg_frame_rate": "30/1"}]})

    class FakeFcp:
        def send(self, document: ET.Element, library: Path, workdir: Path) -> ET.Element:
            if library.name == "bad.fcpbundle":
                raise FcpError("没有导入")
            arrived = ET.fromstring(ET.tostring(document))
            clip = arrived.find(".//spine/asset-clip")
            assert clip is not None
            clip.remove(clip.find("chapter-marker"))  # type: ignore[arg-type]
            return arrived

    store = MemoryCutSessionStore()
    s = store.create_session("周末")
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(cut_store=store, worker_queue=None, fcp=FakeFcp())))
    client = TestClient(app)
    url = f"/api/cut/sessions/{s.id}"
    assert client.get(url).json()["target"] is None
    assert client.post(url + "/send").status_code == 409  # nowhere to send it

    target = {"library": "/x/trial.fcpbundle", "event": "事件", "project": ""}
    assert client.put(url + "/target", json=target).json() == target
    assert client.post(url + "/send").status_code == 404  # no plan yet
    store.save_plan(s.id, CutPlan(shots=[
        Shot(clip_id=1, roll="a", in_s=0, out_s=2, chapter="第一章", clip_path=str(tmp_path / "a.mov"))]))
    sent = client.post(url + "/send").json()
    assert sent["project"].startswith("周末 ") and sent["lost"] == ["第一章"] and sent["effects"] == 0
    assert client.get(url).json()["target"] == {**target, "project": sent["project"]}  # it goes on from there

    client.put(url + "/target", json={**target, "library": "/x/bad.fcpbundle"})
    failed = client.post(url + "/send")
    assert failed.status_code == 409 and failed.json()["detail"] == "没有导入"
    store.delete_session(s.id)
    assert store.get_target(s.id) is None


def test_sending_names_every_missing_file(tmp_path: Any) -> None:
    from cutfinder.api.cut_routes import _build_router
    from cutfinder.domain.models import FcpTarget

    store = MemoryCutSessionStore()
    s = store.create_session()
    store.save_plan(s.id, CutPlan(shots=[
        Shot(clip_id=1, roll="a", in_s=0, out_s=2, clip_path=str(tmp_path / "gone.mov")),
        Shot(clip_id=2, roll="b", in_s=0, out_s=2),
    ]))
    store.set_target(s.id, FcpTarget(library="/x/a.fcpbundle", event="事件", project=""))
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(cut_store=store, worker_queue=None, fcp=object())))
    resp = TestClient(app).post(f"/api/cut/sessions/{s.id}/send")
    assert resp.status_code == 409
    assert "gone.mov" in resp.json()["detail"] and "clip 2" in resp.json()["detail"]


def test_get_session_returns_events_and_only_newer_ones_after() -> None:
    from cutfinder.domain.models import CutEvent

    store = MemoryCutSessionStore()
    s = store.create_session()
    store.append_message(s.id, ChatMessage(role="user", content="剪一条"))
    a = store.append_event(s.id, CutEvent(kind="step", text="正在检索素材…"))
    store.append_event(s.id, CutEvent(kind="day_done", day="2026-04-25", text="完成", data={"shots": 3}))
    client = _client(store)

    events = client.get(f"/api/cut/sessions/{s.id}").json()["events"]
    assert [(e["turn"], e["kind"], e["day"], e["data"]) for e in events] == [
        (1, "step", "", {}), (1, "day_done", "2026-04-25", {"shots": 3}),
    ]
    assert events[0]["created_at"]

    newer = client.get(f"/api/cut/sessions/{s.id}?events_after={a.id}").json()["events"]
    assert [e["kind"] for e in newer] == ["day_done"]


def test_plan_payload_carries_day_notes() -> None:
    from cutfinder.domain.models import DayNote

    store = MemoryCutSessionStore()
    s = store.create_session()
    store.save_plan(s.id, CutPlan(
        shots=[Shot(clip_id=1, roll="a", in_s=0, out_s=12, chapter="2026-04-25")],
        day_notes=[DayNote(date="2026-04-25", text="结构", todo=["补拍"], revised=True)],
    ))
    client = _client(store)

    plan = client.get(f"/api/cut/sessions/{s.id}").json()["plan"]
    assert plan["day_notes"] == [{"date": "2026-04-25", "text": "结构", "todo": ["补拍"], "revised": True, "clips": []}]


def test_pictures_are_kept_with_the_conversation(tmp_path: Any) -> None:
    import base64
    import io
    from pathlib import Path

    from PIL import Image

    from cutfinder.api.cut_routes import _build_router

    buffer = io.BytesIO()
    Image.new("RGBA", (2000, 500), "red").save(buffer, "PNG")
    picture = base64.b64encode(buffer.getvalue()).decode()
    store = MemoryCutSessionStore()
    s = store.create_session()
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(cut_store=store, worker_queue=_FakeQueue(), library_path=str(tmp_path))))
    client, url = TestClient(app), f"/api/cut/sessions/{s.id}"
    assert client.post(url + "/messages", json={"text": ""}).status_code == 422
    assert client.post(url + "/messages", json={"text": "x", "images": ["bm90IGEgcGljdHVyZQ=="]}).status_code == 422
    assert client.get(url).json()["messages"] == []
    assert client.post(url + "/messages", json={"images": [picture]}).status_code == 200
    (kept,) = client.get(url).json()["messages"][0]["images"]
    with Image.open(kept) as im:
        assert im.size == (1600, 400) and Path(kept).is_relative_to(tmp_path / ".cutfinder")
    store.start_message(s.id, "")
    assert store.get_messages(s.id)[0].images == [kept]            # still there when its turn starts
    client.delete(url)
    assert not Path(kept).exists()


def test_a_cut_can_be_played_before_it_is_made(tmp_path: Any, monkeypatch: Any) -> None:
    from cutfinder.api import cut_routes
    from cutfinder.domain.models import CutSide, PendingClarification, TimelineEdit

    (tmp_path / "a.mov").write_bytes(b"x")
    side = CutSide(path=str(tmp_path / "a.mov"), start_s=1, end_s=3)
    store = MemoryCutSessionStore()
    s = store.create_session()
    store.set_session_pending(s.id, PendingClarification(kind="assist_cuts", question="准备改 2 处", edits=[
        TimelineEdit(op="delete", start_s=1, end_s=2, sides=[side, side]), TimelineEdit(op="split", start_s=4, end_s=4)]))
    made = []
    monkeypatch.setattr(cut_routes.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(cut_routes, "render_join", lambda sides, out: made.append((sides, out)))
    client = _client(store)
    assert len(client.get(f"/api/cut/sessions/{s.id}").json()["session"]["pending"]["edits"]) == 2
    path = client.post(f"/api/cut/sessions/{s.id}/cuts/0/preview").json()["path"]
    assert made[0][0] == [side, side] and str(made[0][1]) == path
    assert [client.post(f"/api/cut/sessions/{s.id}/cuts/{n}/preview").status_code for n in (1, 2)] == [409, 404]
