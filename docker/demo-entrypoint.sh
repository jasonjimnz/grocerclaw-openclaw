#!/usr/bin/env bash
# Perfil `demo` (T45): siembra la DB demo determinista y arranca el gateway
# de OpenClaw (para jueces sin GPU: GROCERCLAW_LLM_STRUCTURED=0 + fallback
# heurístico). El CLI sigue disponible con `docker compose run --rm agent ...`.
# Seguridad: gateway en loopback sin auth por defecto; si exportas
# OPENCLAW_GATEWAY_TOKEN se expone en LAN con auth token (para Telegram).
set -euo pipefail
/usr/local/bin/grocerclaw-seed || true
DB="${GROCERCLAW_DB:-/home/grocer/.grocerclaw/data/demo.db}"
mkdir -p "$(dirname "$DB")"
echo "[demo] sembrando DB demo determinista en $DB ..."
grocerclaw init --demo --force >/tmp/grocerclaw-demo-init.json || true
grocerclaw doctor --json || true
echo "[demo] GrocerClaw demo lista. Prueba:"
echo "  docker compose --profile demo exec demo grocerclaw suggest plan"
echo "  docker compose --profile demo exec demo grocerclaw digest morning"
if command -v openclaw >/dev/null 2>&1; then
  SNIPPET=/home/grocer/.openclaw/workspace/grocerclaw-provider.snippet.json
  if [ -f "$SNIPPET" ]; then
    openclaw config patch --file "$SNIPPET" >/dev/null 2>&1 || true
  fi
  if [ -n "${OPENCLAW_GATEWAY_TOKEN:-}" ]; then
    exec openclaw gateway --allow-unconfigured --bind lan --auth token --port 18789 run
  else
    exec openclaw gateway --allow-unconfigured --bind loopback --auth none --port 18789 run
  fi
fi
exec sleep infinity
