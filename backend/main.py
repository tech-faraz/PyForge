"""Local FastAPI service for the PyForge compiler and virtual machine."""

import logging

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
LOCAL_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:4173", "http://localhost:4173")
ERROR_RESPONSES = {
    413: {"model": ErrorResponse, "description": "Request body exceeds the transport limit."},
    422: {"model": ErrorResponse, "description": "Invalid JSON request or fields."},
    500: {"model": ErrorResponse, "description": "Unexpected internal failure."},
}


class _BodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in API_PATHS:
            await self.app(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                await JSONResponse({"detail": "Request body is too large."}, status_code=413)(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body"):
                break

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


def create_app(limits: ExecutionLimits | None = None) -> FastAPI:
    app = FastAPI(title="PyForge API", version="0.1.0")
    limits = limits if limits is not None else ExecutionLimits()
    app.add_middleware(_BodyLimit)
    app.add_middleware(
        CORSMiddleware, allow_origins=LOCAL_ORIGINS,
        allow_methods=["POST"], allow_headers=["Content-Type"],
    )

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
