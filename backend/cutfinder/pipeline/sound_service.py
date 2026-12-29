"""SoundService — puts files into the sound library, one by one or cut out of a collection.

A collection is cut into a waiting folder first, so the user can listen, rename
and leave some out before anything reaches the library.
"""

from __future__ import annotations

import re
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..cutplan.prompts import message
from ..domain.models import SoundDef
from ..effects.library import read_json, write_json
from ..ports.sounds import Part, SoundCutter, SoundUnusable
from ..sounds.library import POSTER, SOUND, SoundLibrary

MAX_SOUND_S = 30
MAX_COLLECTION_S = 30 * 60
_WORKERS = 4
_PIECE = "piece-"


@dataclass(frozen=True)
class Piece:
    """One sound cut out of a collection, waiting for the user."""

    key: str
    name: str
    start_s: float
    duration_s: float
    file: Path
    known: str                       # name of the same sound in the library, "" when it is new


def name_of(path: Path) -> str:
    """A readable name from a file name, without what download sites add."""
    name = re.sub(r"[-_ ]*www[._].*$", "", path.stem, flags=re.IGNORECASE)
    name = re.sub(r"[-_\s]+", " ", name).strip()
    name = re.sub(r"^(download|video) | (mp[34]|download|\d{4,})$", "", name, flags=re.IGNORECASE)
    return name or path.stem


class SoundService:
    def __init__(self, library: SoundLibrary, cutter: SoundCutter, *, ui_language: str = "zh") -> None:
        self.library = library
        self._cutter = cutter
        self._lang = ui_language
        self._waiting = library.root / "incoming"
        self._lock = threading.Lock()    # one collection waits at a time

    def explain(self, problem: SoundUnusable) -> str:
        return message(problem.reason, self._lang, **problem.details)

    def add(self, path: Path) -> SoundDef:
        """Put one file into the library; :class:`SoundUnusable` when that is not possible."""
        media = self._cutter.probe(path)
        if media.duration_s > MAX_SOUND_S:
            raise SoundUnusable("sound_too_long", n=round(media.duration_s), limit=MAX_SOUND_S)
        part = self._cutter.whole(path)
        if part is None:
            raise SoundUnusable("sound_silent")
        made = self._folder("file-")
        try:
            gain = self._cutter.write(path, part, made, picture=media.picture)
            # A recording that is there without its picture is worth having again with it.
            known = self._known(made / SOUND, [s for s in self.library.load() if not media.picture or s.kind != "sound"])
            if known:
                raise SoundUnusable("sound_known", name=known)
            kind = "sound" if not media.picture else "card" if _is_card(path, self._cutter.text(made / POSTER)) else "reaction"
            return self.library.add(made, name=name_of(path), kind=kind, gain_db=gain, **_origin(path, part))
        finally:
            shutil.rmtree(made, ignore_errors=True)

    def split(self, path: Path) -> list[Piece]:
        """Cut a collection and let the pieces wait; an earlier collection still waiting is dropped."""
        media = self._cutter.probe(path)
        if media.duration_s > MAX_COLLECTION_S:
            raise SoundUnusable("sound_collection_too_long", limit=MAX_COLLECTION_S // 60)
        with self._lock:
            self._drop_waiting()
            parts = self._cutter.split(path)
            if not parts:
                raise SoundUnusable("sound_silent")
            library = self.library.load()

            def cut(numbered: tuple[int, Part]) -> Piece:
                n, part = numbered
                folder = self._folder(f"{_PIECE}{n:03d}-")
                gain = self._cutter.write(path, part, folder, picture=False)
                name = part.name or message("sound_unnamed", self._lang, n=n)
                write_json(folder / "sound.json", {"name": name, "gain_db": gain, **_origin(path, part)})
                return Piece(folder.name, name, part.start_s, part.end_s - part.start_s, folder / SOUND,
                             self._known(folder / SOUND, library))

            with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
                return list(pool.map(cut, enumerate(parts, start=1)))

    def keep(self, names: dict[str, str]) -> list[SoundDef]:
        """Put the waiting pieces *names* asks for into the library under those names, and drop the rest."""
        with self._lock:
            out = []
            for folder in sorted(self._waiting.glob(_PIECE + "*")):
                if folder.name in names:
                    fields = read_json(folder / "sound.json")
                    fields["name"] = names[folder.name].strip() or fields["name"]
                    out.append(self.library.add(folder, **fields))
            self._drop_waiting()
            return out

    def _known(self, wav: Path, sounds: list[SoundDef]) -> str:
        files = {file: s.name for s in sounds if (file := self.library.file(s))}
        same = self._cutter.same(wav, list(files))
        return files[same] if same else ""

    def _folder(self, prefix: str) -> Path:
        """A new folder on the library's own disk, so a finished sound is moved in at once."""
        self._waiting.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=self._waiting))

    def _drop_waiting(self) -> None:
        for folder in self._waiting.glob(_PIECE + "*"):
            shutil.rmtree(folder, ignore_errors=True)


def _is_card(path: Path, text: str) -> bool:
    """Whether a video is a title card like "two hours later" rather than somebody's reaction."""
    return any(re.search(r"\b(later|earlier|meanwhile)\b|[后後前]$|过了", t, re.IGNORECASE) for t in (name_of(path), text))


def _origin(path: Path, part: Part) -> dict[str, Any]:
    return {"duration_s": round(part.end_s - part.start_s, 2), "origin": path.name, "origin_s": round(part.start_s, 2)}
