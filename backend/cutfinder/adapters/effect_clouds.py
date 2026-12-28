"""Clouds with volume for the effects: noisy balls, lit from above, with soft edges. No I/O."""

from __future__ import annotations

import functools
import math
import random
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from scipy.ndimage import gaussian_filter, sobel, zoom

_BALL = 128            # size of the drawn balls; they are scaled to each puff
_LONGEST = 720         # clouds are soft: worked out at most this large, then enlarged

Puff = tuple[float, float, float, float]             # x, y (down), z (towards us), radius
Ramp = list[tuple[float, tuple[int, int, int]]]      # (brightness 0..1, colour), rising


@functools.lru_cache(maxsize=1)
def _balls() -> list[tuple[Any, Any]]:
    """(relief 0..1, density 0..1) of a few cauliflower-like balls."""
    grid = (np.arange(_BALL) + .5) / (_BALL / 2) - 1
    xs, ys = np.meshgrid(grid, grid)
    out = []
    for seed in range(7):
        rng = np.random.default_rng(seed)
        noise = np.zeros((_BALL, _BALL))
        for cells, weight in ((3, .5), (7, .28), (14, .17), (28, .08)):
            layer = zoom(rng.uniform(-1, 1, (cells + 3, cells + 3)), _BALL / cells, order=3)[:_BALL, :_BALL]
            noise += weight * (1 - 2 * np.abs(layer))          # folds with sharp valleys: billows
        r = np.hypot(xs, ys) * (1 + .2 * noise)
        relief = np.sqrt(np.clip(1 - r * r, 0, 1)) + .26 * noise * np.clip(1 - r, 0, 1) ** .5
        out.append((relief.astype("float32"), np.clip((1 - r) / .5, 0, 1).astype("float32")))
    return out


def cloud_image(puffs: list[Puff], size: tuple[float, float], ramp: Ramp) -> Image.Image:
    """The cloud made of *puffs* (pixels from the centre of the *size* picture), as RGBA."""
    k = min(1.0, _LONGEST / max(size))
    w, h = max(8, round(size[0] * k)), max(8, round(size[1] * k))
    deepest = min(p[2] - p[3] for p in puffs) * k
    relief = np.full((h, w), deepest, dtype="float32")
    clear = np.ones((h, w), dtype="float32")
    for n, (x, y, z, r) in enumerate(puffs):
        side = max(4, round(2 * r * k))
        left, top = round(w / 2 + (x - r) * k), round(h / 2 + (y - r) * k)
        x0, y0, x1, y1 = max(0, left), max(0, top), min(w, left + side), min(h, top + side)
        if x1 <= x0 or y1 <= y0:
            continue
        ball, density = (np.asarray(Image.fromarray(a).resize((side, side), Image.Resampling.BILINEAR))
                         [y0 - top:y1 - top, x0 - left:x1 - left] for a in _balls()[n % 7])
        here = (slice(y0, y1), slice(x0, x1))
        # A ball thins out at its rim, so it sinks into its neighbours there instead of ending in a hard line.
        new = deepest + (z * k + ball * r * k - deepest) * np.minimum(1, density * 2.2)
        # A rounded maximum: billows melt into each other instead of meeting in a crease.
        melt = .8 * r * k * np.minimum(1, density * 1.5) + .01
        share = np.clip(.5 + .5 * (new - relief[here]) / melt, 0, 1)
        relief[here] = relief[here] * (1 - share) + new * share + melt * share * (1 - share)
        clear[here] *= 1 - density
    mean = float(np.mean([p[3] for p in puffs])) * k
    soft = gaussian_filter(relief, max(.8, mean * .075))
    dx, dy = sobel(soft, axis=1) / 11, sobel(soft, axis=0) / 11
    dx, dy = np.clip(dx, -1.6, 1.6), np.clip(dy, -1.6, 1.6)                 # no black line where the cloud ends
    lit = (.35 * dx + .75 * dy + .56) / np.sqrt(dx * dx + dy * dy + 1)      # light from above, a little left
    hollow = np.clip((gaussian_filter(relief, mean * .45) - relief) / (mean * .5), -.6, 1)
    low = np.linspace(.1, -.14, h)[:, None]
    light = np.clip(.2 + .58 * lit - .3 * hollow + low, 0, 1)
    stops = [s for s, _ in ramp]
    rgb = [np.interp(light, stops, [c[i] for _, c in ramp]) for i in range(3)]
    alpha = gaussian_filter(np.clip((1 - clear) * 1.15, 0, 1), max(.8, mean * .09)) * 255
    im = Image.fromarray(np.dstack([*rgb, alpha]).round().clip(0, 255).astype("uint8"))
    return im.resize((max(1, round(size[0])), max(1, round(size[1]))), Image.Resampling.BICUBIC)


def bolt(length: float, width: float, seed: str, glow: tuple[int, int, int], aimed: bool = False) -> Image.Image:
    """A lightning bolt pointing down, with side branches and a glow. It starts at the top centre; an
    *aimed* one also ends at the bottom centre."""
    rng, k = random.Random(seed), 2
    pad = round(width * 7)
    size = (round(length * .9) + 2 * pad, round(length) + 2 * pad)
    core = Image.new("L", (size[0] * k, size[1] * k))
    pen = ImageDraw.Draw(core)

    def strike(x: float, y: float, turn: float, left: float, thick: float, depth: int) -> None:
        steps = 9 if depth == 0 else 5
        for j in range(steps):
            a = turn + rng.uniform(-.75, .75)
            nx, ny = x + math.sin(a) * left / steps, y + math.cos(a) * left / steps
            if aimed and depth == 0:
                ny = pad + length * (j + 1) / steps
                nx = size[0] / 2 + (nx - size[0] / 2) * (1 - (j + 1) / steps)
            wide = thick * (1 - .75 * j / steps)
            pen.line((x * k, y * k, nx * k, ny * k), fill=255, width=max(1, round(wide * k)))
            if depth < 2 and j and rng.random() < .45:
                strike(nx, ny, a + rng.choice((-1, 1)) * rng.uniform(.5, 1), left * .38, wide * .6, depth + 1)
            x, y = nx, ny

    strike(size[0] / 2, pad, rng.uniform(-.15, .15), length, width, 0)
    core = core.resize(size, Image.Resampling.LANCZOS)
    halo = np.asarray(core.filter(ImageFilter.GaussianBlur(width * 2.2)), dtype="float32")
    mist = np.clip(halo * 3.2, 0, 235).astype("uint8")
    out = Image.new("RGBA", size, (*glow, 0))
    out.putalpha(Image.fromarray(mist))
    white = Image.new("RGBA", size, (255, 253, 240, 0))
    white.putalpha(core)
    out.alpha_composite(white)
    return out
