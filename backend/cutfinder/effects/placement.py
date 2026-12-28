"""Where effects may go on the timeline — deterministic rules, no I/O.

The model only proposes moments; what is legal is decided here:

* an effect lies completely inside one shot of the primary storyline and never
  under a B-roll cover;
* effects do not overlap: :data:`MIN_GAP_S` stays free between two;
* at most :data:`MAX_PER_MINUTE` start within any minute, and the same effect
  does not come back within :data:`REPEAT_S`.

The last rule is for effects picked automatically. One the user asked for only
has to fit its shot and overlap nothing, and it goes before the others.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..domain.models import EffectCue, Shot

MIN_GAP_S = 4.0
MAX_PER_MINUTE = 4
REPEAT_S = 40.0
_EDGE_S = 0.05       # tolerated overhang: a shot's length is rounded to whole frames
_PHOTO_S = 3.0


@dataclass(frozen=True)
class Window:
    """A visible stretch of one storyline shot, in source time."""

    shot: int            # index into the shot list
    clip_id: int
    start_s: float
    end_s: float
    offset_s: float      # timeline position of start_s


@dataclass(frozen=True)
class PlacedEffect:
    cue: EffectCue
    shot: int
    timeline_s: float


def visible_windows(shots: list[Shot]) -> list[Window]:
    """Every stretch of moving picture on the primary storyline that no cover hides."""
    spine: list[tuple[int, Shot, float]] = []
    covers: list[tuple[float, float]] = []
    offset = 0.0
    host: tuple[Shot, float] | None = None
    for index, shot in enumerate(shots):
        length = max(0.0, shot.out_s - shot.in_s) or (_PHOTO_S if shot.roll == "photo" else 0.0)
        if shot.placement == "cover" and host is not None and shot.cover_at_s is not None:
            begin = host[1] + max(0.0, shot.cover_at_s - host[0].in_s)
            covers.append((begin, begin + length))
            continue
        spine.append((index, shot, offset))
        host = (shot, offset) if shot.roll == "a" else None
        offset += length

    out: list[Window] = []
    for index, shot, begin in spine:
        if shot.roll == "photo":
            continue
        cursor, end = begin, begin + max(0.0, shot.out_s - shot.in_s)
        hidden = sorted(c for c in covers if c[0] < end and c[1] > begin)
        for lo, hi in [*hidden, (end, end)]:
            if lo > cursor:
                out.append(Window(index, shot.clip_id, shot.in_s + cursor - begin,
                                  shot.in_s + min(lo, end) - begin, cursor))
            cursor = max(cursor, hi)
    return out


def place_effects(shots: list[Shot], cues: Iterable[EffectCue]) -> list[PlacedEffect]:
    """The *cues* that fit *shots*, in timeline order. The user's win a conflict, then earlier ones."""
    windows = visible_windows(shots)
    placed: list[PlacedEffect] = []
    for cue in sorted(cues, key=lambda c: c.origin != "user"):
        window = next(
            (w for w in windows if w.clip_id == cue.clip_id
             and w.start_s - _EDGE_S <= cue.at_s and cue.at_s + cue.dur_s <= w.end_s + _EDGE_S),
            None,
        )
        if window is None:
            continue
        at = window.offset_s + max(0.0, cue.at_s - window.start_s)
        if any(at < p.timeline_s + p.cue.dur_s and p.timeline_s < at + cue.dur_s for p in placed):
            continue
        auto = [p for p in placed if p.cue.origin == cue.origin == "auto"]
        if any(at < p.timeline_s + p.cue.dur_s + MIN_GAP_S and p.timeline_s < at + cue.dur_s + MIN_GAP_S
               or (p.cue.effect == cue.effect and abs(p.timeline_s - at) < REPEAT_S) for p in auto):
            continue
        starts = sorted([*(p.timeline_s for p in auto), at])
        if any(b - a < 60 for a, b in zip(starts, starts[MAX_PER_MINUTE:])):
            continue
        placed.append(PlacedEffect(cue, window.shot, at))
    return sorted(placed, key=lambda p: p.timeline_s)


def fit_beat(window: Window, beat_s: float, dur_s: float) -> float | None:
    """Start time for an effect that should hit at *beat_s*; ``None`` when it would miss the moment."""
    latest = window.end_s - dur_s
    if latest < window.start_s:
        return None
    at = min(max(beat_s, window.start_s), latest)
    return at if abs(at - beat_s) <= 1.2 else None
