"""T22: preprocesado PIL antes del OCR (grayscale, orientación/deskew, upscale, contraste)."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from grocerclaw.services import ocr_pre
from grocerclaw.services import receipts as rec_svc


def _bars_image(width=300, height=500, bars=6) -> Image.Image:
    img = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(img)
    for i in range(bars):
        y = 40 + i * (height - 80) // bars
        draw.rectangle([30, y, width - 30, y + 14], fill=0)
        draw.rectangle([30, y + 20, width - 110, y + 26], fill=0)
    return img


def test_preprocess_lowres_noise_upscale_and_deterministic(tmp_path):
    img = _bars_image(300, 160, bars=4)
    draw = ImageDraw.Draw(img)
    for i in range(40):  # ruido sal y pimienta
        x, y = (i * 37) % 300, (i * 53) % 160
        draw.point((x, y), fill=0 if i % 2 else 255)
    src = tmp_path / "lowres.png"
    img.save(src)
    t0 = time.perf_counter()
    out1 = ocr_pre.preprocess(src)
    elapsed = time.perf_counter() - t0
    out2 = ocr_pre.preprocess(src)
    try:
        assert Path(out1).is_file() and out1 != str(src)
        assert elapsed < 3.0, f"preprocess tardó {elapsed:.2f}s (>3s)"
        with Image.open(out1) as res:
            assert res.mode == "L"
            assert res.width == 600 and res.height == 320  # upscale ×2 (ancho<1200)
        # determinista: mismos píxeles en dos ejecuciones
        h1 = hashlib.sha256(Image.open(out1).tobytes()).hexdigest()
        h2 = hashlib.sha256(Image.open(out2).tobytes()).hexdigest()
        assert h1 == h2
        # auto-contraste: usa todo el rango
        assert Image.open(out1).getextrema() == (0, 255)
    finally:
        for p in (out1, out2):
            if p and os.path.exists(p):
                os.unlink(p)


def test_preprocess_rotated_90_is_reoriented(tmp_path):
    img = _bars_image(300, 500)  # vertical (texto horizontal)
    rotated = img.rotate(90, expand=True)
    assert rotated.width > rotated.height  # 500x300
    src = tmp_path / "rot90.png"
    rotated.save(src)
    out = ocr_pre.preprocess(src)
    try:
        with Image.open(out) as res:
            assert res.height > res.width, (res.size, "debería quedar vertical")
            assert res.size == (600, 1000)  # 300x500 ×2
    finally:
        os.unlink(out)


def test_preprocess_deskews_small_rotation(tmp_path):
    img = _bars_image(320, 420)
    skewed = img.rotate(8, expand=True, fillcolor=255)
    src = tmp_path / "skew8.png"
    skewed.save(src)
    out = ocr_pre.preprocess(src)
    try:
        before = ocr_pre._score(skewed)
        with Image.open(out) as res:
            after = ocr_pre._score(res)
        assert after > before, (before, after)
    finally:
        os.unlink(out)


def test_preprocess_invalid_path(tmp_path):
    with pytest.raises(ValueError, match="no encontrada"):
        ocr_pre.preprocess(tmp_path / "no-existe.png")


def test_ocr_image_uses_preprocess_and_cleans_temp(tmp_path, monkeypatch):
    src = tmp_path / "ticket.png"
    Image.new("L", (10, 10), 255).save(src)
    pre = tmp_path / "pre.png"
    Image.new("L", (20, 20), 255).save(pre)
    calls = {}

    def fake_pre(path):
        calls["pre_arg"] = str(path)
        return str(pre)

    class Done:
        returncode = 0
        stdout = "TOTAL 5.00 EUR"
        stderr = ""

    def fake_run(cmd, capture_output=False, text=False, timeout=None):
        calls["cmd"] = cmd
        return Done()

    monkeypatch.setattr(rec_svc.ocr_pre, "preprocess", fake_pre)
    monkeypatch.setattr(rec_svc.subprocess, "run", fake_run)
    monkeypatch.setattr(rec_svc.shutil, "which", lambda name: "/usr/bin/tesseract")
    text = rec_svc.ocr_image(src)
    assert text == "TOTAL 5.00 EUR"
    assert calls["pre_arg"] == str(src)
    assert calls["cmd"][1] == str(pre)  # tesseract recibe la imagen preprocesada
    assert not pre.exists()  # temporal limpiado
