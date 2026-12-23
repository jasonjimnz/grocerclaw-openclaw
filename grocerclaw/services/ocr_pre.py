"""Preprocesado de imagen (PIL) antes del OCR de recibos (mejora T22).

Pasos deterministas, solo PIL + stdlib:
1. EXIF transpose + escala de grises.
2. Auto-orientación: detecta si el texto quedó a 90°/270° comparando la
   proyección horizontal de tinta (varianza por filas) y aplica deskew fino
   ±15° (búsqueda de 1 en 1°) maximizando esa misma proyección.
3. Upscale ×2 con Lanczos si el ancho es < 1200 px.
4. Auto-contraste.

``preprocess(image_path) -> tmp_path`` devuelve la ruta de un PNG temporal
(el llamador debe borrarlo). Si la imagen no existe lanza ValueError. Si PIL
no está disponible devuelve la ruta original (fallback sin preprocesado).
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

THUMB_MAX = 500
UPSCALE_BELOW = 1200
DESKEW_RANGE = 15
ORIENTATION_MARGIN = 1.2


def _score(gray_img) -> float:
    """Varianza de la proyección de tinta por filas (mayor = líneas horizontales)."""
    # tinta = píxeles oscuros (fondo blanco 255); proyección por filas con BOX (en C)
    ink = gray_img.point(lambda p: 255 if p < 180 else 0)
    w, h = ink.size
    if h <= 1:
        return 0.0
    col = ink.resize((1, h), 1)  # Image.BOX == 1
    vals = [float(v) for v in col.tobytes()]
    mean = sum(vals) / len(vals)
    return sum((v - mean) ** 2 for v in vals) / len(vals)


def _detect_angle(gray_img) -> int:
    """Ángulo total a rotar (0/90/270 + deskew ±15°) para enderezar el texto."""
    from PIL import Image

    thumb = gray_img.copy()
    thumb.thumbnail((THUMB_MAX, THUMB_MAX))
    if thumb.width < 2 or thumb.height < 2:
        return 0
    base_scores = {0: _score(thumb)}
    for base in (90, 270):
        rot = thumb.rotate(base, expand=True, fillcolor=255, resample=Image.BILINEAR)
        base_scores[base] = _score(rot)
    best_base = max(base_scores, key=base_scores.get)
    if best_base != 0 and base_scores[best_base] > base_scores[0] * ORIENTATION_MARGIN:
        base_img = thumb.rotate(best_base, expand=True, fillcolor=255,
                                resample=Image.BILINEAR)
    else:
        best_base = 0
        base_img = thumb
    best_angle = best_base
    best_score = _score(base_img)
    for delta in range(-DESKEW_RANGE, DESKEW_RANGE + 1):
        if delta == 0:
            continue
        cand = base_img.rotate(delta, expand=True, fillcolor=255,
                               resample=Image.BILINEAR)
        sc = _score(cand)
        if sc > best_score * 1.01:  # solo si mejora de forma apreciable
            best_score = sc
            best_angle = best_base + delta
    return best_angle


def preprocess(image_path: str | os.PathLike) -> str:
    """Genera un PNG temporal preprocesado para OCR y devuelve su ruta."""
    path = Path(image_path)
    if not path.is_file():
        raise ValueError(f"Imagen no encontrada: {path}")
    try:
        from PIL import Image, ImageOps
    except ImportError:  # pragma: no cover - PIL está disponible en el host
        return str(path)
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        gray = im.convert("L")
    # detección sobre una versión normalizada (rápida, determinista)
    probe = ImageOps.autocontrast(gray, cutoff=1)
    angle = _detect_angle(probe)
    out = gray
    if angle % 360 != 0:
        out = gray.rotate(angle % 360, expand=True, fillcolor=255,
                          resample=Image.BICUBIC)
    if out.width < UPSCALE_BELOW:
        out = out.resize((out.width * 2, out.height * 2), Image.LANCZOS)
    out = ImageOps.autocontrast(out, cutoff=1)
    fd, tmp_path = tempfile.mkstemp(prefix="grocerclaw_ocr_", suffix=".png")
    os.close(fd)
    out.save(tmp_path, format="PNG")
    return tmp_path
