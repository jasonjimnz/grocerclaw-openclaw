# OpenClaw Skills (9) & ClawHub Packaging

GrocerClaw ships **9 modular OpenClaw skills** under `skills/*/SKILL.md` paired with the bilingual workspace persona (`deploy/SOUL.md` + `deploy/AGENTS.md`). Every skill follows the ClawHub manifest contract (`dist/clawhub/manifest.json`) with clean YAML frontmatter, declared binary/env requirements, English instructions, and strict **confirm-before-write** guardrails.

---

## Skill Catalogue

| Skill | Emoji | CLI Scope | Safety / Invariants |
|---|:---:|---|---|
| **`expenses`** | :money_with_wings: | `expense`, `goal`, `alerts`, `digest`, `category`, `import csv`, `export` | Mandatory `--dry-run` preview before bank CSV import; hierarchical parent rollups; informative-only digest |
| **`flyers`** | :open_book: | `flyer add/list/show/use/remove/restore` | Always quotes availability-not-verified note; never invents promo items; confirm before `--add-to-cart` or `remove` |
| **`inventory`** | :package: | `inv list/adjust/threshold`, `suggest caducidad` | Deterministic expiry suggestions (no LLM hallucination); per-product muted/custom thresholds |
| **`receipts`** | :receipt: | `receipt ocr/extract/apply/batch/undo/list/show` | Vision-first with automatic OCR + heuristic fallback; mandatory item/total confirmation before apply; reversible undo |
| **`recipes`** | :cooking: | `recipes suggest/missing`, `recipe add/list` | `uses` strictly normalized against real inventory; without LLM returns expiring items (never invented recipes); confirm before `--add-to-cart` |
| **`reports`** | :bar_chart: | `report month/week/anomalies/cost/ask`, `goal projection`, `inv ical`, `digest --chart` | Read-only SQL guard for `report ask` (always shows executed SQL + row count); confirm before writing `.ics`/`.png` files |
| **`shopping`** | :shopping_cart: | `cart`, `trip`, `suggest plan/insights` | Zero GPS/tracking on multi-store plans; insights are proposals-only (`read_only: true`); confirm before `cart clear` or `--add` |
| **`stores`** | :convenience_store: | `stores`, `price set/list/history/compare/watch` | Canonical unit comparisons (`€/kg`, `€/l`, `€/ud`) with `unit_mismatch` warning; confirm before `stores remove` |
| **`voice`** | :microphone: | `voice apply --text`, `voice note <audio>` | Pluggable ASR (`GROCERCLAW_ASR_CMD` or audio-capable LLM); `no_asr` never invents transcripts; preview before `--apply` |

---

## Persona & Workspace Contract

- **`deploy/SOUL.md`**: Defines GrocerClaw's quartermaster personality (concise, honest, zero fluff, never invents stock/prices/goals), bilingual ES/EN matching rule, and mandatory confirmation for destructive actions.
- **`deploy/AGENTS.md`**: Establishes red lines (never share private data, never edit `grocerclaw.db` manually, always use the CLI wrapper) and OpenClaw memory file conventions (`MEMORY.md`, `USER.md`, `memory/YYYY-MM-DD.md`).

---

## Publishing & Maintaining Skills on ClawHub

All 9 skills are normalized for **ClawHub** (`version: 1.0.0`, MIT-0 compatible, zero personal paths or secrets) and managed via the official `clawhub` CLI and [`deploy/clawhub_skills.sh`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/deploy/clawhub_skills.sh):

```bash
# Install ClawHub CLI & authenticate once
npm i -g clawhub
clawhub login
clawhub whoami

# Validate all 9 skills against dist/clawhub/manifest.json + prompt audit gate
./deploy/clawhub_skills.sh check

# Preview or publish updates with GitHub source provenance
./deploy/clawhub_skills.sh dry-run --skill receipts
./deploy/clawhub_skills.sh bump 1.0.1 --skill receipts
./deploy/clawhub_skills.sh publish --skill receipts --changelog "Update receipt flow"

# Bulk-sync all modified skills
./deploy/clawhub_skills.sh sync --dry-run
```

See [`dist/clawhub/README.md`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/dist/clawhub/README.md) and [`dist/clawhub/manifest.json`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/dist/clawhub/manifest.json) for all 9 publish commands and metadata entries.
