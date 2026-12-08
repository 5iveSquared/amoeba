# Amoeba plugin for Claude

Two skills for working with your Amoeba books from Claude: `what-needs-me` (a ranked briefing of what needs you, what happened, and where money stands) and `month-end-close` (walks a month's close checklist and tells you what blocks it).

It needs an Amoeba server connected to Claude under the name `amoeba` (see `docs/guides/mcp-local.md`). The plugin ships no server of its own.

Through the connector it reads the briefing, close checklist, reconciliation status, accounting review queue, bills, open invoices and the profit and loss, and it can change the books as you: import bank statements, reconcile, add vendors, create, post, pay and void bills and invoices, and dismiss briefing alerts. Writes take effect immediately with your permissions; when Claude asks first is up to your own instructions. It never sends email, moves money, approves anything or locks a period; those happen in Amoeba.

## Install

`scripts/install.sh` in the Amoeba repository installs it for you. To install it on its own, in Claude Code:

```
/plugin install amoeba --marketplace 5iveSquared/amoeba
```

## Licence

MIT. See [LICENSE](LICENSE). The rest of Amoeba is AGPL-3.0.
