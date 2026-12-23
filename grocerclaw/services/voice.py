"""Nota de voz → transcripción → compra (T59), ASR pluggable sin dependencias.

Rutas:
1. `voice apply --text "<transcripción>"`: si el canal (OpenClaw/Telegram) ya
   transcribe, se pasa el texto → extracción LLM → preview/apply.
2. `GROCERCLAW_ASR_CMD`: comando shell que recibe el fichero de audio como
   `$1` y escribe la transcripción en stdout (timeout 120 s; stderr →
   `asr_error`); después extracción LLM del texto.
3. Modelo LLM audio-capable (`supports_audio` en GET /models): se envía el
   audio en base64 al LLM para obtener transcripción + extracción en un solo
   paso.
Si no hay ninguna → `ok=false, reason="no_asr"` + instrucciones exactas
(whisper.cpp / faster-whisper y `GROCERCLAW_ASR_CMD`). NUNCA se inventa la
transcripción.

Preview/apply (mismo flujo que T56 `receipt batch`): por defecto (sin
`--apply`) NO escribe nada y muestra items/cantidades/precio unitario, total
vs suma de items, discrepancia >2 %, tienda/fecha, unpriced; con `--apply`
aplica como UN recibo (una fila `receipts` + items + gastos + inventario +
precios) con `action_log` kind `receipt_apply_batch` reversible con
`receipt undo <batch_id>`.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import subprocess
import time
import unicodedata
import urllib.request
from pathlib import Path

from . import llm_cost as llm_cost_svc
from . import receipts as receipts_svc
from .categorize import categorize
from .core import clean_name, money, parse_date, qty, tx
from .prompting import (LANGUAGE_DIRECTIVE, PRESERVE_NAMES_DIRECTIVE,
                        lang_name, normalize_lang)
from .stores import normalize_unit

DISCREPANCY_PCT = receipts_svc.DISCREPANCY_PCT
DEFAULT_TIMEOUT = 120
ASR_TIMEOUT = 120
ALLOWED_AUDIO_EXTS = (".ogg", ".mp3", ".wav")
ASR_LANG_ENV = "GROCERCLAW_ASR_LANG"
ASR_LANGS = ("auto", "es", "en")

TEXT_SYSTEM_PROMPT = (
    "You are a purchase extractor working from a transcribed voice note. "
    "You receive ONLY the transcription text (Spanish or English). Return "
    "ONLY valid JSON (no markdown, no text outside the JSON) with this exact "
    "contract:\n"
    '{"store": string|null, "date": "YYYY-MM-DD"|null, "total": number|null, '
    '"items": [{"product": string, "qty": number, "unit": string|null, '
    '"price": number|null}]}\n'
    "Rules: interpret number words in Spanish or English (dos/two, tres/three, "
    "medio kilo/half a kilo, etc.); `unit` is kg/l/ud (kilos->kg, litros->l, "
    "unidades/huevos/units/eggs->ud); `price` is the unit price (EUR/kg, "
    "EUR/l, EUR/ud) ONLY if it follows from the sentence; if only a total "
    "amount is mentioned, leave `price` null (do not invent prices); `total` "
    "is the total amount paid in euros if mentioned (if the sentence says "
    "'en total', 'total', 'me costó' or 'in total', 'total', 'cost me' or "
    "similar, use THAT amount as the global total and do NOT sum item "
    "prices); `store` if mentioned; `date` ISO if mentioned; do not invent "
    "products not present in the sentence. " + PRESERVE_NAMES_DIRECTIVE
)

AUDIO_SYSTEM_PROMPT = (
    "You are a shopping assistant receiving a voice note (base64 audio). "
    "Transcribe the audio verbatim in its original language (Spanish or "
    "English) and extract the purchase. Return ONLY valid JSON (no markdown, "
    "no text outside the JSON) with the exact contract:\n"
    '{"transcription": string, "store": string|null, '
    '"date": "YYYY-MM-DD"|null, "total": number|null, '
    '"items": [{"product": string, "qty": number, "unit": string|null, '
    '"price": number|null}]}\n'
    "Rules: `transcription` is the verbatim transcribed sentence in the "
    "audio's original language (never translate it); interpret number words "
    "in Spanish or English; `unit` kg/l/ud; `price` per unit ONLY if it "
    "follows (if only a total, null; do not invent prices); `total` total "
    "amount if mentioned (if it says 'en total'/'total'/'me costó' or "
    "'in total'/'total'/'cost me', use THAT global amount and do NOT sum "
    "item prices); `store`/`date` if mentioned; do not invent products. "
    + PRESERVE_NAMES_DIRECTIVE
)

NO_ASR_ACTION = (
    'No ASR is available: export GROCERCLAW_ASR_CMD="<command> \\"$1\\"" '
    "with a local ASR that receives the audio file as $1 and writes the "
    "transcription to stdout (the command also gets GROCERCLAW_ASR_LANG=es|en|auto; "
    "e.g. whisper.cpp: "
    'export GROCERCLAW_ASR_CMD="whisper-cli -m /path/ggml-base.bin -f \\"$1\\" -l \\"$GROCERCLAW_ASR_LANG\\" -nt"; '
    "or faster-whisper: "
    'export GROCERCLAW_ASR_CMD="python -m faster_whisper_cli \\"$1\\""), '
    "or use an audio-capable model (`supports_audio` in GET /models) at "
    "GROCERCLAW_LLM_URL, or pass the transcription with "
    '`voice apply --text "<transcription>"`.'
)


_WORD_NUMBERS = {
    "cero": 0, "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3,
    "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8,
    "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13,
    "catorce": 14, "quince": 15, "dieciseis": 16, "diecisiete": 17,
    "dieciocho": 18, "diecinueve": 19, "veinte": 20, "treinta": 30,
    "cuarenta": 40, "cincuenta": 50, "sesenta": 60, "setenta": 70,
    "ochenta": 80, "noventa": 90, "cien": 100, "ciento": 100,
    "medio": 0.5, "media": 0.5, "unos": 1, "unas": 1,
    # English number words (Ciclo 2: ES/EN voice transcriptions)
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
    "half": 0.5, "a": 1, "an": 1,
}


def _word_number(txt: str) -> float | None:
    s = unicodedata.normalize("NFKD", txt.lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z\s]", " ", s).strip()
    if not s:
        return None
    parts = [p for p in s.split() if p]
    if not parts:
        return None
    if "medio" in parts or "media" in parts or "half" in parts:
        rest = [p for p in parts if p not in ("medio", "media", "y", "half", "a", "an")]
        base = sum(_WORD_NUMBERS.get(p, 0) for p in rest)
        return float(base) + 0.5
    if all(p in _WORD_NUMBERS for p in parts):
        total_val = 0
        for p in parts:
            if p in ("y", "and"):
                continue
            total_val += _WORD_NUMBERS[p]
        return float(total_val)
    return None


def _parse_number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
    else:
        txt = str(value).strip().replace("€", "").replace("EUR", "").strip()
        if not txt:
            return None
        word = _word_number(txt)
        if word is not None:
            return word
        txt = txt.replace(",", ".")
        try:
            f = float(txt)
        except ValueError:
            return None
    if not (f == f) or f in (float("inf"), float("-inf")):
        return None
    return f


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
    return receipts_svc.parse_purchase_date(txt)


def normalize_voice_extraction(data) -> dict:
    """Valida extracción LLM de texto/audio: items con price opcional/null."""
    if not isinstance(data, dict):
        raise ValueError("La extracción de voz debe ser un objeto JSON")
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("La extracción de voz debe incluir 'items' (lista)")
    store = clean_name(str(data.get("store") or "")) or None
    date_val = _parse_date(data.get("date"))
    raw_total = _parse_number(data.get("total"))
    total = money(raw_total) if raw_total is not None and raw_total > 0 else None
    items = []
    rejected = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            rejected.append({"raw": raw, "reason": "not_an_object"})
            continue
        product = clean_name(str(raw.get("product") or ""))
        if not product:
            rejected.append({"raw": raw, "reason": "missing_product"})
            continue
        q = _parse_number(raw.get("qty", raw.get("quantity", 1)))
        if q is None or q <= 0:
            rejected.append({"raw": raw, "reason": "invalid_qty"})
            continue
        unit = normalize_unit(raw.get("unit") or "ud")[1]
        raw_price = raw.get("price")
        price_val = _parse_number(raw_price) if raw_price is not None else None
        unpriced = price_val is None or price_val <= 0
        items.append({
            "product": product,
            "qty": qty(q),
            "unit": unit,
            "price": None if unpriced else money(price_val),
            "unpriced": bool(unpriced),
        })
    return {"store": store, "date": date_val, "total": total,
            "items": items, "rejected": rejected,
            "rejected_count": len(rejected)}


def model_audio_info(base_url: str, model: str, timeout: int = 5,
                     api_key: str | None = None) -> dict:
    """Comprueba en GET /models si el modelo declara `supports_audio`."""
    from . import llm_extract as llm_svc
    out = {"supported": False, "model_found": False, "supports_audio": None,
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
                sv = entry.get("supports_audio")
                if isinstance(sv, bool):
                    out["supports_audio"] = sv
                    out["supported"] = sv
                else:
                    caps = entry.get("capabilities")
                    if isinstance(caps, dict) and caps.get("audio") is True:
                        out["supports_audio"] = True
                        out["supported"] = True
                    elif isinstance(caps, list) and "audio" in [str(c).lower() for c in caps]:
                        out["supports_audio"] = True
                        out["supported"] = True
                break
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return out


def _content_usage(resp) -> tuple[str, dict | None]:
    if isinstance(resp, str):
        return resp, None
    if not isinstance(resp, dict):
        raise ValueError("respuesta LLM inválida")
    if resp.get("error"):
        raise RuntimeError(f"API error: {str(resp.get('error'))[:200]}")
    usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else None
    if isinstance(resp.get("content"), str):
        return resp["content"], usage
    choices = resp.get("choices") or []
    if not choices:
        raise ValueError("respuesta LLM sin choices")
    ch = choices[0]
    if ch.get("finish_reason") == "length":
        raise ValueError("finish_reason=length (respuesta truncada)")
    content = (ch.get("message") or {}).get("content")
    if not content or not str(content).strip():
        raise ValueError("respuesta LLM sin content")
    return str(content), usage


def _parse_json_content(content: str) -> dict:
    txt = str(content or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z0-9_]*\s*\n?", "", txt)
        txt = re.sub(r"\n?```\s*$", "", txt).strip()
    try:
        data = json.loads(txt)
    except ValueError:
        start, end = txt.find("{"), txt.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("el LLM no devolvió JSON válido") from None
        try:
            data = json.loads(txt[start:end + 1])
        except ValueError as exc:
            raise ValueError(f"JSON de voz inválido: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("el JSON de voz debe ser un objeto")
    return data


def _call_text_llm(text: str, base: str, model: str, timeout: int,
                   api_key: str | None, transport=None) -> tuple[str, dict | None]:
    from . import llm_extract as llm_svc
    payload = {
        "model": model, "temperature": 0, "max_tokens": 1500,
        "messages": [
            {"role": "system", "content": TEXT_SYSTEM_PROMPT},
            {"role": "user", "content": (
                "Voice note transcription:\n\n" + text)},
        ],
    }
    if "qwen" in str(model).lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    if transport is None:
        key = llm_svc.resolve_api_key(api_key)
        resp = (llm_svc._post_json(base, payload, timeout, api_key=key)
                if key else llm_svc._post_json(base, payload, timeout))
    else:
        resp = transport(base, payload, timeout)
    return _content_usage(resp)


def _call_audio_llm(audio_path: Path, base: str, model: str, timeout: int,
                    api_key: str | None, transport=None,
                    asr_lang: str = "auto") -> tuple[str, dict | None]:
    from . import llm_extract as llm_svc
    fmt = audio_path.suffix.lower().lstrip(".") or "ogg"
    b64 = base64.b64encode(audio_path.read_bytes()).decode("ascii")
    hint = ""
    got_lang = normalize_lang(asr_lang)
    if got_lang:
        hint = f" The audio language is {lang_name(got_lang)}."
    prompt = (
        f"Today's date: {parse_date(None).isoformat()}. Transcribe the audio "
        "verbatim in its original language and extract the purchase in the "
        "contract JSON." + hint)
    payload = {
        "model": model, "temperature": 0, "max_tokens": 1800,
        "messages": [
            {"role": "system", "content": AUDIO_SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "input_audio", "input_audio": {
                    "data": b64, "format": fmt}},
            ]},
        ],
    }
    if "qwen" in str(model).lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    if transport is None:
        key = llm_svc.resolve_api_key(api_key)
        resp = (llm_svc._post_json(base, payload, timeout, api_key=key)
                if key else llm_svc._post_json(base, payload, timeout))
    else:
        resp = transport(base, payload, timeout)
    return _content_usage(resp)


def _no_llm_out(transcription: str | None, route: str, started: float,
                asr_info: dict | None = None) -> dict:
    from . import llm_extract as llm_svc
    action = (
        f"export GROCERCLAW_LLM_URL={llm_svc.DEFAULT_BASE_URL} "
        f"GROCERCLAW_LLM_MODEL={llm_svc.DEFAULT_MODEL}")
    out = {
        "ok": False, "reason": "no_llm", "voice": True, "route": route,
        "transcription": transcription, "store": None, "date": None,
        "items": [], "items_count": 0, "total": None, "lines_total": 0.0,
        "difference": None, "difference_pct": None,
        "threshold_pct": DISCREPANCY_PCT, "warning": False,
        "reconciliation": None, "warnings": [], "unpriced_count": 0,
        "unpriced_items": [], "applied": False, "dry_run": True,
        "requires_confirmation": False, "receipt_id": None, "batch_id": None,
        "extraction": None, "asr": asr_info,
        "action": action,
        "env": {"GROCERCLAW_LLM_URL": llm_svc.DEFAULT_BASE_URL,
                "GROCERCLAW_LLM_MODEL": llm_svc.DEFAULT_MODEL},
        "latency_ms": round((time.time() - started) * 1000),
    }
    return out


def _no_asr_out(started: float, audio_info: dict | None = None,
                route: str | None = None) -> dict:
    out = {
        "ok": False, "reason": "no_asr", "voice": True,
        "route": route or "none", "transcription": None,
        "store": None, "date": None, "items": [], "items_count": 0,
        "total": None, "lines_total": 0.0, "difference": None,
        "difference_pct": None, "threshold_pct": DISCREPANCY_PCT,
        "warning": False, "reconciliation": None, "warnings": [],
        "unpriced_count": 0, "unpriced_items": [], "applied": False,
        "dry_run": True, "requires_confirmation": False,
        "receipt_id": None, "batch_id": None, "extraction": None,
        "audio_check": audio_info, "asr_error": None, "asr_lang": "auto",
        "action": NO_ASR_ACTION,
        "instructions": [
            'export GROCERCLAW_ASR_CMD="<command> \\"$1\\""  # receives the audio as $1, writes text to stdout',
            'export GROCERCLAW_ASR_LANG=es|en|auto  # passed to the ASR command (default auto)',
            'whisper.cpp: export GROCERCLAW_ASR_CMD="whisper-cli -m /path/ggml-base.bin -f \\"$1\\" -l \\"$GROCERCLAW_ASR_LANG\\" -nt"',
            'faster-whisper: export GROCERCLAW_ASR_CMD="python -m faster_whisper_cli \\"$1\\""',
            'or an audio-capable model (supports_audio) at GROCERCLAW_LLM_URL',
            'or pass the transcription: voice apply --text "<transcription>"',
        ],
        "latency_ms": round((time.time() - started) * 1000),
    }
    return out


def _build_from_extraction(conn: sqlite3.Connection, *, transcription: str,
                           extraction: dict, route: str, source: str,
                           model: str | None, usage: dict | None,
                           tokens_in, tokens_out, cost_usd,
                           apply: bool, store: str | None,
                           source_ref: str, started: float,
                           asr_info: dict | None = None,
                           audio_check: dict | None = None) -> dict:
    ext = extraction
    items_norm = ext.get("items") or []
    resolved_store = clean_name(store) if store else (ext.get("store") or None)
    if not resolved_store:
        # intenta detectar tienda conocida en la transcripción
        from .stores import find_store
        toks = unicodedata.normalize("NFKD", transcription.lower())
        toks = "".join(ch for ch in toks if not unicodedata.combining(ch))
        toks = re.sub(r"[^a-z0-9\s]", " ", toks)
        for r in conn.execute("SELECT name FROM stores ORDER BY id").fetchall():
            nm = clean_name(str(r[0]))
            if nm and re.search(r"(?<![a-z0-9])" + re.escape(nm.lower()) +
                                r"(?![a-z0-9])", toks):
                resolved_store = nm
                break
        if resolved_store and find_store(conn, resolved_store):
            resolved_store = find_store(conn, resolved_store)["name"]
    batch_date = ext.get("date")
    preview_items: list[dict] = []
    apply_items: list[dict] = []
    apply_cats: list[str | None] = []
    unpriced_products: list[str] = []
    lines_total = 0.0
    for raw in items_norm:
        product = clean_name(raw["product"])
        q = raw["qty"]
        unit = normalize_unit(raw.get("unit") or "ud")[1]
        unpriced = bool(raw.get("unpriced")) or raw.get("price") is None
        price_val = 0.0 if unpriced else money(raw["price"])
        if not unpriced and price_val <= 0:
            unpriced = True
            price_val = 0.0
        line_total = 0.0 if unpriced else money(q * price_val)
        lines_total = money(lines_total + line_total)
        if unpriced:
            unpriced_products.append(product)
        cat, cat_src = categorize(description=product, products=[product],
                                  store=resolved_store, db=conn)
        preview_items.append({
            "product": product, "qty": qty(q), "quantity": qty(q),
            "unit": unit, "price": None if unpriced else price_val,
            "unit_price": None if unpriced else price_val,
            "unpriced": bool(unpriced), "line_total": line_total,
            "category": cat, "category_source": cat_src,
        })
        apply_item = {"product": product, "qty": qty(q), "unit": unit,
                      "price": 0.0 if unpriced else price_val, "size": 1.0}
        if unpriced:
            apply_item["unpriced"] = True
        apply_items.append(apply_item)
        apply_cats.append(None)
    ext_total = ext.get("total")
    total = money(ext_total) if ext_total is not None and ext_total > 0 else lines_total
    reference = total
    diff_abs = money(abs(lines_total - reference))
    diff_pct = round(diff_abs / reference * 100.0, 2) if reference > 0 else 0.0
    warning = diff_pct > DISCREPANCY_PCT
    message = (
        f"La suma de items ({lines_total:.2f} €) difiere un {diff_pct}% "
        f"(> {DISCREPANCY_PCT:g}%) del total indicado ({reference:.2f} €)"
        if warning else None)
    reconciliation = {
        "lines_total": lines_total, "paid_total": total,
        "declared_total": ext_total, "reference_total": reference,
        "difference": money(lines_total - reference),
        "difference_pct": diff_pct, "threshold_pct": DISCREPANCY_PCT,
        "warning": warning,
        "method": ("proportional" if total != lines_total else "none"),
        "message": message,
    }
    warnings = [message] if warning else []
    if unpriced_products:
        warnings.append(
            f"{len(unpriced_products)} item(s) sin precio legible (unpriced): "
            "se aplicarán sin precio (no se inventa precio)")
    extraction_info = {
        "source": source, "model": model,
        "tokens_in": tokens_in, "tokens_out": tokens_out,
        "cost_usd": cost_usd, "usage": usage,
    }
    base_out = {
        "ok": True, "reason": None, "voice": True, "route": route,
        "transcription": transcription, "store": resolved_store,
        "date": batch_date, "currency": "EUR",
        "total": total, "declared_total": ext_total,
        "reference_total": reference, "lines_total": lines_total,
        "difference": reconciliation["difference"],
        "difference_pct": diff_pct, "threshold_pct": DISCREPANCY_PCT,
        "warning": warning, "reconciliation": reconciliation,
        "warnings": warnings, "unpriced_count": len(unpriced_products),
        "unpriced_items": unpriced_products, "extraction": extraction_info,
        "asr": asr_info, "audio_check": audio_check,
        "asr_error": (asr_info or {}).get("asr_error") if asr_info else None,
        "latency_ms": round((time.time() - started) * 1000),
    }
    if not apply:
        return {
            **base_out, "applied": False, "dry_run": True,
            "requires_confirmation": True, "receipt_id": None,
            "batch_id": None, "items": preview_items,
            "items_count": len(preview_items),
        }
    # --apply: UNA fila receipts + aplicación itemizada + action_log batch
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            (source_ref, transcription, batch_date))
        rid = int(cur.lastrowid)
    batch_meta = {
        "batch": True, "voice": True, "route": route,
        "transcription": transcription,
        "extraction": {k: extraction_info.get(k) for k in (
            "source", "model", "tokens_in", "tokens_out", "cost_usd")},
        "unpriced_items": unpriced_products,
    }
    try:
        res = receipts_svc.apply_receipt(
            conn, rid, apply_items, store=resolved_store,
            total=(total if total > 0 else None), categories=apply_cats,
            date=batch_date, log_kind="receipt_apply_batch",
            batch_meta=batch_meta, tokens_in=tokens_in,
            tokens_out=tokens_out, cost_usd=cost_usd)
    except Exception:
        rec = receipts_svc.get_receipt(conn, rid)
        if rec and not rec["applied"]:
            with tx(conn):
                conn.execute("DELETE FROM receipts WHERE id = ? AND applied = 0", (rid,))
        raise
    applied_items = []
    for prev, ai in zip(preview_items, res.get("items") or []):
        merged = dict(prev)
        merged["category"] = ai.get("category", prev.get("category"))
        merged["category_source"] = ai.get("category_source", prev.get("category_source"))
        merged["expense_amount"] = ai.get("expense_amount")
        if prev.get("unpriced"):
            merged["price"] = None
            merged["unit_price"] = None
        applied_items.append(merged)
    return {
        **base_out, "applied": True, "dry_run": False,
        "requires_confirmation": False, "receipt_id": rid, "batch_id": rid,
        "action_log_id": res["action_log_id"],
        "action_log_kind": res.get("action_log_kind", "receipt_apply_batch"),
        "items": applied_items, "items_count": res["items_count"],
        "receipt": res["receipt"], "expenses": res["expenses"],
        "expenses_count": res["expenses_count"],
        "expense_total": res["expense_total"],
        "inventory": res["inventory"], "prices_updated": res["prices_updated"],
        "prices_updated_count": res["prices_updated_count"],
        "reconciliation": res["reconciliation"],
        "warnings": res["warnings"] + [w for w in warnings if w not in res["warnings"]],
        "total": res["total"], "lines_total": res["lines_total"],
        "difference": res["reconciliation"]["difference"],
        "difference_pct": res["reconciliation"]["difference_pct"],
        "warning": res["reconciliation"]["warning"],
        "warning_message": res["reconciliation"]["message"],
        "category_sources": res["category_sources"],
    }


def voice_apply_text(conn: sqlite3.Connection, text: str, *,
                     apply: bool = False, store: str | None = None,
                     base_url: str | None = None, model: str | None = None,
                     timeout: int | None = None, api_key: str | None = None,
                     transport=None, route: str = "text",
                     asr_info: dict | None = None,
                     source_ref: str = "voice:text") -> dict:
    """`voice apply --text`: texto transcrito → LLM → preview/apply."""
    from . import llm_extract as llm_svc
    started = time.time()
    qtext = " ".join(str(text or "").split())
    if not qtext:
        raise ValueError("La transcripción está vacía")
    base = (base_url if base_url is not None
            else os.environ.get("GROCERCLAW_LLM_URL") or "").strip()
    mdl = (model or os.environ.get("GROCERCLAW_LLM_MODEL")
           or llm_svc.DEFAULT_MODEL).strip()
    if not base:
        return _no_llm_out(qtext, route, started, asr_info)
    llm_timeout = int(timeout or os.environ.get("GROCERCLAW_LLM_TIMEOUT",
                                                DEFAULT_TIMEOUT))
    key = llm_svc.resolve_api_key(api_key)
    try:
        content, usage = _call_text_llm(qtext, base, mdl, llm_timeout, key,
                                        transport)
        data = _parse_json_content(content)
        extraction = normalize_voice_extraction(data)
        if not extraction["items"]:
            out = _no_asr_out(started)
            out.update({
                "ok": False, "reason": "no_items", "route": route,
                "transcription": qtext, "asr": asr_info,
                "action": None, "instructions": None,
            })
            return out
        ti, to = llm_cost_svc.tokens_from_usage(usage)
        cost = (llm_cost_svc.estimate_cost(ti, to, conn=conn)
                if (ti is not None or to is not None) else None)
        return _build_from_extraction(
            conn, transcription=qtext, extraction=extraction, route=route,
            source="llm_text" if route != "llm_audio" else "llm_audio",
            model=mdl, usage=usage, tokens_in=ti, tokens_out=to,
            cost_usd=cost, apply=apply, store=store, source_ref=source_ref,
            started=started, asr_info=asr_info)
    except Exception as exc:
        return {
            "ok": False,
            "reason": f"llm_error:{type(exc).__name__}:{str(exc)[:180]}",
            "voice": True, "route": route, "transcription": qtext,
            "store": None, "date": None, "items": [], "items_count": 0,
            "total": None, "lines_total": 0.0, "difference": None,
            "difference_pct": None, "threshold_pct": DISCREPANCY_PCT,
            "warning": False, "reconciliation": None, "warnings": [],
            "unpriced_count": 0, "unpriced_items": [], "applied": False,
            "dry_run": True, "requires_confirmation": False,
            "receipt_id": None, "batch_id": None, "extraction": None,
            "asr": asr_info, "latency_ms": round((time.time() - started) * 1000),
        }


def resolve_asr_lang(value: str | None = None) -> str:
    """ASR language: explicit arg > env GROCERCLAW_ASR_LANG > 'auto'."""
    raw = value if value is not None else os.environ.get(ASR_LANG_ENV)
    if raw is None:
        return "auto"
    txt = str(raw).strip().lower()
    if txt in ("", "auto", "none"):
        return "auto"
    if txt.startswith("es"):
        return "es"
    if txt.startswith("en"):
        return "en"
    raise ValueError(
        f"{ASR_LANG_ENV} inválido: {raw!r} (usa es, en o auto)")


def _run_asr_cmd(cmd: str, audio_path: Path, timeout: float,
                 lang: str = "auto") -> dict:
    """Ejecuta GROCERCLAW_ASR_CMD con el fichero como $1 (sh -c).

    El comando recibe además GROCERCLAW_ASR_LANG=es|en|auto en su entorno
    (whisper.cpp: `-l "$GROCERCLAW_ASR_LANG"`).
    """
    started = time.time()
    env = os.environ.copy()
    env[ASR_LANG_ENV] = lang
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", f'{cmd} "$1"', "grocerclaw_asr", str(audio_path)],
            capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "transcription": None,
                "asr_error": f"timeout after {timeout:g}s", "lang": lang,
                "exit_code": None, "stderr": str(exc.stderr or "")[:500],
                "latency_ms": round((time.time() - started) * 1000)}
    stderr = (proc.stderr or "").strip()
    stdout = (proc.stdout or "").strip()
    if proc.returncode != 0:
        return {"ok": False, "transcription": None,
                "asr_error": stderr or f"exit code {proc.returncode}",
                "lang": lang, "exit_code": proc.returncode, "stderr": stderr[:500],
                "latency_ms": round((time.time() - started) * 1000)}
    if not stdout:
        return {"ok": False, "transcription": None,
                "asr_error": stderr or "ASR returned no text on stdout",
                "lang": lang, "exit_code": 0, "stderr": stderr[:500],
                "latency_ms": round((time.time() - started) * 1000)}
    return {"ok": True, "transcription": stdout,
            "asr_error": None, "lang": lang, "exit_code": 0,
            "stderr": stderr[:500] or None,
            "latency_ms": round((time.time() - started) * 1000)}


def voice_note(conn: sqlite3.Connection, audio_path: str | Path, *,
               apply: bool = False, store: str | None = None,
               base_url: str | None = None, model: str | None = None,
               timeout: int | None = None, api_key: str | None = None,
               transport=None, asr_cmd: str | None = None,
               asr_timeout: float = ASR_TIMEOUT,
               audio_check=None, asr_lang: str | None = None) -> dict:
    """`voice note <audio>`: ASR_CMD o modelo audio-capable → preview/apply."""
    from . import llm_extract as llm_svc
    started = time.time()
    lang = resolve_asr_lang(asr_lang)
    path = Path(audio_path)
    if not path.is_file():
        raise ValueError(f"Archivo de audio no encontrado: {path}")
    if path.suffix.lower() not in ALLOWED_AUDIO_EXTS:
        raise ValueError(
            f"Formato de audio no soportado: {path.suffix} "
            "(usa .ogg, .mp3 o .wav)")
    if path.stat().st_size == 0:
        raise ValueError("El archivo de audio está vacío")
    cmd = (asr_cmd if asr_cmd is not None
           else os.environ.get("GROCERCLAW_ASR_CMD") or "").strip()
    if cmd:
        asr = _run_asr_cmd(cmd, path, float(asr_timeout), lang=lang)
        if not asr["ok"]:
            out = _no_asr_out(started)
            out.update({
                "reason": "asr_error", "route": "asr_cmd",
                "asr_error": asr["asr_error"], "asr": asr,
                "asr_lang": lang,
                "action": ("Check GROCERCLAW_ASR_CMD: the command must "
                           "receive the audio as $1 and write the "
                           "transcription to stdout (GROCERCLAW_ASR_LANG="
                           "es|en|auto is exported)."),
                "instructions": None,
            })
            return out
        return voice_apply_text(
            conn, asr["transcription"], apply=apply, store=store,
            base_url=base_url, model=model, timeout=timeout, api_key=api_key,
            transport=transport, route="asr_cmd", asr_info=asr,
            source_ref=f"voice:{path.name}")

    base = (base_url if base_url is not None
            else os.environ.get("GROCERCLAW_LLM_URL") or "").strip()
    if not base:
        out = _no_asr_out(started)
        out["asr_lang"] = lang
        out["action"] = out["action"] + (
            " (you can also configure GROCERCLAW_LLM_URL with an "
            "audio-capable model).")
        return out
    mdl = (model or os.environ.get("GROCERCLAW_LLM_MODEL")
           or llm_svc.DEFAULT_MODEL).strip()
    key = llm_svc.resolve_api_key(api_key)
    if audio_check is None:
        audio_info = model_audio_info(base, mdl, timeout=5, api_key=key)
    elif callable(audio_check):
        val = audio_check(base, mdl)
        audio_info = val if isinstance(val, dict) else {"supported": bool(val)}
    else:
        audio_info = {"supported": bool(audio_check)}
    if not audio_info.get("supported"):
        out = _no_asr_out(started, audio_info=audio_info)
        out["asr_lang"] = lang
        return out
    llm_timeout = int(timeout or os.environ.get("GROCERCLAW_LLM_TIMEOUT",
                                                DEFAULT_TIMEOUT))
    try:
        content, usage = _call_audio_llm(path, base, mdl, llm_timeout, key,
                                          transport, asr_lang=lang)
        data = _parse_json_content(content)
        transcription = clean_name(str(
            data.get("transcription") or data.get("text") or ""))
        if not transcription:
            raise ValueError("respuesta de audio sin 'transcription'")
        raw_extraction = data.get("extraction") if isinstance(data.get("extraction"), dict) else {
            k: data.get(k) for k in ("store", "date", "total", "items")}
        extraction = normalize_voice_extraction(raw_extraction)
        if not extraction["items"]:
            out = _no_asr_out(started)
            out.update({
                "ok": False, "reason": "no_items", "route": "llm_audio",
                "transcription": transcription, "audio_check": audio_info,
                "action": None, "instructions": None,
            })
            return out
        ti, to = llm_cost_svc.tokens_from_usage(usage)
        cost = (llm_cost_svc.estimate_cost(ti, to, conn=conn)
                if (ti is not None or to is not None) else None)
        return _build_from_extraction(
            conn, transcription=transcription, extraction=extraction,
            route="llm_audio", source="llm_audio", model=mdl, usage=usage,
            tokens_in=ti, tokens_out=to, cost_usd=cost, apply=apply,
            store=store, source_ref=f"voice:{path.name}", started=started,
            audio_check=audio_info)
    except Exception as exc:
        return {
            "ok": False,
            "reason": f"llm_error:{type(exc).__name__}:{str(exc)[:180]}",
            "voice": True, "route": "llm_audio", "transcription": None,
            "store": None, "date": None, "items": [], "items_count": 0,
            "total": None, "lines_total": 0.0, "difference": None,
            "difference_pct": None, "threshold_pct": DISCREPANCY_PCT,
            "warning": False, "reconciliation": None, "warnings": [],
            "unpriced_count": 0, "unpriced_items": [], "applied": False,
            "dry_run": True, "requires_confirmation": False,
            "receipt_id": None, "batch_id": None, "extraction": None,
            "audio_check": audio_info,
            "latency_ms": round((time.time() - started) * 1000),
        }
