"""T24: digest matinal proactivo (presupuesto, caducidades, semana, stock bajo)."""
from __future__ import annotations

from grocerclaw.services import digest as svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import inventory as inv_svc


def _assert_lines_short(res):
    for line in res["text"].splitlines():
        assert 0 < len(line) < 300, (len(line), line)


def test_empty_db_omits_everything(conn):
    res = svc.morning(conn, on="2026-12-17")
    assert res["date"] == "2026-12-17"
    assert res["sections"] == [] and res["count"] == 0 and res["text"] == ""
    for key in ("budget", "expiring", "week", "low_stock"):
        assert key not in res
    assert "—" not in res["text"]


def test_full_digest_sections_and_numbers(conn):
    goals_svc.set_goal(conn, "Hogar", 300, "month")  # global (category NULL)
    exp_svc.add_expense(conn, 100.0, store="Mercadona", category="alimentacion",
                        created_at="2026-12-16 10:00:00")   # semana en curso
    exp_svc.add_expense(conn, 50.0, store="Lidl", category="alimentacion",
                        created_at="2026-12-10 10:00:00")    # semana anterior
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-19")   # 2 días
    inv_svc.set_quantity(conn, "yogur", 1, unit="ud", expires_on="2026-12-15")   # caducado (-2)
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-24")     # 7 días → fuera
    inv_svc.set_quantity(conn, "aceite", 0.5, unit="l")
    inv_svc.set_quantity(conn, "huevos", 1, unit="ud")
    inv_svc.set_quantity(conn, "tomate", 2, unit="kg")

    res = svc.morning(conn, on="2026-12-17")
    assert res["sections"] == ["budget", "goal_risk", "expiring", "week",
                               "low_stock", "insights", "anomalies"]
    assert res["count"] == 7

    b = res["budget"]
    assert b["goal"] == "Hogar" and b["month"] == "2026-12"
    assert b["spent"] == 150.0 and b["target_amount"] == 300.0
    assert b["left_to_spend"] == 150.0 and b["pace_daily"] == 10.0
    assert b["days_left"] == 15 and b["pct"] == 50.0 and b["status"] == "ok"

    e = res["expiring"]
    assert e["count"] == 2
    assert [i["product"] for i in e["items"]] == ["yogur", "leche"]
    assert e["items"][0]["days_left"] == -2 and e["items"][1]["days_left"] == 2
    assert e["items"][1]["expires_on"] == "2026-12-19"
    assert "pan" not in [i["product"] for i in e["items"]]

    w = res["week"]
    assert w["since"] == "2026-12-14" and w["until"] == "2026-12-20"
    assert w["total"] == 100.0 and w["count"] == 1
    assert w["previous_total"] == 50.0 and w["previous_count"] == 1
    assert w["delta"] == 50.0 and w["delta_pct"] == 100.0 and w["direction"] == "up"

    ls = res["low_stock"]
    assert ls["top"] == 3 and ls["total_count"] == 4 and ls["count"] == 3
    assert [i["product"] for i in ls["items"]] == ["aceite", "huevos", "pan"]

    lines = res["text"].splitlines()
    assert len(lines) == 10
    _assert_lines_short(res)
    assert "Presupuesto Hogar (diciembre)" in lines[0]
    assert "150,00 € de 300,00 €" in lines[0] and "queda 150,00 €" in lines[0]
    assert "10,00 €/día" in lines[0] and "(15 días)" in lines[0]
    # T32: proyección (últimos 7 días por fecha de compra: 100 € el 16/12 → 14,29 €/día)
    assert lines[1] == "📈 Proyección: ~364,35 € (ritmo 7 días) → SUPERADO"
    fc = res["budget"]["forecast"]
    assert fc["spent"] == 150.0 and fc["last7_total"] == 100.0
    assert fc["pace_avg_7d"] == 14.29 and fc["days_left"] == 15
    assert fc["projected_month_total"] == 364.35 and fc["projected_pct"] == 121.5
    assert fc["forecast_status"] == "over" and fc["source"] == "pace_7d"
    # T51: sección goal_risk (proyección fin de mes vs objetivo) tras el presupuesto
    assert lines[2].startswith("⚠️ Riesgo objetivo Hogar: proyectado 364,35 € vs 300,00 €")
    gr = res["goal_risk"]
    assert gr["count"] == 1 and gr["items"][0]["name"] == "Hogar"
    assert gr["items"][0]["variance_pct"] == 21.45
    assert lines[3] == "⏳ Caducan pronto:"
    assert "yogur" in lines[4] and "caducó hace 2 días" in lines[4]
    assert "deséchalo y repón si hace falta" in lines[4]
    assert "leche" in lines[5] and "caduca en 2 días" in lines[5]
    assert "consume hoy/mañana (compra repuesto)" in lines[5]
    assert res["expiring"]["items"][1]["suggestion"] == "consume hoy/mañana (compra repuesto)"
    assert "Semana 14/12–20/12: 100,00 € (1 gastos)" in lines[6]
    assert "vs semana anterior 50,00 €" in lines[6] and "+100 %" in lines[6]
    assert "📦 Stock bajo (3 de 4 · 0 crít / 4 avisos): aceite 0,5 l · huevos 1 ud · pan 1 ud · +1 más" == lines[7]
    assert lines[8].startswith("💡 Objetivo \"Hogar\" en riesgo")
    assert "goal projection" in lines[8]
    assert res["insights"]["count"] == 1 and res["insights"]["items"][0]["kind"] == "goal_drift"
    # T51: anomalía por categoría (100 € esta semana vs media 12,50 € de 4 previas)
    assert lines[9].startswith("🔎 Anomalía alimentacion:")
    an = res["anomalies"]
    assert an["count"] == 1 and an["items"][0]["category"] == "alimentacion"
    assert an["items"][0]["this_week"] == 100.0
    assert an["items"][0]["baseline_avg"] == 12.5
    assert an["items"][0]["delta_pct"] == 700.0
    assert res["low_stock"]["by_severity"] == {"critical": 0, "warning": 4, "info": 0}
    assert "—" not in res["text"]


def test_only_budget_omits_other_sections(conn):
    goals_svc.set_goal(conn, "Hogar", 300, "month")
    res = svc.morning(conn, on="2026-12-17")
    assert res["sections"] == ["budget"] and res["count"] == 1
    assert "budget" in res and "expiring" not in res and "week" not in res
    assert "low_stock" not in res
    lines = res["text"].splitlines()
    assert len(lines) == 2
    assert lines[1] == "📈 Proyección: sin datos suficientes todavía"
    assert res["budget"]["forecast"]["forecast_status"] == "insufficient"
    _assert_lines_short(res)
    assert "—" not in res["text"]


def test_only_low_stock_section(conn):
    inv_svc.set_quantity(conn, "aceite", 0.2, unit="l")
    res = svc.morning(conn, on="2026-12-17")
    assert res["sections"] == ["low_stock"] and res["count"] == 1
    assert res["low_stock"]["total_count"] == 1
    assert res["text"].startswith("📦 Stock bajo (1 de 1 · 0 crít / 1 avisos): aceite 0,2 l")
    assert "—" not in res["text"]


def test_week_omitted_when_no_data_and_top_limit(conn):
    inv_svc.set_quantity(conn, "a", 0.1)
    inv_svc.set_quantity(conn, "b", 0.2)
    inv_svc.set_quantity(conn, "c", 0.3)
    inv_svc.set_quantity(conn, "d", 0.4)
    res = svc.morning(conn, on="2026-12-17", top=2)
    assert "week" not in res and "expiring" not in res and "budget" not in res
    assert res["low_stock"]["count"] == 2 and res["low_stock"]["total_count"] == 4
    assert "+2 más" in res["text"]


def test_long_section_is_clipped_under_300_chars(conn):
    for i in range(4):
        inv_svc.set_quantity(conn, f"producto con nombre larguísimo número {i} " + "x" * 80, 0.5)
    res = svc.morning(conn, on="2026-12-17", top=3)
    assert len(res["text"]) < 300
    assert res["text"].endswith("…")
    _assert_lines_short(res)


def test_week_uses_purchase_date_of_receipts(conn):
    # Recibo comprado la semana pasada pero aplicado hoy no debe contar esta semana
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            ("/tmp/old.png", "10/12/2026\nTOTAL 20.00 EUR", "2026-12-10"))
        rid = int(cur.lastrowid)
    from grocerclaw.services import receipts as rec_svc
    rec_svc.apply_receipt(conn, rid, [{"product": "x", "qty": 1, "price": 20.0}],
                          store="Dia")
    with conn:
        conn.execute("UPDATE expenses SET created_at='2026-12-17 10:00:00' WHERE receipt_id=?", (rid,))
    exp_svc.add_expense(conn, 30.0, store="Lidl", created_at="2026-12-16 10:00:00")
    res = svc.morning(conn, on="2026-12-17")
    w = res["week"]
    assert w["total"] == 30.0 and w["count"] == 1
    assert w["previous_total"] == 20.0 and w["delta"] == 10.0
