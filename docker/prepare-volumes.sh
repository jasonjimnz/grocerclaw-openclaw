#!/usr/bin/env bash
# Crea los directorios de volúmenes bind del compose con permisos para el
# usuario no-root del contenedor (uid 10001 `grocer`).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
for d in agent-data openclaw-workspace demo-data demo-workspace; do
  mkdir -p "$ROOT/docker/volumes/$d"
  chmod 0777 "$ROOT/docker/volumes/$d"
done
echo "Volúmenes listos en $ROOT/docker/volumes (chmod 0777; uid 10001)"
