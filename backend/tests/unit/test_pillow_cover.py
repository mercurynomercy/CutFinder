"""Cover renderer: output sizes, formats, the 2 MB limit and the cut-out people."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from cutfinder.adapters.pillow_cover import (
    MAX_BYTES,
    PORTRAIT_PEOPLE,
    H,
    PillowCoverRenderer,
    _cutout_layer,
    compose,
)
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
        background=frame, background_focus=0.9, cutout=(frame, [mask]), insets=[(frame, 0.0), (frame, 1.0), (frame, 0.5)],
        title=CoverTitle(title="很长很长很长很长很长很长的主标题", subtitle="A&B&C"),
        portrait_title=CoverTitle(title="很长的主标题", subtitle="A&B", lines=["很长的", "主标题"]), out_dir=tmp_path, variant=0,
    )

    sizes = ("1280x720", "2560x1440", "1440x1080", "1242x1660")
    assert set(files) == {f"{size}.{ext}" for size in sizes for ext in ("jpg", "png")}
    for key, path in files.items():
        assert path.stat().st_size < MAX_BYTES
        with Image.open(path) as im:
            assert f"{im.width}x{im.height}" == key.split(".")[0]


def _masks(tmp_path: Path, *spans: tuple[int, int]) -> tuple[Path, list[Path]]:
    """A green frame and one full-height-to-the-bottom rectangle mask per ``(x0, x1)``."""
    frame = tmp_path / "f.png"
    Image.new("RGB", (1920, 1080), (0, 160, 0)).save(frame)
    paths = []
    for n, (x0, x1) in enumerate(spans):
        m = Image.new("L", (1920, 1080), 0)
        ImageDraw.Draw(m).rectangle([x0, 300, x1, 1079], fill=255)
        paths.append(tmp_path / f"m{n}.png")
        m.save(paths[-1])
    return frame, paths


def _runs(layer: Image.Image) -> str:
    """Colours met along a row through everyone's middle: (W)hite, (G)reen, (.) nothing."""
    row = np.asarray(layer)[H - 300]
    out = ""
    for r, _, _, a in row:
        c = "." if a < 128 else "W" if r > 128 else "G"
        if not out.endswith(c):
            out += c
    return out


def test_touching_people_each_get_their_own_outline(tmp_path: Path) -> None:
    layer = _cutout_layer(*_masks(tmp_path, (100, 599), (600, 1100)))
    # The leftmost outline is off the canvas; a white line still separates the two.
    assert _runs(layer).strip(".") == "GWGW"


def test_far_apart_people_are_brought_side_by_side(tmp_path: Path) -> None:
    layer = _cutout_layer(*_masks(tmp_path, (0, 399), (1500, 1899)))
    assert _runs(layer).strip(".") == "GWGW"  # no empty gap between them
    box = layer.getchannel("A").point(lambda v: 255 if v > 128 else 0).getbbox()
    assert box is not None and box[2] < 1600 and box[3] == H


def test_people_stand_in_front_of_the_insets(tmp_path: Path) -> None:
    person, masks = _masks(tmp_path, (0, 1919))  # as wide as the cut-out may get
    inset = tmp_path / "red.png"
    Image.new("RGB", (1920, 1080), (200, 0, 0)).save(inset)

    im = compose(
        inset, (person, masks), [(inset, 0.5), (inset, 0.5)], CoverTitle(title="t"), PORTRAIT_PEOPLE,
    )

    r, g, _ = im.getpixel((1060, 1900))  # where the lower card and the cut-out overlap
    assert g > 100 > r
