"""The preview of a cut, with real ffmpeg: footage with and without sound, of different shapes."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from cutfinder.adapters.cut_preview import render_join
from cutfinder.adapters.ffmpeg_probe import FfmpegProbe
from cutfinder.domain.models import CutSide

pytestmark = pytest.mark.integration


def test_joins_the_two_sides(tmp_path: Path) -> None:
    loud, silent = tmp_path / "loud.mov", tmp_path / "silent.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=6", "-f", "lavfi", "-i",
                    "sine=duration=6", "-pix_fmt", "yuv420p", str(loud)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=180x320:rate=50:duration=6", "-pix_fmt", "yuv420p", str(silent)],
                   check=True)
    out = render_join([CutSide(path=str(loud), start_s=1, end_s=3), CutSide(path=str(silent), start_s=4, end_s=5.5)], tmp_path / "x/out.mp4")
    probe = FfmpegProbe().probe_json(out)
    assert {s["codec_type"] for s in probe["streams"]} == {"video", "audio"}
    assert abs(float(probe["format"]["duration"]) - 3.5) < .1
