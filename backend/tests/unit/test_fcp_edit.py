"""Adding and removing effects in an exported project; the user's own work must come through unchanged."""

from __future__ import annotations

import re
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import pytest

from cutfinder.cutplan.fcp_edit import (
    add_effect,
    as_new_project,
    base_name,
    lost,
    next_version,
    remove_effect,
    set_effect_sounds,
)
from cutfinder.cutplan.fcp_timeline import NOTE, EffectRecord, Timeline, seconds
from cutfinder.cutplan.fcpxml import AudioInfo, EffectClip, MediaInfo
from tests.unit.fcp_sample import KEY1, KEY2, RECORD, XML, F, record_of, sample, t

OVERLAY = f"/lib/2026-01-01/effects/b/overlays/{KEY2}.mov"
MEDIA = {OVERLAY: MediaInfo(1920, 1080, Fraction(30000, 1001), frames=60)}
SOUNDS = {"/s/hit.caf": AudioInfo(Fraction(1, 2), 2, 48000)}
KEYS = [(0.0, 1.0, 0.0, 0.0), (.2, 1.5, 0.0, 4.0), (1.6, 1.0, 0.0, 0.0)]
EFFECT = EffectClip(0, 0, 1.6, OVERLAY, KEYS, [("/s/hit.caf", .1, -6)], "突然推镜 哇/啊")
_DTD = Path("/Applications/Final Cut Pro.app/Contents/Frameworks/Interchange.framework"
            "/Versions/A/Resources/FCPXMLv1_15.dtd")


def _add(timeline: Timeline, first: int, last: int, at: int, effect: EffectClip = EFFECT) -> None:
    pieces, _ = timeline.pieces(first * F, last * F, timeline.effects(record_of))
    add_effect(timeline, pieces[0], at * F, effect, MEDIA, SOUNDS)


def _text(element: ET.Element) -> str:
    return re.sub(r">\s+<", "><", ET.tostring(element, encoding="unicode"))


def test_an_added_effect_lands_on_its_frame() -> None:
    timeline = sample()
    _add(timeline, 460, 590, 470)
    host = timeline.clips[1].element
    overlay = next(e for e in host if (e.findtext("note") or "") == NOTE + KEY2 and int(e.get("lane", "0")) > 0)
    assert seconds(overlay.get("offset")) == 10 + 170 * F and seconds(overlay.get("duration")) == 47 * F
    assert overlay.get("name") == "突然推镜 哇-啊"
    assert [c.tag for c in host] == ["conform-rate", "adjust-transform", "asset-clip", "asset-clip", "asset-clip", "filter-video"]
    times = [seconds(k.get("time")) for k in host.iterfind("adjust-transform/param[@name='scale']//keyframe")]
    assert times == [10 + n * F for n in (170, 176, 218)]
    # Read back, it is one of ours.
    found = [e for e in timeline.effects(record_of) if e.key == KEY2]
    assert [(e.start / F, len(e.sounds)) for e in found] == [(470, 1)]


def test_lanes_keep_clear_of_the_users_clips() -> None:
    timeline = sample()
    host = timeline.clips[1].element
    for lane in ("4", "-3"):
        ET.SubElement(host, "title", {"lane": lane, "offset": t(10 + 170 * F), "duration": "1s"})
    _add(timeline, 460, 590, 470)
    lanes = {e.get("lane") for e in host if (e.findtext("note") or "").startswith(NOTE)}
    assert lanes == {"5", "-4"}


@pytest.mark.parametrize("span", [(460, 590, 470), (140, 300, 200)])  # an untouched clip; one with a zoom already
def test_adding_then_removing_changes_nothing(span: tuple[int, int, int]) -> None:
    timeline = sample(re.sub(r'<param name="Speed" key="104"/>', "", XML))  # dropped with any change of the zoom
    before = _text(timeline.project)
    _add(timeline, *span)
    assert _text(timeline.project) != before
    at = 100 + 230 * F if span[0] == 140 else 10 + 170 * F
    record = EffectRecord(at_s=float(at - (100 if span[0] == 140 else 0)), dur_s=1.6, keys=tuple(KEYS))
    added = next(e for e in timeline.effects(lambda _, key: record if key == KEY2 else RECORD) if e.key == KEY2)
    assert remove_effect(timeline, added)
    assert _text(timeline.project) == before


def test_removing_takes_overlay_sounds_and_zoom_only() -> None:
    timeline = sample()
    (effect,) = timeline.effects(record_of)
    assert remove_effect(timeline, effect)
    host = timeline.clips[0].element
    assert [(c.tag, c.get("name")) for c in host] == [("title", "我的标题"), ("asset-clip", "Laugh"), ("marker", None)]
    assert timeline.clips[-1].element.find("adjust-transform") is not None


def test_a_zoom_the_user_changed_stays() -> None:
    timeline = sample(XML.replace("1.6 1.6", "1.9 1.9"))
    (effect,) = timeline.effects(record_of)
    assert remove_effect(timeline, effect) is False
    assert timeline.clips[0].element.find("adjust-transform") is not None


def test_new_project_carries_only_what_it_uses() -> None:
    timeline = sample()
    (effect,) = timeline.effects(record_of)
    remove_effect(timeline, effect)
    root = as_new_project(timeline, "事件", "项目 · 助手 v2")
    project = root.find("event/project")
    assert project is not None and project.attrib == {"name": "项目 · 助手 v2"}
    names = {e.get("name") for e in root.iterfind("resources/*")}
    assert KEY1 not in names and "Impact Knock" not in names
    assert {"a", "b", "Laugh", "复合", "Color Correction", "Basic Title"} <= names
    assert [p.get("name") for p in root.iter("project")] == ["项目 · 助手 v2"]


def test_version_names() -> None:
    assert next_version("粗剪", []) == "粗剪 · 助手 v2"
    assert next_version("粗剪 · 助手 v2", ["粗剪", "粗剪 · 助手 v7", "别的 · 助手 v9"]) == "粗剪 · 助手 v8"
    assert next_version("Cut", ["Cut"], "en") == "Cut · Assist v2"
    assert base_name("粗剪 · 助手 v12") == "粗剪"


def test_what_did_not_arrive_is_named() -> None:
    fade = f'<transition name="叠化" offset="{t(590 * F)}" duration="{t(20 * F)}"/>'
    sent = sample(XML.replace("<ref-clip ref", fade + "<ref-clip ref"))
    arrived = sample(XML.replace('<filter-video ref="r8" name="Color Correction">', '<filter-video ref="r8" name="别的">'))
    assert lost(sent, arrived) == ["Color Correction", "transition"] and lost(sent, sent) == []


@pytest.mark.skipif(not _DTD.exists(), reason="needs Final Cut Pro's FCPXML DTD")
def test_edited_project_is_dtd_valid(tmp_path: Path) -> None:
    timeline = sample(XML.replace("<timeMap/>", '<timeMap><timept time="0s" value="0s" interp="smooth2"/></timeMap>'))
    _add(timeline, 460, 590, 470)
    _add(timeline, 140, 300, 200)
    set_effect_sounds(timeline, timeline.effects(record_of)[0], [("/s/own/sound.wav", 0, -3)],
                      {"/s/own/sound.wav": AudioInfo(Fraction(5), 2, 48000)}, own="偷袭")
    root = as_new_project(timeline, "事件", "新")
    (tmp_path / "out.fcpxml").write_text("<!DOCTYPE fcpxml>\n" + ET.tostring(root, encoding="unicode"))
    (tmp_path / "dtd").symlink_to(_DTD)  # xmllint cannot take a path with spaces
    result = subprocess.run(["xmllint", "--noout", "--dtdvalid", "dtd", "out.fcpxml"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_an_effect_plays_another_sound_that_ends_with_it() -> None:
    timeline = sample()
    (effect,) = timeline.effects(record_of)
    where = [e.get("name") for e, *_ in timeline.connected(effect.clip) if e not in effect.sounds]
    set_effect_sounds(timeline, effect, [("/s/own/sound.wav", .5, -3)], {"/s/own/sound.wav": AudioInfo(Fraction(5), 2, 48000)}, own="偷袭")
    (changed,) = timeline.effects(record_of)
    (sound,) = changed.sounds
    at = effect.clip.start + seconds(sound.get("offset")) - effect.clip.local
    assert sound.get("name") == "偷袭" and at == effect.start + 15 * F and at + timeline.length(sound) == effect.end
    volume = sound.find("adjust-volume")
    assert volume is not None and volume.get("amount") == "-3dB"
    assert seconds(volume.find("param/fadeOut").get("duration")) == 6 * F          # type: ignore[union-attr]
    assert [e.get("name") for e, *_ in timeline.connected(effect.clip) if e is not sound] == where
