"""Folletos de supermercado (T54): foto/PDF/manual → promos en el plan.

- Extracción con LLM local/suscripción: imagen (visión si `/models` expone
  `supports_vision`; si no, OCR tesseract spa+eng) o PDF (`pdftotext -layout`,
  cap 5 páginas). Contrato JSON validado; entradas sin precio parseable van a
  `rejected`. `--manual` no usa LLM.
- Persistencia en `flyers` + `flyer_products` (nunca el fichero; `source_ref`
  opcional se deja NULL por defecto). `action_log` `flyer_add` / `flyer_remove`
  (reversible con restore/undo).
- **Disponibilidad NO verificada**: cualquier salida que cite un precio de
  folleto incluye `FLYER_NOTE` ("promo de folleto — disponibilidad no
  verificada en tienda").
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import subprocess
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path

from . import actions, cart as cart_svc, llm_cost as llm_cost_svc
from . import llm_extract as llm_svc
from .prompting import (LANGUAGE_DIRECTIVE, PRESERVE_NAMES_DIRECTIVE,
                        language_hint, resolve_lang)
from .core import clean_name, money, one, parse_date, rows, tx
from .receipts import ocr_image as _default_ocr_image
from .stores import normalize_unit
from .suggest import normalize_product_name

FLYER_NOTE = "promo de folleto — disponibilidad no verificada en tienda"
ALLOWED_SOURCE_TYPES = ("photo", "pdf", "manual")
ALLOWED_STATUSES = ("active", "expired", "used")
MAX_PDF_PAGES = 5

SYSTEM_PROMPT = (
    "You are a supermarket flyer extractor. Return ONLY valid JSON "
    "(no markdown, no extra text) with the exact contract:\n"
    '{"flyer": {"title": string|null, "store": string|null, '
    '"valid_from": "YYYY-MM-DD"|null, "valid_until": "YYYY-MM-DD"|null}, '
    '"products": [{"product": string, "unit": string|null, '
    '"promo_price": number, "regular_price": number|null, '
    '"quantity_limit": string|null, "notes": string|null}]}\n'
    "Rules: 'promo_price' > 0 and numeric (it is the promotional price of "
    "the product, in EUR per the stated unit or per unit if no unit is "
    "given); 'regular_price' optional; 'unit' in kg/g/l/ml/ud (null if "
    "absent); do not invent products that are not in the flyer; if there is "
    "no validity date, use null; the text may contain OCR noise. "
    + PRESERVE_NAMES_DIRECTIVE + " " + LANGUAGE_DIRECTIVE
)

_UNIT_TAIL_RE = re.compile(
    r"(?i)(?:(?<=^)|(?<=[\s\d]))(?:\d+(?:[.,]\d+)?\s*)?"
    r"(kg|kgs|kilos?|g|gr|grs|gramos?|l|lt|lts|litros?|ml|cl|"
    r"ud|uds|u|unidad(?:es)?|packs?|botes?|bricks?)\s*$"
)


def _parse_price(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            f = float(value)
        except (TypeError, ValueError):
            return None
    else:
        txt = str(value).strip()
        if not txt:
            return None
        txt = txt.replace("€", "").replace("EUR", "").strip()
        # "1,99" (ES) / "1.99"; si hay ambos separadores asumimos miles.
        if "," in txt and "." in txt:
            txt = txt.replace(".", "").replace(",", ".")
        else:
            txt = txt.replace(",", ".")
        try:
            f = float(txt)
        except ValueError:
            return None
    if not (f == f) or f in (float("inf"), float("-inf")) or f <= 0:
        return None
    return money(f)


def _infer_unit(text: str, explicit_unit: str | None = None) -> str:
    """Unidad canónica T49: explícita si existe; si no, cola del nombre."""
    if explicit_unit is not None and str(explicit_unit).strip():
        return normalize_unit(str(explicit_unit))[1]
    m = _UNIT_TAIL_RE.search(str(text or "").strip())
    if m:
        return normalize_unit(m.group(1))[1]
    return "ud"


def _parse_date(value) -> str | None:
    if value is None:
        return None
    txt = str(value).strip()
    if not txt:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", txt):
        try:
            return parse_date(txt).isoformat()
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", txt)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            from datetime import date as _date
            return _date(y, mo, d).isoformat()
        except ValueError:
            return None
    return None


def _require_date(value, field: str) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    iso = _parse_date(value)
    if iso is None:
        raise ValueError(f"Fecha inválida en {field}: {value} (usa YYYY-MM-DD)")
    return iso


def _clean_opt(value) -> str | None:
    if value is None:
        return None
    txt = clean_name(str(value))
    return txt or None


def normalize_flyer_extraction(data) -> dict:
    """Valida y normaliza la extracción LLM (precios >0; unidades T49)."""
    if not isinstance(data, dict):
        raise ValueError("La extracción del folleto debe ser un objeto JSON")
    fraw = data.get("flyer") if isinstance(data.get("flyer"), dict) else {}
    praw = data.get("products")
    if not isinstance(praw, list):
        raise ValueError("La extracción del folleto debe incluir 'products' (lista)")
    flyer = {
        "title": _clean_opt(fraw.get("title")),
        "store": _clean_opt(fraw.get("store")),
        "valid_from": _parse_date(fraw.get("valid_from")),
        "valid_until": _parse_date(fraw.get("valid_until")),
    }
    products: list[dict] = []
    rejected: list[dict] = []
    for item in praw:
        if not isinstance(item, dict):
            rejected.append({"raw": item, "reason": "not_an_object"})
            continue
        product = clean_name(str(item.get("product") or ""))
        if not product:
            rejected.append({"raw": item, "reason": "missing_product"})
            continue
        promo = _parse_price(item.get("promo_price"))
        if promo is None:
            # fallback: algún LLM devuelve el precio bajo 'price'
            promo = _parse_price(item.get("price"))
        if promo is None or promo <= 0:
            rejected.append({"raw": item, "reason": "invalid_price"})
            continue
        regular = _parse_price(item.get("regular_price")) if item.get("regular_price") is not None else None
        unit = _infer_unit(product, item.get("unit"))
        products.append({
            "product": product,
            "unit": unit,
            "promo_price": promo,
            "regular_price": regular,
            "quantity_limit": _clean_opt(item.get("quantity_limit")),
            "notes": _clean_opt(item.get("notes")),
        })
    return {"flyer": flyer, "products": products,
            "rejected": rejected, "rejected_count": len(rejected)}


def parse_manual_products(entries: list[str]) -> tuple[list[dict], list[dict]]:
    """Parsea `--p "producto:precio"` (repetible) → (products, rejected)."""
    products: list[dict] = []
    rejected: list[dict] = []
    for raw in entries or []:
        text = str(raw or "").strip()
        if ":" not in text:
            rejected.append({"raw": raw, "reason": "invalid_price"})
            continue
        left, right = text.rsplit(":", 1)
        product = clean_name(left)
        if not product:
            rejected.append({"raw": raw, "reason": "missing_product"})
            continue
        promo = _parse_price(right)
        if promo is None:
            rejected.append({"raw": raw, "reason": "invalid_price"})
            continue
        products.append({
            "product": product,
            "unit": _infer_unit(product),
            "promo_price": promo,
            "regular_price": None,
            "quantity_limit": None,
            "notes": None,
        })
    return products, rejected


def detect_store_from_text(conn: sqlite3.Connection, text: str | None) -> str | None:
    """Intenta detectar una tienda conocida (tabla stores) en el texto."""
    hay = str(text or "").casefold()
    if not hay:
        return None
    for r in rows(conn.execute("SELECT name FROM stores ORDER BY id")):
        name = str(r["name"])
        if name.strip() and name.casefold() in hay:
            return name
    return None


def _resolve_store(conn: sqlite3.Connection, arg_store, llm_store,
                   text: str | None) -> str:
    for cand in (arg_store, llm_store):
        if cand is not None and clean_name(str(cand)):
            name = clean_name(str(cand))
            existing = one(conn.execute(
                "SELECT name FROM stores WHERE name = ? COLLATE NOCASE", (name,)))
            return existing["name"] if existing else name
    detected = detect_store_from_text(conn, text)
    return detected or "desconocida"


def model_vision_info(base_url: str, model: str, timeout: int = 5,
                      api_key: str | None = None) -> dict:
    """Comprueba en GET /models si el modelo declara `supports_vision`."""
    out = {"supported": False, "model_found": False, "supports_vision": None,
           "error": None}
    url = base_url.rstrip("/") + "/models"
    try:
        req = urllib.request.Request(url, headers=llm_svc.auth_headers(api_key))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        data = json.loads(body) if body.strip() else {}
        entries = data.get("data") if isinstance(data, dict) else []
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("id")) == str(model) or str(entry.get("root")) == str(model):
                out["model_found"] = True
                sv = entry.get("supports_vision")
                if isinstance(sv, bool):
                    out["supports_vision"] = sv
                    out["supported"] = sv
                else:
                    caps = entry.get("capabilities")
                    if isinstance(caps, dict) and caps.get("vision") is True:
                        out["supports_vision"] = True
                        out["supported"] = True
                    elif isinstance(caps, list) and "vision" in [str(c).lower() for c in caps]:
                        out["supports_vision"] = True
                        out["supported"] = True
                break
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return out


def _content_usage(resp) -> tuple[str, dict | None]:
    if isinstance(resp, str):
        content = resp
        usage = None
    elif isinstance(resp, dict):
        if resp.get("error"):
            raise RuntimeError(f"API error: {str(resp.get('error'))[:200]}")
        if isinstance(resp.get("content"), str):
            content = resp["content"]
        else:
            choices = resp.get("choices") or []
            if not choices:
                raise ValueError("respuesta LLM sin choices")
            choice = choices[0]
            if choice.get("finish_reason") == "length":
                raise ValueError("finish_reason=length (respuesta truncada)")
            content = (choice.get("message") or {}).get("content")
            if not content or not str(content).strip():
                raise ValueError("respuesta LLM sin content")
            content = str(content)
        usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else None
    else:
        raise ValueError("respuesta LLM inválida")
    return content, usage


def _parse_json_content(content: str) -> dict:
    txt = str(content or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z0-9_]*\s*\n?", "", txt)
        txt = re.sub(r"\n?```\s*$", "", txt).strip()
    try:
        data = json.loads(txt)
    except ValueError:
        start = txt.find("{")
        end = txt.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("el LLM no devolvió JSON válido") from None
        try:
            data = json.loads(txt[start:end + 1])
        except ValueError as exc:
            raise ValueError(f"JSON del folleto inválido: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("el JSON del folleto debe ser un objeto")
    return data


def _llm_call(messages: list[dict], base_url: str, model: str,
              timeout: int, api_key: str | None, transport=None) -> tuple[str, dict | None]:
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 2500,
        "messages": messages,
    }
    if "qwen" in str(model).lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    if transport is None:
        key = llm_svc.resolve_api_key(api_key)
        if key:
            resp = llm_svc._post_json(base_url, payload, timeout, api_key=key)
        else:
            resp = llm_svc._post_json(base_url, payload, timeout)
    else:
        resp = transport(base_url, payload, timeout)
    return _content_usage(resp)


def _flyer_user_prompt(context_note: str, today_iso: str,
                       lang: str | None = None) -> str:
    return (
        f"Today's date: {today_iso}. Extract the flyer from {context_note} "
        "and reply ONLY with the contract JSON."
        + language_hint(resolve_lang(lang))
    )


def _vision_messages(image_path: Path, today_iso: str,
                     lang: str | None = None) -> list[dict]:
    suffix = image_path.suffix.lower()
    mime = "image/jpeg" if suffix in (".jpg", ".jpeg") else "image/png"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    data_url = f"data:{mime};base64,{b64}"
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": [
            {"type": "text", "text": _flyer_user_prompt(
                "the attached image", today_iso, lang)},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]},
    ]


def _text_messages(text: str, context_note: str, today_iso: str,
                   lang: str | None = None) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            _flyer_user_prompt(f"this text ({context_note})", today_iso, lang)
            + "\n\nFLYER TEXT:\n" + text)},
    ]


def _run_cmd(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", "binary not found"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def pdf_extract_text(path: str | Path, max_pages: int = MAX_PDF_PAGES) -> dict:
    """Extrae texto de un PDF con `pdftotext -layout` por página (cap 5)."""
    binary = shutil.which("pdftotext")
    if not binary:
        raise RuntimeError(
            "pdftotext no encontrado: instala poppler-utils "
            "(`sudo apt-get install -y poppler-utils`)")
    src = str(path)
    cap = max(1, int(max_pages or MAX_PDF_PAGES))
    pages_total = None
    pdfinfo = shutil.which("pdfinfo")
    if pdfinfo:
        rc, out, _err = _run_cmd([pdfinfo, src], timeout=20)
        if rc == 0:
            m = re.search(r"^Pages:\s*(\d+)", out, re.M)
            if m:
                pages_total = int(m.group(1))
    if pages_total is not None:
        n = min(cap, pages_total)
        chunks: list[str] = []
        for page in range(1, n + 1):
            rc, out, err = _run_cmd(
                [binary, "-layout", "-f", str(page), "-l", str(page), src, "-"],
                timeout=30)
            if rc != 0:
                raise RuntimeError(f"pdftotext falló en página {page}: {err[:300]}")
            chunks.append(out)
        text = "\n".join(chunks).strip()
        processed = n
    else:
        rc, out, err = _run_cmd(
            [binary, "-layout", "-f", "1", "-l", str(cap), src, "-"], timeout=30)
        if rc != 0:
            raise RuntimeError(f"pdftotext falló: {err[:300]}")
        text = out.strip()
        processed = cap
    if not text:
        raise ValueError("PDF sin texto extraíble (¿escaneado? usa una foto)")
    return {"text": text, "pages_total": pages_total,
            "pages_processed": processed, "max_pages": cap}


def _product_dict(row: dict) -> dict:
    return {
        "id": int(row["id"]),
        "flyer_id": int(row["flyer_id"]),
        "product": row["product"],
        "unit": row["unit"] or "ud",
        "promo_price": money(row["promo_price"]),
        "regular_price": (money(row["regular_price"])
                          if row.get("regular_price") is not None else None),
        "quantity_limit": row.get("quantity_limit"),
        "notes": row.get("notes"),
        "verified_in_store": bool(row.get("verified_in_store")),
        "used_at": row.get("used_at"),
        "availability_note": FLYER_NOTE,
    }


def _flyer_dict(row: dict, products: list[dict] | None = None) -> dict:
    out = {
        "id": int(row["id"]),
        "store": row["store"],
        "source_type": row["source_type"],
        "title": row["title"],
        "added_at": row["added_at"],
        "valid_from": row.get("valid_from"),
        "valid_until": row.get("valid_until"),
        "status": row["status"],
        "source_ref": row.get("source_ref"),
        "availability_note": FLYER_NOTE,
    }
    if products is not None:
        out["products_count"] = len(products)
        out["active_products_count"] = sum(
            1 for p in products if p.get("used_at") is None)
        out["products"] = products
    return out


def _fetch_products(conn: sqlite3.Connection, flyer_id: int) -> list[dict]:
    return [_product_dict(dict(r)) for r in rows(conn.execute(
        "SELECT * FROM flyer_products WHERE flyer_id = ? ORDER BY id",
        (flyer_id,)))]


def _fetch_flyer(conn: sqlite3.Connection, flyer_id: int) -> dict | None:
    r = one(conn.execute("SELECT * FROM flyers WHERE id = ?", (flyer_id,)))
    return dict(r) if r else None


def refresh_statuses(conn: sqlite3.Connection,
                     on: str | None = None) -> dict:
    """Recalcula `status`: expired si valid_until < on; used si todo usado."""
    today_iso = parse_date(on).isoformat()
    expired = used = 0
    with tx(conn):
        cur = conn.execute(
            "UPDATE flyers SET status = 'expired' WHERE status = 'active' "
            "AND valid_until IS NOT NULL AND date(valid_until) < date(?)",
            (today_iso,))
        expired = int(cur.rowcount or 0)
        cur = conn.execute(
            "UPDATE flyers SET status = 'used' WHERE status = 'active' "
            "AND EXISTS (SELECT 1 FROM flyer_products fp WHERE fp.flyer_id = flyers.id) "
            "AND NOT EXISTS (SELECT 1 FROM flyer_products fp "
            "WHERE fp.flyer_id = flyers.id AND fp.used_at IS NULL)")
        used = int(cur.rowcount or 0)
    return {"date": today_iso, "expired": expired, "used": used}


def active_deals(conn: sqlite3.Connection, on: str | None = None) -> list[dict]:
    """Promos activas (flyer activo, producto no usado, no vencido)."""
    refresh_statuses(conn, on=on)
    today_iso = parse_date(on).isoformat()
    out = []
    for r in rows(conn.execute(
            "SELECT f.id AS flyer_id, f.title AS flyer_title, f.store, "
            "f.valid_from, f.valid_until, fp.id AS product_id, fp.product, "
            "fp.unit, fp.promo_price, fp.regular_price, fp.quantity_limit, "
            "fp.notes, fp.verified_in_store, fp.used_at "
            "FROM flyer_products fp JOIN flyers f ON f.id = fp.flyer_id "
            "WHERE f.status = 'active' AND fp.used_at IS NULL "
            "AND (f.valid_until IS NULL OR date(f.valid_until) >= date(?)) "
            "ORDER BY fp.promo_price ASC, f.id, fp.id", (today_iso,))):
        d = dict(r)
        d["promo_price"] = money(d["promo_price"])
        d["regular_price"] = (money(d["regular_price"])
                              if d.get("regular_price") is not None else None)
        d["verified_in_store"] = bool(d.get("verified_in_store"))
        d["note"] = FLYER_NOTE
        d["availability_note"] = FLYER_NOTE
        out.append(d)
    return out


def add_flyer(conn: sqlite3.Connection, source_path: str | Path | None = None,
              *, manual: bool = False, manual_products: list[str] | None = None,
              store: str | None = None, title: str | None = None,
              valid_from: str | None = None, valid_until: str | None = None,
              transport=None, vision_check=None, ocr_fn=None,
              base_url: str | None = None, model: str | None = None,
              timeout: int | None = None, api_key: str | None = None,
              on: str | None = None, max_pages: int = MAX_PDF_PAGES,
              lang: str | None = None) -> dict:
    """Añade un folleto (foto/PDF/manual) y sus promos."""
    today = parse_date(on)
    today_iso = today.isoformat()
    vf_arg = _require_date(valid_from, "valid-from")
    vu_arg = _require_date(valid_until, "valid-until")
    route = "manual"
    source_type = "manual"
    usage = None
    mdl = None
    base = None
    ocr_text = None
    vision_info = None
    pages_info = None
    rejected: list[dict] = []
    extracted_meta: dict = {}
    llm_used = False

    if manual:
        raw_products, rejected = parse_manual_products(manual_products or [])
        if not raw_products:
            raise ValueError(
                "Modo --manual requiere al menos un --p producto:precio válido")
        products_norm = {
            "flyer": {"title": None, "store": None,
                      "valid_from": None, "valid_until": None},
            "products": raw_products,
        }
    else:
        if not source_path:
            raise ValueError("Indica un archivo .jpg/.png/.pdf o usa --manual")
        path = Path(source_path)
        if not path.is_file():
            raise ValueError(f"Archivo de folleto no encontrado: {path}")
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            source_type = "pdf"
        elif suffix in (".jpg", ".jpeg", ".png"):
            source_type = "photo"
        else:
            raise ValueError(
                f"Formato no soportado: {suffix} (usa .jpg, .png o .pdf)")
        base = (base_url if base_url is not None
                else os.environ.get("GROCERCLAW_LLM_URL") or "").strip() \
            or llm_svc.DEFAULT_BASE_URL
        mdl = (model or os.environ.get("GROCERCLAW_LLM_MODEL")
               or llm_svc.DEFAULT_MODEL).strip()
        llm_timeout = int(timeout or os.environ.get("GROCERCLAW_LLM_TIMEOUT",
                                                    llm_svc.DEFAULT_TIMEOUT))
        if source_type == "pdf":
            pinfo = pdf_extract_text(path, max_pages=max_pages)
            pages_info = {"pages_total": pinfo["pages_total"],
                          "pages_processed": pinfo["pages_processed"],
                          "max_pages": pinfo["max_pages"]}
            source_text = pinfo["text"]
            route = "pdf_text"
            messages = _text_messages(source_text, "the flyer PDF", today_iso, lang)
        else:
            if vision_check is None:
                vision_info = model_vision_info(base, mdl, timeout=5,
                                                api_key=api_key)
                is_vision = bool(vision_info.get("supported"))
            elif callable(vision_check):
                vc = vision_check(base, mdl)
                vision_info = vc if isinstance(vc, dict) else {"supported": bool(vc)}
                is_vision = bool(vision_info.get("supported"))
            else:
                vision_info = {"supported": bool(vision_check)}
                is_vision = bool(vision_check)
            if is_vision:
                route = "vision"
                messages = _vision_messages(path, today_iso, lang)
            else:
                route = "ocr_tesseract"
                if ocr_fn is not None:
                    ocr_text = str(ocr_fn(str(path)) or "")
                else:
                    ocr_text = _default_ocr_image(str(path), lang="spa+eng")
                if not ocr_text.strip():
                    raise ValueError("OCR no extrajo texto de la imagen")
                source_text = ocr_text
                messages = _text_messages(source_text, "the photo OCR", today_iso, lang)
        content, usage = _llm_call(messages, base, mdl, llm_timeout,
                                   api_key, transport)
        llm_used = True
        data = _parse_json_content(content)
        norm = normalize_flyer_extraction(data)
        extracted_meta = norm["flyer"]
        rejected = norm["rejected"]
        products_norm = {"products": norm["products"]}
        text_for_store = (ocr_text if source_type == "photo" and ocr_text
                          else (pinfo["text"] if source_type == "pdf" else None))

    # metadatos finales
    resolved_store = _resolve_store(conn, store, extracted_meta.get("store"),
                                    text_for_store if not manual else None)
    resolved_title = (_clean_opt(title) or extracted_meta.get("title")
                      or f"Folleto {resolved_store}")
    resolved_from = vf_arg or extracted_meta.get("valid_from")
    resolved_until = (vu_arg or extracted_meta.get("valid_until")
                      or (today + timedelta(days=7)).isoformat())
    # validar fechas de extracción (si venían mal, fallback ya aplicado)
    resolved_from = _parse_date(resolved_from)
    resolved_until = _parse_date(resolved_until) or (today + timedelta(days=7)).isoformat()
    products = [dict(p) for p in products_norm["products"]]
    for p in products:
        p["unit"] = normalize_unit(p.get("unit") or "ud")[1]
        p["availability_note"] = FLYER_NOTE

    tokens_in = tokens_out = None
    cost_usd = None
    if usage is not None:
        tokens_in, tokens_out = llm_cost_svc.tokens_from_usage(usage)
        if tokens_in is not None or tokens_out is not None:
            cost_usd = llm_cost_svc.estimate_cost(tokens_in, tokens_out, conn=conn)

    with tx(conn):
        cur = conn.execute(
            "INSERT INTO flyers(store, source_type, title, valid_from, "
            "valid_until, status, source_ref) VALUES (?, ?, ?, ?, ?, 'active', NULL)",
            (resolved_store, source_type, resolved_title, resolved_from,
             resolved_until))
        flyer_id = int(cur.lastrowid)
        for p in products:
            pc = conn.execute(
                "INSERT INTO flyer_products(flyer_id, product, unit, promo_price, "
                "regular_price, quantity_limit, notes, verified_in_store) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                (flyer_id, p["product"], p["unit"], p["promo_price"],
                 p.get("regular_price"), p.get("quantity_limit"),
                 p.get("notes")))
            p["id"] = int(pc.lastrowid)
            p["flyer_id"] = flyer_id
            p["verified_in_store"] = False
            p["used_at"] = None
        flyer_row = _fetch_flyer(conn, flyer_id)
        assert flyer_row is not None
        flyer_dict = _flyer_dict(flyer_row, products)
        payload = {"flyer": {k: flyer_dict[k] for k in (
            "id", "store", "source_type", "title", "added_at", "valid_from",
            "valid_until", "status", "source_ref", "availability_note")},
            "products": products, "rejected": rejected,
            "route": route, "model": mdl}
        lid = actions.record(conn, "flyer_add", payload,
                             tokens_in=tokens_in, tokens_out=tokens_out,
                             cost_usd=cost_usd)
    extraction = {
        "route": route,
        "source": "llm" if llm_used else "manual",
        "model": mdl if llm_used else None,
        "base_url": base if llm_used else None,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": cost_usd,
        "action_log_id": lid,
        "vision_check": vision_info,
        "pages": pages_info,
        "ocr_chars": len(ocr_text) if ocr_text else None,
    }
    return {
        "flyer": flyer_dict,
        "products": products,
        "rejected": rejected,
        "rejected_count": len(rejected),
        "availability_note": FLYER_NOTE,
        "extraction": extraction,
    }


def list_flyers(conn: sqlite3.Connection, on: str | None = None) -> dict:
    today_iso = parse_date(on).isoformat()
    refresh_statuses(conn, on=today_iso)
    out = []
    for r in rows(conn.execute("SELECT * FROM flyers ORDER BY id")):
        products = _fetch_products(conn, int(r["id"]))
        active = [p for p in products
                  if p.get("used_at") is None and r["status"] == "active"]
        for p in active:
            p["availability_note"] = FLYER_NOTE
        flyer = _flyer_dict(dict(r))
        flyer["products_count"] = len(products)
        flyer["active_promos_count"] = len(active)
        flyer["active_promos"] = active
        out.append(flyer)
    return {"date": today_iso, "flyers": out, "count": len(out),
            "availability_note": FLYER_NOTE}


def show_flyer(conn: sqlite3.Connection, flyer_id: int,
               on: str | None = None) -> dict:
    refresh_statuses(conn, on=on)
    r = _fetch_flyer(conn, int(flyer_id))
    if not r:
        raise ValueError(f"Folleto no encontrado: {flyer_id}")
    products = _fetch_products(conn, int(flyer_id))
    flyer = _flyer_dict(r, products)
    return {"flyer": flyer, "products": products,
            "availability_note": FLYER_NOTE}


def use_flyer(conn: sqlite3.Connection, flyer_id: int, product: str, *,
              add_to_cart: bool = False, qty: float = 1.0,
              on: str | None = None) -> dict:
    refresh_statuses(conn, on=on)
    r = _fetch_flyer(conn, int(flyer_id))
    if not r:
        raise ValueError(f"Folleto no encontrado: {flyer_id}")
    products = _fetch_products(conn, int(flyer_id))
    key = normalize_product_name(product)
    matches = [p for p in products if normalize_product_name(p["product"]) == key]
    if not matches:
        raise ValueError(
            f"Producto '{product}' no encontrado en el folleto {flyer_id}")
    target = matches[0]
    was_used = target["used_at"] is not None
    with tx(conn):
        if not was_used:
            conn.execute(
                "UPDATE flyer_products SET verified_in_store = 1, "
                "used_at = datetime('now', 'localtime') WHERE id = ?",
                (target["id"],))
        else:
            conn.execute(
                "UPDATE flyer_products SET verified_in_store = 1 WHERE id = ?",
                (target["id"],))
    refresh_statuses(conn, on=on)
    target = next(p for p in _fetch_products(conn, int(flyer_id))
                  if p["id"] == target["id"])
    added = False
    cart_item = None
    if add_to_cart and not was_used:
        cart_item = cart_svc.add_item(
            conn, target["product"], quantity=qty, unit=target["unit"],
            price=target["promo_price"], store=r["store"] or None,
            purpose="folleto")
        added = True
    refreshed = _fetch_flyer(conn, int(flyer_id))
    assert refreshed is not None
    products = _fetch_products(conn, int(flyer_id))
    flyer = _flyer_dict(refreshed, products)
    return {
        "flyer": flyer,
        "product": target,
        "verified_in_store": True,
        "used_at": target["used_at"],
        "already_used": was_used,
        "added_to_cart": added,
        "cart_item": cart_item,
        "availability_note": FLYER_NOTE,
        "note": FLYER_NOTE,
    }


def remove_flyer(conn: sqlite3.Connection, flyer_id: int) -> dict:
    r = _fetch_flyer(conn, int(flyer_id))
    if not r:
        raise ValueError(f"Folleto no encontrado: {flyer_id}")
    products = _fetch_products(conn, int(flyer_id))
    snapshot = _flyer_dict(r, products)
    with tx(conn):
        conn.execute("DELETE FROM flyer_products WHERE flyer_id = ?", (flyer_id,))
        conn.execute("DELETE FROM flyers WHERE id = ?", (flyer_id,))
        lid = actions.record(conn, "flyer_remove", {
            "flyer": {k: snapshot[k] for k in (
                "id", "store", "source_type", "title", "added_at",
                "valid_from", "valid_until", "status", "source_ref")},
            "products": products,
        })
    return {"removed": True, "flyer": snapshot, "products": products,
            "availability_note": FLYER_NOTE, "action_log_id": lid}


def restore_flyer(conn: sqlite3.Connection, flyer_id: int,
                  on: str | None = None) -> dict:
    """Restaura el último folleto eliminado con ese id (vía action_log)."""
    fid = int(flyer_id)

    def _match(payload: dict) -> bool:
        try:
            return int((payload.get("flyer") or {}).get("id")) == fid
        except (TypeError, ValueError):
            return False

    log = actions.latest(conn, "flyer_remove", match=_match)
    if not log:
        raise ValueError(f"No hay folleto eliminado para restaurar: {flyer_id}")
    snap = log["payload"]
    f = snap.get("flyer") or {}
    products = snap.get("products") or []
    if _fetch_flyer(conn, fid) is not None:
        raise ValueError(f"El folleto {flyer_id} ya existe")
    with tx(conn):
        conn.execute(
            "INSERT INTO flyers(id, store, source_type, title, added_at, "
            "valid_from, valid_until, status, source_ref) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (fid, f.get("store"), f.get("source_type") or "manual",
             f.get("title"), f.get("added_at"), f.get("valid_from"),
             f.get("valid_until"), f.get("status") or "active",
             f.get("source_ref")))
        for p in products:
            conn.execute(
                "INSERT INTO flyer_products(id, flyer_id, product, unit, "
                "promo_price, regular_price, quantity_limit, notes, "
                "verified_in_store, used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (p.get("id"), fid, p.get("product"), p.get("unit") or "ud",
                 p.get("promo_price"), p.get("regular_price"),
                 p.get("quantity_limit"), p.get("notes"),
                 1 if p.get("verified_in_store") else 0, p.get("used_at")))
        actions.mark_undone(conn, log["id"])
        actions.record(conn, "flyer_restore", {"flyer_id": fid,
                                               "action_log_id": log["id"]})
    return show_flyer(conn, fid, on=on)
