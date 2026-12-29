"""Ports for the rough-cut director agent (§3.15).

Three interfaces the :class:`~cutfinder.cutplan.director.CutDirector` depends
on — all injectable so the loop runs in unit tests with no real models:

* :class:`FootageRetriever` — read-only catalog search + per-clip detail.
* :class:`BrollInspector` — live vision-model look at a B-roll clip's frames.
* :class:`LLMAgentClient` — one tool-calling step against the text model.

The small ``ToolCall`` / ``AgentStep`` carriers are plain frozen dataclasses so
fakes can build scripted responses without pydantic ceremony.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from ..domain.models import (
    AssistEdit,
    ChatMessage,
    CutEvent,
    ClipBrief,
    ClipDetail,
    CutPlan,
    CutSession,
    FcpTarget,
    PendingClarification,
    SessionEffects,
    VisionResult,
)


# ── tool-calling carriers ────────────────────────────────────────

@dataclass(frozen=True)
class ToolCall:
    """One tool invocation requested by the model."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class AgentStep:
    """One step of the agent loop.

    If ``tool_calls`` is non-empty the director executes them and feeds the
    results back; otherwise ``content`` is the model's final assistant reply.
    """

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


# ── ports ────────────────────────────────────────────────────────

class FootageRetriever(Protocol):
    """Read-only catalog access the agent searches over (never writes)."""

    def search_footage(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        roll: str | None = None,
        tags: list[str] | None = None,
        query: str | None = None,
    ) -> list[ClipBrief]:
        """Return catalog clips in the date range matching optional filters."""

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        """Return transcript segments + keyframes + metadata for one clip."""


class BrollInspector(Protocol):
    """Live visual check of a B-roll clip (samples frames → vision model)."""

    def inspect_broll(self, clip_id: int) -> VisionResult | None:
        """Describe a B-roll clip's actual frames, or ``None`` if unavailable."""


class TruncatedReply(RuntimeError):
    """The model's reply was cut off by the output-token limit."""


class LLMAgentClient(Protocol):
    """Text-model access for the director (Qwen4 via an OpenAI-compatible server)."""

    def run(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
    ) -> AgentStep:
        """Send *messages* + *tools*; return the model's next step (tool loop)."""

    def complete(self, messages: list[dict[str, Any]]) -> str:
        """Plain (no-tools) chat completion → raw text. Used by staged generation."""

    def count_tokens(self, text: str) -> int | None:
        """Exact token count of *text* under the served model's tokenizer.

        Returns ``None`` when counting is unavailable (server down, endpoint
        missing) so callers can fall back to a character estimate. Used to cap
        the per-day catalog by real token budget instead of characters.
        """


class CutSessionStore(Protocol):
    """Persist rough-cut conversations + their generated plans (SQLite)."""

    def create_session(self, title: str = "") -> CutSession:
        """Create and return a new conversation."""

    def list_sessions(self) -> list[CutSession]:
        """List sessions, newest activity first."""

    def get_session(self, session_id: int) -> CutSession | None:
        """Fetch one session by id."""

    def delete_session(self, session_id: int) -> None:
        """Delete a session and cascade its messages + plans."""

    def set_session_title(self, session_id: int, title: str) -> None:
        """Set a session's display title (used for auto-titling from message 1)."""

    def set_session_status(self, session_id: int, status: str) -> None:
        """Update a session's status ('idle'|'running'|'error')."""

    def set_session_progress(self, session_id: int, text: str) -> None:
        """Set live, human-readable progress text for a running turn (ephemeral)."""

    def clear_session_progress(self, session_id: int) -> None:
        """Drop a session's live progress text when the turn ends."""

    def set_session_day_progress(self, session_id: int, day_index: int, day_total: int) -> None:
        """Set the live (day_index, day_total) for a running turn (ephemeral)."""

    def set_session_reasons_progress(self, session_id: int, done: int, total: int) -> None:
        """Say that the cut is done and *done* of *total* reasons for unused clips are written (ephemeral)."""

    def set_session_pending(self, session_id: int, pending: PendingClarification) -> None:
        """Persist a paused turn's question/options/resume state."""

    def clear_session_pending(self, session_id: int) -> None:
        """Clear a session's pending clarification (answered or abandoned)."""

    def set_session_request(self, session_id: int, request_json: str) -> None:
        """Store the latest structured request params (JSON) for a session."""

    def get_session_request(self, session_id: int) -> str | None:
        """Return the stored request params JSON for a session, if any."""

    def append_message(self, session_id: int, message: ChatMessage) -> None:
        """Append one chat message to a session (bumps updated_at)."""

    def start_message(self, session_id: int, content: str) -> bool:
        """Un-queue the oldest queued message with *content*; ``False`` if none."""

    def get_messages(self, session_id: int) -> list[ChatMessage]:
        """Return a session's messages in conversation order, queued ones last."""

    def save_plan(self, session_id: int, plan: CutPlan) -> None:
        """Store a generated plan as the session's latest."""

    def get_latest_plan(self, session_id: int) -> CutPlan | None:
        """Return the most recent plan for a session, if any."""

    def get_plans(self, session_id: int) -> list[CutPlan]:
        """Every plan stored for a session, oldest first."""

    def append_event(self, session_id: int, event: CutEvent) -> CutEvent:
        """Persist one step of the running turn's generation trace."""

    def get_events(self, session_id: int, after: int = 0) -> list[CutEvent]:
        """Return the session's generation trace (events with id > *after*)."""

    def save_effects(self, session_id: int, effects: SessionEffects) -> None:
        """Store the session's effects (kept apart from its plans)."""

    def get_effects(self, session_id: int) -> SessionEffects:
        """The session's effects; empty when it has none."""

    def set_target(self, session_id: int, target: FcpTarget | None) -> None:
        """Remember where in Final Cut Pro the session works."""

    def get_target(self, session_id: int) -> FcpTarget | None:
        """Where in Final Cut Pro the session works, if that was set."""

    def add_edit(self, session_id: int, edit: AssistEdit) -> None:
        """Record a new version the assistant made."""

    def get_edits(self, session_id: int) -> list[AssistEdit]:
        """The session's versions, oldest first."""

    def effect_keys(self) -> set[str]:
        """Keys of every effect any session still uses."""
