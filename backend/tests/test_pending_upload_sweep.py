"""Pending-upload sweep as the non-superuser application role.

The pytest login is a superuser named findraft, which bypasses row-level
security. These tests SET ROLE findraft_app (NOSUPERUSER, NOBYPASSRLS) on the
same session the sweep uses, and they refuse a fresh session so a dropped
task cannot be claimed by the superuser login.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SyncSessionLocal, set_rls_org_id, sync_engine
from app.models.client import Client
from app.models.company import Company
from app.models.processing_job import ProcessingJob
from app.models.trial_balance import TrialBalance
from app.services.mapper import MappingResult
from app.services.org_provisioning import provision_first_signup
from app.services.pending_upload_sweep import sweep_pending_uploads
from tests.conftest import auth_headers, balanced_tb_xlsx_bytes


def _map_without_network(_session, _company_id, accounts, **_kwargs):
    return [
        MappingResult(
            source_code=account.account_code,
            source_name=account.account_name,
            canonical_line="cash",
            confidence=Decimal("0.99"),
            method="exact",
        )
        for account in accounts
    ]


def _grant_pipeline_tables() -> None:
    with SyncSessionLocal() as session:
        session.execute(
            text(
                """
                GRANT SELECT, INSERT, UPDATE
                ON trial_balances, processing_jobs, account_mappings
                TO findraft_app
                """
            )
        )
        session.commit()


# The sweep commits and rolls back, and SQLAlchemy returns the connection to
# the pool at each transaction boundary. Arming these listeners makes every
# checkout during the test the non-superuser role, and every checkin restores
# the login, including a connection the sweep put back mid-run.
_APP_ROLE_ARMED = False


@event.listens_for(sync_engine, "checkout")
def _checkout_as_app_role(dbapi_connection, _record, _proxy) -> None:
    if not _APP_ROLE_ARMED:
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("SET ROLE findraft_app")
    cursor.close()


@event.listens_for(sync_engine, "checkin")
def _checkin_restore_login(dbapi_connection, _record) -> None:
    if not _APP_ROLE_ARMED:
        return
    dbapi_connection.rollback()
    cursor = dbapi_connection.cursor()
    cursor.execute("RESET ROLE")
    cursor.execute("RESET lock_timeout")
    cursor.execute("RESET statement_timeout")
    cursor.close()
    dbapi_connection.commit()


def _arm_app_role() -> None:
    global _APP_ROLE_ARMED
    _APP_ROLE_ARMED = True


def _disarm_app_role() -> None:
    global _APP_ROLE_ARMED
    _APP_ROLE_ARMED = False


def _as_app_role(session: Session) -> None:
    session.execute(text("SET ROLE findraft_app"))
    _assert_app_role(session)


def _release_app_session(session: Session) -> None:
    """Close while the listeners are still armed so checkin restores the login."""
    session.rollback()
    session.close()


def _assert_app_role(session: Session) -> None:
    row = session.execute(
        text(
            """
            SELECT current_user AS executing_role, r.rolsuper, r.rolbypassrls
            FROM pg_roles AS r
            WHERE r.rolname = current_user
            """
        )
    ).one()
    assert row.executing_role == "findraft_app"
    assert row.rolsuper is False
    assert row.rolbypassrls is False


def _refuse_new_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refused(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("sweep opened its own database session")

    monkeypatch.setattr(
        "app.services.pending_upload_sweep.SyncSessionLocal",
        _refused,
    )
    monkeypatch.setattr("app.services.tb_pipeline.SyncSessionLocal", _refused)


@pytest.fixture(autouse=True)
def _stub_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.tb_pipeline.map_accounts_for_company",
        _map_without_network,
    )


def _write_tb_file() -> str:
    root = Path(settings.upload_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{uuid.uuid4()}.xlsx"
    path.write_bytes(balanced_tb_xlsx_bytes())
    return f"file://{path}"


def _seed_pending(
    *,
    company_id: uuid.UUID,
    period_end: date,
    file_url: str,
    age: timedelta | None,
    attempt_count: int = 0,
    max_attempts: int = 3,
) -> uuid.UUID:
    with SyncSessionLocal() as session:
        tb = TrialBalance(
            company_id=company_id,
            period_end=period_end,
            period_start=date(period_end.year, 1, 1),
            file_url=file_url,
            file_type="xlsx",
            file_size_bytes=32,
            status="pending",
            currency="GBP",
        )
        session.add(tb)
        session.flush()
        parse_job = ProcessingJob(
            tb_id=tb.id,
            job_type="parse",
            status="pending",
            step="Queued for parsing",
            progress_pct=0,
            attempt_count=attempt_count,
            max_attempts=max_attempts,
        )
        map_job = ProcessingJob(
            tb_id=tb.id,
            job_type="map",
            status="pending",
            step="Queued for mapping",
            progress_pct=0,
        )
        session.add(parse_job)
        session.add(map_job)
        session.flush()
        if age is not None:
            session.execute(
                text(
                    """
                    UPDATE processing_jobs
                    SET created_at = statement_timestamp() - make_interval(secs => :secs)
                    WHERE id = :id
                    """
                ),
                {"secs": int(age.total_seconds()), "id": parse_job.id},
            )
        tb_id = tb.id
        session.commit()
        return tb_id


def _load(session: Session, org_id: uuid.UUID, tb_id: uuid.UUID) -> TrialBalance | None:
    """Re-read under this org. A cached row from another org must not count."""
    session.expire_all()
    set_rls_org_id(session, org_id)
    return session.get(TrialBalance, tb_id)


def _parse_job(session: Session, tb_id: uuid.UUID) -> ProcessingJob:
    job = session.scalar(
        select(ProcessingJob).where(
            ProcessingJob.tb_id == tb_id,
            ProcessingJob.job_type == "parse",
        )
    )
    assert job is not None
    return job


def test_dropped_pending_upload_is_parsed_and_a_young_one_is_left(
    provisioned_org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task that never started is claimed; a job younger than two minutes is not.

    A second practice's stale row is invisible under the first org and is
    still claimed, which only works by setting that practice's org context.
    """
    _grant_pipeline_tables()
    _refuse_new_sessions(monkeypatch)
    stale_url = _write_tb_file()
    other_url = _write_tb_file()
    young_url = _write_tb_file()
    org_id = provisioned_org["org_id"]
    company_id = provisioned_org["company_id"]
    stale_id = _seed_pending(
        company_id=company_id,
        period_end=date(2026, 6, 30),
        file_url=stale_url,
        age=timedelta(minutes=3),
    )
    young_id = _seed_pending(
        company_id=company_id,
        period_end=date(2026, 7, 31),
        file_url=young_url,
        age=timedelta(seconds=30),
    )

    suffix = uuid.uuid4().hex[:10]
    with SyncSessionLocal() as session:
        provisioned = provision_first_signup(
            session,
            clerk_org_id=f"org_sweep_{suffix}",
            org_name=f"Sweep Org {suffix}",
            clerk_user_id=f"user_sweep_{suffix}",
            email=f"sweep-{suffix}@example.com",
        )
        other_org_id = provisioned.organisation.id
        set_rls_org_id(session, other_org_id)
        client = Client(org_id=other_org_id, name=f"Client {suffix}")
        session.add(client)
        session.flush()
        company = Company(
            client_id=client.id,
            org_id=other_org_id,
            name=f"Company {suffix} Limited",
            functional_currency="GBP",
            country_of_incorporation="IE",
        )
        session.add(company)
        session.commit()
        other_company_id = company.id

    other_id = _seed_pending(
        company_id=other_company_id,
        period_end=date(2026, 6, 30),
        file_url=other_url,
        age=timedelta(minutes=3),
    )

    session = SyncSessionLocal()
    try:
        _arm_app_role()
        _as_app_role(session)
        hidden = _load(session, org_id, other_id)
        assert hidden is None
        session.rollback()

        started = sweep_pending_uploads(session, sleep=lambda _seconds: None)
        assert started == 2
        _assert_app_role(session)

        stale = _load(session, org_id, stale_id)
        assert stale is not None
        assert stale.status == "mapping"
        assert stale.parsed_data is not None
        assert stale.parsed_data["rows"]
        parse_job = _parse_job(session, stale_id)
        assert parse_job.status == "complete"
        assert parse_job.attempt_count == 1
        assert parse_job.step == "Parsing trial balance file"
        map_status = session.execute(
            text(
                """
                SELECT status FROM processing_jobs
                WHERE tb_id = :tb_id AND job_type = 'map'
                """
            ),
            {"tb_id": stale_id},
        ).scalar_one()
        assert map_status == "complete"

        young = _load(session, org_id, young_id)
        assert young is not None
        assert young.status == "pending"
        assert young.parsed_data is None
        young_job = _parse_job(session, young_id)
        assert young_job.status == "pending"
        assert young_job.started_at is None
        assert young_job.attempt_count == 0

        still_hidden = _load(session, org_id, other_id)
        assert still_hidden is None
        other = _load(session, other_org_id, other_id)
        assert other is not None
        assert other.status == "mapping"
        assert other.parsed_data is not None
    finally:
        try:
            _release_app_session(session)
        finally:
            _disarm_app_role()
        with SyncSessionLocal() as cleanup:
            set_rls_org_id(cleanup, other_org_id)
            cleanup.execute(
                text(
                    """
                    DELETE FROM processing_jobs WHERE tb_id IN (
                        SELECT id FROM trial_balances WHERE company_id = :company_id
                    )
                    """
                ),
                {"company_id": other_company_id},
            )
            cleanup.execute(
                text("DELETE FROM account_mappings WHERE company_id = :company_id"),
                {"company_id": other_company_id},
            )
            cleanup.execute(
                text("DELETE FROM trial_balances WHERE company_id = :company_id"),
                {"company_id": other_company_id},
            )
            cleanup.execute(
                text("DELETE FROM companies WHERE id = :company_id"),
                {"company_id": other_company_id},
            )
            cleanup.execute(
                text("DELETE FROM clients WHERE org_id = :org_id"),
                {"org_id": other_org_id},
            )
            cleanup.execute(
                text("DELETE FROM users WHERE org_id = :org_id"),
                {"org_id": other_org_id},
            )
            cleanup.execute(
                text("DELETE FROM organisations WHERE id = :org_id"),
                {"org_id": other_org_id},
            )
            cleanup.commit()


def test_locked_pending_upload_is_skipped(
    provisioned_org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FOR UPDATE SKIP LOCKED leaves a row another session already holds."""
    _grant_pipeline_tables()
    _refuse_new_sessions(monkeypatch)
    file_url = _write_tb_file()
    org_id = provisioned_org["org_id"]
    tb_id = _seed_pending(
        company_id=provisioned_org["company_id"],
        period_end=date(2026, 8, 31),
        file_url=file_url,
        age=timedelta(minutes=3),
    )

    holder = SyncSessionLocal()
    sweeper = SyncSessionLocal()
    try:
        _arm_app_role()
        _as_app_role(holder)
        set_rls_org_id(holder, org_id)
        holder.execute(text("SET lock_timeout = '5s'"))
        locked = holder.execute(
            text("SELECT id FROM trial_balances WHERE id = :id FOR UPDATE"),
            {"id": tb_id},
        ).scalar_one()
        assert locked == tb_id

        _as_app_role(sweeper)
        sweeper.execute(text("SET statement_timeout = '5s'"))
        started = sweep_pending_uploads(sweeper, sleep=lambda _seconds: None)
        assert started == 0
        _assert_app_role(sweeper)

        row = _load(sweeper, org_id, tb_id)
        assert row is not None
        assert row.status == "pending"
        assert row.parsed_data is None
        job = _parse_job(sweeper, tb_id)
        assert job.attempt_count == 0
        assert job.started_at is None
    finally:
        try:
            _release_app_session(holder)
            _release_app_session(sweeper)
        finally:
            _disarm_app_role()


async def test_missing_file_fails_and_the_same_period_can_be_uploaded(
    api_client: AsyncClient,
    provisioned_org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing file uses the failed status, which is what clears the 409."""
    _grant_pipeline_tables()
    _refuse_new_sessions(monkeypatch)
    org_id = provisioned_org["org_id"]
    missing = f"file://{settings.upload_dir}/missing-{uuid.uuid4()}.xlsx"
    tb_id = _seed_pending(
        company_id=provisioned_org["company_id"],
        period_end=date(2026, 9, 30),
        file_url=missing,
        age=timedelta(minutes=3),
    )

    session = SyncSessionLocal()
    try:
        _arm_app_role()
        _as_app_role(session)
        started = sweep_pending_uploads(session, sleep=lambda _seconds: None)
        assert started == 1
        _assert_app_role(session)
        failed = _load(session, org_id, tb_id)
        assert failed is not None
        assert failed.status == "failed"
        assert failed.parsed_data is None
        job = _parse_job(session, tb_id)
        assert job.status == "failed"
        assert job.attempt_count == 1
    finally:
        try:
            _release_app_session(session)
        finally:
            _disarm_app_role()

    monkeypatch.setattr(
        "app.services.tb_pipeline.SyncSessionLocal",
        SyncSessionLocal,
    )
    monkeypatch.setattr(
        "app.services.pending_upload_sweep.SyncSessionLocal",
        SyncSessionLocal,
    )

    files = {
        "file": (
            "tb.xlsx",
            balanced_tb_xlsx_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }
    retry = await api_client.post(
        "/trial-balances/upload",
        data={
            "company_id": str(provisioned_org["company_id"]),
            "period_start": "2026-01-01",
            "period_end": "2026-09-30",
            "currency": "GBP",
        },
        files=files,
        headers=auth_headers(provisioned_org["token"]),
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["tb_id"] == str(tb_id)


def test_parse_errors_stop_once_max_attempts_is_reached(
    provisioned_org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bad file is returned to pending until the stored attempt budget is spent."""
    _grant_pipeline_tables()
    _refuse_new_sessions(monkeypatch)
    root = Path(settings.upload_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{uuid.uuid4()}.xlsx"
    path.write_bytes(b"this is not a workbook")
    org_id = provisioned_org["org_id"]
    tb_id = _seed_pending(
        company_id=provisioned_org["company_id"],
        period_end=date(2026, 10, 31),
        file_url=f"file://{path}",
        age=timedelta(minutes=3),
        max_attempts=2,
    )

    session = SyncSessionLocal()
    try:
        _arm_app_role()
        _as_app_role(session)
        first = sweep_pending_uploads(session, sleep=lambda _seconds: None)
        assert first == 1
        waiting = _load(session, org_id, tb_id)
        assert waiting is not None
        assert waiting.status == "pending"
        job = _parse_job(session, tb_id)
        assert job.status == "pending"
        assert job.started_at is None
        assert job.attempt_count == 1
        assert job.step == "Queued for parsing"

        second = sweep_pending_uploads(session, sleep=lambda _seconds: None)
        assert second == 1
        _assert_app_role(session)
        finished = _load(session, org_id, tb_id)
        assert finished is not None
        assert finished.status == "failed"
        job_after = _parse_job(session, tb_id)
        assert job_after.attempt_count == 2
        assert job_after.status == "failed"
    finally:
        try:
            _release_app_session(session)
        finally:
            _disarm_app_role()


def test_attempts_already_used_fail_without_reading_the_file(
    provisioned_org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending job that has already reached max_attempts is failed in the claim."""
    _grant_pipeline_tables()
    _refuse_new_sessions(monkeypatch)
    file_url = _write_tb_file()
    org_id = provisioned_org["org_id"]
    tb_id = _seed_pending(
        company_id=provisioned_org["company_id"],
        period_end=date(2026, 11, 30),
        file_url=file_url,
        age=timedelta(minutes=3),
        attempt_count=3,
        max_attempts=3,
    )

    session = SyncSessionLocal()
    try:
        _arm_app_role()
        _as_app_role(session)
        started = sweep_pending_uploads(session, sleep=lambda _seconds: None)
        assert started == 0
        _assert_app_role(session)
        failed = _load(session, org_id, tb_id)
        assert failed is not None
        assert failed.status == "failed"
        assert failed.parsed_data is None
        assert failed.error_message == (
            "Parsing did not start within the allowed attempts."
        )
        job = _parse_job(session, tb_id)
        assert job.attempt_count == 3
        assert job.status == "failed"
    finally:
        try:
            _release_app_session(session)
        finally:
            _disarm_app_role()
