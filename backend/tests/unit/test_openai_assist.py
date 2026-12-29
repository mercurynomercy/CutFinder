"""Reading instructions and suggestions out of the model's replies; listening to files the catalog lacks."""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from cutfinder.adapters.footage_lines import CatalogFootageLines
from cutfinder.adapters.openai_assist import LLMAssistModel
from cutfinder.domain.models import Clip, Segment, SoundDef, Transcript
from cutfinder.effects.catalog import LOOKS, TEMPLATES, builtin
from cutfinder.ports.assist import CutRequest, Instruction, Look, PictureMatch, SoundIdea, SoundRequest, Suggestion
from tests.fakes.fake_repository import FakeCatalogRepository

NOW = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
EFFECTS = [builtin(TEMPLATES[t]) for t in ("punch-in", "fire-eyes")]


class FakeLLM:
    def __init__(self, reply: Any) -> None:
        self.reply = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        self.messages: list[Any] = []

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.messages = messages
        return self.reply


def _read(reply: Any, language: str = "zh") -> tuple[Instruction, FakeLLM]:
    llm = FakeLLM(reply)
    asked = LLMAssistModel(llm, llm, language).understand("把大头换掉", ["1:30 大头", "2:00 推镜"], EFFECTS, ["偷袭"])  # type: ignore[arg-type]
    return asked, llm


def test_understand_keeps_only_what_is_valid() -> None:
    asked, llm = _read({"op": "replace", "start": 90, "end": None, "existing": [1, 7, "x"], "effect": "fire-eyes",
                        "text": "气 炸\n🔥", "count": 99})
    assert asked == Instruction("replace", 90.0, None, [0], "fire-eyes", text="气 炸", count=5)
    prompt = llm.messages[0]["content"]
    assert "1. 1:30 大头" in prompt and "punch-in" in prompt and prompt.endswith("把大头换掉")
    assert _read({"op": "grade", "effect": "nope", "count": None}, "en")[0] == Instruction("")
    with pytest.raises(RuntimeError):
        _read("抱歉，我不明白")


def test_understand_reads_what_to_change_about_an_effect() -> None:
    asked, _ = _read({"op": "adjust", "existing": [1], "leave_out": ["大眼", 3, ""], "behind": True, "other": ["大一点"]})
    assert asked == Instruction("adjust", existing=[0], leave_out=["大眼", "3"], behind=True, other=["大一点"])
    assert _read({"op": "add", "text": "今天的天气真的特别好呀适合出门", "colour": "#ff8ac4"})[0] == Instruction(
        "add", text="今天的天气真的特别好呀适合出门", colour="#FF8AC4")       # the user's own words are not cut short
    several = _read({"op": "add", "effect": "nope", "also": ["fire-eyes", "punch-in", "fire-eyes", 3]})[0]
    assert (several.effect, several.also) == ("fire-eyes", ["punch-in"])
    assert _read({"op": "adjust", "colour": "pink"})[0] == Instruction("adjust")
    assert _read({"op": "adjust", "leave_out": "大眼", "behind": "no", "other": None})[0] == Instruction("adjust")


def test_suggest_drops_unknown_effects_and_lines(tmp_path: Path) -> None:
    Image.new("RGB", (8, 8)).save(tmp_path / "f.jpg")
    llm = FakeLLM({"items": [{"i": 1, "effect": "nope"}, {"i": 9, "effect": "punch-in"},
                             {"i": 2, "effect": "punch-in", "quote": "太硬", "text": "太硬了"}]})
    looks = [Look("你好", True, tmp_path / "f.jpg"), Look("太硬了", False)]
    model = LLMAssistModel(llm, llm)  # type: ignore[arg-type]
    assert model.suggest(looks, EFFECTS, "") == [Suggestion(1, "punch-in", "太硬", "太硬了")]
    kinds = [part["type"] for part in llm.messages[0]["content"]]
    assert kinds == ["text", "text", "image_url", "text"] and "[B-roll] 太硬了" in llm.messages[0]["content"][3]["text"]
    assert model.suggest(looks, EFFECTS, "我的字")[0].text == "我的字"


def test_lines_from_the_catalog(tmp_path: Path) -> None:
    repo = FakeCatalogRepository()
    talk, view = tmp_path / "talk.mp4", tmp_path / "view.mp4"
    for path in (talk, view):
        path.write_bytes(path.name.encode())
    a = repo.upsert_clip(Clip(fingerprint="x", source_path="/card/1.mp4", library_path=str(talk), roll_type="a", created_at=NOW))
    b = repo.upsert_clip(Clip(fingerprint="y", source_path=str(view), roll_type="b", description="海边日落", created_at=NOW))
    repo.save_transcript(a, Transcript(segments=[Segment(start_s=0, end_s=2, text="一"), Segment(start_s=5, end_s=7, text="二")]))
    lines = CatalogFootageLines(repo, SimpleNamespace(), SimpleNamespace())  # type: ignore[arg-type]
    assert lines.lines(talk, 4, 8) == (a, [Segment(start_s=5, end_s=7, text="二")], True)
    assert lines.lines(talk, 2.5, 4) == (a, [], True)
    assert lines.lines(view, 1, 3) == (b, [Segment(start_s=1, end_s=3, text="海边日落")], False)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_unknown_footage_is_heard_once_and_not_added(tmp_path: Path) -> None:
    clip = tmp_path / "new.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=8", "-f", "lavfi", "-i",
                    "color=size=64x64:duration=8", "-shortest", str(clip)], check=True)
    heard: list[Path] = []

    def transcribe(path: Path) -> Transcript:
        heard.append(path)
        return Transcript(segments=[Segment(start_s=1.5, end_s=2.5, text="新的")])

    repo = FakeCatalogRepository()
    speech = [.8]
    lines = CatalogFootageLines(repo, SimpleNamespace(transcribe=transcribe),  # type: ignore[arg-type]
                                SimpleNamespace(speech_ratio=lambda path: speech[0]))
    expected = (0, [Segment(start_s=4.5, end_s=5.5, text="新的")], True)   # heard from 3 s on: one second early
    assert lines.lines(clip, 4, 6) == expected and lines.lines(clip, 4, 6) == expected
    assert len(heard) == 1 and repo.find_by_path(str(clip)) is None
    speech[0] = 0.0
    assert lines.lines(clip, 1, 3) == (0, [], True) and len(heard) == 1


def test_match_sends_the_picture_as_large_as_it_was_kept(tmp_path: Path) -> None:
    Image.new("RGB", (1600, 900)).save(tmp_path / "p.jpg")
    llm = FakeLLM({"seen": "x"})
    LLMAssistModel(llm, llm).match([tmp_path / "p.jpg"], EFFECTS)  # type: ignore[arg-type]
    data = llm.messages[0]["content"][1]["image_url"]["url"].split(",", 1)[1]
    assert Image.open(io.BytesIO(base64.b64decode(data))).size == (1600, 900)


def test_match_only_names_effects_of_the_library(tmp_path: Path) -> None:
    Image.new("RGB", (8, 8)).save(tmp_path / "p.jpg")
    llm = FakeLLM({"seen": "眼睛喷火🔥", "effect": "fire-eyes", "difference": "没有花字"})
    model = LLMAssistModel(llm, llm)  # type: ignore[arg-type]
    assert model.match([tmp_path / "p.jpg"], EFFECTS) == PictureMatch("眼睛喷火", "fire-eyes", "没有花字")
    prompt, picture = llm.messages[0]["content"]
    assert LOOKS["fire-eyes"] in prompt["text"] and picture["type"] == "image_url"
    llm.reply = json.dumps({"seen": "猫爪", "effect": "cat-paw"})
    assert model.match([tmp_path / "p.jpg"], EFFECTS) == PictureMatch("猫爪")
    llm.reply = "看不清"
    with pytest.raises(RuntimeError):
        model.match([tmp_path / "p.jpg"], EFFECTS)


def test_reads_cuts() -> None:
    llm = FakeLLM({"items": [
        {"op": "delete", "start": "1:30", "end": "1:35.5", "gap": False}, {"op": "delete", "clip": 4, "gap": True},
        {"op": "trim", "clip": 2, "edge": "end", "seconds": 1.5}, {"op": "trim", "clip": 2, "edge": "start", "keep": "3"},
        {"op": "split", "start": 90}, {"op": "move", "clip": 4, "to": "before 2"}, {"op": "move", "start": "0:10", "end": "0:12", "to": "0:20"},
        {"op": "move", "clip": 1, "to": "end"}, {"op": "explode"}]})
    model = LLMAssistModel(llm, llm)
    assert model.cuts("剪", ["1. 0:00.0–0:10.0 a"], ["1. 删掉 0:01.0–0:02.0"]) == [
        CutRequest("delete", 90, 95.5), CutRequest("delete", clip=3, leave_gap=True),
        CutRequest("trim", clip=1, seconds=1.5), CutRequest("trim", clip=1, edge="start", keep_s=3),
        CutRequest("split", 90), CutRequest("move", clip=3, to="before", to_clip=1), CutRequest("move", 10, 12, to_s=20),
        CutRequest("move", clip=0, to="end")]
    prompt = str(llm.messages)
    assert "1. 0:00.0–0:10.0 a" in prompt and "删掉 0:01.0–0:02.0" in prompt


def test_reads_requests_about_sounds() -> None:
    library = [SoundDef(id="a1", name="偷袭", duration_s=1), SoundDef(id="b2", name="啪叽", duration_s=1)]
    llm = FakeLLM({"items": [
        {"op": "add", "sound": 1, "start": "0:03", "volume": 99},
        {"op": "adjust", "sound": 9, "existing": [2, 1, "x"], "volume": -4, "shift": -0.2},
        {"op": "paint", "sound": 1}, "nonsense"]})
    model = LLMAssistModel(llm, llm, "zh")  # type: ignore[arg-type]
    assert model.sounds("0:03 加偷袭", ["0:01 啪叽"], library) == [
        SoundRequest("add", "a1", 3.0, volume_db=12), SoundRequest("adjust", existing=[0], volume_db=-4, shift_s=-0.2)]
    assert "偷袭" in llm.messages[0]["content"] and "1. 0:01 啪叽" in llm.messages[0]["content"]
    llm.reply = "听不懂"
    with pytest.raises(RuntimeError):
        model.sounds("0:03 加偷袭", [], library)


def test_picks_a_sound_of_the_library() -> None:
    library = [SoundDef(id="a1", name="偷袭", duration_s=1), SoundDef(id="b2", name="啪叽", duration_s=1)]
    llm = FakeLLM({"sound": 2, "line": 7, "quote": "摔倒了"})
    model = LLMAssistModel(llm, llm, "zh")  # type: ignore[arg-type]
    assert model.pick_sound("", ["我摔倒了"], library) == SoundIdea("b2", 0, "摔倒了")
    llm.reply = '{"sound": 5}'
    assert model.pick_sound("", ["我摔倒了"], library) is None
