"""T62 (ola 8): Modo familia — allowlist multi-chat (snippet OpenClaw) + atribución."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import family as fam_svc
from grocerclaw.services import reports as reports_svc
from grocerclaw.services import settings as settings_svc

OWNER = "owner-mock-001"


@pytest.fixture
def family_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GROCERCLAW_FAMILY_SNIPPET", raising=False)
    monkeypatch.delenv("GROCERCLAW_OWNER_CHAT_ID", raising=False)
    return home


# --- family add / list / remove / snippet ---------------------------------

def test_family_add_list_snippet_and_file(conn, family_env):
    settings_svc.set_setting(conn, "owner_chat_id", OWNER)
    r1 = fam_svc.add_member(conn, "111", name="Ana")
    assert r1["ok"] is True and r1["added"] is True and r1["snippet_written"] is True
    assert r1["member"]["chat_id"] == "111"
    assert r1["member"]["name"] == "Ana" and r1["member"]["added_at"]
    assert r1["snippet"] == {"allowlist": [OWNER, "111"]}
    sp = family_env / ".grocerclaw" / "grocerclaw-family.snippet.json"
    assert r1["snippet_path"] == str(sp)
    assert json.loads(sp.read_text(encoding="utf-8")) == {"allowlist": [OWNER, "111"]}
    r2 = fam_svc.add_member(conn, "222", name="Luis")
    assert r2["snippet"] == {"allowlist": [OWNER, "111", "222"]}
    assert json.loads(sp.read_text(encoding="utf-8")) == {
        "allowlist": [OWNER, "111", "222"]}
    listed = fam_svc.list_family(conn)
    assert listed["owner_chat_id"] == OWNER and listed["owner_marked"] is True
    assert listed["count"] == 3 and listed["members_only_count"] == 2
    rows = listed["members"]
    assert rows[0]["chat_id"] == OWNER and rows[0]["is_owner"] is True
    assert rows[0]["role"] == "owner"
    by = {m["chat_id"]: m for m in rows}
    assert by["111"]["name"] == "Ana" and by["111"]["is_owner"] is False
    assert by["111"]["role"] == "member" and by["111"]["added_at"]
    assert by["222"]["name"] == "Luis"
    assert listed["snippet"] == {"allowlist": [OWNER, "111", "222"]}
    assert fam_svc.show_snippet(conn) == {"allowlist": [OWNER, "111", "222"]}
    # settings family_members guardado como JSON list
    stored = json.loads(settings_svc.get_setting(conn, "family_members"))
    assert isinstance(stored, list) and [m["chat_id"] for m in stored] == ["111", "222"]


def test_family_add_idempotent_updates_name_no_duplicate(conn, family_env):
    settings_svc.set_setting(conn, "owner_chat_id", OWNER)
    first = fam_svc.add_member(conn, "111", name="Ana")
    added_at = first["member"]["added_at"]
    again = fam_svc.add_member(conn, "111", name="Ana María")
    assert again["added"] is False and again["updated"] is True
    assert again["member"]["added_at"] == added_at
    assert again["member"]["name"] == "Ana María"
    assert again["members_only_count"] == 1
    assert again["snippet"] == {"allowlist": [OWNER, "111"]}
    stored = json.loads(settings_svc.get_setting(conn, "family_members"))
    assert len(stored) == 1 and stored[0]["name"] == "Ana María"
    # sin nombre nuevo conserva el anterior
    again2 = fam_svc.add_member(conn, "111")
    assert again2["member"]["name"] == "Ana María"
    assert again2["snippet"] == {"allowlist": [OWNER, "111"]}


def test_family_remove_owner_forbidden_and_member_remove_reversible(conn, family_env):
    settings_svc.set_setting(conn, "owner_chat_id", OWNER)
    fam_svc.add_member(conn, "111", name="Ana")
    fam_svc.add_member(conn, "222", name="Luis")
    # owner NUNCA puede quitarse a sí mismo → error claro
    with pytest.raises(ValueError, match="owner.*no puede quitarse"):
        fam_svc.remove_member(conn, OWNER)
    # la allowlist no cambió
    assert fam_svc.show_snippet(conn) == {"allowlist": [OWNER, "111", "222"]}
    # añadir el owner como miembro → error claro
    with pytest.raises(ValueError, match="owner"):
        fam_svc.add_member(conn, OWNER)
    rem = fam_svc.remove_member(conn, "111")
    assert rem["ok"] is True and rem["removed"]["chat_id"] == "111"
    assert rem["snippet"] == {"allowlist": [OWNER, "222"]}
    sp = family_env / ".grocerclaw" / "grocerclaw-family.snippet.json"
    assert json.loads(sp.read_text(encoding="utf-8")) == {
        "allowlist": [OWNER, "222"]}
    listed = fam_svc.list_family(conn)
    assert [m["chat_id"] for m in listed["members"]] == [OWNER, "222"]
    assert listed["members_only_count"] == 1
    # reversible: re-añadir funciona
    readd = fam_svc.add_member(conn, "111", name="Ana")
    assert readd["added"] is True and readd["snippet"] == {
        "allowlist": [OWNER, "222", "111"]}
    with pytest.raises(ValueError, match="no encontrado"):
        fam_svc.remove_member(conn, "999")
    with pytest.raises(ValueError, match="vacío"):
        fam_svc.add_member(conn, "  ")


def test_family_snippet_without_owner_and_env_override(conn, tmp_path, monkeypatch):
    custom = tmp_path / "custom_snippet.json"
    monkeypatch.setenv("GROCERCLAW_FAMILY_SNIPPET", str(custom))
    monkeypatch.delenv("GROCERCLAW_OWNER_CHAT_ID", raising=False)
    r = fam_svc.add_member(conn, "111", name="Ana")
    assert r["snippet"] == {"allowlist": ["111"]}
    assert custom.is_file()
    assert json.loads(custom.read_text()) == {"allowlist": ["111"]}
    listed = fam_svc.list_family(conn)
    assert listed["owner_chat_id"] is None and listed["owner_marked"] is False
    assert listed["members"] == [{
        "chat_id": "111", "name": "Ana", "added_at": r["member"]["added_at"],
        "is_owner": False, "owner": False, "role": "member"}]


def test_family_malformed_settings_members_error(conn, family_env):
    settings_svc.set_setting(conn, "owner_chat_id", OWNER)
    settings_svc.set_setting(conn, "family_members", "no-json")
    with pytest.raises(ValueError, match="JSON"):
        fam_svc.list_family(conn)
    settings_svc.set_setting(conn, "family_members", '{"a": 1}')
    with pytest.raises(ValueError, match="lista"):
        fam_svc.list_family(conn)


# --- migración idempotente member -----------------------------------------

def test_migration_adds_member_idempotent_and_preserves_data(tmp_path):
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.executescript("""
        CREATE TABLE expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            amount REAL NOT NULL,
            store_id INTEGER,
            category TEXT NOT NULL DEFAULT 'general',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            source TEXT NOT NULL DEFAULT 'manual'
                   CHECK (source IN ('cart', 'receipt', 'manual')),
            receipt_id INTEGER,
            description TEXT,
            memo TEXT,
            status TEXT NOT NULL DEFAULT 'active'
        );
        INSERT INTO expenses(amount, category, created_at, source, description)
        VALUES (12.5, 'alimentacion', '2026-12-17 10:00:00', 'manual', 'viejo');
    """)
    c.commit()
    c.close()
    db_mod.init_db(db_path=str(old))
    db_mod.init_db(db_path=str(old))  # idempotente: segunda apertura
    c = sqlite3.connect(old)
    c.row_factory = sqlite3.Row
    cols = [r["name"] for r in c.execute("PRAGMA table_info(expenses)")]
    assert "member" in cols
    rows = [dict(r) for r in c.execute("SELECT * FROM expenses")]
    assert len(rows) == 1
    assert rows[0]["amount"] == 12.5 and rows[0]["description"] == "viejo"
    assert rows[0]["member"] is None
    sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='expenses'").fetchone()[0]
    assert "bank_csv" in sql and "member" in sql
    # fresh DB también tiene member
    c.close()
    fresh = tmp_path / "fresh.db"
    db_mod.init_db(db_path=str(fresh))
    c2 = sqlite3.connect(fresh)
    assert "member" in [r[1] for r in c2.execute("PRAGMA table_info(expenses)")]
    c2.close()


# --- atribución --by en gastos + report --by ------------------------------

def _seed_expenses(conn):
    exp_svc.add_expense(conn, 10.0, store="Mercadona", category="alimentacion",
                        description="compra Ana", member="family-mock-111",
                        created_at="2026-12-16 10:00:00")
    exp_svc.add_expense(conn, 20.0, store="Lidl", category="higiene",
                        description="compra Luis", member="family-mock-222",
                        created_at="2026-12-16 11:00:00")
    exp_svc.add_expense(conn, 5.0, store="Mercadona", category="alimentacion",
                        description="compra sin atribuir",
                        created_at="2026-12-16 12:00:00")


def test_expense_member_stored_and_list_filter(conn):
    _seed_expenses(conn)
    all_exp = exp_svc.list_expenses(conn)
    assert len(all_exp) == 3
    assert {e["member"] for e in all_exp} == {"family-mock-111", "family-mock-222", None}
    ana = exp_svc.list_expenses(conn, by="family-mock-111")
    assert len(ana) == 1 and ana[0]["description"] == "compra Ana"
    assert ana[0]["member"] == "family-mock-111"
    luis = exp_svc.list_expenses(conn, by="FAMILY-MOCK-222")
    assert len(luis) == 1 and luis[0]["member"] == "family-mock-222"
    assert exp_svc.get_expense(conn, ana[0]["id"])["member"] == "family-mock-111"


def test_report_month_week_filter_by_member(conn):
    _seed_expenses(conn)
    all_rep = reports_svc.report_month(conn, on="2026-12-17")
    assert all_rep["total"] == 35.0 and all_rep["count"] == 3
    assert all_rep["by"] is None
    rep = reports_svc.report_month(conn, on="2026-12-17", by="family-mock-111")
    assert rep["by"] == "family-mock-111"
    assert rep["total"] == 10.0 and rep["count"] == 1
    assert [c["category"] for c in rep["by_category"]] == ["alimentacion"]
    assert rep["by_category"][0]["total"] == 10.0
    assert [s["store"] for s in rep["by_store"]] == ["Mercadona"]
    assert rep["by_store"][0]["total"] == 10.0
    assert rep["comparison"]["previous_total"] == 0.0
    rep2 = reports_svc.report_month(conn, on="2026-12-17", by="family-mock-222")
    assert rep2["total"] == 20.0 and rep2["count"] == 1
    assert [c["category"] for c in rep2["by_category"]] == ["higiene"]
    assert [s["store"] for s in rep2["by_store"]] == ["Lidl"]
    # week también filtra y case-insensitive
    wk = reports_svc.report_week(conn, on="2026-12-17", by="FAMILY-MOCK-111")
    assert wk["total"] == 10.0 and wk["count"] == 1 and wk["by"] == "FAMILY-MOCK-111"
    # miembro sin gastos → total 0 y listas vacías
    none = reports_svc.report_month(conn, on="2026-12-17", by="nadie")
    assert none["total"] == 0.0 and none["count"] == 0
    assert none["by_category"] == [] and none["by_store"] == []
    # anomalies admite --by
    an = reports_svc.report_anomalies(conn, on="2026-12-17", by="family-mock-111")
    assert an["by"] == "family-mock-111"
    assert all(c["this_week"] <= 10.0 for c in an["categories"])


def test_digest_does_not_change_with_family_or_member(conn, family_env):
    exp_svc.add_expense(conn, 10.0, store="Mercadona", category="alimentacion",
                        description="compra", created_at="2026-12-16 10:00:00")
    before = digest_svc.morning(conn, on="2026-12-17")
    settings_svc.set_setting(conn, "owner_chat_id", OWNER)
    fam_svc.add_member(conn, "family-mock-111", name="Ana")
    fam_svc.add_member(conn, "family-mock-222", name="Luis")
    after = digest_svc.morning(conn, on="2026-12-17")
    assert after["text"] == before["text"]
    assert after["sections"] == before["sections"]
    assert after["count"] == before["count"]
    # digest sigue siendo global (no filtra por miembro)
    exp_svc.add_expense(conn, 20.0, store="Mercadona", category="alimentacion",
                        description="compra Luis", member="family-mock-222",
                        created_at="2026-12-16 11:00:00")
    after2 = digest_svc.morning(conn, on="2026-12-17")
    assert after2["week"]["total"] == 30.0


# --- CLI / README ----------------------------------------------------------

def test_family_cli_add_list_snippet_remove_and_owner_error(cli, tmp_path, monkeypatch):
    snippet = tmp_path / "cli_family.snippet.json"
    monkeypatch.setenv("GROCERCLAW_FAMILY_SNIPPET", str(snippet))
    monkeypatch.delenv("GROCERCLAW_OWNER_CHAT_ID", raising=False)
    code, st = cli("settings", "set", "owner_chat_id", OWNER)
    assert code == 0 and st["setting"]["value"] == OWNER
    code, r1 = cli("family", "add", "111", "--name", "Ana")
    assert code == 0 and r1["added"] is True
    assert r1["snippet"] == {"allowlist": [OWNER, "111"]}
    code, r2 = cli("family", "add", "222", "--name", "Luis")
    assert code == 0 and r2["snippet"] == {"allowlist": [OWNER, "111", "222"]}
    code, listed = cli("family", "list")
    assert code == 0 and listed["owner_chat_id"] == OWNER
    assert listed["members"][0]["is_owner"] is True
    assert [m["chat_id"] for m in listed["members"]] == [OWNER, "111", "222"]
    code, shown = cli("family", "snippet", "--show")
    assert code == 0 and shown == {"allowlist": [OWNER, "111", "222"]}
    assert json.loads(snippet.read_text(encoding="utf-8")) == shown
    code, err = cli("family", "remove", OWNER)
    assert code == 1 and "error" in err and "owner" in err["error"].lower()
    code, rem = cli("family", "remove", "111")
    assert code == 0 and rem["snippet"] == {"allowlist": [OWNER, "222"]}
    assert json.loads(snippet.read_text(encoding="utf-8")) == {
        "allowlist": [OWNER, "222"]}
    code, listed2 = cli("family", "list")
    assert code == 0 and [m["chat_id"] for m in listed2["members"]] == [OWNER, "222"]


def test_cli_expense_by_and_report_by(cli, conn):
    # expense add --by (chat id y nombre) vía CLI
    code, r = cli("expense", "add", "12.5", "--store", "Mercadona",
                  "--category", "alimentacion", "--description", "compra Ana",
                  "--date", "2026-12-16", "--by", "family-mock-111")
    assert code == 0 and r["expense"]["member"] == "family-mock-111"
    code, r2 = cli("expense", "add", "7.5", "--store", "Lidl",
                   "--category", "higiene", "--description", "compra Luis",
                   "--date", "2026-12-16", "--by", "Luis")
    assert code == 0 and r2["expense"]["member"] == "Luis"
    code, lst = cli("expense", "list", "--by", "Luis")
    assert code == 0 and lst["count"] == 1 and lst["expenses"][0]["member"] == "Luis"
    code, rep = cli("report", "month", "--on", "2026-12-17", "--by",
                    "family-mock-111")
    assert code == 0 and rep["by"] == "family-mock-111"
    assert rep["total"] == 12.5 and rep["count"] == 1
    assert [c["category"] for c in rep["by_category"]] == ["alimentacion"]
    code, rep_all = cli("report", "month", "--on", "2026-12-17")
    assert code == 0 and rep_all["total"] == 20.0 and rep_all["by"] is None
    code, an = cli("report", "anomalies", "--on", "2026-12-17", "--by", "Luis")
    assert code == 0 and an["by"] == "Luis"


def test_readme_modo_familia():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text()
    assert "Modo familia" in readme
    for needle in ("owner_chat_id", "family add", "family snippet --show",
                   "grocerclaw-family.snippet.json", "allowlist",
                   "confirm-before-write", "un solo agente, una sola DB",
                   "una sola DB"):
        assert needle in readme, f"falta {needle!r} en README"
