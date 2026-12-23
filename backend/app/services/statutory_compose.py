"""Copy a built statutory document for the PDF.

The engine HTML and the JSON amounts stay as the statement builder left
them. This module decides which sections the PDF includes, and how saved
report-setup rounding, face dates, column headers, and statement type are
printed. It does not sum a trial balance.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from pydantic import ValidationError

from app.models.company import Company
from app.models.organisation import Organisation
from app.services.directors_report import directors_report_paragraphs
from app.schemas.report_setup import (
    ColumnHeaders,
    FaceDates,
    ReportSetupWrite,
    pack_section_catalogue,
)
from app.services.reconciliation import ReconciliationCheck
from app.services.report_setup import (
    default_report_setup,
    display_amount,
    starts_new_page,
)
from app.services.statutory_display import (
    _GROUPS,
    _keep,
    _nil,
    as_at_phrase,
    column_headings,
    format_iso_date,
    statement_period_phrase,
)
from app.services.statutory_pages import (
    StatutoryPage,
    audit_exemption_note,
    build_statutory_pages,
)
from app.services.statutory_statements import (
    StatementNote,
    StatementRow,
    StatutoryStatements,
    _SHORT_NOTE_TABLE_ROWS,
    _director_phrase,
    _line_label,
    _signature_view,
    _directors_for_report,
    _signing_phrase,
    _with_note_column,
    note_keep_together,
    render_statutory_html,
)
from findraft.engine.pack import load_manifest, pack_dir
from findraft.engine.rounding import rounding_gap
from findraft.models.year_end import YearEnd

NOT_BUILT_LINE = "[NOT BUILT: this pack does not build this statement]"
NOT_RECORDED = "not recorded"
FIGURES_UNAVAILABLE = "[Statement figures not available]"
FACT_PREVIEW_SECTIONS = frozenset(
    {
        "cover",
        "contents",
        "directors-info",
        "directors-report",
        "directors-responsibilities",
        "compilation",
        "approval",
        "audit-exemption",
    }
)
_LABEL_BLANK = re.compile(r"^(.+): not recorded\.?$")
_SENTENCE_BLANK = re.compile(
    r"^(?:The )?(.+?) (?:has|have) not been recorded\.$"
)
_SIGNATORY_BLANK = "A signatory has not been recorded."
# Printed on the page. The workspace labels this wording source not confirmed.
# It cites no Act section.
DIRECTORS_RESPONSIBILITIES = (
    "The directors are responsible for preparing the company's financial "
    "statements and for being satisfied that they give a true and fair view. "
    "The directors are responsible for keeping adequate accounting records "
    "and for safeguarding the assets of the company and for taking reasonable "
    "steps for the prevention and detection of fraud and other irregularities."
)

_UNBUILT = ("oci", "socie", "trading")
_ENGINE_HEADINGS = {
    "compilation": "Compilation report",
    "directors-report": "Directors' report",
    "approval": "Approval of the financial statements",
    "audit-exemption": "Audit exemption",
}
_NOTES_FOOTER = frozenset({"income", "sofp", "notes"})
_STATEMENTS = frozenset({"income", "sofp", "notes", "income-retained", "cash-flow"})


@dataclass(frozen=True)
class CompanyLetterhead:
    registered_office: str = ""
    business_address: str = ""
    company_number: str = ""
    incorporated_on: date | None = None
    secretary: str = ""
    directors: tuple[dict[str, object], ...] = ()
    advisers: tuple[dict[str, object], ...] = ()


def letterhead_from_company(company: Company) -> CompanyLetterhead:
    directors = company.directors if isinstance(company.directors, list) else []
    advisers = company.advisers if isinstance(company.advisers, list) else []
    return CompanyLetterhead(
        registered_office=company.registered_office or "",
        business_address=company.business_address or "",
        company_number=company.company_number or "",
        incorporated_on=company.incorporated_on,
        secretary=company.secretary or "",
        directors=tuple(item for item in directors if isinstance(item, dict)),
        advisers=tuple(item for item in advisers if isinstance(item, dict)),
    )


def docx_presentation(
    document: StatutoryStatements,
    *,
    report_setup: object | None,
    approval_date: date | None,
    signing_directors: object,
) -> tuple[str, dict[str, object]]:
    """Header and signature the PDF template already prints.

    The Word file reads these beside the same composed sections. A compilation
    draft is ``DRAFT Compilation``. An unsigned final file prints DRAFT and
    the wording banner. The document watermark stays FINAL.
    """
    from app.services.beta import final_page_presentation

    statement_type = "draft"
    if isinstance(report_setup, dict):
        raw = report_setup.get("statement_type")
        if isinstance(raw, str) and raw:
            statement_type = raw
    label = _statement_label(document, statement_type)
    raw_header = f"{document.watermark} {label}" if label else document.watermark
    page_header = final_page_presentation(raw_header).printed_header
    approved = "" if approval_date is None else approval_date.isoformat()
    signature = _signature_view(approved, _signing_phrase(signing_directors))
    return page_header, signature


def docx_presentation_for_year_end(
    document: StatutoryStatements,
    year_end: YearEnd,
) -> tuple[str, dict[str, object]]:
    """Word header and signature for one year end.

    The draft workflow calls this so it does not read presentation settings
    itself. Figures stay on the engine document.
    """
    return docx_presentation(
        document,
        report_setup=year_end.report_setup,
        approval_date=year_end.approval_date,
        signing_directors=year_end.signing_directors,
    )


def compose_year_end_pdf(
    document: StatutoryStatements,
    year_end: YearEnd,
    *,
    company: Company | None = None,
    disclosure_flags: Mapping[str, bool] | None = None,
) -> str:
    """PDF HTML for one year end. A blank report setup still prints the pack pages."""
    html, _sections = compose_year_end_parts(
        document,
        year_end,
        company=company,
        disclosure_flags=disclosure_flags,
    )
    return html


def split_narrative(body: str) -> list[str]:
    """Paragraphs of an edited section. Blank lines separate them."""
    return [part.strip() for part in body.split("\n\n") if part.strip()]


def generated_narrative(
    sections: list[dict[str, object]], section_id: str
) -> str | None:
    """The composed wording for one editable section, or None when it is absent."""
    if section_id.startswith("notes:"):
        code = section_id.removeprefix("notes:")
        for section in sections:
            if section.get("kind") != "notes":
                continue
            notes = section.get("notes")
            if not isinstance(notes, list):
                return None
            for note in notes:
                if isinstance(note, dict) and note.get("code") == code:
                    body = note.get("body")
                    return body if isinstance(body, str) else None
        return None
    for section in sections:
        if section.get("anchor") != section_id:
            continue
        paragraphs = section.get("paragraphs")
        if not isinstance(paragraphs, list):
            return None
        lines = [item for item in paragraphs if isinstance(item, str)]
        return "\n\n".join(lines)
    return None


def apply_narrative_overrides(
    sections: list[dict[str, object]], overrides: Mapping[str, str]
) -> None:
    """Replace narrative paragraphs. Statement rows and amounts stay put."""
    if not overrides:
        return
    for section in sections:
        anchor = section.get("anchor")
        if isinstance(anchor, str) and anchor in overrides:
            section["paragraphs"] = split_narrative(overrides[anchor])
        if section.get("kind") != "notes":
            continue
        notes = section.get("notes")
        if not isinstance(notes, list):
            continue
        for note in notes:
            if not isinstance(note, dict):
                continue
            code = note.get("code")
            if not isinstance(code, str):
                continue
            body = overrides.get(f"notes:{code}")
            if body is None:
                continue
            note["body"] = body
            note["paragraphs"] = split_narrative(body)


def rerender_year_end_html(
    document: StatutoryStatements,
    year_end: YearEnd,
    sections: list[dict[str, object]],
    *,
    company: Company | None,
) -> str:
    """HTML for sections that already include any narrative override."""
    currency = "GBP"
    if company is not None:
        currency = company.functional_currency or "GBP"
    setup_raw = year_end.report_setup
    if setup_raw is None:
        setup = _default_setup(year_end.period_start, year_end.period_end, currency)
    elif not isinstance(setup_raw, dict):
        raise ValueError("report setup is malformed")
    else:
        setup = _validated_setup(setup_raw)
    approved = (
        "" if year_end.approval_date is None else year_end.approval_date.isoformat()
    )
    company_name = document.company_name
    if not company_name and company is not None:
        company_name = company.name
    return render_statutory_html(
        company_name=company_name,
        sections=sections,
        watermark=document.watermark,
        approval_date=approved,
        signing_directors=_signing_phrase(year_end.signing_directors),
        statement_label=_statement_label(document, setup.statement_type),
        composed=True,
    )


def compose_year_end_parts(
    document: StatutoryStatements,
    year_end: YearEnd,
    *,
    company: Company | None = None,
    disclosure_flags: Mapping[str, bool] | None = None,
) -> tuple[str, list[dict[str, object]]]:
    """PDF HTML plus the section dicts. Callers slice one section from the HTML."""
    currency = "GBP"
    letterhead = CompanyLetterhead()
    if company is not None:
        currency = company.functional_currency or "GBP"
        letterhead = letterhead_from_company(company)
    extra = directors_report_paragraphs(
        year_end,
        company,
        currency=currency,
        disclosure_flags=disclosure_flags,
    )
    return compose_pdf_parts(
        document,
        report_setup=year_end.report_setup,
        period_start=year_end.period_start,
        period_end=year_end.period_end,
        first_financial_period=year_end.first_financial_period,
        approval_date=year_end.approval_date,
        signing_directors=year_end.signing_directors,
        currency=currency,
        letterhead=letterhead,
        directors_report_extra=tuple(extra),
    )


def compose_fact_year_end_parts(
    document: StatutoryStatements,
    year_end: YearEnd,
    *,
    company: Company,
    organisation: Organisation | None,
    disclosure_flags: Mapping[str, bool] | None = None,
) -> tuple[str, list[dict[str, object]]]:
    """Fact pages for a draft whose statement figures are withheld.

    Cover, contents, people, the directors' report, responsibilities,
    compilation, and approval come from the recorded facts. Missing facts
    print as marked blanks. Statement amounts are not composed.
    """
    currency = company.functional_currency or "GBP"
    letterhead = letterhead_from_company(company)
    extra = directors_report_paragraphs(
        year_end,
        company,
        currency=currency,
        disclosure_flags=disclosure_flags,
    )
    setup_raw = year_end.report_setup
    if setup_raw is None:
        setup = _default_setup(year_end.period_start, year_end.period_end, currency)
    elif not isinstance(setup_raw, dict):
        raise ValueError("report setup is malformed")
    else:
        setup = _validated_setup(setup_raw)
    start, end, period_note = _face_period(
        setup,
        period_start=year_end.period_start,
        period_end=year_end.period_end,
    )
    pages = _fact_pages(year_end, company, organisation, currency)
    fact_document = StatutoryStatements(
        watermark=document.watermark,
        renderable=False,
        blocked=document.blocked,
        build_error=document.build_error,
        checks=document.checks,
        net_assets=None,
        profit=None,
        compliance_statement=None,
        sofp=(),
        income=(),
        notes=(),
        rounding_flags=(),
        html=None,
        pages=pages,
        company_name=company.name,
    )
    placeholder = _prose(
        anchor="withheld",
        heading="Statement",
        paragraphs=[FIGURES_UNAVAILABLE],
    )
    built = {
        section_id: {**placeholder, "anchor": section_id}
        for section_id in ("income", "sofp", "notes", "cash-flow", "income-retained")
    }
    sections = _composed_sections(
        fact_document,
        saved=setup.sections,
        page_starts=setup.page_starts,
        catalogue=pack_section_catalogue(),
        built=built,
        letterhead=letterhead,
        period_phrase=statement_period_phrase(start, end),
        period_note=period_note,
    )
    _append_directors_report(sections, tuple(extra))
    _mark_fact_blanks(sections)
    approved = "" if year_end.approval_date is None else year_end.approval_date.isoformat()
    html = render_statutory_html(
        company_name=company.name,
        sections=sections,
        watermark=document.watermark,
        approval_date=approved,
        signing_directors=_signing_phrase(year_end.signing_directors),
        statement_label=_statement_label(fact_document, setup.statement_type),
        composed=True,
    )
    return html, sections


def _fact_pages(
    year_end: YearEnd,
    company: Company,
    organisation: Organisation | None,
    currency: str,
) -> tuple[StatutoryPage, ...]:
    directory = pack_dir(year_end.pack_id, year_end.pack_version)
    manifest = json.loads((directory / "pack.json").read_text(encoding="utf-8"))
    claimed = year_end.audit_exemption_claimed
    note = audit_exemption_note(manifest) if claimed is True else ""
    return build_statutory_pages(
        company_name=company.name,
        practice_name="" if organisation is None else organisation.name,
        practice_address=""
        if organisation is None or organisation.letterhead_address is None
        else organisation.letterhead_address,
        practice_contact=""
        if organisation is None or organisation.letterhead_contact is None
        else organisation.letterhead_contact,
        period_end=year_end.period_end.isoformat(),
        period_start=""
        if year_end.period_start is None
        else year_end.period_start.isoformat(),
        directors=_directors_for_report(company.directors),
        secretary=company.secretary or "",
        principal_activity=company.principal_activity or "",
        currency=currency,
        profit=None,
        size_eligible=year_end.size_eligible,
        approval_date=""
        if year_end.approval_date is None
        else year_end.approval_date.isoformat(),
        signing_directors=_signing_phrase(year_end.signing_directors),
        dividends=None,
        audit_exemption_claimed=claimed,
        audit_note=note,
        compilation_date=""
        if year_end.compilation_date is None
        else year_end.compilation_date.isoformat(),
        compilation_signatory=""
        if year_end.compilation_signatory is None
        else year_end.compilation_signatory,
    )


def mark_missing_fact(text: str) -> str:
    """Turn a missing recorded fact into a marked blank."""
    stripped = text.strip()
    labelled = _LABEL_BLANK.match(stripped)
    if labelled is not None:
        return f"[{labelled.group(1)} not recorded]"
    if stripped == _SIGNATORY_BLANK:
        return "[Signatory not recorded]"
    sentence = _SENTENCE_BLANK.match(stripped)
    if sentence is not None:
        phrase = sentence.group(1)
        return f"[{phrase[0].upper()}{phrase[1:]} not recorded]"
    return text


def _mark_fact_blanks(sections: list[dict[str, object]]) -> None:
    for section in sections:
        anchor = section.get("anchor")
        if anchor not in FACT_PREVIEW_SECTIONS:
            continue
        paragraphs = section.get("paragraphs")
        if isinstance(paragraphs, list):
            section["paragraphs"] = [
                mark_missing_fact(item) if isinstance(item, str) else item
                for item in paragraphs
            ]


def compose_pdf_html(
    document: StatutoryStatements,
    *,
    report_setup: object | None,
    period_start: date | None,
    period_end: date,
    first_financial_period: bool,
    approval_date: date | None = None,
    signing_directors: object = None,
    currency: str = "EUR",
    letterhead: CompanyLetterhead | None = None,
    directors_report_extra: tuple[str, ...] = (),
) -> str:
    """Filter and label a copy. ``document`` and its Decimals stay put."""
    html, _sections = compose_pdf_parts(
        document,
        report_setup=report_setup,
        period_start=period_start,
        period_end=period_end,
        first_financial_period=first_financial_period,
        approval_date=approval_date,
        signing_directors=signing_directors,
        currency=currency,
        letterhead=letterhead,
        directors_report_extra=directors_report_extra,
    )
    return html


def compose_pdf_parts(
    document: StatutoryStatements,
    *,
    report_setup: object | None,
    period_start: date | None,
    period_end: date,
    first_financial_period: bool,
    approval_date: date | None = None,
    signing_directors: object = None,
    currency: str = "EUR",
    letterhead: CompanyLetterhead | None = None,
    directors_report_extra: tuple[str, ...] = (),
) -> tuple[str, list[dict[str, object]]]:
    """The PDF HTML and the section dicts that produced it."""
    if document.html is None:
        raise ValueError("Statutory statements are not renderable")
    if report_setup is None:
        setup = _default_setup(period_start, period_end, currency or "EUR")
    elif not isinstance(report_setup, dict):
        raise ValueError("report setup is malformed")
    else:
        setup = _validated_setup(report_setup)
    facts = letterhead or CompanyLetterhead()
    comparative = not first_financial_period
    catalogue = pack_section_catalogue()
    saved = setup.sections
    start, end, period_note = _face_period(
        setup,
        period_start=period_start,
        period_end=period_end,
    )
    income_columns = _columns(
        setup.column_headers.ended_current,
        setup.column_headers.ended_prior,
        comparative=comparative,
        rounding=setup.rounding,
    )
    as_at_columns = _columns(
        setup.column_headers.as_at_current,
        setup.column_headers.as_at_prior,
        comparative=comparative,
        rounding=setup.rounding,
    )
    numbers = _note_numbers(document.notes)
    income_rows = _face_rows(
        document.income,
        comparative=comparative,
        rounding=setup.rounding,
        note_numbers=numbers,
    )
    sofp_rows = _face_rows(
        document.sofp,
        comparative=comparative,
        rounding=setup.rounding,
        note_numbers=numbers,
    )
    retained_rows = _face_rows(
        document.retained_earnings,
        comparative=comparative,
        rounding=setup.rounding,
        note_numbers=numbers,
    )
    built: dict[str, dict[str, object]] = {
        "income": _statement_section(
            anchor="income",
            heading="Income statement",
            period_phrase=statement_period_phrase(start, end),
            period_note=period_note,
            compliance="",
            columns=income_columns,
            rows=income_rows,
        ),
        "sofp": _statement_section(
            anchor="sofp",
            heading="Statement of financial position",
            period_phrase=as_at_phrase(end),
            period_note=period_note,
            compliance=document.compliance_statement or "",
            columns=as_at_columns,
            rows=sofp_rows,
            exemption_statements=document.audit_exemption_statements,
        ),
        "notes": {
            "kind": "notes",
            "anchor": "notes",
            "heading": "Notes",
            "period_phrase": "",
            "columns": as_at_columns,
            "notes": [
                _note_section(note, comparative=comparative, rounding=setup.rounding)
                for note in document.notes
            ],
        },
    }
    cash_columns = _columns(
        setup.column_headers.ended_current,
        setup.column_headers.ended_prior,
        comparative=False,
        rounding=setup.rounding,
    )
    if document.cash_flow:
        cash_note = (
            "This is the first financial period. Opening cash is zero."
            if document.cash_flow_first_period
            else ""
        )
        built["cash-flow"] = _statement_section(
            anchor="cash-flow",
            heading="Cash flow statement",
            period_phrase=statement_period_phrase(start, end),
            period_note=cash_note,
            compliance="",
            columns=cash_columns,
            rows=_face_rows(
                document.cash_flow,
                comparative=False,
                rounding=setup.rounding,
                note_numbers=numbers,
            ),
        )
    else:
        built["cash-flow"] = _prose(
            anchor="cash-flow",
            heading="Cash flow statement",
            paragraphs=[
                "The cash flow statement is withheld. "
                "It does not reconcile to the movement in cash."
            ],
        )
    if retained_rows:
        built["income-retained"] = _statement_section(
            anchor="income-retained",
            heading="Statement of income and retained earnings",
            period_phrase=statement_period_phrase(start, end),
            period_note=period_note,
            compliance="",
            columns=income_columns,
            rows=retained_rows,
        )
    sections = _composed_sections(
        document,
        saved=saved,
        page_starts=setup.page_starts,
        catalogue=catalogue,
        built=built,
        letterhead=facts,
        period_phrase=statement_period_phrase(start, end),
        period_note=period_note,
    )
    _append_directors_report(sections, directors_report_extra)
    approved = "" if approval_date is None else approval_date.isoformat()
    html = render_statutory_html(
        company_name=document.company_name,
        sections=sections,
        watermark=document.watermark,
        approval_date=approved,
        signing_directors=_signing_phrase(signing_directors),
        statement_label=_statement_label(document, setup.statement_type),
        composed=True,
    )
    return html, sections


PREVIEW_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; "
    "script-src 'none'; "
    "style-src 'unsafe-inline'; "
    "img-src 'none'; "
    "font-src 'none'; "
    "connect-src 'none'; "
    "frame-src 'none'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)
_INSERTED_WITH_COMPILATION = frozenset({"approval", "audit-exemption"})


@dataclass(frozen=True)
class PreviewChild:
    id: str
    number: int | None
    label: str
    anchor: str
    note_class: str | None = None
    note_class_label: str | None = None


def extract_section_html(html: str, anchor: str) -> str | None:
    """The one ``data-section`` element, including nested note and signature blocks."""
    marker = f'<section data-section="{anchor}"'
    start = html.find(marker)
    if start < 0:
        return None
    depth = 0
    index = start
    while index < len(html):
        next_open = html.find("<section", index)
        next_close = html.find("</section>", index)
        if next_close < 0:
            return None
        if next_open != -1 and next_open < next_close:
            depth += 1
            index = next_open + len("<section")
            continue
        depth -= 1
        index = next_close + len("</section>")
        if depth == 0:
            return html[start:index]
    return None


def preview_document(full_html: str, section_html: str) -> str:
    """One section inside the PDF head, watermark, and company name."""
    body_at = full_html.find("<body>")
    if body_at < 0:
        raise ValueError("preview document has no body")
    head = full_html[:body_at].replace(
        "<head>",
        "<head>"
        '<meta http-equiv="Content-Security-Policy" content="'
        + PREVIEW_CONTENT_SECURITY_POLICY
        + '">',
        1,
    )
    body = full_html[body_at:]
    h1_end = body.find("</h1>")
    if h1_end < 0:
        raise ValueError("preview document has no company name")
    prefix = body[: h1_end + len("</h1>")]
    return f"{head}{prefix}{section_html}</body></html>"


def children_of(
    sections: Sequence[dict[str, object]], section_id: str
) -> tuple[PreviewChild, ...]:
    """Printed notes, or the pages the composer inserts after the compilation report."""
    index = next(
        (
            position
            for position, section in enumerate(sections)
            if section.get("anchor") == section_id
        ),
        None,
    )
    if index is None:
        return ()
    section = sections[index]
    if section.get("kind") == "notes":
        return _note_children(section)
    if section_id != "compilation":
        return ()
    inserted: list[PreviewChild] = []
    for follower in sections[index + 1 :]:
        anchor = follower.get("anchor")
        heading = follower.get("heading")
        if (
            not isinstance(anchor, str)
            or anchor not in _INSERTED_WITH_COMPILATION
            or not isinstance(heading, str)
        ):
            break
        inserted.append(
            PreviewChild(id=anchor, number=None, label=heading, anchor=anchor)
        )
    return tuple(inserted)


def _note_children(section: dict[str, object]) -> tuple[PreviewChild, ...]:
    from app.services.note_classes import class_label, note_class_for

    notes = section.get("notes")
    if not isinstance(notes, list):
        return ()
    children: list[PreviewChild] = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        code = note.get("code")
        title = note.get("title")
        if not isinstance(code, str) or not isinstance(title, str):
            continue
        number_text, separator, label = title.partition(". ")
        number = int(number_text) if separator and number_text.isdigit() else None
        note_class = note_class_for(code)
        children.append(
            PreviewChild(
                id=code,
                number=number,
                label=label if number is not None else title,
                anchor=f"note-{code}",
                note_class=note_class,
                note_class_label=class_label(note_class),
            )
        )
    return tuple(children)


def unbuilt_section_notices(year_end: YearEnd) -> tuple[ReconciliationCheck, ...]:
    """One workspace notice when a figure section this pack cannot build is on."""
    saved = _saved_flags(year_end.report_setup)
    if saved is None:
        return ()
    catalogue = pack_section_catalogue()
    labels = [
        catalogue[section_id]["label"]
        for section_id in _UNBUILT
        if saved.get(section_id) is True
    ]
    if not labels:
        return ()
    if len(labels) == 1:
        message = (
            f"{labels[0]} is switched on in saved report options. "
            "This pack does not build this statement, so that choice is ignored."
        )
    else:
        message = (
            f"{', '.join(labels)} are switched on in saved report options. "
            "This pack does not build these statements, so those choices are ignored."
        )
    return (
        ReconciliationCheck(
            code="V-SEC-005",
            severity="NOTICE",
            passed=False,
            message=message,
        ),
    )


def pack_display_notices(
    year_end: YearEnd, currency: str
) -> tuple[ReconciliationCheck, ...]:
    """Notices when a default-on section is off, or display settings differ.

    Neither notice blocks finalising. An empty or missing map is the pack default.
    """
    notices: list[ReconciliationCheck] = []
    saved = _saved_flags(year_end.report_setup)
    if saved is not None:
        catalogue = pack_section_catalogue()
        labels = [
            rule["label"]
            for _section_id, rule in catalogue.items()
            if rule["default"] == "on"
            and rule["lock"] == "user"
            and saved.get(_section_id) is False
        ]
        if labels:
            notices.append(
                ReconciliationCheck(
                    code="V-SEC-006",
                    severity="NOTICE",
                    passed=False,
                    message=(
                        f"{len(labels)} sections are switched off: {', '.join(labels)}"
                    ),
                )
            )
    raw = year_end.report_setup
    if not isinstance(raw, dict) or not raw or year_end.period_end is None:
        return tuple(notices)
    try:
        setup = ReportSetupWrite.model_validate(raw)
    except ValidationError:
        return tuple(notices)
    defaults = default_report_setup(year_end, currency or "GBP")
    parts: list[str] = []
    if setup.rounding != defaults.rounding:
        parts.append("rounding")
    if setup.statement_type != defaults.statement_type:
        parts.append("statement type")
    if setup.face_dates != defaults.face_dates:
        parts.append("face dates")
    if setup.column_headers != defaults.column_headers:
        parts.append("column headers")
    if setup.page_starts:
        parts.append("page starts")
    if parts:
        notices.append(
            ReconciliationCheck(
                code="V-SEC-007",
                severity="NOTICE",
                passed=False,
                message=f"Report setup differs from defaults: {', '.join(parts)}",
            )
        )
    return tuple(notices)


def _validated_setup(raw: dict[str, object]) -> ReportSetupWrite:
    """Locked ids stay on even if a stored map says otherwise."""
    data = dict(raw)
    sections = data.get("sections")
    if isinstance(sections, dict):
        catalogue = pack_section_catalogue()
        cleaned: dict[str, bool] = {}
        for key, value in sections.items():
            if not isinstance(key, str) or not isinstance(value, bool):
                raise ValueError("report setup sections are malformed")
            if key in catalogue and catalogue[key]["lock"] == "locked":
                cleaned[key] = True
            else:
                cleaned[key] = value
        data["sections"] = cleaned
    try:
        return ReportSetupWrite.model_validate(data)
    except ValidationError as exc:
        raise ValueError("report setup is malformed") from exc


def _saved_flags(raw: object) -> dict[str, bool] | None:
    if not isinstance(raw, dict):
        return None
    sections = raw.get("sections")
    if not isinstance(sections, dict) or not sections:
        return None
    kept: dict[str, bool] = {}
    for key, value in sections.items():
        if not isinstance(key, str) or not isinstance(value, bool):
            return None
        kept[key] = value
    return kept


def _section_included(
    section_id: str,
    saved: dict[str, bool] | None,
    catalogue: dict[str, dict[str, str]],
) -> bool:
    if section_id in _UNBUILT:
        return False
    rule = catalogue[section_id]
    if rule["lock"] == "locked":
        return True
    if saved is not None and section_id in saved:
        return saved[section_id]
    return rule["default"] == "on"


def _statement_label(document: StatutoryStatements, statement_type: str) -> str:
    """A second label beside DRAFT. It never replaces the draft watermark.

    A finalised document keeps FINAL. Compilation is not an audit or a review.
    """
    if document.watermark == "FINAL":
        return ""
    if statement_type == "compilation":
        return "Compilation"
    return ""


def _face_period(
    setup: ReportSetupWrite,
    *,
    period_start: date | None,
    period_end: date,
) -> tuple[date | None, date | None, str]:
    face_start = setup.face_dates.current_start
    face_end = setup.face_dates.current_end
    start = period_start if face_start is None else face_start
    end = period_end if face_end is None else face_end
    note = ""
    if start != period_start or end != period_end:
        trial = statement_period_phrase(period_start, period_end)
        if trial:
            note = f"Trial balance period: {trial}."
    return start, end, note


def _columns(
    current: str,
    prior: str,
    *,
    comparative: bool,
    rounding: str,
) -> list[str]:
    headings = [_column_label(current, rounding)]
    if comparative:
        headings.append(_column_label(prior, rounding))
    return headings


def _column_label(text: str, rounding: str) -> str:
    if rounding != "thousands":
        return text
    if "in thousands" in text.casefold():
        return text
    return f"{text} in thousands"


def _default_setup(
    period_start: date | None, period_end: date, currency: str
) -> ReportSetupWrite:
    """Year-and-symbol headings, the same shape the engine prints."""
    headings = column_headings(
        period_end=period_end,
        currency_code=currency,
        comparative=True,
    )
    current = headings[0]
    prior = headings[1]
    return ReportSetupWrite(
        rounding="unit",
        statement_type="draft",
        face_dates=FaceDates(current_start=period_start, current_end=period_end),
        column_headers=ColumnHeaders(
            as_at_current=current,
            as_at_prior=prior,
            ended_current=current,
            ended_prior=prior,
        ),
    )


def _engine_pages(document: StatutoryStatements) -> dict[str, StatutoryPage]:
    by_heading = {page.heading: page for page in document.pages}
    found: dict[str, StatutoryPage] = {}
    for section_id, heading in _ENGINE_HEADINGS.items():
        page = by_heading.get(heading)
        if page is not None:
            found[section_id] = page
    return found


def _shown(value: str) -> str:
    parts = [part.strip() for part in value.replace("\r", "\n").split("\n")]
    text = ", ".join(part for part in parts if part)
    return text or NOT_RECORDED


def _directors_line(directors: tuple[dict[str, object], ...]) -> str:
    phrases = [
        phrase for item in directors if (phrase := _director_phrase(item)) is not None
    ]
    return "; ".join(phrases) if phrases else NOT_RECORDED


def _advisers_line(advisers: tuple[dict[str, object], ...]) -> str:
    parts: list[str] = []
    for item in advisers:
        role = item.get("role")
        name = item.get("name")
        if not isinstance(role, str) or not isinstance(name, str):
            continue
        if not role.strip() or not name.strip():
            continue
        parts.append(f"{role.strip()}: {name.strip()}")
    if not parts:
        return f"Advisers: {NOT_RECORDED}."
    return "Advisers: " + "; ".join(parts) + "."


def _cover_paragraphs(
    period_phrase: str, period_note: str, company_number: str
) -> list[str]:
    paragraphs: list[str] = []
    if period_phrase:
        paragraphs.append(period_phrase)
    if period_note:
        paragraphs.append(period_note)
    paragraphs.append(f"Company number: {_shown(company_number)}")
    return paragraphs


def _directors_info_paragraphs(letterhead: CompanyLetterhead) -> list[str]:
    incorporated = (
        NOT_RECORDED
        if letterhead.incorporated_on is None
        else format_iso_date(letterhead.incorporated_on.isoformat())
    )
    return [
        f"Registered office: {_shown(letterhead.registered_office)}",
        f"Business address: {_shown(letterhead.business_address)}",
        f"Company number: {_shown(letterhead.company_number)}",
        f"Date of incorporation: {incorporated}",
        f"Company secretary: {_shown(letterhead.secretary)}",
        f"Directors: {_directors_line(letterhead.directors)}",
        _advisers_line(letterhead.advisers),
    ]


def _prose(
    *,
    anchor: str,
    heading: str,
    paragraphs: list[str],
) -> dict[str, object]:
    return {
        "kind": "prose",
        "anchor": anchor,
        "heading": heading,
        "paragraphs": paragraphs,
    }


def _with_furniture(
    section: dict[str, object],
    *,
    page_break: bool,
    notes_footer: bool,
    cover_page: bool,
) -> dict[str, object]:
    section["page_break"] = page_break
    if notes_footer:
        section["notes_footer"] = True
    if cover_page:
        section["cover_page"] = True
    return section


def _composed_sections(
    document: StatutoryStatements,
    *,
    saved: dict[str, bool] | None,
    page_starts: dict[str, bool] | None,
    catalogue: dict[str, dict[str, str]],
    built: dict[str, dict[str, object]],
    letterhead: CompanyLetterhead,
    period_phrase: str,
    period_note: str,
) -> list[dict[str, object]]:
    """Pack order. Approval and audit exemption stay after the compilation report."""
    engine = _engine_pages(document)
    planned: list[tuple[str, str]] = []
    for section_id, label in _pack_order():
        if section_id == "income-retained" and section_id not in built:
            continue
        included = _section_included(section_id, saved, catalogue)
        if section_id == "compilation":
            if included and section_id in engine:
                planned.append((section_id, label))
            for extra_id, extra_label in (
                ("approval", "Approval of the financial statements"),
                ("audit-exemption", "Audit exemption"),
            ):
                if extra_id in engine:
                    planned.append((extra_id, extra_label))
            continue
        if not included:
            continue
        if section_id in _ENGINE_HEADINGS and section_id not in engine:
            continue
        planned.append((section_id, label))
    contents = [
        {"label": label, "anchor": section_id}
        for section_id, label in planned
        if section_id not in {"cover", "contents"}
    ]
    sections: list[dict[str, object]] = []
    for index, (section_id, label) in enumerate(planned):
        # The first sheet has nothing before it, so a yes default does not
        # insert a leading blank page.
        page_break = index > 0 and starts_new_page(
            section_id, {"page_starts": page_starts}
        )
        notes_footer = section_id in _NOTES_FOOTER
        cover_page = section_id == "cover"
        block: dict[str, object] | None = None
        if section_id == "cover":
            block = _prose(
                anchor="cover",
                heading="Financial statements",
                paragraphs=_cover_paragraphs(
                    period_phrase, period_note, letterhead.company_number
                ),
            )
        elif section_id == "contents":
            block = {
                "kind": "contents",
                "anchor": "contents",
                "heading": "Contents",
                "entries": contents,
            }
        elif section_id == "directors-info":
            block = _prose(
                anchor="directors-info",
                heading=label,
                paragraphs=_directors_info_paragraphs(letterhead),
            )
        elif section_id == "directors-responsibilities":
            block = _prose(
                anchor="directors-responsibilities",
                heading=label,
                paragraphs=[DIRECTORS_RESPONSIBILITIES],
            )
        elif section_id in engine:
            page = engine[section_id]
            block = _prose(
                anchor=section_id,
                heading=page.heading,
                paragraphs=list(page.paragraphs),
            )
        elif section_id in _STATEMENTS:
            block = dict(built[section_id])
        elif section_id in _UNBUILT:
            block = _not_built(section_id, label)
        if block is None:
            continue
        sections.append(
            _with_furniture(
                block,
                page_break=page_break,
                notes_footer=notes_footer,
                cover_page=cover_page,
            )
        )
    return sections


def _append_directors_report(
    sections: list[dict[str, object]], extra: tuple[str, ...]
) -> None:
    """Placeholders and recorded facts. The engine paragraphs stay first."""
    if not extra:
        return
    for section in sections:
        if section.get("anchor") != "directors-report":
            continue
        paragraphs = section.get("paragraphs")
        if isinstance(paragraphs, list):
            paragraphs.extend(extra)
        return


def _not_built(section_id: str, label: str) -> dict[str, object]:
    return {
        "kind": "prose",
        "anchor": section_id,
        "heading": label,
        "paragraphs": [NOT_BUILT_LINE],
    }


def _statement_section(
    *,
    anchor: str,
    heading: str,
    period_phrase: str,
    period_note: str,
    compliance: str,
    columns: list[str],
    rows: list[dict[str, object]],
    exemption_statements: tuple[str, ...] = (),
) -> dict[str, object]:
    section: dict[str, object] = {
        "kind": "statement",
        "anchor": anchor,
        "heading": heading,
        "period_phrase": period_phrase,
        "compliance": compliance,
        "columns": columns,
        "rows": rows,
        "show_notes": any(bool(row.get("note")) for row in rows),
        "exemption_statements": list(exemption_statements),
    }
    if period_note:
        section["period_note"] = period_note
    return section


def _pack_order() -> tuple[tuple[str, str], ...]:
    loaded: object = load_manifest()
    if not isinstance(loaded, dict):
        raise ValueError("pack manifest is malformed")
    raw = loaded.get("sections")
    if not isinstance(raw, list):
        raise ValueError("pack sections are missing")
    ordered: list[tuple[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("pack section is malformed")
        section_id = item.get("id")
        label = item.get("label")
        if not isinstance(section_id, str) or not isinstance(label, str):
            raise ValueError("pack section id is malformed")
        ordered.append((section_id, label))
    return tuple(ordered)


def _note_numbers(notes: tuple[StatementNote, ...]) -> dict[str, int]:
    numbers: dict[str, int] = {}
    for note in notes:
        title = note.title or ""
        head, separator, _rest = title.partition(".")
        if separator and head.strip().isdigit():
            numbers[note.code] = int(head.strip())
    return numbers


def format_display_cell(amount: Decimal, rounding: str) -> str:
    """Comma-grouped display text. ``amount`` is not rounded in place."""
    shown = Decimal(display_amount(amount, rounding))
    text = f"{abs(shown):,}"
    if shown < 0:
        return f"({text})"
    return text


def _row_cells(
    current: Decimal,
    prior: Decimal | None,
    *,
    rounding: str,
    comparative: bool,
) -> list[str]:
    shown = [format_display_cell(current, rounding)]
    if comparative:
        shown.append("" if prior is None else format_display_cell(prior, rounding))
    return shown


def _display_difference(
    children: Sequence[Decimal | None],
    total: Decimal | None,
    rounding: str,
) -> Decimal | None:
    if total is None or any(item is None for item in children):
        return None
    amounts: list[Decimal] = [item for item in children if item is not None]
    unit = Decimal("1000") if rounding == "thousands" else Decimal("1")
    gap = rounding_gap(amounts, total, unit)
    if gap == 0:
        return None
    return -gap


def _face_rows(
    rows: tuple[StatementRow, ...],
    *,
    comparative: bool,
    rounding: str,
    note_numbers: dict[str, int],
) -> list[dict[str, object]]:
    by_label = {row.label: row for row in rows}
    printed: list[dict[str, object]] = []
    for row in rows:
        children = _GROUPS.get(row.label)
        if children is not None and _keep(row, comparative=comparative):
            if all(name in by_label for name in children):
                current_gap = _display_difference(
                    [by_label[name].current for name in children],
                    row.current,
                    rounding,
                )
                prior_gap = (
                    _display_difference(
                        [by_label[name].prior for name in children],
                        row.prior,
                        rounding,
                    )
                    if comparative
                    else None
                )
                if current_gap is not None or prior_gap is not None:
                    printed.append(
                        {
                            "label": "Rounding difference",
                            "amounts": _row_cells(
                                current_gap or Decimal("0"),
                                None if prior_gap is None else prior_gap,
                                rounding=rounding,
                                comparative=comparative,
                            ),
                        }
                    )
        if _keep(row, comparative=comparative):
            printed.append(
                {
                    "label": row.label,
                    "amounts": _row_cells(
                        row.current,
                        row.prior,
                        rounding=rounding,
                        comparative=comparative,
                    ),
                }
            )
    return _with_note_column(printed, note_numbers)


def _note_section(
    note: StatementNote,
    *,
    comparative: bool,
    rounding: str,
) -> dict[str, object]:
    if not comparative:
        visible = [line for line in note.lines if not _nil(line.current)]
    else:
        visible = [
            line for line in note.lines if not (_nil(line.current) and _nil(line.prior))
        ]
    lines: list[dict[str, object]] = [
        {
            "line": line.line,
            "label": _line_label(line.line),
            "amounts": _row_cells(
                line.current,
                line.prior,
                rounding=rounding,
                comparative=comparative,
            ),
        }
        for line in visible
    ]
    if note.lines:
        current_values = [line.current for line in note.lines]
        current_gap = _display_difference(
            current_values,
            sum(current_values, Decimal("0")),
            rounding,
        )
        prior_gap = None
        if comparative:
            prior_values = [line.prior for line in note.lines]
            prior_gap = _display_difference(
                prior_values,
                sum(prior_values, Decimal("0")),
                rounding,
            )
        if current_gap is not None or prior_gap is not None:
            lines.append(
                {
                    "line": "Rounding difference",
                    "label": "Rounding difference",
                    "amounts": _row_cells(
                        current_gap or Decimal("0"),
                        None if prior_gap is None else prior_gap,
                        rounding=rounding,
                        comparative=comparative,
                    ),
                }
            )
    fa_rows: list[dict[str, object]] = [
        {
            "asset_class": row.asset_class,
            "nbv_close": format_display_cell(row.nbv_close, rounding),
        }
        for row in note.fa_rows
    ]
    kept = note_keep_together(
        note.code,
        note.body,
        line_count=len(lines),
        fa_count=len(fa_rows),
    )
    return {
        "code": note.code,
        "title": note.title or "",
        "body": note.body,
        "paragraphs": kept["paragraphs"],
        "policy": kept["policy"],
        "short": kept["short"],
        "lines": lines,
        "lines_compact": 0 < len(lines) <= _SHORT_NOTE_TABLE_ROWS,
        "fa_rows": fa_rows,
        "fa_compact": 0 < len(fa_rows) <= _SHORT_NOTE_TABLE_ROWS,
    }
