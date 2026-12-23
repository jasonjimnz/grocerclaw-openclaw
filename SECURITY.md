# Security Policy

## Local-First & Privacy Commitments

GrocerClaw is designed so your household data stays on your hardware:

- **Zero cloud by default:** SQLite database and CLI logic run locally with Python's standard library.
- **No secrets in git:** `.env` is gitignored; `.env.example` keeps all token/API key fields empty; `grocerclaw doctor` and `grocerclaw llm test` mask Bearer keys (`sk-xxxx…`).
- **Confirm-before-write:** Destructive or state-mutating operations in OpenClaw skills require explicit user confirmation and record reversible entries in `action_log`.
- **Restricted PWA writes:** The Mobile PWA (`grocerclaw web`) binds to `127.0.0.1` by default, refuses to bind to `0.0.0.0` without `GROCERCLAW_WEB_TOKEN`, serves all `GET /api/*` routes over read-only SQLite connections, and restricts web writes exclusively to the `cart` table.
- **Read-only SQL guard:** `grocerclaw report ask` enforces single-statement `SELECT`/`WITH`, table whitelisting, `LIMIT <= 200`, `mode=ro` SQLite connections, `sqlite3.set_authorizer`, and a 10-second timeout.
- **NVIDIA OpenShell isolation:** See [`docs/security/openshell.md`](docs/security/openshell.md) and [`docs/evidence/openshell/`](docs/evidence/openshell/) for Landlock + OPA Layer-7 sandbox policy enforcement.

## Reporting a Vulnerability

If you discover a security issue (such as a SQL guard bypass, secret leak, authentication bypass in the PWA, or unsafe skill behavior):

1. **Do not** post exploit details in a public issue if it exposes users.
2. Open a private GitHub Security Advisory at <https://github.com/jasonjimnz/grocerclaw-openclaw/security/advisories/new> (or contact the maintainer directly via GitHub).
3. Include reproduction steps, affected command/module, and expected vs actual behavior.
