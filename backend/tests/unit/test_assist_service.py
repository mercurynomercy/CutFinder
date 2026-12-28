"""The assistant: from an instruction to a new version of the project. Final Cut Pro, models and rendering are faked."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cutfinder.adapters.ffmpeg_probe import FfmpegProbe
from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.cutplan.fcp_timeline import NOTE, open_project
from cutfinder.domain.models import FcpTarget, PendingClarification, Segment
from cutfinder.effects.library import EffectLibrary, write_json
from cutfinder.pipeline.assist_service import ASK_VERSION, AssistService
from cutfinder.pipeline.effects_service import EffectsService
from cutfinder.ports.assist import Instruction, Look, PictureMatch, Suggestion
from cutfinder.ports.effects import EffectUnavailable, Rendered, RenderJob
from cutfinder.ports.fcp import FcpError
from tests.unit.fcp_sample import KEY1, RECORD, XML, F


class FakeFcp:
    """A library in memory: what is sent becomes one more project."""

    def __init__(self, xml: str) -> None:
        self.root = ET.fromstring(xml)
        self.sent: list[ET.Element] = []
        self.error = ""

    def export(self, library: Path, workdir: Path) -> Path:
        (workdir / "Info.fcpxml").write_text(ET.tostring(self.root, encoding="unicode"))
        return workdir / "Info.fcpxml"

    def send(self, document: ET.Element, library: Path, workdir: Path) -> ET.Element:
        if self.error:
            raise FcpError(self.error)
        self.sent.append(document)
        event = self.root.find("library/event")
        project = copy.deepcopy(document.find("event/project"))
        assert event is not None and project is not None
        project.set("modDate", f"2026-01-0{len(self.sent) + 2} 09:00:00 +1100")
        event.append(project)
        resources = self.root.find("resources")
        assert resources is not None
        have = {r.get("id") for r in resources}
        resources.extend(copy.deepcopy(r) for r in document.iterfind("resources/*") if r.get("id") not in have)
        return self.root


class FakeModel:
    def __init__(self) -> None:
        self.asked = Instruction("add")
        self.ideas: list[Suggestion] = []
        self.placed: list[str] = []
        self.looks: list[Look] = []
        self.offered: list[str] = []
        self.shown = PictureMatch("")
        self.told = ""

    def understand(self, text: str, placed: list[str], effects: list[Any]) -> Instruction:
        self.placed, self.told = placed, text
        return self.asked

    def match(self, pictures: list[Path], effects: list[Any]) -> PictureMatch:
        return self.shown

    def suggest(self, looks: list[Look], effects: list[Any], caption: str) -> list[Suggestion]:
        self.looks, self.offered = looks, [e.id for e in effects]
        return [i for i in self.ideas if i.effect in self.offered]  # as the real one does


class FakeRenderer:
    def __init__(self) -> None:
        self.jobs: list[RenderJob] = []
        self.impossible: set[str] = set()

    def frame(self, clip_path: Path, at_s: float, out: Path) -> Path:
        out.write_bytes(b"jpg")
        return out

    def render(self, job: RenderJob) -> Rendered:
        if job.template in self.impossible:
            raise EffectUnavailable("no face")
        self.jobs.append(job)
        paths = [job.out_dir / "overlays" / f"{job.key}.mov", job.out_dir / "previews" / f"{job.key}.mp4",
                 job.out_dir / "previews" / f"{job.key}.jpg"]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
        return Rendered(*paths, keys=[(0.0, 1.0, 0.0, 0.0), (.5, 1.5, 0.0, 0.0), (1.6, 1.0, 0.0, 0.0)])


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    for name in ("a.mp4", "b.mp4"):
        (tmp_path / name).write_bytes(b"v")
    xml = XML.replace("file:///v/%E7%B4%A0%E6%9D%90/a.mp4", (tmp_path / "a.mp4").as_uri()).replace(
        "file:///v/b.mp4", (tmp_path / "b.mp4").as_uri()).replace("file:///lib/", (tmp_path / "lib").as_uri() + "/")
    write_json(tmp_path / "lib/2026-01-01/effects/a/applied.json", {"items": [{
        "cache_key": KEY1, "effect": RECORD.effect, "at_s": RECORD.at_s, "duration_s": RECORD.dur_s,
        "text": RECORD.text, "keys": RECORD.keys}]})
    video = {"codec_type": "video", "width": 1920, "height": 1080, "duration": "3", "r_frame_rate": "30/1", "avg_frame_rate": "30/1"}
    monkeypatch.setattr(FfmpegProbe, "probe_json", lambda self, path: {"streams": [video]})
    monkeypatch.setattr(FfmpegProbe, "probe", lambda self, path: SimpleNamespace(capture_time=None))
    store, fcp, model, renderer = MemoryCutSessionStore(), FakeFcp(xml), FakeModel(), FakeRenderer()
    effects = EffectsService(store, None, EffectLibrary(tmp_path / "fx"), None, renderer,  # type: ignore[arg-type]
                             tmp_path / "lib", sounds_dir=tmp_path)
    footage = SimpleNamespace(lines=lambda path, a, b: (7, [Segment(start_s=a, end_s=b, text="这个太硬了吧")], True))
    service = AssistService(store, fcp, effects, model, footage)
    sid = store.create_session("x").id
    assert sid is not None
    store.set_target(sid, FcpTarget(library="/x/a.fcpbundle", event="事件", project="项目"))
    steps: list[str] = []

    def say(text: str, *pictures: Path) -> Any:
        return service.handle(sid, text, steps.append, list(pictures))

    return SimpleNamespace(store=store, fcp=fcp, model=model, renderer=renderer, effects=effects, sid=sid, say=say,
                           steps=steps, service=service, tmp=tmp_path)


def _ours(world: SimpleNamespace, project: str) -> list[tuple[int, str]]:
    timeline = open_project(world.fcp.root, "事件", project)
    assert timeline is not None
    return [(round(e.start / F), e.key) for e in timeline.effects(world.effects.record_of)]


def test_the_model_gets_every_line_with_its_picture(world: SimpleNamespace) -> None:
    said = lambda path, a, b: (7, [  # noqa: E731
        Segment(start_s=a + n * (b - a) / 12, end_s=a + (n + 1) * (b - a) / 12, text=f"第{n}句") for n in range(12)], True)
    world.service._footage.lines = said
    world.say("0:05–0:10 加个特效")
    assert [look.text for look in world.model.looks] == [f"第{n}句" for n in range(12)]
    assert all(look.frame is not None for look in world.model.looks)


def test_adds_one_effect_where_the_line_is_said(world: SimpleNamespace) -> None:
    world.model.ideas = [Suggestion(0, "exclaim-head", "太硬", "太硬了！"), Suggestion(0, "fire-eyes", "", "气")]
    before = ET.tostring(world.fcp.root.find("library/event/project"))
    reply = world.say("0:05–0:10 加个特效")           # frames 150-300 of the timeline: a.mp4, seconds 6 to 11
    (job,) = world.renderer.jobs
    assert job.template == "exclaim-head" and job.text == "太硬了！" and job.clip_path.name == "a.mp4"
    assert 6 < job.at_s < 9 and world.model.looks[0].frame is not None and world.model.looks[0].text == "这个太硬了吧"

    (added,) = world.store.get_edits(world.sid)[0].added
    assert added.label == "感叹号大头 太硬了！" and 5 <= added.start_s < 10
    assert "加了：0:0" in reply and "“项目 · 助手 v2”" in reply and "原来的“项目”没有动" in reply
    assert ET.tostring(world.fcp.root.find("library/event/project")) == before
    assert [k for _, k in _ours(world, "项目 · 助手 v2")] == [KEY1, added.key]
    assert world.store.get_target(world.sid).project == "项目 · 助手 v2"
    applied = (Path(job.out_dir) / "applied.json").read_text()
    assert "exported_at" in applied                     # so that cleaning up never deletes it
    assert any("画面和台词" in s for s in world.steps)


def test_a_point_in_time_is_where_it_starts(world: SimpleNamespace) -> None:
    world.model.ideas = [Suggestion(0, "exclaim-head", "", "太硬了！")]
    world.say("0:05 加个特效")
    (added,) = world.store.get_edits(world.sid)[0].added
    assert 5 <= added.start_s < 9


def test_there_is_always_something_to_add(world: SimpleNamespace) -> None:
    world.renderer.impossible = {"fire-eyes"}
    world.model.ideas = [Suggestion(0, "fire-eyes", "", "气死")]
    world.say("0:05–0:10 加个特效")
    assert [(j.template, j.text) for j in world.renderer.jobs] == [("punch-in", "气死")]
    world.renderer.jobs.clear()
    world.model.ideas = []                              # not even an idea: the line itself is the caption
    world.say("0:15–0:19 加个特效")
    assert [(j.template, j.text) for j in world.renderer.jobs] == [("punch-in", "这个太硬了吧")]


def test_a_named_effect_is_never_swapped_silently(world: SimpleNamespace) -> None:
    world.renderer.impossible = {"fire-eyes"}
    world.model.asked = Instruction("add", effect="fire-eyes")
    reply = world.say("0:05–0:10 加眼睛冒火")
    assert "“眼睛和头顶冒火”" in reply and "做不出来" in reply and "正脸" in reply
    assert world.model.offered == ["fire-eyes"] and world.fcp.sent == [] and world.store.get_edits(world.sid) == []


def test_disliked_effects_are_left_out(world: SimpleNamespace) -> None:
    world.effects._habits = lambda: ["我不喜欢感叹号大头"]
    world.model.ideas = [Suggestion(0, "exclaim-head", "", "太硬了！"), Suggestion(0, "fire-eyes", "", "气")]
    world.say("0:05–0:10 加个特效")
    assert "exclaim-head" not in world.model.offered and world.renderer.jobs[0].template == "fire-eyes"
    world.model.asked = Instruction("add", effect="exclaim-head")      # named in this request: that wins
    world.say("0:05–0:10 加个感叹号大头")
    assert world.renderer.jobs[-1].template == "exclaim-head"


def test_a_picture_names_the_effect(world: SimpleNamespace) -> None:
    world.model.shown = PictureMatch("头两边冒出感叹号", "exclaim-head", "图里是蓝色")
    world.model.ideas = [Suggestion(0, "fire-eyes", "", "气"), Suggestion(0, "exclaim-head", "", "太硬了！")]
    reply = world.say("0:05–0:10 加个这样的", Path("p.jpg"))
    assert world.renderer.jobs[0].template == "exclaim-head" and world.model.offered == ["exclaim-head"]
    assert reply.startswith("图里是：头两边冒出感叹号。最接近的现有特效是“感叹号大头”。和图里不同的地方：图里是蓝色。\n加了：")
    assert "附了图片" in world.model.told


def test_the_effect_of_a_picture_survives_a_question(world: SimpleNamespace) -> None:
    world.model.shown = PictureMatch("头两边冒出感叹号", "exclaim-head")
    asked = world.say("", Path("p.jpg"))               # a picture and nothing else
    assert isinstance(asked, PendingClarification) and "想改哪一段" in asked.question and "感叹号大头" in asked.question
    for answer in ("0:05–0:10", "0:05–0:10 加上"):
        text = world.service.answered(world.sid, asked, answer)
        world.say(text)
        assert world.renderer.jobs[-1].template == "exclaim-head" and "picture" not in world.model.told


def test_a_picture_like_nothing_in_the_library_changes_nothing(world: SimpleNamespace) -> None:
    world.model.shown = PictureMatch("一只大猫爪拍下来")
    reply = world.say("0:05–0:10 加个这样的", Path("p.jpg"))
    assert "一只大猫爪拍下来" in reply and "没有接近的" in reply and "渲染代码" in reply
    assert not world.fcp.sent and not world.store.get_edits(world.sid)


def test_several_only_when_asked(world: SimpleNamespace) -> None:
    world.model.asked = Instruction("add", count=5)
    world.model.ideas = [Suggestion(0, "punch-in", "", "哇")]
    reply = world.say("0:04–0:10 加五个特效")
    count = len(world.store.get_edits(world.sid)[0].added)
    assert 1 < count < 5 and f"只放得下 {count} 个" in reply
    starts = sorted(e.start_s for e in world.store.get_edits(world.sid)[0].added)
    assert all(b - a >= 1.56 for a, b in zip(starts, starts[1:]))


def test_another_one_takes_the_same_place(world: SimpleNamespace) -> None:
    world.model.ideas = [Suggestion(0, "exclaim-head", "", "哇"), Suggestion(0, "fire-eyes", "", "气")]
    world.say("0:05–0:10 加个特效")
    first = world.store.get_edits(world.sid)[0].added[0]
    reply = world.say("换一个")
    second = world.store.get_edits(world.sid)[1]
    assert second.removed[0].key == first.key and second.added[0].effect == "fire-eyes"
    assert second.rejected == ["exclaim-head"] and "exclaim-head" not in world.model.offered
    assert "去掉了" in reply and [k for _, k in _ours(world, "项目 · 助手 v3")] == [KEY1, second.added[0].key]
    world.say("换一个")
    assert world.store.get_edits(world.sid)[2].added[0].effect not in ("exclaim-head", "fire-eyes")
    assert _ours(world, "项目 · 助手 v2")[1][1] == first.key   # every version stays


def test_another_one_needs_a_last_one(world: SimpleNamespace) -> None:
    assert "还没有可以换的特效" in world.say("换一个")


def test_removes_what_is_meant(world: SimpleNamespace) -> None:
    world.model.asked = Instruction("remove")
    reply = world.say("去掉 0:03 的特效")
    assert world.model.placed == ["0:03 突然推镜+花字 太硬了"]
    assert "去掉了：0:03" in reply and _ours(world, "项目 · 助手 v2") == []
    assert "没有 CutFinder 加的特效" in world.say("去掉 0:15 的特效") and len(world.fcp.sent) == 1


def test_replaces_and_asks_when_several_are_there(world: SimpleNamespace) -> None:
    world.model.ideas = [Suggestion(0, "screen-shake", "", "哇")]
    world.model.asked = Instruction("replace", effect="screen-shake")
    world.say("把 0:03 的换成震屏")
    edit = world.store.get_edits(world.sid)[0]
    assert edit.removed[0].key == KEY1 and edit.added[0].effect == "screen-shake" and abs(edit.added[0].start_s - 3) < 2
    world.model.asked = Instruction("add")
    world.say("0:06–0:10 加个特效")
    world.model.asked = Instruction("replace")
    question = world.say("把 0:00–0:10 的换掉")
    assert isinstance(question, PendingClarification) and "2 个特效" in question.question
    assert world.service.answered(world.sid, question, "0:07") == "把 0:00–0:10 的换掉\n0:07"
    assert world.service.answered(world.sid, question, "去掉 0:07 的") == "去掉 0:07 的"


def test_what_cannot_be_done_is_explained(world: SimpleNamespace) -> None:
    assert "复合片段" in world.say("0:20–0:23 加个特效")
    assert "变过速" in world.say("0:23–0:27 加个特效")
    assert "只有 0:33 长" in world.say("5:00 加个特效")
    assert isinstance(world.say("加个特效"), PendingClarification)
    world.model.asked = Instruction("")
    assert "只能加、换、去掉特效" in world.say("把第二段剪短")
    (world.tmp / "a.mp4").unlink()
    world.model.asked = Instruction("add")
    assert "素材文件不在：a.mp4" in world.say("0:05–0:10 加个特效")
    assert world.fcp.sent == []


def test_the_users_own_look_is_respected(world: SimpleNamespace) -> None:
    world.model.ideas = [Suggestion(0, "bighead-track", "", "大"), Suggestion(0, "exclaim-head", "", "哇")]
    world.say("0:16–0:19 加个特效")                      # graded: nothing that copies the picture
    assert world.renderer.jobs[-1].template == "exclaim-head"
    world.say("0:29–0:33 加个特效")                      # scaled: nothing that finds faces, and no zoom on top
    assert world.renderer.jobs[-1].template == "punch-in"
    timeline = open_project(world.fcp.root, "事件", "项目 · 助手 v3")
    assert timeline is not None
    transform = timeline.clips[-1].element.find("adjust-transform")
    assert transform is not None and transform.attrib == {"scale": "1.3 1.3"} and len(transform) == 0


def test_work_on_an_older_version_is_noticed(world: SimpleNamespace) -> None:
    world.model.ideas = [Suggestion(0, "punch-in", "", "哇")]
    world.say("0:05–0:10 加个特效")
    for project in world.fcp.root.iter("project"):
        if project.get("name") == "项目":
            project.set("modDate", "2026-01-09 09:00:00 +1100")
    question = world.say("0:16–0:19 加个特效")
    assert isinstance(question, PendingClarification) and question.kind == ASK_VERSION
    assert question.options == ["项目", "项目 · 助手 v2"]
    text = world.service.answered(world.sid, question, "项目")
    assert text == "0:16–0:19 加个特效" and world.store.get_target(world.sid).project == "项目"
    world.say(text)                                       # not asked again
    edit = world.store.get_edits(world.sid)[-1]
    assert (edit.from_project, edit.to_project) == ("项目", "项目 · 助手 v3")


def test_nothing_is_recorded_when_final_cut_refuses(world: SimpleNamespace) -> None:
    world.fcp.error = "Final Cut Pro 没有导入"
    assert world.say("0:05–0:10 加个特效") == "Final Cut Pro 没有导入"
    assert world.store.get_edits(world.sid) == [] and world.store.get_target(world.sid).project == "项目"


def test_overlays_carry_the_note(world: SimpleNamespace) -> None:
    world.say("0:05–0:10 加个特效")
    notes = [n.text for n in world.fcp.sent[0].iter("note")]
    assert notes and all((n or "").startswith(NOTE) for n in notes)
