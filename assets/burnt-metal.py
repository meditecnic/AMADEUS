"""β's burnt metal, desktop/public/assets/sheet/ember.webp: what its pen strokes are filled with.

Spectral noise shaped and coloured by hand; no model and no source image. Run from the repository root with numpy,
scipy and Pillow installed. The seed is fixed, so the same versions give the same picture.
"""

from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter, map_coordinates

OUT = Path("desktop/public/assets/sheet/ember.webp")
STOPS = [0, 0.18, 0.36, 0.54, 0.70, 0.85, 1.0]


def smooth(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def spread(a, lo=2, hi=98):
    p, q = np.percentile(a, [lo, hi])
    return np.clip((a - p) / (q - p), 0, 1)


def ramp(t, colours, stops=STOPS):
    colours = np.array(colours, float)
    return np.stack([np.interp(t, stops, colours[:, k]) for k in range(3)], -1)


def moved(img, dx, dy):
    y, x = np.mgrid[0 : img.shape[0], 0 : img.shape[1]].astype(float)
    return map_coordinates(img, [y + dy, x + dx], order=1, mode="wrap")


class Noise:
    """Noise with a falling spectrum; it wraps, so whatever is made of it tiles."""

    def __init__(self, seed, height, width):
        self.rng, self.shape = np.random.default_rng(seed), (height, width)
        self.fy = np.fft.fftfreq(height)[:, None] * height
        self.fx = np.fft.fftfreq(width)[None, :] * height

    def __call__(self, fall, lo=1, hi=999, ax=1.0, ay=1.0):
        f = np.sqrt((self.fx * ax) ** 2 + (self.fy * ay) ** 2)
        f[0, 0] = 1
        gain = f ** (-fall)
        gain[(f < lo) | (f > hi)] = 0
        gain[0, 0] = 0
        z = np.fft.ifft2(np.fft.fft2(self.rng.standard_normal(self.shape)) * gain).real
        return z / z.std()


def cracks(n, width):
    """A hairline wherever the field crosses zero."""
    gx = (np.roll(n, -1, 1) - np.roll(n, 1, 1)) / 2
    gy = (np.roll(n, -1, 0) - np.roll(n, 1, 0)) / 2
    return np.exp(-((np.abs(n) / np.sqrt(gx * gx + gy * gy + 1e-4) / width) ** 1.25))


def relief(height, depth):
    """Light from the upper left."""
    gx = np.roll(height, -1, 1) - np.roll(height, 1, 1)
    gy = np.roll(height, -1, 0) - np.roll(height, 1, 0)
    return (1 + np.clip(-(gx * 0.8 + gy) * depth, -0.45, 0.8))[..., None]


def ember(size=512):
    noise = Noise(1048596, size, size)
    wx, wy = noise(1.8, 1, 30), noise(1.8, 1, 30)
    ux, uy = noise(1.2, 8, 90), noise(1.2, 8, 90)
    trunk = cracks(moved(moved(noise(1.6, 2, 40), wx * 20, wy * 20), ux * 2.2, uy * 2.2), 1.7)
    twig = cracks(moved(moved(noise(1.5, 5, 60), wx * 14, wy * 14), ux * 2, uy * 2), 1.0)
    swell = spread(moved(noise(1.7, 1, 16), wx * 20, wy * 20))
    veins = np.clip(trunk * (0.35 + 0.9 * swell) + twig * 0.55 * smooth(0.35, 0.8, swell), 0, 1)
    glow = np.clip(gaussian_filter(veins, 3.2, mode="wrap") * 1.9, 0, 1)
    heat = spread(moved(noise(1.7, 1, 40), wx * 24, wy * 24))
    flow = spread(moved(noise(1.45, 2, 120, 0.45, 1.25), wx * 16, wy * 10))
    grit = spread(noise(0.7, 20, 250)) - 0.5
    hair = spread(gaussian_filter(noise.rng.standard_normal((size, size)), (0.45, 14), mode="wrap")) - 0.5
    oxide = spread(moved(noise(1.6, 1, 24), wx * 24, wy * 24), 1, 99)

    # an orange body, gold where it catches the light, a few patches gone crimson
    sheen = smooth(0.62, 0.95, flow) * smooth(0.35, 0.8, heat)
    t = 0.27 + 0.42 * flow * (0.6 + 0.55 * heat) + 0.22 * veins + 0.10 * glow * heat + 0.26 * sheen
    t = np.clip(t + 0.08 * hair + 0.08 * grit - 0.30 * smooth(0.62, 0.95, 1 - flow), 0, 1)
    body = ramp(t, [[30, 6, 6], [104, 18, 12], [196, 50, 18], [240, 98, 28], [255, 150, 54], [255, 200, 104], [255, 236, 184]])
    red = ramp(t, [[30, 2, 12], [104, 4, 30], [180, 10, 46], [226, 24, 62], [242, 66, 80], [255, 136, 112], [255, 226, 196]])
    m = smooth(0.66, 0.72, oxide + 0.10 * grit + 0.05 * hair)[..., None]
    return (body * (1 - m) + red * m) * relief(gaussian_filter(flow * 2.2 + 0.35 * grit + 0.5 * veins, 0.9, mode="wrap"), 1.5)


if __name__ == "__main__":
    img = Image.fromarray(np.clip(ember(), 0, 255).astype(np.uint8))
    img.save(OUT, method=6, quality=80)
    print(img.size, OUT.stat().st_size)
