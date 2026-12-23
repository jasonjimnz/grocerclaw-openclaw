"""Modo familia (T62): allowlist multi-chat + misma DB (metadata, no permisos).

El **allowlist real vive en la configuración de OpenClaw**; GrocerClaw solo
gestiona la lista en `settings` y genera/regenera su snippet propio
`~/.grocerclaw/grocerclaw-family.snippet.json` con
`{"allowlist": [owner + miembros]}` (mismo patrón que el snippet del
proveedor de T44: NO toca `openclaw.json` ni configs ajenas).

- `owner_chat_id`: se reutiliza el ajuste existente `owner_chat_id` (la
  allowlist del gateway/owner); no se inventa otro campo de owner. Como
  comodidad se admite el fallback de entorno `GROCERCLAW_OWNER_CHAT_ID`.
- `family_members`: JSON list `[{chat_id, name?, added_at}]` en `settings`.
- El owner nunca puede quitarse a sí mismo (error claro).
- La atribución de gastos (`expenses.member`, `--by`) es **metadata**, no
  permisos; `digest` no cambia.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from . import settings as settings_svc
from .core import clean_name

OWNER_SETTING = "owner_chat_id"
MEMBERS_SETTING = "family_members"
SNIPPET_FILENAME = "grocerclaw-family.snippet.json"
SNIPPET_DIRNAME = ".grocerclaw"


def snippet_path(path: str | os.PathLike | None = None) -> Path:
    """Ruta del snippet propio (override env `GROCERCLAW_FAMILY_SNIPPET`)."""
    if path is not None:
        return Path(path).expanduser()
    env = (os.environ.get("GROCERCLAW_FAMILY_SNIPPET") or "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / SNIPPET_DIRNAME / SNIPPET_FILENAME


def owner_chat_id(conn: sqlite3.Connection) -> str | None:
    """Owner actual: setting `owner_chat_id` (fallback env de comodidad)."""
    raw = settings_svc.get_setting(conn, OWNER_SETTING)
    if raw is None or not str(raw).strip():
        raw = os.environ.get("GROCERCLAW_OWNER_CHAT_ID")
    if raw is None:
        return None
    txt = clean_name(str(raw))
    return txt or None


def _load_members(conn: sqlite3.Connection) -> list[dict]:
    raw = settings_svc.get_setting(conn, MEMBERS_SETTING)
    if raw is None or not str(raw).strip():
        return []
    try:
        data = json.loads(str(raw))
    except (TypeError, ValueError):
        raise ValueError("settings family_members no es JSON válido") from None
    if not isinstance(data, list):
        raise ValueError("settings family_members debe ser una lista JSON")
    out: list[dict] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        cid = clean_name(str(item.get("chat_id") or ""))
        if not cid:
            continue
        key = cid.casefold()
        if key in seen:
            continue
        seen.add(key)
        entry: dict = {"chat_id": cid}
        nm = clean_name(str(item.get("name") or ""))
        if nm:
            entry["name"] = nm
        added = item.get("added_at")
        if added:
            entry["added_at"] = str(added)
        out.append(entry)
    return out


def _save_members(conn: sqlite3.Connection, members: list[dict]) -> None:
    settings_svc.set_setting(
        conn, MEMBERS_SETTING,
        json.dumps(members, ensure_ascii=False, sort_keys=True))


def build_snippet(conn: sqlite3.Connection) -> dict:
    """Snippet `{allowlist: [owner + miembros]}` (owner primero, sin duplicados)."""
    owner = owner_chat_id(conn)
    allowlist: list[str] = []
    seen: set[str] = set()
    candidates: list[str] = []
    if owner:
        candidates.append(owner)
    candidates.extend(str(m["chat_id"]) for m in _load_members(conn))
    for cid in candidates:
        cid_clean = clean_name(str(cid))
        if not cid_clean:
            continue
        key = cid_clean.casefold()
        if key in seen:
            continue
        seen.add(key)
        allowlist.append(cid_clean)
    return {"allowlist": allowlist}


def write_snippet(conn: sqlite3.Connection,
                  path: str | os.PathLike | None = None) -> dict:
    """Regenera SOLO el snippet propio (no toca configs ajenas)."""
    snippet = build_snippet(conn)
    target = snippet_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(snippet, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    return {"snippet": snippet, "path": str(target),
            "snippet_path": str(target), "written": True}


def show_snippet(conn: sqlite3.Connection) -> dict:
    """`family snippet --show`: JSON `{allowlist: [...]}` para pegar en OpenClaw."""
    return build_snippet(conn)


def list_family(conn: sqlite3.Connection) -> dict:
    """Lista owner (marcado) + miembros con nombre y added_at."""
    owner = owner_chat_id(conn)
    members = _load_members(conn)
    rows_out: list[dict] = []
    if owner:
        rows_out.append({
            "chat_id": owner,
            "name": None,
            "added_at": None,
            "is_owner": True,
            "owner": True,
            "role": "owner",
        })
    for m in members:
        rows_out.append({
            "chat_id": m["chat_id"],
            "name": m.get("name"),
            "added_at": m.get("added_at"),
            "is_owner": False,
            "owner": False,
            "role": "member",
        })
    sp = str(snippet_path())
    snippet = build_snippet(conn)
    return {
        "owner": owner,
        "owner_chat_id": owner,
        "owner_marked": bool(owner),
        "members": rows_out,
        "count": len(rows_out),
        "members_only_count": len(members),
        "snippet": snippet,
        "allowlist": snippet["allowlist"],
        "snippet_path": sp,
    }


def add_member(conn: sqlite3.Connection, chat_id: str,
               name: str | None = None,
               path: str | os.PathLike | None = None) -> dict:
    """Añade/actualiza un miembro y regenera el snippet de allowlist."""
    cid = clean_name(str(chat_id or ""))
    if not cid:
        raise ValueError("El chat_id no puede estar vacío")
    owner = owner_chat_id(conn)
    if owner and cid.casefold() == owner.casefold():
        raise ValueError(
            f"El chat {cid} es el owner y ya está en la allowlist; "
            "no hace falta añadirlo como miembro")
    members = _load_members(conn)
    nm = clean_name(str(name)) if name is not None and str(name).strip() else None
    existing = None
    for m in members:
        if str(m["chat_id"]).casefold() == cid.casefold():
            existing = m
            break
    added = existing is None
    if existing is None:
        entry: dict = {
            "chat_id": cid,
            "added_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if nm:
            entry["name"] = nm
        members.append(entry)
    else:
        entry = existing
        if nm:
            entry["name"] = nm
    _save_members(conn, members)
    snip = write_snippet(conn, path)
    fam = list_family(conn)
    return {
        "ok": True,
        "added": added,
        "updated": not added,
        "member": entry,
        "owner_chat_id": owner,
        "members": fam["members"],
        "count": fam["count"],
        "members_only_count": fam["members_only_count"],
        "snippet": snip["snippet"],
        "allowlist": snip["snippet"]["allowlist"],
        "snippet_path": snip["path"],
        "snippet_written": True,
    }


def remove_member(conn: sqlite3.Connection, chat_id: str,
                  path: str | os.PathLike | None = None) -> dict:
    """Quita un miembro y regenera el snippet; el owner NO puede quitarse."""
    cid = clean_name(str(chat_id or ""))
    if not cid:
        raise ValueError("El chat_id no puede estar vacío")
    owner = owner_chat_id(conn)
    if owner and cid.casefold() == owner.casefold():
        raise ValueError(
            f"El owner ({owner}) no puede quitarse a sí mismo de la allowlist; "
            "cambia el ajuste owner_chat_id en settings si quieres transferir "
            "la propiedad")
    members = _load_members(conn)
    removed = None
    kept: list[dict] = []
    for m in members:
        if removed is None and str(m["chat_id"]).casefold() == cid.casefold():
            removed = m
        else:
            kept.append(m)
    if removed is None:
        raise ValueError(f"Miembro no encontrado: {cid}")
    _save_members(conn, kept)
    snip = write_snippet(conn, path)
    fam = list_family(conn)
    return {
        "ok": True,
        "removed": removed,
        "owner_chat_id": owner,
        "members": fam["members"],
        "count": fam["count"],
        "members_only_count": fam["members_only_count"],
        "snippet": snip["snippet"],
        "snippet_path": snip["path"],
        "snippet_written": True,
    }
