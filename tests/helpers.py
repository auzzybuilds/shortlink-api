from typing import Any

DEFAULT_PASSWORD = "correct-horse-battery"


def register_user(
    client: Any,
    email: str = "avery@example.com",
    password: str = DEFAULT_PASSWORD,
) -> dict[str, Any]:
    response = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert response.status_code == 201, response.text
    return response.json()


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def create_link(
    client: Any,
    token: str,
    long_url: str = "https://example.com/some/page",
    **extra: Any,
) -> dict[str, Any]:
    payload = {"long_url": long_url, **extra}
    response = client.post("/api/v1/links", json=payload, headers=auth_headers(token))
    assert response.status_code == 201, response.text
    return response.json()
