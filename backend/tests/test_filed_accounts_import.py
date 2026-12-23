"""Import last year's filed accounts. Local read, confirm each value."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from weasyprint import HTML

from app.db import SyncSessionLocal, set_rls_org_id
from app.main import app
from app.services.filed_accounts_import import UNREADABLE, propose_filed_accounts
from app.services.org_provisioning import provision_first_signup
from app.services.prior_year import ALREADY_SAVED, CONFIRM_EACH, FILED_ACCOUNTS
from app.services.source_storage import LocalPracticeStorage, get_source_storage
from tests.conftest import auth_headers, make_access_token
from tests.test_prior_year_comparatives import (
    _FINAL,
    _draft,
    _manual_body,
    _open_year,
    _pack,
    _print_role,
)

@pytest.fixture
def stored_files(tmp_path: Path) -> Iterator[LocalPracticeStorage]:
    store = LocalPracticeStorage(tmp_path)
    app.dependency_overrides[get_source_storage] = lambda: store
    yield store
    app.dependency_overrides.pop(get_source_storage, None)


def _accounts_pdf(*lines: str) -> bytes:
    body = "".join(f"<p>{line}</p>" for line in lines)
    html = f"<html><body><h1>Filed accounts</h1>{body}</body></html>"
    rendered = HTML(string=html).write_pdf()
    assert isinstance(rendered, bytes)
    return rendered


def _balanced_pdf() -> bytes:
    return _accounts_pdf(
        "Cash at bank and in hand 10.00",
        "Called up share capital 10.00",
    )


async def _preview(
    api_client: AsyncClient,
    year_end_id: str,
    headers: dict[str, str],
    pdf: bytes,
    *,
    key: str = "filed-1",
) -> object:
    upload_headers = dict(headers)
    upload_headers["Idempotency-Key"] = key
    return await api_client.post(
        f"/year-ends/{year_end_id}/prior-year/from-filed-accounts",
        headers=upload_headers,
        files={"file": ("last-year.pdf", pdf, "application/pdf")},
    )


def _line_count(year_end_id: str, org_id: uuid.UUID) -> int:
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        return int(
            session.execute(
                text(
                    "SELECT count(*) FROM findraft_prior_year_lines "
                    "WHERE year_end_id = :year_end"
                ),
                {"year_end": year_end_id},
            ).scalar_one()
        )


def test_proposal_keeps_the_excerpt_and_page() -> None:
    proposals = propose_filed_accounts(_balanced_pdf())
    by_line = {row.canonical_line: row for row in proposals}
    assert str(by_line["CASH"].amount) == "10.00"
    assert str(by_line["SHARE_CAPITAL"].amount) == "-10.00"
    assert by_line["CASH"].page == 1
    assert "Cash at bank and in hand" in by_line["CASH"].excerpt
    assert "Called up share capital" in by_line["SHARE_CAPITAL"].excerpt


@pytest.mark.asyncio
async def test_preview_saves_no_comparative_until_each_value_is_confirmed(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
    stored_files: LocalPracticeStorage,
) -> None:
    _print_role()
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    year_end_id, headers, _company = await _open_year(api_client, provisioned_org)
    preview = await _preview(api_client, year_end_id, headers, _balanced_pdf())
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert stored_files.list_keys()
    assert _line_count(year_end_id, org_id) == 0
    page = await api_client.get(f"/year-ends/{year_end_id}/prior-year", headers=headers)
    assert page.json()["prior_year_validated"] is False
    assert page.json()["stored_lines"] == []
    proposals = body["proposals"]
    assert {row["canonical_line"] for row in proposals} == {"CASH", "SHARE_CAPITAL"}
    assert all(row["excerpt"] and row["page"] == 1 for row in proposals)

    unconfirmed = await api_client.post(
        f"/year-ends/{year_end_id}/prior-year/from-filed-accounts/confirm",
        headers=headers,
        json={
            "source_document_id": body["source_document_id"],
            "matches_filed_accounts": True,
            "lines": [
                {
                    "canonical_line": row["canonical_line"],
                    "amount": row["amount"],
                    "confirmed": False,
                }
                for row in proposals
            ],
        },
    )
    assert unconfirmed.status_code == 422, unconfirmed.text
    assert unconfirmed.json()["detail"] == CONFIRM_EACH
    missing_match = await api_client.post(
        f"/year-ends/{year_end_id}/prior-year/from-filed-accounts/confirm",
        headers=headers,
        json={
            "source_document_id": body["source_document_id"],
            "lines": [
                {
                    "canonical_line": row["canonical_line"],
                    "amount": row["amount"],
                    "confirmed": True,
                }
                for row in proposals
            ],
        },
    )
    assert missing_match.status_code == 422, missing_match.text
    assert missing_match.json()["detail"] == FILED_ACCOUNTS
    assert _line_count(year_end_id, org_id) == 0

    saved = await api_client.post(
        f"/year-ends/{year_end_id}/prior-year/from-filed-accounts/confirm",
        headers=headers,
        json={
            "source_document_id": body["source_document_id"],
            "matches_filed_accounts": True,
            "lines": [
                {
                    "canonical_line": row["canonical_line"],
                    "amount": row["amount"],
                    "confirmed": True,
                }
                for row in proposals
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["comparative_source"] == "filed_accounts"
    assert saved.json()["prior_year_validated"] is True
    again = await api_client.post(
        f"/year-ends/{year_end_id}/prior-year/from-filed-accounts/confirm",
        headers=headers,
        json={
            "source_document_id": body["source_document_id"],
            "matches_filed_accounts": True,
            "lines": [
                {
                    "canonical_line": row["canonical_line"],
                    "amount": row["amount"],
                    "confirmed": True,
                }
                for row in proposals
            ],
        },
    )
    assert again.status_code == 409, again.text
    assert again.json()["detail"] == ALREADY_SAVED


@pytest.mark.asyncio
async def test_balance_and_cross_cast_refusals_store_nothing(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
    stored_files: LocalPracticeStorage,
) -> None:
    del stored_files
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    year_end_id, headers, _company = await _open_year(api_client, provisioned_org)
    preview = await _preview(
        api_client,
        year_end_id,
        headers,
        _accounts_pdf(
            "Cash at bank and in hand 10.00",
            "Called up share capital 4.00",
        ),
        key="filed-unbalanced",
    )
    assert preview.status_code == 200, preview.text
    document_id = preview.json()["source_document_id"]

    async def confirm(*pairs: tuple[str, str]) -> object:
        return await api_client.post(
            f"/year-ends/{year_end_id}/prior-year/from-filed-accounts/confirm",
            headers=headers,
            json={
                "source_document_id": document_id,
                "matches_filed_accounts": True,
                "lines": [
                    {
                        "canonical_line": name,
                        "amount": amount,
                        "confirmed": True,
                    }
                    for name, amount in pairs
                ],
            },
        )

    unbalanced = await confirm(("CASH", "10.00"), ("SHARE_CAPITAL", "-4.00"))
    assert unbalanced.status_code == 422, unbalanced.text
    assert "Assets" in unbalanced.json()["detail"]
    retained = await confirm(
        ("CASH", "150.00"),
        ("RETAINED_EARNINGS", "-50.00"),
        ("REVENUE", "-100.00"),
    )
    assert retained.status_code == 422, retained.text
    assert retained.json()["detail"].startswith("RE:")
    fixed = await confirm(("FA_PLANT_COST", "100.00"), ("RETAINED_EARNINGS", "-100.00"))
    assert fixed.status_code == 422, fixed.text
    assert "FA roll-forward" in fixed.json()["detail"]
    assert _line_count(year_end_id, org_id) == 0
    page = await api_client.get(f"/year-ends/{year_end_id}/prior-year", headers=headers)
    assert page.json()["prior_year_validated"] is False


@pytest.mark.asyncio
async def test_unreadable_pdf_and_saved_comparative_are_refused(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
    stored_files: LocalPracticeStorage,
) -> None:
    del stored_files
    year_end_id, headers, _company = await _open_year(api_client, provisioned_org)
    blank = await _preview(
        api_client,
        year_end_id,
        headers,
        _accounts_pdf("Directors' report"),
        key="filed-blank",
    )
    assert blank.status_code == 422, blank.text
    assert blank.json()["detail"] == UNREADABLE
    saved = await api_client.post(
        f"/year-ends/{year_end_id}/prior-year",
        headers=headers,
        json=_manual_body(("CASH", "10.00"), ("SHARE_CAPITAL", "-10.00")),
    )
    assert saved.status_code == 200, saved.text
    blocked = await _preview(
        api_client, year_end_id, headers, _balanced_pdf(), key="filed-saved"
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"] == ALREADY_SAVED
    page = await api_client.get(f"/year-ends/{year_end_id}/prior-year", headers=headers)
    assert page.json()["comparative_source"] == "manual"
    assert page.json()["stored_lines"] == [
        {"canonical_line": "CASH", "amount": "10.00"},
        {"canonical_line": "SHARE_CAPITAL", "amount": "-10.00"},
    ]


@pytest.mark.asyncio
async def test_final_and_other_practice_cannot_import(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
    stored_files: LocalPracticeStorage,
) -> None:
    del stored_files
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    year_end_id, headers, company_id = await _open_year(api_client, provisioned_org)
    pack_id, pack_version = await _pack(api_client, headers, year_end_id)
    _draft(
        org_id=org_id,
        company_id=company_id,
        year_end_id=year_end_id,
        pack_id=pack_id,
        pack_version=pack_version,
        status="final",
    )
    refused = await _preview(
        api_client, year_end_id, headers, _balanced_pdf(), key="filed-final"
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == _FINAL
    confirm = await api_client.post(
        f"/year-ends/{year_end_id}/prior-year/from-filed-accounts/confirm",
        headers=headers,
        json={
            "source_document_id": str(uuid.uuid4()),
            "matches_filed_accounts": True,
            "lines": [
                {
                    "canonical_line": "CASH",
                    "amount": "10.00",
                    "confirmed": True,
                }
            ],
        },
    )
    assert confirm.status_code == 409, confirm.text
    assert confirm.json()["detail"] == _FINAL
    assert _line_count(year_end_id, org_id) == 0

    suffix = uuid.uuid4().hex[:10]
    clerk_org_id = f"org_filed_{suffix}"
    clerk_user_id = f"user_filed_{suffix}"
    with SyncSessionLocal() as session:
        other = provision_first_signup(
            session,
            clerk_org_id=clerk_org_id,
            org_name="Other practice",
            clerk_user_id=clerk_user_id,
            email=f"filed-{suffix}@example.com",
        )
        session.commit()
        other_org_id = other.organisation.id
    token_b = make_access_token(
        clerk_user_id=clerk_user_id,
        clerk_org_id=clerk_org_id,
        org_uuid=other_org_id,
    )
    hidden = await _preview(
        api_client,
        year_end_id,
        auth_headers(token_b),
        _balanced_pdf(),
        key="filed-other",
    )
    assert hidden.status_code == 404, hidden.text
    hidden_confirm = await api_client.post(
        f"/year-ends/{year_end_id}/prior-year/from-filed-accounts/confirm",
        headers=auth_headers(token_b),
        json={
            "source_document_id": str(uuid.uuid4()),
            "matches_filed_accounts": True,
            "lines": [
                {
                    "canonical_line": "CASH",
                    "amount": "10.00",
                    "confirmed": True,
                }
            ],
        },
    )
    assert hidden_confirm.status_code == 404, hidden_confirm.text
