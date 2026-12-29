"""FfmpegSoundCutter — takes single sounds out of audio and video files.

A collection usually shows the name of each sound in the picture. The picture is
still while a sound plays, so only one frame per still stretch has to be read;
where the name changes, the nearest pause in the sound is the cut.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
import wave
from collections import Counter
from functools import lru_cache
from pathlib import Path
from string import capwords
from typing import Any

import numpy as np
import numpy.typing as npt
from scipy.signal import fftconvolve

from ..domain.models import TextBox
from ..ports.cover import ImageAnalyzer
from ..ports.sounds import Media, Part, SoundUnusable
from ..sounds.library import PICTURE, POSTER, SOUND
from .ffmpeg_media import _color_matrix

logger = logging.getLogger(__name__)

Samples = npt.NDArray[np.float32]

_RATE = 48000
_HOP = _RATE // 100                  # levels are measured every 10 ms
_SILENT_DB, _QUIET_DB = -60.0, -45.0
_PAUSE_S = .3                        # between two sounds of a collection without names
_TARGET_LUFS, _PEAK_DB = -16.0, -1.0
_GAIN = (-24.0, 12.0)
_FPS, _SMALL = 10, (160, 90)         # for finding changes in the picture


def _run(args: list[str], data: bytes = b"") -> bytes:
    done = subprocess.run(  # noqa: S603 — ffmpeg is a trusted local tool
        ["ffmpeg", "-v", "error", "-y", *args], input=data, capture_output=True)
    if done.returncode != 0:
        logger.warning("ffmpeg failed: %s", done.stderr.decode(errors="replace").strip()[-300:])
        raise SoundUnusable("sound_unreadable")
    return done.stdout


def _samples(path: Path, part: Part | None = None) -> Samples:
    span = ["-ss", f"{part.start_s:.3f}", "-t", f"{part.end_s - part.start_s:.3f}"] if part else []
    raw = _run([*span, "-i", str(path), "-map", "0:a:0", "-f", "f32le", "-ac", "2", "-ar", str(_RATE), "-"])
    return np.frombuffer(raw, dtype="<f4").reshape(-1, 2)


@lru_cache(maxsize=512)
def _rough(wav: Path) -> npt.NDArray[np.float64]:
    """A written sound at 8 kHz, enough to recognise it. Written sounds never change."""
    with wave.open(str(wav)) as file:
        sound = np.frombuffer(file.readframes(file.getnframes()), dtype="<i2").astype(np.float64) / 32768
    step = 2 * _RATE // 8000
    return np.asarray(sound[:len(sound) // step * step].reshape(-1, step).mean(axis=1))


def _levels(sound: Samples) -> npt.NDArray[np.float64]:
    """The level of each 10 ms in dB."""
    count = len(sound) // _HOP
    blocks = sound[:count * _HOP].astype(np.float64).reshape(count, -1)
    return np.asarray(20 * np.log10(np.sqrt((blocks ** 2).mean(axis=1)) + 1e-9))


def _trimmed(levels: npt.NDArray[np.float64], start: int, end: int) -> tuple[int, int] | None:
    """The audible part of ``levels[start:end]``, with a little room for the attack and the tail."""
    part = levels[start:end]
    if not len(part) or part.max() < _SILENT_DB:
        return None
    heard = np.flatnonzero(part > max(_SILENT_DB, part.max() + _QUIET_DB))
    return start + max(0, int(heard[0]) - 1), min(end, start + int(heard[-1]) + 4)


def _pauses(levels: npt.NDArray[np.float64]) -> list[tuple[int, int]]:
    """Stretches that are quiet, as (first, last)."""
    quiet = np.flatnonzero(levels < _QUIET_DB)
    if not len(quiet):
        return []
    return [(int(r[0]), int(r[-1])) for r in np.split(quiet, np.flatnonzero(np.diff(quiet) > 1) + 1)]


def _cut_near(levels: npt.NDArray[np.float64], at: int) -> int:
    """Where to cut when the picture changes at *at*: a pause close by, else the quietest moment."""
    low, high = max(0, at - 45), min(len(levels), at + 30)
    near = _pauses(levels[low:high])
    if near:
        # A long pause a little further away is a better place than a short dip.
        spots = [(abs(min(max(at - low, a), b) - (at - low)) - (b - a) * .05, min(max(at - low, a), b)) for a, b in near]
        return low + min(spots)[1]
    low, high = max(0, at - 15), min(len(levels), at + 10)
    return low + int(np.argmin(levels[low:high])) if high > low else at


def _title(boxes: list[TextBox], ignore: set[str]) -> str:
    """The largest text of a frame; lines of about its size belong to it."""
    boxes = [b for b in boxes if b.text.strip() and b.text.strip().lower() not in ignore]
    if not boxes:
        return ""
    largest = max(b.height for b in boxes)
    lines = [b.text.strip() for b in sorted(boxes, key=lambda b: -b.y) if b.height > largest * .6]
    name = " ".join(dict.fromkeys(lines)).replace("？", "?").replace("！", "!")   # the bottom is read twice
    capitals = sum(c.isupper() for c in name)
    return capwords(name) if capitals > sum(c.islower() for c in name) and len(name) > 3 else name


class FfmpegSoundCutter:
    def __init__(self, analyzer: ImageAnalyzer) -> None:
        self._analyzer = analyzer

    # ── reading ──────────────────────────────────────────────────

    def _streams(self, path: Path) -> dict[str, Any]:
        done = subprocess.run(  # noqa: S603 — ffprobe is a trusted local tool
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        try:
            found = json.loads(done.stdout)
        except ValueError:
            found = {}
        return found if isinstance(found, dict) else {}

    def _video(self, info: dict[str, Any]) -> int | None:
        """The stream with the moving picture; songs and downloads carry a cover as well."""
        videos = [s for s in info.get("streams", []) if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")]
        best = max(videos, key=lambda s: s.get("width", 0) * s.get("height", 0), default=None)
        return int(best["index"]) if best else None

    def probe(self, path: Path) -> Media:
        info = self._streams(path)
        if not info.get("streams"):
            raise SoundUnusable("sound_unreadable")
        if all(s.get("codec_type") != "audio" for s in info["streams"]):
            raise SoundUnusable("sound_no_audio")
        return Media(float(info.get("format", {}).get("duration") or 0), self._video(info) is not None)

    def whole(self, path: Path) -> Part | None:
        levels = _levels(_samples(path))
        found = _trimmed(levels, 0, len(levels))
        return Part(found[0] / 100, found[1] / 100) if found else None

    def split(self, path: Path) -> list[Part]:
        levels = _levels(_samples(path))
        video = self._video(self._streams(path))
        names = self._names(path, video) if video is not None else []
        if len(names) > 1:
            cuts = [0, *(_cut_near(levels, round(at * 100)) for at, _ in names[1:]), len(levels)]
            pieces = [(a, b, name) for a, b, (_, name) in zip(cuts, cuts[1:], names)]
        else:
            breaks = [(a + b) // 2 for a, b in _pauses(levels) if b - a >= _PAUSE_S * 100]
            pieces = [(a, b, "") for a, b in zip([0, *breaks], [*breaks, len(levels)])]
        out = []
        for start, end, name in pieces:
            found = _trimmed(levels, start, end)
            if found:
                out.append(Part(found[0] / 100, found[1] / 100, name))
        return out

    def _names(self, path: Path, video: int) -> list[tuple[float, str]]:
        """(when it appears, name) for every name the picture shows."""
        wide, high = _SMALL
        raw = _run(["-i", str(path), "-map", f"0:{video}", "-vf", f"fps={_FPS},scale={wide}:{high},format=gray",
                    "-f", "rawvideo", "-"])
        frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, high, wide).astype(np.int16)
        if not len(frames):
            return []
        # Two names may differ in one digit, so a few pixels that change a lot are enough.
        changed = (np.abs(np.diff(frames, axis=0)) > 40).mean(axis=(1, 2)) > .0004
        starts = [0, *(int(i) + 1 for i in np.flatnonzero(changed))]
        still = [(a, b) for a, b in zip(starts, [*starts[1:], len(frames)]) if b - a >= 2]
        if len(still) > len(frames) / _FPS:   # ordinary footage: something moves all the time
            return []
        with tempfile.TemporaryDirectory(prefix="cutfinder-sounds-") as tmp:
            shots = []
            for n, (first, last) in enumerate(still):
                shots.append(Path(tmp) / f"{n:04d}.jpg")
                _run(["-ss", f"{(first + last) / 2 / _FPS:.3f}", "-i", str(path), "-map", f"0:{video}",
                      "-frames:v", "1", "-q:v", "2", str(shots[-1])])
            texts = self._analyzer.text_boxes(shots)
        # What most frames show is a watermark, not a name.
        seen = Counter(t for boxes in texts for t in {b.text.strip().lower() for b in boxes})
        marks = {t for t, n in seen.items() if len(texts) > 3 and n > len(texts) / 2}
        names: list[tuple[float, str]] = []
        for (first, _), boxes in zip(still, texts):
            name = _title(boxes, marks)
            if name and (not names or name.lower() != names[-1][1].lower()):
                names.append((first / _FPS, name))
        return names

    # ── writing ──────────────────────────────────────────────────

    def write(self, path: Path, part: Part, out: Path, *, picture: bool) -> float:
        out.mkdir(parents=True, exist_ok=True)
        sound = _samples(path, part).copy()
        # A cut through a sound clicks without a short fade.
        fade_in, fade_out = min(len(sound), _RATE // 250), min(len(sound), _RATE // 66)
        sound[:fade_in] *= np.linspace(0, 1, fade_in, dtype=np.float32)[:, None]
        sound[len(sound) - fade_out:] *= np.linspace(1, 0, fade_out, dtype=np.float32)[:, None]
        _run(["-f", "f32le", "-ac", "2", "-ar", str(_RATE), "-i", "-", "-c:a", "pcm_s16le", str(out / SOUND)],
             sound.astype("<f4").tobytes())
        if picture:
            self._write_picture(path, part, out)
        return _gain(out / SOUND)

    def _write_picture(self, path: Path, part: Part, out: Path) -> None:
        info = self._streams(path)
        video = self._video(info)
        stream = next(s for s in info["streams"] if s["index"] == video)
        crop = self._crop(path, part, video, int(stream["width"]), int(stream["height"]))
        filters = f"{crop}scale=in_color_matrix={_color_matrix(path)}:out_color_matrix=bt709:out_range=tv,setsar=1"
        _run(["-ss", f"{part.start_s:.3f}", "-t", f"{part.end_s - part.start_s:.3f}", "-i", str(path),
              "-i", str(out / SOUND), "-map", f"0:{video}", "-map", "1:a", "-vf", filters,
              "-c:v", "prores_ks", "-profile:v", "2", "-pix_fmt", "yuv422p10le", "-color_primaries", "bt709",
              "-color_trc", "bt709", "-colorspace", "bt709", "-c:a", "pcm_s16le", str(out / PICTURE)])
        _run(["-ss", f"{(part.end_s - part.start_s) / 2:.3f}", "-i", str(out / PICTURE), "-frames:v", "1",
              "-vf", "scale=640:-2:out_color_matrix=bt601:out_range=pc,format=yuvj420p", "-q:v", "3", str(out / POSTER)])

    @staticmethod
    def _crop(path: Path, part: Part, video: int | None, width: int, height: int) -> str:
        """Black bars that are part of the picture, as a filter that removes them."""
        done = subprocess.run(  # noqa: S603 — ffmpeg is a trusted local tool
            ["ffmpeg", "-hide_banner", "-ss", f"{part.start_s:.3f}", "-t", f"{part.end_s - part.start_s:.3f}",
             "-i", str(path), "-map", f"0:{video}", "-vf", "cropdetect=limit=24:round=2:reset=0", "-f", "null", "-"],
            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        found = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", done.stderr)
        if not found:
            return ""
        wide, high, x, y = map(int, found[-1])
        # Bars leave one full side; a small patch is white letters on a black card.
        bars = (wide >= width * .97) != (high >= height * .97) and wide * high >= width * height * .4
        return f"crop={wide}:{high}:{x}:{y}," if bars else ""

    # ── telling sounds and pictures apart ────────────────────────

    def text(self, picture: Path) -> str:
        return _title(self._analyzer.text_boxes([picture])[0], set())

    def same(self, wav: Path, others: list[Path]) -> Path | None:
        likeness = {other: _likeness(_rough(wav), _rough(other)) for other in others}
        best = max(others, key=lambda other: likeness[other], default=None)
        return best if best is not None and likeness[best] > .8 else None


def _likeness(one: npt.NDArray[np.float64], two: npt.NDArray[np.float64]) -> float:
    """How well the shorter sound is found in the longer one, at any place and loudness: 0 to 1."""
    long, short = (one, two) if len(one) >= len(two) else (two, one)
    if not len(short) or len(short) < .5 * len(long):
        return 0.0
    padded = np.pad(long, len(short) // 2)
    match = np.abs(fftconvolve(padded, short[::-1], "valid"))
    power = np.maximum(fftconvolve(padded ** 2, np.ones(len(short)), "valid"), 1e-9)
    return float((match / (np.sqrt(power * (short ** 2).sum()) + 1e-9)).max())


def _gain(wav: Path) -> float:
    """What brings the loudest moment of a sound to the common level without clipping."""
    # The meter needs 0.4 s, so shorter sounds get silence around them.
    done = subprocess.run(  # noqa: S603 — ffmpeg is a trusted local tool
        ["ffmpeg", "-hide_banner", "-i", str(wav), "-af", "adelay=300:all=1,apad=pad_dur=0.4,ebur128=peak=true",
         "-f", "null", "-"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    levels = [float(v) for v in re.findall(r"\bM:\s*(-?\d+\.\d+)", done.stderr)]
    peaks = [float(v) for v in re.findall(r"Peak:\s+(-?\d+\.\d+)", done.stderr)]
    if not levels or not peaks:
        return 0.0
    return round(min(max(_TARGET_LUFS - max(levels), _GAIN[0]), _GAIN[1], _PEAK_DB - peaks[-1]), 1)
