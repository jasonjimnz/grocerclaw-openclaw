"""Recibos (`receipts`): OCR con tesseract, extracción validada y aplicación.

Flujo: `receipt ocr <image>` guarda el recibo con su texto OCR.
El agente (LLM) lee el texto y propone items JSON; tras confirmación,
`receipt apply <id> --items '<json>'` actualiza inventario + gasto.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
from datetime import date as _date
from pathlib import Path

from . import actions
from . import ocr_pre
from .categorize import categorize
from .core import clean_name, money, one, parse_date, qty, rows, tx
from .expenses import add_expense
from .inventory import adjust as adjust_inventory
from .stores import create_store, set_price

TOTAL_RE = re.compile(r"\btotal\b[^\d\n]{0,20}?(\d+(?:[.,]\d{2}))", re.IGNORECASE)
DISCREPANCY_PCT = 2.0
_DATE_DMY = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def parse_purchase_date(ocr_text: str | None) -> str | None:
    """Primera fecha válida del OCR (dd/mm/yyyy o yyyy-mm-dd) en ISO YYYY-MM-DD."""
    text = ocr_text or ""
    for m in _DATE_DMY.finditer(text):
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return _date(y, mo, d).isoformat()
        except ValueError:
            continue
    for m in _DATE_ISO.finditer(text):
        try:
            return _date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            continue
    return None


def _row(conn: sqlite3.Connection, receipt_id: int) -> dict | None:
    r = one(conn.execute(
        "SELECT id, image_path, ocr_text, parsed_json, applied, created_at, date "
        "FROM receipts WHERE id = ?", (receipt_id,)))
    if r:
        r["applied"] = bool(r["applied"])
    return r


def get_receipt(conn: sqlite3.Connection, receipt_id: int) -> dict | None:
    return _row(conn, receipt_id)


def list_receipts(conn: sqlite3.Connection) -> list[dict]:
    out = rows(conn.execute(
        "SELECT id, image_path, ocr_text, parsed_json, applied, created_at, date "
        "FROM receipts ORDER BY id DESC"))
    for r in out:
        r["applied"] = bool(r["applied"])
    return out


def ocr_image(image_path: str | Path, lang: str = "spa+eng",
              timeout: int = 120) -> str:
    """Preprocesa la imagen (PIL) y ejecuta tesseract; devuelve el texto extraído."""
    path = Path(image_path)
    if not path.is_file():
        raise ValueError(f"Imagen no encontrada: {path}")
    binary = shutil.which("tesseract")
    if not binary:
        raise RuntimeError("tesseract no está instalado en este host")
    attempts = [lang]
    if lang != "eng":
        attempts.append("eng")
    pre_path = ocr_pre.preprocess(path)
    target = pre_path if pre_path else str(path)
    last_err = ""
    try:
        for candidate in attempts:
            proc = subprocess.run(
                [binary, target, "stdout", "-l", candidate],
                capture_output=True, text=True, timeout=timeout)
            if proc.returncode == 0:
                return proc.stdout
            last_err = (proc.stderr or "").strip()
    finally:
        if pre_path and os.path.abspath(pre_path) != os.path.abspath(str(path)):
            try:
                os.unlink(pre_path)
            except OSError:
                pass
    raise RuntimeError(f"tesseract falló: {last_err[:400]}")


def ocr_receipt(conn: sqlite3.Connection, image_path: str | Path,
                lang: str = "spa+eng") -> dict:
    """OCR + registro del recibo (sin aplicar). Devuelve el recibo creado."""
    path = str(Path(image_path))
    text = ocr_image(path, lang=lang)
    purchase = parse_purchase_date(text)
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            (path, text, purchase))
        receipt_id = int(cur.lastrowid)  # type: ignore[arg-type]
    receipt = _row(conn, receipt_id)
    assert receipt is not None
    return receipt


def parse_items(raw: str | list | None) -> list[dict]:
    """Valida y normaliza la lista de items extraída por el LLM.

    Formato: `[{"product": "tomate", "qty": 2, "unit": "kg", "price": 1.6}]`
    (`price` = precio por unidad; `quantity`/`name` se aceptan como alias).
    T34: `size` opcional = tamaño del envase en la unidad (p. ej. 500 ml →
    `unit: "ml", size: 500`), default 1.
    """
    if raw is None:
        raise ValueError("Faltan items")
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON de items inválido: {exc}") from exc
    else:
        data = raw
    if isinstance(data, dict) and "items" in data:
        data = data["items"]
    if not isinstance(data, list) or not data:
        raise ValueError("Los items deben ser una lista JSON no vacía")
    out: list[dict] = []
    for idx, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"Item {idx} inválido: se esperaba un objeto")
        name = clean_name(item.get("product") or item.get("name") or "")
        if not name:
            raise ValueError(f"Item {idx}: falta 'product'")
        raw_qty = item.get("qty", item.get("quantity", 1))
        try:
            quantity = qty(raw_qty)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Item {idx}: 'qty' inválido") from exc
        if quantity <= 0:
            raise ValueError(f"Item {idx}: 'qty' debe ser mayor que 0")
        raw_price = item.get("price", 0)
        unpriced = bool(item.get("unpriced")) or raw_price is None
        try:
            price = money(raw_price) if raw_price is not None else 0.0
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Item {idx}: 'price' inválido") from exc
        if price < 0:
            raise ValueError(f"Item {idx}: 'price' no puede ser negativo")
        if price == 0:
            unpriced = True
        unit = clean_name(item.get("unit") or "ud")
        raw_size = item.get("size")
        if raw_size is None:
            size_value = 1.0
        else:
            try:
                size_value = float(raw_size)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Item {idx}: 'size' inválido") from exc
            if size_value <= 0:
                raise ValueError(f"Item {idx}: 'size' debe ser mayor que 0")
        parsed_item = {"product": name, "qty": quantity, "unit": unit,
                       "price": price, "size": size_value,
                       "line_total": money(quantity * price)}
        if unpriced:
            parsed_item["unpriced"] = True
        out.append(parsed_item)
    return out


def declared_total_from_text(ocr_text: str | None) -> float | None:
    """Último importe tras la palabra TOTAL en el texto OCR (None si no hay)."""
    matches = TOTAL_RE.findall(ocr_text or "")
    if not matches:
        return None
    return money(matches[-1].replace(",", "."))


def parse_categories(raw: str | list | None, count: int) -> list[str | None] | None:
    """Valida categorías por item (`--categories`): lista JSON de strings/objetos.

    Devuelve None si no se pasan categorías (modo legacy: 1 solo gasto).
    Las entradas vacías/null se devuelven como ``None`` y se autocompletan con
    ``categorize`` al aplicar (T28); una longitud distinta sigue siendo error.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON de categorías inválido: {exc}") from exc
    else:
        data = raw
    if isinstance(data, dict) and "categories" in data:
        data = data["categories"]
    if not isinstance(data, list):
        raise ValueError("categories debe ser una lista JSON")
    if len(data) != count:
        raise ValueError(f"categories tiene {len(data)} entradas y hay {count} items")
    out: list[str | None] = []
    for idx, entry in enumerate(data):
        if isinstance(entry, dict):
            entry = entry.get("category") or entry.get("name")
        if entry is None:
            out.append(None)
            continue
        if not isinstance(entry, str):
            raise ValueError(f"Categoría {idx} inválida")
        name = clean_name(entry)
        out.append(name if name else None)
    return out


def _allocate(total: float, weights: list[float]) -> list[float]:
    """Reparte `total` (€) proporcionalmente a `weights` en céntimos exactos.

    Garantiza que la suma de los importes asignados == total (redondeo por
    resto mayor). Si todos los pesos son 0, reparte a partes iguales.
    """
    n = len(weights)
    if n == 0:
        return []
    total_cents = int(round(total * 100))
    weight_sum = sum(max(float(w), 0.0) for w in weights)
    eff = [max(float(w), 0.0) for w in weights] if weight_sum > 0 else [1.0] * n
    eff_sum = sum(eff)
    raw = [total_cents * w / eff_sum for w in eff]
    floors = [int(x) for x in raw]
    remainder = total_cents - sum(floors)
    order = sorted(range(n), key=lambda i: (-(raw[i] - floors[i]), i))
    for i in order[:remainder]:
        floors[i] += 1
    return [round(c / 100.0, 2) for c in floors]


def apply_receipt(conn: sqlite3.Connection, receipt_id: int, items: str | list,
                  category: str = "alimentacion", store: str | None = None,
                  total: float | None = None,
                  categories: str | list | None = None,
                  date: str | None = None,
                  *, log_kind: str = "receipt_apply",
                  batch_meta: dict | None = None,
                  tokens_in: int | None = None,
                  tokens_out: int | None = None,
                  cost_usd: float | None = None) -> dict:
    """Aplica los items de un recibo: inventario + gasto(s) + precios + parsed_json.

    - ``total``: importe real pagado (promociones/descuentos). Si se omite, la
      suma de líneas.
    - ``categories``: lista JSON de categorías por item (alineada con ``items``).
      - Sin ``categories`` → **modo legacy**: 1 solo gasto por ``total``
        (comportamiento anterior, compatible hacia atrás).
      - Con ``categories`` → **itemizado (F5)**: un gasto por item (mismo
        ``receipt_id``, ``source='receipt'``, ``description`` = producto,
        ``category`` = la del item). Si ``total`` difiere de la suma de líneas
        (promoción), el importe pagado se reparte proporcionalmente entre los
        items (suma exacta en céntimos) y la discrepancia queda en
        ``reconciliation``; en ``parsed_json`` cada item guarda ``category`` y
        ``expense_amount``.
    - Auto-precio (F5): si hay tienda, actualiza ``prices`` (store×producto)
      con el precio unitario del recibo (items con precio > 0).
    - Aviso >2 %: compara la suma de líneas con el total declarado en el OCR
      (`TOTAL …`) o, si no existe, con el total pagado; devuelve
      ``reconciliation.warning`` y ``warnings`` (no bloquea la aplicación).
    - ``date`` (YYYY-MM-DD, T38): fija la fecha de compra del recibo y el
      ``created_at`` de sus gastos (mediodía) para fixtures/backfill
      deterministas; si se omite se mantiene el comportamiento por OCR/hoy.

    Un recibo solo puede aplicarse una vez (protección ante doble gasto).
    """
    date_iso = parse_date(date).isoformat() if date else None
    created_override = f"{date_iso} 12:00:00" if date_iso else None
    receipt = _row(conn, receipt_id)
    if not receipt:
        raise ValueError(f"Recibo no encontrado: {receipt_id}")
    if receipt["applied"]:
        raise ValueError(f"El recibo {receipt_id} ya fue aplicado")
    parsed = parse_items(items)
    cats = parse_categories(categories, len(parsed))
    itemized = cats is not None
    lines_total = money(sum(i["line_total"] for i in parsed))
    paid_total = money(total) if total is not None else lines_total
    if paid_total <= 0:
        raise ValueError("El importe total debe ser mayor que 0")
    store_obj = create_store(conn, store) if store else None
    store_name = store_obj["name"] if store_obj else None

    declared = declared_total_from_text(receipt.get("ocr_text"))
    reference = declared if declared is not None else paid_total
    diff_abs = money(abs(lines_total - reference))
    diff_pct = round(diff_abs / reference * 100.0, 2) if reference > 0 else 0.0
    warning = diff_pct > DISCREPANCY_PCT
    reconciliation = {
        "lines_total": lines_total,
        "paid_total": paid_total,
        "declared_total": declared,
        "reference_total": reference,
        "difference": money(lines_total - reference),
        "difference_pct": diff_pct,
        "threshold_pct": DISCREPANCY_PCT,
        "warning": warning,
        "method": ("proportional" if itemized and paid_total != lines_total else "none"),
        "message": (
            f"La suma de items ({lines_total:.2f} €) difiere un {diff_pct}% "
            f"(> {DISCREPANCY_PCT:g}%) del total del recibo ({reference:.2f} €)"
            if warning else None),
    }
    warnings = [reconciliation["message"]] if warning else []

    # Snapshot previo para poder deshacer (action_log)
    inv_before: dict[str, dict | None] = {}
    seen_products: dict[str, str] = {}
    for it in parsed:
        seen_products.setdefault(it["product"].casefold(), it["product"])
    for key, display in seen_products.items():
        row = one(conn.execute(
            "SELECT product, quantity, unit, expires_on FROM inventory "
            "WHERE product = ? COLLATE NOCASE", (display,)))
        inv_before[key] = dict(row) if row else None
    receipt_prev = {"applied": bool(receipt["applied"]),
                    "parsed_json": receipt["parsed_json"],
                    "date": receipt.get("date")}

    # Inventario (siempre suma las líneas reales)
    inventory_out = []
    for it in parsed:
        updated = adjust_inventory(conn, it["product"], it["qty"], unit=it["unit"])
        inventory_out.append({"product": updated["product"],
                              "quantity": updated["quantity"],
                              "unit": updated["unit"], "delta": it["qty"]})

    # Auto-precio store×producto: precio bruto + unidad/tamaño (T34) →
    # unit_price = price/(size×factor)
    prices_updated = []
    if store_obj:
        for it in parsed:
            if it["price"] > 0:
                r = set_price(conn, store_name, it["product"], it["price"],
                              unit=it["unit"], size=it.get("size", 1.0))
                prices_updated.append(r)

    expenses_out: list[dict] = []
    expense = None
    if itemized:
        amounts = _allocate(paid_total, [i["line_total"] for i in parsed])
        for it, cat, amt in zip(parsed, cats or [], amounts):
            cat_source = "provided"
            if not cat:
                # T28: el LLM/entrada no trajo categoría → auto-categorizar
                cat, cat_source = categorize(description=it["product"],
                                             products=[it["product"]],
                                             store=store_name, db=conn)
            it["category"] = cat
            it["category_source"] = cat_source
            it["expense_amount"] = amt
            if amt <= 0:
                continue  # item sin importe asignable (0 €) → no genera gasto
            e = add_expense(conn, amt, store=store_name, category=cat,
                            source="receipt", description=it["product"],
                            created_at=created_override)
            with tx(conn):
                conn.execute("UPDATE expenses SET receipt_id = ? WHERE id = ?",
                             (receipt_id, e["id"]))
            e = dict(e)
            e["receipt_id"] = receipt_id
            expenses_out.append(e)
    else:
        e = add_expense(conn, paid_total, store=store_name, category=category,
                        source="receipt", created_at=created_override)
        with tx(conn):
            conn.execute("UPDATE expenses SET receipt_id = ? WHERE id = ?",
                         (receipt_id, e["id"]))
        e = dict(e)
        e["receipt_id"] = receipt_id
        expense = e
        expenses_out.append(e)
    expense_total = money(sum(e["amount"] for e in expenses_out))

    purchase = date_iso or receipt.get("date") or parse_purchase_date(receipt.get("ocr_text"))
    apply_payload = {
        "receipt_id": receipt_id,
        "image_path": receipt.get("image_path"),
        "itemized": itemized,
        "items": parsed,
        "expense_ids": [e["id"] for e in expenses_out],
        "expense_total": expense_total,
        "total": paid_total,
        "inventory_before": inv_before,
        "receipt_prev": receipt_prev,
        "store": store_name,
    }
    if batch_meta:
        apply_payload["batch"] = batch_meta
    with tx(conn):
        conn.execute(
            "UPDATE receipts SET parsed_json = ?, applied = 1, "
            "date = COALESCE(?, date, ?) WHERE id = ?",
            (json.dumps(parsed, ensure_ascii=False, sort_keys=True), date_iso,
             purchase, receipt_id))
        apply_log_id = actions.record(conn, log_kind, apply_payload,
                                      tokens_in=tokens_in, tokens_out=tokens_out,
                                      cost_usd=cost_usd)
    updated_receipt = _row(conn, receipt_id)
    return {
        "receipt": updated_receipt,
        "itemized": itemized,
        "items": parsed,
        "items_count": len(parsed),
        "total": paid_total,
        "lines_total": lines_total,
        "expense": expense,
        "expenses": expenses_out,
        "expenses_count": len(expenses_out),
        "expense_total": expense_total,
        "inventory": inventory_out,
        "prices_updated": prices_updated,
        "prices_updated_count": len(prices_updated),
        "reconciliation": reconciliation,
        "warnings": warnings,
        "action_log_id": apply_log_id,
        "action_log_kind": log_kind,
        "category_sources": [
            {"product": it["product"], "category": it.get("category"),
             "source": it.get("category_source")}
            for it in parsed
        ] if itemized else [],
    }


def _latest_apply_log(conn: sqlite3.Connection,
                      receipt_id: int) -> dict | None:
    """Última entrada no deshecha receipt_apply / receipt_apply_batch del recibo."""
    for r in rows(conn.execute(
            "SELECT id, kind, payload_json, created, undone, tokens_in, "
            "tokens_out, cost_usd FROM action_log "
            "WHERE kind IN ('receipt_apply', 'receipt_apply_batch') "
            "AND undone = 0 ORDER BY id DESC")):
        try:
            payload = json.loads(r["payload_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if int(payload.get("receipt_id", -1)) == int(receipt_id):
            r["payload"] = payload
            del r["payload_json"]
            r["undone"] = bool(r["undone"])
            return r
    return None


def _batch_norm(text: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(text or "").lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(s.split())


def _batch_detect_store(conn: sqlite3.Connection, text: str) -> str | None:
    toks = _batch_norm(text).split()
    best = None
    for r in rows(conn.execute("SELECT name FROM stores ORDER BY id")):
        name_toks = _batch_norm(r["name"]).split()
        if not name_toks:
            continue
        found = any(toks[i:i + len(name_toks)] == name_toks
                    for i in range(len(toks) - len(name_toks) + 1))
        if found and (best is None or len(name_toks) > len(best[1])):
            best = (r["name"], name_toks)
    return best[0] if best else None


def batch_receipt(conn: sqlite3.Connection, image_path: str | Path, *,
                  store: str | None = None, apply: bool = False,
                  transport=None, ocr_fn=None, base_url: str | None = None,
                  model: str | None = None, timeout: int | None = None,
                  api_key: str | None = None, date: str | None = None,
                  vision_check=None) -> dict:
    """T56 `receipt batch <foto>`: OCR + extracción LLM → preview o apply.

    Sin `apply=True` (preview) NO escribe nada; con `apply=True` crea UNA fila
    receipts + aplica itemizado (como un recibo) con action_log
    `receipt_apply_batch` reversible con `receipt undo <receipt_id/batch_id>`.
    Items sin precio legible se marcan `unpriced` y se aplican sin precio
    (price=0, nunca se inventa precio).
    """
    from . import llm_extract as llm_svc
    from . import llm_cost as llm_cost_svc

    path = Path(image_path)
    if not path.is_file():
        raise ValueError(f"Imagen no encontrada: {path}")
    # F6 (usuario 2026-12-23): routing vision-first — si el LLM declarado
    # soporta visión (GET /models `supports_vision`, como en flyers) se
    # extrae DIRECTO de la imagen ANTES que OCR; si no, OCR tesseract.
    # `vision_check`: None → auto (probe) | bool → forzado | callable →
    # custom (mismo contrato que flyers.flyer_extract). Si el camino visión
    # falla (API/JSON) se cae al camino OCR.
    ocr_text = ""
    extraction_path = None
    llm_res = None
    ak = api_key  # alias local compartido por ambos caminos
    if vision_check is None:
        from . import flyers as flyers_svc
        vbase = (base_url or os.environ.get("GROCERCLAW_LLM_URL")
                 or llm_svc.DEFAULT_BASE_URL)
        vmodel = (model or os.environ.get("GROCERCLAW_LLM_MODEL")
                  or llm_svc.DEFAULT_MODEL)
        vision_info = flyers_svc.model_vision_info(vbase, vmodel, timeout=5,
                                                   api_key=ak)
        is_vision = bool(vision_info.get("supported"))
    elif callable(vision_check):
        vc = vision_check(base_url, model)
        vision_info = vc if isinstance(vc, dict) else {"supported": bool(vc)}
        is_vision = bool(vision_info.get("supported"))
    else:
        vision_info = {"supported": bool(vision_check)}
        is_vision = bool(vision_check)
    if is_vision:
        try:
            llm_res = llm_svc.extract_receipt_image(
                str(path), base_url=base_url, model=model, timeout=timeout,
                transport=transport, api_key=ak)
            extraction_path = "vision_llm"
        except Exception:  # visión falló → caer al camino OCR
            llm_res = None
    if llm_res is None:
        ocr_text = (ocr_fn(str(path)) if ocr_fn is not None
                    else ocr_image(str(path), lang="spa+eng"))
        if not (ocr_text or "").strip():
            raise ValueError("OCR no extrajo texto del recibo"
                             + (" (y el camino visión falló)" if is_vision else ""))
        llm_res = llm_svc.extract_receipt_text(
            ocr_text, base_url=base_url, model=model, timeout=timeout,
            transport=transport, api_key=ak)
        extraction_path = llm_res.get("extraction_path") or "ocr_llm"
    ext = llm_res.get("extraction") or {}
    raw_items = ext.get("items") if isinstance(ext.get("items"), list) else []
    ext_total = money(ext.get("total") or 0)
    declared = declared_total_from_text(ocr_text)

    arg_date = parse_date(date).isoformat() if date else None
    ext_date = None
    if ext.get("date"):
        try:
            ext_date = parse_date(str(ext.get("date"))).isoformat()
        except ValueError:
            ext_date = parse_purchase_date(str(ext.get("date")))
    ocr_date = parse_purchase_date(ocr_text)
    batch_date = arg_date or ext_date or ocr_date

    resolved_store = clean_name(store) if store else None
    if not resolved_store and ext.get("store"):
        resolved_store = clean_name(ext.get("store"))
    if not resolved_store:
        resolved_store = _batch_detect_store(conn, ocr_text)

    preview_items: list[dict] = []
    apply_items: list[dict] = []
    apply_cats: list[str | None] = []
    unpriced_products: list[str] = []
    lines_total = 0.0
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        product = clean_name(str(raw.get("product") or ""))
        if not product:
            continue
        try:
            q = float(raw.get("qty", raw.get("quantity", 1)) or 1)
        except (TypeError, ValueError):
            q = 1.0
        if q <= 0:
            q = 1.0
        q = qty(q)
        unit = clean_name(str(raw.get("unit") or "ud")) or "ud"
        raw_price = raw.get("price")
        unpriced = bool(raw.get("unpriced")) or raw_price is None
        price_val = 0.0
        if not unpriced:
            try:
                price_val = money(float(str(raw_price).replace(",", ".")))
            except (TypeError, ValueError):
                unpriced = True
                price_val = 0.0
            if price_val <= 0:
                unpriced = True
                price_val = 0.0
        line_total = 0.0 if unpriced else money(q * price_val)
        lines_total = money(lines_total + line_total)
        if unpriced:
            unpriced_products.append(product)
        raw_cat = raw.get("category")
        cat_clean = clean_name(str(raw_cat)).lower() if raw_cat else None
        if cat_clean:
            prev_cat, prev_src = cat_clean, "provided"
        else:
            prev_cat, prev_src = categorize(description=product,
                                            products=[product],
                                            store=resolved_store, db=conn)
        try:
            size_v = float(raw.get("size") or 1)
        except (TypeError, ValueError):
            size_v = 1.0
        preview_items.append({
            "product": product,
            "qty": q,
            "quantity": q,
            "unit": unit,
            "price": None if unpriced else price_val,
            "unit_price": None if unpriced else price_val,
            "unpriced": bool(unpriced),
            "line_total": line_total,
            "category": prev_cat,
            "category_source": prev_src,
        })
        apply_item = {"product": product, "qty": q, "unit": unit,
                      "price": 0.0 if unpriced else price_val,
                      "size": size_v}
        if unpriced:
            apply_item["unpriced"] = True
        apply_items.append(apply_item)
        apply_cats.append(cat_clean)

    total = ext_total if ext_total > 0 else (
        money(declared) if declared is not None else lines_total)
    reference = money(declared) if declared is not None else total
    diff_abs = money(abs(lines_total - reference))
    diff_pct = round(diff_abs / reference * 100.0, 2) if reference > 0 else 0.0
    warning = diff_pct > DISCREPANCY_PCT
    message = (
        f"La suma de items ({lines_total:.2f} €) difiere un {diff_pct}% "
        f"(> {DISCREPANCY_PCT:g}%) del total del recibo ({reference:.2f} €)"
        if warning else None)
    reconciliation = {
        "lines_total": lines_total,
        "paid_total": total,
        "declared_total": declared,
        "reference_total": reference,
        "difference": money(lines_total - reference),
        "difference_pct": diff_pct,
        "threshold_pct": DISCREPANCY_PCT,
        "warning": warning,
        "method": ("proportional" if total != lines_total else "none"),
        "message": message,
    }
    warnings = [message] if warning else []
    if unpriced_products:
        warnings.append(
            f"{len(unpriced_products)} item(s) sin precio legible (unpriced): "
            "se aplicarán sin precio (no se inventa precio)")

    tokens_in, tokens_out = llm_cost_svc.tokens_from_usage(llm_res.get("usage"))
    cost_usd = None
    if tokens_in is not None or tokens_out is not None:
        cost_usd = llm_cost_svc.estimate_cost(tokens_in, tokens_out, conn=conn)
    extraction_info = {
        "source": llm_res.get("source"),
        "schema_valid": llm_res.get("schema_valid"),
        "model": llm_res.get("model"),
        "errors": llm_res.get("errors") or [],
        "fallback_reason": llm_res.get("fallback_reason"),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": cost_usd,
        "usage": llm_res.get("usage"),
    }
    base_out = {
        "batch": True,
        "store": resolved_store,
        "date": batch_date,
        "ocr_text": ocr_text,
        "currency": ext.get("currency") or "EUR",
        "total": total,
        "declared_total": declared,
        "reference_total": reference,
        "lines_total": lines_total,
        "difference": reconciliation["difference"],
        "difference_pct": diff_pct,
        "threshold_pct": DISCREPANCY_PCT,
        "warning": warning,
        "reconciliation": reconciliation,
        "warnings": warnings,
        "unpriced_count": len(unpriced_products),
        "unpriced_items": unpriced_products,
        "extraction_path": extraction_path,
        "extraction": extraction_info,
    }
    if not apply:
        return {
            **base_out,
            "applied": False,
            "dry_run": True,
            "requires_confirmation": True,
            "receipt_id": None,
            "batch_id": None,
            "items": preview_items,
            "items_count": len(preview_items),
        }

    # --apply: UNA fila receipts + aplicación itemizada + action_log batch
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            (str(path), ocr_text, batch_date))
        rid = int(cur.lastrowid)
    batch_meta = {
        "batch": True,
        "extraction": {k: extraction_info.get(k) for k in (
            "source", "schema_valid", "model", "fallback_reason",
            "tokens_in", "tokens_out", "cost_usd")},
        "ocr_chars": len(ocr_text),
        "unpriced_items": unpriced_products,
    }
    try:
        res = apply_receipt(
            conn, rid, apply_items, store=resolved_store,
            total=(total if total > 0 else None), categories=apply_cats,
            date=batch_date, log_kind="receipt_apply_batch",
            batch_meta=batch_meta, tokens_in=tokens_in,
            tokens_out=tokens_out, cost_usd=cost_usd)
    except Exception:
        cur_rec = _row(conn, rid)
        if cur_rec and not cur_rec["applied"]:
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
        **base_out,
        "applied": True,
        "dry_run": False,
        "requires_confirmation": False,
        "receipt_id": rid,
        "batch_id": rid,
        "action_log_id": res["action_log_id"],
        "action_log_kind": res.get("action_log_kind", "receipt_apply_batch"),
        "items": applied_items,
        "items_count": res["items_count"],
        "receipt": res["receipt"],
        "expenses": res["expenses"],
        "expenses_count": res["expenses_count"],
        "expense_total": res["expense_total"],
        "inventory": res["inventory"],
        "prices_updated": res["prices_updated"],
        "prices_updated_count": res["prices_updated_count"],
        "reconciliation": res["reconciliation"],
        "warnings": res["warnings"] + ([warnings[-1]] if unpriced_products else []),
        "total": res["total"],
        "lines_total": res["lines_total"],
        "difference": res["reconciliation"]["difference"],
        "difference_pct": res["reconciliation"]["difference_pct"],
        "warning": res["reconciliation"]["warning"],
        "warning_message": res["reconciliation"]["message"],
        "category_sources": res["category_sources"],
    }


def undo_receipt(conn: sqlite3.Connection, receipt_id: int) -> dict:
    """Deshace la aplicación de un recibo de forma atómica y auditada.

    - Marca ``expenses.status='undone'`` los gastos del recibo (NO los borra) e
      inserta un gasto de anulación auditado (``status='undone'``, importe
      negativo, descripción «ANULACIÓN recibo #N»).
    - Revierte del inventario las cantidades aplicadas (resta, clamp ≥0).
    - Vuelve a dejar ``receipts.applied=0`` (y restaura ``parsed_json``/``date``
      previos si hay action_log).
    - Registra ``receipt_undo`` en ``action_log`` y marca el ``receipt_apply``
      original como ``undone=1``.
    """
    receipt = _row(conn, receipt_id)
    if not receipt:
        raise ValueError(f"Recibo no encontrado: {receipt_id}")
    if not receipt["applied"]:
        raise ValueError(f"El recibo {receipt_id} no está aplicado (nada que deshacer)")
    log = _latest_apply_log(conn, receipt_id)
    inv_before = None
    if log:
        payload = log["payload"]
        apply_log_id = log["id"]
        items = payload.get("items") or []
        expense_ids = [int(i) for i in payload.get("expense_ids") or []]
        inv_before = payload.get("inventory_before")
        receipt_prev = payload.get("receipt_prev") or {
            "applied": False, "parsed_json": receipt["parsed_json"],
            "date": receipt.get("date")}
    else:
        # Compatibilidad con recibos aplicados antes de existir action_log
        apply_log_id = None
        raw_items = json.loads(receipt["parsed_json"] or "[]")
        if isinstance(raw_items, dict):
            raw_items = raw_items.get("items", [])
        items = raw_items if isinstance(raw_items, list) else []
        expense_ids = [int(r["id"]) for r in rows(conn.execute(
            "SELECT id FROM expenses WHERE receipt_id = ? AND status = 'active' "
            "ORDER BY id", (receipt_id,)))]
        receipt_prev = {"applied": False, "parsed_json": receipt["parsed_json"],
                        "date": receipt.get("date")}

    active_rows = []
    for eid in expense_ids:
        row = one(conn.execute(
            "SELECT id, amount, store_id, category FROM expenses "
            "WHERE id = ? AND receipt_id = ? AND status = 'active'",
            (eid, receipt_id)))
        if row:
            active_rows.append(row)
    if not active_rows:
        active_rows = rows(conn.execute(
            "SELECT id, amount, store_id, category FROM expenses "
            "WHERE receipt_id = ? AND status = 'active' ORDER BY id", (receipt_id,)))
    if not active_rows:
        raise ValueError(f"No hay gastos activos del recibo {receipt_id} que anular")

    total_reverted = money(sum(float(r["amount"]) for r in active_rows))
    first = active_rows[0]
    # Del deltas de inventario a revertir (agregado por producto)
    deltas: dict[str, float] = {}
    display: dict[str, str] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        product = clean_name(it.get("product") or "")
        if not product:
            continue
        key = product.casefold()
        display.setdefault(key, product)
        deltas[key] = deltas.get(key, 0.0) + float(it.get("qty", it.get("quantity", 0)) or 0)

    inv_reverted = []
    with tx(conn):
        for row in active_rows:
            conn.execute("UPDATE expenses SET status = 'undone' WHERE id = ?", (row["id"],))
        # Gasto de anulación auditado (INSERT, status='undone', importe negativo)
        cur = conn.execute(
            "INSERT INTO expenses(amount, store_id, category, created_at, source, "
            "receipt_id, description, status) "
            "VALUES (?, ?, ?, datetime('now', 'localtime'), 'receipt', ?, ?, 'undone')",
            (money(-total_reverted), first["store_id"], first["category"],
             receipt_id, f"ANULACIÓN recibo #{receipt_id}"))
        audit_expense_id = int(cur.lastrowid)
        for key, qty_delta in deltas.items():
            inv_row = one(conn.execute(
                "SELECT product, quantity, unit, expires_on FROM inventory "
                "WHERE product = ? COLLATE NOCASE", (display[key],)))
            if isinstance(inv_before, dict) and key in inv_before:
                snap = inv_before[key]
                if snap is None:
                    # el producto no existía antes de aplicar el recibo: se quita
                    if inv_row:
                        conn.execute("DELETE FROM inventory WHERE product = ? COLLATE NOCASE",
                                     (inv_row["product"],))
                    inv_reverted.append({"product": display[key],
                                         "qty_reverted": qty_delta,
                                         "action": "removed"})
                else:
                    before_q = float(snap.get("quantity", 0) or 0)
                    conn.execute(
                        "UPDATE inventory SET quantity = ?, unit = ?, expires_on = ?, "
                        "updated_at = datetime('now', 'localtime') "
                        "WHERE product = ? COLLATE NOCASE",
                        (before_q, snap.get("unit", "ud"), snap.get("expires_on"),
                         snap.get("product", display[key])))
                    inv_reverted.append({"product": snap.get("product", display[key]),
                                         "qty_reverted": qty_delta,
                                         "action": "restored",
                                         "quantity_before_undo": float(inv_row["quantity"]) if inv_row else None,
                                         "quantity_after": before_q})
                continue
            if not inv_row:
                continue
            before_q = float(inv_row["quantity"])
            after_q = max(0.0, round(before_q - qty_delta, 3))
            if after_q == 0 and inv_before is None:
                # fallback legacy: si el apply creó la fila (sin snapshot), 0 → se quita
                conn.execute("DELETE FROM inventory WHERE product = ? COLLATE NOCASE",
                             (inv_row["product"],))
            else:
                conn.execute(
                    "UPDATE inventory SET quantity = ?, updated_at = datetime('now', 'localtime') "
                    "WHERE product = ? COLLATE NOCASE", (after_q, inv_row["product"]))
            inv_reverted.append({"product": inv_row["product"],
                                 "qty_reverted": qty_delta,
                                 "quantity_before_undo": before_q,
                                 "quantity_after": after_q})
        prev = receipt_prev or {}
        conn.execute(
            "UPDATE receipts SET applied = ?, parsed_json = ?, date = ? WHERE id = ?",
            (1 if prev.get("applied") else 0, prev.get("parsed_json"),
             prev.get("date", receipt.get("date")), receipt_id))
        if apply_log_id:
            actions.mark_undone(conn, apply_log_id)
        undo_log_id = actions.record(conn, "receipt_undo", {
            "receipt_id": receipt_id,
            "expense_ids": [r["id"] for r in active_rows],
            "audit_expense_id": audit_expense_id,
            "expense_total_reverted": total_reverted,
            "inventory_reverted": inv_reverted,
            "apply_log_id": apply_log_id,
        })
    return {
        "receipt_id": receipt_id,
        "undone": True,
        "expenses_marked_undone": len(active_rows),
        "expense_total_reverted": total_reverted,
        "audit_expense_id": audit_expense_id,
        "inventory_reverted": inv_reverted,
        "receipt": _row(conn, receipt_id),
        "action_log_id": undo_log_id,
        "apply_log_id": apply_log_id,
    }
