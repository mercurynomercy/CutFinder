"""The assistant: from an instruction to a new version of the project. Final Cut Pro, models and rendering are faked."""

from __future__ import annotations

import copy
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cutfinder.adapters.ffmpeg_probe import FfmpegProbe
from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.cutplan.fcp_timeline import NOTE, media_path, open_project, seconds
from cutfinder.domain.models import EffectTweak, FcpTarget, PendingClarification, Segment, SoundDef
from cutfinder.effects.catalog import TEMPLATES
from cutfinder.effects.library import EffectLibrary, write_json
from cutfinder.pipeline.assist_service import ASK_CHANGE, ASK_CUTS, ASK_READD, ASK_RESOUND, ASK_VERSION, AssistService
from cutfinder.pipeline.effects_service import EffectsService
from cutfinder.ports.assist import CutRequest, Instruction, Look, PictureMatch, SoundIdea, SoundRequest, Suggestion
from cutfinder.ports.effects import EffectUnavailable, Rendered, RenderJob
from cutfinder.ports.fcp import FcpError
from cutfinder.sounds.library import SoundLibrary
from tests.unit.fcp_sample import KEY1, RECORD, XML, F, layered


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
        self.requests: list[CutRequest] = []
        self.clips: list[str] = []
        self.before: list[str] = []
        self.sound_requests: list[SoundRequest] = []
        self.placed_sounds: list[str] = []
        self.offered_sounds: list[str] = []
        self.heard: list[str] = []
        self.quote = ""

    def cuts(self, text: str, clips: list[str], before: list[str]) -> list[CutRequest]:
        self.clips, self.before = clips, before
        return self.requests

    def sounds(self, text: str, placed: list[str], library: list[SoundDef]) -> list[SoundRequest]:
        self.placed_sounds = placed
        return self.sound_requests

    def pick_sound(self, text: str, lines: list[str], library: list[SoundDef]) -> SoundIdea | None:
        self.offered_sounds = [s.name for s in library]
        self.heard = lines
        return SoundIdea(library[0].id, len(lines) - 1, self.quote) if library else None

    def understand(self, text: str, placed: list[str], effects: list[Any], sounds: list[str]) -> Instruction:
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
        layers = TEMPLATES[job.template].layers(job.text)
        paths = [*(job.out_dir / "overlays" / name for name in [f"{job.key}-{x}.mov" for x in layers] or [f"{job.key}.mov"]), job.out_dir / "previews" / f"{job.key}.mp4",
                 job.out_dir / "previews" / f"{job.key}.jpg"]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
        return Rendered(paths[0], paths[-2], paths[-1], [(0.0, 1.0, 0.0, 0.0), (.5, 1.5, 0.0, 0.0), (1.6, 1.0, 0.0, 0.0)], layers)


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
    audio = {"codec_type": "audio", "sample_rate": "48000", "channels": 2, "duration": "1.5"}
    monkeypatch.setattr(FfmpegProbe, "probe_json", lambda self, path: {"streams": [audio if path.suffix in (".wav", ".caf") else video]})
    monkeypatch.setattr(FfmpegProbe, "probe", lambda self, path: SimpleNamespace(capture_time=None))
    store, fcp, model, renderer = MemoryCutSessionStore(), FakeFcp(xml), FakeModel(), FakeRenderer()
    sounds = SoundLibrary(tmp_path / "sounds")
    effects = EffectsService(store, None, EffectLibrary(tmp_path / "fx"), None, renderer,  # type: ignore[arg-type]
                             tmp_path / "lib", sounds_dir=tmp_path, own_sounds=sounds)
    footage = SimpleNamespace(lines=lambda path, a, b: (7, [Segment(start_s=a, end_s=b, text="这个太硬了吧")], True))
    service = AssistService(store, fcp, effects, model, footage, sounds)
    sid = store.create_session("x").id
    assert sid is not None
    store.set_target(sid, FcpTarget(library="/x/a.fcpbundle", event="事件", project="项目"))
    steps: list[str] = []

    def say(text: str, *pictures: Path) -> Any:
        return service.handle(sid, text, steps.append, list(pictures))

    return SimpleNamespace(store=store, fcp=fcp, model=model, renderer=renderer, effects=effects, sid=sid, say=say, sounds=sounds,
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
    assert "“气到冒火”" in reply and "做不出来" in reply and "正脸" in reply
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
    assert world.model.placed == ["0:03 突然推镜+花字 太硬了【花字】"]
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
    assert "我能加、换、去掉特效" in world.say("把第二段调亮")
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


# ── cutting ──────────────────────────────────────────────────────


def _asks(world: SimpleNamespace, text: str, *requests: CutRequest) -> Any:
    world.model.asked, world.model.requests = Instruction("cut"), list(requests)
    return world.say(text)


def _answer(world: SimpleNamespace, question: PendingClarification, answer: str) -> Any:
    return world.say(world.service.answered(world.sid, question, answer))


def _length(world: SimpleNamespace, project: str) -> int:
    timeline = open_project(world.fcp.root, "事件", project)
    assert timeline is not None
    return round(timeline.end / F)


def test_cuts_are_listed_before_anything_happens(world: SimpleNamespace) -> None:
    question = _asks(world, "删掉 0:06 到 0:08，第 1 段开头剪掉 1 秒", CutRequest("delete", 6, 8), CutRequest("trim", clip=0, edge="start", seconds=1))
    assert isinstance(question, PendingClarification) and question.kind == ASK_CUTS and not world.fcp.sent
    assert "准备改 2 处，时长 0:33.4 → 0:30.4" in question.question and question.options == ["应用", "取消"]
    first, second = question.edits
    assert first.label == "删掉 0:06.0–0:08.0（2.0 秒）" and first.words == "这个太硬了吧" and "一句话中间" in first.warning
    assert [(Path(s.path).name, round(s.start_s, 1), round(s.end_s, 1)) for s in first.sides] == [("a.mp4", 5.0, 7.0), ("a.mp4", 9.0, 11.0)]
    assert second.sides == []                            # nothing comes before it
    assert world.model.clips[0] == "1. 0:00.0–0:10.0 a" and len(world.model.clips) == 5   # a gap is no clip

    reply = _answer(world, question, "应用")
    assert isinstance(reply, str) and "剪好了：\n1. 删掉 0:06.0–0:08.0" in reply and "“项目 · 助手 v2”" in reply
    assert _length(world, "项目 · 助手 v2") == 1000 - 90 and _length(world, "项目") == 1000
    (edit,) = world.store.get_edits(world.sid)
    assert [e.op for e in edit.cuts] == ["delete", "delete"] and not edit.added


def test_some_of_the_cuts(world: SimpleNamespace) -> None:
    question = _asks(world, "剪三刀", CutRequest("delete", 0, 1), CutRequest("split", 5), CutRequest("delete", 7, 9))
    shorter = _answer(world, question, "第 1 条不要")
    assert [e.op for e in shorter.edits] == ["split", "delete"] and "准备改 2 处" in shorter.question
    _answer(world, shorter, "应用：2")
    assert _length(world, "项目 · 助手 v2") == 1000 - 60
    assert _answer(world, question, "取消") == "好，没有改动。" and len(world.fcp.sent) == 1


def test_the_list_can_be_corrected(world: SimpleNamespace) -> None:
    question = _asks(world, "删掉 0:06 到 0:08", CutRequest("delete", 6, 8))
    world.model.asked, world.model.requests = Instruction(""), [CutRequest("delete", 6, 9)]
    again = _answer(world, question, "到 0:09")
    assert world.model.before == ["1. 删掉 0:06.0–0:08.0（2.0 秒）"] and again.edits[0].end_s == 9
    world.model.asked = Instruction("add")                # or something else altogether
    assert "加了" in _answer(world, question, "0:05–0:09 加个特效")


def test_a_project_changed_in_the_meantime_is_listed_again(world: SimpleNamespace) -> None:
    question = _asks(world, "删掉 0:06 到 0:08", CutRequest("delete", 6, 8))
    next(world.fcp.root.iter("project")).set("modDate", "2026-01-09 09:00:00 +1100")
    again = _answer(world, question, "应用")
    assert again.kind == ASK_CUTS and "刚才又改过" in again.question and not world.fcp.sent
    assert "剪好了" in _answer(world, again, "应用")


def test_effects_on_a_cut_can_be_added_again(world: SimpleNamespace) -> None:
    question = _asks(world, "删掉 0:04 到 0:05", CutRequest("delete", 4, 5))
    assert "特效整组去掉：突然推镜+花字 太硬了" in question.question
    reply = _answer(world, question, "应用")
    assert reply.kind == ASK_READD and "要在新位置重新加上吗" in reply.question and not world.renderer.jobs
    assert _ours(world, "项目 · 助手 v2") == [] and world.store.get_edits(world.sid)[0].removed[0].key == KEY1
    assert _answer(world, reply, "不用") == "好，不加。" and len(world.fcp.sent) == 1
    assert "加了：0:0" in _answer(world, reply, "重新加上")
    (job,) = world.renderer.jobs
    assert (job.template, job.text) == ("punch-in", "太硬了") and world.model.offered == ["punch-in"]
    assert world.service.answered(world.sid, reply, "把 0:10 的换掉") == "把 0:10 的换掉"


def test_nothing_is_added_by_itself_after_a_cut(world: SimpleNamespace) -> None:
    question = _asks(world, "删掉 0:07 到 0:08", CutRequest("delete", 7, 8))
    assert isinstance(_answer(world, question, "应用"), str) and not world.renderer.jobs


def test_another_one_finds_the_effect_after_a_cut(world: SimpleNamespace) -> None:
    world.model.ideas = [Suggestion(0, "exclaim-head", "", "哇"), Suggestion(0, "punch-in", "", "气")]
    world.model.asked = Instruction("add")
    world.say("0:06–0:10 加个特效")
    placed = world.store.get_edits(world.sid)[0].added[0].start_s
    question = _asks(world, "删掉 0:00 到 0:02", CutRequest("delete", 0, 2))
    _answer(world, question, "应用")
    world.say("换一个")
    assert abs(world.store.get_edits(world.sid)[-1].added[0].start_s - (placed - 2)) < 2.5


def test_what_cannot_be_cut_is_explained(world: SimpleNamespace) -> None:
    assert "只有 5 段，没有第 9 段" in _asks(world, "删掉第 9 段", CutRequest("delete", clip=8))
    assert "剪不了这么多" in _asks(world, "第 1 段剪掉 20 秒", CutRequest("trim", clip=0, seconds=20))
    assert "不能放长" in _asks(world, "第 1 段放长 2 秒", CutRequest("trim", clip=0, seconds=-2))
    assert "不用挪" in _asks(world, "第 1 段挪到最前", CutRequest("move", clip=0, to="start"))
    assert "只有 0:33.4 长" in _asks(world, "删掉 5:00 到 6:00", CutRequest("delete", 300, 360))
    assert "什么也不会变" in _asks(world, "全删掉", CutRequest("delete", 0, 99))
    question = _asks(world, "剪一下")
    assert question.kind == "assist_ask" and "想剪哪里" in question.question and not world.fcp.sent


# ── changing an effect that is there ─────────────────────────────


def _is_sparkle(world: SimpleNamespace, xml: str, **more: Any) -> SimpleNamespace:
    write_json(world.tmp / "lib/2026-01-01/effects/a/applied.json", {"items": [{
        "cache_key": KEY1, "effect": "sparkle-eyes", "at_s": RECORD.at_s, "duration_s": RECORD.dur_s, "text": "要打扮好看", "keys": [],
        **more}]})
    world.fcp.root = ET.fromstring(xml)
    return world


@pytest.fixture
def sparkle(world: SimpleNamespace) -> SimpleNamespace:
    """The effect on the timeline is big eyes with stars, in three layers."""
    return _is_sparkle(world, layered(ET.tostring(world.fcp.root, encoding="unicode").replace(" />", "/>")),
                       layers=["eyes", "stars", "words"])


def _layers(world: SimpleNamespace, project: str) -> list[tuple[str, str]]:
    timeline = open_project(world.fcp.root, "事件", project)
    assert timeline is not None
    return [(e.key, layer) for e in timeline.effects(world.effects.record_of) for layer, _ in e.layers]


def test_a_picture_never_swaps_an_effect_for_itself(sparkle: SimpleNamespace) -> None:
    """“我只想要背后的星星但是不用大眼” with a screenshot brought the same effect back with other words."""
    sparkle.model.asked = Instruction("replace", start_s=3, existing=[0])
    sparkle.model.shown = PictureMatch("眼睛贴纸，周围有星光", "sparkle-eyes")
    sparkle.model.ideas = [Suggestion(0, "sparkle-eyes", "", "今天超好看")]
    reply = sparkle.say("0:03 特效我只想要背后的星星但是不用大眼", Path("p.jpg"))
    assert not sparkle.fcp.sent and not sparkle.renderer.jobs and isinstance(reply, PendingClarification)


def test_only_a_part_of_an_effect_goes(sparkle: SimpleNamespace) -> None:
    sparkle.model.asked = Instruction("adjust", start_s=3, existing=[0], leave_out=["大眼", "花字"], behind=True)
    before = open_project(sparkle.fcp.root, "事件", "项目").effects(sparkle.effects.record_of)[0]
    before.layers[2][1].set("enabled", "0")                 # something the user did to the caption
    reply = sparkle.say("0:03 特效我只想要背后的星星但是不用大眼", Path("p.jpg"))
    assert sparkle.model.placed == ["0:03 闪亮大眼 要打扮好看【大眼、星星、花字】"]
    (job,) = sparkle.renderer.jobs
    assert (job.template, job.text, job.at_s) == ("sparkle-eyes", "要打扮好看", RECORD.at_s)   # the caption was not mentioned
    assert job.tweak == EffectTweak(behind=True, seed=KEY1)
    assert "改了：0:03" in reply and "去掉大眼，把星星放到人物后面" in reply and "去掉了" not in reply and "图里是" not in reply
    (after,) = open_project(sparkle.fcp.root, "事件", "项目 · 助手 v2").effects(sparkle.effects.record_of)
    assert (after.key, after.start, after.dur, len(after.sounds)) == (job.key, before.start, before.dur, len(before.sounds))
    assert [(layer, e.get("lane"), e.get("enabled")) for layer, e in after.layers] == [("stars", "5", None), ("words", "6", "0")]
    edit = sparkle.store.get_edits(sparkle.sid)[0]
    assert not edit.added and not edit.removed and edit.changed[0].key == job.key
    # What was changed before stays that way.
    sparkle.model.asked = Instruction("adjust", text="真好看")
    sparkle.say("花字改成真好看")
    last = sparkle.renderer.jobs[-1]
    assert last.tweak == job.tweak and last.text == "真好看"
    assert _layers(sparkle, "项目 · 助手 v3") == [(last.key, "stars"), (last.key, "words")]
    # A layer goes without drawing anything, and the caption can come back.
    sparkle.model.asked = Instruction("adjust", start_s=3, leave_out=["花字"])
    sparkle.say("0:03 不要花字")
    assert sparkle.model.placed == ["0:03 闪亮大眼 真好看【星星、花字】"] and len(sparkle.renderer.jobs) == 2
    assert _layers(sparkle, "项目 · 助手 v4") == [(last.key, "stars")]
    sparkle.model.asked = Instruction("adjust", start_s=3, text="又来了")
    sparkle.say("0:03 加上花字：又来了")
    assert sparkle.model.placed == ["0:03 闪亮大眼【星星】"]
    assert _layers(sparkle, "项目 · 助手 v5") == [(sparkle.renderer.jobs[-1].key, "stars"), (sparkle.renderer.jobs[-1].key, "words")]


def test_removing_an_effect_takes_all_layers_and_the_sound_they_share(sparkle: SimpleNamespace) -> None:
    sparkle.model.asked = Instruction("remove", start_s=3)
    sparkle.say("0:03 整个去掉")
    assert not _layers(sparkle, "项目 · 助手 v2")
    (removed,) = sparkle.store.get_edits(sparkle.sid)[0].removed
    assert removed.label == "闪亮大眼 要打扮好看"


def test_an_effect_from_before_layers_still_works_as_a_whole(world: SimpleNamespace) -> None:
    _is_sparkle(world, ET.tostring(world.fcp.root, encoding="unicode"))
    world.model.asked = Instruction("adjust", start_s=3, leave_out=["大眼"])
    assert "是以前做的" in world.say("0:03 不要大眼") and not world.fcp.sent and not world.renderer.jobs
    question = _asks(world, "删掉 0:04 到 0:05", CutRequest("delete", 4, 5))
    assert _answer(world, question, "应用").resume_state["effects"][0]["tweak"]["without"] == []
    assert not _layers(world, "项目 · 助手 v2")


@pytest.mark.parametrize(("asked", "why"), [
    (Instruction("adjust", start_s=3, other=["大一点"]), "大一点"), (Instruction("adjust", start_s=3, leave_out=["睫毛"]), "去掉睫毛"),
    (Instruction("adjust", start_s=3, leave_out=["大眼"], other=["晚半秒"]), "晚半秒"),
    (Instruction("adjust", start_s=3, leave_out=["大眼", "星星", "花字"]), "什么也不剩"), (Instruction("adjust", start_s=3), "没看出要改"),
])
def test_what_cannot_be_changed_is_said_and_nothing_is_made(sparkle: SimpleNamespace, asked: Instruction, why: str) -> None:
    sparkle.model.asked = asked
    reply = sparkle.say("0:03 的特效改一下字")
    assert reply.kind == ASK_CHANGE and why in reply.question and "项目没有改动" in reply.question
    assert reply.options == ["去掉大眼", "去掉星星", "去掉花字", "把星星放到人物后面", "换成别的特效", "整个去掉", "取消"]
    assert not sparkle.fcp.sent and not sparkle.renderer.jobs and not sparkle.store.get_edits(sparkle.sid)
    assert sparkle.service.answered(sparkle.sid, reply, "去掉大眼") == "0:03 去掉大眼"
    assert sparkle.service.answered(sparkle.sid, reply, "0:07 加个特效") == "0:07 加个特效"
    assert sparkle.say(sparkle.service.answered(sparkle.sid, reply, "取消")) == "好，没有改动。"


def test_other_effects_can_lose_or_change_their_caption(world: SimpleNamespace) -> None:
    world.model.asked = Instruction("adjust", start_s=3, text="贵死了")
    world.say("0:03 的字改成贵死了")
    timeline = open_project(world.fcp.root, "事件", "项目 · 助手 v2")
    assert timeline is not None and world.renderer.jobs[-1].text == "贵死了"
    assert timeline.clips[0].element.find("adjust-transform") is not None         # the zoom stays
    world.model.asked = Instruction("adjust", start_s=3, behind=True)
    assert "把它放到人物后面" in world.say("0:03 的放到人后面").question and len(world.fcp.sent) == 1


def test_a_changed_effect_comes_back_changed_after_a_cut(sparkle: SimpleNamespace) -> None:
    host = next(e for e in sparkle.fcp.root.iter("asset-clip") if e.find("title") is not None)
    host.remove(host.find("title"))                         # it would be in the way of anything new,
    host.remove(host.find("adjust-transform"))              # and so would a picture that was moved
    sparkle.model.asked = Instruction("adjust", start_s=3, leave_out=["大眼"], behind=True)
    sparkle.say("0:03 不要大眼，星星放人后面")
    assert sparkle.store.get_edits(sparkle.sid)[0].changed
    question = _asks(sparkle, "删掉 0:04 到 0:05", CutRequest("delete", 4, 5))
    ask = _answer(sparkle, question, "应用")
    assert len(ask.resume_state["effects"]) == 1 and not _layers(sparkle, "项目 · 助手 v3")
    assert "加了" in _answer(sparkle, ask, "重新加上")
    job = sparkle.renderer.jobs[-1]
    assert job.tweak.behind and _layers(sparkle, "项目 · 助手 v4") == [(job.key, "stars"), (job.key, "words")]


@pytest.mark.parametrize(("said", "left"), [("0:03 的大眼去掉", ["stars", "words"]), ("0:03 整个去掉", None), ("去掉 0:03 的大眼特效", None),
                                            ("去掉 0:03 闪亮大眼", None)])
def test_removing_a_part_never_removes_the_whole_effect(sparkle: SimpleNamespace, said: str, left: list[str] | None) -> None:
    sparkle.model.asked = Instruction("remove", start_s=3)
    sparkle.say(said)
    assert not sparkle.renderer.jobs and [x for _, x in _layers(sparkle, "项目 · 助手 v2")] == (left or [])
    assert bool(sparkle.store.get_edits(sparkle.sid)[0].removed) == (left is None)


def test_a_plain_caption_is_added_reworded_recoloured_and_removed(world: SimpleNamespace) -> None:
    model, jobs = world.model, world.renderer.jobs
    model.asked = Instruction("add", 15, 19, effect="caption-pop", text="今天真好看", colour="#FF8AC4")
    assert "花字 今天真好看" in world.say("0:15–0:19 加个粉色花字：今天真好看")
    assert (jobs[-1].template, jobs[-1].text, jobs[-1].tweak) == ("caption-pop", "今天真好看", EffectTweak(colour="#FF8AC4"))
    model.asked = Instruction("adjust", text="超级好看")
    world.say("花字改成超级好看")
    assert (jobs[-1].text, jobs[-1].tweak.colour) == ("超级好看", "#FF8AC4")
    model.asked = Instruction("adjust", colour="#FFFFFF", existing=[0, 1])       # both have words: the last one is meant
    assert "换颜色" in world.say("改成白色")
    assert (jobs[-1].text, jobs[-1].tweak.colour) == ("超级好看", "#FFFFFF")
    count = len(jobs)
    model.asked = Instruction("adjust", leave_out=["花字"])
    assert "去掉了" in world.say("花字不要了") and len(jobs) == count
    left = open_project(world.fcp.root, "事件", world.store.get_edits(world.sid)[-1].to_project)
    assert left is not None and [e.record.effect for e in left.effects(world.effects.record_of)] == ["punch-in"]


def test_only_the_plain_caption_has_a_choice_of_colour(world: SimpleNamespace) -> None:
    world.model.asked = Instruction("adjust", start_s=3, colour="#FF8AC4")
    assert "换颜色" in world.say("0:03 的特效改成粉色").question and not world.fcp.sent
    world.model.asked = Instruction("add", 15, 19, effect="speed-lines", text="冲", colour="#FF8AC4")
    assert "只有“花字”能选颜色" in world.say("0:15–0:19 加个粉色速度线") and world.renderer.jobs[-1].tweak == EffectTweak()


def test_a_single_part_is_added_only_by_name(world: SimpleNamespace) -> None:
    world.model.ideas = [Suggestion(0, "sparkle-eyes-stars", "", ""), Suggestion(0, "fire-eyes", "", "气")]
    world.say("0:05–0:10 加个特效")
    assert world.renderer.jobs[-1].template == "fire-eyes" and not [e for e in world.model.offered if TEMPLATES[e].of]

    world.model.asked = Instruction("add", effect="sparkle-eyes-stars")
    reply = world.say("0:05–0:10 加个星星")
    assert world.renderer.jobs[-1].template == "sparkle-eyes-stars" and re.search("加了：0:0.–0:0. 星星\n", reply)
    key = world.renderer.jobs[-1].key
    world.model.asked = Instruction("adjust", behind=True)
    assert "把星星放到人物后面" in world.say("放到人物后面")
    assert world.renderer.jobs[-1].tweak == EffectTweak(behind=True, seed=key)


def test_a_single_part_that_is_switched_off_is_not_used(world: SimpleNamespace) -> None:
    world.effects.library.set_enabled("sparkle-eyes-stars", False)
    world.model.asked = Instruction("add", effect="sparkle-eyes-stars")
    assert "“星星”在特效库里关掉了" in world.say("0:05–0:10 加个星星")
    assert not world.renderer.jobs and not world.fcp.sent


def _spans(world: SimpleNamespace, project: str) -> list[tuple[str, float, float]]:
    timeline = open_project(world.fcp.root, "事件", project)
    assert timeline is not None
    return [(e.record.effect, round(float(e.start), 1), round(float(e.end), 1)) for e in timeline.effects(world.effects.record_of)]


def test_several_named_effects_go_on_top_of_each_other(world: SimpleNamespace) -> None:
    world.model.asked = Instruction("add", effect="caption-pop", also=["sparkle-eyes", "gloom-cloud-rain"], text="真好看")
    reply = world.say("0:06–0:10 加闪亮大眼、雨和一行花字真好看")
    # One caption for all, on top; nothing covers anything else in time but in lanes.
    assert [(j.template, j.text) for j in world.renderer.jobs] == [("sparkle-eyes", ""), ("gloom-cloud-rain", ""), ("caption-pop", "真好看")]
    first, *more = [s for s in _spans(world, "项目 · 助手 v2") if s[0] != "punch-in"]
    assert len(more) == 2 and all(abs(m[1] - first[1]) <= .2 for m in more)
    timeline = open_project(world.fcp.root, "事件", "项目 · 助手 v2")
    lanes = [int(e.get("lane")) for p in timeline.effects(world.effects.record_of) if p.key != KEY1 for _, e in p.layers]
    assert len(set(lanes)) == len(lanes) == 4            # eyes and stars, rain, caption
    top = max((p for p in timeline.effects(world.effects.record_of)), key=lambda p: int(p.layers[-1][1].get("lane")))
    assert top.record.effect == "caption-pop" and reply.count("；") >= 2


def test_a_named_effect_goes_on_top_of_one_that_is_there(world: SimpleNamespace) -> None:
    world.model.asked = Instruction("add", effect="fire-eyes", text="气")
    world.say("0:06 加个气到冒火")
    world.model.asked = Instruction("add", effect="gloom-cloud")
    world.model.ideas = [Suggestion(0, "gloom-cloud", "", "郁闷")]
    assert "加了" in world.say("0:06 再加个乌云")
    assert world.renderer.jobs[-1].text == ""            # there are words already
    fire, cloud = [s for s in _spans(world, "项目 · 助手 v3") if s[0] != "punch-in"]
    assert fire[1] < cloud[2] and cloud[1] < fire[2]
    world.model.asked = Instruction("add", effect="sparkle-eyes-stars")
    world.say("0:00–0:10 加个星星")                      # a range: there is room beside the others
    assert _spans(world, "项目 · 助手 v4")[0][0] == "sparkle-eyes-stars"
    world.model.asked = Instruction("add", effect="gloom-cloud")
    sent = len(world.fcp.sent)
    assert "那里已经有“头顶乌云”了" in world.say("0:06 加个乌云")
    world.model.asked = Instruction("add", effect="caption-pop", text="好气")
    assert "“气到冒火”已经有花字" in world.say("0:06 加一行花字：好气")
    world.model.asked = Instruction("add", effect="screen-shake")
    assert "“震屏”会移动画面" in world.say("0:06 加个震屏")
    world.model.asked = Instruction("add")               # nobody asked for a stack
    assert "已经有特效了" in world.say("0:06 加个特效")
    assert len(world.fcp.sent) == sent


def test_what_cannot_be_stacked_is_left_out_and_said(world: SimpleNamespace) -> None:
    world.model.asked = Instruction("add", effect="sparkle-eyes-stars", also=["screen-shake"])
    reply = world.say("0:06–0:10 加星星和震屏")
    assert "加了：0:0" in reply and "没加上“震屏”：“震屏”会移动画面" in reply
    assert [s[0] for s in _spans(world, "项目 · 助手 v2")] == ["punch-in", "sparkle-eyes-stars"]
    world.renderer.impossible = {"fire-eyes", "gloom-cloud"}
    world.model.asked = Instruction("add", effect="fire-eyes", also=["gloom-cloud"])
    reply = world.say("0:06–0:10 加冒火和乌云")
    assert reply.startswith("都没加上") and "“气到冒火”" in reply and "“头顶乌云”" in reply and len(world.fcp.sent) == 1


def test_one_of_a_stack_is_swapped_and_the_rest_stays(world: SimpleNamespace) -> None:
    world.model.asked = Instruction("add", effect="fire-eyes", also=["sparkle-eyes-stars"], text="气")
    world.say("0:06–0:10 加冒火和星星")
    world.model.ideas = [Suggestion(0, "screen-shake", "", ""), Suggestion(0, "fire-eyes", "", ""), Suggestion(0, "tear-falls", "", "哭")]
    assert "加了" in world.say("换一个")
    after = [s for s in _spans(world, "项目 · 助手 v3") if s[0] != "punch-in"]
    assert {s[0] for s in after} == {"fire-eyes", "tear-falls"} and world.renderer.jobs[-1].text == ""


@pytest.mark.parametrize("lowest", ["fire-eyes", "gloom-cloud"])
def test_a_stack_comes_back_together_after_a_cut(world: SimpleNamespace, lowest: str) -> None:
    """The longer cloud alone has no room at the new place; beside the fire it has."""
    other = {"fire-eyes": "gloom-cloud", "gloom-cloud": "fire-eyes"}[lowest]
    world.model.asked = Instruction("add", effect=lowest, also=[other], text="气")
    world.say("0:07–0:10 加冒火和乌云")
    begin = _spans(world, "项目 · 助手 v2")[-1][1]
    question = _asks(world, "删一点", CutRequest("delete", begin + 1, begin + 1.2))
    asked = _answer(world, question, "应用")
    assert len(asked.resume_state["effects"]) == 2
    jobs = len(world.renderer.jobs)
    _answer(world, asked, "重新加上")
    assert sorted((j.template, j.text) for j in world.renderer.jobs[jobs:]) == sorted([(lowest, "气"), (other, "")])
    one, two = [s for s in _spans(world, world.store.get_target(world.sid).project) if s[0] != "punch-in"]
    assert abs(one[1] - two[1]) <= .2 or abs(one[2] - two[2]) <= .2     # the clip may end too soon for the longer one


# ── the user's own sounds ────────────────────────────────────────


@pytest.fixture
def noisy(world: SimpleNamespace) -> SimpleNamespace:
    """The world with three sounds in the library; the assistant takes every message to be about them."""
    def add(name: str, **more: Any) -> str:
        made = world.tmp / f"made-{name}"
        made.mkdir()
        (made / "sound.wav").write_bytes(b"w")
        return world.sounds.add(made, name=name, duration_s=1.5, **more).id

    world.ids = {n: add(n, gain_db=g) for n, g in (("鸭子叫", -3.0), ("偷袭", 2.0), ("爆炸", 0.0))}
    world.model.asked = Instruction("sound")

    def ask(text: str, *requests: SoundRequest) -> Any:
        world.model.sound_requests = list(requests)
        return world.say(text)

    world.ask = ask
    return world


def _sounds(world: SimpleNamespace, project: str) -> list[tuple[float, str, float]]:
    timeline = open_project(world.fcp.root, "事件", project)
    assert timeline is not None
    names = {i: n for n, i in world.ids.items()}
    return [(round(float(s.start), 1), names[s.id], s.gain_db) for s in timeline.sounds()]


def test_a_sound_is_added_where_it_was_asked_for(noisy: SimpleNamespace) -> None:
    duck = noisy.ids["鸭子叫"]
    before = _ours(noisy, "项目")
    reply = noisy.ask("0:03.2 加个鸭子叫", SoundRequest("add", duck, 3.2))
    assert _sounds(noisy, "项目 · 助手 v2") == [(3.2, "鸭子叫", -3.0)] and _sounds(noisy, "项目") == []
    assert "加了：0:03–0:04 音效“鸭子叫”" in reply and _ours(noisy, "项目 · 助手 v2") == before
    clip = noisy.fcp.sent[-1].find(".//asset-clip[note='CutFinder 音效 " + duck + "']")
    assert clip is not None and clip.get("lane") == "-3"         # below the effect's own sounds
    assert noisy.sounds.get(duck).used and not noisy.sounds.get(noisy.ids["爆炸"]).used


def test_a_sound_can_go_with_words(noisy: SimpleNamespace) -> None:
    duck = noisy.ids["鸭子叫"]
    noisy.service._footage.lines = lambda path, a, b: (7, [Segment(start_s=6, end_s=8, text="这个，好吃吧")], True) \
        if path.name == "a.mp4" and a < 6 < b else (0, [], True)
    noisy.ask("说好吃的时候加个鸭子叫", SoundRequest("add", duck, words="好吃"))
    assert _sounds(noisy, "项目 · 助手 v2") == [(5.8, "鸭子叫", -3.0)]       # a.mp4 starts at its second 1; 2 of 5 characters in
    assert "没有找到" in noisy.ask("说难吃的时候加个鸭子叫", SoundRequest("add", duck, words="难吃"))
    noisy.service._footage.lines = lambda path, a, b: (7, [Segment(start_s=a, end_s=b, text="好吃")], True)
    often = noisy.ask("说好吃的时候加个鸭子叫", SoundRequest("add", duck, words="好吃"))
    assert isinstance(often, PendingClarification) and "不止一次" in often.question


def test_a_fitting_sound_is_picked_and_can_be_swapped(noisy: SimpleNamespace) -> None:
    noisy.sounds.change(noisy.ids["爆炸"], enabled=False)
    noisy.ask("0:05 加个搞笑音效", SoundRequest("add", start_s=5.0))
    assert set(noisy.model.offered_sounds) == {"鸭子叫", "偷袭"} and noisy.model.heard == ["这个太硬了吧"] * 1
    first = _sounds(noisy, "项目 · 助手 v2")[0][1]
    noisy.say("换一个")
    (at, second, _), = _sounds(noisy, "项目 · 助手 v3")
    assert at == 5.0 and {first, second} == {"鸭子叫", "偷袭"}
    assert "没有挑出" in noisy.say("换一个")                       # both were tried, the third is switched off


def test_in_a_range_the_sound_goes_where_it_suits(noisy: SimpleNamespace) -> None:
    noisy.model.quote = "硬"
    noisy.ask("0:05–0:09 加个音效", SoundRequest("add", start_s=5.0, end_s=9.0))
    (at, _, _), = _sounds(noisy, "项目 · 助手 v2")
    assert at == pytest.approx(5 + 4 * 3 / 6, abs=.1)


def test_only_the_sound_that_is_meant_changes(noisy: SimpleNamespace) -> None:
    duck, sneak = noisy.ids["鸭子叫"], noisy.ids["偷袭"]
    noisy.ask("加两个", SoundRequest("add", duck, 3.0), SoundRequest("add", duck, 12.0))
    noisy.ask("0:12 的换成偷袭", SoundRequest("replace", sneak, 12.0))
    assert _sounds(noisy, "项目 · 助手 v3") == [(3.0, "鸭子叫", -3.0), (12.0, "偷袭", 2.0)]
    reply = noisy.ask("小声一点，晚 0.5 秒", SoundRequest("adjust", volume_db=-4, shift_s=.5))   # the one worked on last
    assert _sounds(noisy, "项目 · 助手 v4") == [(3.0, "鸭子叫", -3.0), (12.5, "偷袭", -2.0)]
    assert "音效“偷袭”：小声 4 分贝，晚 0.5 秒" in reply
    noisy.ask("去掉 0:03 的音效", SoundRequest("remove", start_s=3.0))
    assert _sounds(noisy, "项目 · 助手 v5") == [(12.5, "偷袭", -2.0)]
    assert _ours(noisy, "项目 · 助手 v5") == _ours(noisy, "项目")          # the effect and its sounds are still there


@pytest.mark.parametrize("request_, why", [
    (SoundRequest("add"), "想加在哪里"),
    (SoundRequest("add", start_s=99.0), "没有这一段"),
    (SoundRequest("remove", start_s=3.0), "附近没有"),
    (SoundRequest("adjust", volume_db=3), "还没有音效库里的音效"),
])
def test_what_cannot_be_done_with_a_sound_is_said(noisy: SimpleNamespace, request_: SoundRequest, why: str) -> None:
    reply = noisy.ask("音效", request_)
    assert why in (reply.question if isinstance(reply, PendingClarification) else reply) and not noisy.fcp.sent


def test_a_sound_that_is_switched_off_is_not_used(noisy: SimpleNamespace) -> None:
    noisy.sounds.change(noisy.ids["爆炸"], enabled=False)
    assert "关掉了" in noisy.ask("0:03 加爆炸", SoundRequest("add", noisy.ids["爆炸"], 3.0)) and not noisy.fcp.sent


def test_a_sound_on_a_cut_can_be_added_again(noisy: SimpleNamespace) -> None:
    noisy.ask("0:12 加个鸭子叫", SoundRequest("add", noisy.ids["鸭子叫"], 12.0, volume_db=2))
    noisy.ask("0:16 加个偷袭", SoundRequest("add", noisy.ids["偷袭"], 16.0))
    noisy.model.asked = Instruction("cut")
    listed = _asks(noisy, "删掉 0:10 到 0:12.5", CutRequest("delete", 10.0, 12.5))
    assert "压在剪口上的音效去掉：音效“鸭子叫”" in listed.question
    asked = _answer(noisy, listed, "应用")
    assert isinstance(asked, PendingClarification) and "音效“鸭子叫”" in asked.question
    assert _sounds(noisy, "项目 · 助手 v4") == [(13.5, "偷袭", 2.0)]
    _answer(noisy, asked, "重新加上")
    assert _sounds(noisy, "项目 · 助手 v5") == [(10.0, "鸭子叫", -1.0), (13.5, "偷袭", 2.0)]


def test_a_sound_is_recognised_when_the_model_takes_it_for_something_else(noisy: SimpleNamespace) -> None:
    sneak = noisy.ids["偷袭"]
    noisy.model.asked = Instruction("add", start_s=3.0, effect="caption-pop", text="偷袭")
    noisy.ask("0:03 加一个偷袭", SoundRequest("add", sneak, 3.0))
    noisy.model.asked = Instruction("")
    noisy.ask("小声一点", SoundRequest("adjust", volume_db=-4))
    assert _sounds(noisy, "项目 · 助手 v3") == [(3.0, "偷袭", -2.0)]
    noisy.model.asked = Instruction("adjust", start_s=0.0, end_s=0.5)
    noisy.ask("晚 0.5 秒", SoundRequest("adjust", shift_s=0.5))
    assert _sounds(noisy, "项目 · 助手 v4") == [(3.5, "偷袭", -2.0)]
    noisy.model.asked = Instruction("")
    assert "没有改动" in noisy.ask("音乐小声一点", SoundRequest("adjust", volume_db=-4))
    hand = noisy.service._sounds
    bare = open_project(noisy.fcp.root, "事件", "项目")
    noisy.model.asked = Instruction("remove", start_s=3.5)
    assert "去掉了：0:03–0:04 音效“偷袭”" in noisy.ask("0:03.5 的偷袭去掉", SoundRequest("remove", start_s=3.5))
    for said in ("0:03 加个花字：偷袭", "0:03 加个爆炸头", "0:03 加个偷袭特效", "0:03 加个大头"):
        assert not hand.is_meant(said, {"爆炸头"}, None, bare), said
    assert hand.is_meant("0:03 来个爆炸音效吧", set(), None, bare) and not hand.is_meant("0:03 加个爆炸", {"爆炸"}, None, bare)


@pytest.mark.parametrize(("answer", "yes"), [
    ("重新加上", True), ("加回来", True), ("好，都加回去吧", True), ("Add them again", True), ("put it back", True),
    ("1:30 加上星星", False), ("加上乌云", False), ("再加一个星星", False)])
def test_ways_to_say_put_it_back(answer: str, yes: bool) -> None:
    from cutfinder.pipeline.assist_service import _PUT_BACK
    assert bool(_PUT_BACK.fullmatch(answer)) is yes


@pytest.fixture
def pictured(noisy: SimpleNamespace) -> SimpleNamespace:
    """... with a reaction and two cards. Every picture is 3 seconds long."""
    for name, kind in (("爽", "reaction"), ("五小时后", "card"), ("第二天", "card")):
        made = noisy.tmp / f"made-{name}"
        made.mkdir()
        for file in ("sound.wav", "picture.mov"):
            (made / file).write_bytes(b"x")
        noisy.ids[name] = noisy.sounds.add(made, name=name, kind=kind, duration_s=3).id
    return noisy


def _clip(world: SimpleNamespace, project: str, name: str) -> Any:
    timeline = open_project(world.fcp.root, "事件", project)
    assert timeline is not None
    return next((s for s in timeline.sounds() if s.id == world.ids[name]), None)


def test_a_reaction_covers_the_picture_when_named(pictured: SimpleNamespace) -> None:
    yes = pictured.ids["爽"]
    assert "反应画面“爽”" in pictured.ask("0:05 加个爽", SoundRequest("add", yes, 5.0))
    there = _clip(pictured, "项目 · 助手 v2", "爽")
    assert there.pictured and there.dur == 89 * F and there.element.find("adjust-conform").get("type") == "fill"
    assert int(there.element.get("lane")) > 1 and there.element.get("srcEnable") is None
    assert "只留声音" in pictured.ask("不要画面，只留声音", SoundRequest("adjust"))
    there = _clip(pictured, "项目 · 助手 v3", "爽")
    assert not there.pictured and there.element.get("lane").startswith("-") and round(there.start / F) == 150
    pictured.ask("0:08 加个爽，只要声音", SoundRequest("add", yes, 8.0))
    timeline = open_project(pictured.fcp.root, "事件", "项目 · 助手 v4")
    assert timeline is not None and [s.pictured for s in timeline.sounds()] == [False, False]


def test_a_picture_is_never_brought_along_unasked(pictured: SimpleNamespace) -> None:
    for name in ("鸭子叫", "偷袭", "爆炸"):
        pictured.sounds.change(pictured.ids[name], enabled=False)
    assert "音效“" in pictured.ask("0:05 加个合适的音效", SoundRequest("add", start_s=5.0))
    timeline = open_project(pictured.fcp.root, "事件", "项目 · 助手 v2")
    assert timeline is not None and not timeline.sounds()[0].pictured
    assert "反应画面“爽”" in pictured.ask("0:09 加个反应画面", SoundRequest("add", start_s=9.0))


def test_a_reaction_on_a_cut_comes_back_with_its_picture(pictured: SimpleNamespace) -> None:
    pictured.ask("0:05 加个爽", SoundRequest("add", pictured.ids["爽"], 5.0))
    question = _answer(pictured, _asks(pictured, "删掉 0:06 到 0:07", CutRequest("delete", 6.0, 7.0)), "应用")
    assert "反应画面“爽”" in question.question and _clip(pictured, "项目 · 助手 v3", "爽") is None
    _answer(pictured, question, "加回来")
    assert _clip(pictured, "项目 · 助手 v4", "爽").pictured


def test_a_card_is_confirmed_first_and_goes_between_two_shots(pictured: SimpleNamespace) -> None:
    later = pictured.ids["五小时后"]
    pictured.model.asked = Instruction("add", start_s=9.0, effect="caption-pop", text="五小时后")
    question = pictured.ask("0:09 插个五小时后的字卡", SoundRequest("add", later, 9.0))
    (edit,) = question.edits
    assert (edit.op, edit.start_s) == ("insert", pytest.approx(300 * float(F))) and "五小时后" in edit.label    # the nearest cut
    assert len(edit.sides) == 2 and not pictured.fcp.sent
    reply = _answer(pictured, question, "应用")
    card = _clip(pictured, "项目 · 助手 v2", "五小时后")
    assert card.is_card and round(card.start / F) == 300 and "字卡“五小时后”" in str(getattr(reply, "question", reply))
    assert pictured.sounds.get(later).used


@pytest.mark.parametrize(("text", "frame"), [
    ("第 2 段前面插个五小时后", 300), ("第二段和第三段之间插个五小时后", 600), ("Put the card before clip 2", 300),
    ("片头插个五小时后", 0), ("最后插个五小时后", 1000), ("0:04 就在这里切开插个五小时后", 120)])
def test_where_a_card_goes(pictured: SimpleNamespace, text: str, frame: int) -> None:
    question = pictured.ask(text, SoundRequest("add", pictured.ids["五小时后"], 4.0 if "0:04" in text else None))
    assert question.edits[0].start_s == pytest.approx(frame * float(F), abs=.02)


def test_a_listed_card_can_still_be_changed(pictured: SimpleNamespace) -> None:
    listed = pictured.ask("0:09 插个五小时后", SoundRequest("add", pictured.ids["五小时后"], 9.0))
    pictured.model.sound_requests = []                    # the place is read without the model
    moved = _answer(pictured, listed, "放到第 3 段前面")
    assert moved.edits[0].name == "五小时后" and moved.edits[0].start_s == pytest.approx(600 * float(F))
    assert "没看懂" in _answer(pictured, moved, "嗯这个嘛").question
    pictured.model.sound_requests = [SoundRequest("remove")]
    assert _answer(pictured, moved, "字卡不要了吧") == "好，没有改动。"
    other = _answer(pictured, moved, "换一个")
    assert other.edits[0].name == "第二天" and other.edits[0].start_s == pytest.approx(600 * float(F)) and not pictured.fcp.sent


def test_a_card_is_swapped_and_removed(pictured: SimpleNamespace) -> None:
    _answer(pictured, pictured.ask("0:09 插个五小时后", SoundRequest("add", pictured.ids["五小时后"], 9.0)), "应用")
    _answer(pictured, pictured.say("换一个"), "应用")
    assert _clip(pictured, "项目 · 助手 v3", "五小时后") is None
    card = _clip(pictured, "项目 · 助手 v3", "第二天")
    assert card.is_card and round(card.start / F) == 300
    assert "前面插一个" in pictured.ask("字卡晚一点", SoundRequest("adjust", existing=[0], shift_s=.2))
    assert "分开说" in pictured.ask("去掉字卡，0:02 加鸭子叫", SoundRequest("remove", existing=[0]),
                                SoundRequest("add", pictured.ids["鸭子叫"], 2.0))
    _answer(pictured, pictured.ask("去掉字卡"), "应用")            # clear enough without the model
    timeline = open_project(pictured.fcp.root, "事件", "项目 · 助手 v4")
    assert timeline is not None and not timeline.sounds() and round(timeline.end / F) == 1000


def _effect_sounds(world: SimpleNamespace, project: str) -> list[list[tuple[str, int, int]]]:
    """(file, start and length in frames) of the sounds of every effect."""
    timeline = open_project(world.fcp.root, "事件", project)
    assert timeline is not None
    return [sorted((str(media_path(timeline.asset(e))).split("/sounds/library/")[-1][13:] or "", round((
        effect.clip.start + seconds(e.get("offset")) - effect.clip.local) / F), round(timeline.length(e) / F)) for e in effect.sounds)
        for effect in timeline.effects(world.effects.record_of)]


@pytest.mark.parametrize(("text", "effect", "sound", "always"), [
    ("以后乌云都用偷袭这个声音", "gloom-cloud", "偷袭", True), ("把头顶乌云的音效换成鸭子叫", "gloom-cloud", "鸭子叫", True),
    ("乌云恢复原来的声音", "gloom-cloud", None, True), ("1:42 乌云的声音换成偷袭", "gloom-cloud", "偷袭", False),
    ("1:42 特效的声音换成偷袭", None, "偷袭", False), ("以后爆炸头用偷袭的声音", "thunder-hair-hair", "偷袭", True),
    ("From now on use 偷袭 as the sound for the gloom cloud", "gloom-cloud", "偷袭", True)])
def test_asks_for_the_sound_of_an_effect(noisy: SimpleNamespace, text: str, effect: str | None, sound: str | None, always: bool) -> None:
    wish = noisy.service._effect_sounds.read(text)
    assert (wish.effect and wish.effect.id, wish.sound and wish.sound.name, wish.always) == (effect, sound, always)


@pytest.mark.parametrize("text", [
    "1:30 加个乌云和偷袭的声音", "1:32 的音效换成偷袭", "把偷袭换成鸭子叫", "以后不要用震屏", "以后 vlog 都用轻松的音效", "1:42 乌云的声音小一点", "换一个"])
def test_other_requests_are_not_about_the_sound_of_an_effect(noisy: SimpleNamespace, text: str) -> None:
    assert noisy.service._effect_sounds.read(text) is None


def test_an_effect_gets_another_sound_from_now_on(noisy: SimpleNamespace) -> None:
    old = _effect_sounds(noisy, "项目")
    question = noisy.say("以后突然推镜都用偷袭的声音")
    assert question.kind == ASK_RESOUND and "已有的项目没有动" in question.question and "1 个“突然推镜+花字”：0:03" in question.question
    assert noisy.effects.library.sounds() == {"punch-in": noisy.ids["偷袭"]} and not noisy.fcp.sent
    assert _answer(noisy, question, "不用") == "好，项目里的不动。" and not noisy.fcp.sent
    assert "声音换成“偷袭”" in _answer(noisy, question, "都换")
    # At the moment of the loudest of its own, one and a half seconds long, and never longer than the effect.
    assert _effect_sounds(noisy, "项目 · 助手 v2") == [[("sound.wav", 90, 44)]] and _effect_sounds(noisy, "项目") == old
    assert _ours(noisy, "项目 · 助手 v2") == _ours(noisy, "项目") and noisy.sounds.get(noisy.ids["偷袭"]).used

    noisy.model.asked = Instruction("add")                # one that is added now plays it as well
    noisy.model.ideas = [Suggestion(0, "punch-in", "", "气")]
    noisy.say("0:12–0:18 加个特效")
    assert [[s[0] for s in e] for e in _effect_sounds(noisy, "项目 · 助手 v3")] == [["sound.wav"], ["sound.wav"]]
    noisy.sounds.change(noisy.ids["偷袭"], enabled=False)
    assert noisy.effects.own_sound("punch-in") is None      # switched off: its own again


def test_one_place_can_sound_different(noisy: SimpleNamespace) -> None:
    assert "声音换成“偷袭”" in noisy.say("0:04 推镜的声音换成偷袭")
    assert noisy.effects.library.sounds() == {} and _effect_sounds(noisy, "项目 · 助手 v2") == [[("sound.wav", 90, 44)]]
    for name in ("Impact Knock.caf", "Impact Hit.caf"):
        (noisy.tmp / "Impacts & Crashes").mkdir(exist_ok=True)
        (noisy.tmp / "Impacts & Crashes" / name).write_bytes(b"c")
    assert "用回自带的音效" in noisy.say("0:04 推镜恢复原来的声音")
    assert [s[1] for s in _effect_sounds(noisy, "项目 · 助手 v3")[0]] == [105, 90]


def _cut_and_add_again(world: SimpleNamespace) -> None:
    listed = _asks(world, "删掉 0:04 到 0:05", CutRequest("delete", 4, 5))
    assert "加了：" in _answer(world, _answer(world, listed, "应用"), "重新加上")


def test_an_effect_on_a_cut_comes_back_with_the_sound_of_that_place(noisy: SimpleNamespace) -> None:
    noisy.say("0:04 推镜的声音换成偷袭")
    noisy.sounds.change(noisy.ids["偷袭"], enabled=False)     # what is in a project plays on
    _cut_and_add_again(noisy)
    (played,) = _effect_sounds(noisy, "项目 · 助手 v4")
    timeline = open_project(noisy.fcp.root, "事件", "项目 · 助手 v4")
    assert timeline is not None and [s[0] for s in played] == ["sound.wav"]
    (sound,) = timeline.effects(noisy.effects.record_of)[0].sounds
    assert noisy.ids["偷袭"] in str(media_path(timeline.asset(sound)))
    assert noisy.effects.library.sounds() == {} and not noisy.store.get_edits(noisy.sid)[-1].warnings


def test_an_effect_on_a_cut_keeps_its_own_sounds_when_the_library_has_another(noisy: SimpleNamespace) -> None:
    for name in ("Impact Knock.caf", "Impact Hit.caf"):
        (noisy.tmp / "Impacts & Crashes").mkdir(exist_ok=True)
        (noisy.tmp / "Impacts & Crashes" / name).write_bytes(b"c")
    noisy.say("0:04 推镜恢复原来的声音")
    noisy.effects.library.set_sound("punch-in", noisy.ids["偷袭"])
    _cut_and_add_again(noisy)
    (played,) = _effect_sounds(noisy, "项目 · 助手 v4")
    assert len(played) == 2 and "sound.wav" not in [name for name, *_ in played]
