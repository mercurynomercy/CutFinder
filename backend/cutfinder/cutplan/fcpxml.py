"""Pure FCPXML rendering — CutPlan + per-file probe data → a Final Cut Pro project.

No I/O: the caller runs ffprobe and passes the results in. Hard cuts only —
standalone shots go, in shot-list order, onto the primary storyline; a cover
shot is a muted connected clip on lane 1 of the A-roll shot listed before it.
Effects add a transparent overlay on lane 2, sounds below the storyline, and
keyframed zooms on the shot itself.

All times are exact rationals (``Fraction``); Final Cut Pro rejects edits that
do not land on a frame boundary, so nothing here goes through float seconds
once a value has been snapped to a frame. All offsets (spine and connected) and
all durations count sequence frames; a clip's ``start`` and its markers count
that clip's own frames, which differ when the clip is rate-conformed.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from ..domain.models import CutPlan, Shot

FCPXML_VERSION = "1.11"
_STILL_DEFAULT_S = 3.0
_MUTE = "-96dB"          # the bottom of Final Cut Pro's volume range

_NTSC = 1001
_STANDARD_RATES = [
    Fraction(24000, _NTSC), Fraction(24), Fraction(25), Fraction(30000, _NTSC), Fraction(30),
    Fraction(48000, _NTSC), Fraction(48), Fraction(50), Fraction(60000, _NTSC), Fraction(60),
    Fraction(100), Fraction(120000, _NTSC), Fraction(120), Fraction(240000, _NTSC), Fraction(240),
]
# The values the DTD allows for <conform-rate srcFrameRate>.
_SRC_FRAME_RATES = {
    Fraction(24000, _NTSC): "23.98", Fraction(24): "24", Fraction(25): "25",
    Fraction(30000, _NTSC): "29.97", Fraction(30): "30", Fraction(48000, _NTSC): "47.95",
    Fraction(48): "48", Fraction(50): "50", Fraction(60000, _NTSC): "59.94", Fraction(60): "60",
}
_COLOR_SPACES = {
    "bt709": "1-1-1 (Rec. 709)",
    "arib-std-b67": "9-18-9 (Rec. 2020 HLG)",
    "smpte2084": "9-16-9 (Rec. 2020 PQ)",
}
_REC709 = _COLOR_SPACES["bt709"]


@dataclass(frozen=True)
class MediaInfo:
    """What FCPXML needs to know about one source file."""

    width: int
    height: int                        # both already rotated for display
    rate: Fraction | None = None       # None → still image
    frames: int = 0                    # video length in frames at ``rate``
    start: Fraction = Fraction(0)      # start timecode in seconds
    drop_frame: bool = False
    audio_channels: int = 0            # 0 → no audio
    audio_rate: int = 0
    color_space: str | None = None


@dataclass(frozen=True)
class AudioInfo:
    """What FCPXML needs to know about one sound effect."""

    duration: Fraction
    channels: int
    rate: int


@dataclass(frozen=True)
class EffectClip:
    """One effect to place on a storyline shot."""

    shot: int                          # index into the plan's shots
    at_s: float                        # source time of the shot's clip
    dur_s: float
    overlay: str                       # transparent video, a key of ``media``
    # (seconds from at_s, scale, x, y): x and y in percent of the picture height, y up.
    keys: Sequence[tuple[float, float, float, float]] = ()
    sounds: Sequence[tuple[str, float, float]] = ()  # (file, seconds from at_s, gain in dB)


# ── ffprobe JSON → MediaInfo ─────────────────────────────────────


def _ratio(value: Any) -> Fraction | None:
    """``"30000/1001"`` → Fraction; None for missing / zero."""
    try:
        num, _, den = str(value).partition("/")
        result = Fraction(int(num), int(den or 1))
    except (ValueError, ZeroDivisionError):
        return None
    return result if result > 0 else None


def _snap_rate(rate: Fraction) -> Fraction:
    """Snap to a standard rate when within 0.05 % (29.97 and 30 stay distinct)."""
    best = min(_STANDARD_RATES, key=lambda r: abs(r - rate))
    return best if abs(best - rate) / best < Fraction(1, 2000) else rate


def _nominal_rate(stream: Mapping[str, Any]) -> Fraction:
    """The video's nominal frame rate, tolerating variable-frame-rate files."""
    real = _ratio(stream.get("r_frame_rate"))
    avg = _ratio(stream.get("avg_frame_rate"))
    if real is None or (avg is not None and real > avg * Fraction(3, 2)):
        # r_frame_rate is a time-base artefact here; the average is closer.
        if avg is None:
            raise ValueError("no usable frame rate")
        return min(_STANDARD_RATES, key=lambda r: abs(r - avg))
    return _snap_rate(real)


def timecode_to_seconds(timecode: str, rate: Fraction) -> Fraction:
    """Start timecode → seconds. ``rate`` is the *timecode track's* frame rate.

    A ``;`` before the frame field marks drop-frame (29.97 / 59.94): 2 (or 4)
    frame numbers are skipped every minute except each tenth one.
    """
    drop_frame = ";" in timecode
    hours, minutes, seconds, frames = (int(p) for p in timecode.replace(";", ":").split(":"))
    nominal = math.ceil(rate)
    count = (hours * 3600 + minutes * 60 + seconds) * nominal + frames
    if drop_frame:
        total_minutes = hours * 60 + minutes
        count -= (nominal // 15) * (total_minutes - total_minutes // 10)
    return count / rate


def parse_probe(data: Mapping[str, Any]) -> MediaInfo:
    """Read ``ffprobe -show_format -show_streams -of json`` output for a video."""
    streams = data.get("streams", [])
    video = next(
        (s for s in streams
         if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")),
        None,
    )
    if video is None:
        raise ValueError("no video stream")

    width, height = int(video["width"]), int(video["height"])
    rotation = video.get("tags", {}).get("rotate", 0)
    for side in video.get("side_data_list", []):
        rotation = side.get("rotation", rotation)
    if abs(int(float(rotation))) % 180 == 90:
        width, height = height, width

    rate = _nominal_rate(video)
    duration = float(video.get("duration") or data.get("format", {}).get("duration") or 0)
    frames = math.floor(duration * float(rate) + 0.01)
    if frames < 1:
        raise ValueError("no duration")

    # The tmcd track may count at a different rate than the video (DJI 50p
    # records 25 fps timecode), so prefer its own rate.
    timecode, tc_rate = None, rate
    tmcd = next((s for s in streams if s.get("codec_tag_string") == "tmcd"
                 and s.get("tags", {}).get("timecode")), None)
    if tmcd is not None:
        timecode = tmcd["tags"]["timecode"]
        own = _ratio(tmcd.get("avg_frame_rate"))
        tc_rate = _snap_rate(own) if own is not None else rate
    else:
        timecode = video.get("tags", {}).get("timecode")

    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return MediaInfo(
        width=width,
        height=height,
        rate=rate,
        frames=frames,
        start=timecode_to_seconds(timecode, tc_rate) if timecode else Fraction(0),
        drop_frame=bool(timecode and ";" in timecode),
        audio_channels=int(audio.get("channels") or 0) if audio else 0,
        audio_rate=int(audio.get("sample_rate") or 0) if audio else 0,
        color_space=_COLOR_SPACES.get(str(video.get("color_transfer"))),
    )


def parse_audio_probe(data: Mapping[str, Any]) -> AudioInfo:
    """Read ffprobe output for a sound file."""
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise ValueError("no audio stream")
    rate = int(audio["sample_rate"])
    seconds = float(audio.get("duration") or data.get("format", {}).get("duration") or 0)
    if seconds <= 0:
        raise ValueError("no duration")
    return AudioInfo(Fraction(math.floor(seconds * rate), rate), int(audio["channels"]), rate)


# ── MediaInfo + CutPlan → XML ────────────────────────────────────


def _time(value: Fraction) -> str:
    if value == 0:
        return "0s"
    if value.denominator == 1:
        return f"{value.numerator}s"
    return f"{value.numerator}/{value.denominator}s"


def _clean(text: str) -> str:
    """A name Final Cut Pro accepts: no "/", ":" or line breaks, nothing XML 1.0 cannot carry.

    FCP refuses the whole import otherwise ("the file name is invalid").
    """
    one_line = " ".join(text.replace("\t", " ").splitlines())
    return "".join(c for c in one_line if c.isprintable()).translate(str.maketrans("/:", "--"))


def _frame_range(shot: Shot, media: MediaInfo, seq_frame: Fraction) -> tuple[int, int]:
    """(first source frame, length in sequence frames), inside the media."""
    assert media.rate is not None
    first = min(max(round(shot.in_s * media.rate), 0), media.frames - 1)
    last = min(max(round(shot.out_s * media.rate), first), media.frames)
    length = max(1, round((last - first) / media.rate / seq_frame))
    end = media.frames / media.rate
    if (end - first / media.rate) < seq_frame:  # not one whole frame left: back up
        first = max(0, math.floor((end - seq_frame) * media.rate))
    available = math.floor((end - first / media.rate) / seq_frame)
    return first, min(length, max(available, 1))


def _sequence_format(shots: list[Shot], media: Mapping[str, MediaInfo]) -> tuple[int, int, Fraction]:
    """(width, height, rate) holding the largest share of shot duration."""
    weights: dict[tuple[int, int, Fraction], float] = {}
    for shot in shots:
        info = media[shot.clip_path or ""]
        if info.rate is not None:
            key = (info.width, info.height, info.rate)
            weights[key] = weights.get(key, 0.0) + max(0.0, shot.out_s - shot.in_s)
    if not weights:  # photos only
        return 1920, 1080, Fraction(30)
    return max(weights, key=lambda k: weights[k])


def _attach(parent: ET.Element, element: ET.Element) -> None:
    """Connect *element* to *parent*; the DTD wants connected clips before the parent's markers."""
    marker = parent.find("chapter-marker")
    parent.insert(list(parent).index(marker) if marker is not None else len(parent), element)


def build_fcpxml(
    plan: CutPlan,
    media: Mapping[str, MediaInfo],
    project_name: str,
    effects: Sequence[EffectClip] = (),
    sounds: Mapping[str, AudioInfo] | None = None,
) -> str:
    """Render *plan* as an FCPXML document with one new project.

    ``media`` is keyed by each shot's ``clip_path``; every shot must be there,
    and so must every effect's overlay. ``sounds`` describes the effects' sounds.
    """
    if not plan.shots:
        raise ValueError("the shot list is empty")
    missing = sorted({s.clip_path or f"clip #{s.clip_id}" for s in plan.shots if s.clip_path not in media})
    if missing:
        raise ValueError("no media data for: " + ", ".join(missing))

    seq_width, seq_height, seq_rate = _sequence_format(plan.shots, media)
    seq_frame = 1 / seq_rate

    root = ET.Element("fcpxml", version=FCPXML_VERSION)
    resources = ET.SubElement(root, "resources")
    next_id = iter(range(1, 1_000_000))
    formats: dict[tuple[Any, ...], str] = {}

    def format_id(width: int, height: int, rate: Fraction | None, color: str | None) -> str:
        key = (width, height, rate, color)
        if key not in formats:
            formats[key] = f"r{next(next_id)}"
            attrs = {"id": formats[key], "width": str(width), "height": str(height)}
            if rate is None:
                attrs["name"] = "FFVideoFormatRateUndefined"
            else:
                attrs["frameDuration"] = _time(1 / rate)
            if color:
                attrs["colorSpace"] = color
            ET.SubElement(resources, "format", attrs)
        return formats[key]

    seq_format = format_id(seq_width, seq_height, seq_rate, _REC709)

    assets: dict[str, str] = {}

    def asset_id(path: str, info: MediaInfo) -> str:
        if path not in assets:
            fmt = format_id(info.width, info.height, info.rate, info.color_space)
            assets[path] = f"r{next(next_id)}"
            attrs = {
                "id": assets[path], "name": _clean(Path(path).stem),
                "start": _time(info.start),
                "duration": _time(info.frames / info.rate) if info.rate else "0s",
                "hasVideo": "1", "format": fmt, "videoSources": "1",
            }
            if info.audio_channels:
                attrs |= {"hasAudio": "1", "audioSources": "1",
                          "audioChannels": str(info.audio_channels), "audioRate": str(info.audio_rate)}
            asset = ET.SubElement(resources, "asset", attrs)
            ET.SubElement(asset, "media-rep", kind="original-media", src=Path(path).as_uri())
        return assets[path]

    def sound_id(path: str, info: AudioInfo) -> str:
        if path not in assets:
            assets[path] = f"r{next(next_id)}"
            asset = ET.SubElement(resources, "asset", {
                "id": assets[path], "name": _clean(Path(path).stem), "start": "0s",
                "duration": _time(info.duration), "hasAudio": "1", "audioSources": "1",
                "audioChannels": str(info.channels), "audioRate": str(info.rate),
            })
            ET.SubElement(asset, "media-rep", kind="original-media", src=Path(path).as_uri())
        return assets[path]

    event = ET.SubElement(root, "event", name="CutFinder")
    project = ET.SubElement(event, "project", name=_clean(project_name))
    sequence = ET.SubElement(project, "sequence", format=seq_format, tcStart="0s",
                             tcFormat="DF" if seq_rate.denominator == _NTSC and seq_rate >= 29 else "NDF",
                             audioLayout="stereo", audioRate="48k")
    spine = ET.SubElement(sequence, "spine")

    def frames(shot: Shot) -> tuple[int, int]:
        """(first source frame, length in sequence frames); a still has no source frame."""
        info = media[shot.clip_path or ""]
        if info.rate is None:
            span = shot.out_s - shot.in_s
            return 0, max(1, round((span if span > 0 else _STILL_DEFAULT_S) * seq_rate))
        return _frame_range(shot, info, seq_frame)

    def add_clip(parent: ET.Element, shot: Shot, at: Fraction, length: int,
                 lane: str | None = None) -> tuple[ET.Element, Fraction]:
        """Append one shot to *parent* at *at* (parent time) → (element, source start)."""
        path = shot.clip_path or ""
        info = media[path]
        attrs = {"ref": asset_id(path, info), "name": _clean(Path(path).stem), "offset": _time(at)}
        if lane:
            attrs["lane"] = lane
        if info.rate is None:
            attrs |= {"start": "0s", "duration": _time(length * seq_frame)}
            return ET.SubElement(parent, "video", attrs), Fraction(0)
        start = info.start + frames(shot)[0] / info.rate
        # Without its own ``format`` the clip inherits the sequence's, and
        # FCP then rejects e.g. tcFormat="DF" inside a 50p project.
        attrs |= {"format": formats[(info.width, info.height, info.rate, info.color_space)],
                  "start": _time(start), "duration": _time(length * seq_frame),
                  "tcFormat": "DF" if info.drop_frame else "NDF"}
        element = ET.SubElement(parent, "asset-clip", attrs)
        if info.rate != seq_rate:
            # Keep real-time speed: sample frames instead of retiming the clip.
            conform = ET.SubElement(element, "conform-rate", scaleEnabled="0")
            if info.rate in _SRC_FRAME_RATES:
                conform.set("srcFrameRate", _SRC_FRAME_RATES[info.rate])
        if lane and info.audio_channels:
            # The A-roll audio carries on. Final Cut Pro 13 ignores srcEnable="video".
            ET.SubElement(element, "adjust-volume", amount=_MUTE)
        return element, start

    offset = Fraction(0)
    chapter = ""
    # The A-roll shot covers attach to: (element, shot, offset, source start, index).
    host: tuple[ET.Element, Shot, Fraction, Fraction, int] | None = None
    covered_to = Fraction(0)  # timeline end of the last cover
    storyline: dict[int, tuple[ET.Element, Fraction, int]] = {}  # shot index → (element, source start, length)
    for index, shot in enumerate(plan.shots):
        if shot.placement == "cover" and host is not None and shot.cover_at_s is not None:
            parent, a_shot, a_offset, a_start, a_index = host
            # A cover may run over the following A-roll shots of the same day.
            limit = a_offset
            for later in plan.shots[a_index:]:
                if later.placement == "cover":
                    continue
                if later.roll != "a" or later.clip_date != a_shot.clip_date:
                    break
                limit += frames(later)[1] * seq_frame
            # A connected clip's offset is in its parent's source timeline, but it
            # counts *sequence* frames even when the parent is rate-conformed
            # (verified in Final Cut Pro).
            wanted = a_start + Fraction(max(0.0, shot.cover_at_s - a_shot.in_s))
            # Not before the parent's first frame, nor the previous cover's end.
            free = a_start + max(covered_to - a_offset, Fraction(0))
            at = max(round(wanted / seq_frame), math.ceil(free / seq_frame)) * seq_frame
            begin = a_offset + at - a_start
            length = min(frames(shot)[1], math.floor((limit - begin) / seq_frame))
            if length < 1:
                continue
            covered_to = begin + length * seq_frame
            element, _ = add_clip(parent, shot, at, length, lane="1")
            parent.remove(element)
            _attach(parent, element)
            continue
        length = frames(shot)[1]
        element, start = add_clip(spine, shot, offset, length)
        host = (element, shot, offset, start, index) if shot.roll == "a" else None
        storyline[index] = (element, start, length)
        # On every change, not first sight: a 口播 topic can come back later.
        if shot.chapter and shot.chapter != chapter:
            chapter = shot.chapter
            # Marker time is in the clip's own (source) timeline.
            rate = media[shot.clip_path or ""].rate
            ET.SubElement(element, "chapter-marker", start=_time(start),
                          duration=_time(1 / rate if rate else seq_frame), value=_clean(shot.chapter))
        offset += length * seq_frame

    moves: dict[int, list[tuple[Fraction, float, float, float]]] = {}  # shot index → keyframes
    for effect in sorted(effects, key=lambda e: (e.shot, e.at_s)):
        parent, start, length = storyline[effect.shot]
        shot = plan.shots[effect.shot]
        # In the parent's source time but on the sequence's frame grid, like a cover.
        first = max(round((start + Fraction(effect.at_s - shot.in_s)) / seq_frame), math.ceil(start / seq_frame))
        end = math.floor(start / seq_frame) + length
        count = min(math.floor(effect.dur_s * seq_rate + 0.01), end - first)
        if count < 1:
            continue
        picture = Shot(clip_id=shot.clip_id, roll="effect", in_s=0, out_s=effect.dur_s, clip_path=effect.overlay)
        element, _ = add_clip(parent, picture, first * seq_frame, min(count, frames(picture)[1]), lane="2")
        parent.remove(element)
        _attach(parent, element)
        for number, (path, delay, gain) in enumerate(effect.sounds, start=1):
            sound = (sounds or {})[path]
            sound_at = first + round(delay * seq_rate)
            sound_frames = min(math.floor(sound.duration * seq_rate), end - sound_at)
            if sound_frames < 1:
                continue
            clip = ET.Element("asset-clip", {
                "ref": sound_id(path, sound), "name": _clean(Path(path).stem), "lane": str(-number),
                "offset": _time(sound_at * seq_frame), "start": "0s",
                "duration": _time(sound_frames * seq_frame), "audioRole": "effects",
            })
            ET.SubElement(clip, "adjust-volume", amount=f"{gain:g}dB")
            _attach(parent, clip)
        if effect.keys:
            info = media[shot.clip_path or ""]
            # Positions are relative to the frame; a clip of another shape does not fill its height.
            fitted = min(1.0, seq_width * info.height / (info.width * seq_height))
            last = -1
            for t, scale, x, y in effect.keys:
                at_frame = min(first + round(t * seq_rate), end - 1)
                if at_frame > last:      # a lower frame rate can fold two keyframes into one
                    moves.setdefault(effect.shot, []).append(
                        (at_frame * seq_frame, scale, x * fitted, y * fitted))
                    last = at_frame
                else:
                    moves[effect.shot][-1] = (at_frame * seq_frame, scale, x * fitted, y * fitted)
    for index, keyframes in moves.items():
        parent = storyline[index][0]
        transform = ET.Element("adjust-transform")
        parent.insert(1 if parent.find("conform-rate") is not None else 0, transform)
        for name in ("position", "scale"):
            param = ET.SubElement(transform, "param", name=name)
            animation = ET.SubElement(param, "keyframeAnimation")
            for time, scale, x, y in keyframes:
                value = f"{x:.4f} {y:.4f}" if name == "position" else f"{scale:g} {scale:g}"
                # In the clip's own (source) time, like its markers.
                ET.SubElement(animation, "keyframe", time=_time(time), value=value, interp="linear", curve="linear")

    sequence.set("duration", _time(offset))
    ET.indent(root)
    body = ET.tostring(root, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n{body}\n'
