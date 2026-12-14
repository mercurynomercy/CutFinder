"""Cover renderer: output sizes, formats and the 2 MB limit."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from cutfinder.adapters.pillow_cover import MAX_BYTES, PillowCoverRenderer
from cutfinder.domain.models import CoverTitle


def test_render_writes_four_files_under_2mb(tmp_path: Path) -> None:
    noise = np.random.default_rng(0).integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
    frame = tmp_path / "f.jpg"
    Image.fromarray(noise).save(frame, quality=95)
    mask = tmp_path / "m.png"
    m = Image.new("L", (1920, 1080), 0)
    ImageDraw.Draw(m).ellipse([600, 200, 1300, 1400], fill=255)
    m.save(mask)

    files = PillowCoverRenderer().render(
        background=frame, cutout=(frame, mask), insets=[(frame, 0.0), (frame, 1.0), (frame, 0.5)],
        title=CoverTitle(title="很长很长很长很长很长很长的主标题", subtitle="A&B&C"), out_dir=tmp_path, variant=0,
    )

    assert set(files) == {"1280x720.jpg", "1280x720.png", "2560x1440.jpg", "2560x1440.png"}
    for key, path in files.items():
        assert path.stat().st_size < MAX_BYTES
        with Image.open(path) as im:
            assert f"{im.width}x{im.height}" == key.split(".")[0]
