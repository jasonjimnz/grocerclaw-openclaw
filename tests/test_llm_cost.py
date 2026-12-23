"""T53 (ola 6): coste de inferencia LLM — action_log tokens/cost, report cost, cap."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import actions as actions_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import doctor as doctor_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import llm_cost as cost_svc
from grocerclaw.services import llm_extract as llm_svc
from grocerclaw.services import nl_report as nl_svc
from grocerclaw.services import settings as settings_svc


def _clear_env(monkeypatch):
    for k in (cost_svc.PRICE_IN_ENV, cost_svc.PRICE_OUT_ENV, cost_svc.CAP_ENV):
        monkeypatch.delenv(k, raising=False)


def _set_prices(monkeypatch, pi="1", po="2"):
    monkeypatch.setenv(cost_svc.PRICE_IN_ENV, pi)
    monkeypatch.setenv(cost_svc.PRICE_OUT_ENV, po)


def _add_usage(conn, kind, created, ti, to, stored=None, payload=None):
    with conn:
        cur = conn.execute(
            "INSERT INTO action_log(kind, payload_json, created, tokens_in, "
            "tokens_out, cost_usd) VALUES (?, ?, ?, ?, ?, ?)",
            (kind, json.dumps(payload or {}), created, ti, to, stored))
        return int(cur.lastrowid)


# --- migración idempotente -------------------------------------------------

def test_action_log_usage_columns_migration_idempotent(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("""CREATE TABLE action_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        undone INTEGER NOT NULL DEFAULT 0)""")
    raw.execute("INSERT INTO action_log(kind, payload_json, created) "
                "VALUES ('old', '{}', '2026-12-01 10:00:00')")
    raw.commit()
    raw.close()
    for _ in range(2):
        db_mod.init_db(db_path=path)
        c = db_mod.open_db(path)
        try:
            cols = {r[1] for r in c.execute("PRAGMA table_info(action_log)")}
            assert {"id", "kind", "payload_json", "created", "undone",
                    "tokens_in", "tokens_out", "cost_usd"} <= cols
            row = c.execute("SELECT kind, tokens_in, tokens_out, cost_usd "
                            "FROM action_log").fetchone()
            assert tuple(row) == ("old", None, None, None)
            # las columnas existentes no se tocan
            assert c.execute("SELECT COUNT(*) FROM action_log").fetchone()[0] == 1
        finally:
            c.close()


# --- precios y estimación --------------------------------------------------

def test_prices_env_settings_precedence_and_estimate(conn, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.delenv("GROCERCLAW_DB", raising=False)
    cfg = cost_svc.resolve_prices(conn=conn)
    assert cfg == {"price_in_per_1m": None, "price_out_per_1m": None,
                   "configured": False, "source": "none", "currency": "USD"}
    assert cost_svc.estimate_cost(1000, 500, conn=conn) is None
    # settings
    settings_svc.set_setting(conn, cost_svc.PRICE_IN_SETTING, "4")
    settings_svc.set_setting(conn, cost_svc.PRICE_OUT_SETTING, "8")
    cfg = cost_svc.resolve_prices(conn=conn)
    assert cfg["configured"] is True and cfg["source"] == "settings"
    assert cfg["price_in_per_1m"] == 4.0 and cfg["price_out_per_1m"] == 8.0
    # 1000*4/1e6 + 500*8/1e6 = 0.004 + 0.004 = 0.008
    assert cost_svc.estimate_cost(1000, 500, conn=conn) == 0.008
    # env gana a settings
    _set_prices(monkeypatch, "1", "2")
    cfg = cost_svc.resolve_prices(conn=conn)
    assert cfg["configured"] is True and cfg["source"] == "env"
    assert cfg["price_in_per_1m"] == 1.0 and cfg["price_out_per_1m"] == 2.0
    assert cost_svc.estimate_cost(1000, 500, conn=conn) == 0.002
    # solo un precio configurado (el otro cuenta como 0)
    monkeypatch.setenv(cost_svc.PRICE_IN_ENV, "1")
    monkeypatch.delenv(cost_svc.PRICE_OUT_ENV, raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_PRICE_OUT_PER_1M", raising=False)
    settings_svc.set_setting(conn, cost_svc.PRICE_OUT_SETTING, "")
    cfg = cost_svc.resolve_prices(conn=conn)
    assert cfg["configured"] is True
    assert cost_svc.estimate_cost(1000, 500, conn=conn) == 0.001
    # precio 0 explícito → configurado, coste 0.0
    _set_prices(monkeypatch, "0", "0")
    assert cost_svc.resolve_prices(conn=conn)["configured"] is True
    assert cost_svc.estimate_cost(1000, 500, conn=conn) == 0.0
    # env inválido se ignora y cae a settings; si no hay settings → none
    _set_prices(monkeypatch, "mucho", "-3")
    settings_svc.set_setting(conn, cost_svc.PRICE_IN_SETTING, "")
    settings_svc.set_setting(conn, cost_svc.PRICE_OUT_SETTING, "")
    cfg = cost_svc.resolve_prices(conn=conn)
    assert cfg["configured"] is False and cfg["source"] == "none"
    settings_svc.set_setting(conn, cost_svc.PRICE_IN_SETTING, "4")
    cfg2 = cost_svc.resolve_prices(conn=conn)
    assert cfg2["configured"] is True and cfg2["source"] == "settings"


def test_tokens_from_usage_variants():
    assert cost_svc.tokens_from_usage(
        {"prompt_tokens": 10, "completion_tokens": 20}) == (10, 20)
    assert cost_svc.tokens_from_usage(
        {"input_tokens": 7, "output_tokens": 3}) == (7, 3)
    assert cost_svc.tokens_from_usage({"total_tokens": 5}) == (None, None)
    assert cost_svc.tokens_from_usage(None) == (None, None)


# --- registro en action_log ------------------------------------------------

def test_record_usage_tokens_cost_and_no_prices(conn, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.delenv("GROCERCLAW_DB", raising=False)
    usage = {"prompt_tokens": 1000, "completion_tokens": 500,
             "total_tokens": 1500}
    rec = cost_svc.record_usage(conn, "receipt_extract", {"receipt_id": 1},
                                usage=usage, model="m1",
                                base_url="http://mock/v1")
    assert rec["tokens_in"] == 1000 and rec["tokens_out"] == 500
    assert rec["cost_usd"] is None  # sin precios → solo tokens
    row = conn.execute(
        "SELECT kind, payload_json, tokens_in, tokens_out, cost_usd "
        "FROM action_log WHERE id = ?", (rec["action_log_id"],)).fetchone()
    assert row["kind"] == "receipt_extract"
    assert row["tokens_in"] == 1000 and row["tokens_out"] == 500
    assert row["cost_usd"] is None
    payload = json.loads(row["payload_json"])
    assert payload["receipt_id"] == 1 and payload["model"] == "m1"
    # con precios en env → coste
    _set_prices(monkeypatch, "1", "2")
    rec2 = cost_svc.record_usage(conn, "report_ask", {"question": "q"},
                                 usage=usage)
    assert rec2["cost_usd"] == 0.002
    row2 = conn.execute(
        "SELECT tokens_in, tokens_out, cost_usd FROM action_log WHERE id = ?",
        (rec2["action_log_id"],)).fetchone()
    assert tuple(row2) == (1000, 500, 0.002)
    # sin usage/tokens no inserta
    assert cost_svc.record_usage(conn, "report_ask", {}) is None
    assert actions_svc.list_log(conn)[0]["id"] == rec2["action_log_id"]
    assert actions_svc.latest(conn, "report_ask")["tokens_in"] == 1000
    assert actions_svc.latest(conn, "report_ask")["cost_usd"] == 0.002


def test_receipt_extract_cli_records_usage(cli, conn, monkeypatch):
    _clear_env(monkeypatch)
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
            ("/tmp/t53.png",
             "MERCADONA\n15/12/2026\nTOMATE 2 kg 1.50 3.00\n"
             "PAN 1 ud 0.90 0.90\nTOTAL 3.90 EUR\n"))
        rid = int(cur.lastrowid)
    payload = {"store": "MERCADONA", "date": "2026-12-15",
               "currency": "EUR", "total": 3.9, "items": [
                   {"product": "tomate", "qty": 2, "unit": "kg",
                    "price": 1.5, "category": "alimentacion"},
                   {"product": "pan", "qty": 1, "unit": "ud",
                    "price": 0.9, "category": "alimentacion"}]}
    resp = {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps(payload)}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 500,
                  "total_tokens": 1500}}
    monkeypatch.setattr(llm_svc, "_post_json", lambda u, p, t: resp)
    _set_prices(monkeypatch, "1", "2")
    code, out = cli("receipt", "extract", rid)
    assert code == 0 and out["source"] == "llm_json_schema"
    assert out["tokens_in"] == 1000 and out["tokens_out"] == 500
    assert out["cost_usd"] == 0.002
    assert out["usage_action_log_id"] is not None
    log = actions_svc.latest(conn, "receipt_extract")
    assert log["tokens_in"] == 1000 and log["tokens_out"] == 500
    assert log["cost_usd"] == 0.002
    assert log["payload"]["receipt_id"] == rid
    assert log["payload"]["source"] == "llm_json_schema"
    # sin precios: tokens igual, cost_usd null
    _clear_env(monkeypatch)
    code, out2 = cli("receipt", "extract", rid)
    assert code == 0 and out2["cost_usd"] is None
    log2 = actions_svc.latest(conn, "receipt_extract")
    assert log2["tokens_in"] == 1000 and log2["cost_usd"] is None
    # --no-llm no registra
    n_before = conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0]
    code, out3 = cli("receipt", "extract", rid, "--no-llm")
    assert code == 0 and out3["source"] == "fallback_heuristic"
    assert conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0] == n_before


def test_report_ask_records_usage_when_present(conn, monkeypatch):
    _clear_env(monkeypatch)
    exp_svc.add_expense(conn, 4.0, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    before = conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0]

    def transport(url, payload, timeout):
        return {"choices": [{"message": {"content": (
            "<sql>SELECT SUM(amount) AS total FROM expenses</sql>"
            "<answer>Total: 4,00 €.</answer>")}}],
            "usage": {"prompt_tokens": 2000, "completion_tokens": 1000}}

    # sin precios: registra tokens, cost null
    r = nl_svc.report_ask(conn, "¿total?", base_url="http://mock/v1",
                          model="m1", transport=transport)
    assert r["ok"] is True
    assert r["tokens_in"] == 2000 and r["tokens_out"] == 1000
    assert r["cost_usd"] is None
    assert r["usage_action_log_id"] is not None
    log = actions_svc.latest(conn, "report_ask")
    assert log["tokens_in"] == 2000 and log["tokens_out"] == 1000
    assert log["cost_usd"] is None
    assert log["payload"]["question"] == "¿total?"
    assert conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0] == before + 1
    # con precios → coste
    _set_prices(monkeypatch, "1", "2")
    r2 = nl_svc.report_ask(conn, "¿total?", base_url="http://mock/v1",
                           transport=transport)
    assert r2["ok"] is True and r2["cost_usd"] == 0.004
    log2 = actions_svc.latest(conn, "report_ask")
    assert log2["cost_usd"] == 0.004
    # sin usage (mocks T52) no registra fila (solo-lectura preservada)
    n_before = conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0]
    no_usage = lambda u, p, t: {"choices": [{"message": {"content": (
        "<sql>SELECT COUNT(*) AS n FROM expenses</sql><answer>1</answer>")}}]}
    r3 = nl_svc.report_ask(conn, "q", base_url="http://mock/v1",
                           transport=no_usage)
    assert r3["ok"] is True and r3.get("tokens_in") is None
    assert conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0] == n_before
    # guard failure con usage: se registra el consumo, pero la SQL NO se ejecuta
    def malicious(url, payload, timeout):
        return {"choices": [{"message": {"content": (
            "<sql>UPDATE expenses SET amount = 0</sql><answer>x</answer>")}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
    r4 = nl_svc.report_ask(conn, "bad", base_url="http://mock/v1",
                           transport=malicious)
    assert r4["ok"] is False and r4["executed"] is False
    assert r4["reason"].startswith("sql_guard:")
    assert conn.execute("SELECT SUM(amount) FROM expenses").fetchone()[0] == 4.0
    assert conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0] == n_before + 1


# --- report cost -----------------------------------------------------------

def _seed_costs(conn):
    _add_usage(conn, "receipt_extract", "2026-12-10 10:00:00", 1000, 500)
    _add_usage(conn, "receipt_extract", "2026-12-10 11:00:00", 2000, 1000)
    _add_usage(conn, "report_ask", "2026-12-11 09:00:00", 500, 250)
    _add_usage(conn, "receipt_extract", "2026-11-20 10:00:00", 100, 50,
               stored=0.5)
    # fila sin tokens/cost (no debe contar como llamada LLM)
    with conn:
        conn.execute("INSERT INTO action_log(kind, payload_json, created) "
                     "VALUES ('cart_clear', '{}', '2026-12-12 10:00:00')")


def test_report_cost_totals_grouping_top_days_and_no_prices(conn, monkeypatch):
    _clear_env(monkeypatch)
    _seed_costs(conn)
    _set_prices(monkeypatch, "1", "2")
    res = cost_svc.report_cost(conn, month="2026-12", on="2026-12-19")
    assert res["month"] == "2026-12" and res["since"] == "2026-12-01"
    assert res["until"] == "2026-12-31" and res["date"] == "2026-12-19"
    assert res["calls"] == 3 and res["receipt_calls"] == 2
    assert res["tokens_in"] == 3500 and res["tokens_out"] == 1750
    assert res["tokens_total"] == 5250
    assert res["cost_usd"] == 0.007  # 0.002 + 0.004 + 0.001
    assert res["cost_per_receipt"] == 0.0035
    assert res["cost_per_call"] == round(0.007 / 3, 8)
    assert res["currency"] == "USD"
    assert res["prices"]["configured"] is True
    assert res["prices"]["source"] == "env"
    assert res["cap"]["configured"] is False
    assert res["cap"]["exceeded"] is False
    assert res["cap"]["informative"] is True
    assert res["cap"]["blocks_service"] is False
    assert "no corta" in res["cap"]["behavior"]
    # top days: 10 dic (2 llamadas / 4500 tokens / 0.006 $) primero
    assert res["top_days"][0]["date"] == "2026-12-10"
    assert res["top_days"][0]["calls"] == 2
    assert res["top_days"][0]["tokens_in"] == 3000
    assert res["top_days"][0]["tokens_out"] == 1500
    assert res["top_days"][0]["total_tokens"] == 4500
    assert res["top_days"][0]["cost_usd"] == 0.006
    assert res["top_days"][1]["date"] == "2026-12-11"
    assert res["top_days"][1]["cost_usd"] == 0.001
    kinds = {k["kind"]: k for k in res["by_kind"]}
    assert kinds["receipt_extract"]["calls"] == 2
    assert kinds["receipt_extract"]["cost_usd"] == 0.006
    assert kinds["report_ask"]["calls"] == 1
    assert kinds["report_ask"]["cost_usd"] == 0.001
    # otro mes: coste almacenado se respeta aunque el precio actual cambie
    nov = cost_svc.report_cost(conn, month="2026-11", on="2026-12-19")
    assert nov["calls"] == 1 and nov["cost_usd"] == 0.5
    assert nov["cost_per_receipt"] == 0.5
    # sin precios y sin coste almacenado → solo tokens, cost null
    _clear_env(monkeypatch)
    res2 = cost_svc.report_cost(conn, month="2026-12", on="2026-12-19")
    assert res2["calls"] == 3 and res2["tokens_in"] == 3500
    assert res2["cost_usd"] is None
    assert res2["cost_per_receipt"] is None and res2["cost_per_call"] is None
    assert res2["top_days"][0]["cost_usd"] is None
    # mes vacío
    empty = cost_svc.report_cost(conn, month="2026-10", on="2026-12-19")
    assert empty["calls"] == 0 and empty["tokens_total"] == 0
    assert empty["cost_usd"] is None and empty["top_days"] == []
    with pytest.raises(ValueError, match="Mes inválido"):
        cost_svc.report_cost(conn, month="2026-13")


def test_report_cost_cap_exceeded_and_settings_fallback(conn, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.delenv("GROCERCLAW_DB", raising=False)
    _seed_costs(conn)
    _set_prices(monkeypatch, "1", "2")
    monkeypatch.setenv(cost_svc.CAP_ENV, "0.005")
    res = cost_svc.report_cost(conn, month="2026-12", on="2026-12-19")
    cap = res["cap"]
    assert cap["configured"] is True and cap["max_cost_monthly"] == 0.005
    assert cap["spent"] == 0.007 and cap["exceeded"] is True
    assert cap["remaining"] == -0.002
    assert cap["informative"] is True and cap["blocks_service"] is False
    assert "informativo" in cap["behavior"] and "no corta" in cap["behavior"]
    # cap por settings si no hay env
    monkeypatch.delenv(cost_svc.CAP_ENV, raising=False)
    settings_svc.set_setting(conn, cost_svc.CAP_SETTING, "0.01")
    res2 = cost_svc.report_cost(conn, month="2026-12", on="2026-12-19")
    assert res2["cap"]["source"] == "settings"
    assert res2["cap"]["max_cost_monthly"] == 0.01
    assert res2["cap"]["exceeded"] is False
    assert res2["cap"]["remaining"] == 0.003
    # sin precios (cost null) el cap no se puede evaluar → no exceeded
    _clear_env(monkeypatch)
    with conn:
        conn.execute("DELETE FROM action_log")
    _add_usage(conn, "receipt_extract", "2026-12-10 10:00:00", 1000, 500)
    settings_svc.set_setting(conn, cost_svc.CAP_SETTING, "0.001")
    res3 = cost_svc.report_cost(conn, month="2026-12", on="2026-12-19")
    assert res3["cost_usd"] is None
    assert res3["cap"]["configured"] is True
    assert res3["cap"]["exceeded"] is False
    assert res3["cap"]["informative"] is True
    # cap superado no bloquea: se puede seguir registrando uso
    with conn:
        conn.execute("DELETE FROM action_log")
    _set_prices(monkeypatch, "1", "2")
    monkeypatch.setenv(cost_svc.CAP_ENV, "0.001")
    rec = cost_svc.record_usage(conn, "receipt_extract", {"receipt_id": 9},
                                usage={"prompt_tokens": 1000,
                                       "completion_tokens": 500})
    assert rec["action_log_id"] and rec["cost_usd"] == 0.002
    res4 = cost_svc.report_cost(conn, month="2026-12", on="2026-12-19")
    assert res4["cost_usd"] == 0.002 and res4["cap"]["exceeded"] is True


def test_report_cost_cli_json_and_invalid(cli, conn, monkeypatch):
    _clear_env(monkeypatch)
    _seed_costs(conn)
    _set_prices(monkeypatch, "1", "2")
    monkeypatch.setenv(cost_svc.CAP_ENV, "0.001")
    code, out = cli("report", "cost", "--month", "2026-12",
                    "--on", "2026-12-19", "--json")
    assert code == 0 and out["month"] == "2026-12"
    assert out["calls"] == 3 and out["cost_usd"] == 0.007
    assert out["cost_per_receipt"] == 0.0035
    assert out["cap"]["exceeded"] is True
    assert out["cap"]["informative"] is True
    code, err = cli("report", "cost", "--month", "2026-13")
    assert code == 1 and "Mes inválido" in err["error"]


# --- doctor + digest cap ---------------------------------------------------

class _ModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/v1/models":
            body = json.dumps({"object": "list", "data": [
                {"id": "demo-model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def models_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ModelsHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    finally:
        srv.shutdown()
        srv.server_close()


def test_doctor_warns_on_cap_without_failing(tmp_path, monkeypatch, models_server):
    _clear_env(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    db = tmp_path / "cost.db"
    conn = db_mod.open_db(db)
    today = date.today().isoformat()
    _add_usage(conn, "receipt_extract", f"{today} 10:00:00", 1000, 500)
    conn.close()
    _set_prices(monkeypatch, "1", "2")
    monkeypatch.setenv(cost_svc.CAP_ENV, "0.001")
    skills = tmp_path / "skills"
    skills.mkdir()
    out = doctor_svc.doctor(db, skills_dir=str(skills), llm_url=models_server)
    assert out["failures"] == []
    assert out["verdict"] == "ok_with_warnings"
    assert out["llm_cost"]["checked"] is True
    assert out["llm_cost"]["exceeded"] is True
    assert out["llm_cost"]["informative"] is True
    assert out["llm_cost"]["cost_usd"] == 0.002
    warnings = "\n".join(out["warnings"])
    assert "Cap mensual de coste LLM superado" in warnings
    assert "informativo" in warnings and "no corta" in warnings
    # sin cap → no warning de coste y verdict no empeora por ello
    monkeypatch.delenv(cost_svc.CAP_ENV, raising=False)
    out2 = doctor_svc.doctor(db, skills_dir=str(skills), llm_url=models_server)
    assert out2["llm_cost"]["exceeded"] is False
    assert not any("Cap mensual de coste LLM" in w for w in out2["warnings"])


def test_digest_llm_cost_section_only_when_cap_exceeded(conn, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.delenv("GROCERCLAW_DB", raising=False)
    _add_usage(conn, "receipt_extract", "2026-12-17 10:00:00", 1000, 500)
    _set_prices(monkeypatch, "1", "2")
    monkeypatch.setenv(cost_svc.CAP_ENV, "0.001")
    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "llm_cost" in dg["sections"]
    lc = dg["llm_cost"]
    assert lc["month"] == "2026-12" and lc["cost_usd"] == 0.002
    assert lc["informative"] is True
    assert "informativo" in lc["message"] and "no corta" in lc["message"]
    line = next(l for l in dg["text"].splitlines() if l.startswith("💸"))
    assert "Cap LLM mensual superado" in line and len(line) < 300
    assert all(len(l) < 300 for l in dg["text"].splitlines())
    # sin cap → no sección
    monkeypatch.delenv(cost_svc.CAP_ENV, raising=False)
    dg2 = digest_svc.morning(conn, on="2026-12-17")
    assert "llm_cost" not in dg2["sections"] and "llm_cost" not in dg2
    # cap alto → no sección
    monkeypatch.setenv(cost_svc.CAP_ENV, "10")
    dg3 = digest_svc.morning(conn, on="2026-12-17")
    assert "llm_cost" not in dg3["sections"]


# --- llm test estimated_cost_sample ---------------------------------------

def test_llm_test_estimated_cost_sample(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.delenv("GROCERCLAW_DB", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(llm_svc, "get_models", lambda base, timeout=5,
                        api_key=None: {"ok": True, "status_code": 200,
                                       "models": ["m1"], "error": None})
    payload = {"store": "MERCADONA", "date": "2026-12-15",
               "currency": "EUR", "total": 3.9, "items": [
                   {"product": "tomate", "qty": 2, "unit": "kg",
                    "price": 1.5, "category": "alimentacion"}]}
    resp = {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps(payload)}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 500,
                  "total_tokens": 1500}}
    monkeypatch.setattr(llm_svc, "_post_json", lambda u, p, t: resp)
    out = llm_svc.llm_test(sample=True, base_url="http://mock/v1", model="m1")
    assert out["verdict"] == "ok"
    assert "estimated_cost_sample" not in out  # sin precios
    _set_prices(monkeypatch, "1", "2")
    out2 = llm_svc.llm_test(sample=True, base_url="http://mock/v1", model="m1")
    assert out2["verdict"] == "ok"
    assert out2["estimated_cost_sample"] == 0.002
    assert out2["estimated_cost_currency"] == "USD"
    assert out2["sample"]["tokens"]["total_tokens"] == 1500
    # precios por settings en db_path (sin crear DB si no existe)
    db = tmp_path / "cost.db"
    conn = db_mod.open_db(db)
    settings_svc.set_setting(conn, cost_svc.PRICE_IN_SETTING, "4")
    settings_svc.set_setting(conn, cost_svc.PRICE_OUT_SETTING, "8")
    conn.close()
    _clear_env(monkeypatch)
    out3 = llm_svc.llm_test(sample=True, base_url="http://mock/v1",
                            model="m1", db_path=db)
    assert out3["estimated_cost_sample"] == 0.008
