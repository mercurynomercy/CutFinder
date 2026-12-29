"""The assistant's hand for the user's own sounds: puts them on the timeline, swaps, removes and adjusts them.

A reaction asked for by name covers the picture for as long as it is; "sound only"
leaves its picture out. A card goes between two shots and makes the video longer,
so it is put on the list of cuts that the user confirms first.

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
from ..cutplan.assist_parse import fine_clock, is_another
from ..cutplan.cut_requests import Unclear, numbered
from ..cutplan.fcp_cut import Insert
from ..cutplan.fcp_edit import add_reaction, add_sound, move_sound, picture_clip, set_gain
from ..cutplan.fcp_timeline import PlacedSound, Timeline
from ..cutplan.fcpxml import parse_audio_probe, parse_probe
from ..domain.models import AssistEdit, EditedEffect, SoundDef, TimelineEdit
from ..ports.assist import AssistModel, FootageLines, SoundIdea, SoundRequest
from ..sounds.library import PICTURE, SoundLibrary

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
_SOUND_ONLY = re.compile(r"(?:只|光)(?:要|用|留|加|放|保留)?(?:它的?|这个)?(?:声音|音效|声)|(?:不要|不带|不用|去掉|别带?)(?:它的?)?(?:画面|视频)"
                         r"|\b(?:sound|audio) only|(?:only|just) (?:the |its )?(?:sound|audio)|without (?:the |its |a )?(?:picture|video)", re.I)
_PICTURED = re.compile(r"(?:带|连|要|加|配|有)(?:上|着)?(?:它的?)?(?:画面|视频)|with (?:the |its )?(?:picture|video)", re.I)
_REACTION = re.compile(r"反应(?:画面|视频|镜头|图)|表情包|\breactions?\b", re.I)
_CARD = re.compile(r"字卡|卡片|\bcards?\b", re.I)
_NUMBER = r"(\d+|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])"
_BESIDE = re.compile(rf"第?\s*{_NUMBER}\s*(?:段|个片段|个镜头)(?:的)?\s*(?:(前|开头)|(?:和|与|跟|、)[^，。,]*?(?:之间|中间)|后|结尾)"
                     r"|\b(before|after) (?:clip|shot) (\d+)", re.I)
_FIRST = re.compile(r"最前|开头|片头|very (?:beginning|start)|at the (?:beginning|start)", re.I)
_LAST = re.compile(r"最后|结尾|片尾|末尾|at the (?:very )?end", re.I)
_RIGHT_HERE = re.compile(r"切开|就在这(?:里|儿)|正好|right here|exactly|split", re.I)
_TAKE_OUT = re.compile(r"去掉|删|不要|移除|拿掉|remove|delete|drop|take out", re.I)
_ALL = re.compile(r"所有|全部|都|\b(all|every)\b", re.I)


class Question(Exception):
    """Something is missing; the text asks the user for it."""


class Cards(Exception):
    """Cards go in or out of the storyline, which the user has to confirm."""

    def __init__(self, edits: list[TimelineEdit], note: str = "") -> None:
        super().__init__()
        self.edits = edits
        self.note = note             # to say before the list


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

    def is_meant(self, text: str, effects: Collection[str], last: AssistEdit | None, timeline: Timeline) -> bool:
        """What the model may miss: a library name that sounds like a caption ("add a yes"), one that is on the
        timeline, and "quieter" right after a sound was worked on. *effects* are names a sound does not take away."""
        there = {s.element.get("name") or "" for s in timeline.sounds()} - {"", *effects}
        if not _NOT_A_SOUND.search(text) and any(re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", text, re.I) for n in there):
            return True
        if not _NOT_A_SOUND.search(text) and any(
                name not in effects and re.search(_NAMED.format(name=re.escape(name)), text, re.I) for name in self.names()):
            return True
        shown = (last.changed + last.added)[-1:] if last is not None else []
        return bool(shown and shown[0].effect.startswith(MARK) and _HOW.search(text) and not _OTHER_SOUND.search(text))

    def is_pictured(self, text: str) -> bool:
        """Whether *text* speaks of a card or a reaction, and the library has any."""
        kinds = {kind for kind, said in (("card", _CARD), ("reaction", _REACTION)) if said.search(text)}
        return not _NOT_A_SOUND.search(text) and any(s.kind in kinds for s in self._library.load())

    def used(self, ids: Collection[str]) -> None:
        """Projects link to these files from now on."""
        for sound in self._library.load():
            if sound.id in ids and not sound.used:
                self._library.change(sound.id, used=True)

    def label(self, name: str, *, pictured: bool = False) -> str:
        return self._say("sound_reaction" if pictured else "sound_label", name=name)

    # ── cards ────────────────────────────────────────────────────

    def card(self, edit: TimelineEdit) -> Insert:
        """What the *edit* puts into the storyline."""
        sound, file = self._library.get(edit.sound), self.picture_of(edit)
        assert file is not None
        info = parse_probe(FfmpegProbe().probe_json(file))
        return Insert(Fraction(edit.start_s), lambda timeline: picture_clip(
            timeline, sound.id, sound.name, file, info, edit.gain_db))

    def picture_of(self, edit: TimelineEdit) -> Path | None:
        try:
            return self._library.file(self._library.get(edit.sound), PICTURE)
        except KeyError:
            return None

    def put_in(self, work: _Work, edits: list[TimelineEdit]) -> None:
        """Note the cards that are in the storyline now."""
        there = [s for s in work.timeline.sounds() if s.is_card]
        for edit in (e for e in edits if e.op == "insert"):
            new = min((s for s in there if s.id == edit.sound), key=lambda s: abs(float(s.start) - edit.start_s), default=None)
            if new is not None:
                there.remove(new)
                work.added.append(self._edited(work, new))

    def _card_place(self, timeline: Timeline, text: str, number: int, request: SoundRequest) -> Fraction:
        """Where the card with this *number* in the request goes: between two shots, unless the user wants it right there."""
        clips = numbered(timeline)
        beside = [*_BESIDE.finditer(text)]
        if beside:
            zh, before_zh, side, en = beside[min(number, len(beside) - 1)].groups()
            n = _count(zh or en)
            if not 1 <= n <= len(clips):
                raise Unclear("cut_no_clip", n=len(clips), clip=n)
            return clips[n - 1].start if before_zh or (side or "").lower() == "before" else clips[n - 1].end
        if request.start_s is None and not request.words and (first := _FIRST.search(text) or _LAST.search(text)):
            return Fraction(0) if first.re is _FIRST else timeline.end
        there = self._moment(timeline, request)
        if _RIGHT_HERE.search(text):
            return there
        return min((edge for c in timeline.clips for edge in (c.start, c.end)), key=lambda edge: abs(edge - there))

    def _insertion(self, sound: SoundDef, at: Fraction, louder_db: float = 0.0) -> TimelineEdit:
        return TimelineEdit(op="insert", start_s=float(at), end_s=float(at) + sound.duration_s, sound=sound.id, name=sound.name,
                            gain_db=sound.gain_db + louder_db)

    def _is_card(self, sound: SoundDef, text: str) -> bool:
        return sound.kind == "card" and not _SOUND_ONLY.search(text) and self._library.file(sound, PICTURE) is not None

    def _shown(self, sound: SoundDef, text: str) -> bool:
        """Whether *sound*, asked for by name, brings its picture."""
        return sound.kind == "reaction" and not _SOUND_ONLY.search(text) and self._library.file(sound, PICTURE) is not None

    # ── carrying out ─────────────────────────────────────────────

    def carry_out(self, work: _Work, text: str, edits: list[AssistEdit], blank: AssistEdit,
                  listed: list[TimelineEdit] | None = None) -> AssistEdit:
        """Do what *text* asks for with sounds; :class:`Question` when something is missing, :class:`Cards` for cards.

        *listed* are cuts waiting to be confirmed, with a card that *text* wants different.
        """
        library, timeline = self._library.load(), work.timeline
        placed = timeline.sounds()
        if listed:
            raise self._relisted(timeline, text, listed, library, placed)
        requests = self._model.sounds(text, [self._row(timeline, p) for p in placed], library)
        if not requests and _TAKE_OUT.search(text) and (card := bool(_CARD.search(text))) | bool(_REACTION.search(text)):
            meant = [n for n, p in enumerate(placed) if p.is_card is card and p.pictured]
            if len(meant) > 1:
                raise Question(self._say("sound_ask_which", list=self._list(timeline, [placed[n] for n in meant])))
            requests = [SoundRequest("remove", existing=meant)] if meant else []
        if not requests:
            raise Question(self._say("sound_ask_what"))
        tried: set[str] = set()
        cards: list[TimelineEdit] = []
        start = end = None
        for request in requests:
            if request.op == "add":
                if not library:
                    raise Unclear("sound_none_yet")
                wanted = self._wanted_card(text, request, library, tried)
                if wanted is not None:
                    cards.append(self._insertion(wanted, self._card_place(timeline, text, len(cards), request), request.volume_db))
                    tried.add(wanted.id)
                    continue
                # Without a name, a picture comes only when a reaction was asked for.
                reaction = bool(_REACTION.search(text)) and not _SOUND_ONLY.search(text)
                sound, at = self._choose(timeline, text, request, library if request.sound or not reaction else [
                    s for s in library if self._shown(s, text)], tried)
                tried.add(sound.id)
                self._put(work, sound, at, request.volume_db, pictured=self._shown(sound, text) and (bool(request.sound) or reaction))
                start, end = at, at + Fraction(sound.duration_s)
                continue
            for old in self._meant(timeline, text, request, placed, edits):
                if self._switch_picture(work, old, text, request):
                    start, end = old.start, old.end
                    continue
                if old.is_card and request.op != "adjust":
                    cards.append(TimelineEdit(op="delete", start_s=float(old.start), end_s=float(old.end)))
                    if request.op == "replace":
                        cards.append(self._insertion(self._other_card(text, request, library, old.id), old.start, request.volume_db))
                    continue
                if request.op == "adjust":
                    self._adjust(work, old, request)
                else:
                    self._take_out(work, old)
                    if request.op == "replace":
                        sound = self._named(library, request.sound) if request.sound else self._suits(
                            timeline, text, old.start, self._alike(library, old), tried | {old.id})
                        if self._is_card(sound, text):
                            raise Unclear("card_alone")
                        self._put(work, sound, old.start, request.volume_db, pictured=self._shown(sound, text) and (
                            bool(request.sound) or old.pictured))
                        tried |= {old.id}
                start, end = old.start, old.end
        if cards:
            if work.added or work.removed or work.changed:
                raise Unclear("card_alone")
            raise Cards(cards)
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
        if old.is_card:
            raise Cards([TimelineEdit(op="delete", start_s=float(old.start), end_s=float(old.end)), self._insertion(
                self._other_card("", SoundRequest("replace"), self._library.load(), old.id), old.start)])
        sound = self._suits(work.timeline, "", old.start, self._alike(self._library.load(), old), {r.removeprefix(MARK) for r in rejected})
        self._take_out(work, old)
        self._put(work, sound, old.start, pictured=old.pictured)
        return blank.model_copy(update={"start_s": float(old.start), "end_s": float(old.end), "rejected": sorted(rejected)})

    # ── cards that are asked for ─────────────────────────────────

    def _wanted_card(self, text: str, request: SoundRequest, library: list[SoundDef], tried: set[str]) -> SoundDef | None:
        if request.sound:
            named = self._named(library, request.sound)
            return named if self._is_card(named, text) else None
        return self._other_card(text, request, library, *tried) if _CARD.search(text) and not _SOUND_ONLY.search(text) else None

    def _other_card(self, text: str, request: SoundRequest, library: list[SoundDef], *but: str) -> SoundDef:
        if request.sound:
            named = self._named(library, request.sound)
            if not self._is_card(named, text):
                raise Unclear("card_alone")
            return named
        cards = [s for s in self._free(library, but) if self._is_card(s, "")]
        idea = self._idea(text, [], cards)
        return next(s for s in cards if s.id == idea.sound)

    def _moment(self, timeline: Timeline, request: SoundRequest) -> Fraction:
        """The time a request names, or when its words are said."""
        start = self._time(timeline, request.start_s) if request.start_s is not None else None
        if request.words:
            return self._when_said(timeline, request.words, start, None)
        if start is None:
            raise Question(self._say("sound_ask_where"))
        return start

    def _relisted(self, timeline: Timeline, text: str, listed: list[TimelineEdit], library: list[SoundDef],
                  placed: list[PlacedSound]) -> Cards:
        """The list with its last card changed: another one, elsewhere, louder."""
        n, old = [(n, e) for n, e in enumerate(listed) if e.op == "insert"][-1]
        sound, place, louder = next(s for s in library if s.id == old.sound), Fraction(old.start_s), 0.0
        if is_another(text):
            sound = self._other_card(text, SoundRequest("replace"), library, old.sound)
        else:
            rows = [*(self._row(timeline, p) for p in placed), f"{fine_clock(old.start_s + float(timeline.tc_start))} {self._say('sound_card', name=old.name)}"]
            requests = self._model.sounds(text, rows, library)
            request = requests[0] if requests else SoundRequest("adjust")
            if request.op == "remove":
                left = [e for e in listed if e is not old]
                if not left:
                    raise Unclear("cut_cancelled")
                return Cards(left)
            if request.sound:
                sound = self._other_card(text, request, library)
            louder = request.volume_db
            try:
                place = self._card_place(timeline, text, 0, request)
            except Question:                 # it stays where it is on the list
                pass
        kept = old.gain_db if sound.id == old.sound else sound.gain_db
        new = self._insertion(sound, place).model_copy(update={"gain_db": kept + louder})
        same = (new.sound, new.start_s, new.gain_db) == (old.sound, old.start_s, old.gain_db)
        return Cards([*listed[:n], new, *listed[n + 1:]], self._say("card_ask_what") if same else "")

    # ── what is meant ────────────────────────────────────────────

    def _row(self, timeline: Timeline, sound: PlacedSound) -> str:
        return f"{fine_clock(float(sound.start + timeline.tc_start))} {self._label_of(sound)}"

    def _label_of(self, sound: PlacedSound) -> str:
        name = sound.element.get("name") or ""
        return self._say("sound_card", name=name) if sound.is_card else self.label(name, pictured=sound.pictured)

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

    @staticmethod
    def _alike(library: list[SoundDef], old: PlacedSound) -> list[SoundDef]:
        """What can take the place of *old*: reactions for one with its picture, else any."""
        return [s for s in library if s.kind == "reaction"] if old.pictured else library

    def _edited(self, work: _Work, sound: PlacedSound) -> EditedEffect:
        start, dur = sound.start, sound.dur
        return EditedEffect(key=sound.id, effect=MARK + sound.id, label=self._label_of(sound),
                            # A frame can begin just before the second the user named: "1:30", not "1:29".
                            start_s=round(float(start + work.timeline.tc_start), 1), dur_s=float(dur))

    def _put(self, work: _Work, sound: SoundDef, at: Fraction, louder_db: float = 0.0, gain_db: float | None = None,
             *, pictured: bool = False) -> None:
        file = self._library.file(sound, PICTURE) if pictured else self._library.file(sound)
        assert file is not None              # a sound without its file is not in the library
        gain = sound.gain_db + louder_db if gain_db is None else gain_db
        if pictured:
            clip = picture_clip(work.timeline, sound.id, sound.name, file, parse_probe(FfmpegProbe().probe_json(file)), gain)
            there = add_reaction(work.timeline, at, clip, sound.id)
        else:
            there = add_sound(work.timeline, at, sound.id, sound.name, file, _info(file), gain)
        if there is None:
            raise Unclear("assist_past_end", end=fine_clock(float(work.timeline.end)))
        work.added.append(self._edited(work, there))

    def _take_out(self, work: _Work, old: PlacedSound) -> None:
        old.clip.element.remove(old.element)
        work.removed.append(self._edited(work, old))

    def _switch_picture(self, work: _Work, old: PlacedSound, text: str, request: SoundRequest) -> bool:
        """Leave out the picture of a reaction, or show it, when that is all that was asked."""
        off = bool(_SOUND_ONLY.search(text))
        if old.is_card or not off and not _PICTURED.search(text) or off is not old.pictured:
            return False
        if request.sound not in ("", old.id) or request.volume_db or request.shift_s or not off and request.op == "remove":
            return False
        try:
            sound = self._library.get(old.id)
        except KeyError:
            return False
        if not off and self._library.file(sound, PICTURE) is None:
            raise Unclear("sound_no_picture", name=sound.name)
        old.clip.element.remove(old.element)
        self._put(work, sound, old.start, gain_db=old.gain_db, pictured=not off)
        now = work.added.pop()
        work.changed.append(now.model_copy(update={
            "label": f"{self.label(sound.name)}：{self._say('sound_only_now' if off else 'sound_pictured_now')}"}))
        return True

    def _adjust(self, work: _Work, old: PlacedSound, request: SoundRequest) -> None:
        done = []
        now = old
        if request.volume_db:
            set_gain(old.element, old.gain_db + request.volume_db)
            done.append(self._say("sound_louder" if request.volume_db > 0 else "sound_quieter", db=f"{abs(request.volume_db):g}"))
        if request.shift_s and old.is_card:
            raise Unclear("card_shift", name=old.element.get("name") or "")
        if request.shift_s:
            to = min(max(old.start + Fraction(request.shift_s).limit_denominator(1000), Fraction(0)),
                     work.timeline.end - work.timeline.frame)
            now = move_sound(work.timeline, old, to)
            done.append(self._say("sound_later" if request.shift_s > 0 else "sound_earlier", s=f"{abs(request.shift_s):g}"))
        if not done:
            raise Unclear("sound_adjust_what")
        edited = self._edited(work, now)
        work.changed.append(edited.model_copy(update={"label": f"{edited.label}：{'，'.join(done)}"}))

    # ── after a cut ──────────────────────────────────────────────

    def cut_out(self, work: _Work, sounds: list[PlacedSound], new_time: Callable[[Fraction], Fraction]) -> None:
        """Note what a cut took out, for adding it again."""
        for old in sounds:
            gone = self._edited(work, old)
            work.removed.append(gone)
            work.again.append({"sound": old.id, "label": gone.label, "start_s": float(new_time(old.start)),
                               "gain_db": old.gain_db, "pictured": old.pictured})

    def put_back(self, work: _Work, old: dict[str, Any]) -> bool:
        """Add a sound again where the moment it started at is now."""
        try:
            self._put(work, self._library.get(old["sound"]), Fraction(old["start_s"]), gain_db=old["gain_db"],
                      pictured=bool(old.get("pictured")))
        except (KeyError, Unclear):
            return False
        return True


def _count(said: str) -> int:
    """``"3"`` or ``"十二"`` → the number."""
    if said.isdecimal():
        return int(said)
    tens, ten, ones = said.partition("十")
    digits = {c: n for n, c in enumerate("一二三四五六七八九", start=1)} | {"两": 2, "": 0}
    return (digits[tens] or 1) * 10 + digits[ones] if ten else digits[tens]


def _info(file: Path) -> Any:
    return parse_audio_probe(FfmpegProbe().probe_json(file))
