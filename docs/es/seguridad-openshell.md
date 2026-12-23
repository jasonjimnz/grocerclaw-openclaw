# Seguridad, Privacidad y Sandbox NVIDIA OpenShell

GrocerClaw está diseñado bajo el principio de **privacidad por defecto** y cumple los requisitos del track **North Pole Security**, ejecutando el agente OpenClaw, el CLI determinista, las 9 skills y Tesseract OCR portable dentro de la **sandbox NVIDIA OpenShell** (NemoClaw).

---

## Capas de defensa en profundidad

| Capa | Mecanismo | Qué garantiza |
|---|---|---|
| **Sistema de ficheros** | Linux Landlock (`ABI V2`) vía OpenShell | `/usr`, `/etc`, `/lib`, `/app` en **solo lectura**; cualquier intento de escritura fuera del sandbox (p. ej. `/etc/pwned`) falla con `Permission denied` |
| **Red (egress mínimo)** | OpenShell OPA + proxy HTTP Capa 7 | Denegación por defecto; **solo** permite `GET /v1/models` y `POST /v1/chat/completions` hacia el endpoint LLM configurado |
| **Bloqueo de telemetría** | Motor OPA de OpenShell | Incluso tráfico saliente a `telemetry.openclaw.ai:443` o `example.com:443` es denegado (`403`) y registrado en logs OCSF |
| **Guarda SQL (`report ask`)** | `grocerclaw/services/nl_report.py` | Conexión SQLite `mode=ro` + `set_authorizer` + única sentencia `SELECT`/`WITH` + lista blanca de tablas + `LIMIT <= 200` + timeout de 10 s |
| **Confirm-before-write** | `SOUL.md` + 9 `SKILL.md` | Vista previa obligatoria y confirmación explícita antes de registrar recibos, CSV bancarios, borrados o acciones sobre la cesta |
| **Auditoría y undo** | Tabla `action_log` + anulación blanda | Reversión exacta de recibos, lotes CSV, cesta, tiendas, objetivos y folletos sin borrar rastro de auditoría |
| **Higiene de secretos** | `.gitignore`, máscara de keys y tests CI | Cero secretos, tokens o IPs privadas en git; `llm test` y `doctor` enmascaran cualquier API key (`sk-xxxx…`) |
| **Sin seguimiento** | Diseño de esquema | Sin GPS, sin geolocalización, sin coordenadas de tiendas, sin APIs de rutas ni analítica |

---

## Despliegue en la sandbox OpenShell

El script idempotente `./deploy/sandbox_bootstrap.sh` prepara la sandbox `grocerclaw` sin ampliar la política de red:

- Empaqueta `tesseract-ocr` (`spa` + `eng` + `osd`) y `PIL` de forma portable en `/sandbox/vendor/tesseract` (sin tocar `/usr` ni abrir salida a internet).
- Sube el runtime, wrapper, proxy loopback `node → vLLM` (`deploy/sandbox/vllm-proxy.mjs`), las 9 skills y una copia de solo lectura de la base de datos.

```bash
# En el host local con OpenShell:
./deploy/sandbox_bootstrap.sh

# O contra un host OpenShell remoto vía SSH:
GROCERCLAW_REMOTE=user@sandbox-host ./deploy/sandbox_bootstrap.sh
```

---

## Evidencias sanitizadas de OpenShell

!!! note "Sanitización de direcciones"
    En las evidencias públicas (`docs/evidence/openshell/`), la IP LAN privada del entorno de pruebas se ha sustituido por la dirección de documentación RFC 5737 **`198.51.100.10`** para no exponer información de la red doméstica.

| Acción probada dentro de la sandbox | Resultado real | Capa que bloquea |
|---|---|---|
| `curl https://example.com` | `CONNECT tunnel failed, response 403` | Política de red OPA de OpenShell |
| `curl http://198.51.100.10:7001/v1/models` (puerto no autorizado) | `HTTP:403` | Regla de puerto OPA de OpenShell |
| `echo pwn > /etc/pwned` | `Permission denied` (`WRITE_EXIT=2`) | Landlock (sistema de ficheros) |

Extracto real del registro OCSF ([`docs/evidence/openshell/ocsf_audit.log`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/docs/evidence/openshell/ocsf_audit.log)):

```text
[OCSF] NET:OPEN [MED]  DENIED  /usr/local/bin/node -> telemetry.openclaw.ai:443 [engine:opa] [reason:endpoint telemetry.openclaw.ai:443 is not allowed by any policy]
[OCSF] CONFIG:BUILT    Landlock ruleset built [rules_applied:20 skipped:1]
[OCSF] HTTP:GET [INFO] ALLOWED /usr/bin/curl -> GET http://198.51.100.10:7000/v1/models [engine:l7]
[OCSF] NET:OPEN [MED]  DENIED  /usr/bin/curl -> example.com:443 [engine:opa] [reason:endpoint example.com:443 is not allowed by any policy]
[OCSF] HTTP:GET [MED]  DENIED  /usr/bin/curl -> GET http://198.51.100.10:7001/v1/models [engine:opa] [reason:endpoint 198.51.100.10:7001 is not allowed by any policy]
[OCSF] HTTP:POST [INFO] ALLOWED POST http://198.51.100.10:7000/v1/chat/completions [engine:l7]
```

Ficheros completos sanitizados: [`policy.yaml`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/docs/evidence/openshell/policy.yaml), [`denials.txt`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/docs/evidence/openshell/denials.txt) y [`ocsf_audit.log`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/docs/evidence/openshell/ocsf_audit.log).
