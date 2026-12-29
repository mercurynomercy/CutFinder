"""Cutting the storyline: what stays, what follows, and where everything is afterwards."""

from __future__ import annotations

import copy
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from cutfinder.cutplan.fcp_cut import (
    AUDITION,
    NOTHING,
    RAMP,
    STORYLINE,
    CannotCut,
    Delete,
    Insert,
    Move,
    Outcome,
    Split,
    cut,
)
from cutfinder.cutplan.fcp_edit import add_reaction, as_new_project, lost, picture_clip
from cutfinder.cutplan.fcp_timeline import EffectRecord, Timeline, seconds
from cutfinder.cutplan.fcpxml import MediaInfo
from tests.unit.fcp_sample import A0, HIT, KEY1, RECORD, XML, F, layered, record_of, sample, t
from tests.unit.test_fcp_edit import _DTD

MUSIC = (f'<asset-clip ref="r7" lane="-9" name="歌" offset="{t(A0 + 70 * F)}" duration="{t(900 * F)}" audioRole="music">'
         '<adjust-volume><param name="amount"><fadeIn type="easeIn" duration="1s"/><keyframeAnimation>'
         f'<keyframe time="{t(100 * F)}" value="-6dB"/><keyframe time="{t(400 * F)}" value="-20dB"/>'
         '</keyframeAnimation></param></adjust-volume></asset-clip>')


def _with(*items: str, at: str = "  <marker start") -> Timeline:
    return sample(XML.replace(at, "".join(items) + at, 1))


def _cut(timeline: Timeline, *edits: Delete | Move | Split | Insert) -> Outcome:
    return cut(timeline, edits, record_of)


def _d(a: int, b: int, gap: bool = False) -> Delete:
    return Delete(a * F, b * F, gap)


def _spine(timeline: Timeline) -> list[tuple[str | None, int, int]]:
    return [(c.element.get("name"), round(c.start / F), round(c.dur / F)) for c in timeline.clips]


def _connected(timeline: Timeline) -> dict[str, tuple[int, int]]:
    return {e.get("name", ""): (round(at / F), round(dur / F))
            for c in timeline.clips for e, _, at, dur in timeline.connected(c)}


def test_a_part_goes_and_the_rest_moves_up() -> None:
    out = _cut(sample(), _d(200, 250))
    assert _spine(out.timeline)[:3] == [("a", 0, 200), ("a", 200, 50), ("b", 250, 300)]
    assert out.timeline.clips[1].local == A0 + 280 * F
    assert out.timeline.end == 950 * F == seconds(out.timeline.sequence.get("duration"))
    # The effect, the title and the cover are as far from their pictures as before.
    assert _connected(out.timeline) == {
        "我的标题": (90, 60), "Impact Knock": (90, 20), KEY1: (90, 47), "Laugh": (92, 20), "盖住": (310, 90)}
    assert not out.effects and not out.gone and not out.shortened


def test_a_gap_keeps_everything_in_its_place() -> None:
    out = _cut(sample(), _d(200, 250, True))
    assert _spine(out.timeline)[:4] == [("a", 0, 200), ("Gap", 200, 50), ("a", 250, 50), ("b", 300, 300)]
    assert out.timeline.end == 1000 * F and _connected(out.timeline)["盖住"] == (360, 90)


def test_times_mean_the_timeline_before_the_edits() -> None:
    out = _cut(sample(), _d(700, 800), _d(10, 20), _d(15, 30), Split(500 * F))
    assert [(a, d) for _, a, d in _spine(out.timeline)] == [
        (0, 10), (10, 270), (280, 200), (480, 100), (580, 100), (680, 60), (740, 140)]
    assert [round(out.new_time(n * F) / F) for n in (5, 12, 30, 750, 900)] == [5, 10, 10, 680, 780]


def test_an_effect_under_the_cut_goes_with_sounds_and_zoom() -> None:
    out = _cut(sample(), _d(130, 160))
    assert [e.key for e in out.effects] == [KEY1] and not out.kept_zooms
    # The user's own title loses what was cut away from under it.
    assert _connected(out.timeline) == {"我的标题": (90, 40), "Laugh": (92, 20), "盖住": (330, 90)}
    assert [(a.name, a.start) for a in out.shortened] == [("我的标题", 90 * F)]
    assert out.timeline.clips[0].element.find("adjust-transform") is None


def test_splitting_changes_nothing_to_see() -> None:
    out = _cut(sample(), Split(100 * F))
    assert _spine(out.timeline)[:2] == [("a", 0, 100), ("a", 100, 200)]
    assert _connected(out.timeline) == _connected(sample()) and not out.effects
    assert len(out.timeline.effects(record_of)) == 1


def test_what_starts_under_the_cut_starts_after_it() -> None:
    out = _cut(sample(), _d(350, 400))
    assert _connected(out.timeline)["盖住"] == (350, 50)
    cover = next(e for e, *_ in out.timeline.connected(out.timeline.clips[2]))
    assert seconds(cover.get("start")) == A0 + 40 * F
    assert _connected(_cut(sample(), _d(300, 600)).timeline).get("盖住") is None


def test_music_plays_on_from_the_same_beginning() -> None:
    out = _cut(_with(MUSIC), _d(200, 250))
    assert _connected(out.timeline)["歌"] == (40, 850) and out.music
    song = next(e for c in out.timeline.clips for e in c.element if e.get("name") == "歌")
    assert song.get("start") is None
    # Volume changes stay with the moment: the first is before the cut, the second behind it.
    assert [round(seconds(k.get("time")) / F) for k in song.iter("keyframe")] == [100, 350]
    # The clip it hangs on may go.
    out = _cut(_with(MUSIC), _d(0, 300))
    assert _connected(out.timeline)["歌"] == (0, 640)


def test_music_stays_when_a_clip_moves() -> None:
    out = _cut(_with(MUSIC), Move(300 * F, 600 * F, Fraction(0)))
    assert _spine(out.timeline)[:3] == [("b", 0, 300), ("a", 300, 300), ("复合", 600, 100)]
    found = _connected(out.timeline)
    assert found["歌"] == (40, 900) and found["盖住"] == (60, 90) and found[KEY1] == (390, 47)
    assert not out.music and not out.effects


def test_moving_to_the_end_and_into_a_clip() -> None:
    out = _cut(sample(), Move(Fraction(0), 50 * F, 1000 * F))
    assert _spine(out.timeline)[-2:] == [("a", 810, 140), ("a", 950, 50)]
    # What reached over the place it goes into ends there.
    out = _cut(sample(), Move(600 * F, 700 * F, 400 * F))
    assert _spine(out.timeline)[1:4] == [("b", 300, 100), ("复合", 400, 100), ("b", 500, 200)]
    assert _connected(out.timeline)["盖住"] == (360, 40)


def test_markers_stay_with_their_picture() -> None:
    def markers(out: Outcome) -> list[int]:
        return [round((c.start + seconds(m.get("start")) - c.local) / F) for c in out.timeline.clips for m in c.element.iter("marker")]

    assert markers(_cut(sample(), _d(10, 40))) == [60]
    assert markers(_cut(sample(), Split(95 * F))) == [90]
    assert markers(_cut(sample(), _d(80, 100))) == []


def test_transitions() -> None:
    fade = f'<transition name="叠化" offset="{t(590 * F)}" duration="{t(20 * F)}"/><ref-clip ref'
    xml = XML.replace("<ref-clip ref", fade)
    out = _cut(sample(xml), _d(200, 250))
    assert out.timeline.transitions == [(540 * F, 560 * F)] and not out.transitions
    assert _cut(sample(xml), _d(580, 595)).transitions == [590 * F]
    assert _cut(sample(xml), Move(600 * F, 700 * F, Fraction(0))).timeline.transitions == []


def test_sound_apart_from_its_picture_stays_so_at_the_outer_ends() -> None:
    xml = XML.replace(f'start="{t(A0 + 30 * F)}"', f'start="{t(A0 + 30 * F)}" audioStart="{t(A0 + 20 * F)}" audioDuration="{t(330 * F)}"')
    left, right = (c.element for c in _cut(sample(xml), _d(200, 250)).timeline.clips[:2])
    assert (seconds(left.get("audioStart")), seconds(left.get("audioDuration"))) == (A0 + 20 * F, 210 * F)
    assert (seconds(right.get("audioStart")), seconds(right.get("audioDuration"))) == (A0 + 280 * F, 70 * F)
    left, right = (c.element for c in _cut(sample(xml.replace(t(330 * F), t(150 * F))), Split(250 * F)).timeline.clips[:2])
    assert right.get("srcEnable") == "video" and seconds(left.get("audioDuration")) == 150 * F


def test_fades_stay_at_the_outer_ends() -> None:
    fades = ('<adjust-volume><param name="amount"><fadeIn type="easeIn" duration="1s"/><fadeOut type="easeOut" duration="1s"/>'
             '</param></adjust-volume><title ref="r9"')
    timeline = sample(XML.replace('<title ref="r9"', fades))
    left, right = (c.element.find("adjust-volume/param") for c in _cut(timeline, Split(200 * F)).timeline.clips[:2])
    assert left is not None and right is not None
    assert [e.tag for e in left] == ["fadeIn"] and [e.tag for e in right] == ["fadeOut"]


def test_off_the_frame_grid_is_put_on_it() -> None:
    out = _cut(sample(), Delete(200 * F + Fraction(1, 100), 250 * F - Fraction(1, 100)))
    assert all((c.start / F).denominator == 1 for c in out.timeline.clips) and out.timeline.end == 950 * F


def test_a_compound_clip_is_cut_in_its_own_time() -> None:
    out = _cut(sample(XML.replace("<sequence format=\"r1\" duration=\"" + t(100 * F) + "\">",
                                  f'<sequence format="r1" duration="{t(100 * F)}" tcStart="{t(5000 * F)}">')), _d(640, 650))
    parts = [c for c in out.timeline.clips if c.element.get("name") == "复合"]
    assert [round(c.local / F) for c in parts] == [5000, 5050] and [round(c.dur / F) for c in parts] == [40, 50]


@pytest.mark.parametrize(("change", "edits", "why"), [
    (("<timeMap/>", "<timeMap>" + '<timept time="0s" value="0s" interp="linear"/>' * 3 + "</timeMap>"), [_d(710, 720)], RAMP),
    (("", ""), [_d(0, 1000)], NOTHING),
    (("", ""), [_d(50, 50)], NOTHING),
    (("", ""), [Split(300 * F)], NOTHING),
    (("", ""), [Move(300 * F, 600 * F, 400 * F)], NOTHING),
])
def test_what_cannot_be_cut(change: tuple[str, str], edits: list[Delete | Move | Split], why: str) -> None:
    timeline = sample(XML.replace(*change) if change[0] else XML)
    before = ET.tostring(timeline.project)
    with pytest.raises(CannotCut) as raised:
        _cut(timeline, *edits)
    assert raised.value.why == why and ET.tostring(timeline.project) == before


def test_auditions_and_storylines_go_whole_or_not_at_all() -> None:
    clip = f'<asset-clip ref="r3" name="一" duration="{t(60 * F)}"/>'
    audition = f'<audition offset="{t(800 * F)}">{clip}{clip}</audition>'
    timeline = sample(XML.replace(f'<gap name="Gap" offset="{t(800 * F)}" start="0s" duration="{t(60 * F)}"/>', audition))
    with pytest.raises(CannotCut) as raised:
        _cut(timeline, _d(810, 820))
    assert raised.value.why == AUDITION
    assert _cut(timeline, _d(800, 860)).timeline.end == 940 * F

    second = f'<spine lane="5" offset="{t(HIT + 100 * F)}"><asset-clip ref="r3" name="二" offset="0s" duration="{t(60 * F)}"/></spine>'
    with pytest.raises(CannotCut) as raised:
        _cut(_with(second), _d(200, 210))
    assert raised.value.why == STORYLINE and raised.value.at == 190 * F
    assert len(_cut(_with(second), _d(180, 260)).gone) == 1
    out = _cut(_with(second), _d(10, 20))
    assert [round(at / F) for c in out.timeline.clips for e, _, at, _ in out.timeline.connected(c) if e.tag == "spine"] == [180]


@pytest.mark.skipif(not _DTD.exists(), reason="needs Final Cut Pro's FCPXML DTD")
def test_the_result_is_dtd_valid(tmp_path: Path) -> None:
    xml = XML.replace("<timeMap/>", '<timeMap><timept time="0s" value="0s" interp="linear"/></timeMap>').replace(
        "  <marker start", MUSIC + "  <marker start", 1)
    out = _cut(sample(xml), _d(130, 160), _d(350, 380), _d(640, 650, True), Move(860 * F, 900 * F, 20 * F), Split(720 * F))
    def clip(timeline: Timeline) -> ET.Element:
        info = MediaInfo(1280, 720, Fraction(25), 50, audio_channels=2, audio_rate=48000, color_space="1-1-1 (Rec. 709)")
        return picture_clip(timeline, "0123456789ab", "卡", tmp_path / "picture.mov", info, -3)

    out = _cut(out.timeline, Insert(300 * F, clip))
    assert add_reaction(out.timeline, 200 * F, clip(out.timeline), "0123456789ab") is not None
    root = as_new_project(out.timeline, "事件", "新")
    (tmp_path / "out.fcpxml").write_text("<!DOCTYPE fcpxml>\n" + ET.tostring(root, encoding="unicode"))
    (tmp_path / "dtd").symlink_to(_DTD)
    result = subprocess.run(["xmllint", "--noout", "--dtdvalid", "dtd", "out.fcpxml"], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_a_change_of_place_is_reported() -> None:
    assert lost(sample(), sample()) == []
    moved = _cut(sample(), _d(0, 1)).timeline
    assert "b" in lost(sample(), moved) and "盖住" in lost(sample(), moved)
    # A wider tolerance lets Final Cut Pro put things on its frames.
    assert "b" not in lost(sample(), moved, Fraction(1))


def _layered_record(path: Path, key: str) -> EffectRecord:
    return replace(RECORD, layers=("eyes", "stars", "words"))


def test_a_cut_through_one_layer_takes_the_whole_effect() -> None:
    timeline = sample(layered())
    host, record = timeline.clips[0].element, _layered_record
    words = timeline.effects(record)[0].layers[2][1]
    words.set("offset", t(seconds(words.get("offset")) + 60 * F))        # the user moved the caption clear of the rest
    assert [[layer for layer, _ in e.layers] for e in timeline.effects(record)] == [["eyes", "stars"], ["words"]]
    assert host is timeline.clips[0].element
    out = cut(timeline, [_d(160, 170)], record)                          # only the caption is there
    assert not out.timeline.effects(record) and len(out.effects) == 2 and not out.kept_zooms
    assert "Impact Knock" not in _connected(out.timeline) and "Laugh" in _connected(out.timeline)
    assert out.timeline.clips[0].element.find("adjust-transform") is None


def test_a_copy_of_an_effect_elsewhere_is_left_alone() -> None:
    timeline = sample(layered())
    host = timeline.clips[0].element
    for _, video in timeline.effects(_layered_record)[0].layers:
        twin = copy.deepcopy(video)
        twin.set("offset", t(seconds(video.get("offset")) + 100 * F))
        host.append(twin)
    out = cut(timeline, [_d(100, 110)], _layered_record)
    assert [len(e.layers) for e in out.timeline.effects(_layered_record)] == [3]


def _card(frames: int) -> Insert:
    return Insert(Fraction(0), lambda timeline: ET.Element(
        "asset-clip", {"ref": "r1", "name": "卡", "start": "0s", "duration": t(frames * F)}))


def test_something_put_in_moves_the_rest_back() -> None:
    timeline = sample()
    before = _connected(timeline)
    out = _cut(timeline, replace(_card(40), at=300 * F))
    assert _spine(out.timeline)[:3] == [("a", 0, 300), ("卡", 300, 40), ("b", 340, 300)]
    assert out.timeline.end == 1040 * F == seconds(out.timeline.sequence.get("duration"))
    after = _connected(out.timeline)
    assert after["我的标题"] == before["我的标题"] and after["盖住"] == (before["盖住"][0] + 40, 90)
    assert [round(out.new_time(n * F) / F) for n in (299, 300, 500)] == [299, 340, 540]
    assert not out.effects and not out.gone and not out.shortened


def test_put_in_at_the_ends_and_in_place_of_something() -> None:
    assert _spine(_cut(sample(), replace(_card(40), at=Fraction(0))).timeline)[0] == ("卡", 0, 40)
    assert _spine(_cut(sample(), replace(_card(40), at=1000 * F)).timeline)[-1] == ("卡", 1000, 40)
    out = _cut(sample(), _d(300, 600), replace(_card(40), at=300 * F))
    assert _spine(out.timeline)[:2] == [("a", 0, 300), ("卡", 300, 40)] and out.timeline.end == 740 * F


def test_what_runs_across_something_put_in() -> None:
    out = _cut(sample(), replace(_card(40), at=100 * F))              # in the middle of the effect and the title
    assert _spine(out.timeline)[:3] == [("a", 0, 100), ("卡", 100, 40), ("a", 140, 200)]
    assert [e.key for e in out.effects] == [KEY1] and _connected(out.timeline)["我的标题"] == (90, 10)


def test_music_plays_on_under_something_put_in() -> None:
    whole = _with(MUSIC)
    asset = whole.root.find("resources/asset[@id='r7']")
    assert asset is not None
    asset.set("duration", t(2000 * F))
    out = _cut(whole, replace(_card(40), at=300 * F))
    assert _connected(out.timeline)["歌"] == (40, 940) and not out.music
    keys = [round(seconds(k.get("time")) / F) for k in out.timeline.sequence.iter("keyframe") if k.get("value") in ("-6dB", "-20dB")]
    assert keys == [100, 440]                    # quieter for the same words as before
    short = _cut(_with(MUSIC), replace(_card(40), at=300 * F))         # there is no more of it
    assert _connected(short.timeline)["歌"] == (40, 900) and short.music
