"""Last editor of a document section comes from the audit log."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from tests.conftest import auth_headers, make_access_token
from tests.test_company_details import _other_practice
from tests.test_prior_year_comparatives import _draft, _open_year, _pack
from tests.conftest import (
    _grant_append_only_delete,
    _revoke_append_only_delete,
    open_owner_session,
)
from app.db import set_rls_org_id


@pytest.mark.asyncio
async def test_section_changes_follow_the_audit_log_and_hide_other_practices(
    api_client: AsyncClient, provisioned_org: dict
) -> None:
    year_end_id, headers, _company_id = await _open_year(api_client, provisioned_org)
    empty = await api_client.get(
        f"/year-ends/{year_end_id}/section-changes",
        headers=headers,
    )
    assert empty.status_code == 200, empty.text
    assert empty.json()["sections"] == []

    saved = await api_client.put(
        f"/year-ends/{year_end_id}/company-details",
        headers=headers,
        json={"registered_office": "1 Harbour Street, Dublin"},
    )
    assert saved.status_code == 200, saved.text

    changed = await api_client.get(
        f"/year-ends/{year_end_id}/section-changes",
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    rows = {row["section_id"]: row for row in changed.json()["sections"]}
    assert rows["cover"]["action"] == "company_details_saved"
    assert rows["directors-info"]["action"] == "company_details_saved"
    assert rows["cover"]["changed_by"]
    assert rows["cover"]["changed_at"]

    suffix = uuid.uuid4().hex[:8]
    other_org_id = _other_practice(suffix)
    try:
        hidden = await api_client.get(
            f"/year-ends/{year_end_id}/section-changes",
            headers=auth_headers(
                make_access_token(
                    clerk_user_id=f"user_fd_{suffix}",
                    clerk_org_id=f"org_fd_{suffix}",
                    org_uuid=other_org_id,
                )
            ),
        )
        assert hidden.status_code == 404, hidden.text
        assert hidden.json()["detail"] == "Year end not found"
    finally:
        with open_owner_session() as session:
            session.execute(text("RESET ROLE"))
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
async def test_final_company_details_stay_refused(
    api_client: AsyncClient, provisioned_org: dict
) -> None:
    """A closed draft still refuses the existing company-details PUT."""
    year_end_id, headers, company_id = await _open_year(api_client, provisioned_org)
    pack_id, pack_version = await _pack(api_client, headers, year_end_id)
    _draft(
        org_id=provisioned_org["org_id"],
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
        status="final",
    )
    refused = await api_client.put(
        f"/year-ends/{year_end_id}/company-details",
        headers=headers,
        json={"registered_office": "2 Harbour Street"},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "This draft is final. It cannot be changed."
