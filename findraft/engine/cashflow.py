"""Indirect cash flow. The income statement and the balance sheet are not changed.

Classification is researched (public source) from FRS 102 (September 2024)
Section 7. Interest paid and dividends paid are financing. That choice is
reviewer-to-confirm. The direct method is not implemented.

A missing prior year is withheld. A first financial period uses opening cash
of zero. Fixed-asset additions are taken from a register when one is supplied.
They are not inferred from a net book value change. The statement is withheld
when it does not reconcile to the movement in cash within 0.01.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from findraft.engine.lines import (
    CREDITORS_LT1Y,
    DEBTORS,
    INTANGIBLE,
    PROVISIONS,
    STOCKS,
    TANGIBLE,
)
from findraft.engine.money import money
from findraft.engine.statements import build_income_statement

_ZERO = Decimal("0.00")
_TOLERANCE = Decimal("0.01")

_CASH_LINES = frozenset({"CASH", "BANK_OVERDRAFT"})
_TAX_LIABILITIES = frozenset({"CORP_TAX", "DEFERRED_TAX_LIABILITY"})
_LOANS = frozenset({"LOANS_LT1Y", "LOANS_GT1Y"})
_LEASES = frozenset({"ROU_ASSETS", "LEASE_LIABILITY_LT1Y", "LEASE_LIABILITY_GT1Y"})
_EQUITY = frozenset({"SHARE_CAPITAL", "SHARE_PREMIUM"})
_EXCLUDED_CREDITORS = frozenset(
    {"CORP_TAX", "BANK_OVERDRAFT", "LOANS_LT1Y", "LEASE_LIABILITY_LT1Y"}
)
_WORKING_CAPITAL = (
    STOCKS
    | (DEBTORS - frozenset({"DEFERRED_TAX_ASSET"}))
    | (CREDITORS_LT1Y - _EXCLUDED_CREDITORS)
    | PROVISIONS
)
_FIXED = TANGIBLE | INTANGIBLE | frozenset({"FA_INVESTMENTS"})


@dataclass(frozen=True)
class CashFlowLine:
    """One printed line. An inflow is positive."""

    label: str
    amount: Decimal


@dataclass(frozen=True)
class CashFlow:
    lines: tuple[CashFlowLine, ...]
    opening: Decimal
    closing: Decimal
    net: Decimal
    first_period: bool


def build_cash_flow(
    current: dict[str, Decimal],
    prior: dict[str, Decimal] | None,
    *,
    first_period: bool = False,
    fa_register: dict[str, dict[str, Decimal]] | None = None,
) -> CashFlow | None:
    """Indirect statement, or None when it must be withheld.

    ``prior`` is the prior year's canonical balances. An empty prior is
    missing, except a recorded first financial period.
    """
    if first_period:
        prior_balances: dict[str, Decimal] = {}
    elif not prior or not _balanced(prior):
        return None
    else:
        prior_balances = prior
    if not _balanced(current):
        return None

    opening = _ZERO if first_period else _sum(prior_balances, _CASH_LINES)
    closing = _sum(current, _CASH_LINES)
    movement = money(closing - opening)

    income = build_income_statement(current, {})
    pbt = _row_amount(income["rows"], "Profit before tax")
    depreciation = _amount(current, "DEPRECIATION_CHARGE")
    amortisation = _amount(current, "AMORTISATION_CHARGE")
    interest = _amount(current, "INTEREST_PAYABLE")
    dividends = _amount(current, "DIVIDENDS")
    tax_paid = money(
        _amount(current, "TAX_CHARGE")
        + _delta(current, prior_balances, _TAX_LIABILITIES)
        - _delta(current, prior_balances, frozenset({"DEFERRED_TAX_ASSET"}))
    )
    working_capital = money(-_delta(current, prior_balances, _WORKING_CAPITAL))
    if _moved(current, prior_balances, _LEASES):
        return None
    investing = _fixed_asset_cash(current, prior_balances, fa_register)
    if investing is None:
        return None
    financing = money(
        -interest
        - dividends
        - _delta(current, prior_balances, _LOANS)
        - _delta(current, prior_balances, _EQUITY)
    )
    operating = money(
        pbt + depreciation + amortisation + interest + working_capital - tax_paid
    )
    net = money(operating + investing + financing)
    if abs(net - movement) > _TOLERANCE:
        return None

    lines = _lines(
        pbt=pbt,
        depreciation=depreciation,
        amortisation=amortisation,
        working_capital=working_capital,
        tax_paid=tax_paid,
        operating=operating,
        investing=investing,
        interest=interest,
        dividends=dividends,
        loans=money(-_delta(current, prior_balances, _LOANS)),
        shares=money(-_delta(current, prior_balances, _EQUITY)),
        financing=financing,
        net=net,
        opening=opening,
        closing=closing,
    )
    return CashFlow(
        lines=lines,
        opening=opening,
        closing=closing,
        net=net,
        first_period=first_period,
    )


def _lines(
    *,
    pbt: Decimal,
    depreciation: Decimal,
    amortisation: Decimal,
    working_capital: Decimal,
    tax_paid: Decimal,
    operating: Decimal,
    investing: Decimal,
    interest: Decimal,
    dividends: Decimal,
    loans: Decimal,
    shares: Decimal,
    financing: Decimal,
    net: Decimal,
    opening: Decimal,
    closing: Decimal,
) -> tuple[CashFlowLine, ...]:
    rows: list[CashFlowLine] = [CashFlowLine("Profit before tax", pbt)]
    _append(rows, "Depreciation", depreciation)
    _append(rows, "Amortisation", amortisation)
    _append(rows, "Movement in working capital", working_capital)
    _append(rows, "Tax paid", money(-tax_paid))
    rows.append(CashFlowLine("Net cash from operating activities", operating))
    _append(rows, "Purchase of fixed assets", investing)
    if investing != _ZERO:
        rows.append(CashFlowLine("Net cash from investing activities", investing))
    _append(rows, "Interest paid", money(-interest))
    _append(rows, "Dividends paid", money(-dividends))
    _append(rows, "Loans", loans)
    _append(rows, "Shares issued", shares)
    if financing != _ZERO:
        rows.append(CashFlowLine("Net cash from financing activities", financing))
    rows.append(CashFlowLine("Increase in cash", net))
    rows.append(CashFlowLine("Cash at the start of the period", opening))
    rows.append(CashFlowLine("Cash at the end of the period", closing))
    return tuple(rows)


def _fixed_asset_cash(
    current: dict[str, Decimal],
    prior: dict[str, Decimal],
    register: dict[str, dict[str, Decimal]] | None,
) -> Decimal | None:
    """Cash spent on fixed assets, or None when it would have to be inferred."""
    implied = money(
        _delta(current, prior, _FIXED)
        + _amount(current, "DEPRECIATION_CHARGE")
        + _amount(current, "AMORTISATION_CHARGE")
    )
    if register is None:
        if abs(implied) > _TOLERANCE:
            return None
        return _ZERO
    additions = _ZERO
    for row in register.values():
        disposed = money(row.get("disposals", _ZERO))
        if disposed != _ZERO:
            return None
        additions = money(additions + money(row.get("additions", _ZERO)))
    if abs(additions - implied) > _TOLERANCE:
        return None
    return money(-additions)


def _append(rows: list[CashFlowLine], label: str, amount: Decimal) -> None:
    if amount != _ZERO:
        rows.append(CashFlowLine(label, amount))


def _row_amount(rows: list[tuple[str, Decimal, Decimal | None]], label: str) -> Decimal:
    for name, amount, _prior in rows:
        if name == label:
            return money(amount)
    return _ZERO


def _balanced(mapped: dict[str, Decimal]) -> bool:
    total = _ZERO
    for value in mapped.values():
        total += money(value)
    return abs(money(total)) <= _TOLERANCE


def _moved(
    current: dict[str, Decimal], prior: dict[str, Decimal], keys: frozenset[str]
) -> bool:
    return abs(_delta(current, prior, keys)) > _TOLERANCE


def _delta(
    current: dict[str, Decimal], prior: dict[str, Decimal], keys: frozenset[str]
) -> Decimal:
    total = _ZERO
    for key in keys:
        total += _amount(current, key) - _amount(prior, key)
    return money(total)


def _sum(mapped: dict[str, Decimal], keys: frozenset[str]) -> Decimal:
    total = _ZERO
    for key in keys:
        total += _amount(mapped, key)
    return money(total)


def _amount(mapped: dict[str, Decimal], key: str) -> Decimal:
    return money(mapped.get(key, _ZERO))
