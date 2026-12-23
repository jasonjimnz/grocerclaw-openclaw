"""Extracción de recibos con structured output (json_schema) + fallback heurístico.

T23: el paso LLM de extracción de items usa el vLLM local (OpenAI-compatible)
con ``response_format: {"type": "json_schema", ...}`` (decodificación guiada:
el proveedor garantiza JSON válido conforme al schema). Schema:
``{store, date, currency, total, items[{product, qty, unit, price, category}]}``.

Fallback por diseño (el demo no depende de una feature del proveedor): si la
API falla, responde sin ``response_format``/sin ``content``, devuelve JSON
inválido o no pasa la validación estricta de schema, se usa un parser
heurístico sobre el texto OCR y se marca ``source="fallback_heuristic"``.

Solo stdlib (``urllib``) y llama al endpoint configurado (vLLM local por LAN
sin auth, o cualquier endpoint OpenAI-compatible con suscripción vía
`GROCERCLAW_LLM_API_KEY` / `--api-key` → `Authorization: Bearer`).
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import llm_cost as llm_cost_svc
from .prompting import PRESERVE_NAMES_DIRECTIVE
from .core import clean_name, money, qty
from .receipts import declared_total_from_text, parse_purchase_date

DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
DEFAULT_MODEL = "nvidia/Qwen3.8-27B-NVFP4"
DEFAULT_TIMEOUT = 120

SAMPLE_RECEIPT_TEXT = (
    "MERCADONA\n15/12/2026\n"
    "LECHE SEMIDESN 1L 0,95\n"
    "PAN 1,20\n"
    "TOTAL 2,15 EUR\n"
)


def mask_api_key(key: str | None) -> str | None:
    """Máscara segura para evidencia/logs: `sk-XXXX…(25 chars)` (nunca la key)."""
    if not key:
        return None
    text = str(key)
    n = len(text)
    if n <= 4:
        return f"…({n} chars)"
    prefix = text[:7] if n > 7 else text[:2]
    return f"{prefix}…({n} chars)"


def resolve_api_key(api_key: str | None = None) -> str | None:
    """Key por arg > env GROCERCLAW_LLM_API_KEY (cadena vacía = sin key)."""
    raw = api_key if api_key is not None else os.environ.get("GROCERCLAW_LLM_API_KEY")
    raw = (raw or "").strip()
    return raw or None


def auth_headers(api_key: str | None = None, json_body: bool = False) -> dict:
    """Headers HTTP: Content-Type/Accept + Authorization Bearer si hay key."""
    headers = {"Accept": "application/json"}
    if json_body:
        headers["Content-Type"] = "application/json"
    key = resolve_api_key(api_key)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers

RECEIPT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "store": {"type": ["string", "null"]},
        "date": {"type": ["string", "null"]},
        "currency": {"type": "string"},
        "total": {"type": "number"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "product": {"type": "string"},
                    "qty": {"type": "number"},
                    "unit": {"type": "string"},
                    "price": {"type": "number"},
                    "size": {"type": ["number", "null"]},
                    "category": {"type": ["string", "null"]},
                },
                "required": ["product", "qty", "unit", "price", "category"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["store", "date", "currency", "total", "items"],
    "additionalProperties": False,
}

REQUIRED_KEYS = {"store", "date", "currency", "total", "items"}
REQUIRED_ITEM_KEYS = {"product", "qty", "unit", "price", "category"}
ITEM_KEYS = REQUIRED_ITEM_KEYS | {"size"}  # size opcional (T34, default 1)

SYSTEM_PROMPT = (
    "You are a purchase receipt extractor. Return ONLY the JSON conforming to "
    "the given schema. Rules: 'price' is the unit price (EUR/kg, EUR/ud...); "
    "'total' is the total amount paid on the receipt; 'date' in YYYY-MM-DD "
    "format or null if absent; 'currency' ISO code (EUR); 'category' per item "
    "(alimentacion, higiene, hogar, ocio, bebida, salud...). 'unit' is the unit "
    "(kg/g/l/ml/ud); 'size' is the package size in that unit when the line "
    "shows a format (e.g. 'ACEITE 500 ML 1,90' -> unit 'ml', size 500; "
    "'1 L' -> unit 'l', size 1; '6 ud' -> unit 'ud', size 6), default 1. "
    "Do not invent items. " + PRESERVE_NAMES_DIRECTIVE
)

_CLI_RE = re.compile(
    r"^(?P<product>[^\d]{2,}?)\s+(?P<qty>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>kg|g|l|ml|uds?|ud|u)\s+"
    r"(?P<price>\d+[.,]\d{2})\s*€?\s*(?P<total>\d+[.,]\d{2})?",
    re.IGNORECASE,
)
_SIMPLE_RE = re.compile(
    r"^(?P<product>[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9 .,/%-]{2,}?)\s+"
    r"(?P<price>\d+[.,]\d{2})\s*€?$"
)
_SKIP_RE = re.compile(
    r"^(total|subtotal|iva|base|tarjeta|efectivo|cambio|descuento|desc\.?|promo|"
    r"oferta|cup[oó]n|tel[eé]fono|ll[aá]manos|nif|cif|factura|n[ºo]\b|caja|"
    r"empleado|fecha|hora|importe|entregado|devoluci[oó]n|gracias|contacta|"
    r"escr[ií]benos|atenci[oó]n|whatsapp|www\.|http)", re.IGNORECASE)
_HAS_LETTERS = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]")


def _to_float(value, default: float | None = None) -> float | None:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError:
            return default
    return default


def normalize_extraction(data, strict_keys: bool = True) -> tuple[dict, list[str]]:
    """Normaliza y valida la extracción contra el schema.

    Devuelve ``(extraction_normalizada, errores)``; si ``errores`` no está
    vacío, el objeto NO es conforme al schema.
    """
    errors: list[str] = []
    if not isinstance(data, dict):
        return {"store": None, "date": None, "currency": "EUR", "total": 0.0,
                "items": []}, ["extraction debe ser un objeto JSON"]

    if strict_keys:
        missing = REQUIRED_KEYS - set(data.keys())
        extra = set(data.keys()) - REQUIRED_KEYS
        if missing:
            errors.append(f"faltan claves: {sorted(missing)}")
        if extra:
            errors.append(f"claves extra: {sorted(extra)}")

    store = data.get("store")
    if store is not None and not isinstance(store, str):
        errors.append("store debe ser string o null")
        store = None
    store = clean_name(store) if store else None

    raw_date = data.get("date")
    date_val = None
    if raw_date is not None:
        if not isinstance(raw_date, str):
            errors.append("date debe ser string o null")
        elif raw_date.strip() == "":
            date_val = None
        else:
            txt = raw_date.strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", txt):
                date_val = txt
            else:
                parsed = parse_purchase_date(txt)
                if parsed:
                    date_val = parsed
                else:
                    errors.append(f"date inválida: {raw_date!r}")

    currency = data.get("currency")
    if currency is None:
        currency = "EUR"
    elif not isinstance(currency, str):
        errors.append("currency debe ser string")
        currency = "EUR"
    currency = clean_name(currency).upper() or "EUR"

    raw_total = data.get("total")
    total = _to_float(raw_total)
    if total is None:
        errors.append("total debe ser número")
        total = 0.0
    if total < 0:
        errors.append("total no puede ser negativo")
    total = money(total)

    raw_items = data.get("items")
    items_out: list[dict] = []
    if not isinstance(raw_items, list):
        errors.append("items debe ser una lista")
        raw_items = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            errors.append(f"item {idx}: debe ser objeto")
            continue
        if strict_keys:
            missing = REQUIRED_ITEM_KEYS - set(item.keys())
            extra = set(item.keys()) - ITEM_KEYS
            if missing:
                errors.append(f"item {idx}: faltan claves {sorted(missing)}")
            if extra:
                errors.append(f"item {idx}: claves extra {sorted(extra)}")
        product = item.get("product")
        if not isinstance(product, str) or not product.strip():
            errors.append(f"item {idx}: product inválido")
            continue
        quantity = _to_float(item.get("qty", item.get("quantity")))
        if quantity is None or quantity <= 0:
            errors.append(f"item {idx}: qty inválido")
            continue
        unit = item.get("unit")
        if not isinstance(unit, str) or not unit.strip():
            errors.append(f"item {idx}: unit inválido")
            continue
        price = _to_float(item.get("price"))
        if price is None or price < 0:
            errors.append(f"item {idx}: price inválido")
            continue
        raw_size = item.get("size")
        if raw_size is None:
            size_value = 1.0
        else:
            size_value = _to_float(raw_size)
            if size_value is None or size_value <= 0:
                errors.append(f"item {idx}: size inválido")
                continue
        category = item.get("category")
        if category is not None and not isinstance(category, str):
            errors.append(f"item {idx}: category inválida")
            category = None
        category = clean_name(category).lower() if isinstance(category, str) else None
        # T28: si el LLM no trae categoría (None/""), se deja None para que
        # receipt apply la autocomplete con categorize()
        items_out.append({
            "product": clean_name(product),
            "qty": qty(quantity),
            "unit": clean_name(unit).lower(),
            "price": money(price),
            "size": size_value,
            "category": category or None,
        })
    return {
        "store": store,
        "date": date_val,
        "currency": currency,
        "total": total,
        "items": items_out,
    }, errors


def validate_extraction(data) -> list[str]:
    """Validador estricto: devuelve lista de errores (vacía = válido)."""
    _, errors = normalize_extraction(data, strict_keys=True)
    return errors


def _heuristic_extract(ocr_text: str) -> dict:
    """Fallback sin LLM: parser heurístico sobre el texto OCR."""
    lines = [ln.strip() for ln in (ocr_text or "").splitlines() if ln.strip()]
    store = None
    for ln in lines[:6]:
        if (_HAS_LETTERS.search(ln) and not re.search(r"\d+[.,]\d{2}", ln)
                and not re.search(r"\b\d{1,2}/\d{1,2}/\d{4}\b", ln)
                and not _SKIP_RE.match(ln)):
            candidate = re.sub(r"[-–—_]{3,}", "", ln).strip()
            if candidate and _HAS_LETTERS.search(candidate):
                store = clean_name(candidate[:60])
                break
    date_val = parse_purchase_date(ocr_text)
    items: list[dict] = []
    for ln in lines:
        if _SKIP_RE.match(ln):
            continue
        m = _CLI_RE.match(ln)
        if m:
            items.append({
                "product": clean_name(m.group("product")),
                "qty": qty(float(m.group("qty").replace(",", "."))),
                "unit": m.group("unit").lower(),
                "price": money(float(m.group("price").replace(",", "."))),
                "size": 1.0,
                "category": None,
            })
            continue
        m = _SIMPLE_RE.match(ln)
        if m:
            product = clean_name(m.group("product"))
            if product and _HAS_LETTERS.search(product) and not _SKIP_RE.match(product):
                items.append({
                    "product": product, "qty": 1.0, "unit": "ud",
                    "price": money(float(m.group("price").replace(",", "."))),
                    "size": 1.0, "category": None,
                })
    total = declared_total_from_text(ocr_text)
    if total is None:
        total = money(sum(i["qty"] * i["price"] for i in items))
    currency = "EUR"
    return {
        "store": store,
        "date": date_val,
        "currency": currency,
        "total": money(total),
        "items": items,
    }


def _extract_user_text(ocr_text: str, prompt: str, lang: str | None = None) -> str:
    """Extraction user message: language-independent (data is never translated).

    `lang` is accepted for API symmetry with the other services, but the prompt
    stays identical so ES and EN runs return byte-identical extraction JSON.
    """
    return f"{prompt}\n\n{ocr_text}"


def _json_schema_response_format() -> dict:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "receipt_extract",
            "strict": True,
            "schema": RECEIPT_SCHEMA,
        },
    }


def build_request_payload(ocr_text: str, model: str, max_tokens: int = 2000,
                          lang: str | None = None) -> dict:
    """Payload OpenAI-compatible con response_format json_schema (strict)."""
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _extract_user_text(
                ocr_text, "Receipt OCR text:", lang)},
        ],
        "response_format": _json_schema_response_format(),
    }
    # Qwen3.8 piensa por defecto; desactivamos el razonamiento para que el
    # JSON guiado salga directo y rápido (solo Qwen/vLLM lo entiende; no se
    # envía a otros proveedores OpenAI-compatible que podrían rechazarlo).
    if "qwen" in str(model).lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    return payload


def build_text_request_payload(ocr_text: str, model: str,
                               max_tokens: int = 2000,
                               lang: str | None = None) -> dict:
    """Payload de fallback JSON-texto (sin response_format ni params vLLM)."""
    return {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _extract_user_text(
                ocr_text,
                "Extract the receipt data and return ONLY valid JSON (no "
                "markdown) matching the requested schema.", lang)},
        ],
    }


# --------------------------------------------------------------------------- #
# F6: visión (routing vision-first — usuario 2026-12-23: si el LLM declara
# vision se usa la imagen directamente ANTES que OCR; si no, OCR tesseract).
# Patrón idéntico al de flyers (model_vision_info + bloques de mensaje de visión).
# --------------------------------------------------------------------------- #

VISION_USER_TEXT = (
    "Receipt photo: extract the store, date, currency, paid total and every "
    "line item with product, qty, unit, price and category. Read the prices "
    "exactly as printed; never invent a product or a price."
)


def _image_data_url(image_path: str | Path) -> str:
    p = Path(image_path)
    suffix = p.suffix.lower()
    mime = "image/jpeg" if suffix in (".jpg", ".jpeg") else "image/png"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_vision_request_payload(image_path: str | Path, model: str,
                                 max_tokens: int = 2000,
                                 lang: str | None = None) -> dict:
    """F6: payload visión — la propia foto del recibo (base64) en vez de
    texto OCR. Mismo prompt de sistema + mismo json_schema estricto que el
    camino OCR; se usa cuando el modelo declara ``supports_vision`` (vLLM /models)."""
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": VISION_USER_TEXT},
                {"type": "image_url",
                 "image_url": {"url": _image_data_url(image_path)}},
            ]},
        ],
        "response_format": _json_schema_response_format(),
    }
    if "qwen" in str(model).lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    return payload


def build_vision_text_request_payload(image_path: str | Path, model: str,
                                      max_tokens: int = 2000,
                                      lang: str | None = None) -> dict:
    """F6: fallback visión sin response_format (JSON en el texto)."""
    return {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "text",
                 "text": VISION_USER_TEXT + " Return ONLY valid JSON (no "
                                             "markdown)."},
                {"type": "image_url",
                 "image_url": {"url": _image_data_url(image_path)}},
            ]},
        ],
    }


def _post_json(url: str, payload: dict, timeout: int,
               api_key: str | None = None) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url.rstrip("/") + "/chat/completions", data=data,
        headers=auth_headers(api_key, json_body=True), method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_models(base_url: str, timeout: int = 5,
               api_key: str | None = None) -> dict:
    """GET {base}/models con Bearer opcional; nunca devuelve la key."""
    url = base_url.rstrip("/") + "/models"
    result = {"ok": False, "status_code": None, "models": [], "error": None}
    req = urllib.request.Request(url, headers=auth_headers(api_key))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            result["status_code"] = getattr(resp, "status", resp.getcode())
            body = resp.read().decode("utf-8", errors="replace")
        data = json.loads(body) if body.strip() else {}
        models = []
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            models = [str(m.get("id")) for m in data["data"]
                      if isinstance(m, dict) and m.get("id")]
        result["models"] = models
        result["ok"] = result["status_code"] == 200
        if not result["ok"]:
            result["error"] = f"HTTP {result['status_code']}"
    except urllib.error.HTTPError as exc:
        result["status_code"] = exc.code
        result["error"] = f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def _tokens_from_usage(usage) -> dict | None:
    if not isinstance(usage, dict):
        return None
    out = {}
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if isinstance(usage.get(k), (int, float)):
            out[k] = int(usage[k])
    return out or None


def llm_test(sample: bool = False, base_url: str | None = None,
             model: str | None = None, api_key: str | None = None,
             timeout: int | None = None, db_path: str | None = None) -> dict:
    """`grocerclaw llm test [--sample]`: diagnóstico de endpoint/modelo/key.

    Verdicts: ok / auth_failed / unreachable / model_missing / no_key.
    Nunca devuelve ni loguea la key (solo `auth.api_key_masked`).
    """
    base = (base_url if base_url is not None
            else os.environ.get("GROCERCLAW_LLM_URL") or "").strip()
    model = (model or os.environ.get("GROCERCLAW_LLM_MODEL") or DEFAULT_MODEL).strip()
    key = resolve_api_key(api_key)
    auth = {"mode": "bearer" if key else "none", "api_key_masked": mask_api_key(key)}
    started = time.time()
    out = {"verdict": "ok", "base_url": base or None, "model": model,
           "auth": auth, "models_count": 0, "model_present": False,
           "models_sample": [], "sample": None, "latency_ms": 0,
           "action": None}
    if not base:
        out["verdict"] = "no_key"
        out["action"] = (
            "export GROCERCLAW_LLM_URL=<url> (p. ej. http://127.0.0.1:8000/v1 o "
            "https://api.nan.builders/v1) y GROCERCLAW_LLM_API_KEY=<key> si el "
            "endpoint usa suscripción")
        out["latency_ms"] = round((time.time() - started) * 1000)
        return out
    mres = get_models(base, timeout=5, api_key=key)
    if not mres["ok"]:
        code = mres.get("status_code")
        if code in (401, 403):
            if key:
                out["verdict"] = "auth_failed"
                out["action"] = ("la key fue rechazada por el endpoint: revisa "
                                 "GROCERCLAW_LLM_API_KEY")
            else:
                out["verdict"] = "no_key"
                out["action"] = ("export GROCERCLAW_LLM_API_KEY=<key> "
                                 "(el endpoint requiere Authorization: Bearer)")
        else:
            out["verdict"] = "unreachable"
            out["action"] = (f"revisa GROCERCLAW_LLM_URL ({base}) y que el "
                             f"endpoint responda: {mres.get('error')}")
        out["error"] = mres.get("error")
        out["latency_ms"] = round((time.time() - started) * 1000)
        return out
    models = mres["models"]
    out["models_count"] = len(models)
    out["models_sample"] = models[:10]
    out["model_present"] = model in models
    if model not in models:
        out["verdict"] = "model_missing"
        avail = ", ".join(models[:5]) if models else "(ninguno)"
        out["action"] = (f"export GROCERCLAW_LLM_MODEL=<uno de: {avail}> "
                         f"(pedido: {model})")
        out["latency_ms"] = round((time.time() - started) * 1000)
        return out
    if sample:
        st = time.time()
        res = extract_receipt_text(
            SAMPLE_RECEIPT_TEXT, base_url=base, model=model,
            timeout=timeout or int(os.environ.get("GROCERCLAW_LLM_TIMEOUT", "60")),
            api_key=key, text_fallback=True)
        ext = res.get("extraction") or {}
        out["sample"] = {
            "source": res.get("source"),
            "schema_valid": res.get("schema_valid"),
            "items_count": len(ext.get("items") or []),
            "items": [i.get("product") for i in ext.get("items") or []],
            "total": ext.get("total"),
            "store": ext.get("store"),
            "latency_ms": round((time.time() - st) * 1000),
            "tokens": _tokens_from_usage(res.get("usage")),
            "fallback_reason": res.get("fallback_reason"),
        }
        # T53: coste estimado de la muestra si hay precios configurados
        price_cfg = llm_cost_svc.resolve_prices(db_path=db_path)
        if price_cfg["configured"]:
            toks = out["sample"].get("tokens") or {}
            ti = toks.get("prompt_tokens", toks.get("input_tokens"))
            to = toks.get("completion_tokens", toks.get("output_tokens"))
            if ti is not None or to is not None:
                out["estimated_cost_sample"] = llm_cost_svc.estimate_cost(
                    ti, to, price_in=price_cfg["price_in_per_1m"],
                    price_out=price_cfg["price_out_per_1m"])
            else:
                out["estimated_cost_sample"] = None
            out["estimated_cost_currency"] = price_cfg["currency"]
        if res.get("source") not in ("llm_json_schema", "llm_json_text"):
            reason = res.get("fallback_reason") or ""
            if "401" in reason or "403" in reason:
                if key:
                    out["verdict"] = "auth_failed"
                    out["action"] = ("la key fue rechazada al extraer: revisa "
                                     "GROCERCLAW_LLM_API_KEY")
                else:
                    out["verdict"] = "no_key"
                    out["action"] = ("export GROCERCLAW_LLM_API_KEY=<key> "
                                     "(el endpoint requiere Authorization: Bearer)")
            else:
                out["verdict"] = "unreachable"
                out["action"] = f"la extracción de muestra falló: {reason[:180]}"
    out["latency_ms"] = round((time.time() - started) * 1000)
    return out


def extract_receipt_text(ocr_text: str, *, base_url: str | None = None,
                         model: str | None = None, timeout: int | None = None,
                         transport=None, use_llm: bool = True,
                         max_tokens: int = 2000, api_key: str | None = None,
                         text_fallback: bool = False,
                         lang: str | None = None) -> dict:
    """Extrae {store,date,currency,total,items[]} del OCR con LLM json_schema.

    Devuelve ``{source, schema_valid, model, extraction, errors, ...}``.
    ``source`` = ``llm_json_schema`` (respuesta guiada validada),
    ``llm_json_text`` (fallback JSON-texto sin response_format si
    ``text_fallback=True``) o ``fallback_heuristic`` (si la API falla / no
    soporta structured output / devuelve JSON inválido o no conforme).
    La API key (arg o env GROCERCLAW_LLM_API_KEY) solo se envía como
    ``Authorization: Bearer`` y nunca se incluye en el resultado/errores.
    """
    if not (ocr_text or "").strip():
        raise ValueError("El recibo no tiene texto OCR para extraer")
    base_url = base_url or os.environ.get("GROCERCLAW_LLM_URL", DEFAULT_BASE_URL)
    model = model or os.environ.get("GROCERCLAW_LLM_MODEL", DEFAULT_MODEL)
    timeout = int(timeout or os.environ.get("GROCERCLAW_LLM_TIMEOUT", DEFAULT_TIMEOUT))
    structured_enabled = str(os.environ.get("GROCERCLAW_LLM_STRUCTURED", "1")).lower() not in (
        "0", "false", "no", "off")
    key = resolve_api_key(api_key)
    if transport is None:
        def transport(url, payload, t):
            if key:
                return _post_json(url, payload, t, api_key=key)
            return _post_json(url, payload, t)

    def _heuristic(reason: str | None) -> dict:
        extraction, errors = normalize_extraction(
            _heuristic_extract(ocr_text), strict_keys=True)
        return {"source": "fallback_heuristic", "schema_valid": not errors,
                "model": None, "extraction": extraction, "errors": errors,
                "fallback_reason": reason, "usage": None,
                "extraction_path": "ocr_llm"}

    def _attempt(payload: dict) -> dict:
        resp = transport(base_url, payload, timeout)
        if not isinstance(resp, dict):
            raise ValueError("respuesta no es un objeto JSON")
        if resp.get("error"):
            raise RuntimeError(f"API error: {str(resp.get('error'))[:200]}")
        choices = resp.get("choices") or []
        if not choices:
            raise ValueError("respuesta sin choices")
        choice = choices[0]
        message = choice.get("message") or {}
        content = message.get("content")
        if choice.get("finish_reason") == "length":
            raise ValueError("finish_reason=length (respuesta truncada)")
        if not content or not str(content).strip():
            raise ValueError("respuesta sin content")
        data = json.loads(content)
        extraction, errors = normalize_extraction(data, strict_keys=True)
        if errors:
            raise ValueError("schema inválido: " + "; ".join(errors[:5]))
        return {"extraction": extraction, "resp": resp}

    if use_llm and structured_enabled:
        try:
            payload = build_request_payload(
                ocr_text, model, max_tokens=max_tokens, lang=lang)
            got = _attempt(payload)
            return {"source": "llm_json_schema", "schema_valid": True,
                    "model": model, "extraction": got["extraction"],
                    "errors": [], "fallback_reason": None,
                    "usage": got["resp"].get("usage"),
                    "extraction_path": "ocr_llm"}
        except Exception as exc:  # fallback por diseño
            structured_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            if text_fallback:
                try:
                    payload = build_text_request_payload(ocr_text, model,
                                                         max_tokens=max_tokens)
                    got = _attempt(payload)
                    return {"source": "llm_json_text", "schema_valid": True,
                            "model": model, "extraction": got["extraction"],
                            "errors": [], "fallback_reason": None,
                            "usage": got["resp"].get("usage"),
                            "extraction_path": "ocr_llm"}
                except Exception as exc2:
                    err2 = f"{type(exc2).__name__}: {str(exc2)[:200]}"
                    return _heuristic(f"{structured_error} | json_text: {err2}")
            return _heuristic(structured_error)

    return _heuristic("LLM desactivado (use_llm=False / GROCERCLAW_LLM_STRUCTURED=0)")


def extract_receipt_image(image_path: str | Path, *, base_url: str | None = None,
                          model: str | None = None, timeout: int | None = None,
                          transport=None, use_llm: bool = True,
                          max_tokens: int = 2000, api_key: str | None = None,
                          text_fallback: bool = False,
                          lang: str | None = None) -> dict:
    """F6: extracción LLM DIRECTA de la imagen del recibo (modelo con visión).

    Espejo de ``extract_receipt_text`` enviando la foto (base64) en vez del
    texto OCR. Sin fallback heurístico (no hay texto): si la API/JSON falla
    se lanza ``ValueError`` para que el llamador caiga al camino OCR
    (``receipts.batch_receipt`` lo gestiona). ``source`` =
    ``llm_vision_json_schema`` / ``llm_vision_json_text``.
    """
    p = Path(image_path)
    if not p.is_file():
        raise ValueError(f"Imagen no encontrada: {image_path}")
    base_url = base_url or os.environ.get("GROCERCLAW_LLM_URL", DEFAULT_BASE_URL)
    model = model or os.environ.get("GROCERCLAW_LLM_MODEL", DEFAULT_MODEL)
    timeout = int(timeout or os.environ.get("GROCERCLAW_LLM_TIMEOUT", DEFAULT_TIMEOUT))
    structured_enabled = str(os.environ.get("GROCERCLAW_LLM_STRUCTURED", "1")).lower() not in (
        "0", "false", "no", "off")
    key = resolve_api_key(api_key)
    if transport is None:
        def transport(url, payload, t):
            # key = None si no hay API key (resolve_api_key lo garantiza)
            return _post_json(url, payload, t, key)

    def _attempt(payload: dict) -> dict:
        resp = transport(base_url, payload, timeout)
        if not isinstance(resp, dict):
            raise ValueError("respuesta no es un objeto JSON")
        if resp.get("error"):
            raise RuntimeError(f"API error: {str(resp.get('error'))[:200]}")
        choices = resp.get("choices") or []
        if not choices:
            raise ValueError("respuesta sin choices")
        choice = choices[0]
        message = choice.get("message") or {}
        content = message.get("content")
        if choice.get("finish_reason") == "length":
            raise ValueError("finish_reason=length (respuesta truncada)")
        if not content or not str(content).strip():
            raise ValueError("respuesta sin content")
        data = json.loads(content)
        extraction, errors = normalize_extraction(data, strict_keys=True)
        if errors:
            raise ValueError("schema inválido: " + "; ".join(errors[:5]))
        return {"extraction": extraction, "resp": resp}

    if use_llm and structured_enabled:
        try:
            payload = build_vision_request_payload(
                p, model, max_tokens=max_tokens, lang=lang)
            got = _attempt(payload)
            return {"source": "llm_vision_json_schema", "schema_valid": True,
                    "model": model, "extraction": got["extraction"],
                    "errors": [], "fallback_reason": None,
                    "usage": got["resp"].get("usage"),
                    "extraction_path": "vision_llm"}
        except Exception as exc:  # sin OCR no hay heurístico → error visible
            structured_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            if text_fallback:
                try:
                    payload = build_vision_text_request_payload(
                        p, model, max_tokens=max_tokens)
                    got = _attempt(payload)
                    return {"source": "llm_vision_json_text", "schema_valid": True,
                            "model": model, "extraction": got["extraction"],
                            "errors": [], "fallback_reason": None,
                            "usage": got["resp"].get("usage"),
                            "extraction_path": "vision_llm"}
                except Exception as exc2:
                    err2 = f"{type(exc2).__name__}: {str(exc2)[:200]}"
                    raise ValueError(
                        f"extracción visión falló (structured: {structured_error} "
                        f"| json_text: {err2})") from exc2
            raise ValueError(f"extracción visión falló: {structured_error}") from exc
    raise ValueError(
        "extracción visión requiere LLM (use_llm=False / GROCERCLAW_LLM_STRUCTURED=0)")
