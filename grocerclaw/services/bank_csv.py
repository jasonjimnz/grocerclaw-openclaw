"""Importación de extractos bancarios/billing CSV (T55) — 100 % local.

- Detecta codificación (utf-8/utf-8-sig/latin-1) y separador `,`/`;`.
- Mapea columnas comunes en español (`Fecha`, `Importe`, `Concepto`/
  `Descripción`/`Detalle`/`Movimiento`).
- Categorización determinista SIN LLM:
  1) `--store-map` (JSON tienda/patrón → categoría) y tienda detectada en la
     descripción (tabla `stores`) → categoría dominante en gastos activos de
     esa tienda (`store_history`);
  2) tabla de patrones `BANK_RULES` commiteada en código (supermercados,
     droguerías, farmacias, restaurantes, transporte, servicios);
  3) resto → categoría `otros` (visible para revisar).
- Duplicados: expense activo con misma fecha+importe+categoría → se salta
  (`skipped_dup`).
- Crea expenses `source='bank_csv'`, `description`, `memo` (descripción
  original) y una entrada `action_log` kind `bank_import` con los ids exactos
  del batch; `undo_bank_import(batch_id)` borra esas filas exactas.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from pathlib import Path

from . import actions
from .core import clean_name, money, rows, tx

FALLBACK_CATEGORY = "otros"
BANK_SOURCE = "bank_csv"

# Tabla de reglas commiteada (categoría → patrones normalizados sin acentos).
BANK_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("alimentacion", (
        "mercadona", "alcampo", "lidl", "carrefour", "dia", "ahorramas",
        "supermercado", "hipermercado", "fruteria", "panaderia", "carniceria",
        "pescaderia", "compra",
    )),
    ("drogueria", (
        "drogueria", "perfumeria", "rossmann", "primor", "arenal",
        "productos de limpieza",
    )),
    ("farmacia", ("farmacia", "parafarmacia", "botica")),
    ("restaurantes", (
        "restaurante", "cafeteria", "bar", "taberna", "cerveceria", "meson",
        "pizzeria", "burger", "mcdonald", "mcdonalds", "telepizza",
        "domino", "dominos",
    )),
    ("transporte", (
        "gasolina", "diesel", "repsol", "cepsa", "bp", "shell", "parking",
        "aparcamiento", "renfe", "metro", "autobus", "taxi", "uber",
        "cabify", "peaje",
    )),
    ("servicios", (
        "iberdrola", "endesa", "naturgy", "holaluz", "luz", "electricidad",
        "gas natural", "gas", "agua", "telefonica", "movistar", "vodafone",
        "orange", "yoigo", "digi", "internet", "fibra", "suministro",
        "seguro", "comunidad",
    )),
]

DATE_ALIASES = (
    "fecha", "fecha operacion", "fecha de operacion", "fecha valor",
    "fecha movimiento", "fecha contable", "fecha transaccion", "date",
)
AMOUNT_ALIASES = (
    "importe", "importe eur", "importe euros", "amount", "monto",
    "cantidad", "valor", "importe movimiento", "importe transaccion",
)
DESC_ALIASES = (
    "concepto", "descripcion", "detalle", "concepto movimiento",
    "descripcion movimiento", "comercio", "concepto operacion", "movimiento",
    "description",
)

_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d")


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _norm(text: str) -> str:
    s = _strip_accents(str(text or "").lower())
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(s.split())


def _tokens(text: str) -> list[str]:
    return _norm(text).split()


def _contains_phrase(tokens: list[str], phrase: list[str]) -> bool:
    if not phrase or len(phrase) > len(tokens):
        return False
    n = len(phrase)
    for i in range(len(tokens) - n + 1):
        if tokens[i:i + n] == phrase:
            return True
    return False


def _decode(raw: bytes) -> tuple[str, str]:
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def _detect_separator(text: str) -> str:
    for line in text.splitlines():
        if not line.strip():
            continue
        counts = {sep: line.count(sep) for sep in (";", ",", "\t")}
        best = max(counts, key=lambda k: counts[k])
        if counts[best] > 0:
            return best
        break
    return ","


def _map_headers(headers: list[str]) -> dict:
    normed = [_norm(h) for h in headers]
    mapping: dict = {"date": None, "amount": None, "description": None}
    idxs: dict = {}

    def pick(aliases, fallback_contains):
        for alias in aliases:
            if alias in normed:
                i = normed.index(alias)
                return i, headers[i]
        for i, h in enumerate(normed):
            if any(tok in h.split() or h.startswith(tok) for tok in fallback_contains):
                return i, headers[i]
        return None

    for key, aliases, fallback in (
            ("date", DATE_ALIASES, ("fecha",)),
            ("amount", AMOUNT_ALIASES, ("importe", "monto", "amount")),
            ("description", DESC_ALIASES,
             ("concepto", "descripcion", "detalle", "movimiento", "comercio"))):
        found = pick(aliases, fallback)
        if found is not None:
            mapping[key] = found[1]
            idxs[key] = found[0]
    missing = [k for k in ("date", "amount", "description")
               if mapping[k] is None]
    if missing:
        raise ValueError(
            "CSV sin columnas requeridas: faltan "
            + ", ".join(missing) + f" (cabeceras: {headers})")
    mapping["indices"] = idxs
    mapping["headers"] = headers
    return mapping


def _parse_date_cell(value) -> str | None:
    txt = str(value or "").strip()
    if not txt:
        return None
    # tolerar fecha+hora en la misma celda
    txt = txt.split(" ")[0].split("T")[0]
    from datetime import datetime
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(txt, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amount_cell(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        f = float(value)
        return abs(money(f)) if f != 0 else None
    txt = str(value).strip()
    if not txt:
        return None
    neg = txt.startswith("(") and txt.endswith(")")
    txt = txt.replace("€", "").replace("$", "").replace("EUR", "").replace("USD", "")
    txt = txt.replace(" ", "").replace("\u00a0", "")
    if txt.startswith("+") or txt.startswith("-"):
        txt = txt[1:]
    txt = re.sub(r"[^0-9.,]", "", txt)
    if not txt:
        return None
    if "." in txt and "," in txt:
        if txt.rfind(",") > txt.rfind("."):
            txt = txt.replace(".", "").replace(",", ".")
        else:
            txt = txt.replace(",", "")
    elif "," in txt:
        # "12,50" decimal; "1,234" (3 decimales) también se interpreta decimal
        txt = txt.replace(",", ".")
    elif "." in txt:
        parts = txt.split(".")
        if len(parts) > 2:
            txt = "".join(parts[:-1]) + "." + parts[-1]
    try:
        f = float(txt)
    except ValueError:
        return None
    if f == 0 or neg and f < 0:
        return None if f == 0 else abs(money(f))
    return abs(money(f))


def _load_store_map(path: str | Path | None) -> dict[str, str]:
    if not path:
        return {}
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"Archivo --store-map no encontrado: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"--store-map JSON inválido: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("--store-map debe ser un objeto JSON {tienda/patrón: categoría}")
    out: dict[str, str] = {}
    for k, v in data.items():
        key = _norm(str(k))
        cat = clean_name(str(v)).lower() if v is not None else ""
        if key and cat:
            out[key] = cat
    return out


def load_csv(path: str | Path) -> dict:
    """Lee y parsea el CSV detectando encoding/separador y cabeceras."""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"Archivo CSV no encontrado: {p}")
    raw = p.read_bytes()
    text, encoding = _decode(raw)
    sep = _detect_separator(text)
    reader = csv.reader(io.StringIO(text), delimiter=sep)
    lines = [r for r in reader]
    # primera fila no vacía = cabecera
    while lines and not any(str(c).strip() for c in lines[0]):
        lines.pop(0)
    if not lines:
        raise ValueError("CSV vacío: falta cabecera")
    headers = [str(h).strip().lstrip("\ufeff") for h in lines[0]]
    column_map = _map_headers(headers)
    idxs = column_map["indices"]
    parsed_rows: list[dict] = []
    for offset, cells in enumerate(lines[1:], start=2):
        if not any(str(c).strip() for c in cells):
            continue
        def _cell(i):
            return cells[i] if i < len(cells) else ""
        date_iso = _parse_date_cell(_cell(idxs["date"]))
        if date_iso is None:
            raise ValueError(
                f"Fila {offset}: fecha inválida {_cell(idxs['date'])!r}")
        amount = _parse_amount_cell(_cell(idxs["amount"]))
        if amount is None or amount <= 0:
            raise ValueError(
                f"Fila {offset}: importe inválido {_cell(idxs['amount'])!r}")
        desc_raw = str(_cell(idxs["description"]) or "").strip()
        parsed_rows.append({
            "line": offset,
            "date": date_iso,
            "amount": money(amount),
            "description": desc_raw,
            "description_clean": clean_name(desc_raw),
        })
    return {
        "path": str(p),
        "filename": p.name,
        "encoding": encoding,
        "separator": sep,
        "column_map": column_map,
        "headers": headers,
        "rows": parsed_rows,
    }


def _store_lookup(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for r in rows(conn.execute("SELECT id, name FROM stores ORDER BY id")):
        norm = _norm(r["name"])
        if norm:
            out.append({"id": int(r["id"]), "name": r["name"],
                        "norm": norm, "tokens": norm.split()})
    out.sort(key=lambda s: (-len(s["norm"]), s["id"]))
    return out


def _detect_store(stores: list[dict], desc_tokens: list[str]) -> dict | None:
    for s in stores:
        if _contains_phrase(desc_tokens, s["tokens"]):
            return s
    return None


def _store_history_category(conn: sqlite3.Connection, store_id: int) -> str | None:
    r = rows(conn.execute(
        "SELECT category, COUNT(*) AS n FROM expenses "
        "WHERE status = 'active' AND store_id = ? AND category IS NOT NULL "
        "AND trim(category) != '' GROUP BY category "
        "ORDER BY n DESC, category COLLATE NOCASE LIMIT 1", (store_id,)))
    if not r:
        return None
    return clean_name(r[0]["category"]).lower()


def _map_lookup(store_map: dict[str, str], store_norm: str | None,
                desc_tokens: list[str]) -> tuple[str | None, str | None]:
    if not store_map:
        return None, None
    if store_norm and store_norm in store_map:
        return store_map[store_norm], store_norm
    for key in sorted(store_map, key=lambda k: (-len(k), k)):
        if _contains_phrase(desc_tokens, key.split()):
            return store_map[key], key
    return None, None


def categorize_bank_row(conn: sqlite3.Connection, row: dict,
                        stores: list[dict], store_map: dict[str, str]) -> dict:
    """Determina store/category (sin LLM): store-map/historial → patrones → otros."""
    desc = row["description"]
    dtokens = _tokens(desc)
    st = _detect_store(stores, dtokens)
    store_name = st["name"] if st else None
    store_id = st["id"] if st else None
    store_norm = st["norm"] if st else None
    category = None
    source = None
    mapped, _key = _map_lookup(store_map, store_norm, dtokens)
    if mapped:
        category, source = mapped, "store_map"
    if category is None and store_id is not None:
        hist = _store_history_category(conn, store_id)
        if hist:
            category, source = hist, "store_history"
    if category is None:
        for cat, patterns in BANK_RULES:
            if any(_contains_phrase(dtokens, p.split()) for p in patterns):
                category, source = cat, "rules"
                break
    if category is None:
        category, source = FALLBACK_CATEGORY, "fallback"
    return {**row, "store": store_name, "store_id": store_id,
            "category": category, "category_source": source}


def _dup_exists(conn: sqlite3.Connection, date_iso: str, amount: float,
                category: str) -> bool:
    r = conn.execute(
        "SELECT 1 FROM expenses WHERE status = 'active' "
        "AND date(created_at) = date(?) AND ROUND(amount, 2) = ROUND(?, 2) "
        "AND category = ? COLLATE NOCASE LIMIT 1",
        (date_iso, float(amount), category)).fetchone()
    return r is not None


def import_csv(conn: sqlite3.Connection, path: str | Path, *,
               dry_run: bool = False,
               store_map_path: str | Path | None = None) -> dict:
    """Importa un CSV bancario (o solo simula con `dry_run=True`)."""
    parsed = load_csv(path)
    store_map = _load_store_map(store_map_path)
    stores = _store_lookup(conn)
    enriched = [categorize_bank_row(conn, row, stores, store_map)
                for row in parsed["rows"]]
    preview = []
    seen: set[tuple] = set()
    categories: dict[str, int] = {}
    totals: dict[str, float] = {}
    skipped_dup = 0
    would_import = 0
    uncategorized = 0
    inserted_ids: list[int] = []
    imported = 0
    batch_id = None

    def _run(do_insert: bool) -> None:
        nonlocal skipped_dup, would_import, uncategorized, imported, batch_id
        if do_insert:
            tx_ctx = tx(conn)
        else:
            from contextlib import nullcontext
            tx_ctx = nullcontext()
        with tx_ctx:
            for row in enriched:
                key = (row["date"], round(float(row["amount"]), 2),
                       row["category"].lower())
                dup = key in seen or _dup_exists(
                    conn, row["date"], row["amount"], row["category"])
                item = {
                    "line": row["line"], "date": row["date"],
                    "amount": row["amount"], "description": row["description"],
                    "store": row["store"], "category": row["category"],
                    "category_source": row["category_source"],
                    "duplicate": dup,
                }
                preview.append(item)
                if dup:
                    skipped_dup += 1
                    continue
                seen.add(key)
                would_import += 1
                if row["category"] == FALLBACK_CATEGORY:
                    uncategorized += 1
                categories[row["category"]] = categories.get(row["category"], 0) + 1
                totals[row["category"]] = money(
                    totals.get(row["category"], 0.0) + row["amount"])
                if do_insert:
                    cur = conn.execute(
                        "INSERT INTO expenses(amount, store_id, category, "
                        "created_at, source, receipt_id, description, memo, status) "
                        "VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 'active')",
                        (row["amount"], row["store_id"], row["category"],
                         f"{row['date']} 12:00:00", BANK_SOURCE,
                         row["description_clean"] or None,
                         row["description"] or None))
                    inserted_ids.append(int(cur.lastrowid))
                    imported += 1
            if do_insert and inserted_ids:
                payload = {
                    "expense_ids": inserted_ids,
                    "rows": len(enriched),
                    "imported": imported,
                    "skipped_dup": skipped_dup,
                    "categories": dict(sorted(categories.items())),
                    "totals": {k: money(v) for k, v in sorted(totals.items())},
                    "file": parsed["filename"],
                    "encoding": parsed["encoding"],
                    "separator": parsed["separator"],
                }
                batch_id = actions.record(conn, "bank_import", payload)

    _run(do_insert=not dry_run)
    out = {
        "rows": len(enriched),
        "imported": imported,
        "skipped_dup": skipped_dup,
        "uncategorized": uncategorized,
        "categories": dict(sorted(categories.items())),
        "totals": {k: money(v) for k, v in sorted(totals.items())},
        "batch_id": batch_id,
        "dry_run": bool(dry_run),
        "would_import": would_import,
        "column_map": {
            "date": parsed["column_map"]["date"],
            "amount": parsed["column_map"]["amount"],
            "description": parsed["column_map"]["description"],
            "indices": parsed["column_map"]["indices"],
        },
        "encoding": parsed["encoding"],
        "separator": parsed["separator"],
        "store_map_used": bool(store_map),
        "preview": preview,
    }
    return out


def undo_bank_import(conn: sqlite3.Connection, batch_id: int) -> dict:
    """Deshace un batch `bank_import`: borra las filas exactas del batch."""
    log = conn.execute(
        "SELECT id, kind, payload_json, undone FROM action_log WHERE id = ?",
        (int(batch_id),)).fetchone()
    if log is None or log[1] != "bank_import":
        raise ValueError(f"Batch de importación no encontrado: {batch_id}")
    if int(log[3]) != 0:
        raise ValueError(f"El batch {batch_id} ya fue deshecho")
    try:
        payload = json.loads(log[2] or "{}")
    except ValueError:
        payload = {}
    ids = [int(i) for i in (payload.get("expense_ids") or [])]
    deleted = 0
    with tx(conn):
        if ids:
            marks = ",".join("?" for _ in ids)
            cur = conn.execute(
                f"DELETE FROM expenses WHERE id IN ({marks}) AND source = ?",
                (*ids, BANK_SOURCE))
            deleted = int(cur.rowcount or 0)
        actions.mark_undone(conn, int(batch_id))
        undo_id = actions.record(conn, "bank_import_undo", {
            "batch_id": int(batch_id), "expense_ids": ids,
            "deleted": deleted,
        })
    return {"undone": True, "batch_id": int(batch_id),
            "deleted": deleted, "expense_ids": ids,
            "action_log_id": undo_id}
