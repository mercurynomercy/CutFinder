"""UnusedService — the narration a session's rough cut left out, day by day.

Reads the catalog, never writes to it. Adding a clip back stores a new version
of the plan and asks no model; writing the reasons does, and changes no shot.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..adapters._jsonparse import parse_json_object
from ..cutplan.format import to_shotlist_markdown
from ..cutplan.prompts import message
from ..cutplan.reasons import PER_CALL, Spoken, read_reasons, reasons_prompt
from ..cutplan.refs import ClipRef, Refs
from ..cutplan.unused import HARDLY_SPEECH, day_versions, doubtful, noted_reason, original, speech_length, unfounded, with_added
from ..domain.models import (
    ClipBrief,
    ClipDetail,
    CutPlan,
    DayNote,
    SameClip,
    UnusedClip,
    UnusedDay,
    UnusedReason,
)
from ..localdate import local_day, local_stamp
from ..ports.cutplan import CutSessionStore, FootageRetriever, LLMAgentClient

logger = logging.getLogger(__name__)


class CannotAdd(Exception):
    """Why a clip cannot be put back (*status* is the HTTP status that fits)."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status


def clip_ref(detail: ClipDetail) -> ClipRef:
    path = detail.library_path or detail.source_path or ""
    return ClipRef(detail.clip_id, Path(path).stem, local_day(detail.capture_time) or "", path)


class UnusedService:
    def __init__(self, store: CutSessionStore, retriever: FootageRetriever, ui_language: str = "zh",
                 llm: LLMAgentClient | None = None) -> None:
        self._store = store
        self._retriever = retriever
        self._lang = ui_language
        self._llm = llm

    def refs(self) -> Refs:
        def find(clip_id: int) -> ClipRef | None:
            detail = self._retriever.get_clip_detail(clip_id)
            return clip_ref(detail) if detail is not None else None
        return Refs(find, self._lang)

    # ── the list ─────────────────────────────────────────────────

    def days(self, session_id: int) -> list[UnusedDay]:
        """Per day of the rough cut, the narration that is not in it (or was added back)."""
        plan = self._store.get_latest_plan(session_id)
        if plan is None:
            return []
        plans = self._store.get_plans(session_id)
        notes = {n.date: n for n in plan.day_notes}
        refs = self.refs()
        own = {s.clip_id for s in original(plan).shots}
        out = []
        for day, clips in self._narration(plan).items():
            versions = day_versions(plans, day)
            note = refs.marked(notes[day].text if day in notes else plan.note, day)
            written = {r.clip_id: r for r in notes[day].unused} if day in notes else {}
            left_out = [c for c in clips if c.clip_id not in own]
            out.append(UnusedDay(
                date=day,
                kept=len(clips) - len(left_out),
                missing=sum(c.clip_id not in written for c in left_out),
                later=any(r.later for r in written.values()),
                clips=[self._unused(c, day, note, written.get(c.clip_id), versions, plan, refs) for c in left_out],
            ))
        return out

    def _narration(self, plan: CutPlan) -> dict[str, list[ClipBrief]]:
        """The A-roll the plan's days were cut from, by day, in shooting order."""
        days: dict[str, list[ClipBrief]] = {d: [] for d in sorted({s.clip_date for s in plan.shots if s.clip_date})}
        clips = self._retriever.search_footage(date_from=min(days, default=None), date_to=max(days, default=None))
        for clip in sorted(clips, key=lambda c: c.capture_time or ""):
            day = local_day(clip.capture_time) or ""
            if clip.roll == "a" and day in days:
                days[day].append(clip)
        return days

    def _unused(self, clip: ClipBrief, day: str, note: str, written: UnusedReason | None,
                versions: list[frozenset[int]], plan: CutPlan, refs: Refs) -> UnusedClip:
        detail = self._retriever.get_clip_detail(clip.clip_id)
        spoken = _spoken(detail)
        noted = written.reason if written else noted_reason(note, clip.clip_id)
        kept = {s.clip_id: s for s in reversed(plan.shots) if s.roll == "a"}
        doubt = unfounded(written, spoken, kept) if written else doubtful(noted, spoken)
        used_in = [i for i, v in enumerate(versions, 1) if clip.clip_id in v]
        if not noted or doubt or used_in or (written and written.look):
            group = "look"
        else:
            group = "silent" if speech_length(spoken) <= HARDLY_SPEECH else "other"
        same = [(s, r) for i in (written.same_as if written else []) if (s := kept.get(i)) and (r := refs.clip(i))]
        ref = refs.clip(clip.clip_id)
        stamp = local_stamp(clip.capture_time) or ""
        return UnusedClip(
            clip_id=clip.clip_id, name=ref.name if ref else "", path=ref.path if ref else "",
            time=stamp[11:16], duration_s=clip.duration_s or 0.0, text=spoken,
            says=refs.named(written.says, day) if written else "", kind=written.kind if written else "",
            reason=refs.named(noted, day), doubtful=doubt, used_in=used_in,
            same_as=[SameClip(name=r.name, path=r.path, start_s=s.in_s) for s, r in same],
            group=group, added=clip.clip_id in plan.added,
        )

    # ── the reasons ──────────────────────────────────────────────

    def write_reasons(self, session_id: int, on_step: Callable[[str], None],
                      on_count: Callable[[int, int], None] = lambda done, total: None, *, later: bool = False,
                      stop: Callable[[], bool] = lambda: False) -> None:
        """Have the model say why each unused clip was left out, where nothing is written yet.

        Stored day by day, so that a failure (which is raised) loses only the rest. No shot changes.
        *on_count* hears how many of them are written. Ends early once *stop* says so.
        """
        plan = self._store.get_latest_plan(session_id)
        if plan is None or self._llm is None:
            return
        own = {s.clip_id for s in original(plan).shots}
        written = {r.clip_id for n in plan.day_notes for r in n.unused}
        days = self._narration(plan)
        waiting = {d: [self._said(c) for c in clips if c.clip_id not in own | written] for d, clips in days.items()}
        total, done = sum(map(len, waiting.values())), 0
        for day, left_out in waiting.items():
            if not left_out or stop():
                continue
            on_count(done, total)
            on_step(message("unused_reasons", self._lang, day=day, n=len(left_out)))
            kept = [self._said(c, plan) for c in days[day] if c.clip_id in own]
            reasons: list[UnusedReason] = []
            try:
                self._ask(plan, kept, left_out, reasons, stop, lambda: on_count(done + len(reasons), total))
            finally:
                self._keep(session_id, plan, day, [r.model_copy(update={"later": later}) for r in reasons])
            done += len(left_out)

    def _keep(self, session_id: int, asked: CutPlan, day: str, reasons: list[UnusedReason]) -> None:
        """Add *reasons* to the plan there is now, unless it is no longer the cut that was *asked* about."""
        plan = self._store.get_latest_plan(session_id)
        if not reasons or plan is None or original(plan).shots != original(asked).shots:
            return
        note = next((n for n in plan.day_notes if n.date == day), DayNote(date=day))
        done = {r.clip_id for r in note.unused}
        note = note.model_copy(update={"unused": [*note.unused, *(r for r in reasons if r.clip_id not in done)]})
        self._store.save_plan(session_id, plan.model_copy(update={"day_notes": sorted(
            [*(n for n in plan.day_notes if n.date != day), note], key=lambda n: n.date)}))

    def _ask(self, plan: CutPlan, kept: list[Spoken], left_out: list[Spoken], reasons: list[UnusedReason],
             stop: Callable[[], bool], on_count: Callable[[], None]) -> None:
        """Add to *reasons* what the model says about each of *left_out*; whatever it skips is asked once more."""
        assert self._llm is not None
        silent = [c for c in left_out if speech_length(c.text) <= HARDLY_SPEECH]
        reasons += [UnusedReason(clip_id=c.clip_id, kind="silent", reason=message(
            "unused_silent" if c.text else "unused_no_words", self._lang)) for c in silent]
        on_count()
        names = {c.name: c.clip_id for c in [*kept, *left_out]}
        low, high = plan.target_min_s, plan.target_max_s
        target = (low, high) if low is not None and high is not None else None
        waiting = [c for c in left_out if c not in silent]
        for _ in range(2):
            for at in range(0, len(waiting), PER_CALL):
                if stop():
                    return
                batch = waiting[at:at + PER_CALL]
                reply = self._llm.complete(reasons_prompt(kept, batch, target, self._lang))
                reasons += read_reasons(parse_json_object(reply), batch, names)
                on_count()
            answered = {r.clip_id for r in reasons}
            waiting = [c for c in waiting if c.clip_id not in answered]

    def _said(self, clip: ClipBrief, plan: CutPlan | None = None) -> Spoken:
        """What is said in the clip, or only in the parts that *plan* uses."""
        detail = self._retriever.get_clip_detail(clip.clip_id)
        parts = [(s.in_s, s.out_s) for s in plan.shots if s.clip_id == clip.clip_id] if plan else None
        return Spoken(clip.clip_id, clip_ref(detail).name if detail else "", _spoken(detail, parts),
                      (local_stamp(clip.capture_time) or "")[11:16], clip.duration_s or 0.0)

    # ── adding back ──────────────────────────────────────────────

    def set_added(self, session_id: int, clip_id: int, on: bool) -> CutPlan:
        """Put a left-out clip into the rough cut, or take it out again → the new plan."""
        session = self._store.get_session(session_id)
        plan = self._store.get_latest_plan(session_id)
        if session is None or plan is None:
            raise CannotAdd(404, "No rough cut")
        if session.status == "running":
            raise CannotAdd(409, self._say("初剪正在生成，请等它完成。", "The rough cut is still being made."))
        if not on:
            added = [c for c in plan.added if c != clip_id]
        else:
            detail = self._retriever.get_clip_detail(clip_id)
            if detail is None or detail.roll != "a":
                raise CannotAdd(404, "No such clip")
            if not detail.duration_s and not detail.segments:
                raise CannotAdd(409, self._say("这条素材没有时长信息，不能加回。", "The clip's length is unknown."))
            if local_day(detail.capture_time) not in {s.clip_date for s in plan.shots}:
                raise CannotAdd(409, self._say("这一天不在初剪里。", "That day is not in the rough cut."))
            if any(s.clip_id == clip_id for s in plan.shots):
                return plan
            added = [*plan.added, clip_id]
        plan = self._built(plan, added)
        self._store.save_plan(session_id, plan)
        return plan

    def keep_added(self, plan: CutPlan, added: list[int]) -> CutPlan:
        """A newly made *plan* with what the user had added back still in it."""
        return self._built(plan, added) if added else plan

    def _built(self, plan: CutPlan, added: list[int]) -> CutPlan:
        plan = original(plan)
        days = {s.clip_date for s in plan.shots}
        found = {c: self._retriever.get_clip_detail(c) for c in {s.clip_id for s in plan.shots} | set(added)}
        details = {c: d for c, d in found.items() if d is not None}
        day_of = {c: local_day(details[c].capture_time) or "" for c in added if c in details}
        return with_added(plan, [c for c in added if day_of.get(c) in days], details, day_of)

    def _say(self, zh: str, en: str) -> str:
        return en if self._lang == "en" else zh

    # ── what the app is shown ────────────────────────────────────

    def shown_plan(self, plan: CutPlan) -> dict[str, Any]:
        """The plan with clip names instead of ids, plus the clips each note names."""
        refs = self.refs()
        notes, clips = [], []
        for n in plan.day_notes:
            used: dict[str, ClipRef] = {}
            notes.append(n.model_copy(update={
                "text": refs.named(refs.marked(n.text, n.date), n.date, used),
                "todo": [refs.named(refs.marked(t, n.date), n.date, used) for t in n.todo],
            }))
            clips.append([{"name": name, "path": c.path} for name, c in used.items()])
        shots = [s.model_copy(update={
            "content": refs.named_shot(s.content, s.clip_date), "rationale": refs.named_shot(s.rationale, s.clip_date),
        }) for s in plan.shots]
        shown = plan.model_copy(update={"shots": shots, "note": refs.named(plan.note), "day_notes": notes})
        data = shown.model_dump(exclude={"base": True, "day_notes": {"__all__": {"unused"}}})
        data["markdown"] = to_shotlist_markdown(shown)
        for note, named in zip(data["day_notes"], clips):
            note["clips"] = named
        return data

    def shown_event(self, event: dict[str, Any], refs: Refs) -> dict[str, Any]:
        day, data = event.get("day") or "", dict(event.get("data") or {})
        rows, spans = data.pop("rows", None), data.pop("spans", None)

        def text(value: str) -> str:
            if event["kind"] == "critic_issue":
                return refs.named_rows(value, rows, day, spans)
            if event["kind"] == "note_replaced":
                value = refs.marked(value, day)
            return refs.named(value, day)

        for key in ("issue", "action", "detail", "reason"):
            if isinstance(data.get(key), str):
                data[key] = text(data[key])
        if isinstance(data.get("todo"), list):
            data["todo"] = [text(str(t)) for t in data["todo"]]
        return {**event, "text": text(event.get("text") or ""), "data": data}


def _spoken(clip: ClipDetail | None, parts: list[tuple[float, float]] | None = None) -> str:
    """What is said in *clip*, or in those *parts* of it."""
    return " ".join(s.text.strip() for s in clip.segments if parts is None or any(
        s.start_s < end and s.end_s > start for start, end in parts)) if clip else ""
