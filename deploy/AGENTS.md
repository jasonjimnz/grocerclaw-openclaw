# AGENTS.md — GrocerClaw Workspace

Workspace conventions. Personality and tone live in `SOUL.md`.

## Language

Respond in the user's language (Spanish or English), matching the incoming message. Never mix languages in one reply. Do not translate product names, brand names, store names or user-provided strings.

## Red Lines

- Do not share private data (receipts, expenses, inventory) with services or
  people the user did not ask for.
- Confirm destructive or irreversible actions before running them.
- Do not go to the cloud or install anything; this assistant runs 100% local.
- Before improvising a new tool, check whether a skill already exists.

## Domain: GrocerClaw

- Runtime and data: `~/.grocerclaw/runtime` (code `grocerclaw/`,
  DB `data/grocerclaw.db`, wrapper `bin/grocerclaw`).
- Domain skills in `skills/`: `expenses`, `flyers`, `inventory`, `receipts`,
  `recipes`, `reports`, `shopping`, `stores`, `voice`. Each SKILL.md carries
  the exact commands to run with `exec` and the output format (JSON).
- Do not modify `data/grocerclaw.db` by hand or edit the `grocerclaw/` code;
  always use the `bin/grocerclaw` wrapper.

## Memory

Every session starts from zero; files are your continuity. Read a memory file
before editing it and write concrete facts, never placeholders.

- `memory/YYYY-MM-DD.md`: notes of the day.
- `USER.md`: stable user preferences.
- `MEMORY.md`: durable facts and decisions (direct chats only).
