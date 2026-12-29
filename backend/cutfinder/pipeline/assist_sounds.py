"""The assistant's hand for the user's own sounds: puts them on the timeline, swaps, removes and adjusts them.

It only ever does what was asked for. The effects have sounds of their own,
which are not touched here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..adapters.ffmpeg_probe import FfmpegProbe
from ..cutplan.assist_parse import fine_clock
from ..cutplan.cut_requests import Unclear
from ..cutplan.fcp_edit import add_sound, move_sound, set_gain
from ..cutplan.fcp_timeline import PlacedSound, Timeline
from ..cutplan.fcpxml import parse_audio_probe
from ..domain.models import AssistEdit, EditedEffect, SoundDef
from ..ports.assist import AssistModel, FootageLines, SoundIdea, SoundRequest
from ..sounds.library import SoundLibrary

if TYPE_CHECKING:
    from .assist_service import _Work

MARK = "sound:"                      # in front of the id, where an effect id could be too
_AROUND_S = 4                        # lines this close tell what suits a moment
_NEAR_S = Fraction(3, 2)             # "the sound at 1:32" may start this much earlier or later
# "add a …", up to the name of a sound at the end of the clause.
_NAMED = r"(?:加|来|插|放|换成|\b(?:add|insert|play|put in)\b)[^，。；,;.!?！？]*?(?<![a-z]){name}[”\"’']?\s*(?:的?(?:音效|声音|声)|sounds?)?\s*(?:吧|$|[，。；,;.!?！？])"
_NOT_A_SOUND = re.compile(r"特效|花字|字幕|文字|写|effect|caption|text|title", re.I)
_HOW = re.compile(r"[大小]声|[早晚]一?点|早\s*\d|晚\s*\d|loud|quiet|earlier|later", re.I)
_OTHER_SOUND = re.compile(r"音乐|原声|人声|说话|music|voice", re.I)
_ALL = re.compile(r"所有|全部|都|\b(all|every)\b", re.I)


class Question(Exception):
    """Something is missing; the text asks the user for it."""


@dataclass(frozen=True)
class _Heard:
    text: str
    start: Fraction                  # on the timeline
    end: Fraction

    def beat(self, quote: str) -> Fraction:
        """When *quote* is said."""
        where = self.text.find(quote) if quote else -1
        return self.start + (self.end - self.start) * Fraction(max(where, 0), max(len(self.text), 1))


class SoundHand:
    def __init__(self, library: SoundLibrary, model: AssistModel, footage: FootageLines, say: Callable[..., str]) -> None:
        self._library = library
        self._model = model
        self._footage = footage
        self._say = say

    def names(self) -> list[str]:
        """What the sounds are called, for telling that a message is about one."""
        return [name for s in self._library.load() for name in (s.name, *s.aliases)]

    def is_meant(self, text: str, effects: Collection[str], last: AssistEdit | None) -> bool:
        """What the model may miss: a library name that sounds like a caption ("add a yes"), and "quieter" right after
        a sound was worked on. *effects* are names a sound does not take away."""
        if not _NOT_A_SOUND.search(text) and any(
                name not in effects and re.search(_NAMED.format(name=re.escape(name)), text, re.I) for name in self.names()):
            return True
        shown = (last.changed + last.added)[-1:] if last is not None else []
        return bool(shown and shown[0].effect.startswith(MARK) and _HOW.search(text) and not _OTHER_SOUND.search(text))

    def used(self, ids: Collection[str]) -> None:
        """Projects link to these files from now on."""
        for sound in self._library.load():
            if sound.id in ids and not sound.used:
                self._library.change(sound.id, used=True)

    def label(self, name: str) -> str:
        return self._say("sound_label", name=name)

    # ── carrying out ─────────────────────────────────────────────

    def carry_out(self, work: _Work, text: str, edits: list[AssistEdit], blank: AssistEdit) -> AssistEdit:
        """Do what *text* asks for with sounds; :class:`Question` when something is missing."""
        library, timeline = self._library.load(), work.timeline
        placed = timeline.sounds()
        requests = self._model.sounds(text, [self._row(timeline, p) for p in placed], library)
        if not requests:
            raise Question(self._say("sound_ask_what"))
        tried: set[str] = set()
        start = end = None
        for request in requests:
            if request.op == "add":
                if not library:
                    raise Unclear("sound_none_yet")
                sound, at = self._choose(timeline, text, request, library, tried)
                tried.add(sound.id)
                self._put(work, sound, at, request.volume_db)
                start, end = at, at + Fraction(sound.duration_s)
                continue
            for old in self._meant(timeline, text, request, placed, edits):
                if request.op == "adjust":
                    self._adjust(work, old, request)
                else:
                    self._take_out(work, old)
                    if request.op == "replace":
                        sound = self._named(library, request.sound) if request.sound else self._suits(
                            timeline, text, old.start, library, tried | {old.id})
                        self._put(work, sound, old.start, request.volume_db)
                        tried |= {old.id}
                start, end = old.start, old.end
        return blank.model_copy(update={
            "start_s": None if start is None else float(start), "end_s": None if end is None else float(end),
            "rejected": [MARK + i for i in sorted(tried - {e.effect.removeprefix(MARK) for e in work.added})]})

    def another(self, work: _Work, last: AssistEdit, shown: EditedEffect, blank: AssistEdit) -> AssistEdit:
        """Another sound in place of the one added last."""
        at = Fraction(shown.start_s) - work.timeline.tc_start
        old = min((s for s in work.timeline.sounds() if MARK + s.id == shown.effect), key=lambda s: abs(s.start - at), default=None)
        if old is None:
            raise Unclear("sound_last_gone", project=work.target.project)
        rejected = {*last.rejected, shown.effect}
        sound = self._suits(work.timeline, "", old.start, self._library.load(), {r.removeprefix(MARK) for r in rejected})
        self._take_out(work, old)
        self._put(work, sound, old.start)
        return blank.model_copy(update={"start_s": float(old.start), "end_s": float(old.end), "rejected": sorted(rejected)})

    # ── what is meant ────────────────────────────────────────────

    def _row(self, timeline: Timeline, sound: PlacedSound) -> str:
        return f"{fine_clock(float(sound.start + timeline.tc_start))} {sound.element.get('name') or ''}"

    @staticmethod
    def _time(timeline: Timeline, said: float) -> Fraction:
        at = Fraction(said).limit_denominator(1000)
        at -= timeline.tc_start if at >= timeline.tc_start else 0
        if at >= timeline.end:
            raise Unclear("assist_past_end", end=fine_clock(float(timeline.end)))
        return at

    def _meant(self, timeline: Timeline, text: str, request: SoundRequest, placed: list[PlacedSound],
               edits: list[AssistEdit]) -> list[PlacedSound]:
        """The sounds on the timeline a request is about."""
        chosen = [placed[i] for i in request.existing]
        if not chosen and request.start_s is not None:
            start = self._time(timeline, request.start_s)
            end = max(start, self._time(timeline, request.end_s)) if request.end_s is not None else start
            chosen = [s for s in placed if s.start - _NEAR_S <= end and s.end + _NEAR_S >= start]
            if not chosen:
                raise Unclear("sound_none_there", at=fine_clock(float(start + timeline.tc_start)))
            if request.end_s is not None and request.op == "remove":
                return chosen
        elif not chosen:                     # "quieter": the one worked on last
            last = next((e for edit in reversed(edits) for e in edit.changed + edit.added if e.effect.startswith(MARK)), None)
            chosen = [s for s in placed if last is not None and MARK + s.id == last.effect
                      and abs(float(s.start + timeline.tc_start) - last.start_s) < _NEAR_S]
        if not placed:
            raise Unclear("sound_none_placed")
        if not chosen:
            raise Question(self._say("sound_ask_which", list=self._list(timeline, placed)))
        if len(chosen) > 1 and not request.existing and not _ALL.search(text):
            raise Question(self._say("sound_ask_which", list=self._list(timeline, chosen)))
        return chosen

    def _list(self, timeline: Timeline, sounds: list[PlacedSound]) -> str:
        return "\n".join(f"- {self._row(timeline, s)}" for s in sounds)

    def _named(self, library: list[SoundDef], sound_id: str) -> SoundDef:
        sound = next(s for s in library if s.id == sound_id)
        if not sound.enabled:
            raise Unclear("sound_switched_off", name=sound.name)
        return sound

    def _choose(self, timeline: Timeline, text: str, request: SoundRequest, library: list[SoundDef],
                tried: set[str]) -> tuple[SoundDef, Fraction]:
        """Which sound to add, and when it starts."""
        named = self._named(library, request.sound) if request.sound else None
        start = self._time(timeline, request.start_s) if request.start_s is not None else None
        end = self._time(timeline, request.end_s) if request.end_s is not None else None
        if request.words:
            at = self._when_said(timeline, request.words, start, end)
        elif start is None:
            raise Question(self._say("sound_ask_where"))
        elif end is None or end <= start:
            at = start
        else:                                # somewhere in a range: where it suits best
            heard = self._heard(timeline, start, end)
            idea = self._idea(text, heard, [named] if named else self._free(library, tried))
            line = heard[idea.line] if heard else _Heard("", start, end)
            return next(s for s in library if s.id == idea.sound), min(max(line.beat(idea.quote), start), end)
        return named or self._suits(timeline, text, at, library, tried), at

    @staticmethod
    def _free(library: list[SoundDef], tried: Collection[str]) -> list[SoundDef]:
        return [s for s in library if s.enabled and s.id not in tried]

    def _suits(self, timeline: Timeline, text: str, at: Fraction, library: list[SoundDef], tried: Collection[str]) -> SoundDef:
        """A sound for one moment that was not *tried* yet."""
        heard = self._heard(timeline, max(at - _AROUND_S, Fraction(0)), min(at + _AROUND_S, timeline.end))
        idea = self._idea(text, heard, self._free(library, tried))
        return next(s for s in library if s.id == idea.sound)

    def _idea(self, text: str, heard: list[_Heard], sounds: list[SoundDef]) -> SoundIdea:
        idea = self._model.pick_sound(text, [h.text for h in heard], sounds) if sounds else None
        if idea is None:
            raise Unclear("sound_no_idea")
        return idea

    def _heard(self, timeline: Timeline, start: Fraction, end: Fraction) -> list[_Heard]:
        """What is said or shown between two moments."""
        out = []
        for clip in timeline.clips:
            begin, finish = max(clip.start, start), min(clip.end, end)
            if begin >= finish or clip.path is None or not clip.path.is_file():
                continue
            shift = clip.start - clip.local + clip.media_start      # from the file's time to the timeline's
            _, lines, _ = self._footage.lines(clip.path, float(begin - shift), float(finish - shift))
            out += [_Heard(" ".join(line.text.split()), Fraction(line.start_s) + shift, Fraction(line.end_s) + shift)
                    for line in lines if line.text.strip()]
        return out

    def _when_said(self, timeline: Timeline, words: str, start: Fraction | None, end: Fraction | None) -> Fraction:
        """When *words* are said; asks when that is more than once."""
        if start is not None:
            start, end = max(start - _AROUND_S, Fraction(0)), min((end or start) + _AROUND_S, timeline.end)
        wanted = re.sub(r"\W+", "", words).lower()
        times = []
        for heard in self._heard(timeline, start or Fraction(0), end or timeline.end):
            plain = re.sub(r"\W+", "", heard.text).lower()
            where = plain.find(wanted) if wanted else -1
            if where >= 0:
                at = heard.start + (heard.end - heard.start) * Fraction(where, len(plain))
                if any(c.start <= at < c.end for c in timeline.clips):
                    times.append(at)
        if not times:
            raise Unclear("sound_not_said", words=words)
        if len(times) > 1:
            raise Question(self._say("sound_said_often", words=words, list="、".join(
                fine_clock(float(t + timeline.tc_start)) for t in times[:8])))
        return times[0]

    # ── on the timeline ──────────────────────────────────────────

    def _edited(self, work: _Work, sound_id: str, name: str, start: Fraction, dur: Fraction) -> EditedEffect:
        return EditedEffect(key=sound_id, effect=MARK + sound_id, label=self.label(name),
                            # A frame can begin just before the second the user named: "1:30", not "1:29".
                            start_s=round(float(start + work.timeline.tc_start), 1), dur_s=float(dur))

    def _put(self, work: _Work, sound: SoundDef, at: Fraction, louder_db: float = 0.0, gain_db: float | None = None) -> None:
        file = self._library.file(sound)
        assert file is not None              # a sound without its file is not in the library
        gain = sound.gain_db + louder_db if gain_db is None else gain_db
        there = add_sound(work.timeline, at, sound.id, sound.name, file, _info(file), gain)
        if there is None:
            raise Unclear("assist_past_end", end=fine_clock(float(work.timeline.end)))
        work.added.append(self._edited(work, sound.id, sound.name, there.start, there.dur))

    def _take_out(self, work: _Work, old: PlacedSound) -> None:
        old.clip.element.remove(old.element)
        work.removed.append(self._edited(work, old.id, old.element.get("name") or "", old.start, old.dur))

    def _adjust(self, work: _Work, old: PlacedSound, request: SoundRequest) -> None:
        done = []
        now = old
        if request.volume_db:
            set_gain(old.element, old.gain_db + request.volume_db)
            done.append(self._say("sound_louder" if request.volume_db > 0 else "sound_quieter", db=f"{abs(request.volume_db):g}"))
        if request.shift_s:
            to = min(max(old.start + Fraction(request.shift_s).limit_denominator(1000), Fraction(0)),
                     work.timeline.end - work.timeline.frame)
            now = move_sound(work.timeline, old, to)
            done.append(self._say("sound_later" if request.shift_s > 0 else "sound_earlier", s=f"{abs(request.shift_s):g}"))
        if not done:
            raise Unclear("sound_adjust_what")
        name = old.element.get("name") or ""
        edited = self._edited(work, old.id, name, now.start, now.dur)
        work.changed.append(edited.model_copy(update={"label": f"{edited.label}：{'，'.join(done)}"}))

    # ── after a cut ──────────────────────────────────────────────

    def cut_out(self, work: _Work, sounds: list[PlacedSound], new_time: Callable[[Fraction], Fraction]) -> None:
        """Note what a cut took out, for adding it again."""
        for old in sounds:
            name = old.element.get("name") or ""
            work.removed.append(self._edited(work, old.id, name, old.start, old.dur))
            work.again.append({"sound": old.id, "label": self.label(name), "start_s": float(new_time(old.start)),
                               "gain_db": old.gain_db})

    def put_back(self, work: _Work, old: dict[str, Any]) -> bool:
        """Add a sound again where the moment it started at is now."""
        try:
            self._put(work, self._library.get(old["sound"]), Fraction(old["start_s"]), gain_db=old["gain_db"])
        except (KeyError, Unclear):
            return False
        return True


def _info(file: Path) -> Any:
    return parse_audio_probe(FfmpegProbe().probe_json(file))
