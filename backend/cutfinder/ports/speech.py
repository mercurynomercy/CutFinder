"""SpeechDetector and Transcriber — speech detection & transcription adapters."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Protocol

import numpy as np

from ..domain.models import Transcript


class SpeechDetector(Protocol):
    """Detect whether a video clip contains human speech (for A/B classification)."""

    def speech_ratio(self, path: Path) -> float:
        """Return a value in [0.0, 1.0] representing the fraction of speech."""


class VocalSeparator(Protocol):
    """Separate vocals from accompaniment (strip BGM before transcription)."""

    def isolate(
        self, path: Path, *, progress: Callable[[float], None] | None = None,
    ) -> np.ndarray:
        """Return whisper-ready 16 kHz mono float32 vocals (accompaniment removed).

        *progress* is an optional callback receiving separation progress as a
        0..1 fraction; when ``None`` no progress is reported (default behaviour).
        """


class Transcriber(Protocol):
    """Transcribe spoken audio in a video file to text (A-roll only)."""

    def transcribe(
        self,
        path: Path,
        *,
        language: str | None = None,
        progress: Callable[..., None] | None = None,
    ) -> Transcript:
        """Transcribe the audio track of *path* into text + segments.

        *language* is an optional language hint (e.g. ``"zh"`` / ``"en"``);
        when ``None`` the implementation falls back to its configured default.
        *progress* is an optional callback receiving overall progress as a
        0..1 fraction; when ``None`` no progress is reported. An implementation
        may pass a second positional arg naming a stage (``"segment"`` = LLM
        subtitle line-breaking).
        """

    def is_model_ready(self) -> bool:
        """Whether the speech model is already on disk (no download needed).

        Cheap, side-effect-free check (no loading, no network). Lets callers
        warn the UI before the first transcription triggers a lazy multi-GB
        model download. Implementations that bundle their model may always
        return ``True``.
        """


class SegmenterUnavailable(Exception):
    """Text server unreachable or timed out — stop asking for this transcription."""


class CueSegmenter(Protocol):
    """Choose subtitle line breaks for a transcript window (text never changes)."""

    def split(self, text: str) -> str | None:
        """Return *text* with `|` inserted at line breaks, or None on a soft failure.

        Raises SegmenterUnavailable on connection error / timeout.
        """
