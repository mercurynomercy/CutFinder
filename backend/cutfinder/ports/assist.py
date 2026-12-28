"""Ports of the assistant that edits Final Cut Pro projects."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..domain.models import EffectDef, Segment


@dataclass(frozen=True)
class Instruction:
    """What the user asks for."""

    op: str                          # "add" | "replace" | "remove" | "" (nothing the assistant can do)
    start_s: float | None = None     # on the timeline, as the user said it
    end_s: float | None = None
    existing: list[int] = field(default_factory=list)  # which of the effects listed to the model are meant
    effect: str = ""                 # library id of the effect to use, when one was named
    text: str = ""                   # the caption the user wants
    count: int = 1


@dataclass(frozen=True)
class Look:
    """One thing said or shown in the range, with its picture."""

    text: str
    spoken: bool
    frame: Path | None = None


@dataclass(frozen=True)
class Suggestion:
    look: int                        # index into the looks offered
    effect: str                      # library effect id
    quote: str = ""
    text: str = ""                   # caption


@dataclass(frozen=True)
class PictureMatch:
    """What a picture the user sent shows, and the library effect closest to it."""

    seen: str
    effect: str = ""                 # library id; "" when nothing is close
    difference: str = ""             # what that effect does differently


class AssistModel(Protocol):
    def match(self, pictures: list[Path], effects: list[EffectDef]) -> PictureMatch:
        """Find the effect the *pictures* show among *effects*."""

    def understand(self, text: str, placed: list[str], effects: list[EffectDef]) -> Instruction:
        """Read an instruction. *placed* describes the effects now on the timeline."""

    def suggest(self, looks: list[Look], effects: list[EffectDef], caption: str) -> list[Suggestion]:
        """The best effects for the range, best first. There should always be one."""


class FootageLines(Protocol):
    def lines(self, path: Path, start_s: float, end_s: float) -> tuple[int, list[Segment], bool]:
        """(clip id or 0, what is said or shown between the two source times, whether it is speech)."""
