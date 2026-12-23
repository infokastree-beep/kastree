"""Readiness projection for the review dashboard."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.db import set_rls_org_id

from app.services.dashboard_groups import stops_finalise
from app.services.draft_workflow import Dashboard, _dashboard_dict
from app.services.readiness import STEP_ORDER, project_readiness
from app.services.reconciliation import ReconciliationCheck
from tests.conftest import auth_headers, make_access_token
from tests.conftest import (
    _grant_append_only_delete,
    _revoke_append_only_delete,
    open_owner_session,
)
from tests.test_company_details import _other_practice
from tests.test_adopted_trial_balance import _CASH_PAIR, _insert_tb


def _check(
    code: str, severity: str, passed: bool = False
) -> ReconciliationCheck:
    return ReconciliationCheck(
        code=code, severity=severity, passed=passed, message=f"{code} message"
    )


def _by_id(sections: tuple, section_id: str):
    return next(item for item in sections if item.id == section_id)


def test_projection_blocker_needs_input_complete_and_notices() -> None:
    blocked = project_readiness(
        checks=(_check("V-CO-001", "WARNING"),),
        unanswered=(),
        status="draft",
        can_finalise=False,
        facts=None,
    )
    people = _by_id(blocked, "people")
    assert people.state == "blocker"
    assert people.blocker_codes == ("V-CO-001",)
    assert _by_id(blocked, "cover-and-contents").state == "blocker"
    assert _by_id(blocked, "checks").state == "blocker"
    assert _by_id(blocked, "finalise").state == "blocker"

    notice = project_readiness(
        checks=(_check("V-CO-003", "NOTICE"),),
        unanswered=(),
        status="draft",
        can_finalise=True,
        facts=None,
    )
    people_notice = _by_id(notice, "people")
    assert people_notice.state == "needs input"
    assert people_notice.blocker_codes == ()
    assert stops_finalise(_check("V-CO-003", "NOTICE")) is False
    assert _by_id(notice, "checks").state == "needs input"
    assert _by_id(notice, "finalise").state == "needs input"

    done = project_readiness(
        checks=(
            _check("V-CO-001", "WARNING", passed=True),
            _check("V-CO-003", "NOTICE", passed=True),
        ),
        unanswered=(),
        status="draft",
        can_finalise=True,
        facts=None,
    )
    assert _by_id(done, "people").state == "complete"
    assert _by_id(done, "checks").state == "complete"
    assert [item.id for item in done] == [step[0] for step in STEP_ORDER]
    assert len(done) == 13


def test_policy_disclosure_blocker_does_not_use_notice_as_blocker() -> None:
    sections = project_readiness(
        checks=(_check("V-DISC-001", "CRITICAL"), _check("V-CO-012", "NOTICE")),
        unanswered=("POLICY_CHANGE",),
        status="draft",
        can_finalise=False,
        facts=None,
    )
    assert _by_id(sections, "policies").state == "blocker"
    assert "V-DISC-001" in _by_id(sections, "policies").blocker_codes
    assert _by_id(sections, "company").state == "needs input"
    assert _by_id(sections, "company").blocker_codes == ()


def test_final_readiness_is_complete_when_snapshot_checks_passed() -> None:
    sections = project_readiness(
        checks=(_check("V-TB-001", "CRITICAL", passed=True),),
        unanswered=(),
        status="final",
        can_finalise=False,
        facts=None,
    )
    assert _by_id(sections, "finalise").state == "complete"
    assert _by_id(sections, "statements").state == "complete"
    payload = _dashboard_dict(
        Dashboard(
            draft_id=uuid.uuid4(),
            status="final",
            row_version=2,
            traffic="green",
            can_finalise=False,
            checks=(_check("V-TB-001", "CRITICAL", passed=True),),
            unanswered_disclosures=(),
            carried_disclosures=(),
        )
    )
    rows = payload["readiness_sections"]
    assert isinstance(rows, list)
    assert len(rows) == 13
    assert rows[0]["id"] == "starting-position"
    finalise = rows[-1]
    assert isinstance(finalise, dict)
    assert finalise["state"] == "complete"


@pytest.mark.asyncio
async def test_dashboard_readiness_and_cross_practice_404(
    api_client: AsyncClient, provisioned_org: dict
) -> None:
    headers = auth_headers(provisioned_org["token"])
    tb_id = _insert_tb(
        org_id=provisioned_org["org_id"],
        company_id=provisioned_org["company_id"],
        rows=_CASH_PAIR,
        period_start=date(2026, 1, 1),
    )
    opened = await api_client.post(
        f"/trial-balances/{tb_id}/statutory-year-end",
        headers=headers,
        json={},
    )
    assert opened.status_code == 200, opened.text
    year_end_id = opened.json()["year_end_id"]
    gate = await api_client.post(
        f"/year-ends/{year_end_id}/first-financial-period",
        headers=headers,
    )
    assert gate.status_code == 200, gate.text
    draft = await api_client.get(f"/year-ends/{year_end_id}/draft", headers=headers)
    assert draft.status_code == 200, draft.text
    dashboard_url = (
        f"/year-ends/{year_end_id}/drafts/{draft.json()['draft_id']}/dashboard"
    )
    board = await api_client.get(dashboard_url, headers=headers)
    assert board.status_code == 200, board.text
    sections = board.json()["readiness_sections"]
    assert [row["id"] for row in sections] == [step[0] for step in STEP_ORDER]
    people = next(row for row in sections if row["id"] == "people")
    assert people["state"] == "blocker"
    assert "V-CO-001" in people["blocker_codes"]
    company = next(row for row in sections if row["id"] == "company")
    assert company["state"] in {"blocker", "needs input", "complete"}

    suffix = uuid.uuid4().hex[:8]
    other_org_id = _other_practice(suffix)
    try:
        hidden = await api_client.get(
            dashboard_url,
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
