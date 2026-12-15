"""PillowCoverRenderer — the collage layout.

Background, cut-out people bottom-left (each with a thin white outline, original
colour),
tilted polaroid insets on the right, a large title rotated ~6° with a smaller
subtitle beneath it. Composed at 2560x1440 and downscaled to 1280x720.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from ..domain.models import CoverTitle
from ..ports.cover import CoverRenderer

W, H = 2560, 1440
MAX_BYTES = 2_000_000

# (font file, face index): Hiragino Sans GB W6, else PingFang / Heiti.
_FONTS = [
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 2),
    ("/System/Library/Fonts/PingFang.ttc", 0),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 1),
]
_NAVY = (16, 32, 58, 255)
# (centre x, centre y, photo width, clockwise degrees) per inset slot.
_INSET_SLOTS = [(2175, 355, 620, 5), (1850, 1065, 540, -5), (2275, 1060, 510, 6)]
_TITLE_MAX_W = 1450
_CUTOUT_H = 890
_CUTOUT_MAX_W = 1600
# Neighbouring people overlap at least this much, so a wide shot doesn't spread them out.
_PEOPLE_OVERLAP = 40
_OUTLINE = 9


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path, index in _FONTS:
        try:
            return ImageFont.truetype(path, size, index=index)
        except OSError:
            continue
    raise RuntimeError("no Chinese system font found")


def _fit_font(text: str, size: int, max_w: int) -> ImageFont.FreeTypeFont:
    font = _font(size)
    while size > 24 and font.getlength(text) > max_w:
        size -= 4
        font = _font(size)
    return font


def _grade(im: Image.Image, color: float, contrast: float, bright: float) -> Image.Image:
    im = ImageEnhance.Color(im).enhance(color)
    im = ImageEnhance.Contrast(im).enhance(contrast)
    return ImageEnhance.Brightness(im).enhance(bright)


def _open(path: Path) -> Image.Image:
    with Image.open(path) as im:
        return im.convert("RGB")


def _with_shadow(canvas: Image.Image, layer: Image.Image, offset: tuple[int, int], blur: int, opacity: float) -> None:
    """Composite *layer* (full canvas size) onto *canvas* with a soft drop shadow."""
    alpha = Image.new("L", canvas.size, 0)
    alpha.paste(layer.getchannel("A").point(lambda v: int(v * opacity)), offset)
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 255))
    shadow.putalpha(alpha.filter(ImageFilter.GaussianBlur(blur)))
    canvas.alpha_composite(shadow)
    canvas.alpha_composite(layer)


def _title_scrim() -> Image.Image:
    """Soft darkening behind the title (elliptical falloff, top-left)."""
    # radial_gradient is 0 at the centre and 255 at radius 128.
    radial = Image.radial_gradient("L").point(lambda v: int(max(0, 128 - v) * 120 / 128))
    spot = radial.resize((2600, 1240), Image.Resampling.BILINEAR)
    alpha = Image.new("L", (W, H), 0)
    alpha.paste(spot, (700 - 1300, 200 - 620))
    scrim = Image.new("RGBA", (W, H), (8, 20, 40, 255))
    scrim.putalpha(alpha)
    return scrim


def _person(im: Image.Image, mask_path: Path) -> tuple[Image.Image, int] | None:
    """One person cropped from the frame with a feathered edge, and where they stood."""
    with Image.open(mask_path) as m:
        mask = m.convert("L").resize(im.size)
    # Pull the edge in 2px (removes the background halo), then feather.
    mask = mask.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.GaussianBlur(1.5))
    box = mask.point(lambda v: 255 if v > 20 else 0).getbbox()
    if box is None:
        return None
    person = im.copy()
    person.putalpha(mask)
    person = person.crop(box)
    person = person.crop((0, 0, person.width, max(1, person.height - 8)))  # no outline along the bottom
    return person, box[0]


def _outlined(person: Image.Image) -> Image.Image:
    """*person* with a white outline, padded by ``3 * _OUTLINE`` on every side."""
    pad = _OUTLINE * 3
    big = Image.new("RGBA", (person.width + 2 * pad, person.height + 2 * pad))
    big.paste(person, (pad, pad))
    grown = big.getchannel("A").filter(ImageFilter.GaussianBlur(_OUTLINE))
    white = Image.new("RGBA", big.size, (255, 255, 255, 255))
    white.putalpha(grown.point(lambda v: max(0, min(255, (v - 8) * 24))))
    return Image.alpha_composite(white, big)


def _cutout_layer(frame: Path, mask_paths: Sequence[Path]) -> Image.Image:
    """The people in their original colour, side by side as they stood in the frame.

    *mask_paths* run left to right. Relative sizes are kept and gaps are closed;
    everyone stands on the bottom edge, and larger (nearer) people are on top.
    """
    im = _open(frame)
    people = [p for p in (_person(im, path) for path in mask_paths) if p is not None]
    layer = Image.new("RGBA", (W, H))
    if not people:
        return layer
    xs: list[int] = []
    right = 0
    for person, x in people:
        if xs:
            x = min(x, right - _PEOPLE_OVERLAP) - people[0][1]
        else:
            x = 0
        xs.append(max(x, 0))
        right = people[0][1] + xs[-1] + person.width
    width = max(x + p.width for x, (p, _) in zip(xs, people))
    scale = min(_CUTOUT_H / max(p.height for p, _ in people), _CUTOUT_MAX_W / width)

    pad = _OUTLINE * 3
    for (person, _), x in sorted(zip(people, xs), key=lambda item: item[0][0].width * item[0][0].height):
        size = (max(1, round(person.width * scale)), max(1, round(person.height * scale)))
        person = person.resize(size, Image.Resampling.LANCZOS)
        piece = Image.new("RGBA", (W, H))
        piece.paste(_outlined(person), (-30 - pad + round(x * scale), H - person.height - pad))
        layer.alpha_composite(piece)
    return layer


def _polaroid(frame: Path, focus_x: float, width: int) -> Image.Image:
    im = _grade(_open(frame), 1.1, 1.04, 1.04)
    height = int(width * 0.75)
    crop_h = im.height / 1.15
    crop_w = min(im.width, crop_h * 4 / 3)
    crop_h = crop_w * 3 / 4
    x = min(max(focus_x * im.width - crop_w / 2, 0), im.width - crop_w)
    y = (im.height - crop_h) / 2
    photo = im.resize((width, height), Image.Resampling.LANCZOS, box=(x, y, x + crop_w, y + crop_h))
    border = 24
    card = Image.new("RGBA", (width + 2 * border, height + border + 56), (252, 251, 248, 255))
    card.paste(photo, (border, border))
    return card


def _title_layer(title: CoverTitle) -> Image.Image:
    font = _fit_font(title.title, 210, _TITLE_MAX_W)
    box = Image.new("RGBA", (1800, 540))
    draw = ImageDraw.Draw(box)
    # Dark outer stroke, then a white stroke that fattens W6 into a heavy face.
    lines: list[tuple[str, ImageFont.FreeTypeFont, int, int, int]] = [(title.title, font, 190, 19, 5)]
    if title.subtitle:
        lines.append((title.subtitle, _fit_font(title.subtitle, 90, _TITLE_MAX_W), 380, 11, 2))
    for text, face, y, dark, light in lines:
        draw.text((900, y), text, font=face, anchor="mm", fill=_NAVY, stroke_width=dark, stroke_fill=_NAVY)
        draw.text((900, y), text, font=face, anchor="mm", fill="white", stroke_width=light, stroke_fill="white")
    box = box.rotate(6, resample=Image.Resampling.BICUBIC, expand=True)
    box = box.crop(box.getbbox())
    layer = Image.new("RGBA", (W, H))
    layer.alpha_composite(box, (70, 55))
    return layer


def save_jpg(im: Image.Image, path: Path) -> None:
    """Write a JPEG under the 2 MB upload limit."""
    quality = 93
    while True:
        im.save(path, "JPEG", quality=quality, subsampling=0 if quality > 88 else 2)
        if path.stat().st_size < MAX_BYTES or quality <= 30:
            return
        quality -= 5


def save_png(im: Image.Image, path: Path, limit: int = MAX_BYTES) -> None:
    """Write a PNG under the limit, falling back to a palette when full colour is too big."""
    im.save(path, "PNG", optimize=True)
    for colors in (256, 128, 64, 32, 16):
        if path.stat().st_size < limit:
            return
        im.quantize(colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG).save(
            path, "PNG", optimize=True,
        )


def compose(
    background: Path,
    cutout: tuple[Path, Sequence[Path]] | None,
    insets: Sequence[tuple[Path, float]],
    title: CoverTitle,
) -> Image.Image:
    bg = _grade(_open(background), 1.18, 1.05, 1.02)
    bg = ImageOps.fit(bg, (W, H), Image.Resampling.LANCZOS).filter(ImageFilter.UnsharpMask(2, 60, 2))
    canvas = bg.convert("RGBA")
    canvas.alpha_composite(_title_scrim())

    if cutout is not None:
        _with_shadow(canvas, _cutout_layer(*cutout), (14, 6), 26, 0.55)

    for (frame, focus_x), (x, y, width, angle) in zip(insets, _INSET_SLOTS):
        card = _polaroid(frame, focus_x, width).rotate(-angle, resample=Image.Resampling.BICUBIC, expand=True)
        layer = Image.new("RGBA", (W, H))
        layer.paste(card, (x - card.width // 2, y - card.height // 2))
        _with_shadow(canvas, layer, (16, 24), 22, 0.55)

    text = _title_layer(title)
    _with_shadow(canvas, text, (10, 16), 14, 0.6)
    return canvas.convert("RGB")


class PillowCoverRenderer(CoverRenderer):
    def render(
        self,
        *,
        background: Path,
        cutout: tuple[Path, list[Path]] | None,
        insets: list[tuple[Path, float]],
        title: CoverTitle,
        out_dir: Path,
        variant: int,
    ) -> dict[str, Path]:
        full = compose(background, cutout, insets, title)
        small = full.resize((1280, 720), Image.Resampling.LANCZOS)
        files: dict[str, Path] = {}
        for image, size in ((full, "2560x1440"), (small, "1280x720")):
            jpg = out_dir / f"cover{variant + 1}-{size}.jpg"
            png = out_dir / f"cover{variant + 1}-{size}.png"
            save_jpg(image, jpg)
            save_png(image, png)
            files[f"{size}.jpg"] = jpg
            files[f"{size}.png"] = png
        return files
