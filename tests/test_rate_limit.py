import pytest

from app.ratelimit import SlidingWindowLimiter
from tests.helpers import auth_headers, create_link, register_user


def test_auth_endpoints_are_rate_limited_per_ip(make_client):
    client = make_client(auth_rate_limit_requests=2)
    register_user(client)
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "avery@example.com", "password": "correct-horse-battery"},
    )
    assert login.status_code == 200

    blocked = client.post(
        "/api/v1/auth/login",
        json={"email": "avery@example.com", "password": "correct-horse-battery"},
    )
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["error"]["code"] == "rate_limited"
    assert body["request_id"] == blocked.headers["X-Request-ID"]
    assert blocked.headers["RateLimit-Limit"] == "2"
    assert blocked.headers["RateLimit-Remaining"] == "0"
    assert blocked.headers["Retry-After"].isdigit()
    assert int(blocked.headers["Retry-After"]) >= 1
    assert int(blocked.headers["RateLimit-Reset"]) >= 1


def test_api_token_rate_limit_is_keyed_by_verified_token(make_client):
    client = make_client(
        rate_limit_requests=1,
        api_ip_rate_limit_requests=100,
        auth_rate_limit_requests=100,
    )
    first = register_user(client, email="first@example.com")
    second = register_user(client, email="second@example.com")

    first_ok = client.get("/api/v1/me", headers=auth_headers(first["token"]))
    assert first_ok.status_code == 200
    assert first_ok.headers["RateLimit-Limit"] == "1"
    assert first_ok.headers["RateLimit-Remaining"] == "0"

    first_blocked = client.get("/api/v1/me", headers=auth_headers(first["token"]))
    assert first_blocked.status_code == 429
    assert first_blocked.json()["error"]["code"] == "rate_limited"
    assert first_blocked.headers["RateLimit-Limit"] == "1"
    assert first_blocked.headers["RateLimit-Remaining"] == "0"
    assert int(first_blocked.headers["Retry-After"]) >= 1

    second_ok = client.get("/api/v1/me", headers=auth_headers(second["token"]))
    assert second_ok.status_code == 200
    assert second_ok.headers["RateLimit-Remaining"] == "0"


def test_unverified_bearer_tokens_cannot_bypass_the_api_ip_limit(make_client):
    client = make_client(
        rate_limit_requests=100,
        api_ip_rate_limit_requests=2,
        auth_rate_limit_requests=100,
    )
    user = register_user(client)

    for index in range(2):
        response = client.get("/api/v1/me", headers=auth_headers(f"slk_random-{index}"))
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_token"

    blocked = client.get("/api/v1/me", headers=auth_headers(user["token"]))
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert blocked.headers["RateLimit-Limit"] == "2"
    assert blocked.headers["RateLimit-Remaining"] == "0"
    assert int(blocked.headers["Retry-After"]) >= 1


def test_redirect_rate_limit_does_not_record_a_click(make_client):
    client = make_client(redirect_rate_limit_requests=2)
    user = register_user(client)
    headers = auth_headers(user["token"])
    link = create_link(client, user["token"], slug="limited-link")

    for _ in range(2):
        response = client.get("/limited-link", follow_redirects=False)
        assert response.status_code == 302

    blocked = client.get("/limited-link", follow_redirects=False)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert blocked.headers["Retry-After"].isdigit()

    stats = client.get(f"/api/v1/links/{link['id']}/stats", headers=headers)
    assert stats.status_code == 200
    assert stats.json()["click_count"] == 2


def test_sliding_window_unit_behavior():
    now = [0.0]
    limiter = SlidingWindowLimiter(2, 10, clock=lambda: now[0])
    first = limiter.check("key")
    assert first.allowed is True
    assert first.remaining == 1
    second = limiter.check("key")
    assert second.allowed is True
    assert second.remaining == 0
    denied = limiter.check("key")
    assert denied.allowed is False
    assert denied.retry_after == 10
    assert denied.remaining == 0

    now[0] = 9.5
    still_denied = limiter.check("key")
    assert still_denied.allowed is False
    assert still_denied.retry_after == 1

    now[0] = 10.0
    allowed_again = limiter.check("key")
    assert allowed_again.allowed is True
    assert allowed_again.remaining == 1
    assert limiter.check("other-key").allowed is True

    with pytest.raises(ValueError):
        SlidingWindowLimiter(0, 10)
    with pytest.raises(ValueError):
        SlidingWindowLimiter(1, 0)


def test_limiter_evicts_keys_instead_of_growing_forever():
    now = [0.0]
    limiter = SlidingWindowLimiter(5, 10, clock=lambda: now[0], max_keys=3)
    for key in ("a", "b", "c", "d", "e"):
        assert limiter.check(key).allowed is True
        now[0] += 1
    assert len(limiter._events) <= 3


def test_limiter_keeps_an_active_key_when_idle_keys_are_present():
    now = [0.0]
    limiter = SlidingWindowLimiter(5, 10, clock=lambda: now[0], max_keys=2)
    assert limiter.check("active").allowed is True
    now[0] = 1.0
    assert limiter.check("idle").allowed is True
    now[0] = 2.0
    assert limiter.check("active").allowed is True  # refresh recency
    now[0] = 3.0
    assert limiter.check("new-key").allowed is True
    assert "active" in limiter._events
    assert "new-key" in limiter._events
    assert "idle" not in limiter._events


def test_forwarded_for_is_ignored_unless_proxy_headers_are_enabled(make_client):
    client = make_client(redirect_rate_limit_requests=1)
    user = register_user(client)
    create_link(client, user["token"], slug="proxy-default")

    first = client.get("/proxy-default", headers={"X-Forwarded-For": "198.51.100.1"}, follow_redirects=False)
    second = client.get("/proxy-default", headers={"X-Forwarded-For": "198.51.100.2"}, follow_redirects=False)
    assert first.status_code == 302
    assert second.status_code == 429


def test_enabled_proxy_headers_use_the_last_forwarded_address(make_client):
    client = make_client(redirect_rate_limit_requests=1, trust_proxy_headers=True)
    user = register_user(client)
    create_link(client, user["token"], slug="proxy-aware")

    first = client.get(
        "/proxy-aware",
        headers={"X-Forwarded-For": "198.51.100.99, 203.0.113.10"},
        follow_redirects=False,
    )
    same_client = client.get(
        "/proxy-aware",
        headers={"X-Forwarded-For": "203.0.113.10"},
        follow_redirects=False,
    )
    other_client = client.get(
        "/proxy-aware",
        headers={"X-Forwarded-For": "203.0.113.11"},
        follow_redirects=False,
    )
    assert first.status_code == 302
    assert same_client.status_code == 429
    assert other_client.status_code == 302


def test_invalid_forwarded_for_falls_back_to_the_peer_address(make_client):
    client = make_client(redirect_rate_limit_requests=1, trust_proxy_headers=True)
    user = register_user(client)
    create_link(client, user["token"], slug="proxy-invalid")

    first = client.get(
        "/proxy-invalid", headers={"X-Forwarded-For": "not-an-ip"}, follow_redirects=False
    )
    second = client.get(
        "/proxy-invalid", headers={"X-Forwarded-For": "also-bad"}, follow_redirects=False
    )
    assert first.status_code == 302
    assert second.status_code == 429
