"""Ports used by the rough-cut effects: picking moments and rendering."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..domain.models import EffectDef, EffectTweak


@dataclass(frozen=True)
class Line:
    """Something said (or, for B-roll, shown) in the cut, offered to the model."""

    clip_id: int
    start_s: float
    end_s: float
    text: str
    spoken: bool = True


@dataclass(frozen=True)
class Moment:
    """An effect the model proposes for a line."""

    line: int                        # index into the lines offered
    effect: str                      # library effect id, or the key of a new effect
    quote: str = ""                  # the words that trigger it
    text: str = ""                   # caption
    score: float = 0.0


@dataclass(frozen=True)
class NewEffect:
    """An effect the library lacks, described as a new look of a built-in template."""

    key: str
    template: str
    name: str = ""
    use_when: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RenderJob:
    key: str
    clip_path: Path
    at_s: float
    template: str
    params: dict[str, Any]
    text: str
    out_dir: Path
    scene: tuple[Path, float] | None = None  # other footage to show, from this second on
    tweak: EffectTweak = EffectTweak()


@dataclass(frozen=True)
class Rendered:
    overlay: Path                    # the lowest layer
    preview: Path
    poster: Path
    keys: list[tuple[float, float, float, float]]
    layers: list[str] = field(default_factory=list)      # as in :class:`EffectCue`


class EffectUnavailable(RuntimeError):
    """The picture lacks what the effect needs (a face, a person, matching colours)."""


class EffectPicker(Protocol):
    """AI judgement: where an effect helps, and whether the picture agrees."""

    def pick(self, lines: list[Line], effects: list[EffectDef]) -> tuple[list[Moment], list[NewEffect]]:
        """Funny moments among *lines*, each with a library effect or a new one."""

    def review(self, items: list[tuple[Path, str, str]], effects: list[EffectDef]) -> list[str | None]:
        """For each ``(frame, line, effect id)``: the effect that suits the picture, ``None`` to drop it."""


class EffectRenderer(Protocol):
    """Draws one effect for one moment of a clip (the clip is only read)."""

    def frame(self, clip_path: Path, at_s: float, out: Path) -> Path:
        """Write the clip's picture at *at_s* as a JPEG."""

    def render(self, job: RenderJob) -> Rendered:
        """Write the overlay and preview; raises :class:`EffectUnavailable` when it cannot work here."""
