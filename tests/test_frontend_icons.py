"""Logo d'onglet NFOGen.nfo : favicon SVG, icone mobile, ICO de secours, titre."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PUBLIC = FRONTEND / "public"


def test_favicon_svg_is_logo_c() -> None:
    svg = (PUBLIC / "favicon.svg").read_text(encoding="utf-8")
    for color in ("#0e1512", "#6bc9b3", "#0f6a5e"):
        assert color in svg
    assert "#863bff" not in svg  # eclair violet par defaut de Vite


def test_apple_touch_icon_opaque() -> None:
    with Image.open(PUBLIC / "apple-touch-icon.png") as img:
        assert img.size == (180, 180)
        r, g, b, *alpha = img.convert("RGBA").getpixel((0, 0))
        assert alpha == [255]
        for got, want in zip((r, g, b), (0x0E, 0x15, 0x12)):
            assert abs(got - want) <= 2


def test_favicon_ico_sizes() -> None:
    with Image.open(PUBLIC / "favicon.ico") as img:
        assert {(16, 16), (32, 32)} <= set(img.info["sizes"])


def test_index_html_links_and_title() -> None:
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    assert "<title>NFOGen.nfo</title>" in html
    assert 'href="/favicon.svg"' in html
    assert 'rel="apple-touch-icon"' in html
    assert 'href="/favicon.ico"' in html
