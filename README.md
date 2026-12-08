# Amoeba

Amoeba keeps the books for small businesses, and lets Claude work with them.

It is an ERP with double-entry accounting, bills and invoices, bank statement
import and reconciliation, month-end close, tax prep, customers, vendors,
products and orders. Every change goes through the same permission checks and
audit log, whether it comes from the web app or from Claude.

Through its MCP server, Claude can read your briefing, close checklist,
reconciliation status, review queue, bills, open invoices and profit and loss.
It can also change the books as you: import bank statements, reconcile, add
vendors, and create, post, pay and void bills and invoices. Claude never sends
email, moves money, approves anything or locks a period; those stay in Amoeba.

## What's here

| Path | What it is |
|---|---|
| `backend/src/amoeba_api/` | FastAPI app, MCP server and CLI |
| `backend/src/amoeba_migrate/` | Schema migration runner |
| `supabase/migrations/` | PostgreSQL schema (`amoeba`) |
| `app/`, `components/`, `lib/` | Next.js web app |
| `plugins/amoeba/` | Claude plugin: the `what-needs-me` and `month-end-close` skills |
| `docs/guides/` | Connecting Claude locally, hosted, and in Cowork |

## Install

One command installs Amoeba on your computer and connects it to Claude Code.
You don't need the web app, a Supabase account or any cloud service.

**You need:** Python 3.11+, and either [Docker](https://docs.docker.com/get-docker/)
(running) or PostgreSQL 16+ with [pgvector](https://github.com/pgvector/pgvector)
(on macOS: `brew install postgresql@17 pgvector`).
[Claude Code](https://docs.claude.com/en/docs/claude-code) is optional; without
it the installer prints what to run later.

```bash
git clone https://github.com/5iveSquared/amoeba.git
cd amoeba
scripts/install.sh --email you@example.com --business "Your Business"
```

Then start Claude Code anywhere and ask *"what needs me?"* or *"can I close
last month?"*.

The installer:

1. Makes a Python environment in `backend/.venv` and installs the backend.
2. Starts PostgreSQL: a Docker container called `amoeba-db` if Docker is
   running, otherwise a local database in `.localdb/`. To use a database you
   already have, pass `--database-url postgresql://user:password@host:5432/amoeba`
   (the user must be able to create roles and extensions).
3. Writes `backend/.env`, with a new random `AMOEBA_TOKEN_ENCRYPTION_KEY`.
4. Creates the schema, you as the owner, and your business, with an Owner role
   holding every permission and the default income and cost accounts.
5. Registers the `amoeba` MCP server with Claude Code (`--scope user`, so it
   works in any folder) and installs the Amoeba plugin, which adds the
   `what-needs-me` and `month-end-close` skills.

It's safe to run again: each step skips what's already done. Run it again after
pulling a new version to apply new migrations and give the owner any new
permissions. `--no-claude` skips step 5.

### Claude desktop app and Cowork

The desktop app doesn't read `backend/.env`, so its config carries the
settings. Print the exact entry for your install:

```bash
backend/.venv/bin/python -m amoeba_api.cli desktop-config
```

Add the `amoeba` entry to **Claude › Settings › Developer › Edit Config**, then
quit (⌘Q) and reopen the app. If the repository is on an external drive
(`/Volumes/...` on macOS), run `backend/scripts/install-mcp-local` first; the
command tells you so. More detail: [`docs/guides/mcp-local.md`](docs/guides/mcp-local.md).

### Installing step by step

`scripts/install.sh` is a thin wrapper. To do it by hand, from the repository
root, with PostgreSQL already running:

```bash
python3 -m venv backend/.venv
backend/.venv/bin/pip install -e ./backend
cd backend
.venv/bin/python -m amoeba_api.cli setup \
  --email you@example.com --business "Your Business" \
  --database-url postgresql://postgres:password@localhost:5432/amoeba
claude mcp add amoeba --scope user -- "$(pwd)/scripts/amoeba-mcp"
```

`cli setup` does steps 3 and 4 and saves your profile and business ids in
`backend/.env` as `AMOEBA_MCP_PROFILE_ID` and `AMOEBA_MCP_BUSINESS_ID`. The
lower-level commands are also there: `cli migrate`, `cli create-owner` and
`cli create-business`.

### For AI agents installing Amoeba

If a person asked you to install Amoeba for them:

1. Ask for their email address and their business's name if you don't have
   them. Don't invent either.
2. From the repository root, run
   `scripts/install.sh --email <email> --business "<business name>"`.
   It needs no interaction and is safe to re-run.
3. If it stops with an error, the last lines say what's missing (Python 3.11+,
   Docker or PostgreSQL 16+ with pgvector, or an unreachable database). Fix
   that or tell the person, then run it again.
4. If an MCP server called `amoeba` is already registered, the installer leaves
   it alone. Ask before replacing it.
5. Check it worked: `claude mcp list` shows `amoeba ... ✔ Connected`. The new
   tools appear in a new Claude Code session, not the current one.
6. For the Claude desktop app, run `cli desktop-config` (above) and give the
   person the JSON to paste. Don't edit their desktop config without asking.

### What the local server can do

The local MCP server acts as the owner in `backend/.env` without signing in, so
anyone who can start it on your machine acts as you. It refuses to run unless
`AMOEBA_ENV` is `local` or `test`. To use Amoeba from claude.ai with a real
sign-in, run the hosted connector instead:
[`docs/guides/mcp-hosted.md`](docs/guides/mcp-hosted.md).

## The web app

The web app signs people in with [Supabase Auth](https://supabase.com/docs/guides/auth),
so it needs a Supabase project (the free tier is fine). Amoeba only uses
Supabase for sign-in: your books stay in the database above.

**You need:** Node.js 22, and Amoeba installed as above.

1. In `backend/.env`, set `AMOEBA_SUPABASE_URL` to your project's URL
   (`https://<project-ref>.supabase.co`).
2. Copy `.env.example` to `.env.local` and set:

   ```bash
   NEXT_PUBLIC_AMOEBA_API_URL=http://127.0.0.1:8001
   NEXT_PUBLIC_SUPABASE_URL=https://<project-ref>.supabase.co
   NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=<your publishable key>
   ```

3. Start the API and the web app, in two terminals:

   ```bash
   npm run backend      # API on http://127.0.0.1:8001
   ```

   ```bash
   npm install
   npm run dev          # web app on http://localhost:3000
   ```

4. Sign in with the email you installed with. It must be verified in
   Supabase. Your first sign-in links that account to your owner profile.

The API always runs on port **8001** (`uvicorn ... --port 8001 --reload`). The
web app's Gmail sign-in route expects it there.

### Optional features

Each of these needs settings described in `backend/.env.example`:

- **File uploads** (product images, attachments): a Google Cloud Storage bucket
  in `AMOEBA_GCS_BUCKET`.
- **Gmail** (bills and receipts from email, reminders): a Google OAuth client and,
  for push notifications, a Pub/Sub topic.
- **Stripe**: connected per business from the web app.
- **AI classification and drafting**: `ANTHROPIC_API_KEY`.
- **Scheduled jobs** (Gmail sweep, reminders, agent queue): set
  `AMOEBA_IN_APP_SCHEDULER=true` to run them inside the API.

## How access works

Every write is checked the same way: membership, then role, then permission,
scoped to one business. The browser never writes to the database directly;
the API does all of it. Businesses are created with `cli create-business`;
there is no API route for it.

See [`SECURITY.md`](SECURITY.md) for where each kind of secret belongs.

## Development

```bash
cd backend && .venv/bin/python -m pytest tests -q    # backend tests
npm test                                             # frontend tests
npm run typecheck
backend/.venv/bin/ruff check backend/src
```

The backend tests start their own throwaway PostgreSQL, so the server binaries
(`initdb`, `pg_ctl`, version 16+ with pgvector) must be on your `PATH`. Without
them, database tests are skipped. On macOS, if PostgreSQL fails with "postmaster
became multithreaded", set `LC_ALL=en_US.UTF-8`.

To list every API route the app serves:

```bash
backend/.venv/bin/python scripts/dump_routes.py
```

Never commit `.env` files, database dumps, service-account JSON, API keys or
tokens.

## Licence

Amoeba is licensed under the [GNU Affero General Public License v3.0](LICENSE)
(AGPL-3.0). You can use, change and share it freely. If you run a changed
version for other people, including as a hosted service, you must make your
changes available to them under the same licence.

The Claude plugin in [`plugins/amoeba/`](plugins/amoeba/) is under the
[MIT License](plugins/amoeba/LICENSE), so its skills can be reused anywhere.

Copyright © 2026 5ive Squared.
