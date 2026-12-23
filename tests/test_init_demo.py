"""T44: `grocerclaw init --demo`, doctor sobre demo e `install.sh --dry-run`."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
from pathlib import Path

from grocerclaw.cli import main

ROOT = Path(__file__).resolve().parents[1]


def _run(db, *args, env=None, monkeypatch=None):
    if env and monkeypatch is not None:
        for k, v in env.items():
            monkeypatch.setenv(k, v)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(["--db", str(db), *[str(a) for a in args]])
    raw = buf.getvalue().strip()
    return code, json.loads(raw)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_init_demo_creates_realistic_deterministic_db(tmp_path, monkeypatch):
    a = tmp_path / "a.db"
    b = tmp_path / "b.db"
    code, out = _run(a, "init", "--demo")
    assert code == 0 and out["status"] == "ok" and out["mode"] == "demo"
    assert out["date"] == "2026-12-19" and out["seed"] == "fixed-2026-12-19"
    assert out["integrity"] == "ok" and out["tables"] == 17
    counts = out["counts"]
    assert counts["stores"] == 3
    assert counts["inventory"] == 10
    assert counts["expenses"] == 8
    assert counts["receipts"] == 2
    assert counts["goals"] == 2
    assert counts["prices"] == 4
    assert counts["price_history"] == 5
    assert a.is_file() and out["db"] == str(a)
    # determinista: segunda ejecución en otra ruta → mismo sha256
    code2, out2 = _run(b, "init", "--demo")
    assert code2 == 0 and out2["counts"] == counts
    assert _sha(a) == _sha(b), "la semilla demo debe ser determinista"
    # sin ficheros temporales residuales de la siembra
    assert not list(tmp_path.glob("*.seed.tmp*"))


def test_init_demo_existing_fails_without_force_and_force_overwrites(tmp_path):
    db = tmp_path / "demo.db"
    code, out = _run(db, "init", "--demo")
    assert code == 0
    sha1 = _sha(db)
    code, err = _run(db, "init", "--demo")
    assert code == 1 and "ya existe" in err["error"] and "--force" in err["error"]
    assert _sha(db) == sha1, "sin --force no debe tocar la DB existente"
    # --force sobrescribe y produce la misma demo determinista
    code, out2 = _run(db, "init", "--demo", "--force")
    assert code == 0 and out2["status"] == "ok"
    assert _sha(db) == sha1
    # sin --demo → error claro
    code, err2 = _run(tmp_path / "x.db", "init")
    assert code == 1 and "--demo" in err2["error"]
    assert not (tmp_path / "x.db").exists()


def test_init_demo_env_db_and_never_touches_other_db(tmp_path, monkeypatch):
    other = tmp_path / "otra.db"
    other.write_bytes(b"sentinel-other-db")
    other_sha = _sha(other)
    db = tmp_path / "env.db"
    monkeypatch.setenv("GROCERCLAW_DB", str(db))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(["init", "--demo"])
    out = json.loads(buf.getvalue().strip())
    assert code == 0 and out["db"] == str(db)
    assert db.is_file() and _sha(other) == other_sha
    assert other.read_bytes() == b"sentinel-other-db"


def test_demo_supports_plan_digest_report_price_compare(tmp_path):
    db = tmp_path / "demo.db"
    code, _out = _run(db, "init", "--demo")
    assert code == 0
    code, plan = _run(db, "suggest", "plan", "--on", "2026-12-19")
    assert code == 0 and plan["count"] >= 3 and plan["total_est"] > 0
    code, digest = _run(db, "digest", "morning", "--on", "2026-12-19")
    assert code == 0 and digest["text"] and "Caducan pronto" in digest["text"]
    code, report = _run(db, "report", "month", "--on", "2026-12-19")
    assert code == 0 and report["total"] == 75.29 and report["count"] == 8
    assert len(report["goals"]) == 2
    code, comp = _run(db, "price", "compare", "tomate")
    assert code == 0 and comp["comparable"] is True and comp["unit"] == "kg"
    assert comp["best"]["store"] == "Alcampo"
    assert len(comp["groups"][0]["prices"]) == 2
    code, goals = _run(db, "goal", "status", "--on", "2026-12-19")
    by = {g["name"]: g for g in goals["goals"]}
    assert set(by) == {"Alimentación", "Semana"}
    assert by["Alimentación"]["period"] == "month" and by["Alimentación"]["target_amount"] == 300.0
    assert by["Semana"]["period"] == "week" and by["Semana"]["target_amount"] == 60.0


def test_doctor_on_demo_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    monkeypatch.delenv("GROCERCLAW_SKILLS_DIR", raising=False)
    db = tmp_path / "demo.db"
    _run(db, "init", "--demo")
    skills = tmp_path / "empty-skills"
    skills.mkdir()
    code, out = _run(db, "doctor", "--skills-dir", str(skills))
    assert code == 0 and out["db"]["ok"] is True
    assert out["db"]["counts"]["expenses"] == 8
    assert out["verdict"] in ("needs_setup", "ok_with_warnings", "ok")
    # sin endpoint LLM configurado → needs_setup (único fallo crítico con demo)
    assert out["llm_endpoint"]["configured"] is False
    assert out["verdict"] == "needs_setup"


def test_install_sh_syntax_and_dry_run_no_effects(tmp_path):
    script = ROOT / "install.sh"
    assert script.is_file() and os.access(script, os.X_OK)
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    home = tmp_path / "home"
    home.mkdir()
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    env = dict(os.environ)
    env.update({
        "HOME": str(home),
        "GROCERCLAW_SKILLS_DIR": str(home / "skills"),
        "GROCERCLAW_LLM_URL": "http://127.0.0.1:8000/v1",
        "GROCERCLAW_TELEGRAM_BOT_TOKEN": "999999:SUPERSECRET_TEST_TOKEN",
    })
    env.pop("GROCERCLAW_RUNTIME", None)
    res = subprocess.run(["bash", str(script), "--dry-run"], capture_output=True,
                         text=True, env=env, timeout=60)
    assert res.returncode == 0, (res.stdout[-800:], res.stderr[-800:])
    after = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    assert after == before, "install.sh --dry-run no debe crear ni modificar nada"
    out = res.stdout + res.stderr
    assert "dry-run" in out
    assert "python3" in out and "node" in out
    assert "init --demo" in out
    assert "SUPERSECRET_TEST_TOKEN" not in out, "el token de Telegram no debe imprimirse"
    # --with-ocr en dry-run también sale 0 y no instala nada
    res2 = subprocess.run(["bash", str(script), "--dry-run", "--with-ocr"],
                          capture_output=True, text=True, env=env, timeout=60)
    assert res2.returncode == 0
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == before
