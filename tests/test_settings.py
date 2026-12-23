"""Ajustes clave/valor (settings) y umbrales por defecto."""
from __future__ import annotations

from grocerclaw.services import settings as svc


def test_defaults_listed(conn):
    items = {s["key"]: s for s in svc.list_settings(conn)}
    assert items["low_stock_threshold"]["value"] == "1.0"
    assert items["low_stock_threshold"]["source"] == "default"
    assert items["expiry_days"]["value"] == "7"


def test_set_and_get(conn):
    svc.set_setting(conn, "low_stock_threshold", "2.5")
    assert svc.get_setting(conn, "low_stock_threshold") == "2.5"
    assert svc.float_setting(conn, "low_stock_threshold") == 2.5
    items = {s["key"]: s for s in svc.list_settings(conn)}
    assert items["low_stock_threshold"]["source"] == "db"


def test_invalid_float_falls_back_to_default(conn):
    svc.set_setting(conn, "low_stock_threshold", "mucho")
    assert svc.float_setting(conn, "low_stock_threshold") == 1.0


def test_empty_key_raises(conn):
    import pytest
    with pytest.raises(ValueError):
        svc.set_setting(conn, "  ", "x")


def test_budget_threshold_defaults(conn):
    items = {s["key"]: s for s in svc.list_settings(conn)}
    assert items["budget_warn_pct"]["value"] == "75"
    assert items["budget_crit_pct"]["value"] == "90"


def test_price_alert_pct_default(conn):
    items = {s["key"]: s for s in svc.list_settings(conn)}
    assert items["price_alert_pct"]["value"] == "10"
