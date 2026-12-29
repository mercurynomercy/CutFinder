"""The list of cuts shown to the user before anything is done."""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable
from fractions import Fraction
from pathlib import Path

from ..cutplan.assist_parse import fine_clock
from ..cutplan.cut_requests import from_model
from ..cutplan.fcp_cut import Attached, Insert, Outcome, cut
from ..cutplan.fcp_timeline import Clip, EffectRecord, PlacedEffect, Timeline, read_project
from ..domain.models import CutSide, TimelineEdit
from ..ports.assist import FootageLines

_SIDE_S = 2                          # played on each side of a cut
_INSIDE_S = .3                       # closer to the end of a sentence than this does not cut it
_WORDS = 160


class CutList:
    """Describes cuts of one timeline, without changing it."""

    def __init__(self, timeline: Timeline, footage: FootageLines, record_of: Callable[[Path, str], EffectRecord],
                 say: Callable[..., str], card: Callable[[TimelineEdit], Insert],
                 picture_of: Callable[[TimelineEdit], Path | None]) -> None:
        self._timeline = timeline
        self._footage = footage
        self._record_of = record_of
        self._say = say
        self._card = card
        self._picture_of = picture_of

    def _clock(self, at: float) -> str:
        return fine_clock(at + float(self._timeline.tc_start))

    def label(self, edit: TimelineEdit) -> str:
        at = {"start": self._clock(edit.start_s), "end": self._clock(edit.end_s), "dur": f"{edit.end_s - edit.start_s:.1f}"}
        if edit.op == "insert":
            return self._say("cut_insert_footage" if edit.path else "cut_insert", name=edit.name, **at)
        if edit.op != "move":
            return self._say(f"cut_{edit.op}{'_gap' if edit.leave_gap else ''}", **at)
        end = float(self._timeline.end)
        to = edit.to_s or 0
        where = "start" if to <= 0 else "end" if to >= end else "at"
        return self._say("cut_move", **{**at, "to": self._say(f"cut_there_{where}", to=self._clock(to))})

    def described(self, edits: Iterable[TimelineEdit]) -> list[TimelineEdit]:
        """The *edits* with what is said there, and a warning where a sentence is cut in two."""
        out = []
        for edit in edits:
            joins = {"delete": [edit.start_s, edit.end_s], "move": [edit.start_s, edit.end_s, edit.to_s or 0],
                     "insert": [edit.start_s]}.get(edit.op, [])
            halves = [(at, text) for at in joins if (text := self._cut_sentence(Fraction(at)))]
            out.append(edit.model_copy(update={
                "label": self.label(edit), "words": self._words(edit) if edit.op in ("delete", "move") else edit.words,
                "warning": "\n".join(self._say("cut_half", at=self._clock(at), text=text) for at, text in halves),
                "sides": self._sides(edit)}))
        return out

    def _words(self, edit: TimelineEdit) -> str:
        said: list[str] = []
        for clip in self._timeline.clips:
            begin, end = max(clip.start, Fraction(edit.start_s)), min(clip.end, Fraction(edit.end_s))
            if begin < end and clip.path is not None and clip.path.is_file():
                a, b = _source(clip, begin), _source(clip, end)
                said += [" ".join(line.text.split()) for line in self._footage.lines(clip.path, a, b)[1]
                         if min(line.end_s, b) - max(line.start_s, a) > _INSIDE_S]
        text = " ".join(filter(None, dict.fromkeys(said)))
        return text if len(text) <= _WORDS else f"{text[:_WORDS]}…"

    def _cut_sentence(self, at: Fraction) -> str:
        """What is being said at *at*, when a cut there would go through it."""
        clip = next((c for c in self._timeline.clips if c.start + self._timeline.frame < at < c.end - self._timeline.frame), None)
        if clip is None or clip.path is None or not clip.path.is_file():
            return ""
        source = _source(clip, at)
        _, lines, spoken = self._footage.lines(
            clip.path, max(_source(clip, clip.start), source - _SIDE_S), min(_source(clip, clip.end), source + _SIDE_S))
        return next((" ".join(line.text.split()) for line in lines if spoken
                     and line.start_s + _INSIDE_S < source < line.end_s - _INSIDE_S), "")

    def _sides(self, edit: TimelineEdit) -> list[CutSide]:
        if edit.op == "split" or edit.leave_gap:
            return []
        left, right = (edit.to_s or 0, edit.start_s) if edit.op == "move" else (edit.start_s, edit.end_s)
        before = next((c for c in self._timeline.clips if c.start < Fraction(left) <= c.end), None)
        if edit.op == "insert":
            card = Path(edit.path) if edit.path else self._picture_of(edit)
            if before is None or before.path is None or not before.path.is_file() or card is None:
                return []
            end = _source(before, Fraction(left))
            return [CutSide(path=str(before.path), start_s=max(end - _SIDE_S, _source(before, before.start)), end_s=end),
                    CutSide(path=str(card), start_s=edit.from_s, end_s=edit.from_s + (
                        min(edit.end_s - edit.start_s, _SIDE_S) if edit.path else edit.end_s - edit.start_s))]
        after = next((c for c in self._timeline.clips if c.start <= Fraction(right) < c.end), None)
        if before is None or after is None or before.path is None or after.path is None:
            return []
        if not before.path.is_file() or not after.path.is_file():
            return []
        end, start = _source(before, Fraction(left)), _source(after, Fraction(right))
        return [CutSide(path=str(before.path), start_s=max(end - _SIDE_S, _source(before, before.start)), end_s=end),
                CutSide(path=str(after.path), start_s=start, end_s=min(start + _SIDE_S, _source(after, after.end)))]

    def summary(self, edits: list[TimelineEdit], label_of: Callable[[PlacedEffect], str]) -> str:
        """How long the project will be, and what else goes; tried out on a copy."""
        root = copy.deepcopy(self._timeline.root)
        original = [p for p in self._timeline.root.iter("project")].index(self._timeline.project)
        trial = read_project(root, [p for p in root.iter("project")][original])
        outcome = cut(trial, [from_model(e, self._card) for e in edits], self._record_of)
        rows = [self._say("cut_plan", n=len(edits), before=fine_clock(float(self._timeline.end)),
                          after=fine_clock(float(outcome.timeline.end)))]
        if outcome.effects:
            rows.append(self._say("cut_effects", list="、".join(dict.fromkeys(map(label_of, outcome.effects)))))
        if outcome.sounds:
            rows.append(self._say("cut_sounds", list="、".join(dict.fromkeys(
                self._say("sound_label", name=s.element.get("name") or "") for s in outcome.sounds))))
        return "\n".join(rows + self.side_effects(outcome))

    def side_effects(self, outcome: Outcome) -> list[str]:
        rows = [self._say(key, list=self._counted(items)) for key, items in
                (("cut_gone", outcome.gone), ("cut_shortened", outcome.shortened)) if items]
        if outcome.transitions:
            rows.append(self._say("cut_transitions", n=len(outcome.transitions)))
        if outcome.music:
            rows.append(self._say("cut_music"))
        return rows

    def _counted(self, items: list[Attached]) -> str:
        titles = sum(i.tag in ("title", "caption") for i in items)
        return "、".join(self._say(key, n=n) for key, n in (("cut_titles", titles), ("cut_clips", len(items) - titles)) if n)


def _source(clip: Clip, at: Fraction) -> float:
    return float(clip.local + at - clip.start - clip.media_start)

