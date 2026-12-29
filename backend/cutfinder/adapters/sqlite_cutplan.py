"""SqliteCutSessionStore — persistence for rough-cut conversations (§3.15).

Kept separate from :class:`SqliteRepository` (clips/tags/jobs) so the agent's
session tables are an independent, independently-testable concern. Shares the
caller's connection; deleting a session cascades its messages and plans.
"""

from __future__ import annotations

import datetime as _dt
import json
from sqlite3 import Connection as _Conn
from typing import Any

from ..domain.models import (
    AssistEdit,
    ChatMessage,
    CutEvent,
    CutPlan,
    CutSession,
    FcpTarget,
    PendingClarification,
    SessionEffects,
)

_CREATE_SESSIONS = """
CREATE TABLE IF NOT EXISTS cut_sessions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT,
    request_json TEXT,
    status       TEXT NOT NULL DEFAULT 'idle',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
)"""

_CREATE_MESSAGES = """
CREATE TABLE IF NOT EXISTS cut_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES cut_sessions(id) ON DELETE CASCADE,
    role       TEXT NOT NULL,
    content    TEXT,
    tool_json  TEXT,
    created_at TEXT NOT NULL
)"""

_CREATE_PLANS = """
CREATE TABLE IF NOT EXISTS cut_plans (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES cut_sessions(id) ON DELETE CASCADE,
    plan_json  TEXT NOT NULL,
    created_at TEXT NOT NULL
)"""

_CREATE_EVENTS = """
CREATE TABLE IF NOT EXISTS cut_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES cut_sessions(id) ON DELETE CASCADE,
    turn       INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    day        TEXT,
    text       TEXT,
    data_json  TEXT,
    created_at TEXT NOT NULL
)"""

# One row per session. Not part of the plan: plans are rebuilt on every turn.
_CREATE_EFFECTS = """
CREATE TABLE IF NOT EXISTS cut_effects (
    session_id   INTEGER PRIMARY KEY REFERENCES cut_sessions(id) ON DELETE CASCADE,
    effects_json TEXT NOT NULL
)"""

_CREATE_TARGETS = """
CREATE TABLE IF NOT EXISTS cut_targets (
    session_id  INTEGER PRIMARY KEY REFERENCES cut_sessions(id) ON DELETE CASCADE,
    target_json TEXT NOT NULL
)"""

_CREATE_EDITS = """
CREATE TABLE IF NOT EXISTS cut_edits (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES cut_sessions(id) ON DELETE CASCADE,
    edit_json  TEXT NOT NULL,
    created_at TEXT NOT NULL
)"""


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


class SqliteCutSessionStore:
    """SQLite-backed :class:`CutSessionStore`."""

    def __init__(self, conn: _Conn) -> None:
        self._conn = conn
        # Ephemeral live-progress text per session (not persisted): the running
        # turn writes it, the polling UI reads it via get_session. Lost on
        # restart, which is fine — interrupted sessions are reset to idle anyway.
        self._progress: dict[int, str] = {}
        self._day_progress: dict[int, tuple[int, int]] = {}
        self._reasons_progress: dict[int, tuple[int, int]] = {}
        # Last (turn, kind, day, text) appended per session, to drop exact repeats.
        self._last_event: dict[int, tuple[int, str, str, str, str]] = {}
        self.execute_schema()

    def execute_schema(self) -> None:
        c = self._conn.cursor()
        c.execute(_CREATE_SESSIONS)
        c.execute(_CREATE_MESSAGES)
        c.execute(_CREATE_PLANS)
        c.execute(_CREATE_EVENTS)
        c.execute(_CREATE_EFFECTS)
        c.execute(_CREATE_TARGETS)
        c.execute(_CREATE_EDITS)
        c.execute("CREATE INDEX IF NOT EXISTS idx_cut_events_session ON cut_events(session_id, id)")
        # Migration: older on-disk DBs predate the pause/resume feature.
        c.execute("PRAGMA table_info(cut_sessions)")
        cols = {row[1] for row in c.fetchall()}
        if "pending_json" not in cols:
            c.execute("ALTER TABLE cut_sessions ADD COLUMN pending_json TEXT")
        c.execute("PRAGMA table_info(cut_messages)")
        if "queued" not in {row[1] for row in c.fetchall()}:
            c.execute("ALTER TABLE cut_messages ADD COLUMN queued INTEGER NOT NULL DEFAULT 0")
        c.execute("PRAGMA table_info(cut_messages)")
        if "images_json" not in {row[1] for row in c.fetchall()}:
            c.execute("ALTER TABLE cut_messages ADD COLUMN images_json TEXT")
        self._conn.commit()

    # ── sessions ─────────────────────────────────────────────────

    def create_session(self, title: str = "") -> CutSession:
        now = _now()
        c = self._conn.cursor()
        c.execute(
            "INSERT INTO cut_sessions (title, request_json, status, created_at, updated_at)"
            " VALUES (?, ?, 'idle', ?, ?)",
            (title, None, now, now),
        )
        self._conn.commit()
        sid = int(c.lastrowid or 0)
        return CutSession(id=sid, title=title, status="idle", created_at=now, updated_at=now)

    def list_sessions(self) -> list[CutSession]:
        c = self._conn.cursor()
        c.execute(
            "SELECT id, title, status, created_at, updated_at"
            " FROM cut_sessions ORDER BY updated_at DESC, id DESC",
        )
        return [
            CutSession(id=r[0], title=r[1] or "", status=r[2], created_at=r[3], updated_at=r[4])
            for r in c.fetchall()
        ]

    def get_session(self, session_id: int) -> CutSession | None:
        c = self._conn.cursor()
        c.execute(
            "SELECT id, title, status, created_at, updated_at, pending_json"
            " FROM cut_sessions WHERE id = ?",
            (session_id,),
        )
        r = c.fetchone()
        if r is None:
            return None
        pending = PendingClarification(**json.loads(r[5])) if r[5] else None
        day_index, day_total = self._day_progress.get(session_id, (None, None))
        reasons_done, reasons_total = self._reasons_progress.get(session_id, (None, None))
        return CutSession(
            id=r[0], title=r[1] or "", status=r[2], created_at=r[3], updated_at=r[4],
            progress=self._progress.get(session_id, ""),
            day_index=day_index, day_total=day_total,
            reasons_done=reasons_done, reasons_total=reasons_total,
            pending=pending,
        )

    def set_session_progress(self, session_id: int, text: str) -> None:
        """Set the live progress text for a running session (in-memory only)."""
        self._progress[session_id] = text

    def clear_session_progress(self, session_id: int) -> None:
        """Drop a session's live progress text (turn finished or errored)."""
        self._progress.pop(session_id, None)
        self._day_progress.pop(session_id, None)
        self._reasons_progress.pop(session_id, None)

    def set_session_day_progress(self, session_id: int, day_index: int, day_total: int) -> None:
        """Set the live day index/total for a running turn (in-memory only)."""
        self._day_progress[session_id] = (day_index, day_total)

    def set_session_reasons_progress(self, session_id: int, done: int, total: int) -> None:
        """Set how many reasons for unused clips are written (in-memory only)."""
        self._reasons_progress[session_id] = (done, total)

    def set_session_pending(self, session_id: int, pending: PendingClarification) -> None:
        c = self._conn.cursor()
        c.execute(
            "UPDATE cut_sessions SET pending_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(pending.model_dump(), ensure_ascii=False), _now(), session_id),
        )
        self._conn.commit()

    def clear_session_pending(self, session_id: int) -> None:
        c = self._conn.cursor()
        c.execute(
            "UPDATE cut_sessions SET pending_json = NULL, updated_at = ? WHERE id = ?",
            (_now(), session_id),
        )
        self._conn.commit()

    def delete_session(self, session_id: int) -> None:
        c = self._conn.cursor()
        # Cascade explicitly (FK enforcement may be off on the connection).
        c.execute("DELETE FROM cut_messages WHERE session_id = ?", (session_id,))
        c.execute("DELETE FROM cut_plans WHERE session_id = ?", (session_id,))
        c.execute("DELETE FROM cut_events WHERE session_id = ?", (session_id,))
        c.execute("DELETE FROM cut_effects WHERE session_id = ?", (session_id,))
        c.execute("DELETE FROM cut_targets WHERE session_id = ?", (session_id,))
        c.execute("DELETE FROM cut_edits WHERE session_id = ?", (session_id,))
        c.execute("DELETE FROM cut_sessions WHERE id = ?", (session_id,))
        self._conn.commit()
        self._progress.pop(session_id, None)
        self._day_progress.pop(session_id, None)
        self._reasons_progress.pop(session_id, None)
        self._last_event.pop(session_id, None)

    def set_session_title(self, session_id: int, title: str) -> None:
        c = self._conn.cursor()
        c.execute(
            "UPDATE cut_sessions SET title = ?, updated_at = ? WHERE id = ?",
            (title, _now(), session_id),
        )
        self._conn.commit()

    def set_session_status(self, session_id: int, status: str) -> None:
        c = self._conn.cursor()
        c.execute(
            "UPDATE cut_sessions SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now(), session_id),
        )
        self._conn.commit()

    def reset_interrupted_sessions(self, note: str = "") -> int:
        """Mark sessions left ``running`` (process died mid-turn) back to idle.

        The worker queue is in-memory, so a turn interrupted by a restart can no
        longer make progress; clearing the flag stops the UI from spinning on a
        turn that will never finish. Messages still queued lost their job too:
        they become ordinary messages, followed by *note*. Returns the number of
        sessions reset from ``running``.
        """
        c = self._conn.cursor()
        c.execute("SELECT DISTINCT session_id FROM cut_messages WHERE queued = 1")
        for (session_id,) in c.fetchall():
            for m in self.get_messages(session_id):
                if m.queued:
                    self.start_message(session_id, m.content)
            if note:
                self.append_message(session_id, ChatMessage(role="assistant", content=note))
        c.execute(
            "UPDATE cut_sessions SET status = 'idle' WHERE status = 'running'",
        )
        self._conn.commit()
        return c.rowcount

    def set_session_request(self, session_id: int, request_json: str) -> None:
        c = self._conn.cursor()
        c.execute(
            "UPDATE cut_sessions SET request_json = ?, updated_at = ? WHERE id = ?",
            (request_json, _now(), session_id),
        )
        self._conn.commit()

    def get_session_request(self, session_id: int) -> str | None:
        c = self._conn.cursor()
        c.execute("SELECT request_json FROM cut_sessions WHERE id = ?", (session_id,))
        r = c.fetchone()
        return r[0] if r and r[0] else None

    # ── messages ─────────────────────────────────────────────────

    def append_message(self, session_id: int, message: ChatMessage) -> None:
        now = message.created_at or _now()
        c = self._conn.cursor()
        c.execute(
            "INSERT INTO cut_messages (session_id, role, content, tool_json, created_at, queued, images_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (session_id, message.role, message.content, message.tool_json, now, message.queued,
             json.dumps(message.images) if message.images else None),
        )
        c.execute("UPDATE cut_sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        self._conn.commit()

    def start_message(self, session_id: int, content: str) -> bool:
        """Un-queue the oldest queued message with *content*; ``False`` if none.

        It is re-inserted, so insertion order stays conversation order: after
        everything that was written while it waited.
        """
        c = self._conn.cursor()
        c.execute(
            "SELECT id FROM cut_messages"
            " WHERE session_id = ? AND queued = 1 AND content = ? ORDER BY id LIMIT 1",
            (session_id, content),
        )
        r = c.fetchone()
        if r is None:
            return False
        c.execute(
            "INSERT INTO cut_messages (session_id, role, content, tool_json, created_at, images_json)"
            " SELECT session_id, role, content, tool_json, created_at, images_json FROM cut_messages WHERE id = ?",
            (r[0],),
        )
        c.execute("DELETE FROM cut_messages WHERE id = ?", (r[0],))
        self._conn.commit()
        return True

    def get_messages(self, session_id: int) -> list[ChatMessage]:
        c = self._conn.cursor()
        c.execute(
            "SELECT role, content, tool_json, created_at, queued, images_json FROM cut_messages"
            " WHERE session_id = ? ORDER BY queued, id",
            (session_id,),
        )
        return [
            ChatMessage(role=r[0], content=r[1] or "", tool_json=r[2], created_at=r[3], queued=bool(r[4]),
                        images=json.loads(r[5]) if r[5] else [])
            for r in c.fetchall()
        ]

    # ── generation trace ─────────────────────────────────────────

    def append_event(self, session_id: int, event: CutEvent) -> CutEvent:
        """Persist one director step under the session's current turn.

        The turn is the number of user messages started so far (queued ones wait), so the UI can place
        each turn's trace next to the message that started it. An exact repeat
        of the previous event is dropped.
        """
        c = self._conn.cursor()
        c.execute(
            "SELECT COUNT(*) FROM cut_messages WHERE session_id = ? AND role = 'user' AND queued = 0",
            (session_id,),
        )
        turn = int(c.fetchone()[0])
        data_json = json.dumps(event.data, ensure_ascii=False, sort_keys=True) if event.data else None
        key = (turn, event.kind, event.day, event.text, data_json or "")
        if self._last_event.get(session_id) == key:
            return event.model_copy(update={"turn": turn})
        self._last_event[session_id] = key
        now = _now()
        c.execute(
            "INSERT INTO cut_events (session_id, turn, kind, day, text, data_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (session_id, turn, event.kind, event.day, event.text, data_json, now),
        )
        self._conn.commit()
        return event.model_copy(update={"id": int(c.lastrowid or 0), "turn": turn, "created_at": now})

    def get_events(self, session_id: int, after: int = 0) -> list[CutEvent]:
        """The session's trace in order; only events with id > *after*."""
        c = self._conn.cursor()
        c.execute(
            "SELECT id, turn, kind, day, text, data_json, created_at FROM cut_events"
            " WHERE session_id = ? AND id > ? ORDER BY id",
            (session_id, after),
        )
        return [
            CutEvent(
                id=r[0], turn=r[1], kind=r[2], day=r[3] or "", text=r[4] or "",
                data=json.loads(r[5]) if r[5] else {}, created_at=r[6],
            )
            for r in c.fetchall()
        ]

    # ── plans ────────────────────────────────────────────────────

    def save_plan(self, session_id: int, plan: CutPlan) -> None:
        c = self._conn.cursor()
        c.execute(
            "INSERT INTO cut_plans (session_id, plan_json, created_at) VALUES (?, ?, ?)",
            (session_id, json.dumps(plan.model_dump(), ensure_ascii=False), _now()),
        )
        self._conn.commit()

    def get_latest_plan(self, session_id: int) -> CutPlan | None:
        c = self._conn.cursor()
        c.execute(
            "SELECT plan_json FROM cut_plans WHERE session_id = ? ORDER BY id DESC LIMIT 1",
            (session_id,),
        )
        r = c.fetchone()
        if r is None:
            return None
        data: dict[str, Any] = json.loads(r[0])
        return CutPlan(**data)

    def get_plans(self, session_id: int) -> list[CutPlan]:
        c = self._conn.cursor()
        c.execute("SELECT plan_json FROM cut_plans WHERE session_id = ? ORDER BY id", (session_id,))
        return [CutPlan(**json.loads(r[0])) for r in c.fetchall()]

    # ── effects ──────────────────────────────────────────────────

    def save_effects(self, session_id: int, effects: SessionEffects) -> None:
        c = self._conn.cursor()
        c.execute(
            "INSERT OR REPLACE INTO cut_effects (session_id, effects_json) VALUES (?, ?)",
            (session_id, json.dumps(effects.model_dump(), ensure_ascii=False)),
        )
        self._conn.commit()

    def get_effects(self, session_id: int) -> SessionEffects:
        c = self._conn.cursor()
        c.execute("SELECT effects_json FROM cut_effects WHERE session_id = ?", (session_id,))
        r = c.fetchone()
        return SessionEffects(**json.loads(r[0])) if r else SessionEffects()

    def effect_keys(self) -> set[str]:
        """Keys of every effect any session still uses."""
        c = self._conn.cursor()
        c.execute("SELECT effects_json FROM cut_effects")
        return {cue["key"] for r in c.fetchall() for cue in json.loads(r[0])["cues"]}

    # ── Final Cut Pro ────────────────────────────────────────────

    def set_target(self, session_id: int, target: FcpTarget | None) -> None:
        c = self._conn.cursor()
        c.execute("DELETE FROM cut_targets WHERE session_id = ?", (session_id,))
        if target is not None:
            c.execute("INSERT INTO cut_targets (session_id, target_json) VALUES (?, ?)",
                      (session_id, target.model_dump_json()))
        self._conn.commit()

    def get_target(self, session_id: int) -> FcpTarget | None:
        c = self._conn.cursor()
        c.execute("SELECT target_json FROM cut_targets WHERE session_id = ?", (session_id,))
        r = c.fetchone()
        return FcpTarget.model_validate_json(r[0]) if r else None

    def add_edit(self, session_id: int, edit: AssistEdit) -> None:
        c = self._conn.cursor()
        c.execute("INSERT INTO cut_edits (session_id, edit_json, created_at) VALUES (?, ?, ?)",
                  (session_id, edit.model_dump_json(exclude={"id", "created_at"}), _now()))
        self._conn.commit()

    def get_edits(self, session_id: int) -> list[AssistEdit]:
        c = self._conn.cursor()
        c.execute("SELECT id, edit_json, created_at FROM cut_edits WHERE session_id = ? ORDER BY id", (session_id,))
        return [AssistEdit(**{**json.loads(r[1]), "id": r[0], "created_at": r[2]}) for r in c.fetchall()]

    def close(self) -> None:
        self._conn.close()


class MemoryCutSessionStore(SqliteCutSessionStore):
    """In-memory store for fast unit tests."""

    def __init__(self) -> None:
        import sqlite3
        # check_same_thread=False mirrors the app's shared connection so the
        # store works under FastAPI's TestClient threadpool.
        super().__init__(sqlite3.connect(":memory:", check_same_thread=False))
