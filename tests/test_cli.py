"""CLI: subcomandos de DESIGN §5.1, JSON determinista y códigos de error."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from grocerclaw import db as db_mod

REPO_ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


# --- stores / price --------------------------------------------------------

def test_cli_stores_full_cycle(cli):
    code, out = cli("stores", "list")
    assert code == 0 and out == {"count": 0, "stores": []}

    code, out = cli("stores", "add", "Mercadona", "--notes", "super")
    assert code == 0 and out["store"]["name"] == "Mercadona"
    sid = out["store"]["id"]

    code, out = cli("stores", "add", "mercadona")  # idempotente
    assert code == 0 and out["store"]["id"] == sid

    code, out = cli("stores", "update", "Mercadona", "--new-name", "Mercadona Centro",
                    "--notes", "frutería")
    assert code == 0 and out["store"]["name"] == "Mercadona Centro"
    assert out["store"]["notes"] == "frutería"

    code, out = cli("stores", "list")
    assert out["count"] == 1
    assert out["stores"][0]["name"] == "Mercadona Centro"

    code, out = cli("stores", "remove", "Mercadona Centro")
    assert code == 0 and out == {"removed": True, "store": "Mercadona Centro"}

    code, out = cli("stores", "remove", "Mercadona Centro")
    assert code == 1 and "no encontrada" in out["error"]


def test_cli_price_set_and_list(cli):
    code, out = cli("price", "set", "Mercadona", "arroz", "1.25")
    assert code == 0 and out["price"] == {
        "store": "Mercadona", "product": "arroz", "price": 1.25,
        "unit": "ud", "size": 1.0, "unit_price": 1.25}
    cli("price", "set", "Carrefour", "arroz", "1.10")
    code, out = cli("price", "list", "arroz")
    assert code == 0 and out["count"] == 2
    assert [p["store"] for p in out["prices"]] == ["Carrefour", "Mercadona"]
    code, out = cli("price", "list")
    assert code == 0 and out["count"] == 2


# --- cart / trip -----------------------------------------------------------

def test_cli_cart_cycle(cli):
    code, out = cli("cart", "add", "tomate", "--qty", "2", "--unit", "kg",
                    "--price", "1.60", "--store", "Mercadona")
    assert code == 0
    item = out["item"]
    assert item["product"] == "tomate" and item["quantity"] == 2.0
    assert item["price"] == 1.6 and item["unit"] == "kg"
    assert item["store"] == "Mercadona" and item["line_total"] == 3.2

    code, out = cli("cart", "add", "arroz", "--qty", "1", "--price", "1.15",
                    "--store", "Mercadona", "--purpose", "despensa")
    assert code == 0 and out["item"]["purpose"] == "despensa"

    code, out = cli("cart", "list")
    assert code == 0 and out["count"] == 2 and out["total"] == 4.35

    code, out = cli("cart", "clear")
    assert code == 0 and out == {"cleared": 2}
    code, out = cli("cart", "list")
    assert out == {"count": 0, "items": [], "total": 0} or out["count"] == 0


def test_cli_trip_finish_and_views(cli):
    cli("cart", "add", "tomate", "--qty", "2", "--unit", "kg", "--price", "1.60",
        "--store", "Mercadona")
    cli("cart", "add", "arroz", "--qty", "1", "--price", "1.15", "--store", "Mercadona")
    code, out = cli("trip", "finish", "--store", "Mercadona")
    assert code == 0 and out["status"] == "ok"
    assert out["trip"]["total"] == 4.35
    assert out["expense"]["amount"] == 4.35 and out["expense"]["source"] == "cart"
    inv = {i["product"]: i["quantity"] for i in out["inventory"]}
    assert inv == {"tomate": 2.0, "arroz": 1.0}

    code, out = cli("inv", "list")
    assert code == 0 and {i["product"]: i["quantity"] for i in out["items"]} == inv

    code, out = cli("trip", "list")
    assert code == 0 and out["count"] == 1 and out["trips"][0]["items_count"] == 2

    code, out = cli("trip", "show", out["trips"][0]["id"])
    assert code == 0 and out["trip"]["store"] == "Mercadona"

    code, out = cli("cart", "list")
    assert out["count"] == 0

    code, out = cli("trip", "finish")
    assert code == 0 and out["status"] == "empty"


def test_cli_inv_adjust_and_expires(cli):
    code, out = cli("inv", "adjust", "arroz", "2", "--unit", "kg",
                    "--expires", "2026-12-30")
    assert code == 0 and out["item"]["quantity"] == 2.0
    assert out["item"]["expires_on"] == "2026-12-30"
    code, out = cli("inv", "adjust", "arroz", "-0.5")
    assert code == 0 and out["item"]["quantity"] == 1.5
    assert out["item"]["expires_on"] == "2026-12-30"
    code, out = cli("inv", "list")
    assert out["count"] == 1


# --- receipts --------------------------------------------------------------

def test_cli_receipt_ocr_apply_flow(cli, db_path, tmp_path, monkeypatch):
    from grocerclaw.services import receipts as receipts_svc
    image = tmp_path / "ticket.png"
    image.write_bytes(b"x")
    monkeypatch.setattr(receipts_svc, "ocr_image",
                        lambda path, lang="spa+eng", timeout=120: "MERCADONA\nTOMATE 2 kg 1.60")
    code, out = cli("receipt", "ocr", image)
    assert code == 0
    rid = out["receipt"]["id"]
    assert out["receipt"]["applied"] is False
    assert "TOMATE" in out["receipt"]["ocr_text"]

    items = json.dumps([{"product": "tomate", "qty": 2, "unit": "kg", "price": 1.6},
                        {"product": "arroz", "qty": 1, "price": 1.15}])
    code, out = cli("receipt", "apply", rid, "--items", items, "--store", "Mercadona")
    assert code == 0 and out["total"] == 4.35 and out["items_count"] == 2
    assert out["expense"]["source"] == "receipt"
    assert out["receipt"]["applied"] is True

    code, out = cli("receipt", "show", rid)
    assert code == 0 and out["receipt"]["applied"] is True
    code, out = cli("receipt", "list")
    assert out["count"] == 1

    code, out = cli("receipt", "apply", rid, "--items", items)
    assert code == 1 and "ya fue aplicado" in out["error"]

    code, out = cli("inv", "list")
    assert {i["product"]: i["quantity"] for i in out["items"]} == {"tomate": 2.0, "arroz": 1.0}
    code, out = cli("expense", "list")
    assert out["count"] == 1 and out["expenses"][0]["amount"] == 4.35


# --- expenses / goals / alerts / settings ----------------------------------

def test_cli_expense_goal_alerts(cli):
    code, out = cli("expense", "add", "120", "--store", "Mercadona",
                    "--category", "alimentacion", "--date", "2026-12-15")
    assert code == 0 and out["expense"]["amount"] == 120.0
    cli("expense", "add", "30", "--store", "Farmacia", "--category", "salud",
        "--date", "2026-12-16")
    code, out = cli("expense", "summary", "--period", "week", "--on", "2026-12-17")
    assert code == 0 and out["total"] == 150.0 and out["count"] == 2
    assert out["since"] == "2026-12-14" and out["until"] == "2026-12-20"
    code, out = cli("expense", "summary", "--period", "month", "--category",
                    "alimentacion", "--on", "2026-12-17")
    assert out["total"] == 120.0 and out["count"] == 1

    code, out = cli("goal", "set", "Alimentación", "100", "month",
                    "--category", "alimentacion")
    assert code == 0 and out["goal"]["target_amount"] == 100.0
    code, out = cli("goal", "status", "--on", "2026-12-17")
    assert code == 0 and out["count"] == 1
    g = out["goals"][0]
    assert g["spent"] == 120.0 and g["pct"] == 120.0 and g["status"] == "exceeded"

    cli("inv", "adjust", "arroz", "0.2", "--unit", "kg")
    cli("inv", "adjust", "leche", "2", "--expires", "2026-12-19")
    code, out = cli("alerts", "--on", "2026-12-17")
    assert code == 0 and out["counts"]["low_stock"] == 1
    assert out["counts"]["expiring"] == 1 and out["counts"]["budget"] == 1
    types = sorted(a["type"] for a in out["alerts"])
    assert types == ["budget", "expiring", "goal_drift", "insight", "low_stock"]
    assert out["counts"]["goal_drift"] == 1
    gd = next(a for a in out["alerts"] if a["type"] == "goal_drift")
    assert gd["kind"] == "goal_drift" and gd["severity"] == "warn"

    code, out = cli("goal", "remove", "alimentación")
    assert code == 0 and out["removed"] is True
    code, out = cli("goal", "remove", "alimentación")
    assert code == 1

    code, out = cli("settings", "set", "low_stock_threshold", "0.1")
    assert code == 0 and out["setting"] == {"key": "low_stock_threshold", "value": "0.1"}
    code, out = cli("settings", "get", "low_stock_threshold")
    assert code == 0 and out["value"] == "0.1"
    code, out = cli("settings", "list")
    assert any(s["key"] == "expiry_days" for s in out["settings"])
    code, out = cli("alerts", "--on", "2026-12-17")
    assert out["counts"]["low_stock"] == 0


# --- errores y determinismo ------------------------------------------------

def test_cli_error_json_and_exit_code(cli):
    code, out = cli("stores", "remove", "noexiste")
    assert code == 1 and set(out) == {"error"}

    code, out = cli("price", "set", "Mercadona", "x", "-1")
    assert code == 1 and "negativo" in out["error"]

    code, out = cli("receipt", "apply", "999", "--items", "[]")
    assert code == 1 and "no encontrado" in out["error"]


def test_cli_deterministic_output_and_idempotent_schema(db_path):
    def run(*args):
        proc = subprocess.run(
            [sys.executable, "-m", "grocerclaw.cli", "--db", str(db_path), *args],
            capture_output=True, text=True, cwd=str(REPO_ROOT), check=True)
        return proc.stdout

    out1 = run("stores", "list")
    assert out1 == '{"count": 0, "stores": []}\n'
    run("stores", "add", "Mercadona")
    run("price", "set", "Mercadona", "arroz", "1.25")
    a = run("price", "list", "arroz")
    b = run("price", "list", "arroz")
    assert a == b
    data = json.loads(a)
    # claves ordenadas y valores estables (sin timestamps en la comparación)
    assert list(data.keys()) == ["count", "prices"]
    assert data["prices"][0]["price"] == 1.25
    # re-init del esquema no rompe ni duplica
    db_mod.init_db(db_path=db_path)
    db_mod.init_db(db_path=db_path)
    assert json.loads(run("stores", "list"))["count"] == 1


def test_cli_help_available_for_subcommands():
    for args in (["--help"], ["cart", "add", "--help"], ["receipt", "apply", "--help"],
                 ["goal", "set", "--help"], ["alerts", "--help"]):
        proc = subprocess.run(
            [sys.executable, "-m", "grocerclaw.cli", *args],
            capture_output=True, text=True, cwd=str(REPO_ROOT))
        assert proc.returncode == 0
        assert "usage" in proc.stdout.lower()



# --- price history (F4) ----------------------------------------------------

def test_cli_price_history_with_delta(cli):
    cli("price", "set", "Mercadona", "tomate", "1.60")
    cli("price", "set", "Mercadona", "tomate", "1.90")
    cli("price", "set", "Lidl", "tomate", "1.50")
    code, out = cli("price", "history", "tomate")
    assert code == 0 and out["product"] == "tomate" and out["count"] == 3
    latest = out["history"][0]
    assert latest["store"] == "Lidl" and latest["price"] == 1.5
    assert latest["previous_price"] is None and latest["delta_pct"] is None
    merca_latest = next(h for h in out["history"] if h["store"] == "Mercadona")
    assert merca_latest["price"] == 1.9 and merca_latest["previous_price"] == 1.6
    assert merca_latest["delta"] == 0.3 and merca_latest["delta_pct"] == 18.75
    code, out = cli("price", "history", "tomate", "--limit", "1")
    assert code == 0 and out["count"] == 1 and out["history"][0]["store"] == "Lidl"
    code, out = cli("price", "history", "tomate", "--store", "Mercadona")
    assert code == 0 and out["count"] == 2
    assert all(h["store"] == "Mercadona" for h in out["history"])


# --- report month/week (F3) ------------------------------------------------

def test_cli_report_month_and_week(cli):
    cli("expense", "add", "100", "--store", "Mercadona", "--category", "alimentacion",
        "--date", "2026-12-15")
    cli("expense", "add", "50", "--store", "Lidl", "--category", "higiene",
        "--date", "2026-12-16")
    cli("goal", "set", "Alimentación", "300", "month", "--category", "alimentacion")
    code, out = cli("report", "month", "--on", "2026-12-17")
    assert code == 0 and out["period"] == "month"
    assert out["total"] == 150.0 and out["count"] == 2
    assert out["since"] == "2026-12-01" and out["until"] == "2026-12-31"
    assert [c["category"] for c in out["by_category"]] == ["alimentacion", "higiene"]
    assert [s["store"] for s in out["by_store"]] == ["Mercadona", "Lidl"]
    assert out["comparison"]["previous_total"] == 0.0
    assert out["comparison"]["delta"] == 150.0
    assert out["comparison"]["delta_pct"] is None
    assert out["goals"][0]["name"] == "Alimentación"
    # determinismo (sin campos volátiles)
    code, out2 = cli("report", "month", "--on", "2026-12-17")
    assert out == out2
    code, out = cli("report", "week", "--on", "2026-12-17")
    assert code == 0 and out["period"] == "week"
    assert out["since"] == "2026-12-14" and out["total"] == 150.0
    code, out = cli("report", "month", "--on", "2026-12-17", "--top", "1")
    assert code == 0 and len(out["top_items"]) <= 1


def test_cli_report_help():
    for sub in (["report", "--help"], ["report", "month", "--help"],
                ["report", "week", "--help"]):
        proc = subprocess.run(
            [sys.executable, "-m", "grocerclaw.cli", *sub],
            capture_output=True, text=True, cwd=str(REPO_ROOT))
        assert proc.returncode == 0 and "usage" in proc.stdout.lower()


# --- receipt extract (T23) -------------------------------------------------

def test_cli_receipt_extract_fallback_and_llm(cli, monkeypatch):
    from grocerclaw.services import receipts as receipts_svc
    from grocerclaw.services import llm_extract as llm_svc
    monkeypatch.setattr(receipts_svc, "ocr_image",
                        lambda path, lang="spa+eng", timeout=120:
                        "MERCADONA\n15/12/2026\nTOMATE 2 kg 1.50 3.00\n"
                        "PAN 1 ud 0.90 0.90\nTOTAL 3.90 EUR\n")
    code, out = cli("receipt", "ocr", "/tmp/t23.png")
    rid = out["receipt"]["id"]

    # fallback heurístico sin LLM
    code, out = cli("receipt", "extract", rid, "--no-llm")
    assert code == 0 and out["source"] == "fallback_heuristic"
    assert out["schema_valid"] is True
    ext = out["extraction"]
    assert ext["total"] == 3.9 and ext["date"] == "2026-12-15"
    assert [i["product"] for i in ext["items"]] == ["TOMATE", "PAN"]
    assert "fallback_reason" in out

    # camino LLM structured output (transporte monkeypatched)
    payload = {"store": "MERCADONA", "date": "2026-12-15", "currency": "EUR",
               "total": 3.9, "items": [
                   {"product": "tomate", "qty": 2, "unit": "kg", "price": 1.5,
                    "category": "alimentacion"},
                   {"product": "pan", "qty": 1, "unit": "ud", "price": 0.9,
                    "category": "alimentacion"}]}
    resp = {"choices": [{"finish_reason": "stop",
                         "message": {"content": json.dumps(payload)}}]}
    monkeypatch.setattr(llm_svc, "_post_json", lambda url, p, timeout: resp)
    code, out = cli("receipt", "extract", rid)
    assert code == 0 and out["source"] == "llm_json_schema"
    assert out["schema_valid"] is True and out["errors"] == []
    assert out["extraction"]["total"] == 3.9
    assert len(out["extraction"]["items"]) == 2

    # error: recibo inexistente
    code, out = cli("receipt", "extract", "999", "--no-llm")
    assert code == 1 and "no encontrado" in out["error"]


# --- digest morning (T24) --------------------------------------------------

def test_cli_digest_morning(cli):
    cli("goal", "set", "Hogar", "300", "month")
    cli("expense", "add", "60", "--store", "Mercadona", "--category", "alimentacion",
        "--date", "2026-12-16")
    cli("inv", "adjust", "leche", "2", "--expires", "2026-12-19")
    cli("inv", "adjust", "aceite", "0.5", "--unit", "l")
    code, out = cli("digest", "morning", "--on", "2026-12-17")
    assert code == 0 and out["date"] == "2026-12-17"
    assert out["sections"] == ["budget", "expiring", "week", "low_stock",
                               "anomalies"]
    assert out["count"] == 5
    assert out["budget"]["left_to_spend"] == 240.0
    assert out["expiring"]["count"] == 1
    assert out["week"]["total"] == 60.0
    assert out["low_stock"]["items"][0]["product"] == "aceite"
    assert "Presupuesto Hogar" in out["text"]
    assert all(len(line) < 300 for line in out["text"].splitlines())
    assert "—" not in out["text"]
    # determinista
    code, out2 = cli("digest", "morning", "--on", "2026-12-17")
    assert out == out2
    # --top
    code, out3 = cli("digest", "morning", "--on", "2026-12-17", "--top", "1")
    assert len(out3["low_stock"]["items"]) == 1


def test_cli_digest_empty_and_help(cli):
    code, out = cli("digest", "morning", "--on", "2026-12-17")
    assert code == 0 and out["sections"] == [] and out["text"] == ""
    for sub in (["digest", "--help"], ["digest", "morning", "--help"]):
        proc = subprocess.run(
            [sys.executable, "-m", "grocerclaw.cli", *sub],
            capture_output=True, text=True, cwd=str(REPO_ROOT))
        assert proc.returncode == 0 and "usage" in proc.stdout.lower()
