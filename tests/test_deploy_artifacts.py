"""Artefactos de deploy: skills, SOUL.md, wrapper y script de sincronización."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ["stores", "inventory", "shopping", "receipts", "expenses", "reports",
          "flyers", "recipes", "voice"]


def test_skills_have_valid_frontmatter():
    for name in SKILLS:
        path = ROOT / "skills" / name / "SKILL.md"
        assert path.is_file(), f"falta {path}"
        text = path.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{name}: sin frontmatter"
        front = text.split("---", 2)[1]
        assert re.search(rf"^name:\s*{re.escape(name)}\s*$", front, re.M), \
            f"{name}: name del frontmatter no coincide"
        desc = re.search(r"^description:\s*(.+)$", front, re.M)
        assert desc and 10 <= len(desc.group(1).strip()) <= 160, \
            f"{name}: description ausente o >160 chars"
        assert "grocerclaw-runtime/bin/grocerclaw" not in text, \
            f"{name}: contiene path de lab"
        assert "grocerclaw " in text or "`grocerclaw" in text, \
            f"{name}: no invoca el CLI grocerclaw"


def test_wrapper_present():
    wrapper = ROOT / "deploy" / "bin" / "grocerclaw"
    assert wrapper.is_file()
    assert os.access(wrapper, os.X_OK), "wrapper not executable"
    body = wrapper.read_text(encoding="utf-8")
    assert "--db" in body and "grocerclaw.cli" in body
    res = subprocess.run(["bash", "-n", str(wrapper)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_wrapper_works_with_temp_db(tmp_path):
    env = dict(os.environ)
    env["GROCERCLAW_RUNTIME"] = str(ROOT)
    env["GROCERCLAW_DB"] = str(tmp_path / "x.db")
    wrapper = ROOT / "deploy" / "bin" / "grocerclaw"
    res = subprocess.run([str(wrapper), "stores", "add", "Mercadona"],
                         capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert '"name": "Mercadona"' in res.stdout
    res = subprocess.run([str(wrapper), "stores", "list"],
                         capture_output=True, text=True, env=env)
    assert res.returncode == 0
    assert '"count": 1' in res.stdout


def test_soul_and_agents_bilingual_persona():
    soul = (ROOT / "deploy" / "SOUL.md").read_text(encoding="utf-8")
    assert "GrocerClaw" in soul
    # Ciclo 2: persona en ingles + regla de idioma ES/EN
    assert "Spanish or English" in soul and "matching the incoming message" in soul
    assert "Never mix languages in one reply" in soul
    assert "hablas siempre en español" not in soul.lower()
    assert "confirm" in soul.lower()
    agents = (ROOT / "deploy" / "AGENTS.md").read_text(encoding="utf-8")
    assert ".grocerclaw/runtime" in agents
    assert "skills/" in agents


def test_backup_and_sandbox_scripts_syntax():
    for rel in ("deploy/backup_nightly.sh", "deploy/clawhub_skills.sh",
                "deploy/sandbox_bootstrap.sh",
                "deploy/sandbox/bootstrap_remote.sh",
                "deploy/sandbox/wrapper-grocerclaw"):
        script = ROOT / rel
        assert script.is_file()
        res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
        assert res.returncode == 0, f"{rel}: {res.stderr}"
