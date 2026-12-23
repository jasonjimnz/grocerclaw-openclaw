"""Medidor de coste de inferencia LLM (T53): tokens + coste estimado.

- Precios opcionales por millón de tokens:
  env `GROCERCLAW_LLM_PRICE_IN_PER_1M` / `GROCERCLAW_LLM_PRICE_OUT_PER_1M`
  o settings `llm_price_in_per_1m` / `llm_price_out_per_1m` (env > settings).
  Si no hay precio → `cost_usd=None` (solo tokens).
- Cap mensual opcional **informativo** (no corta el servicio):
  env `GROCERCLAW_LLM_MAX_COST_MONTHLY` o setting `llm_max_cost_monthly`.
- Registro en `action_log` (columnas adicionales `tokens_in`, `tokens_out`,
  `cost_usd`; nunca cambia las existentes) para llamadas LLM reales.
"""
from __future__ import annotations

import calendar
import os
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

from . import actions
from .core import money, parse_date, tx

PRICE_IN_ENV = "GROCERCLAW_LLM_PRICE_IN_PER_1M"
PRICE_OUT_ENV = "GROCERCLAW_LLM_PRICE_OUT_PER_1M"
CAP_ENV = "GROCERCLAW_LLM_MAX_COST_MONTHLY"
PRICE_IN_SETTING = "llm_price_in_per_1m"
PRICE_OUT_SETTING = "llm_price_out_per_1m"
CAP_SETTING = "llm_max_cost_monthly"
CURRENCY = "USD"
CAP_BEHAVIOR = "informativo: no bloquea y no corta las llamadas LLM"
RECEIPT_KIND = "receipt_extract"
REPORT_ASK_KIND = "report_ask"


def _parse_float(value) -> float | None:
    if value is None:
        return None
    txt = str(value).strip()
    if not txt:
        return None
    try:
        val = float(txt.replace(",", "."))
    except ValueError:
        return None
    if val != val or val in (float("inf"), float("-inf")) or val < 0:
        return None
    return val


def _setting_from_conn(conn: sqlite3.Connection | None, key: str) -> str | None:
    if conn is None:
        return None
    try:
        r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return r[0] if r is not None else None
    except sqlite3.Error:
        return None


def _setting_from_path(db_path: str | None, key: str) -> str | None:
    raw = db_path if db_path is not None else os.environ.get("GROCERCLAW_DB")
    path = Path(raw) if raw else Path("data") / "grocerclaw.db"
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect("file:" + quote(str(path)) + "?mode=ro",
                               uri=True, timeout=5)
        try:
            r = conn.execute("SELECT value FROM settings WHERE key = ?",
                             (key,)).fetchone()
            return r[0] if r is not None else None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _resolve(conn, db_path, env_key: str, setting_key: str):
    """Valor (float, source) con precedencia env > settings > (None, none)."""
    raw_env = os.environ.get(env_key)
    if raw_env is not None and str(raw_env).strip():
        val = _parse_float(raw_env)
        if val is not None:
            return val, "env"
    raw_set = _setting_from_conn(conn, setting_key)
    if raw_set is None and conn is None and db_path is not None:
        raw_set = _setting_from_path(db_path, setting_key)
    if raw_set is None and conn is None and db_path is None:
        raw_set = _setting_from_path(None, setting_key)
    val = _parse_float(raw_set)
    if val is not None:
        return val, "settings"
    return None, "none"


def resolve_prices(conn: sqlite3.Connection | None = None,
                   db_path: str | None = None) -> dict:
    """Precios por 1M de tokens (env > settings; nunca lanza)."""
    pi, src_i = _resolve(conn, db_path, PRICE_IN_ENV, PRICE_IN_SETTING)
    po, src_o = _resolve(conn, db_path, PRICE_OUT_ENV, PRICE_OUT_SETTING)
    configured = pi is not None or po is not None
    if not configured:
        source = "none"
    elif "env" in (src_i, src_o):
        source = "env"
    else:
        source = "settings"
    return {
        "price_in_per_1m": pi,
        "price_out_per_1m": po,
        "configured": configured,
        "source": source,
        "currency": CURRENCY,
    }


def resolve_cap(conn: sqlite3.Connection | None = None,
                db_path: str | None = None) -> dict:
    """Cap mensual opcional (env > settings); informativo, no bloquea."""
    cap, source = _resolve(conn, db_path, CAP_ENV, CAP_SETTING)
    return {"max_cost_monthly": cap, "configured": cap is not None,
            "source": source, "currency": CURRENCY}


def tokens_from_usage(usage) -> tuple[int | None, int | None]:
    """Extrae (tokens_in, tokens_out) de un `usage` OpenAI-compatible."""
    if not isinstance(usage, dict):
        return None, None

    def _int(*keys):
        for k in keys:
            v = usage.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return int(v)
        return None

    tin = _int("prompt_tokens", "input_tokens", "tokens_in")
    tout = _int("completion_tokens", "output_tokens", "tokens_out")
    return tin, tout


def _cost_from_tokens(tokens_in, tokens_out, cfg: dict) -> float | None:
    if not cfg.get("configured"):
        return None
    if tokens_in is None and tokens_out is None:
        return None
    ti = float(tokens_in or 0)
    to = float(tokens_out or 0)
    cost = (ti / 1_000_000.0 * float(cfg.get("price_in_per_1m") or 0.0)
            + to / 1_000_000.0 * float(cfg.get("price_out_per_1m") or 0.0))
    return round(cost, 8)


def estimate_cost(tokens_in, tokens_out, *,
                  price_in: float | None = None,
                  price_out: float | None = None,
                  conn: sqlite3.Connection | None = None,
                  db_path: str | None = None) -> float | None:
    """Coste estimado en USD; None si no hay precios configurados."""
    if price_in is None and price_out is None:
        cfg = resolve_prices(conn=conn, db_path=db_path)
    else:
        cfg = {"configured": price_in is not None or price_out is not None,
               "price_in_per_1m": price_in, "price_out_per_1m": price_out}
    return _cost_from_tokens(tokens_in, tokens_out, cfg)


def record_usage(conn: sqlite3.Connection, kind: str, payload: dict, *,
                 usage: dict | None = None,
                 tokens_in: int | None = None,
                 tokens_out: int | None = None,
                 model: str | None = None,
                 base_url: str | None = None) -> dict | None:
    """Registra una llamada LLM en action_log (tokens + coste si hay precios).

    Si no hay tokens (ni usage con tokens) no inserta entrada (evita ruido y
    mantiene el comportamiento solo-lectura cuando no hubo llamada real).
    Devuelve `{action_log_id, tokens_in, tokens_out, cost_usd, price}` o None.
    """
    if usage is not None:
        u_in, u_out = tokens_from_usage(usage)
        if tokens_in is None:
            tokens_in = u_in
        if tokens_out is None:
            tokens_out = u_out
    if tokens_in is None and tokens_out is None:
        return None
    try:
        tokens_in = int(tokens_in) if tokens_in is not None else None
        tokens_out = int(tokens_out) if tokens_out is not None else None
    except (TypeError, ValueError):
        return None
    cfg = resolve_prices(conn=conn)
    cost = _cost_from_tokens(tokens_in, tokens_out, cfg)
    body = dict(payload or {})
    if model is not None:
        body.setdefault("model", model)
    if base_url is not None:
        body.setdefault("base_url", base_url)
    with tx(conn):
        log_id = actions.record(conn, kind, body, tokens_in=tokens_in,
                                tokens_out=tokens_out, cost_usd=cost)
    return {"action_log_id": log_id, "tokens_in": tokens_in,
            "tokens_out": tokens_out, "cost_usd": cost,
            "price": {"price_in_per_1m": cfg["price_in_per_1m"],
                      "price_out_per_1m": cfg["price_out_per_1m"],
                      "configured": cfg["configured"], "source": cfg["source"]}}


def _parse_month(month: str | None, on: str | date | None) -> str:
    today = parse_date(on)
    if month is None or str(month).strip() == "":
        return today.strftime("%Y-%m")
    key = str(month).strip()
    if not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", key):
        raise ValueError(f"Mes inválido: {month} (formato YYYY-MM)")
    return key


def _month_bounds(month_key: str) -> tuple[str, str]:
    y, m = int(month_key[:4]), int(month_key[5:7])
    last = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-01", f"{y:04d}-{m:02d}-{last:02d}"


def report_cost(conn: sqlite3.Connection, month: str | None = None,
                on: str | date | None = None) -> dict:
    """`report cost [--month YYYY-MM]`: totales de uso LLM + cap informativo."""
    month_key = _parse_month(month, on)
    since, until = _month_bounds(month_key)
    today = parse_date(on)
    cfg = resolve_prices(conn=conn)
    cap_cfg = resolve_cap(conn=conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT id, kind, created, tokens_in, tokens_out, cost_usd, payload_json "
        "FROM action_log WHERE date(created) BETWEEN date(?) AND date(?) "
        "AND (tokens_in IS NOT NULL OR tokens_out IS NOT NULL OR cost_usd IS NOT NULL) "
        "ORDER BY created, id", (since, until)).fetchall()]
    total_in = 0
    total_out = 0
    effective_costs: list[float | None] = []
    by_kind: dict[str, dict] = {}
    days: dict[str, dict] = {}
    receipt_calls = 0
    for r in rows:
        ti = int(r["tokens_in"]) if r["tokens_in"] is not None else None
        to = int(r["tokens_out"]) if r["tokens_out"] is not None else None
        if ti is not None:
            total_in += ti
        if to is not None:
            total_out += to
        stored = r["cost_usd"]
        if stored is not None:
            cost = round(float(stored), 8)
        else:
            cost = _cost_from_tokens(ti, to, cfg)
        effective_costs.append(cost)
        kind = r["kind"] or "(desconocido)"
        if kind == RECEIPT_KIND:
            receipt_calls += 1
        kb = by_kind.setdefault(kind, {"kind": kind, "calls": 0, "tokens_in": 0,
                                       "tokens_out": 0, "cost_usd": None})
        kb["calls"] += 1
        kb["tokens_in"] += int(ti or 0)
        kb["tokens_out"] += int(to or 0)
        if cost is not None:
            kb["cost_usd"] = round((kb["cost_usd"] or 0.0) + cost, 8)
        day = str(r["created"] or "")[:10]
        if not day:
            continue
        d = days.setdefault(day, {"date": day, "calls": 0, "tokens_in": 0,
                                  "tokens_out": 0, "total_tokens": 0,
                                  "cost_usd": None})
        d["calls"] += 1
        d["tokens_in"] += int(ti or 0)
        d["tokens_out"] += int(to or 0)
        d["total_tokens"] = d["tokens_in"] + d["tokens_out"]
        if cost is not None:
            d["cost_usd"] = round((d["cost_usd"] or 0.0) + cost, 8)
    non_null_costs = [c for c in effective_costs if c is not None]
    if non_null_costs:
        total_cost = round(sum(non_null_costs), 8)
    elif cfg["configured"]:
        total_cost = 0.0
    else:
        total_cost = None
    calls = len(rows)
    cost_per_receipt = (round(total_cost / receipt_calls, 8)
                        if total_cost is not None and receipt_calls > 0 else None)
    cost_per_call = (round(total_cost / calls, 8)
                     if total_cost is not None and calls > 0 else None)
    top_days = sorted(days.values(), key=lambda d: (
        -(d["cost_usd"] or 0.0), -d["total_tokens"], -d["calls"], d["date"]))[:5]
    cap_max = cap_cfg["max_cost_monthly"]
    exceeded = bool(cap_max is not None and total_cost is not None
                    and total_cost > cap_max)
    cap = {
        "configured": cap_cfg["configured"],
        "max_cost_monthly": cap_max,
        "currency": CURRENCY,
        "source": cap_cfg["source"],
        "spent": total_cost,
        "remaining": (round(cap_max - total_cost, 8)
                      if cap_max is not None and total_cost is not None else None),
        "exceeded": exceeded,
        "informative": True,
        "blocks_service": False,
        "behavior": CAP_BEHAVIOR,
    }
    return {
        "month": month_key,
        "since": since,
        "until": until,
        "date": today.isoformat(),
        "calls": calls,
        "receipt_calls": receipt_calls,
        "tokens_in": total_in,
        "tokens_out": total_out,
        "tokens_total": total_in + total_out,
        "cost_usd": total_cost,
        "cost_per_receipt": cost_per_receipt,
        "cost_per_call": cost_per_call,
        "currency": CURRENCY,
        "prices": cfg,
        "cap": cap,
        "by_kind": sorted(by_kind.values(), key=lambda k: (
            -(k["cost_usd"] or 0.0), -k["calls"], k["kind"])),
        "top_days": top_days,
        "days_count": len(days),
        "informative": True,
    }
