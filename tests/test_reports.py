"""F3: informe mensual/semanal (report month|week) — totales, comparativa, goals, top items."""
from __future__ import annotations

import json

import pytest

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import receipts as rec_svc
from grocerclaw.services import reports as svc
from grocerclaw.services import trips as trip_svc


def test_empty_month_report_shape_and_zero_comparison(conn):
    rep = svc.report_month(conn, on="2026-12-17")
    assert rep["period"] == "month" and rep["label"] == "2026-12"
    assert rep["since"] == "2026-12-01" and rep["until"] == "2026-12-31"
    assert rep["total"] == 0 and rep["count"] == 0
    assert rep["by_category"] == [] and rep["by_store"] == []
    comp = rep["comparison"]
    assert comp["previous_since"] == "2026-11-01" and comp["previous_until"] == "2026-11-30"
    assert comp["previous_label"] == "2026-11"
    assert comp["previous_total"] == 0.0 and comp["previous_count"] == 0
    assert comp["delta"] == 0.0 and comp["delta_pct"] == 0.0
    assert comp["direction"] == "same"
    assert rep["goals"] == [] and rep["top_items"] == []


def test_month_breakdown_and_comparison_with_previous_month(conn):
    exp_svc.add_expense(conn, 100.0, store="Mercadona", category="alimentacion",
                        created_at="2026-12-10 10:00:00")
    exp_svc.add_expense(conn, 50.0, store="Lidl", category="higiene",
                        created_at="2026-12-12 10:00:00")
    exp_svc.add_expense(conn, 80.0, store="Mercadona", category="alimentacion",
                        created_at="2026-11-20 10:00:00")
    rep = svc.report_month(conn, on="2026-12-17")
    assert rep["total"] == 150.0 and rep["count"] == 2
    assert rep["by_category"] == [
        {"category": "alimentacion", "parent": "alimentacion", "total": 100.0,
         "count": 1, "pct": 66.7},
        {"category": "higiene", "parent": "higiene", "total": 50.0, "count": 1,
         "pct": 33.3},
    ]
    # T31: agregado por categoría madre
    assert rep["by_parent"] == [
        {"parent": "alimentacion", "total": 100.0, "count": 1, "pct": 66.7},
        {"parent": "higiene", "total": 50.0, "count": 1, "pct": 33.3},
    ]
    assert rep["by_store"] == [
        {"store": "Mercadona", "total": 100.0, "count": 1, "pct": 66.7},
        {"store": "Lidl", "total": 50.0, "count": 1, "pct": 33.3},
    ]
    comp = rep["comparison"]
    assert comp["previous_total"] == 80.0 and comp["previous_count"] == 1
    assert comp["delta"] == 70.0 and comp["delta_pct"] == 87.5
    assert comp["direction"] == "up"
    # la suma de desgloses cuadra con el total
    assert round(sum(c["total"] for c in rep["by_category"]), 2) == rep["total"]
    assert round(sum(s["total"] for s in rep["by_store"]), 2) == rep["total"]


def test_comparison_previous_zero_current_positive(conn):
    exp_svc.add_expense(conn, 40.0, category="alimentacion",
                        created_at="2026-12-05 10:00:00")
    rep = svc.report_month(conn, on="2026-12-17")
    comp = rep["comparison"]
    assert comp["previous_total"] == 0.0
    assert comp["delta"] == 40.0 and comp["delta_pct"] is None
    assert comp["direction"] == "up"


def test_report_includes_goals_status(conn):
    goals_svc.set_goal(conn, "Alimentación", 200, "month", category="alimentacion")
    exp_svc.add_expense(conn, 100.0, category="alimentacion",
                        created_at="2026-12-10 10:00:00")
    rep = svc.report_month(conn, on="2026-12-17")
    assert len(rep["goals"]) == 1
    g = rep["goals"][0]
    assert g["name"] == "Alimentación" and g["spent"] == 100.0
    assert g["left_to_spend"] == 100.0 and g["pace_daily"] == 6.67
    assert g["status"] == "ok"


def test_top_items_aggregates_trip_items_and_receipts(conn, monkeypatch):
    # Viaje: tomate 2 kg × 1,60 + arroz 2 ud × 1,20
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.6, store="Mercadona")
    cart_svc.add_item(conn, "arroz", quantity=2, unit="ud", price=1.2, store="Mercadona")
    trip_svc.finish_trip(conn, store="Mercadona")
    with conn:
        conn.execute("UPDATE trips SET finished_at = '2026-12-10 10:00:00'")
    # Recibo itemizado: tomate 2 kg × 1,50 + gel 1 ud × 2,50
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
                           ("/tmp/r.png", "TOTAL 5.50 EUR"))
        rid = int(cur.lastrowid)
    rec_svc.apply_receipt(
        conn, rid,
        [{"product": "tomate", "qty": 2, "unit": "kg", "price": 1.5},
         {"product": "gel", "qty": 1, "unit": "ud", "price": 2.5}],
        store="Mercadona", categories=["alimentacion", "higiene"])
    with conn:
        conn.execute("UPDATE receipts SET created_at = '2026-12-12 10:00:00' WHERE id = ?", (rid,))
    # Recibo de noviembre (fuera del periodo)
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
                           ("/tmp/old.png", "TOTAL 9.00 EUR"))
        rid_old = int(cur.lastrowid)
    rec_svc.apply_receipt(conn, rid_old, [{"product": "caviar", "qty": 1, "price": 9.0}],
                          store="Lidl")
    with conn:
        conn.execute("UPDATE receipts SET created_at = '2026-11-15 10:00:00' WHERE id = ?",
                     (rid_old,))

    rep = svc.report_month(conn, on="2026-12-17", top=10)
    top = rep["top_items"]
    assert [t["product"] for t in top] == ["tomate", "gel", "arroz"]
    tomate = top[0]
    assert tomate["qty"] == 4.0 and tomate["unit"] == "kg"
    assert tomate["amount"] == 6.2  # 3,20 viaje + 3,00 recibo
    assert tomate["occurrences"] == 2 and tomate["sources"] == ["receipt", "trip"]
    assert tomate["store"] == "Mercadona"
    assert top[1]["product"] == "gel" and top[1]["amount"] == 2.5
    assert top[2]["product"] == "arroz" and top[2]["amount"] == 2.4
    assert all(t["product"] != "caviar" for t in top)
    # límite top N
    rep1 = svc.report_month(conn, on="2026-12-17", top=1)
    assert len(rep1["top_items"]) == 1 and rep1["top_items"][0]["product"] == "tomate"
    # noviembre: aparece el caviar
    nov = svc.report_month(conn, on="2026-11-20")
    assert any(t["product"] == "caviar" for t in nov["top_items"])


def test_top_items_prefers_expense_amount_on_promo_receipts(conn):
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
                           ("/tmp/promo.png", "TOTAL 4.19 EUR"))
        rid = int(cur.lastrowid)
    rec_svc.apply_receipt(
        conn, rid,
        [{"product": "tomate", "qty": 2, "price": 1.6},
         {"product": "pringles", "qty": 1, "price": 1.99}],
        store="Dia", categories=["alimentacion", "ocio"], total=4.19)
    with conn:
        conn.execute("UPDATE receipts SET created_at = '2026-12-15 10:00:00' WHERE id = ?", (rid,))
    rep = svc.report_month(conn, on="2026-12-17")
    by_prod = {t["product"]: t for t in rep["top_items"]}
    assert by_prod["tomate"]["amount"] == 2.58
    assert by_prod["pringles"]["amount"] == 1.61
    assert round(sum(t["amount"] for t in rep["top_items"]), 2) == 4.19


def test_week_report_bounds_and_previous_week_comparison(conn):
    exp_svc.add_expense(conn, 30.0, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    exp_svc.add_expense(conn, 20.0, category="alimentacion",
                        created_at="2026-12-10 10:00:00")  # semana anterior
    rep = svc.report_week(conn, on="2026-12-17")
    assert rep["period"] == "week"
    assert rep["since"] == "2026-12-14" and rep["until"] == "2026-12-20"
    assert rep["total"] == 30.0 and rep["count"] == 1
    comp = rep["comparison"]
    assert comp["previous_since"] == "2026-12-07" and comp["previous_until"] == "2026-12-13"
    assert comp["previous_total"] == 20.0
    assert comp["delta"] == 10.0 and comp["delta_pct"] == 50.0
    assert comp["direction"] == "up"


def test_build_report_invalid_period(conn):
    with pytest.raises(ValueError):
        svc.build_report(conn, period="year")


# --- T21b: fecha de compra de recibos (receipts.date) ----------------------

def test_parse_purchase_date_variants():
    from grocerclaw.services.receipts import parse_purchase_date
    assert parse_purchase_date("Compra\n13/12/2026 11:09\nTOTAL 5,00") == "2026-12-13"
    assert parse_purchase_date("29/11/2026 12:02 N° Tienda") == "2026-11-29"
    assert parse_purchase_date("Fecha: 2026-11-29") == "2026-11-29"
    assert parse_purchase_date("31/02/2026 inválida\n01/02/2026 válida") == "2026-02-01"
    assert parse_purchase_date("sin fechas TOTAL 3.00 EUR") is None
    assert parse_purchase_date(None) is None


def test_receipt_expense_uses_purchase_date_not_created_at(conn):
    # Gasto manual de diciembre (created_at)
    exp_svc.add_expense(conn, 50.0, store="Mercadona", category="alimentacion",
                        created_at="2026-12-10 10:00:00")
    # Recibo comprado el 29/11 pero aplicado el 17/12 (created_at dic)
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            ("/tmp/nov.png", "29/11/2026\nTOTAL 30.00 EUR", "2026-11-29"))
        rid = int(cur.lastrowid)
    rec_svc.apply_receipt(conn, rid, [{"product": "x", "qty": 1, "price": 30.0}],
                          store="Dia")
    with conn:
        conn.execute("UPDATE expenses SET created_at = '2026-12-17 10:00:00' "
                     "WHERE receipt_id = ?", (rid,))
    # Recibo sin date (fallback created_at = diciembre)
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
            ("/tmp/sin.png", "TOTAL 20.00 EUR"))
        rid2 = int(cur.lastrowid)
    rec_svc.apply_receipt(conn, rid2, [{"product": "y", "qty": 1, "price": 20.0}],
                          store="Lidl")
    with conn:
        conn.execute("UPDATE expenses SET created_at = '2026-12-12 10:00:00' "
                     "WHERE receipt_id = ?", (rid2,))

    dec = svc.report_month(conn, on="2026-12-17")
    assert dec["total"] == 70.0 and dec["count"] == 2       # 50 manual + 20 fallback
    comp = dec["comparison"]
    assert comp["previous_total"] == 30.0 and comp["previous_count"] == 1  # 29/11
    assert comp["delta"] == 40.0 and comp["delta_pct"] == 133.33
    nov = svc.report_month(conn, on="2026-11-29")
    assert nov["total"] == 30.0 and nov["count"] == 1
    # El desglose por tienda también usa la fecha de compra
    dec_stores = {s["store"]: s["total"] for s in dec["by_store"]}
    assert dec_stores == {"Mercadona": 50.0, "Lidl": 20.0}
    nov_stores = {s["store"]: s["total"] for s in nov["by_store"]}
    assert nov_stores == {"Dia": 30.0}


def test_receipt_top_items_follow_purchase_date(conn):
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            ("/tmp/nov2.png", "29/11/2026\nTOTAL 12.00 EUR", "2026-11-29"))
        rid = int(cur.lastrowid)
    rec_svc.apply_receipt(conn, rid,
                          [{"product": "turron", "qty": 1, "price": 12.0}],
                          store="Dia", categories=["alimentacion"])
    with conn:
        conn.execute("UPDATE expenses SET created_at = '2026-12-17 10:00:00' "
                     "WHERE receipt_id = ?", (rid,))
    dec = svc.report_month(conn, on="2026-12-17")
    assert dec["total"] == 0.0 and dec["top_items"] == []
    nov = svc.report_month(conn, on="2026-11-29")
    assert nov["total"] == 12.0
    assert [t["product"] for t in nov["top_items"]] == ["turron"]


def test_ocr_receipt_sets_purchase_date(conn, tmp_path, monkeypatch):
    image = tmp_path / "ticket.png"
    image.write_bytes(b"x")
    monkeypatch.setattr(rec_svc, "ocr_image",
                        lambda path, lang="spa+eng", timeout=120:
                        "DIA\n29/11/2026 12:02\nTOTAL 5.00 EUR\n")
    rec = rec_svc.ocr_receipt(conn, image)
    assert rec["date"] == "2026-11-29"
