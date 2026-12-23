"""In-place narrative overrides. Amounts stay on the engine document.

An edit stores wording for one draft and one section. History is append-only.
A digit that is not a year or a date is flagged and does not change a figure.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import aset_rls_org_id
from app.models.company import Company
from app.models.organisation import Organisation
from app.models.user import User
from app.services.audit import append_audit_log
from app.services.carried_forward import LAST_YEAR_WORDING, parse_carried_forward
from app.services.draft_inputs import disclosure_flags
from app.services.draft_workflow import closed_draft_message
from app.services.statutory_compose import (
    apply_narrative_overrides,
    compose_fact_year_end_parts,
    compose_year_end_parts,
    generated_narrative,
    rerender_year_end_html,
)
from app.services.reconciliation import ReconciliationRejected
from app.services.statutory_statements import StatutoryStatements, statements_for_adopted
from findraft.models.draft_version import DraftVersion
from findraft.models.narrative import NarrativeHistory, NarrativeOverride
from findraft.models.year_end import YearEnd

BODY_MAX = 20000
DIGIT_CONFIRM = (
    "This edit contains a figure. Confirm it before saving. "
    "Amounts stay on the statements."
)
NOT_EDITABLE = "This section is not narrative wording."
ALREADY_GENERATED = "This section is already the generated wording."
VERSION_MISMATCH = "row_version does not match"
WORDING_BANNER = (
    "The statutory wording is unreviewed and this practice reviews every output itself."
)

_PROSE_SECTIONS = frozenset({"directors-report", "compilation"})
_MONTHS = (
    "January|February|March|April|May|June|July|August|September|"
    "October|November|December"
)
_DATE_PATTERNS = (
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b"),
    re.compile(rf"\b\d{{1,2}} (?:{_MONTHS}) \d{{4}}\b"),
    re.compile(rf"\b(?:{_MONTHS}) \d{{1,2}}, \d{{4}}\b"),
)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


class NarrativeRejected(Exception):
    def __init__(self, detail: str, status_code: int = 422) -> None:
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


def unexpected_digits(text: str) -> bool:
    """True when a digit is not part of a year or a date."""
    remaining = text
    for pattern in _DATE_PATTERNS:
        remaining = pattern.sub(" ", remaining)
    remaining = _YEAR.sub(" ", remaining)
    return any(char.isdigit() for char in remaining)


def note_is_text(note: Mapping[str, object]) -> bool:
    """A text note has wording and no statement lines."""
    code = note.get("code")
    if code == "N1_POLICIES":
        return True
    lines = note.get("lines")
    body = note.get("body")
    if isinstance(lines, list) and lines:
        return False
    return isinstance(body, str) and body.strip() != ""


def editable_section_ids(sections: list[dict[str, object]]) -> tuple[str, ...]:
    found: list[str] = []
    for section in sections:
        anchor = section.get("anchor")
        if isinstance(anchor, str) and anchor in _PROSE_SECTIONS:
            found.append(anchor)
        if section.get("kind") != "notes":
            continue
        notes = section.get("notes")
        if not isinstance(notes, list):
            continue
        for note in notes:
            if isinstance(note, dict) and note_is_text(note):
                code = note.get("code")
                if isinstance(code, str):
                    found.append(f"notes:{code}")
    return tuple(found)


async def latest_draft(
    session: AsyncSession, *, org_id: uuid.UUID, year_end: YearEnd
) -> DraftVersion | None:
    await aset_rls_org_id(session, org_id)
    return (
        await session.scalars(
            select(DraftVersion)
            .where(
                DraftVersion.org_id == org_id,
                DraftVersion.year_end_id == year_end.id,
            )
            .order_by(DraftVersion.version_number.desc())
            .limit(1)
        )
    ).first()


async def override_map(
    session: AsyncSession, *, org_id: uuid.UUID, draft_id: uuid.UUID
) -> dict[str, str]:
    await aset_rls_org_id(session, org_id)
    rows = (
        await session.scalars(
            select(NarrativeOverride).where(
                NarrativeOverride.org_id == org_id,
                NarrativeOverride.draft_version_id == draft_id,
            )
        )
    ).all()
    return {row.section_id: row.body for row in rows}


async def apply_open_overrides(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end: YearEnd,
    company: Company | None,
    document: StatutoryStatements,
    html: str,
    sections: list[dict[str, object]],
    draft: DraftVersion | None,
) -> tuple[str, list[dict[str, object]]]:
    """Apply overrides on an open draft and reprint. FINAL callers do not use this."""
    if draft is None or draft.status == "final":
        return html, sections
    overrides = await override_map(session, org_id=org_id, draft_id=draft.id)
    if not overrides:
        return html, sections
    apply_narrative_overrides(sections, overrides)
    reprinted = rerender_year_end_html(
        document, year_end, sections, company=company
    )
    return reprinted, sections


async def composed_sections_for_draft(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end: YearEnd,
    company: Company,
    draft: DraftVersion,
) -> list[dict[str, object]]:
    """Generated sections before overrides. Used to decide what may be edited."""
    flags = await disclosure_flags(session, org_id=org_id, draft_id=draft.id)
    document: StatutoryStatements | None
    try:
        document = await statements_for_adopted(
            session, org_id=org_id, year_end=year_end, use_draft=draft
        )
    except ReconciliationRejected:
        document = None
    if document is not None and document.renderable and document.html is not None:
        _html, sections = compose_year_end_parts(
            document, year_end, company=company, disclosure_flags=flags
        )
        return sections
    organisation = await session.scalar(
        select(Organisation).where(Organisation.id == org_id)
    )
    placeholder = document
    if placeholder is None:
        placeholder = StatutoryStatements(
            watermark="DRAFT",
            renderable=False,
            blocked=True,
            build_error=None,
            checks=(),
            net_assets=None,
            profit=None,
            compliance_statement=None,
            sofp=(),
            income=(),
            notes=(),
            rounding_flags=(),
            html=None,
            pages=(),
            company_name=company.name,
        )
    _html, sections = compose_fact_year_end_parts(
        placeholder,
        year_end,
        company=company,
        organisation=organisation,
        disclosure_flags=flags,
    )
    return sections


def _carried_notice(year_end: YearEnd, section_id: str) -> str | None:
    record = parse_carried_forward(year_end.carried_forward)
    if record is None:
        return None
    key = f"narrative:{section_id}"
    for item in record.items:
        if item.key == key and item.state == "unconfirmed":
            return LAST_YEAR_WORDING
    return None


async def read_narrative(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end: YearEnd,
    company: Company,
) -> dict[str, object]:
    draft = await latest_draft(session, org_id=org_id, year_end=year_end)
    if draft is None:
        return {
            "draft_id": None,
            "writable": False,
            "sections": [],
            "wording_banner": WORDING_BANNER,
        }
    sections = await composed_sections_for_draft(
        session, org_id=org_id, year_end=year_end, company=company, draft=draft
    )
    overrides = await override_map(session, org_id=org_id, draft_id=draft.id)
    versions = {
        row.section_id: row.row_version
        for row in (
            await session.scalars(
                select(NarrativeOverride).where(
                    NarrativeOverride.org_id == org_id,
                    NarrativeOverride.draft_version_id == draft.id,
                )
            )
        ).all()
    }
    writable = closed_draft_message(draft) is None
    payload: list[dict[str, object]] = []
    for section_id in editable_section_ids(sections):
        generated = generated_narrative(sections, section_id) or ""
        body = overrides.get(section_id, generated)
        payload.append(
            {
                "section_id": section_id,
                "generated": generated,
                "body": body,
                "edited": section_id in overrides,
                "row_version": versions.get(section_id, 0),
                "editable": writable,
                "digit_flag": unexpected_digits(body),
                "carried_notice": _carried_notice(year_end, section_id),
            }
        )
    return {
        "draft_id": draft.id,
        "writable": writable,
        "sections": payload,
        "wording_banner": WORDING_BANNER,
    }


async def read_history(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end: YearEnd,
    section_id: str,
) -> list[dict[str, object]]:
    draft = await latest_draft(session, org_id=org_id, year_end=year_end)
    if draft is None:
        return []
    rows = (
        await session.execute(
            select(NarrativeHistory, User.email)
            .outerjoin(User, User.id == NarrativeHistory.changed_by_user_id)
            .where(
                NarrativeHistory.org_id == org_id,
                NarrativeHistory.draft_version_id == draft.id,
                NarrativeHistory.section_id == section_id,
            )
            .order_by(NarrativeHistory.created_at, NarrativeHistory.id)
        )
    ).all()
    history: list[dict[str, object]] = []
    for row, email in rows:
        history.append(
            {
                "id": row.id,
                "section_id": row.section_id,
                "action": row.action,
                "previous_text": row.previous_text,
                "new_text": row.new_text,
                "changed_by": email,
                "changed_at": row.created_at,
            }
        )
    return history


async def _require_open_draft(
    session: AsyncSession, *, org_id: uuid.UUID, year_end: YearEnd
) -> DraftVersion:
    draft = await latest_draft(session, org_id=org_id, year_end=year_end)
    if draft is None:
        raise NarrativeRejected("Draft not found", 404)
    refusal = closed_draft_message(draft)
    if refusal is not None:
        raise NarrativeRejected(refusal, 409)
    return draft


async def save_narrative(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    year_end: YearEnd,
    company: Company,
    section_id: str,
    body: str,
    row_version: int,
    confirm_digits: bool,
) -> dict[str, object]:
    draft = await _require_open_draft(session, org_id=org_id, year_end=year_end)
    text = body.strip()
    if not text or len(text) > BODY_MAX:
        raise NarrativeRejected("Narrative wording is empty or too long.")
    sections = await composed_sections_for_draft(
        session, org_id=org_id, year_end=year_end, company=company, draft=draft
    )
    if section_id not in editable_section_ids(sections):
        raise NarrativeRejected(NOT_EDITABLE, 409)
    if unexpected_digits(text) and not confirm_digits:
        raise NarrativeRejected(DIGIT_CONFIRM, 422)
    current = await session.scalar(
        select(NarrativeOverride)
        .where(
            NarrativeOverride.org_id == org_id,
            NarrativeOverride.draft_version_id == draft.id,
            NarrativeOverride.section_id == section_id,
        )
        .with_for_update()
    )
    previous = None if current is None else current.body
    if current is None:
        if row_version != 0:
            raise NarrativeRejected(VERSION_MISMATCH, 409)
        current = NarrativeOverride(
            org_id=org_id,
            company_id=draft.company_id,
            draft_version_id=draft.id,
            section_id=section_id,
            body=text,
            row_version=1,
            updated_by_user_id=user_id,
        )
        session.add(current)
    else:
        if current.row_version != row_version:
            raise NarrativeRejected(VERSION_MISMATCH, 409)
        current.body = text
        current.row_version = row_version + 1
        current.updated_by_user_id = user_id
        current.updated_at = datetime.now(UTC)
    session.add(
        NarrativeHistory(
            org_id=org_id,
            company_id=draft.company_id,
            draft_version_id=draft.id,
            section_id=section_id,
            action="edit",
            previous_text=previous,
            new_text=text,
            changed_by_user_id=user_id,
        )
    )
    await append_audit_log(
        session,
        org_id=org_id,
        user_id=user_id,
        action="narrative_edited",
        entity_type="draft_version",
        entity_id=draft.id,
        new_value={
            "draft_id": str(draft.id),
            "section_id": section_id,
            "action": "edit",
        },
    )
    await session.flush()
    return await read_narrative(
        session, org_id=org_id, year_end=year_end, company=company
    )


async def reset_narrative(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    year_end: YearEnd,
    company: Company,
    section_id: str,
    row_version: int,
) -> dict[str, object]:
    draft = await _require_open_draft(session, org_id=org_id, year_end=year_end)
    current = await session.scalar(
        select(NarrativeOverride)
        .where(
            NarrativeOverride.org_id == org_id,
            NarrativeOverride.draft_version_id == draft.id,
            NarrativeOverride.section_id == section_id,
        )
        .with_for_update()
    )
    if current is None:
        raise NarrativeRejected(ALREADY_GENERATED, 409)
    if current.row_version != row_version:
        raise NarrativeRejected(VERSION_MISMATCH, 409)
    previous = current.body
    await session.delete(current)
    session.add(
        NarrativeHistory(
            org_id=org_id,
            company_id=draft.company_id,
            draft_version_id=draft.id,
            section_id=section_id,
            action="reset",
            previous_text=previous,
            new_text=None,
            changed_by_user_id=user_id,
        )
    )
    await append_audit_log(
        session,
        org_id=org_id,
        user_id=user_id,
        action="narrative_reset",
        entity_type="draft_version",
        entity_id=draft.id,
        new_value={
            "draft_id": str(draft.id),
            "section_id": section_id,
            "action": "reset",
        },
    )
    await session.flush()
    return await read_narrative(
        session, org_id=org_id, year_end=year_end, company=company
    )


async def open_draft_pdf_html(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end: YearEnd,
    company: Company | None,
    document: StatutoryStatements,
    disclosure_flags: Mapping[str, bool] | None,
) -> str:
    """PDF HTML for an open draft, with narrative overrides applied."""
    html, sections = compose_year_end_parts(
        document,
        year_end,
        company=company,
        disclosure_flags=disclosure_flags,
    )
    draft = await latest_draft(session, org_id=org_id, year_end=year_end)
    html, _sections = await apply_open_overrides(
        session,
        org_id=org_id,
        year_end=year_end,
        company=company,
        document=document,
        html=html,
        sections=sections,
        draft=draft,
    )
    return html


async def copy_overrides(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    source: DraftVersion,
    target: DraftVersion,
) -> tuple[str, ...]:
    """Copy override wording onto a successor or a rolled-forward draft."""
    rows = (
        await session.scalars(
            select(NarrativeOverride).where(
                NarrativeOverride.org_id == org_id,
                NarrativeOverride.draft_version_id == source.id,
            )
        )
    ).all()
    copied: list[str] = []
    for row in rows:
        session.add(
            NarrativeOverride(
                org_id=org_id,
                company_id=target.company_id,
                draft_version_id=target.id,
                section_id=row.section_id,
                body=row.body,
                row_version=1,
                updated_by_user_id=user_id,
            )
        )
        copied.append(row.section_id)
    await session.flush()
    return tuple(copied)
