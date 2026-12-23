"""Recents — the items this user changed, derived from the audit log.

No new table and no new index. The query filters ``org_id`` (existing
``idx_audit_logs_org_id`` / ``audit_logs_chain_key``) and orders by
``chain_seq``. It lists items the user *changed* (wrote an audit row for),
never items they only opened — reads are not audited, so they can never
appear here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import aset_rls_org_id
from app.models.audit_log import AuditLog
from app.models.client import Client
from app.models.company import Company
from app.models.trial_balance import TrialBalance
from findraft.models.draft_version import DraftVersion
from findraft.models.year_end import YearEnd

# Entity types a practice user can navigate to. Organisation, user and
# retention rows are audit detail, not workspace items.
RECENT_ENTITY_TYPES: tuple[str, ...] = (
    "client",
    "company",
    "trial_balance",
    "year_end",
    "draft_version",
)

# Newest audit rows scanned before deduplication. An item whose last change
# is older than this window drops off, which is the meaning of "recent".
_SCAN_WINDOW = 400

MAX_ITEMS = 20
DEFAULT_ITEMS = 10


@dataclass(frozen=True)
class RecentChange:
    """One item the user changed, newest change first."""

    entity_type: str
    entity_id: uuid.UUID
    action: str
    changed_at: datetime
    label: str
    client_id: uuid.UUID | None
    year_end_id: uuid.UUID | None


async def load_recent_changes(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    limit: int = DEFAULT_ITEMS,
) -> list[RecentChange]:
    """The caller's most recently changed items, resolved to live rows.

    An entity that has since been deleted (or archived away) is dropped
    rather than shown as a dead link.
    """
    await aset_rls_org_id(session, org_id)
    rows = (
        await session.scalars(
            select(AuditLog)
            .where(
                AuditLog.org_id == org_id,
                AuditLog.user_id == user_id,
                AuditLog.entity_type.in_(RECENT_ENTITY_TYPES),
            )
            .order_by(AuditLog.chain_seq.desc())
            .limit(_SCAN_WINDOW)
        )
    ).all()

    seen: set[tuple[str, uuid.UUID]] = set()
    latest: list[AuditLog] = []
    for row in rows:
        key = (row.entity_type, row.entity_id)
        if key in seen:
            continue
        seen.add(key)
        latest.append(row)

    ids: dict[str, list[uuid.UUID]] = {}
    for row in latest:
        ids.setdefault(row.entity_type, []).append(row.entity_id)
    resolved = await _resolve_labels(session, org_id=org_id, ids=ids)

    items: list[RecentChange] = []
    for row in latest:
        found = resolved.get((row.entity_type, row.entity_id))
        if found is None:
            continue
        label, client_id, year_end_id = found
        items.append(
            RecentChange(
                entity_type=row.entity_type,
                entity_id=row.entity_id,
                action=row.action,
                changed_at=row.created_at,
                label=label,
                client_id=client_id,
                year_end_id=year_end_id,
            )
        )
        if len(items) >= limit:
            break
    return items


_Resolved = dict[tuple[str, uuid.UUID], tuple[str, uuid.UUID | None, uuid.UUID | None]]


async def _resolve_labels(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    ids: dict[str, list[uuid.UUID]],
) -> _Resolved:
    """Label and navigation context for each live entity, org-scoped."""
    resolved: _Resolved = {}

    if "client" in ids:
        result = await session.execute(
            select(Client.id, Client.name).where(
                Client.org_id == org_id,
                Client.id.in_(ids["client"]),
                Client.is_deleted.is_(False),
            )
        )
        for client_id, name in result:
            resolved[("client", client_id)] = (name, client_id, None)

    if "company" in ids:
        result = await session.execute(
            select(Company.id, Company.name, Company.client_id).where(
                Company.org_id == org_id,
                Company.id.in_(ids["company"]),
                Company.is_deleted.is_(False),
            )
        )
        for company_id, name, client_id in result:
            resolved[("company", company_id)] = (name, client_id, None)

    if "trial_balance" in ids:
        result = await session.execute(
            select(
                TrialBalance.id,
                TrialBalance.period_end,
                Company.name,
                Company.client_id,
            )
            .join(Company, Company.id == TrialBalance.company_id)
            .where(
                Company.org_id == org_id,
                TrialBalance.id.in_(ids["trial_balance"]),
                TrialBalance.is_deleted.is_(False),
                Company.is_deleted.is_(False),
            )
        )
        for tb_id, period_end, company_name, client_id in result:
            label = f"{company_name} — trial balance to {period_end.isoformat()}"
            resolved[("trial_balance", tb_id)] = (label, client_id, None)

    if "year_end" in ids:
        result = await session.execute(
            select(YearEnd.id, YearEnd.period_end, Company.name, Company.client_id)
            .join(Company, Company.id == YearEnd.company_id)
            .where(
                YearEnd.org_id == org_id,
                YearEnd.id.in_(ids["year_end"]),
                Company.is_deleted.is_(False),
            )
        )
        for year_end_id, period_end, company_name, client_id in result:
            label = f"{company_name} — year end {period_end.isoformat()}"
            resolved[("year_end", year_end_id)] = (label, client_id, year_end_id)

    if "draft_version" in ids:
        result = await session.execute(
            select(
                DraftVersion.id,
                DraftVersion.year_end_id,
                DraftVersion.version_number,
                DraftVersion.status,
                YearEnd.period_end,
                Company.name,
                Company.client_id,
            )
            .join(YearEnd, YearEnd.id == DraftVersion.year_end_id)
            .join(Company, Company.id == YearEnd.company_id)
            .where(
                DraftVersion.org_id == org_id,
                DraftVersion.id.in_(ids["draft_version"]),
                Company.is_deleted.is_(False),
            )
        )
        for (
            draft_id,
            year_end_id,
            version_number,
            status,
            period_end,
            company_name,
            client_id,
        ) in result:
            label = (
                f"{company_name} — draft v{version_number} ({status}) "
                f"for year end {period_end.isoformat()}"
            )
            resolved[("draft_version", draft_id)] = (label, client_id, year_end_id)

    return resolved
