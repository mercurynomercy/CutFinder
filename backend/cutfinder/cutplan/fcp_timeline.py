"""Reading a Final Cut Pro library exported as FCPXML — pure, no I/O.

Times on the timeline are seconds from its start. A connected clip's ``offset``
counts in its host's own (source) time; what a clip shows is found by taking its
asset's start away from that.
"""

from __future__ import annotations

import datetime as _dt
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from ..domain.models import EffectTweak

# What CutFinder writes on its overlays and sounds; Final Cut Pro shows it as the clip's notes.
NOTE = "CutFinder 特效 "
# ... and on the sounds of the user's own library.
SOUND_NOTE = "CutFinder 音效 "
_SOUND_ID = re.compile(re.escape(SOUND_NOTE) + r"([0-9a-f]{12})\b")
_NOTE_KEY = re.compile(re.escape(NOTE) + r"([0-9a-f]{16})(?:-([a-z]+))?\b")
# Effects from before the note existed are found by where CutFinder keeps its overlays.
_OVERLAY = re.compile(r"/effects/[^/]+/overlays/([0-9a-f]{16})(?:-([a-z]+))?\.mov$")
_FCP_SOUNDS = "/Final Cut Pro Sound Effects/"
_PICTURES = {"asset-clip", "video", "clip", "ref-clip", "mc-clip", "sync-clip", "audition", "spine", "live-drawing"}
_NEAR_S = .07        # two frames: a zoom is written on the sequence's frames, not on the clip's

# Why a part of the timeline cannot take an effect.
COMPOUND, RETIMED, NO_VIDEO, HIDDEN, TAKEN, TRANSITION = "compound", "retimed", "no_video", "hidden", "taken", "transition"


@dataclass(frozen=True)
class ProjectInfo:
    event: str
    name: str
    modified: str                    # ISO, or "" when unknown


@dataclass(frozen=True)
class EffectRecord:
    """What is known about one of CutFinder's overlays from the file next to it."""

    effect: str = ""                 # library id
    name: str = ""
    text: str = ""
    at_s: float = 0.0                # in the clip's source time
    dur_s: float = 0.0
    keys: tuple[tuple[float, float, float, float], ...] = ()
    tweak: EffectTweak = EffectTweak()
    layers: tuple[str, ...] = ()     # what it was made of; () = one video
    sounds: frozenset[str] | None = None  # names of the sounds it may play; None = unknown


@dataclass(frozen=True, eq=False)
class Clip:
    """One item of the primary storyline."""

    element: ET.Element
    start: Fraction                  # on the timeline
    dur: Fraction
    local: Fraction                  # its own time at its first frame
    path: Path | None                # the file it plays, when it plays one straight through
    media_start: Fraction            # its own time at the file's first frame
    problem: str = ""                # why it cannot carry an effect

    @property
    def end(self) -> Fraction:
        return self.start + self.dur


@dataclass(frozen=True, eq=False)
class PlacedEffect:
    """An effect of CutFinder found on the timeline, with those of its layers that are there."""

    key: str
    layers: list[tuple[str, ET.Element]]  # (id, video) from the lowest up; the id is "" when it is in one piece
    sounds: list[ET.Element]
    clip: Clip
    start: Fraction
    dur: Fraction
    record: EffectRecord

    @property
    def end(self) -> Fraction:
        return self.start + self.dur


@dataclass(frozen=True, eq=False)
class PlacedSound:
    """A sound of the user's library found on the timeline."""

    id: str
    element: ET.Element
    clip: Clip                       # what it hangs on
    start: Fraction
    dur: Fraction
    pictured: bool = False           # it has a picture that is seen

    @property
    def is_card(self) -> bool:
        """It is part of the storyline, between two shots."""
        return self.element is self.clip.element

    @property
    def end(self) -> Fraction:
        return self.start + self.dur

    @property
    def gain_db(self) -> float:
        volume = self.element.find("adjust-volume")
        return float((volume.get("amount") or "0").removesuffix("dB")) if volume is not None else 0.0


@dataclass(frozen=True, eq=False)
class Piece:
    """A stretch of one clip that is seen on the timeline and can carry an effect."""

    clip: Clip
    start: Fraction                  # on the timeline
    dur: Fraction

    @property
    def source_s(self) -> float:
        """Seconds into the file at the piece's start."""
        assert self.clip.path is not None
        return float(self.clip.local + self.start - self.clip.start - self.clip.media_start)


def _iso(value: str) -> str:
    try:
        return _dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S %z").isoformat()
    except ValueError:
        return ""


def list_projects(root: ET.Element) -> list[ProjectInfo]:
    """Every project of the library, most recently changed first."""
    found = [
        ProjectInfo(event.get("name", ""), project.get("name", ""), _iso(project.get("modDate", "")))
        for event in root.iter("event") for project in event.findall("project")
    ]
    # Same time zone within one export, so the text sorts by time.
    return sorted(found, key=lambda p: p.modified, reverse=True)


def list_events(root: ET.Element) -> list[str]:
    return [event.get("name", "") for event in root.iter("event")]


def seconds(value: str | None) -> Fraction:
    """``"1001/30000s"`` → seconds."""
    return Fraction((value or "0s").rstrip("s"))


def media_path(asset: ET.Element | None) -> Path | None:
    rep = asset.find("media-rep") if asset is not None else None
    url = urlparse(rep.get("src", "")) if rep is not None else None
    return Path(unquote(url.path)) if url is not None and url.scheme == "file" else None


@dataclass
class Timeline:
    """One project of an export."""

    root: ET.Element
    project: ET.Element
    sequence: ET.Element
    frame: Fraction
    clips: list[Clip] = field(default_factory=list)
    transitions: list[tuple[Fraction, Fraction]] = field(default_factory=list)

    @property
    def end(self) -> Fraction:
        return max((c.end for c in self.clips), default=Fraction(0))

    @property
    def tc_start(self) -> Fraction:
        """The time Final Cut Pro shows at the first frame."""
        return seconds(self.sequence.get("tcStart"))

    def asset(self, element: ET.Element) -> ET.Element | None:
        ref = element.get("ref")
        return next((a for a in self.root.iterfind("resources/asset") if a.get("id") == ref), None) if ref else None

    # ── connected clips ──────────────────────────────────────────

    def connected(self, clip: Clip) -> Iterable[tuple[ET.Element, int, Fraction, Fraction]]:
        """(element, lane, timeline start, duration) of everything attached to *clip*."""
        for child in clip.element:
            if child.get("lane"):
                at = clip.start + seconds(child.get("offset")) - clip.local
                yield child, int(child.get("lane", "0")), at, self.length(child)

    def first(self, element: ET.Element) -> Fraction:
        """The element's own time at its first frame."""
        if element.get("start"):
            return seconds(element.get("start"))
        if element.tag in ("ref-clip", "mc-clip"):
            media = next((m for m in self.root.iterfind("resources/media") if m.get("id") == element.get("ref")), None)
            inside = media[0] if media is not None and len(media) else None
            return seconds(inside.get("tcStart")) if inside is not None else Fraction(0)
        if element.tag in ("clip", "sync-clip"):
            return seconds(element.get("tcStart"))
        asset = self.asset(element) if element.tag == "asset-clip" else None
        return seconds(asset.get("start")) if asset is not None else Fraction(0)

    def length(self, element: ET.Element) -> Fraction:
        if element.get("duration"):
            return seconds(element.get("duration"))
        if element.tag == "audition":
            return self.length(element[0]) if len(element) else Fraction(0)
        if element.tag == "spine":
            return max((seconds(c.get("offset")) + self.length(c) for c in element if c.tag != "transition"),
                       default=Fraction(0))
        asset = self.asset(element)
        return seconds(asset.get("duration")) if asset is not None else Fraction(0)

    def shows_picture(self, element: ET.Element) -> bool:
        if element.tag not in _PICTURES or element.get("enabled") == "0" or element.get("srcEnable") == "audio":
            return False
        asset = self.asset(element) if element.tag == "asset-clip" else None
        return asset is None or asset.get("hasVideo") == "1"

    # ── CutFinder's effects ──────────────────────────────────────

    def effects(self, record_of: Callable[[Path, str], EffectRecord]) -> list[PlacedEffect]:
        """Every effect CutFinder put on the timeline, in order. *record_of* takes the overlay file and its key."""
        found = []
        for clip in self.clips:
            connected = list(self.connected(clip))
            videos = []
            for element, lane, start, dur in connected:
                path = media_path(self.asset(element))
                match = _OVERLAY.search(str(path)) or _NOTE_KEY.search(element.findtext("note") or "")
                if lane >= 1 and path is not None and match is not None:
                    videos.append((match[1], start, start + dur, lane, match[2] or "", element, path))
            # Layers that share some time are one effect. Copies of it elsewhere are others.
            groups: list[list[Any]] = []
            for video in sorted(videos, key=lambda v: v[:4]):
                if groups and groups[-1][-1][0] == video[0] and video[1] < max(v[2] for v in groups[-1]):
                    groups[-1].append(video)
                else:
                    groups.append([video])
            for group in groups:
                key, start = group[0][:2]
                dur = max(v[2] for v in group) - start
                group.sort(key=lambda v: v[3])
                record = record_of(group[0][6], key)
                sounds = [e for e, sound_lane, at, _ in connected
                          if sound_lane < 0 and self._is_sound_of(e, key, record) and start - self.frame <= at < start + dur]
                found.append(PlacedEffect(key, [(v[4], v[5]) for v in group], sounds, clip, start, dur, record))
        # Of those that start together, the lowest first.
        return sorted(found, key=lambda e: (e.start, int(e.layers[0][1].get("lane", "0"))))

    def _is_sound_of(self, element: ET.Element, key: str, record: EffectRecord) -> bool:
        noted = _NOTE_KEY.search(element.findtext("note") or "")
        if noted is not None:
            return noted[1] == key
        path = str(media_path(self.asset(element)))
        return _FCP_SOUNDS in path and (record.sounds is None or Path(path).stem in record.sounds)

    def sounds(self) -> list[PlacedSound]:
        """Every sound of the user's library on the timeline, in order, with the cards in the storyline."""
        found = [PlacedSound(match[1], element, clip, start, dur, self.shows_picture(element)) for clip in self.clips
                 for element, _, start, dur in [(clip.element, 0, clip.start, clip.dur), *self.connected(clip)]
                 if (match := _SOUND_ID.search(element.findtext("note") or ""))]
        return sorted(found, key=lambda s: s.start)

    # ── where an effect may go ───────────────────────────────────

    def pieces(self, start: Fraction, end: Fraction, effects: Iterable[PlacedEffect],
               taken: Iterable[PlacedEffect] | None = None) -> tuple[list[Piece], set[str]]:
        """The usable stretches between *start* and *end*, and why the rest is not.

        Of the *effects* there are, those in *taken* keep their place to themselves; all of them unless given.
        """
        effects = list(effects)
        ours = {id(video) for e in effects for _, video in e.layers}
        blocked = [(a, b, TRANSITION) for a, b in self.transitions]
        blocked += [(e.start, e.end, TAKEN) for e in (effects if taken is None else taken)]
        for clip in self.clips:
            blocked += [(at, at + dur, HIDDEN) for element, lane, at, dur in self.connected(clip)
                        if lane > 0 and id(element) not in ours and self.shows_picture(element)]
        out: list[Piece] = []
        problems: set[str] = set()
        for clip in self.clips:
            cursor, limit = max(clip.start, start), min(clip.end, end)
            if cursor >= limit:
                continue
            if clip.problem:
                problems.add(clip.problem)
                continue
            for lo, hi, why in sorted(b for b in blocked if b[0] < limit and b[1] > cursor):
                if lo > cursor:
                    out.append(Piece(clip, cursor, lo - cursor))
                problems.add(why)
                cursor = max(cursor, hi)
            if cursor < limit:
                out.append(Piece(clip, cursor, limit - cursor))
        return out, problems

    # ── what the user did to a clip ──────────────────────────────

    def is_graded(self, clip: Clip) -> bool:
        """Its colours no longer are those of the file."""
        return any(clip.element.find(tag) is not None
                   for tag in ("filter-video", "filter-video-mask", "adjust-colorConform"))

    def is_reframed(self, clip: Clip, effects: Iterable[PlacedEffect]) -> bool:
        """The user moved, scaled or cropped it (zooms of our own effects do not count)."""
        if any(clip.element.find(tag) is not None for tag in ("adjust-crop", "adjust-corners")):
            return True
        transform = clip.element.find("adjust-transform")
        if transform is None:
            return False
        if transform.attrib or any(p.get("name") not in ("position", "scale") for p in transform):
            return True
        owned = {id(k) for e in effects for k in self.zoom_keys(clip, e)}
        return any(id(k) not in owned for k in transform.iterfind("param/keyframeAnimation/keyframe"))

    def zoom_keys(self, clip: Clip, effect: PlacedEffect) -> list[ET.Element]:
        """The keyframes on *clip* that belong to *effect*; none when the user changed its zoom."""
        record = effect.record
        if not record.keys or clip.path is None or clip.path != effect.clip.path:
            return []
        begin = float(clip.media_start) + record.at_s
        scales = {round(k[1], 3) for k in record.keys}
        out = []
        for param in clip.element.iterfind("adjust-transform/param"):
            for key in param.iterfind("keyframeAnimation/keyframe"):
                if not begin - _NEAR_S <= float(seconds(key.get("time"))) <= begin + record.dur_s + _NEAR_S:
                    continue
                if param.get("name") == "scale":
                    value = float((key.get("value") or "0").split()[0])
                    if all(abs(value - s) > .005 for s in scales):
                        return []
                out.append(key)
        return out


def open_project(root: ET.Element, event: str, name: str) -> Timeline | None:
    """The project called *name*, or ``None``."""
    project = next((p for e in root.iter("event") if e.get("name") == event
                    for p in e.findall("project") if p.get("name") == name), None)
    if project is None or project.find("sequence") is None:
        return None
    return read_project(root, project)


def read_project(root: ET.Element, project: ET.Element) -> Timeline:
    sequence = project.find("sequence")
    assert sequence is not None
    formats = {f.get("id"): f for f in root.iterfind("resources/format")}
    frame = seconds(formats[sequence.get("format")].get("frameDuration", "1/30s"))
    timeline = Timeline(root, project, sequence, frame)
    cursor = tc_start = timeline.tc_start
    for element in sequence.iterfind("spine/*"):
        start = seconds(element.get("offset")) if element.get("offset") else cursor
        length = timeline.length(element)
        if element.tag == "transition":
            timeline.transitions.append((start - tc_start, start - tc_start + length))
            continue
        cursor = start + length
        asset = timeline.asset(element) if element.tag == "asset-clip" else None
        media_start = seconds(asset.get("start")) if asset is not None else Fraction(0)
        problem = _problem(element, asset)
        timeline.clips.append(Clip(
            element, start - tc_start, length,
            timeline.first(element),
            None if problem else media_path(asset), media_start, problem,
        ))
    return timeline


def _problem(element: ET.Element, asset: ET.Element | None) -> str:
    if element.tag in ("ref-clip", "mc-clip", "sync-clip", "audition", "clip"):
        return COMPOUND
    if asset is None or asset.get("hasVideo") != "1" or media_path(asset) is None or element.get("enabled") == "0":
        return NO_VIDEO              # gaps, stills, generators, titles
    conform = element.find("conform-rate")
    if element.find("timeMap") is not None or (conform is not None and conform.get("scaleEnabled") != "0"):
        return RETIMED
    return ""
