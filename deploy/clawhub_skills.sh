#!/usr/bin/env bash
# clawhub_skills.sh — Maintain, validate, version-bump, sync, and publish
# GrocerClaw's 9 OpenClaw skills on ClawHub using dist/clawhub/manifest.json.
#
# Usage:
#   ./deploy/clawhub_skills.sh check
#   ./deploy/clawhub_skills.sh dry-run [--skill <slug>] [--owner <handle>] [--changelog "..."]
#   ./deploy/clawhub_skills.sh publish [--skill <slug>] [--owner <handle>] [--version X.Y.Z] [--changelog "..."] [--allow-dirty]
#   ./deploy/clawhub_skills.sh sync    [--dry-run] [--bump patch|minor|major] [--owner <handle>] [--changelog "..."]
#   ./deploy/clawhub_skills.sh bump    <X.Y.Z> [--skill <slug>]
#   ./deploy/clawhub_skills.sh inspect [--skill <slug>]
#
# Env vars (all optional):
#   CLAWHUB_OWNER        Publisher handle (e.g. your GitHub/ClawHub handle)
#   CLAWHUB_SOURCE_REPO  GitHub source repo (default: jasonjimnz/grocerclaw-openclaw)
#   CLAWHUB_SOURCE_REF   Git source ref (default: main)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFEST="$ROOT/dist/clawhub/manifest.json"
PY="${PYTHON:-python3}"
SOURCE_REPO="${CLAWHUB_SOURCE_REPO:-jasonjimnz/grocerclaw-openclaw}"
SOURCE_REF="${CLAWHUB_SOURCE_REF:-main}"
OWNER="${CLAWHUB_OWNER:-}"

usage() {
  sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
}

require_clawhub() {
  if ! command -v clawhub >/dev/null 2>&1; then
    echo "ERROR: 'clawhub' CLI not found on PATH." >&2
    echo "Install it with: npm install -g clawhub" >&2
    exit 1
  fi
}

require_auth() {
  require_clawhub
  if ! clawhub whoami >/dev/null 2>&1; then
    echo "ERROR: Not logged in to ClawHub." >&2
    echo "Run: clawhub login" >&2
    exit 1
  fi
}

check_skills() {
  echo "== 1/3 Checking manifest <-> SKILL.md frontmatter =="
  "$PY" - "$ROOT" "$MANIFEST" <<'PY'
import json, pathlib, re, sys

root = pathlib.Path(sys.argv[1])
manifest = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
assert len(manifest) == 9, f"Expected 9 skills in manifest, got {len(manifest)}"

for entry in manifest:
    slug = entry["slug"]
    skill_path = root / "skills" / slug / "SKILL.md"
    assert skill_path.is_file(), f"Missing {skill_path}"
    text = skill_path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{slug}: missing YAML frontmatter"
    front = text.split("---", 2)[1]
    assert re.search(rf"^name:\s*{re.escape(entry['name'])}\s*$", front, re.M), f"{slug}: name mismatch"
    assert re.search(rf"^version:\s*{re.escape(entry['version'])}\s*$", front, re.M), f"{slug}: version mismatch (manifest={entry['version']})"
    assert entry["description"] in front, f"{slug}: description mismatch"
    assert len(entry["description"]) <= 100, f"{slug}: description > 100 chars"
    assert not re.search(r"/home/[a-z]|192\.168\.|sk-[A-Za-z0-9]{12,}", text), f"{slug}: private path/IP/secret found"
    print(f"  OK   {slug} (v{entry['version']}) — {len(entry['categories'])} categories, {len(entry['topics'])} topics")
PY

  echo "== 2/3 Running prompt audit gate =="
  "$PY" "$ROOT/deploy/audit_prompts.py" --check

  echo "== 3/3 Checking ClawHub CLI & auth =="
  if command -v clawhub >/dev/null 2>&1; then
    echo "  OK   $(clawhub --cli-version 2>&1 | head -1)"
    if who="$(clawhub whoami 2>&1)"; then
      echo "  OK   logged in: $who"
    else
      echo "  WARN not logged in yet (run: clawhub login)"
    fi
  else
    echo "  WARN clawhub CLI not installed (run: npm install -g clawhub)"
  fi
}

bump_version() {
  local new_ver="${1:-}"
  shift || true
  local only_skill=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --skill) only_skill="${2:?--skill requires a slug}"; shift ;;
      --skill=*) only_skill="${1#--skill=}" ;;
      *) echo "ERROR: unknown option for bump: $1" >&2; exit 2 ;;
    esac
    shift
  done
  if ! [[ "$new_ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "ERROR: version must be semver X.Y.Z (got '$new_ver')" >&2
    exit 2
  fi
  "$PY" - "$ROOT" "$MANIFEST" "$new_ver" "$only_skill" <<'PY'
import json, pathlib, re, sys

root = pathlib.Path(sys.argv[1])
manifest_path = pathlib.Path(sys.argv[2])
new_ver = sys.argv[3]
only_skill = sys.argv[4]

manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
matched = 0
for entry in manifest:
    if only_skill and entry["slug"] != only_skill:
        continue
    matched += 1
    entry["version"] = new_ver
    sk = root / "skills" / entry["slug"] / "SKILL.md"
    txt = sk.read_text(encoding="utf-8")
    updated, n = re.subn(r"^version:\s*[0-9]+\.[0-9]+\.[0-9]+\s*$",
                         f"version: {new_ver}", txt, count=1, flags=re.M)
    assert n == 1, f"{entry['slug']}: could not find version field in frontmatter"
    sk.write_text(updated, encoding="utf-8")
    print(f"  BUMP {entry['slug']} -> {new_ver}")

if matched == 0:
    raise SystemExit(f"ERROR: skill '{only_skill}' not found in manifest")
manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"Updated {matched} skill(s) and dist/clawhub/manifest.json -> {new_ver}")
PY
}

publish_skills() {
  local mode="$1"; shift
  local only_skill="" version_override="" changelog="" allow_dirty=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --skill) only_skill="${2:?--skill requires a slug}"; shift ;;
      --skill=*) only_skill="${1#--skill=}" ;;
      --owner) OWNER="${2:?--owner requires a handle}"; shift ;;
      --owner=*) OWNER="${1#--owner=}" ;;
      --version) version_override="${2:?--version requires X.Y.Z}"; shift ;;
      --version=*) version_override="${1#--version=}" ;;
      --changelog) changelog="${2:?--changelog requires text}"; shift ;;
      --changelog=*) changelog="${1#--changelog=}" ;;
      --allow-dirty) allow_dirty=1 ;;
      *) echo "ERROR: unknown option: $1" >&2; exit 2 ;;
    esac
    shift
  done

  if [ "$mode" = "publish" ]; then
    require_auth
    if [ "$allow_dirty" != 1 ] && [ -n "$(git -C "$ROOT" status --porcelain -- skills/ dist/clawhub/)" ]; then
      echo "ERROR: uncommitted changes in skills/ or dist/clawhub/. Commit first or pass --allow-dirty." >&2
      exit 1
    fi
  else
    require_clawhub
  fi

  local commit_sha=""
  commit_sha="$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || true)"

  check_skills

  local rows
  rows="$("$PY" - "$MANIFEST" "$only_skill" <<'PY'
import json, sys
manifest = json.loads(open(sys.argv[1], encoding="utf-8").read())
only = sys.argv[2]
for e in manifest:
    if only and e["slug"] != only:
        continue
    cats = ",".join(e["categories"])
    topics = ",".join(e["topics"])
    print(f"{e['slug']}\t{e['name']}\t{e['version']}\t{cats}\t{topics}")
PY
)"
  if [ -z "$rows" ]; then
    echo "ERROR: no matching skill found for '$only_skill'" >&2
    exit 1
  fi

  while IFS=$'\t' read -r slug name ver cats topics; do
    local use_ver="${version_override:-$ver}"
    local cmd=(
      clawhub skill publish "$ROOT/skills/$slug"
      --slug "$slug"
      --name "$name"
      --version "$use_ver"
      --categories "$cats"
      --topics "$topics"
      --source-repo "$SOURCE_REPO"
      --source-ref "$SOURCE_REF"
      --source-path "skills/$slug"
    )
    [ -n "$commit_sha" ] && cmd+=(--source-commit "$commit_sha")
    [ -n "$OWNER" ] && cmd+=(--owner "$OWNER")
    [ -n "$changelog" ] && cmd+=(--changelog "$changelog")
    [ "$mode" = "dry-run" ] && cmd+=(--dry-run)

    echo "== [$mode] $slug (v$use_ver) =="
    printf '   %q ' "${cmd[@]}"; echo
    "${cmd[@]}"
  done <<< "$rows"
}

sync_skills() {
  local dry_run=0 bump="patch" changelog=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --dry-run) dry_run=1 ;;
      --bump) bump="${2:?--bump requires patch|minor|major}"; shift ;;
      --bump=*) bump="${1#--bump=}" ;;
      --owner) OWNER="${2:?--owner requires a handle}"; shift ;;
      --owner=*) OWNER="${1#--owner=}" ;;
      --changelog) changelog="${2:?--changelog requires text}"; shift ;;
      --changelog=*) changelog="${1#--changelog=}" ;;
      *) echo "ERROR: unknown option for sync: $1" >&2; exit 2 ;;
    esac
    shift
  done

  require_auth
  check_skills

  local commit_sha=""
  commit_sha="$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || true)"
  local cmd=(
    clawhub sync
    --root "$ROOT/skills"
    --bump "$bump"
    --source-repo "$SOURCE_REPO"
    --source-ref "$SOURCE_REF"
  )
  [ -n "$commit_sha" ] && cmd+=(--source-commit "$commit_sha")
  [ -n "$OWNER" ] && cmd+=(--owner "$OWNER")
  [ -n "$changelog" ] && cmd+=(--changelog "$changelog")
  [ "$dry_run" = 1 ] && cmd+=(--dry-run) || cmd+=(--all)

  printf 'Running: '; printf '%q ' "${cmd[@]}"; echo
  "${cmd[@]}"
}

inspect_skills() {
  local only_skill=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --skill) only_skill="${2:?--skill requires a slug}"; shift ;;
      --skill=*) only_skill="${1#--skill=}" ;;
      *) echo "ERROR: unknown option for inspect: $1" >&2; exit 2 ;;
    esac
    shift
  done
  require_clawhub
  local slugs
  slugs="$("$PY" - "$MANIFEST" "$only_skill" <<'PY'
import json, sys
manifest = json.loads(open(sys.argv[1], encoding="utf-8").read())
only = sys.argv[2]
for e in manifest:
    if not only or e["slug"] == only:
        print(e["slug"])
PY
)"
  for slug in $slugs; do
    echo "== clawhub inspect $slug =="
    clawhub inspect "$slug" || true
  done
}

CMD="${1:-help}"
shift || true
case "$CMD" in
  check)   check_skills ;;
  dry-run) publish_skills dry-run "$@" ;;
  publish) publish_skills publish "$@" ;;
  sync)    sync_skills "$@" ;;
  bump)    bump_version "$@" ;;
  inspect) inspect_skills "$@" ;;
  help|-h|--help) usage ;;
  *) echo "ERROR: unknown command '$CMD'" >&2; usage >&2; exit 2 ;;
esac
