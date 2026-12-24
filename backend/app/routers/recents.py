"""Recents — the signed-in user's recently changed items.

Derived from the append-only audit log, so it shows items the user changed,
never items they only opened. Scoped to the caller's practice at the
application layer and under RLS, and to the caller's own user id: one
practice member never sees another member's list.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import AuthContext, get_db_session, require_reader
from app.schemas.recents import RecentItemResponse, RecentsResponse
from app.services.recents import DEFAULT_ITEMS, MAX_ITEMS, load_recent_changes

router = APIRouter(prefix="/recents", tags=["recents"])


@router.get("", response_model=RecentsResponse)
async def get_recents(
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=MAX_ITEMS)] = DEFAULT_ITEMS,
) -> RecentsResponse:
    items = await load_recent_changes(
        session, org_id=auth.org_id, user_id=auth.user_id, limit=limit
    )
    return RecentsResponse(
        note="This list shows items you changed, not items you only opened.",
        items=[
            RecentItemResponse(
                entity_type=item.entity_type,
                entity_id=item.entity_id,
                action=item.action,
                changed_at=item.changed_at,
                label=item.label,
                client_id=item.client_id,
                year_end_id=item.year_end_id,
            )
            for item in items
        ]
    )
