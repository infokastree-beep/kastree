"""Indirect cash flow. Golden figures stay on the income statement and the balance sheet."""

from decimal import Decimal

from findraft.engine.cashflow import build_cash_flow
from findraft.engine.statements import build_income_statement, build_sofp


def _money(value: str) -> Decimal:
    return Decimal(value)


def test_depreciation_and_working_capital_tie_to_the_cash_movement() -> None:
    prior = {
        "CASH": _money("1000.00"),
        "STOCKS": _money("500.00"),
        "TRADE_DEBTORS": _money("200.00"),
        "TRADE_CREDITORS": _money("-300.00"),
        "FA_PLANT_COST": _money("1000.00"),
        "RETAINED_EARNINGS": _money("-2400.00"),
    }
    current = {
        "CASH": _money("1700.00"),
        "STOCKS": _money("400.00"),
        "TRADE_DEBTORS": _money("250.00"),
        "TRADE_CREDITORS": _money("-350.00"),
        "FA_PLANT_COST": _money("1000.00"),
        "FA_ACCUM_DEP": _money("-100.00"),
        "RETAINED_EARNINGS": _money("-2400.00"),
        "REVENUE": _money("-800.00"),
        "ADMIN_EXPENSES": _money("200.00"),
        "DEPRECIATION_CHARGE": _money("100.00"),
    }
    before = build_sofp(current, {})
    statement = build_cash_flow(current, prior)
    after = build_sofp(current, {})
    assert statement is not None
    assert statement.net == _money("700.00")
    assert statement.closing - statement.opening == statement.net
    labels = {line.label: line.amount for line in statement.lines}
    assert labels["Depreciation"] == _money("100.00")
    assert labels["Movement in working capital"] == _money("100.00")
    assert labels["Cash at the start of the period"] == _money("1000.00")
    assert labels["Cash at the end of the period"] == _money("1700.00")
    assert before["net_assets"] == after["net_assets"]
    assert before["profit"] == after["profit"]


def test_a_missing_prior_is_withheld_and_a_first_period_opens_at_zero() -> None:
    current = {
        "CASH": _money("1000.00"),
        "SHARE_CAPITAL": _money("-1000.00"),
    }
    assert build_cash_flow(current, None) is None
    assert build_cash_flow(current, {}) is None
    first = build_cash_flow(current, None, first_period=True)
    assert first is not None
    assert first.first_period is True
    assert first.opening == _money("0.00")
    assert first.closing == _money("1000.00")
    assert first.net == _money("1000.00")


def test_a_fixed_asset_addition_is_not_inferred_without_a_register() -> None:
    prior = {
        "CASH": _money("1300.00"),
        "FA_PLANT_COST": _money("1000.00"),
        "RETAINED_EARNINGS": _money("-2300.00"),
    }
    current = {
        "CASH": _money("1000.00"),
        "FA_PLANT_COST": _money("1300.00"),
        "RETAINED_EARNINGS": _money("-2300.00"),
    }
    assert build_cash_flow(current, prior) is None
    registered = build_cash_flow(
        current,
        prior,
        fa_register={
            "Plant": {"additions": _money("300.00"), "disposals": _money("0.00")}
        },
    )
    assert registered is not None
    assert registered.net == _money("-300.00")
    labels = {line.label: line.amount for line in registered.lines}
    assert labels["Purchase of fixed assets"] == _money("-300.00")


def test_interest_and_dividends_are_financing() -> None:
    prior = {
        "CASH": _money("1000.00"),
        "RETAINED_EARNINGS": _money("-1000.00"),
    }
    current = {
        "CASH": _money("1050.00"),
        "RETAINED_EARNINGS": _money("-1000.00"),
        "REVENUE": _money("-200.00"),
        "INTEREST_PAYABLE": _money("50.00"),
        "DIVIDENDS": _money("100.00"),
    }
    statement = build_cash_flow(current, prior)
    assert statement is not None
    labels = {line.label: line.amount for line in statement.lines}
    assert labels["Interest paid"] == _money("-50.00")
    assert labels["Dividends paid"] == _money("-100.00")
    assert labels["Net cash from financing activities"] == _money("-150.00")
    assert statement.net == _money("50.00")


def test_a_movement_that_does_not_equal_cash_is_withheld() -> None:
    prior = {
        "CASH": _money("1000.00"),
        "RETAINED_EARNINGS": _money("-1000.00"),
    }
    current = {
        "CASH": _money("1000.00"),
        "ROU_ASSETS": _money("400.00"),
        "RETAINED_EARNINGS": _money("-1400.00"),
    }
    assert build_cash_flow(current, prior) is None


def test_cash_flow_leaves_the_profit_definition_unchanged() -> None:
    mapped = {
        "CASH": _money("60.00"),
        "REVENUE": _money("-100.00"),
        "ADMIN_EXPENSES": _money("40.00"),
    }
    profit = build_income_statement(mapped, {})["profit"]
    statement = build_cash_flow(mapped, None, first_period=True)
    assert statement is not None
    assert statement.net == _money("60.00")
    assert build_income_statement(mapped, {})["profit"] == profit
