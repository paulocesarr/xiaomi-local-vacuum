"""Draws the integration icon (original artwork, no brand logo). Run: python tools/make_icon.py"""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "custom_components/xiaomi_local_vacuum/brand"


def draw(size: int) -> Image.Image:
    scale = 4  # drawn large, then shrunk, for smooth edges
    s = size * scale
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(image)
    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=s // 5, fill=(38, 50, 66, 255))
    c = s // 2
    r = int(s * 0.34)
    d.ellipse((c - r, c - r, c + r, c + r), fill=(240, 244, 248, 255))
    ring = int(r * 0.78)
    d.ellipse((c - ring, c - ring, c + ring, c + ring), outline=(120, 135, 150, 255), width=max(2, s // 64))
    # Sensor window and button of the robot.
    d.ellipse((c - r // 4, c - r // 2 - r // 8, c + r // 4, c - r // 8), fill=(38, 50, 66, 255))
    b = r // 6
    d.ellipse((c - b, c + r // 5 - b, c + b, c + r // 5 + b), fill=(46, 160, 90, 255))
    return image.resize((size, size), Image.Resampling.LANCZOS)


OUT.mkdir(parents=True, exist_ok=True)
draw(256).save(OUT / "icon.png", optimize=True)
draw(512).save(OUT / "icon@2x.png", optimize=True)
