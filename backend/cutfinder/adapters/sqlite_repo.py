"""SqliteRepository — real SQLite implementation of CatalogRepository.

Uses an in-memory or on-disk :memory: / file-based SQLite connection with
FTS5 full-text search over summary, description and transcript text.

All SQL is written with ``?`` parameterised queries to prevent injection.
"""

from __future__ import annotations

import functools
import json  # noqa: F401 — used throughout for segments_json / JSONB
import sqlite3
import threading
from sqlite3 import IntegrityError, Connection as _Conn  # noqa: F401 — type hints
import datetime as _dt
from pathlib import Path

from typing import Any, Callable, TypeVar

from ..domain.models import (
    AnalysisResult,
    Clip,
    ClipFilter,
    ClipSummary,
    CutSuggestion,
    Job,
    JobFailedItem,
    Tag,
    Transcript,
)


# ── SQL schema (see detailed-design §5) ───────────────────────

def open_catalog(path: Path) -> sqlite3.Connection:
    """The library's database, for the API and the worker thread to share."""
    # Two threads running the same cached statement at once get errors or each other's rows, so none are cached.
    conn = sqlite3.connect(str(path), check_same_thread=False, cached_statements=0)
    # WAL lets readers and the single writer proceed without blocking each other;
    # busy_timeout waits briefly for a momentary lock instead of raising.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


_CREATE_CLIPS = """
CREATE TABLE IF NOT EXISTS clips (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint   TEXT UNIQUE NOT NULL,
    source_path   TEXT    NOT NULL,
    library_path  TEXT,
    roll_type     TEXT    NOT NULL DEFAULT 'a',
    roll_source   TEXT    NOT NULL DEFAULT 'auto',
    capture_time  TEXT,
    date_source   TEXT    NOT NULL DEFAULT 'file',
    duration_s    REAL,
    width         INTEGER,
    height        INTEGER,
    fps           REAL,
    codec         TEXT,
    thumbnail_path TEXT,
    summary       TEXT,
    description   TEXT,
    status        TEXT    NOT NULL DEFAULT 'pending',
    error         TEXT,
    created_at    TEXT    NOT NULL,
    processed_at  TEXT
)"""

_CREATE_TAGS = """
CREATE TABLE IF NOT EXISTS tags (
    id       INTEGER PRIMARY KEY,
    clip_id  INTEGER NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
    name     TEXT    NOT NULL,
    source   TEXT    NOT NULL DEFAULT 'auto',
    UNIQUE(clip_id, name)
)"""

_CREATE_TRANSCRIPTS = """
CREATE TABLE IF NOT EXISTS transcripts (
    clip_id     INTEGER PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
    full_text   TEXT,
    segments_json TEXT
)"""

_CREATE_KEYFRAMES = """
CREATE TABLE IF NOT EXISTS keyframes (
    clip_id    INTEGER NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
    rank       INTEGER NOT NULL,
    start_s    REAL    NOT NULL,
    end_s      REAL    NOT NULL,
    reason     TEXT    NOT NULL DEFAULT '',
    frame_path TEXT,
    source     TEXT    NOT NULL DEFAULT 'vision',
    PRIMARY KEY (clip_id, rank)
)"""

_CREATE_JOBS = """
CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    status       TEXT   NOT NULL DEFAULT 'running',
    total        INTEGER  DEFAULT 0,
    done         INTEGER  DEFAULT 0,
    failed       INTEGER  DEFAULT 0,
    started_at   TEXT,
    finished_at  TEXT,
    error        TEXT
)"""

_CREATE_JOB_FAILED_ITEMS = """
CREATE TABLE IF NOT EXISTS job_failed_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    path        TEXT,
    fingerprint TEXT,
    clip_id     INTEGER,
    error       TEXT
)"""

_CREATE_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS clips_fts USING fts5(
    summary, description, transcript, tokenize=trigram
)"""

# ── FTS5 triggers — keep clips_fts in sync with clips table inserts/updates.
#    Transcript is stored separately (transcripts table), so we only index
#    summary + description here; transcript syncing happens in save_transcript().

_CREATE_FTS_TRIGGER_INS = """
CREATE TRIGGER IF NOT EXISTS clips_fts_insert AFTER INSERT ON clips BEGIN
    REPLACE INTO clips_fts (rowid, summary, description, transcript)
        VALUES (NEW.id, NEW.summary, NEW.description, '');
END"""

_CREATE_FTS_TRIGGER_UPD = """
CREATE TRIGGER IF NOT EXISTS clips_fts_update AFTER UPDATE OF summary, description ON clips BEGIN
    REPLACE INTO clips_fts (rowid, summary, description, transcript)
        VALUES (NEW.id, NEW.summary, NEW.description,
                COALESCE((SELECT full_text FROM transcripts WHERE clip_id = NEW.id), ''));
END"""

_CREATE_FTS_TRIGGER_DEL = """
CREATE TRIGGER IF NOT EXISTS clips_fts_delete AFTER DELETE ON clips BEGIN
    REPLACE INTO clips_fts (rowid, summary, description, transcript)
        VALUES (OLD.id, '', '', '');
END"""

# ── Clip column names (subset of Clip model fields stored in clips table) ─

_CLIP_COLUMNS = [
    "id", "fingerprint", "source_path", "library_path", "roll_type",
    "roll_source",
    "summary",
    "description", "duration_s", "width", "height", "fps", "codec",
    "thumbnail_path", "status", "error", "capture_time", "date_source",
    "created_at", "processed_at",
]


def _clip_columns_sql() -> str:  # noqa: D103
    return ", ".join(_CLIP_COLUMNS)


_F = TypeVar("_F", bound=Callable[..., Any])


def _locked(fn: _F) -> _F:
    """Serialize a public :class:`SqliteRepository` method on ``self._lock``.

    The connection is shared (``check_same_thread=False``) between the
    FastAPI event-loop thread and worker thread-pool threads, with no other
    synchronisation — a multi-statement method (e.g. ``update_analysis``) can
    otherwise be interrupted mid-transaction by another thread's ``commit()``
    (e.g. ``get_clip``'s cursor-closing commit). ``self._lock`` is an
    ``RLock`` so a same-thread nested call into another locked method
    (currently only ``find_by_fingerprint`` -> ``get_clip``) doesn't
    deadlock — a plain ``Lock`` would.
    """

    @functools.wraps(fn)
    def wrapper(self: "SqliteRepository", *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            return fn(self, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


def _fts5_quote(q: str) -> str:
    """Wrap *q* as an FTS5 string literal so MATCH treats it as a literal phrase.

    A bound ``?`` parameter to MATCH is still parsed as FTS5 query syntax (not
    just SQL), so raw user input containing quotes/%%/parens/etc. raises
    ``OperationalError``. Quoting turns any input into a safe phrase match.
    """
    return '"' + q.replace('"', '""') + '"'


# ── Repository implementation ─────────────────────────────────

class SqliteRepository:
    """SQLite-backed CatalogRepository using real SQL.

    Parameters
    ----------
    conn:
        An open ``sqlite3.Connection`` (in-memory or on-disk).  The caller
        owns the connection lifecycle; this class does **not** close it.

    Examples
    --------
    >>> import sqlite3  # doctest: +SKIP
    >>> conn = sqlite3.connect(":memory:")  # doctest: +SKIP
    >>> repo = SqliteRepository(conn)  # doctest: +SKIP
    """

    def __init__(self, conn: _Conn) -> None:
        self._conn = conn
        self._lock = threading.RLock()
        self.execute_schema()

    # ── schema initialisation ────────────────────────────────

    def execute_schema(self) -> None:
        """Create all tables / FTS5 virtual table if they don't exist."""
        c = self._conn.cursor()
        c.execute(_CREATE_CLIPS)
        c.execute(_CREATE_TAGS)
        c.execute(_CREATE_TRANSCRIPTS)
        c.execute(_CREATE_KEYFRAMES)
        c.execute(_CREATE_JOBS)
        c.execute(_CREATE_JOB_FAILED_ITEMS)

        # Migration: older on-disk DBs have a jobs table without `kind`.
        c.execute("PRAGMA table_info(jobs)")
        job_cols = {row[1] for row in c.fetchall()}
        if "kind" not in job_cols:
            c.execute("ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'scan'")
        if "error" not in job_cols:
            c.execute("ALTER TABLE jobs ADD COLUMN error TEXT")

        c.execute(_CREATE_FTS)

        # FTS5 triggers — IF NOT EXISTS so they're idempotent. The update trigger
        # is dropped first so on-disk DBs pick up the fixed definition (an older
        # version wiped the transcript column on any summary/description update).
        c.execute(_CREATE_FTS_TRIGGER_INS)
        c.execute("DROP TRIGGER IF EXISTS clips_fts_update")
        c.execute(_CREATE_FTS_TRIGGER_UPD)
        c.execute(_CREATE_FTS_TRIGGER_DEL)

        # Self-heal FTS rows whose transcript was wiped by the old trigger:
        # re-index the transcript text for clips that still have one. Idempotent —
        # after the first run this matches nothing.
        c.execute("""
            INSERT OR REPLACE INTO clips_fts (rowid, summary, description, transcript)
            SELECT c.id, COALESCE(c.summary, ''), COALESCE(c.description, ''), t.full_text
            FROM clips c JOIN transcripts t ON t.clip_id = c.id
            WHERE t.full_text <> ''
              AND COALESCE((SELECT transcript FROM clips_fts f WHERE f.rowid = c.id), '') = ''
        """)

        self._conn.commit()

    # ── helpers / internal queries ───────────────────────────

    def _row_to_clip_summary(self, row: tuple[Any, ...]) -> ClipSummary:
        """Convert a DB row to :class:`ClipSummary`.

        Rows include the standard clip columns plus a trailing ``has_keyframes``
        flag (see the ``EXISTS(...)`` in :meth:`query_clips` / :meth:`search`).
        """
        n = len(_CLIP_COLUMNS)
        data = dict(zip(_CLIP_COLUMNS, row[:n]))
        if len(row) > n:
            data["has_keyframes"] = bool(row[n])
        return ClipSummary(**data)

    @staticmethod
    def _select_clip_summary_sql(where: str = "") -> str:
        """``SELECT`` for clip-summary rows incl. a trailing has_keyframes flag."""
        kf = "EXISTS(SELECT 1 FROM keyframes k WHERE k.clip_id = clips.id)"
        tail = f" WHERE {where}" if where else ""
        return f"SELECT {_clip_columns_sql()}, {kf} FROM clips{tail}"

    # ── Clip CRUD ────────────────────────────────────────────

    @_locked
    def exists_fingerprint(self, fp: str) -> bool:
        c = self._conn.cursor()
        c.execute("SELECT 1 FROM clips WHERE fingerprint = ?", (fp,))
        return c.fetchone() is not None

    @_locked
    def upsert_clip(self, clip: Clip) -> int:
        c = self._conn.cursor()

        # Try insert; if fingerprint already exists, fall through to update.
        try:
            c.execute("""
                INSERT INTO clips (
                    fingerprint, source_path, library_path, roll_type,
                    roll_source, capture_time, date_source, duration_s,
                    width, height, fps, codec, thumbnail_path, summary,
                    description, status, error, created_at, processed_at
                ) VALUES (
                    ?,?,?,?,?,?, ?,?,?,? , ? , ?, ?, ?,  ?, ?, ?, ?, ?
                )
            """, (
                clip.fingerprint, clip.source_path, clip.library_path,
                clip.roll_type, clip.roll_source,
                clip.capture_time.isoformat() if clip.capture_time else None,
                clip.date_source, clip.duration_s, clip.width, clip.height,
                clip.fps, clip.codec, clip.thumbnail_path, clip.summary,
                clip.description, clip.status, clip.error,
                clip.created_at, clip.processed_at,
            ))

        except IntegrityError:
            # Fingerprint already exists — UPDATE the existing row.
            c.execute(
                "UPDATE clips SET source_path=?, library_path=?, roll_type=?, roll_source=?,"
                " capture_time=?, date_source=?, duration_s=?, width=?, height=?, fps=?,"
                " codec=?, thumbnail_path=?, summary=?, description=?, status=?, error=?,"
                " created_at=?, processed_at=?"
                " WHERE fingerprint=?",
                (clip.source_path, clip.library_path, clip.roll_type, clip.roll_source,
                 clip.capture_time.isoformat() if clip.capture_time else None,
                 clip.date_source, clip.duration_s, clip.width, clip.height,
                 clip.fps, clip.codec, clip.thumbnail_path, clip.summary,
                 clip.description, clip.status, clip.error,
                 clip.created_at, clip.processed_at, clip.fingerprint),
            )
        self._conn.commit()
        return int(c.execute("SELECT id FROM clips WHERE fingerprint = ?", (clip.fingerprint,)).fetchone()[0])

    @_locked
    def get_clip(self, clip_id: int) -> Clip | None:
        c = self._conn.cursor()
        c.execute(f"SELECT {_clip_columns_sql()} FROM clips WHERE id = ?", (clip_id,))
        row = c.fetchone()
        if row is None:
            return None

        data = dict(zip(_CLIP_COLUMNS, row))
        # Parse capture_time back to datetime if present.
        ct = data.get("capture_time")
        if isinstance(ct, str):
            try:
                data["capture_time"] = _dt.datetime.fromisoformat(ct)
            except (ValueError, TypeError):
                pass

        # Load tags.
        c.execute("SELECT name, source FROM tags WHERE clip_id = ?", (clip_id,))
        data["tags"] = [Tag(name=r[0], source=r[1]) for r in c.fetchall()]

        # Load transcript.
        c.execute("SELECT full_text, segments_json FROM transcripts WHERE clip_id = ?", (clip_id,))
        tr_row = c.fetchone()
        if tr_row:
            segments_raw = json.loads(tr_row[1]) if tr_row[1] else []
            from ..domain.models import Segment  # avoid top-level circularity in tests
            data["transcript"] = Transcript(
                full_text=tr_row[0] or "",
                segments=[Segment(**s) for s in segments_raw],
            )
        else:
            data["transcript"] = None

        # Build and return a Clip model.
        clip = Clip(**data)
        self._conn.commit()  # close any open cursors on this connection.
        return clip

    @_locked
    def find_by_fingerprint(self, fp: str) -> Clip | None:
        c = self._conn.cursor()
        c.execute("SELECT id FROM clips WHERE fingerprint = ?", (fp,))
        row = c.fetchone()
        if row is None:
            return None
        return self.get_clip(row[0])

    @_locked
    def find_by_path(self, path: str) -> Clip | None:
        c = self._conn.cursor()
        c.execute("SELECT id FROM clips WHERE library_path = ? OR source_path = ? LIMIT 1", (path, path))
        row = c.fetchone()
        return self.get_clip(row[0]) if row is not None else None

    @_locked
    def set_library_path(self, clip_id: int, library_path: str) -> None:
        c = self._conn.cursor()
        c.execute("UPDATE clips SET library_path = ? WHERE id = ?", (library_path, clip_id))
        self._conn.commit()

    @_locked
    def delete_clip(self, clip_id: int) -> None:
        c = self._conn.cursor()
        # Foreign-key cascade may be off (PRAGMA), so clear child rows explicitly.
        c.execute("DELETE FROM keyframes WHERE clip_id = ?", (clip_id,))
        c.execute("DELETE FROM transcripts WHERE clip_id = ?", (clip_id,))
        c.execute("DELETE FROM clips WHERE id = ?", (clip_id,))
        # Remove from FTS index (keyed by rowid = clips.id) *after* deleting the
        # clip: the clips_fts_delete trigger re-inserts an empty row on DELETE,
        # so this must run last to fully drop it.
        c.execute("DELETE FROM clips_fts WHERE rowid = ?", (clip_id,))
        self._conn.commit()

    # ── Query / Filter / Search (FTS5) ─────────────────────

    @_locked
    def query_clips(self, f: ClipFilter) -> list[ClipSummary]:
        """List clips matching optional filters."""
        c = self._conn.cursor()

        conditions: list[str] = []
        params: list[object] = []

        if f.date is not None:
            conditions.append("date(capture_time) = ? OR date(created_at) = ?")  # capture or creation
            params.extend([f.date, f.date])

        if hasattr(f, "roll_type") and f.roll_type is not None:
            conditions.append("roll_type = ?")
            params.append(f.roll_type)

        if hasattr(f, "tag") and f.tag is not None:
            conditions.append("id IN (SELECT clip_id FROM tags WHERE name = ?)")
            params.append(f.tag)

        where = " AND ".join(conditions)
        sql = self._select_clip_summary_sql(where) + " ORDER BY id"
        c.execute(sql, params)

        return [self._row_to_clip_summary(r) for r in c.fetchall()]

    @_locked
    def search(self, q: str) -> list[ClipSummary]:
        """Full-text search across summary + description + transcript via FTS5.

        Uses the trigram tokenizer which properly handles CJK text (each
        character is a searchable unit). For queries shorter than 3 characters,
        falls back to LIKE since trigram requires at least a 3-char n-gram.
        """

        c = self._conn.cursor()
        trimmed = q.strip()
        if not trimmed:
            return []

        # FTS5 trigram tokenizer requires queries >= 3 chars.
        if len(trimmed) >= 3:
            sql = self._select_clip_summary_sql(
                "id IN (SELECT rowid FROM clips_fts WHERE clips_fts MATCH ? ORDER BY rank)"
            )
            c.execute(sql, (_fts5_quote(trimmed),))
        else:
            # Short-query fallback (trigram needs ≥3 chars): LIKE across summary, description and transcript.
            sql = self._select_clip_summary_sql(
                "summary LIKE ? OR description LIKE ?"
                " OR id IN (SELECT t.clip_id FROM transcripts t WHERE t.full_text LIKE ?)"
            )
            c.execute(sql, (f"%{trimmed}%", f"%{trimmed}%", f"%{trimmed}%"))

        results = [self._row_to_clip_summary(r) for r in c.fetchall()]
        return results

    # ── Tags (per-clip) ─────────────────────────────────────

    @_locked
    def get_tags(self, clip_id: int) -> list[Tag]:
        c = self._conn.cursor()
        c.execute("SELECT name, source FROM tags WHERE clip_id = ?", (clip_id,))
        return [Tag(name=r[0], source=r[1]) for r in c.fetchall()]

    @_locked
    def set_tags(self, clip_id: int, tags: list[Tag]) -> None:
        c = self._conn.cursor()
        c.execute("DELETE FROM tags WHERE clip_id = ?", (clip_id,))
        if tags:
            c.executemany(
                "INSERT INTO tags (clip_id, name, source) VALUES (?, ?, ?)",
                [(clip_id, t.name, t.source) for t in tags],
            )

        self._conn.commit()

    @_locked
    def add_tag(self, clip_id: int, tag_name: str) -> None:
        c = self._conn.cursor()
        try:
            c.execute(
                "INSERT INTO tags (clip_id, name, source) VALUES (?, ?, 'manual')",
                (clip_id, tag_name),
            )
        except IntegrityError:
            pass  # already exists — idempotent.

        self._conn.commit()

    @_locked
    def remove_tag(self, clip_id: int, tag_name: str) -> None:
        c = self._conn.cursor()
        c.execute("DELETE FROM tags WHERE clip_id = ? AND name = ?", (clip_id, tag_name))
        self._conn.commit()

    # ── Roll correction ───────────────────────────────────────

    @_locked
    def correct_roll(self, clip_id: int, roll: str) -> None:
        c = self._conn.cursor()
        c.execute(
            "UPDATE clips SET roll_type = ?, roll_source = 'manual' WHERE id = ?",
            (roll, clip_id),
        )
        self._conn.commit()

    @_locked
    def set_status(self, clip_id: int, status: str) -> None:
        c = self._conn.cursor()
        c.execute("UPDATE clips SET status = ? WHERE id = ?", (status, clip_id))
        self._conn.commit()

    # ── Re-analyze: update only AI-generated fields ───────────

    @_locked
    def update_analysis(self, clip_id: int, r: AnalysisResult) -> None:
        """Update transcript/summary/vision fields and auto-tags only.

        Manual tags (source='manual') are preserved; manual roll corrections
        (roll_source='manual') prevent the roll_type from being overwritten.
        """
        c = self._conn.cursor()

        # Only update roll_type if not manually set.
        c.execute("SELECT roll_source, roll_type FROM clips WHERE id = ?", (clip_id,))
        row = c.fetchone()
        if row is None:
            return  # clip doesn't exist — silently skip.

        roll_source, current_roll = row
        new_roll: str = r.roll_type

        if roll_source != "manual":
            c.execute("UPDATE clips SET roll_type = ? WHERE id = ?", (new_roll, clip_id))

        # Update transcript if present.
        new_transcript = getattr(r, "transcript", None)
        if new_transcript is not None and isinstance(new_transcript, Transcript):
            c.execute("""
                INSERT INTO transcripts (clip_id, full_text, segments_json)
                VALUES (?, ?, ?)
                ON CONFLICT(clip_id) DO UPDATE SET
                    full_text = excluded.full_text,
                    segments_json = excluded.segments_json
            """, (clip_id, new_transcript.full_text or "", json.dumps(
                [dict(start_s=s.start_s, end_s=s.end_s, text=s.text) for s in new_transcript.segments]
            )))

        # Update summary (A-roll).
        sr = getattr(r, "summary_result", None)
        if sr is not None and hasattr(sr, "summary") and sr.summary:
            c.execute("UPDATE clips SET summary = ? WHERE id = ?", (sr.summary, clip_id))

        # Update description (B-roll).
        vr = getattr(r, "vision_result", None)
        if vr is not None and hasattr(vr, "description") and vr.description:
            c.execute("UPDATE clips SET description = ? WHERE id = ?", (vr.description, clip_id))

        # Update tags — preserve manual ones, replace auto.
        if hasattr(r, "vision_result") and vr is not None:
            auto_tags = [Tag(name=t, source="auto") for t in vr.tags]
        elif hasattr(r, "summary_result") and sr is not None:
            auto_tags = [Tag(name=t, source="auto") for t in sr.tags]
        else:
            auto_tags = []

        if auto_tags:
            # Remove old auto tags first, then insert the new ones. A regenerated
            # auto tag whose name collides with an existing manual tag would
            # violate UNIQUE(clip_id, name) — OR IGNORE skips it, so manual wins.
            c.execute("DELETE FROM tags WHERE clip_id = ? AND source = 'auto'", (clip_id,))
            c.executemany(
                "INSERT OR IGNORE INTO tags (clip_id, name, source) VALUES (?, ?, ?)",
                [(clip_id, t.name, t.source) for t in auto_tags],
            )

        # Update processed_at.
        now = _dt.datetime.now(_dt.timezone.utc).isoformat()
        c.execute("UPDATE clips SET processed_at = ? WHERE id = ?", (now, clip_id))

        self._conn.commit()

    # ── Transcript ────────────────────────────────────────────

    @_locked
    def save_transcript(self, clip_id: int, t: Transcript) -> None:
        c = self._conn.cursor()
        segments_json = json.dumps(
            [dict(start_s=s.start_s, end_s=s.end_s, text=s.text) for s in t.segments]
        ) if hasattr(t, "segments") else ""

        c.execute("""
            INSERT INTO transcripts (clip_id, full_text, segments_json)
            VALUES (?, ?, ?)
            ON CONFLICT(clip_id) DO UPDATE SET
                full_text = excluded.full_text,
                segments_json = excluded.segments_json
        """, (clip_id, t.full_text or "", segments_json))

        self._sync_fts_transcript(clip_id)
        self._conn.commit()

    @_locked
    def get_transcript(self, clip_id: int) -> Transcript | None:
        c = self._conn.cursor()
        c.execute("SELECT full_text, segments_json FROM transcripts WHERE clip_id = ?", (clip_id,))
        row = c.fetchone()
        if row is None:
            return None

        segments_raw = json.loads(row[1]) if row[1] else []
        from ..domain.models import Segment
        return Transcript(
            full_text=row[0] or "",
            segments=[Segment(**s) for s in segments_raw],
        )

    def _sync_fts_transcript(self, clip_id: int) -> None:
        """Re-sync a single clip's transcript into the FTS index."""
        c = self._conn.cursor()

        # Get summary and description for the FTS row.
        c.execute("SELECT summary, description FROM clips WHERE id = ?", (clip_id,))
        clip_row = c.fetchone()

        if not clip_row:
            return  # shouldn't happen, but be safe.

        summary_text = clip_row[0] or ""
        desc_text = clip_row[1] or ""

        # Get transcript text.
        c.execute("SELECT full_text FROM transcripts WHERE clip_id = ?", (clip_id,))
        tr_row = c.fetchone()
        transcript_text = tr_row[0] if tr_row and tr_row[0] else ""

        # Upsert into FTS.
        c.execute("""
            INSERT OR REPLACE INTO clips_fts (rowid, summary, description, transcript)
            VALUES (?, ?, ?, ?)
        """, (clip_id, summary_text, desc_text, transcript_text))

    # ── Keyframe suggestions (req 8) ──────────────────────────

    @_locked
    def save_keyframes(self, clip_id: int, suggestions: list[CutSuggestion]) -> None:
        c = self._conn.cursor()
        c.execute("DELETE FROM keyframes WHERE clip_id = ?", (clip_id,))
        if suggestions:
            c.executemany(
                "INSERT INTO keyframes (clip_id, rank, start_s, end_s, reason, frame_path, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (clip_id, s.rank, s.start_s, s.end_s, s.reason, s.frame_path, s.source)
                    for s in suggestions
                ],
            )
        self._conn.commit()

    @_locked
    def get_keyframes(self, clip_id: int) -> list[CutSuggestion]:
        c = self._conn.cursor()
        c.execute(
            "SELECT rank, start_s, end_s, reason, frame_path, source"
            " FROM keyframes WHERE clip_id = ? ORDER BY rank",
            (clip_id,),
        )
        return [
            CutSuggestion(
                rank=r[0], start_s=r[1], end_s=r[2], reason=r[3] or "",
                frame_path=r[4], source=r[5] or "vision",
            )
            for r in c.fetchall()
        ]

    @_locked
    def clear_keyframes(self, clip_id: int) -> None:
        c = self._conn.cursor()
        c.execute("DELETE FROM keyframes WHERE clip_id = ?", (clip_id,))
        self._conn.commit()

    @_locked
    def clip_ids_without_keyframes(self) -> list[int]:
        c = self._conn.cursor()
        # Photos have no keyframes (no timeline), so they are excluded — both the
        # post-scan auto-queue and "suggest all" skip them.
        c.execute(
            "SELECT id FROM clips"
            " WHERE status IN ('done', 'partial')"
            " AND roll_type != 'photo'"
            " AND id NOT IN (SELECT DISTINCT clip_id FROM keyframes)"
            " ORDER BY id",
        )
        return [int(r[0]) for r in c.fetchall()]

    # ── Job CRUD ──────────────────────────────────────────────

    @_locked
    def create_job(self, total: int, kind: str = "scan") -> Job:
        c = self._conn.cursor()
        now = _dt.datetime.now(_dt.timezone.utc).isoformat()
        c.execute("""
            INSERT INTO jobs (status, kind, total, done, failed, started_at)
            VALUES ('queued', ?, ?, 0, 0, ?)
        """, (kind, total, now))
        self._conn.commit()

        job_id = c.execute("SELECT id FROM jobs ORDER BY id DESC LIMIT 1").fetchone()[0]
        return Job(id=job_id, status="queued", kind=kind, total=total, done=0, failed=0, started_at=now)

    @_locked
    def update_job(self, job_id: int, **fields: Any) -> None:
        if not fields:
            return

        set_parts = [f"{k} = ?" for k in fields]
        values = list(fields.values())
        # ISO-format any datetime objects.
        for i, v in enumerate(values):
            if isinstance(v, _dt.datetime):
                values[i] = v.isoformat()

        sql = f"UPDATE jobs SET {', '.join(set_parts)} WHERE id = ?"
        values.append(job_id)

        c = self._conn.cursor()
        c.execute(sql, values)

        # Auto-set finished_at if status changed to a terminal state.
        new_status = fields.get("status")
        if new_status in ("done", "failed", "cancelled"):
            c.execute("UPDATE jobs SET finished_at = ? WHERE id = ?", (
                _dt.datetime.now(_dt.timezone.utc).isoformat(), job_id,
            ))

        self._conn.commit()

    @_locked
    def get_job(self, job_id: int) -> Job | None:
        c = self._conn.cursor()
        c.execute("""
            SELECT id, status, total, done, failed, started_at, finished_at, kind, error
            FROM jobs WHERE id = ?
        """, (job_id,))
        row = c.fetchone()
        if row is None:
            return None

        return Job(
            id=row[0], status=row[1], total=row[2] or 0,
            done=row[3] or 0, failed=row[4] or 0,
            started_at=row[5], finished_at=row[6], kind=row[7] or "scan",
            error=row[8],
        )

    @_locked
    def list_jobs(self, limit: int | None = None) -> list[Job]:
        c = self._conn.cursor()
        sql = """
            SELECT id, status, total, done, failed, started_at, finished_at, kind, error
            FROM jobs ORDER BY id DESC
        """
        if limit is not None:
            sql += " LIMIT ?"
            c.execute(sql, (limit,))
        else:
            c.execute(sql)
        return [
            Job(
                id=row[0], status=row[1], total=row[2] or 0,
                done=row[3] or 0, failed=row[4] or 0,
                started_at=row[5], finished_at=row[6], kind=row[7] or "scan",
                error=row[8],
            )
            for row in c.fetchall()
        ]

    @_locked
    def delete_job(self, job_id: int) -> None:
        c = self._conn.cursor()
        c.execute("DELETE FROM job_failed_items WHERE job_id = ?", (job_id,))
        c.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        self._conn.commit()

    @_locked
    def reset_interrupted_jobs(self) -> int:
        c = self._conn.cursor()
        c.execute(
            "UPDATE jobs SET status = 'paused'"
            " WHERE status IN ('queued', 'running', 'pending')"
        )
        self._conn.commit()
        return c.rowcount

    @_locked
    def record_failed_item(self, item: JobFailedItem) -> None:
        c = self._conn.cursor()
        c.execute("""
            INSERT INTO job_failed_items (job_id, kind, path, fingerprint, clip_id, error)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (item.job_id, item.kind, item.path, item.fingerprint, item.clip_id, item.error))
        self._conn.commit()

    @_locked
    def get_failed_items(self, job_id: int) -> list[JobFailedItem]:
        c = self._conn.cursor()
        c.execute("""
            SELECT job_id, kind, path, fingerprint, clip_id, error
            FROM job_failed_items WHERE job_id = ? ORDER BY id
        """, (job_id,))
        return [
            JobFailedItem(
                job_id=row[0], kind=row[1], path=row[2],
                fingerprint=row[3], clip_id=row[4], error=row[5],
            )
            for row in c.fetchall()
        ]

    @_locked
    def clear_failed_items(self, job_id: int) -> None:
        c = self._conn.cursor()
        c.execute("DELETE FROM job_failed_items WHERE job_id = ?", (job_id,))
        self._conn.commit()

    @_locked
    def close(self) -> None:
        """Close the underlying connection.  Idempotent (sqlite3 allows it)."""
        self._conn.close()


# ── In-memory convenience wrapper (tests) ─────────────────────

class MemoryRepository(SqliteRepository):
    """In-memory SQLite repository — fast, no external dependencies."""

    def __init__(self) -> None:
        import sqlite3 as _sqlite3  # local to avoid circular imports in test env.
        conn = _sqlite3.connect(":memory:")
        super().__init__(conn)
