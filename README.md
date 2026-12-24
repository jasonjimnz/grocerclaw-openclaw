# GrocerClaw — your groceries & household agent

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](docs/getting-started/quickstart.md)
[![No GPU required](https://img.shields.io/badge/GPU-not%20required-2ea44f)](docs/getting-started/quickstart.md#hardware--llm-modes-zero-gpu-friendly)
[![CI](https://github.com/jasonjimnz/grocerclaw-openclaw/actions/workflows/ci.yml/badge.svg)](https://github.com/jasonjimnz/grocerclaw-openclaw/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-009688)](https://jasonjimnz.github.io/grocerclaw-openclaw/)

![GrocerClaw](assets/cover.png)

> **Documentation (EN / ES):** [GitHub Pages](https://jasonjimnz.github.io/grocerclaw-openclaw/) · [English Docs](docs/index.md) · [Documentación en Español](docs/es/index.md) · [Dev.to Post](https://dev.to/jasonjimnz/grocerclaw-i-turned-my-paper-receipts-into-a-100-local-groceries-agent-locked-inside-nvidia-5ea9) · [60s Trailer (YouTube)](https://youtu.be/U-_PBsKrUZs)

## What is this?

**GrocerClaw** is a private, local-first **domestic agent** for groceries and
household life: receipts, pantry inventory and expiry dates, shopping lists,
multi-store prices, budgets/goals, weekly digests, flyers, recipes, voice notes
and a small mobile PWA. It is built as an **OpenClaw** agent with 9 modular
skills + Telegram, and it runs its CLI/agent **inside the NVIDIA OpenShell
sandbox** (North Pole Security) with a minimal network policy.

Everything is a deterministic JSON CLI over a single local SQLite database
(pure Python stdlib), operated through OpenClaw skills from Telegram. **By
default there is zero cloud**: the LLM is any local OpenAI-compatible endpoint
(vLLM, llama.cpp, Ollama). If you do not have a GPU, you can stay on CPU with
a 1–4B model, use no LLM at all (heuristic receipt parser), or opt in to an
OpenAI-compatible **subscription endpoint** with a Bearer key
(`GROCERCLAW_LLM_API_KEY`).

**Privacy by design**: data stays on your machine, there is no telemetry, and
anything that writes to expenses, inventory or prices goes through the CLI or
the agent with **confirm-before-write** (the web PWA can only read + edit the
cart). Backups are plain SQLite files you own.

## Bilingual assistant (ES/EN) · Asistente bilingüe

The assistant works in **Spanish and English**: every prompt (persona
[`deploy/SOUL.md`](deploy/SOUL.md), [`deploy/AGENTS.md`](deploy/AGENTS.md),
the 9 [`skills/*/SKILL.md`](skills/) and every LLM prompt in
`grocerclaw/services/`) is written in **English**, while the runtime replies
in the **user's language** (Spanish or English), matching the incoming
message and never mixing languages in one reply. Data keys, product names,
brand names, store names and user-provided strings are **never translated**:
the same mock receipt extracted in an ES and an EN context produces a
**byte-identical JSON**.

- `GROCERCLAW_LANG=es|en` selects the language for prose-generating commands
  (`report ask`, `recipes suggest`, `flyer add`, `digest morning`);
  `report ask` also detects the question language automatically.
- `GROCERCLAW_ASR_LANG=es|en|auto` (voice notes) is exported to your pluggable
  `GROCERCLAW_ASR_CMD` (e.g. `whisper-cli -l "$GROCERCLAW_ASR_LANG"`) and to
  the audio-capable LLM prompt; number words in both languages are understood
  (`dos kilos` / `two kilos`, `medio kilo` / `half a kilo`).
- **Automated prompt gate:** `python3 deploy/audit_prompts.py --check` → 0
  non-English prompts, 100% prompt coverage (`diff=0`), see
  [`docs/auditoria_prompts.md`](docs/auditoria_prompts.md); paired ES/EN golden
  evals in [`evals/golden_bilingual/`](evals/golden_bilingual/).

## 60-second quickstart

**This is all you need:**

```bash
git clone https://github.com/jasonjimnz/grocerclaw-openclaw.git
cd grocerclaw-openclaw
./quickstart.sh
```

`quickstart.sh` runs `./install.sh` → `init --demo` (only if the demo DB does
not exist yet) → `doctor --json` → `suggest plan` → `digest morning` in one
command and prints a concise summary:

```text
Listo en 0.6s: verdict=needs_setup · DB demo recién sembrada en ~/.grocerclaw/data/grocerclaw.db
LLM: LLM sin configurar (export GROCERCLAW_LLM_URL=...) → fallback heurístico para OCR
Plan de compra: 5 items ~6,80 € → leche, pan, yogur, tomate, gel
Digest: 6 caducan pronto · stock bajo 4 avisos · secciones: expiring, week, low_stock, smart_plan
```

- Run `./quickstart.sh` again: idempotent (existing DB is **not** touched).
  `./quickstart.sh --dry-run` previews with no side effects.
- Already installed? `grocerclaw demo` runs `init --demo` + `doctor` +
  `suggest plan` + `digest` in one JSON call (`--force` re-seeds).
- Full setup options (Docker, LAN LLM, Telegram, OpenShell):
  [Installation & Deployment Docs](docs/getting-started/installation.md).

## Feature table (CLI + OpenClaw skills)

All commands are deterministic JSON over one local SQLite DB. Writes that
change purchases, expenses or inventory follow **confirm-before-write** in the
agent skills.

| Area | Commands | What it does |
|---|---|---|
| **Expenses, goals, alerts & digest** | `expense add/summary/list`, `goal set/status/forecast/projection/remove`, `alerts`, `digest morning`, `import csv/undo`, `category set/unset/list`, `settings get/set/list` | Manual expenses (with optional family attribution `--by`), monthly/weekly/daily budgets, projections, price/expiry/low-stock alerts, morning digest, local bank CSV import + undo, auto-categorization and category tree. |
| **Shopping & multi-store planning** | `cart add/list/plan/clear`, `trip finish/create/list/show/plan`, `suggest plan/insights/caducidad/compras` | Smart shopping list (expiry, low stock, purchase frequency, cheapest store), manual `--visit-order` or subtotal-descending multi-store plan, **no GPS/tracking** (`trip plan` is read-only), recurring-purchase and threshold insights. |
| **Inventory & expiry calendar** | `inv list/adjust/threshold/ical` | Pantry/household stock with units, per-product thresholds, expiring-soon suggestions, valid `.ics` export (`inv ical --days 14 --out expiries.ics`). |
| **Receipts (photo → purchase)** | `receipt ocr/extract/apply/batch/undo/list/show` | Vision-first LLM extraction with automatic Tesseract OCR + heuristic fallback, itemized expenses/categories/auto-prices, one-step `receipt batch` preview → `--apply`, audit/undo. |
| **Reports & insights** | `report month/week/anomalies/cost/ask`, `goal projection`, `goal forecast`, `price compare --best-value`, `price watch add/list/remove` | Monthly/weekly reports with categories/stores/top items, category anomalies, LLM cost/tokens meter + informative cap, guarded read-only natural-language SQL (`report ask`), price alerts and best-value per canonical unit. |
| **Stores & prices** | `stores list/add/update/remove`, `price set/list/history/compare`, `price watch ...` | Store catalogue, reference prices per unit/package, price history, unit-normalized comparisons (`€/kg`, `€/l`, `€/ud`) and price-change/watch alerts. |
| **Flyers (folletos)** | `flyer add/list/show/use/remove/restore` | Scan a flyer photo/PDF (or manual entry) into promo products with validity dates; active promos appear in plans/digest **with the availability-not-verified note**; no invented items. |
| **Recipes** | `recipes suggest`, `recipe add/list`, `recipes missing` | Suggest recipes from inventory + expiries via local LLM (`no_llm` returns the expiring list, never invented recipes); check missing ingredients and optionally add them to the cart only on explicit confirmation. |
| **Voice notes** | `voice apply --text`, `voice note <ogg\|mp3\|wav>` | Telegram voice note → transcription → purchase preview/apply. Pluggable ASR: gateway text, `GROCERCLAW_ASR_CMD` (whisper.cpp / faster-whisper), or audio-capable LLM; otherwise `no_asr` instructions — never invents a transcript. |
| **Family mode** | `family add/list/remove/snippet`, `settings set owner_chat_id ...`, `expense add --by`, `report ... --by` | Multi-chat allowlist via settings + `~/.grocerclaw/grocerclaw-family.snippet.json` (real allowlist stays in OpenClaw config; owner cannot remove itself); optional per-member expense attribution metadata. One agent, one DB. |
| **Mini App / PWA** | `web [--port 8090] [--host 127.0.0.1] [--db PATH]` | Stdlib HTTP server + vanilla JS PWA: read-only JSON APIs for summary/inventory/cart/plan/flyers/health; the only web writes are `POST /api/cart/add` and `POST /api/cart/clear` (cart table only). LAN requires `GROCERCLAW_WEB_TOKEN`. |
| **Diagnostics & backup** | `llm test [--sample]`, `doctor`, `demo`, `backup`, `export --format csv\|json`, `init --demo`, `digest morning --chart` | Endpoint/model/key diagnostics (key always masked), install doctor, one-call demo, SQLite backup/export (CSV/JSON + manifest), optional PIL weekly chart. |
| **Household, not just food** | `category set ... --category hogar`, `inv adjust/threshold` | Non-food categories (cleaning, paper, bulbs…) with per-product stock thresholds; low-stock/restock suggestions and digest cover the whole home. |

**Quick reference:** see the full [CLI Reference](docs/features/cli-reference.md) and [9 OpenClaw Skills](docs/features/skills.md).

## Security & NVIDIA OpenShell (North Pole Security)

- **OpenShell sandbox:** the full agent + CLI + skills + portable Tesseract
  OCR run inside the NVIDIA NemoClaw/OpenShell sandbox with Linux Landlock
  filesystem confinement and a minimal OPA Layer-7 network policy allowing
  **only** the configured inference endpoint. Out-of-policy egress (including
  `telemetry.openclaw.ai:443`, `example.com:443`, and unlisted local ports)
  and unauthorized filesystem writes (`/etc/pwned`) are denied and audited in
  OCSF logs.
  - Documentation: [`docs/security/openshell.md`](docs/security/openshell.md)
  - Sanitized evidence: [`policy.yaml`](docs/evidence/openshell/policy.yaml),
    [`denials.txt`](docs/evidence/openshell/denials.txt),
    [`ocsf_audit.log`](docs/evidence/openshell/ocsf_audit.log)
- **Verification & automated gates:** **640+ unit & integration tests**
  (`pytest -q`, including public hygiene & secret-leak guards),
  **260+ local CLI verification checks** (`bash verify.sh`),
  **100% English prompt audit gate** (`deploy/audit_prompts.py --check`),
  and **strict MkDocs build** (`mkdocs build --strict`) in GitHub Actions CI.
- **Secrets & privacy:** zero API keys, tokens, personal receipts, or private
  LAN IPs in the repository; `.env` is gitignored and Bearer keys are always
  masked. See [`SECURITY.md`](SECURITY.md).
- **Write safety:** `confirm-before-write` in agent skills; reversible
  `receipt undo`, `import undo`, `cart clear --undo`, `stores/goal/flyer
  --undo` backed by `action_log`; restricted PWA writes (cart only, token
  mandatory off-loopback); read-only SQL guard for `report ask`.

## Multi-tienda sin seguimiento · Multi-store planning without tracking

Plan which store gets each product and in which order, without leaving the
cart/plan:

```bash
~/.grocerclaw/runtime/bin/grocerclaw cart plan --visit-order Lidl,Mercadona,Alcampo --on 2026-12-19
~/.grocerclaw/runtime/bin/grocerclaw cart plan --on 2026-12-19        # no --visit-order: subtotal descending
~/.grocerclaw/runtime/bin/grocerclaw trip plan --visit-order Lidl,Mercadona,Alcampo --on 2026-12-19
```

- `cart plan --visit-order ...`: per-store subtotals **in the manual order**,
  `items_count`, global total, and active `flyer_deals` per store (with the
  not-verified availability note). Without `--visit-order`, stores are ordered
  by **subtotal descendente** (`order_source: "subtotal"`; manual →
  `order_source: "manual"`).
- `trip plan`: read-only multi-store visit plan →
  `{stores: [{store, items, subtotal, visit_no}], total, order_source}`; it
  does not create trips or empty the cart (record the real purchase with
  `trip create --from cart --plan` after confirming).
- **What it does NOT do:** sin GPS, sin geolocalización, sin tracking de
  visitas reales; **sin coordenadas ni direcciones, sin estimación de
  tiempo/distancia/rutas**.

## Modo familia · Family mode (allowlist multi-chat, una sola DB)

1. Set the owner (`owner_chat_id`):
   ```bash
   ~/.grocerclaw/runtime/bin/grocerclaw settings set owner_chat_id <your_chat_id>
   ```
2. Add members (stored in `settings.family_members`; regenerates only
   `~/.grocerclaw/grocerclaw-family.snippet.json` with
   `{"allowlist": [owner + members]}`; the CLI **never touches**
   `~/.openclaw/openclaw.json`):
   ```bash
   ~/.grocerclaw/runtime/bin/grocerclaw family add <chat_id> --name "Ana"
   ~/.grocerclaw/runtime/bin/grocerclaw family list
   ~/.grocerclaw/runtime/bin/grocerclaw family snippet --show
   ~/.grocerclaw/runtime/bin/grocerclaw family remove <chat_id>
   ```
3. Merge the snippet `allowlist` into your OpenClaw Telegram config.

**Honest limit:** **un solo agente, una sola DB**. Writes still follow
**confirm-before-write**; optional `expense add --by <member>` and
`report month --by <member>` store attribution metadata (not permissions).

## Mini App / PWA · Inventory and cart from your phone

```bash
# Local only (no token, default 127.0.0.1:8090)
~/.grocerclaw/runtime/bin/grocerclaw web --port 8090 --db ~/.grocerclaw/runtime/data/grocerclaw.db

# On your phone over LAN: --host 0.0.0.0 + token is MANDATORY
export GROCERCLAW_WEB_TOKEN="$(openssl rand -hex 24)"   # never commit the token
~/.grocerclaw/runtime/bin/grocerclaw web --host 0.0.0.0 --port 8090 --db ~/.grocerclaw/runtime/data/grocerclaw.db
# Open on phone: http://<your-machine-IP>:8090/?token=<GROCERCLAW_WEB_TOKEN>
```

- **Security:** `--host 0.0.0.0` refuses to start without
  `GROCERCLAW_WEB_TOKEN` (accepted via `?token=` or `X-Web-Token`; missing or
  wrong token returns `401`).
- **Views:** **SUMMARY**, **INVENTORY**, **CART** (with *"Pedir al agente"*
  Telegram prompt generator), **FLYERS** (with *availability not verified /
  no verificada* note).
- **Read-only JSON API:** `GET /api/summary`, `/api/inventory`, `/api/cart`,
  `/api/plan`, `/api/flyers`, `/api/health`.
- **Cart-only writes:** `POST /api/cart/add` and `POST /api/cart/clear`
  (restricted exclusively to the `cart` table; expenses, inventory, prices and
  receipts stay behind **confirm-before-write** in the agent/CLI).
- **PWA:** `manifest.json` + `sw.js` (caches static assets; network-first for
  `/api/*`, never caches data).

## Single-machine setup & household quickstart

```bash
./install.sh --dry-run
./install.sh
./install.sh --with-ocr       # optional: install tesseract-ocr
export GROCERCLAW_LLM_URL=http://127.0.0.1:8000/v1
~/.grocerclaw/runtime/bin/grocerclaw init --demo
~/.grocerclaw/runtime/bin/grocerclaw doctor

# Casa, no solo comida: categorías no-alimentación + umbrales de stock
~/.grocerclaw/runtime/bin/grocerclaw category set "papel de cocina" --category hogar
~/.grocerclaw/runtime/bin/grocerclaw category set "detergente" --category hogar
~/.grocerclaw/runtime/bin/grocerclaw category set "bombilla" --category hogar
~/.grocerclaw/runtime/bin/grocerclaw inv adjust "papel de cocina" 2 --unit ud
~/.grocerclaw/runtime/bin/grocerclaw inv threshold "papel de cocina" 1
~/.grocerclaw/runtime/bin/grocerclaw inv threshold "detergente" 2
~/.grocerclaw/runtime/bin/grocerclaw inv threshold "bombilla" 1
~/.grocerclaw/runtime/bin/grocerclaw suggest plan --on 2026-12-19  # low_stock/restock hogar
```

See [Quickstart & LLM Presets](docs/getting-started/quickstart.md),
[Installation & Docker Compose](docs/getting-started/installation.md), and
[`docker/README.md`](docker/README.md) for CPU-only (Ollama/llama.cpp),
subscription API, LAN vLLM, Docker, and OpenShell sandbox instructions.

## Challenge & Demo Media

Built for the [OpenClaw Challenge — Round 2](https://dev.to/challenges/openclaw-2026-12-16)
(track **All I Want for Clawmas** + sponsor track **North Pole Security** with
NVIDIA OpenShell):

- **Dev.to submission post:** [GrocerClaw: I Turned My Paper Receipts Into a 100% Local Groceries Agent—Locked Inside NVIDIA OpenShell](https://dev.to/jasonjimnz/grocerclaw-i-turned-my-paper-receipts-into-a-100-local-groceries-agent-locked-inside-nvidia-5ea9)
- **60-second English trailer:** [Watch on YouTube](https://youtu.be/U-_PBsKrUZs) · Local copy: [`assets/trailer/grocerclaw-trailer-60s-en.mp4`](assets/trailer/grocerclaw-trailer-60s-en.mp4) ([`.srt`](assets/trailer/grocerclaw-trailer-60s-en.srt) / [`.vtt`](assets/trailer/grocerclaw-trailer-60s-en.vtt))
- **Terminal demo recording:** [`deploy/assets/demo/demo-terminal-grocerclaw.mp4`](deploy/assets/demo/demo-terminal-grocerclaw.mp4)
- **ClawHub skills bundle:** [`skills/`](skills/) and [`dist/clawhub/README.md`](dist/clawhub/README.md)

## Contributing & License

- Contributions welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md).
- **License:** MIT — see [`LICENSE`](LICENSE). Copyright (c) 2026 Jason Jiménez Cruz.

## Español (resumen)

**GrocerClaw** es un agente doméstico OpenClaw 100 % local para la compra y el
hogar: recibos (visión-primero / OCR + LLM local con fallback heurístico),
inventario y caducidades, lista inteligente y multi-tienda (sin GPS ni
tracking), precios normalizados por tienda, presupuestos y proyecciones,
digest matutino, folletos, recetas, notas de voz, modo familia y Mini App/PWA
móvil — operable por Telegram y ejecutable dentro de la sandbox NVIDIA
OpenShell.

- **Documentación completa en Español:** [`docs/es/index.md`](docs/es/index.md) (y [GitHub Pages](https://jasonjimnz.github.io/grocerclaw-openclaw/es/))
- **Inicio rápido (60 s):** `./quickstart.sh`
- **Bilingüe ES/EN:** todos los prompts en inglés (`deploy/audit_prompts.py --check` → 0 prompts no-ingleses), respuestas automáticas en español o inglés sin traducir nombres de productos ni tiendas.
- **Seguridad:** sandbox NVIDIA OpenShell con Landlock + política mínima OPA ([`docs/es/seguridad-openshell.md`](docs/es/seguridad-openshell.md)), *confirm-before-write* y copias SQLite verificadas.
