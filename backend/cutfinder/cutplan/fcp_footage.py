"""Putting clips of the rough cut into its Final Cut Pro project, whatever was changed there since."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from ..domain.models import Shot
from .fcp_timeline import RETIMED, Clip, Timeline, media_path
from .fcpxml import MediaInfo, Resources, clean_name, fcp_time, frame_range, play_at

_SAME_S = 0.5                        # two parts of a file that share less than this are not the same shot


@dataclass(frozen=True)
class Place:
    shot: Shot
    at: Fraction | None              # timeline seconds; None when nothing of its day is there to go by


def places(timeline: Timeline, shots: Sequence[Shot], wanted: Collection[int]) -> list[Place]:
    """Where the *wanted* clips of the rough cut go, in order; those that are there already are left out.

    A clip goes next to the shot that is closest to it in the rough cut and still on
    the timeline: right after an earlier one, or right before a later one.
    """
    main = [s for s in shots if s.placement != "cover"]
    out = []
    for i, shot in enumerate(main):
        if shot.clip_id not in wanted or _found(timeline, shot):
            continue
        near = sorted((j for j, s in enumerate(main) if j != i and s.clip_date == shot.clip_date),
                      key=lambda j: (abs(j - i), j > i))
        at = next((clips[-1].end if j < i else clips[0].start for j in near if (clips := _found(timeline, main[j]))), None)
        out.append(Place(shot, at))
    return out


def _found(timeline: Timeline, shot: Shot) -> list[Clip]:
    """The clips of the storyline that show (some of) *shot*, in order."""
    if not shot.clip_path:
        return []
    file = os.path.realpath(shot.clip_path)
    out = []
    for clip in timeline.clips:
        path = media_path(timeline.asset(clip.element))
        if path is None or os.path.realpath(path) != file:
            continue
        begin = float(clip.local - clip.media_start)
        shared = min(begin + float(clip.dur), shot.out_s) - max(begin, shot.in_s)
        # At another speed the clip's own times say nothing about the file's.
        if clip.problem == RETIMED or shot.roll == "photo" or shared > min(_SAME_S, (shot.out_s - shot.in_s) / 2):
            out.append(clip)
    return out


def footage_clip(timeline: Timeline, path: Path, info: MediaInfo, in_s: float, out_s: float) -> ET.Element:
    """The part of a file between two of its seconds as a clip, not on the timeline yet."""
    element = timeline.root.find("resources")
    assert element is not None and info.rate is not None
    resources, frame = Resources(element), timeline.frame
    # Final Cut Pro may write the path in another way than the catalog.
    known = next((str(p) for a in element.iterfind("asset") if (p := media_path(a)) is not None
                  and os.path.realpath(p) == os.path.realpath(path)), str(path))
    ref = resources.asset_id(known, info)
    first, length = frame_range(in_s, out_s, info, frame)
    clip = ET.Element("asset-clip", {
        "ref": ref, "name": clean_name(path.stem),
        "format": next(a.get("format", "") for a in element.iterfind("asset") if a.get("id") == ref),
        "start": fcp_time(info.start + first / info.rate), "duration": fcp_time(length * frame),
        "tcFormat": "DF" if info.drop_frame else "NDF"})
    play_at(clip, info, 1 / frame)
    return clip
