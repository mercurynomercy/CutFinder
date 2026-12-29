"""CutDirector — constrained tool-calling loop that builds a shot list.

The LLM does the *creative* selection (which A-roll lines form the spine,
which B-roll covers them, how tight the rhythm is). Everything that must be
correct — duration arithmetic, in/out clamping, the vision-call budget, the
round cap — is deterministic Python here, so a flaky local function-caller
can't produce a broken or runaway plan.

Tools the model may call: ``search_footage``, ``get_clip_detail``,
``inspect_broll`` (budgeted), and ``emit_plan`` to finalize. The director
never lets the model do the timeline math: it recomputes ``total_s`` and the
target check itself.
"""

from __future__ import annotations

import itertools
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable, Collection
from typing import Any

from ..adapters._reasoning import ReasoningEffortRejected
from ..domain.models import (
    ChatMessage,
    ClipDetail,
    CutEvent,
    CutPlan,
    DayNote,
    FailedDay,
    PendingClarification,
    RoughCutRequest,
    Shot,
)
from ..localdate import local_day, local_stamp
from ..ports.cutplan import BrollInspector, FootageRetriever, LLMAgentClient, TruncatedReply
from .cover import place_covers
from .habits import habits_note
from .prompts import (
    CRITIC_STYLE_HEADER,
    CRITIC_SYSTEM_PROMPT_EN,
    CRITIC_SYSTEM_PROMPT_OTHER_EN,
    CRITIC_SYSTEM_PROMPT_OTHER_ZH,
    CRITIC_SYSTEM_PROMPT_TALKING_EN,
    CRITIC_SYSTEM_PROMPT_TALKING_ZH,
    CRITIC_SYSTEM_PROMPT_ZH,
    DAY_TOOLS,
    DIRECTOR_PROMPT_EN,
    DIRECTOR_PROMPT_ZH,
    TOOLS,
    TYPE_PROMPTS_EN,
    TYPE_PROMPTS_ZH,
    message,
)
from .review import keep_unmentioned, scope_of

logger = logging.getLogger(__name__)

# Chars-per-token used only when the server can't count tokens (e.g. offline):
# a conservative estimate for this mixed Chinese-prose + ASCII-metadata catalog,
# so the token budget still maps to a sane character cap as a fallback.
_FALLBACK_CHARS_PER_TOKEN = 1.8


Emit = Callable[..., None]
"""``emit(text, kind="step", day="", *, live=True, **data)`` — report one step.

*text* feeds the live progress line (unless ``live=False``); the whole step,
with *kind*, *day* and *data*, is also handed to ``on_event`` so the turn's
trace can be persisted.
"""


def _emitter(
    on_progress: Callable[[str], None] | None, on_event: Callable[[CutEvent], object] | None,
) -> Emit:
    def emit(text: str, kind: str = "step", day: str = "", *, live: bool = True, **data: Any) -> None:
        if live and text and on_progress is not None:
            on_progress(text)
        if on_event is not None:
            on_event(CutEvent(kind=kind, day=day, text=text, data=data))
    return emit


def _day_note(args: dict[str, Any]) -> DayNote:
    """The note + todo the model sent with a day's shots (date filled in later)."""
    raw = args.get("todo")
    todo = [str(t).strip() for t in raw if str(t).strip()] if isinstance(raw, list) else []
    settled = args.get("resolved")
    resolved = [n for n in map(_as_int, settled) if n is not None] if isinstance(settled, list) else []
    return DayNote(date="", text=str(args.get("note") or "").strip(), todo=todo, resolved=resolved)


def _still_open(old: DayNote | None, new: DayNote | str) -> DayNote | str:
    """*new* with the reminders of *old* that the redo did not say it settled."""
    if old is None or not isinstance(new, DayNote):
        return new
    left = [t for i, t in enumerate(old.todo, 1) if i not in new.resolved and t not in new.todo]
    return new.model_copy(update={"todo": [*left, *new.todo]})


def _set_note(
    notes: dict[str, DayNote], day: str, note: DayNote | str, *, revised: bool = False,
) -> DayNote | None:
    """Make *note* the day's only note (an empty one just clears it).

    Called whenever a day is regenerated, so a superseded version's note can't
    linger. Returns the note it replaced, if any.
    """
    old = notes.pop(day, None)
    if isinstance(note, DayNote) and (note.text or note.todo):
        notes[day] = note.model_copy(update={"date": day, "revised": revised})
    return old


def _current_notes(
    notes: dict[str, DayNote], merged: dict[str, list[dict[str, Any]]],
) -> list[DayNote]:
    """Notes for the days still in the plan, in date order."""
    return [notes[d] for d in sorted(notes) if d in merged]


def _load_notes(raw: Any) -> dict[str, DayNote]:
    """Notes from a paused turn's resume_state. Turns paused before per-day notes
    stored bare strings with no date; those are dropped."""
    out: dict[str, DayNote] = {}
    for item in raw or []:
        if isinstance(item, dict):
            n = DayNote(**item)
            out[n.date] = n
    return out


@dataclass
class CutDirectorResult:
    """Outcome of one turn: the assistant's reply plus the (maybe new) plan."""

    assistant_text: str
    plan: CutPlan | None
    pending: PendingClarification | None = None

# Rounds in a row without anything new after which an unlimited day is ended.
_STALE_ROUNDS = 3


class CutDirector:
    """Run the bounded tool-calling loop for one conversation turn."""

    def __init__(
        self,
        llm: LLMAgentClient,
        retriever: FootageRetriever,
        inspector: BrollInspector | None = None,
        *,
        mode: str = "agent",
        max_tool_rounds: int = 0,          # 0 = unlimited
        vision_budget: int = 0,            # 0 = unlimited
        critic_enabled: bool = False,
        lean_token_budget: int = 0,        # 0 = unlimited
        staged_token_budget: int = 0,      # 0 = unlimited
        ui_language: str = "zh",
        habits: Callable[[], list[str]] = list,
    ) -> None:
        self._llm = llm
        self._retriever = retriever
        self._inspector = inspector
        self._mode = mode
        self._max_tool_rounds = max(0, max_tool_rounds)
        self._vision_budget = max(0, vision_budget)
        self._critic_enabled = critic_enabled
        self._lean_token_budget = lean_token_budget
        self._staged_token_budget = staged_token_budget
        self._ui_language = ui_language
        self._habits = habits

    def _t(self, key: str, **kw: Any) -> str:
        """Look up a bilingual message for the current UI language."""
        return message(key, self._ui_language, **kw)

    def _type_prompt(self, request: RoughCutRequest) -> str:
        """The cutting style for the request's video type."""
        table = TYPE_PROMPTS_EN if self._ui_language == "en" else TYPE_PROMPTS_ZH
        description = request.type_description.strip() or self._t("description_fallback")
        return table[request.video_type or "vlog"].replace("{description}", description)

    def _critic_system_prompt(self, request: RoughCutRequest) -> str:
        """Critic prompt for the video type, followed by that type's cutting style."""
        en = self._ui_language == "en"
        base = {
            "talking": (CRITIC_SYSTEM_PROMPT_TALKING_ZH, CRITIC_SYSTEM_PROMPT_TALKING_EN),
            "other": (CRITIC_SYSTEM_PROMPT_OTHER_ZH, CRITIC_SYSTEM_PROMPT_OTHER_EN),
        }.get(request.video_type or "", (CRITIC_SYSTEM_PROMPT_ZH, CRITIC_SYSTEM_PROMPT_EN))[en]
        header = CRITIC_STYLE_HEADER["en" if en else "zh"]
        return f"{base}\n\n{header}{self._type_prompt(request)}{habits_note(self._habits(), self._ui_language)}"

    def _footage(self, request: RoughCutRequest) -> list[Any]:
        """The clips this request may cut from: date scope, then video type."""
        clips = self._retriever.search_footage(
            date_from=request.date_from, date_to=request.date_to,
        )
        if request.dates:
            clips = [b for b in clips if local_day(b.capture_time) in request.dates]
        if _is_talking(request) and not request.include_broll:
            clips = [b for b in clips if b.roll == "a"]
        return list(clips)

    # ── staged generation (primary path; reliable on local models) ──

    def generate(
        self,
        request: RoughCutRequest,
        history: list[ChatMessage],
        user_text: str,
        *,
        prior_plan: CutPlan | None = None,
        on_progress: Callable[[str], None] | None = None,
        on_partial: Callable[[CutPlan], None] | None = None,
        on_day: Callable[[int, int], None] | None = None,
        on_event: Callable[[CutEvent], object] | None = None,
    ) -> CutDirectorResult:
        """Deterministic retrieval + one LLM call **per shooting date** → shot list.

        A single call for a whole multi-day 15–20 min plan overwhelms local
        models (they run away generating tens of thousands of tokens and never
        return parseable JSON). Generating one focused shot list per shooting
        date keeps each completion small and reliable, and is exactly the
        date-chaptered structure the UI wants.

        *on_progress* receives a human-readable status string as each day /
        clip is worked; *on_partial* receives the cumulative plan after each day
        finishes (so the UI can show completed dates while the rest generate).
        *on_event* receives every step as a :class:`CutEvent` (the persisted trace).
        """
        from collections import defaultdict

        progress = _emitter(on_progress, on_event)
        partial = on_partial or (lambda _p: None)
        day_cb = on_day or (lambda _i, _n: None)

        progress(self._t("searching_footage"))
        clips = self._footage(request)
        if not clips:
            talking_only = _is_talking(request) and not request.include_broll
            key = "no_speech_in_range" if talking_only else "no_footage_in_range"
            return CutDirectorResult(self._t(key), None)

        groups: dict[str, list[Any]] = defaultdict(list)
        no_date = self._t("no_date")
        for b in clips:
            # Local shooting day, matching the gallery + library folders — the
            # raw UTC prefix would split a day at local midnight (see localdate).
            day = local_day(getattr(b, "capture_time", None)) or no_date
            groups[day].append(b)
        # Sort each day's clips by capture time so the context — and therefore the
        # shot order the model produces — follows the real shooting timeline.
        for day_clips in groups.values():
            day_clips.sort(key=lambda b: (getattr(b, "capture_time", None) or ""))
        dates = sorted(groups)
        progress(self._t("found_clips_days", n=len(clips), days=len(dates)))

        cache: dict[int, ClipDetail] = {}
        per_day = self._per_day_target(request, len(dates))
        vision_used = 0  # inspect_broll budget shared across all days this turn

        # A plan is a dict keyed by chapter (= shooting date). Seed it from any
        # prior plan so a refine turn that regenerates only the dates in its
        # (possibly narrowed) range **merges** them over the existing timeline
        # instead of replacing the whole thing (task 28 Part A). flatten() then
        # re-orders by date so the merged plan stays a clean timeline.
        merged: dict[str, list[dict[str, Any]]] = self._seed_merged(prior_plan, no_date, request)

        # One current note per date, seeded from the prior plan like *merged*.
        notes = {n.date: n for n in prior_plan.day_notes} if prior_plan is not None else {}
        n_days = len(dates)
        failed = _seed_failed(prior_plan)
        pending, vision_used = self._run_remaining_days(
            request, history, user_text, dates, groups, per_day, cache, merged, vision_used, notes,
            failed,
            start_idx=1, n_days=n_days, progress=progress, partial=partial, day_cb=day_cb,
        )
        if pending is not None:
            return CutDirectorResult(pending.question, None, pending=pending)

        # Part B (task 28): an optional one-round critic over the assembled plan,
        # re-doing the dates it flags through the same per-day merge mechanism.
        if self._critic_enabled:
            vision_used = self._apply_critic(
                request, history, user_text, merged, groups, per_day, cache,
                vision_used, notes, progress, partial,
            )

        return self._final_result(request, merged, failed, notes, cache)

    def resume_day(
        self,
        request: RoughCutRequest,
        resume_state: dict[str, Any],
        answer_text: str,
        *,
        prior_plan: CutPlan | None = None,
        on_progress: Callable[[str], None] | None = None,
        on_partial: Callable[[CutPlan], None] | None = None,
        on_day: Callable[[int, int], None] | None = None,
        on_event: Callable[[CutEvent], object] | None = None,
    ) -> CutDirectorResult:
        """Continue a turn paused by ``ask_user`` mid-day, then finish the turn.

        *resume_state* is the dict captured in :meth:`_day_tool_loop` when the
        day paused (see Task 10), plus the turn-level bookkeeping
        :meth:`_run_remaining_days` adds on top (``remaining_dates``,
        ``day_idx``, ``n_days``, ``vision_used``, ``notes``, ``per_day``).
        *prior_plan* seeds already-completed earlier days exactly like a
        refine turn does in :meth:`generate` — the paused day's own earlier
        days were already checkpointed via ``on_partial`` before the pause,
        so they don't need to travel through *resume_state* too.
        """
        progress = _emitter(on_progress, on_event)
        partial = on_partial or (lambda _p: None)
        day_cb = on_day or (lambda _i, _n: None)
        no_date = self._t("no_date")

        day = str(resume_state["day"])
        messages: list[dict[str, Any]] = list(resume_state["messages"])
        messages.append({
            "role": "tool",
            "tool_call_id": resume_state["tool_call_id"],
            "content": answer_text,
        })
        cache: dict[int, ClipDetail] = {}
        vision_used = int(resume_state["vision_used"])
        notes = _load_notes(resume_state.get("notes"))
        n_days = int(resume_state["n_days"])
        day_idx = int(resume_state["day_idx"])
        per_day_raw = resume_state.get("per_day")
        per_day = (float(per_day_raw[0]), float(per_day_raw[1])) if per_day_raw else None
        findings = {int(k): v for k, v in resume_state.get("findings", {}).items()}
        seen = {tuple(pair) for pair in resume_state.get("seen", [])}

        resumed_history = [ChatMessage(**m) for m in resume_state.get("history", [])]
        resumed_user_text = str(resume_state.get("user_text") or "")

        day_cb(day_idx, n_days)
        day_shots, day_note, vision_used, findings, pending = self._day_tool_loop(
            messages, cache, vision_used, findings, seen,
            bool(resume_state.get("nudged")), bool(resume_state.get("prose_nudged")),
            int(resume_state["round_i"]) + 1, day,
            self._day_step(progress, day_idx, n_days, day),
        )

        merged = self._seed_merged(prior_plan, no_date, request)
        if pending is not None:
            pending = pending.model_copy(update={"resume_state": {
                **pending.resume_state,
                "remaining_dates": list(resume_state.get("remaining_dates", [])),
                "day_idx": day_idx,
                "n_days": n_days,
                "vision_used": vision_used,
                "notes": [n.model_dump() for n in notes.values()],
                "per_day": list(per_day) if per_day else None,
                "history": resume_state.get("history", []),
                "user_text": resumed_user_text,
            }})
            return CutDirectorResult(pending.question, None, pending=pending)

        failed = _seed_failed(prior_plan)
        # Fetch the day's own clip pool up front (also needed by the fallback
        # below) so shots can be validated against it — a hallucinated
        # clip_id from another shooting date must not leak into this day's
        # chapter (see _normalize_day).
        resumed_day_clips = [
            b for b in self._footage(request)
            if (local_day(getattr(b, "capture_time", None)) or no_date) == day
        ]
        resumed_day_clips.sort(key=lambda b: (getattr(b, "capture_time", None) or ""))
        day_dicts = self._normalize_day(day_shots, day, resumed_day_clips, request)
        if not day_dicts:
            # The resumed day's tool loop didn't converge to emit_plan (the
            # ask_user-pause case already returned above) — fall back to one
            # staged JSON call for just this day, mirroring _gen_one_day's
            # fallback pattern in generate()/_run_remaining_days.
            if resumed_day_clips:
                full = self._build_context(
                    resumed_day_clips, cache, self._staged_token_budget, include_transcripts=True,
                )
                day_shots, day_note = self._staged_day(
                    request, resumed_history, resumed_user_text, day, full, per_day,
                    findings=findings,
                )
                day_dicts = self._normalize_day(day_shots, day, resumed_day_clips, request)
        if day_dicts:
            merged[day] = day_dicts
            failed.pop(day, None)
            _set_note(notes, day, day_note)
            progress(
                self._t("day_done", idx=day_idx, n=n_days, day=day, shots=len(day_dicts)),
                "day_done", day, shots=len(day_dicts),
            )
        else:
            self._day_failed(
                progress, failed, merged, day, day_idx, n_days, len(resumed_day_clips),
                day_note if day_shots is None and isinstance(day_note, str) else "",
            )
        partial(self._plan_so_far(request, merged, failed, notes, cache))

        remaining = [str(d) for d in resume_state.get("remaining_dates", [])]
        all_groups: dict[str, list[Any]] = {}
        if remaining or self._critic_enabled:
            clips = self._footage(request)
            for b in clips:
                d = local_day(getattr(b, "capture_time", None)) or no_date
                all_groups.setdefault(d, []).append(b)
            for day_clips in all_groups.values():
                day_clips.sort(key=lambda b: (getattr(b, "capture_time", None) or ""))
        if remaining:
            groups = {d: all_groups[d] for d in remaining if d in all_groups}
            for missing in remaining:
                if missing not in groups and missing not in merged:
                    self._mark_failed(failed, missing, 0, "")
            if groups:
                pending2, vision_used = self._run_remaining_days(
                    request, resumed_history, resumed_user_text, list(groups.keys()), groups,
                    per_day, cache, merged, vision_used, notes, failed,
                    start_idx=day_idx + 1, n_days=n_days, progress=progress, partial=partial,
                    day_cb=day_cb,
                )
                if pending2 is not None:
                    return CutDirectorResult(pending2.question, None, pending=pending2)

        # Same optional critic round as generate(), so a turn that paused on
        # ask_user still gets reviewed once it finishes.
        if self._critic_enabled:
            vision_used = self._apply_critic(
                request, resumed_history, resumed_user_text, merged, all_groups, per_day,
                cache, vision_used, notes, progress, partial,
            )

        return self._final_result(request, merged, failed, notes, cache)

    def _plan_so_far(
        self, request: RoughCutRequest, merged: dict[str, list[dict[str, Any]]],
        failed: dict[str, str], notes: dict[str, DayNote], cache: dict[int, ClipDetail],
    ) -> CutPlan:
        return self._build_plan(
            {"shots": self._flatten(merged)}, request, cache,
        ).model_copy(update={
            "failed_days": [FailedDay(date=d, reason=failed[d]) for d in sorted(failed)],
            "day_notes": _current_notes(notes, merged),
        })

    def _final_result(
        self, request: RoughCutRequest, merged: dict[str, list[dict[str, Any]]],
        failed: dict[str, str], notes: dict[str, DayNote], cache: dict[int, ClipDetail],
    ) -> CutDirectorResult:
        plan = self._plan_so_far(request, merged, failed, notes, cache)
        if not plan.shots:
            if failed:
                return CutDirectorResult(self._t("generation_failed"), plan)
            return CutDirectorResult(self._t("no_clips_selected"), None)
        text = self._t("shotlist_generated")
        if failed:
            sep = "、" if self._ui_language == "zh" else ", "
            text += self._t("dates_skipped", dates=sep.join(sorted(failed)))
        return CutDirectorResult(text, plan)

    def _day_step(self, progress: Emit, idx: int, n_days: int, day: str) -> Callable[[str], None]:
        """Per-clip step reporter for one day (what the agent is looking at)."""
        def step(detail: str) -> None:
            progress(self._t("day_step", idx=idx, n=n_days, day=day, detail=detail), "step", day, detail=detail)
        return step

    def _day_failed(
        self, progress: Emit, failed: dict[str, str], merged: dict[str, list[dict[str, Any]]],
        day: str, idx: int, n_days: int, clips: int, reason: str,
    ) -> None:
        """A day produced no shots: keep its prior version if any, else mark it failed."""
        if day in merged:
            progress(self._t("day_kept", idx=idx, n=n_days, day=day), "day_failed", day, kept=True)
            return
        self._mark_failed(failed, day, clips, reason)
        progress(
            self._t("day_failed", idx=idx, n=n_days, day=day, reason=failed[day]),
            "day_failed", day, reason=failed[day],
        )

    def _mark_failed(self, failed: dict[str, str], day: str, clips: int, reason: str) -> None:
        failed[day] = reason or self._t("fail_no_shots")
        logger.warning(
            "cutplan: date %s produced no valid shots (%d clips): %s", day, clips, failed[day],
        )

    def _error_reason(self, exc: Exception) -> str:
        if isinstance(exc, TruncatedReply):
            return self._t("fail_truncated")
        return self._t("fail_error", error=str(exc)[:80])

    # ── per-day generation + merge helpers (task 26/28) ──────────────

    def _gen_one_day(
        self,
        request: RoughCutRequest,
        history: list[ChatMessage],
        user_text: str,
        day: str,
        clips: list[Any],
        per_day: tuple[float, float] | None,
        cache: dict[int, ClipDetail],
        vision_used: int,
        *,
        on_step: Callable[[str], None] | None = None,
        on_fallback: Callable[[int], None] | None = None,
    ) -> tuple[list[dict[str, Any]] | None, DayNote | str, int, PendingClarification | None]:
        """Generate one day's shots → (shots, note, vision_used, pending).

        In agent mode runs the scoped tool loop (:meth:`_run_day`) over a **lean**
        catalog and falls back to one structured-JSON call (:meth:`_staged_day`)
        over the **full** catalog when it doesn't converge — *unless* the day
        paused on ``ask_user``, in which case it must NOT fall back (the
        conversation is waiting on the user, not stuck).

        When shots is ``None`` without a pause, the day failed and *note* holds
        the short reason; otherwise it is the model's :class:`DayNote`.
        """
        day_shots: list[dict[str, Any]] | None = None
        day_note: DayNote | str = ""
        findings: dict[int, str] = {}
        pending: PendingClarification | None = None
        if self._mode == "agent":
            lean = self._build_context(
                clips, cache, self._lean_token_budget, include_transcripts=False,
            )
            day_shots, day_note, vision_used, findings, pending = self._run_day(
                request, history, user_text, day, lean, per_day, cache, vision_used,
                on_step=on_step,
            )
        if pending is not None:
            return None, "", vision_used, pending
        if day_shots is None:
            if self._mode == "agent" and on_fallback is not None:
                on_fallback(len(findings))
            full = self._build_context(
                clips, cache, self._staged_token_budget, include_transcripts=True,
            )
            day_shots, day_note = self._staged_day(
                request, history, user_text, day, full, per_day, findings=findings,
            )
        return day_shots, day_note, vision_used, None

    def _normalize_day(
        self, day_shots: list[dict[str, Any]] | None, day: str, clips: list[Any],
        request: RoughCutRequest,
    ) -> list[dict[str, Any]]:
        """Keep the dict shots for *day*, forcing chapter to the shooting date
        (口播 keeps the model's topic chapter instead).

        Drops any shot whose ``clip_id`` isn't among *clips* (the day's own
        retrieved clips) — a hallucinated id from another shooting date would
        otherwise get its footage forced under this day's chapter label.
        In ``strict`` timeline order, A-roll is then re-sorted by capture time.
        """
        by_id = {b.clip_id: b for b in clips}
        out: list[dict[str, Any]] = []
        topic = day
        for item in day_shots or []:
            if isinstance(item, dict) and _as_int(item.get("clip_id")) in by_id:
                if _is_talking(request):
                    topic = str(item.get("chapter") or "").strip() or topic
                    item["chapter"] = topic
                else:
                    item["chapter"] = day
                out.append(item)
        if _order(request) == "strict":
            out = _sort_a_roll_by_capture(out, by_id)
        return out

    def _run_remaining_days(
        self,
        request: RoughCutRequest,
        history: list[ChatMessage],
        user_text: str,
        dates: list[str],
        groups: dict[str, list[Any]],
        per_day: tuple[float, float] | None,
        cache: dict[int, ClipDetail],
        merged: dict[str, list[dict[str, Any]]],
        vision_used: int,
        notes: dict[str, DayNote],
        failed: dict[str, str],
        *,
        start_idx: int,
        n_days: int,
        progress: Emit,
        partial: Callable[[CutPlan], None],
        day_cb: Callable[[int, int], None],
    ) -> tuple[PendingClarification | None, int]:
        """Generate ``dates``, merging each day's shots into *merged*/*notes* in place.

        *start_idx* is the 1-based progress index of ``dates[0]`` (so a resumed
        turn's remaining dates keep counting from where the paused day left
        off, not from 1). Returns ``(pending, vision_used)``: ``pending`` is set
        if a day paused on ask_user. *failed* (date → reason) is updated in place.
        """
        for offset, day in enumerate(dates):
            idx = start_idx + offset
            day_cb(idx, n_days)
            progress(
                self._t("generating_day", idx=idx, n=n_days, day=day, clips=len(groups[day])),
                "day_start", day, idx=idx, n=n_days, clips=len(groups[day]),
            )
            day_step = self._day_step(progress, idx, n_days, day)

            def on_fallback(n: int = 0, _i: int = idx, _d: str = day) -> None:
                extra = self._t("inspected_carry", n=n) if n else ""
                progress(
                    self._t("day_fallback", idx=_i, n=n_days, day=_d, extra=extra),
                    "fallback", _d, inspected=n,
                )

            day_shots, day_note, vision_used, pending = self._gen_one_day(
                request, history, user_text, day, groups[day], per_day, cache, vision_used,
                on_step=day_step, on_fallback=on_fallback,
            )
            if pending is not None:
                pending = pending.model_copy(update={"resume_state": {
                    **pending.resume_state,
                    "remaining_dates": dates[offset + 1:],
                    "day_idx": idx,
                    "n_days": n_days,
                    "vision_used": vision_used,
                    "notes": [n.model_dump() for n in notes.values()],
                    "per_day": list(per_day) if per_day is not None else None,
                    # So a resumed turn's remaining dates see the same history/
                    # user_text the paused day itself was generated with —
                    # resume_day (Task 11) must not silently drop these.
                    "history": [m.model_dump() for m in history],
                    "user_text": user_text,
                }})
                return pending, vision_used
            day_dicts = self._normalize_day(day_shots, day, groups[day], request)
            if not day_dicts:
                # No fresh shots this turn. Keep the prior version of the day if we
                # have one — refine must not drop unrelated dates; only report a
                # date as "skipped" when there was nothing to fall back on.
                kept = day in merged
                self._day_failed(
                    progress, failed, merged, day, idx, n_days, len(groups[day]),
                    day_note if day_shots is None and isinstance(day_note, str) else "",
                )
                if not kept:
                    partial(self._plan_so_far(request, merged, failed, notes, cache))
                continue
            merged[day] = day_dicts  # success → overwrite just this day
            failed.pop(day, None)
            _set_note(notes, day, day_note)
            # Surface completed dates immediately: emit the cumulative plan so the
            # UI can render finished days while the remaining ones generate.
            progress(
                self._t("day_done", idx=idx, n=n_days, day=day, shots=len(day_dicts)),
                "day_done", day, shots=len(day_dicts),
            )
            partial(self._plan_so_far(request, merged, failed, notes, cache))
        return None, vision_used

    @staticmethod
    def _salvage_plan(content: str | None) -> list[dict[str, Any]] | None:
        """Recover a shot list from a prose reply that embeds plan JSON, else None.

        Lets the agent loop accept a day when the model "answered directly" with
        a ``{"shots": [...]}`` body instead of wrapping it in an emit_plan call.
        """
        from ..adapters._jsonparse import parse_json_object

        data = parse_json_object(content) if content else None
        if not isinstance(data, dict) or not isinstance(data.get("shots"), list):
            return None
        shots = [s for s in data["shots"] if isinstance(s, dict)]
        return shots or None

    @staticmethod
    def _flatten(merged: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
        """Concatenate per-date shot dicts in shooting-date order."""
        out: list[dict[str, Any]] = []
        for day in sorted(merged):
            out.extend(merged[day])
        return out

    def _seed_merged(
        self, prior_plan: CutPlan | None, no_date: str, request: RoughCutRequest,
    ) -> dict[str, list[dict[str, Any]]]:
        """Seed the day→shots merge dict from a prior plan (refine / resume base)."""
        merged: dict[str, list[dict[str, Any]]] = {}
        if prior_plan is not None:
            speech_only = _is_talking(request) and not request.include_broll
            for shot in prior_plan.shots:
                if speech_only and shot.roll != "a":
                    continue
                # 口播 chapters are topics, so only the date can key the day.
                if prior_plan.video_type == "talking":
                    key = shot.clip_date or no_date
                else:
                    key = shot.chapter or shot.clip_date or no_date
                merged.setdefault(key, []).append(self._shot_to_dict(shot))
        return merged

    @staticmethod
    def _shot_to_dict(shot: Shot) -> dict[str, Any]:
        """Turn a stored Shot back into the dict shape :meth:`_build_plan` reads."""
        return {
            "clip_id": shot.clip_id,
            "roll": shot.roll,
            "in_s": shot.in_s,
            "out_s": shot.out_s,
            "content": shot.content,
            "rationale": shot.rationale,
            "chapter": shot.chapter,
            "placement": shot.placement,
            "cover_at_s": shot.cover_at_s,
        }

    # ── critic pass (task 28 Part B) ─────────────────────────────────

    def _apply_critic(
        self,
        request: RoughCutRequest,
        history: list[ChatMessage],
        user_text: str,
        merged: dict[str, list[dict[str, Any]]],
        groups: dict[str, list[Any]],
        per_day: tuple[float, float] | None,
        cache: dict[int, ClipDetail],
        vision_used: int,
        notes: dict[str, DayNote],
        progress: Emit,
        partial: Callable[[CutPlan], None],
    ) -> int:
        """One critic round: re-do the dates it flags, merged in place.

        Best-effort — a review without a result leaves the plan untouched, and
        the trace says so. Returns the updated vision budget.
        """
        progress(self._t("reviewing_cut"), "review")
        # Only act on dates we still have footage (and a chapter) for.
        found = self._critique(merged, request, cache, merged.keys() & groups.keys(), progress)
        by_day: dict[str, list[dict[str, Any]]] = {}
        for rev in found or []:
            by_day.setdefault(rev["date"], []).append(rev)
        # All remarks on a day go into one redo: their rows count the same list.
        for day, revisions in by_day.items():
            remarks = []
            reviewed = merged[day]
            rows = [_as_int(s.get("clip_id")) for s in reviewed]
            spans = [[_as_float(s.get("in_s"), 0.0), _as_float(s.get("out_s"), 0.0)] for s in reviewed]
            for rev in revisions:
                issue = str(rev.get("issue") or "")
                action = str(rev.get("action") or "")
                text = self._t("critic_issue", day=day, issue=issue or "—", action=action or "—")
                progress(text, "critic_issue", day, issue=issue, action=action, rows=rows, spans=spans)
                remarks.append(text)
            progress(self._t("redoing_per_critic", day=day), "critic_redo", day)
            crit_text = self._t(
                "critic_feedback", user_text=user_text, day=day, remarks="\n".join(remarks), shots=_numbered(reviewed),
            )
            open_todo = notes[day].todo if day in notes else []
            if open_todo:
                crit_text += self._t(
                    "critic_reminders", todo="\n".join(f"{i}. {t}" for i, t in enumerate(open_todo, 1)),
                )
            day_shots, day_note, vision_used, _pending = self._gen_one_day(
                request, history, crit_text, day, groups[day], per_day, cache, vision_used,
            )
            # Critic-triggered redos never pause on ask_user (out of scope per
            # design). A day that would have paused is simply treated like a
            # failed redo: keep the original day's plan, since `day_shots` is
            # None either way.
            day_dicts = self._normalize_day(day_shots, day, groups[day], request)
            kept = day_dicts and keep_unmentioned(
                reviewed, day_dicts, scope_of(revisions, len(reviewed)), {b.clip_id: b.roll for b in groups[day]},
            )
            if not kept:
                progress(self._t("critic_redo_failed", day=day), "critic_done", day, ok=False)
                continue  # redo failed → keep the original day
            merged[day] = self._normalize_day(kept, day, groups[day], request)
            old = _set_note(notes, day, _still_open(notes.get(day), day_note), revised=True)
            if old is not None:
                # The superseded note stays in the trace as history, not in the plan.
                progress(old.text, "note_replaced", day, live=False, todo=list(old.todo))
            progress(
                self._t("critic_redo_done", day=day, shots=len(merged[day])),
                "critic_done", day, ok=True, shots=len(merged[day]),
            )
            partial(self._build_plan(
                {"shots": self._flatten(merged)}, request, cache,
            ).model_copy(update={"day_notes": _current_notes(notes, merged)}))
        if found is None:
            progress(self._t("review_no_result"), "review_failed")
        elif not found:
            progress(self._t("review_no_issues"), "review_ok")
        return vision_used

    def _critique(
        self, merged: dict[str, list[dict[str, Any]]], request: RoughCutRequest, cache: dict[int, ClipDetail],
        days: Collection[str], progress: Emit,
    ) -> list[dict[str, Any]] | None:
        """Ask the text model to flag subjective issues of *days*; ``[]`` only when it says there are none.

        A reply without a result is asked for once more; ``None`` when there still is none.
        """
        from ..adapters._jsonparse import parse_json_object

        messages = [
            {"role": "system", "content": self._critic_system_prompt(request)},
            {"role": "user", "content": self._plan_digest(merged, request, cache)},
        ]
        for again in (False, True):
            if again:
                progress(self._t("reviewing_again"), "review")
            try:
                raw = self._llm.complete(messages)
            except Exception:  # noqa: BLE001 — the critic is best-effort; keep the plan
                logger.warning("cutplan: critic review failed", exc_info=True)
                return None                  # the client has retried already
            revisions = (parse_json_object(raw) or {}).get("revisions")
            if isinstance(revisions, list):
                usable = [r for r in revisions if isinstance(r, dict) and r.get("date") in days]
                if usable or not revisions:
                    return usable
            logger.warning("cutplan: critic reply without a result (%d characters): %.500s", len(raw or ""), raw)
        return None

    def _plan_digest(
        self, merged: dict[str, list[dict[str, Any]]], request: RoughCutRequest, cache: dict[int, ClipDetail],
    ) -> str:
        """Compact per-date shot summary the critic reviews."""
        lines = [self._t("digest_header")]
        for day in sorted(merged):
            lines.append(self._t("digest_day", day=day))
            for i, s in enumerate(merged[day], 1):
                start, end = _as_float(s.get("in_s"), 0.0), _as_float(s.get("out_s"), 0.0)
                roll = str(s.get("roll") or "")
                content = str(s.get("content") or "").replace("\n", " ")
                mark = self._t("digest_cover") if s.get("placement") == "cover" else ""
                before = _continued(merged[day], i - 1)
                if before is not None:
                    mark += self._t("digest_same_take", row=before + 1)
                name = Path(self._label(_as_int(s.get("clip_id")), cache)).stem
                lines.append(
                    f"  #{i} {name} {round(start, 1):g}–{round(end, 1):g}s {roll}-roll {end - start:.0f}s {mark}{content}"
                )
        suffix = {"talking": "_talking", "other": "_other"}.get(request.video_type or "", "")
        lines.append(self._t(f"digest_footer{suffix}"))
        return "\n".join(lines)

    def _day_messages(
        self,
        request: RoughCutRequest,
        history: list[ChatMessage],
        user_text: str,
        day: str,
        context: str,
        per_day: tuple[float, float] | None,
        *,
        agent: bool,
    ) -> list[dict[str, Any]]:
        """Build the message list for one day (system + history + day prompt)."""
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._staged_system_prompt(request)},
        ]
        for m in history:
            if m.role in ("user", "assistant") and m.content:
                messages.append({"role": m.role, "content": m.content})
        messages.append({
            "role": "user",
            "content": self._day_user_prompt(
                user_text, day, context, per_day, agent=agent, request=request,
            ),
        })
        return messages

    def _staged_day(
        self,
        request: RoughCutRequest,
        history: list[ChatMessage],
        user_text: str,
        day: str,
        context: str,
        per_day: tuple[float, float] | None,
        findings: dict[int, str] | None = None,
    ) -> tuple[list[dict[str, Any]] | None, DayNote | str]:
        """One structured-JSON completion for a day → (shots, note) or (None, reason).

        *findings* (clip_id → B-roll vision description) carries over the agent's
        on-the-spot ``inspect_broll`` look-ups when this runs as a fallback, so
        the staged model judges those B-roll clips from the fresh描述 rather than
        only their stored tags.
        """
        from ..adapters._jsonparse import parse_json_object

        messages = self._day_messages(
            request, history, user_text, day, context, per_day, agent=False,
        )
        if findings:
            block = "\n".join(f"[{cid}] {desc}" for cid, desc in findings.items())
            messages.append({
                "role": "system",
                "content": self._t("inspected_findings_header") + block,
            })
        try:
            raw = self._llm.complete(messages)
        except ReasoningEffortRejected:
            raise
        except Exception as exc:  # noqa: BLE001 — one day's error must not abort the turn
            logger.warning("cutplan: generation failed for %s", day, exc_info=True)
            return None, self._error_reason(exc)
        if not (raw or "").strip():
            return None, self._t("fail_empty")
        data = parse_json_object(raw)
        if not isinstance(data, dict) or not isinstance(data.get("shots"), list):
            return None, self._t("fail_unparseable")
        shots = [s for s in data["shots"] if isinstance(s, dict)]
        return shots, _day_note(data)

    def _run_day(
        self,
        request: RoughCutRequest,
        history: list[ChatMessage],
        user_text: str,
        day: str,
        context: str,
        per_day: tuple[float, float] | None,
        cache: dict[int, ClipDetail],
        vision_used: int,
        *,
        on_step: Callable[[str], None] | None = None,
    ) -> tuple[list[dict[str, Any]] | None, DayNote | str, int, dict[int, str], PendingClarification | None]:
        """Scoped tool loop for one day → (shots, note, vision_used, findings, pending).

        Returns shots ``None`` when the model doesn't converge to emit_plan
        within the round cap (or replies in prose); the caller then falls back
        to :meth:`_staged_day` for this day — *unless* ``pending`` is set, in
        which case the day genuinely paused on ``ask_user`` and must NOT fall
        back (see :meth:`_gen_one_day`).

        *on_step* (if given) receives a short status string each time the worker
        looks at a clip, so the UI can show what it is doing right now.
        """
        step_cb = on_step or (lambda _s: None)
        messages = self._day_messages(
            request, history, user_text, day, context, per_day, agent=True,
        )
        return self._day_tool_loop(
            messages, cache, vision_used, {}, set(), False, False, 0, day, step_cb,
        )

    def _day_tool_loop(
        self,
        messages: list[dict[str, Any]],
        cache: dict[int, ClipDetail],
        vision_used: int,
        findings: dict[int, str],
        seen: set[tuple[str, str]],
        nudged: bool,
        prose_nudged: bool,
        start_round: int,
        day: str,
        step_cb: Callable[[str], None],
    ) -> tuple[list[dict[str, Any]] | None, DayNote | str, int, dict[int, str], PendingClarification | None]:
        """The per-day tool-call round loop, resumable from *start_round*.

        Extracted from :meth:`_run_day` so :meth:`resume_day` can re-enter it
        mid-conversation with deserialized state after an ``ask_user`` pause.
        """
        cap = self._max_tool_rounds
        stale = 0      # rounds in a row that brought nothing new
        for round_i in range(start_round, cap) if cap else itertools.count(start_round):
            learned = False
            try:
                step = self._llm.run(messages, DAY_TOOLS)
            except ReasoningEffortRejected:
                raise  # every day would fail the same way
            except Exception as exc:  # noqa: BLE001 — one day's agent error must not abort the turn
                # e.g. the server rejected a truncated emit_plan. Treat it as
                # non-convergence so the caller falls back to staged JSON for
                # this day and the remaining dates still get generated.
                self._fell_back(day, self._error_reason(exc), step_cb, exc_info=True)
                return None, "", vision_used, findings, None
            if not step.tool_calls:
                # Model replied in prose instead of calling a tool. Don't bail on
                # the first one (that's why busy days never used tools): (1) if
                # the prose already carries a usable shot list — the model just
                # "answered directly" — take it; (2) otherwise nudge it once to
                # use the tools and retry; only then fall back to staged.
                salvaged = self._salvage_plan(step.content)
                if salvaged is not None:
                    step_cb(self._t("accepted_text_shotlist"))
                    return salvaged, "", vision_used, findings, None
                # Surface the prose so these no-tool rounds aren't invisible —
                # otherwise it looks like the agent bailed right after the first
                # clip, when really it replied in text (here's what it said).
                reply = (step.content or "").strip().replace("\n", " ") or "（空回复）"
                step_cb(self._t("director_replied_text", reply=reply[:60]))
                if prose_nudged:
                    why = "fail_prose" if (step.content or "").strip() else "fail_empty"
                    self._fell_back(day, self._t(why), step_cb)
                    return None, "", vision_used, findings, None
                prose_nudged = True
                messages.append({"role": "assistant", "content": step.content})
                messages.append({
                    "role": "system",
                    "content": self._t("nudge_use_tools_prose"),
                })
                continue

            messages.append({
                "role": "assistant",
                "content": step.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    }
                    for tc in step.tool_calls
                ],
            })

            # Surface the model's own reasoning between tool calls ("what it's
            # thinking"), trimmed — only when it actually wrote something.
            reasoning = (step.content or "").strip().replace("\n", " ")
            if reasoning:
                step_cb(self._t("director_thinking", reasoning=reasoning[:50]))

            emitted: list[dict[str, Any]] | None = None
            note: DayNote | str = ""
            pending: PendingClarification | None = None
            for tc in step.tool_calls:
                if tc.name == "emit_plan":
                    raw_shots = tc.arguments.get("shots")
                    emitted = [s for s in raw_shots if isinstance(s, dict)] if isinstance(raw_shots, list) else []
                    note = _day_note(tc.arguments)
                    self._append_tool_result(messages, tc.id, "Plan accepted.")
                    continue
                if tc.name == "ask_user":
                    question = str(tc.arguments.get("question") or "") or self._t("day_ask_user_fallback")
                    raw_opts = tc.arguments.get("options")
                    options = (
                        [str(o) for o in raw_opts if isinstance(o, (str, int, float))]
                        if isinstance(raw_opts, list) else []
                    )
                    pending = PendingClarification(
                        kind="day_ask_user",
                        question=question,
                        options=options,
                        resume_state={
                            "day": day,
                            "messages": messages,
                            "round_i": round_i,
                            "seen": [list(k) for k in seen],
                            "nudged": nudged,
                            "prose_nudged": prose_nudged,
                            "findings": {str(k): v for k, v in findings.items()},
                            "tool_call_id": tc.id,
                        },
                    )
                    continue
                # Dedup guard: a hallucinating model can repeat the same call;
                # short-circuit identical (tool, args) so it can't burn the round
                # budget / vision budget re-fetching what it already has.
                key = (tc.name, json.dumps(tc.arguments, sort_keys=True, ensure_ascii=False))
                if key in seen:
                    self._append_tool_result(messages, tc.id, self._t("tool_already_called"))
                    continue
                seen.add(key)
                if tc.name == "get_clip_detail":
                    _cid = _as_int(tc.arguments.get("clip_id"))
                    _d = self._fetch_detail(_cid, cache) if _cid is not None else None
                    # get_clip_detail returns transcripts for A-roll but stored visual description/cut points
                    # for B-roll (which has no transcript) — label by roll, not always "transcript".
                    _what = self._t(
                        "detail_label_transcript" if (_d is not None and _d.roll == "a")
                        else "detail_label_visual"
                    )
                    step_cb(self._t("checking_clip", label=self._label(_cid, cache), what=_what))
                    self._append_tool_result(
                        messages, tc.id, self._do_detail(tc.arguments, cache),
                    )
                    learned = learned or _d is not None
                elif tc.name == "inspect_broll":
                    step_cb(self._t(
                        "inspecting_clip", label=self._label(_as_int(tc.arguments.get("clip_id")), cache),
                    ))
                    text, used = self._do_inspect(tc.arguments, vision_used)
                    # vision_used only increments on a real look (not an error/
                    # budget-exhausted string) — use that as the success signal to
                    # record the description for a possible staged fallback.
                    cid = _as_int(tc.arguments.get("clip_id"))
                    if used > vision_used and cid is not None:
                        findings[cid] = text
                        learned = True
                    vision_used = used
                    self._append_tool_result(messages, tc.id, text)
                else:
                    self._append_tool_result(messages, tc.id, f"Unknown tool: {tc.name}")

            if pending is not None:
                return None, "", vision_used, findings, pending

            if emitted:
                return emitted, note, vision_used, findings, None
            if emitted is not None:          # e.g. the arguments could not be read
                self._fell_back(day, self._t("fail_no_shots"), step_cb)
                return None, "", vision_used, findings, None

            # Past the halfway point without a plan → push the model to commit
            # (local tool-callers otherwise keep exploring until the round cap).
            # Without a cap, push once it only repeats itself, then give up.
            stale = 0 if learned else stale + 1
            if not cap and nudged and stale >= _STALE_ROUNDS:
                break
            if not nudged and (round_i + 1 >= cap // 2 if cap else stale):
                nudged = True
                messages.append({
                    "role": "system",
                    "content": self._t("nudge_emit_now_day"),
                })

        self._fell_back(day, self._t("fail_rounds"), step_cb)
        return None, "", vision_used, findings, None

    def _fell_back(
        self, day: str, reason: str, step_cb: Callable[[str], None], *, exc_info: bool = False,
    ) -> None:
        logger.warning("cutplan: tool loop fell back for %s: %s", day, reason, exc_info=exc_info)
        step_cb(self._t("loop_fell_back", reason=reason))

    @staticmethod
    def _per_day_target(
        request: RoughCutRequest, n_days: int,
    ) -> tuple[float, float] | None:
        """Split the overall target duration evenly across shooting dates."""
        if request.target_min_s is None or request.target_max_s is None or n_days <= 0:
            return None
        return request.target_min_s / n_days, request.target_max_s / n_days

    def _day_user_prompt(
        self, user_text: str, day: str, context: str, per_day: tuple[float, float] | None,
        *, agent: bool = False, request: RoughCutRequest,
    ) -> str:
        talking = _is_talking(request)
        suffix = "_talking" if talking else ""
        if per_day is not None:
            budget = self._t("day_budget", lo=per_day[0] / 60, hi=per_day[1] / 60)
        else:
            budget = ""
        head = self._t(
            f"day_prompt_head{suffix}", user_text=user_text, day=day, budget=budget, context=context,
        )
        if _order(request) == "topic":
            head += self._t("order_free")
        else:
            head += self._t("order_strict_talking" if talking and not request.include_broll else "order_strict")
        if agent:
            return head + self._t("day_prompt_agent_tail")
        return head + self._t(f"day_prompt_json_tail{suffix}")

    def _build_context(
        self, clips: list[Any], cache: dict[int, ClipDetail], token_budget: int = 0,
        *, include_transcripts: bool = True,
    ) -> str:
        """Compact text catalog of candidate clips, capped by real token count
        when *token_budget* is not 0.


        *include_transcripts* — when True (staged mode) each A-roll clip's timed
        transcript segments are inlined, since the staged path has no tools to
        fetch them. In **agent** mode it's False: the catalog stays lean (one
        line per clip, plus an `[has transcript]` marker) so all clips fit even on a busy
        day, and the agent reads transcripts on demand via ``get_clip_detail`` — a huge

        truncated prompt was the reason it bailed to prose on big days.

        The catalog is built in full, then bounded by *token_budget*: we ask the
        server (``count_tokens``) for the catalog's exact token count — the same
        tokenizer the model serves with — and only trim when it actually exceeds
        the budget, cutting by the measured chars/token ratio. If counting is

        unavailable, fall back to a character estimate (``_FALLBACK_CHARS_PER_TOKEN``).
        """
        lines: list[str] = []
        for b in clips:
            dur = f"{b.duration_s:.0f}s" if b.duration_s else "?"
            desc = (b.summary or b.description or "").strip().replace("\n", " ")
            tags = ",".join(b.tags)
            # Full timestamp (date + time of day) so the model can order shots by
            # the real shooting timeline within a day.
            when = local_stamp(b.capture_time) or self._t("no_capture_time")
            mark = self._t("has_transcript_mark") if (b.roll == "a" and b.has_transcript) else ""
            head = f"[{b.clip_id}] {when} {b.roll}-roll dur={dur}{mark} {desc} tags={tags}"
            lines.append(head)
            if include_transcripts and b.roll == "a" and b.has_transcript:
                detail = self._fetch_detail(b.clip_id, cache)
                if detail is not None:
                    for s in detail.segments:
                        lines.append(f"   ({s.start_s:.1f}-{s.end_s:.1f}) {s.text}")
        catalog = "\n".join(lines)
        if not token_budget:
            return catalog

        counter = getattr(self._llm, "count_tokens", None)
        n_tok = counter(catalog) if counter is not None else None
        if n_tok is not None and n_tok <= token_budget:
            return catalog
        # Over budget (or counting unavailable) → trim by a chars/token ratio:
        # the real measured one when we have a count, else a conservative default.
        ratio = (len(catalog) / n_tok) if n_tok else _FALLBACK_CHARS_PER_TOKEN
        char_cap = int(token_budget * ratio)
        if len(catalog) <= char_cap:
            return catalog
        kept: list[str] = []
        used = 0
        for line in lines:
            if used > char_cap:
                kept.append("   …(更多素材已省略)")
                break
            kept.append(line)
            used += len(line)
        return "\n".join(kept)

    def _target_text(self, request: RoughCutRequest) -> str:
        if request.target_min_s is None or request.target_max_s is None:
            return ""
        lo, hi = (f"{round(s / 60, 1):g}" for s in (request.target_min_s, request.target_max_s))
        return self._t("target_duration", span=lo if lo == hi else f"{lo}–{hi}")

    def _staged_system_prompt(self, request: RoughCutRequest) -> str:
        common = DIRECTOR_PROMPT_EN if self._ui_language == "en" else DIRECTOR_PROMPT_ZH
        # Plain replace (not str.format): the user's own text may contain braces.
        common = (
            common
            .replace("{aspect}", request.aspect_ratio)
            .replace("{target}", self._target_text(request))
            .replace("{style}", request.style_notes or self._t("style_fallback"))
        )
        return f"{common}\n\n{self._type_prompt(request)}{habits_note(self._habits(), self._ui_language)}"

    # ── public entry (autonomous tool loop; advanced/experimental) ──

    def run(
        self,
        request: RoughCutRequest,
        history: list[ChatMessage],
        user_text: str,
    ) -> CutDirectorResult:
        """Generate / refine a plan for *user_text* given prior *history*."""
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._system_prompt(request)}]
        for m in history:
            if m.role in ("user", "assistant") and m.content:
                messages.append({"role": m.role, "content": m.content})
        messages.append({"role": "user", "content": user_text})

        clip_cache: dict[int, ClipDetail] = {}
        vision_used = 0
        searches = 0          # how many search_footage calls were made

        clips_seen = 0          # max clips any single search returned
        nudged = False          # whether we force-pushed an emit_plan reminder

        last_plan: CutPlan | None = None
        reprompted = False

        cap = self._max_tool_rounds or 24
        for round_i in range(cap):
            step = self._llm.run(messages, TOOLS)

            if not step.tool_calls:
                # Plain assistant reply (no tool use) ends the turn.
                return CutDirectorResult(step.content, last_plan)

            messages.append({
                "role": "assistant",
                "content": step.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    }
                    for tc in step.tool_calls
                ],
            })

            finalize = False
            for tc in step.tool_calls:
                if tc.name == "emit_plan":
                    plan = self._build_plan(tc.arguments, request, clip_cache)
                    last_plan = plan
                    needs_target = (
                        request.target_min_s is not None
                        and request.target_max_s is not None
                    )
                    if plan.within_target or reprompted or not needs_target:
                        finalize = True
                        result = "Plan accepted."
                    else:
                        # One deterministic re-prompt to nudge the duration in.
                        reprompted = True
                        result = self._duration_feedback(plan)
                    self._append_tool_result(messages, tc.id, result)
                elif tc.name == "search_footage":
                    searches += 1
                    text, count = self._do_search(tc.arguments)
                    clips_seen = max(clips_seen, count)
                    self._append_tool_result(messages, tc.id, text)
                elif tc.name == "get_clip_detail":
                    self._append_tool_result(
                        messages, tc.id, self._do_detail(tc.arguments, clip_cache),
                    )
                elif tc.name == "inspect_broll":
                    text, used = self._do_inspect(tc.arguments, vision_used)
                    vision_used = used
                    self._append_tool_result(messages, tc.id, text)
                else:
                    self._append_tool_result(messages, tc.id, f"Unknown tool: {tc.name}")

            if finalize:
                text = step.content or self._t("shotlist_generated")
                return CutDirectorResult(text, last_plan)

            # Convergence push: once we're past the halfway point without a plan,
            # force the model to commit to emit_plan (flaky local tool-callers
            # otherwise keep exploring until the round cap).
            if not nudged and round_i + 1 >= cap // 2:
                nudged = True
                messages.append({
                    "role": "system",
                    "content": self._t("nudge_emit_now_run" if clips_seen > 0 else "nudge_no_footage_run"),
                })

        # Round cap hit — finalize with the best plan we have + a diagnostic note.
        if last_plan is not None:
            note = self._t("returned_draft")
        elif searches > 0 and clips_seen == 0:
            note = self._t("no_footage_round_cap")
        else:
            note = self._t("generation_failed_round_cap")
        return CutDirectorResult(note, last_plan)

    # ── tool dispatch ────────────────────────────────────────────

    def _do_search(self, args: dict[str, Any]) -> tuple[str, int]:
        briefs = self._retriever.search_footage(
            date_from=args.get("date_from"),
            date_to=args.get("date_to"),
            roll=args.get("roll"),
            tags=args.get("tags"),
            query=args.get("query"),
        )
        payload = json.dumps([b.model_dump() for b in briefs], ensure_ascii=False)
        if not briefs:
            # Steer the model away from repeating the same empty search.
            payload += (
                "  // No results: do not repeat the same filters; broaden date/type, or"
                " if there truly is no footage, tell the user to scan and add clips first."
            )
        return payload, len(briefs)

    def _do_detail(self, args: dict[str, Any], cache: dict[int, ClipDetail]) -> str:
        cid = _as_int(args.get("clip_id"))
        if cid is None:
            return "Error: clip_id is required."
        detail = self._fetch_detail(cid, cache)
        if detail is None:
            return f"Error: clip {cid} not found."
        return json.dumps(detail.model_dump(), ensure_ascii=False)

    def _do_inspect(self, args: dict[str, Any], vision_used: int) -> tuple[str, int]:
        if self._inspector is None:
            return ("inspect_broll is unavailable.", vision_used)
        if self._vision_budget and vision_used >= self._vision_budget:
            return (
                f"Vision budget exhausted ({self._vision_budget}); rely on text metadata.",
                vision_used,
            )
        cid = _as_int(args.get("clip_id"))
        if cid is None:
            return ("Error: clip_id is required.", vision_used)
        result = self._inspector.inspect_broll(cid)
        if result is None:
            return (f"Error: could not inspect clip {cid}.", vision_used)
        return (json.dumps(result.model_dump(), ensure_ascii=False), vision_used + 1)

    def _fetch_detail(self, cid: int, cache: dict[int, ClipDetail]) -> ClipDetail | None:
        if cid not in cache:
            detail = self._retriever.get_clip_detail(cid)
            if detail is None:
                return None
            cache[cid] = detail
        return cache[cid]

    def _label(self, cid: int | None, cache: dict[int, ClipDetail]) -> str:
        """Human-friendly clip label (file name) for progress text; falls back to #id."""
        if cid is None:
            return "#?"
        return _clip_label(self._fetch_detail(cid, cache)) or f"clip {cid}"

    # ── plan building (deterministic) ────────────────────────────

    def _build_plan(
        self,
        args: dict[str, Any],
        request: RoughCutRequest,
        cache: dict[int, ClipDetail],
    ) -> CutPlan:
        raw_shots = args.get("shots")
        shots: list[Shot] = []
        chapters: list[str] = []
        details: dict[int, ClipDetail] = {}
        for item in raw_shots or []:
            if not isinstance(item, dict):
                continue
            cid = _as_int(item.get("clip_id"))
            if cid is None:
                continue
            in_s = _as_float(item.get("in_s"), 0.0)
            out_s = _as_float(item.get("out_s"), 0.0)
            detail = self._fetch_detail(cid, cache)
            if detail is not None:
                details[cid] = detail
            # Clamp in/out to the real clip duration so the model can't invent
            # timecodes past the end of the footage.
            if detail is not None and detail.duration_s:
                in_s = max(0.0, min(in_s, detail.duration_s))
                out_s = max(in_s, min(out_s, detail.duration_s))
            else:
                out_s = max(in_s, out_s)
            chapter = str(item.get("chapter") or "")
            if chapter and chapter not in chapters:
                chapters.append(chapter)
            shots.append(Shot(
                clip_id=cid,
                roll=str(detail.roll if detail else (item.get("roll") or "a")),
                in_s=in_s,
                out_s=out_s,
                content=str(item.get("content") or ""),
                rationale=str(item.get("rationale") or ""),
                chapter=chapter,
                clip_label=_clip_label(detail),
                clip_date=(local_day(detail.capture_time) or "") if detail else "",
                thumb_ref=f"/api/clips/{cid}/thumbnail",
                clip_path=(detail.library_path or detail.source_path) if detail else None,
                placement="cover" if item.get("placement") == "cover" else "standalone",
                cover_at_s=_as_float(item.get("cover_at_s"), -1.0) if item.get("cover_at_s") is not None else None,
            ))

        shots = place_covers(shots, details)
        # Covered time runs under the A-roll, so it adds nothing to the duration.
        total = sum(max(0.0, s.out_s - s.in_s) for s in shots if s.placement != "cover")

        within = True
        note = str(args.get("note") or "")
        if request.target_min_s is not None and request.target_max_s is not None:
            within = request.target_min_s <= total <= request.target_max_s

        return CutPlan(
            shots=shots,
            chapters=chapters,
            total_s=round(total, 3),
            target_min_s=request.target_min_s,
            target_max_s=request.target_max_s,
            within_target=within,
            note=note,
            video_type=request.video_type or "vlog",
        )

    @staticmethod
    def _duration_feedback(plan: CutPlan) -> str:
        lo = plan.target_min_s or 0
        hi = plan.target_max_s or 0
        verb = "over" if plan.total_s > hi else "under"
        return (
            f"Current total is {plan.total_s:.0f}s, which is {verb} the target "
            f"{lo:.0f}-{hi:.0f}s (cover shots add no time). Adjust the shot selection "
            f"(add/trim) and call emit_plan again."
        )

    @staticmethod
    def _append_tool_result(messages: list[dict[str, Any]], call_id: str, content: str) -> None:
        messages.append({"role": "tool", "tool_call_id": call_id, "content": content})


    def _system_prompt(self, request: RoughCutRequest) -> str:
        target = self._target_text(request)
        date_range = ""
        if request.date_from or request.date_to:
            unlimited = "不限" if self._ui_language == "zh" else "unlimited"
            date_range = self._t(
                "run_sys_daterange",
                df=request.date_from or unlimited,
                dt=request.date_to or unlimited,
            )
        return self._t(
            "run_system_prompt",
            aspect=request.aspect_ratio,
            target=target,
            date_range=date_range,
        )


# ── small parse helpers ──────────────────────────────────────────

def _seed_failed(prior_plan: CutPlan | None) -> dict[str, str]:
    """date → reason for the days still marked failed in *prior_plan*."""
    return {f.date: f.reason for f in prior_plan.failed_days} if prior_plan else {}


def _is_talking(request: RoughCutRequest) -> bool:
    return request.video_type == "talking"


def _order(request: RoughCutRequest) -> str:
    """Effective shot order within a day; a vlog is always in shooting order."""
    if request.video_type in (None, "vlog"):
        return "strict"
    return request.order or ("topic" if request.video_type == "talking" else "strict")


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _sort_a_roll_by_capture(
    shots: list[dict[str, Any]], clips_by_id: dict[int, Any],
) -> list[dict[str, Any]]:
    """Re-order a day's shots so A-roll follows the real shooting timeline.

    Each A-roll shot carries the B-roll shots that follow it (its coverage) as
    one block; blocks are stably sorted by (clip capture time, in point). Any
    B-roll before the first A-roll stays at the head. Roll comes from the
    catalog, not the model's (possibly wrong) ``roll`` field.
    """
    clips = [clips_by_id.get(_as_int(s.get("clip_id")) or 0) for s in shots]
    if not any(c is not None and c.roll == "a" for c in clips):
        times = [getattr(c, "capture_time", None) or "" for c in clips]
        keyed = sorted(
            zip(times, shots), key=lambda ts: (ts[0], _as_float(ts[1].get("in_s"), 0.0)),
        )
        return [shot for _, shot in keyed]
    head: list[dict[str, Any]] = []
    blocks: list[tuple[tuple[str, float], list[dict[str, Any]]]] = []
    for shot in shots:
        clip = clips_by_id.get(_as_int(shot.get("clip_id")))
        if clip is not None and clip.roll == "a":
            key = (getattr(clip, "capture_time", None) or "", _as_float(shot.get("in_s"), 0.0))
            blocks.append((key, [shot]))
        elif blocks:
            blocks[-1][1].append(shot)
        else:
            head.append(shot)
    blocks.sort(key=lambda kb: kb[0])
    return head + [s for _, block in blocks for s in block]


def _numbered(shots: list[dict[str, Any]]) -> str:
    """The day's shots as the review counted them, one JSON object per line."""
    keys = ("clip_id", "roll", "in_s", "out_s", "placement", "cover_at_s", "content", "rationale")
    return "\n".join(
        f"#{i} " + json.dumps({k: s[k] for k in keys if s.get(k) not in (None, "")}, ensure_ascii=False)
        for i, s in enumerate(shots, 1)
    )


def _continued(shots: list[dict[str, Any]], i: int) -> int | None:
    """The shot that *shots[i]* carries straight on from: the same clip, up to where this one starts."""
    start = _as_float(shots[i].get("in_s"), 0.0)
    return next((
        j for j, s in enumerate(shots)
        if j != i and s.get("clip_id") == shots[i].get("clip_id") and abs(_as_float(s.get("out_s"), 0.0) - start) < 0.5
    ), None)


def _clip_label(detail: ClipDetail | None) -> str:
    if detail is None:
        return ""
    path = detail.library_path or detail.source_path
    return Path(path).name if path else ""
