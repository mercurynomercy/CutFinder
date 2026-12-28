"""What is said in a part of a file: from the catalog, else transcribed on the spot."""

from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path

from ..domain.models import Segment
from ..pipeline.scanner import _compute_fingerprint
from ..ports.repository import CatalogRepository
from ..ports.speech import SpeechDetector, Transcriber

logger = logging.getLogger(__name__)

_MARGIN_S = 1.0                      # so that a word at the edge is heard whole
_MIN_SPEECH = .05


class CatalogFootageLines:
    """:class:`FootageLines` on the catalog. Files it does not know are only listened to, never added or copied."""

    def __init__(self, repository: CatalogRepository, transcriber: Transcriber, detector: SpeechDetector) -> None:
        self._repo = repository
        self._transcriber = transcriber
        self._detector = detector
        self._heard: dict[tuple[str, int, float, float], list[Segment]] = {}

    def lines(self, path: Path, start_s: float, end_s: float) -> tuple[int, list[Segment], bool]:
        clip = self._repo.find_by_path(str(path)) or self._repo.find_by_fingerprint(_compute_fingerprint(path))
        clip_id = clip.id or 0 if clip is not None else 0
        if clip is not None:
            transcript = self._repo.get_transcript(clip_id)
            said = [s for s in transcript.segments if s.end_s > start_s and s.start_s < end_s] if transcript else []
            if said:
                return clip_id, said, True
            if clip.description:
                return clip_id, [Segment(start_s=start_s, end_s=end_s, text=clip.description)], False
            if transcript is not None:
                return clip_id, [], True
        return clip_id, self._listen(path, start_s, end_s), True

    def _listen(self, path: Path, start_s: float, end_s: float) -> list[Segment]:
        key = (str(path), path.stat().st_mtime_ns, round(start_s, 1), round(end_s, 1))
        if key not in self._heard:
            begin = max(0.0, start_s - _MARGIN_S)
            with tempfile.TemporaryDirectory(prefix="cutfinder-listen-") as tmp:
                sound = Path(tmp) / "part.wav"
                done = subprocess.run(
                    ["ffmpeg", "-v", "error", "-ss", f"{begin:.3f}", "-i", str(path), "-t", f"{end_s + _MARGIN_S - begin:.3f}",
                     "-vn", "-ac", "1", "-ar", "16000", str(sound)], capture_output=True, text=True)
                if done.returncode or not sound.is_file():   # no sound track
                    logger.info("Nothing to hear in %s: %s", path.name, done.stderr.strip()[-200:])
                    return []
                if self._detector.speech_ratio(sound) < _MIN_SPEECH:
                    heard: list[Segment] = []  # speech models invent words for silence
                else:
                    heard = list(self._transcriber.transcribe(sound).segments)
            self._heard[key] = [s.model_copy(update={"start_s": s.start_s + begin, "end_s": s.end_s + begin})
                                for s in heard]
        return [s for s in self._heard[key] if s.end_s > start_s and s.start_s < end_s]
