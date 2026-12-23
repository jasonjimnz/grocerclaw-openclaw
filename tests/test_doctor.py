"""T44: `grocerclaw doctor` — diagnóstico JSON de instalación."""
from __future__ import annotations

import contextlib
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from grocerclaw.cli import main
from grocerclaw.services import demo as demo_svc
from grocerclaw.services import doctor as svc


def _run_cli(*argv: str, env_patch: dict | None = None, monkeypatch=None):
    if env_patch and monkeypatch is not None:
        for k, v in env_patch.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main([str(a) for a in argv])
    return code, json.loads(buf.getvalue().strip())


def _isolate(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    monkeypatch.delenv("GROCERCLAW_SKILLS_DIR", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_MODEL", raising=False)
    return home


class _ModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/v1/models":
            body = json.dumps({"object": "list", "data": [
                {"id": "demo-model", "object": "model"}]}).encode()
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
def llm_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ModelsHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    finally:
        srv.shutdown()
        srv.server_close()


def test_doctor_on_demo_without_llm_is_needs_setup(tmp_path, monkeypatch):
    home = _isolate(monkeypatch, tmp_path)
    db = tmp_path / "demo.db"
    demo_svc.seed_demo(db)
    skills_empty = tmp_path / "empty-skills"
    skills_empty.mkdir()
    code, out = _run_cli("--db", str(db), "doctor", "--json",
                         "--skills-dir", str(skills_empty))
    assert code == 0
    for key in ("python", "tesseract", "llm_endpoint", "db", "skills",
                "openclaw", "failures", "warnings", "verdict"):
        assert key in out, key
    assert out["python"]["ok"] is True and out["python"]["min"] == "3.10"
    assert out["db"]["exists"] is True and out["db"]["ok"] is True
    assert out["db"]["integrity"] == "ok"
    assert out["db"]["counts"]["expenses"] == 8
    assert out["db"]["tables"] == 17
    assert out["llm_endpoint"]["configured"] is False
    assert out["llm_endpoint"]["ok"] is False
    assert out["skills"]["count"] == 0
    assert set(out["skills"]["missing_expected"]) == {
        "stores", "inventory", "shopping", "receipts", "expenses", "reports",
        "flyers", "recipes", "voice"}
    assert out["verdict"] == "needs_setup"
    assert any("LLM no configurado" in f for f in out["failures"])
    assert any("tesseract" in w for w in out["warnings"])
    assert any("skills" in w for w in out["warnings"])
    # el doctor no crea ni modifica la DB
    assert db.is_file()


def test_doctor_missing_db_not_created_and_needs_setup(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    db = tmp_path / "missing.db"
    skills_empty = tmp_path / "empty-skills"
    skills_empty.mkdir()
    code, out = _run_cli("--db", str(db), "doctor", "--skills-dir", str(skills_empty))
    assert code == 0
    assert out["db"]["exists"] is False and out["db"]["ok"] is False
    assert out["db"]["counts"] == {}
    assert not db.exists(), "doctor no debe crear la DB"
    assert out["verdict"] == "needs_setup"
    assert any("DB no existe" in f for f in out["failures"])


def test_doctor_corrupt_db_reports_error(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    db = tmp_path / "broken.db"
    db.write_bytes(b"esto no es una base sqlite")
    skills_empty = tmp_path / "empty-skills"
    skills_empty.mkdir()
    code, out = _run_cli("--db", str(db), "doctor", "--skills-dir", str(skills_empty))
    assert code == 0
    assert out["db"]["exists"] is True and out["db"]["ok"] is False
    assert out["db"]["integrity"] == "error"
    assert out["verdict"] == "needs_setup"
    assert any("DB inválida" in f for f in out["failures"])


def test_doctor_with_reachable_llm(tmp_path, monkeypatch, llm_server):
    _isolate(monkeypatch, tmp_path)
    db = tmp_path / "demo.db"
    demo_svc.seed_demo(db)
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    wrapper = tmp_path / "runtime" / "bin" / "grocerclaw"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    wrapper.chmod(0o755)
    (skills_dir / "stores").mkdir()
    (skills_dir / "stores" / "SKILL.md").write_text(
        f"# stores\nusa {wrapper} stores list\n", encoding="utf-8")
    out = svc.doctor(db, skills_dir=str(skills_dir), llm_url=llm_server)
    llm = out["llm_endpoint"]
    assert llm["configured"] is True and llm["ok"] is True
    assert llm["status_code"] == 200 and llm["models"] == ["demo-model"]
    assert llm["url"] == llm_server
    assert out["verdict"] in ("ok", "ok_with_warnings")
    assert not any("LLM" in f for f in out["failures"])
    # skills candidatas: detecta la skill y que el wrapper resuelve
    cand = next(c for c in out["skills"]["candidates"] if c["dir"] == str(skills_dir))
    assert cand["exists"] is True and cand["count"] == 1
    sk = cand["skills"][0]
    assert sk["name"] == "stores" and sk["wrapper"] == str(wrapper)
    assert sk["wrapper_resolves"] is True
    assert cand["resolves_all"] is True
    assert "stores" in out["skills"]["found"]


def test_doctor_llm_unreachable_failure(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    db = tmp_path / "demo.db"
    demo_svc.seed_demo(db)
    skills_empty = tmp_path / "empty-skills"
    skills_empty.mkdir()
    out = svc.doctor(db, skills_dir=str(skills_empty),
                     llm_url="http://127.0.0.1:1/v1", llm_timeout=1)
    llm = out["llm_endpoint"]
    assert llm["configured"] is True and llm["ok"] is False
    assert llm["error"]
    assert out["verdict"] == "needs_setup"
    assert any("LLM no responde" in f for f in out["failures"])


def test_doctor_llm_env_var_used(tmp_path, monkeypatch, llm_server):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("GROCERCLAW_LLM_URL", llm_server)
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "demo-model")
    db = tmp_path / "demo.db"
    demo_svc.seed_demo(db)
    skills_empty = tmp_path / "empty-skills"
    skills_empty.mkdir()
    out = svc.doctor(db, skills_dir=str(skills_empty))
    assert out["llm_endpoint"]["configured"] is True
    assert out["llm_endpoint"]["ok"] is True
    assert out["llm_endpoint"]["model"] == "demo-model"
    assert out["llm_endpoint"]["url"] == llm_server
    assert any("spa" in w or "tesseract" in w for w in out["warnings"]) or out["tesseract"]["has_spa"]
