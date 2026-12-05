"""A FINAL draft is superseded by a new draft. The FINAL row is not written.

The database role is findraft. The status guard is not changed.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import AsyncSessionLocal, SyncSessionLocal, aset_rls_org_id, set_rls_org_id
from app.services.draft_workflow import (
    CORRECTION_FROM_FINAL,
    CORRECTION_OPEN,
    REASON_REQUIRED,
    DraftRejected,
    supersede_final,
)
from findraft.models.adjustments import AdjustmentJournal, AdjustmentLine, DisclosureAnswer
from findraft.models.year_end import YearEnd
from app.services.org_provisioning import provision_first_signup
from tests.conftest import auth_headers, make_access_token
from tests.test_prior_year_comparatives import _draft, _open_year, _pack, _print_role
from tests.test_role_enforcement import _FORBIDDEN, _set_role


def _row(org_id: uuid.UUID, draft_id: uuid.UUID) -> dict[str, object]:
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        row = (
            session.execute(
                text(
                    """
                    SELECT to_jsonb(findraft_draft_versions) AS row
                    FROM findraft_draft_versions
                    WHERE id = :id
                    """
                ),
                {"id": draft_id},
            )
            .mappings()
            .one()
        )
    stored = row["row"]
    assert isinstance(stored, dict)
    return stored


def _add_inputs(
    *,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    draft_id: uuid.UUID,
) -> None:
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        journal = AdjustmentJournal(
            org_id=org_id,
            company_id=company_id,
            draft_version_id=draft_id,
            narration="Reclass",
        )
        session.add(journal)
        session.flush()
        session.add(
            AdjustmentLine(
                org_id=org_id,
                company_id=company_id,
                journal_id=journal.id,
                draft_version_id=draft_id,
                line_no=1,
                nominal_code="2110",
                account_name="Other debtors",
                canonical_line="OTHER_DEBTORS",
                debit=Decimal("10.00"),
                credit=Decimal("0.00"),
            )
        )
        session.add(
            AdjustmentLine(
                org_id=org_id,
                company_id=company_id,
                journal_id=journal.id,
                draft_version_id=draft_id,
                line_no=2,
                nominal_code="2130",
                account_name="Bank",
                canonical_line="CASH",
                debit=Decimal("0.00"),
                credit=Decimal("10.00"),
            )
        )
        session.add(
            DisclosureAnswer(
                org_id=org_id,
                company_id=company_id,
                draft_version_id=draft_id,
                flag_name="going_concern",
                answer=True,
            )
        )
        session.commit()


def _mark_final(org_id: uuid.UUID, draft_id: uuid.UUID) -> None:
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text(
                """
                UPDATE findraft_draft_versions
                SET status = 'final',
                    snapshot = CAST(:snapshot AS jsonb),
                    inputs_sha256 = :inputs,
                    engine_sha = :engine
                WHERE id = :id
                """
            ),
            {
                "id": draft_id,
                "snapshot": (
                    '{"watermark":"FINAL","canonical_current":'
                    '{"CASH":"10.00","NET_ASSETS":"455812.00",'
                    '"PROFIT":"157650.00","RETAINED_EARNINGS":"455712.00"},'
                    '"composed_docx":{"watermark":"FINAL"}}'
                ),
                "inputs": "c" * 64,
                "engine": "d" * 64,
            },
        )
        session.commit()


@pytest.mark.asyncio
async def test_supersede_leaves_the_final_row_unchanged(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    _print_role()
    org_id = provisioned_org["org_id"]
    user_id = provisioned_org["user_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(user_id, uuid.UUID)
    year_end_id, _headers, company_id = await _open_year(api_client, provisioned_org)
    pack_id, pack_version = await _pack(api_client, _headers, year_end_id)
    draft_id = _draft(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
        status="draft",
    )
    _add_inputs(org_id=org_id, company_id=company_id, draft_id=draft_id)
    _mark_final(org_id, draft_id)
    before = _row(org_id, draft_id)

    async with AsyncSessionLocal() as session:
        await aset_rls_org_id(session, org_id)
        year_end = await session.get(YearEnd, uuid.UUID(year_end_id))
        assert year_end is not None
        created = await supersede_final(
            session,
            org_id=org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=1,
            user_id=user_id,
            reason="  The depreciation was posted to the wrong code.  ",
        )
        await session.commit()

    assert _row(org_id, draft_id) == before
    assert created["status"] == "draft"
    assert created["version_number"] == 2
    successor_id = uuid.UUID(str(created["draft_id"]))
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        copied = session.execute(
            text(
                """
                SELECT
                  (SELECT count(*) FROM findraft_adjustment_journals
                    WHERE draft_version_id = :id) AS journals,
                  (SELECT count(*) FROM findraft_adjustment_lines
                    WHERE draft_version_id = :id) AS lines,
                  (SELECT answer FROM findraft_disclosure_answers
                    WHERE draft_version_id = :id AND flag_name = 'going_concern')
                    AS answer,
                  (SELECT snapshot FROM findraft_draft_versions WHERE id = :id)
                    AS snapshot
                """
            ),
            {"id": successor_id},
        ).one()
        audit = session.execute(
            text(
                """
                SELECT user_id, entity_id, new_value, created_at
                FROM audit_logs
                WHERE org_id = :org AND action = 'final_superseded'
                """
            ),
            {"org": org_id},
        ).one()
    assert copied.journals == 1
    assert copied.lines == 2
    assert copied.answer is True
    assert copied.snapshot is None
    assert audit.user_id == user_id
    assert audit.entity_id == draft_id
    assert audit.created_at is not None
    assert audit.new_value["draft_id"] == str(draft_id)
    assert audit.new_value["successor_draft_id"] == str(successor_id)
    assert audit.new_value["reason"] == "The depreciation was posted to the wrong code."
    assert "455812.00" not in str(audit.new_value)

    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        with pytest.raises(DBAPIError, match="FINAL draft is immutable"):
            session.execute(
                text(
                    """
                    UPDATE findraft_draft_versions
                    SET status = 'draft'
                    WHERE id = :id
                    """
                ),
                {"id": draft_id},
            )
            session.commit()
        session.rollback()

    async with AsyncSessionLocal() as session:
        await aset_rls_org_id(session, org_id)
        year_end = await session.get(YearEnd, uuid.UUID(year_end_id))
        assert year_end is not None
        with pytest.raises(DraftRejected, match=CORRECTION_OPEN) as opened:
            await supersede_final(
                session,
                org_id=org_id,
                year_end=year_end,
                draft_id=draft_id,
                row_version=1,
                user_id=user_id,
                reason="Again",
            )
        assert opened.value.status_code == 409


@pytest.mark.asyncio
async def test_supersede_refuses_a_draft_and_a_blank_reason(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    _print_role()
    org_id = provisioned_org["org_id"]
    user_id = provisioned_org["user_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(user_id, uuid.UUID)
    year_end_id, _headers, company_id = await _open_year(
        api_client, provisioned_org, end="2026-11-30"
    )
    pack_id, pack_version = await _pack(api_client, _headers, year_end_id)
    draft_id = _draft(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
        status="draft",
    )
    async with AsyncSessionLocal() as session:
        await aset_rls_org_id(session, org_id)
        year_end = await session.get(YearEnd, uuid.UUID(year_end_id))
        assert year_end is not None
        with pytest.raises(DraftRejected, match=REASON_REQUIRED) as blank:
            await supersede_final(
                session,
                org_id=org_id,
                year_end=year_end,
                draft_id=draft_id,
                row_version=1,
                user_id=user_id,
                reason="   ",
            )
        assert blank.value.status_code == 422
        with pytest.raises(DraftRejected, match=CORRECTION_FROM_FINAL) as not_final:
            await supersede_final(
                session,
                org_id=org_id,
                year_end=year_end,
                draft_id=draft_id,
                row_version=1,
                user_id=user_id,
                reason="Needed",
            )
        assert not_final.value.status_code == 409


@pytest.mark.asyncio
async def test_supersede_refuses_a_non_latest_final(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    _print_role()
    org_id = provisioned_org["org_id"]
    user_id = provisioned_org["user_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(user_id, uuid.UUID)
    year_end_id, _headers, company_id = await _open_year(
        api_client, provisioned_org, end="2026-08-31"
    )
    pack_id, pack_version = await _pack(api_client, _headers, year_end_id)
    older = _draft(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
        status="final",
        version_number=1,
        snapshot={"canonical_current": {"CASH": "10.00"}},
    )
    latest = _draft(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
        status="final",
        version_number=2,
        snapshot={"canonical_current": {"CASH": "20.00"}},
    )
    before = _row(org_id, older)
    async with AsyncSessionLocal() as session:
        await aset_rls_org_id(session, org_id)
        year_end = await session.get(YearEnd, uuid.UUID(year_end_id))
        assert year_end is not None
        with pytest.raises(DraftRejected, match=CORRECTION_OPEN) as refused:
            await supersede_final(
                session,
                org_id=org_id,
                year_end=year_end,
                draft_id=older,
                row_version=1,
                user_id=user_id,
                reason="The earlier final was the wrong one",
            )
        assert refused.value.status_code == 409
    assert _row(org_id, older) == before
    assert latest != older


def _final_for(
    *,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    year_end_id: str,
    pack_id: str,
    pack_version: str,
) -> uuid.UUID:
    draft_id = _draft(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
        status="draft",
    )
    _mark_final(org_id, draft_id)
    return draft_id


@pytest.mark.asyncio
async def test_supersede_route_is_owner_or_admin(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    _print_role()
    org_id = provisioned_org["org_id"]
    user_id = provisioned_org["user_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(user_id, uuid.UUID)
    year_end_id, headers, company_id = await _open_year(
        api_client, provisioned_org, end="2026-10-31"
    )
    pack_id, pack_version = await _pack(api_client, headers, year_end_id)
    draft_id = _final_for(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
    )
    path = f"/year-ends/{year_end_id}/drafts/{draft_id}/supersede"
    _set_role(org_id=org_id, user_id=user_id, role="member")
    member = await api_client.post(
        path, headers=headers, json={"row_version": 1, "reason": "Wrong code"}
    )
    assert member.status_code == 403, member.text
    assert member.json()["detail"] == _FORBIDDEN
    _set_role(org_id=org_id, user_id=user_id, role="owner")
    opened = await api_client.post(
        path, headers=headers, json={"row_version": 1, "reason": "Wrong code"}
    )
    assert opened.status_code == 200, opened.text
    assert opened.json()["version_number"] == 2
    assert opened.json()["status"] == "draft"
    again = await api_client.post(
        path, headers=headers, json={"row_version": 1, "reason": "Wrong code"}
    )
    assert again.status_code == 409, again.text
    assert again.json()["detail"] == CORRECTION_OPEN
    suffix = uuid.uuid4().hex[:10]
    clerk_org_id = f"org_supersede_{suffix}"
    clerk_user_id = f"user_supersede_{suffix}"
    with SyncSessionLocal() as session:
        other = provision_first_signup(
            session,
            clerk_org_id=clerk_org_id,
            org_name="Other practice",
            clerk_user_id=clerk_user_id,
            email=f"supersede-{suffix}@example.com",
        )
        session.commit()
        other_org_id = other.organisation.id
    hidden = await api_client.post(
        path,
        headers=auth_headers(
            make_access_token(
                clerk_user_id=clerk_user_id,
                clerk_org_id=clerk_org_id,
                org_uuid=other_org_id,
            )
        ),
        json={"row_version": 1, "reason": "Wrong code"},
    )
    assert hidden.status_code == 404, hidden.text
    assert hidden.json()["detail"] == "Year end not found"


@pytest.mark.asyncio
async def test_open_correction_blocks_roll_forward_and_keeps_the_word_file(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    _print_role()
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    year_end_id, headers, company_id = await _open_year(
        api_client, provisioned_org, end="2026-09-30"
    )
    pack_id, pack_version = await _pack(api_client, headers, year_end_id)
    draft_id = _final_for(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
    )
    opened = await api_client.post(
        f"/year-ends/{year_end_id}/drafts/{draft_id}/supersede",
        headers=headers,
        json={"row_version": 1, "reason": "Wrong code"},
    )
    assert opened.status_code == 200, opened.text
    working = await api_client.get(f"/year-ends/{year_end_id}/draft", headers=headers)
    assert working.status_code == 200, working.text
    assert working.json()["correction_in_progress"] is True
    assert working.json()["status"] == "draft"
    preview = await api_client.post(
        f"/year-ends/{year_end_id}/start-next-year",
        headers=headers,
        json={"confirm": False},
    )
    assert preview.status_code == 409, preview.text
    assert preview.json()["detail"] == "Finalise the correction first."
    confirmed = await api_client.post(
        f"/year-ends/{year_end_id}/start-next-year",
        headers=headers,
        json={"confirm": True},
    )
    assert confirmed.status_code == 409, confirmed.text
    assert confirmed.json()["detail"] == "Finalise the correction first."
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text(
                """
                UPDATE companies
                SET country_of_incorporation = 'IE'
                WHERE id = :id
                """
            ),
            {"id": company_id},
        )
        session.commit()
    word = await api_client.post(
        f"/year-ends/{year_end_id}/drafts/{draft_id}/document.docx",
        headers={**headers, "Idempotency-Key": "old-final-word"},
    )
    assert word.status_code == 202, word.text
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        watermark = session.execute(
            text(
                """
                SELECT watermark FROM findraft_render_jobs
                WHERE draft_id = :id
                """
            ),
            {"id": draft_id},
        ).scalar_one()
    assert watermark == "FINAL"
