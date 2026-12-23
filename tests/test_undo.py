"""T26: undo/rollback auditado (receipt undo, cart clear --undo, store/goal --undo)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import actions as actions_svc
from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import cart as cart_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import receipts as rec_svc
from grocerclaw.services import reports as reports_svc
from grocerclaw.services import stores as store_svc

ITEMS_5 = [
    {"product": "tomate", "qty": 2, "unit": "kg", "price": 1.50},
    {"product": "pan", "qty": 1, "unit": "ud", "price": 0.90},
    {"product": "leche", "qty": 2, "unit": "ud", "price": 0.95},
    {"product": "gel", "qty": 1, "unit": "ud", "price": 2.50},
]
CATS_5 = ["alimentacion", "alimentacion", "alimentacion", "higiene"]
OCR = ("AHORRAMAS\n18/12/2026\nTOMATE 2 kg 1.50 3.00\nPAN 1 ud 0.90 0.90\n"
       "LECHE 2 ud 0.95 1.90\nGEL 1 ud 2.50 2.50\nTOTAL 8.30 EUR\n")


def _receipt(conn, text=OCR, path="/tmp/ahorramas.png"):
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
                           (path, text, "2026-12-18"))
        return int(cur.lastrowid)


# --- esquema / migración ---------------------------------------------------

def test_action_log_table_and_expenses_status_migration(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE expenses (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "amount REAL NOT NULL, store_id INTEGER, category TEXT NOT NULL DEFAULT 'general', "
                "created_at TEXT, source TEXT, receipt_id INTEGER, description TEXT)")
    raw.execute("INSERT INTO expenses(amount, category, created_at, source) "
                "VALUES (4.0, 'general', '2026-12-01 10:00:00', 'manual')")
    raw.commit(); raw.close()
    db_mod.init_db(db_path=path)
    db_mod.init_db(db_path=path)
    c = db_mod.connect(path)
    try:
        cols = {r[1] for r in c.execute("PRAGMA table_info(expenses)")}
        assert "status" in cols
        assert c.execute("SELECT status FROM expenses").fetchone()[0] == "active"
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "action_log" in tables
        acols = {r[1] for r in c.execute("PRAGMA table_info(action_log)")}
        assert {"id", "kind", "payload_json", "created", "undone"} <= acols
    finally:
        c.close()


# --- receipt undo ----------------------------------------------------------

def test_receipt_apply_logs_action_and_undo_restores_balance(conn):
    inv_svc.set_quantity(conn, "tomate", 1, unit="kg")
    inv_svc.set_quantity(conn, "leche", 1, unit="ud")
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    exp_svc.add_expense(conn, 50.0, store="Mercadona", category="alimentacion",
                        created_at="2026-12-10 10:00:00")
    before_summary = exp_svc.summary(conn, period="month", on="2026-12-17")
    before_goals = goals_svc.status(conn, on="2026-12-17")
    before_inv = {i["product"]: i["quantity"] for i in inv_svc.list_inventory(conn)}
    before_report = reports_svc.report_month(conn, on="2026-12-17")
    rid = _receipt(conn)

    applied = rec_svc.apply_receipt(conn, rid, ITEMS_5, store="Ahorramas",
                                    categories=CATS_5)
    assert applied["action_log_id"] is not None
    assert applied["itemized"] is True and applied["expenses_count"] == 4
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 58.30
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["count"] == 5
    inv_mid = {i["product"]: i["quantity"] for i in inv_svc.list_inventory(conn)}
    assert inv_mid["tomate"] == 3.0 and inv_mid["leche"] == 3.0
    assert inv_mid["pan"] == 1.0 and inv_mid["gel"] == 1.0
    assert rec_svc.get_receipt(conn, rid)["applied"] is True
    apply_log = actions_svc.latest(conn, "receipt_apply",
                                   match=lambda p: p.get("receipt_id") == rid)
    assert apply_log and apply_log["payload"]["expense_total"] == 8.30
    assert len(apply_log["payload"]["expense_ids"]) == 4
    assert apply_log["payload"]["items"][0]["category"] == "alimentacion"

    undone = rec_svc.undo_receipt(conn, rid)
    assert undone["undone"] is True
    assert undone["expenses_marked_undone"] == 4
    assert undone["expense_total_reverted"] == 8.30
    assert undone["apply_log_id"] == apply_log["id"]
    assert undone["audit_expense_id"]
    inv_after = {i["product"]: i["quantity"] for i in inv_svc.list_inventory(conn)}
    assert inv_after == before_inv  # inventario revertido exactamente
    assert len(undone["inventory_reverted"]) == 4

    # el balance del mes vuelve exactamente al de antes
    after_summary = exp_svc.summary(conn, period="month", on="2026-12-17")
    assert after_summary["total"] == before_summary["total"] == 50.0
    assert after_summary["count"] == before_summary["count"] == 1
    assert after_summary["by_category"] == before_summary["by_category"]
    assert goals_svc.status(conn, on="2026-12-17") == before_goals
    assert reports_svc.report_month(conn, on="2026-12-17")["total"] == before_report["total"]
    assert alerts_svc.alerts(conn, on="2026-12-17")["counts"]["budget"] == 0

    # no se borran datos: gastos originales y anulación quedan con status='undone'
    all_exp = exp_svc.list_expenses(conn, limit=100, include_undone=True)
    undone_rows = [e for e in all_exp if e["status"] == "undone"]
    assert len(undone_rows) == 5  # 4 originales + 1 anulación auditada
    assert len([e for e in undone_rows if e["receipt_id"] == rid]) == 5
    audit = next(e for e in undone_rows if e["description"] == f"ANULACIÓN recibo #{rid}")
    assert audit["amount"] == -8.30 and audit["status"] == "undone"
    assert len([e for e in all_exp if e["status"] == "active"]) == 1
    active = exp_svc.list_expenses(conn, limit=100)
    assert len(active) == 1 and active[0]["amount"] == 50.0

    # recibo vuelve a applied=false y parsed_json previo (None)
    rec = rec_svc.get_receipt(conn, rid)
    assert rec["applied"] is False and rec["parsed_json"] is None
    # action_log: apply marcado undone + entrada receipt_undo
    logs = actions_svc.list_log(conn, limit=50)
    assert logs[0]["kind"] == "receipt_undo" and logs[0]["undone"] is False
    apply_after = next(l for l in logs if l["id"] == apply_log["id"])
    assert apply_after["undone"] is True
    undo_payload = logs[0]["payload"]
    assert undo_payload["receipt_id"] == rid
    assert undo_payload["audit_expense_id"] == undone["audit_expense_id"]
    assert undo_payload["expense_total_reverted"] == 8.30

    # doble undo → error; re-aplicar funciona
    with pytest.raises(ValueError, match="no está aplicado"):
        rec_svc.undo_receipt(conn, rid)
    applied2 = rec_svc.apply_receipt(conn, rid, ITEMS_5, store="Ahorramas",
                                     categories=CATS_5)
    assert applied2["itemized"] is True
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 58.30
    assert rec_svc.undo_receipt(conn, rid)["undone"] is True
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 50.0


def test_receipt_undo_promo_total_and_legacy_single_expense(conn):
    # itemizado con promoción (--total 4.19 vs líneas 5.19)
    rid = _receipt(conn, text="DIA\nTOTAL 4.19 EUR\n", path="/tmp/dia.png")
    items = [{"product": "tomate", "qty": 2, "price": 1.6},
             {"product": "pringles", "qty": 1, "price": 1.99}]
    res = rec_svc.apply_receipt(conn, rid, items, store="Dia",
                                categories=["alimentacion", "ocio"], total=4.19)
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 4.19
    undone = rec_svc.undo_receipt(conn, rid)
    assert undone["expense_total_reverted"] == 4.19
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 0.0
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["count"] == 0
    active = exp_svc.list_expenses(conn)
    assert active == []

    # legacy (sin categories): 1 gasto, también reversible
    rid2 = _receipt(conn, text="LIDL\nTOTAL 8.20 EUR\n", path="/tmp/lidl.png")
    res2 = rec_svc.apply_receipt(conn, rid2, ITEMS_5, store="Lidl")  # legacy
    assert res2["itemized"] is False
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 8.30
    u2 = rec_svc.undo_receipt(conn, rid2)
    assert u2["expenses_marked_undone"] == 1
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 0.0
    assert rec_svc.get_receipt(conn, rid2)["applied"] is False


def test_receipt_undo_legacy_applied_without_action_log(conn):
    inv_svc.adjust(conn, "x", 5, unit="kg")
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, parsed_json, applied, date) "
            "VALUES (?, ?, ?, 1, ?)",
            ("/tmp/legacy.png", "10/12/2026\nTOTAL 2.00 EUR",
             json.dumps([{"product": "x", "qty": 2, "unit": "kg", "price": 1.0,
                          "line_total": 2.0}]), "2026-12-10"))
        rid = int(cur.lastrowid)
    exp_svc.add_expense(conn, 2.0, store="Dia", category="alimentacion",
                        source="receipt", receipt_id=rid, created_at="2026-12-10 10:00:00")
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 2.0
    res = rec_svc.undo_receipt(conn, rid)
    assert res["undone"] is True and res["apply_log_id"] is None
    assert res["expenses_marked_undone"] == 1
    assert inv_svc.get_item(conn, "x")["quantity"] == 3.0
    assert exp_svc.summary(conn, period="month", on="2026-12-17")["total"] == 0.0
    assert rec_svc.get_receipt(conn, rid)["applied"] is False
    logs = actions_svc.list_log(conn)
    assert logs[0]["kind"] == "receipt_undo"


def test_receipt_undo_errors(conn):
    with pytest.raises(ValueError, match="no encontrado"):
        rec_svc.undo_receipt(conn, 999)
    rid = _receipt(conn)
    with pytest.raises(ValueError, match="no está aplicado"):
        rec_svc.undo_receipt(conn, rid)


# --- cart clear undo -------------------------------------------------------

def test_cart_clear_undo_restores_snapshot(conn):
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.6, store="Mercadona")
    cart_svc.add_item(conn, "arroz", quantity=1, price=1.2, purpose="despensa")
    before = cart_svc.list_items(conn)
    cleared = cart_svc.clear(conn)
    assert cleared == 2 and cart_svc.list_items(conn) == []
    log = actions_svc.latest(conn, "cart_clear")
    assert log and log["payload"]["count"] == 2
    res = cart_svc.undo_last_clear(conn)
    assert res["undone"] is True and res["restored_items"] == 2
    restored = cart_svc.list_items(conn)
    assert [i["product"] for i in restored] == ["tomate", "arroz"]
    assert [i["quantity"] for i in restored] == [2.0, 1.0]
    assert restored[1]["purpose"] == "despensa"
    assert restored[0]["price"] == 1.6 and restored[0]["store"] == "Mercadona"
    assert res["total"] == before[0]["line_total"] + before[1]["line_total"]
    logs = actions_svc.list_log(conn)
    assert logs[0]["kind"] == "cart_clear_undo"
    assert next(l for l in logs if l["id"] == log["id"])["undone"] is True
    with pytest.raises(ValueError, match="No hay ninguna"):
        cart_svc.undo_last_clear(conn)


def test_cart_clear_empty_does_not_log(conn):
    assert cart_svc.clear(conn) == 0
    assert actions_svc.list_log(conn) == []
    with pytest.raises(ValueError):
        cart_svc.undo_last_clear(conn)


# --- store / goal remove undo ---------------------------------------------

def test_store_remove_undo_restores_store_prices_and_history(conn):
    store_svc.set_price(conn, "Lidl", "tomate", 1.5)
    store_svc.set_price(conn, "Lidl", "tomate", 1.65)
    store_svc.update_store(conn, "Lidl", notes="barato")
    assert store_svc.remove_store(conn, "Lidl") is True
    assert store_svc.find_store(conn, "Lidl") is None
    assert store_svc.list_prices(conn) == []
    log = actions_svc.latest(conn, "store_remove")
    assert log and log["payload"]["store"]["name"] == "Lidl"
    res = store_svc.undo_remove_store(conn, "lidl")
    assert res["undone"] is True and res["store"]["name"] == "Lidl"
    assert res["store"]["notes"] == "barato"
    assert res["prices_restored"] == 1 and res["price_history_restored"] == 2
    assert store_svc.get_price(conn, "Lidl", "tomate")["price"] == 1.65
    assert store_svc.price_history(conn, "tomate")["count"] == 2
    assert actions_svc.list_log(conn)[0]["kind"] == "store_remove_undo"
    with pytest.raises(ValueError, match="No hay ninguna tienda"):
        store_svc.undo_remove_store(conn, "Lidl")


def test_goal_remove_undo_restores_goal(conn):
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    before = goals_svc.status(conn, on="2026-12-17")
    assert goals_svc.remove_goal(conn, "alimentacion") is True
    assert goals_svc.status(conn, on="2026-12-17") == []
    res = goals_svc.undo_remove_goal(conn, "Alimentación")
    assert res["undone"] is True and res["goal"]["name"] == "Alimentación"
    assert goals_svc.status(conn, on="2026-12-17") == before
    log = actions_svc.latest(conn, "goal_remove_undo")
    assert log is not None
    with pytest.raises(ValueError, match="No hay ningún objetivo"):
        goals_svc.undo_remove_goal(conn, "Alimentación")


# --- CLI -------------------------------------------------------------------

def test_cli_receipt_undo_returns_to_previous_summary(cli, monkeypatch):
    from grocerclaw.services import receipts as receipts_svc
    monkeypatch.setattr(receipts_svc, "ocr_image",
                        lambda path, lang="spa+eng", timeout=120: OCR)
    cli("expense", "add", "40", "--store", "Mercadona", "--category", "alimentacion",
        "--date", "2026-12-10")
    code, before = cli("expense", "summary", "--period", "month", "--on", "2026-12-17")
    assert before["total"] == 40.0
    code, rec = cli("receipt", "ocr", "/tmp/ahorramas.png")
    rid = rec["receipt"]["id"]
    items = json.dumps([{"product": "tomate", "qty": 2, "unit": "kg", "price": 1.5},
                        {"product": "pan", "qty": 1, "unit": "ud", "price": 0.9}])
    code, applied = cli("receipt", "apply", rid, "--items", items,
                        "--categories", '["alimentacion","alimentacion"]',
                        "--store", "Ahorramas", "--total", "3.30")
    assert code == 0 and applied["expense_total"] == 3.30
    code, mid = cli("expense", "summary", "--period", "month", "--on", "2026-12-17")
    assert mid["total"] == 43.30 and mid["count"] == 3
    code, undo = cli("receipt", "undo", rid)
    assert code == 0 and undo["undone"] is True
    assert undo["expenses_marked_undone"] == 2 and undo["expense_total_reverted"] == 3.30
    code, after = cli("expense", "summary", "--period", "month", "--on", "2026-12-17")
    assert after["total"] == before["total"] == 40.0
    assert after["count"] == before["count"] == 1
    code, lst = cli("expense", "list")
    assert lst["count"] == 1 and lst["expenses"][0]["amount"] == 40.0
    code, all_lst = cli("expense", "list", "--all")
    assert all_lst["count"] == 4  # 1 activo + 2 originales undone + 1 anulación undone
    assert sum(1 for e in all_lst["expenses"] if e["status"] == "undone") == 3
    code, show = cli("receipt", "show", rid)
    assert show["receipt"]["applied"] is False
    code, err = cli("receipt", "undo", rid)
    assert code == 1 and "no está aplicado" in err["error"]


def test_cli_undo_flags_cart_store_goal(cli):
    cli("cart", "add", "tomate", "--qty", "2", "--price", "1.6")
    code, out = cli("cart", "clear")
    assert code == 0 and out == {"cleared": 1}
    code, out = cli("cart", "clear", "--undo")
    assert code == 0 and out["undone"] is True and out["restored_items"] == 1
    assert cli("cart", "list")[1]["count"] == 1

    cli("stores", "add", "Lidl")
    cli("price", "set", "Lidl", "tomate", "1.5")
    code, out = cli("stores", "remove", "Lidl")
    assert code == 0 and out == {"removed": True, "store": "Lidl"}
    code, out = cli("stores", "remove", "Lidl", "--undo")
    assert code == 0 and out["undone"] is True and out["store"]["name"] == "Lidl"
    assert cli("price", "list", "tomate")[1]["prices"][0]["store"] == "Lidl"

    cli("goal", "set", "Hogar", "300", "month")
    code, out = cli("goal", "remove", "Hogar")
    assert code == 0 and out == {"removed": True, "goal": "Hogar"}
    code, out = cli("goal", "remove", "Hogar", "--undo")
    assert code == 0 and out["undone"] is True and out["goal"]["name"] == "Hogar"
    assert cli("goal", "status")[1]["count"] == 1
