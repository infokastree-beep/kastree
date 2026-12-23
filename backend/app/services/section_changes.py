"""Last change of each document section, read from the audit log.

The log is the source. This module does not write a fact, and it does not
change FINAL.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_log import AuditLog
from app.models.user import User
from findraft.models.year_end import YearEnd

# One audit action can touch more than one printed section.
_ACTION_SECTIONS: dict[str, tuple[str, ...]] = {
    "company_details_saved": ("cover", "directors-info"),
    "company_legal_form_set": ("cover", "directors-info"),
    "currency_confirmed": ("cover", "directors-info"),
    "report_setup_saved": ("cover", "contents"),
    "report_setup_reset": ("cover", "contents"),
    "directors_report_saved": ("directors-report",),
    "compilation_report_saved": ("compilation",),
    "year_end_approval_saved": ("approval",),
    "particulars_saved": ("notes",),
    "disclosure_answered": ("notes",),
    "disclosures_marked_remaining_no": ("notes",),
    "statutory_subline_confirmed": ("income", "sofp"),
    "adjust": ("income", "sofp"),
    "audit_exemption_claimed": ("audit-exemption", "sofp"),
    "audit_exemption_conditions": ("audit-exemption", "sofp"),
    "size_eligibility_recorded": ("directors-report",),
}


@dataclass(frozen=True)
class SectionChange:
    section_id: str
    changed_by: str | None
    changed_at: datetime
    action: str


async def last_section_changes(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end: YearEnd,
    company_id: uuid.UUID,
) -> tuple[SectionChange, ...]:
    """Newest matching audit row for each document section."""
    rows = (
        await session.execute(
            select(AuditLog, User.email)
            .outerjoin(User, User.id == AuditLog.user_id)
            .where(
                AuditLog.org_id == org_id,
                or_(
                    AuditLog.entity_id == year_end.id,
                    AuditLog.entity_id == company_id,
                ),
                AuditLog.action.in_(tuple(_ACTION_SECTIONS)),
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.chain_seq.desc())
        )
    ).all()
    found: dict[str, SectionChange] = {}
    for row, email in rows:
        sections = _ACTION_SECTIONS.get(row.action)
        if sections is None:
            continue
        for section_id in sections:
            if section_id in found:
                continue
            found[section_id] = SectionChange(
                section_id=section_id,
                changed_by=email,
                changed_at=row.created_at,
                action=row.action,
            )
    return tuple(found[key] for key in sorted(found))
