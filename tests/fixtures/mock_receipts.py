"""Generador de recibos mock legibles por tesseract (PIL).

Se usa en tests (OCR real si tesseract está instalado) y para la demo F3.
Uso: python3 tests/fixtures/mock_receipts.py <out_dir>
"""
from __future__ import annotations

import sys
from pathlib import Path


def render_receipt(path: str | Path, lines: list[tuple[str, int]],
                   width: int = 720, font_size: int = 34) -> Path:
    """Renderiza un recibo simple en blanco y negro, texto grande y legible."""
    from PIL import Image, ImageDraw, ImageFont

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line_h = int(font_size * 1.6)
    height = 60 + line_h * max(1, len(lines))
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    font = None
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
    ):
        if Path(candidate).is_file():
            try:
                font = ImageFont.truetype(candidate, font_size)
                break
            except OSError:
                pass
    if font is None:
        try:
            font = ImageFont.load_default(size=font_size)
        except TypeError:
            font = ImageFont.load_default()
    y = 30
    for text, indent in lines:
        draw.text((30 + indent, y), text, fill="black", font=font)
        y += line_h
    img.save(path)
    return path


# (store, líneas, ancho, tamaño de fuente) — distintos tamaños/tiendas
MOCK_RECEIPTS = {
    "mercadona_2026-12-15": ("MERCADONA", [
        ("MERCADONA", 0),
        ("C/ Colon 12", 0),
        ("15/12/2026", 0),
        ("----------------------------", 0),
        ("TOMATE  2 kg  1.60  3.20", 0),
        ("ARROZ   1 kg  1.15  1.15", 0),
        ("LECHE   2 ud  0.95  1.90", 0),
        ("PAN     1 ud  0.80  0.80", 0),
        ("----------------------------", 0),
        ("TOTAL 7.05 EUR", 0),
    ], 720, 34),
    "lidl_2026-12-16": ("LIDL", [
        ("LIDL", 0),
        ("16/12/2026", 0),
        ("----------------------------", 0),
        ("HUEVOS  1 ud  1.90  1.90", 0),
        ("ACEITE  1 l   5.20  5.20", 0),
        ("PASTA   1 ud  1.10  1.10", 0),
        ("----------------------------", 0),
        ("TOTAL 8.20 EUR", 0),
    ], 640, 30),
    "alcampo_2026-12-17": ("ALCAMPO", [
        ("ALCAMPO", 0),
        ("17/12/2026", 0),
        ("--------------------", 0),
        ("TOMATE 2 kg 1.50 3.00", 0),
        ("PAN 1 ud 0.90 0.90", 0),
        ("LECHE 2 ud 0.95 1.90", 0),
        ("GEL 1 ud 2.50 2.50", 0),
        ("DETERGENTE 1 ud 4.20 4.20", 0),
        ("--------------------", 0),
        ("TOTAL 12.50 EUR", 0),
    ], 720, 32),
    "ahorramas_2026-12-18": ("AHORRAMAS", [
        ("AHORRAMAS", 0),
        ("18/12/2026", 0),
        ("--------------------", 0),
        ("TOMATE 2 kg 1.50 3.00", 0),
        ("PAN 1 ud 0.90 0.90", 0),
        ("LECHE 2 ud 0.95 1.90", 0),
        ("GEL 1 ud 2.50 2.50", 0),
        ("--------------------", 0),
        ("TOTAL 8.30 EUR", 0),
    ], 700, 32),
    "carrefour_2026-12-17": ("CARREFOUR", [
        ("CARREFOUR", 0),
        ("17/12/2026", 0),
        ("----------------------------", 0),
        ("YOGUR   4 ud  0.40  1.60", 0),
        ("JAMON   1 ud  4.50  4.50", 0),
        ("MANZANA 2 kg  1.80  3.60", 0),
        ("----------------------------", 0),
        ("TOTAL 9.70 EUR", 0),
    ], 840, 38),
}


def main(argv: list[str]) -> int:
    out_dir = Path(argv[1]) if len(argv) > 1 else Path("tests/fixtures/receipts")
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, (_store, lines, width, font_size) in MOCK_RECEIPTS.items():
        p = render_receipt(out_dir / f"{name}.png", lines,
                           width=width, font_size=font_size)
        print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
