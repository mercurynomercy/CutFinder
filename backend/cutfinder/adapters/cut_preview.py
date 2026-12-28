"""A short video of how a cut will look and sound, made from the footage itself."""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..domain.models import CutSide
from .ffmpeg_probe import FfmpegProbe

_LOOK = "fps=30,scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:-1:-1,setsar=1,format=yuv420p"


def render_join(sides: list[CutSide], out: Path) -> Path:
    """The end of the first side followed straight by the beginning of the second → *out* (mp4)."""
    inputs, filters, joined = [], [], ""
    for n, side in enumerate(sides):
        dur = side.end_s - side.start_s
        inputs += ["-ss", f"{side.start_s:.3f}", "-t", f"{dur:.3f}", "-i", side.path]
        streams = FfmpegProbe().probe_json(Path(side.path)).get("streams", [])
        sound = f"[{n}:a:0]aresample=48000,aformat=channel_layouts=stereo,apad," if any(
            s.get("codec_type") == "audio" for s in streams) else "anullsrc=r=48000:cl=stereo,"
        filters += [f"[{n}:v:0]{_LOOK}[v{n}]", f"{sound}atrim=duration={dur:.3f}[a{n}]"]
        joined += f"[v{n}][a{n}]"
    filters.append(f"{joined}concat=n={len(sides)}:v=1:a=1[v][a]")
    out.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]",
         "-map_metadata", "-1", "-write_tmcd", "0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-c:a", "aac", "-movflags", "+faststart", str(out)],
        capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[-300:])
    return out
