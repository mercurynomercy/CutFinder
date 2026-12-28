"""SwiftVisionAnalyzer — OCR, face boxes and per-person masks via a small macOS Vision helper.

The Swift source ships next to this module and is compiled once with ``swiftc``
into the cache (recompiled when the source changes).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Iterator

from ..domain.models import SubjectMask, TextBox
from ..ports.cover import ImageAnalyzer, Progress

logger = logging.getLogger(__name__)

_SOURCE = Path(__file__).with_name("swift") / "cover_vision.swift"
# Images per process launch (keeps the command line short).
_CHUNK = 100


class SwiftVisionAnalyzer(ImageAnalyzer):
    def __init__(self, cache_dir: Path) -> None:
        self._cache_dir = cache_dir

    def _binary(self) -> Path:
        digest = hashlib.sha256(_SOURCE.read_bytes()).hexdigest()[:12]
        binary = self._cache_dir / f"cover_vision-{digest}"
        if binary.is_file():
            return binary
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        partial = binary.with_suffix(".part")
        try:
            proc = subprocess.run(
                ["swiftc", "-O", str(_SOURCE), "-o", str(partial)],
                capture_output=True, text=True, timeout=600,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("swiftc not found — install the Xcode Command Line Tools") from exc
        if proc.returncode != 0:
            raise RuntimeError(f"could not compile the Vision helper: {proc.stderr.strip()[-500:]}")
        os.replace(partial, binary)
        return binary

    def _run(self, args: list[str]) -> Iterator[dict[str, Any]]:
        """Yield the helper's JSON lines as they arrive."""
        with subprocess.Popen(
            [str(self._binary()), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ) as proc:
            assert proc.stdout is not None
            for line in proc.stdout:
                if line.startswith("{"):
                    yield json.loads(line)
        if proc.returncode != 0:
            raise RuntimeError(f"the Vision helper exited with status {proc.returncode}")

    def text_boxes(self, paths: list[Path], *, progress: Progress | None = None) -> list[list[TextBox]]:
        out: list[list[TextBox]] = []
        for start in range(0, len(paths), _CHUNK):
            for row in self._run(["ocr", *map(str, paths[start:start + _CHUNK])]):
                out.append([TextBox(text=t, y=y, height=h) for t, y, h in row.get("t", [])])
                if progress is not None:
                    progress(len(out) / len(paths))
        if len(out) != len(paths):
            raise RuntimeError("the Vision helper returned an incomplete OCR result")
        return out

    def face_boxes(self, paths: list[Path]) -> list[list[tuple[float, ...]]]:
        """(centre x, centre y, width, height) of each face per image; 0..1, origin bottom-left."""
        return self._faces("faces", paths)

    def face_marks(self, paths: list[Path]) -> list[list[tuple[float, ...]]]:
        """As :meth:`face_boxes`, each followed by x, y of the left eye, the right eye, under the nose,
        the left lower lid and the right lower lid."""
        return self._faces("marks", paths)

    def _faces(self, mode: str, paths: list[Path]) -> list[list[tuple[float, ...]]]:
        out: list[list[tuple[float, ...]]] = []
        for start in range(0, len(paths), _CHUNK):
            for row in self._run([mode, *map(str, paths[start:start + _CHUNK])]):
                out.append([tuple(f) for f in row["f"]])
        if len(out) != len(paths):
            raise RuntimeError("the Vision helper returned an incomplete face result")
        return out

    def subject_masks(self, paths: list[Path], out_dir: Path) -> list[list[SubjectMask]]:
        if not paths:
            return []
        out_dir.mkdir(parents=True, exist_ok=True)
        rows = list(self._run(["mask", str(out_dir), *map(str, paths)]))
        if len(rows) != len(paths):
            raise RuntimeError("the Vision helper returned an incomplete mask result")
        return [
            [
                SubjectMask(mask_path=p["mask"], area=p["area"], top=p["top"], bottom=p["bottom"], x=p["x"], face=p["face"])
                for p in r["people"]
            ]
            for r in rows
        ]
