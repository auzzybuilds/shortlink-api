import ipaddress
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, get_settings
from app.db import create_pool
from app.errors import APIError, error_payload, request_id_for
from app.logging_config import configure_logging
from app.migrate import apply_migrations
from app.ratelimit import RateLimitResult, SlidingWindowLimiter
from app.routes import auth, health, links, redirect

logger = logging.getLogger("shortlink.http")
_EXEMPT_PATHS = {"/", "/healthz", "/readyz", "/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect"}


def _client_ip(request: Request, settings: Settings) -> str:
    peer = request.client.host if request.client else "unknown"
    if not settings.trust_proxy_headers:
        return peer
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return peer
    # A single trusted reverse proxy appends the address it observed to the
    # right end of X-Forwarded-For. Use that value, not a client-supplied one.
    candidate = forwarded.split(",")[-1].strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer


class BodySizeLimitMiddleware:
    """ASGI wrapper that counts streamed request bytes.

    The HTTP middleware checks Content-Length before routing. This wrapper also
    catches chunked or otherwise streamed bodies that pass that check. It raises
    Starlette's HTTPException(413), which FastAPI re-raises instead of turning
    into a generic body-parsing error.
    """

    def __init__(self, app: Any, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Any:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    raise StarletteHTTPException(status_code=413, detail="Content Too Large")
            return message

        await self.app(scope, limited_receive, send)


def _select_limit(
    request: Request, limiters: dict[str, SlidingWindowLimiter], settings: Settings
) -> tuple[SlidingWindowLimiter, str] | None:
    path = request.url.path
    if path in _EXEMPT_PATHS or path.startswith("/docs"):
        return None
    client_ip = _client_ip(request, settings)
    if path in {"/api/v1/auth/register", "/api/v1/auth/login"}:
        return limiters["auth"], f"ip:{client_ip}"
    if path.startswith("/api/"):
        # Limit every API request by IP before authentication. Verified tokens
        # get a second, per-token limit inside get_current_auth. Keying this
        # bucket on an unverified bearer value would let random tokens bypass it.
        return limiters["api_ip"], f"ip:{client_ip}"
    if request.method == "GET":
        return limiters["redirect"], f"ip:{client_ip}"
    return None


def _apply_rate_headers(response: Any, result: RateLimitResult) -> None:
    if "RateLimit-Limit" not in response.headers:
        response.headers["RateLimit-Limit"] = str(result.limit)
    if "RateLimit-Remaining" not in response.headers:
        response.headers["RateLimit-Remaining"] = str(result.remaining)
    if "RateLimit-Reset" not in response.headers:
        response.headers["RateLimit-Reset"] = str(result.reset_seconds)
    if not result.allowed and "Retry-After" not in response.headers:
        response.headers["Retry-After"] = str(result.retry_after)


def _validation_details(exc: RequestValidationError) -> list[dict[str, str]]:
    details: list[dict[str, str]] = []
    for error in exc.errors():
        parts = [
            str(part)
            for part in error.get("loc", ())
            if part not in {"body", "query", "path", "header", "cookie"}
        ]
        details.append(
            {
                "field": ".".join(parts) or "request",
                "message": str(error.get("msg", "Invalid value.")),
                "type": str(error.get("type", "value_error")),
            }
        )
    return details


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = create_pool(settings)
        await pool.open(wait=True, timeout=10)
        applied = await apply_migrations(pool)
        app.state.pool = pool
        app.state.settings = settings
        app.state.limiters = {
            "auth": SlidingWindowLimiter(
                settings.auth_rate_limit_requests, settings.rate_limit_window_seconds
            ),
            "api_ip": SlidingWindowLimiter(
                settings.api_ip_rate_limit_requests, settings.rate_limit_window_seconds
            ),
            "api_token": SlidingWindowLimiter(
                settings.rate_limit_requests, settings.rate_limit_window_seconds
            ),
            "redirect": SlidingWindowLimiter(
                settings.redirect_rate_limit_requests, settings.rate_limit_window_seconds
            ),
        }
        logger.info(
            "service_started",
            extra={
                "event": "service_started",
                "service": settings.app_name,
                "version": settings.app_version,
                "environment": settings.environment,
                "migrations_applied": applied,
            },
        )
        try:
            yield
        finally:
            await pool.close()
            logger.info("service_stopped", extra={"event": "service_stopped"})

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="A small, production-minded URL shortener API with accounts, bearer tokens, click stats and Postgres persistence.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.limiters = {}
    # Added before the HTTP middleware below so request_context wraps it.
    app.add_middleware(BodySizeLimitMiddleware, max_body_bytes=settings.max_body_bytes)

    @app.middleware("http")
    async def request_context(request: Request, call_next: Any) -> Any:
        request_id = uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        started = time.perf_counter()
        status_code = 500
        response: Any = None
        rate_result: RateLimitResult | None = None
        client_ip = _client_ip(request, settings)
        method = request.method
        path = request.url.path

        try:
            content_length = request.headers.get("content-length")
            if content_length is not None and content_length.isdigit():
                if int(content_length) > settings.max_body_bytes:
                    response = JSONResponse(
                        status_code=413,
                        content=error_payload(
                            request_id,
                            "payload_too_large",
                            f"Request body must be at most {settings.max_body_bytes} bytes.",
                        ),
                    )
                else:
                    response = None
            else:
                response = None

            if response is None:
                selected = _select_limit(request, app.state.limiters, settings)
                if selected is not None:
                    limiter, key = selected
                    rate_result = limiter.check(key)
                    if not rate_result.allowed:
                        response = JSONResponse(
                            status_code=429,
                            content=error_payload(
                                request_id,
                                "rate_limited",
                                "Too many requests. Try again later.",
                            ),
                        )
                        _apply_rate_headers(response, rate_result)
                if response is None:
                    response = await call_next(request)
                    effective_rate = getattr(request.state, "token_rate_result", None) or rate_result
                    if effective_rate is not None:
                        _apply_rate_headers(response, effective_rate)
        except Exception:
            logger.exception(
                "unhandled_error",
                extra={"event": "unhandled_error", "request_id": request_id, "path": path},
            )
            response = JSONResponse(
                status_code=500,
                content=error_payload(request_id, "internal_error", "An unexpected error occurred."),
            )
            if rate_result is not None:
                _apply_rate_headers(response, rate_result)

        status_code = int(response.status_code)
        response.headers["X-Request-ID"] = request_id
        if path.startswith("/api/v1/auth") or path == "/api/v1/me":
            response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), geolocation=(), microphone=()")
        if not (path == "/redoc" or path == "/docs" or path.startswith("/docs/")):
            # Swagger UI and ReDoc load their own scripts and styles; every
            # other response is JSON, HTML-free redirect or an empty 204.
            response.headers.setdefault(
                "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
            )
        if settings.environment.lower() == "production":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )

        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.info(
            "request",
            extra={
                "event": "request",
                "request_id": request_id,
                "method": method,
                "path": path,
                "status": status_code,
                "duration_ms": duration_ms,
                "client_ip": client_ip,
            },
        )
        return response

    @app.exception_handler(APIError)
    async def handle_api_error(request: Request, exc: APIError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(request_id_for(request), exc.code, exc.message, exc.details),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_payload(
                request_id_for(request),
                "validation_error",
                "Request validation failed.",
                _validation_details(exc),
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            code, message = "not_found", "Resource not found."
        elif exc.status_code == 405:
            code, message = "method_not_allowed", "Method not allowed."
        elif exc.status_code == 413:
            code, message = "payload_too_large", f"Request body must be at most {settings.max_body_bytes} bytes."
        else:
            code, message = "http_error", str(exc.detail)
        headers = dict(exc.headers) if exc.headers else None
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(request_id_for(request), code, message),
            headers=headers,
        )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(auth.me_router)
    app.include_router(links.router)
    app.include_router(redirect.router)
    return app


app = create_app()
