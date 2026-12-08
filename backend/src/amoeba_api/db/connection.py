import asyncio
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from amoeba_api.core.config import Settings


logger = logging.getLogger("amoeba_api.database")


class Database:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.session_factory = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> "Database":
        engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            pool_timeout=10,
            pool_recycle=1800,
        )
        return cls(engine)

    @classmethod
    def from_engine(cls, engine: Any) -> "Database":
        return cls(engine)

    async def check(self) -> bool:
        try:
            async with asyncio.timeout(5):
                async with self.engine.connect() as connection:
                    await connection.execute(text("SELECT 1"))
            return True
        except Exception:
            logger.warning("Database readiness check failed", exc_info=False)
            return False

    async def dispose(self) -> None:
        await self.engine.dispose()
