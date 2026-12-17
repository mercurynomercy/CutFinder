"""Cover placement — deterministic rules for B-roll laid over A-roll.

The model only says *which* B-roll covers and *where in the A-roll speech* it
starts; everything legal about that is decided here:

* a *passage* is a run of consecutive A-roll shots of one shooting date;
* the speaker is seen for :data:`COVER_LEAD_S` before the passage's first cover;
* covers never overlap and never leave their passage (they may run across the
  cuts inside it, which hides the jump cuts);
* a B clip that was recording during the covered moment (second camera) is
  synced by capture time.

A cover that doesn't fit is moved later (lead-in, overlap) or trimmed; when
less than :data:`MIN_COVER_S` would remain at its spot it is moved earlier, and
if the passage still has no room it becomes a standalone shot right after it,
so the chosen footage is never silently dropped.

Output order: each A-roll shot is followed by the covers that *start* in it.
No I/O.
"""

from __future__ import annotations

import datetime as _dt
from collections.abc import Callable, Mapping

from ..domain.models import ClipDetail, Shot

COVER_LEAD_S = 2.0
MIN_COVER_S = 2.0  # shorter reads as a flash; a shorter pick keeps its own length
_PHOTO_S = 3.0
_EPS = 0.002  # stored times are rounded to milliseconds


def place_covers(shots: list[Shot], details: Mapping[int, ClipDetail]) -> list[Shot]:
    """Return *shots* with every cover legal (or turned standalone)."""
    out: list[Shot] = []
    hosts: list[Shot] = []                     # the open passage's A-roll shots
    covers: list[tuple[Shot, Shot]] = []  # (cover, A-roll shot listed before it)
    broken = False  # a standalone shot followed: the next A-roll starts a new passage
    tail: list[Shot] = []  # standalone shots listed after the passage

    def flush() -> None:
        out.extend(_place_passage(hosts, covers, details))
        out.extend(tail)
        hosts.clear()
        covers.clear()
        tail.clear()

    for shot in shots:
        if shot.roll != "a" and shot.placement == "cover":
            if hosts and _same_day(shot, hosts[-1]):
                covers.append((shot, hosts[-1]))
            else:
                (tail if hosts else out).append(_standalone(shot))
        elif shot.roll == "a":
            if broken or (hosts and hosts[-1].clip_date != shot.clip_date):
                flush()
                broken = False
            hosts.append(_standalone(shot))
        else:
            broken = bool(hosts)
            (tail if hosts else out).append(_standalone(shot))
    flush()
    return out


def _place_passage(
    hosts: list[Shot], covers: list[tuple[Shot, Shot]], details: Mapping[int, ClipDetail],
) -> list[Shot]:
    if not hosts:
        return []
    offsets = [0.0]
    for host in hosts:
        offsets.append(offsets[-1] + _length(host))
    end = offsets[-1]

    def host_at(t: float) -> int:
        return next((i for i in range(len(hosts)) if t < offsets[i + 1] - _EPS), len(hosts) - 1)

    wanted: list[tuple[float, Shot]] = []
    for cover, listed_after in covers:
        i = next(i for i, h in enumerate(hosts) if h is listed_after)
        at = cover.cover_at_s
        if at is None:
            at = hosts[i].in_s
        # The same clip may be split into several shots: take the one holding *at*.
        i = next(
            (j for j, h in enumerate(hosts)
             if h.clip_id == hosts[i].clip_id and h.in_s - _EPS <= at < h.out_s),
            i,
        )
        wanted.append((offsets[i] + min(max(at - hosts[i].in_s, 0.0), _length(hosts[i])), cover))

    placed: list[list[Shot]] = [[] for _ in hosts]
    fallback: list[Shot] = []
    cursor = COVER_LEAD_S
    for start, cover in sorted(wanted, key=lambda w: w[0]):
        length = _length(cover) or (_PHOTO_S if cover.roll == "photo" else 0.0)
        floor = min(MIN_COVER_S, length) - _EPS
        start = max(start, cursor)
        if end - start < floor:
            start = max(cursor, end - length)
        start, in_s, length = _sync(cover, start, length, floor, end, hosts, offsets, host_at, details)
        length = min(length, end - start)
        if length <= 0 or length < floor:
            fallback.append(_standalone(cover))
            continue
        i = host_at(start)
        placed[i].append(cover.model_copy(update={
            "cover_at_s": round(hosts[i].in_s + start - offsets[i], 3),
            "in_s": round(in_s, 3),
            "out_s": round(in_s + length, 3),
            "chapter": hosts[i].chapter,
        }))
        cursor = start + length

    return [s for host, over in zip(hosts, placed) for s in (host, *over)] + fallback


def _sync(
    cover: Shot, start: float, length: float, floor: float, end: float, hosts: list[Shot], offsets: list[float],
    host_at: Callable[[float], int], details: Mapping[int, ClipDetail],
) -> tuple[float, float, float]:
    """(start, in point, length), synced by capture time when B was rolling then."""
    unsynced = (start, cover.in_s, length)
    if start >= end:
        return unsynced
    i = host_at(start)
    a_time = _captured(details.get(hosts[i].clip_id))
    b = details.get(cover.clip_id)
    b_time = _captured(b)
    if a_time is None or b_time is None or b is None or not b.duration_s:
        return unsynced
    # Seconds into the B clip at which the covered A-roll moment was recorded.
    delta = a_time + hosts[i].in_s + (start - offsets[i]) - b_time
    if delta > b.duration_s - floor or delta <= -length:
        return unsynced
    if delta >= 0:
        return start, delta, min(length, b.duration_s - delta)
    later = start - delta  # B started rolling mid-window: start the cover there
    if later >= offsets[i + 1] or min(end - later, b.duration_s) < floor:
        return unsynced
    return later, 0.0, min(length, b.duration_s)


def _captured(detail: ClipDetail | None) -> float | None:
    """Recording start as a UTC timestamp; only an embedded, zoned time is trusted."""
    if detail is None or detail.date_source != "embedded" or not detail.capture_time:
        return None
    try:
        value = _dt.datetime.fromisoformat(detail.capture_time)
    except ValueError:
        return None
    return value.timestamp() if value.tzinfo is not None else None


def _length(shot: Shot) -> float:
    return max(0.0, shot.out_s - shot.in_s)


def _same_day(a: Shot, b: Shot) -> bool:
    return not (a.clip_date and b.clip_date) or a.clip_date == b.clip_date


def _standalone(shot: Shot) -> Shot:
    if shot.placement == "standalone" and shot.cover_at_s is None:
        return shot
    return shot.model_copy(update={"placement": "standalone", "cover_at_s": None})
