"""Fire for the effects: glowing gas carried upwards by a turbulent draught. No I/O."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter, map_coordinates

_STEP_S = 1 / 150                # short enough that the gas never jumps over its own source

Stops = list[tuple[float, tuple[int, int, int], float]]      # (heat 0..1, colour, opacity), rising


def _grain(rng: Any, shape: tuple[int, int], tall: float, wide: float) -> Any:
    noise = gaussian_filter(rng.standard_normal(shape), (tall, wide), mode="wrap")
    return (noise / noise.std()).astype("float32")


def burn(source: Any, draught: tuple[Any, Any], wind: list[float], rate: float, seed: int, unit: float,
         cooling: float = 2.0) -> Iterator[Any]:
    """Heat (0..1) of a fire for every frame of *wind* (sideways), on the grid of *source*.

    *source* says where it burns (0..1) and *draught* how the gas flows (x, y down). Speeds are in
    units per second; a unit is *unit* cells. *cooling* is the heat lost per second.
    """
    h, w = source.shape
    ys, xs = np.mgrid[0:h, 0:w].astype("float32")
    rng = np.random.default_rng(seed)
    # Whirls and cold streaks that rise with the gas tear it into tongues: (field, strength, share of the rise).
    whirls = []
    for size, strength, climb in ((.26, .55, .45), (.1, .8, .7), (.04, .7, .95), (.018, .4, 1.0)):
        stream = _grain(rng, (8 * h, w), size * unit * 1.3, size * unit) * size * unit
        down, across = np.gradient(stream)
        whirls.append((down * strength, -across * strength, climb))
    streaks = [(_grain(rng, (8 * h, w), unit * s * 2.6, unit * s), k, climb)
               for s, k, climb in ((.07, 1.1, .8), (.028, .8, 1.0))]
    pulse = _grain(rng, (8 * h, w), unit * .16, unit * .06)
    heat = np.zeros((h, w), dtype="float32")
    sinking = np.maximum(draught[1], .1 * draught[1])          # whirls never push a rising flame back down
    steps = max(1, round(1 / rate / _STEP_S))
    dt, t, speed = 1 / rate / steps, 0.0, 2.6 * unit
    for blow in wind:
        for _ in range(steps):
            t += dt

            def risen(field: Any, climb: float, t: float = t) -> Any:
                top = int(t * speed * climb) % (7 * h)
                return field[top:top + h]

            lift = .55 + .75 * heat
            vx = draught[0] * lift + blow * heat + sum(risen(x, c) for x, _, c in whirls)
            vy = draught[1] * lift + sum(risen(y, c) for _, y, c in whirls)
            vy = np.minimum(vy, sinking)
            heat = map_coordinates(heat, [ys - vy * dt * unit, xs - vx * dt * unit], order=1, mode="constant")
            cold = np.clip(1.15 + sum(k * risen(f, c) for f, k, c in streaks), .1, 4)
            heat = np.maximum(0, heat - dt * cooling * cold * (.35 + .65 * np.sqrt(heat)))
            fuel = source * np.clip(.84 + .22 * risen(pulse, .35), .3, 1.05) * min(1.0, t / .35)
            heat = np.maximum(heat, np.minimum(1, fuel))
        yield heat


def flame_image(heat: Any, size: tuple[int, int], stops: Stops) -> Image.Image:
    """*heat* as a picture of *size*: hot parts bright and solid, thin parts dark and see-through."""
    large = np.asarray(Image.fromarray(heat.astype("float32")).resize(size, Image.Resampling.BICUBIC))
    at = [s for s, _, _ in stops]
    layers = [np.interp(large, at, [c[i] for _, c, _ in stops]) for i in range(3)]
    layers.append(255 * np.interp(large, at, [a for _, _, a in stops]))
    return Image.fromarray(np.dstack(layers).round().clip(0, 255).astype("uint8"))
