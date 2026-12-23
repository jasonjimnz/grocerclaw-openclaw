"""T29: alertas low_stock con severidad, agrupación, límite/omitted y digest."""
from __future__ import annotations

import pytest

from grocerclaw.services import alerts as svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import settings as settings_svc
from grocerclaw.services import stores as store_svc


def test_settings_defaults_t29(conn):
    items = {s["key"]: s["value"] for s in settings_svc.list_settings(conn)}
    assert items["low_stock_show_info"] == "false"
    assert items["low_stock_limit"] == "10"
    assert settings_svc.bool_setting(conn, "low_stock_show_info") is False
    assert settings_svc.int_setting(conn, "low_stock_limit") == 10


def test_severity_order_and_info_hidden_by_default(conn):
    inv_svc.set_quantity(conn, "vacio", 0, unit="ud")
    inv_svc.set_quantity(conn, "aceite", 0.5, unit="l")
    inv_svc.set_quantity(conn, "leche", 2, unit="ud")
    inv_svc.set_quantity(conn, "arroz", 5, unit="kg")
    out = svc.low_stock(conn)
    assert [(a["product"], a["severity"], a["quantity"]) for a in out] == [
        ("vacio", "critical", 0.0),
        ("aceite", "warning", 0.5),
    ]
    # los productos con qty > umbral son info: ocultos por defecto
    assert "leche" not in [a["product"] for a in out]
    # show_info=True los incluye y quedan al final, por qty ascendente
    full = svc.low_stock(conn, show_info=True)
    assert [(a["product"], a["severity"]) for a in full] == [
        ("vacio", "critical"), ("aceite", "warning"),
        ("leche", "info"), ("arroz", "info"),
    ]
    assert all(a["type"] == "low_stock" for a in full)
    # setting editable
    settings_svc.set_setting(conn, "low_stock_show_info", "true")
    full2 = svc.low_stock(conn)
    assert [a["severity"] for a in full2] == ["critical", "warning", "info", "info"]


def test_severity_messages_and_threshold(conn):
    inv_svc.set_quantity(conn, "vacio", 0, unit="ud")
    inv_svc.set_quantity(conn, "aceite", 0.5, unit="l")
    out = svc.low_stock(conn)
    assert out[0]["message"].startswith("Se acabó vacio (0 ud)")
    assert "Queda poco aceite: 0.5 l (umbral 1.0)" in out[1]["message"]
    info = svc.low_stock(conn, threshold=0.2, show_info=True)
    aceite = next(a for a in info if a["product"] == "aceite")
    assert aceite["severity"] == "info" and "comprar pronto" in aceite["message"]


def test_grouping_normalized_product_and_stores_catalog(conn):
    # dos filas de inventario con el mismo nombre normalizado (con/sin acento)
    with conn:
        conn.execute("INSERT INTO inventory(product, quantity, unit) VALUES ('platano', 0.5, 'ud')")
        conn.execute("INSERT INTO inventory(product, quantity, unit) VALUES ('plátano', 0.5, 'ud')")
    store_svc.set_price(conn, "Mercadona", "platano", 1.20)
    store_svc.set_price(conn, "Lidl", "platanos", 1.00)
    store_svc.set_price(conn, "Carrefour", "platano", 1.10)
    out = svc.low_stock(conn)
    assert len(out) == 1
    a = out[0]
    assert a["quantity"] == 1.0 and a["severity"] == "warning"
    assert a["stores"] == ["Carrefour", "Lidl", "Mercadona"]
    assert a["best_price"] == {"store": "Lidl", "price": 1.0}
    # sin precios → stores vacío y best_price None
    inv_svc.set_quantity(conn, "sinprecio", 0.2, unit="ud")
    sp = next(x for x in svc.low_stock(conn) if x["product"] == "sinprecio")
    assert sp["stores"] == [] and sp["best_price"] is None


def test_stores_list_in_alert(conn):
    inv_svc.set_quantity(conn, "tomate", 0.5, unit="kg")
    store_svc.set_price(conn, "Mercadona", "tomate", 1.90)
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50)
    a = svc.low_stock(conn)[0]
    assert a["stores"] == ["Alcampo", "Mercadona"]
    assert a["best_price"] == {"store": "Alcampo", "price": 1.5}
    assert "en Alcampo cuesta 1.50 €" in a["message"]


def test_alerts_limit_omitted_and_setting(conn):
    for i in range(5):
        inv_svc.set_quantity(conn, f"prod{i}", 0.5, unit="ud")
    res = svc.alerts(conn, on="2026-12-17")
    assert res["counts"]["low_stock"] == 5 and res["omitted"] == 0
    assert res["low_stock_total"] == 5
    assert res["low_stock_by_severity"] == {"critical": 0, "warning": 5, "info": 0}
    # limit explícito
    res2 = svc.alerts(conn, on="2026-12-17", limit=2)
    low = [a for a in res2["alerts"] if a["type"] == "low_stock"]
    assert len(low) == 2 and res2["counts"]["low_stock"] == 2
    assert res2["omitted"] == 3 and res2["low_stock_total"] == 5
    assert res2["low_stock_limit"] == 2
    # limit=0 → sin límite
    res0 = svc.alerts(conn, on="2026-12-17", limit=0)
    assert res0["counts"]["low_stock"] == 5 and res0["omitted"] == 0
    assert res0["low_stock_limit"] == 0
    # setting editable low_stock_limit
    settings_svc.set_setting(conn, "low_stock_limit", "3")
    res3 = svc.alerts(conn, on="2026-12-17")
    assert res3["counts"]["low_stock"] == 3 and res3["omitted"] == 2
    assert res3["low_stock_limit"] == 3


def test_alerts_with_info_included(conn):
    inv_svc.set_quantity(conn, "vacio", 0, unit="ud")
    inv_svc.set_quantity(conn, "poco", 0.5, unit="ud")
    inv_svc.set_quantity(conn, "normal", 4, unit="ud")
    res = svc.alerts(conn, on="2026-12-17")
    assert res["low_stock_show_info"] is False
    assert res["low_stock_total"] == 2
    assert res["low_stock_by_severity"] == {"critical": 1, "warning": 1, "info": 0}
    settings_svc.set_setting(conn, "low_stock_show_info", "true")
    res2 = svc.alerts(conn, on="2026-12-17")
    assert res2["low_stock_show_info"] is True
    assert res2["low_stock_total"] == 3  # vuelve todo lo que tiene stock (>umbral = info)
    assert res2["low_stock_by_severity"] == {"critical": 1, "warning": 1, "info": 1}
    sev = [a["severity"] for a in res2["alerts"] if a["type"] == "low_stock"]
    assert sev == ["critical", "warning", "info"]


def test_digest_low_stock_severity_counts_and_order(conn):
    inv_svc.set_quantity(conn, "vacio", 0, unit="ud")
    inv_svc.set_quantity(conn, "poco", 0.5, unit="ud")
    inv_svc.set_quantity(conn, "normal", 3, unit="ud")
    res = digest_svc.morning(conn, on="2026-12-17")
    ls = res["low_stock"]
    assert ls["total_count"] == 2 and ls["count"] == 2
    assert ls["by_severity"] == {"critical": 1, "warning": 1, "info": 0}
    assert [i["product"] for i in ls["items"]] == ["vacio", "poco"]  # crítico primero
    line = res["text"].splitlines()[-1]
    assert "1 crít / 1 avisos" in line and len(line) < 300
    # con show_info activo aparece también info en el conteo
    settings_svc.set_setting(conn, "low_stock_show_info", "true")
    res2 = digest_svc.morning(conn, on="2026-12-17")
    assert res2["low_stock"]["by_severity"] == {"critical": 1, "warning": 1, "info": 1}
    assert "1 info" in res2["text"].splitlines()[-1]


def test_cli_alerts_limit(cli):
    for i in range(4):
        cli("inv", "adjust", f"item{i}", "0.5")
    code, out = cli("alerts", "--on", "2026-12-17", "--limit", "2")
    assert code == 0 and out["counts"]["low_stock"] == 2
    assert out["omitted"] == 2 and out["low_stock_total"] == 4
    assert out["low_stock_limit"] == 2
    code, out = cli("alerts", "--on", "2026-12-17", "--limit", "0")
    assert out["counts"]["low_stock"] == 4 and out["omitted"] == 0
    cli("settings", "set", "low_stock_limit", "3")
    code, out = cli("alerts", "--on", "2026-12-17")
    assert out["counts"]["low_stock"] == 3 and out["omitted"] == 1
