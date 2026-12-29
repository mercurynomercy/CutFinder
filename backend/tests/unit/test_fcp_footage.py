"""Clips added back to the rough cut, put into the Final Cut Pro project as it is now."""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from cutfinder.adapters.ffmpeg_probe import FfmpegProbe
from cutfinder.cutplan.fcp_cut import Insert, cut
from cutfinder.cutplan.fcp_edit import as_new_project
from cutfinder.cutplan.fcp_footage import footage_clip, places
from cutfinder.cutplan.fcp_timeline import open_project, seconds
from cutfinder.cutplan.fcpxml import MediaInfo
from cutfinder.domain.models import CutPlan, FcpTarget, PendingClarification, Shot
from cutfinder.pipeline.assist_service import ASK_CUTS, INSERT_ADDED
from cutfinder.pipeline.cutplan_service import CutPlanService
from tests.unit.fcp_sample import F, record_of, sample
from tests.unit.test_assist_service import world  # noqa: F401 — a fixture
from tests.unit.test_fcp_edit import _DTD

DAY, NEXT = "2026-04-25", "2026-04-26"
A, B = "/v/素材/a.mp4", "/v/b.mp4"


def _shot(cid: int, path: str, start: float, end: float, day: str = DAY, **kw: object) -> Shot:
    return Shot(clip_id=cid, roll="a", in_s=start, out_s=end, chapter=day, clip_date=day, clip_path=path, **kw)  # type: ignore[arg-type]


# As in the sample: a.mp4 from second 1 on at 0-300, b.mp4 from second 10 on at 300-600, a.mp4 from second 33 on at 860-1000.
FIRST, SECOND, LAST = _shot(1, A, 1, 11), _shot(2, B, 10, 20), _shot(1, A, 33.4, 38)
NEW = _shot(9, "/v/new.mp4", 2, 5)


def _at(shots: list[Shot], wanted: set[int]) -> list[tuple[int, int | None]]:
    return [(p.shot.clip_id, None if p.at is None else round(p.at / F)) for p in places(sample(), shots, wanted)]


def test_next_to_the_closest_shot_that_is_still_there() -> None:
    gone, other = _shot(3, "/v/gone.mp4", 0, 9), _shot(8, "/v/new2.mp4", 0, 3)
    assert _at([FIRST, NEW, SECOND, LAST], {9}) == [(9, 300)]
    assert _at([NEW, FIRST], {9}) == [(9, 0)]
    assert _at([FIRST, gone, gone, NEW, LAST], {9}) == [(9, 860)]     # the user deleted what came right before it
    assert _at([FIRST, NEW, other, SECOND], {8, 9}) == [(9, 300), (8, 300)]
    cover = _shot(4, B, 0, 3, placement="cover")
    assert _at([FIRST, cover, NEW], {9}) == [(9, 300)]


def test_what_is_there_already_or_has_no_place() -> None:
    assert _at([FIRST, SECOND], {2}) == []
    assert _at([FIRST, _shot(1, A, 50, 55)], {1}) == [(1, 300)]       # another part of a file that is there
    assert _at([_shot(1, A, 1, 11, NEXT), NEW], {9}) == [(9, None)]   # only another day is there


@pytest.mark.skipif(not _DTD.exists(), reason="needs Final Cut Pro's FCPXML DTD")
def test_the_clip_put_in(tmp_path: Path) -> None:
    info = MediaInfo(3840, 2160, Fraction(25), 250, start=Fraction(3600), audio_channels=2, audio_rate=48000,
                     color_space="1-1-1 (Rec. 709)")
    out = cut(sample(), [Insert(300 * F, lambda t: footage_clip(t, tmp_path / "A-0009.MP4", info, 2, 5))], record_of)
    new = out.timeline.clips[1]
    assert new.path == tmp_path / "A-0009.MP4" and round(new.start / F) == 300 and new.dur == 90 * F
    assert seconds(new.element.get("start")) == 3602 and new.element.find("conform-rate") is not None
    assert out.timeline.clips[2].start == 390 * F and not out.effects
    # A file that Final Cut Pro knows already is not described twice.
    again = cut(out.timeline, [Insert(Fraction(0), lambda t: footage_clip(t, tmp_path / "A-0009.MP4", info, 6, 7))], record_of)
    assert again.timeline.clips[0].element.get("ref") == new.element.get("ref")

    root = as_new_project(again.timeline, "事件", "新")
    (tmp_path / "out.fcpxml").write_text("<!DOCTYPE fcpxml>\n" + ET.tostring(root, encoding="unicode").replace(
        "<timeMap />", '<timeMap><timept time="0s" value="0s" interp="linear"/></timeMap>'))
    (tmp_path / "dtd").symlink_to(_DTD)
    result = subprocess.run(["xmllint", "--noout", "--dtdvalid", "dtd", "out.fcpxml"], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.fixture
def added(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:  # noqa: F811
    """The assistant's world, with a rough cut that has a clip added back which the project lacks."""
    video = {"codec_type": "video", "width": 1920, "height": 1080, "duration": "8", "r_frame_rate": "25/1", "avg_frame_rate": "25/1"}
    monkeypatch.setattr(FfmpegProbe, "probe_json", lambda self, path: {"streams": [video]})
    path = world.tmp / "A-0009.MP4"
    path.write_bytes(b"v")
    shots = [_shot(1, str(world.tmp / "a.mp4"), 1, 11), _shot(9, str(path), 2, 5, content="新的一句"),
             _shot(2, str(world.tmp / "b.mp4"), 10, 20)]
    world.store.save_plan(world.sid, CutPlan(shots=shots, chapters=[DAY], added=[9], base=[shots[0], shots[2]]))
    world.turns = CutPlanService(world.store, None, assist=world.service)  # type: ignore[arg-type]
    return world


def test_it_goes_into_the_project_once_confirmed(added: SimpleNamespace) -> None:
    asked = added.turns.insert_added(added.sid).pending
    assert asked is not None and asked.kind == ASK_CUTS and added.fcp.sent == []
    [edit] = asked.edits
    assert "插入 A-0009" in edit.label and edit.words == "新的一句" and len(edit.sides) == 2
    assert (edit.sides[1].start_s, edit.sides[1].end_s) == (2, 4)

    added.turns.handle(added.sid, "应用")
    timeline = open_project(added.fcp.root, "事件", "项目 · 助手 v2")
    assert timeline is not None
    assert [(c.element.get("name"), round(c.start / F)) for c in timeline.clips][:3] == [("a", 0), ("A-0009", 300), ("b", 390)]
    # What the user did in the project is still there.
    assert timeline.clips[2].element.find("filter-video") is not None
    assert any(e.get("name") == "我的标题" for e, *_ in timeline.connected(timeline.clips[0]))
    [record] = added.store.get_edits(added.sid)
    assert [e.name for e in record.cuts] == ["A-0009"]
    assert added.store.get_target(added.sid).project == "项目 · 助手 v2"

    said = added.turns.insert_added(added.sid)
    assert said.pending is None and "都已经在" in said.assistant_text


def test_a_version_the_user_changed_later_is_pointed_out_once(added: SimpleNamespace) -> None:
    newer = ET.fromstring(ET.tostring(added.fcp.root.find("library/event/project")))
    newer.set("name", "项目 · 助手 v2")
    newer.set("modDate", "2026-02-02 09:00:00 +1100")
    added.fcp.root.find("library/event").append(newer)
    added.store.set_target(added.sid, FcpTarget(library="/x/a.fcpbundle", event="事件", project="项目", known={"项目": "x"}))
    said = added.turns.insert_added(added.sid)
    assert said.pending is None and "“项目 · 助手 v2”" in said.assistant_text and "再点一次" in said.assistant_text
    assert isinstance(added.turns.insert_added(added.sid).pending, PendingClarification)


def test_nothing_happens_without_the_file_or_a_place(added: SimpleNamespace) -> None:
    (added.tmp / "A-0009.MP4").unlink()
    assert "找不到素材文件" in added.service.handle(added.sid, INSERT_ADDED, added.steps.append)
    plan = CutPlan(shots=[_shot(9, str(added.tmp / "A-0009.MP4"), 2, 5)], added=[9])
    added.store.save_plan(added.sid, plan)
    assert "找不到该放哪里" in added.service.handle(added.sid, INSERT_ADDED, added.steps.append)
    assert added.fcp.sent == []
