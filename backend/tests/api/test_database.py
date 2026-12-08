import pytest

from amoeba_api.db.connection import Database


class FakeConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    async def execute(self, statement) -> None:
        self.statements.append(str(statement))


class FakeConnectionContext:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> FakeConnection:
        return self.connection

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None


class FakeAsyncEngine:
    def __init__(self) -> None:
        self.connection = FakeConnection()
        self.disposed = False

    def connect(self) -> FakeConnectionContext:
        return FakeConnectionContext(self.connection)

    async def dispose(self) -> None:
        self.disposed = True


@pytest.mark.asyncio
async def test_database_check_executes_select_one():
    engine = FakeAsyncEngine()
    database = Database.from_engine(engine)

    assert await database.check() is True
    assert engine.connection.statements == ["SELECT 1"]


@pytest.mark.asyncio
async def test_database_dispose_closes_engine():
    engine = FakeAsyncEngine()
    database = Database.from_engine(engine)

    await database.dispose()

    assert engine.disposed is True


@pytest.mark.asyncio
async def test_database_check_returns_false_when_connection_fails():
    class FailingEngine(FakeAsyncEngine):
        def connect(self):
            raise ConnectionError("secret-hostname")

    database = Database.from_engine(FailingEngine())

    assert await database.check() is False
