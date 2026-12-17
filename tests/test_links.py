from datetime import datetime, timedelta, timezone

import psycopg

from tests.conftest import TEST_DATABASE_URL
from tests.helpers import auth_headers, create_link, register_user


def future_iso(hours: int = 24) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def test_create_link_requires_authentication(client):
    response = client.post("/api/v1/links", json={"long_url": "https://example.com/page"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_token"


def test_create_link_with_generated_and_custom_slug(client):
    user = register_user(client)
    headers = auth_headers(user["token"])

    generated = client.post(
        "/api/v1/links",
        json={"long_url": "https://example.com/some/page"},
        headers=headers,
    )
    assert generated.status_code == 201
    link = generated.json()
    assert generated.headers["location"] == f"/api/v1/links/{link['id']}"
    assert len(link["slug"]) == 7
    assert link["short_url"] == f"http://localhost:8000/{link['slug']}"
    assert link["long_url"] == "https://example.com/some/page"
    assert link["click_count"] == 0
    assert link["is_active"] is True
    assert link["expires_at"] is None

    expires_at = future_iso()
    custom = client.post(
        "/api/v1/links",
        json={
            "long_url": "https://example.org/docs",
            "slug": "My-Docs",
            "expires_at": expires_at,
        },
        headers=headers,
    )
    assert custom.status_code == 201
    body = custom.json()
    assert body["slug"] == "my-docs"
    assert body["short_url"] == "http://localhost:8000/my-docs"
    assert body["expires_at"] is not None


def test_duplicate_slug_returns_409(client):
    first = register_user(client, email="first@example.com")
    second = register_user(client, email="second@example.com")
    create_link(client, first["token"], slug="shared-slug")

    duplicate = client.post(
        "/api/v1/links",
        json={"long_url": "https://example.com/other", "slug": "shared-slug"},
        headers=auth_headers(second["token"]),
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "slug_taken"


def test_link_input_validation(client):
    user = register_user(client)
    headers = auth_headers(user["token"])
    long_tail = "a" * 2100
    naive_time = (datetime.now() + timedelta(days=1)).isoformat()
    past_time = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()

    bad_payloads = [
        {"long_url": "ftp://example.com/file"},
        {"long_url": "javascript:alert(1)"},
        {"long_url": f"https://example.com/{long_tail}"},
        {"long_url": "https://example.com/page", "slug": "a"},
        {"long_url": "https://example.com/page", "slug": "bad_slug"},
        {"long_url": "https://example.com/page", "slug": "trailing-"},
        {"long_url": "https://example.com/page", "slug": "healthz"},
        {"long_url": "https://example.com/page", "expires_at": past_time},
        {"long_url": "https://example.com/page", "expires_at": naive_time},
        {"long_url": "https://example.com/page", "unexpected": "field"},
    ]
    for payload in bad_payloads:
        response = client.post("/api/v1/links", json=payload, headers=headers)
        assert response.status_code == 422, payload
        assert response.json()["error"]["code"] == "validation_error"


def test_pagination_returns_all_links_once_and_hides_other_users(client):
    first = register_user(client, email="first@example.com")
    second = register_user(client, email="second@example.com")
    headers = auth_headers(first["token"])
    for index in range(5):
        create_link(client, first["token"], long_url=f"https://example.com/page-{index}", slug=f"slug-{index}")

    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        response = client.get("/api/v1/links", params=params, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        pages += 1
        seen.extend(item["slug"] for item in body["items"])
        assert len(body["items"]) <= 2
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        assert body["next_cursor"]
        cursor = body["next_cursor"]
        assert pages < 10

    assert pages == 3
    assert sorted(seen) == [f"slug-{index}" for index in range(5)]
    assert len(seen) == len(set(seen))

    other_list = client.get("/api/v1/links", headers=auth_headers(second["token"]))
    assert other_list.status_code == 200
    assert other_list.json() == {"items": [], "next_cursor": None, "has_more": False}

    bad_cursor = client.get("/api/v1/links", params={"cursor": "not-a-cursor"}, headers=headers)
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["error"]["code"] == "invalid_cursor"

    for limit in (0, 101):
        bad_limit = client.get("/api/v1/links", params={"limit": limit}, headers=headers)
        assert bad_limit.status_code == 422


def test_link_ownership_is_enforced_on_every_private_route(client):
    owner = register_user(client, email="owner@example.com")
    other = register_user(client, email="other@example.com")
    link = create_link(client, owner["token"], slug="private-link")
    other_headers = auth_headers(other["token"])
    link_id = link["id"]

    calls = [
        ("get", client.get(f"/api/v1/links/{link_id}", headers=other_headers)),
        ("patch", client.patch(f"/api/v1/links/{link_id}", json={"is_active": False}, headers=other_headers)),
        ("stats", client.get(f"/api/v1/links/{link_id}/stats", headers=other_headers)),
        ("delete", client.delete(f"/api/v1/links/{link_id}", headers=other_headers)),
    ]
    for name, response in calls:
        assert response.status_code == 404, (name, response.text)
        assert response.json()["error"]["code"] == "link_not_found"

    still_there = client.get(f"/api/v1/links/{link_id}", headers=auth_headers(owner["token"]))
    assert still_there.status_code == 200
    assert still_there.json()["slug"] == "private-link"

    public_redirect = client.get("/private-link", follow_redirects=False)
    assert public_redirect.status_code == 302


def test_get_patch_and_delete_link(client):
    user = register_user(client)
    headers = auth_headers(user["token"])
    link = create_link(client, user["token"], slug="patch-me")
    link_id = link["id"]

    fetched = client.get(f"/api/v1/links/{link_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["id"] == link_id

    expires_at = future_iso()
    updated = client.patch(
        f"/api/v1/links/{link_id}",
        json={
            "long_url": "https://example.org/new-destination",
            "is_active": False,
            "expires_at": expires_at,
        },
        headers=headers,
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["long_url"] == "https://example.org/new-destination"
    assert body["is_active"] is False
    assert body["expires_at"] is not None

    cleared = client.patch(f"/api/v1/links/{link_id}", json={"expires_at": None}, headers=headers)
    assert cleared.status_code == 200
    assert cleared.json()["expires_at"] is None

    empty = client.patch(f"/api/v1/links/{link_id}", json={}, headers=headers)
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "empty_update"

    for bad_update in ({"is_active": None}, {"long_url": None}, {"long_url": "not a url"}):
        response = client.patch(f"/api/v1/links/{link_id}", json=bad_update, headers=headers)
        assert response.status_code == 422, bad_update
        assert response.json()["error"]["code"] == "validation_error"

    deleted = client.delete(f"/api/v1/links/{link_id}", headers=headers)
    assert deleted.status_code == 204
    assert deleted.content == b""
    missing = client.get(f"/api/v1/links/{link_id}", headers=headers)
    assert missing.status_code == 404


def test_redirect_records_clicks_and_stats(client):
    user = register_user(client)
    headers = auth_headers(user["token"])
    link = create_link(
        client,
        user["token"],
        long_url="https://example.com/landing?ref=abc",
        slug="launch-2026",
    )
    link_id = link["id"]

    response = client.get(
        "/launch-2026",
        follow_redirects=False,
        headers={"referer": "https://news.example/", "user-agent": "ShortLinkTest/1.0"},
    )
    assert response.status_code == 302
    assert response.headers["location"] == "https://example.com/landing?ref=abc"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-robots-tag"] == "noindex"

    second = client.get("/LAUNCH-2026", follow_redirects=False)
    assert second.status_code == 302

    stats = client.get(f"/api/v1/links/{link_id}/stats", headers=headers)
    assert stats.status_code == 200
    body = stats.json()
    assert body["link_id"] == link_id
    assert body["click_count"] == 2
    assert body["last_clicked_at"] is not None
    assert sum(day["clicks"] for day in body["clicks_by_day"]) == 2
    assert len(body["recent_clicks"]) == 2
    stored_agents = {click["user_agent"] for click in body["recent_clicks"]}
    assert "ShortLinkTest/1.0" in stored_agents
    stored_referrers = {click["referrer"] for click in body["recent_clicks"]}
    assert "https://news.example/" in stored_referrers

    listed = client.get("/api/v1/links", headers=headers).json()["items"][0]
    assert listed["click_count"] == 2


def test_redirect_handles_disabled_expired_unknown_and_deleted_links(client):
    user = register_user(client)
    headers = auth_headers(user["token"])
    link = create_link(client, user["token"], slug="temporary-link")
    link_id = link["id"]

    stats_empty = client.get(f"/api/v1/links/{link_id}/stats", headers=headers).json()
    assert stats_empty["click_count"] == 0
    assert stats_empty["last_clicked_at"] is None
    assert stats_empty["clicks_by_day"] == []
    assert stats_empty["recent_clicks"] == []

    client.patch(f"/api/v1/links/{link_id}", json={"is_active": False}, headers=headers)
    disabled = client.get("/temporary-link", follow_redirects=False)
    assert disabled.status_code == 410
    assert disabled.json()["error"]["code"] == "link_unavailable"

    client.patch(f"/api/v1/links/{link_id}", json={"is_active": True}, headers=headers)
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(
            "UPDATE links SET expires_at = now() - interval '1 minute' WHERE id = %s",
            (link_id,),
        )
    expired = client.get("/temporary-link", follow_redirects=False)
    assert expired.status_code == 410
    assert expired.json()["error"]["code"] == "link_unavailable"

    for path in ("/does-not-exist", "/bad_slug", "/" + "a" * 80):
        missing = client.get(path, follow_redirects=False)
        assert missing.status_code == 404, path
        assert missing.json()["error"]["code"] == "link_not_found"

    client.delete(f"/api/v1/links/{link_id}", headers=headers)
    deleted = client.get("/temporary-link", follow_redirects=False)
    assert deleted.status_code == 404
