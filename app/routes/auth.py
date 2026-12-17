from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from fastapi.concurrency import run_in_threadpool
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation

from app.config import Settings
from app.db import get_conn
from app.deps import AuthContext, get_app_settings, get_current_auth
from app.errors import APIError
from app.schemas import AuthResponse, LoginRequest, RegisterRequest, UserOut
from app.security import (
    generate_token,
    hash_password,
    hash_token,
    new_id,
    password_needs_rehash,
    verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
me_router = APIRouter(prefix="/api/v1", tags=["auth"])


async def _issue_token(
    conn: AsyncConnection[dict[str, Any]], user_id: Any, ttl_days: int
) -> tuple[str, datetime]:
    token = generate_token()
    cursor = await conn.execute(
        """
        INSERT INTO api_tokens (id, user_id, token_hash, expires_at)
        VALUES (%s, %s, %s, now() + (%s * interval '1 day'))
        RETURNING expires_at
        """,
        (new_id(), user_id, hash_token(token), ttl_days),
    )
    row = await cursor.fetchone()
    assert row is not None
    return token, row["expires_at"]


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegisterRequest,
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthResponse:
    email = str(payload.email).strip().lower()
    # Argon2id is CPU and memory heavy; run it off the event loop thread.
    password_hash = await run_in_threadpool(hash_password, payload.password)
    user_id = new_id()
    try:
        async with conn.transaction():
            cursor = await conn.execute(
                "INSERT INTO users (id, email, password_hash) VALUES (%s, %s, %s) RETURNING id, email, created_at",
                (user_id, email, password_hash),
            )
            user = await cursor.fetchone()
            assert user is not None
            token, expires_at = await _issue_token(conn, user["id"], settings.token_ttl_days)
    except UniqueViolation as exc:
        if exc.diag.constraint_name == "users_email_unique":
            raise APIError(409, "email_taken", "An account with this email already exists.") from exc
        raise

    return AuthResponse(
        user=UserOut(id=str(user["id"]), email=user["email"], created_at=user["created_at"]),
        token=token,
        expires_at=expires_at,
    )


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest,
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthResponse:
    email = str(payload.email).strip().lower()
    cursor = await conn.execute(
        "SELECT id, email, password_hash, created_at FROM users WHERE email = %s",
        (email,),
    )
    user = await cursor.fetchone()
    password_ok = await run_in_threadpool(
        verify_password, payload.password, user["password_hash"] if user else None
    )
    if user is None or not password_ok:
        raise APIError(401, "invalid_credentials", "Email or password is incorrect.")
    new_hash: str | None = None
    if await run_in_threadpool(password_needs_rehash, user["password_hash"]):
        # Upgrade old hashes after a successful login when Argon2 settings change.
        new_hash = await run_in_threadpool(hash_password, payload.password)
    async with conn.transaction():
        if new_hash is not None:
            await conn.execute(
                "UPDATE users SET password_hash = %s WHERE id = %s",
                (new_hash, user["id"]),
            )
        token, expires_at = await _issue_token(conn, user["id"], settings.token_ttl_days)
    return AuthResponse(
        user=UserOut(id=str(user["id"]), email=user["email"], created_at=user["created_at"]),
        token=token,
        expires_at=expires_at,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    auth: Annotated[AuthContext, Depends(get_current_auth)],
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
) -> Response:
    async with conn.transaction():
        await conn.execute(
            "UPDATE api_tokens SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
            (auth.token_id,),
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@me_router.get("/me", response_model=UserOut)
async def me(auth: Annotated[AuthContext, Depends(get_current_auth)]) -> UserOut:
    return UserOut(id=str(auth.user_id), email=auth.email, created_at=auth.user_created_at)
