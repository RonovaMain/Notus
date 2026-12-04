"""Render assets/icon.png, icon-512.png and icon.ico from the Notus icon (needs Pillow: pip install pillow).

The master artwork is assets/icon.svg (two opposing "dialog" streams on a deep navy tile). This script draws
exactly the same shapes with Pillow, so no SVG renderer is needed. If you change the SVG, update the numbers below.
"""
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets"
U = 1024            # SVG viewBox
K = 3               # supersampling
S = U * K

BG_A, BG_B = (0x0B, 0x0F, 0x19), (0x17, 0x1E, 0x36)        # tile gradient, top-left -> bottom-right
WAVE_A, WAVE_B = (0xFF, 0xFF, 0xFF), (0x93, 0xC5, 0xFD)     # stream gradient, (240,240) -> (784,784)
RADIUS = 232

# Each shape: start point, then cubic segments (c1, c2, end) and straight lines ("L", end)
UPPER = ((256, 440), [("C", (256, 320.7), (352.7, 224), (472, 224)), ("L", (768, 224)),
                      ("C", (768, 343.3), (671.3, 440), (552, 440)), ("L", (256, 440))])
LOWER = ((768, 584), [("C", (768, 703.3), (671.3, 800), (552, 800)), ("L", (256, 800)),
                      ("C", (256, 680.7), (352.7, 584), (472, 584)), ("L", (768, 584))])


def polygon(shape, steps=64):
    pts = [shape[0]]
    for seg in shape[1]:
        p0 = pts[-1]
        if seg[0] == "L":
            pts.append(seg[1])
        else:
            _, c1, c2, p1 = seg
            for i in range(1, steps + 1):
                t = i / steps
                a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3
                pts.append((a * p0[0] + b * c1[0] + c * c2[0] + d * p1[0], a * p0[1] + b * c1[1] + c * c2[1] + d * p1[1]))
    return [(x * K, y * K) for x, y in pts]


def gradient(c1, c2, x0, y0, x1, y1):
    """Linear gradient between two points given in SVG units (userSpaceOnUse), drawn on the supersampled canvas."""
    img = Image.new("RGB", (S, S))
    px = img.load()
    dx, dy = (x1 - x0) * K, (y1 - y0) * K
    den = dx * dx + dy * dy
    for y in range(S):
        for x in range(S):
            t = ((x - x0 * K) * dx + (y - y0 * K) * dy) / den
            t = 0.0 if t < 0 else 1.0 if t > 1 else t
            px[x, y] = (int(c1[0] + (c2[0] - c1[0]) * t), int(c1[1] + (c2[1] - c1[1]) * t), int(c1[2] + (c2[2] - c1[2]) * t))
    return img


def draw_icon() -> Image.Image:
    tile = gradient(BG_A, BG_B, 0, 0, U, U).convert("RGBA")
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=RADIUS * K, fill=255)
    wave = gradient(WAVE_A, WAVE_B, 240, 240, 784, 784).convert("RGBA")
    for shape, opacity in ((UPPER, 1.0), (LOWER, 0.72)):
        m = Image.new("L", (S, S), 0)
        ImageDraw.Draw(m).polygon(polygon(shape), fill=int(255 * opacity))
        layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        layer.paste(wave, (0, 0), m)
        tile = Image.alpha_composite(tile, layer)
    tile.putalpha(ImageChops.multiply(tile.getchannel("A"), mask))
    return tile.resize((U, U), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    big = draw_icon()
    big.resize((256, 256), Image.LANCZOS).save(OUT / "icon.png")
    big.resize((512, 512), Image.LANCZOS).save(OUT / "icon-512.png")
    big.save(OUT / "icon.ico", sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
    print("icons written to", OUT)


if __name__ == "__main__":
    main()
