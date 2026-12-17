import base64
import binascii
import json
from datetime import datetime, timezone
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation

from app.config import Settings
from app.db import get_conn
from app.deps import AuthContext, get_app_settings, get_current_auth
from app.errors import APIError
from app.schemas import (
    DailyClicks,
    LinkCreate,
    LinkListOut,
    LinkOut,
    LinkStatsOut,
    LinkUpdate,
    RecentClick,
)
from app.security import generate_slug, new_id

router = APIRouter(prefix="/api/v1/links", tags=["links"])

_LINK_COLUMNS = """
    l.id, l.slug, l.long_url, l.is_active, l.expires_at, l.created_at, l.updated_at,
    (SELECT count(*) FROM link_clicks c WHERE c.link_id = l.id)::bigint AS click_count
"""


def _encode_cursor(created_at: datetime, link_id: UUID) -> str:
    raw = json.dumps(
        {"created_at": created_at.astimezone(timezone.utc).isoformat(), "id": str(link_id)},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or set(data) != {"created_at", "id"}:
            raise ValueError("unexpected cursor shape")
        created_at = datetime.fromisoformat(data["created_at"])
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError("cursor timestamp needs a timezone")
        link_id = UUID(data["id"])
    except (ValueError, TypeError, KeyError, binascii.Error, UnicodeError, json.JSONDecodeError) as exc:
        raise APIError(400, "invalid_cursor", "The pagination cursor is invalid.") from exc
    return created_at, link_id


def _serialize_link(row: dict[str, Any], base_url: str) -> LinkOut:
    return LinkOut(
        id=str(row["id"]),
        slug=row["slug"],
        long_url=row["long_url"],
        short_url=f"{base_url.rstrip('/')}/{row['slug']}",
        is_active=row["is_active"],
        expires_at=row["expires_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        click_count=int(row["click_count"]),
    )


async def _fetch_link(
    conn: AsyncConnection[dict[str, Any]], user_id: UUID, link_id: UUID
) -> dict[str, Any]:
    cursor = await conn.execute(
        f"SELECT {_LINK_COLUMNS} FROM links l WHERE l.user_id = %s AND l.id = %s",
        (user_id, link_id),
    )
    row = await cursor.fetchone()
    if row is None:
        raise APIError(404, "link_not_found", "Link not found.")
    return row


@router.post("", response_model=LinkOut, status_code=status.HTTP_201_CREATED)
async def create_link(
    payload: LinkCreate,
    response: Response,
    auth: Annotated[AuthContext, Depends(get_current_auth)],
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LinkOut:
    requested_slug = payload.slug
    long_url = str(payload.long_url)
    attempts = 1 if requested_slug else 5

    for _ in range(attempts):
        slug = requested_slug or generate_slug()
        try:
            async with conn.transaction():
                cursor = await conn.execute(
                    """
                    INSERT INTO links (id, user_id, slug, long_url, expires_at)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id, slug, long_url, is_active, expires_at, created_at, updated_at
                    """,
                    (new_id(), auth.user_id, slug, long_url, payload.expires_at),
                )
                row = await cursor.fetchone()
            assert row is not None
            row["click_count"] = 0
            created = _serialize_link(row, settings.public_base_url)
            response.headers["Location"] = f"/api/v1/links/{created.id}"
            return created
        except UniqueViolation as exc:
            if exc.diag.constraint_name != "links_slug_unique":
                raise
            if requested_slug:
                raise APIError(409, "slug_taken", "That custom slug is already in use.") from exc
            continue

    raise APIError(503, "slug_generation_failed", "Could not generate a unique slug. Try again.")


@router.get("", response_model=LinkListOut)
async def list_links(
    auth: Annotated[AuthContext, Depends(get_current_auth)],
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> LinkListOut:
    params: list[Any] = [auth.user_id]
    where_cursor = ""
    if cursor is not None:
        created_at, link_id = _decode_cursor(cursor)
        where_cursor = "AND (l.created_at, l.id) < (%s, %s)"
        params.extend([created_at, link_id])
    params.append(limit + 1)

    result = await conn.execute(
        f"""
        SELECT {_LINK_COLUMNS}
        FROM links l
        WHERE l.user_id = %s {where_cursor}
        ORDER BY l.created_at DESC, l.id DESC
        LIMIT %s
        """,
        params,
    )
    rows = await result.fetchall()
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = _encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None

    return LinkListOut(
        items=[_serialize_link(row, settings.public_base_url) for row in page],
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/{link_id}", response_model=LinkOut)
async def get_link(
    link_id: UUID,
    auth: Annotated[AuthContext, Depends(get_current_auth)],
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LinkOut:
    row = await _fetch_link(conn, auth.user_id, link_id)
    return _serialize_link(row, settings.public_base_url)


@router.patch("/{link_id}", response_model=LinkOut)
async def update_link(
    link_id: UUID,
    payload: LinkUpdate,
    auth: Annotated[AuthContext, Depends(get_current_auth)],
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LinkOut:
    fields = payload.model_fields_set
    if not fields:
        raise APIError(400, "empty_update", "Send at least one of long_url, is_active or expires_at.")

    updates: list[str] = []
    params: list[Any] = []
    if "long_url" in fields:
        if payload.long_url is None:
            raise APIError(422, "validation_error", "long_url must be a URL, not null.")
        updates.append("long_url = %s")
        params.append(str(payload.long_url))
    if "is_active" in fields:
        if payload.is_active is None:
            raise APIError(422, "validation_error", "is_active must be a boolean, not null.")
        updates.append("is_active = %s")
        params.append(payload.is_active)
    if "expires_at" in fields:
        updates.append("expires_at = %s")
        params.append(payload.expires_at)

    updates.append("updated_at = now()")
    params.extend([auth.user_id, link_id])
    async with conn.transaction():
        cursor = await conn.execute(
            f"UPDATE links SET {', '.join(updates)} WHERE user_id = %s AND id = %s RETURNING id",
            params,
        )
        updated = await cursor.fetchone()
        if updated is None:
            raise APIError(404, "link_not_found", "Link not found.")
        row = await _fetch_link(conn, auth.user_id, link_id)
    return _serialize_link(row, settings.public_base_url)


@router.delete("/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_link(
    link_id: UUID,
    auth: Annotated[AuthContext, Depends(get_current_auth)],
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
) -> Response:
    async with conn.transaction():
        cursor = await conn.execute(
            "DELETE FROM links WHERE user_id = %s AND id = %s RETURNING id",
            (auth.user_id, link_id),
        )
        deleted = await cursor.fetchone()
    if deleted is None:
        raise APIError(404, "link_not_found", "Link not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{link_id}/stats", response_model=LinkStatsOut)
async def link_stats(
    link_id: UUID,
    auth: Annotated[AuthContext, Depends(get_current_auth)],
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
) -> LinkStatsOut:
    await _fetch_link(conn, auth.user_id, link_id)

    totals_cursor = await conn.execute(
        """
        SELECT count(*)::bigint AS click_count, max(clicked_at) AS last_clicked_at
        FROM link_clicks
        WHERE link_id = %s
        """,
        (link_id,),
    )
    totals = await totals_cursor.fetchone()
    assert totals is not None

    daily_cursor = await conn.execute(
        """
        SELECT (date_trunc('day', clicked_at AT TIME ZONE 'UTC'))::date AS day, count(*)::bigint AS clicks
        FROM link_clicks
        WHERE link_id = %s AND clicked_at >= now() - interval '30 days'
        GROUP BY 1
        ORDER BY 1
        """,
        (link_id,),
    )
    daily_rows = await daily_cursor.fetchall()

    recent_cursor = await conn.execute(
        """
        SELECT clicked_at, referrer, user_agent
        FROM link_clicks
        WHERE link_id = %s
        ORDER BY clicked_at DESC, id DESC
        LIMIT 10
        """,
        (link_id,),
    )
    recent_rows = await recent_cursor.fetchall()

    return LinkStatsOut(
        link_id=str(link_id),
        click_count=int(totals["click_count"]),
        last_clicked_at=totals["last_clicked_at"],
        clicks_by_day=[DailyClicks(day=row["day"], clicks=int(row["clicks"])) for row in daily_rows],
        recent_clicks=[
            RecentClick(
                clicked_at=row["clicked_at"],
                referrer=row["referrer"],
                user_agent=row["user_agent"],
            )
            for row in recent_rows
        ],
    )
