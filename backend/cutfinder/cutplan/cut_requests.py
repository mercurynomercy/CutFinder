"""From cuts as the user described them to exact places on the timeline — pure, no I/O."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from fractions import Fraction

from ..domain.models import TimelineEdit
from ..ports.assist import CutRequest
from .assist_parse import fine_clock
from .fcp_cut import Delete, Edit, Insert, Move, Split
from .fcp_timeline import Clip, Timeline

# A time this close to an existing cut means that cut; otherwise a sliver of the clip would stay behind.
_SAME_S = Fraction(1, 4)


class Unclear(Exception):
    """The request cannot be placed; *key* and *values* are the message for the user."""

    def __init__(self, key: str, **values: object) -> None:
        super().__init__(key)
        self.key = key
        self.values = values


def numbered(timeline: Timeline) -> list[Clip]:
    """The clips the way a user counts them: without gaps."""
    return [c for c in timeline.clips if c.element.tag != "gap"]


def clip_rows(timeline: Timeline) -> list[str]:
    return [f"{n}. {fine_clock(float(c.start + timeline.tc_start))}–{fine_clock(float(c.end + timeline.tc_start))} "
            f"{c.element.get('name') or ''}" for n, c in enumerate(numbered(timeline), start=1)]


def resolve(timeline: Timeline, requests: Iterable[CutRequest]) -> list[Edit]:
    clips = numbered(timeline)
    edges = {at for c in timeline.clips for at in (c.start, c.end)}

    def clip(number: int) -> Clip:
        if not 0 <= number < len(clips):
            raise Unclear("cut_no_clip", n=len(clips), clip=number + 1)
        return clips[number]

    def time(said: float) -> Fraction:
        at = Fraction(said).limit_denominator(1000)
        return at - timeline.tc_start if at >= timeline.tc_start else at

    def snapped(at: Fraction) -> Fraction:
        near = min(edges, key=lambda e: abs(e - at))
        return near if abs(near - at) <= _SAME_S else at

    def stretch(r: CutRequest) -> tuple[Fraction, Fraction]:
        if r.start_s is None or r.end_s is None:
            if r.clip is None:
                raise Unclear("cut_ask_where")
            return clip(r.clip).start, clip(r.clip).end
        start, end = sorted((time(r.start_s), time(r.end_s)))
        if start >= timeline.end:
            raise Unclear("assist_past_end", end=fine_clock(float(timeline.end)))
        a, b = snapped(start), snapped(min(end, timeline.end))
        return (a, b) if a < b else (start, end)

    out: list[Edit] = []
    for r in requests:
        if r.op == "delete":
            out.append(Delete(*stretch(r), r.leave_gap))
        elif r.op == "trim":
            if r.clip is None or (r.seconds is None and r.keep_s is None):
                raise Unclear("cut_ask_where")
            c = clip(r.clip)
            away = Fraction(r.seconds if r.seconds is not None else float(c.dur) - (r.keep_s or 0)).limit_denominator(1000)
            if away <= 0:
                raise Unclear("cut_longer")
            if away >= c.dur - timeline.frame / 2:
                raise Unclear("cut_too_much", clip=r.clip + 1, dur=f"{float(c.dur):.1f}")
            out.append(Delete(c.start, c.start + away, r.leave_gap) if r.edge == "start"
                       else Delete(c.end - away, c.end, r.leave_gap))
        elif r.op == "split":
            if r.start_s is None:
                raise Unclear("cut_ask_where")
            if time(r.start_s) >= timeline.end:
                raise Unclear("assist_past_end", end=fine_clock(float(timeline.end)))
            out.append(Split(time(r.start_s)))
        else:
            start, end = stretch(r)
            if r.to in ("start", "end"):
                to = Fraction(0) if r.to == "start" else timeline.end
            elif r.to_clip is not None:
                to = clip(r.to_clip).start if r.to == "before" else clip(r.to_clip).end
            elif r.to_s is not None:
                to = min(snapped(time(r.to_s)), timeline.end)
            else:
                raise Unclear("cut_ask_where")
            if start <= to <= end:
                raise Unclear("cut_no_move")
            out.append(Move(start, end, to))
    return out


def as_model(edit: Edit) -> TimelineEdit:
    if isinstance(edit, Split):
        return TimelineEdit(op="split", start_s=float(edit.at), end_s=float(edit.at))
    assert not isinstance(edit, Insert)      # cards are put on the list by the assistant's hand for sounds
    if isinstance(edit, Move):
        return TimelineEdit(op="move", start_s=float(edit.start), end_s=float(edit.end), to_s=float(edit.to))
    return TimelineEdit(op="delete", start_s=float(edit.start), end_s=float(edit.end), leave_gap=edit.leave_gap)


def from_model(edit: TimelineEdit, card: Callable[[TimelineEdit], Insert]) -> Edit:
    """The cut itself; :func:`cut` puts the times back on the frames. *card* makes what an insert puts in."""
    if edit.op == "insert":
        return card(edit)
    start, end = Fraction(edit.start_s), Fraction(edit.end_s)
    if edit.op == "split":
        return Split(start)
    return Move(start, end, Fraction(edit.to_s or 0)) if edit.op == "move" else Delete(start, end, edit.leave_gap)
