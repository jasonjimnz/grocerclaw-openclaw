# Evals, Prompt Audit, Session Hygiene & Backups

## 1. Automated Test Suite & Verification

Run the unit & integration suite locally (zero network calls, zero external dependencies beyond `pytest` and optional `Pillow`):

```bash
python3 -m pytest -q
```

Run the end-to-end local CLI verification script (SQLite schema, idempotent migrations, deterministic JSON outputs, and secret scan):

```bash
bash verify.sh
```

---

## 2. Prompt Language & Coverage Audit Gate

Every assistant prompt (`deploy/SOUL.md`, `deploy/AGENTS.md`, all 9 `skills/*/SKILL.md`, and every LLM prompt in `grocerclaw/**/*.py`) is audited automatically by `deploy/audit_prompts.py`:

```bash
# Verify 100% prompt coverage (diff=0) and 0 non-English prompts:
python3 deploy/audit_prompts.py --check

# Regenerate the full audit report:
python3 deploy/audit_prompts.py --write docs/auditoria_prompts.md
```

See the auto-generated [Prompt Audit Report](../auditoria_prompts.md).

---

## 3. Golden & Bilingual Agent Evals (`evals/`)

GrocerClaw includes two golden evaluation suites executed through `openclaw agent --agent main --session-key <isolated> --json`:

- **`evals/golden/` (12 domain cases):** Tests budgets, monthly reports, expiries, inventory, stores, prices, alerts, morning digest, receipt extraction, cart writes, and reversible cleanup.
- **`evals/golden_bilingual/` (12 paired ES/EN cases):** Verifies that Spanish and English queries across cart, price, receipt, goal, report, and digest flows invoke `exec`, return identical business figures, and reply purely in the expected language without mixing languages.

```bash
# Run locally against your installed OpenClaw workspace:
python3 evals/run.py --bilingual --min-pass 12

# Or against a remote OpenClaw host over SSH:
GROCERCLAW_REMOTE=user@openclaw-host python3 evals/run.py --bilingual
```

The runner takes a full business-state snapshot before and after execution (`stores`, `cart`, `inventory`, `goals`, `expense summary`, `report month`, `prices`, `alerts`, `receipts`) and fails if any write case leaks state (`state_unchanged == True` required).

---

## 4. OpenClaw Session Hygiene

Long-lived direct chats (e.g., Telegram DM `agent:main:main`) can accumulate transcript tokens over weeks and trigger slow auto-compactions. Recommended preventive maintenance:

```bash
# 1. Inspect stored sessions
openclaw sessions --json

# 2. Compact a long direct session without invoking an LLM summary
openclaw sessions compact "agent:main:main" --max-lines 200 --json

# 3. Enable daily idle reset for direct chats (04:00 local, 12h idle guard)
openclaw config set session.resetByType.direct \
  '{"mode":"daily","atHour":4,"idleMinutes":720}' --strict-json
openclaw config validate
```

---

## 5. Backup & Restore

### Verified SQLite Binary Backup

```bash
# Consistent snapshot via SQLite VACUUM INTO + PRAGMA integrity_check + table counts
~/.grocerclaw/runtime/bin/grocerclaw backup --out ~/grocerclaw-backup.db
```

### Automated Nightly Backups (14-Day Rotation)

```bash
# Install systemd user timer (runs daily at 03:15)
./install.sh --systemd

# Or add to cron:
# 15 3 * * * ~/.grocerclaw/runtime/bin/backup_nightly.sh
```

### Portable CSV / JSON Export

```bash
# One flat file per table + manifest with row counts and SHA-256 checksums
~/.grocerclaw/runtime/bin/grocerclaw export --format json --out ./export-json
~/.grocerclaw/runtime/bin/grocerclaw export --format csv --out ./export-csv
```

### One-Line Restore

Stop the OpenClaw gateway, then replace the active database file with a verified backup:

```bash
cp ~/.grocerclaw/runtime/backups/grocerclaw-YYYYMMDD-HHMMSS.db \
   ~/.grocerclaw/runtime/data/grocerclaw.db
```
