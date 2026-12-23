# Contributing to GrocerClaw

Thank you for your interest in improving GrocerClaw!

## Development Setup

```bash
git clone https://github.com/jasonjimnz/grocerclaw-openclaw.git
cd grocerclaw-openclaw
python3 -m venv .venv
.venv/bin/pip install pytest Pillow -r docs/requirements.txt
```

## Running Checks Before Opening a PR

All pull requests must pass the same checks enforced by CI:

```bash
# 1. Unit & integration tests + public hygiene guard
.venv/bin/python -m pytest -q

# 2. Prompt language & coverage gate (0 non-English prompts, 0 uncovered)
.venv/bin/python deploy/audit_prompts.py --check

# 3. End-to-end local CLI & schema verification
bash verify.sh

# 4. Shell script syntax
bash -n install.sh quickstart.sh verify.sh \
  deploy/bin/grocerclaw deploy/backup_nightly.sh \
  deploy/sandbox_bootstrap.sh deploy/sandbox/bootstrap_remote.sh \
  deploy/sandbox/wrapper-grocerclaw

# 5. Documentation site (strict build)
.venv/bin/mkdocs build --strict
```

## Guidelines

- **Core CLI stays stdlib-only:** Keep `grocerclaw/` free of mandatory third-party Python dependencies (`Pillow` and `tesseract` must remain optional with graceful degradation).
- **Prompts stay in English:** All system prompts (`deploy/SOUL.md`, `deploy/AGENTS.md`, `skills/*/SKILL.md`, and LLM prompts in `grocerclaw/services/`) must be written in English and carry the bilingual ES/EN directives from `grocerclaw/services/prompting.py`. Run `python3 deploy/audit_prompts.py --write docs/auditoria_prompts.md` whenever you add or modify prompts.
- **No secrets or personal paths:** Never commit API keys, Telegram tokens, real personal receipts, private LAN IPs, or personal home directory paths.
- **Confirm-before-write:** Any new mutating skill flow must preview changes first and require explicit user confirmation.
