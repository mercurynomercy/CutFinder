"""CutPlanService — one conversation turn: persist, run director, persist.

Sits between the worker and the :class:`CutDirector`: loads a session's
history + stored request params, runs the director, and writes the user +
assistant messages and the generated plan back to the store. Pure
orchestration over injected interfaces, so it unit-tests with fakes.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from ..adapters._reasoning import ReasoningEffortRejected
from ..adapters.assistant_memory import AssistantMemory
from ..cutplan.assist_parse import wants_new_cut
from ..cutplan.director import CutDirector, CutDirectorResult
from ..cutplan.habits import habit_defaults, to_remember
from ..cutplan.interpret import fields_mentioned, interpret_request
from ..cutplan.preflight import check_preflight, shooting_days
from ..cutplan.prompts import message
from ..cutplan.request_parse import parse_request_fields
from ..cutplan.unused import original
from ..domain.models import ChatMessage, CutEvent, CutPlan, CutSession, PendingClarification, RoughCutRequest
from ..ports.cutplan import CutSessionStore, LLMAgentClient
from .assist_service import INSERT_ADDED, AssistService, Reply
from .cut_export import CutExporter, ExportError
from .effects_service import EffectsService
from .unused_service import UnusedService

logger = logging.getLogger(__name__)


class CutPlanService:
    """Handle a single user message in a rough-cut conversation."""

    def __init__(
        self,
        store: CutSessionStore,
        director: CutDirector,
        *,
        retriever: Any | None = None,
        llm: LLMAgentClient | None = None,
        ui_language: str = "zh",
        effects: EffectsService | None = None,
        exporter: CutExporter | None = None,
        assist: AssistService | None = None,
        memory: AssistantMemory | None = None,
        unused: UnusedService | None = None,
    ) -> None:
        self._store = store
        self._director = director
        self._retriever = retriever
        self._llm = llm
        self._ui_language = ui_language
        self._effects = effects
        self._exporter = exporter
        self._assist = assist
        self._memory = memory
        self._unused = unused
        # Per session, messages already queued when a turn paused on a question:
        # they were not written as its answer, so they run after the answer.
        self._held: dict[int, list[str]] = {}
        self._deferred: dict[int, list[tuple[str, RoughCutRequest | None]]] = {}

    def handle(
        self,
        session_id: int,
        user_text: str,
        request: RoughCutRequest | None = None,
    ) -> CutDirectorResult:
        """Run one turn for *session_id*; persist messages + plan; return result."""
        session = self._store.get_session(session_id)
        if session is None:
            raise ValueError(f"cut session {session_id} not found")

        held = self._held.get(session_id, [])
        if session.pending is not None and user_text in held:
            held.remove(user_text)
            self._deferred.setdefault(session_id, []).append((user_text, request))
            return CutDirectorResult("", None)

        if session.pending is not None:
            result = self._resume(session, user_text)
        else:
            result = self._turn(session, user_text, request)

        deferred = self._deferred.get(session_id, [])
        while deferred:
            session = self._store.get_session(session_id)
            if session is None or session.pending is not None:
                break
            result = self._turn(session, *deferred.pop(0))
        return result

    def _turn(
        self,
        session: CutSession,
        user_text: str,
        request: RoughCutRequest | None = None,
        answered: set[str] | None = None,
    ) -> CutDirectorResult:
        """A fresh director turn; *answered* lists the fields of the card just replied to."""
        session_id = session.id
        assert session_id is not None
        # Persist the user's message before running so a crash still records it.
        self._start_message(session_id, user_text)
        self._store.set_session_status(session_id, "running")

        if not (session.title or "").strip():
            self._store.set_session_title(session_id, _derive_title(user_text, lang=self._ui_language))

        if self._assist is not None and answered is None and self._assist.is_effect_sound(user_text):
            # "From now on, X for the storm cloud" is kept with the effects, not as a habit.
            target = self._store.get_target(session_id)
            if target is not None and target.project:
                return self._assist_turn(self._assist, session_id, user_text)
            if said := self._assist.set_effect_sound(user_text):
                return self._reply(session_id, said)
        if self._memory is not None and answered is None:
            memory, rest = to_remember(user_text)
            if memory is not None:
                return self._remember(self._memory, session, memory, rest, request)

        return self._work(session_id, user_text, request, answered)

    def _remember(self, memory: AssistantMemory, session: CutSession, text: str, rest: str,
                  request: RoughCutRequest | None) -> CutDirectorResult:
        """Keep *text* for good, then do the *rest* of the message, if there is any."""
        session_id = session.id
        assert session_id is not None
        pictures = self._pictures(session_id)
        if text and pictures and self._assist is not None:
            try:
                text += f"（{self._assist.picture_note(pictures)}）"
            except RuntimeError as exc:
                logger.warning("The picture was not read: %s", exc)
        said = message("remembered", self._ui_language, text=memory.add(text).text) if text else message(
            "remember_what", self._ui_language)
        if not re.search(r"\w", rest):
            return self._reply(session_id, said)
        self._store.append_event(session_id, CutEvent(kind="step", text=said.splitlines()[0]))
        result = self._work(session_id, rest, request, None)
        if result.pending is None:
            self._store.append_message(session_id, ChatMessage(role="assistant", content=said))
        return result

    def _work(self, session_id: int, user_text: str, request: RoughCutRequest | None,
              answered: set[str] | None) -> CutDirectorResult:
        target = self._store.get_target(session_id)
        if (self._assist is not None and target is not None and target.project
                and request is None and answered is None and not wants_new_cut(user_text)):
            return self._assist_turn(self._assist, session_id, user_text)
        if answered is None and self._pictures(session_id):
            return self._reply(session_id, message("picture_no_project", self._ui_language))

        prior_plan = self._store.get_latest_plan(session_id)
        req = request if request is not None else self._request_from_text(
            session_id, user_text, has_plan=prior_plan is not None, answering=answered is not None,
        )
        # The director must see the original request, not just the card answers.
        director_text = f"{req.brief}\n{user_text}" if answered is not None and req.brief else user_text
        req = req.model_copy(update={"brief": director_text})
        self._store.set_session_request(
            session_id, json.dumps(req.model_dump(), ensure_ascii=False),
        )

        # A plan already exists → its parameters are settled; don't re-ask.
        if self._retriever is not None and prior_plan is None:
            pending = check_preflight(req, self._retriever, lang=self._ui_language)
            # Re-ask only while answers make progress: a reply that settles
            # nothing ("随便") means go ahead with what we have.
            if pending is not None and not (
                answered and answered <= {f.key for f in pending.fields}
            ):
                return self._pause(session_id, pending)

        history = [m for m in self._store.get_messages(session_id) if not m.queued][:-1]

        try:
            result = self._director.generate(
                req, history, director_text,
                prior_plan=original(prior_plan) if prior_plan is not None else None,
                on_progress=lambda text: self._store.set_session_progress(session_id, text),
                on_partial=lambda plan: self._save_plan(session_id, plan),
                on_day=lambda idx, n: self._store.set_session_day_progress(session_id, idx, n),
                on_event=lambda e: self._store.append_event(session_id, e),
            )
        except ReasoningEffortRejected as exc:
            result = CutDirectorResult(str(exc), None)  # say why, in the chat
        except Exception:
            self._set_failed(session_id)
            self._store.clear_session_progress(session_id)
            raise
        return self._finish(session_id, result)

    def _assist_turn(self, assist: AssistService, session_id: int, instruction: str | Reply) -> CutDirectorResult:
        """The conversation has a Final Cut Pro project: change that instead of the shot list."""
        def on_step(text: str) -> None:
            self._store.set_session_progress(session_id, text)
            self._store.append_event(session_id, CutEvent(kind="step", text=text))

        try:
            reply = assist.handle(session_id, instruction, on_step, self._pictures(session_id))
        except Exception:
            self._set_failed(session_id)
            self._store.clear_session_progress(session_id)
            raise
        if isinstance(reply, PendingClarification):
            return self._pause(session_id, reply)
        return self._reply(session_id, reply)

    def _reply(self, session_id: int, reply: str) -> CutDirectorResult:
        self._store.append_message(session_id, ChatMessage(role="assistant", content=reply))
        self._store.set_session_status(session_id, "running" if self._queued(session_id) else "idle")
        self._store.clear_session_progress(session_id)
        return CutDirectorResult(reply, None)

    def _pictures(self, session_id: int) -> list[Path]:
        """The pictures sent with the message being handled."""
        asked = [m for m in self._store.get_messages(session_id) if m.role == "user" and not m.queued]
        return [p for p in map(Path, asked[-1].images) if p.is_file()] if asked else []

    def _start_message(self, session_id: int, user_text: str) -> None:
        """The message's turn begins: un-queue it (or store it, if nobody has)."""
        if not self._store.start_message(session_id, user_text):
            self._store.append_message(session_id, ChatMessage(role="user", content=user_text))

    def _queued(self, session_id: int) -> list[str]:
        return [m.content for m in self._store.get_messages(session_id) if m.queued]

    def _set_failed(self, session_id: int) -> None:
        # Deferred messages have no job of their own, so they don't keep it running.
        waiting = len(self._queued(session_id)) > len(self._deferred.get(session_id, []))
        self._store.set_session_status(session_id, "running" if waiting else "error")

    def _request_from_text(
        self, session_id: int, user_text: str, *, has_plan: bool, answering: bool,
    ) -> RoughCutRequest:
        """Merge what *user_text* says over the session's remembered params."""
        parsed = parse_request_fields(user_text, has_plan=has_plan)
        stored = self._load_request(session_id)
        fresh = stored is None
        if stored is None:
            habits, used = habit_defaults(self._memory.lines() if self._memory is not None else [], parsed.get("video_type"))
            stored = RoughCutRequest(**habits)
            if used:
                self._store.append_event(session_id, CutEvent(
                    kind="step", text=message("habits_used", self._ui_language, list="；".join(used))))
        # Dates from a turn that produced nothing (e.g. no footage in range)
        # must not stick to the next, unrelated message.
        if not has_plan and not answering:
            stored = stored.model_copy(update={"date_from": None, "date_to": None, "dates": []})
        # Switching type brings that type's default order. An order given before
        # any type was chosen stays.
        if stored.video_type and parsed.get("video_type", stored.video_type) != stored.video_type:
            stored = stored.model_copy(update={"order": None, "type_description": ""})
        req = stored.model_copy(update=parsed)

        if self._llm is None or self._retriever is None:
            return req
        settled = {
            "date": "date_from" in parsed or (not has_plan and req.date_from is not None),
            "duration": "duration_unlimited" in parsed or (
                not has_plan and not fresh and (req.target_min_s is not None or req.duration_unlimited)
            ),
        }
        wanted = {f for f in fields_mentioned(user_text, has_plan=has_plan) if not settled[f]}
        if not wanted:
            return req
        text = message("understanding_request", self._ui_language)
        self._store.set_session_progress(session_id, text)
        self._store.append_event(session_id, CutEvent(kind="step", text=text))
        days = [d for d, _ in shooting_days(self._retriever)]
        return req.model_copy(update=interpret_request(self._llm, user_text, wanted, days))

    def _pause(self, session_id: int, pending: PendingClarification) -> CutDirectorResult:
        """Persist a paused turn: the question becomes a normal assistant message."""
        self._store.append_message(session_id, ChatMessage(role="assistant", content=pending.question))
        held = self._queued(session_id)
        for text, _ in self._deferred.get(session_id, []):
            held.remove(text)
        self._held[session_id] = held
        self._store.set_session_pending(session_id, pending)
        self._store.set_session_status(session_id, "waiting_for_input")
        self._store.clear_session_progress(session_id)
        return CutDirectorResult(pending.question, None, pending=pending)

    def _finish(self, session_id: int, result: CutDirectorResult) -> CutDirectorResult:
        """Persist a director result: either another pause, or a completed turn."""
        if result.pending is not None:
            return self._pause(session_id, result.pending)
        self._store.append_message(
            session_id, ChatMessage(role="assistant", content=result.assistant_text),
        )
        if result.plan is not None:
            self._save_plan(session_id, result.plan)
        self._add_effects(session_id)
        if result.plan is not None:
            self._send(session_id)
            try:
                self._write_reasons(session_id)
            except Exception:  # noqa: BLE001 — the cut is finished either way
                logger.warning("cutplan: the reasons for unused clips were not written", exc_info=True)
        self._store.set_session_status(session_id, "running" if self._queued(session_id) else "idle")
        self._store.clear_session_progress(session_id)
        return result

    def write_reasons(self, session_id: int) -> CutDirectorResult:
        """Write the missing reasons of a finished cut, which stays as it is."""
        try:
            self._write_reasons(session_id, later=True)
        except Exception as exc:  # noqa: BLE001 — said in the chat
            logger.warning("cutplan: the reasons for unused clips were not written", exc_info=True)
            return self._reply(session_id, message("unused_failed", self._ui_language, reason=exc))
        self._store.set_session_status(session_id, "running" if self._queued(session_id) else "idle")
        self._store.clear_session_progress(session_id)
        return CutDirectorResult("", None)

    def insert_added(self, session_id: int) -> CutDirectorResult:
        """Offer to put what was added back into the Final Cut Pro project as it is now."""
        assert self._assist is not None
        return self._assist_turn(self._assist, session_id, INSERT_ADDED)

    def _write_reasons(self, session_id: int, *, later: bool = False) -> None:
        """This takes minutes; a message that comes in meanwhile goes first, and the rest can be asked for later."""
        if self._unused is not None:
            self._unused.write_reasons(
                session_id, lambda text: self._store.set_session_progress(session_id, text),
                lambda done, total: self._store.set_session_reasons_progress(session_id, done, total), later=later,
                stop=lambda: bool(self._queued(session_id)))

    def _save_plan(self, session_id: int, plan: CutPlan) -> None:
        """Store a plan the director made; what the user had added back stays in it."""
        before = self._store.get_latest_plan(session_id)
        if self._unused is not None and before is not None and before.added:
            plan = self._unused.keep_added(plan, before.added)
        self._store.save_plan(session_id, plan)

    def _add_effects(self, session_id: int) -> None:
        """Runs on every finished turn: unchanged shots cost no model call."""
        plan = self._store.get_latest_plan(session_id) if self._effects is not None else None
        if self._effects is None or plan is None:
            return

        def on_step(text: str, lasting: bool) -> None:
            self._store.set_session_progress(session_id, text.splitlines()[0])
            if lasting:
                self._store.append_event(session_id, CutEvent(kind="step", text=text))

        self._effects.update(session_id, plan, on_step)

    def _send(self, session_id: int) -> None:
        """Put the new rough cut into the Final Cut Pro library chosen for the session, if any."""
        target = self._store.get_target(session_id)
        if self._exporter is None or target is None:
            return
        lang = self._ui_language
        self._store.set_session_progress(session_id, message("fcp_sending", lang))
        try:
            sent = self._exporter.send(session_id)
        except ExportError as exc:
            text = str(exc)
        else:
            text = "\n".join([
                message("fcp_sent", lang, event=target.event, project=sent.project), *sent.notes,
                *([message("fcp_lost", lang, names="、".join(sent.lost))] if sent.lost else []),
            ])
        self._store.append_message(session_id, ChatMessage(role="assistant", content=text))

    def _resume(self, session: CutSession, user_text: str) -> CutDirectorResult:
        """Continue a paused turn: pre-flight re-enters ``handle`` fresh; a
        paused day resumes its exact tool-loop conversation via ``resume_day``."""
        session_id = session.id
        assert session_id is not None
        pending = session.pending
        assert pending is not None
        self._store.clear_session_pending(session_id)

        if pending.kind.startswith("preflight"):
            keys = {f.key for f in pending.fields}
            if "type" in keys:
                keys.discard("order")  # hidden until a type is picked
            return self._turn(session, user_text, answered=keys)

        self._start_message(session_id, user_text)
        self._store.set_session_status(session_id, "running")
        if self._assist is not None and pending.kind.startswith("assist"):
            return self._assist_turn(self._assist, session_id, self._assist.answered(session_id, pending, user_text))
        req = self._load_request(session_id) or RoughCutRequest()
        prior_plan = self._store.get_latest_plan(session_id)
        try:
            result = self._director.resume_day(
                req, pending.resume_state, user_text,
                prior_plan=original(prior_plan) if prior_plan is not None else None,
                on_progress=lambda text: self._store.set_session_progress(session_id, text),
                on_partial=lambda plan: self._save_plan(session_id, plan),
                on_day=lambda idx, n: self._store.set_session_day_progress(session_id, idx, n),
                on_event=lambda e: self._store.append_event(session_id, e),
            )
        except ReasoningEffortRejected as exc:
            result = CutDirectorResult(str(exc), None)  # say why, in the chat
        except Exception:
            self._set_failed(session_id)
            self._store.clear_session_progress(session_id)
            raise
        return self._finish(session_id, result)

    def _load_request(self, session_id: int) -> RoughCutRequest | None:
        raw = self._store.get_session_request(session_id)
        if not raw:
            return None
        try:
            data: dict[str, Any] = json.loads(raw)
            return RoughCutRequest(**data)
        except (json.JSONDecodeError, TypeError, ValueError):
            return None


def _derive_title(user_text: str, max_len: int = 24, lang: str = "zh") -> str:
    """A short sidebar title from the first user message (first line, clipped)."""
    line = (user_text or "").strip().splitlines()[0].strip() if user_text.strip() else ""
    return line[:max_len] or ("Untitled" if lang == "en" else "未命名")
