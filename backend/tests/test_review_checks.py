"""On-request review checks. Golden figures stay the engine's."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.services.disclosure_groups import catalogue_flags, present_disclosure_questions
from app.services.reconciliation import ReconciliationCheck
from app.services.review_checks import (
    agreement_results,
    arithmetic_results,
    disclosure_results,
    foot_income,
    review_guidance,
)
from app.services.statutory_present import statement_response
from findraft.models.draft_version import DraftVersion
from app.db import SyncSessionLocal, set_rls_org_id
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

_GUIDANCE = Path(__file__).resolve().parents[1] / "app" / "content" / "review_guidance.json"


def _answered() -> dict[str, bool]:
    return {flag: False for flag in catalogue_flags()}


def _passing_report_checks() -> tuple[ReconciliationCheck, ...]:
    return (
        ReconciliationCheck("V-CO-029", "PASS", True, "The location of the accounting records is recorded."),
        ReconciliationCheck("V-CO-030", "PASS", True, "The interim dividend is recorded."),
        ReconciliationCheck("V-CO-031", "PASS", True, "The recommended dividend is recorded."),
        ReconciliationCheck("V-CO-032", "PASS", True, "Directors' and secretary's interests in shares are recorded."),
    )


def test_guidance_covers_every_question_and_directors_report_fact() -> None:
    loaded = json.loads(_GUIDANCE.read_text(encoding="utf-8"))
    assert loaded["wording_status"] == "reviewer-to-confirm"
    disclosures = loaded["disclosures"]
    report = loaded["directors_report"]
    assert set(disclosures) == set(catalogue_flags())
    assert set(report) == {
        "accounting_records_location",
        "interim_dividend",
        "recommended_dividend",
        "share_interests",
        "own_shares_particulars",
        "subsequent_events_particulars",
        "research_development",
        "political_donations",
        "accounting_period_change_filed",
    }
    for bucket in (disclosures, report):
        for entry in bucket.values():
            assert entry["how_to"]
            assert entry["example"]
            assert not any(char.isdigit() for char in entry["example"])
    assert review_guidance()["banner"]


def test_golden_arithmetic_and_agreement_pass() -> None:
    document = _golden()
    assert document.net_assets == Decimal("455812.00")
    assert document.profit == Decimal("157650.00")
    retained = next(row for row in document.sofp if row.label == "Profit and loss account")
    assert retained.current == Decimal("455712.00")
    results = arithmetic_results(
        income=document.income,
        sofp=document.sofp,
        notes=document.notes,
        checks=document.checks,
        rounding_flags=document.rounding_flags,
        renderable=True,
    )
    assert results
    assert all(item.status == "pass" for item in results)
    assert any(item.title == "V-TB-001" for item in results)
    assert any(item.title == "V-BS-001" for item in results)
    assert any(item.title == "V-RE-001" for item in results)
    assert any(item.title == "V-FA-001" for item in results)
    assert any(item.id.startswith("rounding-") for item in results)


def test_misfooted_income_shows_the_working() -> None:
    document = _golden()
    rows = tuple(
        replace(row, current=row.current + Decimal("1.00"))
        if row.label == "Gross profit"
        else row
        for row in document.income
    )
    failed = [item for item in foot_income(rows) if item.status != "pass"]
    gross = next(item for item in failed if item.title.endswith("Gross profit"))
    assert gross.status == "blocker"
    assert [line.label for line in gross.working] == [
        "Turnover",
        "Cost of sales",
        "Gross profit",
    ]
    assert gross.sum == Decimal("841700.00")
    assert gross.difference == Decimal("1.00")
    assert document.net_assets == Decimal("455812.00")


def test_passing_fixture_shows_all_pass() -> None:
    document = _golden()
    questions = present_disclosure_questions(_answered())
    report = "\n".join(
        (
            "No interim dividend was paid during the financial year.",
            "The directors do not recommend a final dividend.",
            "No dividend has been recorded for the financial year.",
        )
    )
    note = (
        "No dividend was paid during the financial year and the directors "
        "do not recommend a dividend."
    )
    results = (
        arithmetic_results(
            income=document.income,
            sofp=document.sofp,
            notes=document.notes,
            checks=document.checks,
            rounding_flags=document.rounding_flags,
            renderable=True,
        )
        + agreement_results(
            sofp=document.sofp,
            notes=document.notes,
            checks=document.checks,
            pages=(("Directors' report", (report,)),),
            expected_report=(
                "No interim dividend was paid during the financial year.",
                "The directors do not recommend a final dividend.",
            ),
            note_bodies=(note,),
            expected_dividend_note=(note,),
            interim=Decimal("0"),
            recommended=Decimal("0"),
            face_dividends=Decimal("0"),
            revaluation_answer=False,
            renderable=True,
        )
        + disclosure_results(
            questions=questions,
            report_checks=_passing_report_checks(),
            period_change_filed=False,
        )
    )
    assert results
    assert all(item.status == "pass" for item in results)
    assert {item.group for item in results} == {"arithmetic", "agreement", "disclosures"}


def _draft_state(org_id: uuid.UUID, draft_id: uuid.UUID) -> tuple[str, int, object]:
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        draft = session.get(DraftVersion, draft_id)
        assert draft is not None
        return draft.status, draft.row_version, draft.snapshot


@pytest.mark.asyncio
async def test_review_checks_run_and_hide_another_practice(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    year_end_id, _tb_id = await _open_renderable_year_end(api_client, provisioned_org)
    headers = auth_headers(str(provisioned_org["token"]))
    before = await api_client.get(
        f"/year-ends/{year_end_id}/review-checks",
        headers=headers,
    )
    assert before.status_code == 200, before.text
    assert before.json()["last_run"]["ran_at"] is None
    assert before.json()["results"] == []

    ran = await api_client.post(
        f"/year-ends/{year_end_id}/review-checks",
        headers=headers,
    )
    assert ran.status_code == 200, ran.text
    body = ran.json()
    assert body["last_run"]["ran_by"]
    assert body["last_run"]["ran_at"]
    groups = {row["group"] for row in body["results"]}
    assert groups == {"arithmetic", "agreement", "disclosures"}
    assert any(row["title"] == "V-TB-001" and row["status"] == "pass" for row in body["results"])
    assert any(row["group"] == "arithmetic" and row["status"] == "pass" for row in body["results"])
    assert body["wording_banner"].startswith("This wording is reviewer-to-confirm")

    again = await api_client.get(
        f"/year-ends/{year_end_id}/review-checks",
        headers=headers,
    )
    assert again.status_code == 200, again.text
    assert again.json()["last_run"]["ran_at"] == body["last_run"]["ran_at"]
    assert again.json()["results"] == []

    suffix = uuid.uuid4().hex[:8]
    other_org_id = _other_practice(suffix)
    try:
        hidden = await api_client.post(
            f"/year-ends/{year_end_id}/review-checks",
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
async def test_review_checks_do_not_write_a_final_draft(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    year_end_id, _tb_id = await _open_renderable_year_end(api_client, provisioned_org)
    headers = auth_headers(str(provisioned_org["token"]))
    opened = await api_client.get(f"/year-ends/{year_end_id}/draft", headers=headers)
    assert opened.status_code == 200, opened.text
    draft_id = uuid.UUID(opened.json()["draft_id"])
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    snapshot = {"statement": statement_response(_golden()).model_dump(mode="json")}
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        draft = session.get(DraftVersion, draft_id)
        assert draft is not None
        draft.status = "final"
        draft.snapshot = snapshot
        draft.inputs_sha256 = "a" * 64
        draft.engine_sha = "b" * 64
        session.commit()
    status, version, stored = _draft_state(org_id, draft_id)
    assert status == "final"

    ran = await api_client.post(
        f"/year-ends/{year_end_id}/review-checks",
        headers=headers,
    )
    assert ran.status_code == 200, ran.text
    assert any(
        row["group"] == "arithmetic" and row["status"] == "pass"
        for row in ran.json()["results"]
    )
    assert ran.json()["last_run"]["ran_at"] is None

    after_status, after_version, after_snapshot = _draft_state(org_id, draft_id)
    assert after_status == "final"
    assert after_version == version
    assert after_snapshot == stored
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        count = session.execute(
            text(
                "SELECT count(*) FROM audit_logs "
                "WHERE org_id = :oid AND action = 'review_checks_run'"
            ),
            {"oid": str(org_id)},
        ).scalar_one()
    assert count == 0
