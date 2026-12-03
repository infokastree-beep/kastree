"""HTTP smoke of the production image.

Skipped unless PRODUCTION_IMAGE_SMOKE=1. The workflow builds
infra/docker/Dockerfile.backend and runs this file inside that image, with
no checkout directory mounted. The database login is findraft, NOSUPERUSER
and NOBYPASSRLS.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.config import settings
from app.db import SyncSessionLocal, set_rls_org_id
from app.services.draft_workflow import engine_directory, engine_sha
from app.services.org_provisioning import provision_first_signup
from tests.conftest import (
    auth_headers,
    balanced_tb_xlsx_bytes,
    make_access_token,
    open_owner_session,
)
from tests.test_adopted_trial_balance import _draft_version, _snapshot
from tests.test_small_adopted_finalise import _ADMIN, _SMALL, _login_role, _open_small
from tests.test_statutory_compose import _contents_entries, _heading_page, _printed_contents_number

pytestmark = pytest.mark.skipif(
    os.environ.get("PRODUCTION_IMAGE_SMOKE") != "1",
    reason="Runs inside the production image. Not a required check.",
)

_FORBIDDEN = "You don't have permission to access this resource."


def _require_findraft() -> None:
    role, is_super, bypass = _login_role()
    assert role == "findraft"
    assert is_super is False
    assert bypass is False


def _pdf_pages(payload: bytes) -> list[str]:
    exe = shutil.which("pdftotext")
    assert exe is not None, "pdftotext is not installed"
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(payload)
        handle.flush()
        completed = subprocess.run(
            [exe, "-layout", handle.name, "-"],
            check=True,
            capture_output=True,
        )
    pages = completed.stdout.decode("utf-8").split("\f")
    if pages and pages[-1] == "":
        pages.pop()
    return pages


def _assert_liberation(payload: bytes) -> None:
    exe = shutil.which("pdffonts")
    assert exe is not None, "pdffonts is not installed"
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(payload)
        handle.flush()
        completed = subprocess.run(
            [exe, handle.name],
            check=True,
            capture_output=True,
        )
    fonts = completed.stdout.decode("utf-8")
    assert "Liberation" in fonts, fonts


def test_image_holds_the_engine_beside_the_service() -> None:
    """The image copies the engine to /app/findraft/engine. A mount would hide that."""
    _require_findraft()
    engine = engine_directory()
    assert engine is not None
    assert engine == engine.resolve()
    assert str(engine) == "/app/findraft/engine"
    assert list(engine.glob("*.py"))
    digest = engine_sha()
    assert len(digest) == 64


@pytest.mark.asyncio
async def test_unacknowledged_practice_receives_403(
    api_client: AsyncClient,
    provisioned_org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _require_findraft()
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "platform_admin_emails", "")
    response = await api_client.post(
        "/year-ends",
        headers=auth_headers(provisioned_org["token"]),
        json={
            "company_id": str(provisioned_org["company_id"]),
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
        },
    )
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == _FORBIDDEN


@pytest.mark.asyncio
async def test_another_practice_does_not_see_the_trial_balance(
    api_client: AsyncClient,
    provisioned_org: dict,
) -> None:
    _require_findraft()
    headers = auth_headers(provisioned_org["token"])
    upload = await api_client.post(
        "/trial-balances/upload",
        data={
            "company_id": str(provisioned_org["company_id"]),
            "period_start": "2026-01-01",
            "period_end": "2026-06-30",
            "currency": "GBP",
        },
        files={
            "file": (
                "tb.xlsx",
                balanced_tb_xlsx_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=headers,
    )
    assert upload.status_code == 202, upload.text
    tb_id = upload.json()["tb_id"]

    suffix = uuid.uuid4().hex[:10]
    clerk_org_id = f"org_smoke_{suffix}"
    clerk_user_id = f"user_smoke_{suffix}"
    with SyncSessionLocal() as session:
        other = provision_first_signup(
            session,
            clerk_org_id=clerk_org_id,
            org_name="Other practice",
            clerk_user_id=clerk_user_id,
            email=f"smoke-{suffix}@example.com",
        )
        session.commit()
        other_org_id = other.organisation.id
    try:
        other_headers = auth_headers(
            make_access_token(
                clerk_user_id=clerk_user_id,
                clerk_org_id=clerk_org_id,
                org_uuid=other_org_id,
            )
        )
        response = await api_client.get(
            f"/trial-balances/{tb_id}/status",
            headers=other_headers,
        )
        assert response.status_code == 404, response.text
    finally:
        with open_owner_session() as session:
            set_rls_org_id(session, other_org_id)
            session.execute(
                text("DELETE FROM users WHERE org_id = :oid"),
                {"oid": str(other_org_id)},
            )
            session.execute(
                text("DELETE FROM organisations WHERE id = :oid"),
                {"oid": str(other_org_id)},
            )
            session.commit()


@pytest.mark.asyncio
async def test_second_finalise_is_refused_and_contents_match_the_pages(
    api_client: AsyncClient,
    provisioned_org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each printed contents number is the page that heading is on."""
    year_end_id, draft_id, headers = await _open_small(
        api_client,
        provisioned_org,
        monkeypatch,
        _SMALL,
        statutory=_ADMIN,
        key="image-smoke-finalise",
    )
    stored = _snapshot(draft_id, provisioned_org["org_id"])
    assert stored is not None
    with SyncSessionLocal() as session:
        set_rls_org_id(session, provisioned_org["org_id"])
        stored_sha = session.execute(
            text("SELECT engine_sha FROM findraft_draft_versions WHERE id = :id"),
            {"id": draft_id},
        ).scalar_one()
    assert stored_sha == engine_sha()
    statement = stored["statement"]
    assert isinstance(statement, dict)
    assert statement["net_assets"] == "35000.00"
    assert statement["profit"] == "25000.00"

    again = await api_client.post(
        f"/year-ends/{year_end_id}/drafts/{draft_id}/finalise",
        headers={**headers, "Idempotency-Key": "image-smoke-finalise-again"},
        json={"row_version": _draft_version(draft_id, provisioned_org["org_id"])},
    )
    assert again.status_code == 409, again.text
    assert "FINAL output is never recomputed" in again.text

    pdf = await api_client.get(
        f"/year-ends/{year_end_id}/adopted-trial-balance/statements.pdf",
        headers=headers,
    )
    assert pdf.status_code == 200, pdf.text
    assert pdf.content.startswith(b"%PDF")
    _assert_liberation(pdf.content)

    html = stored.get("composed_html")
    assert isinstance(html, str) and html
    pages = _pdf_pages(pdf.content)
    contents_at = _heading_page(pages, "Contents")
    contents_text = "\n".join(pages[contents_at - 1 : contents_at + 1])
    entries = _contents_entries(html)
    assert entries
    for _anchor, label in entries:
        printed = _printed_contents_number(contents_text, label)
        assert printed == _heading_page(pages, label), label
