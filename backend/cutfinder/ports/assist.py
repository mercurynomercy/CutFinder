"""Ports of the assistant that edits Final Cut Pro projects."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..domain.models import EffectDef, Segment


@dataclass(frozen=True)
class Instruction:
    """What the user asks for."""

    op: str                          # "add" | "replace" | "remove" | "adjust" (effects) | "cut" | "" (nothing the assistant can do)
    start_s: float | None = None     # on the timeline, as the user said it
    end_s: float | None = None
    existing: list[int] = field(default_factory=list)  # which of the effects listed to the model are meant
    effect: str = ""                 # library id of the effect to use, when one was named
    also: list[str] = field(default_factory=list)      # more of them, wanted at the same place
    text: str = ""                   # the caption the user wants
    count: int = 1
    colour: str = ""                 # "#RRGGBB" the caption should have
    leave_out: list[str] = field(default_factory=list)  # names of parts of the effect that should go
    behind: bool = False             # it should be behind the people
    other: list[str] = field(default_factory=list)      # what else should be different, in the user's words


@dataclass(frozen=True)
class CutRequest:
    """One cut as the user described it. Times are on the timeline, clips are numbers from the list given, from 0."""

    op: str                          # "delete" | "trim" | "split" | "move"
    start_s: float | None = None
    end_s: float | None = None
    clip: int | None = None
    edge: str = "end"                # which end of the clip a trim shortens: "start" | "end"
    seconds: float | None = None     # how much a trim takes away; less than 0 to lengthen
    keep_s: float | None = None      # or how much it leaves
    to_s: float | None = None
    to: str = ""                     # "start" | "end" of the timeline, "before" | "after" the clip *to_clip*
    to_clip: int | None = None
    leave_gap: bool = False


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

    def cuts(self, text: str, clips: list[str], before: list[str]) -> list[CutRequest]:
        """Read a request to cut the timeline. *clips* describes its clips, *before* the cuts proposed so far."""

    def suggest(self, looks: list[Look], effects: list[EffectDef], caption: str) -> list[Suggestion]:
        """The best effects for the range, best first. There should always be one."""


class FootageLines(Protocol):
    def lines(self, path: Path, start_s: float, end_s: float) -> tuple[int, list[Segment], bool]:
        """(clip id or 0, what is said or shown between the two source times, whether it is speech)."""
