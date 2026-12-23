"""Backup y export del SQLite (T25): copia íntegra + dump CSV/JSON.

- ``backup_db``: copia consistente con ``VACUUM INTO`` (no bloquea la DB
  caliente; escribe un .db nuevo y compacto), verifica ``PRAGMA integrity_check``
  y que los COUNT(*) por tabla coinciden con el origen. Determinista: dos
  backups del mismo estado tienen el mismo SHA-256.
- ``export_db``: dump de todas las tablas a JSON (un fichero por tabla) o CSV
  plano (un .csv por tabla con cabecera), más ``manifest.json`` con filas,
  columnas y ficheros. Solo stdlib (sqlite3, csv, json, hashlib).
- ``restore_hint``: recordatorio de restauración (copiar el .db).
"""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def list_tables(conn: sqlite3.Connection) -> list[str]:
    """Tablas de usuario (excluye sqlite_*), en orden alfabético."""
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")
    return [r[0] for r in cur.fetchall()]


def table_counts(conn: sqlite3.Connection,
                 tables: list[str] | None = None) -> dict[str, int]:
    names = tables if tables is not None else list_tables(conn)
    out: dict[str, int] = {}
    for name in names:
        out[name] = int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
    return out


def _table_data(conn: sqlite3.Connection, table: str) -> tuple[list[str], list[dict]]:
    cur = conn.execute(f'SELECT * FROM "{table}"')
    cols = [d[0] for d in cur.description]
    data = [dict(zip(cols, tuple(r))) for r in cur.fetchall()]
    return cols, data


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_db(conn: sqlite3.Connection, out_path: str | Path,
              overwrite: bool = False) -> dict:
    """Crea una copia íntegra y verificada de la DB con ``VACUUM INTO``."""
    path = Path(out_path)
    if path.exists():
        if not overwrite:
            raise ValueError(f"El backup ya existe: {path} (usa --overwrite)")
        if path.is_dir():
            raise ValueError(f"La ruta de backup es un directorio: {path}")
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        conn.commit()
    except sqlite3.Error:
        pass
    conn.execute("VACUUM INTO ?", (str(path),))

    source_counts = table_counts(conn)
    dest = sqlite3.connect(str(path))
    try:
        integrity = str(dest.execute("PRAGMA integrity_check").fetchone()[0])
        dest_counts = table_counts(dest)
    finally:
        dest.close()
    if integrity != "ok":
        raise RuntimeError(f"integrity_check del backup falló: {integrity}")
    if dest_counts != source_counts:
        raise RuntimeError("los COUNT(*) del backup no coinciden con el origen")
    return {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "integrity": integrity,
        "tables": len(source_counts),
        "counts": dest_counts,
        "total_rows": int(sum(source_counts.values())),
    }


# T35: columnas planificadas de los CSV directos a hoja de cálculo.
PLANNED_COLUMNS = {
    "expenses": ["id", "date", "store", "product", "qty", "unit",
                 "unit_price", "total", "category", "parent", "source",
                 "receipt_id"],
    "inventory": ["product", "store", "qty", "unit", "threshold",
                  "expires_on", "best_price", "last_updated"],
    "prices": ["store", "product", "price", "unit", "size", "unit_price",
               "updated_at"],
    "goals": ["id", "name", "target_amount", "period", "category", "parent",
              "created_at"],
    "receipts": ["id", "date", "store", "applied", "items_count",
                 "image_path", "created_at"],
    "trips": ["id", "store", "finished_at", "total", "items_count"],
    "cart": ["id", "product", "quantity", "unit", "price", "store",
             "purpose", "created_at"],
    "settings": ["key", "value"],
    "action_log": ["id", "kind", "created", "undone"],
}

_TIME_COLS = {"updated_at", "created_at", "finished_at", "at", "created",
              "expires_on", "date"}


def _iso_ts(value):
    """Fecha/hora ISO-8601 (T separador) sin perder fechas ISO ya válidas."""
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) >= 19 and text[10] == " ":
        return text[:10] + "T" + text[11:]
    return text


def _flat_obj(value) -> str:
    """Aplana dict/list a texto legible sin llaves ni corchetes (0 JSON)."""
    if isinstance(value, dict):
        parts = []
        for k, v in value.items():
            if isinstance(v, (dict, list)):
                parts.append(f"{k}=({_flat_obj(v)})")
            else:
                parts.append(f"{k}={_flat_obj(v)}")
        return "; ".join(parts)
    if isinstance(value, list):
        return " | ".join(_flat_obj(v) for v in value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return str(value)
    return str(value)


def _csv_cell(value):
    """Celda plana: fechas ISO, decimales con punto, nunca JSON anidado."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (dict, list)):
        return _flat_obj(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(stripped)
            except (ValueError, TypeError):
                return value
            if isinstance(parsed, (dict, list)):
                return _flat_obj(parsed)
        return value
    return str(value)


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def _generic_csv_rows(conn: sqlite3.Connection,
                      table: str) -> tuple[list[str], list[list]]:
    cols_all = _table_columns(conn, table)
    # Nunca columnas JSON/blob en CSV plano
    cols = [c for c in cols_all if not c.endswith("_json") and c not in ("ocr_text",)]
    cur = conn.execute(f'SELECT {", ".join(chr(34)+c+chr(34) for c in cols)} FROM "{table}"')
    out = []
    for row in cur.fetchall():
        vals = []
        for c, v in zip(cols, row):
            if c in _TIME_COLS or c.endswith("_at"):
                vals.append(_iso_ts(v))
            else:
                vals.append(_csv_cell(v))
        out.append(vals)
    return cols, out


def _parsed_receipts(conn: sqlite3.Connection) -> dict[int, dict]:
    found: dict[int, dict] = {}
    for rid, raw in conn.execute("SELECT id, parsed_json FROM receipts"):
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and "items" in data:
            items = data.get("items") or []
            store = data.get("store") or ""
        elif isinstance(data, list):
            items = data
            store = ""
        else:
            continue
        found[int(rid)] = {"store": store if isinstance(store, str) else "",
                           "items": [i for i in items if isinstance(i, dict)]}
    return found


def _expenses_csv_rows(conn: sqlite3.Connection):
    from .categorize import parent_of
    receipts = _parsed_receipts(conn)
    item_lookup: dict[tuple[int, str], dict] = {}
    for rid, rec in receipts.items():
        for it in rec["items"]:
            prod = str(it.get("product") or "").strip().casefold()
            if prod:
                item_lookup.setdefault((rid, prod), it)
    cols = PLANNED_COLUMNS["expenses"]
    rows_out = []
    for r in conn.execute(
            "SELECT e.id, e.created_at, s.name AS store, e.description, e.amount, "
            "e.category, e.source, e.receipt_id, e.status "
            "FROM expenses e LEFT JOIN stores s ON s.id = e.store_id "
            "ORDER BY e.id"):
        desc = r["description"] or ""
        rid = r["receipt_id"]
        it = item_lookup.get((int(rid), desc.casefold())) if rid is not None and desc else None
        category = r["category"] or ""
        parent = parent_of(category, conn) if category else None
        rows_out.append([
            r["id"], _iso_ts(r["created_at"]), r["store"] or "", desc,
            it.get("qty", "") if it else "",
            it.get("unit", "") if it else "",
            it.get("price", "") if it else "",
            r["amount"], category, parent or "", r["source"] or "",
            rid if rid is not None else "",
        ])
    return cols, rows_out


def _inventory_csv_rows(conn: sqlite3.Connection):
    best: dict[str, tuple[float, str]] = {}
    for r in conn.execute(
            "SELECT s.name AS store, p.product, p.price, p.unit_price, p.store_id "
            "FROM prices p JOIN stores s ON s.id = p.store_id "
            "ORDER BY p.store_id"):
        price = r["unit_price"] if r["unit_price"] is not None else r["price"]
        key = str(r["product"]).casefold()
        if key not in best or float(price) < float(best[key][0]):
            best[key] = (float(price), r["store"] or "")
    cols = PLANNED_COLUMNS["inventory"]
    rows_out = []
    for r in conn.execute(
            "SELECT product, quantity, unit, threshold, expires_on, updated_at "
            "FROM inventory ORDER BY product COLLATE NOCASE"):
        bp = best.get(str(r["product"]).casefold())
        rows_out.append([
            r["product"], bp[1] if bp else "", r["quantity"], r["unit"],
            r["threshold"] if r["threshold"] is not None else "",
            _iso_ts(r["expires_on"]), bp[0] if bp else "",
            _iso_ts(r["updated_at"]),
        ])
    return cols, rows_out


def _custom_csv_rows(conn: sqlite3.Connection, table: str):
    if table == "expenses":
        return _expenses_csv_rows(conn)
    if table == "inventory":
        return _inventory_csv_rows(conn)
    if table == "prices":
        cols = PLANNED_COLUMNS["prices"]
        rows_out = [[r["store"] or "", r["product"], r["price"], r["unit"],
                     r["size"], r["unit_price"], _iso_ts(r["updated_at"])]
                    for r in conn.execute(
                        "SELECT s.name AS store, p.product, p.price, p.unit, p.size, "
                        "p.unit_price, p.updated_at FROM prices p "
                        "LEFT JOIN stores s ON s.id = p.store_id "
                        "ORDER BY s.name COLLATE NOCASE, p.product COLLATE NOCASE")]
        return cols, rows_out
    if table == "goals":
        from .categorize import parent_of
        cols = PLANNED_COLUMNS["goals"]
        rows_out = []
        for r in conn.execute(
                "SELECT id, name, target_amount, period, category, created_at "
                "FROM goals ORDER BY id"):
            cat = r["category"] or ""
            parent = parent_of(cat, conn) if cat else None
            rows_out.append([r["id"], r["name"], r["target_amount"], r["period"],
                             cat, parent or "", _iso_ts(r["created_at"])])
        return cols, rows_out
    if table == "receipts":
        parsed = _parsed_receipts(conn)
        cols = PLANNED_COLUMNS["receipts"]
        rows_out = []
        for r in conn.execute(
                "SELECT id, date, applied, image_path, created_at "
                "FROM receipts ORDER BY id"):
            rec = parsed.get(int(r["id"]), {"store": "", "items": []})
            store = rec["store"]
            if not store:
                sr = conn.execute(
                    "SELECT s.name FROM expenses e LEFT JOIN stores s ON s.id = e.store_id "
                    "WHERE e.receipt_id = ? AND s.name IS NOT NULL LIMIT 1",
                    (r["id"],)).fetchone()
                store = sr[0] if sr else ""
            rows_out.append([r["id"], _iso_ts(r["date"]), store,
                             r["applied"], len(rec["items"]), r["image_path"] or "",
                             _iso_ts(r["created_at"])])
        return cols, rows_out
    if table == "trips":
        cols = PLANNED_COLUMNS["trips"]
        rows_out = [[r["id"], r["store"] or "", _iso_ts(r["finished_at"]),
                     r["total"], r["items_count"]]
                    for r in conn.execute(
                        "SELECT t.id, s.name AS store, t.finished_at, t.total, "
                        "(SELECT COUNT(*) FROM trip_items ti WHERE ti.trip_id = t.id) AS items_count "
                        "FROM trips t LEFT JOIN stores s ON s.id = t.store_id "
                        "ORDER BY t.id")]
        return cols, rows_out
    if table == "cart":
        cols = PLANNED_COLUMNS["cart"]
        rows_out = [[r["id"], r["product"], r["quantity"], r["unit"],
                     r["price"] if r["price"] is not None else "",
                     r["store"] or "", r["purpose"] or "", _iso_ts(r["created_at"])]
                    for r in conn.execute(
                        "SELECT c.id, c.product, c.quantity, c.unit, c.price, "
                        "s.name AS store, c.purpose, c.created_at "
                        "FROM cart c LEFT JOIN stores s ON s.id = c.store_id "
                        "ORDER BY c.id")]
        return cols, rows_out
    if table == "settings":
        cols = PLANNED_COLUMNS["settings"]
        rows_out = [[r["key"], _csv_cell(r["value"])]
                    for r in conn.execute("SELECT key, value FROM settings ORDER BY key")]
        return cols, rows_out
    if table == "action_log":
        cols = PLANNED_COLUMNS["action_log"]
        rows_out = [[r["id"], r["kind"], _iso_ts(r["created"]), r["undone"]]
                    for r in conn.execute(
                        "SELECT id, kind, created, undone FROM action_log ORDER BY id")]
        return cols, rows_out
    return None


def _write_csv(path: Path, cols: list[str], rows_out: list[list]) -> None:
    """CSV plano UTF-8 con BOM (Excel), LF y decimales con punto."""
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(cols)
        for row in rows_out:
            writer.writerow([_csv_cell(v) for v in row])


def export_db(conn: sqlite3.Connection, fmt: str = "json",
              out_dir: str | Path = "export") -> dict:
    """Exporta todas las tablas a `out_dir` en JSON (por tabla) o CSV plano.

    CSV T35: un .csv por tabla con columnas planificadas (expenses, inventory,
    prices, goals, receipts, trips, cart, settings, action_log), fechas
    ISO-8601, decimales con punto, UTF-8 con BOM, sin JSON anidado ni blobs.
    Genera además `manifest.json` y `manifest.csv` (tabla, filas, sha256,
    generado). `export_all` fuerza CSV y manifiesto CSV.
    """
    fmt = str(fmt).lower()
    if fmt not in ("csv", "json"):
        raise ValueError("El formato de export debe ser 'csv' o 'json'")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tables = list_tables(conn)
    manifest_tables: dict[str, dict] = {}
    counts: dict[str, int] = {}
    total_rows = 0
    ext = "json" if fmt == "json" else "csv"
    for table in tables:
        cur = conn.execute(f'SELECT * FROM "{table}"')
        cols_raw = [d[0] for d in cur.description]
        raw_rows = cur.fetchall()
        file_path = out / f"{table}.{ext}"
        if fmt == "json":
            data = [dict(zip(cols_raw, tuple(r))) for r in raw_rows]
            file_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
            cols = cols_raw
            nrows = len(data)
        else:
            custom = _custom_csv_rows(conn, table)
            if custom is not None:
                cols, csv_rows = custom
            else:
                cols, csv_rows = _generic_csv_rows(conn, table)
            _write_csv(file_path, cols, csv_rows)
            nrows = len(csv_rows)
        manifest_tables[table] = {"rows": nrows, "columns": cols,
                                  "file": file_path.name,
                                  "sha256": _sha256(file_path)}
        counts[table] = nrows
        total_rows += nrows
    # comprobación de coherencia frente a COUNT(*) real (misma conexión)
    real_counts = table_counts(conn, tables)
    if real_counts != counts:
        raise RuntimeError("el export no cuadra con COUNT(*) de la DB")
    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z")
    manifest = {
        "format": fmt,
        "generated": generated,
        "tables": manifest_tables,
        "counts": counts,
        "total_rows": total_rows,
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result = {
        "format": fmt,
        "out_dir": str(out),
        "manifest": str(out / "manifest.json"),
        "tables": len(tables),
        "counts": counts,
        "total_rows": total_rows,
    }
    if fmt == "csv":
        manifest_csv = out / "manifest.csv"
        _write_csv(manifest_csv, ["tabla", "filas", "sha256", "generado"],
                   [[t, manifest_tables[t]["rows"], manifest_tables[t]["sha256"],
                     generated] for t in tables])
        result["manifest_csv"] = str(manifest_csv)
    return result


def export_all(conn: sqlite3.Connection, out_dir: str | Path = "export") -> dict:
    """`export all --out dir`: todos los CSV planos + manifest.csv (idempotente)."""
    res = export_db(conn, fmt="csv", out_dir=out_dir)
    res["scope"] = "all"
    return res


def restore_hint(backup_path: str | Path, db_path: str | Path) -> str:
    """Instrucción de restauración (copiar el .db con el bot parado)."""
    return (f"Para restaurar: para el gateway y copia {backup_path} sobre "
            f"{db_path} (conserva el .db antiguo por si acaso).")
