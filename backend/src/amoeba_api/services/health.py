from amoeba_api.schemas.health import HealthResponse


def live_health() -> HealthResponse:
    return HealthResponse(status="ok")


def initial_ready_health() -> HealthResponse:
    return HealthResponse(status="ready")
