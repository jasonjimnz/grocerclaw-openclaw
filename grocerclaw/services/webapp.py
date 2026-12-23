"""Mini App / PWA local (T63): inventario + cesta desde el móvil.

Servidor HTTP stdlib (`http.server.ThreadingHTTPServer`) + estáticos vanilla
en `grocerclaw/web/` (sin frameworks ni build step):

- `GET /api/summary`, `/api/inventory`, `/api/cart`, `/api/plan`, `/api/flyers`,
  `/api/health`: lectura (conexión SQLite read-only; no escriben nada).
- `POST /api/cart/add {product, qty, unit?}` y `POST /api/cart/clear`:
  ÚNICA escritura permitida; escribe SOLO en la tabla `cart` (sin expenses,
  inventory, prices, stores ni action_log; clear hace DELETE directo).
- Seguridad: host por defecto 127.0.0.1 sin token; si el host no es loopback
  (p. ej. 0.0.0.0 para el móvil) exige `GROCERCLAW_WEB_TOKEN` (o token
  explícito) y no arranca si falta. Token por `?token=` o header
  `X-Web-Token` (comparación constant-time); nunca se registra en logs.
- `POST`/escrituras de compras, gastos, inventario o precios siguen siendo
  exclusivas del agente/CLI con confirm-before-write.
"""
from __future__ import annotations

import hmac
import json
import math
import os
import sqlite3
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .. import db as db_mod
from . import alerts as alerts_svc
from . import cart as cart_svc
from . import flyers as flyers_svc
from . import goals as goals_svc
from . import inventory as inv_svc
from . import reports as reports_svc
from .core import clean_name, money, parse_date, tx

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
MAX_BODY_BYTES = 64 * 1024
STATIC_MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}


def web_dir() -> Path:
    return WEB_DIR


def _resolve_token(token: str | None = None) -> str | None:
    raw = token if token is not None else os.environ.get("GROCERCLAW_WEB_TOKEN")
    if raw is None:
        return None
    txt = str(raw).strip()
    return txt or None


def _is_loopback(host: str) -> bool:
    return str(host or "").strip().lower() in LOOPBACK_HOSTS


def validate_bind(host: str, token: str | None) -> None:
    """Valida host+token: LAN/non-loopback exige GROCERCLAW_WEB_TOKEN."""
    if not _is_loopback(host) and not token:
        raise ValueError(
            f"--host {host} (LAN/móvil) requiere GROCERCLAW_WEB_TOKEN; "
            "exporta GROCERCLAW_WEB_TOKEN=<token> o usa --host 127.0.0.1")


def _db_path(db_path: str | os.PathLike | None = None) -> Path:
    return Path(db_mod.resolve_db_path(db_path)).expanduser()


def _ro_conn(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _rw_conn(path: Path) -> sqlite3.Connection:
    return db_mod.connect(path)


def _parse_on(params: dict | None) -> str | None:
    if not params:
        return None
    raw_vals = params.get("on") or []
    if not raw_vals or not str(raw_vals[0]).strip():
        return None
    return parse_date(str(raw_vals[0]).strip()).isoformat()


# --- endpoints lectura ----------------------------------------------------

def api_health(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT 1 AS ok").fetchone()
    return {
        "ok": bool(row and row[0] == 1),
        "status": "ok",
        "service": "grocerclaw-web",
        "db_ok": True,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def api_inventory(conn: sqlite3.Connection) -> dict:
    items = inv_svc.list_inventory(conn)
    return {"ok": True, "items": items, "count": len(items)}


def api_cart(conn: sqlite3.Connection) -> dict:
    items = cart_svc.list_items(conn)
    return {
        "ok": True,
        "items": items,
        "count": len(items),
        "total": cart_svc.cart_total(items),
    }


def api_plan(conn: sqlite3.Connection, on: str | None = None) -> dict:
    # conexión read-only: cart.plan intenta refrescar estados de folletos y
    # captura el error → plan de precios normales (los folletos van en /api/flyers)
    return cart_svc.plan(conn, on=on)


def api_flyers(conn: sqlite3.Connection, on: str | None = None) -> dict:
    today_iso = parse_date(on).isoformat()
    deals: list[dict] = []
    for r in conn.execute(
            "SELECT f.id AS flyer_id, f.title AS flyer_title, f.store, "
            "f.valid_from, f.valid_until, fp.id AS product_id, fp.product, "
            "fp.unit, fp.promo_price, fp.regular_price, fp.quantity_limit, "
            "fp.verified_in_store, fp.used_at "
            "FROM flyer_products fp JOIN flyers f ON f.id = fp.flyer_id "
            "WHERE f.status = 'active' AND fp.used_at IS NULL "
            "AND (f.valid_until IS NULL OR date(f.valid_until) >= date(?)) "
            "ORDER BY fp.promo_price ASC, f.id, fp.id", (today_iso,)):
        d = dict(r)
        d["promo_price"] = money(d["promo_price"])
        d["regular_price"] = (money(d["regular_price"])
                              if d.get("regular_price") is not None else None)
        d["verified_in_store"] = bool(d.get("verified_in_store"))
        d["note"] = flyers_svc.FLYER_NOTE
        d["availability_note"] = flyers_svc.FLYER_NOTE
        deals.append(d)
    flyers_map: dict[int, dict] = {}
    for d in deals:
        fid = int(d.get("flyer_id") or 0)
        if fid not in flyers_map:
            flyers_map[fid] = {
                "id": fid,
                "flyer_id": fid,
                "title": d.get("flyer_title"),
                "store": d.get("store"),
                "valid_from": d.get("valid_from"),
                "valid_until": d.get("valid_until"),
            }
    return {
        "ok": True,
        "date": today_iso,
        "flyers": list(flyers_map.values()),
        "deals": deals,
        "items": deals,
        "promos": deals,
        "count": len(deals),
        "note": flyers_svc.FLYER_NOTE,
        "availability_note": flyers_svc.FLYER_NOTE,
    }


def api_summary(conn: sqlite3.Connection, on: str | None = None) -> dict:
    today = parse_date(on)
    today_iso = today.isoformat()
    exp = alerts_svc.expiring(conn, on=today, expiry_days=7)
    low = alerts_svc.low_stock(conn)
    week_full = reports_svc.report_week(conn, on=today, top=1)
    comp = week_full["comparison"]
    goal_global = goals_svc.global_monthly_goal(conn)
    goal_summary = None
    if goal_global:
        prog = goals_svc.goal_progress(conn, goal_global, on=today)
        goal_summary = {
            "id": goal_global.get("id"),
            "name": prog["name"],
            "target_amount": prog["target_amount"],
            "spent": prog["spent"],
            "left_to_spend": prog["left_to_spend"],
            "pace_daily": prog["pace_daily"],
            "days_left": prog["days_left"],
            "pct": prog["pct"],
            "status": prog["status"],
            "forecast": prog.get("forecast"),
        }
    goals = goals_svc.status(conn, on=today)
    projection = goals_svc.projection(conn, on=today)
    return {
        "ok": True,
        "date": today_iso,
        "expiring": {"count": len(exp), "items": exp},
        "low_stock": {"count": len(low), "items": low},
        "week": {
            "since": week_full["since"],
            "until": week_full["until"],
            "total": week_full["total"],
            "count": week_full["count"],
            "previous_total": comp["previous_total"],
            "delta": comp["delta"],
            "delta_pct": comp["delta_pct"],
            "direction": comp["direction"],
        },
        "goal": goal_summary,
        "goals": goals,
        "projection": projection,
    }


# --- escritura restringida: SOLO tabla cart -------------------------------

def api_cart_add(conn: sqlite3.Connection, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("El cuerpo debe ser un objeto JSON")
    product = clean_name(str(payload.get("product") or ""))
    if not product:
        raise ValueError("product es obligatorio")
    raw_qty = payload.get("qty", 1)
    try:
        q = float(raw_qty)
    except (TypeError, ValueError):
        raise ValueError("qty debe ser un número > 0") from None
    if not math.isfinite(q) or q <= 0:
        raise ValueError("qty debe ser un número > 0")
    unit = payload.get("unit")
    unit_val = clean_name(str(unit)) if unit is not None and str(unit).strip() else None
    # Sin price/store/purpose: cart.add_item solo escribe en la tabla cart.
    item = cart_svc.add_item(conn, product, quantity=q, unit=unit_val)
    items = cart_svc.list_items(conn)
    return {
        "ok": True,
        "item": item,
        "items": items,
        "count": len(items),
        "total": cart_svc.cart_total(items),
    }


def api_cart_clear(conn: sqlite3.Connection) -> dict:
    # DELETE directo (NO cart.clear(), que registraría action_log): única
    # tabla tocada = cart.
    with tx(conn):
        cur = conn.execute("DELETE FROM cart")
    cleared = int(cur.rowcount or 0)
    return {"ok": True, "cleared": cleared, "items": [], "count": 0, "total": 0.0}


# --- HTTP handler / servidor ----------------------------------------------

def _make_handler(db_path: Path, token: str | None, static_dir: Path):
    static_root = static_dir.resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = "GrocerClawWeb/1.0"
        protocol_version = "HTTP/1.1"

        # Nunca registrar tokens/query en logs
        def log_message(self, fmt, *args):  # noqa: A003
            try:
                raw = str(args[0]) if args else ""
                safe = raw.split("?", 1)[0]
                sys.stderr.write(
                    f"[web] {self.command} {safe} -> {args[1] if len(args) > 1 else ''}\n")
            except Exception:
                pass

        def _send(self, status: int, body: bytes, ctype: str,
                  extra: dict | None = None, head: bool = False) -> None:
            self.send_response(int(status))
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _send_json(self, status: int, data: dict, head: bool = False) -> None:
            body = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8",
                       {"Cache-Control": "no-store"}, head=head)

        def _url(self):
            parsed = urlsplit(self.path)
            path = unquote(parsed.path or "/")
            params = parse_qs(parsed.query, keep_blank_values=True)
            return path, params

        def _authorized(self, params: dict) -> bool:
            if not token:
                return True
            provided = None
            vals = params.get("token") or []
            if vals:
                provided = vals[0]
            if provided is None:
                provided = self.headers.get("X-Web-Token")
            if provided is None:
                return False
            return hmac.compare_digest(str(provided), str(token))

        def _requires_auth(self, path: str) -> bool:
            return path in ("/", "/index.html") or path == "/api" or \
                path.startswith("/api/")

        def _serve_static(self, path: str, head: bool = False) -> None:
            rel = path.lstrip("/") or "index.html"
            if rel == "":
                rel = "index.html"
            target = (static_root / rel).resolve()
            if target != static_root and static_root not in target.parents:
                self._send_json(404, {"ok": False, "error": "not found"}, head=head)
                return
            if not target.is_file():
                self._send_json(404, {"ok": False, "error": "not found"}, head=head)
                return
            suffix = target.suffix.lower()
            ctype = STATIC_MIME.get(suffix, "application/octet-stream")
            data = target.read_bytes()
            extra = {"Cache-Control": "no-cache" if target.name in (
                "index.html", "sw.js") else "public, max-age=300"}
            self._send(200, data, ctype, extra, head=head)

        def _handle_get(self, head: bool = False) -> None:
            path, params = self._url()
            if self._requires_auth(path) and not self._authorized(params):
                self._send_json(401, {"ok": False, "error": "unauthorized"}, head=head)
                return
            if path in ("/", "/index.html") or not path.startswith("/api/"):
                if path == "/api" or path.startswith("/api/"):
                    self._send_json(404, {"ok": False, "error": "not found"}, head=head)
                    return
                self._serve_static(path, head=head)
                return
            try:
                on_iso = _parse_on(params)
                conn = _ro_conn(db_path)
                try:
                    if path == "/api/health":
                        data = api_health(conn)
                    elif path == "/api/summary":
                        data = api_summary(conn, on=on_iso)
                    elif path == "/api/inventory":
                        data = api_inventory(conn)
                    elif path == "/api/cart":
                        data = api_cart(conn)
                    elif path == "/api/plan":
                        data = api_plan(conn, on=on_iso)
                    elif path == "/api/flyers":
                        data = api_flyers(conn, on=on_iso)
                    else:
                        self._send_json(404, {"ok": False, "error": "not found"}, head=head)
                        return
                finally:
                    conn.close()
                self._send_json(200, data, head=head)
            except (ValueError, OSError) as exc:
                self._send_json(400, {"ok": False, "error": str(exc)}, head=head)
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}, head=head)

        def do_GET(self):  # noqa: N802
            self._handle_get(head=False)

        def do_HEAD(self):  # noqa: N802
            self._handle_get(head=True)

        def _read_json_body(self) -> dict:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ValueError("Content-Length inválido") from None
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError("Cuerpo demasiado grande")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise ValueError("JSON inválido") from None
            if not isinstance(data, dict):
                raise ValueError("El cuerpo debe ser un objeto JSON")
            return data

        def do_POST(self):  # noqa: N802
            path, params = self._url()
            if self._requires_auth(path) and not self._authorized(params):
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            if path not in ("/api/cart/add", "/api/cart/clear"):
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            try:
                payload = self._read_json_body() if path == "/api/cart/add" else {}
                conn = _rw_conn(db_path)
                try:
                    if path == "/api/cart/add":
                        data = api_cart_add(conn, payload)
                    else:
                        data = api_cart_clear(conn)
                finally:
                    conn.close()
                self._send_json(200, data)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})

        def do_OPTIONS(self):  # noqa: N802
            self._send(204, b"", "text/plain", {"Allow": "GET, HEAD, POST"})

    return Handler


def make_server(db_path: str | os.PathLike | None = None,
                host: str = "127.0.0.1", port: int = 8090,
                token: str | None = None) -> ThreadingHTTPServer:
    """Crea (sin arrancar) el servidor HTTP; valida host+token antes de bindear."""
    tok = _resolve_token(token)
    validate_bind(host, tok)
    path = _db_path(db_path)
    # garantiza esquema/migraciones (idempotente) antes de servir
    init = db_mod.open_db(path)
    init.close()
    handler = _make_handler(path, tok, WEB_DIR)
    server = ThreadingHTTPServer((host, int(port)), handler)
    server.daemon_threads = True
    server.web_token = tok  # type: ignore[attr-defined]
    server.db_path = str(path)  # type: ignore[attr-defined]
    return server


# alias por comodidad para tests/integraciones
create_server = make_server


def serve(db_path: str | os.PathLike | None = None,
          host: str = "127.0.0.1", port: int = 8090,
          token: str | None = None) -> None:
    """Arranca el servidor y bloquea hasta Ctrl-C (cierra limpio)."""
    server = make_server(db_path, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    tok = getattr(server, "web_token", None)
    auth = "token requerido (query ?token= o header X-Web-Token)" if tok else "sin token (solo local)"
    print(f"GrocerClaw web en http://{host}:{actual_port} · {auth}", file=sys.stderr)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
