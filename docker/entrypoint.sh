#!/usr/bin/env bash
# Entrypoint flexible de la imagen del agente (T45):
#   docker compose run --rm agent grocerclaw doctor --json
#   docker compose run --rm agent grocerclaw init --demo
#   docker compose run --rm agent openclaw gateway
#   docker compose run --rm agent            -> grocerclaw doctor --json
set -euo pipefail
/usr/local/bin/grocerclaw-seed || true
if [ "$#" -eq 0 ]; then
  set -- grocerclaw doctor --json
fi
exec "$@"
