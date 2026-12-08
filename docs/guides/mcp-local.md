# Connecting Claude to Amoeba locally

The local MCP server lets Claude work with your Amoeba books. It is a stdio server launched by `backend/scripts/amoeba-mcp` and is always named `amoeba`.

`scripts/install.sh` sets all of this up for Claude Code (see the README). This
guide is for doing it by hand, and for the desktop app.

## Claude Code

From the root of your checkout (the command fills in its own path):

```bash
claude mcp add amoeba --scope user -- "$(git rev-parse --show-toplevel)/backend/scripts/amoeba-mcp"
```

The server refuses to start unless `AMOEBA_ENV` is `local` or `test`. In a session, `/mcp` shows `amoeba` connected.

If your checkout is on an external volume, or you switch branches often, point
Claude Code at the internal-disk copy below instead, so the server doesn't
depend on the checkout at all.

## Claude desktop / Cowork

The desktop app starts MCP servers without passing on its own macOS privacy
permissions. A server on an external volume (anything under `/Volumes/`) is
refused with `Operation not permitted`, even when Claude has Full Disk Access.
So the desktop app runs a copy of the backend installed on the internal disk.
From the root of your checkout:

```bash
"$(git rev-parse --show-toplevel)/backend/scripts/install-mcp-local"
```

Re-run it after changing backend code. Then, in **Claude › Settings › Developer ›
Edit Config** (`~/Library/Application Support/Claude/claude_desktop_config.json`),
add the server. It doesn't read `backend/.env`, so it gets its four settings
here. `backend/.venv/bin/python -m amoeba_api.cli desktop-config` prints this
entry with your values filled in:

```json
{
  "mcpServers": {
    "amoeba": {
      "command": "/Users/<you>/.local/share/amoeba-mcp/venv/bin/python",
      "args": ["-m", "amoeba_api.mcp"],
      "env": {
        "AMOEBA_ENV": "local",
        "AMOEBA_DATABASE_URL": "<your AMOEBA_DATABASE_URL>",
        "AMOEBA_MCP_PROFILE_ID": "<your profile id>",
        "AMOEBA_MCP_BUSINESS_ID": "<your business id>"
      }
    }
  }
}
```

Quit the app (⌘Q) and reopen it. **Settings › Developer** shows `amoeba` as
running; the log is `~/Library/Logs/Claude/mcp-server-amoeba.log`. Local
servers work only in Cowork sessions on that machine.

## The plugin (skills)

- Claude Code: `claude plugin marketplace add <path to your checkout>`, then
  `claude plugin install amoeba@amoeba` (the installer does this). For one
  session only: `claude --plugin-dir plugins/amoeba`.
- Cowork: zip `plugins/amoeba`, then **Customize › Plugins › Add › Upload plugin**.

The plugin carries the `what-needs-me` and `month-end-close` skills. The server must already be connected as `amoeba`.

## Live pages

The Briefing page lives at `plugins/amoeba/artifacts/briefing.html`. Publish it as a private artifact from Claude to use it.

It reads `briefing_get` through the `amoeba` server, so it only shows data in the Claude desktop app with that server connected. Anywhere else it says so and shows nothing. The page is read-only.

## Safety

This mode runs as the configured profile with no sign-in, against whatever database `backend/.env` points at (`AMOEBA_MCP_PROFILE_ID`, `AMOEBA_MCP_BUSINESS_ID`). Anyone who can start the server acts as that person, so keep it on your own machine. Try it against a test database before pointing it at your real books.
