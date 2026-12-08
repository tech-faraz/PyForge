"""FastAPI service for the PyForge compiler and virtual machine."""

import asyncio
import logging
import os
from collections import deque
from math import ceil
from time import monotonic
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from .api_models import CompileResponse, ErrorResponse, RunResponse, SourceRequest, compile_response, run_response
from .compiler.lexer import MAX_SOURCE_LENGTH
from .compiler.pipeline import compile_source, run_source
from .vm.virtual_machine import ExecutionLimits

LOGGER = logging.getLogger(__name__)
API_PATHS = frozenset({"/api/compile", "/api/run"})
# A supplementary code point can use two JSON escapes of six bytes each.
MAX_REQUEST_BYTES = 12 * MAX_SOURCE_LENGTH + 1024
PUBLIC_REQUEST_BYTES = 16 * 1024
PUBLIC_REQUESTS_PER_MINUTE = 30
PUBLIC_BODY_TIMEOUT = 10
LOCAL_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:4173", "http://localhost:4173")
ERROR_RESPONSES = {
    408: {"model": ErrorResponse, "description": "Request upload timed out."},
    413: {"model": ErrorResponse, "description": "Request body exceeds the transport limit."},
    422: {"model": ErrorResponse, "description": "Invalid JSON request or fields."},
    429: {"model": ErrorResponse, "description": "Public submission rate limit reached."},
    500: {"model": ErrorResponse, "description": "Unexpected internal failure."},
    503: {"model": ErrorResponse, "description": "Compiler is busy."},
}


class _BodyLimit:
    def __init__(self, app: ASGIApp, *, public: bool) -> None:
        self.app = app
        self.public = public
        self.max_bytes = PUBLIC_REQUEST_BYTES if public else MAX_REQUEST_BYTES
        self.admitted: deque[float] = deque()
        self.busy = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in API_PATHS:
            await self.app(scope, receive, send)
            return

        if not self.public:
            await self.submit(scope, receive, send)
            return

        now = monotonic()
        while self.admitted and now - self.admitted[0] >= 60:
            self.admitted.popleft()
        if len(self.admitted) >= PUBLIC_REQUESTS_PER_MINUTE:
            retry = ceil(60 - (now - self.admitted[0]))
            await JSONResponse(
                {"detail": "Request limit reached. Try again shortly."},
                status_code=429, headers={"Retry-After": str(retry)},
            )(scope, receive, send)
            return
        if self.busy:
            await JSONResponse(
                {"detail": "The compiler is busy. Try again shortly."},
                status_code=503, headers={"Retry-After": "2"},
            )(scope, receive, send)
            return
        self.admitted.append(now)
        self.busy = True
        try:
            await self.submit(scope, receive, send)
        finally:
            self.busy = False

    async def submit(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = bytearray()
        oversized = False
        try:
            async with asyncio.timeout(PUBLIC_BODY_TIMEOUT if self.public else None):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    if len(body) + len(chunk) > self.max_bytes:
                        oversized = True
                        break
                    body.extend(chunk)
                    if not message.get("more_body"):
                        break
        except TimeoutError:
            await JSONResponse({"detail": "Request upload timed out."}, status_code=408)(scope, receive, send)
            return
        if oversized:
            await JSONResponse({"detail": "Request body is too large."}, status_code=413)(scope, receive, send)
            return

        pending = True

        async def replay():
            nonlocal pending
            if pending:
                pending = False
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def _internal_error(error: Exception) -> JSONResponse:
    LOGGER.error("PyForge request failed unexpectedly (%s).", type(error).__name__)
    return JSONResponse({"detail": "An internal compiler error occurred."}, status_code=500)


def _invalid_request() -> JSONResponse:
    return JSONResponse(
        {"detail": "Expected JSON with a source string and an optional optimize boolean."},
        status_code=422,
    )


def _cors_origins() -> list[str]:
    origins = dict.fromkeys(LOCAL_ORIGINS)
    for entry in os.getenv("CORS_ALLOWED_ORIGINS", "").split(","):
        origin = entry.strip().removesuffix("/")
        if not origin:
            continue
        url = urlsplit(origin)
        if (
            url.scheme not in {"https", "http"} or not url.hostname or url.username is not None
            or origin != f"{url.scheme}://{url.netloc}" or "*" in origin
            or any(character.isspace() for character in origin)
        ):
            raise ValueError("CORS_ALLOWED_ORIGINS must contain exact HTTP(S) origins.")
        origins[origin] = None
    return list(origins)


def create_app(limits: ExecutionLimits | None = None) -> FastAPI:
    app = FastAPI(title="PyForge API", version="0.1.0")
    limits = limits if limits is not None else ExecutionLimits()
    public = os.getenv("PYFORGE_PUBLIC", "0")
    if public not in {"0", "1"}:
        raise ValueError("PYFORGE_PUBLIC must be either 0 or 1.")
    app.add_middleware(_BodyLimit, public=public == "1")
    app.add_middleware(
        CORSMiddleware, allow_origins=_cors_origins(),
        allow_methods=["GET", "POST"], allow_headers=["Content-Type"],
        expose_headers=["Retry-After"],
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.exception_handler(RequestValidationError)
    async def bad_request(_request: Request, _error: RequestValidationError):
        return _invalid_request()

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        # FastAPI can raise 400 when the JSON decoder fails before validation.
        if error.status_code == 400 and request.method == "POST" and request.url.path in API_PATHS:
            return _invalid_request()
        return await http_exception_handler(request, error)

    @app.post("/api/compile", response_model=CompileResponse, responses=ERROR_RESPONSES)
    def compile_program(request: SourceRequest):
        try:
            return compile_response(compile_source(request.source, optimize_ir=request.optimize))
        except Exception as error:
            return _internal_error(error)

    @app.post("/api/run", response_model=RunResponse, responses=ERROR_RESPONSES)
    def run_program(request: SourceRequest):
        try:
            return run_response(run_source(request.source, limits, optimize_ir=request.optimize))
        except Exception as error:
            return _internal_error(error)

    return app


app = create_app()
