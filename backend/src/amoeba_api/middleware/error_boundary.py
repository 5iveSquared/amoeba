from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from amoeba_api.core.errors import unhandled_error_handler


class UnhandledExceptionMiddleware:
    """Render unexpected endpoint failures inside request-context and CORS."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:
            if response_started:
                raise
            request = Request(scope, receive=receive)
            response = await unhandled_error_handler(request, exc)
            await response(scope, receive, send)
