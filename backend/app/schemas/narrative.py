"""Narrative edit requests. Amounts are not part of this contract."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

NarrativeAction = Literal["edit", "reset"]

BODY_MAX = 20000


class NarrativeWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section_id: str = Field(min_length=1, max_length=80)
    body: str = Field(min_length=1, max_length=BODY_MAX)
    row_version: int = Field(ge=0)
    confirm_digits: bool = False


class NarrativeReset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section_id: str = Field(min_length=1, max_length=80)
    row_version: int = Field(ge=1)


class NarrativeSectionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section_id: str
    generated: str
    body: str
    edited: bool
    row_version: int
    editable: bool
    digit_flag: bool
    carried_notice: str | None = None


class NarrativeHistoryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    section_id: str
    action: NarrativeAction
    previous_text: str | None
    new_text: str | None
    changed_by: str | None
    changed_at: datetime


class NarrativePageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: uuid.UUID | None
    writable: bool
    sections: list[NarrativeSectionOut]
    wording_banner: str
