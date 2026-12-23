"""Carried facts from a roll-forward, each unconfirmed until the accountant says so.

The stored JSON has a version and one state per item. An invalid shape is
refused. Confirmations are audited. A FINAL draft makes the record read-only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import aset_rls_org_id
from app.models.company import Company
from app.services.audit import append_audit_log
from findraft.models.adjustments import DisclosureAnswer
from findraft.models.draft_version import DraftVersion
from findraft.models.year_end import YearEnd

CARRIED_VERSION = 1
LAST_YEAR_WORDING = "Last year's wording, confirm before use"
READ_ONLY = "This draft is final. Carried facts cannot be changed."
INVALID_SHAPE = "The carried-forward record is unreadable."

ItemState = Literal["unconfirmed", "confirmed"]
ItemKind = Literal[
    "directors_report",
    "particulars",
    "share_classes",
    "disclosure",
    "narrative",
]

# Facts and wording copied onto the new year end. Current-year figures are absent.
_DIRECTORS_FACTS: tuple[tuple[str, str], ...] = (
    ("accounting_records_location", "Accounting records location"),
    ("interim_dividend", "Interim dividend"),
    ("recommended_dividend", "Recommended dividend"),
    ("share_interests", "Share interests"),
    ("own_shares_particulars", "Own shares particulars"),
    ("research_development_relevant", "Research and development"),
    ("research_development_detail", "Research and development detail"),
    ("political_donations_relevant", "Political donations"),
    ("political_donations_detail", "Political donations detail"),
    ("accounting_period_change_filed", "Accounting period change filed"),
)
_PARTICULARS: tuple[tuple[str, str], ...] = (
    ("related_party_particulars", "Related party particulars"),
    ("directors_remuneration_particulars", "Directors' remuneration particulars"),
    ("loan_terms_particulars", "Loan terms particulars"),
    ("guarantee_particulars", "Guarantee particulars"),
    ("subsequent_events_particulars", "Subsequent events particulars"),
)
_NARRATIVE = frozenset(
    {
        "accounting_records_location",
        "own_shares_particulars",
        "research_development_detail",
        "political_donations_detail",
        "related_party_particulars",
        "directors_remuneration_particulars",
        "loan_terms_particulars",
        "guarantee_particulars",
        "subsequent_events_particulars",
    }
)
NOT_CARRIED: tuple[str, ...] = (
    "Approval date",
    "Signing directors",
    "Audit-exemption claim",
    "Directors' audit-exemption confirmations",
    "Size test inputs",
    "Compilation date",
    "Compilation signatory",
    "Current-year figures",
)


class CarriedForwardRejected(Exception):
    def __init__(self, detail: str, status_code: int = 422) -> None:
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


class CarriedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=120)
    kind: ItemKind
    section: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=120)
    value: object
    narrative: bool
    state: ItemState
    confirmed_by_user_id: uuid.UUID | None = None
    confirmed_at: datetime | None = None

    @model_validator(mode="after")
    def confirmation_matches_state(self) -> CarriedItem:
        if self.state == "unconfirmed":
            if self.confirmed_by_user_id is not None or self.confirmed_at is not None:
                raise ValueError("an unconfirmed item cannot name who confirmed it")
        elif self.confirmed_by_user_id is None or self.confirmed_at is None:
            raise ValueError("a confirmed item needs who confirmed it and when")
        return self


class CarriedForward(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    items: list[CarriedItem]


def parse_carried_forward(raw: object) -> CarriedForward | None:
    """NULL means nothing was carried. Any other invalid shape is refused."""
    if raw is None:
        return None
    try:
        return CarriedForward.model_validate(raw)
    except ValidationError as exc:
        raise CarriedForwardRejected(INVALID_SHAPE) from exc


def unconfirmed_message(record: CarriedForward) -> str | None:
    pending = [item for item in record.items if item.state == "unconfirmed"]
    if not pending:
        return None
    parts = [
        f"{item.label} is unconfirmed. Open {item.section}."
        for item in pending
    ]
    return " ".join(parts)


def _json_value(value: object) -> object:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def _present(value: object) -> bool:
    if value is None:
        return False
    if value == "" or value == [] or value == {}:
        return False
    return True


def _item(
    *,
    key: str,
    kind: ItemKind,
    section: str,
    label: str,
    value: object,
) -> CarriedItem:
    return CarriedItem(
        key=key,
        kind=kind,
        section=section,
        label=label,
        value=_json_value(value),
        narrative=key in _NARRATIVE or kind == "narrative",
        state="unconfirmed",
    )


async def copy_carried_forward(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    source: YearEnd,
    source_draft: DraftVersion,
    created: YearEnd,
    opened: DraftVersion,
    user_id: uuid.UUID | None = None,
) -> None:
    """Copy allowed facts onto the new year end and mark each unconfirmed."""
    await aset_rls_org_id(session, org_id)
    items: list[CarriedItem] = []
    for key, label in _DIRECTORS_FACTS:
        value = getattr(source, key)
        if not _present(value):
            continue
        setattr(created, key, value)
        kind: ItemKind = "narrative" if key in _NARRATIVE else "directors_report"
        items.append(
            _item(
                key=key,
                kind=kind,
                section="directors-report",
                label=label,
                value=value,
            )
        )
    for key, label in _PARTICULARS:
        value = getattr(source, key)
        if not _present(value):
            continue
        setattr(created, key, value)
        items.append(
            _item(
                key=key,
                kind="narrative",
                section="particulars",
                label=label,
                value=value,
            )
        )
    company = await session.get(Company, source.company_id)
    if (
        company is not None
        and company.org_id == org_id
        and _present(company.share_classes)
    ):
        items.append(
            _item(
                key="share_classes",
                kind="share_classes",
                section="particulars",
                label="Share classes",
                value=company.share_classes,
            )
        )
    answers = (
        await session.scalars(
            select(DisclosureAnswer).where(
                DisclosureAnswer.org_id == org_id,
                DisclosureAnswer.draft_version_id == source_draft.id,
            )
        )
    ).all()
    for answer in answers:
        session.add(
            DisclosureAnswer(
                org_id=org_id,
                company_id=created.company_id,
                draft_version_id=opened.id,
                flag_name=answer.flag_name,
                answer=answer.answer,
            )
        )
        items.append(
            _item(
                key=f"disclosure:{answer.flag_name}",
                kind="disclosure",
                section="disclosures",
                label=answer.flag_name,
                value=answer.answer,
            )
        )
    if user_id is not None:
        from app.services.narrative import copy_overrides

        copied = await copy_overrides(
            session,
            org_id=org_id,
            user_id=user_id,
            source=source_draft,
            target=opened,
        )
        for section_id in copied:
            section = "notes" if section_id.startswith("notes:") else section_id
            items.append(
                _item(
                    key=f"narrative:{section_id}",
                    kind="narrative",
                    section=section,
                    label=section_id,
                    value=LAST_YEAR_WORDING,
                )
            )
    if not items:
        created.carried_forward = {"version": CARRIED_VERSION, "items": []}
    else:
        created.carried_forward = CarriedForward(
            version=1, items=items
        ).model_dump(mode="json")
    await session.flush()


async def read_carried_forward(year_end: YearEnd) -> CarriedForward | None:
    return parse_carried_forward(year_end.carried_forward)


async def confirm_carried_item(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    year_end: YearEnd,
    key: str,
) -> CarriedForward:
    await aset_rls_org_id(session, org_id)
    draft = await session.scalar(
        select(DraftVersion)
        .where(
            DraftVersion.org_id == org_id,
            DraftVersion.year_end_id == year_end.id,
        )
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if draft is not None and (
        draft.status in {"final", "locked"} or draft.is_frozen
    ):
        raise CarriedForwardRejected(READ_ONLY, 409)
    record = parse_carried_forward(year_end.carried_forward)
    if record is None:
        raise CarriedForwardRejected("This year end has no carried facts.", 409)
    found = next((item for item in record.items if item.key == key), None)
    if found is None:
        raise CarriedForwardRejected("That carried item was not found.", 404)
    if found.state == "confirmed":
        return record
    now = datetime.now(UTC)
    updated = found.model_copy(
        update={
            "state": "confirmed",
            "confirmed_by_user_id": user_id,
            "confirmed_at": now,
        }
    )
    items = [updated if item.key == key else item for item in record.items]
    stored = CarriedForward(version=1, items=items)
    year_end.carried_forward = stored.model_dump(mode="json")
    await append_audit_log(
        session,
        org_id=org_id,
        user_id=user_id,
        action="carried_forward_confirmed",
        entity_type="year_end",
        entity_id=year_end.id,
        new_value={
            "key": key,
            "confirmed_by_user_id": str(user_id),
            "confirmed_at": now.isoformat(),
        },
    )
    await session.flush()
    return stored


def snapshot_carried_forward(year_end: YearEnd) -> dict[str, object] | None:
    record = parse_carried_forward(year_end.carried_forward)
    if record is None:
        return None
    return record.model_dump(mode="json")
