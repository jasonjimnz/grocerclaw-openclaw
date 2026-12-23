"""Fixtures de recibos mock (PIL) y artefactos del e2e de recibos (T12)."""
from __future__ import annotations

import os
import struct
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "receipts"
EXPECTED = {
    "mercadona_2026-12-15.png": (720, 600),
    "lidl_2026-12-16.png": (640, 444),
    "carrefour_2026-12-17.png": (840, 540),
    "alcampo_2026-12-17.png": (720, 570),
    "ahorramas_2026-12-18.png": (700, 519),
}


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()[:24]
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", data[16:24])
    return w, h


def test_mock_receipts_png_exist_with_distinct_sizes():
    sizes = set()
    for name, expected in EXPECTED.items():
        p = FIX / name
        assert p.is_file(), f"falta {p}"
        assert p.stat().st_size > 5000, f"{name}: imagen demasiado pequeña"
        size = _png_size(p)
        assert size == expected, f"{name}: {size} != {expected}"
        sizes.add(size)
    assert len(sizes) == 5, "los 5 recibos deben tener tamaños distintos"


def test_mock_receipts_metadata_totals():
    from tests.fixtures.mock_receipts import MOCK_RECEIPTS
    assert set(MOCK_RECEIPTS) == {Path(n).stem for n in EXPECTED}
    totals = {"mercadona_2026-12-15": 7.05, "lidl_2026-12-16": 8.20,
              "carrefour_2026-12-17": 9.70, "alcampo_2026-12-17": 12.50,
              "ahorramas_2026-12-18": 8.30}
    for key, (_store, lines, width, font_size) in MOCK_RECEIPTS.items():
        assert width >= 600 and font_size >= 28
        text = "\n".join(line for line, _ in lines)
        assert f"TOTAL {totals[key]:.2f} EUR" in text
