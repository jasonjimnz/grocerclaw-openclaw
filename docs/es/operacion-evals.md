# Evals, Auditoría de Prompts, Higiene y Backups

## 1. Suite de tests y verificación local

```bash
# Tests unitarios y de integración (sin red, 100 % deterministas)
python3 -m pytest -q

# Verificación end-to-end del esquema SQLite, CLI JSON y escaneo de secretos
bash verify.sh
```

---

## 2. Auditoría automática de prompts

El script `deploy/audit_prompts.py` audita el 100 % de los prompts del repositorio (`deploy/SOUL.md`, `deploy/AGENTS.md`, las 9 `skills/*/SKILL.md` y cada prompt LLM en `grocerclaw/**/*.py`):

```bash
# Comprueba cobertura 100 % (diff=0) y 0 prompts fuera de inglés:
python3 deploy/audit_prompts.py --check

# Regenera el informe de auditoría:
python3 deploy/audit_prompts.py --write docs/auditoria_prompts.md
```

Consulta el [informe autogenerado de auditoría de prompts](../auditoria_prompts.md).

---

## 3. Golden evals y evals bilingües ES/EN (`evals/`)

- **`evals/golden/` (12 casos de dominio):** Presupuestos, informes mensuales, caducidades, inventario, tiendas, precios, alertas, digest, extracción de recibos y escritura con limpieza reversible.
- **`evals/golden_bilingual/` (12 casos emparejados ES/EN):** Verifica que consultas equivalentes en español e inglés invocan `exec`, devuelven exactamente las mismas cifras de negocio y responden únicamente en el idioma del usuario sin mezclar idiomas.

```bash
# Ejecución local contra tu workspace OpenClaw:
python3 evals/run.py --bilingual --min-pass 12

# O contra un host OpenClaw remoto vía SSH:
GROCERCLAW_REMOTE=user@openclaw-host python3 evals/run.py --bilingual
```

El runner captura un snapshot del estado de negocio antes y después de la suite y falla si algún caso modifica la base de datos.

---

## 4. Higiene de sesiones OpenClaw

Para evitar que la sesión directa principal (`agent:main:main`) acumule miles de eventos y dispare auto-compactions lentas:

```bash
# Compactar el historial sin llamada LLM
openclaw sessions compact "agent:main:main" --max-lines 200 --json

# Configurar reset diario a las 04:00 con 12 h de inactividad
openclaw config set session.resetByType.direct \
  '{"mode":"daily","atHour":4,"idleMinutes":720}' --strict-json
openclaw config validate
```

---

## 5. Copias de seguridad y restauración

```bash
# Backup binario verificado (VACUUM INTO + PRAGMA integrity_check + conteo de filas)
~/.grocerclaw/runtime/bin/grocerclaw backup --out ~/grocerclaw-backup.db

# Exportación portable CSV o JSON (un fichero por tabla + manifiesto con SHA-256)
~/.grocerclaw/runtime/bin/grocerclaw export --format json --out ./export-json
~/.grocerclaw/runtime/bin/grocerclaw export --format csv --out ./export-csv

# Backups nocturnos automáticos (timer systemd 03:15, rotación 14 días)
./install.sh --systemd
```

**Restauración en una línea** (con el gateway OpenClaw detenido):

```bash
cp ~/.grocerclaw/runtime/backups/grocerclaw-AAAAMMDD-HHMMSS.db \
   ~/.grocerclaw/runtime/data/grocerclaw.db
```
