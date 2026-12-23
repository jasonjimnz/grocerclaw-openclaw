"""Ajustes simples clave/valor (`settings`) — p. ej. umbrales de alertas."""
from __future__ import annotations

import sqlite3

from .core import rows, tx

DEFAULTS = {
    "low_stock_threshold": "1.0",
    "expiry_days": "7",
    "budget_warn_pct": "75",
    "budget_crit_pct": "90",
    "price_alert_pct": "10",
    "low_stock_show_info": "false",
    "low_stock_limit": "10",
    "smart_expiry_days": "3",
}


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if r is not None:
        return r[0]
    if default is not None:
        return default
    return DEFAULTS.get(key)


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> dict:
    key = str(key).strip()
    if not key:
        raise ValueError("La clave no puede estar vacía")
    with tx(conn):
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)))
    return {"key": key, "value": str(value)}


def list_settings(conn: sqlite3.Connection) -> list[dict]:
    stored = {r["key"]: r["value"] for r in rows(conn.execute(
        "SELECT key, value FROM settings ORDER BY key"))}
    merged = dict(DEFAULTS)
    merged.update(stored)
    return [{"key": k, "value": merged[k], "source": "db" if k in stored else "default"}
            for k in sorted(merged)]


def float_setting(conn: sqlite3.Connection, key: str) -> float:
    raw = get_setting(conn, key)
    try:
        return float(raw) if raw is not None else float(DEFAULTS[key])
    except (TypeError, ValueError):
        return float(DEFAULTS[key])


def bool_setting(conn: sqlite3.Connection, key: str) -> bool:
    raw = get_setting(conn, key)
    if raw is None:
        return False
    return str(raw).strip().lower() in ("1", "true", "yes", "on", "si", "sí")


def int_setting(conn: sqlite3.Connection, key: str, default: int = 0) -> int:
    raw = get_setting(conn, key)
    try:
        return int(float(raw)) if raw is not None else default
    except (TypeError, ValueError):
        return default
