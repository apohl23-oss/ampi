"""Builds all app icons from the master PNG exported from design/ampi-signet.vectorcraft.

Master: packaging/icons/ampi-1024.png (VectorCraft: export the artboard as PNG at scale 2).
Outputs:
  ampi/web/icon-180.png, icon-192.png, icon-512.png  full-bleed squares (iOS and Android round the corners themselves)
  ampi/web/icon-app.png                              rounded tile for desktop shortcuts (ampi install)
  packaging/icons/ampi.png, ampi.ico, ampi.icns      with the rounded tile and transparent corners (Linux, Windows, macOS)
Developers only:  python contrib/make_icons.py   (needs Pillow)
"""

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "ampi" / "web"
ICONS = ROOT / "packaging" / "icons"
MASTER = ICONS / "ampi-1024.png"
TILE_TOP_LEFT, TILE_BOTTOM_RIGHT = (0x2E, 0x34, 0x39), (0x0F, 0x11, 0x13)   # the tile's gradient in the design


def full_bleed(icon: Image.Image) -> Image.Image:
    """Puts the icon on the tile's own diagonal gradient, so the rounded corners disappear."""
    size = icon.size[0]
    bg = Image.new("RGBA", icon.size)
    px = bg.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * (size - 1))
            px[x, y] = tuple(round(a + (b - a) * t) for a, b in zip(TILE_TOP_LEFT, TILE_BOTTOM_RIGHT)) + (255,)
    bg.alpha_composite(icon)
    return bg


def main() -> None:
    icon = Image.open(MASTER).convert("RGBA")
    square = full_bleed(icon).convert("RGB")
    for size in (180, 192, 512):
        out = WEB / f"icon-{size}.png"
        square.resize((size, size), Image.LANCZOS).save(out, optimize=True)
        print("written:", out)
    icon.resize((512, 512), Image.LANCZOS).save(ICONS / "ampi.png", optimize=True)
    # Desktop shortcuts (ampi install) use the rounded tile with transparent corners
    icon.resize((512, 512), Image.LANCZOS).save(WEB / "icon-app.png", optimize=True)   # installed as hicolor/512x512
    icon.save(ICONS / "ampi.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    icon.save(ICONS / "ampi.icns")
    print("written:", ICONS / "ampi.png", ICONS / "ampi.ico", ICONS / "ampi.icns")


if __name__ == "__main__":
    main()
