"""Changing the effects of a Final Cut Pro project — pure, no I/O.

Only elements that belong to a CutFinder effect are added or taken out of the
exported FCPXML; everything else stays as Final Cut Pro wrote it.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterable, Mapping
from fractions import Fraction
from pathlib import Path

from .fcp_timeline import PlacedEffect, Piece, Timeline
from .fcpxml import AudioInfo, EffectClip, MediaInfo, Resources, add_zoom, clean_name, connect_effect, fitted_height

_VERSION = re.compile(r" · (?:助手|Assist) v(\d+)$")


def add_effect(timeline: Timeline, piece: Piece, at: Fraction, effect: EffectClip,
               media: Mapping[str, MediaInfo], sounds: Mapping[str, AudioInfo]) -> None:
    """Put *effect* on *piece*, starting at timeline second *at*, above and below whatever is there."""
    clip, frame = piece.clip, timeline.frame
    # Final Cut Pro's grid for connected clips starts at the clip's first frame.
    offset = round((at - clip.start) / frame) * frame
    end = clip.local + ((piece.start + piece.dur - clip.start) // frame) * frame
    begin, finish = clip.start + offset, at + Fraction(effect.dur_s)
    lanes = [0, *(lane for other in timeline.clips for element, lane, start, dur in timeline.connected(other)
                  if element.tag != "caption" and start < finish and start + dur > begin)]
    moves = connect_effect(
        Resources(_resources(timeline)), clip.element, effect, clip.local + offset, end, 1 / frame, media, sounds,
        lane=max(1, *lanes) + 1, sound_lane=min(0, *lanes) - 1,
    )
    asset = timeline.asset(clip.element)
    sizes = {f.get("id"): (int(f.get("width") or 0), int(f.get("height") or 0))
             for f in _resources(timeline).iterfind("format")}
    picture = sizes.get(asset.get("format") if asset is not None else None, (0, 0))
    frame_size = sizes.get(timeline.sequence.get("format"), (0, 0))
    add_zoom(clip.element, moves, fitted_height(picture, frame_size) if all((*picture, *frame_size)) else 1.0)


def redraw_effect(timeline: Timeline, pieces: Iterable[PlacedEffect], effect: EffectClip, media: MediaInfo) -> None:
    """Show another drawing of an effect that is there. Its time, layer, sounds and zoom stay as they are."""
    resources = Resources(_resources(timeline))
    ref = resources.asset_id(effect.overlay, media)
    asset = next(a for a in resources.element.iterfind("asset") if a.get("id") == ref)
    for piece in pieces:
        piece.overlay.set("ref", ref)
        piece.overlay.set("format", asset.get("format", ""))
        piece.overlay.set("name", clean_name(effect.name))
        for element in (piece.overlay, *piece.sounds):
            note = element.find("note")
            if note is not None and note.text:
                note.text = note.text.replace(piece.key, Path(effect.overlay).stem)


def remove_effect(timeline: Timeline, effect: PlacedEffect) -> bool:
    """Take *effect* out → whether its zoom went too (``False``: the user changed it, so it stays)."""
    host = effect.clip.element
    for element in (effect.overlay, *effect.sounds):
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
