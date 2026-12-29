"""SoundLibrary — the user's own sounds on disk, shared by every footage library.

    <root>/library/<id>/sound.json    what it is called and when it suits
    <root>/library/<id>/sound.wav     the sound, without the silence around it
    <root>/library/<id>/picture.mov   the same moment with its picture, for a card or a reaction
    <root>/library/<id>/poster.jpg    one frame of that picture

Final Cut Pro projects link to these files, so an id never changes and a sound
that was used is never deleted. CutFinder ships no sounds: the folder starts empty.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..domain.models import SoundDef
from ..effects.library import read_json, write_json
from ..ports.sounds import SoundUnusable

logger = logging.getLogger(__name__)

SOUND, PICTURE, POSTER = "sound.wav", "picture.mov", "poster.jpg"
_LOCK = threading.RLock()


class SoundLibrary:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._folders = root / "library"

    def load(self) -> list[SoundDef]:
        """Every readable sound that has its file, by name."""
        with _LOCK:
            found = (self._read(path) for path in self._folders.glob("*/sound.json"))
            return sorted((s for s in found if s is not None), key=lambda s: (s.name.lower(), s.id))

    def get(self, sound_id: str) -> SoundDef:
        """``KeyError`` when the library has no such sound."""
        sound = next((s for s in self.load() if s.id == sound_id), None)
        if sound is None:
            raise KeyError(sound_id)
        return sound

    def file(self, sound: SoundDef, name: str = SOUND) -> Path | None:
        path = self._folders / sound.id / name
        return path if path.is_file() else None

    def played_by(self, file: Path) -> SoundDef | None:
        """The sound that *file*, as a project links to it, belongs to."""
        return next((s for s in self.load() if file.parts[-2:] == (s.id, SOUND)), None)

    def add(self, made: Path, **fields: Any) -> SoundDef:
        """Take over the files in the folder *made* as a new sound."""
        sound = SoundDef(id=uuid.uuid4().hex[:12], **fields)
        write_json(made / "sound.json", sound.model_dump())
        with _LOCK:
            self._folders.mkdir(parents=True, exist_ok=True)
            os.replace(made, self._folders / sound.id)
        return sound

    def change(self, sound_id: str, **fields: Any) -> SoundDef:
        """Store new values for some fields; ``KeyError`` when there is no such sound."""
        with _LOCK:
            sound = SoundDef(**{**self.get(sound_id).model_dump(), **fields})
            write_json(self._folders / sound.id / "sound.json", sound.model_dump())
        return sound

    def delete(self, sound_id: str) -> None:
        """Remove a sound no project uses; :class:`SoundUnusable` otherwise."""
        with _LOCK:
            sound = self.get(sound_id)
            if sound.used:
                raise SoundUnusable("sound_in_use")
            shutil.rmtree(self._folders / sound.id)

    def _read(self, path: Path) -> SoundDef | None:
        try:
            sound = SoundDef(**{**read_json(path), "id": path.parent.name})
        except ValidationError as exc:
            logger.warning("Skipping unreadable sound %s: %s", path.parent.name, exc)
            return None
        return sound if self.file(sound) else None
