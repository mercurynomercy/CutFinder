"""PillowCoverRenderer — the collage layout.

Background, cut-out people bottom-left (each with a thin white outline, original
colour),
tilted polaroid insets (two on a portrait cover with people), a large title rotated ~6° with a smaller subtitle
beneath it. Each platform shape has its own layout (not a crop): 16:9 for
YouTube / Bilibili, 4:3 for Bilibili's home feed, 3:4 for Xiaohongshu.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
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
# Neighbouring people overlap at least this much, so a wide shot doesn't spread them out.
_PEOPLE_OVERLAP = 40
_OUTLINE = 9


@dataclass(frozen=True)
class Layout:
    size: tuple[int, int]                   # composed at this size
    outputs: tuple[tuple[int, int], ...]    # written at these sizes
    # (centre x, centre y, photo width, clockwise degrees) per inset slot.
    insets: tuple[tuple[int, int, int, int], ...]
    title_max_w: int
    title_xy: tuple[int | None, int]        # None = centred
    cutout_h: int
    cutout_max_w: int
    big_title: bool = False                 # up to two large lines instead of one


LANDSCAPE = Layout(
    (W, H), ((2560, 1440), (1280, 720)),
    ((2175, 355, 620, 5), (1850, 1065, 540, -5), (2275, 1060, 510, 6)),
    1450, (70, 55), 890, 1600,
)
CLASSIC = Layout(
    (1920, 1440), ((1440, 1080),),
    ((1590, 640, 510, 5), (1270, 1130, 450, -5), (1680, 1150, 420, 6)),
    1500, (50, 40), 850, 1100,
)
# 3:4 is seen as a small two-column tile, hence the much larger title.
PORTRAIT = Layout(
    (1656, 2213), ((1242, 1660),),
    ((450, 1280, 630, -5), (1210, 1330, 620, 5), (1300, 1880, 540, 6)),
    1480, (None, 40), 760, 1150, big_title=True,
)
# With people: larger cut-outs, and two insets stacked clear of their faces.
PORTRAIT_PEOPLE = replace(PORTRAIT, insets=((1310, 1220, 580, 5), (1315, 1800, 580, -4)), cutout_h=1150)
LAYOUTS = (LANDSCAPE, CLASSIC, PORTRAIT)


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


def _title_scrim(layout: Layout) -> Image.Image:
    """Soft darkening behind the title (elliptical falloff, at the top)."""
    # radial_gradient is 0 at the centre and 255 at radius 128.
    radial = Image.radial_gradient("L").point(lambda v: int(max(0, 128 - v) * 120 / 128))
    spot = radial.resize((2600, 1240), Image.Resampling.BILINEAR)
    alpha = Image.new("L", layout.size, 0)
    centre = layout.size[0] // 2 if layout.title_xy[0] is None else 700
    alpha.paste(spot, (centre - 1300, 200 - 620))
    scrim = Image.new("RGBA", layout.size, (8, 20, 40, 255))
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


def _cutout_layer(frame: Path, mask_paths: Sequence[Path], layout: Layout = LANDSCAPE) -> Image.Image:
    """The people in their original colour, side by side as they stood in the frame.

    *mask_paths* run left to right. Relative sizes are kept and gaps are closed;
    everyone stands on the bottom edge, and larger (nearer) people are on top.
    """
    im = _open(frame)
    people = [p for p in (_person(im, path) for path in mask_paths) if p is not None]
    layer = Image.new("RGBA", layout.size)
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
    scale = min(layout.cutout_h / max(p.height for p, _ in people), layout.cutout_max_w / width)

    pad = _OUTLINE * 3
    for (person, _), x in sorted(zip(people, xs), key=lambda item: item[0][0].width * item[0][0].height):
        size = (max(1, round(person.width * scale)), max(1, round(person.height * scale)))
        person = person.resize(size, Image.Resampling.LANCZOS)
        piece = Image.new("RGBA", layout.size)
        piece.paste(_outlined(person), (-30 - pad + round(x * scale), layout.size[1] - person.height - pad))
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


def _title_layer(title: CoverTitle, layout: Layout) -> Image.Image:
    big = layout.big_title
    heads = (title.lines if big else None) or [title.title]
    size, sub_size, dark_w, light_w = (310, 115, 22, 6) if big else (210, 90, 19, 5)
    font = min((_fit_font(h, size, layout.title_max_w) for h in heads), key=lambda f: f.size)
    # Dark outer stroke, then a white stroke that fattens W6 into a heavy face.
    lines: list[tuple[str, ImageFont.FreeTypeFont, int, int, int]] = [
        (head, font, 190 + n * 310, dark_w, light_w) for n, head in enumerate(heads)
    ]
    sub_y = lines[-1][2] + (230 if big else 190)
    if title.subtitle:
        sub_font = _fit_font(title.subtitle, sub_size, layout.title_max_w)
        lines.append((title.subtitle, sub_font, sub_y, 13 if big else 11, 3 if big else 2))
    box = Image.new("RGBA", (1800, sub_y + 160))
    draw = ImageDraw.Draw(box)
    for text, face, y, dark, light in lines:
        draw.text((900, y), text, font=face, anchor="mm", fill=_NAVY, stroke_width=dark, stroke_fill=_NAVY)
        draw.text((900, y), text, font=face, anchor="mm", fill="white", stroke_width=light, stroke_fill="white")
    box = box.rotate(6, resample=Image.Resampling.BICUBIC, expand=True)
    box = box.crop(box.getbbox())
    layer = Image.new("RGBA", layout.size)
    x, y = layout.title_xy
    layer.alpha_composite(box, ((layout.size[0] - box.width) // 2 if x is None else x, y))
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
    layout: Layout = LANDSCAPE,
    background_focus: float = 0.5,
) -> Image.Image:
    bg = _grade(_open(background), 1.18, 1.05, 1.02)
    # Crop around the subject: the narrower shapes drop a lot of the frame's width.
    target = layout.size[0] / layout.size[1]
    crop_w = min(bg.width, bg.height * target)
    spare = bg.width - crop_w
    centre = min(max(background_focus * bg.width - crop_w / 2, 0), spare) / spare if spare > 0 else 0.5
    bg = ImageOps.fit(bg, layout.size, Image.Resampling.LANCZOS, centering=(centre, 0.5))
    canvas = bg.filter(ImageFilter.UnsharpMask(2, 60, 2)).convert("RGBA")
    canvas.alpha_composite(_title_scrim(layout))

    for (frame, focus_x), (x, y, width, angle) in zip(insets, layout.insets):
        card = _polaroid(frame, focus_x, width).rotate(-angle, resample=Image.Resampling.BICUBIC, expand=True)
        layer = Image.new("RGBA", layout.size)
        layer.paste(card, (x - card.width // 2, y - card.height // 2))
        _with_shadow(canvas, layer, (16, 24), 22, 0.55)

    # The people stand in front of the insets; only the title goes over them.
    if cutout is not None:
        _with_shadow(canvas, _cutout_layer(*cutout, layout), (14, 6), 26, 0.55)

    text = _title_layer(title, layout)
    _with_shadow(canvas, text, (10, 16), 14, 0.6)
    return canvas.convert("RGB")


class PillowCoverRenderer(CoverRenderer):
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
        images: list[Image.Image] = []
        for layout in LAYOUTS:
            wording = title
            if layout is PORTRAIT:
                wording = portrait_title
                layout = PORTRAIT_PEOPLE if cutout is not None else PORTRAIT
            full = compose(background, cutout, insets, wording, layout, background_focus)
            images += [
                full if full.size == size else full.resize(size, Image.Resampling.LANCZOS)
                for size in layout.outputs
            ]
        files = {
            f"{im.width}x{im.height}.{ext}": out_dir / f"cover{variant + 1}-{im.width}x{im.height}.{ext}"
            for im in images for ext in ("jpg", "png")
        }

        def save(im: Image.Image) -> None:
            save_jpg(im, files[f"{im.width}x{im.height}.jpg"])
            save_png(im, files[f"{im.width}x{im.height}.png"])

        # Encoding (PNG especially) is the slow part and Pillow releases the GIL for it.
        # One thread per image: a single Image must not be saved from two threads.
        with ThreadPoolExecutor() as pool:
            list(pool.map(save, images))
        return files
