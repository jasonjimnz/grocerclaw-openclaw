# ClawHub publishing guide (manual)

These 9 GrocerClaw skills are ready to publish on **ClawHub**
(clawhub.ai). Nothing is published automatically: the repository owner
runs the steps below manually after the GitHub repository is public.

- Bundle: each skill is `skills/<name>/` (`SKILL.md` + `recipes` assets).
  All skills are small (<50 MB total; <10 MB per file).
- Frontmatter: `name` == folder, short EN `description`, `version: 1.0.0`,
  `metadata.openclaw` with `requires.bins: [grocerclaw]`, `emoji`,
  `homepage`, and `envVars` only where the body references them.
- Published ClawHub skills are **MIT-0**; do not add a contradicting LICENSE
  inside a skill folder.
- Security scans are automatic: `requires.bins` / `envVars` match what the
  body actually uses (`grocerclaw` on PATH; no lab paths, IPs or tokens).

## Prerequisites

```bash
npm i -g clawhub
clawhub login        # GitHub device flow (or clawhub login --token <token>)
clawhub whoami
```

## Maintained workflow (`deploy/clawhub_skills.sh`)

Use [`deploy/clawhub_skills.sh`](../../deploy/clawhub_skills.sh) to keep all 9
skills, `dist/clawhub/manifest.json`, GitHub source provenance, and ClawHub
releases in sync:

```bash
# 1. Validate manifest <-> frontmatter, prompt audit gate, and ClawHub login
./deploy/clawhub_skills.sh check

# 2. Preview publishing all 9 skills (or a single skill) with GitHub provenance
./deploy/clawhub_skills.sh dry-run
./deploy/clawhub_skills.sh dry-run --skill receipts

# 3. Bump semver atomically in SKILL.md + dist/clawhub/manifest.json
./deploy/clawhub_skills.sh bump 1.0.1 --skill receipts

# 4. Publish updated skill(s) after committing to main
./deploy/clawhub_skills.sh publish --skill receipts --changelog "Improve vision-first receipt guidance"

# 5. Or bulk-sync any modified skills automatically
./deploy/clawhub_skills.sh sync --dry-run
./deploy/clawhub_skills.sh sync --bump patch --changelog "Routine skill updates"
```

## Option A — Direct CLI publish (individual commands)

Run from the repository root. First publish is `1.0.0`; `--dry-run` is
available on `clawhub skill publish` if you want a preview. Categories and
topics below are suggestions (max 3 categories, max 5 topics, <=48 chars
each); adjust if desired, but keep `--version 1.0.0` for the first publish.

| Folder | ClawHub Slug | Categories | Topics |
|---|---|---|---|
| `skills/expenses` | `grocerclaw-expenses` | `finance,productivity` | `groceries,budgeting,alerts,digest` |
| `skills/inventory` | `grocerclaw-inventory` | `productivity,lifestyle` | `stock,expiry,fridge` |
| `skills/receipts` | `grocerclaw-receipts` | `finance` | `ocr,budget,household` |
| `skills/reports` | `grocerclaw-reports` | `finance,productivity` | `insights,forecasts,price-alerts` |
| `skills/shopping` | `grocerclaw-shopping` | `finance,lifestyle` | `groceries,multi-store,price-comparison` |
| `skills/stores` | `grocerclaw-stores` | `finance` | `stores,prices,planning` |
| `skills/flyers` | `grocerclaw-flyers` | `lifestyle,finance` | `flyers,ocr,deals` |
| `skills/recipes` | `grocerclaw-recipes` | `lifestyle` | `recipes,meal` |
| `skills/voice` | `grocerclaw-voice` | `communication,lifestyle` | `voice,telephony` |

Publish all 9 skills in one command (reads slugs, display names, versions,
categories, topics, and GitHub commit provenance from
`dist/clawhub/manifest.json`):

```bash
./deploy/clawhub_skills.sh publish --changelog "Initial unified GrocerClaw 1.0.0 release"
```

Notes:
- `clawhub whoami` must show the intended GitHub account before publishing.
- Do not put tokens/API keys in skill files or publish logs.
- The `clawhub` CLI may prompt for metadata; the values in
  `dist/clawhub/manifest.json` match the normalized `SKILL.md` frontmatter.

## Option B — import from GitHub (after the repo is public)

1. Make `https://github.com/jasonjimnz/grocerclaw-openclaw` public
   (manual, see `SUBMISSION.md`).
2. In the ClawHub portal choose **Import from GitHub** and select the repo.
   ClawHub detects `skills/*/SKILL.md` (9 skills).
3. Review the scan results and publish each skill (`version 1.0.0`).
   If the repo is still private, GitHub import cannot read the skills; use
   Option A from a local clone instead.

## Metadata manifest

`dist/clawhub/manifest.json` is a JSON array of the 9 entries:
`{slug, name, categories, topics, version, description}` — `description` is
identical to the `SKILL.md` frontmatter. Keep both in sync if you edit a
skill later (bump version on subsequent publishes).

## Verification before publishing

```bash
# from the repo root: no personal paths, private IPs, or keys in skills
grep -RInE '/home/[a-z]|192\.168|sk-[A-Za-z0-9]{8}' skills/   # expect 0 hits
# frontmatter YAML parses; name == folder; description <=100 chars
python3 - <<'PY'
import yaml, pathlib
for p in sorted(pathlib.Path('skills').glob('*/SKILL.md')):
    t = p.read_text(); fm = yaml.safe_load(t.split('---', 2)[1])
    assert fm['name'] == p.parent.name and fm['version'] == '1.0.0'
    assert len(fm['description']) <= 100
    assert 'grocerclaw' in fm['metadata']['openclaw']['requires']['bins']
    print(p.parent.name, 'OK')
PY
```

Do **not** publish automatically from CI; the repository owner performs the
manual publish after verifying the public repository.
