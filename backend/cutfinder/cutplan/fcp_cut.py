"""Cutting the timeline of a Final Cut Pro project — pure, no I/O.

All times are timeline seconds before any of the edits, so several edits can be
given at once. Whatever is attached to the storyline follows it:

- a cover, title, caption or sound stays with the picture it started on; what a
  cut takes away from under it, it loses in length
- music plays on through a cut from the same beginning and ends that much earlier
- a CutFinder effect that a cut runs into goes completely, with its sounds and zoom;
  so does a sound of the user's library, however long it is
- a transition at a cut goes

Something put in between moves everything after it back; music plays on under it.
"""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from .fcp_edit import remove_effect
from .fcp_timeline import Clip, EffectRecord, PlacedEffect, PlacedSound, Timeline, read_project, seconds
from .fcpxml import attach

_MARKERS = {"marker", "chapter-marker", "analysis-marker"}
# What can hold the fades of a clip's own sound and picture (not those of what is attached to it).
_FADED = {"adjust-volume", "adjust-blend", "audio-channel-source", "audio-role-source", "sync-source", "mc-source"}
_MOVED_S = 10                        # how far a layer can be from the rest of its effect and still belong to it
_MUSIC_S = 10                        # sound that runs longer than this is music, even without the role

_NOWHERE = Fraction(-10 ** 9)

# Why something cannot be cut.
AUDITION, RAMP, STORYLINE, NOTHING = "audition", "ramp", "storyline", "nothing"


class CannotCut(Exception):
    """The edit is not possible; nothing was changed."""

    def __init__(self, why: str, at: Fraction) -> None:
        super().__init__(why)
        self.why = why
        self.at = at


@dataclass(frozen=True)
class Delete:
    start: Fraction
    end: Fraction
    leave_gap: bool = False


@dataclass(frozen=True)
class Move:
    start: Fraction
    end: Fraction
    to: Fraction


@dataclass(frozen=True)
class Split:
    at: Fraction


@dataclass(frozen=True)
class Insert:
    """Something new in the storyline; it gets as long as the clip that *make* returns for a timeline."""

    at: Fraction
    make: Callable[[Timeline], ET.Element]


Edit = Delete | Move | Split | Insert


@dataclass(frozen=True)
class Attached:
    """Something connected to the storyline that an edit changed."""

    tag: str
    name: str
    start: Fraction                  # before the edit


@dataclass
class Outcome:
    """What the edits did besides cutting the storyline."""

    timeline: Timeline
    effects: list[PlacedEffect] = field(default_factory=list)   # taken out because a cut ran into them
    kept_zooms: list[PlacedEffect] = field(default_factory=list)  # of those, the ones whose zoom the user had changed
    sounds: list[PlacedSound] = field(default_factory=list)     # of the user's library, taken out for the same reason
    gone: list[Attached] = field(default_factory=list)
    shortened: list[Attached] = field(default_factory=list)
    transitions: list[Fraction] = field(default_factory=list)
    music: bool = False                                          # some music ends earlier now
    new_time: Callable[[Fraction], Fraction] = field(default=lambda at: at)


@dataclass(eq=False)
class _Piece:
    """A stretch of the storyline between two cuts."""

    element: ET.Element
    was: Fraction                    # where it started
    dur: Fraction
    local: Fraction                  # its own time at its first frame
    lead: list[tuple[ET.Element, Fraction]] = field(default_factory=list)  # transitions before it, how long before it they start
    now: Fraction = Fraction(0)


@dataclass(eq=False)
class _New:
    """Something to put in the storyline."""

    element: ET.Element
    at: Fraction
    dur: Fraction


@dataclass(eq=False)
class _Item:
    element: ET.Element
    start: Fraction
    dur: Fraction
    music: bool

    @property
    def end(self) -> Fraction:
        return self.start + self.dur


def cut(timeline: Timeline, edits: Sequence[Edit], record_of: Callable[[Path, str], EffectRecord]) -> Outcome:
    """Carry out *edits* on the project of *timeline*, in place → the timeline as it is now, and what came with it.

    Raises :class:`CannotCut` before anything is changed.
    """
    end = timeline.end

    def on_frame(at: Fraction) -> Fraction:
        # Off the frame grid, Final Cut Pro shifts everything behind the cut without a word.
        return min(max(round(at / timeline.frame) * timeline.frame, Fraction(0)), end)

    deletes = _merged(Delete(on_frame(e.start), on_frame(e.end), e.leave_gap) for e in edits if isinstance(e, Delete))
    moves = [Move(on_frame(e.start), on_frame(e.end), on_frame(e.to)) for e in edits if isinstance(e, Move)]
    moves = [m for m in moves if m.start < m.end and not m.start <= m.to <= m.end]
    splits = {on_frame(e.at) for e in edits if isinstance(e, Split)}
    inserts = []
    for e in edits:
        if isinstance(e, Insert):
            element = e.make(timeline)
            inserts.append(_New(element, on_frame(e.at), timeline.length(element)))
    joins = {at for d in deletes for at in (d.start, d.end)} | {at for m in moves for at in (m.start, m.end, m.to)}
    joins |= {new.at for new in inserts}
    points = sorted(joins | {at for at in splits if all(at != c.start for c in timeline.clips)} - {Fraction(0), end})
    if not (points or inserts) or any(d.start == 0 and d.end == end and not d.leave_gap for d in deletes):
        raise CannotCut(NOTHING, points[0] if points else Fraction(0))
    _check(timeline, points, joins, deletes)

    out = Outcome(timeline)
    effects = timeline.effects(record_of)
    hit = [e for e in effects if _hit(e.start, e.end, joins, deletes)]
    # A layer the user moved away from the others goes with them, and they with it.
    hit += [e for e in effects if e not in hit and _in_part(e) and any(
        h.key == e.key and _in_part(h) and abs(h.start - e.start) < _MOVED_S for h in hit)]
    for effect in sorted(hit, key=lambda e: e.start):
        if not remove_effect(timeline, effect) and all(e.key != effect.key for e in out.effects):
            out.kept_zooms.append(effect)
        out.effects.append(effect)
    ours = [s for s in timeline.sounds() if not s.is_card]
    for sound in ours:
        if _hit(sound.start, sound.end, joins, deletes):
            sound.clip.element.remove(sound.element)
            out.sounds.append(sound)

    spine = timeline.sequence.find("spine")
    assert spine is not None
    leads: dict[int, list[tuple[ET.Element, Fraction]]] = {}
    trail: list[tuple[ET.Element, Fraction]] = []
    for element, (start, stop) in zip([e for e in spine if e.tag == "transition"], timeline.transitions):
        if any(start <= at <= stop for at in points) or _hit(start, stop, set(), deletes):
            out.transitions.append(start)
            continue
        after = next((e for e in list(spine)[list(spine).index(element) + 1:] if e.tag != "transition"), None)
        clip = next((c for c in timeline.clips if c.element is after), None)
        (trail if clip is None else leads.setdefault(id(after), [])).append(
            (element, (end if clip is None else clip.start) - start))

    items = _detach(timeline, points, joins, deletes, {id(s.element) for s in ours})
    pieces: list[_Piece] = []
    for clip in timeline.clips:
        pieces += _bladed(clip, [p for p in points if clip.start < p < clip.end], leads.get(id(clip.element), []))

    order = _reordered(pieces, deletes, moves, inserts, end)
    at = Fraction(0)
    for piece in order:
        piece.now = at
        at += piece.dur
    for item in items:
        _put_back(item, timeline, order, joins, deletes, inserts, out)

    tc = timeline.tc_start
    for child in list(spine):
        spine.remove(child)
    for piece in order:
        for transition, before in piece.lead:
            transition.set("offset", _time(tc + piece.now - before))
            spine.append(transition)
        piece.element.set("offset", _time(tc + piece.now))
        spine.append(piece.element)
    for transition, before in trail:
        transition.set("offset", _time(tc + at - before))
        spine.append(transition)
    timeline.sequence.set("duration", _time(at))

    def new_time(old: Fraction) -> Fraction:
        """Where what was at *old* is now; for something cut out, where the cut is."""
        there = next((p for p in order if p.was <= old < p.was + p.dur), None)
        if there is not None:
            return there.now + old - there.was
        return next((p.now for p in sorted(order, key=lambda p: p.was) if p.was >= old), at)

    out.new_time = new_time
    out.timeline = read_project(timeline.root, timeline.project)
    return out


def _time(value: Fraction) -> str:
    return f"{value.numerator}s" if value.denominator == 1 else f"{value.numerator}/{value.denominator}s"


def _merged(deletes: Iterable[Delete]) -> list[Delete]:
    out: list[Delete] = []
    for d in sorted((d for d in deletes if d.start < d.end), key=lambda d: d.start):
        if out and d.start <= out[-1].end and d.leave_gap == out[-1].leave_gap:
            out[-1] = Delete(out[-1].start, max(out[-1].end, d.end), d.leave_gap)
        elif not out or d.end > out[-1].end:
            out.append(Delete(max(d.start, out[-1].end) if out else d.start, d.end, d.leave_gap))
    return out


def _in_part(effect: PlacedEffect) -> bool:
    return len(effect.layers) < len(effect.record.layers)


def _hit(start: Fraction, end: Fraction, joins: Iterable[Fraction], deletes: Iterable[Delete]) -> bool:
    return any(start < at < end for at in joins) or any(d.start < end and d.end > start for d in deletes)


def _check(timeline: Timeline, points: Iterable[Fraction], joins: set[Fraction], deletes: list[Delete]) -> None:
    for clip in timeline.clips:
        inside = next((p for p in points if clip.start < p < clip.end), None)
        if inside is not None and clip.element.tag == "audition":
            raise CannotCut(AUDITION, inside)
        speed = clip.element.findall("timeMap/timept")
        if inside is not None and (len(speed) > 2 or any(p.get("interp") not in (None, "linear") for p in speed)):
            raise CannotCut(RAMP, inside)
        for element, _, start, dur in timeline.connected(clip):
            if element.tag in ("spine", "audition") and _hit(start, start + dur, joins, deletes) and not any(
                    d.start <= start and start + dur <= d.end for d in deletes):
                raise CannotCut(STORYLINE, start)


def _detach(timeline: Timeline, points: list[Fraction], joins: set[Fraction], deletes: list[Delete],
            effects: set[int]) -> list[_Item]:
    """Take off what may need another place: music, what a cut touches, and all that hangs on a clip being cut.

    *effects* are elements that are never music.
    """
    out = []
    for clip in timeline.clips:
        lost_host = _hit(clip.start, clip.end, points, deletes)
        for element, _, start, dur in list(timeline.connected(clip)):
            music = id(element) not in effects and not timeline.shows_picture(element) and element.tag in ("asset-clip", "audio", "clip", "ref-clip") and (
                (element.get("audioRole") or element.get("role") or "").startswith("music") or dur > _MUSIC_S)
            if music or lost_host or _hit(start, start + dur, joins, deletes):
                clip.element.remove(element)
                out.append(_Item(element, start, dur, music))
    return out


def _bladed(clip: Clip, points: list[Fraction], lead: list[tuple[ET.Element, Fraction]]) -> list[_Piece]:
    out = [_Piece(clip.element, clip.start, clip.dur, clip.local, lead)]
    for at in points:
        left = out[-1]
        right = _Piece(copy.deepcopy(left.element), at, left.was + left.dur - at, left.local + at - left.was)
        left.dur = at - left.was
        left.element.set("duration", _time(left.dur))
        right.element.set("start", _time(right.local))
        right.element.set("duration", _time(right.dur))
        _split_sound(left.element, right.element, right.local)
        for element, fade in ((left.element, "fadeOut"), (right.element, "fadeIn")):
            for holder in (e for e in element if e.tag in _FADED):
                for param in holder.iter("param"):
                    for extra in param.findall(fade):
                        param.remove(extra)
        for element, keeps_left in ((left.element, True), (right.element, False)):
            for marker in [m for m in element if m.tag in _MARKERS]:
                if (seconds(marker.get("start")) < right.local) != keeps_left:
                    element.remove(marker)
        out.append(right)
    return out


def _split_sound(left: ET.Element, right: ET.Element, at: Fraction) -> None:
    """Sound that starts or ends apart from its picture does so only at the outer ends."""
    if left.get("audioStart") is None and left.get("audioDuration") is None:
        return
    begin = seconds(left.get("audioStart") or left.get("start"))
    end = begin + seconds(left.get("audioDuration") or left.get("duration"))
    for element, start, stop in ((left, begin, min(at, end)), (right, max(at, begin), end)):
        if start < stop:
            element.set("audioStart", _time(start))
            element.set("audioDuration", _time(stop - start))
        else:
            for name in ("audioStart", "audioDuration"):
                element.attrib.pop(name, None)
            element.set("srcEnable", "video")


def _reordered(pieces: list[_Piece], deletes: list[Delete], moves: list[Move], inserts: list[_New],
               end: Fraction) -> list[_Piece]:
    order: list[_Piece] = []
    for piece in pieces:
        gone = next((d for d in deletes if d.start <= piece.was < d.end), None)
        if gone is None:
            order.append(piece)
        elif gone.leave_gap and gone.start == piece.was:
            gap = ET.Element("gap", name="Gap", offset="0s", start="3600s", duration=_time(gone.end - gone.start))
            order.append(_Piece(gap, gone.start, gone.end - gone.start, Fraction(3600)))
    for new in inserts:
        index = next((i for i, p in enumerate(order) if p.was >= new.at), len(order))
        # It was nowhere before, so that nothing looks for its place there.
        order.insert(index, _Piece(new.element, _NOWHERE, new.dur, seconds(new.element.get("start"))))
    for move in moves:
        block = [p for p in order if move.start <= p.was < move.end]
        rest = [p for p in order if p not in block]
        # In front of whatever came next where it goes, wherever that is by now.
        where = min((p.was for p in rest if p.was >= move.to), default=end)
        index = next((i for i, p in enumerate(rest) if p.was == where), len(rest))
        order = [*rest[:index], *block, *rest[index:]]
    return order


def _put_back(item: _Item, timeline: Timeline, order: list[_Piece], joins: set[Fraction], deletes: list[Delete],
              inserts: list[_New], out: Outcome) -> None:
    ripples = [d for d in deletes if not d.leave_gap]

    def removed(until: Fraction) -> Fraction:
        return sum((min(d.end, until) - d.start for d in ripples if d.start < until), Fraction(0))

    def added(until: Fraction, *, there: bool = True) -> Fraction:
        """What is new before *until*, and *there* itself."""
        return sum((new.dur for new in inserts if new.at < until or there and new.at == until), Fraction(0))

    element = item.element
    was = Attached(element.tag, element.get("name") or "", item.start)
    if item.music:
        first = timeline.first(element)
        start = item.start - removed(item.start) + added(item.start)
        shorter = item.dur - removed(item.end) + removed(item.start)
        dur = wanted = item.end - removed(item.end) + added(item.end, there=False) - start
        if wanted > shorter:         # as far as there is more of it
            asset = timeline.asset(element)
            whole = seconds(asset.get("start")) + seconds(asset.get("duration")) - first if asset is not None else shorter
            dur = min(wanted, max(whole // timeline.frame * timeline.frame, shorter))
        host = next((p for p in order if p.now <= start < p.now + p.dur), None)
        if dur < timeline.frame or host is None:
            out.gone.append(was)
            return
        out.music = out.music or shorter < item.dur or dur < wanted
        if dur != item.dur or inserts:
            # Volume changes were made for what is said at that moment.
            for animation in element.iterfind("adjust-volume/param/keyframeAnimation"):
                for key, following in reversed([*pairwise([*animation, None])]):
                    old = item.start + seconds(key.get("time")) - first
                    key.set("time", _time(first + old - removed(old) + added(old) - start))
                    if following is not None and following.get("time") == key.get("time"):
                        animation.remove(key)
        anchor = host.local + start - host.now
    else:
        inside = next((d for d in deletes if d.start <= item.start < d.end), None)
        begin, finish = item.start, item.end
        if inside is not None and finish <= inside.end:
            out.gone.append(was)
            return
        if inside is not None and not inside.leave_gap:
            begin = inside.end
        # Something moved away or in between: it stays with the picture it began on.
        moved = joins - {at for d in deletes for at in (d.start, d.end)} | {new.at for new in inserts}
        finish = min([finish, *(at for at in moved if begin < at < finish)])
        dur = finish - begin - (removed(finish) - removed(begin))
        if dur < timeline.frame:
            out.gone.append(was)
            return
        if dur != item.dur:
            out.shortened.append(was)
        if begin != item.start:
            element.set("start", _time(timeline.first(element) + begin - item.start))
        host = next((p for p in order if p.was <= begin < p.was + p.dur), None)
        if host is None:             # it began before the storyline does
            host = min(order, key=lambda p: abs(p.was - begin))
        anchor = host.local + begin - host.was
    if dur != item.dur:
        element.set("duration", _time(dur))
    element.set("offset", _time(anchor))
    attach(host.element, element)
