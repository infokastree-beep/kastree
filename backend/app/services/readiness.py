"""Readiness sections for the review dashboard.

The projection uses the same Fix targets as the checks list, plus whether
the required facts for each step are present. It does not change a check,
a figure, or FINAL.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from app.models.company import Company
from app.models.organisation import Organisation
from app.services.company_details import director_names
from app.services.dashboard_groups import CheckFix, present_check, stops_finalise
from app.services.disclosure_groups import DisclosureQuestion
from app.services.directors_report import directors_report_checks
from app.services.reconciliation import ReconciliationCheck
from findraft.models.year_end import YearEnd

ReadinessState = Literal["blocker", "needs input", "complete"]

STEP_ORDER: tuple[tuple[str, str], ...] = (
    ("starting-position", "Starting position"),
    ("company", "Company"),
    ("people", "People"),
    ("cover-and-contents", "Cover and contents"),
    ("directors-report", "Directors' report"),
    ("responsibilities-and-approval", "Responsibilities and approval"),
    ("statements", "Statements"),
    ("policies", "Policies"),
    ("notes", "Notes"),
    ("particulars", "Particulars"),
    ("practice", "Size, exemption, letterhead and compilation"),
    ("checks", "Checks"),
    ("finalise", "Finalise"),
)

_POLICY_FLAGS = frozenset(
    {
        "FORMAT_CHANGE",
        "POLICY_CHANGE",
        "PRIOR_RECLASS",
        "GOING_CONCERN_DEPARTURE",
    }
)
_PEOPLE_CODES = frozenset({"V-CO-001", "V-CO-003"})
_STARTING_CODES = frozenset(
    {"V-GATE-001", "V-CO-037", "V-MAP-001", "V-TB-001", "V-SEC-007"}
)
_STATEMENT_CODES = frozenset(
    {
        "V-BS-001",
        "V-CMP-001",
        "V-CMP-002",
        "V-BANK-001",
        "V-RE-001",
        "V-CO-018",
        "V-REVAL-001",
        "V-REVAL-002",
        "V-REVAL-003",
    }
)
_NOTE_CODES = frozenset(
    {
        "V-NOTE-001",
        "V-NOTE-002",
        "V-NOTE-003",
        "V-FA-001",
        "V-CO-044",
        "V-CO-045",
        "V-CO-046",
        "V-CO-047",
    }
)
_PARTICULAR_CODES = frozenset(
    {"V-CO-034", "V-CO-040", "V-CO-041", "V-CO-042", "V-CO-043"}
)
_PRACTICE_CODES = frozenset(
    {
        "V-CO-020",
        "V-CO-021",
        "V-CO-022",
        "V-CO-023",
        "V-CO-024",
        "V-CO-038",
        "V-CO-039",
    }
)
_COVER_CODES = frozenset({"V-SEC-005", "V-SEC-006"})
_DIRECTORS_CODES = frozenset(
    {
        "V-CO-004",
        "V-CO-029",
        "V-CO-030",
        "V-CO-031",
        "V-CO-032",
        "V-CO-033",
        "V-CO-035",
        "V-CO-036",
    }
)
_APPROVAL_CODES = frozenset({"V-CO-005", "V-CO-006"})

_DEFAULT_FIX: dict[str, CheckFix] = {
    "starting-position": CheckFix("prior-year"),
    "company": CheckFix("company-details"),
    "people": CheckFix("company-details"),
    "cover-and-contents": CheckFix("sections-setup"),
    "directors-report": CheckFix("directors-report"),
    "responsibilities-and-approval": CheckFix("signatories"),
    "statements": CheckFix("sofp"),
    "policies": CheckFix("disclosures"),
    "notes": CheckFix("notes"),
    "particulars": CheckFix("notes", note="share-capital"),
    "practice": CheckFix("review", anchor="audit-exemption-claim"),
    "checks": CheckFix("review"),
    "finalise": CheckFix("review"),
}


@dataclass(frozen=True)
class ReadinessSection:
    id: str
    label: str
    state: ReadinessState
    blocker_codes: tuple[str, ...]
    fix: CheckFix


@dataclass(frozen=True)
class ReadinessFacts:
    """Required-fact presence for an open draft. FINAL infers this from checks."""

    starting_position: bool
    company: bool
    people: bool
    directors_report: bool
    responsibilities_and_approval: bool
    statements: bool
    policies: bool
    notes: bool
    particulars: bool
    practice: bool


def _blank(value: object) -> bool:
    return value is None or str(value).strip() == ""


def section_for_code(
    code: str,
    *,
    unanswered: Sequence[str] = (),
) -> str | None:
    """Map one check onto a readiness step. Checks and finalise are aggregates."""
    if code in _STARTING_CODES:
        return "starting-position"
    if code in _PEOPLE_CODES:
        return "people"
    if code in _DIRECTORS_CODES:
        return "directors-report"
    if code in _APPROVAL_CODES:
        return "responsibilities-and-approval"
    if code in _STATEMENT_CODES:
        return "statements"
    if code in _NOTE_CODES:
        return "notes"
    if code in _PARTICULAR_CODES:
        return "particulars"
    if code in _PRACTICE_CODES:
        return "practice"
    if code in _COVER_CODES:
        return "cover-and-contents"
    if code == "V-DISC-001":
        if any(flag in _POLICY_FLAGS for flag in unanswered):
            return "policies"
        return "notes"
    if code == "V-CO-019":
        return "policies"
    shown = present_check(code)
    if shown.fix.section == "company-details":
        return "company"
    if shown.fix.section == "directors-report":
        return "directors-report"
    if shown.fix.section == "signatories":
        return "responsibilities-and-approval"
    if shown.fix.section in {"sofp", "income", "sub-lines"}:
        return "statements"
    if shown.fix.section == "disclosures":
        return "policies"
    if shown.fix.section == "notes":
        if shown.fix.note in {
            "related-parties",
            "directors-remuneration",
            "loans-and-credit",
            "guarantees",
            "subsequent-events",
            "share-capital",
        }:
            return "particulars"
        return "notes"
    if shown.fix.section in {"settings", "compilation"}:
        return "practice"
    if shown.fix.section == "prior-year":
        return "starting-position"
    if shown.fix.section in {"sections-setup", "report-setup"}:
        return "cover-and-contents"
    if shown.fix.section == "review" and shown.fix.anchor == "statutory-first-period-gate":
        return "starting-position"
    if shown.fix.section == "review":
        return "practice"
    return "statements"


def _share_classes_present(company: Company) -> bool:
    rows = company.share_classes
    if not isinstance(rows, list):
        return False
    for row in rows:
        if isinstance(row, dict) and not _blank(row.get("class_name")):
            return True
    return False


def _other_matters_present(year_end: YearEnd) -> bool:
    if year_end.research_development_relevant is None:
        return False
    if year_end.research_development_relevant and _blank(
        year_end.research_development_detail
    ):
        return False
    if year_end.political_donations_relevant is None:
        return False
    if year_end.political_donations_relevant and _blank(
        year_end.political_donations_detail
    ):
        return False
    return year_end.accounting_period_change_filed is not None


def facts_for_draft(
    *,
    company: Company | None,
    year_end: YearEnd,
    organisation: Organisation | None,
    questions: Sequence[DisclosureQuestion],
    renderable: bool,
    flags: Mapping[str, bool] | None,
) -> ReadinessFacts:
    """Required facts for an open draft. A missing company leaves those facts empty."""
    adopted = year_end.adopted_trial_balance_id is not None
    period = year_end.period_end is not None and not _blank(year_end.pack_id)
    comparatives = bool(year_end.prior_year_validated or year_end.first_financial_period)
    starting = adopted and period and comparatives
    if company is None or company.is_deleted:
        return ReadinessFacts(
            starting_position=starting,
            company=False,
            people=False,
            directors_report=False,
            responsibilities_and_approval=False,
            statements=renderable,
            policies=not any(
                question.group == "Accounting policies"
                and question.answer == "unanswered"
                for question in questions
            ),
            notes=not any(question.answer == "unanswered" for question in questions),
            particulars=False,
            practice=False,
        )
    company_ok = (
        not _blank(company.name)
        and not _blank(company.registered_office)
        and not _blank(company.company_number)
        and not _blank(company.legal_form)
        and not _blank(company.country_of_incorporation)
    )
    people_ok = bool(director_names(company.directors)) and not _blank(company.secretary)
    report_checks = directors_report_checks(
        company,
        year_end,
        own_shares_held=None if flags is None else flags.get("OWN_SHARES_HELD"),
        subsequent_events_yes=None if flags is None else flags.get("SUBSEQUENT_EVENTS"),
    )
    report_ok = (
        not _blank(company.principal_activity)
        and all(item.passed for item in report_checks if item.code != "V-CO-034")
        and _other_matters_present(year_end)
    )
    approval_ok = year_end.approval_date is not None and bool(year_end.signing_directors)
    policies_ok = not any(
        question.group == "Accounting policies" and question.answer == "unanswered"
        for question in questions
    )
    notes_ok = not any(question.answer == "unanswered" for question in questions)
    particulars_ok = _share_classes_present(company)
    letterhead_ok = organisation is not None and not any(
        _blank(value)
        for value in (
            organisation.name,
            organisation.letterhead_address,
            organisation.letterhead_contact,
        )
    )
    compilation_ok = year_end.compilation_date is not None and not _blank(
        year_end.compilation_signatory
    )
    size_ok = (
        year_end.size_current_turnover is not None
        and year_end.size_current_balance_sheet is not None
    )
    practice_ok = (
        letterhead_ok
        and compilation_ok
        and size_ok
        and year_end.audit_exemption_claimed is not None
    )
    return ReadinessFacts(
        starting_position=starting,
        company=company_ok,
        people=people_ok,
        directors_report=report_ok,
        responsibilities_and_approval=approval_ok,
        statements=renderable,
        policies=policies_ok,
        notes=notes_ok,
        particulars=particulars_ok,
        practice=practice_ok,
    )


def _fact_present(facts: ReadinessFacts | None, section_id: str) -> bool:
    if facts is None:
        return True
    return {
        "starting-position": facts.starting_position,
        "company": facts.company,
        "people": facts.people,
        "directors-report": facts.directors_report,
        "responsibilities-and-approval": facts.responsibilities_and_approval,
        "statements": facts.statements,
        "policies": facts.policies,
        "notes": facts.notes,
        "particulars": facts.particulars,
        "practice": facts.practice,
    }.get(section_id, True)


def _codes_for(
    checks: Sequence[ReconciliationCheck],
    section_id: str,
    unanswered: Sequence[str],
) -> tuple[ReconciliationCheck, ...]:
    matched: list[ReconciliationCheck] = []
    for item in checks:
        mapped = section_for_code(item.code, unanswered=unanswered)
        if item.code == "V-DISC-001" and not item.passed:
            policy_open = any(flag in _POLICY_FLAGS for flag in unanswered)
            note_open = any(flag not in _POLICY_FLAGS for flag in unanswered)
            if section_id == "policies" and (policy_open or not unanswered):
                matched.append(item)
                continue
            if section_id == "notes" and (note_open or not unanswered):
                matched.append(item)
                continue
        if mapped == section_id:
            matched.append(item)
    return tuple(matched)


def _fix_for(
    section_id: str,
    mapped: Sequence[ReconciliationCheck],
) -> CheckFix:
    for item in mapped:
        if not item.passed:
            return present_check(item.code).fix
    return _DEFAULT_FIX[section_id]


def _state_for(
    *,
    blockers: Sequence[str],
    failed: bool,
    fact_present: bool,
) -> ReadinessState:
    if blockers:
        return "blocker"
    if failed or not fact_present:
        return "needs input"
    return "complete"


def project_readiness(
    *,
    checks: Sequence[ReconciliationCheck],
    unanswered: Sequence[str],
    status: str,
    can_finalise: bool,
    facts: ReadinessFacts | None,
) -> tuple[ReadinessSection, ...]:
    """Thirteen sections in step order. Notices alone never make a blocker."""
    built: list[ReadinessSection] = []
    by_id: dict[str, ReadinessSection] = {}
    for section_id, label in STEP_ORDER:
        if section_id in {"cover-and-contents", "checks", "finalise"}:
            continue
        mapped = _codes_for(checks, section_id, unanswered)
        blockers = tuple(item.code for item in mapped if stops_finalise(item))
        failed = any(not item.passed for item in mapped)
        state = _state_for(
            blockers=blockers,
            failed=failed,
            fact_present=_fact_present(facts, section_id),
        )
        row = ReadinessSection(
            id=section_id,
            label=label,
            state=state,
            blocker_codes=blockers,
            fix=_fix_for(section_id, mapped),
        )
        built.append(row)
        by_id[section_id] = row

    company = by_id["company"]
    people = by_id["people"]
    cover_mapped = _codes_for(checks, "cover-and-contents", unanswered)
    cover_blockers = tuple(
        dict.fromkeys(
            (
                *company.blocker_codes,
                *people.blocker_codes,
                *(item.code for item in cover_mapped if stops_finalise(item)),
            )
        )
    )
    if company.state == "blocker" or people.state == "blocker" or cover_blockers:
        cover_state: ReadinessState = "blocker"
    elif (
        company.state != "complete"
        or people.state != "complete"
        or any(not item.passed for item in cover_mapped)
    ):
        cover_state = "needs input"
    else:
        cover_state = "complete"
    cover = ReadinessSection(
        id="cover-and-contents",
        label="Cover and contents",
        state=cover_state,
        blocker_codes=cover_blockers,
        fix=_fix_for("cover-and-contents", cover_mapped)
        if any(not item.passed for item in cover_mapped)
        else (
            company.fix
            if company.state != "complete"
            else people.fix
            if people.state != "complete"
            else _DEFAULT_FIX["cover-and-contents"]
        ),
    )

    open_blockers = tuple(item.code for item in checks if stops_finalise(item))
    any_failed = any(not item.passed for item in checks)
    if open_blockers:
        checks_state: ReadinessState = "blocker"
    elif any_failed:
        checks_state = "needs input"
    else:
        checks_state = "complete"
    checks_row = ReadinessSection(
        id="checks",
        label="Checks",
        state=checks_state,
        blocker_codes=open_blockers,
        fix=(
            present_check(open_blockers[0]).fix
            if open_blockers
            else _DEFAULT_FIX["checks"]
        ),
    )

    if status == "final":
        finalise_state: ReadinessState = "complete"
        finalise_blockers: tuple[str, ...] = ()
    elif can_finalise:
        finalise_state = "needs input"
        finalise_blockers = ()
    else:
        finalise_state = "blocker"
        finalise_blockers = open_blockers
    finalise = ReadinessSection(
        id="finalise",
        label="Finalise",
        state=finalise_state,
        blocker_codes=finalise_blockers,
        fix=_DEFAULT_FIX["finalise"],
    )

    ordered: list[ReadinessSection] = []
    lookup = {row.id: row for row in built}
    lookup["cover-and-contents"] = cover
    lookup["checks"] = checks_row
    lookup["finalise"] = finalise
    for section_id, _label in STEP_ORDER:
        ordered.append(lookup[section_id])
    return tuple(ordered)


def readiness_payload(sections: Sequence[ReadinessSection]) -> list[dict[str, object]]:
    return [
        {
            "id": row.id,
            "label": row.label,
            "state": row.state,
            "blocker_codes": list(row.blocker_codes),
            "fix": {
                "section": row.fix.section,
                "note": row.fix.note,
                "anchor": row.fix.anchor,
            },
        }
        for row in sections
    ]
