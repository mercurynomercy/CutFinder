"""Changing the effects of a Final Cut Pro project — pure, no I/O.

Only elements that belong to a CutFinder effect are added or taken out of the
exported FCPXML; everything else stays as Final Cut Pro wrote it.
"""

from __future__ import annotations

import copy
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

from .fcp_timeline import NOTE, SOUND_NOTE, Clip, PlacedEffect, PlacedSound, Piece, Timeline
from .fcpxml import (
    AudioInfo,
    EffectClip,
    MediaInfo,
    Resources,
    add_zoom,
    attach,
    clean_name,
    connect_effect,
    connect_sounds,
    effect_key,
    fcp_time,
    fitted_height,
    play_at,
)

_VERSION = re.compile(r" · (?:助手|Assist) v(\d+)$")


def _lanes(timeline: Timeline, begin: Fraction, finish: Fraction) -> tuple[int, int]:
    """The lowest and the highest lane in use between two moments; 0 is the storyline itself."""
    lanes = [0, *(lane for clip in timeline.clips for element, lane, start, dur in timeline.connected(clip)
                  if element.tag != "caption" and start < finish and start + dur > begin)]
    return min(lanes), max(lanes)


def add_effect(timeline: Timeline, piece: Piece, at: Fraction, effect: EffectClip,
               media: Mapping[str, MediaInfo], sounds: Mapping[str, AudioInfo]) -> None:
    """Put *effect* on *piece*, starting at timeline second *at*, above and below whatever is there."""
    clip, frame = piece.clip, timeline.frame
    # Final Cut Pro's grid for connected clips starts at the clip's first frame.
    offset = round((at - clip.start) / frame) * frame
    end = clip.local + ((piece.start + piece.dur - clip.start) // frame) * frame
    begin, finish = clip.start + offset, at + Fraction(effect.dur_s)
    lowest, highest = _lanes(timeline, begin, finish)
    moves = connect_effect(
        Resources(_resources(timeline)), clip.element, effect, clip.local + offset, end, 1 / frame, media, sounds,
        lane=max(1, highest) + 1, sound_lane=lowest - 1,
    )
    asset = timeline.asset(clip.element)
    sizes = {f.get("id"): (int(f.get("width") or 0), int(f.get("height") or 0))
             for f in _resources(timeline).iterfind("format")}
    picture = sizes.get(asset.get("format") if asset is not None else None, (0, 0))
    frame_size = sizes.get(timeline.sequence.get("format"), (0, 0))
    add_zoom(clip.element, moves, fitted_height(picture, frame_size) if all((*picture, *frame_size)) else 1.0)


def set_effect_sounds(timeline: Timeline, effect: PlacedEffect, items: Sequence[tuple[str, float, float]],
                      sounds: Mapping[str, AudioInfo], *, own: str = "") -> None:
    """Let *effect* play *items* (file, delay, gain) instead of the sounds it has; *own* is the name of the user's sound."""
    clip, frame = effect.clip, timeline.frame
    for element in effect.sounds:
        clip.element.remove(element)
    at = clip.local + effect.start - clip.start
    end = clip.local + (clip.dur // frame) * frame
    connect_sounds(Resources(_resources(timeline)), clip.element, effect.key, items, sounds, at,
                   min(end, at + effect.dur) if own else end, 1 / frame,
                   _lanes(timeline, effect.start, effect.end)[0] - 1, own=own)


def _anchor(timeline: Timeline, at: Fraction) -> tuple[Clip, Fraction] | None:
    """The clip that something starting at timeline second *at* hangs on, and how far into it on the frames."""
    clip = next((c for c in timeline.clips if c.start <= at < c.end), None)
    if clip is None:
        return None
    # Final Cut Pro's grid for connected clips starts at the clip's first frame.
    return clip, min(round((at - clip.start) / timeline.frame), math.ceil(clip.dur / timeline.frame) - 1) * timeline.frame


def add_sound(timeline: Timeline, at: Fraction, sound_id: str, name: str, path: Path, info: AudioInfo,
              gain_db: float) -> PlacedSound | None:
    """Let a sound of the user's library start at timeline second *at*; ``None`` when there is no room before the end."""
    anchor = _anchor(timeline, at)
    if anchor is None:
        return None
    (clip, offset), frame = anchor, timeline.frame
    begin = clip.start + offset
    dur = min(info.duration // frame, (timeline.end - begin) // frame) * frame
    if dur <= 0:
        return None
    element = ET.Element("asset-clip", {
        "ref": Resources(_resources(timeline)).sound_id(str(path), info), "name": clean_name(name),
        "lane": str(_lanes(timeline, begin, begin + dur)[0] - 1), "offset": fcp_time(clip.local + offset), "start": "0s",
        "duration": fcp_time(dur), "audioRole": "effects",
    })
    ET.SubElement(element, "note").text = SOUND_NOTE + sound_id
    ET.SubElement(element, "adjust-volume")
    set_gain(element, gain_db)
    attach(clip.element, element)
    return PlacedSound(sound_id, element, clip, begin, dur)


def picture_clip(timeline: Timeline, sound_id: str, name: str, path: Path, info: MediaInfo, gain_db: float) -> ET.Element:
    """A clip of the user's library with its picture and sound, not on the timeline yet."""
    resources, frame = Resources(_resources(timeline)), timeline.frame
    ref = resources.asset_id(str(path), info)
    fmt = next(a.get("format", "") for a in resources.element.iterfind("asset") if a.get("id") == ref)
    assert info.rate is not None
    element = ET.Element("asset-clip", {
        "ref": ref, "name": clean_name(name), "format": fmt, "start": fcp_time(info.start),
        "duration": fcp_time(max(info.frames / info.rate // frame, 1) * frame),
        "tcFormat": "DF" if info.drop_frame else "NDF", "audioRole": "effects"})
    ET.SubElement(element, "note").text = SOUND_NOTE + sound_id
    play_at(element, info, 1 / frame)
    ET.SubElement(element, "adjust-volume")
    set_gain(element, gain_db)
    return element


def add_reaction(timeline: Timeline, at: Fraction, element: ET.Element, sound_id: str) -> PlacedSound | None:
    """Cover the whole picture with *element* (of :func:`picture_clip`) from timeline second *at*; what is said goes on."""
    anchor = _anchor(timeline, at)
    if anchor is None:
        return None
    clip, offset = anchor
    begin = clip.start + offset
    dur = min(timeline.length(element), (timeline.end - begin) // timeline.frame * timeline.frame)
    if dur <= 0:
        return None
    element.set("duration", fcp_time(dur))
    element.set("offset", fcp_time(clip.local + offset))
    element.set("lane", str(max(1, _lanes(timeline, begin, begin + dur)[1]) + 1))
    volume = element.find("adjust-volume")
    assert volume is not None
    element.insert(list(element).index(volume), ET.Element("adjust-conform", type="fill"))
    attach(clip.element, element)
    return PlacedSound(sound_id, element, clip, begin, dur, True)


def move_sound(timeline: Timeline, sound: PlacedSound, at: Fraction) -> PlacedSound:
    """Let *sound* start at timeline second *at* instead, with whatever the user did to it."""
    anchor = _anchor(timeline, at)
    if anchor is None:
        return sound
    clip, offset = anchor
    begin = clip.start + offset
    sound.clip.element.remove(sound.element)
    sound.element.set("offset", fcp_time(clip.local + offset))
    lowest, highest = _lanes(timeline, begin, begin + sound.dur)
    sound.element.set("lane", str(max(1, highest) + 1 if sound.pictured else lowest - 1))
    attach(clip.element, sound.element)
    return replace(sound, clip=clip, start=begin)


def set_gain(element: ET.Element, gain_db: float) -> None:
    """The volume of a clip, within what Final Cut Pro can do."""
    volume = element.find("adjust-volume")
    if volume is None:                       # exported without one while it plays at its own level
        volume = ET.Element("adjust-volume")
        before = {"note", "conform-rate", "timeMap", "adjust-crop", "adjust-corners", "adjust-conform", "adjust-transform", "adjust-blend"}
        element.insert(next((i for i, child in enumerate(element) if child.tag not in before), len(element)), volume)
    volume.set("amount", f"{min(max(gain_db, -96), 12):g}dB")


def redraw_effect(timeline: Timeline, pieces: Sequence[PlacedEffect], effect: EffectClip, media: Mapping[str, MediaInfo],
                  words: str = "") -> None:
    """Show another drawing of an effect that is there. Time, order, sounds, zoom and what the user did to it stay.

    Layers that are not on the timeline are left out, except the one called *words*: it is put back on top.
    """
    resources = Resources(_resources(timeline))
    drawn = {Path(path).stem.partition("-")[2]: (path, name) for path, name in effect.layers}

    def show(element: ET.Element, layer: str) -> None:
        path, name = drawn[layer]
        ref = resources.asset_id(path, media[path])
        asset = next(a for a in resources.element.iterfind("asset") if a.get("id") == ref)
        element.set("ref", ref)
        element.set("format", asset.get("format", ""))
        element.set("name", clean_name(name))
        for note in element.findall("note"):
            note.text = NOTE + Path(path).stem

    missing = words in drawn and all(layer != words for piece in pieces for layer, _ in piece.layers)
    for piece in pieces:
        for layer, element in piece.layers:
            show(element, layer)
        for sound in piece.sounds:
            for note in sound.findall("note"):
                note.text = NOTE + effect_key(effect.overlay)
        if missing:
            below = piece.layers[-1][1]
            top = ET.Element(below.tag, {**below.attrib, "lane": str(_lanes(timeline, piece.start, piece.end)[1] + 1)})
            top.extend(copy.deepcopy(e) for e in below if e.tag in ("note", "conform-rate"))
            show(top, words)
            attach(piece.clip.element, top)


def drop_layers(pieces: Iterable[PlacedEffect], layers: Collection[str]) -> None:
    """Take some layers of an effect out; the others, its sounds and its zoom stay."""
    for piece in pieces:
        for layer, element in piece.layers:
            if layer in layers:
                piece.clip.element.remove(element)


def remove_effect(timeline: Timeline, effect: PlacedEffect) -> bool:
    """Take *effect* out → whether its zoom went too (``False``: the user changed it, so it stays)."""
    host = effect.clip.element
    for element in (*(video for _, video in effect.layers), *effect.sounds):
        host.remove(element)
    if not effect.record.keys:
        return True
    removed = False
    for clip in timeline.clips:        # a cut through the zoom leaves a part of it on the next clip
        keys = timeline.zoom_keys(clip, effect)
        removed = removed or bool(keys)
        transform = clip.element.find("adjust-transform")
        if not keys or transform is None:
            continue
        for param in transform.findall("param"):
            for extra in param.findall("param"):
                param.remove(extra)
            for animation in param.findall("keyframeAnimation"):
                for key in [k for k in animation if any(k is own for own in keys)]:
                    animation.remove(key)
                if not len(animation):
                    transform.remove(param)
        if not len(transform):
            clip.element.remove(transform)
    return removed


def _resources(timeline: Timeline) -> ET.Element:
    element = timeline.root.find("resources")
    assert element is not None
    return element


def as_new_project(timeline: Timeline, event: str, name: str) -> ET.Element:
    """A document with just this project under a new *name*, and only the resources it uses.

    Without its uid Final Cut Pro cannot take it for the project it came from.
    """
    project = timeline.project
    project.set("name", clean_name(name))
    for attribute in ("uid", "modDate"):
        project.attrib.pop(attribute, None)
    root = ET.Element("fcpxml", version=timeline.root.get("version", "1.13"))
    by_id = {e.get("id"): e for e in _resources(timeline)}
    used: set[str | None] = set()
    todo = [project]
    while todo:
        for element in todo.pop().iter():
            for ref in (element.get("ref"), element.get("format")):
                if ref in by_id and ref not in used:
                    used.add(ref)
                    todo.append(by_id[ref])
    ET.SubElement(root, "resources").extend(e for i, e in by_id.items() if i in used)
    ET.SubElement(root, "event", name=event).append(project)
    return root


def base_name(name: str) -> str:
    """The project's name without the version CutFinder adds."""
    return _VERSION.sub("", name)


def next_version(name: str, taken: Iterable[str], lang: str = "zh") -> str:
    """``"原名"`` → ``"原名 · 助手 v2"``, counting on from the newest version in *taken*."""
    base = base_name(name)
    numbers = [int(m[1]) for other in (name, *taken) if base_name(other) == base and (m := _VERSION.search(other))]
    return f"{base} · {'Assist' if lang == 'en' else '助手'} v{max(numbers, default=1) + 1}"


_COUNTED = {
    "gap", "filter-video", "filter-audio", "timeMap", "adjust-volume", "adjust-transform", "adjust-crop",
    "marker", "chapter-marker",
}
_Place = tuple[int, Fraction, Fraction, Fraction]


def lost(sent: Timeline, arrived: Timeline, slack: Fraction = Fraction(1, 2)) -> list[str]:
    """Names of what is in the project *sent* but missing in the one that *arrived*, or more than *slack* frames
    away from its place there.

    Final Cut Pro says nothing when it drops a transition for lack of footage or shifts clips onto its frames.
    """
    def count(project: ET.Element) -> Counter[tuple[str, str]]:
        return Counter((e.tag, e.get("name") or e.get("value") or "") for e in project.iter() if e.tag in _COUNTED)

    names = {name or tag for tag, name in count(sent.project) - count(arrived.project)}
    there = _places(arrived)
    for key, places in _places(sent).items():
        left = there.get(key, [])
        for place in places:
            match = next((p for p in left if p[0] == place[0] and all(
                abs(a - b) <= slack * sent.frame for a, b in zip(p[1:], place[1:]))), None)
            if match is None:
                names.add(key[1] or key[0])
            else:
                left.remove(match)
    return sorted(names)


def _places(timeline: Timeline) -> dict[tuple[str, str], list[_Place]]:
    """(kind, name) → lane, start, duration and first own time of all that is on the timeline."""
    out: dict[tuple[str, str], list[_Place]] = {}
    for clip in timeline.clips:
        for element, lane, start, dur, first in [
            (clip.element, 0, clip.start, clip.dur, clip.local),
            *((e, lane, at, dur, timeline.first(e)) for e, lane, at, dur in timeline.connected(clip)),
        ]:
            # A gap's own time means nothing.
            out.setdefault((element.tag, element.get("name") or ""), []).append(
                (lane, start, dur, Fraction(0) if element.tag == "gap" else first))
    for start, end in timeline.transitions:
        out.setdefault(("transition", ""), []).append((0, start, end - start, Fraction(0)))
    return out
