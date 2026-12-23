"""Narrative overrides and the append-only history of those edits.

Statement amounts are not stored here. A closed draft refuses writes.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class NarrativeOverride(Base):
    __tablename__ = "findraft_narrative_overrides"
    __table_args__ = (
        UniqueConstraint(
            "draft_version_id",
            "section_id",
            name="findraft_narrative_overrides_section_key",
        ),
        ForeignKeyConstraint(
            ["org_id", "company_id"],
            ["companies.org_id", "companies.id"],
            name="findraft_narrative_overrides_company_fk",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["draft_version_id", "org_id", "company_id"],
            [
                "findraft_draft_versions.id",
                "findraft_draft_versions.org_id",
                "findraft_draft_versions.company_id",
            ],
            name="findraft_narrative_overrides_draft_fk",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "char_length(section_id) BETWEEN 1 AND 80",
            name="findraft_narrative_overrides_section_check",
        ),
        CheckConstraint(
            "char_length(body) BETWEEN 1 AND 20000",
            name="findraft_narrative_overrides_body_check",
        ),
        CheckConstraint(
            "row_version >= 1",
            name="findraft_narrative_overrides_row_version_check",
        ),
        Index("idx_findraft_narrative_overrides_org_id", "org_id"),
        Index("idx_findraft_narrative_overrides_draft_id", "draft_version_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organisations.id", ondelete="CASCADE"),
        nullable=False,
    )
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    draft_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    section_id: Mapped[str] = mapped_column(String(80), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    row_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class NarrativeHistory(Base):
    __tablename__ = "findraft_narrative_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "company_id"],
            ["companies.org_id", "companies.id"],
            name="findraft_narrative_history_company_fk",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["draft_version_id", "org_id", "company_id"],
            [
                "findraft_draft_versions.id",
                "findraft_draft_versions.org_id",
                "findraft_draft_versions.company_id",
            ],
            name="findraft_narrative_history_draft_fk",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "char_length(section_id) BETWEEN 1 AND 80",
            name="findraft_narrative_history_section_check",
        ),
        CheckConstraint(
            "action IN ('edit', 'reset')",
            name="findraft_narrative_history_action_check",
        ),
        CheckConstraint(
            "previous_text IS NULL OR char_length(previous_text) BETWEEN 1 AND 20000",
            name="findraft_narrative_history_previous_check",
        ),
        CheckConstraint(
            "("
            "action = 'edit' AND new_text IS NOT NULL "
            "AND char_length(new_text) BETWEEN 1 AND 20000"
            ") OR (action = 'reset' AND new_text IS NULL)",
            name="findraft_narrative_history_new_check",
        ),
        Index("idx_findraft_narrative_history_org_id", "org_id"),
        Index("idx_findraft_narrative_history_draft_id", "draft_version_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organisations.id", ondelete="CASCADE"),
        nullable=False,
    )
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    draft_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    section_id: Mapped[str] = mapped_column(String(80), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    previous_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
