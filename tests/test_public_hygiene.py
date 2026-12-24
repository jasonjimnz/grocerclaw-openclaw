"""Public repository hygiene, OpenShell evidence, and MkDocs integrity tests."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PRIVATE_PATTERNS = [
    (re.compile(r"\b192\.168\.\d+\.\d+\b"), "private LAN IP 192.168.x.x"),
    (re.compile(r"/home/jason\b"), "personal home path /home/jason"),
    (re.compile(r"\b(?:GTX1060|GB10)\b"), "personal host name"),
    (re.compile(r"http://[^\s]+:3005\b"), "local Gitea URL"),
    (re.compile(r"NSantaClawdBot"), "personal bot handle"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "API key pattern"),
    (re.compile(r"\bbot[0-9]{8,}:[A-Za-z0-9_-]{30,}\b"), "Telegram bot token"),
    (re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"), "private key block"),
]

EXCLUDED_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".pi", "site"}
TEXT_EXTS = {
    ".py", ".md", ".sh", ".yml", ".yaml", ".json", ".txt", ".log", ".ini",
    ".mjs", ".js", ".css", ".html", ".srt", ".vtt", ".example", ".csv",
}


def _iter_repo_text_files():
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        if any(part in EXCLUDED_DIRS for part in path.parts):
            continue
        if path.name in (".env", "test_public_hygiene.py", "test_bilingual_prompts.py"):
            continue
        if path.suffix.lower() in TEXT_EXTS or path.name in ("LICENSE", "grocerclaw", "wrapper-grocerclaw"):
            yield path


def test_no_private_ips_paths_hostnames_or_secrets():
    hits: list[str] = []
    for path in _iter_repo_text_files():
        rel = str(path.relative_to(ROOT))
        text = path.read_text(encoding="utf-8", errors="ignore")
        for rx, label in PRIVATE_PATTERNS:
            for m in rx.finditer(text):
                line_no = text[: m.start()].count("\n") + 1
                hits.append(f"{rel}:{line_no} [{label}] {m.group(0)}")
    assert not hits, "Private/sensitive references found:\n" + "\n".join(hits[:20])


def test_sanitized_openshell_evidence_present_and_valid():
    ev = ROOT / "docs" / "evidence" / "openshell"
    policy = (ev / "policy.yaml").read_text(encoding="utf-8")
    assert "managed_inference:" in policy and "native_hosted_inference:" in policy
    assert "filesystem_policy:" in policy and "landlock:" in policy
    assert "198.51.100.10" in policy
    for removed in ("clawhub:", "npm_registry:", "nvidia:", "openclaw_api:", "openclaw_docs:"):
        assert removed not in policy

    denials = (ev / "denials.txt").read_text(encoding="utf-8")
    assert "CONNECT tunnel failed, response 403" in denials
    assert "198.51.100.10:7001" in denials and "HTTP:403" in denials
    assert "Permission denied" in denials and "/etc/pwned" in denials

    log = (ev / "ocsf_audit.log").read_text(encoding="utf-8")
    assert "DENIED /usr/bin/curl" in log and "example.com:443" in log
    assert "198.51.100.10:7001" in log and "is not allowed by any policy" in log
    assert "ALLOWED /usr/local/bin/node" in log and "198.51.100.10:7000" in log
    assert "Landlock ruleset built" in log


def test_mkdocs_nav_pages_exist():
    cfg = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    md_refs = re.findall(r":\s+([a-zA-Z0-9_./-]+\.md)\s*$", cfg, re.M)
    assert len(md_refs) >= 12, "Expected full bilingual EN+ES nav in mkdocs.yml"
    for rel in md_refs:
        assert (ROOT / "docs" / rel).is_file(), f"Missing doc page listed in mkdocs.yml: docs/{rel}"


def test_clawhub_manifest_matches_skills():
    manifest = json.loads((ROOT / "dist" / "clawhub" / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) == 9
    for entry in manifest:
        folder = entry.get("dir", entry["slug"])
        assert entry["slug"].startswith("grocerclaw-"), entry["slug"]
        skill = ROOT / "skills" / folder / "SKILL.md"
        assert skill.is_file(), f"Missing skill {folder}"
        text = skill.read_text(encoding="utf-8")
        assert f"name: {entry['name']}" in text
        assert entry["description"] in text


def test_readme_local_links_resolve():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    broken: list[str] = []
    for target in re.findall(r"\]\(([^)]+)\)", readme):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        clean = target.split("#", 1)[0]
        if clean and not (ROOT / clean).exists():
            broken.append(target)
    assert not broken, f"Broken local links in README.md: {broken}"


def test_no_irrelevant_research_or_personal_receipts_left():
    for forbidden in ("sources", "sources.md", "pi", "JOURNAL.md", "SUBMISSION.md",
                      "tests/fixtures/receipts_real", "deploy/trailer"):
        assert not (ROOT / forbidden).exists(), f"Should not exist in public repo: {forbidden}"
