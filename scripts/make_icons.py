"""Render the radar app icon to PNG (192/512) with numpy only. Run once: uv run python scripts/make_icons.py"""

import struct
import zlib
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parents[1] / "src" / "radar" / "web" / "static"
BG = np.array([0x0F, 0x17, 0x20], float)
ACCENT = np.array([0xFF, 0x7A, 0x45], float)


def coverage(d, half_width, aa):
    return np.clip(0.5 - (d - half_width) / aa, 0, 1)


def render(size: int) -> np.ndarray:
    s = size / 512
    y, x = np.mgrid[0:size, 0:size].astype(float) + 0.5
    x, y = x / s, y / s  # work in 512-unit space
    aa = 1 / s
    img = np.zeros((size, size, 3)) + BG
    alpha = np.ones((size, size))
    # rounded-square mask (r=112)
    qx, qy = np.abs(x - 256) - (256 - 112), np.abs(y - 256) - (256 - 112)
    rr = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - 112
    alpha = coverage(rr, 0, aa * 1.5) if True else alpha
    r = np.hypot(x - 256, y - 256)
    for radius, op in ((176, .3), (112, .55), (50, .8)):
        a = coverage(np.abs(r - radius), 11, aa) * op
        img = img * (1 - a[..., None]) + ACCENT * a[..., None]
    # sweep line from centre to (392,132)
    p, q = np.array([256, 256.]), np.array([392, 132.])
    v = q - p
    t = np.clip(((x - p[0]) * v[0] + (y - p[1]) * v[1]) / (v @ v), 0, 1)
    d = np.hypot(x - (p[0] + t * v[0]), y - (p[1] + t * v[1]))
    a = coverage(d, 15, aa)
    img = img * (1 - a[..., None]) + ACCENT * a[..., None]
    a = coverage(r, 26, aa)
    img = img * (1 - a[..., None]) + ACCENT * a[..., None]
    return np.dstack([img, alpha * 255]).round().clip(0, 255).astype(np.uint8)


def write_png(path: Path, rgba: np.ndarray) -> None:
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[i].tobytes() for i in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    for size in (192, 512):
        write_png(OUT / f"icon-{size}.png", render(size))
        print(f"wrote icon-{size}.png")
    # Podcast / Android Auto cover art: square, full-bleed (no transparent corners), 1400 px.
    cover = render(1400)
    cover[..., 3] = 255
    write_png(OUT / "cover-1400.png", cover)
    print("wrote cover-1400.png")
