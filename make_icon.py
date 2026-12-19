"""Generates a simple flat 'lightning bolt' app icon (icon.ico) for Tweakset."""
from PIL import Image, ImageDraw
import os

SIZES = [16, 24, 32, 48, 64, 128, 256]
OUT_DIR = os.path.join(os.path.dirname(__file__), "assets")
os.makedirs(OUT_DIR, exist_ok=True)

BG = (24, 24, 27, 255)        # near-black rounded square
ACCENT = (94, 106, 255, 255)  # indigo/blue accent
BOLT = (255, 255, 255, 255)

def make_frame(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = max(1, size // 16)
    radius = max(2, size // 5)
    draw.rounded_rectangle([pad, pad, size - pad, size - pad], radius=radius, fill=BG)

    # accent ring
    ring_pad = pad + max(1, size // 20)
    draw.rounded_rectangle([ring_pad, ring_pad, size - ring_pad, size - ring_pad],
                            radius=radius, outline=ACCENT, width=max(1, size // 24))

    # lightning bolt polygon, scaled to icon size
    w, h = size, size
    bolt = [
        (w * 0.56, h * 0.20),
        (w * 0.34, h * 0.56),
        (w * 0.47, h * 0.56),
        (w * 0.42, h * 0.82),
        (w * 0.66, h * 0.44),
        (w * 0.52, h * 0.44),
    ]
    draw.polygon(bolt, fill=BOLT)
    return img

base = make_frame(256)
base.save(os.path.join(OUT_DIR, "icon.ico"), sizes=[(s, s) for s in SIZES])
base.save(os.path.join(OUT_DIR, "icon.png"))
print("Icon written to", OUT_DIR)
