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
from cutfinder.cutplan.fcp_timeline import NOTE, open_project
from cutfinder.domain.models import EffectTweak, FcpTarget, PendingClarification, Segment
from cutfinder.effects.catalog import TEMPLATES
from cutfinder.effects.library import EffectLibrary, write_json
from cutfinder.pipeline.assist_service import ASK_CHANGE, ASK_CUTS, ASK_READD, ASK_VERSION, AssistService
from cutfinder.pipeline.effects_service import EffectsService
from cutfinder.ports.assist import CutRequest, Instruction, Look, PictureMatch, Suggestion
from cutfinder.ports.effects import EffectUnavailable, Rendered, RenderJob
from cutfinder.ports.fcp import FcpError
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

    def cuts(self, text: str, clips: list[str], before: list[str]) -> list[CutRequest]:
        self.clips, self.before = clips, before
        return self.requests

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
