"""Utilidades comunes de servicios: transacciones, filas como dict, fechas."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Iterator


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Commit al salir sin excepción; rollback si hay error."""
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def rows(cur: sqlite3.Cursor) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def one(cur: sqlite3.Cursor) -> dict | None:
    r = cur.fetchone()
    return dict(r) if r else None


def clean_name(value: str) -> str:
    """Normaliza nombres: espacios colapsados, sin recortar mayúsculas."""
    return " ".join(str(value).strip().split())


def norm(value: str) -> str:
    """Clave de comparación case-insensitive."""
    return clean_name(value).lower()


def parse_date(value: str | date | None) -> date:
    """Acepta 'YYYY-MM-DD' o date; None = hoy."""
    if value is None:
        return date.today()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()


def iso(value: str | date | None) -> str:
    return parse_date(value).isoformat()


def week_bounds(on: str | date | None = None) -> tuple[str, str]:
    """Lunes y domingo (ISO) de la semana de la fecha dada."""
    d = parse_date(on)
    monday = d - timedelta(days=d.weekday())
    return monday.isoformat(), (monday + timedelta(days=6)).isoformat()


def month_bounds(on: str | date | None = None) -> tuple[str, str]:
    """Primer y último día (ISO) del mes de la fecha dada."""
    d = parse_date(on)
    first = d.replace(day=1)
    if first.month == 12:
        nxt = first.replace(year=first.year + 1, month=1)
    else:
        nxt = first.replace(month=first.month + 1)
    last = nxt - timedelta(days=1)
    return first.isoformat(), last.isoformat()


def period_bounds(period: str, on: str | date | None = None) -> tuple[str, str]:
    key = str(period or "").strip().lower()
    if key in ("day", "daily"):
        d = parse_date(on)
        return d.isoformat(), d.isoformat()
    if key in ("week", "weekly"):
        return week_bounds(on)
    if key in ("month", "monthly"):
        return month_bounds(on)
    raise ValueError(f"Periodo inválido: {period} (usa 'day'/'daily', 'week'/'weekly' o 'month'/'monthly')")


def days_left(until: str | date, on: str | date | None = None) -> int:
    """Días restantes del periodo incluyendo hoy (mínimo 1)."""
    end = parse_date(until)
    today = parse_date(on)
    return max((end - today).days + 1, 1)


def money(value: float) -> float:
    return round(float(value or 0), 2)


def qty(value: float) -> float:
    return round(float(value or 0), 3)
