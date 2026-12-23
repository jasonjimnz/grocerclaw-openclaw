#!/usr/bin/env bash
# backup_nightly.sh — nightly SQLite backup with integrity check and rotation.
# Designed for a systemd user timer (grocerclaw-backup.timer, 03:15) or cron:
#   15 3 * * * ~/.grocerclaw/runtime/bin/backup_nightly.sh
# Env vars: GROCERCLAW_RUNTIME, GROCERCLAW_BACKUP_DIR,
#           GROCERCLAW_BACKUP_KEEP_DAYS (default 14).
set -euo pipefail

RUNTIME="${GROCERCLAW_RUNTIME:-$HOME/.grocerclaw/runtime}"
BACKUPS="${GROCERCLAW_BACKUP_DIR:-$RUNTIME/backups}"
KEEP_DAYS="${GROCERCLAW_BACKUP_KEEP_DAYS:-14}"
WRAPPER="$RUNTIME/bin/grocerclaw"

mkdir -p "$BACKUPS"
TS="$(date +%Y%m%d-%H%M%S)"
OUT="$BACKUPS/grocerclaw-$TS.db"
if [ -e "$OUT" ]; then
  OUT="$BACKUPS/grocerclaw-$TS-$$.db"
fi

# Backup consistente (VACUUM INTO) + verificación de counts/integridad en el CLI
RESULT="$("$WRAPPER" backup --out "$OUT")"

# Segunda verificación independiente de integridad (stdlib sqlite3)
python3 - "$OUT" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
try:
    ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
finally:
    conn.close()
if ok != "ok":
    raise SystemExit(f"integrity_check falló: {ok}")
PY

# Rotación: elimina backups de más de KEEP_DAYS días (default 14)
find "$BACKUPS" -maxdepth 1 -type f -name 'grocerclaw-*.db' -mtime +"$KEEP_DAYS" -delete

echo "$RESULT"
