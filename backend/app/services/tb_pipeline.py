"""Background parse → map pipeline for trial balance uploads (MVP BackgroundTasks).

The in-process task and the pending-upload sweeper share ``begin_parse``:
``FOR UPDATE SKIP LOCKED``, then the same first commit (status ``parsing``,
parse job ``running``, step "Parsing trial balance file"). The sweeper adds
the age filter. ``attempt_count`` is incremented on that commit and stops the
job once it reaches ``max_attempts``.

Tracked gap: Tier 4 OpenAI runs synchronously inside this sync background task
and can block the event loop on slow/hung LLM calls. See docs/tracked-gaps.md.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import SyncSessionLocal, set_rls_org_id
from app.models.account_mapping import AccountMapping
from app.models.processing_job import ProcessingJob
from app.models.trial_balance import TrialBalance
from app.services.mapper import (
    MappingResult,
    SleepFn,
    map_accounts_for_company,
)
from app.services.parser import TBRow, parse_tb_file

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_job_older_than(column: Any, minimum_age: timedelta) -> Any:
    """True when the parse job was created more than ``minimum_age`` ago.

    The clock is the database clock. The seconds value is an int this process
    computed, not a string from outside.
    """
    seconds = int(minimum_age.total_seconds())
    return column < text(f"statement_timestamp() - make_interval(secs => {seconds})")


def _tb_row_to_dict(row: TBRow) -> dict[str, Any]:
    return {
        "account_code": row.account_code,
        "account_name": row.account_name,
        "debit": str(row.debit),
        "credit": str(row.credit),
        "net_balance": str(row.net_balance),
        "currency": row.currency,
        "row_index": row.row_index,
    }


@dataclass(frozen=True)
class ParseClaim:
    """A parse job this process has committed into the running state."""

    tb_id: uuid.UUID
    org_id: uuid.UUID
    parse_job_id: uuid.UUID
    map_job_id: uuid.UUID


def run_parse_and_map_job(
    *,
    tb_id: uuid.UUID,
    org_id: uuid.UUID,
    parse_job_id: uuid.UUID,
    map_job_id: uuid.UUID,
    openai_client: Any | None = None,
    sleep: SleepFn = time.sleep,
) -> None:
    """Parse the uploaded file then run mapper tiers 1–4; update jobs + TB status.

    The claim has no age filter: a new upload must start immediately. The
    sweeper uses the same claim with the two-minute filter.
    """
    with SyncSessionLocal() as session:
        claim = begin_parse(session, org_id=org_id, tb_id=tb_id, minimum_age=None)
        if claim is None:
            return
        if claim.parse_job_id != parse_job_id or claim.map_job_id != map_job_id:
            logger.error(
                "parse/map claimed different jobs for tb_id=%s",
                tb_id,
            )
        finish_claimed_parse(
            session,
            claim,
            openai_client=openai_client,
            sleep=sleep,
        )


def begin_parse(
    session: Session,
    *,
    org_id: uuid.UUID,
    tb_id: uuid.UUID,
    minimum_age: timedelta | None,
) -> ParseClaim | None:
    """Lock one pending parse and commit the first status change.

    Returns None when the row is missing, already taken, younger than
    ``minimum_age``, or the parse job has already used ``max_attempts``.
    The exhausted case is committed as ``failed`` so the company and period
    can be uploaded again. ``platform_admin`` is cleared before the lock so
    this never reads another practice's trial balances.
    """
    set_rls_org_id(session, org_id)
    session.execute(text("SELECT set_config('app.platform_admin', 'false', true)"))
    statement = (
        select(TrialBalance, ProcessingJob)
        .join(
            ProcessingJob,
            (ProcessingJob.tb_id == TrialBalance.id)
            & (ProcessingJob.job_type == "parse"),
        )
        .where(
            TrialBalance.id == tb_id,
            TrialBalance.status == "pending",
            TrialBalance.is_deleted.is_(False),
            ProcessingJob.status == "pending",
            ProcessingJob.started_at.is_(None),
        )
        .with_for_update(skip_locked=True, of=TrialBalance)
        .limit(1)
    )
    if minimum_age is not None:
        statement = statement.where(
            _parse_job_older_than(ProcessingJob.created_at, minimum_age)
        )
    row = session.execute(statement).first()
    if row is None:
        session.rollback()
        _log_unclaimed(session, org_id=org_id, tb_id=tb_id)
        return None

    tb, parse_job = row
    map_job = session.scalar(
        select(ProcessingJob)
        .where(
            ProcessingJob.tb_id == tb.id,
            ProcessingJob.job_type == "map",
        )
        .limit(1)
    )
    if map_job is None:
        session.rollback()
        logger.error("Missing TB/jobs for parse/map tb_id=%s", tb_id)
        return None

    if parse_job.attempt_count >= parse_job.max_attempts:
        _mark_attempts_exhausted(tb, parse_job, map_job)
        session.commit()
        logger.info(
            "parse/map marked tb_id=%s failed: parse attempts exhausted",
            tb.id,
        )
        return None

    parse_job.attempt_count += 1
    tb.status = "parsing"
    tb.error_message = None
    parse_job.status = "running"
    parse_job.started_at = _utcnow()
    parse_job.step = "Parsing trial balance file"
    parse_job.progress_pct = 10
    parse_job.error_message = None
    session.commit()
    logger.info(
        "parse/map claimed tb_id=%s attempt=%s of %s",
        tb.id,
        parse_job.attempt_count,
        parse_job.max_attempts,
    )
    return ParseClaim(
        tb_id=tb.id,
        org_id=org_id,
        parse_job_id=parse_job.id,
        map_job_id=map_job.id,
    )


def finish_claimed_parse(
    session: Session,
    claim: ParseClaim,
    *,
    openai_client: Any | None = None,
    sleep: SleepFn = time.sleep,
) -> None:
    """Read the file, map the rows, and commit. The claim is already committed."""
    try:
        set_rls_org_id(session, claim.org_id)
        tb = session.get(TrialBalance, claim.tb_id)
        parse_job = session.get(ProcessingJob, claim.parse_job_id)
        map_job = session.get(ProcessingJob, claim.map_job_id)
        if tb is None or parse_job is None or map_job is None:
            logger.error("Missing TB/jobs for parse/map tb_id=%s", claim.tb_id)
            session.rollback()
            return

        path = Path(tb.file_url.removeprefix("file://"))
        file_bytes = path.read_bytes()
        rows = parse_tb_file(
            file_bytes,
            filename=path.name,
            functional_currency=tb.currency or "GBP",
        )
        tb.parsed_data = {"rows": [_tb_row_to_dict(row) for row in rows]}
        tb.raw_data = {"filename": path.name, "size_bytes": tb.file_size_bytes}
        parse_job.status = "complete"
        parse_job.progress_pct = 100
        parse_job.completed_at = _utcnow()
        session.commit()

        set_rls_org_id(session, claim.org_id)
        tb.status = "mapping"
        map_job.status = "running"
        map_job.started_at = _utcnow()
        map_job.step = "Mapping accounts (tiers 1–4)"
        map_job.progress_pct = 20
        session.commit()

        set_rls_org_id(session, claim.org_id)
        # Always run Tiers 1–4. When openai_client is None, mapper constructs
        # OpenAI() from env; missing OPENAI_API_KEY correctly exhausts the
        # mini→4o retry chain and leaves method=None for persistence as llm.
        results = map_accounts_for_company(
            session,
            tb.company_id,
            rows,
            openai_client=openai_client,
            sleep=sleep,
        )
        _persist_mapping_results(session, company_id=tb.company_id, results=results)
        map_job.status = "complete"
        map_job.progress_pct = 100
        map_job.completed_at = _utcnow()
        map_job.step = "Mapping complete — ready for review"
        tb.error_message = None
        # TB stays in "mapping" until the user confirms (product state machine).
        session.commit()
    except Exception as exc:
        logger.exception("parse/map failed for tb_id=%s", claim.tb_id)
        _record_parse_failure(session, claim, exc)


def _log_unclaimed(
    session: Session,
    *,
    org_id: uuid.UUID,
    tb_id: uuid.UUID,
) -> None:
    """Distinguish a missing row from one another worker already holds."""
    set_rls_org_id(session, org_id)
    tb = session.get(TrialBalance, tb_id)
    if tb is None:
        logger.error("Missing TB/jobs for parse/map tb_id=%s", tb_id)
    else:
        logger.info("parse/map already claimed or not pending tb_id=%s", tb_id)
    session.rollback()


def _mark_attempts_exhausted(
    tb: TrialBalance,
    parse_job: ProcessingJob,
    map_job: ProcessingJob,
) -> None:
    message = "Parsing did not start within the allowed attempts."
    tb.status = "failed"
    tb.error_message = message
    now = _utcnow()
    for job in (parse_job, map_job):
        if job.status != "complete":
            job.status = "failed"
            job.error_message = message
            job.completed_at = now


def _record_parse_failure(
    session: Session,
    claim: ParseClaim,
    exc: BaseException,
) -> None:
    """Missing file and a used-up attempt budget fail. Other errors wait.

    A missing file is terminal: the row becomes ``failed``, which is what
    lets the same company and period be uploaded again. Any other error
    returns the parse job to pending, with ``started_at`` cleared, while
    attempts remain. The sweeper claims that row on a later pass.
    """
    session.rollback()
    set_rls_org_id(session, claim.org_id)
    tb = session.get(TrialBalance, claim.tb_id)
    parse_job = session.get(ProcessingJob, claim.parse_job_id)
    map_job = session.get(ProcessingJob, claim.map_job_id)
    if tb is None:
        session.rollback()
        return

    missing_file = isinstance(exc, FileNotFoundError)
    if (
        not missing_file
        and parse_job is not None
        and parse_job.status != "complete"
        and parse_job.attempt_count < parse_job.max_attempts
    ):
        tb.status = "pending"
        tb.error_message = str(exc)
        parse_job.status = "pending"
        parse_job.started_at = None
        parse_job.completed_at = None
        parse_job.step = "Queued for parsing"
        parse_job.progress_pct = 0
        parse_job.error_message = str(exc)
        session.commit()
        logger.info(
            "parse/map returned tb_id=%s to pending, attempt=%s of %s",
            tb.id,
            parse_job.attempt_count,
            parse_job.max_attempts,
        )
        return

    tb.status = "failed"
    tb.error_message = str(exc)
    for job in (parse_job, map_job):
        if job is not None and job.status != "complete":
            job.status = "failed"
            job.error_message = str(exc)
            job.completed_at = _utcnow()
    session.commit()


def _persist_mapping_results(
    session: Session,
    *,
    company_id: uuid.UUID,
    results: list[MappingResult],
) -> None:
    for result in results:
        if result.method is None:
            canonical = "unmapped"
            method = "llm"
        else:
            canonical = result.canonical_line or "unmapped"
            method = result.method
        existing = session.scalar(
            select(AccountMapping).where(
                AccountMapping.company_id == company_id,
                AccountMapping.source_code == result.source_code,
                AccountMapping.source_name == result.source_name,
            )
        )
        if existing is not None:
            if existing.is_confirmed:
                continue
            existing.canonical_line = canonical
            existing.confidence = result.confidence
            existing.method = method
            continue
        session.add(
            AccountMapping(
                company_id=company_id,
                source_code=result.source_code,
                source_name=result.source_name,
                canonical_line=canonical,
                confidence=result.confidence,
                method=method,
                is_confirmed=False,
                is_ignored=False,
            )
        )


def parsed_rows_from_tb(tb: TrialBalance) -> list[TBRow]:
    payload = tb.parsed_data or {}
    rows_data = payload.get("rows") or []
    return [
        TBRow(
            account_code=str(item["account_code"]),
            account_name=str(item["account_name"]),
            debit=Decimal(str(item["debit"])),
            credit=Decimal(str(item["credit"])),
            net_balance=Decimal(str(item["net_balance"])),
            currency=str(item.get("currency") or tb.currency or "GBP"),
            row_index=int(item.get("row_index") or 0),
        )
        for item in rows_data
    ]


# silence unused import warning for asdict if any
_ = asdict
