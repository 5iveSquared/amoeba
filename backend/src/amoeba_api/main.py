from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from amoeba_api.api.v1.router import api_v1_router
from amoeba_api.auth.claims import JWTVerifier
from amoeba_api.core.config import Settings, get_settings
from amoeba_api.core.key_bootstrap import ensure_token_encryption_key
from amoeba_api.core.errors import (
    ApplicationError,
    install_error_handlers,
    install_problem_openapi_schema,
    problem_responses,
)
from amoeba_api.core.logging import configure_logging
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database
from amoeba_api.services.storage import StorageService
from amoeba_api.middleware.automation_heartbeat import AutomationHeartbeatMiddleware
from amoeba_api.middleware.error_boundary import UnhandledExceptionMiddleware
from amoeba_api.middleware.request_context import RequestContextMiddleware
from amoeba_api.schemas.health import HealthResponse, VersionResponse
from amoeba_api.services.health import initial_ready_health, live_health
from amoeba_api.services.in_app_scheduler import InAppScheduler


class _AppDatabase:
    """The app's `Database`, found when used rather than when built.

    The hosted connector is built with the app, but the database only exists
    once the lifespan starts; this lets the connector hold a reference to it.
    """

    def __init__(self, application: FastAPI) -> None:
        self._application = application

    @property
    def session_factory(self):
        return self._application.state.database.session_factory


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()
    connector = None

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        database = Database.from_settings(resolved_settings)
        application.state.database = database
        # Before anything can store a credential. Only acts on a local install
        # with no key configured, and refuses rather than generating when the
        # database already holds ciphertext a new key could not read.
        await ensure_token_encryption_key(resolved_settings, database)
        application.state.storage = StorageService(
            bucket_name=resolved_settings.gcs_bucket,
            credentials_file=resolved_settings.gcs_credentials_file or None,
        )
        # Off unless this deployment asked for it, in which case Amoeba runs
        # its own schedule instead of waiting to be called. `start` answers
        # that question itself (environment, then database) and does nothing
        # when the answer is no, which is the default and what production does.
        scheduler = InAppScheduler(database=database, settings=resolved_settings)
        application.state.scheduler = scheduler
        await scheduler.start()
        try:
            async with AsyncExitStack() as stack:
                if connector is not None:
                    await stack.enter_async_context(connector.session_manager.run())
                yield
        finally:
            # Before the engine goes: a run in flight needs a connection to
            # record that it was interrupted.
            await scheduler.stop()
            await database.dispose()

    openapi_url = (
        "/openapi.json" if resolved_settings.openapi_enabled else None
    )
    app = FastAPI(
        title="Amoeba API",
        version=resolved_settings.release,
        openapi_url=openapi_url,
        lifespan=lifespan,
        responses=problem_responses([500]),
    )
    app.state.settings = resolved_settings
    app.state.logger = configure_logging(
        resolved_settings.log_level,
        resolved_settings,
    )
    app.state.jwt_verifier = JWTVerifier(resolved_settings)

    app.add_middleware(UnhandledExceptionMiddleware)
    # Added between the error boundary and the request context, so a scheduled
    # route's heartbeat sees the request id and sees an unhandled failure as the
    # 500 the boundary rendered rather than as a raw exception.
    app.add_middleware(AutomationHeartbeatMiddleware)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
    )
    install_error_handlers(app)
    app.include_router(
        api_v1_router,
        prefix="/v1",
        responses=problem_responses([401, 403]),
    )

    @app.get("/health/live", response_model=HealthResponse, tags=["operations"])
    async def health_live() -> HealthResponse:
        return live_health()

    @app.get(
        "/health/ready",
        response_model=HealthResponse,
        responses=problem_responses([503]),
        tags=["operations"],
    )
    async def health_ready(
        database: Database = Depends(get_database),
    ) -> HealthResponse:
        if not await database.check():
            raise ApplicationError(
                status_code=503,
                problem_type="service-unavailable",
                title="Service unavailable",
                detail="A required dependency is unavailable.",
            )
        return initial_ready_health()

    @app.get("/version", response_model=VersionResponse, tags=["operations"])
    async def version() -> VersionResponse:
        return VersionResponse(
            service="amoeba-api",
            release=resolved_settings.release,
            commit_sha=resolved_settings.commit_sha,
        )

    install_problem_openapi_schema(app)

    if resolved_settings.mcp_hosted_enabled:
        # Last, at the root, so every API route above is matched first and the
        # connector only answers `/mcp` and its `/.well-known/...` metadata.
        from amoeba_api.mcp.hosted import hosted_app

        connector, connector_app = hosted_app(_AppDatabase(app), resolved_settings)
        app.mount("/", connector_app)
    return app


app = create_app()
