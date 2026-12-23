"""T47 (ola 5): quickstart.sh --dry-run y `grocerclaw demo` (init+doctor+plan+digest)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(db, *args, monkeypatch=None, env=None):
    if monkeypatch is not None:
        for k in ("GROCERCLAW_LLM_URL", "GROCERCLAW_LLM_MODEL",
                  "GROCERCLAW_SKILLS_DIR", "GROCERCLAW_DB"):
            monkeypatch.delenv(k, raising=False)
    if env and monkeypatch is not None:
        for k, v in env.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        from grocerclaw.cli import main
        code = main(["--db", str(db), *[str(a) for a in args]])
    raw = buf.getvalue().strip()
    return code, json.loads(raw)


def _isolate(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    for k in ("GROCERCLAW_LLM_URL", "GROCERCLAW_LLM_MODEL",
              "GROCERCLAW_SKILLS_DIR", "GROCERCLAW_DB"):
        monkeypatch.delenv(k, raising=False)
    return home


def test_demo_first_call_seeds_and_returns_verdict_plan_digest(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    db = tmp_path / "demo.db"
    code, out = _run(db, "demo", "--on", "2026-12-19", monkeypatch=monkeypatch)
    assert code == 0
    assert out["mode"] == "demo" and out["date"] == "2026-12-19"
    assert out["seeded"] is True and out["existing"] is False
    assert out["verdict"] in ("ok", "ok_with_warnings", "needs_setup")
    assert out["db"] == str(db)
    # plan y digest reutilizan las funciones existentes (valores demo)
    plan = out["plan"]
    # T57: gel (hogar/higiene, stock 1 <= umbral 1) se añade como low_stock
    assert plan["count"] == 5 and plan["total_est"] == 6.8
    assert [i["product"] for i in plan["items"]] == [
        "leche", "pan", "yogur", "tomate", "gel"]
    assert plan["items"][-1]["reason"] == "low_stock"
    assert plan["items"][-1]["expires_on"] is None
    digest = out["digest"]
    assert digest["text"] and "Caducan pronto" in digest["text"]
    assert (digest.get("expiring") or {}).get("count") == 6
    assert (digest.get("low_stock") or {}).get("total_count") == 4
    # doctor embebido: db ok, counts demo, skills candidata
    doc = out["doctor"]
    assert doc["db"]["exists"] is True and doc["db"]["ok"] is True
    assert doc["db"]["integrity"] == "ok"
    assert doc["db"]["counts"]["expenses"] == 8
    assert out["seed"]["counts"]["stores"] == 3
    assert out["seed"]["counts"]["receipts"] == 2
    assert db.is_file()


def test_demo_second_call_does_not_reseed_without_force(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    db = tmp_path / "demo.db"
    code, first = _run(db, "demo", "--on", "2026-12-19", monkeypatch=monkeypatch)
    assert code == 0 and first["seeded"] is True
    sha_demo = _sha(db)
    # añadimos un gasto extra: si la segunda demo resembrara, desaparecería
    code, add = _run(db, "expense", "add", "2.00", "--category", "alimentacion",
                     "--date", "2026-12-19", monkeypatch=monkeypatch)
    assert code == 0 and add["expense"]["amount"] == 2.0
    sha_after_add = _sha(db)
    assert sha_after_add != sha_demo
    code, second = _run(db, "demo", "--on", "2026-12-19", monkeypatch=monkeypatch)
    assert code == 0
    assert second["seeded"] is False and second["existing"] is True
    assert second["seed"]["counts"] is None
    assert _sha(db) == sha_after_add, "la segunda demo no debe re-sembrar sin --force"
    assert second["doctor"]["db"]["counts"]["expenses"] == 9
    assert second["plan"]["count"] >= 1 and second["digest"]["text"]
    # con --force re-siembra (determinista → mismo sha que la primera demo)
    code, forced = _run(db, "demo", "--on", "2026-12-19", "--force",
                        monkeypatch=monkeypatch)
    assert code == 0 and forced["seeded"] is True
    assert _sha(db) == sha_demo
    assert forced["doctor"]["db"]["counts"]["expenses"] == 8


def test_quickstart_script_bash_n_help_and_dry_run_no_effects(tmp_path):
    script = ROOT / "quickstart.sh"
    assert script.is_file() and os.access(script, os.X_OK)
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    res = subprocess.run(["bash", str(script), "--help"], capture_output=True,
                         text=True, timeout=30)
    assert res.returncode == 0 and "quickstart" in res.stdout.lower()
    home = tmp_path / "home"
    home.mkdir()
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    env = dict(os.environ)
    env.update({
        "HOME": str(home),
        "GROCERCLAW_SKILLS_DIR": str(home / "skills"),
        "GROCERCLAW_DB": str(home / ".grocerclaw" / "data" / "grocerclaw.db"),
        "GROCERCLAW_LLM_URL": "http://127.0.0.1:8000/v1",
    })
    for k in ("GROCERCLAW_RUNTIME", "GROCERCLAW_TELEGRAM_BOT_TOKEN"):
        env.pop(k, None)
    res = subprocess.run(["bash", str(script), "--dry-run"], capture_output=True,
                         text=True, env=env, timeout=60)
    assert res.returncode == 0, (res.stdout[-800:], res.stderr[-800:])
    after = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    assert after == before, "quickstart --dry-run no debe crear nada"
    out = res.stdout + res.stderr
    assert "dry-run" in out
    assert "init --demo" in out
    assert "suggest plan" in out and "digest morning" in out
