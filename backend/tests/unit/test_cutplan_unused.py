"""The narration a rough cut left out: names, the list, and adding clips back."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.cutplan.director import CutDirectorResult
from cutfinder.cutplan.refs import ClipRef, Refs
from cutfinder.cutplan.unused import noted_reason, speech_length
from cutfinder.domain.models import ClipBrief, ClipDetail, CutEvent, CutPlan, DayNote, Segment, Shot
from cutfinder.pipeline.cutplan_service import CutPlanService
from cutfinder.pipeline.unused_service import CannotAdd, UnusedService

DAY, NEXT = "2026-04-25", "2026-04-26"
LONG = "这家店的拉面汤头很浓很香" * 6


def _detail(cid: int, name: str, minute: int, said: str = "", roll: str = "a", day: str = DAY) -> ClipDetail:
    return ClipDetail(
        clip_id=cid, roll=roll, duration_s=30.0, capture_time=f"{day}T09:{minute:02d}:00",
        library_path=f"/lib/{day}/{name}.MP4",
        segments=[Segment(start_s=2, end_s=12, text=said), Segment(start_s=13, end_s=20, text="好")] if said else [],
    )


CLIPS = [
    _detail(5, "A-0001", 1, "出门"), _detail(6, "B-0001", 2, roll="b"), _detail(7, "A-0002", 3, LONG),
    _detail(9, "A-0003", 4, "嗯"), _detail(12, "A-0004", 5, "我们到了"), _detail(15, "A-0005", 6, "排队"),
    _detail(20, "A-0001", 1, "第二天", day=NEXT),
]


class _Retriever:
    def search_footage(self, date_from: str | None = None, date_to: str | None = None, **_kw: Any) -> list[ClipBrief]:
        return [
            ClipBrief(clip_id=c.clip_id, roll=c.roll, capture_time=c.capture_time, duration_s=c.duration_s)
            for c in CLIPS if (date_from or "") <= (c.capture_time or "")[:10] <= (date_to or "9")
        ]

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        return next((c for c in CLIPS if c.clip_id == clip_id), None)


def _shot(cid: int, start: float = 0, end: float = 10, **kw: Any) -> Shot:
    clip = next(c for c in CLIPS if c.clip_id == cid)
    day = (clip.capture_time or "")[:10]
    return Shot(clip_id=cid, roll=clip.roll, in_s=start, out_s=end, chapter=day, clip_date=day, **kw)


def _plan(*shots: Shot, note: str = "", **kw: Any) -> CutPlan:
    total = sum(s.out_s - s.in_s for s in shots if s.placement != "cover")
    return CutPlan(shots=list(shots), chapters=[DAY], total_s=total,
                   day_notes=[DayNote(date=DAY, text=note)] if note else [], **kw)


def _service(*plans: CutPlan) -> tuple[UnusedService, MemoryCutSessionStore, int]:
    store = MemoryCutSessionStore()
    sid = store.create_session().id
    assert sid is not None
    for plan in plans:
        store.save_plan(sid, plan)
    return UnusedService(store, _Retriever()), store, sid


# ── names ────────────────────────────────────────────────────────

def _refs(lang: str = "zh") -> Refs:
    known = {5: ClipRef(5, "A-0001", DAY), 59: ClipRef(59, "A-0040", DAY), 20: ClipRef(20, "A-0001", NEXT)}
    return Refs(known.get, lang)


def test_ids_become_names() -> None:
    refs = _refs()
    assert refs.named("从 #5 到 #5/#59，clip59 收尾", DAY) == "从 A-0001 到 A-0001/A-0040，A-0040 收尾"
    assert refs.named("#5 和 #20") == "4/25 A-0001 和 4/26 A-0001"
    assert refs.named("在 #20 上盖", DAY) == "在 第 20 个镜头 上盖"
    assert refs.named("9/13 灯会，18/21/23", DAY) == "9/13 灯会，18/21/23"
    assert refs.named("#404", DAY) == "已删除的素材"


def test_bare_ids_of_older_notes() -> None:
    refs = _refs()
    assert refs.marked("开场（5）→ 5/59，5–59重复，删掉5等", DAY) == "开场（#5）→ #5/#59，#5–#59重复，删掉#5等"
    assert refs.marked("照片 5/59 时长未知", DAY) == "照片 #5/#59 时长未知"
    for text in ("59s", "59 时", "5 条", "约 59", "09:59", "4.5", "5/20", "第 5 段", "5–59s", "#5 和 59", "2026-04-05"):
        assert refs.marked(text, DAY) == text
    may = Refs({4: ClipRef(4, "A-0004", DAY), 25: ClipRef(25, "A-0025", DAY)}.get)
    assert may.marked("4/25 的 4/25/4", DAY) == "4/25 的 #4/#25/#4"


def test_named_clips_are_collected_for_playing() -> None:
    used: dict[str, ClipRef] = {}
    _refs().named("#59 然后 #20", "", used)
    assert {k: v.clip_id for k, v in used.items()} == {"4/25 A-0040": 59, "4/26 A-0001": 20}


def test_a_reviews_numbers_are_rows_of_the_list_it_read() -> None:
    refs = _refs()
    assert refs.named_rows("把 #2 移到 #1 之后", [5, 59], DAY) == "把 A-0040 移到 A-0001 之后"
    assert refs.named_rows("#1–#2 太长", [5, 59], DAY) == "A-0001、A-0040 太长"
    # One of several shots of a clip: say which part of it.
    parts, spans = [5, 59, 5, 5], [(0.5, 4.5), (0, 9), (4.5, 8), (20, 31.26)]
    assert refs.named_rows("#1 和 #3 重复", parts, DAY, spans) == "A-0001（0.5–4.5 秒） 和 A-0001（4.5–8 秒） 重复"
    assert refs.named_rows("删 #2", parts, DAY, spans) == "删 A-0040"
    assert refs.named_rows("#3–#4 太长", parts, DAY, spans) == "A-0001（4.5–8、20–31.3 秒） 太长"
    assert refs.named_rows("#1–#4 太长", parts, DAY, spans) == "A-0001、A-0040 太长"
    assert _refs("en").named_rows("drop #3", parts, DAY, spans) == "drop A-0001 (4.5–8 s)"
    assert refs.named_rows("#1 和 #3 重复", parts, DAY) == "A-0001 和 A-0001 重复"    # older reviews kept no times
    # Reviews from before the rows were kept: never pass a row off as a clip.
    assert refs.named_rows("#5 太长", None, DAY) == "第 5 个镜头 太长"
    assert _refs("en").named_rows("#5–#8", None) == "shot 5–8"


def test_a_shots_own_text() -> None:
    assert _refs().named_shot("#59 的评价", DAY) == "A-0040 的评价"
    assert _refs().named_shot("#1：保留作开场", DAY) == "第 1 个镜头：保留作开场"


def test_speech_is_counted_in_characters_and_words() -> None:
    assert speech_length("哇！thank you, it's 好") == 5


# ── the list ─────────────────────────────────────────────────────

def test_noted_reason_finds_the_clause_about_the_clip() -> None:
    note = "从 #5 开始。删掉无实质台词的废镜（#7/#9/#14）和无关的爬山段(#12)；#22/#23 等闲聊与 #31 重复度高。"
    assert noted_reason(note, 7) == noted_reason(note, 14) == "删掉无实质台词的废镜"
    assert noted_reason(note, 12) == "无关的爬山段"
    assert noted_reason(note, 23) == "闲聊与 #31 重复度高"
    assert noted_reason(note, 2) == ""
    items = "删掉：#13 煮茶（短、弱）、#16 纯笑声、#19/#20 闲聊"
    assert [noted_reason(items, c) for c in (13, 16, 20)] == ["煮茶（短、弱）", "纯笑声", "闲聊"]


def test_the_list_has_every_unused_clip_and_why_to_look_at_it() -> None:
    service, _, sid = _service(
        _plan(_shot(5), _shot(12)),
        _plan(_shot(5), _shot(15), note="删掉无实质台词的（#7/#9）"),
    )
    (day,) = service.days(sid)
    assert (day.date, day.kept) == (DAY, 2)
    by_name = {c.name: c for c in day.clips}
    assert list(by_name) == ["A-0002", "A-0003", "A-0004"]
    assert by_name["A-0002"].doubtful and by_name["A-0002"].group == "look"     # plenty is said
    assert by_name["A-0003"].group == "silent" and not by_name["A-0003"].doubtful
    assert by_name["A-0004"].used_in == [1] and by_name["A-0004"].reason == ""
    assert by_name["A-0004"].time == "09:05" and by_name["A-0004"].text == "我们到了 好"


# ── adding back ──────────────────────────────────────────────────

def _ids(plan: CutPlan) -> list[int]:
    return [s.clip_id for s in plan.shots]


def test_a_clip_goes_back_at_its_shooting_time_and_can_be_taken_out() -> None:
    first = _plan(_shot(5), _shot(15), _shot(20))
    service, store, sid = _service(first)

    plan = service.set_added(sid, 12, True)
    assert _ids(plan) == [5, 12, 15, 20]
    new = plan.shots[1]
    assert (new.in_s, new.out_s, new.chapter, new.clip_label) == (2, 20, DAY, "A-0004.MP4")
    assert plan.total_s == first.total_s + 18 and plan.added == [12]

    assert _ids(service.set_added(sid, 7, True)) == [5, 7, 12, 15, 20]
    service.set_added(sid, 12, False)
    assert service.set_added(sid, 7, False) == first
    # The list still shows it while it is in the cut, so it can be taken out there.
    service.set_added(sid, 12, True)
    clips = {c.clip_id: c for c in service.days(sid)[0].clips}
    assert clips[12].added and clips[12].used_in == [] and service.days(sid)[0].kept == 2
    assert store.get_latest_plan(sid) is not None


def test_a_cover_does_not_run_onto_the_clip_put_in() -> None:
    cover = _shot(6, 0, 5, placement="cover", cover_at_s=8)      # 2 s on 5, 3 s on 15
    before = _plan(_shot(5), cover, _shot(15))
    service, _, sid = _service(before)

    plan = service.set_added(sid, 12, True)
    assert _ids(plan) == [5, 6, 12, 15]
    assert plan.shots[1].cover_at_s is not None
    assert plan.shots[1].cover_at_s + plan.shots[1].out_s - plan.shots[1].in_s <= 10.01
    assert service.set_added(sid, 12, False).shots == before.shots


def test_a_cover_inside_its_shot_is_left_alone() -> None:
    cover = _shot(6, 0, 3, placement="cover", cover_at_s=1)
    service, _, sid = _service(_plan(_shot(5), cover, _shot(15)))
    assert service.set_added(sid, 12, True).shots[1] == cover


def test_what_cannot_be_added() -> None:
    service, store, sid = _service(_plan(_shot(5)))
    for clip, status in ((6, 404), (404, 404), (20, 409)):
        with pytest.raises(CannotAdd) as why:
            service.set_added(sid, clip, True)
        assert why.value.status == status
    store.set_session_status(sid, "running")
    with pytest.raises(CannotAdd):
        service.set_added(sid, 12, True)


def test_a_new_turn_keeps_what_the_user_added() -> None:
    unused, store, sid = _service(_plan(_shot(5), _shot(15)))
    unused.set_added(sid, 12, True)
    seen: list[CutPlan] = []

    class _Director:
        def generate(self, *_a: Any, prior_plan: CutPlan, on_partial: Any, **_kw: Any) -> CutDirectorResult:
            seen.append(prior_plan)
            on_partial(_plan(_shot(5, 0, 5)))
            return CutDirectorResult("好", _plan(_shot(5, 0, 5), _shot(15)))

    CutPlanService(store, _Director(), unused=unused).handle(sid, "开头剪短")  # type: ignore[arg-type]
    assert _ids(seen[0]) == [5, 15] and seen[0].added == []       # the director sees its own cut
    plan = store.get_latest_plan(sid)
    assert plan is not None and _ids(plan) == [5, 12, 15] and plan.added == [12]


# ── what the app gets ────────────────────────────────────────────

def test_routes() -> None:
    unused, store, sid = _service(_plan(_shot(5), _shot(15), note="从 #5 开始，删掉 #7"))
    store.append_event(sid, CutEvent(kind="critic_issue", day=DAY, text="#2 太长", data={"issue": "#2 太长", "rows": [5, 15]}))
    store.append_event(sid, CutEvent(kind="note_replaced", day=DAY, text="旧：#12", data={"todo": ["看 #7"]}))
    store.append_event(sid, CutEvent(kind="critic_issue", day=DAY, text="删 #2", data={
        "action": "删 #2", "rows": [5, 5], "spans": [[0, 4], [4, 8]]}))
    from cutfinder.api.cut_routes import _build_router

    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(cut_store=store, unused=unused)))
    client = TestClient(app)

    body = client.get(f"/api/cut/sessions/{sid}").json()
    note = body["plan"]["day_notes"][0]
    assert note["text"] == "从 A-0001 开始，删掉 A-0002"
    assert note["clips"][0] == {"name": "A-0001", "path": f"/lib/{DAY}/A-0001.MP4"}
    assert "#" not in body["plan"]["markdown"].replace("## ", "")
    issue, old, part = body["events"]
    assert issue["data"] == {"issue": "A-0005 太长"} and issue["text"] == "A-0005 太长"
    assert part["text"] == "删 A-0001（4–8 秒）" and part["data"] == {"action": "删 A-0001（4–8 秒）"}
    assert old["text"] == "旧：A-0004" and old["data"]["todo"] == ["看 A-0002"]

    assert [c["name"] for c in client.get(f"/api/cut/sessions/{sid}/unused").json()["days"][0]["clips"]] == [
        "A-0002", "A-0003", "A-0004"]
    plan = client.put(f"/api/cut/sessions/{sid}/added/12").json()["plan"]
    assert plan["added"] == [12] and "base" not in plan
    assert client.delete(f"/api/cut/sessions/{sid}/added/12").json()["plan"]["added"] == []
    assert client.put(f"/api/cut/sessions/{sid}/added/6").status_code == 404
