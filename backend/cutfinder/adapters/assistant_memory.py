"""AssistantMemory — what the user asked the assistant to remember, in one local JSON file.

Shared by every footage library. Only the user's own words are kept, and only
when they say so; the app lists them for editing and deleting.
"""

from __future__ import annotations

import datetime as _dt
import threading
from pathlib import Path

from ..domain.models import MemoryEntry
from ..effects.library import read_json, write_json

# The page and a running turn may use the file at the same time.
_LOCK = threading.RLock()
MAX_CHARS = 500


class AssistantMemory:
    def __init__(self, path: Path) -> None:
        self._path = path

    def entries(self) -> list[MemoryEntry]:
        rows = read_json(self._path).get("entries")
        return [MemoryEntry(**r) for r in rows if isinstance(r, dict) and r.get("text")] if isinstance(rows, list) else []

    def lines(self) -> list[str]:
        return [e.text for e in self.entries()]

    def add(self, text: str) -> MemoryEntry:
        """Keep *text*; something already remembered in the same words stays one entry."""
        text = _tidy(text)
        with _LOCK:
            entries = self.entries()
            same = next((e for e in entries if e.text == text), None)
            if same is not None:
                return same
            entry = MemoryEntry(id=max((e.id for e in entries), default=0) + 1, text=text,
                                created_at=_dt.datetime.now(_dt.timezone.utc).isoformat())
            self._save([*entries, entry])
            return entry

    def update(self, entry_id: int, text: str) -> MemoryEntry:
        text = _tidy(text)
        with _LOCK:
            entries = self.entries()
            changed = self._find(entries, entry_id).model_copy(update={"text": text})
            self._save([changed if e.id == entry_id else e for e in entries])
            return changed

    def delete(self, entry_id: int) -> None:
        with _LOCK:
            entries = self.entries()
            gone = self._find(entries, entry_id)
            self._save([e for e in entries if e != gone])

    @staticmethod
    def _find(entries: list[MemoryEntry], entry_id: int) -> MemoryEntry:
        found = next((e for e in entries if e.id == entry_id), None)
        if found is None:
            raise KeyError(entry_id)
        return found

    def _save(self, entries: list[MemoryEntry]) -> None:
        write_json(self._path, {"entries": [e.model_dump() for e in entries]})


def _tidy(text: str) -> str:
    text = " ".join(text.split())[:MAX_CHARS]
    if not text:
        raise ValueError("nothing to remember")
    return text
