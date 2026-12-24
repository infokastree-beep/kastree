"""Recents response schemas."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel


class RecentItemResponse(BaseModel):
    entity_type: str
    entity_id: uuid.UUID
    action: str
    changed_at: datetime
    label: str
    client_id: uuid.UUID | None
    year_end_id: uuid.UUID | None


class RecentsResponse(BaseModel):
    # Derived from the audit log: only changes this user made appear here,
    # never items they only opened. The UI must say so too.
    note: str
    items: list[RecentItemResponse]
