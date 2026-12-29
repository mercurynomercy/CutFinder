"""Port used by the sound library: cutting files into sounds."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


class SoundUnusable(RuntimeError):
    """The file cannot go into the library; *reason* is the key of a message for the user."""

    def __init__(self, reason: str, **details: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


@dataclass(frozen=True)
class Media:
    duration_s: float
    picture: bool                    # a real video, not the cover of a song


@dataclass(frozen=True)
class Part:
    """One sound inside a file, without the silence around it."""

    start_s: float
    end_s: float
    name: str = ""                   # as shown in the picture


class SoundCutter(Protocol):
    """Reads any audio or video file (never changes it)."""

    def probe(self, path: Path) -> Media:
        """Raises :class:`SoundUnusable` when it cannot be read or has no sound."""

    def whole(self, path: Path) -> Part | None:
        """The file without the silence at both ends, ``None`` when it is all silent."""

    def split(self, path: Path) -> list[Part]:
        """The sounds of a collection: where the name in the picture changes, else at the pauses."""

    def write(self, path: Path, part: Part, out: Path, *, picture: bool) -> float:
        """Write the part's ``sound.wav`` (and picture files) into *out*; the gain that evens out its loudness."""

    def text(self, picture: Path) -> str:
        """The largest text in the picture."""

    def same(self, wav: Path, others: list[Path]) -> Path | None:
        """The one of *others* that holds the same recording as *wav*; all as written here."""
