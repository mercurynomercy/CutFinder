"""What the assistant remembers: when it is kept, where, and what it changes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cutfinder.adapters.assistant_memory import AssistantMemory
from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.cutplan.director import CutDirectorResult
from cutfinder.cutplan.habits import disliked, habit_defaults, habits_note, to_remember
from cutfinder.domain.models import ChatMessage
from cutfinder.effects.catalog import LOOKS, TEMPLATES, builtin
from cutfinder.pipeline.cutplan_service import CutPlanService

LIBRARY = [builtin(t) for t in TEMPLATES.values()]


@pytest.mark.parametrize(("text", "memory", "rest"), [
    ("记住我不喜欢震屏，喜欢哈哈哈", "我不喜欢震屏，喜欢哈哈哈", ""),
    ("请帮我记住：vlog 一般 3–5 分钟", "vlog 一般 3–5 分钟", ""),
    ("1:30–1:46 加个特效，以后别用哭脸", "以后别用哭脸", "1:30–1:46 加个特效"),
    ("以后别用哭脸，把 2:10 的换掉", "以后别用哭脸", "把 2:10 的换掉"),
    ("记住我不要震屏。2:10 加个特效", "我不要震屏", "2:10 加个特效"),
    ("我喜欢大字，记住这个", "我喜欢大字", ""),
    ("Remember that I hate screen shake", "I hate screen shake", ""),
    ("记住我的 vlog 都是 9:16", "我的 vlog 都是 9:16", ""),
    ("记住", "", ""),
    ("1:30 加个特效，记住这个", "", "1:30 加个特效"),
    ("你记住了吗？", None, "你记住了吗？"),
    ("以后还能改吗？", None, "以后还能改吗？"),
    ("三天以后的素材剪一条", None, "三天以后的素材剪一条"),
    ("1:30 加个特效", None, "1:30 加个特效"),
])
def test_only_what_the_user_says_to_remember(text: str, memory: str | None, rest: str) -> None:
    assert to_remember(text) == (memory, rest)


def test_habits_settle_what_would_be_asked() -> None:
    fields, used = habit_defaults(["我的 vlog 一般 3–5 分钟，9:16", "特效不要超过 2 秒", "喜欢轻松一点"], None)
    assert fields == {"video_type": "vlog", "target_min_s": 180, "target_max_s": 300,
                      "duration_unlimited": False, "aspect_ratio": "9:16"}
    assert used == ["我的 vlog 一般 3–5 分钟，9:16"]
    assert habit_defaults(["我的 vlog 一般 3–5 分钟"], "talking") == ({}, [])      # a habit of another type
    both = ["vlog 一般 3 分钟", "口播一般 10 分钟"]
    assert habit_defaults(both, None) == ({}, [])                                 # which one is not known yet
    assert habit_defaults(both, "talking")[0]["target_min_s"] == 600


def test_disliked_effects_are_never_chosen() -> None:
    assert disliked(["我不喜欢震屏，喜欢漫画速度线"], LIBRARY) == {"screen-shake"}
    assert disliked(["never use the speed lines"], LIBRARY) == {"speed-lines"}
    assert disliked(["除了震屏都不要", "多用震屏"], LIBRARY) == set()


def test_note_is_left_out_when_there_is_nothing() -> None:
    assert habits_note([], "zh") == "" and "- 多用大字" in habits_note(["多用大字"], "zh")


def test_entries_can_be_listed_changed_and_deleted(tmp_path: Path) -> None:
    from cutfinder.api.memory_routes import _build_router

    file = tmp_path / "memory.json"
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(memory=AssistantMemory(file))))
    client, url = TestClient(app), "/api/assist/memory"
    assert client.get(url).json() == {"entries": []}
    first = client.post(url, json={"text": " 多用\n大字 "}).json()
    assert first["text"] == "多用 大字" and client.post(url, json={"text": "多用 大字"}).json() == first
    assert client.post(url, json={"text": "  "}).status_code == 422
    assert client.put(f"{url}/{first['id']}", json={"text": "少用大字"}).json()["text"] == "少用大字"
    assert AssistantMemory(file).lines() == ["少用大字"]
    assert client.delete(f"{url}/{first['id']}").status_code == 200
    assert client.delete(f"{url}/{first['id']}").status_code == client.put(
        f"{url}/9", json={"text": "x"}).status_code == 404
    file.write_text("not json")
    assert AssistantMemory(file).entries() == []


def test_a_message_is_remembered_and_the_rest_carried_out(tmp_path: Path) -> None:
    asked: list[Any] = []

    class Director:
        def generate(self, request: Any, history: Any, text: str, **kw: Any) -> CutDirectorResult:
            asked.append((request, text))
            return CutDirectorResult("好了", None)

    store, memory = MemoryCutSessionStore(), AssistantMemory(tmp_path / "m.json")
    service = CutPlanService(store, Director(), memory=memory)  # type: ignore[arg-type]
    sid = store.create_session("x").id
    assert sid is not None
    service.handle(sid, "记住我的 vlog 一般 3–5 分钟")
    assert memory.lines() == ["我的 vlog 一般 3–5 分钟"] and not asked
    assert store.get_messages(sid)[-1].content.startswith("记住了：我的 vlog 一般 3–5 分钟")
    session = store.get_session(sid)
    assert session is not None and session.status == "idle"

    service.handle(sid, "用 5/1 的素材剪一条，以后别用哭脸")
    request, text = asked[0]
    assert text == "用 5/1 的素材剪一条" and (request.video_type, request.target_max_s) == ("vlog", 300)
    assert memory.lines()[-1] == "以后别用哭脸"
    assert any("按你的习惯" in e.text for e in store.get_events(sid))
    assert [m.role for m in store.get_messages(sid)][-3:] == ["user", "assistant", "assistant"]


def test_pictures_need_a_project(tmp_path: Path) -> None:
    picture = tmp_path / "p.jpg"
    picture.write_bytes(b"x")
    store = MemoryCutSessionStore()
    service = CutPlanService(store, None)  # type: ignore[arg-type]
    sid = store.create_session("x").id
    assert sid is not None
    store.append_message(sid, ChatMessage(role="user", content="剪一条", queued=True, images=[str(picture)]))
    assert "没有执行" in service.handle(sid, "剪一条").assistant_text


def test_every_effect_has_a_look() -> None:
    assert set(LOOKS) == {t.id for t in TEMPLATES.values() if not t.of}


def test_a_long_entry_is_kept_whole(tmp_path: Path) -> None:
    text = "vlog 一般这样剪，" * 200
    assert AssistantMemory(tmp_path / "m.json").add(text).text == text
