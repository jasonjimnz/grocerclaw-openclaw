"""T30: «compra antes de que caduque» — suggest caducidad/compras, alerts y digest."""
from __future__ import annotations

import pytest

from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import settings as settings_svc
from grocerclaw.services import suggest as svc


@pytest.mark.parametrize("days,expected", [
    (0, "consume hoy/mañana (compra repuesto)"),
    (1, "consume hoy/mañana (compra repuesto)"),
    (2, "consume hoy/mañana (compra repuesto)"),
    (3, "usa en los próximos 2-3 días"),
    (4, "usa en los próximos 2-3 días"),
    (5, "usa en los próximos 2-3 días"),
    (6, "prioriza en la próxima compra"),
    (7, "prioriza en la próxima compra"),
])
def test_suggestion_for_boundaries(days, expected):
    assert svc.suggestion_for(days) == expected


def test_suggestion_for_expired():
    assert "caducó hace 2 día(s)" in svc.suggestion_for(-2)
    assert "deséchalo y repón" in svc.suggestion_for(-2)


def test_empty_plan(conn):
    plan = svc.caducidad_plan(conn, on="2026-12-17")
    assert plan == {"date": "2026-12-17", "window_days": 7, "items": [],
                    "count": 0, "groups": []}


def test_plan_items_suggestions_and_window(conn):
    inv_svc.set_quantity(conn, "leche", 4, unit="ud", expires_on="2026-12-19")      # +2
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-19")        # +2
    inv_svc.set_quantity(conn, "yogur", 2, unit="ud", expires_on="2026-12-20")      # +3
    inv_svc.set_quantity(conn, "manzana", 3, unit="kg", expires_on="2026-12-22")    # +5
    inv_svc.set_quantity(conn, "pasta", 1, unit="ud", expires_on="2026-12-23")      # +6
    inv_svc.set_quantity(conn, "arroz", 1, unit="kg", expires_on="2026-12-24")      # +7
    inv_svc.set_quantity(conn, "harina", 1, unit="kg", expires_on="2026-12-25")     # +8 → fuera
    inv_svc.set_quantity(conn, "sal", 1, unit="ud")                                  # sin fecha
    plan = svc.caducidad_plan(conn, on="2026-12-17")
    assert plan["date"] == "2026-12-17" and plan["window_days"] == 7
    assert plan["count"] == 6
    items = {i["product"]: i for i in plan["items"]}
    assert set(items) == {"leche", "pan", "yogur", "manzana", "pasta", "arroz"}
    assert items["leche"] == {
        "product": "leche", "qty": 4.0, "unit": "ud", "expires_on": "2026-12-19",
        "days_left": 2, "suggestion": "consume hoy/mañana (compra repuesto)"}
    assert items["yogur"]["days_left"] == 3
    assert items["yogur"]["suggestion"] == "usa en los próximos 2-3 días"
    assert items["manzana"]["days_left"] == 5
    assert items["manzana"]["suggestion"] == "usa en los próximos 2-3 días"
    assert items["pasta"]["days_left"] == 6
    assert items["pasta"]["suggestion"] == "prioriza en la próxima compra"
    assert items["arroz"]["days_left"] == 7
    assert items["arroz"]["suggestion"] == "prioriza en la próxima compra"
    # fechas ISO y orden determinista por fecha y producto
    dates = [i["expires_on"] for i in plan["items"]]
    assert dates == sorted(dates)
    assert [i["product"] for i in plan["items"]][:2] == ["leche", "pan"]
    # ventana configurable (setting o --days)
    settings_svc.set_setting(conn, "expiry_days", "2")
    assert [i["product"] for i in svc.caducidad_plan(conn, on="2026-12-17")["items"]] == ["leche", "pan"]
    assert len(svc.caducidad_plan(conn, on="2026-12-17", days=8)["items"]) == 7
    # determinismo
    assert svc.caducidad_plan(conn, on="2026-12-17", days=7) == plan


def test_expired_included_with_special_suggestion(conn):
    inv_svc.set_quantity(conn, "leche", 1, unit="ud", expires_on="2026-12-15")
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-17")
    plan = svc.caducidad_plan(conn, on="2026-12-17")
    assert [(i["product"], i["days_left"]) for i in plan["items"]] == [
        ("leche", -2), ("pan", 0)]
    assert "caducó hace 2 día(s)" in plan["items"][0]["suggestion"]
    assert plan["items"][1]["suggestion"] == "consume hoy/mañana (compra repuesto)"


def test_grouping_same_day_plus_minus_one(conn):
    inv_svc.set_quantity(conn, "leche", 4, unit="ud", expires_on="2026-12-19")
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-19")
    inv_svc.set_quantity(conn, "yogur", 2, unit="ud", expires_on="2026-12-20")
    inv_svc.set_quantity(conn, "manzana", 3, unit="kg", expires_on="2026-12-22")
    inv_svc.set_quantity(conn, "pasta", 1, unit="ud", expires_on="2026-12-17")
    plan = svc.caducidad_plan(conn, on="2026-12-17")
    groups = plan["groups"]
    assert len(groups) == 3
    assert groups[0]["expires_on"] == "2026-12-17"
    assert groups[0]["products"] == ["pasta"]
    assert groups[0]["suggestion"] == "Para el 17/12: pasta — consume hoy/mañana (compra repuesto)"
    assert groups[1]["expires_on"] == "2026-12-19"
    assert groups[1]["products"] == ["leche", "pan", "yogur"]  # 19 y 20 (±1) juntos
    assert groups[1]["days_left"] == 2 and groups[1]["items"] == 3
    assert groups[1]["suggestion"] == (
        "Para el 19/12: leche + pan + yogur — consume hoy/mañana (compra repuesto)")
    assert groups[2]["expires_on"] == "2026-12-22"
    assert groups[2]["products"] == ["manzana"]
    assert groups[2]["suggestion"].endswith("usa en los próximos 2-3 días")


def test_plan_does_not_mutate_inventory(conn):
    inv_svc.set_quantity(conn, "leche", 4, unit="ud", expires_on="2026-12-19")
    before = inv_svc.list_inventory(conn)
    svc.caducidad_plan(conn, on="2026-12-17")
    assert inv_svc.list_inventory(conn) == before


def test_alerts_expiring_includes_suggestion(conn):
    inv_svc.set_quantity(conn, "leche", 4, unit="ud", expires_on="2026-12-19")
    inv_svc.set_quantity(conn, "pasta", 1, unit="ud", expires_on="2026-12-23")
    exp = alerts_svc.expiring(conn, on="2026-12-17")
    assert [a["product"] for a in exp] == ["leche", "pasta"]
    assert exp[0]["suggestion"] == "consume hoy/mañana (compra repuesto)"
    assert exp[1]["suggestion"] == "prioriza en la próxima compra"
    # compat: campos existentes siguen
    assert exp[0]["days_left"] == 2 and exp[0]["severity"] == "warning"
    assert "caduca en 2 días" in exp[0]["message"]
    full = alerts_svc.alerts(conn, on="2026-12-17")
    leche = next(a for a in full["alerts"] if a["type"] == "expiring" and a["product"] == "leche")
    assert leche["suggestion"] == "consume hoy/mañana (compra repuesto)"


def test_digest_expiring_lines_with_suggestions(conn):
    inv_svc.set_quantity(conn, "leche", 4, unit="ud", expires_on="2026-12-19")
    inv_svc.set_quantity(conn, "pasta", 1, unit="ud", expires_on="2026-12-23")
    res = digest_svc.morning(conn, on="2026-12-17")
    items = res["expiring"]["items"]
    assert [i["product"] for i in items] == ["leche", "pasta"]
    assert items[0]["suggestion"] == "consume hoy/mañana (compra repuesto)"
    assert items[1]["suggestion"] == "prioriza en la próxima compra"
    lines = res["text"].splitlines()
    exp_lines = [l for l in lines if "• " in l]
    assert len(exp_lines) == 2
    assert "leche (4 ud, caduca en 2 días · 19/12): consume hoy/mañana (compra repuesto)" in exp_lines[0]
    assert "pasta (1 ud, caduca en 6 días · 23/12): prioriza en la próxima compra" in exp_lines[1]
    assert all(0 < len(l) < 300 for l in lines)


def test_digest_long_expiring_line_clipped(conn):
    inv_svc.set_quantity(conn, "producto con nombre larguísimo " + "x" * 220, 1,
                         expires_on="2026-12-19")
    res = digest_svc.morning(conn, on="2026-12-17")
    lines = res["text"].splitlines()
    assert all(0 < len(l) < 300 for l in lines)
    assert any("• " in l and l.endswith("…") for l in lines)


def test_cli_suggest_caducidad_and_compras_alias(cli):
    cli("inv", "adjust", "leche", "4", "--expires", "2026-12-19")
    cli("inv", "adjust", "pan", "1", "--expires", "2026-12-19")
    code, out = cli("suggest", "caducidad", "--on", "2026-12-17")
    assert code == 0 and out["date"] == "2026-12-17" and out["count"] == 2
    leche = next(i for i in out["items"] if i["product"] == "leche")
    assert leche["days_left"] == 2 and leche["suggestion"] == "consume hoy/mañana (compra repuesto)"
    assert out["groups"][0]["suggestion"] == (
        "Para el 19/12: leche + pan — consume hoy/mañana (compra repuesto)")
    code, out2 = cli("suggest", "compras", "--on", "2026-12-17")
    assert code == 0 and out2 == out  # alias
    code, out3 = cli("suggest", "caducidad", "--on", "2026-12-17", "--days", "1")
    assert code == 0 and out3["count"] == 0 and out3["window_days"] == 1
    # determinista
    code, out4 = cli("suggest", "caducidad", "--on", "2026-12-17")
    assert out4 == out


def test_cli_suggest_help_and_invalid(cli):
    for sub in (["suggest", "--help"], ["suggest", "caducidad", "--help"]):
        import subprocess, sys
        from pathlib import Path
        proc = subprocess.run(
            [sys.executable, "-m", "grocerclaw.cli", *sub],
            capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[1]))
        assert proc.returncode == 0 and "usage" in proc.stdout.lower()
