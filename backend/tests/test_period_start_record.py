"""Record a missing period start. The parity job runs this as findraft."""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.db import SyncSessionLocal, set_rls_org_id
from app.models.company import Company
from app.services.org_provisioning import provision_first_signup
from findraft.models.draft_version import DraftVersion
from findraft.models.year_end import YearEnd
from tests.conftest import (
    _grant_append_only_delete,
    _revoke_append_only_delete,
    auth_headers,
    make_access_token,
)
from tests.test_organisations_api import _add_org_user
from tests.test_role_enforcement import _set_role
from tests.test_trial_balance_readopt import (
    _audit,
    _insert_file,
    _set_draft,
    _year_end_row,
)

_FORBIDDEN = "You don't have permission to access this resource."
_TOO_LONG = (
    "This period is longer than 18 months. Statutory accounts will use these dates."
)
_LOCKED = (
    "This statutory draft is final, locked, or frozen. The period cannot be changed."
)


def _parsed(org_id: uuid.UUID, tb_id: uuid.UUID) -> object:
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        return session.execute(
            text("SELECT parsed_data FROM trial_balances WHERE id = :id"),
            {"id": str(tb_id)},
        ).scalar_one()


def _start_of(org_id: uuid.UUID, tb_id: uuid.UUID) -> str | None:
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        return session.execute(
            text("SELECT period_start::text FROM trial_balances WHERE id = :id"),
            {"id": str(tb_id)},
        ).scalar_one()


async def _post(
    api_client: AsyncClient,
    headers: dict[str, str],
    tb_id: uuid.UUID,
    period_start: str,
):
    return await api_client.post(
        f"/trial-balances/{tb_id}/period-start",
        headers=headers,
        json={"period_start": period_start},
    )


def _adopt(
    *,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    period_end: date,
    first: bool = False,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    tb_id = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=None,
        period_end=period_end,
    )
    year_end_id = uuid.uuid4()
    draft_id = uuid.uuid4()
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.add(
            YearEnd(
                id=year_end_id,
                org_id=org_id,
                company_id=company_id,
                period_start=None,
                period_end=period_end,
                pack_id="frs102-1a-ie",
                pack_version="2024.09",
                adopted_trial_balance_id=tb_id,
                first_financial_period=first,
            )
        )
        session.flush()
        session.add(
            DraftVersion(
                id=draft_id,
                org_id=org_id,
                company_id=company_id,
                year_end_id=year_end_id,
                version_number=1,
                pack_id="frs102-1a-ie",
                pack_version="2024.09",
            )
        )
        session.commit()
    return tb_id, year_end_id, draft_id


@pytest.mark.asyncio
async def test_a_member_records_a_null_start_without_touching_amounts(
    api_client: AsyncClient, provisioned_org: dict[str, object]
) -> None:
    org_id = provisioned_org["org_id"]
    company_id = provisioned_org["company_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(company_id, uuid.UUID)
    tb_id = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=None,
        period_end=date(2026, 12, 31),
    )
    before = _parsed(org_id, tb_id)
    headers = auth_headers(provisioned_org["token"])
    saved = await _post(api_client, headers, tb_id, "2026-01-01")
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"period_start": "2026-01-01", "period_end": "2026-12-31"}
    assert _start_of(org_id, tb_id) == "2026-01-01"
    assert _parsed(org_id, tb_id) == before
    rows = _audit(org_id, "period_start_recorded")
    assert len(rows) == 1
    old_value, new_value = rows[0]
    assert old_value["period_start"] is None
    assert old_value["period_end"] == "2026-12-31"
    assert new_value["period_start"] == "2026-01-01"
    assert new_value["period_end"] == "2026-12-31"
    stored = json.dumps({"old": old_value, "new": new_value})
    assert "100.00" not in stored
    assert "Bank" not in stored
    again = await _post(api_client, headers, tb_id, "2026-02-01")
    assert again.status_code == 409, again.text
    assert again.json()["detail"] == "This trial balance already has a period start."
    assert _start_of(org_id, tb_id) == "2026-01-01"


@pytest.mark.asyncio
async def test_period_start_refusals_write_nothing(
    api_client: AsyncClient, provisioned_org: dict[str, object]
) -> None:
    org_id = provisioned_org["org_id"]
    company_id = provisioned_org["company_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(company_id, uuid.UUID)
    headers = auth_headers(provisioned_org["token"])
    inverted = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=None,
        period_end=date(2028, 6, 30),
    )
    refused = await _post(api_client, headers, inverted, "2028-07-01")
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "Period start must be on or before period end."
    assert _start_of(org_id, inverted) is None

    long = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=None,
        period_end=date(2027, 7, 1),
    )
    too_long = await _post(api_client, headers, long, "2026-01-01")
    assert too_long.status_code == 422, too_long.text
    assert too_long.json()["detail"] == _TOO_LONG
    assert _start_of(org_id, long) is None
    accepted = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=None,
        period_end=date(2027, 6, 30),
    )
    ok = await _post(api_client, headers, accepted, "2026-01-01")
    assert ok.status_code == 200, ok.text

    user_id, clerk_user_id, _issued = _add_org_user(
        org_id=org_id,
        clerk_org_id=str(provisioned_org["clerk_org_id"]),
        role="member",
        email_prefix="period-start-viewer",
    )
    token = make_access_token(
        clerk_user_id=clerk_user_id,
        clerk_org_id=str(provisioned_org["clerk_org_id"]),
        role="owner",
        org_uuid=org_id,
    )
    _set_role(org_id=org_id, user_id=user_id, role="viewer")
    viewer = await _post(api_client, auth_headers(token), long, "2026-01-01")
    assert viewer.status_code == 403, viewer.text
    assert viewer.json()["detail"] == _FORBIDDEN
    assert _start_of(org_id, long) is None

    suffix = uuid.uuid4().hex[:10]
    with SyncSessionLocal() as session:
        other = provision_first_signup(
            session,
            clerk_org_id=f"org_pstart_{suffix}",
            org_name="Other practice",
            clerk_user_id=f"user_pstart_{suffix}",
            email=f"pstart-{suffix}@example.com",
        )
        session.commit()
        other_org_id = other.organisation.id
        other_user = other.user.clerk_user_id
    other_token = make_access_token(
        clerk_user_id=other_user,
        clerk_org_id=f"org_pstart_{suffix}",
        org_uuid=other_org_id,
    )
    hidden = await _post(api_client, auth_headers(other_token), long, "2026-01-01")
    assert hidden.status_code == 404, hidden.text
    assert _start_of(org_id, long) is None
    with SyncSessionLocal() as session:
        set_rls_org_id(session, other_org_id)
        granted = _grant_append_only_delete(session)
        session.execute(
            text("DELETE FROM users WHERE org_id = :oid"),
            {"oid": str(other_org_id)},
        )
        session.execute(
            text("DELETE FROM organisations WHERE id = :oid"),
            {"oid": str(other_org_id)},
        )
        _revoke_append_only_delete(session, granted)
        session.commit()


@pytest.mark.asyncio
async def test_contiguity_refusals_leave_the_start_null(
    api_client: AsyncClient, provisioned_org: dict[str, object]
) -> None:
    org_id = provisioned_org["org_id"]
    company_id = provisioned_org["company_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(company_id, uuid.UUID)
    headers = auth_headers(provisioned_org["token"])
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.add(
            YearEnd(
                org_id=org_id,
                company_id=company_id,
                period_start=date(2025, 1, 1),
                period_end=date(2025, 12, 31),
                pack_id="frs102-1a-ie",
                pack_version="2024.09",
            )
        )
        session.commit()
    gapped = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=None,
        period_end=date(2026, 12, 31),
    )
    previous = await _post(api_client, headers, gapped, "2026-01-02")
    assert previous.status_code == 409, previous.text
    assert "2025-12-31" in previous.json()["detail"]
    assert "2026-01-01" in previous.json()["detail"]
    assert _start_of(org_id, gapped) is None

    overlap_year_end = uuid.uuid4()
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.add(
            YearEnd(
                id=overlap_year_end,
                org_id=org_id,
                company_id=company_id,
                period_start=date(2026, 3, 1),
                period_end=date(2026, 6, 30),
                pack_id="frs102-1a-ie",
                pack_version="2024.09",
            )
        )
        session.commit()
    year_overlap = await _post(api_client, headers, gapped, "2026-01-01")
    assert year_overlap.status_code == 409, year_overlap.text
    assert year_overlap.json()["detail"] == (
        "This period overlaps the statutory draft that ends on 2026-06-30."
    )
    assert _start_of(org_id, gapped) is None
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text("DELETE FROM findraft_year_ends WHERE id = :id"),
            {"id": str(overlap_year_end)},
        )
        session.commit()

    following_year_end = uuid.uuid4()
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.add(
            YearEnd(
                id=following_year_end,
                org_id=org_id,
                company_id=company_id,
                period_start=date(2027, 2, 1),
                period_end=date(2027, 12, 31),
                pack_id="frs102-1a-ie",
                pack_version="2024.09",
            )
        )
        session.commit()
    year_following = await _post(api_client, headers, gapped, "2026-01-01")
    assert year_following.status_code == 409, year_following.text
    assert "2027-02-01" in year_following.json()["detail"]
    assert _start_of(org_id, gapped) is None
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text("DELETE FROM findraft_year_ends WHERE id = :id"),
            {"id": str(following_year_end)},
        )
        session.commit()

    overlap_tb = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=date(2026, 6, 1),
        period_end=date(2026, 8, 31),
    )
    overlapping = await _post(api_client, headers, gapped, "2026-01-01")
    assert overlapping.status_code == 409, overlapping.text
    assert overlapping.json()["detail"] == (
        "This period overlaps the trial balance that ends on 2026-08-31."
    )
    assert _start_of(org_id, gapped) is None
    assert _start_of(org_id, overlap_tb) == "2026-06-01"

    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text("UPDATE trial_balances SET is_deleted = true WHERE id = :id"),
            {"id": str(overlap_tb)},
        )
        session.commit()
    followed = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=None,
        period_end=date(2026, 9, 30),
    )
    following_tb = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 30),
    )
    later = await _post(api_client, headers, followed, "2026-01-01")
    assert later.status_code == 409, later.text
    assert "2026-11-01" in later.json()["detail"]
    assert _start_of(org_id, followed) is None
    assert _start_of(org_id, following_tb) == "2026-11-01"


@pytest.mark.asyncio
async def test_trial_balance_neighbours_refuse_a_gap_or_an_overlap(
    api_client: AsyncClient, provisioned_org: dict[str, object]
) -> None:
    org_id = provisioned_org["org_id"]
    company_id = provisioned_org["company_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(company_id, uuid.UUID)
    headers = auth_headers(provisioned_org["token"])
    previous_tb = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=date(2025, 1, 1),
        period_end=date(2025, 12, 31),
    )
    target = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=None,
        period_end=date(2026, 12, 31),
    )
    previous = await _post(api_client, headers, target, "2026-02-01")
    assert previous.status_code == 409, previous.text
    assert "2025-12-31" in previous.json()["detail"]
    assert "the trial balance" not in previous.json()["detail"]
    assert _start_of(org_id, target) is None
    assert _start_of(org_id, previous_tb) == "2025-01-01"
    overlap_tb = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=date(2026, 6, 1),
        period_end=date(2026, 8, 31),
    )
    overlapping = await _post(api_client, headers, target, "2026-01-01")
    assert overlapping.status_code == 409, overlapping.text
    assert overlapping.json()["detail"] == (
        "This period overlaps the trial balance that ends on 2026-08-31."
    )
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text("UPDATE trial_balances SET is_deleted = true WHERE id = :id"),
            {"id": str(overlap_tb)},
        )
        session.commit()
    following_tb = _insert_file(
        org_id=org_id,
        company_id=company_id,
        period_start=date(2027, 2, 1),
        period_end=date(2027, 12, 31),
    )
    later = await _post(api_client, headers, target, "2026-01-01")
    assert later.status_code == 409, later.text
    assert "2027-02-01" in later.json()["detail"]
    assert _start_of(org_id, target) is None
    assert _start_of(org_id, following_tb) == "2027-02-01"


@pytest.mark.asyncio
async def test_an_open_adopted_draft_takes_the_start_and_the_check_refreshes(
    api_client: AsyncClient, provisioned_org: dict[str, object]
) -> None:
    org_id = provisioned_org["org_id"]
    company_id = provisioned_org["company_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(company_id, uuid.UUID)
    tb_id, year_end_id, draft_id = _adopt(
        org_id=org_id,
        company_id=company_id,
        period_end=date(2026, 12, 31),
        first=True,
    )
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        company = session.get(Company, company_id)
        assert company is not None
        company.incorporated_on = date(2026, 1, 1)
        session.commit()
    headers = auth_headers(provisioned_org["token"])
    saved = await _post(api_client, headers, tb_id, "2026-01-01")
    assert saved.status_code == 200, saved.text
    year_end = _year_end_row(str(year_end_id), org_id)
    assert year_end["period_start"] == "2026-01-01"
    assert year_end["period_end"] == "2026-12-31"
    assert year_end["report_setup"] is None
    board = await api_client.get(
        f"/year-ends/{year_end_id}/drafts/{draft_id}/dashboard",
        headers=headers,
    )
    assert board.status_code == 200, board.text
    checks = {row["code"]: row for row in board.json()["checks"]}
    assert checks["V-CO-011"]["passed"] is True
    assert "date of incorporation" in checks["V-CO-011"]["message"]
    audit = _audit(org_id, "period_start_recorded")
    assert audit[0][1]["year_end_period_start"] == {str(year_end_id): "2026-01-01"}
    assert "100.00" not in json.dumps(audit[0][1])


@pytest.mark.asyncio
async def test_a_final_locked_or_frozen_draft_keeps_the_null_start(
    api_client: AsyncClient, provisioned_org: dict[str, object]
) -> None:
    org_id = provisioned_org["org_id"]
    company_id = provisioned_org["company_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(company_id, uuid.UUID)
    headers = auth_headers(provisioned_org["token"])
    cases = (
        (date(2026, 12, 31), "final", None),
        (date(2025, 12, 31), "locked", None),
        (date(2024, 12, 31), None, True),
    )
    for period_end, status, frozen in cases:
        tb_id, year_end_id, draft_id = _adopt(
            org_id=org_id,
            company_id=company_id,
            period_end=period_end,
        )
        _set_draft(str(draft_id), org_id, status=status, frozen=frozen)
        refused = await _post(api_client, headers, tb_id, f"{period_end.year}-01-01")
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == _LOCKED
        assert _start_of(org_id, tb_id) is None
        assert _year_end_row(str(year_end_id), org_id)["period_start"] is None
    assert _audit(org_id, "period_start_recorded") == []


@pytest.mark.asyncio
async def test_a_first_period_with_an_earlier_period_is_refused(
    api_client: AsyncClient, provisioned_org: dict[str, object]
) -> None:
    org_id = provisioned_org["org_id"]
    company_id = provisioned_org["company_id"]
    assert isinstance(org_id, uuid.UUID)
    assert isinstance(company_id, uuid.UUID)
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.add(
            YearEnd(
                org_id=org_id,
                company_id=company_id,
                period_start=date(2025, 1, 1),
                period_end=date(2025, 12, 31),
                pack_id="frs102-1a-ie",
                pack_version="2024.09",
            )
        )
        session.commit()
    tb_id, year_end_id, _draft_id = _adopt(
        org_id=org_id,
        company_id=company_id,
        period_end=date(2026, 12, 31),
        first=True,
    )
    refused = await _post(
        api_client,
        auth_headers(provisioned_org["token"]),
        tb_id,
        "2026-01-01",
    )
    assert refused.status_code == 409, refused.text
    assert "first financial period" in refused.json()["detail"]
    assert "2025-12-31" in refused.json()["detail"]
    assert _start_of(org_id, tb_id) is None
    assert _year_end_row(str(year_end_id), org_id)["period_start"] is None
