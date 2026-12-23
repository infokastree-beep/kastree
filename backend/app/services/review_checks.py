"""On-request review checks for the document view.

The checks recompute footing, agreement, and missing disclosures. They do not
change a stored check, an amount, or a FINAL, locked, or frozen draft.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import aset_rls_org_id
from app.models.audit_log import AuditLog
from app.models.company import Company
from app.models.tb_version import TrialBalanceVersion
from app.models.user import User
from app.services.audit import append_audit_log
from app.services.dashboard_groups import present_check, stops_finalise
from app.services.directors_report import (
    directors_report_checks,
    directors_report_paragraphs,
    dividend_note_paragraphs,
)
from app.services.disclosure_groups import DisclosureQuestion, present_disclosure_questions
from app.services.draft_inputs import disclosure_flags
from app.services.draft_workflow import _revaluation_answer_checks, closed_draft_message
from app.services.reconciliation import ReconciliationCheck
from app.services.statutory_pages import _dividend_line
from app.services.statutory_statements import (
    FixedAssetRow,
    NoteLine,
    RoundingFlag,
    StatementNote,
    StatementRow,
    StatutoryStatements,
    statements_for_adopted,
    statements_for_version,
)
from findraft.models.draft_version import DraftVersion
from findraft.models.year_end import YearEnd

TOLERANCE = Decimal("0.01")
RUN_ACTION = "review_checks_run"
WORDING_BANNER = "This wording is reviewer-to-confirm. It is not a reviewer sign-off."
CANNOT_CHECK = "This sentence cannot be checked in code."

_INCOME_FEET: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Gross profit", ("Turnover", "Cost of sales")),
    (
        "Operating profit",
        (
            "Gross profit",
            "Distribution costs",
            "Administrative expenses (including depreciation)",
            "Other operating income",
        ),
    ),
    (
        "Profit before tax",
        ("Operating profit", "Interest receivable", "Interest payable"),
    ),
    ("Profit for the financial year", ("Profit before tax", "Tax on profit")),
)

_SOFP_FEET: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Total current assets",
        (
            "Stocks",
            "Trade debtors",
            "Other debtors",
            "Cash at bank and in hand",
        ),
    ),
    (
        "Net current assets",
        (
            "Total current assets",
            "Creditors: amounts falling due within one year",
        ),
    ),
    (
        "Total assets less current liabilities",
        (
            "Intangible assets",
            "Tangible assets",
            "Fixed asset investments",
            "Right-of-use assets",
            "Net current assets",
        ),
    ),
    (
        "Net assets",
        (
            "Total assets less current liabilities",
            "Lease liabilities",
            "Creditors: amounts falling due after more than one year",
            "Provisions for liabilities",
            "Deferred tax liability",
        ),
    ),
    (
        "Total equity",
        (
            "Called up share capital",
            "Share premium account",
            "Revaluation reserve",
            "Profit and loss account",
        ),
    ),
)

_OTHER_DEBTOR_LINES = (
    "OTHER_DEBTORS",
    "PREPAYMENTS",
    "VAT_ASSET",
    "PAYE_ASSET",
    "ACCRUED_INCOME",
    "DEFERRED_TAX_ASSET",
)

_ARITHMETIC_CODES = ("V-TB-001", "V-BS-001", "V-RE-001", "V-FA-001")
_AGREEMENT_PREFIXES = ("V-CMP-",)

_REPORT_FACTS: tuple[tuple[str, str], ...] = (
    ("V-CO-029", "accounting_records_location"),
    ("V-CO-030", "interim_dividend"),
    ("V-CO-031", "recommended_dividend"),
    ("V-CO-032", "share_interests"),
    ("V-CO-033", "own_shares_particulars"),
    ("V-CO-034", "subsequent_events_particulars"),
    ("V-CO-035", "research_development"),
    ("V-CO-036", "political_donations"),
)


@dataclass(frozen=True)
class ReviewWorking:
    label: str
    amount: Decimal


@dataclass(frozen=True)
class ReviewFix:
    section: str
    note: str | None = None
    anchor: str | None = None


@dataclass(frozen=True)
class ReviewResult:
    id: str
    group: str
    status: str
    title: str
    detail: str
    working: tuple[ReviewWorking, ...] = ()
    sum: Decimal | None = None
    difference: Decimal | None = None
    how_to: str | None = None
    example: str | None = None
    wording_status: str | None = None
    fix: ReviewFix | None = None


@dataclass(frozen=True)
class ReviewRun:
    ran_by: str | None
    ran_at: datetime | None


@dataclass(frozen=True)
class ReviewReport:
    last_run: ReviewRun
    results: tuple[ReviewResult, ...]


@lru_cache(maxsize=1)
def review_guidance() -> dict[str, object]:
    path = Path(__file__).resolve().parents[1] / "content" / "review_guidance.json"
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("review guidance is malformed")
    return loaded


def _amount(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("review amount is malformed") from exc
    raise ValueError("review amount is missing")


def _rows_by_label(rows: tuple[StatementRow, ...]) -> dict[str, StatementRow]:
    return {row.label: row for row in rows}


def _foot(
    *,
    result_id: str,
    title: str,
    total_label: str,
    parts: tuple[str, ...],
    rows: dict[str, StatementRow],
    fix: ReviewFix,
) -> ReviewResult | None:
    total = rows.get(total_label)
    if total is None:
        return None
    present = [rows[label] for label in parts if label in rows]
    if not present:
        return None
    summed = sum((row.current for row in present), Decimal("0"))
    difference = total.current - summed
    if abs(difference) <= TOLERANCE:
        return ReviewResult(
            id=result_id,
            group="arithmetic",
            status="pass",
            title=title,
            detail=f"{total_label} foots.",
            fix=fix,
        )
    return ReviewResult(
        id=result_id,
        group="arithmetic",
        status="blocker",
        title=title,
        detail=f"{total_label} does not foot.",
        working=tuple(ReviewWorking(row.label, row.current) for row in present)
        + (ReviewWorking(total_label, total.current),),
        sum=summed,
        difference=difference,
        fix=fix,
    )


def foot_income(rows: tuple[StatementRow, ...]) -> tuple[ReviewResult, ...]:
    by_label = _rows_by_label(rows)
    found: list[ReviewResult] = []
    for total, parts in _INCOME_FEET:
        result = _foot(
            result_id=f"foot-income-{total}",
            title=f"Income statement: {total}",
            total_label=total,
            parts=parts,
            rows=by_label,
            fix=ReviewFix("income"),
        )
        if result is not None:
            found.append(result)
    return tuple(found)


def foot_sofp(rows: tuple[StatementRow, ...]) -> tuple[ReviewResult, ...]:
    by_label = _rows_by_label(rows)
    found: list[ReviewResult] = []
    for total, parts in _SOFP_FEET:
        result = _foot(
            result_id=f"foot-sofp-{total}",
            title=f"Statement of financial position: {total}",
            total_label=total,
            parts=parts,
            rows=by_label,
            fix=ReviewFix("sofp"),
        )
        if result is not None:
            found.append(result)
    net_assets = by_label.get("Net assets")
    equity = by_label.get("Total equity")
    if net_assets is not None and equity is not None:
        difference = net_assets.current - equity.current
        if abs(difference) <= TOLERANCE:
            found.append(
                ReviewResult(
                    id="foot-sofp-equity",
                    group="arithmetic",
                    status="pass",
                    title="Statement of financial position: net assets and equity",
                    detail="Net assets agree to total equity.",
                    fix=ReviewFix("sofp"),
                )
            )
        else:
            found.append(
                ReviewResult(
                    id="foot-sofp-equity",
                    group="arithmetic",
                    status="blocker",
                    title="Statement of financial position: net assets and equity",
                    detail="Net assets do not agree to total equity.",
                    working=(
                        ReviewWorking("Net assets", net_assets.current),
                        ReviewWorking("Total equity", equity.current),
                    ),
                    sum=equity.current,
                    difference=difference,
                    fix=ReviewFix("sofp"),
                )
            )
    return tuple(found)


def _fa_foot(rows: tuple[FixedAssetRow, ...]) -> tuple[ReviewResult, ...]:
    found: list[ReviewResult] = []
    classes = [row for row in rows if row.asset_class != "Total"]
    total = next((row for row in rows if row.asset_class == "Total"), None)
    for row in rows:
        closing = row.opening_cost + row.additions - row.disposals
        dep = row.opening_dep + row.charge - row.disposals_dep
        nbv = row.closing_cost - row.closing_dep
        broken = (
            abs(row.closing_cost - closing) > TOLERANCE
            or abs(row.closing_dep - dep) > TOLERANCE
            or abs(row.nbv_close - nbv) > TOLERANCE
        )
        if broken:
            found.append(
                ReviewResult(
                    id=f"foot-fa-{row.asset_class}",
                    group="arithmetic",
                    status="blocker",
                    title=f"Fixed assets: {row.asset_class}",
                    detail="The fixed-asset row does not foot.",
                    working=(
                        ReviewWorking("Opening cost", row.opening_cost),
                        ReviewWorking("Additions", row.additions),
                        ReviewWorking("Disposals", row.disposals),
                        ReviewWorking("Closing cost", row.closing_cost),
                        ReviewWorking("Opening depreciation", row.opening_dep),
                        ReviewWorking("Charge", row.charge),
                        ReviewWorking("Disposals depreciation", row.disposals_dep),
                        ReviewWorking("Closing depreciation", row.closing_dep),
                        ReviewWorking("Net book value", row.nbv_close),
                    ),
                    sum=closing,
                    difference=row.closing_cost - closing,
                    fix=ReviewFix("notes", note="N2_FA"),
                )
            )
        else:
            found.append(
                ReviewResult(
                    id=f"foot-fa-{row.asset_class}",
                    group="arithmetic",
                    status="pass",
                    title=f"Fixed assets: {row.asset_class}",
                    detail="The fixed-asset row foots.",
                    fix=ReviewFix("notes", note="N2_FA"),
                )
            )
    if total is not None and classes:
        summed = sum((row.nbv_close for row in classes), Decimal("0"))
        difference = total.nbv_close - summed
        if abs(difference) <= TOLERANCE:
            found.append(
                ReviewResult(
                    id="foot-fa-total",
                    group="arithmetic",
                    status="pass",
                    title="Fixed assets: total",
                    detail="The fixed-asset total foots.",
                    fix=ReviewFix("notes", note="N2_FA"),
                )
            )
        else:
            found.append(
                ReviewResult(
                    id="foot-fa-total",
                    group="arithmetic",
                    status="blocker",
                    title="Fixed assets: total",
                    detail="The fixed-asset total does not foot.",
                    working=tuple(
                        ReviewWorking(row.asset_class, row.nbv_close) for row in classes
                    )
                    + (ReviewWorking("Total", total.nbv_close),),
                    sum=summed,
                    difference=difference,
                    fix=ReviewFix("notes", note="N2_FA"),
                )
            )
    return tuple(found)


def _check_result(
    check: ReconciliationCheck,
    *,
    group: str,
    index: int,
) -> ReviewResult:
    if check.passed:
        status = "pass"
    elif stops_finalise(check):
        status = "blocker"
    else:
        status = "notice"
    fix = present_check(check.code).fix
    return ReviewResult(
        id=f"{check.code}-{index}",
        group=group,
        status=status,
        title=check.code,
        detail=check.message,
        fix=ReviewFix(fix.section, fix.note, fix.anchor),
    )


def arithmetic_results(
    *,
    income: tuple[StatementRow, ...],
    sofp: tuple[StatementRow, ...],
    notes: tuple[StatementNote, ...],
    checks: tuple[ReconciliationCheck, ...],
    rounding_flags: tuple[RoundingFlag, ...],
    renderable: bool,
) -> tuple[ReviewResult, ...]:
    found: list[ReviewResult] = []
    if not renderable:
        found.append(
            ReviewResult(
                id="arithmetic-withheld",
                group="arithmetic",
                status="blocker",
                title="Statement figures",
                detail="The statement figures are withheld, so the totals cannot be footed.",
                fix=ReviewFix("sofp"),
            )
        )
    else:
        found.extend(foot_income(income))
        found.extend(foot_sofp(sofp))
        for note in notes:
            if note.fa_rows:
                found.extend(_fa_foot(note.fa_rows))
    for index, check in enumerate(checks):
        if check.code in _ARITHMETIC_CODES:
            found.append(_check_result(check, group="arithmetic", index=index))
    for flag in rounding_flags:
        found.append(
            ReviewResult(
                id=f"rounding-{flag.statement_line_id}",
                group="arithmetic",
                status="notice" if flag.flagged else "pass",
                title=f"Rounding: {flag.statement_line_id}",
                detail=(
                    "The rounded lines do not agree to the rounded total."
                    if flag.flagged
                    else "The rounded lines agree to the rounded total."
                ),
                difference=flag.gap,
                fix=ReviewFix("notes"),
            )
        )
    return tuple(found)


def _note_lines(notes: tuple[StatementNote, ...], code: str) -> dict[str, NoteLine]:
    note = next((item for item in notes if item.code == code), None)
    if note is None:
        return {}
    return {line.line: line for line in note.lines}


def _agree(
    *,
    result_id: str,
    title: str,
    note_amount: Decimal,
    face_amount: Decimal,
    fix: ReviewFix,
) -> ReviewResult:
    difference = note_amount - face_amount
    if abs(difference) <= TOLERANCE:
        return ReviewResult(
            id=result_id,
            group="agreement",
            status="pass",
            title=title,
            detail="The note amount agrees to the statement face.",
            fix=fix,
        )
    return ReviewResult(
        id=result_id,
        group="agreement",
        status="blocker",
        title=title,
        detail="The note amount does not agree to the statement face.",
        working=(
            ReviewWorking("Note", note_amount),
            ReviewWorking("Face", face_amount),
        ),
        sum=note_amount,
        difference=difference,
        fix=fix,
    )


def _page_text(pages: tuple[tuple[str, tuple[str, ...]], ...], heading: str) -> str | None:
    for title, paragraphs in pages:
        if title == heading:
            return "\n".join(paragraphs)
    return None


def agreement_results(
    *,
    sofp: tuple[StatementRow, ...],
    notes: tuple[StatementNote, ...],
    checks: tuple[ReconciliationCheck, ...],
    pages: tuple[tuple[str, tuple[str, ...]], ...],
    expected_report: tuple[str, ...],
    note_bodies: tuple[str, ...],
    expected_dividend_note: tuple[str, ...] | None,
    interim: Decimal | None,
    recommended: Decimal | None,
    face_dividends: Decimal | None,
    revaluation_answer: bool | None,
    renderable: bool,
) -> tuple[ReviewResult, ...]:
    found: list[ReviewResult] = []
    face = _rows_by_label(sofp)
    if not renderable:
        found.append(
            ReviewResult(
                id="agreement-withheld",
                group="agreement",
                status="blocker",
                title="Statement figures",
                detail=(
                    "The statement figures are withheld, so note amounts "
                    "cannot be agreed to the face."
                ),
                fix=ReviewFix("notes"),
            )
        )
    else:
        debtors = _note_lines(notes, "N3_DEBTORS")
        trade = debtors.get("TRADE_DEBTORS")
        trade_face = face.get("Trade debtors")
        if trade is not None and trade_face is not None:
            found.append(
                _agree(
                    result_id="agree-trade-debtors",
                    title="Trade debtors",
                    note_amount=trade.current,
                    face_amount=trade_face.current,
                    fix=ReviewFix("notes", note="N3_DEBTORS"),
                )
            )
        other_face = face.get("Other debtors")
        if other_face is not None and debtors:
            other_sum = sum(
                (
                    debtors[name].current
                    for name in _OTHER_DEBTOR_LINES
                    if name in debtors
                ),
                Decimal("0"),
            )
            found.append(
                _agree(
                    result_id="agree-other-debtors",
                    title="Other debtors",
                    note_amount=other_sum,
                    face_amount=other_face.current,
                    fix=ReviewFix("notes", note="N3_DEBTORS"),
                )
            )
        creditors = _note_lines(notes, "N4_CREDITORS")
        creditor_face = face.get("Creditors: amounts falling due within one year")
        if creditors and creditor_face is not None:
            creditor_sum = sum(
                (line.current for line in creditors.values()), Decimal("0")
            )
            found.append(
                _agree(
                    result_id="agree-creditors",
                    title="Creditors due within one year",
                    note_amount=creditor_sum,
                    face_amount=abs(creditor_face.current),
                    fix=ReviewFix("notes", note="N4_CREDITORS"),
                )
            )
        fa = next((note for note in notes if note.code == "N2_FA"), None)
        tangible = face.get("Tangible assets")
        if fa is not None and tangible is not None:
            total = next((row for row in fa.fa_rows if row.asset_class == "Total"), None)
            if total is not None:
                found.append(
                    _agree(
                        result_id="agree-tangible",
                        title="Tangible assets",
                        note_amount=total.nbv_close,
                        face_amount=tangible.current,
                        fix=ReviewFix("notes", note="N2_FA"),
                    )
                )
    for index, check in enumerate(checks):
        if check.code.startswith(_AGREEMENT_PREFIXES) or check.code == "V-REVAL-003":
            found.append(_check_result(check, group="agreement", index=index))
    report = _page_text(pages, "Directors' report")
    dividend_sentences = [
        sentence for sentence in expected_report if "dividend" in sentence.casefold()
    ]
    if report is None or not dividend_sentences:
        found.append(
            ReviewResult(
                id="agree-dividend-narrative",
                group="agreement",
                status="notice",
                title="Dividend narrative",
                detail=CANNOT_CHECK,
                fix=ReviewFix("directors-report", note="accounting-records"),
            )
        )
    else:
        missing = [sentence for sentence in dividend_sentences if sentence not in report]
        found.append(
            ReviewResult(
                id="agree-dividend-narrative",
                group="agreement",
                status="pass" if not missing else "blocker",
                title="Dividend narrative",
                detail=(
                    "The dividend narrative agrees to the recorded facts."
                    if not missing
                    else "The dividend narrative does not agree to the recorded facts."
                ),
                fix=ReviewFix("directors-report", note="accounting-records"),
            )
        )
    if expected_dividend_note is None:
        found.append(
            ReviewResult(
                id="agree-dividend-note",
                group="agreement",
                status="notice",
                title="Dividend note",
                detail=(
                    "The interim or recommended dividend is not recorded, so the "
                    "dividend note cannot be agreed to the recorded facts."
                ),
                fix=ReviewFix("notes"),
            )
        )
    else:
        joined = "\n".join(note_bodies)
        missing_note = [
            sentence for sentence in expected_dividend_note if sentence not in joined
        ]
        found.append(
            ReviewResult(
                id="agree-dividend-note",
                group="agreement",
                status="pass" if not missing_note else "blocker",
                title="Dividend note",
                detail=(
                    "The dividend note agrees to the recorded facts."
                    if not missing_note
                    else "The dividend note does not agree to the recorded facts."
                ),
                fix=ReviewFix("notes"),
            )
        )
    pack_sentence = None if report is None else _dividend_line(face_dividends)
    if face_dividends is None or report is None or pack_sentence is None:
        found.append(
            ReviewResult(
                id="agree-dividend-face",
                group="agreement",
                status="notice",
                title="Dividend and the statement face",
                detail=(
                    "The income statement does not present a separate dividend line, "
                    "and the face dividend amount is not stored on this statement. "
                    + CANNOT_CHECK
                ),
                fix=ReviewFix("income"),
            )
        )
    elif pack_sentence not in report:
        found.append(
            ReviewResult(
                id="agree-dividend-face",
                group="agreement",
                status="blocker",
                title="Dividend and the statement face",
                detail="The dividend sentence does not agree to the face dividend.",
                fix=ReviewFix("directors-report"),
            )
        )
    elif interim is None or recommended is None:
        found.append(
            ReviewResult(
                id="agree-dividend-face",
                group="agreement",
                status="notice",
                title="Dividend and the statement face",
                detail=(
                    "The face dividend sentence is present. The recorded interim "
                    "and recommended dividends are incomplete, so those facts "
                    "cannot be agreed to the face. " + CANNOT_CHECK
                ),
                fix=ReviewFix("directors-report", note="accounting-records"),
            )
        )
    else:
        facts_paid = abs(interim) > TOLERANCE or abs(recommended) > TOLERANCE
        face_paid = abs(face_dividends) > TOLERANCE
        if facts_paid == face_paid:
            found.append(
                ReviewResult(
                    id="agree-dividend-face",
                    group="agreement",
                    status="pass",
                    title="Dividend and the statement face",
                    detail="The dividend narrative agrees to the recorded facts and the face.",
                    fix=ReviewFix("directors-report", note="accounting-records"),
                )
            )
        else:
            found.append(
                ReviewResult(
                    id="agree-dividend-face",
                    group="agreement",
                    status="blocker",
                    title="Dividend and the statement face",
                    detail=(
                        "The recorded dividend facts do not agree to whether the "
                        "face records a dividend."
                    ),
                    fix=ReviewFix("directors-report", note="accounting-records"),
                )
            )
    reserve = face.get("Revaluation reserve")
    on_face = reserve is not None and reserve.current != 0
    if revaluation_answer is None:
        found.append(
            ReviewResult(
                id="agree-reserve-narrative",
                group="agreement",
                status="notice",
                title="Revaluation reserve narrative",
                detail=(
                    "The revaluation reserve answer is not recorded. "
                    + CANNOT_CHECK
                ),
                fix=ReviewFix("disclosures"),
            )
        )
    elif revaluation_answer is on_face:
        found.append(
            ReviewResult(
                id="agree-reserve-narrative",
                group="agreement",
                status="pass",
                title="Revaluation reserve narrative",
                detail="The revaluation reserve answer agrees to the face.",
                fix=ReviewFix("sofp"),
            )
        )
    else:
        found.append(
            ReviewResult(
                id="agree-reserve-narrative",
                group="agreement",
                status="blocker",
                title="Revaluation reserve narrative",
                detail="The revaluation reserve answer does not agree to the face.",
                fix=ReviewFix("disclosures"),
            )
        )
    reserve_sentences = [
        body
        for body in note_bodies
        if "revaluation" in body.casefold()
    ]
    if reserve_sentences:
        found.append(
            ReviewResult(
                id="agree-reserve-sentence",
                group="agreement",
                status="notice",
                title="Revaluation reserve sentence",
                detail=CANNOT_CHECK,
                fix=ReviewFix("notes", note="N2_FA"),
            )
        )
    return tuple(found)


def _guidance_entry(bucket: str, key: str) -> tuple[str, str, str]:
    guidance = review_guidance()
    status = guidance.get("wording_status")
    group = guidance.get(bucket)
    if not isinstance(status, str) or not isinstance(group, dict):
        raise ValueError("review guidance is malformed")
    entry = group.get(key)
    if not isinstance(entry, dict):
        raise ValueError(f"review guidance missing for {key}")
    how_to = entry.get("how_to")
    example = entry.get("example")
    if not isinstance(how_to, str) or not isinstance(example, str):
        raise ValueError("review guidance entry is malformed")
    if any(char.isdigit() for char in example):
        raise ValueError("review example contains a digit")
    return how_to, example, status


def disclosure_results(
    *,
    questions: tuple[DisclosureQuestion, ...],
    report_checks: tuple[ReconciliationCheck, ...],
    period_change_filed: bool | None,
) -> tuple[ReviewResult, ...]:
    found: list[ReviewResult] = []
    for question in questions:
        if question.answer != "unanswered":
            found.append(
                ReviewResult(
                    id=f"disclosure-{question.flag_name}",
                    group="disclosures",
                    status="pass",
                    title=question.question,
                    detail="This disclosure question is answered.",
                    fix=ReviewFix("disclosures"),
                )
            )
            continue
        how_to, example, status = _guidance_entry("disclosures", question.flag_name)
        found.append(
            ReviewResult(
                id=f"disclosure-{question.flag_name}",
                group="disclosures",
                status="blocker",
                title=question.question,
                detail="This disclosure question is unanswered.",
                how_to=how_to,
                example=example,
                wording_status=status,
                fix=ReviewFix("disclosures"),
            )
        )
    for check in report_checks:
        fact = next((name for code, name in _REPORT_FACTS if code == check.code), None)
        if check.passed:
            found.append(
                ReviewResult(
                    id=f"report-{check.code}",
                    group="disclosures",
                    status="pass",
                    title=check.message,
                    detail="This directors' report fact is recorded.",
                    fix=ReviewFix("directors-report"),
                )
            )
            continue
        how_to, example, status = _guidance_entry(
            "directors_report", fact or "accounting_records_location"
        )
        fix = present_check(check.code).fix
        found.append(
            ReviewResult(
                id=f"report-{check.code}",
                group="disclosures",
                status="blocker" if stops_finalise(check) else "notice",
                title=check.message,
                detail="This directors' report fact is missing or incomplete.",
                how_to=how_to,
                example=example,
                wording_status=status,
                fix=ReviewFix(fix.section, fix.note, fix.anchor),
            )
        )
    if period_change_filed is None:
        how_to, example, status = _guidance_entry(
            "directors_report", "accounting_period_change_filed"
        )
        found.append(
            ReviewResult(
                id="report-accounting-period-change",
                group="disclosures",
                status="notice",
                title="Accounting period change",
                detail="Whether a change of accounting period was filed is not recorded.",
                how_to=how_to,
                example=example,
                wording_status=status,
                fix=ReviewFix("directors-report", note="other-matters"),
            )
        )
    else:
        found.append(
            ReviewResult(
                id="report-accounting-period-change",
                group="disclosures",
                status="pass",
                title="Accounting period change",
                detail="Whether a change of accounting period was filed is recorded.",
                fix=ReviewFix("directors-report", note="other-matters"),
            )
        )
    return tuple(found)


def _snapshot_rows(raw: object) -> tuple[StatementRow, ...]:
    if not isinstance(raw, list):
        return ()
    rows: list[StatementRow] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        label = item.get("label")
        if not isinstance(label, str):
            continue
        prior_raw = item.get("prior")
        rows.append(
            StatementRow(
                label=label,
                current=_amount(item.get("current")),
                prior=None if prior_raw is None else _amount(prior_raw),
            )
        )
    return tuple(rows)


def _snapshot_notes(raw: object) -> tuple[StatementNote, ...]:
    if not isinstance(raw, list):
        return ()
    notes: list[StatementNote] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("code"), str):
            continue
        lines: list[NoteLine] = []
        raw_lines = item.get("lines")
        if isinstance(raw_lines, list):
            for line in raw_lines:
                if isinstance(line, dict) and isinstance(line.get("line"), str):
                    lines.append(
                        NoteLine(
                            line=line["line"],
                            current=_amount(line.get("current")),
                            prior=_amount(line.get("prior") or "0"),
                        )
                    )
        fa_rows: list[FixedAssetRow] = []
        raw_fa = item.get("fa_rows")
        if isinstance(raw_fa, list):
            for row in raw_fa:
                if isinstance(row, dict) and isinstance(row.get("asset_class"), str):
                    fa_rows.append(
                        FixedAssetRow(
                            asset_class=row["asset_class"],
                            opening_cost=_amount(row.get("opening_cost")),
                            additions=_amount(row.get("additions")),
                            disposals=_amount(row.get("disposals")),
                            disposals_dep=_amount(row.get("disposals_dep")),
                            closing_cost=_amount(row.get("closing_cost")),
                            opening_dep=_amount(row.get("opening_dep")),
                            charge=_amount(row.get("charge")),
                            closing_dep=_amount(row.get("closing_dep")),
                            nbv_close=_amount(row.get("nbv_close")),
                            nbv_open=_amount(row.get("nbv_open")),
                        )
                    )
        title = item.get("title")
        body = item.get("body")
        notes.append(
            StatementNote(
                code=item["code"],
                title=title if isinstance(title, str) else None,
                body=body if isinstance(body, str) else "",
                lines=tuple(lines),
                fa_rows=tuple(fa_rows),
            )
        )
    return tuple(notes)


def _snapshot_checks(raw: object) -> tuple[ReconciliationCheck, ...]:
    if not isinstance(raw, list):
        return ()
    checks: list[ReconciliationCheck] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        checks.append(
            ReconciliationCheck(
                code=str(item.get("code")),
                severity=str(item.get("severity")),
                passed=bool(item.get("passed")),
                message=str(item.get("message")),
            )
        )
    return tuple(checks)


def _snapshot_flags(raw: object) -> tuple[RoundingFlag, ...]:
    if not isinstance(raw, list):
        return ()
    flags: list[RoundingFlag] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(
            item.get("statement_line_id"), str
        ):
            continue
        deeplink = item.get("deeplink")
        flags.append(
            RoundingFlag(
                statement_line_id=item["statement_line_id"],
                flagged=bool(item.get("flagged")),
                gap=_amount(item.get("gap") or "0"),
                deeplink=deeplink if isinstance(deeplink, str) else None,
            )
        )
    return tuple(flags)


def _pages_from_document(
    document: StatutoryStatements,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return tuple((page.heading, page.paragraphs) for page in document.pages)


def _pages_from_snapshot(raw: object) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not isinstance(raw, list):
        return ()
    built: list[tuple[str, tuple[str, ...]]] = []
    for page in raw:
        if isinstance(page, dict) and isinstance(page.get("heading"), str):
            paragraphs = page.get("paragraphs")
            built.append(
                (
                    page["heading"],
                    tuple(item for item in paragraphs if isinstance(item, str))
                    if isinstance(paragraphs, list)
                    else (),
                )
            )
    return tuple(built)


async def _latest_draft(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end_id: uuid.UUID,
) -> DraftVersion | None:
    await aset_rls_org_id(session, org_id)
    return (
        await session.scalars(
            select(DraftVersion)
            .where(
                DraftVersion.org_id == org_id,
                DraftVersion.year_end_id == year_end_id,
            )
            .order_by(DraftVersion.version_number.desc())
            .limit(1)
        )
    ).first()


async def last_review_run(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end_id: uuid.UUID,
) -> ReviewRun:
    await aset_rls_org_id(session, org_id)
    row = (
        await session.execute(
            select(AuditLog, User.email)
            .outerjoin(
                User,
                (User.id == AuditLog.user_id) & (User.org_id == org_id),
            )
            .where(
                AuditLog.org_id == org_id,
                AuditLog.entity_id == year_end_id,
                AuditLog.action == RUN_ACTION,
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.chain_seq.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return ReviewRun(None, None)
    audit, email = row
    return ReviewRun(email, audit.created_at)


def _face_dividends(document: StatutoryStatements) -> Decimal | None:
    for row in document.retained_earnings:
        if "dividend" in row.label.casefold():
            return abs(row.current)
    report = next(
        (page for page in document.pages if page.heading == "Directors' report"),
        None,
    )
    if report is None:
        return None
    text = "\n".join(report.paragraphs)
    if "No dividend has been recorded for the financial year." in text:
        return Decimal("0")
    if "A dividend has been recorded for the financial year." in text:
        return Decimal("1")
    if "[dividend not recorded]" in text:
        return None
    return None


async def run_review_checks(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    year_end: YearEnd,
    company: Company,
    record_run: bool,
) -> ReviewReport:
    """Recompute the review. A closed draft is read and not written."""
    await aset_rls_org_id(session, org_id)
    draft = await _latest_draft(session, org_id=org_id, year_end_id=year_end.id)
    flags = (
        await disclosure_flags(session, org_id=org_id, draft_id=draft.id)
        if draft is not None
        else {}
    )
    questions = present_disclosure_questions(flags)
    report_checks = directors_report_checks(
        company,
        year_end,
        own_shares_held=flags.get("OWN_SHARES_HELD"),
        subsequent_events_yes=flags.get("SUBSEQUENT_EVENTS"),
    )
    currency = company.functional_currency or "GBP"
    expected = tuple(
        directors_report_paragraphs(
            year_end,
            company,
            currency=currency,
            disclosure_flags=flags,
        )
    )
    expected_note = dividend_note_paragraphs(
        year_end.interim_dividend,
        year_end.recommended_dividend,
        currency=currency,
    )
    income: tuple[StatementRow, ...] = ()
    sofp: tuple[StatementRow, ...] = ()
    notes: tuple[StatementNote, ...] = ()
    checks: tuple[ReconciliationCheck, ...] = ()
    rounding: tuple[RoundingFlag, ...] = ()
    pages: tuple[tuple[str, tuple[str, ...]], ...] = ()
    renderable = False
    face_dividends: Decimal | None = None
    if draft is not None and draft.status == "final" and isinstance(draft.snapshot, dict):
        statement = draft.snapshot.get("statement")
        if isinstance(statement, dict):
            income = _snapshot_rows(statement.get("income"))
            sofp = _snapshot_rows(statement.get("sofp"))
            notes = _snapshot_notes(statement.get("notes"))
            checks = _snapshot_checks(statement.get("checks"))
            rounding = _snapshot_flags(statement.get("rounding_flags"))
            renderable = bool(statement.get("renderable"))
            pages = _pages_from_snapshot(statement.get("pages"))
            face_dividends = _face_dividends_from_pages(pages)
    else:
        document = await _live_statements(
            session, org_id=org_id, year_end=year_end, draft=draft
        )
        income = document.income
        sofp = document.sofp
        notes = document.notes
        checks = document.checks
        rounding = document.rounding_flags
        pages = _pages_from_document(document)
        renderable = document.renderable
        face_dividends = _face_dividends(document)
    if not any(check.code == "V-REVAL-003" for check in checks):
        checks = checks + _revaluation_answer_checks(flags, sofp)
    results = (
        arithmetic_results(
            income=income,
            sofp=sofp,
            notes=notes,
            checks=checks,
            rounding_flags=rounding,
            renderable=renderable,
        )
        + agreement_results(
            sofp=sofp,
            notes=notes,
            checks=checks,
            pages=pages,
            expected_report=expected,
            note_bodies=tuple(note.body for note in notes),
            expected_dividend_note=expected_note,
            interim=year_end.interim_dividend,
            recommended=year_end.recommended_dividend,
            face_dividends=face_dividends,
            revaluation_answer=flags.get("REVALUATION_RESERVE"),
            renderable=renderable,
        )
        + disclosure_results(
            questions=questions,
            report_checks=report_checks,
            period_change_filed=year_end.accounting_period_change_filed,
        )
    )
    closed = None if draft is None else closed_draft_message(draft)
    if record_run and closed is None and draft is not None:
        await append_audit_log(
            session,
            org_id=org_id,
            user_id=user_id,
            action=RUN_ACTION,
            entity_type="year_end",
            entity_id=year_end.id,
            new_value={"draft_id": str(draft.id)},
        )
        await session.commit()
        await aset_rls_org_id(session, org_id)
    last = await last_review_run(session, org_id=org_id, year_end_id=year_end.id)
    return ReviewReport(last_run=last, results=results)


def _face_dividends_from_pages(
    pages: tuple[tuple[str, tuple[str, ...]], ...],
) -> Decimal | None:
    report = _page_text(pages, "Directors' report")
    if report is None:
        return None
    if "No dividend has been recorded for the financial year." in report:
        return Decimal("0")
    if "A dividend has been recorded for the financial year." in report:
        return Decimal("1")
    return None


async def _live_statements(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    year_end: YearEnd,
    draft: DraftVersion | None,
) -> StatutoryStatements:
    if draft is not None and draft.tb_version_id is not None:
        version = await session.get(TrialBalanceVersion, draft.tb_version_id)
        if version is None or version.org_id != org_id:
            from app.services.reconciliation import ReconciliationRejected

            raise ReconciliationRejected("Trial balance version is not ready")
        return await statements_for_version(
            session,
            org_id=org_id,
            year_end=year_end,
            version=version,
            use_draft=draft,
        )
    return await statements_for_adopted(
        session,
        org_id=org_id,
        year_end=year_end,
        use_draft=draft,
    )
