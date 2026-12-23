"""Inventario de casa (`inventory`): productos, cantidades, caducidad."""
from __future__ import annotations

import hashlib
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .core import clean_name, iso, one, parse_date, qty, rows, tx


def _decorate(r: dict) -> dict:
    r["quantity"] = qty(r["quantity"])
    t = r.get("threshold")
    r["threshold"] = float(t) if t is not None else None
    return r


def _row(conn: sqlite3.Connection, product: str) -> dict | None:
    r = one(conn.execute(
        "SELECT product, quantity, unit, threshold, expires_on, updated_at "
        "FROM inventory WHERE product = ? COLLATE NOCASE", (clean_name(product),)))
    return _decorate(r) if r else None


def list_inventory(conn: sqlite3.Connection) -> list[dict]:
    out = rows(conn.execute(
        "SELECT product, quantity, unit, threshold, expires_on, updated_at "
        "FROM inventory ORDER BY product COLLATE NOCASE"))
    return [_decorate(r) for r in out]


def get_item(conn: sqlite3.Connection, product: str) -> dict | None:
    return _row(conn, product)


def set_quantity(conn: sqlite3.Connection, product: str, quantity: float,
                 unit: str | None = None, expires_on: str | None = None) -> dict:
    """Fija la cantidad absoluta de un producto (lo crea si no existe)."""
    name = clean_name(product)
    if not name:
        raise ValueError("El nombre del producto no puede estar vacío")
    value = max(qty(quantity), 0.0)
    current = get_item(conn, name)
    new_unit = clean_name(unit) if unit else (current["unit"] if current else "ud")
    new_expires = iso(expires_on) if expires_on else (current["expires_on"] if current else None)
    with tx(conn):
        conn.execute(
            "INSERT INTO inventory(product, quantity, unit, expires_on, updated_at) "
            "VALUES (?, ?, ?, ?, datetime('now', 'localtime')) "
            "ON CONFLICT(product) DO UPDATE SET "
            "quantity = excluded.quantity, unit = excluded.unit, "
            "expires_on = excluded.expires_on, updated_at = excluded.updated_at",
            (name, value, new_unit, new_expires))
    return _row(conn, name) or {"product": name, "quantity": value, "unit": new_unit,
                                "threshold": None, "expires_on": new_expires,
                                "updated_at": None}


def adjust(conn: sqlite3.Connection, product: str, delta: float,
           unit: str | None = None, expires_on: str | None = None) -> dict:
    """Suma `delta` (puede ser negativo) a la cantidad actual, sin bajar de 0."""
    name = clean_name(product)
    if not name:
        raise ValueError("El nombre del producto no puede estar vacío")
    current = get_item(conn, name)
    base = current["quantity"] if current else 0.0
    new_qty = qty(max(base + float(delta), 0.0))
    return set_quantity(conn, name, new_qty, unit=unit or (current["unit"] if current else None),
                        expires_on=expires_on)


def remove_product(conn: sqlite3.Connection, product: str) -> bool:
    name = clean_name(product)
    with tx(conn):
        cur = conn.execute("DELETE FROM inventory WHERE product = ? COLLATE NOCASE", (name,))
    return cur.rowcount > 0


def set_threshold(conn: sqlite3.Connection, product: str, threshold: float) -> dict:
    """Fija el umbral de stock por producto (0 = nunca avisa; NULL = global)."""
    name = clean_name(product)
    if not name:
        raise ValueError("El nombre del producto no puede estar vacío")
    if not get_item(conn, name):
        raise ValueError(f"Producto no encontrado en inventario: {product}")
    try:
        value = float(threshold)
    except (TypeError, ValueError):
        raise ValueError("El umbral debe ser un número >= 0") from None
    if not math.isfinite(value) or value < 0:
        raise ValueError("El umbral debe ser un número >= 0")
    with tx(conn):
        conn.execute("UPDATE inventory SET threshold = ? WHERE product = ?", (value, name))
    item = get_item(conn, name)
    assert item is not None
    return item


def clear_threshold(conn: sqlite3.Connection, product: str) -> dict:
    """Quita el umbral por producto (vuelve al global low_stock_threshold)."""
    name = clean_name(product)
    if not name:
        raise ValueError("El nombre del producto no puede estar vacío")
    if not get_item(conn, name):
        raise ValueError(f"Producto no encontrado en inventario: {product}")
    with tx(conn):
        conn.execute("UPDATE inventory SET threshold = NULL WHERE product = ?", (name,))
    item = get_item(conn, name)
    assert item is not None
    return item


# --- T61: iCal de caducidades (sin dependencias) --------------------------

def expiry_events(conn: sqlite3.Connection, days: int = 14,
                  on: str | None = None) -> list[dict]:
    """Items con caducidad <= hoy+days (incluye ya caducados), orden estable."""
    try:
        n_days = int(days)
    except (TypeError, ValueError):
        raise ValueError("days debe ser un entero >= 0") from None
    if n_days < 0:
        raise ValueError("days debe ser >= 0")
    today = parse_date(on)
    cutoff = (today + timedelta(days=n_days)).isoformat()
    out: list[dict] = []
    for r in rows(conn.execute(
            "SELECT product, quantity, unit, expires_on FROM inventory "
            "WHERE expires_on IS NOT NULL AND date(expires_on) <= date(?) "
            "ORDER BY date(expires_on) ASC, product COLLATE NOCASE",
            (cutoff,))):
        exp = parse_date(r["expires_on"])
        delta = (exp - today).days
        product = str(r["product"])
        qty_value = qty(r["quantity"])
        unit = r["unit"] or "ud"
        expired = delta < 0
        severity = "critical" if expired else "warning"
        day_txt = f"{exp.day:02d}/{exp.month:02d}"
        summary = (f"CADUCADO: {product}" if expired else
                   f"Consumir/reponer: {product} (cayuca {day_txt})")
        description = (f"Cantidad: {qty_value:g} {unit} · caduca {exp.isoformat()} · "
                       f"días: {delta} · severidad: {severity}")
        uid_seed = f"{product}|{exp.isoformat()}"
        uid = hashlib.sha1(uid_seed.encode("utf-8")).hexdigest() + "@grocerclaw"
        out.append({
            "product": product,
            "quantity": qty_value,
            "unit": unit,
            "expires_on": exp.isoformat(),
            "days_left": delta,
            "expired": expired,
            "severity": severity,
            "summary": summary,
            "description": description,
            "uid": uid,
            "categories": ("REPOSICION,VAL" if expired else "VAL,REPOSICION"),
            "dtstart": exp.strftime("%Y%m%d"),
            "dtend": (exp + timedelta(days=1)).strftime("%Y%m%d"),
        })
    return out


def _ics_escape(value: str) -> str:
    txt = str(value or "")
    txt = txt.replace("\\", "\\\\")
    txt = txt.replace(";", "\\;").replace(",", "\\,")
    txt = txt.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    return txt


def expiry_ical(conn: sqlite3.Connection, days: int = 14,
                out: str | Path | None = None,
                on: str | None = None) -> dict:
    """Genera un `.ics` VCALENDAR/VEVENT de caducidades (T61).

    - Un VEVENT por item con `expires_on <= hoy+days` (incluye caducados);
      `UID` determinista = sha1(product + expiry) + `@grocerclaw`.
    - `DTSTART;VALUE=DATE:YYYYMMDD` en la fecha de caducidad; `SUMMARY`
      `Consumir/reponer: X (cayuca DD/MM)` o `CADUCADO: X`; `DESCRIPTION`
      con qty/unidad/severidad; `CATEGORIES` VAL/REPOSICION.
    - Sin items → `.ics` válido vacío + `warning`.
    - `out`: escribe el `.ics` (crea directorio padre); nunca devuelve/commitea
      datos reales por sí mismo. Devuelve `{ok, events, days, out,
      generated_at, ics, items, warning}`.
    """
    events = expiry_events(conn, days=days, on=on)
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//GrocerClaw//Caducidades T61//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for ev in events:
        lines += [
            "BEGIN:VEVENT",
            f"UID:{ev['uid']}",
            f"DTSTAMP:{dtstamp}",
            f"DTSTART;VALUE=DATE:{ev['dtstart']}",
            f"DTEND;VALUE=DATE:{ev['dtend']}",
            f"SUMMARY:{_ics_escape(ev['summary'])}",
            f"DESCRIPTION:{_ics_escape(ev['description'])}",
            f"CATEGORIES:{ev['categories']}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    ics = "\r\n".join(lines) + "\r\n"
    out_path: str | None = None
    if out is not None:
        out_path = str(Path(out))
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(ics.encode("utf-8"))
    warning = None
    if not events:
        warning = f"Sin caducidades en los próximos {int(days)} días (o ya caducadas)"
    return {
        "ok": True,
        "events": len(events),
        "days": int(days),
        "out": out_path,
        "generated_at": generated_at,
        "ics": ics,
        "items": events,
        "warning": warning,
    }
