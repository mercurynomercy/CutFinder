"""AssistService — changes the effects and the cut of a Final Cut Pro project on request.

Every instruction starts from the project as it is in Final Cut Pro now, with
whatever the user did by hand, and ends with a new project next to it; the one
it came from is never written. Cuts are listed first and only made once the user
has confirmed them. All that is remembered here is which project the
conversation works on and what was changed.
"""

from __future__ import annotations

import datetime as _dt
import logging
import re
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from typing import Any

from ..adapters.ffmpeg_probe import FfmpegProbe
from ..cutplan.assist_parse import clock, is_another, parse_choice, parse_range
from ..cutplan.cut_requests import Unclear, as_model, clip_rows, from_model, resolve
from ..cutplan.fcp_cut import CannotCut, Insert, cut
from ..cutplan.fcp_edit import (
    add_effect,
    as_new_project,
    base_name,
    drop_layers,
    lost,
    next_version,
    redraw_effect,
    remove_effect,
    set_effect_sounds,
)
from ..cutplan.fcp_footage import footage_clip, places
from ..cutplan.fcp_timeline import (
    TAKEN,
    Piece,
    PlacedEffect,
    ProjectInfo,
    Timeline,
    list_projects,
    media_path,
    open_project,
)
from ..cutplan.fcpxml import AudioInfo, EffectClip, MediaInfo, parse_audio_probe, parse_probe
from ..cutplan.prompts import message
from ..domain.models import (
    AssistEdit,
    EditedEffect,
    EffectCue,
    EffectDef,
    EffectTweak,
    FcpTarget,
    PendingClarification,
    SoundDef,
    TimelineEdit,
)
from ..effects.catalog import TEMPLATES, WORDS, Template, clean_text
from ..ports.assist import AssistModel, FootageLines, Instruction, Look, PictureMatch
from ..ports.cutplan import CutSessionStore
from ..ports.effects import EffectUnavailable
from ..ports.fcp import FcpError, FinalCut
from ..sounds.library import SoundLibrary
from .assist_cuts import CutList
from .assist_sounds import MARK, Cards, Question, SoundHand
from .effect_sounds import EffectSounds, Wish
from .effects_service import EffectsService, effect_label

logger = logging.getLogger(__name__)

_MIN_RANGE_S = 4.0                   # a point in time, or a range shorter than an effect, is widened to this
_AROUND_S = 1.5                      # a replaced effect may move this far
_MAX_TRIES = 6
_SHORTEST_S = min(t.dur_s for t in TEMPLATES.values())
# Work on any picture, so there is always something to add.
_ANYWHERE = ("punch-in", "speed-lines", "screen-shake", "caption-pop", "caption-bar")
# An effect found in a picture, carried along while a question is answered.
_PICTURED = re.compile(r"\s*\[picture:([\w-]+)\]")
_ABOUT_WORDS = re.compile(r"字|文案|标题|caption|text|word|letter|title", re.I)
_KEEP = re.compile(r"[只留]|整个|全部|\b(only|just|keep|whole)\b", re.I)
_COMMAND = re.compile(r"加|换|去掉|删|移除|add|replace|remove|delete", re.I)

_PUT_BACK = re.compile(r"(?:好的?|嗯|行|都|请|帮我|把?[它他她]们?|[，, ])*(?:重新加|加回|加上|再加|放回)[上来去回一次下都吧了。！ ]*"
                       r"|(?:yes|please|[, ])*(?:add|put) (?:it|them|that|those) (?:again|back)(?: in)?[.! ]*", re.I)

ASK, ASK_VERSION, ASK_CUTS, ASK_READD, ASK_CHANGE = "assist_ask", "assist_version", "assist_cuts", "assist_readd", "assist_change"
ASK_RESOUND = "assist_resound"


class _Stop(Exception):
    """Nothing was changed; the text tells the user why. *why* is the bare reason, for when other things were done."""

    def __init__(self, text: str, why: str = "") -> None:
        super().__init__(text)
        self.why = why


class _Reply(Exception):
    def __init__(self, pending: PendingClarification) -> None:
        super().__init__(pending.question)
        self.pending = pending


@dataclass(frozen=True)
class Reply:
    """An answer to a question that is not an instruction by itself."""

    does: str                        # "cut" | "list" | "revise" | "readd" | "nothing" | "footage"
    said: str
    pending: PendingClarification
    edits: list[TimelineEdit] = field(default_factory=list)


# Not an answer: list where the clips added back to the rough cut go in the project.
INSERT_ADDED = Reply("footage", "", PendingClarification(kind="", question=""))


@dataclass(frozen=True)
class _Spot:
    """A line in a usable piece, and where the piece may take an effect."""

    piece: Piece
    clip_id: int
    text: str
    spoken: bool
    start_s: float                   # source time of what is said
    end_s: float


@dataclass
class _Work:
    """One instruction being carried out."""

    timeline: Timeline
    target: FcpTarget
    on_step: Callable[[str], None]
    added: list[EditedEffect] = field(default_factory=list)
    removed: list[EditedEffect] = field(default_factory=list)
    changed: list[EditedEffect] = field(default_factory=list)
    clips: list[EffectClip] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)     # said before what was changed
    again: list[dict[str, object]] = field(default_factory=list)  # effects and sounds a cut took out, for adding them again
    plays: str | None = None         # the sound of what is added, see EffectsService.own_sound


class AssistService:
    def __init__(self, store: CutSessionStore, fcp: FinalCut, effects: EffectsService, model: AssistModel,
                 footage: FootageLines, sounds: SoundLibrary, *, ui_language: str = "zh") -> None:
        self._store = store
        self._fcp = fcp
        self._effects = effects
        self._model = model
        self._footage = footage
        self._lang = ui_language
        self._sounds = SoundHand(sounds, model, footage, self._say)
        self._sound_library = sounds
        self._effect_sounds = EffectSounds(effects, sounds, self._say)

    def _say(self, key: str, **kw: object) -> str:
        return message(key, self._lang, **kw)

    def answered(self, session_id: int, pending: PendingClarification, answer: str) -> str | Reply:
        """The full instruction, now that the user replied to a question."""
        asked = str(pending.resume_state.get("text", ""))
        if pending.kind == ASK_CUTS:
            choice = parse_choice(answer, len(pending.edits))
            if choice is None:
                return Reply("revise", answer, pending)
            does, which = choice
            if does == "apply":
                return Reply("cut", answer, pending, [pending.edits[n] for n in which])
            left = [e for n, e in enumerate(pending.edits) if n not in which] if does == "drop" else []
            return Reply("list" if left else "nothing", answer, pending, left)
        if pending.kind == ASK_RESOUND:
            choice = parse_choice(answer, 0)
            if parse_range(answer) or self._say("effect_sound_all") in answer or (choice and choice[0] == "apply"):
                return Reply("resound", answer, pending)
            return Reply("nothing", answer, pending) if choice else answer
        if pending.kind == ASK_READD:
            choice = parse_choice(answer, 0)
            if _PUT_BACK.fullmatch(answer.strip()) or (choice and choice[0] == "apply"):
                return Reply("readd", answer, pending)
            return Reply("nothing", answer, pending) if choice else answer
        if pending.kind == ASK_VERSION:
            target = self._store.get_target(session_id)
            chosen = next((o for o in sorted(pending.options, key=len, reverse=True) if o in answer), None)
            if target is not None and chosen is not None:
                known = {str(k): str(v) for k, v in pending.resume_state.get("known", {}).items()}
                self._store.set_target(session_id, target.model_copy(update={"project": chosen, "known": known}))
                return asked
            return answer
        if pending.kind == ASK_CHANGE:
            choice = parse_choice(answer, 0)
            if choice and choice[0] == "cancel":
                return Reply("nothing", answer, pending)
            return answer if parse_range(answer) else f"{pending.resume_state['at']} {answer}"
        pictured = _PICTURED.search(asked)
        if _COMMAND.search(answer):
            return answer + (pictured[0] if pictured else "")
        return f"{asked}\n{answer}"

    def picture_note(self, pictures: list[Path]) -> str:
        """What the *pictures* show, in words that can be remembered."""
        found, effect = self._look(pictures)
        return found.seen + (f"；{effect_label(effect.name, '')}" if effect else "")

    def handle(self, session_id: int, text: str | Reply, on_step: Callable[[str], None],
               pictures: list[Path] | None = None) -> str | PendingClarification:
        """Carry out one instruction → the reply, or a question when something is missing."""
        target = self._store.get_target(session_id)
        assert target is not None and target.project
        if isinstance(text, Reply) and text.does == "nothing":
            return self._say({ASK_READD: "cut_left", ASK_RESOUND: "effect_sound_left"}.get(text.pending.kind, "cut_cancelled"))
        with tempfile.TemporaryDirectory(prefix="cutfinder-assist-") as tmp:
            try:
                return self._handle(session_id, target, text, on_step, Path(tmp), pictures or [])
            except _Reply as question:
                return question.pending
            except Unclear as why:
                return self._say(why.key, **why.values)
            except (_Stop, FcpError) as why:
                return str(why)

    def _handle(self, session_id: int, target: FcpTarget, text: str | Reply, on_step: Callable[[str], None], tmp: Path,
                pictures: list[Path]) -> str | PendingClarification:
        on_step(self._say("assist_reading"))
        library = Path(target.library)
        root = ET.parse(self._fcp.export(library, tmp)).getroot()
        projects = [p for p in list_projects(root) if p.event == target.event]
        if isinstance(text, str):
            self._check_version(target, projects, text)
        timeline = open_project(root, target.event, target.project)
        if timeline is None:
            raise _Stop(self._say("assist_gone", event=target.event, project=target.project))

        work = _Work(timeline, target, on_step)
        modified = next((p.modified for p in projects if p.name == target.project), "")
        if isinstance(text, Reply) and text.does == "footage":
            raise self._propose_footage(work, session_id, projects, modified)
        if isinstance(text, str):
            edit = self._change(work, session_id, text, tmp, pictures, modified)
        elif text.does == "resound":
            edit = self._resound_listed(work, text)
        elif text.does == "readd":
            edit = self._add_again(work, text.pending, tmp)
        elif text.does == "revise":
            edit = self._change(work, session_id, text.said, tmp, pictures, modified, text.pending)
        else:
            state = text.pending.resume_state
            changed = [state.get("project"), state.get("modified")] != [target.project, modified]
            if text.does == "list" or changed:
                raise self._propose(work, str(state.get("text", "")), text.edits, modified,
                                    self._say("cut_changed", project=target.project) if changed else "")
            edit = self._cut(work, text.edits)

        name = next_version(target.project, [p.name for p in projects], self._lang)
        document = as_new_project(timeline, target.event, name)
        on_step(self._say("fcp_sending"))
        arrived_root = self._fcp.send(document, library, tmp)
        self._effects.mark_exported(work.clips)
        self._sounds.used({e.key for e in work.added if e.effect.startswith(MARK)})
        arrived, sent = open_project(arrived_root, target.event, name), open_project(document, target.event, name)
        missing = lost(sent, arrived) if arrived is not None and sent is not None else []
        if missing:
            work.warnings.append(self._say("fcp_lost", names="、".join(missing)))
        self._store.add_edit(session_id, edit.model_copy(update={
            "to_project": name, "added": work.added, "removed": work.removed, "changed": work.changed, "warnings": work.warnings}))
        self._store.set_target(session_id, target.model_copy(update={
            "project": name, "known": _family(target.project, list_projects(arrived_root), target.event)}))
        rows = [self._say(f"assist_{what}", list="；".join(self._row(e) for e in items))
                for what, items in (("removed", work.removed), ("added", work.added), ("changed", work.changed)) if items]
        reply = "\n".join([*work.notes, *rows, *work.warnings,
                           self._say("assist_done", project=name, event=target.event, old=target.project)])
        if not work.again:
            return reply
        names = "、".join(dict.fromkeys(str(e["label"]) for e in work.again))
        return PendingClarification(
            kind=ASK_READD, question=f"{reply}\n\n{self._say('cut_ask_readd', list=names)}",
            options=[self._say("cut_readd"), self._say("cut_leave")], resume_state={"effects": work.again})

    @staticmethod
    def _row(effect: EditedEffect) -> str:
        return f"{clock(effect.start_s)}–{clock(effect.start_s + effect.dur_s)} {effect.label}"

    def _ask(self, question: str, text: str) -> _Reply:
        return _Reply(PendingClarification(kind=ASK, question=question, resume_state={"text": text}))

    def _check_version(self, target: FcpTarget, projects: list[ProjectInfo], text: str) -> None:
        """Ask when the user went on working on another version than the assistant's last one."""
        newer, now = _newer(target, projects)
        if newer:
            raise _Reply(PendingClarification(
                kind=ASK_VERSION, question=self._say("assist_ask_version", newer=newer),
                options=[newer, target.project], resume_state={"text": text, "known": now}))

    # ── understanding ────────────────────────────────────────────

    def _change(self, work: _Work, session_id: int, text: str, tmp: Path, pictures: list[Path], modified: str,
                before: PendingClarification | None = None) -> AssistEdit:
        """Do what *text* says to the timeline → the record of it, still without its result.

        *before* is the list of cuts the user was answering, if that was the case.
        """
        timeline = work.timeline
        placed = timeline.effects(self._effects.record_of)
        blank = self._blank(work)
        carried = _PICTURED.search(text)
        text = _PICTURED.sub("", text).strip()
        card_listed = before is not None and any(e.op == "insert" and e.sound for e in before.edits)
        if is_another(text) and not pictures and not card_listed:
            try:
                return self._another(work, session_id, placed, blank, tmp)
            except Cards as cards:
                raise self._propose(work, text, cards.edits, modified, cards.note) from cards

        wish = self._effect_sounds.read(text) if before is None and not pictures else None
        if wish is not None and (wish.always or any(self._is_there(e, wish, text, timeline) for e in placed)):
            return self._effect_sound(work, wish, text, placed, blank)
        library = self._effects.library.load()
        rows = [f"{self._clock(timeline, e.start)} {self._label(e)}" for e in placed]
        told = f"{text}\n{self._say('assist_with_picture')}" if pictures or carried else text
        described = [row + self._parts_note(e) for row, e in zip(rows, placed)]
        # What is said while a card is on the list is about that card.
        if card_listed or before is None and not pictures and self._sounds.is_pictured(text):
            asked = Instruction("sound")
        else:
            asked = self._model.understand(told, described, library, self._sounds.names()) if text else Instruction("add")
        if asked.op == "cut" or (before is not None and not asked.op):
            raise self._read_cuts(work, text, modified, before)
        edits = self._store.get_edits(session_id)
        unsure = asked.op in ("add", "replace", "") or not asked.effect and not asked.existing
        if asked.op == "sound" or unsure and not pictures and not carried and before is None and (
                self._sounds.is_meant(text, {effect_label(e.name, "") for e in library}, edits[-1] if edits else None,
                                      timeline)):
            try:
                return self._sounds.carry_out(work, text, edits, blank, before.edits if card_listed and before is not None else [])
            except Cards as cards:
                raise self._propose(work, text, cards.edits, modified, cards.note) from cards
            except Question as question:
                raise self._ask(str(question), text) from question
        span = self._range(timeline, text, asked)
        if not asked.op:
            raise _Stop(self._say("assist_help"))

        if asked.op not in ("remove", "adjust") and not asked.effect:
            if pictures:
                asked = replace(asked, effect=self._from_picture(work, pictures))
                text = f"{text} [picture:{asked.effect}]"
            elif carried:
                asked = replace(asked, effect=carried[1])
                text += carried[0]

        if asked.op == "add":
            if span is None:
                raise self._ask("\n".join([*work.notes, self._say("assist_ask_range")]), text)
            start, end = span
            self._put(work, start, end, self._wanted(library, asked), set(), asked.text, asked.count, tmp, EffectTweak(colour=asked.colour))
            return blank.model_copy(update={"start_s": float(start), "end_s": float(end)})

        chosen = [placed[i] for i in asked.existing]
        if span is not None:
            in_span = [e for e in placed if e.start < span[1] and e.end > span[0]]
            chosen = [e for e in chosen if e in in_span] or in_span
            if not chosen:
                raise _Stop(self._say("assist_none_there", start=self._clock(timeline, span[0]), end=self._clock(timeline, span[1])))
        elif asked.op == "adjust" and len({e.key for e in chosen}) != 1:       # "make it…": the one worked on last
            recent = next((e for edit in reversed(self._store.get_edits(session_id)) for e in edit.changed + edit.added
                           if not e.effect.startswith(MARK)), None)
            chosen = [e for e in chosen or placed if recent is not None and e.key == recent.key] or chosen
        if not chosen:
            raise self._ask(self._say("assist_ask_range"), text)
        if asked.op == "adjust" and self._say("part_caption") in asked.leave_out and all(
                e.record.effect == "caption-pop" for e in chosen):
            asked = replace(asked, op="remove")        # the words are all there is
        if asked.op == "remove" and len({e.key for e in chosen}) == 1 and (parts := self._named_parts(chosen[0], text)):
            asked = replace(asked, op="adjust", leave_out=parts)
        if asked.op == "remove":
            self._remove(work, chosen, placed)
            return blank
        if len({e.key for e in chosen}) > 1:
            listed = "\n".join(f"- {rows[placed.index(e)]}" for e in chosen)
            raise self._ask(self._say("assist_ask_which", n=len(chosen), list=listed), text)
        old = chosen[0]
        if asked.op == "adjust" or (asked.effect and asked.effect == old.record.effect and not asked.also):
            # A picture of the project itself shows the effect that is there: never swap one for itself.
            return self._adjust(work, asked, text, [e for e in placed if e.key == old.key], blank, tmp)
        wanted = self._wanted(library, asked)
        start = max(old.start - Fraction(_AROUND_S), Fraction(0))
        end = min(max(e.end for e in chosen) + Fraction(_AROUND_S), timeline.end)
        self._remove(work, chosen, placed)
        self._put(work, start, end, wanted, {old.record.effect}, asked.text, 1, tmp,
                  EffectTweak(colour=asked.colour), self._stacked(chosen, placed))
        return blank.model_copy(update={"start_s": float(start), "end_s": float(end), "rejected": [old.record.effect]})

    def _wanted(self, library: list[EffectDef], asked: Instruction) -> list[EffectDef]:
        """The effects asked for by name. A single part is only ever used that way, so its switch counts here."""
        known, off = {e.id: e for e in library}, self._effects.library.disabled()
        out = [known[i] for i in dict.fromkeys([asked.effect, *asked.also]) if i in known]
        for effect in out:
            if TEMPLATES[effect.template].of and effect.id in off:
                raise _Stop(self._say("assist_switched_off", name=effect.name))
        return out

    @staticmethod
    def _blank(work: _Work) -> AssistEdit:
        return AssistEdit(event=work.target.event, from_project=work.target.project, to_project="")

    # ── sounds of the effects ────────────────────────────────────

    def set_effect_sound(self, text: str) -> str | None:
        """Another sound for an effect from now on → the reply; ``None`` when *text* does not ask for that."""
        try:
            wish = self._effect_sounds.read(text)
            return self._effect_sounds.keep(wish) if wish is not None and wish.always else None
        except Unclear as why:
            return self._say(why.key, **why.values)

    def is_effect_sound(self, text: str) -> bool:
        """Whether *text* is about the sound of an effect, and not a habit to remember."""
        try:
            return self._effect_sounds.read(text) is not None
        except Unclear:
            return True

    def _is_there(self, effect: PlacedEffect, wish: Wish, text: str, timeline: Timeline) -> bool:
        """Whether *effect* is one of those *wish* means at the time that *text* names."""
        said = parse_range(text)
        if said is None or not effect.record.effect:
            return False
        start, end = (Fraction(s) - (timeline.tc_start if s >= timeline.tc_start else 0) for s in said)
        kinds = {effect.record.effect, TEMPLATES[effect.record.effect].of if effect.record.effect in TEMPLATES else ""}
        return (wish.effect is None or wish.effect.id in kinds) and effect.start < end + 1 and effect.end > start - 1

    def _effect_sound(self, work: _Work, wish: Wish, text: str, placed: list[PlacedEffect], blank: AssistEdit) -> AssistEdit:
        if not wish.always:
            self._resound(work, [e for e in placed if self._is_there(e, wish, text, work.timeline)], wish.sound)
            return blank
        said = self._effect_sounds.keep(wish)
        assert wish.effect is not None
        there = [e for e in placed if e.record.effect == wish.effect.id]
        if not there:
            raise _Stop(said)
        listed = "、".join(self._clock(work.timeline, e.start) for e in there)
        raise _Reply(PendingClarification(
            kind=ASK_RESOUND, question=f"{said}\n\n" + self._say(
                "effect_sound_there", n=len(there), effect=effect_label(wish.effect.name, ""), list=listed),
            options=[self._say("effect_sound_all"), self._say("effect_sound_leave")],
            resume_state={"effect": wish.effect.id, "sound": wish.sound.id if wish.sound else ""}))

    def _resound_listed(self, work: _Work, answer: Reply) -> AssistEdit:
        state = answer.pending.resume_state
        effect = next(e for e in self._effects.library.load() if e.id == state["effect"])
        sound = self._sound_library.get(state["sound"]) if state["sound"] else None
        there = [e for e in work.timeline.effects(self._effects.record_of) if e.record.effect == effect.id]
        if parse_range(answer.said):
            there = [e for e in there if self._is_there(e, Wish(effect, sound, False), answer.said, work.timeline)]
        if not there:
            raise _Stop(self._say("effect_sound_left"))
        self._resound(work, there, sound)
        return self._blank(work)

    def _resound(self, work: _Work, effects: list[PlacedEffect], sound: SoundDef | None) -> None:
        """Only the sounds of *effects* change."""
        for effect in effects:
            items, silent = self._effects.sounds_of(effect.record.effect, sound)
            if silent:
                work.warnings.append(self._say("effects_no_sound", names=", ".join(sorted(silent))))
            set_effect_sounds(work.timeline, effect, items, _audio(items), own=sound.name if sound else "")
            now = self._say("effect_sound_now", name=sound.name) if sound else self._say("effect_sound_own")
            work.changed.append(EditedEffect(
                key=effect.key, effect=effect.record.effect, label=f"{self._label(effect)}：{now}",
                start_s=float(effect.start + work.timeline.tc_start), dur_s=float(effect.dur)))

    # ── cutting ──────────────────────────────────────────────────

    def _read_cuts(self, work: _Work, text: str, modified: str, before: PendingClarification | None) -> _Reply:
        listed = [f"{n}. {e.label}" for n, e in enumerate(before.edits, start=1)] if before is not None else []
        requests = self._model.cuts(text, clip_rows(work.timeline), listed)
        if not requests:
            return self._ask(self._say("cut_ask_where"), text)
        try:
            edits = resolve(work.timeline, requests)
        except Unclear as why:
            if why.key == "cut_ask_where":
                return self._ask(self._say(why.key), text)
            raise
        return self._propose(work, text, [as_model(e) for e in edits], modified)

    def _cut_list(self, timeline: Timeline) -> CutList:
        return CutList(timeline, self._footage, self._effects.record_of, self._say, self._inserted, self._sounds.picture_of)

    def _propose(self, work: _Work, text: str, edits: list[TimelineEdit], modified: str, note: str = "") -> _Reply:
        """The list of cuts for the user to confirm."""
        cuts = self._cut_list(work.timeline)
        try:
            summary = cuts.summary(edits, self._label)
        except CannotCut as why:
            raise self._cannot(work.timeline, why) from why
        work.on_step(self._say("cut_checking"))
        return _Reply(PendingClarification(
            kind=ASK_CUTS, question="\n".join(filter(None, [note, summary])), edits=cuts.described(edits),
            options=[self._say("cut_apply"), self._say("cut_cancel")],
            resume_state={"text": text, "project": work.target.project, "modified": modified}))

    def _inserted(self, edit: TimelineEdit) -> Insert:
        """What the *edit* puts into the storyline: a card of the library, or footage."""
        if not edit.path:
            return self._sounds.card(edit)
        path = Path(edit.path)
        if not path.is_file():
            raise Unclear("insert_missing", list=path.name)
        info = parse_probe(FfmpegProbe().probe_json(path))
        return Insert(Fraction(edit.start_s), lambda timeline: footage_clip(
            timeline, path, info, edit.from_s, edit.from_s + edit.end_s - edit.start_s))

    def _propose_footage(self, work: _Work, session_id: int, projects: list[ProjectInfo], modified: str) -> _Reply:
        """The clips added back to the rough cut that the project does not have, each at its place."""
        project = work.target.project
        newer, now = _newer(work.target, projects)
        if newer:                            # the next click means it
            self._store.set_target(session_id, work.target.model_copy(update={"known": now}))
            raise _Stop(self._say("insert_version", newer=newer, project=project))
        plan = self._store.get_latest_plan(session_id)
        found = places(work.timeline, plan.shots, plan.added) if plan is not None else []
        if not found:
            raise _Stop(self._say("insert_none", project=project))
        edits = [TimelineEdit(
            op="insert", start_s=float(p.at), end_s=float(p.at) + p.shot.out_s - p.shot.in_s, words=p.shot.content,
            path=p.shot.clip_path or "", from_s=p.shot.in_s, name=Path(p.shot.clip_path or "").stem,
        ) for p in found if p.at is not None]
        lost_ones = "、".join(Path(p.shot.clip_path or "").stem for p in found if p.at is None)
        note = self._say("insert_no_place", list=lost_ones, project=project) if lost_ones else ""
        if not edits:
            raise _Stop(note)
        return self._propose(work, "", edits, modified, note)

    def _cannot(self, timeline: Timeline, why: CannotCut) -> _Stop:
        return _Stop(self._say(f"cut_{why.why}", at=self._clock(timeline, why.at)))

    def _cut(self, work: _Work, edits: list[TimelineEdit]) -> AssistEdit:
        tc_start = work.timeline.tc_start
        cuts = self._cut_list(work.timeline)
        try:
            outcome = cut(work.timeline, [from_model(e, self._inserted) for e in edits], self._effects.record_of)
        except CannotCut as why:
            raise self._cannot(work.timeline, why) from why
        work.timeline = outcome.timeline
        known = {e.id for e in self._effects.library.load()}
        # A cut through an effect made earlier leaves two pieces of it.
        for effect in {e.key: e for e in reversed(outcome.effects)}.values():
            work.removed.append(EditedEffect(key=effect.key, effect=effect.record.effect, label=self._label(effect),
                                             start_s=float(effect.start + tc_start), dur_s=float(effect.dur)))
            if effect.record.effect in known:
                left = {layer for e in outcome.effects if e.key == effect.key for layer, _ in e.layers}
                without = [layer for layer in effect.record.layers if layer not in left] or effect.record.tweak.without
                work.again.append({"effect": effect.record.effect, "text": effect.record.text, "label": self._label(effect),
                                   "tweak": {**effect.record.tweak.model_dump(), "without": without},
                                   "start_s": float(outcome.new_time(effect.start)), "dur_s": float(effect.dur),
                                   "plays": self._plays(work.timeline, [e for e in outcome.effects if e.key == effect.key])})
        work.again.reverse()
        self._sounds.cut_out(work, outcome.sounds, outcome.new_time)
        self._sounds.put_in(work, edits)
        work.removed.sort(key=lambda e: e.start_s)
        work.warnings += [self._say("assist_zoom_kept", name=self._label(e)) for e in outcome.kept_zooms]
        rows = [f"{n}. {e.label}" for n, e in enumerate(edits, start=1)]
        work.notes += [self._say("cut_done", list="\n".join(rows)), *cuts.side_effects(outcome)]
        return self._blank(work).model_copy(update={"cuts": [e.model_copy(update={"sides": []}) for e in edits]})

    def _plays(self, timeline: Timeline, pieces: list[PlacedEffect]) -> str | None:
        """Which of the user's sounds an effect plays, "" for those it comes with; ``None`` when it is silent."""
        files = [media_path(timeline.asset(e)) for piece in pieces for e in piece.sounds]
        if not files:
            return None
        return next((s.id for f in files if f is not None and (s := self._sound_library.played_by(f)) is not None), "")

    def _add_again(self, work: _Work, pending: PendingClarification, tmp: Path) -> AssistEdit:
        """Put back the effects a cut took out, near where they were."""
        library = {e.id: e for e in self._effects.library.load()}
        back: list[tuple[dict[str, Any], EditedEffect]] = []       # what is there again, and as what
        failed: list[dict[str, Any]] = []

        def again(old: dict[str, Any]) -> bool:
            at, dur = Fraction(old["start_s"]), Fraction(old["dur_s"])
            beside = next((new for other, new in back if at < Fraction(other["start_s"]) + Fraction(other["dur_s"])
                           and at + dur > Fraction(other["start_s"])), None)
            silent, work.plays = not old["text"], old.get("plays")
            try:
                effect, tweak = library[old["effect"]], EffectTweak(**old.get("tweak", {}))
                if beside is not None:
                    self._add_beside(work, beside, effect, old["text"], tmp, tweak, silent=silent)
                else:
                    self._add(work, max(at - Fraction(_AROUND_S), Fraction(0)),
                              min(at + dur + Fraction(_AROUND_S), work.timeline.end), effect, set(), old["text"], 1, tmp,
                              tweak, silent=silent)
            except (_Stop, KeyError) as why:
                logger.info("%s was not added again: %s", old["effect"], why)
                return False
            back.append((old, work.added[-1]))
            return True

        for old in pending.resume_state["effects"]:
            if "sound" in old and not self._sounds.put_back(work, old) or "sound" not in old and not again(old):
                failed.append(old)
        if back:                             # there may be room next to one of the same stack that came back after it
            failed = [old for old in failed if "sound" in old or not again(old)]
        names = [str(old["label"]) for old in failed]
        if not work.added:
            raise _Stop(self._say("cut_readd_none", list="、".join(names)))
        work.warnings += [self._say("cut_readd_failed", name=name) for name in names]
        last = work.added[-1]
        begin = last.start_s - float(work.timeline.tc_start)
        return self._blank(work).model_copy(update={"start_s": begin, "end_s": begin + last.dur_s})

    # ── changing something about an effect ───────────────────────

    def _parts(self, *pieces: PlacedEffect) -> dict[str, str]:
        """What it is made of on the timeline and can be left out: name → layer."""
        record = pieces[0].record
        known = next((e for e in self._effects.library.load() if e.id == record.effect), None)
        if known is None:
            return {}
        template, there = TEMPLATES[known.template], {layer for piece in pieces for layer, _ in piece.layers}
        out = {names[self._lang == "en"]: layer for layer, names in template.parts.items() if layer in there}
        # In one piece, the caption is left out by drawing the effect again without it.
        if WORDS in there or (not template.parts and record.text and not template.needs_caption):
            out[self._say("part_caption")] = WORDS
        return out

    def _named_parts(self, effect: PlacedEffect, text: str) -> list[str]:
        """The parts *text* wants gone, for when "remove the big eyes" is taken for removing the whole effect."""
        if _KEEP.search(text):
            return []
        said = text.replace(effect.record.name, "")
        return [name for name in self._parts(effect) if re.search(rf"{re.escape(name)}(?!\s*(的?特效|effect))", said, re.I)]

    def _parts_note(self, effect: PlacedEffect) -> str:
        names = "、".join(self._parts(effect))
        return f"【{names}】" if names else ""

    def _adjust(self, work: _Work, asked: Instruction, text: str, pieces: list[PlacedEffect], blank: AssistEdit,
                tmp: Path) -> AssistEdit:
        """Draw an effect again with only what was asked for different, or say what cannot be changed."""
        old, record = pieces[0], pieces[0].record
        effect = next((e for e in self._effects.library.load() if e.id == record.effect), None)
        if effect is None:
            raise _Stop(self._say("change_unknown", name=self._label(old)))
        template, parts = TEMPLATES[effect.template], self._parts(*pieces)
        if template.parts and not record.layers:
            raise _Stop(self._say("change_old", name=self._label(old)))
        there = {template.part or layer for piece in pieces for layer, _ in piece.layers}
        words, behind = record.text if not record.layers or WORDS in there else "", record.tweak.behind
        colour = record.tweak.colour
        gone: list[str] = []
        done: list[str] = []
        cannot = list(asked.other)
        for name in dict.fromkeys(asked.leave_out):
            if parts.get(name) == WORDS and not _ABOUT_WORDS.search(text):
                continue                     # "only the stars" says nothing about the caption
            if name not in parts:
                cannot.append(self._say("change_leave_out", name=name))
                continue
            gone.append(parts[name])
            done.append(self._say("change_leave_out", name=name))
        if WORDS in gone:
            words = ""
        redraw = WORDS in gone and not record.layers
        if asked.text and asked.text != words:
            if template.captioned:
                words, redraw = asked.text, True
                done.append(self._say("change_words", text=words))
            else:
                cannot.append(self._say("change_words", text=asked.text))
        if asked.colour and asked.colour != colour:
            if template.recolour:
                colour, redraw = asked.colour, True
                done.append(self._say("change_colour"))
            else:
                cannot.append(self._say("change_colour"))
        if asked.behind and not behind:
            if template.behind and template.behind in there - set(gone):
                behind = redraw = True
                done.append(self._behind(template, effect.name))
            else:
                cannot.append(self._say("change_behind", name=self._say("change_it")))
        if not cannot and record.layers and there <= set(gone):
            cannot.append(self._say("change_nothing_left"))
        if cannot or not done:
            raise self._cannot_change(work.timeline, pieces, template, cannot)

        tweak = EffectTweak(behind=behind, colour=colour, seed=record.tweak.seed or old.key)
        key = self._redraw(work, effect, pieces, words, tweak, asked.text, done) if redraw else old.key
        if record.layers:
            drop_layers(pieces, gone)
        work.changed.append(EditedEffect(
            key=key, effect=effect.id, label=f"{self._label(old)}：{'，'.join(done)}",
            start_s=float(old.start + work.timeline.tc_start), dur_s=float(pieces[-1].end - old.start)))
        return blank.model_copy(update={"start_s": float(old.start), "end_s": float(pieces[-1].end)})

    def _redraw(self, work: _Work, effect: EffectDef, pieces: list[PlacedEffect], words: str, tweak: EffectTweak, new_words: str,
                done: list[str]) -> str:
        """Draw the effect again and show that instead → its new key."""
        old, record = pieces[0], pieces[0].record
        path = old.clip.path
        if path is None or not path.is_file():
            raise _Stop(self._say("change_no_footage", name=self._label(old)))
        work.on_step(self._say("assist_making", name=effect_label(effect.name, "")))
        clip_id, lines, _ = self._footage.lines(path, record.at_s, record.at_s + record.dur_s)
        try:
            cue = self._effects.make(effect, path, clip_id, record.at_s, words, " ".join(line.text for line in lines),
                                     _day(path), tweak)
        except EffectUnavailable as why:
            logger.info("%s cannot be changed: %s", effect.id, why)
            raise _Stop(self._say("change_not_here", name=self._label(old), what="、".join(done))) from why
        clip, _ = self._effects.effect_clip(cue, effect.name)
        redraw_effect(work.timeline, pieces, clip, _media(clip), WORDS if new_words else "")
        work.clips.append(clip)
        return cue.key

    def _behind(self, template: Template, name: str) -> str:
        """What going behind the people is called: the part that can, or *name* when it is the whole effect."""
        part = template.parts.get(template.behind)
        return self._say("change_behind", name=part[self._lang == "en"] if part else name)

    def _cannot_change(self, timeline: Timeline, pieces: list[PlacedEffect], template: Template, cannot: list[str]) -> _Reply:
        """Nothing was changed: why, and what could be."""
        effect, parts = pieces[0], self._parts(*pieces)
        options = [self._say("change_leave_out", name=name) for name in parts]
        if (template.behind in parts.values() or template.behind and template.of) and not effect.record.tweak.behind:
            options.append(self._behind(template, effect.record.name))
        name = self._label(effect)
        said = self._say("change_cannot", name=name, what="、".join(cannot)) if cannot else self._say("change_what", name=name)
        said += "\n" + self._say(
            "change_options_colour" if template.recolour else "change_options_words" if template.captioned else "change_options")
        return _Reply(PendingClarification(
            kind=ASK_CHANGE, question=said, options=[*options, self._say("change_swap"), self._say("change_remove"), self._say("cut_cancel")],
            resume_state={"at": self._clock(timeline, effect.start)}))

    def _look(self, pictures: list[Path]) -> tuple[PictureMatch, EffectDef | None]:
        off = self._effects.library.disabled()
        library = [e for e in self._effects.library.load() if e.id not in off and not TEMPLATES[e.template].of]
        found = self._model.match(pictures, library)
        return found, next((e for e in library if e.id == found.effect), None)

    def _from_picture(self, work: _Work, pictures: list[Path]) -> str:
        """The library effect closest to the picture; says so when there is none."""
        work.on_step(self._say("assist_picture"))
        found, effect = self._look(pictures)
        if effect is None:
            raise _Stop(self._say("assist_picture_none", seen=found.seen))
        name = effect_label(effect.name, "")
        work.notes.append(self._say("assist_picture_close", seen=found.seen, name=name) + (
            self._say("assist_picture_differs", what=found.difference) if found.difference else ""))
        return effect.id

    def _another(self, work: _Work, session_id: int, placed: list[PlacedEffect], blank: AssistEdit, tmp: Path) -> AssistEdit:
        edits = self._store.get_edits(session_id)
        last = next((e for e in reversed(edits) if e.added or e.changed), None)
        shown = (last.added or last.changed)[-1] if last is not None else None
        if last is not None and shown is not None and shown.effect.startswith(MARK):
            return self._sounds.another(work, last, shown, blank)
        if last is None or shown is None or last.start_s is None or last.end_s is None:
            raise _Stop(self._say("assist_no_last"))
        old = [e for e in placed if e.key == shown.key]
        stacked = self._stacked(old, placed)
        if not old:
            raise _Stop(self._say("assist_last_gone", project=work.target.project))
        self._remove(work, old, placed)
        rejected = [*last.rejected, shown.effect]
        # The same place on the timeline, even if the user moved it since.
        start, end = old[0].start, old[-1].end
        if any(e.cuts for e in edits[edits.index(last):]):      # the times back then are not the times now
            start, end = max(start - Fraction(_AROUND_S), Fraction(0)), end + Fraction(_AROUND_S)
        else:
            start, end = min(Fraction(last.start_s), start), max(Fraction(last.end_s), end)
        end = min(end, work.timeline.end)
        self._add(work, start, end, None, set(rejected), "", 1, tmp, stacked=stacked)
        return blank.model_copy(update={"start_s": float(start), "end_s": float(end), "rejected": rejected})

    def _range(self, timeline: Timeline, text: str, asked: Instruction) -> tuple[Fraction, Fraction] | None:
        """The part of the timeline that is meant, at least long enough for an effect."""
        said = parse_range(text)
        if said is None and asked.start_s is not None:
            said = asked.start_s, max(asked.end_s or 0, asked.start_s)
        if said is None:
            return None
        start, end = (Fraction(s) - (timeline.tc_start if s >= timeline.tc_start else 0) for s in said)
        if start >= timeline.end:
            raise _Stop(self._say("assist_past_end", end=clock(float(timeline.end))))
        if start == end and asked.op == "add":
            end = start + Fraction(_MIN_RANGE_S)           # "add one at 1:33" starts there, not before it
        if end - start < _MIN_RANGE_S:
            middle = (start + end) / 2
            start, end = middle - Fraction(_MIN_RANGE_S) / 2, middle + Fraction(_MIN_RANGE_S) / 2
        return max(start, Fraction(0)), min(end, timeline.end)

    def _clock(self, timeline: Timeline, at: Fraction) -> str:
        return clock(float(at + timeline.tc_start))

    @staticmethod
    def _label(effect: PlacedEffect) -> str:
        there = {layer for layer, _ in effect.layers}
        words = effect.record.text if there & {"", WORDS} else ""         # the user may have deleted the caption
        return effect_label(effect.record.name or effect.layers[0][1].get("name", ""), words)

    # ── taking out ───────────────────────────────────────────────

    def _remove(self, work: _Work, chosen: Iterable[PlacedEffect], placed: list[PlacedEffect]) -> None:
        # A cut through an effect leaves two pieces of it; they go together.
        keys = {e.key for e in chosen}
        done: set[str] = set()
        for effect in [e for e in placed if e.key in keys]:
            if not remove_effect(work.timeline, effect) and effect.key not in done:
                work.warnings.append(self._say("assist_zoom_kept", name=self._label(effect)))
            done.add(effect.key)
            work.removed.append(EditedEffect(
                key=effect.key, effect=effect.record.effect, label=self._label(effect),
                start_s=float(effect.start + work.timeline.tc_start), dur_s=float(effect.dur)))
        work.warnings = list(dict.fromkeys(work.warnings))

    # ── putting in ───────────────────────────────────────────────

    @staticmethod
    def _stacked(chosen: list[PlacedEffect], placed: list[PlacedEffect]) -> bool:
        """Whether other effects are there at the same time as the *chosen* one."""
        keys = {e.key for e in chosen}
        return any(p.key not in keys and p.start < c.end and p.end > c.start for c in chosen for p in placed)

    def _put(self, work: _Work, start: Fraction, end: Fraction, wanted: list[EffectDef], avoid: set[str], caption: str,
             count: int, tmp: Path, tweak: EffectTweak, stacked: bool = False) -> None:
        """Add what was named, several on top of each other, or whatever suits the place when nothing was."""
        if len(wanted) < 2:
            self._add(work, start, end, wanted[0] if wanted else None, avoid, caption, count, tmp, tweak, stacked=stacked)
            return
        # One caption for all of them: that of the effect which is nothing without it, and that one goes on top.
        wanted = sorted(wanted, key=lambda e: TEMPLATES[e.template].needs_caption)
        speaker = next((e for e in wanted if TEMPLATES[e.template].needs_caption),
                       next((e for e in wanted if TEMPLATES[e.template].captioned), None))
        failed = []
        coloured = [e for e in wanted if TEMPLATES[e.template].recolour] or wanted
        for effect in wanted:
            look = tweak if effect in coloured else EffectTweak()
            text, silent = caption if effect is speaker else "", effect is not speaker
            try:
                if work.added:
                    self._add_beside(work, work.added[0], effect, text, tmp, look, silent=silent)
                else:
                    self._add(work, start, end, effect, avoid, text, 1, tmp, look, silent=silent)
            except _Stop as why:
                failed.append(self._say("assist_left_out", name=effect_label(effect.name, ""),
                                        why=why.why or self._say("why_not_here")))
        if not work.added:
            raise _Stop(self._say("assist_none_added", list="\n".join(failed)))
        work.warnings += failed

    def _add_beside(self, work: _Work, there: EditedEffect, effect: EffectDef, caption: str, tmp: Path,
                    tweak: EffectTweak = EffectTweak(), silent: bool = False) -> None:
        """Put *effect* where the one *there* is: starting with it, or ending with it near the end of a clip."""
        begin = Fraction(there.start_s) - work.timeline.tc_start
        finish, room = begin + Fraction(there.dur_s), Fraction(TEMPLATES[effect.template].dur_s) + Fraction(1, 10)
        try:
            self._add(work, begin, begin + room, effect, set(), caption, 1, tmp, tweak, silent=silent)
        except _Stop as why:
            try:
                self._add(work, max(finish - room, Fraction(0)), finish, effect, set(), caption, 1, tmp, tweak, silent=silent)
            except _Stop as also:
                # That it was tried and does not work there says more than that there was no room.
                raise (also if also.why.startswith(self._say("why_not_here")) else why) from None

    def _clash(self, there: PlacedEffect, wanted: EffectDef | None, caption: str, library: list[EffectDef]) -> str:
        """Why *wanted*, or any effect at all, can't be shown together with the one *there*; ``""`` when it can."""
        known = next((TEMPLATES[e.template] for e in library if e.id == there.record.effect), None)
        if known is None:
            return self._say("why_taken")
        new = TEMPLATES[wanted.template] if wanted else None
        if wanted and new and (wanted.id == there.record.effect or new.of == known.id or known.of == new.id):
            return self._say("why_same", name=there.record.name)
        if known.alone or (wanted and new and new.alone):
            return self._say("why_alone", name=there.record.name if known.alone or not wanted else effect_label(wanted.name, ""))
        if new and self._has_words(there) and (new.needs_caption or caption and new.captioned):
            return self._say("why_words", name=there.record.name)
        return ""

    @staticmethod
    def _has_words(effect: PlacedEffect) -> bool:
        return bool(effect.record.text) and any(layer in ("", WORDS) for layer, _ in effect.layers)

    def _add(self, work: _Work, start: Fraction, end: Fraction, wanted: EffectDef | None, avoid: set[str],
             caption: str, count: int, tmp: Path, tweak: EffectTweak = EffectTweak(), *, stacked: bool = False,
             silent: bool = False, clear: bool = False) -> None:
        """Put *count* effects between two moments, or raise :class:`_Stop`.

        One that was named, or that takes the place of one in a stack (*stacked*), may go on top of what is there,
        unless it has to be *clear* of it. *silent* leaves its caption out.
        """
        if wanted and not (stacked or clear) and end - start > _MIN_RANGE_S:       # a range, not a moment: rather beside it
            try:
                self._add(work, start, end, wanted, avoid, caption, count, tmp, tweak, silent=silent, clear=True)
                return
            except _Stop:
                pass
        timeline = work.timeline
        span = {"start": self._clock(timeline, start), "end": self._clock(timeline, end)}
        library = self._effects.library.load()
        off = self._effects.unwanted(library)
        choice = [wanted] if wanted else [e for e in library if e.id not in off | avoid]
        if stacked and not wanted:
            there = {e.record.effect for e in timeline.effects(self._effects.record_of) if e.start < end and e.end > start}
            choice = [e for e in choice if e.id not in there and not TEMPLATES[e.template].alone]
        for number in range(count):
            effects = timeline.effects(self._effects.record_of)
            clashes = {e.key: self._clash(e, wanted, caption, library) if (wanted or stacked) and not clear else self._say("why_taken")
                       for e in effects}
            pieces, problems = timeline.pieces(start, end, effects, [e for e in effects if clashes[e.key]])
            shortest = TEMPLATES[wanted.template].dur_s if wanted else _SHORTEST_S
            long_enough = [p for p in pieces if p.dur >= Fraction(shortest)]
            usable = [p for p in long_enough if p.clip.path is not None and p.clip.path.is_file()]
            if not usable:
                if number:
                    work.warnings.append(self._say("assist_fewer", n=number))
                    return
                offline = sorted({p.clip.path.name for p in long_enough if p.clip.path is not None})
                why = [self._say("why_offline", names="、".join(offline))] if offline else [
                    *(self._say(f"why_{p}") for p in sorted(problems - {TAKEN})),
                    *dict.fromkeys(clashes[e.key] for e in effects if TAKEN in problems and clashes[e.key]
                                   and e.start < end and e.end > start)] or [self._say("why_short")]
                raise _Stop(self._say("assist_no_place", why="；".join(why), **span), "；".join(why))
            if not number:
                work.on_step(self._say("assist_looking", **span))
            allowed = {id(p): [e for e in choice if self._suits(timeline, p, e, effects)] for p in usable}
            if not self._add_one(work, usable, allowed, wanted, caption, tmp, effects, tweak, silent):
                if number:
                    work.warnings.append(self._say("assist_fewer", n=number))
                    return
                if wanted is None:
                    raise _Stop(self._say("assist_none_left", **span))
                needs = self._needs(wanted)
                raise _Stop(self._say("assist_no_fit", name=effect_label(wanted.name, ""), needs=needs, **span),
                            f"{self._say('why_not_here')}。{needs}".rstrip("。. ") if needs else "")

    def _suits(self, timeline: Timeline, piece: Piece, effect: EffectDef, effects: list[PlacedEffect]) -> bool:
        template = TEMPLATES[effect.template]
        if template.copies_picture and timeline.is_graded(piece.clip):
            return False             # the copy would keep the old colours
        # Faces are found in the file, so on a moved picture the drawing would miss them.
        return not (timeline.is_reframed(piece.clip, effects)
                    and (template.copies_picture or set(template.needs) & {"face", "person_mask", "headroom"}))

    def _needs(self, effect: EffectDef) -> str:
        template = TEMPLATES[effect.template]
        needs = [*template.needs, *(["sdr"] if template.copies_picture else [])]
        if set(needs) & {"face", "person_mask", "sdr"}:
            needs.append("frame")
        return self._say("assist_needs", needs="、".join(self._say(f"need_{n}") for n in needs)) if needs else ""

    def _add_one(self, work: _Work, pieces: list[Piece], allowed: dict[int, list[EffectDef]], wanted: EffectDef | None,
                 caption: str, tmp: Path, effects: list[PlacedEffect], tweak: EffectTweak, silent: bool) -> bool:
        """Put the best effect that can be made on one of *pieces*; ``False`` when none can."""
        choice = [e for e in {e.id: e for es in allowed.values() for e in es}.values()]
        if not choice:
            return False
        spots = self._spots(pieces)
        tries = 0
        for spot, effect, quote, text in self._proposals(spots, choice, wanted, caption, tmp):
            template = TEMPLATES[effect.template]
            if effect not in allowed[id(spot.piece)] or spot.piece.dur < Fraction(template.dur_s):
                continue
            if tries == _MAX_TRIES:
                break
            tries += 1
            work.on_step(self._say("assist_making", name=effect_label(effect.name, "")))
            assert spot.piece.clip.path is not None
            first = spot.piece.source_s
            beat = _beat(spot, quote, template.anchor)
            at_s = min(max(beat, first), first + float(spot.piece.dur) - template.dur_s)
            at = float(spot.piece.start) + at_s - first
            if silent or not (caption or template.needs_caption) and any(
                    self._has_words(e) and e.start < at + template.dur_s and e.end > at for e in effects):
                text = ""                # one line of words at a time
            try:
                if tweak.colour and not template.recolour:
                    tweak = tweak.model_copy(update={"colour": ""})
                    work.warnings.append(self._say("assist_no_colour"))
                cue = self._effects.make(effect, spot.piece.clip.path, spot.clip_id, at_s, text, spot.text,
                                         _day(spot.piece.clip.path), tweak)
            except EffectUnavailable as exc:
                logger.info("%s does not work at %.1fs of %s: %s", effect.id, at_s, spot.piece.clip.path.name, exc)
                continue
            self._write(work, spot.piece, cue, effect, effects)
            return True
        return False

    def _spots(self, pieces: list[Piece]) -> list[_Spot]:
        out: list[_Spot] = []
        for piece in pieces:
            path = piece.clip.path
            assert path is not None
            begin, end = piece.source_s, piece.source_s + float(piece.dur)
            clip_id, lines, spoken = self._footage.lines(path, begin, end)
            out += [_Spot(piece, clip_id, line.text, spoken, line.start_s, line.end_s) for line in lines
                    if line.text.strip() and min(line.end_s, end) - max(line.start_s, begin) > .3]
            if not lines:
                out.append(_Spot(piece, clip_id, "", False, begin, end))
        return out

    def _proposals(self, spots: list[_Spot], choice: list[EffectDef], wanted: EffectDef | None, caption: str,
                   tmp: Path) -> list[tuple[_Spot, EffectDef, str, str]]:
        """What to try, best first: the model's ideas, then something that always works."""
        looks = []
        with tempfile.TemporaryDirectory(dir=tmp) as frames:
            for n, spot in enumerate(spots):
                assert spot.piece.clip.path is not None
                first, last = spot.piece.source_s, spot.piece.source_s + float(spot.piece.dur)
                middle = min(max((spot.start_s + spot.end_s) / 2, first), last - .1)
                picture = self._effects.frame(spot.piece.clip.path, middle, Path(frames) / f"{n}.jpg")
                looks.append(Look(" ".join(spot.text.split()), spot.spoken, picture))
            try:
                ideas = self._model.suggest(looks, choice, caption)
            except RuntimeError as exc:
                logger.warning("No ideas from the model: %s", exc)
                ideas = []
        known = {e.id: e for e in choice}
        words = next((i.text for i in ideas if i.text), "") or caption
        out = [(spots[i.look], known[i.effect], i.quote, i.text or words) for i in ideas]
        # Whatever else could carry them, starting where the model looked first.
        order = [spots[i.look] for i in ideas] + spots
        spare = [wanted] if wanted else [known[i] for i in _ANYWHERE if i in known]
        out += [(s, e, "", words or clean_text(s.text, 8) or "！") for e in spare for s in dict.fromkeys(order)]
        return out

    def _write(self, work: _Work, piece: Piece, cue: EffectCue, effect: EffectDef, effects: list[PlacedEffect]) -> None:
        timeline = work.timeline
        clip, silent = self._effects.effect_clip(cue, effect.name, plays=work.plays)
        if timeline.is_reframed(piece.clip, effects):
            clip = replace(clip, keys=())
        if silent:
            work.warnings.append(self._say("effects_no_sound", names=", ".join(sorted(silent))))
        at = piece.start + Fraction(cue.at_s) - Fraction(piece.source_s)
        add_effect(
            timeline, piece, at, clip, _media(clip), _audio(clip.sounds))
        work.clips.append(clip)
        work.added.append(EditedEffect(key=cue.key, effect=effect.id,
                                       label=effect_label(effect.name, cue.text if TEMPLATES[effect.template].captioned else ""),
                                       start_s=float(at + timeline.tc_start), dur_s=cue.dur_s))


def _audio(items: Iterable[tuple[str, float, float]]) -> dict[str, AudioInfo]:
    probe = FfmpegProbe()
    return {path: parse_audio_probe(probe.probe_json(Path(path))) for path, _, _ in items}


def _media(clip: EffectClip) -> dict[str, MediaInfo]:
    probe = FfmpegProbe()
    return {path: parse_probe(probe.probe_json(Path(path))) for path, _ in clip.layers}


def _newer(target: FcpTarget, projects: list[ProjectInfo]) -> tuple[str, dict[str, str]]:
    """The version that was changed after the assistant's last one ("" when none was), and when each was changed."""
    now = _family(target.project, projects, target.event)
    if not target.known or target.project not in now:
        return "", now
    return next((name for name, changed in now.items() if name != target.project
                 and changed > now[target.project] and target.known.get(name) != changed), ""), now


def _family(name: str, projects: Iterable[ProjectInfo], event: str) -> dict[str, str]:
    """Name → last change of every version of the project *name*."""
    return {p.name: p.modified for p in projects if p.event == event and base_name(p.name) == base_name(name)}


def _beat(spot: _Spot, quote: str, anchor: str) -> float:
    """The source time the effect should hit."""
    where = spot.text.find(quote) if quote else -1
    if where < 0:
        return spot.start_s + (0 if spot.spoken else .3) * (spot.end_s - spot.start_s)
    share = (where + (len(quote) if anchor == "end" else 0)) / len(spot.text)
    return spot.start_s + share * (spot.end_s - spot.start_s)


def _day(path: Path) -> str:
    """The day the footage was shot, or failing that, written."""
    taken = FfmpegProbe().probe(path).capture_time
    return (taken.astimezone() if taken else _dt.datetime.fromtimestamp(path.stat().st_mtime)).date().isoformat()
