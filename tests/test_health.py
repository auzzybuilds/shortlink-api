import json
import logging

from app.logging_config import JsonFormatter


class BrokenPool:
    def connection(self, timeout: float = 2.0):
        raise RuntimeError("database is down")


def test_healthz_does_not_expose_details(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "ShortLink API", "version": "1.0.0"}
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert response.headers["Permissions-Policy"] == "camera=(), geolocation=(), microphone=()"
    assert response.headers["X-Request-ID"]
    assert "Strict-Transport-Security" not in response.headers


def test_production_adds_hsts_and_docs_keeps_swagger_assets_allowed(make_client):
    client = make_client(environment="production")
    response = client.get("/healthz")
    assert response.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"

    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "Content-Security-Policy" not in docs.headers
    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    assert openapi.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"


def test_root_lists_entry_points(client):
    response = client.get("/")
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "ShortLink API"
    assert body["docs"] == "/docs"
    assert body["health"] == "/healthz"


def test_readyz_checks_database(client):
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_readyz_returns_503_when_database_is_down(client):
    original_pool = client.app.state.pool
    client.app.state.pool = BrokenPool()
    try:
        response = client.get("/readyz")
    finally:
        client.app.state.pool = original_pool

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "not_ready"
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_unknown_route_uses_error_envelope(client):
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["error"] == {"code": "not_found", "message": "Resource not found."}
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_wrong_method_uses_error_envelope(client):
    response = client.delete("/healthz")
    assert response.status_code == 405
    body = response.json()
    assert body["error"]["code"] == "method_not_allowed"
    assert response.headers["allow"] == "GET"


def test_oversized_body_is_rejected_before_parsing(client):
    response = client.post(
        "/api/v1/auth/register",
        content="{" + "a" * (70 * 1024) + "}",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    body = response.json()
    assert body["error"]["code"] == "payload_too_large"
    assert response.headers["X-Request-ID"] == body["request_id"]


def test_chunked_oversized_body_is_rejected(client):
    def chunks():
        yield b'{"email":"chunked@example.com","password":"'
        yield b"x" * (70 * 1024)
        yield b'"}'

    response = client.post(
        "/api/v1/auth/register",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    body = response.json()
    assert body["error"]["code"] == "payload_too_large"
    assert body["request_id"] == response.headers["X-Request-ID"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_chunked_body_within_limit_is_accepted(client):
    def chunks():
        yield b'{"email":"small-chunked@example.com","password":"'
        yield b"correct-horse-battery"
        yield b'"}'

    response = client.post(
        "/api/v1/auth/register",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["user"]["email"] == "small-chunked@example.com"


def test_json_formatter_emits_one_object_per_record():
    record = logging.LogRecord(
        name="shortlink.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="request",
        args=(),
        exc_info=None,
    )
    record.request_id = "abc123"
    record.status = 302
    output = JsonFormatter().format(record)
    parsed = json.loads(output)
    assert parsed["message"] == "request"
    assert parsed["level"] == "INFO"
    assert parsed["request_id"] == "abc123"
    assert parsed["status"] == 302
    assert parsed["timestamp"].endswith("Z")
    assert "\n" not in output
