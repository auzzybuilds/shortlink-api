from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from psycopg import AsyncConnection

from app.db import get_conn
from app.errors import APIError
from app.security import SLUG_PATTERN

router = APIRouter(tags=["redirect"])


@router.get("/{slug}", include_in_schema=False)
async def redirect(
    slug: str,
    request: Request,
    conn: Annotated[AsyncConnection[dict[str, Any]], Depends(get_conn)],
) -> RedirectResponse:
    lookup_slug = slug.lower()
    if len(lookup_slug) > 64 or not SLUG_PATTERN.fullmatch(lookup_slug):
        raise APIError(404, "link_not_found", "Link not found.")

    async with conn.transaction():
        cursor = await conn.execute(
            """
            SELECT id, long_url, is_active,
                   (expires_at IS NOT NULL AND expires_at <= now()) AS expired
            FROM links
            WHERE slug = %s
            FOR KEY SHARE
            """,
            (lookup_slug,),
        )
        link = await cursor.fetchone()
        if link is None:
            raise APIError(404, "link_not_found", "Link not found.")
        if not link["is_active"] or link["expired"]:
            raise APIError(410, "link_unavailable", "This link is no longer available.")

        referrer = (request.headers.get("referer") or "")[:512] or None
        user_agent = (request.headers.get("user-agent") or "")[:512] or None
        await conn.execute(
            "INSERT INTO link_clicks (link_id, referrer, user_agent) VALUES (%s, %s, %s)",
            (link["id"], referrer, user_agent),
        )

    return RedirectResponse(
        url=link["long_url"],
        status_code=302,
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
    )
