# GrocerClaw

**Your private, local-first OpenClaw agent for groceries & household life.**

![GrocerClaw Cover](assets/cover.png)

[Get Started in 60s](getting-started/quickstart.md){ .md-button .md-button--primary }
[System Architecture](architecture/index.md){ .md-button }
[OpenShell Security](security/openshell.md){ .md-button }
[Leer en Español](es/index.md){ .md-button }

---

## Why GrocerClaw?

GrocerClaw turns a single local SQLite database and a deterministic Python JSON CLI into a full-featured **OpenClaw** household assistant accessible from Telegram and a lightweight mobile PWA — with **zero cloud dependencies by default**, **confirm-before-write** safety, and **NVIDIA OpenShell** sandbox isolation.

<div class="grid cards" markdown>

-   :material-shield-lock:{ .lg .middle } **Private & Local-First**

    ---

    Your receipts, spending, pantry inventory, and family lists live in one local SQLite database you own. Zero telemetry, zero GPS tracking, zero mandatory cloud APIs.

-   :material-code-json:{ .lg .middle } **Deterministic JSON CLI + 9 Skills**

    ---

    Every domain operation runs through a pure-stdlib Python CLI returning strict JSON, orchestrated by 9 modular OpenClaw skills (`skills/*/SKILL.md`) packaged for ClawHub.

-   :material-translate:{ .lg .middle } **Bilingual ES/EN by Design**

    ---

    All system prompts and skills are authored in English; the runtime automatically replies in the user's language (Spanish or English) without ever translating product, brand, or store names.

-   :material-security:{ .lg .middle } **OpenShell Sandbox (North Pole Security)**

    ---

    Runs inside NVIDIA OpenShell with Landlock filesystem confinement and OPA Layer-7 network policies allowing **only** the configured inference endpoint — all other egress is denied and audited in OCSF logs.

-   :material-receipt-text-check:{ .lg .middle } **Vision-First Receipts, Flyers & Voice**

    ---

    Handles receipt photos (vision-first LLM with automatic Tesseract OCR + heuristic fallback), supermarket flyers (photo/PDF/manual), bank statement CSVs, and Telegram voice notes with pluggable ASR.

-   :material-cellphone-link:{ .lg .middle } **Mobile PWA & Family Mode**

    ---

    Includes a zero-framework vanilla JS Progressive Web App (read-only views + cart-only writes + mandatory LAN token auth) and multi-chat family allowlists over one shared DB.

</div>

---

## 60-Second Quickstart

```bash
git clone https://github.com/jasonjimnz/grocerclaw-openclaw.git
cd grocerclaw-openclaw
./quickstart.sh
```

No GPU or LLM is required to try GrocerClaw: `./quickstart.sh` installs the runtime to `~/.grocerclaw/runtime`, seeds a deterministic demo database, runs `grocerclaw doctor`, and previews your first smart shopping plan and morning digest in under a second.

---

## Capabilities at a Glance

| Domain | Highlights |
|---|---|
| **Expenses, Goals & Alerts** | Manual & itemized expenses, daily/weekly/monthly budgets, 7-day pace forecasts, end-of-month projections, spending anomalies, local bank CSV import + undo, hierarchical auto-categorization. |
| **Smart & Multi-Store Shopping** | Expiry + low-stock + purchase-frequency smart plans, multi-store visit ordering (`--visit-order` or subtotal descending, zero GPS/tracking), unit-price comparisons (`€/kg`, `€/l`, `€/ud`), price watches. |
| **Pantry & Household Stock** | Food & non-food household categories (`hogar`, `higiene`, etc.), per-product alert thresholds (`0` = muted), deterministic expiry suggestions, `.ics` calendar export (`inv ical`). |
| **Receipts, Flyers & Voice** | Vision-first or Tesseract OCR receipt extraction with `json_schema` + heuristic fallback, one-step `receipt batch` preview/apply/undo, flyer scanning with availability disclaimer, pluggable ASR voice notes. |
| **Reports & Natural-Language SQL** | Monthly/weekly spending reports, LLM token/cost metering with informative cap, guarded read-only `report ask` SQL engine (authorizer + table whitelist + row cap + timeout). |
| **Recipes, PWA & Family** | Expiry-prioritized recipe suggestions normalized strictly against real pantry stock, read-only mobile PWA with cart writes, multi-chat family allowlist snippet + optional `--by` attribution. |

---

## OpenClaw Challenge — Round 2

GrocerClaw was built for the [OpenClaw Challenge — Round 2](https://dev.to/challenges/openclaw-2026-12-16) under track **All I Want for Clawmas** and the sponsor track **North Pole Security** (NVIDIA OpenShell).

- **Dev.to article:** [GrocerClaw: I Turned My Paper Receipts Into a 100% Local Groceries Agent—Locked Inside NVIDIA OpenShell](https://dev.to/jasonjimnz/grocerclaw-i-turned-my-paper-receipts-into-a-100-local-groceries-agent-locked-inside-nvidia-5ea9)
- **60-second English trailer:** [Watch on YouTube](https://youtu.be/U-_PBsKrUZs) · [`assets/trailer/grocerclaw-trailer-60s-en.mp4`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/assets/trailer/grocerclaw-trailer-60s-en.mp4) (with `.srt` / `.vtt` subtitles)
- **Terminal demo clip:** [`deploy/assets/demo/demo-terminal-grocerclaw.mp4`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/deploy/assets/demo/demo-terminal-grocerclaw.mp4)
- **Sanitized OpenShell evidence:** [Security & OpenShell Sandbox](security/openshell.md)
