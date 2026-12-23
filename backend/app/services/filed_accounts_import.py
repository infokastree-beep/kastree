"""Propose comparative lines from last year's filed accounts.

Text is read locally. Nothing here calls a model. Proposed amounts are not
stored until the accountant confirms each value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from app.services.parser import parse_monetary
from app.services.pdf_tb_extract import PdfTbExtractError, extract_pdf_page_texts
from app.services.prior_year import PriorYearRejected, canonical_amount
from findraft.engine.lines import CONSUMED
from findraft.engine.money import money

UNREADABLE = (
    "This PDF could not be read as last year's accounts. "
    "No comparative lines were found."
)

# Face label, canonical line, and whether a printed credit balance is stored negative.
_LABELS: tuple[tuple[str, str, bool], ...] = (
    ("administrative expenses (including depreciation)", "ADMIN_EXPENSES", False),
    ("creditors: amounts falling due after more than one year", "LOANS_GT1Y", True),
    ("creditors: amounts falling due within one year", "TRADE_CREDITORS", True),
    ("cash at bank and in hand", "CASH", False),
    ("called up share capital", "SHARE_CAPITAL", True),
    ("profit and loss account", "RETAINED_EARNINGS", True),
    ("fixed asset investments", "FA_INVESTMENTS", False),
    ("provisions for liabilities", "PROVISIONS", True),
    ("deferred tax liability", "DEFERRED_TAX_LIABILITY", True),
    ("other operating income", "OTHER_OPERATING_INCOME", True),
    ("share premium account", "SHARE_PREMIUM", True),
    ("right-of-use assets", "ROU_ASSETS", False),
    ("revaluation reserve", "REVALUATION_RESERVE", True),
    ("interest receivable", "INTEREST_RECEIVABLE", True),
    ("distribution costs", "DISTRIBUTION_COSTS", False),
    ("intangible assets", "FA_INTANGIBLE_COST", False),
    ("interest payable", "INTEREST_PAYABLE", False),
    ("lease liabilities", "LEASE_LIABILITY_GT1Y", True),
    ("tangible assets", "FA_PLANT_COST", False),
    ("trade debtors", "TRADE_DEBTORS", False),
    ("other debtors", "OTHER_DEBTORS", False),
    ("cost of sales", "COST_OF_SALES", False),
    ("tax on profit", "TAX_CHARGE", False),
    ("turnover", "REVENUE", True),
    ("dividends", "DIVIDENDS", False),
    ("stocks", "STOCKS", False),
)

_MONEY = re.compile(
    r"\(?-?(?:€|£|\$)?\d{1,3}(?:,\d{3})*(?:\.\d{2})\)?|\(?-?(?:€|£|\$)?\d+\.\d{2}\)?"
)


@dataclass(frozen=True)
class ProposedComparative:
    canonical_line: str
    amount: Decimal
    excerpt: str
    page: int


def propose_filed_accounts(content: bytes) -> tuple[ProposedComparative, ...]:
    """Return proposed lines with the source excerpt and page. Saves nothing."""
    try:
        pages = extract_pdf_page_texts(content)
    except PdfTbExtractError as exc:
        raise PriorYearRejected(str(exc), 422) from exc
    found: dict[str, ProposedComparative] = {}
    for page in pages:
        for raw in page.text.splitlines():
            excerpt = " ".join(raw.split())
            if not excerpt:
                continue
            matched = _match_line(excerpt)
            if matched is None:
                continue
            canonical, amount = matched
            if canonical in found:
                continue
            found[canonical] = ProposedComparative(
                canonical_line=canonical,
                amount=amount,
                excerpt=excerpt,
                page=page.page,
            )
    if not found:
        raise PriorYearRejected(UNREADABLE, 422)
    return tuple(found[name] for name in sorted(found))


def _match_line(excerpt: str) -> tuple[str, Decimal] | None:
    lowered = excerpt.lower()
    for label, canonical, credit in _LABELS:
        if label not in lowered:
            continue
        amount = _amount_on_line(excerpt)
        if amount is None:
            return None
        return canonical, _stored_amount(amount, credit=credit)
    token = excerpt.split(" ", 1)[0].upper()
    if token in CONSUMED:
        amount = _amount_on_line(excerpt)
        if amount is None:
            return None
        return token, amount
    return None


def _amount_on_line(excerpt: str) -> Decimal | None:
    matches = list(_MONEY.finditer(excerpt))
    if not matches:
        return None
    raw = matches[0].group(0)
    try:
        parsed = parse_monetary(raw)
        return canonical_amount(format(money(parsed), "f"))
    except (PriorYearRejected, ValueError, ArithmeticError):
        return None


def _stored_amount(printed: Decimal, *, credit: bool) -> Decimal:
    if credit and printed > 0:
        return money(-printed)
    return money(printed)
