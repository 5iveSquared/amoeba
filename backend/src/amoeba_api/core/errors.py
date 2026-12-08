from collections.abc import Iterable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from amoeba_api.schemas.common import ProblemDetail


PROBLEM_BASE_URL = "https://api.amoeba.app/problems"
PROBLEM_MEDIA_TYPE = "application/problem+json"


class ApplicationError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        problem_type: str,
        title: str,
        detail: str,
        errors: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.problem_type = problem_type
        self.title = title
        self.detail = detail
        self.errors = errors
        self.headers = headers


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def _problem_response(
    request: Request,
    *,
    status_code: int,
    problem_type: str,
    title: str,
    detail: str,
    errors: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    content: dict[str, Any] = {
        "type": f"{PROBLEM_BASE_URL}/{problem_type}",
        "title": title,
        "status": status_code,
        "detail": detail,
        "request_id": _request_id(request),
    }
    if errors is not None:
        content["errors"] = errors
    return JSONResponse(
        status_code=status_code,
        content=content,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


async def application_error_handler(
    request: Request,
    exc: ApplicationError,
) -> JSONResponse:
    return _problem_response(
        request,
        status_code=exc.status_code,
        problem_type=exc.problem_type,
        title=exc.title,
        detail=exc.detail,
        errors=exc.errors,
        headers=exc.headers,
    )


async def validation_error_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    errors = [
        {
            "location": [str(item) for item in error["loc"]],
            "message": error["msg"],
            "type": error["type"],
        }
        for error in exc.errors()
    ]
    return _problem_response(
        request,
        status_code=422,
        problem_type="validation-error",
        title="Validation failed",
        detail="One or more request values are invalid.",
        errors=errors,
    )


async def http_error_handler(
    request: Request,
    exc: StarletteHTTPException,
) -> JSONResponse:
    title = "Request failed"
    if exc.status_code == 404:
        title = "Not found"
    elif exc.status_code == 401:
        title = "Authentication required"
    elif exc.status_code == 403:
        title = "Forbidden"
    return _problem_response(
        request,
        status_code=exc.status_code,
        problem_type=f"http-{exc.status_code}",
        title=title,
        detail=str(exc.detail),
        headers=exc.headers,
    )


async def unhandled_error_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    # Deliberately no ``exc_info``: SQLAlchemy/asyncpg exception text embeds the
    # database connection string, password included. Only the exception type is
    # safe to record here; correlate with the request id for the rest.
    request.app.state.logger.error(
        "Unhandled application error (%s)",
        type(exc).__name__,
        extra={"request_id": _request_id(request)},
    )
    return _problem_response(
        request,
        status_code=500,
        problem_type="internal-server-error",
        title="Internal server error",
        detail="An unexpected error occurred.",
    )


def problem_responses(status_codes: Iterable[int]) -> dict[int, dict[str, Any]]:
    return {
        status_code: {
            "description": ProblemDetail.model_fields["title"].description
            or "Problem details",
            "content": {
                PROBLEM_MEDIA_TYPE: {
                    "schema": {"$ref": "#/components/schemas/ProblemDetail"}
                }
            },
        }
        for status_code in status_codes
    }


def install_problem_openapi_schema(app: FastAPI) -> None:
    original_openapi = app.openapi

    def problem_openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = original_openapi()
        components = schema.setdefault("components", {})
        schemas = components.setdefault("schemas", {})
        schemas["ProblemDetail"] = ProblemDetail.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )

        for path in schema.get("paths", {}).values():
            for operation in path.values():
                validation_response = operation.get("responses", {}).get("422")
                if validation_response is not None:
                    validation_response["content"] = problem_responses([422])[422][
                        "content"
                    ]

        app.openapi_schema = schema
        return schema

    app.openapi = problem_openapi


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApplicationError, application_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
