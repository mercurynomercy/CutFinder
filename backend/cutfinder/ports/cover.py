"""Ports used by the cover generator: frame sampling, image analysis, AI picks and rendering."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Protocol

from ..domain.models import CoverScene, CoverTitle, FrameScore, SubjectMask, TextBox

Progress = Callable[[float], None]


class FrameSampler(Protocol):
    """Sample frames of a video at a fixed interval (the video is only read)."""

    def sample(
        self, path: Path, out_dir: Path, interval_s: float, *, progress: Progress | None = None,
    ) -> list[Path]:
        """Write JPEG frames into *out_dir*, returned in time order."""


class ImageAnalyzer(Protocol):
    """On-device image analysis (text recognition and person masks)."""

    def text_boxes(self, paths: list[Path], *, progress: Progress | None = None) -> list[list[TextBox]]:
        """Recognised text for each image, in the order of *paths*."""

    def subject_masks(self, paths: list[Path], out_dir: Path) -> list[list[SubjectMask]]:
        """One mask per person in each image (empty when there is nobody)."""


class CoverModel(Protocol):
    """AI judgement for covers."""

    def score_frames(
        self, frames: list[tuple[int, Path]], *, progress: Progress | None = None,
    ) -> list[FrameScore]:
        """Rate ``(frame_index, path)`` pairs."""

    def write_titles(
        self, scenes: list[CoverScene], title: str, subtitle: str, *, tokens_per_cover: int = 2000,
    ) -> list[CoverTitle]:
        """One title pair per scene, describing that scene's imagery.

        A non-empty *title* / *subtitle* is kept verbatim.
        """

    def split_titles(self, titles: list[str]) -> list[list[str]]:
        """Each title as one or two lines, broken where a reader would pause."""

    def match_frames(self, title: str, subtitle: str, candidates: list[tuple[int, str]]) -> list[int]:
        """Frame indexes among ``(frame, description)`` *candidates* that fit the typed titles; may be empty."""


class CoverRenderer(Protocol):
    """Compose a collage cover and write its export files."""

    def render(
        self,
        *,
        background: Path,
        background_focus: float,
        cutout: tuple[Path, list[Path]] | None,
        insets: list[tuple[Path, float]],
        title: CoverTitle,
        portrait_title: CoverTitle,
        out_dir: Path,
        variant: int,
    ) -> dict[str, Path]:
        """Return ``"<size>.<ext>"`` -> written file.

        *cutout* is ``(frame, one mask per person, left to right)``; *insets* are ``(frame, focus_x)``.
        *portrait_title* is the portrait cover's wording: with a cut-out it shows only
        the first two insets. *background_focus* is where to crop around for the narrower sizes.
        """
