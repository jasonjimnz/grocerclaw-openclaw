#!/usr/bin/env bash
# sandbox_bootstrap.sh — bootstrap the OpenShell sandbox `grocerclaw`.
#
# Makes the sandbox self-contained without expanding its network policy or
# touching the host gateway:
#   - portable tesseract (spa+eng+osd) + PIL in /sandbox/vendor/tesseract
#     (inside the sandbox /usr is read-only and general egress is denied).
#   - GrocerClaw runtime (~/.grocerclaw/runtime on host) + wrapper + local
#     node->vLLM loopback proxy in /sandbox/grocerclaw-runtime.
#   - READ-ONLY copy of the SQLite database (sqlite3 backup ro; never modifies
#     the host DB) in /sandbox/grocerclaw-runtime/data/grocerclaw.db.
#   - all 9 skills from skills/*/SKILL.md in /sandbox/.openclaw/workspace/skills.
#
# Idempotent. Runs locally by default; set GROCERCLAW_REMOTE=user@host to run
# over SSH against a remote sandbox host.
#   ./deploy/sandbox_bootstrap.sh
#   GROCERCLAW_REMOTE=user@sandbox-host ./deploy/sandbox_bootstrap.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE="${GROCERCLAW_REMOTE:-}"
SSH_OPTS=(-o ConnectTimeout=10 -o BatchMode=yes)
REMOTE_STAGE="/tmp/grocerclaw-sandbox-bootstrap"
SKILLS=(stores inventory shopping receipts expenses reports flyers recipes voice)

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/skills"
for sk in "${SKILLS[@]}"; do
  src="$ROOT/skills/$sk/SKILL.md"
  [ -f "$src" ] || { echo "MISSING skill: $src" >&2; exit 1; }
  mkdir -p "$STAGE/skills/$sk"
  cp "$src" "$STAGE/skills/$sk/SKILL.md"
done
cp "$ROOT/deploy/sandbox/wrapper-grocerclaw" "$STAGE/wrapper-grocerclaw"
cp "$ROOT/deploy/sandbox/vllm-proxy.mjs" "$STAGE/vllm-proxy.mjs"
cp "$ROOT/deploy/sandbox/bootstrap_remote.sh" "$STAGE/bootstrap_remote.sh"

if [ -n "$REMOTE" ]; then
  echo "== GrocerClaw sandbox bootstrap -> $REMOTE (OpenShell sandbox 'grocerclaw')"
  ssh "${SSH_OPTS[@]}" "$REMOTE" "rm -rf '$REMOTE_STAGE' && mkdir -p '$REMOTE_STAGE'"
  rsync -az -e "ssh ${SSH_OPTS[*]}" "$STAGE/" "$REMOTE:$REMOTE_STAGE/"
  ssh "${SSH_OPTS[@]}" "$REMOTE" "bash '$REMOTE_STAGE/bootstrap_remote.sh' '$REMOTE_STAGE'"
else
  echo "== GrocerClaw sandbox bootstrap -> local host (OpenShell sandbox 'grocerclaw')"
  bash "$STAGE/bootstrap_remote.sh" "$STAGE"
fi
echo "OK sandbox bootstrap completed"
