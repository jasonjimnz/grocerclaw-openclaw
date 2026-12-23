"""T63 (ola 9): Mini App / PWA local — estáticos, API read-only, cesta y token."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import flyers as flyers_svc
from grocerclaw.services import goals as goal_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import stores as store_svc
from grocerclaw.services import webapp as web_svc

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _start(server):
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True)
    t.start()
    return t


def _stop(server, thread):
    server.shutdown()
    server.serve_forever  # noqa: B018
    server.server_close()
    thread.join(timeout=5)


def _req(server, path, method="GET", body=None, headers=None):
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}{path}"
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        else:
            data = body.encode("utf-8") if isinstance(body, str) else body
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with OPENER.open(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _json(resp):
    status, headers, raw = resp
    return status, json.loads(raw.decode("utf-8"))


def _snapshot(conn, include_cart=True):
    tabs = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    out = {}
    for t in tabs:
        if not include_cart and t == "cart":
            continue
        out[t] = [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
    return out


def _seed(conn):
    inv_svc.set_quantity(conn, "leche", 4, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "yogur", 1, unit="ud", expires_on="2026-12-15")
    inv_svc.set_quantity(conn, "aceite", 0.2, unit="l")
    goal_svc.set_goal(conn, "Hogar", 300, "month")
    exp_svc.add_expense(conn, 43.05, store="Mercadona", category="alimentacion",
                        description="compra", created_at="2026-12-16 10:00:00")
    store_svc.set_price(conn, "Mercadona", "tomate", 1.50, unit="kg")
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")
    flyers_svc.add_flyer(
        conn, manual=True, manual_products=["leche:0.79"],
        store="Mercadona", title="Folleto test",
        valid_until="2026-12-24", on="2026-12-17")


def test_web_static_files_pwa_manifest_sw_and_icons():
    web = web_svc.web_dir()
    for name in ("index.html", "app.js", "style.css", "manifest.json",
                 "sw.js", "icon-192.png", "icon-512.png"):
        assert (web / name).is_file(), name
    html = (web / "index.html").read_text(encoding="utf-8")
    for txt in ("Resumen", "Inventario", "Cesta", "Folletos", "/app.js",
                "/style.css", "/manifest.json"):
        assert txt in html
    js = (web / "app.js").read_text(encoding="utf-8")
    for txt in ("/api/summary", "/api/inventory", "/api/cart/add",
                "/api/cart/clear", "/api/plan", "/api/flyers",
                "Pedir al agente", "serviceWorker"):
        assert txt in js
    css = (web / "style.css").read_text(encoding="utf-8")
    assert "sans-serif" in css and "--danger: #dc2626" in css
    manifest = json.loads((web / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "GrocerClaw"
    assert manifest["display"] == "standalone"
    icons = {i["sizes"]: i["src"] for i in manifest["icons"]}
    assert "192x192" in icons and "512x512" in icons
    sw = (web / "sw.js").read_text(encoding="utf-8")
    assert "caches" in sw and "/api/" in sw and "fetch" in sw
    from PIL import Image
    for size in (192, 512):
        with Image.open(web / f"icon-{size}.png") as im:
            assert im.size == (size, size) and im.format == "PNG"


def test_api_read_endpoints_and_static_serving(conn, db_path):
    _seed(conn)
    before = _snapshot(conn)
    server = web_svc.make_server(db_path, host="127.0.0.1", port=0)
    thread = _start(server)
    try:
        # health
        status, data = _json(_req(server, "/api/health"))
        assert status == 200 and data["ok"] is True and data["status"] == "ok"
        # summary con fecha determinista
        status, data = _json(_req(server, "/api/summary?on=2026-12-17"))
        assert status == 200 and data["ok"] is True
        assert data["date"] == "2026-12-17"
        assert data["expiring"]["count"] == 2
        assert {i["product"] for i in data["expiring"]["items"]} == {"leche", "yogur"}
        assert data["low_stock"]["count"] >= 1
        assert "aceite" in [i["product"] for i in data["low_stock"]["items"]]
        assert data["week"]["total"] == 43.05
        assert data["week"]["since"] == "2026-12-14"
        assert data["goal"]["name"] == "Hogar"
        assert data["goal"]["target_amount"] == 300.0
        assert "forecast" in data["goal"]
        assert "goals" in data and "projection" in data
        # inventory
        status, data = _json(_req(server, "/api/inventory"))
        assert status == 200 and data["count"] >= 3
        by = {i["product"]: i for i in data["items"]}
        assert by["leche"]["quantity"] == 4.0 and by["leche"]["expires_on"] == "2026-12-18"
        # cart
        status, data = _json(_req(server, "/api/cart"))
        assert status == 200 and data["count"] == 1
        assert data["items"][0]["product"] == "tomate"
        assert data["total"] == 0.0  # cart item sin precio guardado
        # plan (read-only; con folleto activo no debe escribir)
        status, data = _json(_req(server, "/api/plan?on=2026-12-17"))
        assert status == 200 and "by_store" in data
        assert data["by_store"][0]["store"] == "Mercadona"
        assert data["by_store"][0]["subtotal"] == 3.0 and data["total"] == 3.0
        # flyers: promos activas + nota de no verificado
        status, data = _json(_req(server, "/api/flyers?on=2026-12-17"))
        assert status == 200 and data["count"] == 1
        assert data["deals"][0]["product"] == "leche"
        assert data["deals"][0]["promo_price"] == 0.79
        assert "no verificada" in data["note"] and data["note"] == data["availability_note"]
        assert "no verificada" in data["deals"][0]["availability_note"]
        # estáticos
        status, headers, raw = _req(server, "/")
        assert status == 200 and b"GrocerClaw" in raw
        assert "text/html" in headers.get("Content-Type", "")
        for path, ctype in (("/app.js", "javascript"), ("/style.css", "text/css"),
                            ("/manifest.json", "application/json"),
                            ("/sw.js", "javascript"), ("/icon-192.png", "image/png")):
            status, headers, raw = _req(server, path)
            assert status == 200 and ctype in headers.get("Content-Type", ""), path
        assert _req(server, "/no-existe.js")[0] == 404
        # GET no escribió nada en ninguna tabla
        assert _snapshot(conn) == before
    finally:
        _stop(server, thread)


def test_cart_add_clear_roundtrip_only_cart_table_touched(conn, db_path):
    _seed(conn)
    before_all = _snapshot(conn)
    before_other = _snapshot(conn, include_cart=False)
    server = web_svc.make_server(db_path, host="127.0.0.1", port=0)
    thread = _start(server)
    try:
        # add
        status, data = _json(_req(server, "/api/cart/add", method="POST",
                                  body={"product": "pan", "qty": 2, "unit": "ud"}))
        assert status == 200 and data["ok"] is True
        assert data["item"]["product"] == "pan" and data["item"]["quantity"] == 2.0
        assert data["count"] == 2
        status, cart = _json(_req(server, "/api/cart"))
        assert status == 200 and cart["count"] == 2
        assert {i["product"] for i in cart["items"]} == {"tomate", "pan"}
        # solo cart cambió; resto de tablas (incl. action_log/expenses/inventory/prices) idéntico
        assert _snapshot(conn, include_cart=False) == before_other
        # clear directo (NO action_log)
        status, data = _json(_req(server, "/api/cart/clear", method="POST", body={}))
        assert status == 200 and data["ok"] is True and data["cleared"] == 2
        assert data["items"] == [] and data["count"] == 0 and data["total"] == 0.0
        status, cart = _json(_req(server, "/api/cart"))
        assert status == 200 and cart["count"] == 0
        assert _snapshot(conn, include_cart=False) == before_other
        assert conn.execute("SELECT COUNT(*) FROM action_log WHERE kind LIKE 'cart%'").fetchone()[0] == 0
        # errores de validación / rutas
        assert _req(server, "/api/cart/add", method="POST", body={"qty": 1})[0] == 400
        assert _req(server, "/api/cart/add", method="POST",
                    body={"product": "x", "qty": 0})[0] == 400
        assert _req(server, "/api/cart/add", method="POST", body="{no-json")[0] == 400
        assert _req(server, "/api/cart/add", method="POST", body={"product": "x", "qty": "mala"})[0] == 400
        assert _req(server, "/api/otro", method="POST", body={})[0] == 404
        assert _req(server, "/api/nope")[0] == 404
        # nada cambió en tablas ajenas tras errores
        assert _snapshot(conn, include_cart=False) == before_other
    finally:
        _stop(server, thread)


def test_token_required_for_non_loopback_and_enforced(conn, db_path, monkeypatch):
    _seed(conn)
    monkeypatch.delenv("GROCERCLAW_WEB_TOKEN", raising=False)
    # 0.0.0.0 sin token → error y no arranca
    with pytest.raises(ValueError, match="GROCERCLAW_WEB_TOKEN"):
        web_svc.make_server(db_path, host="0.0.0.0", port=0)
    # env token requerido; con token arranca y se exige en / y /api/*
    monkeypatch.setenv("GROCERCLAW_WEB_TOKEN", "s3cret-token")
    server = web_svc.make_server(db_path, host="0.0.0.0", port=0)
    thread = _start(server)
    try:
        # sin token → 401/403
        st, raw = _req(server, "/api/health")[0], _req(server, "/api/health")[2]
        assert st in (401, 403)
        assert _req(server, "/api/summary")[0] in (401, 403)
        assert _req(server, "/api/cart/add", method="POST",
                    body={"product": "x", "qty": 1})[0] in (401, 403)
        assert _req(server, "/")[0] in (401, 403)
        assert _req(server, "/api/health?token=malo")[0] in (401, 403)
        assert _req(server, "/api/health", headers={"X-Web-Token": "malo"})[0] in (401, 403)
        # query token → 200
        st, data = _json(_req(server, "/api/health?token=s3cret-token"))
        assert st == 200 and data["ok"] is True
        # header token → 200
        st, data = _json(_req(server, "/api/health",
                              headers={"X-Web-Token": "s3cret-token"}))
        assert st == 200 and data["ok"] is True
        # root protegido con query; estáticos públicos
        st, headers, raw = _req(server, "/?token=s3cret-token")
        assert st == 200 and b"GrocerClaw" in raw
        assert _req(server, "/app.js")[0] == 200
        assert _req(server, "/manifest.json")[0] == 200
        # escritura con token (header) y sin token rechazada
        assert _req(server, "/api/cart/add", method="POST",
                    body={"product": "token-item", "qty": 1})[0] in (401, 403)
        assert "token-item" not in [i["product"] for i in cart_svc.list_items(conn)]
        st, data = _json(_req(server, "/api/cart/add", method="POST",
                              body={"product": "token-item", "qty": 1},
                              headers={"X-Web-Token": "s3cret-token"}))
        assert st == 200 and data["ok"] is True
        assert "token-item" in [i["product"] for i in cart_svc.list_items(conn)]
        # clear con query token
        st, data = _json(_req(server, "/api/cart/clear?token=s3cret-token",
                              method="POST", body={}))
        assert st == 200 and data["ok"] is True
    finally:
        _stop(server, thread)


def test_loopback_without_token_open_and_static_assets(conn, db_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_WEB_TOKEN", raising=False)
    server = web_svc.make_server(db_path, host="127.0.0.1", port=0)
    thread = _start(server)
    try:
        assert _req(server, "/api/health")[0] == 200
        assert _req(server, "/")[0] == 200
        assert _req(server, "/api/inventory")[0] == 200
    finally:
        _stop(server, thread)


def test_web_cli_help_and_nonloopback_without_token_fails(db_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_WEB_TOKEN", raising=False)
    p = subprocess.run(
        [sys.executable, "-m", "grocerclaw.cli", "--db", str(db_path),
         "web", "--help"], capture_output=True, text=True)
    assert p.returncode == 0 and "--host" in p.stdout and "--port" in p.stdout
    # 0.0.0.0 sin token: error claro y no se queda bloqueado sirviendo
    p2 = subprocess.run(
        [sys.executable, "-m", "grocerclaw.cli", "--db", str(db_path),
         "web", "--host", "0.0.0.0", "--port", "0"],
        capture_output=True, text=True, timeout=15)
    assert p2.returncode == 1
    assert "GROCERCLAW_WEB_TOKEN" in p2.stdout


def test_readme_miniapp_pwa_section():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text()
    for needle in ("Mini App / PWA", "GROCERCLAW_WEB_TOKEN", "--host 0.0.0.0",
                   "/api/summary", "/api/inventory", "/api/cart",
                   "/api/plan", "/api/flyers", "/api/health",
                   "/api/cart/add", "/api/cart/clear", "confirm-before-write",
                   "manifest.json", "sw.js", "no verificada"):
        assert needle in readme, f"falta {needle!r} en README"
