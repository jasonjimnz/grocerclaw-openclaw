"""Registro de acciones (`action_log`) para undo/rollback y auditoría (T26).

Cada acción de escritura relevante guarda su payload JSON en ``action_log``
(kind, payload_json, created, undone). Las operaciones de undo marcan la entrada
original como ``undone=1`` y añaden una entrada ``*_undo``; nunca se borran
filas de gastos: se marcan ``expenses.status='undone'``.
"""
from __future__ import annotations

import json
import sqlite3

from .core import rows, tx


def record(conn: sqlite3.Connection, kind: str, payload: dict, *,
           tokens_in: int | None = None, tokens_out: int | None = None,
           cost_usd: float | None = None) -> int:
    """Inserta una entrada en action_log (dentro de la transacción del caller).

    T53: columnas opcionales ``tokens_in``/``tokens_out``/``cost_usd`` para
    registrar uso LLM sin alterar las columnas de auditoría existentes.
    """
    cur = conn.execute(
        "INSERT INTO action_log(kind, payload_json, tokens_in, tokens_out, cost_usd) "
        "VALUES (?, ?, ?, ?, ?)",
        (kind, json.dumps(payload, ensure_ascii=False, sort_keys=True),
         tokens_in, tokens_out, cost_usd))
    return int(cur.lastrowid)


def record_commit(conn: sqlite3.Connection, kind: str, payload: dict, *,
                  tokens_in: int | None = None, tokens_out: int | None = None,
                  cost_usd: float | None = None) -> int:
    with tx(conn):
        return record(conn, kind, payload, tokens_in=tokens_in,
                      tokens_out=tokens_out, cost_usd=cost_usd)


def latest(conn: sqlite3.Connection, kind: str, match=None) -> dict | None:
    """Última entrada no deshecha de ``kind`` (opcionalmente filtrada por match)."""
    for r in rows(conn.execute(
            "SELECT id, kind, payload_json, created, undone, tokens_in, "
            "tokens_out, cost_usd FROM action_log "
            "WHERE kind = ? AND undone = 0 ORDER BY id DESC", (kind,))):
        payload = json.loads(r["payload_json"] or "{}")
        if match is None or match(payload):
            return {"id": r["id"], "kind": r["kind"], "payload": payload,
                    "created": r["created"], "undone": bool(r["undone"]),
                    "tokens_in": r.get("tokens_in"),
                    "tokens_out": r.get("tokens_out"),
                    "cost_usd": r.get("cost_usd")}
    return None


def mark_undone(conn: sqlite3.Connection, action_id: int) -> None:
    conn.execute("UPDATE action_log SET undone = 1 WHERE id = ?", (action_id,))


def list_log(conn: sqlite3.Connection, limit: int = 50,
             kind: str | None = None) -> list[dict]:
    if kind:
        cur = conn.execute(
            "SELECT id, kind, payload_json, created, undone, tokens_in, "
            "tokens_out, cost_usd FROM action_log "
            "WHERE kind = ? ORDER BY id DESC LIMIT ?", (kind, max(1, int(limit))))
    else:
        cur = conn.execute(
            "SELECT id, kind, payload_json, created, undone, tokens_in, "
            "tokens_out, cost_usd FROM action_log "
            "ORDER BY id DESC LIMIT ?", (max(1, int(limit)),))
    out = []
    for r in rows(cur):
        r["undone"] = bool(r["undone"])
        r["payload"] = json.loads(r["payload_json"] or "{}")
        del r["payload_json"]
        out.append(r)
    return out
