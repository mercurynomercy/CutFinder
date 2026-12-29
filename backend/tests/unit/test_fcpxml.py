"""Tests for the FCPXML export: timecode / frame math and XML structure."""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from cutfinder.cutplan.fcpxml import (
    AudioInfo,
    EffectClip,
    MediaInfo,
    Resources,
    build_fcpxml,
    connect_effect,
    parse_audio_probe,
    parse_probe,
    timecode_to_seconds,
)
from cutfinder.domain.models import CutPlan, Shot

NTSC = Fraction(30000, 1001)
FD = 1 / NTSC


def _t(value: str) -> Fraction:
    return Fraction(value.removesuffix("s"))


@pytest.mark.parametrize(
    ("timecode", "rate", "frame"),
    [
        ("00:00:59;29", NTSC, 1799),
        ("00:01:00;02", NTSC, 1800),        # ;00 and ;01 are skipped
        ("00:09:59;29", NTSC, 17981),
        ("00:10:00;00", NTSC, 17982),       # tenth minute: nothing skipped
        ("01:00:00;00", NTSC, 107892),
        ("23:59:02;07", NTSC, 2587675),
        ("00:01:00;04", NTSC * 2, 3600),    # 59.94 drops four
        ("00:01:00:00", NTSC, 1800),        # non-drop keeps every number
        ("08:29:12:24", Fraction(25), 763824),
    ],
)
def test_timecode_to_seconds(timecode: str, rate: Fraction, frame: int) -> None:
    assert timecode_to_seconds(timecode, rate) == frame / rate


def _probe(video: dict[str, Any], *extra: dict[str, Any]) -> dict[str, Any]:
    base = {"codec_type": "video", "width": 1920, "height": 1080, "duration": "10.000000",
            "r_frame_rate": "30/1", "avg_frame_rate": "30/1"}
    return {"format": {"duration": "10.000000"}, "streams": [base | video, *extra]}


def test_parse_probe_50p_uses_timecode_track_rate_and_skips_cover_art() -> None:
    cover = {"codec_type": "video", "width": 1280, "height": 720, "disposition": {"attached_pic": 1}}
    tmcd = {"codec_type": "data", "codec_tag_string": "tmcd", "avg_frame_rate": "25000/1000",
            "tags": {"timecode": "08:29:12:24"}}
    data = _probe({"r_frame_rate": "50/1", "avg_frame_rate": "50/1", "duration": "22.900000"}, tmcd)
    data["streams"].insert(0, cover)
    info = parse_probe(data)
    assert (info.rate, info.frames, info.width) == (50, 1145, 1920)
    assert info.start == Fraction(763824, 25)
    assert not info.drop_frame


def test_parse_probe_rotation_and_variable_frame_rate() -> None:
    info = parse_probe(_probe(
        {"avg_frame_rate": "41350/1379", "side_data_list": [{"rotation": -90}]},
        {"codec_type": "audio", "channels": 2, "sample_rate": "48000"},
        {"codec_type": "audio", "channels": 4, "sample_rate": "48000"},
    ))
    assert (info.width, info.height, info.rate, info.frames) == (1080, 1920, 30, 300)
    assert (info.audio_channels, info.audio_rate, info.start) == (2, 48000, 0)


def test_parse_probe_ignores_a_timebase_r_frame_rate() -> None:
    assert parse_probe(_probe({"r_frame_rate": "600/1", "avg_frame_rate": "2997/100"})).rate == NTSC


UHD = MediaInfo(3840, 2160, NTSC, frames=2997, start=Fraction(2587675) * FD, drop_frame=True,
                audio_channels=2, audio_rate=48000)
PHONE = MediaInfo(1920, 1080, Fraction(30), frames=300)
DJI = MediaInfo(3840, 2160, Fraction(50), frames=500)


def _shot(path: str, in_s: float, out_s: float, chapter: str = "", roll: str = "a") -> Shot:
    return Shot(clip_id=1, roll=roll, in_s=in_s, out_s=out_s, chapter=chapter, clip_path=path)


def _build(shots: list[Shot], media: dict[str, MediaInfo]) -> ET.Element:
    xml = build_fcpxml(CutPlan(shots=shots), media, "周末 & <vlog>")
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n')
    return ET.fromstring(xml.split("<!DOCTYPE fcpxml>\n", 1)[1])


def test_structure_order_offsets_and_chapters() -> None:
    media = {"/v/A 1.MP4": UHD, "/v/B.MOV": PHONE}
    root = _build(
        [_shot("/v/A 1.MP4", 1.0, 21.0, "d1"), _shot("/v/B.MOV", 2.0, 4.0, "d1"),
         _shot("/v/A 1.MP4", 30.0, 35.0, "d2")],
        media,
    )
    assert root.get("version") == "1.11"
    assert root.find("event/project").get("name") == "周末 & <vlog>"  # type: ignore[union-attr]

    sequence = root.find("event/project/sequence")
    assert sequence is not None
    formats = {f.get("id"): f for f in root.findall("resources/format")}
    seq_format = formats[sequence.get("format")]
    assert (seq_format.get("width"), seq_format.get("frameDuration")) == ("3840", "1001/30000s")
    assert sequence.get("tcFormat") == "DF"

    assets = root.findall("resources/asset")
    assert [a.find("media-rep").get("src") for a in assets] == [  # type: ignore[union-attr]
        "file:///v/A%201.MP4", "file:///v/B.MOV"]
    assert _t(assets[0].get("start", "")) == UHD.start

    clips = root.findall("event/project/sequence/spine/asset-clip")
    offset = Fraction(0)
    for clip in clips:
        assert _t(clip.get("offset", "")) == offset
        duration = _t(clip.get("duration", ""))
        assert (duration / FD).denominator == 1
        offset += duration
    assert _t(sequence.get("duration", "")) == offset
    # in=1.0s → source frame 30, on top of the drop-frame start.
    assert _t(clips[0].get("start", "")) == UHD.start + 30 * FD

    # The 30p clip in a 29.97 project is frame-sampled, not speed-changed.
    conform = clips[1].find("conform-rate")
    assert conform is not None and (conform.get("scaleEnabled"), conform.get("srcFrameRate")) == ("0", "30")
    assert clips[0].find("conform-rate") is None

    markers = [c.find("chapter-marker") for c in clips]
    assert [m.get("value") if m is not None else None for m in markers] == ["d1", None, "d2"]
    assert markers[2].get("start") == clips[2].get("start")  # type: ignore[union-attr]


def test_project_format_follows_shot_duration_not_shot_count() -> None:
    media = {"/a": UHD, "/b": DJI}
    root = _build([_shot("/a", 0, 1), _shot("/a", 1, 2), _shot("/b", 0, 8)], media)
    sequence = root.find("event/project/sequence")
    formats = {f.get("id"): f for f in root.findall("resources/format")}
    assert formats[sequence.get("format")].get("frameDuration") == "1/50s"  # type: ignore[union-attr]
    assert sequence.get("tcFormat") == "NDF"  # type: ignore[union-attr]


def test_ranges_are_clamped_to_the_media() -> None:
    root = _build([_shot("/b", 9.0, 99.0), _shot("/b", 50.0, 60.0)], {"/b": PHONE})
    clips = root.findall("event/project/sequence/spine/asset-clip")
    end = Fraction(300, 30)
    for clip in clips:
        assert _t(clip.get("start", "")) + _t(clip.get("duration", "")) <= end
    assert _t(clips[0].get("duration", "")) == 1
    assert _t(clips[1].get("duration", "")) == Fraction(1, 30)  # never dropped


def test_photo_shot_is_a_still_video_element() -> None:
    root = _build(
        [_shot("/b", 0, 2), _shot("/p.jpg", 0, 0, roll="photo")],
        {"/b": PHONE, "/p.jpg": MediaInfo(4000, 3000)},
    )
    still = root.find("event/project/sequence/spine/video")
    assert still is not None and _t(still.get("duration", "")) == 3


def test_missing_media_and_empty_plan_are_errors() -> None:
    with pytest.raises(ValueError, match="/gone.mov"):
        build_fcpxml(CutPlan(shots=[_shot("/gone.mov", 0, 1)]), {}, "x")
    with pytest.raises(ValueError, match="empty"):
        build_fcpxml(CutPlan(), {}, "x")


def test_names_have_no_characters_final_cut_rejects() -> None:
    path = "/v/a:b\nc.MP4"  # ":" and newlines are legal in macOS file names
    xml = build_fcpxml(
        CutPlan(shots=[_shot(path, 0, 1, "07/30: 开场\r\n上午 下午")]),
        {path: UHD},
        "2026/07/30 ~ 2026/08/31\n2026-12-17 11.18.56",
    )
    root = ET.fromstring(xml.split("<!DOCTYPE fcpxml>\n", 1)[1])
    names = [e.get("name") for e in root.iter() if e.tag in ("event", "project", "asset", "asset-clip")]
    assert names == ["a-b c", "CutFinder", "2026-07-30 ~ 2026-08-31 2026-12-17 11.18.56", "a-b c"]
    assert root.find(".//chapter-marker").get("value") == "07-30- 开场 上午 下午"  # type: ignore[union-attr]
    # The media URL still points at the real file.
    assert root.find(".//media-rep").get("src") == "file:///v/a%3Ab%0Ac.MP4"  # type: ignore[union-attr]


def test_each_clip_declares_its_own_format_so_drop_frame_is_legal() -> None:
    # Without ``format`` an asset-clip inherits the sequence's, and FCP rejects
    # tcFormat="DF" against a 50p format.
    root = _build([_shot("/dji", 0, 8), _shot("/uhd", 1.0, 3.0)], {"/dji": DJI, "/uhd": UHD})
    formats = {f.get("id"): f for f in root.findall("resources/format")}
    assets = {a.get("id"): a for a in root.findall("resources/asset")}
    dji, uhd = root.findall("event/project/sequence/spine/asset-clip")
    assert uhd.get("tcFormat") == "DF"
    for clip, frame_duration in ((dji, "1/50s"), (uhd, "1001/30000s")):
        fmt = clip.get("format")
        assert fmt == assets[clip.get("ref")].get("format")
        assert formats[fmt].get("frameDuration") == frame_duration
    # In/out stay on the DF source's own frames: 1.0 s → frame 30, 2 s → 100 × 1/50.
    assert _t(uhd.get("start", "")) == UHD.start + 30 * FD
    assert _t(uhd.get("duration", "")) == 2


def _cover(path: str, at: float, seconds: float) -> Shot:
    return Shot(clip_id=2, roll="b", in_s=0, out_s=seconds, clip_path=path, chapter="d1",
                placement="cover", cover_at_s=at)


def test_cover_is_a_muted_connected_clip_in_the_parents_source_time() -> None:
    media = {"/v/a.MP4": UHD, "/v/b.MOV": replace(PHONE, audio_channels=2, audio_rate=48000), "/v/p.HEIC": MediaInfo(4032, 3024)}
    a1, a2 = _shot("/v/a.MP4", 2.0, 7.0, "d1"), _shot("/v/a.MP4", 9.0, 14.0, "d1")
    root = _build([a1, _cover("/v/b.MOV", 6.0, 4.0), _cover("/v/p.HEIC", 7.0, 1.0), a2], media)

    spine = root.find("event/project/sequence/spine")
    assert spine is not None
    assert [c.tag for c in spine] == ["asset-clip", "asset-clip"]  # covers are not on the spine
    first, second = list(spine)
    assert _t(second.get("offset", "")) == _t(first.get("duration", ""))
    # DTD order inside the parent: conform/anchored clips before markers.
    assert [c.tag for c in first] == ["asset-clip", "video", "chapter-marker"]

    cover, still = first[0], first[1]
    assert (cover.get("lane"), still.get("lane")) == ("1", "1")
    # Final Cut Pro 13 drops srcEnable="video", so the sound is turned all the way down instead.
    assert cover.get("srcEnable") is None
    assert [v.get("amount") for v in cover.findall("adjust-volume")] == ["-96dB"]
    assert first.find("adjust-volume") is None  # the speaker stays audible
    # 6.0s in the source is 4.0s into the A-roll shot; snapped to the sequence grid.
    assert _t(cover.get("offset", "")) == round((_t(first.get("start", "")) + 4) / FD) * FD
    # The cover runs past the jump cut; the next one starts where it ends.
    assert _t(cover.get("duration", "")) > _t(first.get("duration", "")) - (_t(cover.get("offset", "")) - _t(first.get("start", "")))
    assert _t(still.get("offset", "")) == _t(cover.get("offset", "")) + _t(cover.get("duration", ""))
    # Covered time adds nothing to the timeline.
    assert _t(root.find("event/project/sequence").get("duration", "")) == (  # type: ignore[union-attr]
        _t(first.get("duration", "")) + _t(second.get("duration", "")))


def test_cover_without_sound_has_no_volume() -> None:
    root = _build([_shot("/v/a.MP4", 0.0, 9.0), _cover("/v/b.MOV", 3.0, 3.0)], {"/v/a.MP4": UHD, "/v/b.MOV": PHONE})
    assert root.find(".//asset-clip[@lane='1']") is not None
    assert root.find(".//adjust-volume") is None


_DTD = Path("/Applications/Final Cut Pro.app/Contents/Frameworks/Interchange.framework"
            "/Versions/A/Resources/FCPXMLv1_11.dtd")


@pytest.mark.skipif(not _DTD.exists(), reason="needs Final Cut Pro's FCPXML DTD")
def test_cover_export_is_dtd_valid(tmp_path: Path) -> None:
    media = {"/v/a.MP4": UHD, "/v/b.MOV": replace(DJI, audio_channels=2, audio_rate=48000),
             "/v/p.HEIC": MediaInfo(4032, 3024)}
    xml = build_fcpxml(CutPlan(shots=[
        _shot("/v/a.MP4", 0.0, 12.0, "d1"), _cover("/v/b.MOV", 3.0, 3.0), _cover("/v/p.HEIC", 7.0, 2.0),
    ]), media, "p")
    (tmp_path / "out.fcpxml").write_text(xml)
    (tmp_path / "dtd").symlink_to(_DTD)  # xmllint cannot take a path with spaces
    result = subprocess.run(["xmllint", "--noout", "--dtdvalid", "dtd", "out.fcpxml"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def _assert_on_frame_grids(root: ET.Element) -> None:
    """Final Cut Pro rejects times off an edit frame boundary (the DTD does not check this).

    Verified by importing into Final Cut Pro: every offset (spine and connected)
    and every clip duration counts sequence frames, even inside a rate-conformed
    parent. A clip's ``start`` and its markers count that clip's own frames.
    """
    frame = {f.get("id"): _t(f.get("frameDuration", "0s")) for f in root.findall("resources/format")}
    sequence = root.find("event/project/sequence")
    assert sequence is not None
    seq_frame = frame[sequence.get("format")]

    def check(element: ET.Element, attr: str, grid: Fraction) -> None:
        value = _t(element.get(attr, "0s"))
        assert (value / grid).denominator == 1, f"{element.tag} {element.get('name')} {attr}={value} / {grid}"

    def walk(item: ET.Element) -> None:
        own = frame.get(item.get("format", ""), Fraction(0))  # 0: a still has no grid of its own
        check(item, "offset", seq_frame)
        check(item, "duration", seq_frame)
        if own:
            check(item, "start", own)
        else:
            assert item.get("start") == "0s"
        for child in item:
            if child.get("lane"):
                walk(child)
            elif child.tag == "chapter-marker":
                check(child, "start", own)
                check(child, "duration", own)

    check(sequence, "duration", seq_frame)
    for item in sequence.findall("spine/*"):
        walk(item)


# A-roll whose frame grid differs from the sequence's (which the longest footage sets).
@pytest.mark.parametrize(("a_roll", "main"), [
    (UHD, DJI),                                                       # 29.97 DF timecode in 50p
    (MediaInfo(1920, 1080, Fraction(50), frames=3000, start=Fraction(763825, 50)), UHD),  # 50p in 29.97
])
def test_every_time_is_on_its_frame_grid(a_roll: MediaInfo, main: MediaInfo) -> None:
    media = {"/v/a.MP4": a_roll, "/v/main.MP4": main, "/v/b.MOV": PHONE, "/v/p.HEIC": MediaInfo(4032, 3024)}
    root = _build([
        _shot("/v/a.MP4", 1.0, 13.0, "d1"),
        # Off-grid wishes, back to back, so every cover after the first is pushed by the one before.
        _cover("/v/b.MOV", 3.13, 2.0), _cover("/v/p.HEIC", 3.5, 2.0), _cover("/v/main.MP4", 4.0, 3.0),
        _shot("/v/a.MP4", 20.0, 27.0, "d1"), _cover("/v/b.MOV", 23.31, 2.0),
        _shot("/v/main.MP4", 0.0, 9.0, "d2"),
    ], media)
    _assert_on_frame_grids(root)

    # Back-to-back covers touch exactly: no gap, no overlap.
    covers = root.find("event/project/sequence/spine")[0].findall("*[@lane='1']")  # type: ignore[index]
    assert len(covers) == 3
    for before, after in zip(covers, covers[1:]):
        assert _t(after.get("offset", "")) == _t(before.get("offset", "")) + _t(before.get("duration", ""))


def test_cover_at_the_start_of_a_later_shot_stays_inside_its_parent() -> None:
    a = MediaInfo(3840, 2160, NTSC, frames=2997, start=Fraction(7, 1) * FD)  # start off the 50p grid
    media = {"/v/a.MP4": a, "/v/main.MP4": DJI, "/v/b.MOV": PHONE}
    root = _build([_shot("/v/a.MP4", 1.0, 5.0), _cover("/v/b.MOV", 1.0, 2.0),
                   _shot("/v/main.MP4", 0.0, 9.0)], media)
    first = root.find("event/project/sequence/spine")[0]  # type: ignore[index]
    lead = _t(first[-1].get("offset", "")) - _t(first.get("start", ""))
    assert 0 <= lead < Fraction(1, 50)


# ── effects ──────────────────────────────────────────────────────

SOUNDS = {"/s/hit.caf": AudioInfo(Fraction(3, 2), 2, 44100)}


def _with_effects(a_roll: MediaInfo, main: MediaInfo) -> str:
    media = {"/v/a.MP4": a_roll, "/v/b.MOV": PHONE, "/v/main.MP4": main,
             "/fx/1.mov": MediaInfo(1920, 1080, a_roll.rate, frames=100),
             "/fx/2.mov": MediaInfo(1920, 1080, a_roll.rate, frames=100)}
    shots = [_shot("/v/a.MP4", 1.013, 13.0, "d1"), _cover("/v/b.MOV", 3.13, 2.0), _shot("/v/main.MP4", 0.0, 30.0, "d2")]
    keys = [(0.0, 1.0, 0.0, 0.0), (0.02, 1.4, -3.0, 5.0), (0.03, 1.5, -3.0, 5.0), (1.7, 1.0, 0.0, 0.0)]
    effects = [EffectClip(0, 9.977, 1.8, "/fx/2.mov", [], [("/s/hit.caf", 0.5, -8)]),
               EffectClip(0, 6.391, 1.8, "/fx/1.mov", keys, [("/s/hit.caf", 0.0, -6)])]
    return build_fcpxml(CutPlan(shots=shots), media, "p", effects, SOUNDS)


_RATES = pytest.mark.parametrize(("a_roll", "main"), [
    (UHD, UHD), (UHD, DJI), (MediaInfo(1920, 1080, Fraction(50), frames=3000, start=Fraction(763825, 50)), UHD),
])


@_RATES
def test_effects_sit_above_the_covers_on_their_moment(a_roll: MediaInfo, main: MediaInfo) -> None:
    root = ET.fromstring(_with_effects(a_roll, main).split("<!DOCTYPE fcpxml>\n", 1)[1])
    _assert_on_frame_grids(root)
    first = root.find("event/project/sequence/spine")[0]  # type: ignore[index]
    seq_frame = 1 / main.rate  # type: ignore[operator]
    start = _t(first.get("start", ""))

    overlays = first.findall("*[@lane='2']")
    assert [round(float(_t(o.get("offset", "")) - start), 1) for o in overlays] == [5.4, 9.0]
    sounds = first.findall("*[@lane='-1']")
    assert [s.get("audioRole") for s in sounds] == ["effects", "effects"]
    assert [s.find("adjust-volume").get("amount") for s in sounds] == ["-6dB", "-8dB"]  # type: ignore[union-attr]
    assert _t(sounds[0].get("offset", "")) == _t(overlays[0].get("offset", ""))

    times = [_t(k.get("time", "")) for k in first.findall("adjust-transform/param[@name='scale']//keyframe")]
    assert times[0] == _t(overlays[0].get("offset", ""))
    assert times == sorted(set(times)) and all((t / seq_frame).denominator == 1 for t in times)
    position = first.find("adjust-transform/param[@name='position']//keyframe[2]")
    assert position is not None and position.get("value") == "-3.0000 5.0000"


@pytest.mark.skipif(not _DTD.exists(), reason="needs Final Cut Pro's FCPXML DTD")
@_RATES
def test_effects_export_is_dtd_valid(tmp_path: Path, a_roll: MediaInfo, main: MediaInfo) -> None:
    (tmp_path / "out.fcpxml").write_text(_with_effects(a_roll, main))
    (tmp_path / "dtd").symlink_to(_DTD)
    result = subprocess.run(["xmllint", "--noout", "--dtdvalid", "dtd", "out.fcpxml"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_an_effect_never_outlasts_its_shot() -> None:
    media = {"/v/a.MP4": DJI, "/fx/1.mov": MediaInfo(1920, 1080, Fraction(50), frames=100)}
    xml = build_fcpxml(CutPlan(shots=[_shot("/v/a.MP4", 0, 5)]), media, "p",
                       [EffectClip(0, 4.0, 2.0, "/fx/1.mov", [(0.0, 1.0, 0.0, 0.0), (1.9, 1.5, 0.0, 0.0)],
                                   [("/s/hit.caf", 0.0, 0)])], SOUNDS)
    clip = ET.fromstring(xml.split("<!DOCTYPE fcpxml>\n", 1)[1]).find("event/project/sequence/spine/asset-clip")
    assert clip is not None
    assert [c.get("duration") for c in clip.findall("asset-clip")] == ["1s", "1s"]


def test_parse_audio_probe() -> None:
    stream = {"codec_type": "audio", "channels": 2, "sample_rate": "44100", "duration": "1.500000"}
    assert parse_audio_probe({"streams": [stream]}) == AudioInfo(Fraction(3, 2), 2, 44100)
    with pytest.raises(ValueError, match="no audio"):
        parse_audio_probe({"streams": []})


def test_the_layers_of_an_effect_lie_on_top_of_each_other_and_share_its_sounds() -> None:
    key = "0123456789abcdef"
    effect = EffectClip(0, 4.0, 2.0, f"/fx/{key}-eyes.mov", [], [("/s/hit.caf", 0.0, -6)], "大眼",
                        [(f"/fx/{key}-stars.mov", "星星"), (f"/fx/{key}-words.mov", "花字")])
    media = {path: MediaInfo(1920, 1080, Fraction(50), frames=100) for path, _ in effect.layers}
    host = ET.Element("asset-clip")
    connect_effect(Resources(ET.Element("resources")), host, effect, Fraction(4), Fraction(20), Fraction(50), media,
                   {"/s/hit.caf": AudioInfo(Fraction(1), 2, 48000)})
    assert [(e.get("lane"), e.get("name"), e.findtext("note")) for e in host] == [
        ("2", "大眼", f"CutFinder 特效 {key}-eyes"), ("3", "星星", f"CutFinder 特效 {key}-stars"),
        ("4", "花字", f"CutFinder 特效 {key}-words"), ("-1", "hit", f"CutFinder 特效 {key}")]
    assert len({(e.get("offset"), e.get("duration")) for e in host if e.get("lane") != "-1"}) == 1
