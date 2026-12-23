"""Roll-forward copies facts as unconfirmed and refuses an invalid record."""

from __future__ import annotations

import uuid
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.db import SyncSessionLocal, set_rls_org_id
from app.services.carried_forward import (
    INVALID_SHAPE,
    LAST_YEAR_WORDING,
    READ_ONLY,
    CarriedForwardRejected,
    parse_carried_forward,
)
from app.services.org_provisioning import provision_first_signup
from tests.conftest import auth_headers, make_access_token
from tests.test_prior_year_comparatives import _draft, _open_year, _pack, _print_role


def test_invalid_carried_forward_shape_is_refused() -> None:
    assert parse_carried_forward(None) is None
    with pytest.raises(CarriedForwardRejected) as missing_version:
        parse_carried_forward({"items": []})
    assert missing_version.value.detail == INVALID_SHAPE
    with pytest.raises(CarriedForwardRejected):
        parse_carried_forward(
            {
                "version": 1,
                "items": [
                    {
                        "key": "accounting_records_location",
                        "kind": "narrative",
                        "section": "directors-report",
                        "label": "Accounting records location",
                        "value": "Office",
                        "narrative": True,
                        "state": "confirmed",
                    }
                ],
            }
        )
    with pytest.raises(CarriedForwardRejected):
        parse_carried_forward({"version": 2, "items": []})


async def _final_source(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> tuple[str, dict[str, str], uuid.UUID, uuid.UUID]:
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    year_end_id, headers, company_id = await _open_year(api_client, provisioned_org)
    pack_id, pack_version = await _pack(api_client, headers, year_end_id)
    source_id = _draft(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
        status="draft",
    )
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        session.execute(
            text(
                """
                UPDATE findraft_year_ends
                   SET accounting_records_location = 'Registered office',
                       related_party_particulars = 'No related party transactions.',
                       approval_date = DATE '2026-03-01',
                       signing_directors = '["Ada Director"]'::jsonb,
                       audit_exemption_claimed = TRUE,
                       audit_exemption_not_excluded = TRUE,
                       size_current_turnover = 100.00,
                       compilation_date = DATE '2026-03-02',
                       compilation_signatory = 'Pat Preparer'
                 WHERE id = :year_end
                """
            ),
            {"year_end": year_end_id},
        )
        session.execute(
            text(
                """
                UPDATE companies
                   SET share_classes = CAST(:classes AS jsonb)
                 WHERE id = :company
                """
            ),
            {
                "company": str(company_id),
                "classes": '[{"class_name":"Ordinary","authorised_number":100,"issued_number":100}]',
            },
        )
        session.execute(
            text(
                """
                INSERT INTO findraft_disclosure_answers (
                  id, org_id, company_id, draft_version_id, flag_name, answer
                ) VALUES (
                  :id, :org, :company, :draft, 'HAS_STOCK', TRUE
                )
                """
            ),
            {
                "id": str(uuid.uuid4()),
                "org": str(org_id),
                "company": str(company_id),
                "draft": str(source_id),
            },
        )
        session.execute(
            text(
                """
                UPDATE findraft_draft_versions
                   SET status = 'final',
                       snapshot = CAST(:snapshot AS jsonb),
                       inputs_sha256 = :sha,
                       engine_sha = :sha
                 WHERE id = :draft
                """
            ),
            {
                "draft": str(source_id),
                "sha": "a" * 64,
                "snapshot": '{"canonical_current":{"CASH":"10.00","RETAINED_EARNINGS":"-10.00"}}',
            },
        )
        session.commit()
    return year_end_id, headers, company_id, source_id


@pytest.mark.asyncio
async def test_roll_forward_carries_facts_unconfirmed_and_leaves_the_never_copy_list(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    _print_role()
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    year_end_id, headers, _company, source_id = await _final_source(
        api_client, provisioned_org
    )
    created = await api_client.post(
        f"/year-ends/{year_end_id}/start-next-year",
        headers=headers,
        json={"confirm": True},
    )
    assert created.status_code == 200, created.text
    nxt = created.json()["year_end_id"]
    draft_id = created.json()["draft_id"]
    carried = await api_client.get(
        f"/year-ends/{nxt}/carried-forward", headers=headers
    )
    assert carried.status_code == 200, carried.text
    body = carried.json()
    assert body["version"] == 1
    labels = {item["label"]: item for item in body["items"]}
    assert labels["Accounting records location"]["state"] == "unconfirmed"
    assert labels["Accounting records location"]["wording_notice"] == LAST_YEAR_WORDING
    assert labels["Related party particulars"]["wording_notice"] == LAST_YEAR_WORDING
    assert labels["Share classes"]["state"] == "unconfirmed"
    assert labels["HAS_STOCK"]["section"] == "disclosures"
    assert "Approval date" in body["not_carried"]
    assert "Current-year figures" in body["not_carried"]
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        row = session.execute(
            text(
                """
                SELECT accounting_records_location, related_party_particulars,
                       approval_date, signing_directors, audit_exemption_claimed,
                       audit_exemption_not_excluded, size_current_turnover,
                       compilation_date, compilation_signatory,
                       adopted_trial_balance_id
                  FROM findraft_year_ends WHERE id = :year_end
                """
            ),
            {"year_end": nxt},
        ).one()
        source_snapshot = session.execute(
            text("SELECT snapshot FROM findraft_draft_versions WHERE id = :id"),
            {"id": str(source_id)},
        ).scalar_one()
    assert row.accounting_records_location == "Registered office"
    assert row.related_party_particulars == "No related party transactions."
    assert row.approval_date is None
    assert row.signing_directors is None
    assert row.audit_exemption_claimed is None
    assert row.audit_exemption_not_excluded is None
    assert row.size_current_turnover is None
    assert row.compilation_date is None
    assert row.compilation_signatory is None
    assert row.adopted_trial_balance_id is None
    assert source_snapshot["canonical_current"]["CASH"] == "10.00"

    draft = await api_client.get(f"/year-ends/{nxt}/draft", headers=headers)
    blocked = await api_client.post(
        f"/year-ends/{nxt}/drafts/{draft_id}/finalise",
        headers={**headers, "Idempotency-Key": "carry-block"},
        json={"row_version": draft.json()["row_version"]},
    )
    assert blocked.status_code == 409, blocked.text
    assert "Accounting records location is unconfirmed" in blocked.json()["detail"]
    assert "Open directors-report" in blocked.json()["detail"]

    for item in body["items"]:
        confirmed = await api_client.post(
            f"/year-ends/{nxt}/carried-forward/confirm",
            headers=headers,
            json={"key": item["key"]},
        )
        assert confirmed.status_code == 200, confirmed.text
    cleared = await api_client.get(
        f"/year-ends/{nxt}/carried-forward", headers=headers
    )
    assert all(item["state"] == "confirmed" for item in cleared.json()["items"])
    assert all(item["wording_notice"] is None for item in cleared.json()["items"])
    again = await api_client.post(
        f"/year-ends/{nxt}/drafts/{draft_id}/finalise",
        headers={**headers, "Idempotency-Key": "carry-clear"},
        json={"row_version": draft.json()["row_version"]},
    )
    assert again.status_code == 409, again.text
    assert "unconfirmed" not in again.json()["detail"]
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        audits = session.execute(
            text(
                """
                SELECT count(*) FROM audit_logs
                 WHERE org_id = :org AND action = 'carried_forward_confirmed'
                   AND entity_id = :year_end
                """
            ),
            {"org": str(org_id), "year_end": nxt},
        ).scalar_one()
    assert int(audits) == len(body["items"])

    suffix = uuid.uuid4().hex[:10]
    clerk_org_id = f"org_carry_{suffix}"
    clerk_user_id = f"user_carry_{suffix}"
    with SyncSessionLocal() as session:
        other = provision_first_signup(
            session,
            clerk_org_id=clerk_org_id,
            org_name="Other practice",
            clerk_user_id=clerk_user_id,
            email=f"carry-{suffix}@example.com",
        )
        session.commit()
        other_org_id = other.organisation.id
    hidden = await api_client.get(
        f"/year-ends/{nxt}/carried-forward",
        headers=auth_headers(
            make_access_token(
                clerk_user_id=clerk_user_id,
                clerk_org_id=clerk_org_id,
                org_uuid=other_org_id,
            )
        ),
    )
    assert hidden.status_code == 404, hidden.text


@pytest.mark.asyncio
async def test_final_draft_refuses_a_carried_confirmation(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    year_end_id, headers, company_id, _source = await _final_source(
        api_client, provisioned_org
    )
    created = await api_client.post(
        f"/year-ends/{year_end_id}/start-next-year",
        headers=headers,
        json={"confirm": True},
    )
    assert created.status_code == 200, created.text
    nxt = created.json()["year_end_id"]
    pack_id, pack_version = await _pack(api_client, headers, nxt)
    _draft(
        org_id=org_id,
        company_id=company_id,
        year_end_id=nxt,
        pack_id=pack_id,
        pack_version=pack_version,
        status="final",
        version_number=2,
        snapshot={"canonical_current": {}},
    )
    refused = await api_client.post(
        f"/year-ends/{nxt}/carried-forward/confirm",
        headers=headers,
        json={"key": "accounting_records_location"},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == READ_ONLY
