"""Derive les icones raster du logo NFOGen.nfo depuis sa geometrie.

Le logo (frontend/public/favicon.svg) n'est fait que de rectangles sur une
grille 32x32 : on le redessine ici a l'identique, suréchantillonne x8 puis
reduit, plutot que de dependre d'un moteur de rendu SVG.

Usage : python scripts/build_icons.py  (a relancer si favicon.svg change)

- frontend/public/apple-touch-icon.png : 180 px, plein cadre et opaque
  (iOS arrondit lui-meme les coins et noircit la transparence).
- frontend/public/favicon.ico : 16 et 32 px, coins arrondis comme le SVG.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

PUBLIC = Path(__file__).resolve().parent.parent / "frontend" / "public"
_SUPERSAMPLE = 8

_BG = "#0e1512"
# (x, y, largeur, hauteur, couleur) sur la grille 32x32 -- meme ordre que le SVG.
_RECTS = [
    (5, 8, 4, 16, "#6bc9b3"),
    (9, 8, 8, 4, "#6bc9b3"),
    (17, 12, 4, 12, "#6bc9b3"),
    (23, 20, 4, 4, "#0f6a5e"),
    (5, 26, 22, 1.6, "#2a3b33"),
]


def render(size: int, rounded: bool = True) -> Image.Image:
    big = size * _SUPERSAMPLE
    unit = big / 32
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if rounded:
        draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=6 * unit, fill=_BG)
    else:
        draw.rectangle((0, 0, big - 1, big - 1), fill=_BG)
    for x, y, w, h, color in _RECTS:
        draw.rectangle((x * unit, y * unit, (x + w) * unit - 1, (y + h) * unit - 1), fill=color)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    render(180, rounded=False).convert("RGB").save(PUBLIC / "apple-touch-icon.png")
    render(32).save(PUBLIC / "favicon.ico", sizes=[(16, 16), (32, 32)], append_images=[render(16)])


if __name__ == "__main__":
    main()
