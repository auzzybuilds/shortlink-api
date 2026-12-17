from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import AsyncConnection

from app.config import Settings
from app.db import get_conn
from app.errors import APIError
from app.security import hash_token

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="Token returned by POST /api/v1/auth/register or POST /api/v1/auth/login.",
)


@dataclass(frozen=True)
class AuthContext:
    user_id: UUID
    token_id: UUID
    email: str
    user_created_at: datetime


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_current_auth(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
) -> AuthContext:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise APIError(
            401,
            "missing_token",
            "Authentication required. Send Authorization: Bearer <token>.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials.strip()
    if not token or len(token) > 256:
        raise APIError(
            401,
            "invalid_token",
            "The access token is invalid or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_hash = hash_token(token)
    cursor = await conn.execute(
        """
        SELECT t.id AS token_id, t.user_id, u.email, u.created_at AS user_created_at
        FROM api_tokens t
        JOIN users u ON u.id = t.user_id
        WHERE t.token_hash = %s
          AND t.revoked_at IS NULL
          AND t.expires_at > now()
        """,
        (token_hash,),
    )
    row = await cursor.fetchone()
    if row is None:
        raise APIError(
            401,
            "invalid_token",
            "The access token is invalid or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Per-token limiting happens only after the token is verified. Unverified
    # bearer values never get their own bucket, so random tokens cannot bypass
    # the per-IP API limit applied in the request middleware.
    token_limiter = request.app.state.limiters.get("api_token")
    if token_limiter is not None:
        token_rate = token_limiter.check(token_hash)
        if not token_rate.allowed:
            raise APIError(
                429,
                "rate_limited",
                "Too many requests. Try again later.",
                headers={
                    "RateLimit-Limit": str(token_rate.limit),
                    "RateLimit-Remaining": "0",
                    "RateLimit-Reset": str(token_rate.reset_seconds),
                    "Retry-After": str(token_rate.retry_after),
                },
            )
        request.state.token_rate_result = token_rate

    return AuthContext(
        user_id=row["user_id"],
        token_id=row["token_id"],
        email=row["email"],
        user_created_at=row["user_created_at"],
    )
