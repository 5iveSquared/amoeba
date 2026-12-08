"""`python -m amoeba_api.mcp`: serve the connector over stdio.

Local only. stdout is the MCP channel, so nothing else may write to it: logs go
to stderr, and every refusal below is a `SystemExit` message, which Python also
prints to stderr.
"""

from __future__ import annotations

from uuid import UUID

import anyio
import mcp.server.stdio

from amoeba_api.core.config import Environment, Settings, get_settings
from amoeba_api.core.logging import configure_logging
from amoeba_api.db.connection import Database
from amoeba_api.mcp.server import build_server, check_identity


async def _serve(settings: Settings, business_id: UUID, profile_id: UUID) -> None:
    database = Database.from_settings(settings)
    try:
        business_name = await check_identity(
            database, business_id=business_id, profile_id=profile_id
        )
        server = build_server(
            database,
            business_id=business_id,
            profile_id=profile_id,
            business_name=business_name,
        )
        async with mcp.server.stdio.stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        await database.dispose()


def main() -> None:
    settings = get_settings()
    if settings.environment not in (Environment.LOCAL, Environment.TEST):
        raise SystemExit(
            "The Amoeba MCP prototype is local only and refuses to run outside "
            "local or test environments."
        )
    if settings.mcp_profile_id is None or settings.mcp_business_id is None:
        raise SystemExit("Set AMOEBA_MCP_PROFILE_ID and AMOEBA_MCP_BUSINESS_ID in backend/.env.")
    # `basicConfig` writes to stderr, which is what keeps stdout clean.
    configure_logging(settings.log_level, settings)
    anyio.run(_serve, settings, settings.mcp_business_id, settings.mcp_profile_id)


if __name__ == "__main__":
    main()
