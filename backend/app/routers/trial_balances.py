"""Trial balance upload, mapping, validation, and statements routes (§10.2 / §10.3)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SyncSessionLocal, aset_rls_org_id, set_rls_org_id
from app.dependencies import (
    AuthContext,
    enforce_product2_production_access,
    get_db_session,
    require_member_work,
    require_reader,
)
from app.models.account_mapping import AccountMapping
from app.models.client import Client
from app.models.company import Company
from app.models.financial_statement import FinancialStatement
from app.models.processing_job import ProcessingJob
from app.models.statement_line_item import StatementLineItem
from app.models.trial_balance import TrialBalance
from app.schemas.trial_balance import ValidationResults
from app.services.statements import (
    MappedStatementAccount,
    StatementLineItemRecord,
    build_statements,
    face_amount_from_net_balance,
    iter_nil_filtered_face_lines,
)
from app.services.comparative_statements import merge_comparative_face_lines
from app.schemas.year_end import (
    AdoptedTrialBalanceResponse,
    CarriedMappingOut,
    PeriodStartRequest,
    PeriodStartResponse,
    StatutoryYearEndContinueRequest,
    StatutoryYearEndLink,
)
from app.services.adopted_trial_balance import continue_from_trial_balance
from app.services.trial_balance_readopt import record_period_start
from app.services.archival import archive_trial_balance_user_deleted
from app.services.reconciliation import ReconciliationRejected
from app.schemas.materiality import MaterialitySuggestionResponse
from app.schemas.pdf_extract import ExtractedTbRowOut, PdfTbExtractResponse
from app.schemas.gl_convert import GlConvertResponse
from app.services.materiality import suggest_materiality
from app.services.ownership import get_owned_company
from app.services.upload_security import safe_filename
from app.services.pdf_tb_extract import PdfTbExtractError, extract_trial_balance_from_pdf
from app.services.gl_to_tb import (
    GlImbalanceError,
    GlToTbError,
    ModeBRequiresPriorError,
    OpeningBalanceMode,
    PriorTbSeed,
    convert_gl_file_to_tb,
)
from app.services.parser import AmbiguousCurrencyError
from app.services.performance import (
    METRIC_CODES,
    aggregate_performance_periods,
    build_period_metrics,
    expense_share_amounts,
    select_history_periods,
)
from app.services.llm import MAPPING_TIE_BREAKER_CANONICAL_LINES
from app.services.prior_period import find_prior_trial_balance
from app.services.tb_pipeline import parsed_rows_from_tb, run_parse_and_map_job
from app.services.validator import SimpleMappedAccount, validate_trial_balance
from findraft.models.year_end import YearEnd

_EXPENSE_LABELS: dict[str, str] = {
    "cost_of_sales": "Cost of sales",
    "operating_expenses": "Operating expenses",
    "depreciation": "Depreciation",
}

router = APIRouter(prefix="/trial-balances", tags=["trial-balances"])

BLOCKING_CHECKS = frozenset({"tb_integrity", "balance_sheet_balance", "net_assets"})


# --- response schemas (§10.3) -------------------------------------------------


class UploadAcceptedResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    job_id: uuid.UUID
    status: Literal["pending"]
    message: str


class JobStatusItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_type: str
    status: str
    started_at: datetime | None = None
    completed_at: datetime | None = None


class StatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    status: str
    progress_pct: int
    current_step: str | None = None
    error_message: str | None = None
    jobs: list[JobStatusItem]


class MappingItemResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    source_code: str | None
    source_name: str
    suggested_canonical_line: str
    confidence: float | None
    method: str
    is_confirmed: bool
    is_ignored: bool


class MappingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    mapping_rate: float
    unmapped_count: int
    mappings: list[MappingItemResponse]


class MappingConfirmItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    canonical_line: str | None = None
    is_confirmed: bool = True
    is_ignored: bool = False


class MappingConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mappings: list[MappingConfirmItem] | None = None


class MappingConfirmResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    confirmed_count: int
    validation_job_id: uuid.UUID
    status: str


class ValidationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    all_passed: bool
    can_generate_statements: bool
    checks: list[dict[str, Any]]


class StatementLineResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    line_item_code: str
    line_item_name: str
    amount: str | None
    prior_amount: str | None = None
    is_subtotal: bool
    display_order: int
    source_account_ids: list[uuid.UUID] = Field(default_factory=list)


class StatementBlockResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement_type: Literal["SOPL", "SOFP", "SOCIE"]
    generated_at: datetime
    lines: list[StatementLineResponse]


class StatementsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    company_id: uuid.UUID
    period_end: date
    prior_tb_id: uuid.UUID | None = None
    prior_period_end: date | None = None
    functional_currency: str
    statements: list[StatementBlockResponse]
    # True when any company mapping was updated after these statements were generated.
    mappings_stale: bool = False


class StatementLineSourceAccount(BaseModel):
    """One TB account contributing to a statement face line (evidence graph)."""

    model_config = ConfigDict(extra="forbid")

    mapping_id: uuid.UUID
    account_code: str
    account_name: str
    canonical_line: str
    net_balance: str
    face_amount: str


class StatementLineSourcesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    statement_type: Literal["SOPL", "SOFP", "SOCIE"]
    line_id: uuid.UUID
    line_item_code: str
    line_item_name: str
    is_subtotal: bool
    amount: str
    functional_currency: str
    sources: list[StatementLineSourceAccount]
    sources_face_total: str


class StatementsGenerateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    company_id: uuid.UUID
    period_end: date
    prior_tb_id: uuid.UUID | None = None
    prior_period_end: date | None = None
    status: str
    functional_currency: str
    statements: list[StatementBlockResponse]
    mappings_stale: bool = False


class TrialBalanceListItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    company_id: uuid.UUID
    period_end: date
    status: str
    created_at: datetime


class TrialBalanceListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[TrialBalanceListItem]
    total: int
    limit: int
    offset: int



class TrialBalanceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: uuid.UUID
    company_id: uuid.UUID
    period_end: date
    period_start: date | None = None
    status: str
    currency: str | None = None
    is_deleted: bool
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PriorPeriodPreviewResponse(BaseModel):
    """Read-only preview of which prior TB variance auto-detection would pick."""

    model_config = ConfigDict(extra="forbid")

    company_id: uuid.UUID
    company_name: str
    period_end: date
    prior_tb_id: uuid.UUID | None = None
    prior_period_end: date | None = None
    prior_status: str | None = None


class PerformancePeriodMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revenue: str | None = None
    gross_profit: str | None = None
    net_profit: str | None = None
    cash: str | None = None
    cost_of_sales: str | None = None
    operating_expenses: str | None = None
    depreciation: str | None = None


class PerformancePeriodResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    period_end: date
    metrics: PerformancePeriodMetrics
    bucket_key: str
    is_partial: bool = False
    source_period_count: int = 1


class PerformanceExpenseShare(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: Literal["cost_of_sales", "operating_expenses", "depreciation"]
    label: str
    amount: str


class PerformanceOverviewResponse(BaseModel):
    """Multi-period KPI series for the statements performance overview."""

    model_config = ConfigDict(extra="forbid")

    tb_id: uuid.UUID
    company_id: uuid.UUID
    period_end: date
    functional_currency: str
    period_count: int
    granularity: Literal["monthly", "quarterly", "yearly"] = "monthly"
    periods: list[PerformancePeriodResponse]
    expense_breakdown: list[PerformanceExpenseShare]


_DEFAULT_TB_PAGE = 20
_MAX_TB_PAGE = 100


# --- helpers -----------------------------------------------------------------


async def _get_owned_tb(
    session: AsyncSession,
    *,
    tb_id: uuid.UUID,
    org_id: uuid.UUID,
) -> TrialBalance:
    result = await session.execute(
        select(TrialBalance)
        .join(Company, Company.id == TrialBalance.company_id)
        .join(Client, Client.id == Company.client_id)
        .where(
            TrialBalance.id == tb_id,
            TrialBalance.is_deleted.is_(False),
            Client.org_id == org_id,
            Client.is_deleted.is_(False),
            Company.is_deleted.is_(False),
        )
    )
    tb = result.scalar_one_or_none()
    if tb is None:
        raise HTTPException(status_code=404, detail="Trial balance not found")
    return tb


async def _get_tb_functional_currency(
    session: AsyncSession,
    *,
    tb: TrialBalance,
) -> str:
    result = await session.execute(
        select(Company.functional_currency).where(Company.id == tb.company_id)
    )
    currency = result.scalar_one_or_none()
    return (currency or "GBP").upper()


def _file_extension(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith(".xlsx"):
        return "xlsx"
    if lower.endswith(".csv"):
        return "csv"
    raise HTTPException(status_code=400, detail="Only .xlsx and .csv files are accepted")


def _reject_inverted_period(period_start: date | None, period_end: date) -> None:
    if period_start is not None and period_start > period_end:
        raise HTTPException(
            status_code=400,
            detail="Period start must be on or before period end.",
        )


def _reject_upload_period(period_start: date | None, period_end: date) -> None:
    """New uploads need both dates, and a span of 18 months or less."""
    _reject_inverted_period(period_start, period_end)
    if period_start is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter a period start and period end.",
        )
    from app.services.trial_balance_readopt import period_longer_than_18_months

    if period_longer_than_18_months(period_start, period_end):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "This period is longer than 18 months. "
                "Statutory accounts will use these dates."
            ),
        )


def _progress_for_tb(tb: TrialBalance, jobs: list[ProcessingJob]) -> tuple[int, str | None]:
    status_pct = {
        "pending": 0,
        "parsing": 15,
        "mapping": 40,
        "validating": 60,
        "generating": 80,
        "analysing": 90,
        "complete": 100,
        "failed": 100,
    }
    pct = status_pct.get(tb.status, 0)
    running = next((job for job in jobs if job.status == "running"), None)
    step = running.step if running is not None else None
    if step is None and jobs:
        latest = max(jobs, key=lambda job: job.updated_at or job.created_at)
        step = latest.step
    return pct, step


# --- routes ------------------------------------------------------------------


@router.post(
    "/extract-pdf",
    status_code=status.HTTP_200_OK,
    response_model=PdfTbExtractResponse,
)
async def extract_pdf_trial_balance(
    auth: Annotated[AuthContext, Depends(require_member_work)],
    file: Annotated[UploadFile, File()],
) -> PdfTbExtractResponse:
    """Phase 1: extract TB rows from a PDF for review — does not create a TB.

    Auth required (same as upload). No company/period yet — the user confirms
    the table in the UI, then submits a generated CSV through ``/upload``.
    """
    del auth  # auth gate only — extraction is not org-scoped until upload
    filename = file.filename or "trial-balance.pdf"
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=400,
            detail="Only .pdf files are accepted on this endpoint",
        )
    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File exceeds 50MB limit")
    try:
        result = extract_trial_balance_from_pdf(content)
    except PdfTbExtractError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return PdfTbExtractResponse(
        rows=[
            ExtractedTbRowOut(
                account_code=row.account_code,
                account_name=row.account_name,
                debit=row.debit,
                credit=row.credit,
                row_index=row.row_index,
            )
            for row in result.rows
        ],
        method=result.method,
        page_count=result.page_count,
        warnings=result.warnings,
    )


@router.post(
    "/convert-gl",
    status_code=status.HTTP_200_OK,
    response_model=GlConvertResponse,
)
async def convert_general_ledger_to_tb(
    auth: Annotated[AuthContext, Depends(require_member_work)],
    file: Annotated[UploadFile, File()],
    period_start: Annotated[date, Form()],
    period_end: Annotated[date, Form()],
    opening_balance_mode: Annotated[str, Form()],
    prior_tb_csv: Annotated[UploadFile | None, File()] = None,
) -> GlConvertResponse:
    """Phase 3: GL → TB for review — does not create a TrialBalance.

    Modes A/B/C per docs/gl-to-tb-design.md. Unbalanced results return 422.
    Mode B requires ``prior_tb_csv`` (four-column closing TB).
    """
    del auth  # auth gate only — org scoping begins at /upload after review
    mode_raw = opening_balance_mode.strip().upper()
    if mode_raw not in {"A", "B", "C"}:
        raise HTTPException(
            status_code=400,
            detail="opening_balance_mode must be A, B, or C",
        )
    mode: OpeningBalanceMode = mode_raw  # type: ignore[assignment]

    filename = file.filename or "general-ledger.xlsx"
    lower = filename.lower()
    if not (
        lower.endswith(".xlsx")
        or lower.endswith(".csv")
        or lower.endswith(".pdf")
    ):
        raise HTTPException(
            status_code=400,
            detail="GL convert accepts .xlsx, .csv, or .pdf only",
        )
    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File exceeds 50MB limit")

    prior_seeds: list[PriorTbSeed] | None = None
    if prior_tb_csv is not None:
        prior_name = prior_tb_csv.filename or "prior.csv"
        prior_bytes = await prior_tb_csv.read()
        prior_seeds = _prior_seeds_from_csv(prior_bytes, prior_name)

    try:
        result = convert_gl_file_to_tb(
            content,
            filename,
            period_start=period_start,
            period_end=period_end,
            mode=mode,
            prior_tb=prior_seeds,
        )
    except ModeBRequiresPriorError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "GL_MODE_B_REQUIRES_PRIOR",
                "detail": str(exc),
            },
        ) from exc
    except AmbiguousCurrencyError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "AMBIGUOUS_CURRENCY",
                "detail": str(exc),
                "symbols": sorted(exc.symbols),
            },
        ) from exc
    except GlImbalanceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "GL_TB_UNBALANCED",
                "detail": str(exc),
                "total_debits": format(exc.total_debits, "f"),
                "total_credits": format(exc.total_credits, "f"),
                "difference": format(exc.difference, "f"),
                "mode": exc.mode,
                "included_count": exc.included_count,
                "excluded_count": exc.excluded_count,
                "top_accounts": [
                    {
                        "account_code": code,
                        "account_name": name,
                        "net": format(net, "f"),
                    }
                    for code, name, net in exc.top_accounts
                ],
            },
        ) from exc
    except GlToTbError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return GlConvertResponse(
        rows=[
            ExtractedTbRowOut(
                account_code=row.account_code,
                account_name=row.account_name,
                debit=row.debit,
                credit=row.credit,
                row_index=row.row_index,
            )
            for row in result.rows
        ],
        mode=result.mode,
        period_start=result.period_start,
        period_end=result.period_end,
        included_count=result.included_count,
        excluded_count=result.excluded_count,
        opening_count=result.opening_count,
        total_debits=result.total_debits,
        total_credits=result.total_credits,
        pipeline_eligible=result.pipeline_eligible,
        warnings=result.warnings,
    )


def _prior_seeds_from_csv(content: bytes, filename: str) -> list[PriorTbSeed]:
    """Parse a four-column prior closing TB CSV into Mode B seeds."""
    from app.services.parser import parse_tb_file

    try:
        rows = parse_tb_file(content, filename=filename)
    except Exception as exc:  # noqa: BLE001 — map any parse failure
        raise HTTPException(
            status_code=422,
            detail=f"Could not parse prior closing TB: {exc}",
        ) from exc
    return [
        PriorTbSeed(
            account_code=row.account_code,
            account_name=row.account_name,
            debit=row.debit,
            credit=row.credit,
        )
        for row in rows
    ]


@router.post(
    "/upload",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=UploadAcceptedResponse,
)
async def upload_trial_balance(
    background_tasks: BackgroundTasks,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    company_id: Annotated[uuid.UUID, Form()],
    period_end: Annotated[date, Form()],
    file: Annotated[UploadFile, File()],
    currency: Annotated[str, Form()] = "GBP",
    period_start: Annotated[date | None, Form()] = None,
) -> UploadAcceptedResponse:
    await aset_rls_org_id(session, auth.org_id)
    _reject_upload_period(period_start, period_end)
    company = await get_owned_company(session, company_id=company_id, org_id=auth.org_id)

    filename = file.filename or "upload.xlsx"
    recorded_name = safe_filename(file.filename)
    file_type = _file_extension(filename)
    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File exceeds 50MB limit")

    upload_root = Path(settings.upload_dir)
    upload_root.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4()}.{file_type}"
    stored_path = upload_root / stored_name
    stored_path.write_bytes(content)
    file_url = f"file://{stored_path}"
    currency_code = company.functional_currency.upper()

    # UNIQUE(company_id, period_end) must not permanently block retry after a
    # failed parse: replace the failed row in place. Non-failed rows still 409.
    existing = (
        await session.execute(
            select(TrialBalance).where(
                TrialBalance.company_id == company.id,
                TrialBalance.period_end == period_end,
                TrialBalance.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()

    if existing is not None and existing.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": (
                    "A trial balance already exists for this company and period_end"
                ),
                "existing_tb_id": str(existing.id),
                "existing_status": existing.status,
            },
        )

    if existing is not None and existing.status == "failed":
        tb = existing
        # Drop prior jobs / derived rows (CASCADE on tb_id FKs) before reuse.
        for child in (
            await session.execute(
                select(ProcessingJob).where(ProcessingJob.tb_id == tb.id)
            )
        ).scalars().all():
            await session.delete(child)
        for child in (
            await session.execute(
                select(FinancialStatement).where(FinancialStatement.tb_id == tb.id)
            )
        ).scalars().all():
            await session.delete(child)
        await session.flush()
        tb.file_url = file_url
        tb.file_type = file_type
        tb.file_size_bytes = len(content)
        tb.file_hash = None
        tb.raw_data = None
        tb.parsed_data = None
        tb.validation_results = None
        tb.error_message = None
        tb.status = "pending"
        tb.currency = currency_code
        tb.period_start = period_start
        tb.original_filename = recorded_name
    else:
        tb = TrialBalance(
            company_id=company.id,
            period_end=period_end,
            period_start=period_start,
            file_url=file_url,
            file_type=file_type,
            file_size_bytes=len(content),
            original_filename=recorded_name,
            status="pending",
            # Company.functional_currency is authoritative — ignore mismatched form values.
            currency=currency_code,
        )
        session.add(tb)
        try:
            await session.flush()
        except IntegrityError as exc:
            await session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "message": (
                        "A trial balance already exists for this company and period_end"
                    ),
                },
            ) from exc

    parse_job = ProcessingJob(
        tb_id=tb.id,
        job_type="parse",
        status="pending",
        step="Queued for parsing",
        progress_pct=0,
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
    await session.flush()
    # Commit before scheduling BackgroundTasks so the worker session can see rows.
    await session.commit()

    background_tasks.add_task(
        run_parse_and_map_job,
        tb_id=tb.id,
        org_id=auth.org_id,
        parse_job_id=parse_job.id,
        map_job_id=map_job.id,
        openai_client=None,
    )

    return UploadAcceptedResponse(
        tb_id=tb.id,
        job_id=parse_job.id,
        status="pending",
        message="Upload accepted. Processing will begin shortly.",
    )


@router.get("", response_model=TrialBalanceListResponse)
async def list_trial_balances(
    company_id: Annotated[uuid.UUID, Query()],
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=_MAX_TB_PAGE)] = _DEFAULT_TB_PAGE,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TrialBalanceListResponse:
    """List trial balances for a company (paginated). Cross-org company_id → 404."""
    await aset_rls_org_id(session, auth.org_id)
    await get_owned_company(session, company_id=company_id, org_id=auth.org_id)

    base = select(TrialBalance).where(
        TrialBalance.company_id == company_id,
        TrialBalance.is_deleted.is_(False),
    )
    total = await session.scalar(select(func.count()).select_from(base.subquery()))
    result = await session.execute(
        base.order_by(TrialBalance.period_end.desc(), TrialBalance.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = list(result.scalars().all())
    return TrialBalanceListResponse(
        items=[
            TrialBalanceListItem(
                id=tb.id,
                company_id=tb.company_id,
                period_end=tb.period_end,
                status=tb.status,
                created_at=tb.created_at,
            )
            for tb in items
        ],
        total=int(total or 0),
        limit=limit,
        offset=offset,
    )


@router.get("/prior-period-preview", response_model=PriorPeriodPreviewResponse)
async def preview_prior_period(
    company_id: Annotated[uuid.UUID, Query()],
    period_end: Annotated[date, Query()],
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> PriorPeriodPreviewResponse:
    """Lightweight check: which prior TB would auto-detection use for this upload?

    Same rule as variance auto-detect (§6.2): most recent same-company TB with
    period_end strictly before the candidate period_end. Read-only — does not
    create or link anything.
    """
    await aset_rls_org_id(session, auth.org_id)
    company = await get_owned_company(
        session, company_id=company_id, org_id=auth.org_id
    )
    prior = await find_prior_trial_balance(
        session,
        company_id=company.id,
        before_period_end=period_end,
    )
    if prior is None:
        return PriorPeriodPreviewResponse(
            company_id=company.id,
            company_name=company.name,
            period_end=period_end,
        )
    return PriorPeriodPreviewResponse(
        company_id=company.id,
        company_name=company.name,
        period_end=period_end,
        prior_tb_id=prior.id,
        prior_period_end=prior.period_end,
        prior_status=prior.status,
    )



@router.delete(
    "/{tb_id}",
    status_code=status.HTTP_200_OK,
    response_model=TrialBalanceResponse,
)
async def soft_delete_trial_balance(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TrialBalance:
    """Soft delete + archived_records snapshot in the same transaction (§12.2)."""
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)

    company = await session.get(Company, tb.company_id)
    if company is None:
        raise HTTPException(status_code=404, detail="Trial balance not found")

    now = datetime.now(timezone.utc)
    tb.is_deleted = True
    tb.deleted_at = now
    await session.flush()
    await session.refresh(tb)
    await archive_trial_balance_user_deleted(
        session,
        tb=tb,
        org_id=auth.org_id,
        client_id=company.client_id,
        archived_by_user_id=auth.user_id,
        archived_at=now,
    )
    return tb


@router.get("/{tb_id}/status", response_model=StatusResponse)
async def get_trial_balance_status(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StatusResponse:
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)
    jobs_result = await session.execute(
        select(ProcessingJob)
        .where(ProcessingJob.tb_id == tb.id)
        .order_by(ProcessingJob.created_at)
    )
    jobs = list(jobs_result.scalars().all())
    progress_pct, current_step = _progress_for_tb(tb, jobs)
    return StatusResponse(
        tb_id=tb.id,
        status=tb.status,
        progress_pct=progress_pct,
        current_step=current_step,
        error_message=tb.error_message,
        jobs=[
            JobStatusItem(
                job_type=job.job_type,
                status=job.status,
                started_at=job.started_at,
                completed_at=job.completed_at,
            )
            for job in jobs
        ],
    )


@router.get("/{tb_id}/mapping", response_model=MappingResponse)
async def get_trial_balance_mapping(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> MappingResponse:
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)
    rows = parsed_rows_from_tb(tb)
    codes_names = {(row.account_code, row.account_name) for row in rows}

    mappings_result = await session.execute(
        select(AccountMapping).where(AccountMapping.company_id == tb.company_id)
    )
    all_mappings = list(mappings_result.scalars().all())
    relevant = [
        mapping
        for mapping in all_mappings
        if (mapping.source_code or "", mapping.source_name) in codes_names
        or not codes_names
    ]
    if codes_names:
        relevant = [
            mapping
            for mapping in all_mappings
            if (mapping.source_code or "", mapping.source_name) in codes_names
        ]

    unmapped_count = sum(
        1
        for mapping in relevant
        if mapping.canonical_line == "unmapped" and not mapping.is_ignored
    )
    total = len(relevant) or 1
    mapped = sum(
        1
        for mapping in relevant
        if mapping.canonical_line != "unmapped" and not mapping.is_ignored
    )
    return MappingResponse(
        tb_id=tb.id,
        mapping_rate=round(mapped / total, 4),
        unmapped_count=unmapped_count,
        mappings=[
            MappingItemResponse(
                id=mapping.id,
                source_code=mapping.source_code,
                source_name=mapping.source_name,
                suggested_canonical_line=mapping.canonical_line,
                confidence=float(mapping.confidence)
                if mapping.confidence is not None
                else None,
                method=mapping.method,
                is_confirmed=mapping.is_confirmed,
                is_ignored=mapping.is_ignored,
            )
            for mapping in relevant
        ],
    )


@router.post("/{tb_id}/mapping/confirm", response_model=MappingConfirmResponse)
async def confirm_trial_balance_mapping(
    tb_id: uuid.UUID,
    body: MappingConfirmRequest,
    background_tasks: BackgroundTasks,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> MappingConfirmResponse:
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)

    mappings_result = await session.execute(
        select(AccountMapping).where(AccountMapping.company_id == tb.company_id)
    )
    by_id = {mapping.id: mapping for mapping in mappings_result.scalars().all()}

    confirmed_count = 0
    if body.mappings is not None:
        if not body.mappings:
            raise HTTPException(
                status_code=400,
                detail="mappings must not be empty; send one item per account row",
            )
        for item in body.mappings:
            mapping = by_id.get(item.id)
            if mapping is None:
                raise HTTPException(status_code=404, detail="Mapping not found")
            if item.canonical_line is None:
                raise HTTPException(
                    status_code=400,
                    detail="canonical_line is required for each mapping item",
                )
            if item.is_confirmed and not item.is_ignored and item.canonical_line == "unmapped":
                raise HTTPException(
                    status_code=400,
                    detail="Resolve all unmapped accounts before confirming. Choose a canonical line for every row.",
                )
            if item.canonical_line not in MAPPING_TIE_BREAKER_CANONICAL_LINES:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f'Invalid canonical_line "{item.canonical_line}". '
                        "Must be one of the Appendix A account categories."
                    ),
                )
            mapping.canonical_line = item.canonical_line
            mapping.is_confirmed = item.is_confirmed
            mapping.is_ignored = item.is_ignored
            # Human is setting the value — method is manual from this point.
            if item.is_confirmed and not item.is_ignored:
                mapping.method = "manual"
                mapping.confidence = Decimal("1.00")
            confirmed_count += 1
    else:
        rows = parsed_rows_from_tb(tb)
        keys = {(row.account_code, row.account_name) for row in rows}
        for mapping in by_id.values():
            if (mapping.source_code or "", mapping.source_name) not in keys:
                continue
            if mapping.canonical_line == "unmapped":
                continue
            mapping.is_confirmed = True
            mapping.method = "manual"
            mapping.confidence = Decimal("1.00")
            confirmed_count += 1

    validate_job = ProcessingJob(
        tb_id=tb.id,
        job_type="validate",
        status="pending",
        step="Queued for validation",
        progress_pct=0,
    )
    session.add(validate_job)
    tb.status = "validating"
    await session.flush()
    await session.commit()

    background_tasks.add_task(
        run_validation_job,
        tb_id=tb.id,
        org_id=auth.org_id,
        validate_job_id=validate_job.id,
    )

    return MappingConfirmResponse(
        tb_id=tb.id,
        confirmed_count=confirmed_count,
        validation_job_id=validate_job.id,
        status="validating",
    )


def run_validation_job(
    *,
    tb_id: uuid.UUID,
    org_id: uuid.UUID,
    validate_job_id: uuid.UUID,
) -> None:
    with SyncSessionLocal() as session:
        try:
            set_rls_org_id(session, org_id)
            tb = session.get(TrialBalance, tb_id)
            job = session.get(ProcessingJob, validate_job_id)
            if tb is None or job is None:
                return
            from datetime import timezone

            job.status = "running"
            job.started_at = datetime.now(timezone.utc)
            job.step = "Running validation checks"
            tb.status = "validating"
            session.commit()

            set_rls_org_id(session, org_id)
            tb = session.get(TrialBalance, tb_id)
            job = session.get(ProcessingJob, validate_job_id)
            assert tb is not None and job is not None

            accounts = _mapped_accounts_for_tb(session, tb)
            results = validate_trial_balance(accounts)
            tb.validation_results = results.to_jsonb()
            job.status = "complete"
            job.progress_pct = 100
            job.completed_at = datetime.now(timezone.utc)
            job.step = "Validation complete"
            session.commit()

            # After successful blocking checks, generate statements in-process so
            # the TB does not stay stuck at status=validating with an empty
            # statements page (confirm mapping already redirected the user there).
            if results.can_generate_statements:
                set_rls_org_id(session, org_id)
                tb = session.get(TrialBalance, tb_id)
                assert tb is not None
                tb.status = "generating"
                statements_job = ProcessingJob(
                    tb_id=tb.id,
                    job_type="statements",
                    status="running",
                    step="Generating SOPL/SOFP/SOCIE",
                    progress_pct=50,
                    started_at=datetime.now(timezone.utc),
                )
                session.add(statements_job)
                session.commit()

                set_rls_org_id(session, org_id)
                tb = session.get(TrialBalance, tb_id)
                statements_job = session.get(ProcessingJob, statements_job.id)
                assert tb is not None and statements_job is not None
                _persist_statements_for_tb(session, tb)
                statements_job.status = "complete"
                statements_job.progress_pct = 100
                statements_job.completed_at = datetime.now(timezone.utc)
                statements_job.step = "Statements complete"
                tb.status = "complete"
                session.commit()
        except Exception as exc:
            session.rollback()
            with SyncSessionLocal() as err_session:
                set_rls_org_id(err_session, org_id)
                tb = err_session.get(TrialBalance, tb_id)
                job = err_session.get(ProcessingJob, validate_job_id)
                if tb is not None:
                    tb.status = "failed"
                    tb.error_message = str(exc)
                if job is not None:
                    job.status = "failed"
                    job.error_message = str(exc)
                err_session.commit()


def _mapped_accounts_for_tb(session: Session, tb: TrialBalance) -> list[SimpleMappedAccount]:
    rows = parsed_rows_from_tb(tb)
    mappings = list(
        session.scalars(
            select(AccountMapping).where(AccountMapping.company_id == tb.company_id)
        ).all()
    )
    by_key = {
        (mapping.source_code or "", mapping.source_name): mapping for mapping in mappings
    }
    accounts: list[SimpleMappedAccount] = []
    for row in rows:
        mapping = by_key.get((row.account_code, row.account_name))
        canonical = mapping.canonical_line if mapping is not None else "unmapped"
        if canonical == "unmapped":
            continue
        accounts.append(
            SimpleMappedAccount(
                account_code=row.account_code,
                account_name=row.account_name,
                debit=row.debit,
                credit=row.credit,
                net_balance=row.net_balance,
                canonical_line=canonical,
            )
        )
    return accounts


@router.get("/{tb_id}/validation", response_model=ValidationResponse)
async def get_trial_balance_validation(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ValidationResponse:
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)
    if not tb.validation_results:
        raise HTTPException(status_code=404, detail="Validation results not available yet")
    results = ValidationResults.model_validate(tb.validation_results)
    return ValidationResponse(
        tb_id=tb.id,
        all_passed=results.all_passed,
        can_generate_statements=results.can_generate_statements,
        checks=[check.model_dump(mode="json", exclude_none=True) for check in results.checks],
    )


@router.post("/{tb_id}/statements", response_model=StatementsGenerateResponse)
async def generate_statements(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    prior_tb_id: Annotated[uuid.UUID | None, Query()] = None,
) -> StatementsGenerateResponse:
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)
    if not tb.validation_results:
        raise HTTPException(status_code=400, detail="Confirm mapping and run validation first")
    results = ValidationResults.model_validate(tb.validation_results)
    if not results.can_generate_statements:
        raise HTTPException(
            status_code=400,
            detail="Blocking validation checks have not passed",
        )

    # Run synchronously for MVP so GET immediately reflects results; still record a job.
    statements_job = ProcessingJob(
        tb_id=tb.id,
        job_type="statements",
        status="running",
        step="Generating SOPL/SOFP/SOCIE",
        progress_pct=50,
    )
    session.add(statements_job)
    tb.status = "generating"
    await session.flush()

    # Build with sync session under same RLS org for mapper-style access.
    payload = await _generate_and_persist_statements(session, tb=tb, org_id=auth.org_id)
    statements_job.status = "complete"
    statements_job.progress_pct = 100
    from datetime import timezone

    statements_job.completed_at = datetime.now(timezone.utc)
    tb.status = "complete"
    await session.flush()

    prior = await _resolve_statements_prior_tb(
        session, current=tb, prior_tb_id=prior_tb_id
    )
    prior_blocks = (
        await _load_prior_statement_blocks(session, prior.id) if prior is not None else None
    )
    comparative = _attach_comparative_amounts(payload, prior_blocks)

    return StatementsGenerateResponse(
        tb_id=tb.id,
        company_id=tb.company_id,
        period_end=tb.period_end,
        prior_tb_id=prior.id if prior is not None and prior_blocks is not None else None,
        prior_period_end=(
            prior.period_end if prior is not None and prior_blocks is not None else None
        ),
        status="complete",
        functional_currency=await _get_tb_functional_currency(session, tb=tb),
        statements=comparative,
        mappings_stale=await _mappings_stale_for_statements(
            session, company_id=tb.company_id, blocks=comparative
        ),
    )


async def _generate_and_persist_statements(
    session: AsyncSession,
    *,
    tb: TrialBalance,
    org_id: uuid.UUID,
) -> list[StatementBlockResponse]:
    # Use sync path for statement persistence consistency with ORM models.
    with SyncSessionLocal() as sync_session:
        set_rls_org_id(sync_session, org_id)
        sync_tb = sync_session.get(TrialBalance, tb.id)
        assert sync_tb is not None
        blocks = _persist_statements_for_tb(sync_session, sync_tb)
        sync_session.commit()
        return blocks


def _lock_statement_replace(session: Session, tb_id: uuid.UUID) -> None:
    """One statement-replace at a time for this trial balance.

    ``pg_advisory_xact_lock`` is held until the caller commits or rolls back.
    It does not lock ``trial_balances``, so it does not deadlock with the
    request transaction that sets ``status='generating'``.

    Confirm-mapping auto-generate commits that status update *before* calling
    ``_persist_statements_for_tb``. Two workers can therefore enter the replace
    together. Without this lock both read the same existing rows, both insert,
    and the trial balance keeps two SOPL/SOFP/SOCIE copies.
    """
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:tb_id, 0))"),
        {"tb_id": str(tb_id)},
    )


def _persist_statements_for_tb(
    session: Session, tb: TrialBalance
) -> list[StatementBlockResponse]:
    """Build and replace SOFP/SOPL/SOCIE for ``tb`` on an open sync session.

    Caller owns the commit. Used by the async generate endpoint and by
    ``run_validation_job`` auto-generate after successful validation.
    """
    _lock_statement_replace(session, tb.id)
    accounts = _statement_accounts(session, tb)
    sopl, sofp, socie = build_statements(accounts)

    existing = list(
        session.scalars(
            select(FinancialStatement).where(FinancialStatement.tb_id == tb.id)
        ).all()
    )
    for statement in existing:
        session.delete(statement)
    session.flush()

    blocks: list[StatementBlockResponse] = []
    for statement_type, lines in (
        ("SOPL", sopl),
        ("SOFP", sofp),
        ("SOCIE", socie),
    ):
        fs = FinancialStatement(
            tb_id=tb.id,
            statement_type=statement_type,
            data={"lines": [_line_to_json(line) for line in lines]},
            # Wall-clock generate time (not transaction now()) so
            # mappings_stale clears correctly after regenerate.
            generated_at=datetime.now(timezone.utc),
        )
        session.add(fs)
        session.flush()
        # Persist the full skeleton (including nil leaves) for audit/evidence.
        # Response face lines match GET/export: omit nil leaves / empty sections.
        persisted: list[StatementLineResponse] = []
        for line in lines:
            sli = StatementLineItem(
                statement_id=fs.id,
                line_item_code=line.line_item_code,
                line_item_name=line.line_item_name,
                amount=line.amount,
                is_subtotal=line.is_subtotal,
                display_order=line.display_order,
                source_account_ids=line.source_account_ids or None,
            )
            session.add(sli)
            session.flush()
            persisted.append(
                StatementLineResponse(
                    id=sli.id,
                    line_item_code=sli.line_item_code,
                    line_item_name=sli.line_item_name,
                    amount=str(sli.amount),
                    prior_amount=None,
                    is_subtotal=sli.is_subtotal,
                    display_order=sli.display_order,
                    source_account_ids=list(sli.source_account_ids or []),
                )
            )
        display_lines = iter_nil_filtered_face_lines(persisted)
        blocks.append(
            StatementBlockResponse(
                statement_type=statement_type,  # type: ignore[arg-type]
                generated_at=fs.generated_at,
                lines=[
                    line.model_copy(update={"display_order": index})
                    for index, line in enumerate(display_lines, start=1)
                ],
            )
        )
    return blocks


def _line_to_json(line: StatementLineItemRecord) -> dict[str, Any]:
    return {
        "line_item_code": line.line_item_code,
        "line_item_name": line.line_item_name,
        "amount": str(line.amount),
        "is_subtotal": line.is_subtotal,
        "display_order": line.display_order,
        "source_account_ids": [str(item) for item in line.source_account_ids],
    }


def _statement_accounts(
    session: Session, tb: TrialBalance
) -> list[MappedStatementAccount]:
    rows = parsed_rows_from_tb(tb)
    mappings = list(
        session.scalars(
            select(AccountMapping).where(
                AccountMapping.company_id == tb.company_id,
                AccountMapping.is_confirmed.is_(True),
            )
        ).all()
    )
    by_key = {
        (mapping.source_code or "", mapping.source_name): mapping for mapping in mappings
    }
    accounts: list[MappedStatementAccount] = []
    for row in rows:
        mapping = by_key.get((row.account_code, row.account_name))
        if mapping is None or mapping.canonical_line == "unmapped":
            continue
        accounts.append(
            MappedStatementAccount(
                id=mapping.id,
                account_code=row.account_code,
                net_balance=row.net_balance,
                canonical_line=mapping.canonical_line,
            )
        )
    return accounts


@router.get(
    "/{tb_id}/statements/lines/{line_id}/sources",
    response_model=StatementLineSourcesResponse,
)
async def get_statement_line_sources(
    tb_id: uuid.UUID,
    line_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StatementLineSourcesResponse:
    """Evidence-graph drill-down: TB accounts behind one statement face line.

    ``source_account_ids`` on statement_line_items are account_mappings.id
    values captured at generate time. Read-only — no edits or formulae.
    """
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)

    line_result = await session.execute(
        select(StatementLineItem, FinancialStatement)
        .join(
            FinancialStatement,
            FinancialStatement.id == StatementLineItem.statement_id,
        )
        .where(
            StatementLineItem.id == line_id,
            FinancialStatement.tb_id == tb.id,
        )
    )
    row = line_result.one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Statement line not found")
    line, fs = row

    mapping_ids = list(line.source_account_ids or [])
    sources: list[StatementLineSourceAccount] = []
    if mapping_ids:
        mappings_result = await session.execute(
            select(AccountMapping).where(
                AccountMapping.company_id == tb.company_id,
                AccountMapping.id.in_(mapping_ids),
            )
        )
        mappings = {m.id: m for m in mappings_result.scalars().all()}
        tb_rows = {
            (r.account_code, r.account_name): r for r in parsed_rows_from_tb(tb)
        }
        # Preserve generate-time order of source_account_ids.
        for mapping_id in mapping_ids:
            mapping = mappings.get(mapping_id)
            if mapping is None:
                continue
            code = mapping.source_code or ""
            tb_row = tb_rows.get((code, mapping.source_name))
            net = tb_row.net_balance if tb_row is not None else Decimal("0")
            face = face_amount_from_net_balance(mapping.canonical_line, net)
            sources.append(
                StatementLineSourceAccount(
                    mapping_id=mapping.id,
                    account_code=code,
                    account_name=mapping.source_name,
                    canonical_line=mapping.canonical_line,
                    net_balance=str(net),
                    face_amount=str(face),
                )
            )

    sources_total = sum(
        (Decimal(s.face_amount) for s in sources),
        Decimal("0"),
    )
    currency = await _get_tb_functional_currency(session, tb=tb)
    return StatementLineSourcesResponse(
        tb_id=tb.id,
        statement_type=fs.statement_type,  # type: ignore[arg-type]
        line_id=line.id,
        line_item_code=line.line_item_code,
        line_item_name=line.line_item_name,
        is_subtotal=line.is_subtotal,
        amount=str(line.amount),
        functional_currency=currency,
        sources=sources,
        sources_face_total=str(sources_total),
    )


@router.get("/{tb_id}/statements", response_model=StatementsResponse)
async def get_statements(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    prior_tb_id: Annotated[uuid.UUID | None, Query()] = None,
) -> StatementsResponse:
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)
    result = await session.execute(
        select(FinancialStatement)
        .where(FinancialStatement.tb_id == tb.id)
        .order_by(FinancialStatement.statement_type)
    )
    statements = list(result.scalars().all())
    if not statements:
        raise HTTPException(status_code=404, detail="Statements not generated yet")

    blocks: list[StatementBlockResponse] = []
    for fs in statements:
        lines_result = await session.execute(
            select(StatementLineItem)
            .where(StatementLineItem.statement_id == fs.id)
            .order_by(StatementLineItem.display_order)
        )
        lines = list(lines_result.scalars().all())
        lines = iter_nil_filtered_face_lines(lines)
        blocks.append(
            StatementBlockResponse(
                statement_type=fs.statement_type,  # type: ignore[arg-type]
                generated_at=fs.generated_at,
                lines=[
                    StatementLineResponse(
                        id=line.id,
                        line_item_code=line.line_item_code,
                        line_item_name=line.line_item_name,
                        amount=str(line.amount),
                        prior_amount=None,
                        is_subtotal=line.is_subtotal,
                        display_order=index,
                        source_account_ids=list(line.source_account_ids or []),
                    )
                    for index, line in enumerate(lines, start=1)
                ],
            )
        )

    prior = await _resolve_statements_prior_tb(
        session, current=tb, prior_tb_id=prior_tb_id
    )
    prior_blocks = (
        await _load_prior_statement_blocks(session, prior.id) if prior is not None else None
    )
    comparative = _attach_comparative_amounts(blocks, prior_blocks)

    return StatementsResponse(
        tb_id=tb.id,
        company_id=tb.company_id,
        period_end=tb.period_end,
        prior_tb_id=prior.id if prior is not None and prior_blocks is not None else None,
        prior_period_end=(
            prior.period_end if prior is not None and prior_blocks is not None else None
        ),
        functional_currency=await _get_tb_functional_currency(session, tb=tb),
        statements=comparative,
        mappings_stale=await _mappings_stale_for_statements(
            session, company_id=tb.company_id, blocks=comparative
        ),
    )


async def _mappings_stale_for_statements(
    session: AsyncSession,
    *,
    company_id: uuid.UUID,
    blocks: list[StatementBlockResponse],
) -> bool:
    """True if any company mapping was updated after the oldest statement generate time."""
    if not blocks:
        return False
    generated_ats = [block.generated_at for block in blocks]
    # Use the earliest face statement — if any is older than mappings, figures may be stale.
    statements_generated_at = min(generated_ats)
    result = await session.execute(
        select(func.max(AccountMapping.updated_at)).where(
            AccountMapping.company_id == company_id
        )
    )
    latest_mapping = result.scalar_one_or_none()
    if latest_mapping is None:
        return False

    def _as_utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    return _as_utc(latest_mapping) > _as_utc(statements_generated_at)


async def _resolve_statements_prior_tb(
    session: AsyncSession,
    *,
    current: TrialBalance,
    prior_tb_id: uuid.UUID | None,
) -> TrialBalance | None:
    """Same prior resolution as variance: explicit id or auto most-recent earlier period."""
    if prior_tb_id is not None:
        if prior_tb_id == current.id:
            raise HTTPException(
                status_code=400, detail="prior_tb_id must differ from current TB"
            )
        result = await session.execute(
            select(TrialBalance).where(
                TrialBalance.id == prior_tb_id,
                TrialBalance.company_id == current.company_id,
                TrialBalance.is_deleted.is_(False),
            )
        )
        prior = result.scalar_one_or_none()
        if prior is None:
            raise HTTPException(status_code=404, detail="Prior trial balance not found")
        return prior
    return await find_prior_trial_balance(
        session,
        company_id=current.company_id,
        before_period_end=current.period_end,
    )


async def _load_prior_statement_blocks(
    session: AsyncSession,
    prior_tb_id: uuid.UUID,
) -> dict[str, StatementBlockResponse] | None:
    """Load nil-filtered SOPL/SOFP/SOCIE for prior TB. None if any type missing."""
    result = await session.execute(
        select(FinancialStatement)
        .where(FinancialStatement.tb_id == prior_tb_id)
        .order_by(FinancialStatement.statement_type)
    )
    statements = list(result.scalars().all())
    by_type = {fs.statement_type: fs for fs in statements}
    required = ("SOPL", "SOFP", "SOCIE")
    if any(stmt_type not in by_type for stmt_type in required):
        return None

    blocks: dict[str, StatementBlockResponse] = {}
    for stmt_type in required:
        fs = by_type[stmt_type]
        lines_result = await session.execute(
            select(StatementLineItem)
            .where(StatementLineItem.statement_id == fs.id)
            .order_by(StatementLineItem.display_order)
        )
        lines = iter_nil_filtered_face_lines(list(lines_result.scalars().all()))
        blocks[stmt_type] = StatementBlockResponse(
            statement_type=stmt_type,  # type: ignore[arg-type]
            generated_at=fs.generated_at,
            lines=[
                StatementLineResponse(
                    id=line.id,
                    line_item_code=line.line_item_code,
                    line_item_name=line.line_item_name,
                    amount=str(line.amount),
                    prior_amount=None,
                    is_subtotal=line.is_subtotal,
                    display_order=index,
                    source_account_ids=list(line.source_account_ids or []),
                )
                for index, line in enumerate(lines, start=1)
            ],
        )
    return blocks


def _attach_comparative_amounts(
    current_blocks: list[StatementBlockResponse],
    prior_blocks: dict[str, StatementBlockResponse] | None,
) -> list[StatementBlockResponse]:
    """Merge prior face amounts onto current blocks when prior statements exist."""
    if prior_blocks is None:
        return current_blocks

    merged_blocks: list[StatementBlockResponse] = []
    for block in current_blocks:
        prior_block = prior_blocks.get(block.statement_type)
        if prior_block is None:
            merged_blocks.append(block)
            continue
        merged_lines = merge_comparative_face_lines(
            block.statement_type,
            block.lines,
            prior_block.lines,
        )
        merged_blocks.append(
            StatementBlockResponse(
                statement_type=block.statement_type,
                generated_at=block.generated_at,
                lines=[
                    StatementLineResponse(
                        id=line.id,
                        line_item_code=line.line_item_code,
                        line_item_name=line.line_item_name,
                        amount=line.amount,
                        prior_amount=line.prior_amount,
                        is_subtotal=line.is_subtotal,
                        display_order=line.display_order,
                        source_account_ids=line.source_account_ids,
                    )
                    for line in merged_lines
                ],
            )
        )
    return merged_blocks


@router.get(
    "/{tb_id}/performance-overview",
    response_model=PerformanceOverviewResponse,
)
async def get_performance_overview(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    granularity: Annotated[
        Literal["monthly", "quarterly", "yearly"], Query()
    ] = "monthly",
) -> PerformanceOverviewResponse:
    """Multi-period KPI / chart series from generated statements for this company.

    Returns every historical trial balance (up to the soft cap) that already has
    statements, as of the current TB's period_end. Optional ``granularity``
    aggregates calendar quarters/years: flow metrics sum, stock metrics take the
    last period in the bucket; incomplete buckets are included as partial.
    """
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)

    current_fs = await session.execute(
        select(FinancialStatement.id).where(FinancialStatement.tb_id == tb.id).limit(1)
    )
    if current_fs.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Statements not generated yet")

    history_rows = await session.execute(
        select(
            TrialBalance.id,
            TrialBalance.period_end,
            StatementLineItem.line_item_code,
            StatementLineItem.amount,
        )
        .join(FinancialStatement, FinancialStatement.tb_id == TrialBalance.id)
        .join(
            StatementLineItem,
            StatementLineItem.statement_id == FinancialStatement.id,
        )
        .where(
            TrialBalance.company_id == tb.company_id,
            TrialBalance.is_deleted.is_(False),
            TrialBalance.period_end <= tb.period_end,
            StatementLineItem.line_item_code.in_(METRIC_CODES),
        )
        .order_by(TrialBalance.period_end.asc(), TrialBalance.id.asc())
    )

    by_tb: dict[uuid.UUID, dict[str, Any]] = {}
    for row_tb_id, period_end, code, amount in history_rows.all():
        bucket = by_tb.setdefault(
            row_tb_id,
            {"period_end": period_end, "amounts": {}},
        )
        bucket["amounts"].setdefault(code, Decimal(amount))

    built = [
        build_period_metrics(
            tb_id=row_tb_id,
            period_end=payload["period_end"],
            line_amounts=payload["amounts"],
        )
        for row_tb_id, payload in by_tb.items()
    ]
    monthly = select_history_periods(built, as_of=tb.period_end)
    if not monthly:
        raise HTTPException(status_code=404, detail="Statements not generated yet")

    periods = aggregate_performance_periods(
        monthly,
        granularity=granularity,
        as_of=tb.period_end,
    )

    current_metrics = next(
        (p.metrics for p in periods if p.tb_id == tb.id),
        periods[-1].metrics,
    )
    expense_shares = expense_share_amounts(current_metrics)

    def _fmt(value: Decimal | None) -> str | None:
        return f"{value:.2f}" if value is not None else None

    return PerformanceOverviewResponse(
        tb_id=tb.id,
        company_id=tb.company_id,
        period_end=tb.period_end,
        functional_currency=await _get_tb_functional_currency(session, tb=tb),
        period_count=len(periods),
        granularity=granularity,
        periods=[
            PerformancePeriodResponse(
                tb_id=period.tb_id,
                period_end=period.period_end,
                bucket_key=period.bucket_key,
                is_partial=period.is_partial,
                source_period_count=period.source_period_count,
                metrics=PerformancePeriodMetrics(
                    revenue=_fmt(period.metrics.get("revenue")),
                    gross_profit=_fmt(period.metrics.get("gross_profit")),
                    net_profit=_fmt(period.metrics.get("net_profit")),
                    cash=_fmt(period.metrics.get("cash")),
                    cost_of_sales=_fmt(period.metrics.get("cost_of_sales")),
                    operating_expenses=_fmt(period.metrics.get("operating_expenses")),
                    depreciation=_fmt(period.metrics.get("depreciation")),
                ),
            )
            for period in periods
        ],
        expense_breakdown=[
            PerformanceExpenseShare(
                code=code,  # type: ignore[arg-type]
                label=_EXPENSE_LABELS[code],
                amount=f"{amount:.2f}",
            )
            for code, amount in expense_shares.items()
        ],
    )


@router.get(
    "/{tb_id}/materiality-suggestion",
    response_model=MaterialitySuggestionResponse,
)
async def get_materiality_suggestion(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> MaterialitySuggestionResponse:
    """Soft ISA 320-style materiality suggestion from generated statement figures."""
    await aset_rls_org_id(session, auth.org_id)
    tb = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)
    company = await get_owned_company(
        session, company_id=tb.company_id, org_id=auth.org_id
    )

    statements_result = await session.execute(
        select(FinancialStatement).where(FinancialStatement.tb_id == tb.id)
    )
    statements = list(statements_result.scalars().all())
    if not statements:
        raise HTTPException(status_code=404, detail="Statements not generated yet")

    sopl_lines: list[StatementLineItem] = []
    sofp_lines: list[StatementLineItem] = []
    for fs in statements:
        lines_result = await session.execute(
            select(StatementLineItem)
            .where(StatementLineItem.statement_id == fs.id)
            .order_by(StatementLineItem.display_order)
        )
        lines = list(lines_result.scalars().all())
        if fs.statement_type == "SOPL":
            sopl_lines = lines
        elif fs.statement_type == "SOFP":
            sofp_lines = lines

    company_type = (
        company.company_type
        if company.company_type in ("trading", "holding")
        else "trading"
    )
    suggestion = suggest_materiality(
        company_type=company_type,  # type: ignore[arg-type]
        current_pct=Decimal(company.materiality_threshold_pct),
        current_abs=Decimal(company.materiality_threshold_abs),
        sopl_lines=sopl_lines,
        sofp_lines=sofp_lines,
        dismissed=company.materiality_suggestion_dismissed_at is not None,
    )
    return MaterialitySuggestionResponse(
        tb_id=tb.id,
        company_id=company.id,
        available=suggestion.available,
        message=suggestion.message,
        company_type=suggestion.company_type,
        benchmark_basis=suggestion.benchmark_basis,
        benchmark_amount=(
            f"{suggestion.benchmark_amount:.2f}"
            if suggestion.benchmark_amount is not None
            else None
        ),
        range_pct_low=(
            f"{suggestion.range_pct_low:.2f}"
            if suggestion.range_pct_low is not None
            else None
        ),
        range_pct_high=(
            f"{suggestion.range_pct_high:.2f}"
            if suggestion.range_pct_high is not None
            else None
        ),
        suggested_pct=(
            f"{suggestion.suggested_pct:.2f}"
            if suggestion.suggested_pct is not None
            else None
        ),
        suggested_abs=(
            f"{suggestion.suggested_abs:.2f}"
            if suggestion.suggested_abs is not None
            else None
        ),
        current_pct=f"{suggestion.current_pct:.2f}",
        current_abs=f"{suggestion.current_abs:.2f}",
        dismissed=suggestion.dismissed,
        disclaimer=suggestion.disclaimer,
    )


@router.get(
    "/{tb_id}/statutory-year-end",
    response_model=StatutoryYearEndLink,
    dependencies=[Depends(enforce_product2_production_access)],
)
async def get_statutory_year_end(
    tb_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StatutoryYearEndLink:
    """The year end for this trial balance's company and period, if one was pinned."""
    await aset_rls_org_id(session, auth.org_id)
    trial_balance = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)
    year_end_id = await session.scalar(
        select(YearEnd.id).where(
            YearEnd.org_id == auth.org_id,
            YearEnd.company_id == trial_balance.company_id,
            YearEnd.period_end == trial_balance.period_end,
        )
    )
    if year_end_id is None:
        raise HTTPException(
            status_code=404,
            detail="This trial balance has no statutory year end",
        )
    return StatutoryYearEndLink(year_end_id=year_end_id)


@router.post(
    "/{tb_id}/statutory-year-end",
    response_model=AdoptedTrialBalanceResponse,
    dependencies=[Depends(enforce_product2_production_access)],
)
async def continue_statutory_year_end(
    tb_id: uuid.UUID,
    body: StatutoryYearEndContinueRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AdoptedTrialBalanceResponse:
    """Adopt the statements-page trial balance into a statutory year end.

    Creates the year end when this company and period do not have one.
    Does not upload a file or create a statutory trial-balance version.
    """
    await aset_rls_org_id(session, auth.org_id)
    trial_balance = await _get_owned_tb(session, tb_id=tb_id, org_id=auth.org_id)
    try:
        year_end, carried = await continue_from_trial_balance(
            session,
            org_id=auth.org_id,
            trial_balance=trial_balance,
            pack_id=body.pack_id,
            pack_version=body.pack_version,
        )
    except ReconciliationRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except DBAPIError as exc:
        message = str(exc.orig) if exc.orig is not None else str(exc)
        if "adopted trial balance" in message:
            raise HTTPException(
                status_code=400, detail="Trial balance cannot be adopted"
            ) from exc
        raise
    return AdoptedTrialBalanceResponse(
        year_end_id=year_end.id,
        trial_balance_id=trial_balance.id,
        lines=[
            CarriedMappingOut(
                nominal_code=line.nominal_code,
                account_name=line.account_name,
                product1_line=line.product1_line,
                canonical_line=line.canonical_line or "",
                suggested_line=line.suggested_line,
                suggestion_confidence=(
                    None
                    if line.suggestion_confidence is None
                    else f"{line.suggestion_confidence:.2f}"
                ),
            )
            for line in carried
        ],
    )


@router.post(
    "/{tb_id}/period-start",
    response_model=PeriodStartResponse,
)
async def set_trial_balance_period_start(
    tb_id: uuid.UUID,
    body: PeriodStartRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> PeriodStartResponse:
    """Record a missing period start. Amounts are not read or returned."""
    try:
        recorded = await record_period_start(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            trial_balance_id=tb_id,
            period_start=body.period_start,
        )
    except ReconciliationRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return PeriodStartResponse(
        period_start=recorded.period_start,
        period_end=recorded.period_end,
    )

