"""In-place narrative edits. Amounts stay the engine's."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import SyncSessionLocal, set_rls_org_id
from app.services.narrative import unexpected_digits
from app.services.statutory_statements import build_statutory_statements
from findraft.models.draft_version import DraftVersion
from tests.conftest import (
    _grant_append_only_delete,
    _revoke_append_only_delete,
    auth_headers,
    make_access_token,
    open_owner_session,
)
from tests.test_company_details import _other_practice
from tests.test_statutory_preview import _open_renderable_year_end
from tests.test_statutory_statements import _golden

_PHRASE = "The directors present this edited report."
_RESET_SOURCE = "Generated wording stays until an edit."


def test_golden_figures_stay_with_the_engine() -> None:
    document = _golden()
    assert document.net_assets == Decimal("455812.00")
    assert document.profit == Decimal("157650.00")
    assert unexpected_digits("Year ended 31 December 2025.") is False
    assert unexpected_digits("Turnover was 12.") is True
    assert build_statutory_statements is not None


def _section(page: dict[str, object], section_id: str) -> dict[str, object]:
    sections = page["sections"]
    assert isinstance(sections, list)
    for row in sections:
        assert isinstance(row, dict)
        if row["section_id"] == section_id:
            return row
    raise AssertionError(section_id)


@pytest.mark.asyncio
async def test_narrative_edit_history_reset_and_print(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    year_end_id, _tb_id = await _open_renderable_year_end(api_client, provisioned_org)
    headers = auth_headers(str(provisioned_org["token"]))
    before = await api_client.get(
        f"/year-ends/{year_end_id}/adopted-trial-balance/statements",
        headers=headers,
    )
    assert before.status_code == 200, before.text
    net_assets = before.json()["net_assets"]

    page = await api_client.get(f"/year-ends/{year_end_id}/narrative", headers=headers)
    assert page.status_code == 200, page.text
    report = _section(page.json(), "directors-report")
    assert report["edited"] is False
    assert report["row_version"] == 0
    assert "Edited" not in str(report["body"])

    digits = await api_client.put(
        f"/year-ends/{year_end_id}/narrative",
        headers=headers,
        json={
            "section_id": "directors-report",
            "body": "Turnover was 12.",
            "row_version": 0,
            "confirm_digits": False,
        },
    )
    assert digits.status_code == 422, digits.text

    saved = await api_client.put(
        f"/year-ends/{year_end_id}/narrative",
        headers=headers,
        json={
            "section_id": "directors-report",
            "body": _PHRASE,
            "row_version": 0,
            "confirm_digits": False,
        },
    )
    assert saved.status_code == 200, saved.text
    edited = _section(saved.json(), "directors-report")
    assert edited["edited"] is True
    assert edited["body"] == _PHRASE
    assert edited["row_version"] == 1

    stale = await api_client.put(
        f"/year-ends/{year_end_id}/narrative",
        headers=headers,
        json={
            "section_id": "directors-report",
            "body": "A second edit.",
            "row_version": 0,
            "confirm_digits": False,
        },
    )
    assert stale.status_code == 409, stale.text

    preview = await api_client.get(
        f"/year-ends/{year_end_id}/statutory-preview",
        headers=headers,
        params={"section": "directors-report"},
    )
    assert preview.status_code == 200, preview.text
    assert _PHRASE in preview.json()["html"]

    pdf = await api_client.get(
        f"/year-ends/{year_end_id}/adopted-trial-balance/statements.pdf",
        headers=headers,
    )
    assert pdf.status_code == 200, pdf.text
    assert pdf.content.startswith(b"%PDF")

    history = await api_client.get(
        f"/year-ends/{year_end_id}/narrative/history",
        headers=headers,
        params={"section_id": "directors-report"},
    )
    assert history.status_code == 200, history.text
    assert history.json()[0]["action"] == "edit"
    assert history.json()[0]["new_text"] == _PHRASE
    assert history.json()[0]["changed_by"]

    after = await api_client.get(
        f"/year-ends/{year_end_id}/adopted-trial-balance/statements",
        headers=headers,
    )
    assert after.status_code == 200, after.text
    assert after.json()["net_assets"] == net_assets

    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        audit = session.execute(
            text(
                "SELECT new_value FROM audit_logs "
                "WHERE org_id = :oid AND action = 'narrative_edited'"
            ),
            {"oid": str(org_id)},
        ).scalar_one()
    assert _PHRASE not in str(audit)
    assert "directors-report" in str(audit)

    reset = await api_client.post(
        f"/year-ends/{year_end_id}/narrative/reset",
        headers=headers,
        json={"section_id": "directors-report", "row_version": 1},
    )
    assert reset.status_code == 200, reset.text
    restored = _section(reset.json(), "directors-report")
    assert restored["edited"] is False
    assert restored["body"] == restored["generated"]

    history_after = await api_client.get(
        f"/year-ends/{year_end_id}/narrative/history",
        headers=headers,
        params={"section_id": "directors-report"},
    )
    assert history_after.json()[-1]["action"] == "reset"
    assert history_after.json()[-1]["new_text"] is None

    printed = await api_client.get(
        f"/year-ends/{year_end_id}/statutory-preview",
        headers=headers,
        params={"section": "directors-report"},
    )
    assert _PHRASE not in printed.json()["html"]


@pytest.mark.asyncio
async def test_narrative_refuses_final_and_hides_another_practice(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    year_end_id, _tb_id = await _open_renderable_year_end(api_client, provisioned_org)
    headers = auth_headers(str(provisioned_org["token"]))
    opened = await api_client.get(f"/year-ends/{year_end_id}/draft", headers=headers)
    assert opened.status_code == 200, opened.text
    draft_id = uuid.UUID(opened.json()["draft_id"])
    saved = await api_client.put(
        f"/year-ends/{year_end_id}/narrative",
        headers=headers,
        json={
            "section_id": "directors-report",
            "body": _PHRASE,
            "row_version": 0,
            "confirm_digits": False,
        },
    )
    assert saved.status_code == 200, saved.text
    preview = await api_client.get(
        f"/year-ends/{year_end_id}/statutory-preview",
        headers=headers,
        params={"section": "directors-report"},
    )
    snapshot_html = preview.json()["html"]
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        draft = session.get(DraftVersion, draft_id)
        assert draft is not None
        draft.status = "final"
        draft.snapshot = {
            "composed_html": snapshot_html,
            "composed_sections": [],
            "statement": {},
        }
        draft.inputs_sha256 = "a" * 64
        draft.engine_sha = "b" * 64
        session.commit()

    refused = await api_client.put(
        f"/year-ends/{year_end_id}/narrative",
        headers=headers,
        json={
            "section_id": "directors-report",
            "body": "A later correction.",
            "row_version": 1,
            "confirm_digits": False,
        },
    )
    assert refused.status_code == 409, refused.text

    final_preview = await api_client.get(
        f"/year-ends/{year_end_id}/statutory-preview",
        headers=headers,
        params={"section": "directors-report"},
    )
    assert final_preview.status_code == 200, final_preview.text
    assert _PHRASE in final_preview.json()["html"]
    assert "A later correction." not in final_preview.json()["html"]

    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        with pytest.raises(DBAPIError):
            session.execute(
                text(
                    "UPDATE findraft_narrative_overrides "
                    "SET body = 'changed' WHERE draft_version_id = :draft"
                ),
                {"draft": str(draft_id)},
            )
            session.commit()
        session.rollback()
    with open_owner_session() as session:
        set_rls_org_id(session, org_id)
        with pytest.raises(DBAPIError):
            session.execute(
                text("DELETE FROM findraft_draft_versions WHERE id = :draft"),
                {"draft": str(draft_id)},
            )
            session.commit()
        session.rollback()

    suffix = uuid.uuid4().hex[:8]
    other_org_id = _other_practice(suffix)
    try:
        hidden = await api_client.get(
            f"/year-ends/{year_end_id}/narrative",
            headers=auth_headers(
                make_access_token(
                    clerk_user_id=f"user_fd_{suffix}",
                    clerk_org_id=f"org_fd_{suffix}",
                    org_uuid=other_org_id,
                )
            ),
        )
        assert hidden.status_code == 404, hidden.text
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
async def test_statement_section_is_not_editable(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    year_end_id, _tb_id = await _open_renderable_year_end(api_client, provisioned_org)
    headers = auth_headers(str(provisioned_org["token"]))
    refused = await api_client.put(
        f"/year-ends/{year_end_id}/narrative",
        headers=headers,
        json={
            "section_id": "sofp",
            "body": _RESET_SOURCE,
            "row_version": 0,
            "confirm_digits": False,
        },
    )
    assert refused.status_code == 409, refused.text
