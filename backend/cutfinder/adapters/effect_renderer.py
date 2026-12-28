"""FfmpegEffectRenderer — draws one effect over a moment of a clip.

Writes a transparent ProRes 4444 overlay, a small preview and its poster
(``overlays/<key>.mov``, ``previews/<key>.mp4`` / ``.jpg``) into the job's folder, and returns the picture moves (zoom,
shake) that Final Cut Pro applies natively as keyframes. The clip is only read;
its frames are decoded into a temporary folder.
"""

from __future__ import annotations

import math
import os
import random
import subprocess
import tempfile
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import IO, Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
from scipy.ndimage import distance_transform_edt, gaussian_filter1d, label

from ..cutplan.fcpxml import MediaInfo, parse_probe
from ..domain.models import SubjectMask
from ..effects.catalog import DOT_FIRST_S, DOT_STEP_S, DOTS, TEMPLATES
from ..ports.effects import EffectUnavailable, Rendered, RenderJob
from .ffmpeg_probe import FfmpegProbe
from .vision_helper import SwiftVisionAnalyzer

_LONG_SIDE = 1920            # overlays are drawn at most this large; Final Cut Pro scales them to fit
_PREVIEW_WIDTH = 640
_TIMEOUT_S = 300
# Downloadable macOS fonts live under a hashed folder name; the system ones ship with every Mac.
_FONT_ASSETS = Path("/System/Library/AssetsV2")
_HEAVY = [("Lantinghei.ttc", "Heavy"), ("Yuanti.ttc", "Bold")]
_ROUND = [("Yuanti.ttc", "Bold"), ("Lantinghei.ttc", "Heavy")]
_SYSTEM_FONTS = [("/System/Library/Fonts/Hiragino Sans GB.ttc", 2), ("/System/Library/Fonts/PingFang.ttc", 0),
                 ("/System/Library/Fonts/STHeiti Medium.ttc", 1)]

Colour = tuple[int, int, int, int]
Keys = list[tuple[int, float, float, float]]            # (frame, scale, x px, y px up)
Draw = Callable[[int, Image.Image, Image.Image], None]  # (frame index, picture, canvas)
_WHITE: Colour = (255, 255, 255, 255)
_DARK: Colour = (40, 22, 10, 255)
_YELLOW: Colour = (255, 226, 40, 255)


# ── drawing helpers ──────────────────────────────────────────────


def _find_font(wanted: list[tuple[str, str]]) -> tuple[str, int]:
    for name, style in wanted:
        for path in sorted(_FONT_ASSETS.glob(f"com_apple_MobileAsset_Font*/*/AssetData/{name}")):
            for index in range(12):
                try:
                    family, face = ImageFont.truetype(str(path), 20, index=index).getname()
                except OSError:
                    break
                if (family or "").endswith("SC") and face == style:
                    return str(path), index
    for system, index in _SYSTEM_FONTS:
        try:
            ImageFont.truetype(system, 20, index=index)
        except OSError:
            continue
        return system, index
    raise RuntimeError("no Chinese system font found")


_fonts: dict[bool, tuple[str, int]] = {}


def _font(size: int, rounded: bool = False) -> ImageFont.FreeTypeFont:
    if rounded not in _fonts:
        _fonts[rounded] = _find_font(_ROUND if rounded else _HEAVY)
    path, index = _fonts[rounded]
    return ImageFont.truetype(path, size, index=index)


def _rgba(value: str) -> Colour:
    return int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16), 255


def text_image(text: str, size: float, fill: Colour, *, stroke: Colour = _DARK, outer: Colour | None = _WHITE,
               max_width: float = 0, rounded: bool = False) -> Image.Image:
    """Chunky caption lettering: fill, stroke, outer stroke and a little depth."""
    px = max(12, round(size))
    if max_width:
        width = _font(px, rounded).getlength(text) + px * .3
        if width > max_width:
            px = max(12, int(px * max_width / width))
    font = _font(px, rounded)
    inner, edge, depth = max(2, px // 19), max(1, px // 28) if outer else 0, max(2, px // 21)
    pad = inner + edge + depth + 4
    x0, y0, x1, y1 = font.getbbox(text, stroke_width=inner + edge)
    im = Image.new("RGBA", (int(x1 - x0) + 2 * pad, int(y1 - y0) + 2 * pad))
    draw, at = ImageDraw.Draw(im), (pad - x0, pad - y0)
    for k in range(depth, 0, -1):
        draw.text((at[0] + k * .6, at[1] + k), text, font=font, fill=stroke,
                  stroke_width=inner + edge, stroke_fill=stroke)
    if outer:
        draw.text(at, text, font=font, fill=outer, stroke_width=inner + edge, stroke_fill=outer)
    draw.text(at, text, font=font, fill=stroke, stroke_width=inner, stroke_fill=stroke)
    draw.text(at, text, font=font, fill=fill)
    return im


def pop(i: float, at: float, n: float) -> float:
    """Scale of something popping in at frame *at*: 0, a small overshoot, then 1."""
    t = (i - at) / n
    if t < 0:
        return 0.0
    return 1.0 if t >= 1 else 1 - math.exp(-5 * t) * math.cos(9 * t)


def put(canvas: Image.Image, im: Image.Image, cx: float, cy: float, scale: float = 1.0, turn: float = 0.0) -> None:
    """Composite *im* centred on (cx, cy), clipped to the canvas."""
    if scale <= .02:
        return
    if scale != 1:
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.Resampling.LANCZOS)
    if turn:
        im = im.rotate(turn, Image.Resampling.BICUBIC, expand=True)
    x, y = round(cx - im.width / 2), round(cy - im.height / 2)
    if x >= canvas.width or y >= canvas.height or x + im.width <= 0 or y + im.height <= 0:
        return
    canvas.alpha_composite(im, (max(0, x), max(0, y)), (max(0, -x), max(0, -y)))


def _cut_out(picture: Image.Image, mask: Image.Image, bands: list[tuple[float, Colour]],
             box: tuple[int, int, int, int]) -> Image.Image:
    """The masked part of *picture* inside *box* with outline bands, widest first."""
    pad = int(max(px for px, _ in bands)) + 4
    size = (box[2] - box[0] + 2 * pad, box[3] - box[1] + 2 * pad)
    alpha = Image.new("L", size)
    alpha.paste(mask.crop(box), (pad, pad))
    small = alpha.resize((max(1, size[0] // 2), max(1, size[1] // 2)))
    distance = distance_transform_edt(np.asarray(small) < 128) * 2
    out = Image.new("RGBA", size)
    for px, colour in bands:
        edge = Image.fromarray((np.clip((px - distance) / 2 + .5, 0, 1) * 255).astype("uint8"))
        layer = Image.new("RGBA", size, colour)
        layer.putalpha(edge.resize(size, Image.Resampling.BILINEAR))
        out.alpha_composite(layer)
    person = Image.new("RGBA", size)
    person.paste(picture.crop(box), (pad, pad))
    person.putalpha(alpha)
    out.alpha_composite(person)
    return out


def interpolate(keys: Keys, i: float) -> tuple[float, float, float]:
    frames = [k[0] for k in keys]
    scale, x, y = (float(np.interp(i, frames, [k[c] for k in keys])) for c in (1, 2, 3))
    return scale, x, y


def smooth_faces(rows: list[list[tuple[float, float, float, float]]], sigma: float) -> Any:
    """One steady face track (centre x, y, w, h) through *rows*; ``None`` when it is missing too often.

    Follows the largest face of the middle frames in both directions, fills short
    gaps and smooths out the detector's jitter.
    """
    order = sorted(range(len(rows)), key=lambda i: abs(i - len(rows) // 2))
    seed = next((i for i in order if rows[i]), None)
    if seed is None:
        return None
    track = np.full((len(rows), 4), np.nan)
    first = max(rows[seed], key=lambda f: f[2] * f[3])
    for path in (range(seed, len(rows)), range(seed, -1, -1)):
        last = first
        for i in path:
            near = min(rows[i], key=lambda f: math.hypot(f[0] - last[0], f[1] - last[1]), default=None)
            if near is not None and math.hypot(near[0] - last[0], near[1] - last[1]) < max(.06, last[2]):
                track[i] = last = near
    found = ~np.isnan(track[:, 0])
    if found.mean() < .6:
        return None
    frames = np.arange(len(rows))
    for c in range(4):
        track[:, c] = np.interp(frames, frames[found], track[found, c])
        track[:, c] = gaussian_filter1d(track[:, c], sigma if c < 2 else sigma * 3)
    return track


def dot_row(head_x: float, head_w: float, width: float, count: int = DOTS) -> tuple[list[float], float]:
    """Where the "。。。。。。" dots go: (centre x of each in order of appearance, diameter).

    The head keeps its own place in the row, so the dots grow outwards from it to
    both sides. They are head-sized unless the frame is too narrow for that.
    """
    gap = 1.2
    left, right = max(0.0, head_x - head_w * .6), max(0.0, width - head_x - head_w * .6)
    size = head_w
    while size > 4 and int(left / (size * gap)) + int(right / (size * gap)) < count:
        size *= .95
    room = {-1: int(left / (size * gap)), 1: int(right / (size * gap))}
    used = {-1: 0, 1: 0}
    out: list[float] = []
    side = 1 if right >= left else -1
    while len(out) < count and (used[1] < room[1] or used[-1] < room[-1]):
        if used[side] < room[side]:
            used[side] += 1
            out.append(head_x + side * (head_w * .6 + size * gap * (used[side] - .5)))
        side = -side
    return out, size


# ── one effect on one moment ─────────────────────────────────────


class _Scene:
    """The decoded frames of the moment plus lazily computed faces and masks."""

    def __init__(self, job: RenderJob, frames: list[Path], rate: Fraction, analyzer: SwiftVisionAnalyzer,
                 work: Path) -> None:
        self.job, self.frames, self.rate, self.analyzer, self.work = job, frames, rate, analyzer, work
        self.n = len(frames)
        with Image.open(frames[0]) as im:
            self.w, self.h = im.size
        self.u = min(self.w, self.h) / 1080       # sizes below are for a 1080-line picture
        self.colour = _rgba(str(job.params["color"]))
        self._faces: Any = None
        self._masks: dict[int, list[SubjectMask]] = {}
        self._cache: tuple[int, list[tuple[SubjectMask, Image.Image]]] = (-1, [])

    def f(self, seconds: float) -> int:
        return round(seconds * float(self.rate))

    def picture(self, i: int) -> Image.Image:
        with Image.open(self.frames[i]) as im:
            return im.convert("RGB")

    def faces(self) -> Any:
        """Per-frame [cx, cy, w, h] in pixels (y down), or ``None`` without a steady face."""
        if self._faces is None:
            track = smooth_faces(self.analyzer.face_boxes(self.frames), float(self.rate) / 25)
            if track is None:
                self._faces = False
            else:
                track[:, 1] = 1 - track[:, 1]
                self._faces = track * [self.w, self.h, self.w, self.h]
        return None if self._faces is False else self._faces

    def need_faces(self, smallest: float) -> Any:
        faces = self.faces()
        if faces is None:
            raise EffectUnavailable("no steady face")
        if float(np.median(faces[:, 3])) < smallest * self.h:
            raise EffectUnavailable("the face is too small")
        return faces

    def people(self, i: int) -> list[tuple[SubjectMask, Image.Image]]:
        """People in frame *i* with full-size masks. Above 30 fps every second frame is analysed."""
        step = 2 if self.rate > 30 else 1
        if not self._masks:
            wanted = list(range(0, self.n, step))
            rows = self.analyzer.subject_masks([self.frames[j] for j in wanted], self.work / "masks")
            self._masks = dict(zip(wanted, rows))
        i -= i % step
        if self._cache[0] != i:
            out = []
            for person in self._masks[i]:
                with Image.open(person.mask_path) as im:
                    values = np.asarray(im.convert("L"))
                blobs, count = label(values > 100)
                if count > 1:  # stray specks elsewhere in the frame are not this person
                    values = np.where(blobs == np.bincount(blobs.ravel())[1:].argmax() + 1, values, 0)
                out.append((person, Image.fromarray(values.astype("uint8")).resize((self.w, self.h))))
            self._cache = (i, out)
        return self._cache[1]

    def person(self, i: int, x: float) -> Image.Image | None:
        people = self.people(i)
        return min(people, key=lambda p: abs(p[0].x - x))[1] if people else None

    def caption(self, colour: Colour, size: float = 150, outer: Colour | None = _WHITE) -> Image.Image | None:
        if not self.job.text:
            return None
        return text_image(self.job.text, size * self.u, colour, outer=outer, max_width=self.w * .86)

    def caption_y(self, keys: Keys | None = None) -> float:
        """Low in the frame, or high when a face is in the way."""
        faces = self.faces()
        if faces is None:
            return self.h * .84
        _, cy, _, fh = np.median(faces, axis=0)
        if keys:
            scale, _, y = interpolate(keys, self.n / 2)
            cy, fh = self.h / 2 + (cy - self.h / 2) * scale - y, fh * scale
        in_the_way = cy + fh * .7 > self.h * .74 and cy - fh > self.h * .22
        return self.h * (.15 if in_the_way else .84)


def _zoom_keys(scene: _Scene, zoom: float, ramp: int, target: Any = None) -> Keys:
    """Zoom in over *ramp* frames, hold (following *target* when given) and cut back at the end."""
    n, w, h = scene.n, scene.w, scene.h

    def shift(i: int) -> tuple[float, float]:
        if target is None:
            return 0.0, 0.0
        x, y = (zoom - 1) * w / 2, (zoom - 1) * h / 2   # further would show the frame's edge
        return (float(np.clip(-(target[i][0] - w / 2) * zoom, -x, x)),
                float(np.clip((target[i][1] - h * .47) * zoom, -y, y)))

    keys: Keys = [(0, 1.0, 0.0, 0.0)]
    for i in sorted({*range(ramp, n - 2, max(1, scene.f(.1))), n - 2}):
        keys.append((i, zoom, *shift(i)))
    return [*keys, (n - 1, 1.0, 0.0, 0.0)]


def _bighead(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.07)
    text, y, u = s.caption(_YELLOW), s.caption_y(), s.u
    # A close-up needs less, or the head leaves the frame.
    grown = min(1.8, max(1.25, .62 * s.h / float(np.median(faces[:, 3]) * 1.75)))

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        cx, cy, fw, fh = faces[i]
        person = s.person(i, cx / s.w)
        if person is not None:
            head = Image.new("L", (s.w, s.h))
            ImageDraw.Draw(head).ellipse((cx - .85 * fw, cy - 1.25 * fh, cx + .85 * fw, cy + .6 * fh), fill=255)
            mask = ImageChops.multiply(person, head.filter(ImageFilter.GaussianBlur(3 * u)))
            box = (int(max(0, cx - 1.1 * fw)), int(max(0, cy - 1.35 * fh)),
                   int(min(s.w, cx + 1.1 * fw)), int(min(s.h, cy + .8 * fh)))
            if box[2] - box[0] > 8 and box[3] - box[1] > 8:
                scale = 1 + (grown - 1) * pop(i, 0, s.f(.25))
                chin, ox, oy = cy + .52 * fh, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                put(canvas, _cut_out(picture, mask, [(9 * u, s.colour)], box), cx + (ox - cx) * scale,
                    chin + (oy - chin) * scale, scale, 4 * math.sin(i / float(s.rate) * 7))
        if text:
            put(canvas, text, s.w / 2, y, pop(i, s.f(.5), s.f(.25)), -4)

    return [], draw


def _popout(s: _Scene) -> tuple[Keys, Draw]:
    middle = [p for p in s.people(s.n // 2) if .03 < p[0].area < .55]
    if not middle:
        raise EffectUnavailable("nobody to cut out")
    subject = max(middle, key=lambda p: p[0].area)[0]
    text, u = s.caption(_YELLOW), s.u
    r, g, b, _ = s.colour
    light: Colour = (r + (255 - r) // 2, g + (255 - g) // 2, b + (255 - b) // 2, 255)
    bands = [(24 * u, light), (17 * u, s.colour), (9 * u, _WHITE)]
    away = -1 if subject.x > .5 else 1
    copies = [(away * .52, .72, s.f(.28)), (away * .28, .82, s.f(.14)), (0.0, 1.06, 0)]  # back to front

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        mask = s.person(i, subject.x)
        box = mask.getbbox() if mask is not None else None
        if mask is not None and box is not None:
            cut = _cut_out(picture, mask, bands, box)
            for dx, scale, at in copies:
                shown = pop(i, at, s.f(.25))
                if shown:
                    put(canvas, cut, (box[0] + box[2]) / 2 + dx * s.w,
                        box[3] + 20 * u - cut.height * scale / 2 + (1 - shown) * .4 * s.h, scale * (.6 + .4 * shown))
        if text:
            put(canvas, text, s.w * (.5 + away * .12), s.h * .15, pop(i, s.f(.45), s.f(.25)), 6)

    return [], draw


def _headzoom(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.05)
    zoom = min(float(s.job.params["zoom"]), max(1.1, .62 * s.h / float(np.median(faces[:, 3]) * 1.5)))
    keys = _zoom_keys(s, zoom, max(2, s.f(.1)), faces)
    u = s.u
    mark = text_image(str(s.job.params["mark"]), 330 * u, s.colour, stroke=_WHITE, outer=(45, 25, 60, 255), rounded=True)
    text, y = s.caption(_YELLOW, 125), s.caption_y(keys)

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        scale, px, py = interpolate(keys, i)
        cx, cy = s.w / 2 + (faces[i][0] - s.w / 2) * scale + px, s.h / 2 + (faces[i][1] - s.h / 2) * scale - py
        fw, fh = faces[i][2] * scale, faces[i][3] * scale
        for j, (side, turn) in enumerate(((-1, 14), (1, -14))):
            at = s.f(.12 + j * .14)
            hop = abs(math.sin((i - at) / s.f(.18) * math.pi / 1.6)) * 28 * u if i > at + s.f(.24) else 0
            x = min(max(cx + side * max(.95 * fw, 170 * u), mark.width * .5), s.w - mark.width * .5)
            put(canvas, mark, x, max(mark.height * .55, cy - .5 * fh) - hop, pop(i, at, s.f(.25)),
                turn + 4 * math.sin(i / float(s.rate) * 8 + j))
        if text:
            put(canvas, text, s.w / 2, y, pop(i, s.f(.4), s.f(.25)))

    return keys, draw


def _bar(s: _Scene) -> tuple[Keys, Draw]:
    if not s.job.text:
        raise EffectUnavailable("no caption")
    u = s.u
    font = _font(round(66 * u))
    width = font.getlength(s.job.text)
    if width > s.w * .7:
        font = _font(int(66 * u * s.w * .7 / width))
        width = font.getlength(s.job.text)
    tab, height, edge = round(56 * u), round(118 * u), max(2, round(5 * u))
    bar = Image.new("RGBA", (round(width + tab + 110 * u), height))
    pen, border = ImageDraw.Draw(bar), (60, 40, 30, 255)
    pen.rounded_rectangle((0, 0, bar.width - 1, height - 1), 18 * u, fill=(255, 252, 240, 245), outline=border, width=edge)
    pen.rounded_rectangle((0, 0, tab, height - 1), 18 * u, fill=s.colour, outline=border, width=edge)
    pen.text(((bar.width + tab) / 2, height / 2), s.job.text, font=font, fill=(45, 30, 25, 255), anchor="mm")
    y = s.h * (.9 if s.caption_y() > s.h / 2 else .12)

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        put(canvas, bar, s.w / 2 - (1 - min(1.0, pop(i, 0, s.f(.3)))) * s.w, y)

    return [], draw


def _haha(s: _Scene) -> tuple[Keys, Draw]:
    u = s.u
    words = text_image(str(s.job.params["text"]), 104 * u, s.colour, outer=None)
    rng = random.Random(s.job.key)
    row_h, step = 128 * u, words.width + 110 * u
    rows = [(row_h * (j + .5), rng.uniform(0, step), rng.uniform(250, 350) * u) for j in range(int(s.h * .84 / row_h))]

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        for j, (y, shift, speed) in enumerate(rows):
            if i < s.f(j * .08):
                continue
            x = (shift - speed * i / float(s.rate)) % step - step
            while x < s.w:
                put(canvas, words, x + words.width / 2, y)
                x += step
        for person, mask in s.people(i):         # the words run behind the people
            if person.area > .03:
                canvas.putalpha(ImageChops.subtract(canvas.getchannel("A"), mask))

    return [], draw


def _punch(s: _Scene) -> tuple[Keys, Draw]:
    zoom, w, h, ramp = float(s.job.params["zoom"]), s.w, s.h, max(1, s.f(.04))
    faces, second, n = s.faces(), s.f(.5), s.n
    focus = np.median(faces, axis=0) if faces is not None else (w / 2, h / 2)

    def level(scale: float) -> tuple[float, float, float]:
        x, y = (scale - 1) * w / 2, (scale - 1) * h / 2
        return (scale, float(np.clip(-(focus[0] - w / 2) * scale, -x, x)),
                float(np.clip((focus[1] - h * .45) * scale, -y, y)))

    half, full = level(1 + (zoom - 1) * .45), level(zoom)
    keys: Keys = [(0, 1.0, 0.0, 0.0), (ramp, *half), (second, *half), (second + ramp, *full), (n - 2, *full),
                  (n - 1, 1.0, 0.0, 0.0)]
    text, y = s.caption(s.colour, 190, outer=None), s.caption_y(keys)

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        if text:
            put(canvas, text, w / 2, y, pop(i, second, s.f(.25)))

    return keys, draw


def _shake(s: _Scene) -> tuple[Keys, Draw]:
    rng = random.Random(s.job.key)
    step, count, amplitude = max(1, s.f(.04)), 12, 55 * s.u
    keys: Keys = [(0, 1.0, 0.0, 0.0)]
    for j in range(count):
        d = amplitude * (1 - j / count)
        keys.append((1 + j * step, 1.12, rng.choice((-1, 1)) * d, rng.choice((-1, 1)) * d * .7))
    keys += [(1 + count * step, 1.0, 0.0, 0.0), (s.n - 1, 1.0, 0.0, 0.0)]
    text, y = s.caption(s.colour, 200), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        if text:
            _, x, up = interpolate(keys, i)
            put(canvas, text, s.w / 2 + x, y - up, pop(i, 1, s.f(.25)), -4)

    return keys, draw


def _speed(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.faces()
    keys = _zoom_keys(s, float(s.job.params["zoom"]), max(2, s.f(.08)), faces)
    scale, px, py = interpolate(keys, s.n / 2)
    focus = np.median(faces, axis=0) if faces is not None else (s.w / 2, s.h * .45)
    cx, cy = s.w / 2 + (focus[0] - s.w / 2) * scale + px, s.h / 2 + (focus[1] - s.h / 2) * scale - py
    far, sheets = 2 * max(s.w, s.h), []
    for seed in range(4):
        rng, sheet, turn = random.Random(seed), Image.new("RGBA", (s.w, s.h)), 0.0
        pen = ImageDraw.Draw(sheet)
        while turn < 360:
            turn += rng.uniform(1.2, 4.2)
            a, half, near = math.radians(turn), math.radians(rng.uniform(.25, 1.1)), rng.uniform(.92, 1.25)
            pen.polygon(
                [(cx + math.cos(a) * s.w * .32 * near, cy + math.sin(a) * s.h * .37 * near),
                 *((cx + math.cos(a + q) * far, cy + math.sin(a + q) * far) for q in (-half, half))],
                fill=(255, 255, 255, 235) if rng.random() < .35 else (15, 15, 20, 235),
            )
        sheets.append(sheet)
    text, y = s.caption(s.colour, 180), s.caption_y(keys)

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        canvas.alpha_composite(sheets[int(i / float(s.rate) * 12) % 4])
        if text:
            put(canvas, text, s.w / 2, y, pop(i, s.f(.2), s.f(.25)), -3)

    return keys, draw


def _freeze(s: _Scene) -> tuple[Keys, Draw]:
    s.need_faces(.05)
    still = s.picture(0).convert("RGBA")
    ImageDraw.Draw(still).rectangle((0, 0, s.w - 1, s.h - 1), outline=_WHITE, width=max(4, round(26 * s.u)))
    text, y, flash = s.caption(s.colour, 180), s.caption_y(), max(2, s.f(.1))

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        canvas.alpha_composite(still)
        if i < flash:
            canvas.alpha_composite(Image.new("RGBA", (s.w, s.h), (255, 255, 255, int(230 * (1 - i / flash)))))
        if text:
            put(canvas, text, s.w / 2, y, pop(i, s.f(.25), s.f(.25)), 3)

    return [], draw


def _dots(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.05)
    middle = float(np.median(faces[:, 0]))
    spots, size = dot_row(middle, float(np.median(faces[:, 2])) * 1.35, s.w)
    if len(spots) < DOTS or size < 24 * s.u:
        raise EffectUnavailable("no room for the dots")
    big = 256                                    # drawn large, then scaled down: smooth edges
    grid = np.arange(big) / (big / 2) - 1 + 1 / big
    xs, ys = np.meshgrid(grid, grid)
    light = np.clip(1.12 - .5 * np.hypot(xs + .35, ys + .45), .55, 1.25)[..., None]
    ball = np.clip(np.array(s.colour[:3]) * light + 14, 0, 255)
    alpha = np.clip((1 - np.hypot(xs, ys)) * big / 5, 0, 1) * 247
    dot = Image.fromarray(np.dstack([ball, alpha]).astype("uint8")).resize(
        (round(size), round(size)), Image.Resampling.LANCZOS)

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        dx, y = faces[i][0] - middle, faces[i][1] - faces[i][3] * .12   # the head's centre, hair included
        for j, x in enumerate(spots):
            put(canvas, dot, x + dx, y, pop(i, s.f(DOT_FIRST_S + j * DOT_STEP_S), s.f(.22)))

    return [], draw


_DRAWERS: dict[str, Callable[[_Scene], tuple[Keys, Draw]]] = {
    "bighead-track": _bighead, "person-popout": _popout, "question-head": _headzoom, "exclaim-head": _headzoom,
    "caption-bar": _bar, "caption-haha": _haha, "punch-in": _punch, "screen-shake": _shake, "speed-lines": _speed,
    "freeze-frame": _freeze, "speechless-dots": _dots,
}


# ── ffmpeg in and out ────────────────────────────────────────────


def _warp(im: Image.Image, scale: float, x: float, y: float) -> Image.Image:
    """Scale about the centre, then move (y up) — what Final Cut Pro does with the keyframes."""
    if (scale, x, y) == (1, 0, 0):
        return im
    w, h = im.size
    return im.transform((w, h), Image.Transform.AFFINE,
                        (1 / scale, 0, w / 2 - (w / 2 + x) / scale, 0, 1 / scale, h / 2 - (h / 2 - y) / scale),
                        Image.Resampling.BILINEAR)


def _encoder(size: tuple[int, int], pixels: str, rate: Fraction, args: list[str], out: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", pixels, "-s", f"{size[0]}x{size[1]}",
         "-r", str(rate), "-i", "-", "-vf", "scale=out_color_matrix=bt709", *args,
         "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", str(out)],
        stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )


class FfmpegEffectRenderer:
    def __init__(self, analyzer: SwiftVisionAnalyzer) -> None:
        self._analyzer = analyzer
        self._probe = FfmpegProbe()

    def frame(self, clip_path: Path, at_s: float, out: Path) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        self._run(["-ss", f"{max(0.0, at_s):.3f}", "-i", str(clip_path), "-frames:v", "1", "-vf", "scale=768:-2",
                   "-q:v", "4", str(out)])
        if not out.is_file():
            raise RuntimeError(f"no picture at {at_s:.2f}s in {clip_path.name}")
        return out

    def render(self, job: RenderJob) -> Rendered:
        info = parse_probe(self._probe.probe_json(job.clip_path))
        template = TEMPLATES[job.template]
        if template.copies_picture and info.color_space not in (None, "1-1-1 (Rec. 709)"):
            # A copied piece of an HDR picture would not match the picture around it.
            raise EffectUnavailable("HDR footage")
        assert info.rate is not None
        rate = info.rate
        while rate > 60:
            rate /= 2
        with tempfile.TemporaryDirectory(prefix="cutfinder-effect-") as tmp:
            work = Path(tmp)
            frames = self._decode(job, info, rate, max(8, round(template.dur_s * rate)), work)
            scene = _Scene(job, frames, rate, self._analyzer, work)
            keys, draw = _DRAWERS[job.template](scene)
            overlay, preview, poster = self._encode(job, scene, keys, draw)
        return Rendered(overlay, preview, poster, [
            (float(k / rate), scale, x / scene.h * 100, y / scene.h * 100) for k, scale, x, y in keys
        ])

    def _run(self, args: list[str]) -> None:
        proc = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True,
                              timeout=_TIMEOUT_S)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()[-300:]}")

    def _decode(self, job: RenderJob, info: MediaInfo, rate: Fraction, count: int, work: Path) -> list[Path]:
        shrink = min(1.0, _LONG_SIDE / max(info.width, info.height))
        width, height = (max(2, round(v * shrink / 2) * 2) for v in (info.width, info.height))
        # Half a frame early, so rounding never skips the first frame.
        start = max(0.0, job.at_s - .5 / float(rate))
        self._run(["-ss", f"{start:.6f}", "-i", str(job.clip_path), "-an", "-vf", f"fps={rate},scale={width}:{height}",
                   "-frames:v", str(count), "-q:v", "2", str(work / "%05d.jpg")])
        frames = sorted(work.glob("*.jpg"))
        if len(frames) < 2:
            raise RuntimeError(f"no pictures at {job.at_s:.2f}s in {job.clip_path.name}")
        # The very end of a clip can fall a frame short: hold the last one.
        return frames + [frames[-1]] * (count - len(frames))

    def _encode(self, job: RenderJob, scene: _Scene, keys: Keys, draw: Draw) -> tuple[Path, Path, Path]:
        overlays, previews = job.out_dir / "overlays", job.out_dir / "previews"
        for folder in (overlays, previews):
            folder.mkdir(parents=True, exist_ok=True)
        finals = [overlays / f"{job.key}.mov", previews / f"{job.key}.mp4", previews / f"{job.key}.jpg"]
        parts = [p.with_name(f".{p.stem}.part{p.suffix}") for p in finals]
        size = (_PREVIEW_WIDTH, round(scene.h * _PREVIEW_WIDTH / scene.w / 2) * 2)
        encoders = [
            _encoder((scene.w, scene.h), "rgba", scene.rate,
                     ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-alpha_bits", "8",
                      "-qscale:v", "9", "-vendor", "apl0"], parts[0]),
            _encoder(size, "rgb24", scene.rate,
                     ["-c:v", "libx264", "-crf", "23", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                      "-movflags", "+faststart"], parts[1]),
        ]
        try:
            pipes: list[IO[bytes]] = [e.stdin for e in encoders if e.stdin is not None]
            for i in range(scene.n):
                picture, canvas = scene.picture(i), Image.new("RGBA", (scene.w, scene.h))
                draw(i, picture, canvas)
                pipes[0].write(canvas.tobytes())
                moved = _warp(picture, *interpolate(keys, i)) if keys else picture
                view = moved.resize(size).convert("RGBA")
                view.alpha_composite(canvas.resize(size))
                small = view.convert("RGB")
                pipes[1].write(small.tobytes())
                if i == round(scene.n * .7):
                    small.save(parts[2], quality=85)
            for encoder, pipe in zip(encoders, pipes):
                pipe.close()
                if encoder.wait(timeout=_TIMEOUT_S) != 0:
                    raise RuntimeError("ffmpeg could not write the effect")
            for part, final in zip(parts, finals):
                os.replace(part, final)
        finally:
            for encoder in encoders:
                if encoder.poll() is None:
                    encoder.kill()
                    encoder.wait()
            for part in parts:
                part.unlink(missing_ok=True)
        return finals[0], finals[1], finals[2]
