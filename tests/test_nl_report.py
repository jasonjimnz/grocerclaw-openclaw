"""T52 (ola 6): report ask — NL → SQL solo lectura con guardas duras."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import nl_report as svc
from grocerclaw.services import stores as stores_svc

ROOT = Path(__file__).resolve().parents[1]


def _snapshot(conn):
    tabs = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}


def _mock(sql: str, answer: str = "Respuesta de prueba."):
    content = f"<sql>{sql}</sql><answer>{answer}</answer>"

    def transport(url, payload, timeout):
        return {"choices": [{"message": {"content": content}}]}
    return transport


# --- happy path ------------------------------------------------------------

def test_valid_select_executes_and_returns_rows(conn):
    exp_svc.add_expense(conn, 12.34, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    exp_svc.add_expense(conn, 5.00, category="higiene",
                        created_at="2026-12-17 10:00:00")
    r = svc.report_ask(
        conn, "¿Cuánto he gastado?",
        base_url="http://mock/v1", model="mock-model",
        transport=_mock(
            "SELECT category, SUM(amount) AS total FROM expenses "
            "WHERE status = 'active' GROUP BY category ORDER BY total DESC",
            "Has gastado 12,34 € en alimentación y 5,00 € en higiene."))
    assert r["ok"] is True and r["executed"] is True and r["reason"] is None
    assert r["question"] == "¿Cuánto he gastado?"
    assert r["sql"].endswith("LIMIT 200")
    assert r["rows"]["n"] == 2
    assert r["n"] == 2
    sample = r["rows"]["sample"]
    assert sample[0]["category"] == "alimentacion"
    assert sample[0]["total"] == 12.34
    assert sample[1]["total"] == 5.0
    assert r["sample"] == sample
    assert r["rows"]["truncated"] is False
    assert r["answer"] == "Has gastado 12,34 € en alimentación y 5,00 € en higiene."
    assert r["generated_by"] == "llm" and r["model"] == "mock-model"
    assert isinstance(r["latency_ms"], int) and r["latency_ms"] >= 0


def test_limit_is_injected_and_clamped(conn):
    exp_svc.add_expense(conn, 1.0, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    r = svc.report_ask(
        conn, "q", base_url="http://mock/v1",
        transport=_mock("SELECT id, amount FROM expenses ORDER BY id"))
    assert r["ok"] is True and r["sql"].endswith("LIMIT 200")
    r2 = svc.report_ask(
        conn, "q", base_url="http://mock/v1",
        transport=_mock("SELECT id FROM expenses LIMIT 5"))
    assert r2["ok"] is True and r2["sql"].endswith("LIMIT 5")
    r3 = svc.report_ask(
        conn, "q", base_url="http://mock/v1",
        transport=_mock("SELECT id FROM expenses LIMIT 5000"))
    assert r3["ok"] is True and r3["sql"].endswith("LIMIT 200")
    assert r3["rows"]["n"] == 1


def test_row_cap_200_and_truncated_flag(conn):
    with conn:
        conn.executemany(
            "INSERT INTO expenses(amount, category, created_at, status) "
            "VALUES (?, 'alimentacion', '2026-12-16 10:00:00', 'active')",
            [(1.0,)] * 250)
    # LIMIT con expresión no numérica: no se reescribe, pero el row cap corta a 200
    r = svc.report_ask(
        conn, "q", base_url="http://mock/v1",
        transport=_mock("SELECT id FROM expenses LIMIT (SELECT 500)"))
    assert r["ok"] is True
    assert r["rows"]["n"] == 200 and r["n"] == 200
    assert len(r["rows"]["sample"]) == 20  # muestra por defecto: 20 filas
    assert r["rows"]["truncated"] is True


def test_cte_join_and_strings_with_keywords_allowed(conn):
    stores_svc.create_store(conn, "Mercadona")
    exp_svc.add_expense(conn, 9.99, store="Mercadona",
                        category="alimentacion", description="UPDATE test",
                        created_at="2026-12-16 10:00:00")
    sql = ("WITH gasto AS (SELECT s.name AS tienda, SUM(e.amount) AS total "
           "FROM expenses e JOIN stores s ON s.id = e.store_id "
           "WHERE e.status = 'active' AND e.description = 'UPDATE test' "
           "GROUP BY s.name) SELECT tienda, total FROM gasto")
    r = svc.report_ask(conn, "q", base_url="http://mock/v1",
                       transport=_mock(sql))
    assert r["ok"] is True, r
    assert r["rows"]["n"] == 1
    assert r["rows"]["sample"][0] == {"tienda": "Mercadona", "total": 9.99}


# --- guardas duras ---------------------------------------------------------

@pytest.mark.parametrize("bad_sql", [
    "UPDATE expenses SET amount = 0",
    "DELETE FROM expenses",
    "INSERT INTO expenses(amount) VALUES (999)",
    "DROP TABLE expenses",
    "ALTER TABLE expenses ADD COLUMN x TEXT",
    "ATTACH DATABASE '/tmp/x.db' AS x",
    "PRAGMA table_info(expenses)",
    "VACUUM",
    "CREATE TABLE x (id INTEGER)",
    "REPLACE INTO expenses(id, amount) VALUES (1, 0)",
    "SELECT * FROM expenses; DROP TABLE expenses",
    "SELECT 1; SELECT 2",
    "SELECT * FROM expenses -- comment",
    "SELECT /* c */ * FROM expenses",
    "SELECT * FROM sqlite_master",
    "SELECT * FROM sqlite_schema",
    "SELECT * FROM expenses WHERE id = ?",
    "SELECT * FROM expenses WHERE id = :id",
    "SELECT * FROM settings",
    "SELECT * FROM trip_items",
    "SELECT * FROM action_log",
    "SELECT * FROM cart",
    "WITH x AS (SELECT id FROM expenses) DELETE FROM expenses",
    "SELECT sqlite_version()",
    "SELECT * FROM pragma_table_info('expenses')",
    "SELECT * FROM main.expenses",
    "",
])
def test_malicious_or_invalid_sql_blocked_and_db_untouched(conn, bad_sql):
    exp_svc.add_expense(conn, 12.34, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    before = _snapshot(conn)
    r = svc.report_ask(conn, "q", base_url="http://mock/v1",
                       transport=_mock(bad_sql))
    assert r["ok"] is False, (bad_sql, r)
    assert r["executed"] is False
    assert str(r["reason"]).startswith("sql_guard:"), r
    assert r["rows"]["n"] == 0 and r["rows"]["sample"] == []
    assert _snapshot(conn) == before, f"la DB cambió con SQL malicioso: {bad_sql}"


def test_unknown_table_blocked_with_explicit_reason(conn):
    with conn:
        conn.execute("CREATE TABLE secretos (id INTEGER, valor TEXT)")
        conn.execute("INSERT INTO secretos VALUES (1, 'top-secret')")
    before = _snapshot(conn)
    r = svc.report_ask(conn, "q", base_url="http://mock/v1",
                       transport=_mock("SELECT * FROM secretos"))
    assert r["ok"] is False and r["executed"] is False
    assert r["reason"] == "sql_guard:table_not_allowed:secretos"
    assert _snapshot(conn) == before


def test_contradictory_llm_answer_overridden_with_rows(conn):
    exp_svc.add_expense(conn, 6.70, category="higiene",
                        created_at="2026-12-17 10:00:00")
    r = svc.report_ask(
        conn, "¿Cuánto se gastó?",
        base_url="http://mock/v1",
        transport=_mock("SELECT SUM(amount) AS total FROM expenses",
                        "Se ha gastado 0.00 en higiene (sin datos)."))
    assert r["ok"] is True
    assert r["rows"]["sample"][0]["total"] == 6.7
    assert r["llm_answer"].startswith("Se ha gastado 0.00")
    assert r["answer_source"] == "rows"
    assert "6,7" in r["answer"] and "total" in r["answer"]
    # una respuesta coherente con las filas se conserva
    r2 = svc.report_ask(
        conn, "¿Cuánto se gastó?",
        base_url="http://mock/v1",
        transport=_mock("SELECT SUM(amount) AS total FROM expenses",
                        "Se han gastado 6,70 € en higiene."))
    assert r2["answer_source"] == "llm"
    assert r2["answer"] == "Se han gastado 6,70 € en higiene."


def test_missing_sql_tag_and_llm_error(conn):
    before = _snapshot(conn)
    r = svc.report_ask(
        conn, "q", base_url="http://mock/v1",
        transport=lambda u, p, t: {"choices": [{"message": {
            "content": "<answer>sin sql</answer>"}}]})
    assert r["ok"] is False and r["reason"] == "sql_guard:missing_sql_tag"
    assert _snapshot(conn) == before
    r2 = svc.report_ask(
        conn, "q", base_url="http://mock/v1",
        transport=lambda u, p, t: (_ for _ in ()).throw(RuntimeError("boom")))
    assert r2["ok"] is False and r2["reason"].startswith("llm_error:")
    assert _snapshot(conn) == before


def test_timeout_guard_aborts_query(conn):
    sql = ("WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM cnt "
           "WHERE x < 100000000) SELECT SUM(x) AS total FROM cnt")
    r = svc.report_ask(conn, "q", base_url="http://mock/v1",
                       transport=_mock(sql), query_timeout=0.05)
    assert r["ok"] is False and r["executed"] is False
    assert r["reason"] == "sql_guard:timeout"


# --- prompt / schema / no_llm ---------------------------------------------

def test_prompt_has_schema_types_never_data(conn):
    stores_svc.create_store(conn, "TiendaSecretaXYZ")
    exp_svc.add_expense(conn, 987.65, store="TiendaSecretaXYZ",
                        category="alimentacion", description="SECRETO_ABC",
                        created_at="2026-12-16 10:00:00")
    captured = {}

    def transport(url, payload, timeout):
        captured["url"] = url
        captured["payload"] = payload
        return {"choices": [{"message": {
            "content": "<sql>SELECT COUNT(*) AS n FROM expenses</sql>"
                       "<answer>Hay 1 gasto.</answer>"}}]}

    r = svc.report_ask(conn, "¿Cuántos gastos hay?",
                       base_url="http://mock/v1", model="qwen-test",
                       transport=transport)
    assert r["ok"] is True
    blob = json.dumps(captured["payload"], ensure_ascii=False)
    # schema con nombres+columnas+tipos vía PRAGMA
    assert "expenses(id INTEGER" in blob
    assert "amount REAL" in blob and "created_at TEXT" in blob
    assert "stores(id INTEGER" in blob and "prices(store_id INTEGER" in blob
    assert "price_history(id INTEGER" in blob
    # contrato exacto y sin datos
    assert "<sql>" in blob and "</sql>" in blob
    assert "<answer>" in blob and "</answer>" in blob
    assert "SELECT" in blob and "LIMIT" in blob
    assert "987.65" not in blob
    assert "SECRETO_ABC" not in blob
    assert "TiendaSecretaXYZ" not in blob
    assert captured["payload"]["temperature"] == 0
    assert "qwen" in captured["payload"]["model"]
    assert "chat_template_kwargs" in captured["payload"]


def test_no_llm_configured_returns_no_llm_and_env(conn, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_MODEL", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_API_KEY", raising=False)
    before = _snapshot(conn)
    r = svc.report_ask(conn, "¿Cuánto he gastado?")
    assert r["ok"] is False and r["reason"] == "no_llm"
    assert r["executed"] is False and r["rows"]["n"] == 0
    assert "export GROCERCLAW_LLM_URL=" in r["action"]
    assert "GROCERCLAW_LLM_MODEL=" in r["action"]
    assert r["env"]["GROCERCLAW_LLM_URL"].startswith("http")
    assert r["env"]["GROCERCLAW_LLM_MODEL"]
    assert _snapshot(conn) == before


def test_empty_question_raises(conn):
    with pytest.raises(ValueError, match="pregunta"):
        svc.report_ask(conn, "   ")


# --- CLI -------------------------------------------------------------------

def test_cli_report_ask_json_and_no_llm(cli, conn, monkeypatch):
    exp_svc.add_expense(conn, 4.5, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    from grocerclaw.services import llm_extract as llm_svc

    def fake_post(url, payload, timeout, api_key=None):
        assert url == "http://mock/v1"
        return {"choices": [{"message": {"content": (
            "<sql>SELECT SUM(amount) AS total FROM expenses "
            "WHERE status = 'active'</sql>"
            "<answer>Total: 4,50 €.</answer>")}}]}
    monkeypatch.setattr(llm_svc, "_post_json", fake_post)
    code, out = cli("report", "ask", "¿Cuánto he gastado en total?",
                    "--json", "--base-url", "http://mock/v1",
                    "--model", "mock-model")
    assert code == 0 and out["ok"] is True, json.dumps(out, ensure_ascii=False)
    assert out["sql"].endswith("LIMIT 200")
    assert out["rows"]["n"] == 1
    assert out["rows"]["sample"][0]["total"] == 4.5
    assert out["answer"] == "Total: 4,50 €."
    # sin LLM configurado
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_MODEL", raising=False)
    code, out2 = cli("report", "ask", "¿Cuánto he gastado?")
    assert code == 0 and out2["ok"] is False
    assert out2["reason"] == "no_llm"
    assert "GROCERCLAW_LLM_URL" in out2["action"]


def test_skill_reports_documents_report_ask():
    txt = (ROOT / "skills" / "reports" / "SKILL.md").read_text(encoding="utf-8")
    assert "report ask" in txt
    assert "<sql>" in txt or "sql" in txt
    assert "never invent" in txt.lower() or "do not invent" in txt.lower()
    assert "rows" in txt and "sql_guard" in txt
