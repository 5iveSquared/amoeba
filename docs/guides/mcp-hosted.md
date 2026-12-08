---
status: in-progress
priority: p1
tags: [guide, mcp, cowork, oauth, production]
last_updated: 2026-10-26
---

# The hosted Amoeba connector

Lets Claude (Cowork, chat, Claude Code) read your Amoeba books as you, from any
machine, without a local database. It is `/mcp` on your Amoeba API, and you sign
in to it with your Amoeba account. The local stdio server
([mcp-local.md](mcp-local.md)) stays for use on your own machine.

Related: [[claude-pivot]] · [Cowork setup](claude-cowork-setup.md) ·
[ERP manager design](../superpowers/specs/2026-10-19-claude-erp-manager-design.md)

## What it is

- **URL:** `https://<your-amoeba-api>/mcp`, exactly as set in
  `AMOEBA_MCP_PUBLIC_URL`. OAuth compares it as a string, so type it the same way
  in Claude.
- **Sign-in:** Supabase Auth's OAuth 2.1 server, which Claude registers with
  automatically (dynamic client registration, PKCE). The consent screen is
  `/oauth/consent` in the Amoeba web app.
- **What Claude can do:** the connector's low-risk reads only, as you, with your
  role's permissions. Nothing posts, sends, approves or locks. Every call is a
  `claude_connector` run in the Agent Roster.
- **Businesses:** every business you belong to. Claude calls `businesses_list`
  first, then passes that business's id to each tool. A business you don't
  belong to is refused before anything runs there.

## Turning it on (self-hosters)

1. **Supabase Dashboard › Authentication › OAuth Server:** enable it, set the
   authorization path to `/oauth/consent`, turn on dynamic client registration,
   and check the Site URL is your web app's URL.
2. **API environment:**
   ```
   AMOEBA_MCP_HOSTED_ENABLED=true
   AMOEBA_MCP_PUBLIC_URL=https://<your-amoeba-api>/mcp
   ```
   The API refuses to start with the flag on and a URL that isn't
   `https://…/mcp`.
3. **Deploy the API and the web app** (the web app carries the consent screen).
4. **Check it** without a token: `POST /mcp` must answer `401` with a
   `WWW-Authenticate` header naming
   `/.well-known/oauth-protected-resource/mcp`, and that document's `resource`
   must equal your URL exactly.

The API must be reachable from Anthropic's network (`160.79.104.0/21`) over
public HTTPS.

## Connecting Claude

1. In Claude: **Customize › Connectors › Add custom connector**. Name it
   `amoeba`, paste the URL, leave OAuth on its defaults.
2. Claude opens Amoeba's sign-in. Sign in, then read the consent screen: it
   names the app, the host it sends you back to (`claude.ai`), and your email.
   **Allow.**
3. Ask "what needs me?". The answer comes from your real books.

If you also run the local server under the name `amoeba`, rename that one
(for example `amoeba-uat`) so the skills reach the hosted connector.

## Disconnecting

Remove the connector in Claude's Connectors settings. To revoke Claude's access
from Amoeba's side, pause the `claude_connector` agent in the Agent Roster:
calls are then refused for everyone.
