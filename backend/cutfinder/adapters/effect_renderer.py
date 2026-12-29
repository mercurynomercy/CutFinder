"""FfmpegEffectRenderer — draws one effect over a moment of a clip.

Writes a transparent ProRes 4444 overlay, a small preview and its poster
(``overlays/<key>.mov``, ``previews/<key>.mp4`` / ``.jpg``) into the job's folder, and returns the picture moves (zoom,
shake) that Final Cut Pro applies natively as keyframes. The clip is only read;
its frames are decoded into a temporary folder.
"""

from __future__ import annotations

import colorsys
import math
import os
import random
import subprocess
import tempfile
from collections.abc import Callable
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import IO, Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps
from scipy.ndimage import distance_transform_edt, gaussian_filter, gaussian_filter1d, label

from ..cutplan.fcpxml import MediaInfo, parse_probe
from ..domain.models import SubjectMask
from ..effects.catalog import (
    BOLTS_S,
    BUBBLE_POP_S,
    BURST_STEP_S,
    DOT_FIRST_S,
    DOT_STEP_S,
    DOTS,
    GLOOM_BOLT_S,
    STRIKE_S,
    SWEAT_S,
    TEMPLATES,
    WORD_FIRST_S,
    WORD_LAST_S,
    WORDS,
)
from ..ports.effects import EffectUnavailable, Rendered, RenderJob
from .effect_clouds import Puff, bolt, cloud_image
from .effect_fire import burn, flame_image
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


def smooth_faces(rows: list[list[tuple[float, ...]]], sigma: float) -> Any:
    """One steady face track (centre x, y, w, h and any marks) through *rows*; ``None`` when it is missing too often.

    Follows the largest face of the middle frames in both directions, fills short
    gaps and smooths out the detector's jitter.
    """
    order = sorted(range(len(rows)), key=lambda i: abs(i - len(rows) // 2))
    seed = next((i for i in order if rows[i]), None)
    if seed is None:
        return None
    columns = len(rows[seed][0])
    track = np.full((len(rows), columns), np.nan)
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
    for c in range(columns):
        track[:, c] = np.interp(frames, frames[found], track[found, c])
        track[:, c] = gaussian_filter1d(track[:, c], sigma * 3 if c in (2, 3) else sigma)
    return track


Box = tuple[float, float, float, float]


def dot_row(head: Box, others: list[Box], width: float, height: float, count: int = DOTS) -> tuple[list[float], float, float]:
    """Where the small heads that stand for "……" go: (centre x of each from left to right, their y, their width).

    Half of them on each side of *head* (centre x, y, w, h; y down), evenly spaced at the height of
    the face. They move up or down and shrink a little when that hides fewer of the *others*.
    """
    x, y, w, h = head
    best: tuple[float, list[float], float, float] | None = None
    for smaller, size in enumerate((.52 * w, .44 * w, .36 * w)):
        gap = 1.32 * size
        near = .86 * w + .5 * size                                  # past the hair
        spots = sorted(x + side * (near + j * gap) for side in (-1, 1) for j in range(count // 2))
        if spots[0] < .7 * size or spots[-1] > width - .7 * size:
            continue
        for moved, off in enumerate((.1, -.2, .4, -.5, -.8)):
            row = y + off * h
            if not size < row < height - size:
                continue
            hidden = sum(abs(o[0] - at) < .5 * (o[2] + size) and abs(o[1] - row) < .5 * o[3] + .7 * size
                         for o in others for at in spots)
            cost = 10 * hidden + smaller + .5 * moved
            if best is None or cost < best[0]:
                best = cost, spots, row, size
    if best is None:
        raise EffectUnavailable("no room for the dots")
    return best[1:]


# ── one effect on one moment ─────────────────────────────────────


class _Scene:
    """The decoded frames of the moment plus lazily computed faces and masks."""

    def __init__(self, job: RenderJob, frames: list[Path], rate: Fraction, analyzer: SwiftVisionAnalyzer,
                 work: Path, scene_frames: list[Path]) -> None:
        self.scene_frames = scene_frames         # the other footage, for the effect that shows some
        self.job, self.frames, self.rate, self.analyzer, self.work = job, frames, rate, analyzer, work
        self.seed = job.tweak.seed or job.key
        self.n = len(frames)
        with Image.open(frames[0]) as im:
            self.w, self.h = im.size
        self.u = min(self.w, self.h) / 1080       # sizes below are for a 1080-line picture
        self.colour = _rgba(job.tweak.colour or str(job.params["color"]))
        self.canvases: dict[str, Image.Image] = {}
        self._faces: Any = None
        self._rows: list[list[tuple[float, ...]]] = []
        self._masks: dict[int, list[SubjectMask]] = {}
        self._everyone: Image.Image | None = None
        self._cache: tuple[int, list[tuple[SubjectMask, Image.Image]]] = (-1, [])

    def f(self, seconds: float) -> int:
        return round(seconds * float(self.rate))

    def picture(self, i: int) -> Image.Image:
        with Image.open(self.frames[i]) as im:
            return im.convert("RGB")

    def faces(self) -> Any:
        """Per-frame [cx, cy, w, h] in pixels (y down), or ``None`` without a steady face."""
        if self._faces is None:
            self._rows = self.analyzer.face_boxes(self.frames)
            track = smooth_faces(self._rows, float(self.rate) / 25)
            if track is None:
                self._faces = False
            else:
                track[:, 1] = 1 - track[:, 1]
                self._faces = track * [self.w, self.h, self.w, self.h]
        return None if self._faces is False else self._faces

    def neighbours(self) -> list[tuple[float, float, float, float]]:
        """The other faces in the middle of the moment, as :meth:`faces`."""
        faces, i = self.faces(), self.n // 2
        if faces is None:
            return []
        rows = [(x * self.w, (1 - y) * self.h, w * self.w, h * self.h) for x, y, w, h, *_ in self._rows[i]]
        cx, cy, fw, _ = faces[i][:4]
        return [f for f in rows if math.hypot(f[0] - cx, f[1] - cy) > .5 * fw]

    def need_faces(self, smallest: float) -> Any:
        faces = self.faces()
        if faces is None:
            raise EffectUnavailable("no steady face")
        if float(np.median(faces[:, 3])) < smallest * self.h:
            raise EffectUnavailable("the face is too small")
        return faces

    def marks(self, smallest: float) -> Any:
        """Per-frame face box, then x, y of the left eye, the right eye, under the nose and both lower lids, in pixels."""
        track = smooth_faces(self.analyzer.face_marks(self.frames), float(self.rate) / 25)
        if track is None:
            raise EffectUnavailable("no steady face")
        if float(np.median(track[:, 3])) < smallest:
            raise EffectUnavailable("the face is too small")
        track[:, [1, 5, 7, 9, 11, 13]] = 1 - track[:, [1, 5, 7, 9, 11, 13]]
        return track * np.tile([self.w, self.h], 7)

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

    def everyone(self, i: int) -> Image.Image | None:
        """One mask of all people who matter in the picture; the last one known when a frame has none."""
        kept = [m for p, m in self.people(i) if p.area > .03]
        if kept:
            self._everyone = kept[0]
            for more in kept[1:]:
                self._everyone = ImageChops.lighter(self._everyone, more)
        return self._everyone

    def on(self, layer: str) -> Image.Image:
        """The canvas of one layer in this frame; the only one there is when the effect is in one piece."""
        return self.canvases.get(layer) or next(iter(self.canvases.values()))

    def behind_people(self, layer: Image.Image, i: int) -> None:
        """Put the people of frame *i* in front of *layer*."""
        mask = self.everyone(i)
        if mask is None:
            raise EffectUnavailable("nobody to put it behind")
        layer.putalpha(ImageChops.subtract(layer.getchannel("A"), mask))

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
            put(s.on(WORDS), text, s.w / 2, y, pop(i, s.f(.5), s.f(.25)), -4)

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
            put(s.on(WORDS), text, s.w * (.5 + away * .12), s.h * .15, pop(i, s.f(.45), s.f(.25)), 6)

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
            put(s.on(WORDS), text, s.w / 2, y, pop(i, s.f(.4), s.f(.25)))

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


def _words(s: _Scene) -> tuple[Keys, Draw]:
    """Nothing but the caption: low in the frame, and never on a face."""
    whole = s.caption(s.colour)
    if whole is None:
        raise EffectUnavailable("no caption")
    faces, turn = s.faces(), 3
    main = [tuple(f) for f in faces[::5]] if faces is not None else []
    for avoided in ([*main, *s.neighbours()], main):       # other people's faces too, if that is possible
        for scale in (1, .8, .6):
            text = whole.resize((round(whole.width * scale), round(whole.height * scale)), Image.Resampling.LANCZOS)
            half_w, half_h = text.width / 2, text.height / 2 + text.width / 2 * math.sin(math.radians(turn))
            low, high = s.h * .98 - half_h, s.h * .02 + half_h
            for y in (min(s.h * .84, low), low, max(s.h * .15, high), high):
                if all(abs(cx - s.w / 2) > half_w + .55 * fw or abs(cy - y) > half_h + .55 * fh for cx, cy, fw, fh in avoided):
                    def draw(i: int, picture: Image.Image, canvas: Image.Image, text: Image.Image = text, y: float = y) -> None:
                        put(canvas, text, s.w / 2, y, pop(i, 0, s.f(.25)), turn)

                    return [], draw
    raise EffectUnavailable("no room beside the face")


def _haha(s: _Scene) -> tuple[Keys, Draw]:
    u = s.u
    words = text_image(str(s.job.params["text"]), 104 * u, s.colour, outer=None)
    rng = random.Random(s.seed)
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
            put(s.on(WORDS), text, w / 2, y, pop(i, second, s.f(.25)))

    return keys, draw


def _shake(s: _Scene) -> tuple[Keys, Draw]:
    rng = random.Random(s.seed)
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
            put(s.on(WORDS), text, s.w / 2 + x, y - up, pop(i, 1, s.f(.25)), -4)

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
            put(s.on(WORDS), text, s.w / 2, y, pop(i, s.f(.2), s.f(.25)), -3)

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
            put(s.on(WORDS), text, s.w / 2, y, pop(i, s.f(.25), s.f(.25)), 3)

    return [], draw


def _small_head(s: _Scene, i: int, picture: Image.Image, face: Any, bands: list[tuple[float, Colour]]) -> Image.Image | None:
    """The person's own head in frame *i*, cut out with an outline, without the shoulders."""
    cx, cy, w, h = face[:4]
    person = s.person(i, cx / s.w)
    if person is None:
        return None
    shape = Image.new("L", (s.w, s.h))
    ImageDraw.Draw(shape).ellipse((cx - .74 * w, cy - 1.05 * h, cx + .74 * w, cy + .62 * h), fill=255)
    mask = ImageChops.multiply(person, shape.filter(ImageFilter.GaussianBlur(2 * s.u)))
    box = (int(max(0, cx - .8 * w)), int(max(0, cy - 1.12 * h)), int(min(s.w, cx + .8 * w)), int(min(s.h, cy + .7 * h)))
    return _cut_out(picture, mask, bands, box) if box[2] - box[0] > 8 and box[3] - box[1] > 8 else None


def _dots(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.08)
    x, y, fw, fh = (float(v) for v in np.median(faces, axis=0)[:4])
    if s.person(s.n // 2, x / s.w) is None:
        raise EffectUnavailable("nobody to cut out")
    sway = gaussian_filter1d(faces[:, 0] - x, s.f(.3)), gaussian_filter1d(faces[:, 1] - y, s.f(.3))
    # The row moves with the person, so what counts is where the others are seen from there.
    others = [(ox * s.w - sway[0][i], (1 - oy) * s.h - sway[1][i], ow * s.w, oh * s.h)
              for i in range(0, s.n, 5) for ox, oy, ow, oh, *_ in s._rows[i]]
    spots, row, size = dot_row((x, y, fw, fh), [o for o in others if abs(o[0] - x) > .8 * fw], s.w, s.h)
    scale = size / (1.48 * fw)                                   # the cut-out is that much wider than the face
    bands = [(max(3.0, .06 * size) / scale, s.colour)]
    last: list[Image.Image] = []

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        head = _small_head(s, i, picture, faces[i], bands) or (last[0] if last else None)
        if head is None:
            return
        last[:] = [head]
        small = head.resize((max(1, round(head.width * scale)), max(1, round(head.height * scale))), Image.Resampling.LANCZOS)
        for j, at in enumerate(spots):
            put(canvas, small, at + sway[0][i], row + sway[1][i], pop(i, s.f(DOT_FIRST_S + j * DOT_STEP_S), s.f(.16)))

    return [], draw


def _sweat(s: _Scene) -> tuple[Keys, Draw]:
    marks = s.marks(.08)
    x, y, fw, fh = (float(v) for v in np.median(marks, axis=0)[:4])
    zoom, last = 1.12, s.n - 1
    # The picture creeps in on the face, which stays where it is, and cuts back at the end.
    keys: Keys = [(0, 1.0, 0.0, 0.0), (last - 1, zoom, (x - s.w / 2) * (1 - zoom), (s.h / 2 - y) * (1 - zoom)),
                  (last, 1.0, 0.0, 0.0)]
    w, h = round(.21 * fw * zoom), round(.33 * fw * zoom)
    # A glossy drop: how far inside each point is gives the shading, dark at the rim and lit from below.
    k = 3
    ys, xs = np.mgrid[0:h * k, 0:w * k].astype("float32")
    down, across = (ys + .5) / (h * k), (xs + .5) / (w * k) * 2 - 1
    turn = np.arccos(np.clip(1 - 2 * down, -1, 1))
    half = np.maximum(1e-3, .97 * np.sin(turn) * np.sin(turn / 2) ** 1.25 / .79)
    inside = np.clip((half - np.abs(across)) * w * k / 2 + .5, 0, 1)
    depth = np.sqrt(np.clip(1 - (across / half) ** 2, 0, 1)) * np.sqrt(np.clip(1 - np.clip((down - .66) / .34, 0, 1) ** 2, 0, 1))
    pale = np.array(_tint(s.colour, .72)[:3], dtype="float32")
    dark = np.array(_tint(s.colour, -.42)[:3], dtype="float32")
    middle = np.array(s.colour[:3], dtype="float32")
    glow = np.clip(np.exp(-((across / .75) ** 2 + ((down - .8) / .17) ** 2)) * 1.1, 0, 1)[..., None]
    rgb = dark + (middle - dark) * np.clip(depth * 1.5, 0, 1)[..., None]
    rgb = rgb + (pale - rgb) * glow * .75
    shine = np.exp(-(((across + .34) / .17) ** 2 + ((down - .58) / .12) ** 2) ** 2)[..., None]
    rgb = rgb + (255 - rgb) * shine * .92
    drop = Image.fromarray(np.dstack([rgb, inside * 242]).clip(0, 255).astype("uint8")).resize((w, h), Image.Resampling.LANCZOS)

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, m = i / float(s.rate), marks[i]
        scale = interpolate(keys, i)[0]
        lean = math.atan2(m[7] - m[5], m[6] - m[4])
        grown = pop(i, s.f(SWEAT_S), s.f(.3))
        slid = min(1.0, max(0.0, (t - SWEAT_S - .75) / 1.1))
        out, up = .47 * fw, (.5 - .3 * slid * slid * (3 - 2 * slid)) * fh              # it hangs, then slides
        px = m[0] + math.cos(lean) * out + math.sin(lean) * up
        py = m[1] + math.sin(lean) * out - math.cos(lean) * up
        put(canvas, drop, x + (px - x) * scale, y + (py - y) * scale, grown * scale / zoom, -math.degrees(lean))

    return keys, draw


def _tint(colour: Colour, light: float, turn: float = 0.0) -> Colour:
    """*colour* towards white (light > 0) or black (< 0), its hue turned by *turn* of a circle."""
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in colour[:3]))
    r, g, b = colorsys.hsv_to_rgb((h + turn) % 1, s, v)
    to = 1.0 if light > 0 else 0.0
    r, g, b = (round(255 * (c + (to - c) * abs(light))) for c in (r, g, b))
    return r, g, b, 255


def _sprite(width: float, height: float, paint: Callable[[ImageDraw.ImageDraw, float], None]) -> Image.Image:
    """Let *paint* draw at three times the size (it gets the pen and the factor 3) and shrink: smooth edges."""
    size = (max(1, round(width)), max(1, round(height)))
    im = Image.new("RGBA", (size[0] * 3, size[1] * 3))
    paint(ImageDraw.Draw(im), 3.0)
    return im.resize(size, Image.Resampling.LANCZOS)


def _above_head(s: _Scene, faces: Any, height: float) -> float:
    """How far above the face's centre something *height* tall stands: on the head, lower if the frame ends there."""
    _, cy, _, fh = np.median(faces, axis=0)[:4]
    foot = min(.78 * fh, cy - height)       # the top of the head is about .95 up; a hat sits a little lower
    if foot < .42 * fh:                     # any lower and it hides the eyes
        raise EffectUnavailable("no room above the head")
    return float(foot)


_FIRE_ROOM = .22               # face heights above the hair that a fire on the head needs; tips may leave the frame


def _fire(s: _Scene) -> tuple[Keys, Draw]:
    marks = s.marks(.08)
    fw, fh = float(np.median(marks[:, 2])), float(np.median(marks[:, 3]))
    on_top = float(np.median(marks[:, 1])) - .95 * fh > _FIRE_ROOM * fh       # else the frame ends at the hair: out of the ears
    cells = 170                                                       # per face width
    wide, tall, below = (2.4, 2.6, -.35) if on_top else (4.2, 2.2, .45)    # in face widths; *below* the face's centre
    ys, xs = np.mgrid[0:round(tall * cells), 0:round(wide * cells)].astype("float32") / cells
    xs, ys = xs - wide / 2, ys - tall + below                         # from the face's centre
    if on_top:
        around = np.arctan2(xs / .64, -ys / (.98 * fh / fw))
        out = np.hypot(xs / .64, ys / (.98 * fh / fw))
        source = np.clip(1 - np.abs(out - 1) / .16, 0, 1) ** .5 * np.clip((1.1 - np.abs(around)) / .8, 0, 1)
        up = np.clip((-ys - fh / fw) / 1.4, 0, 1)
        draught = (-xs * (.2 + 1.6 * up), np.full_like(xs, -2.4))
    else:
        side = np.sign(xs)
        source = np.clip(1 - np.hypot((np.abs(xs) - .8) / .18, ys / np.clip(.6 * (np.abs(xs) - .58), .01, .13)), 0, 1) ** .5
        near = np.exp(-np.maximum(0, np.abs(xs) - .7) / .45)
        draught = (side * (.5 + 4 * near), 2.6 * ys * near - .3 - 2.4 * (1 - near))        # a jet that fans out, then rises
    moved = gaussian_filter1d(np.gradient(marks[:, 0]), s.f(.06)) * float(s.rate) / fw
    heats = burn(source, draught, [float(-.6 * v) for v in moved], float(s.rate),
                 int.from_bytes(s.seed.encode()[:6], "big"), cells, 2.0 if on_top else 1.3)
    stops = [(0.0, _tint(s.colour, -.6)[:3], 0.0), (.08, _tint(s.colour, -.4)[:3], .2), (.2, _tint(s.colour, -.12)[:3], .75),
             (.42, _tint(s.colour, .1, .045)[:3], .95), (.68, _tint(s.colour, .3, .09)[:3], 1.0),
             (1.0, _tint(s.colour, .78, .12)[:3], 1.0)]
    size = (round(wide * fw), round(tall * fw))
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        m = marks[i]
        lean = math.atan2(m[7] - m[5], m[6] - m[4])
        far = (tall / 2 - below) * fw
        put(canvas, flame_image(next(heats), size, stops), m[0] + math.sin(lean) * far, m[1] - math.cos(lean) * far,
            1, -math.degrees(lean))
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.5), s.f(.25)), -4)

    return [], draw


def _puff(size: float) -> Image.Image:
    def paint(pen: ImageDraw.ImageDraw, k: float) -> None:
        r = size * k
        lumps = [(.5, .52, .3), (.28, .58, .2), (.72, .58, .2), (.38, .34, .2), (.62, .34, .2)]
        for grow, fill in ((.045, (120, 130, 145, 235)), (0, (250, 252, 255, 240))):
            for x, y, q in lumps:
                q += grow
                pen.ellipse(((x - q) * r, (y - q) * r, (x + q) * r, (y + q) * r), fill=fill)

    return _sprite(size, size, paint)


def _kettle(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.08)
    fw = float(np.median(faces[:, 2]))
    w, h = 1.9 * fw, 1.0 * fw                    # spout and handle included
    foot = _above_head(s, faces, h * .95)
    ink, light, dark = _tint(s.colour, -.75), _tint(s.colour, .55), _tint(s.colour, -.25)

    def body(pen: ImageDraw.ImageDraw, k: float) -> None:
        x, y, line = w * k, h * k, round(.026 * w * k)
        pen.arc((.68 * x, .3 * y, .97 * x, .82 * y), -100, 100, fill=ink, width=line * 3)          # handle
        pen.arc((.68 * x + line, .3 * y + line, .97 * x - line, .82 * y - line), -100, 100, fill=dark, width=line)
        spout = [(.31 * x, .82 * y), (.13 * x, .56 * y), (.03 * x, .3 * y), (.13 * x, .25 * y), (.2 * x, .42 * y),
                 (.34 * x, .5 * y)]
        pen.polygon(spout, fill=s.colour)
        pen.line([*spout, spout[0]], fill=ink, width=line, joint="curve")
        pen.rounded_rectangle((.22 * x, .3 * y, .78 * x, .97 * y), .26 * y, fill=s.colour, outline=ink, width=line)
        pen.rounded_rectangle((.27 * x, .78 * y, .73 * x, .92 * y), .07 * y, fill=dark)
        pen.arc((.27 * x, .37 * y, .5 * x, .8 * y), 170, 262, fill=light, width=line)
        # Two cross brows and a clenched mouth of its own: the kettle does the raging, not the face below.
        for a, b in (((.36, .5), (.46, .57)), ((.64, .5), (.54, .57))):
            pen.line([(a[0] * x, a[1] * y), (b[0] * x, b[1] * y)], fill=ink, width=round(line * 1.3))
        for cx in (.42, .58):
            pen.ellipse(((cx - .02) * x, .59 * y, (cx + .02) * x, .67 * y), fill=ink)
        pen.line([((.43 + .02 * j) * x, (.75 if j % 2 else .71) * y) for j in range(8)], fill=ink, width=line, joint="curve")

    def cover(pen: ImageDraw.ImageDraw, k: float) -> None:
        x, y, line = .44 * w * k, .3 * h * k, round(.026 * w * k)
        pen.ellipse((.4 * x, .04 * y, .6 * x, .46 * y), fill=dark, outline=ink, width=line)
        pen.pieslice((.02 * x, .3 * y, .98 * x, 1.6 * y), 180, 360, fill=s.colour, outline=ink, width=line)

    pot, lid, puff = _sprite(w, h, body), _sprite(.44 * w, .3 * h, cover), _puff(.8 * fw)
    rng = random.Random(s.seed)
    # (seconds, where it starts and heads for, in kettle sizes from the kettle's centre)
    steam = [(.4 + j * .055, *((-.44, -.25, -.7, -.5) if j % 3 else (.0, -.3, .3, -.8)), rng.uniform(-.2, .2))
             for j in range(int((TEMPLATES[s.job.template].dur_s - .5) / .055))]
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, landed = i / float(s.rate), pop(i, 0, s.f(.3))
        boiling = min(1.0, max(0.0, (t - .35) / .5))
        cx = faces[i][0] + boiling * .02 * fw * math.sin(t * 55)
        cy = faces[i][1] - foot - h / 2 - (1 - min(1.0, landed)) * h
        for at, x0, y0, dx, dy, off in steam:
            age = (t - at) / .75
            if 0 <= age < 1:
                cloud = puff.copy()
                cloud.putalpha(puff.getchannel("A").point(lambda a, fade=1 - age ** 2: int(a * fade)))
                put(canvas, cloud, cx + (x0 + dx * age * .5 + off * age) * w * .95, cy + (y0 + dy * age * .6) * h,
                    .25 + .75 * age ** .6)
        hop = boiling * abs(math.sin(t * 24)) * .13 * h
        put(canvas, lid, cx, cy - .27 * h - hop, landed, 7 * boiling * math.sin(t * 31))
        put(canvas, pot, cx, cy, landed, 2.5 * boiling * math.sin(t * 40))
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.5), s.f(.25)), -4)

    return [], draw


def cloud_room(head: tuple[float, float, float, float], others: list[tuple[float, float, float, float]],
               margin: float) -> tuple[float, float, float]:
    """(width, bottom above the face's centre, sideways shift) of a cloud over *head* that stays inside the frame.

    It keeps its height above the head and shrinks or sinks into the hair when the
    frame ends there. It leans away from a face next to it and gets narrower.
    """
    cx, cy, fw, fh = head
    tall = .46                                   # height of the cloud in widths
    width = min(2.3 * fw, (cy - .45 * fh - margin) / tall)
    shift = 0.0
    for x, y, w, h in others:
        if abs(y - cy) < fh + h and width > 0:
            free = abs(x - cx) - .7 * w          # up to where the other head begins
            over = width / 2 - free
            if over > 0:
                lean = min(over, .3 * fw)
                shift -= math.copysign(lean, x - cx)
                width = max(min(width, 1.6 * fw), width - 2 * (over - lean))
    if width < 1.15 * fw:
        raise EffectUnavailable("no room above the head")
    return width, min(.82 * fh, cy - margin - tall * width), shift


def _cloud(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.08)
    fw, fh = float(np.median(faces[:, 2])), float(np.median(faces[:, 3]))
    highest = float(np.percentile(faces[:, 1], 5))        # the head may bob up
    w, foot, shift = cloud_room((float(np.median(faces[:, 0])), highest, fw, fh), s.neighbours(), .015 * s.h)
    h, rng = .46 * w, random.Random(s.seed)
    size = (1.3 * w, 1.35 * h)
    # Rows of puffs in cloud widths: a flat, dark base, big heads above it.
    lumps = [(x + rng.uniform(-.015, .015), y, z, r, rng.uniform(0, 6.3)) for x, y, z, r in (
        (-.38, .07, .0, .1), (-.26, .09, .06, .11), (-.12, .1, .1, .115), (.03, .1, .11, .12), (.17, .1, .09, .115),
        (.29, .08, .05, .105), (.4, .07, .0, .09), (-.31, -.01, .02, .125), (-.17, -.05, .05, .145),
        (.0, -.08, .06, .175), (.17, -.04, .05, .14), (.3, .0, .02, .115), (-.08, -.1, -.04, .12), (.09, -.11, -.04, .11),
        (-.24, .03, .1, .095), (.1, .02, .14, .11), (-.05, .02, .14, .105), (.23, .02, .11, .09))]
    for _ in range(34):                                   # small billows break up the outline
        x = rng.uniform(-.42, .42)
        lumps.append((x, rng.uniform(-.17, .1) * (1 - (x / .46) ** 2), rng.uniform(.0, .17), rng.uniform(.045, .085),
                      rng.uniform(0, 6.3)))
    ramp = [(0.0, _tint(s.colour, -.78)[:3]), (.3, _tint(s.colour, -.5)[:3]), (.55, _tint(s.colour, -.08)[:3]),
            (.8, _tint(s.colour, .3)[:3]), (1.0, _tint(s.colour, .68)[:3])]
    flash = bolt(.5 * w, .02 * w, s.seed, (178, 190, 255))

    def drop(scale: float) -> Image.Image:
        """A streak that thickens towards its round end, with a highlight."""
        wide, long = max(2.0, .045 * fw * scale), max(6.0, .26 * fw * scale)

        def paint(pen: ImageDraw.ImageDraw, k: float) -> None:
            x, y = wide * k, long * k
            for j in range(40):
                q = j / 39
                r = x / 2 * q ** .8
                at = (y - x / 2) * q
                pen.ellipse((x / 2 - r, at - r, x / 2 + r, at + r), fill=(150, 192, 240, round(40 + 200 * q)))
            pen.ellipse((x * .25, y - x * .85, x * .5, y - x * .45), fill=(240, 250, 255, 240))

        return _sprite(wide, long, paint)

    def splash(age: float) -> Image.Image:
        """The little crown where a drop lands."""
        wide, tall = .2 * fw, .12 * fw

        def paint(pen: ImageDraw.ImageDraw, k: float) -> None:
            x, y, fade = wide * k, tall * k, round(235 * (1 - age ** 2))
            for side, reach, up in ((-1, .44, .6), (-1, .27, .9), (-1, .08, 1.0), (1, .12, .8), (1, .3, 1.0), (1, .46, .65)):
                px, py = x / 2 + side * reach * x * age, y * .85 - up * y * 2.4 * age * (1 - age)
                r = .05 * x * (1.3 - age)
                pen.ellipse((px - r, py - r, px + r, py + r), fill=(205, 230, 255, fade))

        return _sprite(wide, tall, paint)

    # Three depths: small, pale and slow behind; large and quick in front.
    drops = [drop(scale) for scale in (.55, .8, 1.1)]
    crowns = [splash(q) for q in (.12, .3, .5, .7, .9)]
    rain = [(depth, rng.uniform(-.46, .46), rng.uniform(0, 1), speed * rng.uniform(.9, 1.1), rng.uniform(-.09, .05))
            for depth, count, speed in ((0, 16, 3.1), (1, 14, 3.9), (2, 10, 4.8)) for _ in range(count)]
    began, reach = .5, foot + 1.25 * fh
    beside = 1.0 if shift > 0 else -1.0                         # the bolt strikes past the face, away from a neighbour
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t = i / float(s.rate)
        come = 1 - (1 - min(1.0, t / .7)) ** 3                 # drifts in from the side while it gathers
        cx = faces[i][0] + shift + (1 - come) * math.copysign(.9 * fw, shift or .5 * s.w - faces[i][0])
        cx += .035 * fw * math.sin(t * 1.7)
        cy = max(faces[i][1] - foot - h / 2, h / 2 + .01 * s.h) + .018 * fw * math.sin(t * 2.3)
        base = cy + .4 * h
        for depth, x, start, speed, uneven in rain:
            far = speed * fw                                    # pixels a second
            head = (cx + x * w - faces[i][0]) / (.54 * fw)
            # On the hair when the head is below, else on past the shoulders.
            floor = faces[i][1] - (.55 + .38 * math.sqrt(1 - head * head) + uneven) * fh if abs(head) < 1 else base + reach
            floor = max(floor, base + (.14 + uneven) * fw)
            period = max(.75, (floor - base) / far + .22)
            since = t - began - start * period
            if since < 0:
                continue
            age = since % period
            y = base + age * far
            if y < floor:
                put(canvas, drops[depth], cx + x * w, y - drops[depth].height / 2)
            elif abs(head) < 1 and (spray := (age - (floor - base) / far) / .22) < 1:
                put(canvas, crowns[int(spray * 5)], cx + x * w, floor - .02 * fw)
        lit = max((1 - (t - at) / .16 for at in (GLOOM_BOLT_S, GLOOM_BOLT_S + .2) if 0 <= t - at < .16), default=0.0)
        if lit:
            put(s.on("cloud"), _faded(flash, min(1.0, lit * 1.6)), cx + beside * .36 * w, base + .18 * w, 1, beside * 14)
        puffs: list[Puff] = []
        for x, y, z, r, phase in lumps:                         # every puff circles slowly in its own time
            swell = 1 + .07 * math.sin(t * 1.9 + phase)
            spread = .72 + .28 * come
            puffs.append(((x * spread + .02 * math.sin(t * 1.3 + phase)) * w, (y + .016 * math.cos(t * 1.6 + phase)) * w,
                          (z + .03 * math.sin(t * 1.1 + 2 * phase)) * w, r * w * swell))
        lamp = [(at - .3 * lit, colour) for at, colour in ramp]
        put(s.on("cloud"), _faded(cloud_image(puffs, size, lamp), min(1.0, t / .4)), cx, cy, .8 + .2 * come)
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.6), s.f(.25)), 3)

    return [], draw


def _snot(s: _Scene) -> tuple[Keys, Draw]:
    marks = s.marks(.12)
    fw = float(np.median(marks[:, 2]))
    size = .9 * fw
    edge, burst = _tint(s.colour, -.45), s.f(BUBBLE_POP_S)

    def paint(pen: ImageDraw.ImageDraw, k: float) -> None:
        r, (red, green, blue, _) = size * k, s.colour
        pen.ellipse((.02 * r, .02 * r, .98 * r, .98 * r), fill=(red, green, blue, 185), outline=edge, width=round(.028 * r))
        pen.arc((.12 * r, .12 * r, .88 * r, .88 * r), 185, 250, fill=(255, 255, 255, 240), width=round(.06 * r))
        pen.ellipse((.66 * r, .7 * r, .76 * r, .8 * r), fill=(255, 255, 255, 220))

    bubble = _sprite(size, size, paint)

    def splash(pen: ImageDraw.ImageDraw, k: float) -> None:
        r = size * k
        for a in range(0, 360, 40):
            x, y = math.cos(math.radians(a)), math.sin(math.radians(a))
            pen.line([(r * (.5 + .27 * x), r * (.5 + .27 * y)), (r * (.5 + .45 * x), r * (.5 + .45 * y))],
                     fill=edge, width=round(.045 * r))

    drops = _sprite(size, size, splash)
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, (x, y) = i / float(s.rate), marks[i][8:10]
        # Two breaths; the second one is too much for it.
        breath = (.5 - .5 * math.cos(t / BUBBLE_POP_S * 3 * math.pi)) * (.72 if t < BUBBLE_POP_S * 2 / 3 else 1)
        grown = min(1.0, t / .3) * (.3 + .7 * breath)
        long = .1 * fw + .16 * fw * min(1.0, t / 1.2) + .03 * fw * math.sin(t * 6)
        drip = _sprite(.1 * fw, long, lambda pen, k: pen.rounded_rectangle(
            (1, -.1 * fw * k, .1 * fw * k - 1, long * k - 1), .05 * fw * k, fill=(*s.colour[:3], 215), outline=edge,
            width=max(1, round(.012 * fw * k))))
        put(canvas, drip, x - .085 * fw, y + long / 2 - .015 * fw)
        if i < burst:
            r = size / 2 * grown
            put(canvas, bubble, x + .07 * fw + r * .55, y + r * .82, grown)
        elif i < burst + s.f(.16):
            put(canvas, drops, x + .07 * fw + size * .27, y + size * .41, 1.1 + (i - burst) / s.f(.16) * .3)
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.5), s.f(.25)), 3)

    return [], draw


def _swirl(s: _Scene) -> tuple[Keys, Draw]:
    middle = [(p, m) for p, m in s.people(s.n // 2) if .03 < p.area < .75]
    if not middle:
        raise EffectUnavailable("nobody to cut out")
    subject = max(middle, key=lambda p: p[0].area)[0]
    w, h = max(2, s.w // 2), max(2, s.h // 2)     # painted at half size
    ys, xs = np.mgrid[0:h, 0:w].astype("float32") / h
    wide, rng = w / h, random.Random(s.seed)
    # Whirls to both sides of the person, turning alternately.
    whirls = [(wide * x, y, r, way) for x, y, r, way in (
        (.14, .28, .42, 1), (.86, .24, .46, -1), (.5, .06, .3, 1), (.07, .84, .34, -1), (.93, .8, .36, 1))]
    offset = rng.uniform(0, 9)
    tones = [_tint(s.colour, light, turn) for light, turn in (
        (-.1, 0), (.12, .07), (.45, .1), (-.35, .5), (-.05, .52), (-.6, .55), (.05, -.05))]
    paint = np.array([c[:3] for c in tones], dtype="float32")
    ink = np.array([28, 20, 46], dtype="float32")
    sheets: dict[int, Image.Image] = {}
    last: list[Image.Image] = [middle[0][1]]
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def sky(step: int) -> Image.Image:
        x, y = xs.copy(), ys.copy()
        for cx, cy, r, way in whirls:
            dx, dy = x - cx, y - cy
            turn = way * (4.2 + step * .16) * np.exp(-(dx * dx + dy * dy) / (r * r) * 3)
            x, y = cx + dx * np.cos(turn) - dy * np.sin(turn), cy + dx * np.sin(turn) + dy * np.cos(turn)
        wobble = np.sin(x * 7 + offset + step * .1) * .05 + np.sin(x * 17 - y * 5 + offset) * .012
        band = (y + wobble) * 13
        whole = np.floor(band).astype(int)
        slope = np.hypot(*np.gradient(band)) + 1e-4
        near = np.abs(band - np.round(band)) / slope                     # pixels to the next band
        thick = 1.3 + 1.1 * np.sin(x * 9 + whole * 2.1)                  # a line of uneven weight
        line = np.clip(thick - near + .5, 0, 1)
        stroke = .06 * np.sin(band * 6 * math.pi + np.sin(x * 23) * 1.5)   # brush marks inside the bands
        colours = paint[(whole * 3) % len(paint)] * (1 + stroke[..., None])
        out = colours * (1 - line[..., None]) + ink * line[..., None]
        return Image.fromarray(np.clip(out, 0, 255).astype("uint8")).resize((s.w, s.h), Image.Resampling.BICUBIC)

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        step = int(i / float(s.rate) * 12)
        if step not in sheets:
            sheets.clear()
            sheets[step] = sky(step)
        kept = [m for p, m in s.people(i) if p.area > .03]
        if kept:
            last[0] = kept[0]
            for more in kept[1:]:
                last[0] = ImageChops.lighter(last[0], more)
        mask = last[0]
        away = distance_transform_edt(np.asarray(mask.resize((w, h))) < 128) * 2
        ring = Image.fromarray((np.clip((9 * s.u - away) / 2 + .5, 0, 1) * 255).astype("uint8")).resize((s.w, s.h))
        scene = sheets[step].convert("RGBA")
        scene.paste(_WHITE, (0, 0), ring)
        alpha = ImageChops.invert(mask)
        opened = min(1.0, i / s.f(.35))
        if opened < 1:                            # it spreads out from the person
            hole = Image.new("L", (s.w, s.h))
            r, cx, cy = opened * math.hypot(s.w, s.h), subject.x * s.w, s.h * .55
            ImageDraw.Draw(hole).ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
            alpha = ImageChops.multiply(alpha, hole)
        scene.putalpha(alpha)
        canvas.alpha_composite(scene)
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.5), s.f(.25)), -4)

    return [], draw


def split_word(text: str) -> list[str]:
    """The pieces of a giant word: characters, or whole words of a Latin text; punctuation stays attached."""
    if any(c.isascii() and c.isalpha() for c in text):
        return text.split()
    out: list[str] = []
    for c in text.replace(" ", ""):
        if out and not c.isalnum():
            out[-1] += c
        else:
            out.append(c)
    return out


def _giant(s: _Scene) -> tuple[Keys, Draw]:
    pieces = split_word(s.job.text)
    if not 1 <= len(pieces) <= 4:
        raise EffectUnavailable("the caption is too long for giant letters")
    test = [text_image(p, 300, s.colour, outer=None) for p in pieces]
    cw, ch = max(t.width for t in test) / 300, max(t.height for t in test) / 300     # per unit of size
    faces = s.faces()
    areas = [(s.w * .04, s.h * .5, s.w * .96, s.h * .97)]
    if faces is None:
        areas = [(s.w * .06, s.h * .1, s.w * .94, s.h * .9)]
    else:
        cx, _, fw, _ = np.median(faces, axis=0)
        areas += [(s.w * .02, s.h * .05, cx - .85 * fw, s.h * .9), (cx + .85 * fw, s.h * .05, s.w * .98, s.h * .9)]
    size, area, columns = max(
        ((min((a[2] - a[0]) / (n * cw), (a[3] - a[1]) / (math.ceil(len(pieces) / n) * ch), s.h * .72), a, n)
         for a in areas for n in range(1, len(pieces) + 1)), key=lambda o: o[0])
    if size < 90 * s.u:
        raise EffectUnavailable("no room for giant letters")
    letters = [text_image(p, size, s.colour, stroke=(24, 20, 34, 255), outer=None) for p in pieces]
    lines = math.ceil(len(pieces) / columns)
    spots = []
    for j in range(len(pieces)):
        row, column = divmod(j, columns)
        in_row = min(columns, len(pieces) - row * columns)
        spots.append(((area[0] + area[2]) / 2 + (column - (in_row - 1) / 2) * cw * size,
                      (area[1] + area[3]) / 2 + (row - (lines - 1) / 2) * ch * size))
    spread = (WORD_LAST_S - WORD_FIRST_S) / max(1, len(pieces) - 1)
    hits = [WORD_FIRST_S + j * spread for j in range(len(pieces))]
    if len(pieces) == 1:
        hits.append(WORD_LAST_S)                  # the second blow lands on the same letter
    rng = random.Random(s.seed)
    turns = [rng.choice((-1, 1)) * rng.uniform(3, 8) for _ in pieces]
    shards = [(rng.uniform(0, 2 * math.pi), rng.uniform(.62, .95), rng.uniform(.05, .11)) for _ in range(16)]

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t = i / float(s.rate)
        jolt = sum(math.exp(-(t - hit) * 13) for hit in hits if t >= hit)
        for j, (letter, (x, y), turn) in enumerate(zip(letters, spots, turns)):
            away = (hits[j] - t) / .1             # 1 → 0 while it comes flying at the picture
            if away >= 1:
                continue
            since = t - hits[-1 if len(pieces) == 1 and t >= hits[-1] else j]
            if 0 <= since < .22:
                pen = ImageDraw.Draw(canvas)
                for a, far, thick in shards:
                    near, end = size * (.42 + since * 1.4), size * (far + since * 1.6)
                    pen.polygon([(x + math.cos(a + q) * near, y + math.sin(a + q) * near) for q in (-thick, thick)]
                                + [(x + math.cos(a) * end, y + math.sin(a) * end)], fill=(255, 255, 255, 235),
                                outline=(24, 20, 34, 255))
            scale = 1 + max(0.0, away) * 1.6 + (.1 * jolt if away <= 0 else 0)
            shake = jolt * 14 * s.u if away <= 0 else 0
            put(canvas, letter, x + shake * math.sin(t * 90 + j), y + shake * math.cos(t * 77 + j), scale, turn)

    return [], draw


def _faded(im: Image.Image, strength: float) -> Image.Image:
    if strength >= 1:
        return im
    out = im.copy()
    out.putalpha(im.getchannel("A").point(lambda a: int(a * max(0.0, strength))))
    return out


def _orbit(turn: float, rx: float, ry: float, lean: float) -> tuple[float, float, float]:
    """(x, y, nearness -1..1) on a leaning ring seen from slightly above; at 90 degrees it passes in front."""
    a = math.radians(turn)
    x, y = math.cos(a) * rx, math.sin(a) * ry
    return x * math.cos(lean) - y * math.sin(lean), x * math.sin(lean) + y * math.cos(lean), math.sin(a)


def halo_room(top: float) -> tuple[float, float, float, float]:
    """(rise of the cloud, rise of the words, depth of their ring, size of a letter) over a head, in face sizes.

    *top* is how far the picture goes on above the face's centre. The hair ends about .72 up and the
    brows are at about .35: the words stay above those and inside the picture. A close-up may cut the
    cloud off, never a word.
    """
    low = .38                                    # the lowest a word may reach when it passes in front
    top = max(top, low + .3)
    size = min(.26, .4 * (top - low))
    depth = min(.24, .3 * (top - low - .22))
    rise = max(low + depth + .6 * size, min(.95, top - depth - .8 * size))
    return max(.3, min(.5, top - .82)), rise, depth, size


def _thinking(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.07)
    if s.everyone(s.n // 2) is None:
        raise EffectUnavailable("nobody to cut out")
    fw, fh = float(np.median(faces[:, 2])), float(np.median(faces[:, 3]))
    tops = (faces[:, 1] - .015 * s.h) / fh
    if float(np.percentile(tops, 30)) < .76:                        # a moment without the hair is fine, no more
        raise EffectUnavailable("no room above the head")
    letter = halo_room(float(np.percentile(tops, 10)))[3]
    try:                                                            # it sits on a tilted head like a hat
        eyes = s.marks(0)
        tilts = np.clip(np.arctan2(eyes[:, 7] - eyes[:, 5], eyes[:, 6] - eyes[:, 4]), -.45, .45)
        tilts = gaussian_filter1d(tilts, .16 * float(s.rate))
    except EffectUnavailable:                                       # seen from the side
        tilts = np.zeros(s.n)
    rng = random.Random(s.seed)
    rx, ry, rz = .86 * fw, .52 * fh, .8 * fw
    # Puffs spread evenly over an egg around the head. Three bulges break its outline, so one sees it turn.
    count, turn_s = 64, 120.0                                       # cloud, words and strokes turn together: degrees a second
    shell = []
    for j in range(count):
        high, a = 1 - 2 * (j + .5) / count, j * 2.39996 + rng.uniform(-.2, .2)
        bulge = 1 + .13 * math.cos(3 * a + .6) * math.sqrt(1 - high * high)
        shell.append((high, math.sqrt(1 - high * high) * bulge, a, rng.uniform(.24, .4) * fw * bulge))
    ramp = [(0.0, _tint(s.colour, -.45)[:3]), (.28, _tint(s.colour, -.08)[:3]), (.52, _tint(s.colour, .3)[:3]),
            (.76, _tint(s.colour, .6)[:3]), (1.0, _tint(s.colour, .9)[:3])]
    size = (2 * (rx + .65 * fw), 2 * (ry + .6 * fw))
    bolts = [bolt(.5 * fw, .014 * fw, f"{s.seed}{j}", (225, 214, 255)) for j in range(len(BOLTS_S))]
    blue, yellow = (120, 190, 255), (255, 228, 96)
    words = s.job.text.split() or [str(s.job.params["text"])]
    labels = [text_image(word, letter * fw, _WHITE if j % 2 else (*yellow, 255), stroke=_tint(s.colour, -.7),
                         outer=None, max_width=.95 * fw, rounded=True) for j, word in enumerate((words * 3)[:max(3, len(words))])]

    def stroke(pen: ImageDraw.ImageDraw, k: float, lean: float, depth: float, t: float, near: bool, shown: float) -> None:
        """Two brush strokes that run around the cloud ahead of the words."""
        for colour, first, wider in ((blue, 60, 1.0), (yellow, 240, .95)):
            last: tuple[float, float] | None = None
            for q in range(61):
                x, y, z = _orbit(first + turn_s * t - 115 * shown * (1 - q / 60), 1.3 * fw * wider, (depth + .05) * fh, lean)
                at = ((1.6 * fw + x) * k, (fh + y) * k)
                if last is not None and (z >= 0) == near:
                    wide = .045 * fw * (.75 + .25 * z) * math.sin(math.pi * min(1.0, .06 + q / 64)) ** .5 * k
                    pen.line((*last, *at), fill=(*colour, 235), width=max(1, round(wide)))
                    pen.ellipse((at[0] - wide / 2, at[1] - wide / 2, at[0] + wide / 2, at[1] + wide / 2), fill=(*colour, 235))
                last = at

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, (cx, cy) = i / float(s.rate), faces[i][:2]
        up, over, depth, _ = halo_room(float(tops[i]))
        tilt = float(tilts[i])
        lean = tilt - .14
        ox, oy = cx + math.sin(tilt) * over * fh, cy - math.cos(tilt) * over * fh       # middle of the words' ring
        left = (s.n - 1 - i) / float(s.rate)
        come, go = 1 - (1 - min(1.0, t / .45)) ** 3, min(1.0, left / .3)
        there = come * go
        spin = math.radians(turn_s * t)
        puffs: list[Puff] = []
        for high, wide, a, r in shell:
            puffs.append((math.cos(a + spin) * wide * rx, -high * ry, math.sin(a + spin) * wide * rz, r))
        lit = max((1 - (t - at) / .2 for at in BOLTS_S if 0 <= t - at < .2), default=0.0)
        cloud = cloud_image(puffs, size, [(at - .1 * lit, c) for at, c in ramp])
        put(canvas, _faded(cloud, there), cx + math.sin(tilt) * up * fh, cy - math.cos(tilt) * up * fh,
            .85 + .15 * come, -math.degrees(tilt))
        mask = s.everyone(i)
        assert mask is not None
        # The cloud is a little darker right behind the hair, so the person stands out from it.
        quarter = mask.resize((max(1, s.w // 4), max(1, s.h // 4))).filter(ImageFilter.GaussianBlur(.03 * fw))
        shade = Image.new("RGBA", canvas.size, (*_tint(s.colour, -.7)[:3], 0))
        shade.putalpha(ImageChops.multiply(quarter.resize(canvas.size).point(lambda a: int(a * .6)), canvas.getchannel("A")))
        canvas.alpha_composite(shade)
        for sprite, at, side in zip(bolts, BOLTS_S, (1, -1)):
            if 0 <= t - at < .3:
                flicker = 1.0 if (t - at) % .1 < .066 else .45
                put(canvas, _faded(sprite, flicker * (1.25 - (t - at) / .3) * go), cx + side * .78 * fw, cy + .05 * fh, 1, 12 * side)

        spots = sorted((_orbit(20 + j * 360 / len(labels) + turn_s * t, 1.02 * fw, depth * fh, lean) + (j,)
                        for j in range(len(labels))), key=lambda o: o[2])
        for near in (False, True):
            if near:                                          # what is painted so far is behind the people
                canvas.putalpha(ImageChops.subtract(canvas.getchannel("A"), mask))
            sprite = _sprite(3.2 * fw, 2 * fh, partial(stroke, lean=lean, depth=depth, t=t, near=near, shown=come))
            put(canvas, _faded(sprite, there * (1.0 if near else .6)), ox, oy)
            for x, y, z, j in spots:
                if (z >= 0) == near:
                    # Lies on the cloud: leans with its slope and gets narrow where it goes round the side. Behind
                    # the head it fades, the more the flatter the ring: there it would run into the front one.
                    word, aside = labels[j], x / (1.02 * fw)
                    grown = .8 + .2 * z
                    word = word.resize((max(1, round(word.width * grown * (1 - .45 * aside ** 4))), max(1, round(word.height * grown))),
                                       Image.Resampling.LANCZOS).rotate(-48 * aside ** 3 - math.degrees(tilt - .14 * (1 - abs(aside))),
                                                                        Image.Resampling.BICUBIC, expand=True)
                    put(canvas, _faded(word, there * (1.0 if near else 1 + 2 * z * (1 - 4 * depth))),
                        _within(ox + x, word.width, s.w), _within(oy + y, word.height, s.h))

    return [], draw


def _within(centre: float, length: float, limit: float) -> float:
    """*centre* moved so that something *length* long does not leave 0..*limit*."""
    return min(max(centre, length / 2), limit - length / 2)


def _bent(text: str, colour: Colour, size: float, radius: float) -> Image.Image:
    """*text* standing on a circle of *radius*, as a sprite centred on the circle's centre line."""
    letters = [text_image(c, size, colour, outer=_WHITE, stroke=_tint(colour, -.72), rounded=True) for c in text]
    steps = [size * (.62 if c.isascii() else 1.08) for c in text]
    total = sum(steps)
    out = Image.new("RGBA", (round(total + 2 * size), round(size * 2.2 + total * total / radius / 8)))
    at = -total / 2
    for letter, step in zip(letters, steps):
        a = (at + step / 2) / radius
        put(out, letter, out.width / 2 + math.sin(a) * radius, size * 1.1 + (1 - math.cos(a)) * radius, 1, -math.degrees(a))
        at += step
    return out


def _burst(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.06)
    pieces = split_word(s.job.text)
    if not 1 <= len(pieces) <= 4:
        raise EffectUnavailable("the caption is not a short sound")
    latin = any(c.isascii() and c.isalpha() for c in s.job.text)
    sound = " ".join(pieces) if latin else "".join(pieces)
    times = max(1, min(4, round((14 if latin else 6) / len(sound))))
    fw, fh = float(np.median(faces[:, 2])), float(np.median(faces[:, 3]))
    full = 2.5 * fw                               # radius of the arcs when they are largest
    line = " ".join([sound] * times)
    long = sum(.62 if c.isascii() else 1.08 for c in line)
    size = min(.62 * fw, 1.25 * full / long)      # an arc covers about 70 degrees of its circle
    strips = [_bent(line, colour, size, full) for colour in (s.colour, _tint(s.colour, 0, .47), _tint(s.colour, .1, .12))]
    rng = random.Random(s.seed)
    last = TEMPLATES[s.job.template].dur_s - .55
    # (starts at, side, tilt): they leave to the left and the right in turn.
    shots = [(at, -1 if j % 2 else 1, rng.uniform(20, 40)) for j, at in enumerate(np.arange(0, last, BURST_STEP_S))]

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, (cx, cy) = i / float(s.rate), faces[i][:2]
        top = cy + .1 * fh
        for j, (at, side, tilt) in reversed(list(enumerate(shots))):       # the older, larger ones in front
            age = (t - at) / 1.15
            if not 0 <= age < 1:
                continue
            grown = .4 + .6 * age ** .8
            strip, a = strips[j % 3], math.radians(side * tilt * (.55 + .45 * age))
            r = grown * full + (size * 1.1 - strip.height / 2) * grown      # the sprite's middle lies below its letters
            shown = _faded(strip, min(1.0, age / .1, (1 - age) / .18))
            put(canvas, shown, cx + math.sin(a) * r, top - math.cos(a) * r, grown,
                -math.degrees(a) + 3 * math.sin(t * 22 + j))

    return [], draw


def _loading(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.07)
    fw, fh, u = float(np.median(faces[:, 2])), float(np.median(faces[:, 3])), s.u
    cx, cy = float(np.median(faces[:, 0])), float(np.median(faces[:, 1]))
    title = s.job.text or str(s.job.params["text"])
    latin = any(c.isascii() and c.isalpha() for c in title)
    px = min(190 * u, s.w * .84 / sum(.6 if c.isascii() else 1.06 for c in title))
    letters = [text_image(c, px, _WHITE, stroke=_tint(s.colour, -.7), outer=s.colour, rounded=True) if c != " " else None
               for c in title]
    steps = [px * (.6 if c.isascii() else 1.06) for c in title]
    y_title = px * .85 if cy - 1.05 * fh > px * 1.5 else s.h - px * (1.35 if latin else 1.3)
    side = -1 if cx > s.w * .35 else 1            # the ring's side; the sweat runs on the other
    size = .62 * fw
    ink = _tint(s.colour, -.7)

    def wheel(step: int) -> Image.Image:
        def paint(pen: ImageDraw.ImageDraw, k: float) -> None:
            r = size * k
            pen.ellipse((0, 0, r - 1, r - 1), fill=ink)
            pen.ellipse((.035 * r, .035 * r, .965 * r, .965 * r), fill=_WHITE)
            pen.ellipse((.29 * r, .29 * r, .71 * r, .71 * r), fill=ink)
            pen.ellipse((.325 * r, .325 * r, .675 * r, .675 * r), fill=(0, 0, 0, 0))
            for j in range(10):
                behind = (step - j) % 10          # 0 is the bright head of the chase
                fill = _tint(s.colour, min(.82, .13 * behind))
                pen.arc((.075 * r, .075 * r, .925 * r, .925 * r), j * 36 - 88, j * 36 - 62, fill=fill, width=round(.175 * r))

        return _sprite(size, size, paint)

    wheels = [wheel(j) for j in range(10)]

    def sweat(pen: ImageDraw.ImageDraw, k: float) -> None:
        x, y = .22 * fw * k, .32 * fw * k
        for grow, fill in ((0.0, (40, 92, 160, 255)), (.09, (128, 208, 255, 255))):
            r = x * (.5 - grow)
            pen.ellipse((x / 2 - r, y - x / 2 - r, x / 2 + r, y - x / 2 + r), fill=fill)
            pen.polygon([(x / 2, y * grow * 1.6), (x / 2 - r * .92, y - x * .68), (x / 2 + r * .92, y - x * .68)], fill=fill)
        pen.ellipse((x * .26, y * .6, x * .42, y * .78), fill=(255, 255, 255, 235))

    drop = _sprite(.22 * fw, .32 * fw, sweat)

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, (x, y) = i / float(s.rate), faces[i][:2]
        for j in range(3):                        # beads flung from the temple, one after another
            age = ((t - .55 - j * .3) % .9) / .6
            if t > .55 + j * .3 and age < 1:
                put(canvas, _faded(drop, (1 - age) * 3), x - side * (.62 + .1 * j + .42 * age) * fw,
                    y - (.62 - .2 * j + .5 * age - .75 * age * age) * fh, .55 + .45 * min(1.0, age * 3),
                    -side * (38 + 14 * j) * (1 - .5 * age))
        put(s.on("ring"), wheels[int(t * 14) % 10], x + side * .55 * fw, max(y - .78 * fh, .54 * size), pop(i, s.f(.05), s.f(.3)))
        at = s.w / 2 - sum(steps) / 2
        for j, (letter, step) in enumerate(zip(letters, steps)):
            if letter is not None:
                wave = max(0.0, math.sin(t * 6.5 - j * .7)) ** 3 if t > .7 else 0.0
                put(s.on(WORDS), letter, at + step / 2, y_title - .16 * px * wave, pop(i, s.f(.12 + .05 * j), s.f(.28)))
            at += step

    return [], draw


def _laughs(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.08)
    fw, fh = float(np.median(faces[:, 2])), float(np.median(faces[:, 3]))
    if s.person(s.n // 2, float(np.median(faces[:, 0])) / s.w) is None:
        raise EffectUnavailable("nobody to cut out")
    x0 = float(np.median(faces[:, 0]))
    side = -1 if x0 > s.w / 2 else 1              # towards the emptier half, unless they would fly past another face
    if any((x - x0) * side > 0 for x, *_ in s.neighbours()) and (x0 if side > 0 else s.w - x0) > 1.2 * fw:
        side = -side
    bands = [(max(4.0, .085 * fw), s.colour), (max(2.0, .03 * fw), _WHITE)]
    flight, last = 1.05, TEMPLATES[s.job.template].dur_s - 1.0
    shots = list(np.arange(0, last, .22))
    goals = [.24 * s.h, .42 * s.h, .32 * s.h]
    largest = min(1.25, .5 * s.h / (1.75 * fh))
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, (cx, cy, _, h) = i / float(s.rate), faces[i][:4]
        head = _small_head(s, i, picture, faces[i], bands)
        for j, at in reversed(list(enumerate(shots))):       # the first ones are nearest
            age = (t - at) / flight
            if head is None or not 0 <= age < 1:
                continue
            mouth = (cx, cy + .3 * h)
            away = age ** 1.35
            far = (abs((s.w if side > 0 else 0) - mouth[0]) + .9 * fw)
            x = mouth[0] + side * far * away
            y = mouth[1] + (goals[j % 3] - mouth[1]) * math.sin(away * math.pi / 2)
            # They only show once they have left the mouth, or they would sit on the teeth.
            put(canvas, _faded(head, (age - .12) / .1), x, y, .12 + (largest - .12) * away, -side * 10 * math.sin(t * 9 + j * 1.3))
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.4), s.f(.25)), -4)

    return [], draw


def _tears(s: _Scene) -> tuple[Keys, Draw]:
    marks = s.marks(.1)
    fw, fh = float(np.median(marks[:, 2])), float(np.median(marks[:, 3]))
    w, h = 1.9 * fw, 2.3 * fh                    # one stream, running from the top middle down and outwards
    top = .014 * fw                              # where the water starts in the sprite
    edge, body, pale = _tint(s.colour, -.55), s.colour, _tint(s.colour, .55)
    rng = random.Random(s.seed)
    lanes = [(rng.uniform(-.8, .8), rng.random(), rng.uniform(.10, .26), rng.uniform(1.0, 1.5), j % 3 == 0) for j in range(15)]
    foam = [(rng.uniform(-1.1, 1.1), rng.uniform(.10, .2), rng.uniform(0, 6.3)) for _ in range(9)]

    def middle(q: float) -> float:
        return float(.5 + .27 * q ** 1.15) * w         # it leaves the cheek and falls away from the chin

    def half(q: float) -> float:
        return (.085 + .10 * min(1.0, q * 1.6)) * fw

    def stream(pen: ImageDraw.ImageDraw, k: float, t: float, long: float) -> None:
        qs = [long * j / 24 for j in range(25)]
        for grow, fill in ((.022 * fw, edge), (0.0, body)):
            sides = [[((middle(q) + side * (half(q) + grow) + .012 * fw * math.sin(q * 16 - t * 22 + side)) * k, (q * h + .1 * fw) * k)
                      for q in qs] for side in (-1, 1)]
            pen.polygon(sides[0] + sides[1][::-1], fill=fill)
            r = (half(0) + grow) * k
            y = .1 * fw * k
            pen.ellipse((middle(0) * k - r, y - r * .8, middle(0) * k + r, y + r * .8), fill=fill)
        for across, start, size, speed, white in lanes:
            q0 = (start + t * speed) % 1.2 - .1
            qs = [q for q in np.linspace(q0, q0 + size, 9) if 0 <= q <= long - .02]
            if len(qs) > 2:                      # a streak that is thin at both ends
                thick = (.018 if white else .034) * fw
                sides = [[((middle(q) + across * half(q) + side * thick * math.sin(math.pi * n / (len(qs) - 1))) * k,
                           (q * h + .1 * fw) * k) for n, q in enumerate(qs)] for side in (-1, 1)]
                pen.polygon(sides[0] + sides[1][::-1], fill=_WHITE if white else pale)
        for across, r, phase in foam:
            x, y = middle(long) + across * half(long) * 1.3, long * h + (.05 - .06 * math.sin(t * 17 + phase)) * fw
            r = r * fw * .8 * (.85 + .15 * math.sin(t * 13 + phase))
            y = max(y, top + r)                  # the first splash must not cover the eye
            pen.ellipse(((x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k), fill=(245, 252, 255, 255), outline=pale,
                        width=max(1, round(.015 * fw * k)))

    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, m = i / float(s.rate), marks[i]
        long = .88 * min(1.0, max(.04, t / .4))
        tilt = math.atan2(m[7] - m[5], m[6] - m[4])
        tilt *= min(1.0, (m[6] - m[4]) / (.25 * fw))      # in profile the eyes nearly meet and tell little
        away = .03 * fh - top + h / 2            # from the lower lid down the face, so the eye stays free
        for x, y, side in ((m[10], m[11], -1), (m[12], m[13], 1)):
            water = _sprite(w, h, partial(stream, t=t + side, long=long))
            if side < 0:
                water = water.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            put(canvas, _faded(water, .93), x - away * math.sin(tilt), y + away * math.cos(tilt), turn=-math.degrees(tilt))
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.5), s.f(.25)), -3)

    return [], draw


def _star(pen: ImageDraw.ImageDraw, x: float, y: float, r: float, fill: Colour) -> None:
    pen.polygon([(x + math.cos(j * math.pi / 4) * r * (1 if j % 2 == 0 else .27),
                  y + math.sin(j * math.pi / 4) * r * (1 if j % 2 == 0 else .27)) for j in range(8)], fill=fill)


def _sparkle(s: _Scene) -> tuple[Keys, Draw]:
    marks = s.marks(.1)
    gap = float(np.median(np.hypot(marks[:, 6] - marks[:, 4], marks[:, 7] - marks[:, 5])))
    fw, fh = float(np.median(marks[:, 2])), float(np.median(marks[:, 3]))
    if gap < .3 * fw:
        raise EffectUnavailable("the face is turned away")
    # The person's own eyes, cut out and magnified: a sticker with a white edge, not a changed face.
    zoom, half_w, half_h = 2.15, .235 * gap, .17 * gap
    size = (max(2, round(2 * half_w * zoom)), max(2, round(2 * half_h * zoom)))
    rim = max(2, round(.035 * gap))
    whole = (size[0] + 2 * rim, size[1] + 2 * rim)
    edge = _sprite(*whole, lambda pen, k: pen.ellipse((0, 0, whole[0] * k - 1, whole[1] * k - 1), fill=_WHITE))
    hole = _sprite(*size, lambda pen, k: pen.ellipse((0, 0, size[0] * k - 1, size[1] * k - 1), fill=_WHITE)).getchannel("A")

    rng = random.Random(s.seed)
    stars = [(a + rng.uniform(-9, 9), rng.uniform(1.0, 1.35), rng.uniform(.13, .24), rng.random())
             for a in (-160, -130, -50, -20, 8, 172)]

    def shiny(pen: ImageDraw.ImageDraw, k: float) -> None:
        _star(pen, .3 * fw * k, .3 * fw * k, .29 * fw * k, _WHITE)
        _star(pen, .3 * fw * k, .3 * fw * k, .2 * fw * k, s.colour)

    twinkle = _sprite(.6 * fw, .6 * fw, shiny)
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, m = i / float(s.rate), marks[i]
        tilt = -math.degrees(math.atan2(m[7] - m[5], m[6] - m[4]))
        grown = pop(i, 0, s.f(.3))
        turn = math.radians(-tilt)
        for x, y, side in ((m[4], m[5], -1), (m[6], m[7], 1)):
            # Upright eye first, so the oval follows the tilt of the head.
            c, d = math.cos(turn) / zoom, math.sin(turn) / zoom
            view = picture.convert("RGBA").transform(size, Image.Transform.AFFINE, (
                c, -d, x - c * size[0] / 2 + d * size[1] / 2, d, c, y - d * size[0] / 2 - c * size[1] / 2), Image.Resampling.BICUBIC)
            view.putalpha(hole)
            sticker = edge.copy()
            sticker.alpha_composite(view, (rim, rim))
            put(canvas, sticker, x + side * .06 * gap, y, grown * (1 + .03 * math.sin(t * 9)), tilt)
        sky = s.on("stars")
        for a, far, big, start in stars:
            shine = math.sin(((t * 1.1 + start) % 1) * math.pi) ** 2
            if t > .3:
                put(sky, twinkle, m[0] + math.cos(math.radians(a)) * far * .85 * fw,
                    m[1] + math.sin(math.radians(a)) * far * .8 * fh, shine * big * 2.2, 14 * math.sin(t * 3 + a))
        if s.job.tweak.behind:
            s.behind_people(sky, i)
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.4), s.f(.25)), 3)

    return [], draw


def _aura(s: _Scene) -> tuple[Keys, Draw]:
    middle = [p for p in s.people(s.n // 2) if .03 < p[0].area < .6]
    if not middle:
        raise EffectUnavailable("nobody to cut out")
    subject = max(middle, key=lambda p: p[0].area)[0]
    w, h, half = max(2, s.w // 2), max(2, s.h // 2), .5 * s.u      # worked out at half size
    noise = np.random.default_rng(int.from_bytes(s.seed.encode()[:6], "big"))

    def field(rough: float) -> Any:
        values = gaussian_filter(noise.standard_normal((h // 4 + 1, w // 4 + 1)), max(.6, rough * half / 4))
        large = np.asarray(Image.fromarray((values / values.std()).astype("float32")).resize((w, h), Image.Resampling.BICUBIC))
        return large

    coarse, fine = [field(34) for _ in range(6)], [field(9) for _ in range(6)]
    colour = np.array(s.colour[:3], dtype="float32")
    rng = random.Random(s.seed)
    arcs = [bolt(rng.uniform(120, 230) * s.u, 5 * s.u, f"{s.seed}{j}", s.colour[:3]) for j in range(8)]
    last: list[Image.Image] = []
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t = i / float(s.rate)
        mask = s.person(i, subject.x) or (last[0] if last else None)
        if mask is None:
            return
        last[:] = [mask]
        inside = np.asarray(mask.resize((w, h))) >= 128
        away = distance_transform_edt(~inside).astype("float32")
        step, power = int(t * 15), min(1.0, t / .25)
        surge = power * (1 + .25 * math.sin(t * 11))
        # Jagged lines that keep jumping around the outline, over a glow.
        light = .55 * np.exp(-away / (30 * half)) * surge
        core = np.zeros_like(away)
        for j, (reach, thick) in enumerate(((15, 2.6), (27, 1.9), (42, 1.3))):
            wave = reach + 9 * coarse[(step + 2 * j) % 6] + 5 * fine[(step * 5 + j) % 6]
            near = np.abs(away - np.maximum(2, wave) * half) / np.maximum(.8, half)
            core = np.maximum(core, np.clip(thick * 1.5 + 1 - near, 0, 1))
            light = np.maximum(light, .85 * np.exp(-near / 7))
        alpha = np.clip(np.maximum(light, core) * power, 0, 1) * np.clip(1.6 - away / (75 * half), 0, 1)
        rgb = colour + (255 - colour) * np.maximum(core, .45 * light)[..., None]
        glow = Image.fromarray(np.dstack([rgb, alpha * 255]).clip(0, 255).astype("uint8")).resize((s.w, s.h), Image.Resampling.BICUBIC)
        canvas.alpha_composite(glow)
        ring = np.argwhere((away > 6 * half) & (away < 6 * half + 2))
        beat = random.Random(f"{s.seed}{step}")
        if len(ring) and power == 1:
            gy, gx = np.gradient(gaussian_filter(away, 3))
            for _ in range(3):                    # discharges shooting off the body
                y, x = ring[beat.randrange(len(ring))]
                turn = math.degrees(math.atan2(gx[y, x], gy[y, x]))        # the bolts are drawn pointing down
                arc = arcs[beat.randrange(len(arcs))]
                far, a = arc.height * .42, math.radians(turn)
                put(canvas, arc, 2 * x + math.sin(a) * far, 2 * y + math.cos(a) * far, 1, turn)
        kept = s.everyone(i) or mask              # nothing is drawn over the people
        canvas.putalpha(ImageChops.subtract(canvas.getchannel("A"), ImageChops.lighter(kept, mask)))
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.4), s.f(.25)), -4)

    return [], draw


def _thunder(s: _Scene) -> tuple[Keys, Draw]:
    faces = s.need_faces(.08)
    if s.everyone(s.n // 2) is None:
        raise EffectUnavailable("nobody to cut out")
    fw, fh = float(np.median(faces[:, 2])), float(np.median(faces[:, 3]))
    if float(np.median(faces[:, 1])) < .85 * fh:
        raise EffectUnavailable("no room above the head")
    w, h = 2.7 * fw, 3.0 * fh                    # the face's centre lies at (.5, .62) of the wig
    ink = (24, 18, 22, 255)

    def wig(sheet: int) -> Image.Image:
        rng = random.Random(f"{s.seed}{sheet // 100}")
        shake = random.Random(sheet)
        dark, light = _tint(s.colour, -.4), _tint(s.colour, .28)
        # Layers of locks from the back to the front: angle step, reach, half width, colour.
        layers = [(11, .98, 8.5, dark), (10, .84, 7.5, s.colour), (12, .62, 7.5, _tint(s.colour, .12)), (13, .34, 8.5, s.colour)]
        locks = [(a + rng.uniform(-4, 4), reach * rng.uniform(.8, 1.12) * (1 - .3 * abs(a + 90) / 118), wide, rng.uniform(-12, 12), fill)
                 for step, reach, wide, fill in layers for a in range(-208, 29, step)]
        strands = [(rng.uniform(-200, 20), rng.uniform(.52, .85), rng.uniform(-6, 6), rng.random() < .6) for _ in range(70)]

        def paint(pen: ImageDraw.ImageDraw, k: float) -> None:
            cx, cy = .5 * w * k, .62 * h * k - .12 * fh * k

            def at(a: float, out: float) -> tuple[float, float]:
                return cx + math.cos(math.radians(a)) * out * fw * k, cy + math.sin(math.radians(a)) * out * 1.08 * fh * k

            pen.ellipse((cx - .56 * fw * k, cy - .55 * fh * k, cx + .56 * fw * k, cy + .5 * fh * k), fill=dark)
            for a, reach, wide, bend, fill in locks:
                bend += shake.uniform(-2, 2)
                tip, out = at(a + bend, .42 + reach * .72), .42 + reach * .36
                shape = [at(a - wide * 1.5, .26), at(a - wide * .62 + bend * .3, out), tip, at(a + wide * .62 + bend * .3, out), at(a + wide * 1.5, .26)]
                pen.polygon(shape, fill=fill)
                pen.line(shape[:3] + shape[2:], fill=ink, width=max(1, round(.012 * fw * k)), joint="curve")
            for a, out, bend, bright in strands:
                pen.line((*at(a, out - .16), *at(a + bend, out + .1)), fill=light if bright else ink, width=max(1, round(.009 * fw * k)))
            # Open below the fringe, so the face stays free.
            pen.ellipse((cx - .47 * fw * k, cy - .36 * fh * k, cx + .47 * fw * k, cy + 1.2 * fh * k), fill=(0, 0, 0, 0))
            for n in range(11):                   # singed fringe
                x = cx + (n - 5) * .088 * fw * k
                y = cy - (.40 - .013 * (n - 5) ** 2) * fh * k
                pen.polygon([(x - .07 * fw * k, y), (x + .07 * fw * k, y),
                             (x + rng.uniform(-.06, .06) * fw * k, y + rng.uniform(.1, .2) * fh * k)],
                            fill=dark if n % 2 else s.colour)

        return _sprite(w, h, paint)

    wigs = [wig(j) for j in range(3)]
    top = float(np.median(faces[:, 1])) - 1.0 * fh
    strike = bolt(max(1.2 * fh, top + .55 * fh), .085 * fw, s.seed, (255, 236, 140), aimed=True)
    slant = bolt(max(1.8 * fw, .42 * s.w), .085 * fw, s.seed + "d", (255, 226, 110), aimed=True)
    length = slant.height - 2 * round(.085 * fw * 7)
    # They come in from the top corners, flatter when there is little room above the head.
    lean = math.degrees(math.acos(float(np.clip((float(np.median(faces[:, 1])) - .5 * fh) / length, .12, .8))))
    side = bolt(1.1 * fw, .04 * fw, s.seed + "s", (255, 236, 140))
    puff = _faded(_puff(.55 * fw), .8)
    rng = random.Random(s.seed)
    rays = [(rng.uniform(0, 360), rng.uniform(2, 6), rng.uniform(.8, 1.25)) for _ in range(26)]
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, (cx, cy) = i / float(s.rate), faces[i][:2]
        since = t - STRIKE_S
        if since >= 0:
            blaze = max(0.0, 1 - since / 1.1)     # light bursts out behind the people
            if blaze:
                small = Image.new("RGBA", (max(1, s.w // 2), max(1, s.h // 2)))
                pen, far = ImageDraw.Draw(small), math.hypot(s.w, s.h) / 2
                pen.rectangle((0, 0, *small.size), fill=(255, 214, 70, round(150 * blaze)))
                for a, wide, reach in rays:
                    r = far * reach * min(1.0, .4 + since * 3)
                    pen.polygon([(cx / 2, cy / 2), *((cx / 2 + math.cos(math.radians(a + q + since * 25)) * r,
                                                    cy / 2 + math.sin(math.radians(a + q + since * 25)) * r) for q in (-wide, wide))],
                                fill=(255, 252, 215, round(235 * blaze)))
                canvas.alpha_composite(small.resize((s.w, s.h), Image.Resampling.BILINEAR))
                mask = s.everyone(i)
                assert mask is not None
                canvas.putalpha(ImageChops.subtract(canvas.getchannel("A"), mask))
            grown = max(.8, pop(i, s.f(STRIKE_S), s.f(.3)))      # never small enough to cover the face
            put(s.on("hair"), wigs[int(t * 12) % 3 if since < .9 else 0], cx, cy - .12 * h * grown, grown)
            for j in range(9):
                age = (since - .35 - j * .16) / 1.0
                if 0 < age < 1:
                    put(s.on("hair"), _faded(puff, 1.2 * (1 - age)), cx + ((j * .37) % 1 - .5) * 1.0 * fw + .1 * fw * math.sin(t * 4 + j),
                        cy - (1.0 + .75 * age) * fh, .4 + .8 * age)
            if since < .9 and int(t * 16) % 2:    # sparks still jump around the hair
                for turn, x, y in ((118, .95, -.75), (-118, -.95, -.75)):
                    put(s.on("hair"), side, cx + x * fw * 1.15, cy + y * fh, .6, turn)
        flash = max(0.0, 1 - since / .3) if since >= 0 else 0.0
        if flash:
            s.on("bolt").alpha_composite(Image.new("RGBA", canvas.size, (255, 255, 255, round(225 * flash ** 1.5))))
        if -.12 <= since < .3:
            shown = 1.0 if since < .15 else .55
            put(s.on("bolt"), _faded(strike, shown), cx, cy - .6 * fh - strike.height / 2 + .6 * fw)
            for angle in (-lean, lean):          # the bolt points down, turned it comes in from the side
                put(s.on("bolt"), _faded(slant, shown), cx - math.sin(math.radians(angle)) * (length / 2 + .4 * fw),
                    cy - .5 * fh - math.cos(math.radians(angle)) * length / 2, 1, angle)
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(STRIKE_S + .3), s.f(.25)), -5)

    return [], draw


def _theater(s: _Scene) -> tuple[Keys, Draw]:
    if not s.scene_frames:
        raise EffectUnavailable("no related footage")
    faces = s.need_faces(.06)
    cx, cy, fw, fh = np.median(faces, axis=0)[:4]
    edge = .02 * s.w
    rooms = {side: (s.w - cx if side > 0 else cx) - .85 * fw - edge for side in (-1, 1)}
    for x, y, w, h in s.neighbours():            # do not cover somebody else's face
        side = 1 if x > cx else -1
        rooms[side] = min(rooms[side], abs(x - cx) - .7 * w - .85 * fw)
    side = max(rooms, key=lambda k: rooms[k])
    wide = min(rooms[side], .46 * s.w, 1.45 * .74 * s.h)
    if wide < .22 * s.w:
        raise EffectUnavailable("no room beside the head")
    tall = wide / 1.45
    x0 = float(cx + side * (.85 * fw + wide / 2))
    y0 = float(np.clip(cy - .55 * fh, tall / 2 + edge, s.h - tall / 2 - edge))

    def cloud(pen: ImageDraw.ImageDraw, k: float, grow: float, fill: Any) -> None:
        w, h = wide * k, tall * k
        pen.rounded_rectangle((.13 * w - grow * k, .14 * h - grow * k, .87 * w + grow * k, .86 * h + grow * k), .2 * h, fill=fill)
        for j in range(13):                       # bumps all along the edge
            a = j / 13 * 2 * math.pi + .2
            x, y = .5 + .355 * math.cos(a), .5 + .33 * math.sin(a)
            r = (.105 + .02 * math.sin(j * 2.4)) * w + grow * k
            pen.ellipse((x * w - r, y * h - r, x * w + r, y * h + r), fill=fill)

    size = (max(1, round(wide)), max(1, round(tall)))
    line = .018 * wide
    dark = _tint(s.colour, -.45)

    def bordered(pen: ImageDraw.ImageDraw, k: float) -> None:
        cloud(pen, k, 0, dark)
        cloud(pen, k, -.28 * line, _WHITE)

    def dot(pen: ImageDraw.ImageDraw, k: float, d: float) -> None:
        pen.ellipse((0, 0, d * k - 1, d * k - 1), fill=dark)
        pen.ellipse((.1 * d * k, .1 * d * k, .9 * d * k, .9 * d * k), fill=_WHITE)

    frame = _sprite(*size, bordered)
    inner = _sprite(*size, lambda pen, k: cloud(pen, k, -1.35 * line, (0, 0, 0, 255))).getchannel("A")
    text, y_text = s.caption(_YELLOW), s.caption_y()

    def draw(i: int, picture: Image.Image, canvas: Image.Image) -> None:
        t, dx, dy = i / float(s.rate), faces[i][0] - cx, faces[i][1] - cy
        for j, (q, r) in enumerate(((.12, .045), (.42, .075), (.74, .11))):      # dots from the head to the bubble
            head = (cx + side * .62 * fw, cy - .62 * fh)
            goal = (x0 - side * .47 * wide, y0 + .2 * tall)
            shown = pop(i, s.f(.08 * j), s.f(.22))
            if shown > .02:
                d = r * 2 * fw
                put(canvas, _sprite(d, d, partial(dot, d=d)), head[0] + (goal[0] - head[0]) * q + dx * (1 - q), head[1] + (goal[1] - head[1]) * q + dy * (1 - q), shown)
        shown = pop(i, s.f(.24), s.f(.35))
        if shown > .02:
            with Image.open(s.scene_frames[min(i, len(s.scene_frames) - 1)]) as im:
                view = ImageOps.fit(im.convert("RGBA"), size, Image.Resampling.BICUBIC)
            view.putalpha(inner)
            bubble = frame.copy()
            bubble.alpha_composite(view)
            put(canvas, bubble, x0, y0 + .012 * s.h * math.sin(t * 2.4), shown, 1.2 * math.sin(t * 1.9))
        if text:
            put(s.on(WORDS), text, s.w / 2, y_text, pop(i, s.f(.6), s.f(.25)), 3)

    return [], draw


_DRAWERS: dict[str, Callable[[_Scene], tuple[Keys, Draw]]] = {
    "bighead-track": _bighead, "person-popout": _popout, "question-head": _headzoom, "exclaim-head": _headzoom,
    "caption-pop": _words, "caption-bar": _bar, "caption-haha": _haha, "punch-in": _punch, "screen-shake": _shake, "speed-lines": _speed,
    "freeze-frame": _freeze, "speechless-dots": _dots, "sweat-drop": _sweat, "fire-eyes": _fire, "kettle-steam": _kettle,
    "gloom-cloud": _cloud, "snot-bubble": _snot, "swirl-sky": _swirl, "giant-word": _giant,
    "thinking-cloud": _thinking, "sound-burst": _burst, "brain-loading": _loading, "laugh-heads": _laughs,
    "tear-falls": _tears, "sparkle-eyes": _sparkle, "electric-aura": _aura, "thunder-hair": _thunder,
    "mind-theater": _theater,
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
            count = max(8, round(template.dur_s * rate))
            frames = self._decode(job.clip_path, job.at_s, info, rate, count, work)
            other: list[Path] = []
            if job.scene is not None:
                path, at_s = job.scene
                shown = parse_probe(self._probe.probe_json(path))
                if shown.color_space not in (None, "1-1-1 (Rec. 709)"):
                    raise EffectUnavailable("HDR footage")
                (work / "scene").mkdir()
                other = self._decode(path, at_s, shown, rate, count, work / "scene", 960)
            scene = _Scene(job, frames, rate, self._analyzer, work, other)
            keys, draw = _DRAWERS[template.of or job.template](scene)
            layers = template.layers(job.text)
            overlay, preview, poster = self._encode(job, scene, keys, draw, layers)
        return Rendered(overlay, preview, poster, [
            (float(k / rate), scale, x / scene.h * 100, y / scene.h * 100) for k, scale, x, y in keys
        ], layers)

    def _run(self, args: list[str]) -> None:
        proc = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True,
                              timeout=_TIMEOUT_S)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()[-300:]}")

    def _decode(self, clip: Path, at_s: float, info: MediaInfo, rate: Fraction, count: int, work: Path,
                longest: int = _LONG_SIDE) -> list[Path]:
        shrink = min(1.0, longest / max(info.width, info.height))
        width, height = (max(2, round(v * shrink / 2) * 2) for v in (info.width, info.height))
        # Half a frame early, so rounding never skips the first frame.
        start = max(0.0, at_s - .5 / float(rate))
        self._run(["-ss", f"{start:.6f}", "-i", str(clip), "-an", "-vf", f"fps={rate},scale={width}:{height}",
                   "-frames:v", str(count), "-q:v", "2", str(work / "%05d.jpg")])
        frames = sorted(work.glob("*.jpg"))
        if len(frames) < 2:
            raise RuntimeError(f"no pictures at {at_s:.2f}s in {clip.name}")
        # The very end of a clip can fall a frame short: hold the last one.
        return frames + [frames[-1]] * (count - len(frames))

    def _encode(self, job: RenderJob, scene: _Scene, keys: Keys, draw: Draw,
                layers: list[str]) -> tuple[Path, Path, Path]:
        overlays, previews = job.out_dir / "overlays", job.out_dir / "previews"
        for folder in (overlays, previews):
            folder.mkdir(parents=True, exist_ok=True)
        videos = [overlays / f"{job.key}-{layer}.mov" for layer in layers] or [overlays / f"{job.key}.mov"]
        finals = [*videos, previews / f"{job.key}.mp4", previews / f"{job.key}.jpg"]
        parts = [p.with_name(f".{p.stem}.part{p.suffix}") for p in finals]
        size = (_PREVIEW_WIDTH, round(scene.h * _PREVIEW_WIDTH / scene.w / 2) * 2)
        encoders = [
            *(_encoder((scene.w, scene.h), "rgba", scene.rate,
                       ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-alpha_bits", "8",
                        "-qscale:v", "9", "-vendor", "apl0"], part) for part in parts[:len(videos)]),
            _encoder(size, "rgb24", scene.rate,
                     ["-c:v", "libx264", "-crf", "23", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                      "-movflags", "+faststart"], parts[-2]),
        ]
        try:
            pipes: list[IO[bytes]] = [e.stdin for e in encoders if e.stdin is not None]
            template = TEMPLATES[job.template]
            # One part by itself: everything is drawn as usual, and only that part is kept.
            drawn = [*TEMPLATES[template.of].parts, WORDS] if template.of else layers or [""]
            for i in range(scene.n):
                picture = scene.picture(i)
                scene.canvases = {layer: Image.new("RGBA", (scene.w, scene.h)) for layer in drawn}
                draw(i, picture, scene.canvases[drawn[0]])
                canvases = [scene.canvases[layer] for layer in ([template.part] if template.of else drawn)]
                for pipe, canvas in zip(pipes, canvases):
                    pipe.write(canvas.tobytes())
                moved = _warp(picture, *interpolate(keys, i)) if keys else picture
                view = moved.resize(size).convert("RGBA")
                for canvas in canvases:
                    view.alpha_composite(canvas.resize(size))
                small = view.convert("RGB")
                pipes[-1].write(small.tobytes())
                if i == round(scene.n * .7):
                    small.save(parts[-1], quality=85)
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
        return finals[0], finals[-2], finals[-1]
