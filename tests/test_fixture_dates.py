"""T38: fechas fijas para fixtures (`receipt apply --date`, `trip finish --date`)."""
from __future__ import annotations

import pytest

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import receipts as rec_svc
from grocerclaw.services import trips as trip_svc


def _receipt(conn, date=None):
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            ("/tmp/t38.png", "TOTAL 3.20", date))
        return int(cur.lastrowid)


def test_receipt_apply_date_overrides_purchase_and_created_at(conn):
    rid = _receipt(conn)
    res = rec_svc.apply_receipt(
        conn, rid, [{"product": "tomate", "qty": 2, "unit": "kg", "price": 1.6}],
        store="Mercadona", date="2026-12-17")
    assert res["receipt"]["date"] == "2026-12-17"
    assert res["expense"]["created_at"] == "2026-12-17 12:00:00"
    stored = exp_svc.get_expense(conn, res["expense"]["id"])
    assert stored["created_at"] == "2026-12-17 12:00:00"
    # itemizado: todos los gastos llevan la fecha fija
    rid2 = _receipt(conn)
    cat = res["receipt"]["date"]
    assert cat == "2026-12-17"
    res2 = rec_svc.apply_receipt(
        conn, rid2,
        [{"product": "leche", "qty": 2, "unit": "l", "price": 0.95,
          "category": "lacteos"},
         {"product": "pan", "qty": 1, "unit": "ud", "price": 0.80,
          "category": "alimentacion"}],
        store="Mercadona", categories=["lacteos", "alimentacion"],
        date="2026-12-16")
    assert res2["receipt"]["date"] == "2026-12-16"
    assert [e["created_at"] for e in res2["expenses"]] == [
        "2026-12-16 12:00:00", "2026-12-16 12:00:00"]


def test_receipt_apply_date_overrides_existing_receipt_date_and_rejects_invalid(conn):
    rid = _receipt(conn, date="2026-12-15")
    res = rec_svc.apply_receipt(
        conn, rid, [{"product": "arroz", "qty": 1, "price": 1.15}],
        store="Mercadona", date="2026-12-17")
    assert res["receipt"]["date"] == "2026-12-17"
    assert res["expense"]["created_at"] == "2026-12-17 12:00:00"
    rid2 = _receipt(conn)
    with pytest.raises(ValueError):
        rec_svc.apply_receipt(
            conn, rid2, [{"product": "arroz", "qty": 1, "price": 1.15}],
            date="17/12/2026")
    assert rec_svc.get_receipt(conn, rid2)["applied"] is False


def test_trip_finish_date_sets_finished_at_and_expense_created_at(conn):
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.6,
                      store="Mercadona")
    res = trip_svc.finish_trip(conn, store="Mercadona", date="2026-12-17")
    assert res["status"] == "ok"
    assert res["trip"]["finished_at"] == "2026-12-17 12:00:00"
    assert res["expense"]["created_at"] == "2026-12-17 12:00:00"
    assert res["trip"]["total"] == 3.2
    assert cart_svc.list_items(conn) == []


def test_trip_finish_invalid_date_does_not_consume_cart(conn):
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.6)
    with pytest.raises(ValueError):
        trip_svc.finish_trip(conn, date="no-es-fecha")
    assert len(cart_svc.list_items(conn)) == 1
    assert trip_svc.list_trips(conn) == []
    assert exp_svc.list_expenses(conn) == []


def test_cli_trip_finish_and_receipt_apply_with_date(cli, conn):
    cli("cart", "add", "tomate", "--qty", "2", "--unit", "kg", "--price", "1.6",
        "--store", "Mercadona")
    code, out = cli("trip", "finish", "--store", "Mercadona",
                    "--date", "2026-12-17")
    assert code == 0 and out["status"] == "ok"
    assert out["trip"]["finished_at"] == "2026-12-17 12:00:00"
    assert out["expense"]["created_at"] == "2026-12-17 12:00:00"
    rid = _receipt(conn)
    code, out = cli("receipt", "apply", str(rid),
                    "--items", '[{"product":"arroz","qty":1,"price":1.15}]',
                    "--store", "Mercadona", "--date", "2026-12-16")
    assert code == 0
    assert out["receipt"]["date"] == "2026-12-16"
    assert out["expense"]["created_at"] == "2026-12-16 12:00:00"
    code, err = cli("trip", "finish", "--date", "mal")
    assert code == 1 and "error" in err
