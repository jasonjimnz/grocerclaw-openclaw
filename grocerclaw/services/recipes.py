"""Modo receta (T58): ¿qué cocino? + faltantes para la cesta.

- `recipe add --name X [--uses "tomate:2 kg,queso:1 ud"]` / `recipe list`:
  recetas manuales persistidas en `recipes(name, uses_json, added_at, source)`
  (sin LLM).
- `recipes suggest [--max N=3]` (LLM): recibe el inventario
  `{product, qty, unit, days_until_expiry}` (prioriza lo que caduca pronto) y
  devuelve `{name, uses [{product,qty,unit}], missing [...], servings, note}`;
  los `uses` SIEMPRE se normalizan contra el inventario (nunca se inventan
  ingredientes en uses; lo que falta va en `missing`). Sin LLM →
  `ok=false, reason="no_llm"` + lista de items que caducan pronto (no se
  inventan recetas).
- `recipes missing --meal "<guardada o ingredientes>" [--add-to-cart]`:
  compara las cantidades necesarias con el inventario y devuelve `missing`;
  con `--add-to-cart` (confirmación explícita en CLI; el skill pide
  confirmación al usuario antes) añade los faltantes a la cesta.
- **`suggest plan` NO se toca**; `digest morning` añade sección `recipes`
  (top 1 + nº missing) solo si hay LLM.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import unicodedata
from datetime import timedelta

from . import cart as cart_svc
from . import llm_cost as llm_cost_svc
from .prompting import (LANGUAGE_DIRECTIVE, PRESERVE_NAMES_DIRECTIVE,
                        lang_name, resolve_lang)
from .core import clean_name, money, one, parse_date, qty, rows, tx
from .stores import normalize_unit
from .suggest import normalize_product_name

DEFAULT_MAX_RECIPES = 3
DEFAULT_TIMEOUT = 120
TABLE_NAME = "recipes"

SYSTEM_PROMPT = (
    "You are a practical home cook working with what is in the house. "
    "You receive the real inventory (product, qty, unit, days_until_expiry). "
    "Return ONLY valid JSON (no markdown, no text outside the JSON) with the "
    "exact contract:\n"
    '{"recipes": [{"name": string, "uses": [{"product": string, '
    '"qty": number, "unit": string}], "missing": [{"product": string, '
    '"qty": number, "unit": string}], "servings": number, "note": string}]}\n'
    "MANDATORY RULES:\n"
    "- In `uses` use ONLY products present in the inventory, with the EXACT "
    "name and unit from the inventory; never invent ingredients in `uses` "
    "and never use cleaning/hygiene/household products (gel, detergent, "
    "light bulb...).\n"
    "- If a recipe needs an ingredient NOT in the inventory, put it in "
    "`missing` (never in `uses`).\n"
    "- Prioritize ingredients with a small `days_until_expiry` (or negative: "
    "already expired); cook first what expires soon.\n"
    "- Realistic, simple recipes; `servings` integer > 0; `note` brief; "
    "write `name` and `note` in the user's language while keeping `product` "
    "values in `uses`/`missing` exactly as in the inventory. "
    "Return at most the requested number of recipes.\n"
    + LANGUAGE_DIRECTIVE + " " + PRESERVE_NAMES_DIRECTIVE
)


def _key(text: str) -> str:
    s = unicodedata.normalize("NFKD", clean_name(str(text or "")).casefold())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(s.split())


def _parse_qty(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, str):
            f = float(value.strip().replace(",", "."))
        else:
            f = float(value)
    except (TypeError, ValueError):
        return None
    if not (f == f) or f in (float("inf"), float("-inf")) or f <= 0:
        return None
    return qty(f)


def _parse_qty_unit(text: str) -> tuple[float, str] | None:
    s = clean_name(text)
    if not s:
        return None
    m = re.match(
        r"^(\d+(?:[.,]\d+)?)?\s*([a-zA-ZáéíóúüñÁÉÍÓÚÜÑ]+)?$", s)
    if not m:
        return None
    q = _parse_qty(m.group(1)) if m.group(1) else 1.0
    if q is None:
        return None
    unit_raw = m.group(2) or "ud"
    unit = normalize_unit(unit_raw)[1]
    return q, unit


def parse_uses_spec(raw) -> list[dict]:
    """Parsea usos manuales: lista o texto `"producto:qty unidad,producto:qty unidad"`."""
    if raw is None:
        return []
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return []
        entries = [p for p in txt.split(",") if p.strip()]
    elif isinstance(raw, list):
        entries = raw
    else:
        raise ValueError("uses debe ser texto 'producto:cantidad unidad,...' o lista")
    out: list[dict] = []
    for entry in entries:
        if isinstance(entry, dict):
            product = clean_name(str(entry.get("product") or ""))
            if not product:
                continue
            q = _parse_qty(entry.get("qty", entry.get("quantity", 1)))
            if q is None:
                raise ValueError(f"Cantidad inválida para {product}: {entry.get('qty')}")
            unit = normalize_unit(entry.get("unit") or "ud")[1]
            out.append({"product": product, "qty": q, "unit": unit})
            continue
        text = clean_name(str(entry or ""))
        if not text:
            continue
        if ":" in text:
            product_raw, rest = text.split(":", 1)
        else:
            product_raw, rest = text, "1 ud"
        product = clean_name(product_raw)
        if not product:
            raise ValueError(f"Uso sin producto: {entry!r}")
        parsed = _parse_qty_unit(rest)
        if parsed is None:
            raise ValueError(f"Cantidad/unidad inválida en uso: {entry!r}")
        q, unit = parsed
        out.append({"product": product, "qty": q, "unit": unit})
    return out


def _recipe_from_row(row: dict) -> dict:
    try:
        uses = json.loads(row.get("uses_json") or "[]")
    except (TypeError, ValueError):
        uses = []
    if not isinstance(uses, list):
        uses = []
    uses_norm = []
    for u in uses:
        if not isinstance(u, dict):
            continue
        product = clean_name(str(u.get("product") or ""))
        if not product:
            continue
        q = _parse_qty(u.get("qty", 1)) or 1.0
        unit = normalize_unit(u.get("unit") or "ud")[1]
        uses_norm.append({"product": product, "qty": q, "unit": unit})
    return {
        "name": row["name"],
        "uses": uses_norm,
        "uses_count": len(uses_norm),
        "added_at": row.get("added_at"),
        "source": row.get("source") or "manual",
    }


def add_recipe(conn: sqlite3.Connection, name: str,
               uses: str | list | None = None) -> dict:
    """Añade/actualiza una receta manual sin LLM."""
    clean = clean_name(name or "")
    if not clean:
        raise ValueError("El nombre de la receta no puede estar vacío")
    uses_list = parse_uses_spec(uses)
    payload = json.dumps(uses_list, ensure_ascii=False, sort_keys=True)
    with tx(conn):
        conn.execute(
            "INSERT INTO recipes(name, uses_json, added_at, source) "
            "VALUES (?, ?, datetime('now', 'localtime'), 'manual') "
            "ON CONFLICT(name) DO UPDATE SET uses_json = excluded.uses_json, "
            "added_at = excluded.added_at, source = 'manual'",
            (clean, payload))
    row = one(conn.execute(
        "SELECT name, uses_json, added_at, source FROM recipes "
        "WHERE name = ? COLLATE NOCASE", (clean,)))
    assert row is not None
    return _recipe_from_row(row)


def list_recipes(conn: sqlite3.Connection) -> list[dict]:
    return [_recipe_from_row(r) for r in rows(conn.execute(
        "SELECT name, uses_json, added_at, source FROM recipes "
        "ORDER BY name COLLATE NOCASE"))]


def find_recipe(conn: sqlite3.Connection, name: str) -> dict | None:
    key = _key(name)
    for r in list_recipes(conn):
        if _key(r["name"]) == key:
            return r
    return None


def _inventory_items(conn: sqlite3.Connection, on: str | None = None) -> list[dict]:
    today = parse_date(on)
    out = []
    for r in rows(conn.execute(
            "SELECT product, quantity, unit, expires_on FROM inventory "
            "ORDER BY product COLLATE NOCASE")):
        days = None
        if r.get("expires_on"):
            try:
                days = (parse_date(r["expires_on"]) - today).days
            except ValueError:
                days = None
        out.append({
            "product": r["product"],
            "qty": qty(r["quantity"]),
            "unit": normalize_unit(r["unit"] or "ud")[1],
            "days_until_expiry": days,
        })
    # prioriza lo que caduca pronto (días menores, negativos primero; None al final)
    out.sort(key=lambda i: (
        1 if i["days_until_expiry"] is None else 0,
        i["days_until_expiry"] if i["days_until_expiry"] is not None else 999999,
        str(i["product"]).casefold()))
    return out


def expiring_fallback(conn: sqlite3.Connection, on: str | None = None) -> list[dict]:
    """Items que caducan pronto (fallback útil sin LLM; no recetas inventadas)."""
    from . import alerts as alerts_svc
    out = []
    for a in alerts_svc.expiring(conn, on=on):
        out.append({
            "product": a["product"],
            "qty": a["quantity"],
            "unit": a["unit"],
            "expires_on": a["expires_on"],
            "days_left": a["days_left"],
            "suggestion": a.get("suggestion"),
        })
    return out


def build_payload(inventory_items: list[dict], today_iso: str,
                  model: str, max_recipes: int, lang: str | None = None) -> dict:
    lang_code = resolve_lang(lang)
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 2200,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": (
                f"Today's date: {today_iso}. The user's language is "
                f"{lang_name(lang_code)}. Return up to {max_recipes} recipes "
                "in the contract JSON.\n\nINVENTORY (ordered by nearest "
                "expiry, earliest first):\n"
                + json.dumps(inventory_items, ensure_ascii=False, indent=2))},
        ],
    }
    if "qwen" in str(model).lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    return payload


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
    choice = choices[0]
    if choice.get("finish_reason") == "length":
        raise ValueError("finish_reason=length (respuesta truncada)")
    content = (choice.get("message") or {}).get("content")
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
            raise ValueError(f"JSON de recetas inválido: {exc}") from None
    if isinstance(data, list):
        return {"recipes": data}
    if not isinstance(data, dict):
        raise ValueError("el JSON de recetas debe ser un objeto")
    return data


def normalize_recipes(data: dict | list, inventory_items: list[dict],
                      max_recipes: int = DEFAULT_MAX_RECIPES) -> list[dict]:
    """Normaliza recetas del LLM contra el inventario real.

    - `uses`: solo productos presentes en inventario (nombre/unidad canónicos
      del inventario); un `use` que no esté en inventario se mueve a `missing`.
    - `missing`: solo ingredientes que NO están en inventario (si el LLM puso
      uno que sí está, se descarta); dedupe por producto normalizado.
    - Descarta recetas sin nombre o sin ningún `use` válido; limita a
      `max_recipes`.
    """
    raw_list = data.get("recipes") if isinstance(data, dict) else data
    if not isinstance(raw_list, list):
        return []
    inv_map: dict[str, dict] = {}
    for it in inventory_items:
        inv_map.setdefault(normalize_product_name(it["product"]), it)
    out: list[dict] = []
    seen_names: set[str] = set()
    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        name = clean_name(str(raw.get("name") or ""))
        if not name:
            continue
        nkey = _key(name)
        if nkey in seen_names:
            continue
        uses: list[dict] = []
        missing: list[dict] = []
        seen_uses: set[str] = set()
        seen_missing: set[str] = set()

        def _add_missing(entry) -> None:
            if not isinstance(entry, dict):
                return
            product = clean_name(str(entry.get("product") or ""))
            if not product:
                return
            pkey = normalize_product_name(product)
            if pkey in inv_map:
                return  # está en inventario: no es missing
            if pkey in seen_missing:
                return
            q = _parse_qty(entry.get("qty", entry.get("quantity", 1))) or 1.0
            unit = normalize_unit(entry.get("unit") or "ud")[1]
            seen_missing.add(pkey)
            missing.append({"product": product, "qty": q, "unit": unit})

        for entry in raw.get("uses") or []:
            if not isinstance(entry, dict):
                continue
            product = clean_name(str(entry.get("product") or ""))
            if not product:
                continue
            pkey = normalize_product_name(product)
            inv = inv_map.get(pkey)
            if inv is None:
                # el LLM lo puso como use pero no está en inventario → missing
                _add_missing(entry)
                continue
            if pkey in seen_uses:
                continue
            q = _parse_qty(entry.get("qty", entry.get("quantity", 1))) or 1.0
            unit = normalize_unit(inv.get("unit") or "ud")[1]
            seen_uses.add(pkey)
            uses.append({"product": inv["product"], "qty": q, "unit": unit})
        for entry in raw.get("missing") or []:
            _add_missing(entry)
        if not uses:
            continue  # receta no anclada al inventario real: se descarta
        servings_raw = raw.get("servings", 1)
        try:
            servings_f = float(servings_raw)
            if servings_f <= 0 or servings_f != servings_f:
                servings_f = 1.0
        except (TypeError, ValueError):
            servings_f = 1.0
        servings = int(servings_f) if servings_f == int(servings_f) else round(servings_f, 2)
        note = clean_name(str(raw.get("note") or ""))
        out.append({"name": name, "uses": uses, "missing": missing,
                    "servings": servings, "note": note})
        seen_names.add(nkey)
        if len(out) >= max_recipes:
            break
    return out


def suggest_recipes(conn: sqlite3.Connection, max_recipes: int = DEFAULT_MAX_RECIPES,
                    on: str | None = None, *, base_url: str | None = None,
                    model: str | None = None, timeout: int | None = None,
                    api_key: str | None = None, transport=None,
                    lang: str | None = None) -> dict:
    """`recipes suggest [--max N]`: recetas con inventario/caducidad (LLM).

    Sin `GROCERCLAW_LLM_URL` (ni base_url) → `ok=False, reason="no_llm"` +
    `expiring_soon` (fallback útil, nunca recetas inventadas).
    """
    from . import llm_extract as llm_svc
    started = time.time()
    try:
        limit = int(max_recipes)
    except (TypeError, ValueError):
        limit = DEFAULT_MAX_RECIPES
    if limit < 1:
        raise ValueError("--max debe ser >= 1")
    today = parse_date(on)
    today_iso = today.isoformat()
    inventory = _inventory_items(conn, today_iso)
    expiring = expiring_fallback(conn, today_iso)
    base = (base_url if base_url is not None
            else os.environ.get("GROCERCLAW_LLM_URL") or "").strip()
    mdl = (model or os.environ.get("GROCERCLAW_LLM_MODEL")
           or llm_svc.DEFAULT_MODEL).strip()
    out: dict = {
        "ok": False, "reason": None, "date": today_iso, "max": limit,
        "inventory_count": len(inventory), "recipes": [], "count": 0,
        "expiring_soon": expiring, "generated_by": None, "model": mdl,
        "latency_ms": 0, "tokens_in": None, "tokens_out": None,
        "cost_usd": None, "action": None, "env": None,
    }
    if not base:
        out["reason"] = "no_llm"
        out["action"] = (
            f"export GROCERCLAW_LLM_URL={llm_svc.DEFAULT_BASE_URL} "
            f"GROCERCLAW_LLM_MODEL={llm_svc.DEFAULT_MODEL}")
        out["env"] = {"GROCERCLAW_LLM_URL": llm_svc.DEFAULT_BASE_URL,
                      "GROCERCLAW_LLM_MODEL": llm_svc.DEFAULT_MODEL}
        out["latency_ms"] = round((time.time() - started) * 1000)
        return out
    llm_timeout = int(timeout or os.environ.get("GROCERCLAW_LLM_TIMEOUT",
                                                DEFAULT_TIMEOUT))
    key = llm_svc.resolve_api_key(api_key)
    payload = build_payload(inventory, today_iso, mdl, limit, lang=lang)
    try:
        if transport is None:
            if key:
                resp = llm_svc._post_json(base, payload, llm_timeout, api_key=key)
            else:
                resp = llm_svc._post_json(base, payload, llm_timeout)
        else:
            resp = transport(base, payload, llm_timeout)
        content, usage = _content_usage(resp)
        data = _parse_json_content(content)
        recipes = normalize_recipes(data, inventory, limit)
        out.update({
            "ok": True, "generated_by": "llm",
            "recipes": recipes, "count": len(recipes),
        })
        ti, to = llm_cost_svc.tokens_from_usage(usage)
        if ti is not None or to is not None:
            out["tokens_in"] = ti
            out["tokens_out"] = to
            out["cost_usd"] = llm_cost_svc.estimate_cost(ti, to, conn=conn)
    except Exception as exc:
        out["reason"] = f"llm_error:{type(exc).__name__}:{str(exc)[:180]}"
    out["latency_ms"] = round((time.time() - started) * 1000)
    return out


def missing_for_meal(conn: sqlite3.Connection, meal: str, *,
                     add_to_cart: bool = False) -> dict:
    """Ingredientes que faltan para una receta guardada o inline."""
    meal_txt = clean_name(meal or "")
    if not meal_txt:
        raise ValueError("Indica la receta o ingredientes en --meal")
    saved = find_recipe(conn, meal_txt)
    if saved:
        source = "saved"
        recipe_name = saved["name"]
        uses = saved["uses"]
    elif ":" in meal_txt:
        source = "inline"
        recipe_name = meal_txt
        uses = parse_uses_spec(meal_txt)
    else:
        raise ValueError(
            f"Receta no encontrada: {meal_txt} (usa `recipe add --name ... "
            "--uses ...` o pasa ingredientes 'producto:cantidad unidad,...')")
    inv_map: dict[str, dict] = {}
    for r in rows(conn.execute(
            "SELECT product, quantity, unit FROM inventory ORDER BY product COLLATE NOCASE")):
        key = normalize_product_name(r["product"])
        unit_code, canon, factor = normalize_unit(r["unit"] or "ud")
        inv_map[key] = {
            "product": r["product"], "qty_canon": float(r["quantity"] or 0) * factor,
            "canon": canon,
        }
    missing: list[dict] = []
    uses_out: list[dict] = []
    for use in uses:
        product = clean_name(use["product"])
        q = _parse_qty(use["qty"]) or 1.0
        canon = normalize_unit(use.get("unit") or "ud")[1]
        uses_out.append({"product": product, "qty": q, "unit": canon})
        inv = inv_map.get(normalize_product_name(product))
        deficit = q
        if inv and inv["canon"] == canon:
            deficit = q - float(inv["qty_canon"])
        if deficit > 1e-9:
            missing.append({"product": product, "qty": qty(deficit),
                            "unit": canon})
    added: list[dict] = []
    if add_to_cart:
        for m in missing:
            item = cart_svc.add_item(
                conn, m["product"], quantity=m["qty"], unit=m["unit"],
                purpose=f"receta: {recipe_name}")
            added.append({"product": m["product"], "qty": m["qty"],
                          "unit": m["unit"], "cart_id": item["id"]})
    cart_items = cart_svc.list_items(conn)
    return {
        "ok": True,
        "meal": recipe_name,
        "meal_source": source,
        "uses": uses_out,
        "missing": missing,
        "missing_count": len(missing),
        "added_to_cart": bool(add_to_cart),
        "added": added,
        "added_count": len(added),
        "cart_count": len(cart_items),
        "cart_total": cart_svc.cart_total(cart_items),
    }
