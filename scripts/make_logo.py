#!/usr/bin/env python3
"""HORIZON CENTRAL AI — generation de l'icone (PNG RGBA), sans dependance externe.

Rasterisation analytique (suréchantillonnage 4x4) + ecriture PNG via zlib.
La geometrie reprend exactement celle de public/logo-horizon.svg.

Sortie :
  public/logo-horizon-120.png  (120x120, icone d'application, Google)
  public/favicon-32.png        (32x32, onglet navigateur)
Usage : python scripts/make_logo.py
"""
from __future__ import annotations

import pathlib
import struct
import zlib

BASE = 120.0
SS = 4

INK = (0x0A, 0x0B, 0x10)
CYAN = (0x00, 0xD1, 0xFF)
STEEL = (0x8F, 0xA6, 0xBD)
RIVET = (0xCF, 0xE3, 0xF2)
RAIL_TOP = (0xF4, 0xF8, 0xFC)
RAIL_BOT = (0x9D, 0xB1, 0xC6)


def octagon(x, y, x0, y0, x1, y1, b):
    """Interieur d'un rectangle a coins coupes (la « coupe d'angle » du projet)."""
    if x < x0 or x > x1 or y < y0 or y > y1:
        return False
    dx = min(x - x0, x1 - x)
    dy = min(y - y0, y1 - y)
    if dx < b and dy < b:
        return dx + dy >= b
    return True


def ring(x, y, x0, y0, x1, y1, b, t):
    return octagon(x, y, x0, y0, x1, y1, b) and not octagon(
        x, y, x0 + t, y0 + t, x1 - t, y1 - t, max(b - t, 0.0)
    )


def circle(x, y, cx, cy, r):
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def annulus(x, y, cx, cy, r0, r1):
    d = (x - cx) ** 2 + (y - cy) ** 2
    return r0 * r0 <= d <= r1 * r1


def rail(x, y):
    """Gradient vertical des rails : metal eclaire par le haut."""
    t = min(max((y - 34.0) / 52.0, 0.0), 1.0)
    return tuple(round(RAIL_TOP[i] + (RAIL_BOT[i] - RAIL_TOP[i]) * t) for i in range(3))


def rivets(x, y):
    return any(circle(x, y, cx, cy, 1.7) for cx, cy in ((23, 23), (97, 23), (23, 97), (97, 97)))


# Ordre de composition (du fond vers le signal).
LAYERS = (
    (lambda x, y: True, INK, 1.0),
    (lambda x, y: ring(x, y, 5.2, 5.2, 114.8, 114.8, 14.8, 2.4), CYAN, 0.85),
    (lambda x, y: ring(x, y, 10, 10, 110, 110, 15, 1.0), STEEL, 0.16),
    (rivets, RIVET, 0.5),
    (lambda x, y: octagon(x, y, 38, 34, 46, 86, 3), rail, 1.0),
    (lambda x, y: octagon(x, y, 74, 34, 82, 86, 3), rail, 1.0),
    (lambda x, y: octagon(x, y, 38, 56, 82, 64, 3), rail, 1.0),
    (lambda x, y: circle(x, y, 60, 60, 17), CYAN, 0.07),
    (lambda x, y: annulus(x, y, 60, 60, 8.6, 10.0), CYAN, 0.4),
    (lambda x, y: circle(x, y, 60, 60, 6.4), CYAN, 1.0),
)


def render(size):
    scale = size / BASE
    rows = []
    n = SS * SS
    for py in range(size):
        row = bytearray()
        for px in range(size):
            acc = [0.0, 0.0, 0.0]
            for sy in range(SS):
                for sx in range(SS):
                    x = (px + (sx + 0.5) / SS) / scale
                    y = (py + (sy + 0.5) / SS) / scale
                    r = g = b = 0.0
                    for pred, col, alpha in LAYERS:
                        if pred(x, y):
                            c = col(x, y) if callable(col) else col
                            r = c[0] * alpha + r * (1 - alpha)
                            g = c[1] * alpha + g * (1 - alpha)
                            b = c[2] * alpha + b * (1 - alpha)
                    acc[0] += r
                    acc[1] += g
                    acc[2] += b
            row += bytes(
                (
                    min(255, max(0, round(acc[0] / n))),
                    min(255, max(0, round(acc[1] / n))),
                    min(255, max(0, round(acc[2] / n))),
                    255,
                )
            )
        rows.append(bytes(row))
    return rows


def write_png(path, size, rows):
    raw = b"".join(b"\x00" + rows[y] for y in range(size))

    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    pathlib.Path(path).write_bytes(png)
    return len(png)


def main():
    out = pathlib.Path(__file__).resolve().parents[1] / "public"
    for size, name in ((120, "logo-horizon-120.png"), (32, "favicon-32.png")):
        written = write_png(out / name, size, render(size))
        print(f"{name} : {size}x{size}, {written} octets")


if __name__ == "__main__":
    main()
