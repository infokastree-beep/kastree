"""Last editor of each document section."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class SectionChangeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section_id: str
    changed_by: str | None
    changed_at: datetime
    action: str


class SectionChangesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sections: list[SectionChangeOut]
