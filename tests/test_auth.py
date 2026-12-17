import hashlib
import threading
import time

import psycopg

from tests.conftest import TEST_DATABASE_URL
from tests.helpers import DEFAULT_PASSWORD, auth_headers, register_user


def test_register_hashes_password_and_token(client):
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "Avery@Example.COM", "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["user"]["email"] == "avery@example.com"
    assert body["token"].startswith("slk_")
    assert body["token_type"] == "Bearer"
    assert body["expires_at"]
    assert "password" not in str(body).lower().replace("password_hash", "")

    with psycopg.connect(TEST_DATABASE_URL, row_factory=psycopg.rows.dict_row) as conn:
        user = conn.execute("SELECT email, password_hash FROM users").fetchone()
        token_row = conn.execute("SELECT token_hash FROM api_tokens").fetchone()

    assert user["email"] == "avery@example.com"
    assert user["password_hash"].startswith("$argon2id$")
    assert DEFAULT_PASSWORD not in user["password_hash"]
    assert token_row["token_hash"] == hashlib.sha256(body["token"].encode()).hexdigest()
    assert token_row["token_hash"] != body["token"]


def test_duplicate_email_is_case_insensitive(client):
    register_user(client, email="dupe@example.com")
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "DUPE@example.com", "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["error"]["code"] == "email_taken"
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_register_validation_errors_do_not_echo_password(client):
    cases = [
        {"email": "not-an-email", "password": DEFAULT_PASSWORD},
        {"email": "short@example.com", "password": "too-short"},
        {"email": "blank@example.com", "password": "            "},
        {"email": "extra@example.com", "password": DEFAULT_PASSWORD, "is_admin": True},
    ]
    for payload in cases:
        response = client.post("/api/v1/auth/register", json=payload)
        assert response.status_code == 422, payload
        body = response.json()
        assert body["error"]["code"] == "validation_error"
        assert isinstance(body["error"]["details"], list)
        assert body["error"]["details"]
        assert payload["password"] not in response.text

    malformed = client.post(
        "/api/v1/auth/register",
        content="{",
        headers={"Content-Type": "application/json"},
    )
    assert malformed.status_code == 422
    assert malformed.json()["error"]["code"] == "validation_error"


def test_login_returns_a_new_token(client):
    registered = register_user(client)
    response = client.post(
        "/api/v1/auth/login",
        json={"email": "AVERY@example.com", "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == "avery@example.com"
    assert body["token"].startswith("slk_")
    assert body["token"] != registered["token"]


def test_login_upgrades_an_outdated_password_hash(client):
    from argon2 import PasswordHasher

    user = register_user(client)
    old_hash = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(DEFAULT_PASSWORD)
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(
            "UPDATE users SET password_hash = %s WHERE email = %s",
            (old_hash, "avery@example.com"),
        )

    response = client.post(
        "/api/v1/auth/login",
        json={"email": "avery@example.com", "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 200, response.text
    assert response.json()["user"]["id"] == user["user"]["id"]

    with psycopg.connect(TEST_DATABASE_URL) as conn:
        new_hash = conn.execute(
            "SELECT password_hash FROM users WHERE email = %s", ("avery@example.com",)
        ).fetchone()[0]
    assert new_hash != old_hash
    assert new_hash.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert "password_hash" not in response.text


def test_login_rejects_wrong_password_and_unknown_email_the_same_way(client):
    register_user(client)
    wrong_password = client.post(
        "/api/v1/auth/login",
        json={"email": "avery@example.com", "password": "wrong-password-123"},
    )
    unknown_email = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": DEFAULT_PASSWORD},
    )
    assert wrong_password.status_code == 401
    assert unknown_email.status_code == 401
    assert wrong_password.json()["error"] == unknown_email.json()["error"]
    assert wrong_password.json()["error"]["code"] == "invalid_credentials"


def test_me_requires_a_valid_bearer_token(client):
    registered = register_user(client)
    headers = auth_headers(registered["token"])

    ok = client.get("/api/v1/me", headers=headers)
    assert ok.status_code == 200
    assert ok.json()["email"] == "avery@example.com"

    missing = client.get("/api/v1/me")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "missing_token"
    assert missing.headers["www-authenticate"] == "Bearer"

    wrong_scheme = client.get("/api/v1/me", headers={"Authorization": "Basic abc"})
    assert wrong_scheme.status_code == 401

    bad_token = client.get("/api/v1/me", headers=auth_headers("slk_not-a-real-token"))
    assert bad_token.status_code == 401
    assert bad_token.json()["error"]["code"] == "invalid_token"


def test_logout_revokes_only_the_current_token(client):
    first = register_user(client)
    second_response = client.post(
        "/api/v1/auth/login",
        json={"email": "avery@example.com", "password": DEFAULT_PASSWORD},
    )
    second = second_response.json()

    logout = client.post("/api/v1/auth/logout", headers=auth_headers(first["token"]))
    assert logout.status_code == 204
    assert logout.content == b""

    assert client.get("/api/v1/me", headers=auth_headers(first["token"])).status_code == 401
    assert client.get("/api/v1/me", headers=auth_headers(second["token"])).status_code == 200

    with psycopg.connect(TEST_DATABASE_URL) as conn:
        revoked = conn.execute("SELECT count(*) FROM api_tokens WHERE revoked_at IS NOT NULL").fetchone()[0]
    assert revoked == 1


def test_health_stays_responsive_while_a_password_hash_is_running(client, monkeypatch):
    import app.routes.auth as auth_routes

    real_hash = auth_routes.hash_password
    started = threading.Event()

    def slow_hash(password: str) -> str:
        started.set()
        time.sleep(0.4)
        return real_hash(password)

    monkeypatch.setattr(auth_routes, "hash_password", slow_hash)
    result: dict[str, object] = {}

    def register() -> None:
        result["response"] = client.post(
            "/api/v1/auth/register",
            json={"email": "slow@example.com", "password": DEFAULT_PASSWORD},
        )

    worker = threading.Thread(target=register)
    worker.start()
    assert started.wait(2.0), "register request did not start hashing"

    began = time.perf_counter()
    health = client.get("/healthz")
    elapsed = time.perf_counter() - began
    worker.join(timeout=5.0)

    assert health.status_code == 200
    response = result["response"]
    assert getattr(response, "status_code", None) == 201
    # With hashing on the event loop this would wait at least 400 ms.
    assert elapsed < 0.25, f"/healthz was blocked for {elapsed:.3f}s during password hashing"


def test_expired_token_is_rejected(client):
    registered = register_user(client)
    token_hash = hashlib.sha256(registered["token"].encode()).hexdigest()
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(
            """
            UPDATE api_tokens
            SET created_at = now() - interval '2 days', expires_at = now() - interval '1 day'
            WHERE token_hash = %s
            """,
            (token_hash,),
        )

    response = client.get("/api/v1/me", headers=auth_headers(registered["token"]))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"
