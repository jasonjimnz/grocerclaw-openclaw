# Security, Privacy & NVIDIA OpenShell Sandbox

GrocerClaw is built for **privacy by design** and qualifies for the **North Pole Security** sponsor track by running the OpenClaw agent, deterministic CLI, skills, and portable Tesseract OCR inside an **NVIDIA OpenShell** (NemoClaw) sandbox with minimal egress and Landlock filesystem confinement.

---

## Defense-in-Depth Layers

| Layer | Mechanism | Enforcement |
|---|---|---|
| **Filesystem Isolation** | Linux Landlock (`ABI V2`) via OpenShell | `/usr`, `/etc`, `/lib`, `/app` mounted **read-only**; writes to `/etc/pwned` return `Permission denied` |
| **Network Isolation** | OpenShell OPA + Layer-7 HTTP proxy | Default-deny egress; **only** `GET /v1/models` and `POST /v1/chat/completions` on the configured inference host/port are allowed |
| **Telemetry Blocking** | OpenShell OPA engine | Even outbound `telemetry.openclaw.ai:443` and `example.com:443` are blocked (`403`) and logged in OCSF |
| **SQL Injection Guard** | `grocerclaw/services/nl_report.py` | Read-only SQLite URI + `set_authorizer` + single `SELECT`/`WITH` + table whitelist + forced `LIMIT <= 200` + 10 s timeout + zero comments/DDL/DML |
| **Write Confirmation** | `SOUL.md` + 9 `SKILL.md` contracts | Read-only previews before mutating expenses, receipts, bank CSV imports, cart clears, or store/goal deletions |
| **Audit & Reversibility** | `action_log` + soft-void expenses | `receipt undo`, `import undo`, `cart clear --undo`, `stores/goal/flyer --undo` keep full forensic trail |
| **Secret Hygiene** | `.gitignore` + key masking + CI checks | Zero keys/tokens/private IPs in git; `llm test` and `doctor` mask Bearer keys (`sk-xxxx…`); PWA requires `GROCERCLAW_WEB_TOKEN` on LAN |
| **Zero Tracking** | Data schema design | No GPS, no geolocation, no store coordinates, no route/travel-time APIs, no analytics |

---

## NVIDIA OpenShell Sandbox (North Pole Security)

### Bootstrapping the Sandbox

`deploy/sandbox_bootstrap.sh` prepares the `grocerclaw` OpenShell sandbox idempotently **without expanding the network policy**:

1. Builds a self-contained portable `tesseract-ocr` (`spa` + `eng` + `osd`) + `PIL` bundle into `/sandbox/vendor/tesseract` (required because `/usr` is read-only and internet package installs are blocked).
2. Uploads the GrocerClaw runtime, CLI wrapper (`deploy/sandbox/wrapper-grocerclaw`), minimal loopback `node -> vLLM` proxy (`deploy/sandbox/vllm-proxy.mjs`), all 9 skills, and a **read-only snapshot** of the SQLite database (`sqlite3` backup API in `mode=ro`).

```bash
# Local OpenShell host:
./deploy/sandbox_bootstrap.sh

# Or against a remote OpenShell host via SSH:
GROCERCLAW_REMOTE=user@sandbox-host ./deploy/sandbox_bootstrap.sh
```

---

## Sanitized OpenShell Evidence

!!! note "Address Sanitization"
    In the captured evidence files below (`docs/evidence/openshell/`), the private LAN inference address from the author's testbed was redacted to the RFC 5737 documentation IP **`198.51.100.10`** so no private home network details appear in this public repository.

### 1. Minimal Network & Landlock Policy

Excerpt from [`docs/evidence/openshell/policy.yaml`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/docs/evidence/openshell/policy.yaml) (all external registries like `npm_registry`, `clawhub`, `nvidia`, `openclaw_api`, and `openclaw_docs` are excluded):

```yaml
filesystem_policy:
  include_workdir: true
  read_only: [/usr, /lib, /dev/urandom, /app, /etc, /var/log, /var/lib/dpkg]
  read_write: [/tmp, /dev/null, /dev/pts, /sandbox/.openclaw, /sandbox/.nemoclaw]
landlock:
  compatibility: best_effort
network_policies:
  native_hosted_inference:
    endpoints:
      - host: 198.51.100.10
        port: 7000
        protocol: rest
        enforcement: enforce
        rules:
          - allow: { method: GET, path: /v1/models }
          - allow: { method: POST, path: /v1/chat/completions }
```

### 2. Verified Policy Denials

From [`docs/evidence/openshell/denials.txt`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/docs/evidence/openshell/denials.txt):

| Attempted Action Inside Sandbox | Result | Enforcement Layer |
|---|---|---|
| `curl https://example.com` | `CONNECT tunnel failed, response 403` | OpenShell OPA network policy |
| `curl http://198.51.100.10:7001/v1/models` (unlisted port on same host) | `HTTP:403` | OpenShell OPA port-level rule |
| `echo pwn > /etc/pwned` | `Permission denied` (`WRITE_EXIT=2`) | Linux Landlock filesystem policy |

### 3. OCSF Audit Log Proof

Excerpt from [`docs/evidence/openshell/ocsf_audit.log`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/docs/evidence/openshell/ocsf_audit.log):

```text
[OCSF] NET:OPEN [MED]  DENIED  /usr/local/bin/node -> telemetry.openclaw.ai:443 [engine:opa] [reason:endpoint telemetry.openclaw.ai:443 is not allowed by any policy]
[OCSF] CONFIG:BUILT    Landlock ruleset built [rules_applied:20 skipped:1]
[OCSF] HTTP:GET [INFO] ALLOWED /usr/bin/curl -> GET http://198.51.100.10:7000/v1/models [engine:l7]
[OCSF] NET:OPEN [MED]  DENIED  /usr/bin/curl -> example.com:443 [engine:opa] [reason:endpoint example.com:443 is not allowed by any policy]
[OCSF] HTTP:GET [MED]  DENIED  /usr/bin/curl -> GET http://198.51.100.10:7001/v1/models [engine:opa] [reason:endpoint 198.51.100.10:7001 is not allowed by any policy]
[OCSF] HTTP:POST [INFO] ALLOWED POST http://198.51.100.10:7000/v1/chat/completions [engine:l7]
```

---

## Guarded Read-Only SQL (`report ask`)

Natural-language questions (`grocerclaw report ask "..."`) never trust the LLM with direct database access:

1. The LLM receives **only the schema** (`PRAGMA table_info`) of allowed tables — never raw rows.
2. `grocerclaw/services/nl_report.py` tokenizes and rejects comments (`--`, `/*`), multiple statements (`;`), DDL/DML/PRAGMA/ATTACH keywords, `sqlite_*` tables, and tables outside the explicit whitelist.
3. `LIMIT 200` is injected or clamped automatically, execution runs on a `mode=ro` URI connection with `sqlite3.set_authorizer` and a 10-second progress-handler timeout.
4. If the LLM's prose contradicts the returned rows, `answer_source` switches to `"rows"` and replaces the summary with factual row output while preserving the executed SQL and row count.
