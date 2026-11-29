"""Claim Product 1 uploads whose in-process parse task never started.

A redeploy after the 202 response drops the BackgroundTask. The trial balance
stays ``pending`` and a second upload of the same company and period returns
409. This sweep runs in the API process, on startup and about once a minute.

It lists organisations through the existing platform-admin SELECT policy (no
new database function), then claims each practice under that practice's own
row-level security context. The age is the parse job's ``created_at``, so a
re-upload of an old failed row — which deletes and recreates the jobs — is
not taken from the live task. The claim itself is ``begin_parse``.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import SyncSessionLocal, set_rls_org_id
from app.models.organisation import Organisation
from app.models.processing_job import ProcessingJob
from app.models.trial_balance import TrialBalance
from app.services.mapper import SleepFn
from app.services.tb_pipeline import (
    _parse_job_older_than,
    begin_parse,
    finish_claimed_parse,
)

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=2)
_PLACEHOLDER_ORG_ID = "00000000-0000-0000-0000-000000000000"


def sweep_pending_uploads(
    session: Session | None = None,
    *,
    openai_client: object | None = None,
    sleep: SleepFn = time.sleep,
) -> int:
    """Claim and run every stale pending parse. Returns how many were started.

    Pass ``session`` when the caller has already chosen the database role.
    A new session uses the process login, which in production is ``findraft``.
    """
    owns_session = session is None
    if session is None:
        session = SyncSessionLocal()
    started = 0
    try:
        for org_id in _organisation_ids(session):
            try:
                tb_ids = _stale_pending_tb_ids(session, org_id)
            except Exception:
                session.rollback()
                logger.exception(
                    "pending upload sweep could not list org_id=%s", org_id
                )
                continue
            for tb_id in tb_ids:
                try:
                    claim = begin_parse(
                        session,
                        org_id=org_id,
                        tb_id=tb_id,
                        minimum_age=STALE_AFTER,
                    )
                    if claim is None:
                        continue
                    started += 1
                    finish_claimed_parse(
                        session,
                        claim,
                        openai_client=openai_client,
                        sleep=sleep,
                    )
                except Exception:
                    session.rollback()
                    logger.exception("pending upload sweep failed for tb_id=%s", tb_id)
        if started:
            logger.info("pending upload sweep started %s trial balance(s)", started)
        return started
    finally:
        session.rollback()
        if owns_session:
            session.close()


def _organisation_ids(session: Session) -> list[uuid.UUID]:
    """Every organisation id, via the platform-admin SELECT policy.

    ``organisations_self_isolation`` casts ``app.current_org_id`` to uuid, so
    a placeholder has to be set or the OR'd policy errors. It is cleared by
    the rollback before any trial balance is read.
    """
    try:
        session.execute(text("SELECT set_config('app.platform_admin', 'true', true)"))
        session.execute(
            text("SELECT set_config('app.current_org_id', :org_id, true)"),
            {"org_id": _PLACEHOLDER_ORG_ID},
        )
        return list(session.scalars(select(Organisation.id)).all())
    finally:
        session.rollback()


def _stale_pending_tb_ids(session: Session, org_id: uuid.UUID) -> list[uuid.UUID]:
    """Pending trial balances whose parse job was never started, and is old."""
    set_rls_org_id(session, org_id)
    session.execute(text("SELECT set_config('app.platform_admin', 'false', true)"))
    statement = (
        select(TrialBalance.id)
        .join(
            ProcessingJob,
            (ProcessingJob.tb_id == TrialBalance.id)
            & (ProcessingJob.job_type == "parse"),
        )
        .where(
            TrialBalance.status == "pending",
            TrialBalance.is_deleted.is_(False),
            ProcessingJob.status == "pending",
            ProcessingJob.started_at.is_(None),
            _parse_job_older_than(ProcessingJob.created_at, STALE_AFTER),
        )
    )
    return list(session.scalars(statement).all())
