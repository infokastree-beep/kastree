"""Year ends, immutable trial-balance versions, and the prior-year gate.

Parsing runs in the worker (`tb_import_worker`), not in this request handler.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from decimal import Decimal, InvalidOperation
from typing import Annotated, NoReturn

import structlog
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Header,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import aset_rls_org_id
from app.dependencies import (
    AuthContext,
    enforce_product2_production_access,
    get_db_session,
    require_client_admin,
    require_member_work,
    require_reader,
)
from app.models.company import Company
from app.models.fa_version import FixedAssetLine, FixedAssetVersion
from app.models.source_document import SourceDocument
from app.models.tb_version import TrialBalanceLine, TrialBalanceVersion
from app.schemas.company_details import (
    ApprovalWrite,
    CompanyDetailsResponse,
    CompanyDetailsWrite,
    CompilationWrite,
    CurrencyConfirmationResponse,
    DirectorsReportWrite,
    ParticularsWrite,
)
from app.schemas.report_setup import (
    ReportingFrameworkList,
    ReportSetupReset,
    ReportSetupResponse,
    ReportSetupWrite,
)
from app.schemas.narrative import (
    NarrativeHistoryOut,
    NarrativePageOut,
    NarrativeReset,
    NarrativeWrite,
)
from app.schemas.review_checks import ReviewChecksResponse, review_checks_response
from app.schemas.section_changes import SectionChangeOut, SectionChangesResponse
from app.schemas.statutory_preview import (
    PreviewChildOut,
    SectionOutlineItem,
    SectionOutlineResponse,
    StatutoryPreviewResponse,
)
from app.services.review_checks import ReviewReport, last_review_run, run_review_checks
from app.services.section_changes import last_section_changes
from app.schemas.year_end import (
    FixedAssetLineOut,
    FixedAssetTotalOut,
    FixedAssetVersionCreate,
    FixedAssetVersionResponse,
    MappingConfirmRequest,
    MappingConfirmResponse,
    MappingLineOut,
    MappingDifferenceOut,
    PriorYearCheckOut,
    PriorYearConfirmRequest,
    CarriedForwardConfirmRequest,
    CarriedForwardItemOut,
    CarriedForwardResponse,
    FiledAccountsConfirmRequest,
    FiledAccountsPreviewResponse,
    FiledAccountsProposalOut,
    PriorYearFinalRequest,
    StartNextYearRequest,
    StartNextYearResponse,
    PriorYearLineOut,
    PriorYearPageResponse,
    PriorYearResponse,
    PriorYearSourceOut,
    PriorYearTrialBalanceRequest,
    EvidenceResponse,
    ReconciliationCheckOut,
    ReconciliationGateResponse,
    ReconciliationResponse,
    StatementResponse,
    SizeEligibilityRequest,
    SizeEligibilityResponse,
    amount_text,
    size_amount_text,
    AdoptedTrialBalanceResponse,
    AdoptableTrialBalanceList,
    AdoptableTrialBalanceOut,
    TrialBalancePageResponse,
    TrialBalanceCandidateList,
    TrialBalanceCandidateOut,
    ReadoptTrialBalanceRequest,
    ReadoptTrialBalanceResponse,
    AdjustmentsConfirmedRequest,
    AdjustmentsConfirmedResponse,
    AdoptTrialBalanceRequest,
    CanonicalLinesResponse,
    CarriedMappingOut,
    StatutorySublineConfirmRequest,
    StatutorySublineReviewResponse,
    StatutorySublineRowOut,
    TrialBalanceLineOut,
    TrialBalanceLinesResponse,
    TrialBalanceVersionCreate,
    TrialBalanceVersionResponse,
    AuditExemptionRequest,
    AuditExemptionResponse,
    AuditExemptionConditionsRequest,
    AuditExemptionConditionsResponse,
    YearEndCreateRequest,
    YearEndResponse,
    AdjustmentPostRequest,
    AdjustmentPostResponse,
    DashboardResponse,
    DisclosureAnswerRequest,
    DisclosureAnswerResponse,
    DraftMutationRequest,
    MarkRemainingNoRequest,
    MarkRemainingNoResponse,
    NoteLibraryRequest,
    NoteLibraryResponse,
    NoteLibraryMutationResponse,
    FinaliseRequest,
    SupersedeFinalRequest,
    DraftListItem,
    DraftListResponse,
    DraftStatusResponse,
    WorkingDraftResponse,
    FinaliseResponse,
    NewDraftVersionResponse,
    RenderJobResponse,
)
from app.services.ownership import get_owned_company
from app.services.size_eligibility import (
    SizeEligibilityRejected,
    YearSize,
    assess_size,
    exact_amount,
    record_size_assessment,
)
from app.services.carried_forward import (
    LAST_YEAR_WORDING,
    NOT_CARRIED,
    CarriedForwardRejected,
    confirm_carried_item,
    read_carried_forward,
)
from app.services.filed_accounts_import import propose_filed_accounts
from app.services.prior_year import (
    PriorYearRejected,
    PriorYearView,
    confirm_from_filed_accounts,
    confirm_from_final,
    confirm_from_trial_balance,
    confirm_prior_year,
    mark_first_financial_period,
    read_prior_year,
    reconciliation_gate,
    start_next_year,
    undo_first_financial_period,
)
from app.services.adopted_trial_balance import (
    SublineChoice,
    SublineReviewRow,
    adopt_confirmed_trial_balance,
    confirm_statutory_sublines,
    final_adopted_snapshot,
    list_adoptable_trial_balances,
    read_trial_balance_page,
    mapping_notice_for,
    active_adopted_draft,
    reconcile_adopted,
    review_statutory_sublines,
)
from app.services.trial_balance_readopt import (
    ReadoptPreview,
    confirm_adjustments,
    list_readopt_candidates,
    readopt_trial_balance,
    switch_facts,
)
from app.services.reconciliation import (
    ReconciliationRejected,
    ReconciliationReport,
    confirm_mappings,
    reconcile_version,
    statutory_lines,
)
from app.services.draft_workflow import (
    Dashboard,
    DraftRejected,
    PostedLine,
    acknowledge_mappings,
    audit_position_write_refusal,
    closed_draft_message,
    dashboard_for_draft,
    finalise_draft,
    frozen_snapshot,
    lock_draft,
    mark_remaining_disclosures_no,
    notes_for_draft,
    correction_is_open,
    new_version_from_locked,
    post_adjustment,
    supersede_final,
    recompute_draft,
    set_disclosure_answer,
    set_note_block,
    _dashboard_dict,
    start_new_report,
)
from app.services.render_jobs import (
    DOCX_MEDIA,
    find_docx_job,
    insert_docx_job,
    job_for_draft,
    job_for_version,
    run_docx_job,
)
from app.services.source_storage import (
    SourceObjectStorage,
    get_source_storage,
    practice_storage_key,
)
from app.services.upload_security import UploadRejected, inspect_upload
from app.services.tb_import_worker import run_tb_import_job
from app.services.final_workspace import (
    company_details_from_workspace,
    display_workspace,
    latest_final_snapshot,
    overlay_year_end,
    size_from_workspace,
)
from app.services.company_details import (
    CompanyDetailsRejected,
    confirm_currency,
    company_details_response,
    incorporation_output_message_for_year_end,
    record_audit_exemption,
    record_audit_exemption_conditions,
    save_approval_details,
    save_company_details,
    save_compilation_report,
)
from app.services.directors_report import (
    DirectorsReportRejected,
    save_directors_report,
)
from app.services.particulars import save_particulars
from app.services.draft_inputs import disclosure_flags, latest_draft
from app.services.report_setup import (
    framework_list,
    report_setup_response,
    reset_report_setup,
    save_report_setup,
)
from app.services.statutory_evidence import evidence_for_version
from app.services.statutory_present import evidence_response, statement_response
from app.services.statutory_compose import (
    PREVIEW_CONTENT_SECURITY_POLICY,
    PreviewChild,
)
from app.services.statutory_preview import (
    PreviewRejected,
    build_section_outline,
    build_section_preview,
)
from app.services.statutory_statements import (
    StatutoryStatements,
    statements_for_adopted,
    statements_for_version,
    write_statement_pdf,
)
from findraft.engine.notes import build_fa_grid
from findraft.engine.pack import load_manifest, pack_dir, pin_pack_version
from findraft.models.draft_version import DraftVersion
from findraft.models.render_job import RenderJob
from findraft.models.year_end import YearEnd

logger = structlog.get_logger()

router = APIRouter(
    prefix="/year-ends",
    tags=["year-ends"],
    dependencies=[Depends(enforce_product2_production_access)],
)


def _idempotency_key(value: str | None) -> str:
    if value is None or not value.strip():
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    key = value.strip()
    if len(key) > 200 or "\n" in key or "\r" in key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is invalid")
    return key


async def _refuse_incorporation(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end: YearEnd,
    final: bool,
) -> None:
    message = await incorporation_output_message_for_year_end(
        session, org_id=org_id, year_end=year_end, final=final
    )
    if message is not None:
        raise HTTPException(status_code=409, detail=message)


async def _owned_year_end(
    session: AsyncSession, *, year_end_id: uuid.UUID, org_id: uuid.UUID
) -> YearEnd:
    year_end = await session.get(YearEnd, year_end_id)
    if year_end is None or year_end.org_id != org_id:
        raise HTTPException(status_code=404, detail="Year end not found")
    return year_end


async def _refuse_audit_position_write(
    session: AsyncSession, *, org_id: uuid.UUID, year_end: YearEnd
) -> None:
    """The latest draft decides. An open draft may still record the position."""
    draft = await _latest_year_end_draft(session, org_id=org_id, year_end=year_end)
    if draft is None:
        return
    message = audit_position_write_refusal(draft)
    if message is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)


async def _latest_year_end_draft(
    session: AsyncSession, *, org_id: uuid.UUID, year_end: YearEnd
) -> DraftVersion | None:
    return (
        await session.scalars(
            select(DraftVersion)
            .where(
                DraftVersion.org_id == org_id,
                DraftVersion.year_end_id == year_end.id,
            )
            .order_by(DraftVersion.version_number.desc())
            .limit(1)
        )
    ).first()


async def _refuse_closed_year_end(
    session: AsyncSession, *, org_id: uuid.UUID, year_end: YearEnd
) -> None:
    """The latest draft decides. An open draft may still be changed."""
    draft = await _latest_year_end_draft(session, org_id=org_id, year_end=year_end)
    if draft is None:
        return
    message = closed_draft_message(draft)
    if message is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)


def _version_response(
    version: TrialBalanceVersion,
    draft_number: int | None,
    draft_id: uuid.UUID | None = None,
) -> TrialBalanceVersionResponse:
    return TrialBalanceVersionResponse(
        id=version.id,
        year_end_id=version.year_end_id,
        version_number=version.version_number,
        source_document_id=version.source_document_id,
        status=version.status,
        error_message=version.error_message,
        draft_version_number=draft_number,
        draft_id=draft_id,
    )


async def _queue_tb_import(
    session: AsyncSession,
    background_tasks: BackgroundTasks,
    *,
    org_id: uuid.UUID,
    version_id: uuid.UUID,
    version_status: str,
    storage: SourceObjectStorage,
) -> None:
    """Commit the pending row, then parse it after the 202 is returned."""
    if not settings.tb_import_background or version_status != "pending":
        return
    await session.commit()
    background_tasks.add_task(
        run_tb_import_job,
        org_id=org_id,
        version_id=version_id,
        storage=storage,
    )


async def _latest_draft_ref(
    session: AsyncSession, version_id: uuid.UUID
) -> tuple[uuid.UUID | None, int | None]:
    row = (
        await session.execute(
            select(DraftVersion.id, DraftVersion.version_number)
            .where(DraftVersion.tb_version_id == version_id)
            .order_by(DraftVersion.version_number.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None, None
    return row.id, row.version_number


@router.post("", status_code=status.HTTP_201_CREATED, response_model=YearEndResponse)
async def create_year_end(
    body: YearEndCreateRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> YearEnd:
    if body.period_end < body.period_start:
        raise HTTPException(status_code=400, detail="period_end is before period_start")
    await aset_rls_org_id(session, auth.org_id)
    company = await get_owned_company(
        session, company_id=body.company_id, org_id=auth.org_id
    )
    try:
        manifest = load_manifest(
            pack_dir(body.pack_id, body.pack_version) / "pack.json"
        )
        pinned = pin_pack_version(
            {},
            manifest,
            period_start=body.period_start.isoformat(),
        )
    except (ValueError, FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    year_end = YearEnd(
        org_id=company.org_id,
        company_id=company.id,
        period_start=body.period_start,
        period_end=body.period_end,
        pack_id=str(pinned["pack_id"]),
        pack_version=str(pinned["pack_version"]),
    )
    session.add(year_end)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A year end already exists for this company and period_end",
        ) from exc
    return year_end


@router.get("/canonical-lines", response_model=CanonicalLinesResponse)
async def list_canonical_lines(
    auth: Annotated[AuthContext, Depends(require_reader)],
) -> CanonicalLinesResponse:
    """Mapping targets the statutory pack accepts. No balances."""
    del auth
    return CanonicalLinesResponse(lines=sorted(statutory_lines()))


@router.get("/frameworks", response_model=ReportingFrameworkList)
async def list_reporting_frameworks(
    auth: Annotated[AuthContext, Depends(require_reader)],
) -> ReportingFrameworkList:
    """Sidebar catalogues. An unavailable framework is listed and not selectable."""
    del auth
    return framework_list()


@router.get("/{year_end_id}/report-setup", response_model=ReportSetupResponse)
async def get_report_setup(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReportSetupResponse:
    """Display settings. Defaults are not written until the practice saves."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    currency = await _currency_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    snapshot = await latest_final_snapshot(
        session, org_id=auth.org_id, year_end=year_end
    )
    if snapshot is not None:
        view = display_workspace(snapshot)
        if "report_setup" in view:
            return report_setup_response(
                year_end, currency, stored=view.get("report_setup")
            )
    return report_setup_response(year_end, currency)


@router.put("/{year_end_id}/report-setup", response_model=ReportSetupResponse)
async def put_report_setup(
    year_end_id: uuid.UUID,
    body: ReportSetupWrite,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReportSetupResponse:
    """Save display settings. Does not rebuild statements or move the trial balance."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    currency = await _currency_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    return await save_report_setup(
        session,
        org_id=auth.org_id,
        user_id=auth.user_id,
        year_end=year_end,
        body=body,
        currency=currency,
    )


@router.post("/{year_end_id}/report-setup/reset", response_model=ReportSetupResponse)
async def post_report_setup_reset(
    year_end_id: uuid.UUID,
    body: ReportSetupReset,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReportSetupResponse:
    """Clear saved section flags or display overrides. Member and above."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    currency = await _currency_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    return await reset_report_setup(
        session,
        org_id=auth.org_id,
        user_id=auth.user_id,
        year_end=year_end,
        currency=currency,
        scope=body.scope,
    )


async def _currency_for_year_end(
    session: AsyncSession, *, year_end: YearEnd, org_id: uuid.UUID
) -> str:
    company = await _company_for_year_end(session, year_end=year_end, org_id=org_id)
    return company.functional_currency or "GBP"


async def _company_for_year_end(
    session: AsyncSession, *, year_end: YearEnd, org_id: uuid.UUID
) -> Company:
    return await get_owned_company(
        session, company_id=year_end.company_id, org_id=org_id
    )


@router.get("/{year_end_id}/company-details", response_model=CompanyDetailsResponse)
async def get_company_details(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CompanyDetailsResponse:
    """Letterhead and this year's approval. Missing facts stay empty."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    snapshot = await latest_final_snapshot(
        session, org_id=auth.org_id, year_end=year_end
    )
    if snapshot is not None:
        stored = company_details_from_workspace(display_workspace(snapshot))
        if stored is not None:
            return stored
    return company_details_response(company, year_end)


@router.put("/{year_end_id}/company-details", response_model=CompanyDetailsResponse)
async def put_company_details(
    year_end_id: uuid.UUID,
    body: CompanyDetailsWrite,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CompanyDetailsResponse:
    """Save company letterhead. A viewer cannot. Each save is audited."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    try:
        return await save_company_details(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            role=auth.role,
            company=company,
            year_end=year_end,
            body=body,
        )
    except CompanyDetailsRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post(
    "/{year_end_id}/currency-confirmation",
    response_model=CurrencyConfirmationResponse,
)
async def post_currency_confirmation(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CurrencyConfirmationResponse:
    """Acknowledge the company currency for this year end. Nothing is converted."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    try:
        return await confirm_currency(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            company=company,
            year_end=year_end,
        )
    except CompanyDetailsRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.put("/{year_end_id}/approval", response_model=CompanyDetailsResponse)
async def put_approval_details(
    year_end_id: uuid.UUID,
    body: ApprovalWrite,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CompanyDetailsResponse:
    """Save this year's approval date and signing directors."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    try:
        return await save_approval_details(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            company=company,
            year_end=year_end,
            body=body,
        )
    except CompanyDetailsRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.put("/{year_end_id}/directors-report", response_model=CompanyDetailsResponse)
async def put_directors_report(
    year_end_id: uuid.UUID,
    body: DirectorsReportWrite,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CompanyDetailsResponse:
    """Save this year's directors' report facts. A viewer cannot."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    try:
        await save_directors_report(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            body=body,
        )
    except DirectorsReportRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return company_details_response(company, year_end)


@router.put("/{year_end_id}/particulars", response_model=CompanyDetailsResponse)
async def put_particulars(
    year_end_id: uuid.UUID,
    body: ParticularsWrite,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CompanyDetailsResponse:
    """Save note particulars and share classes. A viewer cannot."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    try:
        await save_particulars(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            company=company,
            year_end=year_end,
            body=body,
        )
    except CompanyDetailsRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return company_details_response(company, year_end)


@router.put("/{year_end_id}/compilation-report", response_model=CompanyDetailsResponse)
async def put_compilation_report(
    year_end_id: uuid.UUID,
    body: CompilationWrite,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CompanyDetailsResponse:
    """Save this year's compilation date and signatory. A viewer cannot."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    try:
        return await save_compilation_report(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            company=company,
            year_end=year_end,
            body=body,
        )
    except CompanyDetailsRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/{year_end_id}", response_model=YearEndResponse)
async def get_year_end(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> YearEndResponse:
    """Reload one year end. A final draft returns the snapshot, not later edits."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    payload = YearEndResponse.model_validate(year_end).model_dump(mode="json")
    snapshot = await latest_final_snapshot(
        session, org_id=auth.org_id, year_end=year_end
    )
    if snapshot is None:
        return YearEndResponse.model_validate(payload)
    return YearEndResponse.model_validate(
        overlay_year_end(payload, display_workspace(snapshot))
    )


@router.get("/{year_end_id}/drafts", response_model=DraftListResponse)
async def list_draft_versions(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DraftListResponse:
    """Version number, status, and locked or frozen. The latest draft GET stays separate."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    rows = (
        await session.scalars(
            select(DraftVersion)
            .where(
                DraftVersion.org_id == auth.org_id,
                DraftVersion.year_end_id == year_end.id,
            )
            .order_by(DraftVersion.version_number.asc())
        )
    ).all()
    return DraftListResponse(
        year_end_id=year_end.id,
        drafts=[
            DraftListItem(
                draft_id=row.id,
                version_number=row.version_number,
                status=row.status,
                locked=row.status == "locked",
                frozen=row.is_frozen,
            )
            for row in rows
        ],
    )


@router.get("/{year_end_id}/draft", response_model=WorkingDraftResponse)
async def get_working_draft(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> WorkingDraftResponse:
    """Latest draft for this year end, including a continuation draft."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    draft = (
        await session.scalars(
            select(DraftVersion)
            .where(
                DraftVersion.org_id == auth.org_id,
                DraftVersion.year_end_id == year_end.id,
            )
            .order_by(DraftVersion.version_number.desc())
            .limit(1)
        )
    ).first()
    if draft is None:
        raise HTTPException(
            status_code=404,
            detail="This year end has no working draft yet",
        )
    if draft.status == "final":
        notice = None
    else:
        try:
            notice = await mapping_notice_for(
                session, org_id=auth.org_id, year_end=year_end, draft=draft
            )
        except ReconciliationRejected as exc:
            raise _adoption_error(exc) from exc
    return WorkingDraftResponse(
        draft_id=draft.id,
        version_number=draft.version_number,
        status=draft.status,
        row_version=draft.row_version,
        tb_version_id=draft.tb_version_id,
        mapping_notice=notice,
        frozen=draft.is_frozen,
        correction_in_progress=await correction_is_open(
            session, org_id=auth.org_id, year_end_id=year_end.id
        ),
    )


def _subline_row(row: SublineReviewRow) -> StatutorySublineRowOut:
    confidence = row.suggestion_confidence
    return StatutorySublineRowOut(
        nominal_code=row.nominal_code,
        account_name=row.account_name,
        product1_line=row.product1_line,
        suggested_line=row.suggested_line,
        suggestion_confidence=None if confidence is None else f"{confidence:.2f}",
        statutory_line=row.statutory_line,
        choices=list(row.choices),
    )


def _subline_response(
    rows: tuple[SublineReviewRow, ...],
) -> StatutorySublineReviewResponse:
    return StatutorySublineReviewResponse(
        blocked=any(row.statutory_line is None for row in rows),
        rows=[_subline_row(row) for row in rows],
    )


def _adoption_error(exc: ReconciliationRejected) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.get(
    "/{year_end_id}/trial-balance",
    response_model=TrialBalancePageResponse,
)
async def get_trial_balance_page(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TrialBalancePageResponse:
    """Read-only adopted trial balance. This route does not adopt or delete."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        facts = await read_trial_balance_page(
            session, org_id=auth.org_id, year_end=year_end
        )
        switch = await switch_facts(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            period_start=facts.period_start,
            period_end=facts.period_end,
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return TrialBalancePageResponse(
        trial_balance_id=facts.trial_balance_id,
        period_start=facts.period_start,
        period_end=facts.period_end,
        uploaded_at=facts.uploaded_at,
        account_count=facts.account_count,
        currency=facts.currency,
        file_name=facts.file_name,
        can_switch=switch.can_switch,
        switch_refusal=switch.switch_refusal,
        adjustments_notice=switch.adjustments_notice,
        face_dates_notice=switch.face_dates_notice,
        comparatives_notice=switch.comparatives_notice,
    )


@router.get(
    "/{year_end_id}/trial-balance/candidates",
    response_model=TrialBalanceCandidateList,
)
async def get_trial_balance_candidates(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TrialBalanceCandidateList:
    """Other complete trial balances, with a refusal when one cannot be adopted."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        rows = await list_readopt_candidates(
            session, org_id=auth.org_id, year_end=year_end
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return TrialBalanceCandidateList(
        items=[
            TrialBalanceCandidateOut(
                id=row.id,
                period_start=row.period_start,
                period_end=row.period_end,
                file_name=row.file_name,
                uploaded_at=row.uploaded_at,
                account_count=row.account_count,
                currency=row.currency,
                ready=row.ready,
                refusal=row.refusal,
            )
            for row in rows
        ]
    )


@router.post(
    "/{year_end_id}/trial-balance/adopt",
    response_model=ReadoptTrialBalanceResponse,
)
async def post_readopt_trial_balance(
    year_end_id: uuid.UUID,
    body: ReadoptTrialBalanceRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReadoptTrialBalanceResponse | JSONResponse:
    """Preview the journals, or switch the period when ``confirm`` is true."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        saved = await readopt_trial_balance(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            trial_balance_id=body.trial_balance_id,
            row_version=body.row_version,
            confirm=body.confirm,
        )
    except ReadoptPreview as exc:
        return JSONResponse(status_code=422, content=exc.body)
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return ReadoptTrialBalanceResponse(
        year_end_id=saved.year_end_id,
        trial_balance_id=saved.trial_balance_id,
        period_start=saved.period_start,
        period_end=saved.period_end,
        draft_id=saved.draft_id,
        version_number=saved.version_number,
        row_version=saved.row_version,
        adjustments_notice=saved.adjustments_notice,
    )


@router.post(
    "/{year_end_id}/trial-balance/adjustments-confirmed",
    response_model=AdjustmentsConfirmedResponse,
)
async def post_adjustments_confirmed(
    year_end_id: uuid.UUID,
    body: AdjustmentsConfirmedRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AdjustmentsConfirmedResponse:
    """A member records that the journals were reviewed against the current file."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        saved = await confirm_adjustments(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            row_version=body.row_version,
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return AdjustmentsConfirmedResponse(
        draft_id=saved.draft_id,
        row_version=saved.row_version,
        adjustments_notice=saved.adjustments_notice,
    )


@router.get(
    "/{year_end_id}/adoptable-trial-balances",
    response_model=AdoptableTrialBalanceList,
)
async def get_adoptable_trial_balances(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AdoptableTrialBalanceList:
    """Completed Product 1 trial balances whose confirmed mappings all carry."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    rows = await list_adoptable_trial_balances(
        session, org_id=auth.org_id, year_end=year_end
    )
    return AdoptableTrialBalanceList(
        items=[
            AdoptableTrialBalanceOut(
                id=row.id,
                period_end=row.period_end,
                currency=row.currency,
                account_count=row.account_count,
                file_name=row.file_name,
            )
            for row in rows
        ]
    )


@router.post(
    "/{year_end_id}/adopt-trial-balance",
    response_model=AdoptedTrialBalanceResponse,
)
async def post_adopt_trial_balance(
    year_end_id: uuid.UUID,
    body: AdoptTrialBalanceRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AdoptedTrialBalanceResponse:
    """Select a confirmed Product 1 trial balance. Does not copy it."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    try:
        carried = await adopt_confirmed_trial_balance(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            trial_balance_id=body.trial_balance_id,
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    except DBAPIError as exc:
        message = str(exc.orig) if exc.orig is not None else str(exc)
        if "adopted trial balance" in message:
            raise HTTPException(
                status_code=400, detail="Trial balance cannot be adopted"
            ) from exc
        raise
    return AdoptedTrialBalanceResponse(
        year_end_id=year_end.id,
        trial_balance_id=body.trial_balance_id,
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


@router.get(
    "/{year_end_id}/adopted-trial-balance/reconciliation",
    response_model=ReconciliationResponse,
)
async def get_adopted_reconciliation(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReconciliationResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        report = await reconcile_adopted(session, org_id=auth.org_id, year_end=year_end)
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return _report_response(report)


@router.get(
    "/{year_end_id}/adopted-trial-balance/statements",
    response_model=StatementResponse,
)
async def get_adopted_statements(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StatementResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    frozen = await final_adopted_snapshot(
        session, org_id=auth.org_id, year_end=year_end
    )
    await _refuse_incorporation(
        session,
        org_id=auth.org_id,
        year_end=year_end,
        final=frozen is not None,
    )
    if frozen is not None:
        statement = frozen.get("statement")
        if not isinstance(statement, dict):
            raise HTTPException(status_code=500, detail="FINAL snapshot is missing")
        return StatementResponse.model_validate(statement)
    try:
        document = await statements_for_adopted(
            session, org_id=auth.org_id, year_end=year_end
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return statement_response(document)


@router.get(
    "/{year_end_id}/adopted-trial-balance/sub-lines",
    response_model=StatutorySublineReviewResponse,
)
async def get_adopted_sublines(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StatutorySublineReviewResponse:
    """Sub-line review for the seven Product 1 lines that have no single home."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        rows = await review_statutory_sublines(
            session, org_id=auth.org_id, year_end=year_end
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return _subline_response(rows)


@router.post(
    "/{year_end_id}/adopted-trial-balance/sub-lines",
    response_model=StatutorySublineReviewResponse,
)
async def post_adopted_sublines(
    year_end_id: uuid.UUID,
    body: StatutorySublineConfirmRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StatutorySublineReviewResponse:
    """Remember the accountant's sub-line. The Product 1 line stays as it is."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    try:
        rows = await confirm_statutory_sublines(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            user_id=auth.user_id,
            choices=tuple(
                SublineChoice(
                    nominal_code=line.nominal_code,
                    account_name=line.account_name,
                    statutory_line=line.statutory_line,
                )
                for line in body.lines
            ),
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return _subline_response(rows)


def _preview_children(children: tuple[PreviewChild, ...]) -> list[PreviewChildOut]:
    return [
        PreviewChildOut(
            id=child.id,
            number=child.number,
            label=child.label,
            anchor=child.anchor,
            note_class=child.note_class,
            note_class_label=child.note_class_label,
        )
        for child in children
    ]


@router.get(
    "/{year_end_id}/section-outline",
    response_model=SectionOutlineResponse,
)
async def get_section_outline(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> SectionOutlineResponse:
    """Navigator children for notes, the directors' report, and compilation.

    The body is the child list only. It does not include section HTML.
    """
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    outline = await build_section_outline(
        session,
        org_id=auth.org_id,
        year_end=year_end,
        company=company,
    )
    return SectionOutlineResponse(
        sections=[
            SectionOutlineItem(id=section_id, children=_preview_children(children))
            for section_id, children in outline.items()
        ]
    )


@router.get(
    "/{year_end_id}/statutory-preview",
    response_model=StatutoryPreviewResponse,
)
async def get_statutory_preview(
    year_end_id: uuid.UUID,
    response: Response,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    section: str,
) -> StatutoryPreviewResponse:
    """One section of the PDF HTML. A viewer may read it. Another practice is 404."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    try:
        preview = await build_section_preview(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            company=company,
            section_id=section,
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    except PreviewRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    response.headers["ETag"] = f'"{preview.preview_revision}"'
    response.headers["Cache-Control"] = "private, must-revalidate"
    response.headers["Content-Security-Policy"] = PREVIEW_CONTENT_SECURITY_POLICY
    return StatutoryPreviewResponse(
        section_id=preview.section_id,
        anchor=preview.anchor,
        row_version=preview.row_version,
        preview_revision=preview.preview_revision,
        watermark=preview.watermark,
        html=preview.html,
        section_html_sha256=hashlib.sha256(
            preview.section_html.encode("utf-8")
        ).hexdigest(),
        children=[
            PreviewChildOut(
                id=child.id,
                number=child.number,
                label=child.label,
                anchor=child.anchor,
                note_class=child.note_class,
                note_class_label=child.note_class_label,
            )
            for child in preview.children
        ],
    )


@router.get(
    "/{year_end_id}/narrative",
    response_model=NarrativePageOut,
)
async def get_narrative(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> NarrativePageOut:
    """Narrative wording for the latest draft. Another practice is 404."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    from app.services.narrative import NarrativeRejected, read_narrative

    try:
        page = await read_narrative(
            session, org_id=auth.org_id, year_end=year_end, company=company
        )
    except NarrativeRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return NarrativePageOut.model_validate(page)


@router.get(
    "/{year_end_id}/narrative/history",
    response_model=list[NarrativeHistoryOut],
)
async def get_narrative_history(
    year_end_id: uuid.UUID,
    section_id: str,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[NarrativeHistoryOut]:
    """Who changed one narrative section, with the previous and new wording."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    from app.services.narrative import read_history

    rows = await read_history(
        session,
        org_id=auth.org_id,
        year_end=year_end,
        section_id=section_id,
    )
    return [NarrativeHistoryOut.model_validate(row) for row in rows]


@router.put(
    "/{year_end_id}/narrative",
    response_model=NarrativePageOut,
)
async def put_narrative(
    year_end_id: uuid.UUID,
    body: NarrativeWrite,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> NarrativePageOut:
    """Store one narrative override. A closed draft is refused."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    from app.services.narrative import NarrativeRejected, save_narrative

    try:
        page = await save_narrative(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            company=company,
            section_id=body.section_id,
            body=body.body,
            row_version=body.row_version,
            confirm_digits=body.confirm_digits,
        )
    except NarrativeRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return NarrativePageOut.model_validate(page)


@router.post(
    "/{year_end_id}/narrative/reset",
    response_model=NarrativePageOut,
)
async def post_narrative_reset(
    year_end_id: uuid.UUID,
    body: NarrativeReset,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> NarrativePageOut:
    """Drop one override and record the reset. No new wording is stored."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    from app.services.narrative import NarrativeRejected, reset_narrative

    try:
        page = await reset_narrative(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            company=company,
            section_id=body.section_id,
            row_version=body.row_version,
        )
    except NarrativeRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return NarrativePageOut.model_validate(page)


@router.get(
    "/{year_end_id}/review-checks",
    response_model=ReviewChecksResponse,
)
async def get_review_checks(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReviewChecksResponse:
    """Last review run. This read does not recompute or write."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    last = await last_review_run(
        session, org_id=auth.org_id, year_end_id=year_end.id
    )
    return review_checks_response(ReviewReport(last_run=last, results=()))


@router.post(
    "/{year_end_id}/review-checks",
    response_model=ReviewChecksResponse,
)
async def post_review_checks(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReviewChecksResponse:
    """Rerun the deterministic review. A closed draft is not written."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    try:
        report = await run_review_checks(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            company=company,
            record_run=True,
        )
    except ReconciliationRejected as exc:
        raise _adoption_error(exc) from exc
    return review_checks_response(report)


@router.get(
    "/{year_end_id}/section-changes",
    response_model=SectionChangesResponse,
)
async def get_section_changes(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> SectionChangesResponse:
    """Who last changed each document section. Another practice is 404."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await _company_for_year_end(
        session, year_end=year_end, org_id=auth.org_id
    )
    rows = await last_section_changes(
        session,
        org_id=auth.org_id,
        year_end=year_end,
        company_id=company.id,
    )
    return SectionChangesResponse(
        sections=[
            SectionChangeOut(
                section_id=row.section_id,
                changed_by=row.changed_by,
                changed_at=row.changed_at,
                action=row.action,
            )
            for row in rows
        ]
    )


@router.get("/{year_end_id}/adopted-trial-balance/statements.pdf")
async def get_adopted_statement_pdf(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    frozen = await final_adopted_snapshot(
        session, org_id=auth.org_id, year_end=year_end
    )
    await _refuse_incorporation(
        session,
        org_id=auth.org_id,
        year_end=year_end,
        final=frozen is not None,
    )
    if frozen is not None:
        html = frozen.get("composed_html")
        if not isinstance(html, str) or not html:
            raise HTTPException(status_code=409, detail="FINAL snapshot is missing")
        filename = "statutory-statements-final.pdf"
    else:
        try:
            document = await statements_for_adopted(
                session, org_id=auth.org_id, year_end=year_end
            )
        except ReconciliationRejected as exc:
            raise _adoption_error(exc) from exc
        if not document.renderable or document.html is None:
            raise HTTPException(
                status_code=400,
                detail="Statutory statements are not renderable",
            )
        company = await _company_for_year_end(
            session, year_end=year_end, org_id=auth.org_id
        )
        draft = await active_adopted_draft(
            session, org_id=auth.org_id, year_end=year_end
        )
        flags = (
            None
            if draft is None
            else await disclosure_flags(session, org_id=auth.org_id, draft_id=draft.id)
        )
        from app.services.narrative import open_draft_pdf_html

        html = await open_draft_pdf_html(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            company=company,
            document=document,
            disclosure_flags=flags,
        )
        filename = "statutory-statements-draft.pdf"
    pdf = write_statement_pdf(html)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/{year_end_id}/trial-balance-versions",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=TrialBalanceVersionResponse,
)
async def create_trial_balance_version(
    year_end_id: uuid.UUID,
    body: TrialBalanceVersionCreate,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    storage: Annotated[SourceObjectStorage, Depends(get_source_storage)],
    background_tasks: BackgroundTasks,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> TrialBalanceVersionResponse:
    key = _idempotency_key(idempotency_key)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    existing = (
        await session.execute(
            select(TrialBalanceVersion).where(
                TrialBalanceVersion.org_id == auth.org_id,
                TrialBalanceVersion.idempotency_key == key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if (
            existing.source_document_id == body.source_document_id
            and existing.year_end_id == year_end.id
        ):
            draft_id, draft_number = await _latest_draft_ref(session, existing.id)
            response = _version_response(existing, draft_number, draft_id)
            await _queue_tb_import(
                session,
                background_tasks,
                org_id=auth.org_id,
                version_id=existing.id,
                version_status=existing.status,
                storage=storage,
            )
            return response
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key was already used for a different import",
        )

    document = await session.get(SourceDocument, body.source_document_id)
    if (
        document is None
        or document.org_id != auth.org_id
        or document.company_id != year_end.company_id
    ):
        raise HTTPException(status_code=404, detail="Source document not found")
    if document.detected_type not in {"xlsx", "csv"}:
        raise HTTPException(
            status_code=400,
            detail="Trial balance import accepts xlsx or csv files",
        )

    await session.execute(
        text("SELECT id FROM findraft_year_ends WHERE id = :id FOR UPDATE"),
        {"id": str(year_end.id)},
    )
    current = (
        await session.execute(
            select(func.max(TrialBalanceVersion.version_number)).where(
                TrialBalanceVersion.year_end_id == year_end.id
            )
        )
    ).scalar_one_or_none()
    version = TrialBalanceVersion(
        org_id=year_end.org_id,
        company_id=year_end.company_id,
        year_end_id=year_end.id,
        version_number=(current or 0) + 1,
        source_document_id=document.id,
        status="pending",
        idempotency_key=key,
        created_by_user_id=auth.user_id,
    )
    session.add(version)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key was already used for a different import",
        ) from exc
    response = _version_response(version, None)
    await _queue_tb_import(
        session,
        background_tasks,
        org_id=auth.org_id,
        version_id=version.id,
        version_status=version.status,
        storage=storage,
    )
    return response


@router.get(
    "/{year_end_id}/trial-balance-versions/{version_id}",
    response_model=TrialBalanceVersionResponse,
)
async def get_trial_balance_version(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TrialBalanceVersionResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await session.get(TrialBalanceVersion, version_id)
    if (
        version is None
        or version.year_end_id != year_end.id
        or version.org_id != auth.org_id
    ):
        raise HTTPException(status_code=404, detail="Trial balance version not found")
    draft_id, draft_number = await _latest_draft_ref(session, version.id)
    return _version_response(version, draft_number, draft_id)


@router.get(
    "/{year_end_id}/trial-balance-versions/{version_id}/lines",
    response_model=TrialBalanceLinesResponse,
)
async def list_trial_balance_lines(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TrialBalanceLinesResponse:
    """Nominal lines for mapping. Amounts are the parsed trial balance, unchanged."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    if version.status != "ready":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Trial balance version is not ready",
        )
    rows = (
        await session.scalars(
            select(TrialBalanceLine)
            .where(
                TrialBalanceLine.tb_version_id == version.id,
                TrialBalanceLine.org_id == auth.org_id,
            )
            .order_by(TrialBalanceLine.line_no)
        )
    ).all()
    return TrialBalanceLinesResponse(
        lines=[
            TrialBalanceLineOut(
                line_no=row.line_no,
                nominal_code=row.nominal_code,
                account_name=row.account_name,
                debit=amount_text(row.debit),
                credit=amount_text(row.credit),
                suggested_canonical_line=row.suggested_canonical_line,
                confidence=None
                if row.suggestion_confidence is None
                else amount_text(row.suggestion_confidence),
                method=row.suggestion_method,
            )
            for row in rows
        ]
    )


def _prior_year_page(view: PriorYearView) -> PriorYearPageResponse:
    def _lines(
        rows: tuple[tuple[str, Decimal], ...],
    ) -> list[PriorYearLineOut]:
        return [
            PriorYearLineOut(canonical_line=name, amount=amount_text(amount))
            for name, amount in rows
        ]

    return PriorYearPageResponse(
        year_end_id=view.year_end_id,
        prior_year_validated=view.prior_year_validated,
        first_financial_period=view.first_financial_period,
        comparative_source=view.comparative_source,
        stored_lines=_lines(view.stored_lines),
        stale_notice=view.stale_notice,
        face_date_notice=view.face_date_notice,
        sources=[
            PriorYearSourceOut(
                kind=source.kind,
                preferred=source.preferred,
                available=source.available,
                refusal=source.refusal,
                guidance=source.guidance,
                trial_balance_id=source.trial_balance_id,
                year_end_id=source.year_end_id,
                draft_id=source.draft_id,
                period_start=source.period_start,
                period_end=source.period_end,
                lines=_lines(source.lines),
                mapping_differences=[
                    MappingDifferenceOut(
                        account_code=row.account_code,
                        account_name=row.account_name,
                        previous_line=row.previous_line,
                        current_line=row.current_line,
                    )
                    for row in source.mapping_differences
                ],
                checks=[
                    PriorYearCheckOut(code=code, passed=passed, message=message)
                    for code, passed, message in source.checks
                ],
            )
            for source in view.sources
        ],
    )


def _raise_prior_year(exc: PriorYearRejected) -> NoReturn:
    raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get(
    "/{year_end_id}/prior-year",
    response_model=PriorYearPageResponse,
)
async def get_prior_year(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> PriorYearPageResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    view = await read_prior_year(session, org_id=auth.org_id, year_end=year_end)
    return _prior_year_page(view)


@router.post(
    "/{year_end_id}/prior-year",
    response_model=PriorYearResponse,
)
async def confirm_prior_year_route(
    year_end_id: uuid.UUID,
    body: PriorYearConfirmRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> PriorYearResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    try:
        stored = await confirm_prior_year(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            lines=[(line.canonical_line, line.amount) for line in body.lines],
            matches_filed_accounts=body.matches_filed_accounts,
        )
    except PriorYearRejected as exc:
        _raise_prior_year(exc)
    return PriorYearResponse(
        year_end_id=year_end.id,
        prior_year_validated=year_end.prior_year_validated,
        first_financial_period=year_end.first_financial_period,
        comparative_source=year_end.comparative_source,
        lines=[
            PriorYearLineOut(
                canonical_line=line.canonical_line,
                amount=amount_text(line.amount),
            )
            for line in stored
        ],
    )


@router.post(
    "/{year_end_id}/prior-year/from-trial-balance",
    response_model=PriorYearPageResponse,
)
async def confirm_prior_year_from_trial_balance(
    year_end_id: uuid.UUID,
    body: PriorYearTrialBalanceRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> PriorYearPageResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    try:
        view = await confirm_from_trial_balance(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            confirm=body.confirm,
            mapping_differences_confirmed=body.mapping_differences_confirmed,
        )
    except PriorYearRejected as exc:
        _raise_prior_year(exc)
    return _prior_year_page(view)


@router.post(
    "/{year_end_id}/prior-year/from-final",
    response_model=PriorYearPageResponse,
)
async def confirm_prior_year_from_final(
    year_end_id: uuid.UUID,
    body: PriorYearFinalRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> PriorYearPageResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    try:
        view = await confirm_from_final(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            confirm=body.confirm,
        )
    except PriorYearRejected as exc:
        _raise_prior_year(exc)
    return _prior_year_page(view)


async def _read_filed_accounts_pdf(file: UploadFile) -> bytes:
    from app.services.upload_security import MAX_UPLOAD_BYTES

    chunks: list[bytes] = []
    total = 0
    while True:
        block = await file.read(1024 * 1024)
        if not block:
            break
        total += len(block)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=400, detail="File exceeds 50MB limit")
        chunks.append(block)
    return b"".join(chunks)


@router.post(
    "/{year_end_id}/prior-year/from-filed-accounts",
    response_model=FiledAccountsPreviewResponse,
)
async def preview_filed_accounts(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    storage: Annotated[SourceObjectStorage, Depends(get_source_storage)],
    file: Annotated[UploadFile, File()],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> FiledAccountsPreviewResponse:
    """Store last year's accounts and propose lines. Writes no comparative."""
    key = _idempotency_key(idempotency_key)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    if year_end.prior_year_validated:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Comparatives are already saved. They cannot be overwritten.",
        )
    content = await _read_filed_accounts_pdf(file)
    try:
        inspected = inspect_upload(content, file.filename)
    except UploadRejected as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    if inspected.detected_type != "pdf":
        raise HTTPException(
            status_code=400,
            detail="Last year's accounts must be a PDF.",
        )
    digest = hashlib.sha256(content).hexdigest()
    existing = (
        await session.execute(
            select(SourceDocument).where(
                SourceDocument.org_id == auth.org_id,
                SourceDocument.idempotency_key == key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.sha256 != digest or existing.company_id != year_end.company_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency-Key was already used for a different file",
            )
        document = existing
    else:
        document_id = uuid.uuid4()
        storage_key = practice_storage_key(
            org_id=auth.org_id,
            company_id=year_end.company_id,
            document_id=document_id,
        )
        document = SourceDocument(
            id=document_id,
            org_id=auth.org_id,
            company_id=year_end.company_id,
            storage_key=storage_key,
            original_filename=inspected.filename,
            detected_type=inspected.detected_type,
            byte_size=len(content),
            sha256=digest,
            idempotency_key=key,
            created_by_user_id=auth.user_id,
        )
        session.add(document)
        try:
            await session.flush()
        except IntegrityError as exc:
            if "findraft_source_documents_idempotency_key" not in str(exc.orig):
                raise
            await session.rollback()
            await aset_rls_org_id(session, auth.org_id)
            raced = (
                await session.execute(
                    select(SourceDocument).where(
                        SourceDocument.org_id == auth.org_id,
                        SourceDocument.idempotency_key == key,
                    )
                )
            ).scalar_one_or_none()
            if (
                raced is None
                or raced.sha256 != digest
                or raced.company_id != year_end.company_id
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency-Key was already used for a different file",
                ) from exc
            document = raced
        else:
            await asyncio.to_thread(
                storage.put,
                key=storage_key,
                body=content,
                content_type=inspected.content_type,
            )
    try:
        proposals = propose_filed_accounts(content)
    except PriorYearRejected as exc:
        _raise_prior_year(exc)
    return FiledAccountsPreviewResponse(
        source_document_id=document.id,
        proposals=[
            FiledAccountsProposalOut(
                canonical_line=row.canonical_line,
                amount=amount_text(row.amount),
                excerpt=row.excerpt,
                page=row.page,
            )
            for row in proposals
        ],
    )


@router.post(
    "/{year_end_id}/prior-year/from-filed-accounts/confirm",
    response_model=PriorYearResponse,
)
async def confirm_filed_accounts_route(
    year_end_id: uuid.UUID,
    body: FiledAccountsConfirmRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> PriorYearResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    document = (
        await session.execute(
            select(SourceDocument).where(
                SourceDocument.id == body.source_document_id,
                SourceDocument.org_id == auth.org_id,
                SourceDocument.company_id == year_end.company_id,
            )
        )
    ).scalar_one_or_none()
    if document is None or document.detected_type != "pdf":
        raise HTTPException(status_code=404, detail="Source document not found")
    try:
        stored = await confirm_from_filed_accounts(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            lines=[
                (line.canonical_line, line.amount, line.confirmed)
                for line in body.lines
            ],
            matches_filed_accounts=body.matches_filed_accounts,
            source_sha256=document.sha256,
        )
    except PriorYearRejected as exc:
        _raise_prior_year(exc)
    except IntegrityError as exc:
        if "findraft_year_ends_comparative_source_check" not in str(exc.orig):
            raise
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The filed-accounts source is not available until "
                "the database revision is applied."
            ),
        ) from exc
    return PriorYearResponse(
        year_end_id=year_end.id,
        prior_year_validated=year_end.prior_year_validated,
        first_financial_period=year_end.first_financial_period,
        comparative_source=year_end.comparative_source,
        lines=[
            PriorYearLineOut(
                canonical_line=line.canonical_line,
                amount=amount_text(line.amount),
            )
            for line in stored
        ],
    )


@router.post(
    "/{year_end_id}/start-next-year",
    response_model=StartNextYearResponse,
)
async def post_start_next_year(
    year_end_id: uuid.UUID,
    body: StartNextYearRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StartNextYearResponse:
    """Create the next period from a final draft. Confirm false writes nothing."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        opened = await start_next_year(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            confirm=body.confirm,
        )
    except PriorYearRejected as exc:
        _raise_prior_year(exc)
    return StartNextYearResponse(
        carries_over=list(opened.carries_over),
        preparer_must=list(opened.preparer_must),
        period_start=opened.period_start,
        period_end=opened.period_end,
        source_draft_id=opened.source_draft_id,
        year_end_id=opened.year_end_id,
        draft_id=opened.draft_id,
    )


def _carried_response(record: object) -> CarriedForwardResponse:
    from app.services.carried_forward import CarriedForward

    if record is None:
        return CarriedForwardResponse(
            version=None, items=[], not_carried=list(NOT_CARRIED)
        )
    if not isinstance(record, CarriedForward):
        raise HTTPException(status_code=422, detail="The carried-forward record is unreadable.")
    return CarriedForwardResponse(
        version=record.version,
        items=[
            CarriedForwardItemOut(
                key=item.key,
                kind=item.kind,
                section=item.section,
                label=item.label,
                narrative=item.narrative,
                state=item.state,
                wording_notice=(
                    LAST_YEAR_WORDING
                    if item.narrative and item.state == "unconfirmed"
                    else None
                ),
                confirmed_by_user_id=item.confirmed_by_user_id,
                confirmed_at=item.confirmed_at,
            )
            for item in record.items
        ],
        not_carried=list(NOT_CARRIED),
    )


@router.get(
    "/{year_end_id}/carried-forward",
    response_model=CarriedForwardResponse,
)
async def get_carried_forward(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CarriedForwardResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        record = await read_carried_forward(year_end)
    except CarriedForwardRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return _carried_response(record)


@router.post(
    "/{year_end_id}/carried-forward/confirm",
    response_model=CarriedForwardResponse,
)
async def post_carried_forward_confirm(
    year_end_id: uuid.UUID,
    body: CarriedForwardConfirmRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CarriedForwardResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        record = await confirm_carried_item(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            key=body.key,
        )
    except CarriedForwardRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return _carried_response(record)


@router.post(
    "/{year_end_id}/first-financial-period",
    response_model=YearEndResponse,
)
async def first_financial_period(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> YearEnd:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    try:
        return await mark_first_financial_period(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
        )
    except PriorYearRejected as exc:
        _raise_prior_year(exc)


@router.post(
    "/{year_end_id}/first-financial-period/undo",
    response_model=YearEndResponse,
)
async def undo_first_financial_period_route(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> YearEnd:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        return await undo_first_financial_period(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
        )
    except PriorYearRejected as exc:
        _raise_prior_year(exc)


@router.get(
    "/{year_end_id}/reconciliation-gate",
    response_model=ReconciliationGateResponse,
)
async def get_reconciliation_gate(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReconciliationGateResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    return ReconciliationGateResponse.model_validate(reconciliation_gate(year_end))


async def _owned_tb_version(
    session: AsyncSession,
    *,
    year_end: YearEnd,
    version_id: uuid.UUID,
    org_id: uuid.UUID,
) -> TrialBalanceVersion:
    version = await session.get(TrialBalanceVersion, version_id)
    if (
        version is None
        or version.org_id != org_id
        or version.year_end_id != year_end.id
    ):
        raise HTTPException(status_code=404, detail="Trial balance version not found")
    return version


def _report_response(report: ReconciliationReport) -> ReconciliationResponse:
    return ReconciliationResponse(
        blocked=report.blocked,
        build_error=report.build_error,
        checks=[
            ReconciliationCheckOut(
                code=item.code,
                severity=item.severity,
                passed=item.passed,
                message=item.message,
            )
            for item in report.checks
        ],
        net_assets=None
        if report.net_assets is None
        else amount_text(report.net_assets),
        profit=None if report.profit is None else amount_text(report.profit),
    )


@router.post(
    "/{year_end_id}/trial-balance-versions/{version_id}/mappings",
    response_model=MappingConfirmResponse,
)
async def confirm_trial_balance_mappings(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    body: MappingConfirmRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> MappingConfirmResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    try:
        stored = await confirm_mappings(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            version=version,
            lines=[(line.nominal_code, line.canonical_line) for line in body.lines],
        )
    except ReconciliationRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return MappingConfirmResponse(
        tb_version_id=version.id,
        lines=[
            MappingLineOut(
                nominal_code=row.nominal_code, canonical_line=row.canonical_line
            )
            for row in stored
        ],
    )


@router.get(
    "/{year_end_id}/trial-balance-versions/{version_id}/reconciliation",
    response_model=ReconciliationResponse,
)
async def get_reconciliation(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ReconciliationResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    try:
        report = await reconcile_version(
            session, org_id=auth.org_id, year_end=year_end, version=version
        )
    except ReconciliationRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return _report_response(report)


def _pence(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise HTTPException(status_code=400, detail="amount is not a number") from exc
    places = amount.as_tuple().exponent
    if isinstance(places, int) and places < -2:
        raise HTTPException(status_code=400, detail="amount must be in pence")
    return amount


def _draft_error(exc: DraftRejected) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _finalise_error_message(exc: Exception) -> str:
    """The database sentence, when Postgres raised one. Otherwise a plain line."""
    if isinstance(exc, DBAPIError):
        orig = getattr(exc, "orig", None)
        text_value = "" if orig is None else str(orig).split("\n", 1)[0].strip()
        if text_value and len(text_value) <= 300:
            return text_value
    return "Something went wrong."


def _unexpected_finalise_error(exc: Exception) -> HTTPException:
    reference = str(uuid.uuid4())
    logger.exception("draft_finalise_failed", request_id=reference)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail={
            "message": _finalise_error_message(exc),
            "request_id": reference,
        },
    )


def _dashboard_response(board: Dashboard) -> DashboardResponse:
    return DashboardResponse.model_validate(_dashboard_dict(board))


async def _load_statements(
    *,
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: AuthContext,
    session: AsyncSession,
) -> StatutoryStatements:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_incorporation(
        session, org_id=auth.org_id, year_end=year_end, final=False
    )
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    try:
        return await statements_for_version(
            session, org_id=auth.org_id, year_end=year_end, version=version
        )
    except ReconciliationRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get(
    "/{year_end_id}/trial-balance-versions/{version_id}/statements",
    response_model=StatementResponse,
)
async def get_statements(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> StatementResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_incorporation(
        session, org_id=auth.org_id, year_end=year_end, final=False
    )
    frozen = await _frozen_for_version(
        year_end_id=year_end_id,
        version_id=version_id,
        auth=auth,
        session=session,
    )
    if frozen is not None:
        year_end = await _owned_year_end(
            session, year_end_id=year_end_id, org_id=auth.org_id
        )
        await _refuse_incorporation(
            session, org_id=auth.org_id, year_end=year_end, final=True
        )
        statement = frozen.get("statement")
        if not isinstance(statement, dict):
            raise HTTPException(status_code=500, detail="FINAL snapshot is missing")
        return StatementResponse.model_validate(statement)
    document = await _load_statements(
        year_end_id=year_end_id,
        version_id=version_id,
        auth=auth,
        session=session,
    )
    return statement_response(document)


@router.get(
    "/{year_end_id}/trial-balance-versions/{version_id}/statements.pdf",
)
async def get_statement_pdf(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_incorporation(
        session, org_id=auth.org_id, year_end=year_end, final=False
    )
    frozen = await _frozen_for_version(
        year_end_id=year_end_id,
        version_id=version_id,
        auth=auth,
        session=session,
    )
    if frozen is not None:
        year_end = await _owned_year_end(
            session, year_end_id=year_end_id, org_id=auth.org_id
        )
        await _refuse_incorporation(
            session, org_id=auth.org_id, year_end=year_end, final=True
        )
        html = frozen.get("html")
        if not isinstance(html, str) or not html:
            raise HTTPException(
                status_code=400,
                detail="Statutory statements are not renderable",
            )
        filename = "statutory-statements-final.pdf"
    else:
        document = await _load_statements(
            year_end_id=year_end_id,
            version_id=version_id,
            auth=auth,
            session=session,
        )
        if not document.renderable or document.html is None:
            raise HTTPException(
                status_code=400,
                detail="Statutory statements are not renderable",
            )
        year_end = await _owned_year_end(
            session, year_end_id=year_end_id, org_id=auth.org_id
        )
        company = await _company_for_year_end(
            session, year_end=year_end, org_id=auth.org_id
        )
        draft = await latest_draft(
            session, org_id=auth.org_id, tb_version_id=version_id
        )
        flags = (
            None
            if draft is None
            else await disclosure_flags(session, org_id=auth.org_id, draft_id=draft.id)
        )
        from app.services.narrative import open_draft_pdf_html

        html = await open_draft_pdf_html(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            company=company,
            document=document,
            disclosure_flags=flags,
        )
        filename = "statutory-statements-draft.pdf"
    pdf = write_statement_pdf(html)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@router.get(
    "/{year_end_id}/trial-balance-versions/{version_id}/statements/evidence",
    response_model=EvidenceResponse,
)
async def get_statement_evidence(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> EvidenceResponse:
    frozen = await _frozen_for_version(
        year_end_id=year_end_id,
        version_id=version_id,
        auth=auth,
        session=session,
    )
    if frozen is not None:
        evidence = frozen.get("evidence")
        if not isinstance(evidence, dict):
            raise HTTPException(status_code=500, detail="FINAL snapshot is missing")
        return EvidenceResponse.model_validate(evidence)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    try:
        graph = await evidence_for_version(
            session, org_id=auth.org_id, year_end=year_end, version=version
        )
    except ReconciliationRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return evidence_response(graph)


async def _frozen_for_version(
    *,
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: AuthContext,
    session: AsyncSession,
) -> dict[str, object] | None:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    return await frozen_snapshot(session, org_id=auth.org_id, tb_version_id=version.id)


def _fa_response(
    version: FixedAssetVersion, lines: list[FixedAssetLine]
) -> FixedAssetVersionResponse:
    total: FixedAssetTotalOut | None = None
    invariant: bool | None = None
    if version.status == "ready" and lines:
        grid = build_fa_grid(
            {
                line.asset_class: {
                    "opening_cost": line.opening_cost,
                    "additions": line.additions,
                    "disposals": line.disposals,
                    "disposals_dep": line.disposals_dep,
                    "opening_dep": line.opening_dep,
                    "charge": line.charge,
                }
                for line in lines
            }
        )
        totals = next(row for row in grid if row.get("class") == "Total")
        holds = grid[-1].get("invariant_holds")
        invariant = holds if isinstance(holds, bool) else None
        total = FixedAssetTotalOut(
            opening_cost=amount_text(totals["opening_cost"]),
            additions=amount_text(totals["additions"]),
            disposals=amount_text(totals["disposals"]),
            disposals_dep=amount_text(totals["disposals_dep"]),
            closing_cost=amount_text(totals["closing_cost"]),
            opening_dep=amount_text(totals["opening_dep"]),
            charge=amount_text(totals["charge"]),
            closing_dep=amount_text(totals["closing_dep"]),
            nbv_close=amount_text(totals["nbv_close"]),
            nbv_open=amount_text(totals["nbv_open"]),
        )
    return FixedAssetVersionResponse(
        id=version.id,
        year_end_id=version.year_end_id,
        version_number=version.version_number,
        source_document_id=version.source_document_id,
        status=version.status,
        error_message=version.error_message,
        lines=[
            FixedAssetLineOut(
                asset_class=line.asset_class,
                opening_cost=amount_text(line.opening_cost),
                additions=amount_text(line.additions),
                disposals=amount_text(line.disposals),
                disposals_dep=amount_text(line.disposals_dep),
                opening_dep=amount_text(line.opening_dep),
                charge=amount_text(line.charge),
            )
            for line in lines
        ],
        total=total,
        invariant_holds=invariant,
    )


async def _fa_lines(
    session: AsyncSession, version_id: uuid.UUID
) -> list[FixedAssetLine]:
    return list(
        (
            await session.scalars(
                select(FixedAssetLine)
                .where(FixedAssetLine.fa_version_id == version_id)
                .order_by(FixedAssetLine.line_no)
            )
        ).all()
    )


@router.post(
    "/{year_end_id}/fixed-asset-versions",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=FixedAssetVersionResponse,
)
async def create_fixed_asset_version(
    year_end_id: uuid.UUID,
    body: FixedAssetVersionCreate,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> FixedAssetVersionResponse:
    key = _idempotency_key(idempotency_key)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_closed_year_end(session, org_id=auth.org_id, year_end=year_end)
    existing = (
        await session.execute(
            select(FixedAssetVersion).where(
                FixedAssetVersion.org_id == auth.org_id,
                FixedAssetVersion.idempotency_key == key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if (
            existing.source_document_id == body.source_document_id
            and existing.year_end_id == year_end.id
        ):
            return _fa_response(existing, await _fa_lines(session, existing.id))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key was already used for a different import",
        )

    document = await session.get(SourceDocument, body.source_document_id)
    if (
        document is None
        or document.org_id != auth.org_id
        or document.company_id != year_end.company_id
    ):
        raise HTTPException(status_code=404, detail="Source document not found")
    if document.detected_type not in {"xlsx", "csv"}:
        raise HTTPException(
            status_code=400,
            detail="Fixed asset import accepts xlsx or csv files",
        )

    await session.execute(
        text("SELECT id FROM findraft_year_ends WHERE id = :id FOR UPDATE"),
        {"id": str(year_end.id)},
    )
    current = (
        await session.execute(
            select(func.max(FixedAssetVersion.version_number)).where(
                FixedAssetVersion.year_end_id == year_end.id
            )
        )
    ).scalar_one_or_none()
    version = FixedAssetVersion(
        org_id=year_end.org_id,
        company_id=year_end.company_id,
        year_end_id=year_end.id,
        version_number=(current or 0) + 1,
        source_document_id=document.id,
        status="pending",
        idempotency_key=key,
        created_by_user_id=auth.user_id,
    )
    session.add(version)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key was already used for a different import",
        ) from exc
    return _fa_response(version, [])


@router.get(
    "/{year_end_id}/fixed-asset-versions/{version_id}",
    response_model=FixedAssetVersionResponse,
)
async def get_fixed_asset_version(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> FixedAssetVersionResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await session.get(FixedAssetVersion, version_id)
    if (
        version is None
        or version.year_end_id != year_end.id
        or version.org_id != auth.org_id
    ):
        raise HTTPException(status_code=404, detail="Fixed asset version not found")
    return _fa_response(version, await _fa_lines(session, version.id))


def _size_response(year_end: YearEnd) -> SizeEligibilityResponse:
    if (
        year_end.size_checked_at is None
        or year_end.size_eligible is None
        or year_end.size_current_met is None
        or year_end.size_message is None
    ):
        raise HTTPException(
            status_code=404, detail="Size eligibility has not been checked"
        )
    return SizeEligibilityResponse(
        year_end_id=year_end.id,
        eligible=year_end.size_eligible,
        current_conditions_met=year_end.size_current_met,
        preceding_conditions_met=year_end.size_preceding_met,
        message=year_end.size_message,
        size_current_turnover=size_amount_text(year_end.size_current_turnover),
        size_current_balance_sheet=size_amount_text(
            year_end.size_current_balance_sheet
        ),
        size_current_employees=year_end.size_current_employees,
        size_preceding_turnover=size_amount_text(year_end.size_preceding_turnover),
        size_preceding_balance_sheet=size_amount_text(
            year_end.size_preceding_balance_sheet
        ),
        size_preceding_employees=year_end.size_preceding_employees,
    )


@router.post(
    "/{year_end_id}/size-eligibility",
    response_model=SizeEligibilityResponse,
)
async def check_size_eligibility(
    year_end_id: uuid.UUID,
    body: SizeEligibilityRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> SizeEligibilityResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    company = await session.get(Company, year_end.company_id)
    if company is None or company.org_id != auth.org_id:
        raise HTTPException(status_code=404, detail="Company not found")
    await _refuse_audit_position_write(session, org_id=auth.org_id, year_end=year_end)
    try:
        manifest = load_manifest(
            pack_dir(year_end.pack_id, year_end.pack_version) / "pack.json"
        )
        current = YearSize(
            turnover=exact_amount(body.current.turnover),
            balance_sheet_total=exact_amount(body.current.balance_sheet_total),
            employees=body.current.employees,
        )
        preceding = (
            None
            if body.preceding is None
            else YearSize(
                turnover=exact_amount(body.preceding.turnover),
                balance_sheet_total=exact_amount(body.preceding.balance_sheet_total),
                employees=body.preceding.employees,
            )
        )
        assessment = assess_size(
            manifest,
            company_currency=company.functional_currency,
            current=current,
            preceding=preceding,
            first_financial_period=year_end.first_financial_period,
        )
        await record_size_assessment(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            assessment=assessment,
            current=current,
            preceding=preceding,
        )
    except SizeEligibilityRejected as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    except (ValueError, FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _size_response(year_end)


@router.get(
    "/{year_end_id}/size-eligibility",
    response_model=SizeEligibilityResponse,
)
async def get_size_eligibility(
    year_end_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> SizeEligibilityResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    snapshot = await latest_final_snapshot(
        session, org_id=auth.org_id, year_end=year_end
    )
    if snapshot is not None:
        stored = size_from_workspace(
            display_workspace(snapshot), year_end_id=year_end.id
        )
        if stored is None:
            raise HTTPException(
                status_code=404,
                detail="Size eligibility has not been checked",
            )
        return stored
    return _size_response(year_end)


@router.post(
    "/{year_end_id}/audit-exemption",
    response_model=AuditExemptionResponse,
)
async def post_audit_exemption(
    year_end_id: uuid.UUID,
    body: AuditExemptionRequest,
    auth: Annotated[AuthContext, Depends(require_client_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AuditExemptionResponse:
    """Owner or admin records claimed, not claimed, or clears the position."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_audit_position_write(session, org_id=auth.org_id, year_end=year_end)
    await record_audit_exemption(
        session,
        org_id=auth.org_id,
        user_id=auth.user_id,
        year_end=year_end,
        claimed=body.claimed,
    )
    return AuditExemptionResponse(
        year_end_id=year_end.id,
        claimed=year_end.audit_exemption_claimed,
        claimed_by_user_id=year_end.audit_exemption_claimed_by_user_id,
        claimed_at=year_end.audit_exemption_claimed_at,
    )


@router.post(
    "/{year_end_id}/audit-exemption-conditions",
    response_model=AuditExemptionConditionsResponse,
)
async def post_audit_exemption_conditions(
    year_end_id: uuid.UUID,
    body: AuditExemptionConditionsRequest,
    auth: Annotated[AuthContext, Depends(require_client_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AuditExemptionConditionsResponse:
    """Owner or admin records the three directors' confirmations, or clears them."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_audit_position_write(session, org_id=auth.org_id, year_end=year_end)
    try:
        await record_audit_exemption_conditions(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            not_excluded=body.not_excluded,
            no_member_notice=body.no_member_notice,
            returns_not_late=body.returns_not_late,
        )
    except CompanyDetailsRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return AuditExemptionConditionsResponse(
        year_end_id=year_end.id,
        not_excluded=year_end.audit_exemption_not_excluded,
        no_member_notice=year_end.audit_exemption_no_member_notice,
        returns_not_late=year_end.audit_exemption_returns_not_late,
        conditions_by_user_id=year_end.audit_exemption_conditions_by_user_id,
        conditions_at=year_end.audit_exemption_conditions_at,
    )


@router.get(
    "/{year_end_id}/drafts/{draft_id}/dashboard",
    response_model=DashboardResponse,
)
async def get_draft_dashboard(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DashboardResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        board = await dashboard_for_draft(
            session, org_id=auth.org_id, year_end=year_end, draft_id=draft_id
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return _dashboard_response(board)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/adjustments",
    response_model=AdjustmentPostResponse,
)
async def post_draft_adjustment(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: AdjustmentPostRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> AdjustmentPostResponse:
    key = _idempotency_key(idempotency_key)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        posted = await post_adjustment(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
            narration=body.narration,
            lines=[
                PostedLine(
                    nominal_code=line.nominal_code,
                    account_name=line.account_name,
                    canonical_line=line.canonical_line,
                    debit=_pence(line.debit),
                    credit=_pence(line.credit),
                )
                for line in body.lines
            ],
            idempotency_key=key,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return AdjustmentPostResponse.model_validate(posted)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/disclosures",
    response_model=DisclosureAnswerResponse,
)
async def post_draft_disclosure(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: DisclosureAnswerRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DisclosureAnswerResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        saved = await set_disclosure_answer(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
            flag_name=body.flag_name,
            answer=body.answer,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return DisclosureAnswerResponse.model_validate(saved)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/disclosures/mark-remaining-no",
    response_model=MarkRemainingNoResponse,
)
async def post_mark_remaining_disclosures_no(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: MarkRemainingNoRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> MarkRemainingNoResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        saved = await mark_remaining_disclosures_no(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
            confirm=body.confirm,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return MarkRemainingNoResponse.model_validate(saved)


@router.get(
    "/{year_end_id}/drafts/{draft_id}/notes",
    response_model=NoteLibraryResponse,
)
async def get_draft_notes(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_reader)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> NoteLibraryResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        listed = await notes_for_draft(
            session, org_id=auth.org_id, year_end=year_end, draft_id=draft_id
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return NoteLibraryResponse.model_validate(listed)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/notes/library",
    response_model=NoteLibraryMutationResponse,
)
async def post_draft_note_library(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: NoteLibraryRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> NoteLibraryMutationResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        saved = await set_note_block(
            session,
            org_id=auth.org_id,
            user_id=auth.user_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
            block_id=body.block_id,
            action=body.action,
            amount=body.amount,
            name=body.name,
            particular=body.particular,
            splits=(
                None
                if body.splits is None
                else [item.model_dump() for item in body.splits]
            ),
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return NoteLibraryMutationResponse.model_validate(saved)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/lock",
    response_model=DraftStatusResponse,
)
async def post_draft_lock(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: DraftMutationRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DraftStatusResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        locked = await lock_draft(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return DraftStatusResponse.model_validate(locked)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/recompute",
    response_model=DashboardResponse,
)
async def post_draft_recompute(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: DraftMutationRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> DashboardResponse:
    key = _idempotency_key(idempotency_key)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        board = await recompute_draft(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
            idempotency_key=key,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return _dashboard_response(board)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/finalise",
    response_model=FinaliseResponse,
)
async def post_draft_finalise(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: FinaliseRequest,
    auth: Annotated[AuthContext, Depends(require_client_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> FinaliseResponse:
    key = _idempotency_key(idempotency_key)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        carried = await read_carried_forward(year_end)
    except CarriedForwardRejected as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    if carried is not None:
        from app.services.carried_forward import unconfirmed_message

        blocked = unconfirmed_message(carried)
        if blocked is not None:
            raise HTTPException(status_code=409, detail=blocked)
    await _refuse_incorporation(
        session, org_id=auth.org_id, year_end=year_end, final=True
    )
    try:
        stored = await finalise_draft(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
            user_id=auth.user_id,
            idempotency_key=key,
            reviewed_carried_disclosures=body.reviewed_carried_disclosures,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    except Exception as exc:
        raise _unexpected_finalise_error(exc) from exc
    return FinaliseResponse.model_validate(stored)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/supersede",
    response_model=NewDraftVersionResponse,
)
async def post_supersede_final(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: SupersedeFinalRequest,
    auth: Annotated[AuthContext, Depends(require_client_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> NewDraftVersionResponse:
    """Owner or admin opens a correction. The FINAL row is not updated."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        created = await supersede_final(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
            user_id=auth.user_id,
            reason=body.reason,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return NewDraftVersionResponse.model_validate(created)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/new-version",
    response_model=NewDraftVersionResponse,
)
async def post_draft_new_version(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: DraftMutationRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> NewDraftVersionResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        created = await new_version_from_locked(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return NewDraftVersionResponse.model_validate(created)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/acknowledge-mappings",
    response_model=DraftStatusResponse,
)
async def post_acknowledge_mappings(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: DraftMutationRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DraftStatusResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        stored = await acknowledge_mappings(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return DraftStatusResponse.model_validate(stored)


@router.post(
    "/{year_end_id}/drafts/{draft_id}/new-report",
    response_model=NewDraftVersionResponse,
)
async def post_new_report(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: DraftMutationRequest,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> NewDraftVersionResponse:
    """Start an empty statutory report and freeze the previous adopted draft."""
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    try:
        created = await start_new_report(
            session,
            org_id=auth.org_id,
            year_end=year_end,
            draft_id=draft_id,
            row_version=body.row_version,
        )
    except DraftRejected as exc:
        raise _draft_error(exc) from exc
    return NewDraftVersionResponse.model_validate(created)


def _job_response(job: RenderJob) -> RenderJobResponse:
    return RenderJobResponse.model_validate(
        {
            "job_id": job.id,
            "status": job.status,
            "error_message": job.error_message,
        }
    )


async def _docx_watermark(
    *,
    year_end: YearEnd,
    version: TrialBalanceVersion,
    auth: AuthContext,
    session: AsyncSession,
) -> tuple[bool, str]:
    frozen = await frozen_snapshot(
        session, org_id=auth.org_id, tb_version_id=version.id
    )
    if frozen is not None:
        statement = frozen.get("statement")
        if not isinstance(statement, dict):
            raise HTTPException(status_code=500, detail="FINAL snapshot is missing")
        parsed = StatementResponse.model_validate(statement)
        return parsed.renderable, "FINAL"
    try:
        document = await statements_for_version(
            session, org_id=auth.org_id, year_end=year_end, version=version
        )
    except ReconciliationRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return document.renderable, document.watermark


async def _owned_draft(
    session: AsyncSession,
    *,
    year_end: YearEnd,
    draft_id: uuid.UUID,
    org_id: uuid.UUID,
) -> DraftVersion:
    draft = await session.get(DraftVersion, draft_id)
    if (
        draft is None
        or draft.org_id != org_id
        or draft.year_end_id != year_end.id
        or draft.company_id != year_end.company_id
    ):
        raise HTTPException(status_code=404, detail="Draft not found")
    return draft


async def _draft_docx_watermark(
    session: AsyncSession,
    *,
    year_end: YearEnd,
    draft: DraftVersion,
    org_id: uuid.UUID,
) -> str:
    if draft.status == "final":
        snapshot = draft.snapshot if isinstance(draft.snapshot, dict) else None
        stored = snapshot.get("composed_docx") if isinstance(snapshot, dict) else None
        if not isinstance(stored, dict) or stored.get("watermark") != "FINAL":
            raise HTTPException(status_code=409, detail="FINAL snapshot is missing")
        return "FINAL"
    try:
        if draft.tb_version_id is None:
            document = await statements_for_adopted(
                session,
                org_id=org_id,
                year_end=year_end,
                watermark="DRAFT",
                use_draft=draft,
            )
        else:
            version = await _owned_tb_version(
                session,
                year_end=year_end,
                version_id=draft.tb_version_id,
                org_id=org_id,
            )
            document = await statements_for_version(
                session,
                org_id=org_id,
                year_end=year_end,
                version=version,
                watermark="DRAFT",
                use_draft=draft,
            )
    except ReconciliationRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if not document.renderable:
        raise HTTPException(
            status_code=400,
            detail="Statutory statements are not renderable",
        )
    return "DRAFT"


@router.post(
    "/{year_end_id}/drafts/{draft_id}/document.docx",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RenderJobResponse,
)
async def post_draft_docx(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    background_tasks: BackgroundTasks,
    storage: Annotated[SourceObjectStorage, Depends(get_source_storage)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> RenderJobResponse:
    """Queue a Word file of the composed draft. DRAFT unless the draft is FINAL."""
    key = _idempotency_key(idempotency_key)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    await _refuse_incorporation(
        session, org_id=auth.org_id, year_end=year_end, final=False
    )
    draft = await _owned_draft(
        session, year_end=year_end, draft_id=draft_id, org_id=auth.org_id
    )
    if draft.status == "final":
        await _refuse_incorporation(
            session, org_id=auth.org_id, year_end=year_end, final=True
        )
    existing = await find_docx_job(session, org_id=auth.org_id, idempotency_key=key)
    if existing is not None:
        if existing.draft_id != draft.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency-Key was already used for a different draft",
            )
        return _job_response(existing)
    watermark = await _draft_docx_watermark(
        session, year_end=year_end, draft=draft, org_id=auth.org_id
    )
    try:
        job = await insert_docx_job(
            session,
            org_id=year_end.org_id,
            company_id=year_end.company_id,
            tb_version_id=draft.tb_version_id,
            draft_id=draft.id,
            idempotency_key=key,
            watermark=watermark,
        )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key was already used for a different draft",
        ) from exc
    await session.commit()
    background_tasks.add_task(run_docx_job, auth.org_id, job.id, storage)
    return _job_response(job)


@router.get(
    "/{year_end_id}/drafts/{draft_id}/render-jobs/{job_id}",
    response_model=RenderJobResponse,
)
async def get_draft_render_job(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    job_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RenderJobResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    draft = await _owned_draft(
        session, year_end=year_end, draft_id=draft_id, org_id=auth.org_id
    )
    job = await job_for_draft(
        session, org_id=auth.org_id, draft_id=draft.id, job_id=job_id
    )
    if job is None:
        raise HTTPException(status_code=404, detail="DOCX job not found")
    return _job_response(job)


@router.get(
    "/{year_end_id}/drafts/{draft_id}/render-jobs/{job_id}/download",
)
async def download_draft_render_job(
    year_end_id: uuid.UUID,
    draft_id: uuid.UUID,
    job_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    storage: Annotated[SourceObjectStorage, Depends(get_source_storage)],
) -> Response:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    draft = await _owned_draft(
        session, year_end=year_end, draft_id=draft_id, org_id=auth.org_id
    )
    job = await job_for_draft(
        session, org_id=auth.org_id, draft_id=draft.id, job_id=job_id
    )
    if job is None:
        raise HTTPException(status_code=404, detail="DOCX job not found")
    if job.status != "ready" or job.storage_key is None:
        raise HTTPException(status_code=409, detail="DOCX is not ready")
    filename = (
        "statutory-statements-final.docx"
        if job.watermark == "FINAL"
        else "statutory-statements-draft.docx"
    )
    body = storage.get(key=job.storage_key)
    return Response(
        content=body,
        media_type=DOCX_MEDIA,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/{year_end_id}/trial-balance-versions/{version_id}/statements.docx",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RenderJobResponse,
)
async def post_statement_docx(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> RenderJobResponse:
    key = _idempotency_key(idempotency_key)
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    existing = await find_docx_job(session, org_id=auth.org_id, idempotency_key=key)
    if existing is not None:
        if existing.tb_version_id != version.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Idempotency-Key was already used for a different "
                    "trial balance version"
                ),
            )
        return _job_response(existing)
    renderable, watermark = await _docx_watermark(
        year_end=year_end, version=version, auth=auth, session=session
    )
    if not renderable:
        raise HTTPException(
            status_code=400,
            detail="Statutory statements are not renderable",
        )
    try:
        job = await insert_docx_job(
            session,
            org_id=year_end.org_id,
            company_id=year_end.company_id,
            tb_version_id=version.id,
            idempotency_key=key,
            watermark=watermark,
        )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Idempotency-Key was already used for a different "
                "trial balance version"
            ),
        ) from exc
    return _job_response(job)


@router.get(
    "/{year_end_id}/trial-balance-versions/{version_id}/render-jobs/{job_id}",
    response_model=RenderJobResponse,
)
async def get_render_job(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    job_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RenderJobResponse:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    job = await job_for_version(
        session,
        org_id=auth.org_id,
        tb_version_id=version.id,
        job_id=job_id,
    )
    if job is None:
        raise HTTPException(status_code=404, detail="DOCX job not found")
    return _job_response(job)


@router.get(
    "/{year_end_id}/trial-balance-versions/{version_id}/render-jobs/{job_id}/download",
)
async def download_render_job(
    year_end_id: uuid.UUID,
    version_id: uuid.UUID,
    job_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_member_work)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    storage: Annotated[SourceObjectStorage, Depends(get_source_storage)],
) -> Response:
    await aset_rls_org_id(session, auth.org_id)
    year_end = await _owned_year_end(
        session, year_end_id=year_end_id, org_id=auth.org_id
    )
    version = await _owned_tb_version(
        session, year_end=year_end, version_id=version_id, org_id=auth.org_id
    )
    job = await job_for_version(
        session,
        org_id=auth.org_id,
        tb_version_id=version.id,
        job_id=job_id,
    )
    if job is None:
        raise HTTPException(status_code=404, detail="DOCX job not found")
    if job.status != "ready" or job.storage_key is None:
        raise HTTPException(status_code=409, detail="DOCX is not ready")
    filename = (
        "statutory-statements-final.docx"
        if job.watermark == "FINAL"
        else "statutory-statements-draft.docx"
    )
    body = storage.get(key=job.storage_key)
    return Response(
        content=body,
        media_type=DOCX_MEDIA,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
