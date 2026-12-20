"""REVALUATION_RESERVE is a consumed equity line (static balance only).

A nil reserve with no prior comparative renders byte-identically to the
chart before the line existed; a non-nil reserve sits between Share premium
and Profit and loss account, per the pack's CAPITAL_AND_RESERVES order.
"""

from decimal import Decimal

import pytest

from findraft.engine import lines as engine_lines
from findraft.engine.statements import (
    SOFP_KEYS,
    build_sofp,
    prior_from_mapped,
)

_LABELS_WITHOUT_RESERVE = [
    "Intangible assets",
    "Tangible assets",
    "Fixed asset investments",
    "Right-of-use assets",
    "Stocks",
    "Trade debtors",
    "Other debtors",
    "Cash at bank and in hand",
    "Total current assets",
    "Creditors: amounts falling due within one year",
    "Net current assets",
    "Total assets less current liabilities",
    "Lease liabilities",
    "Creditors: amounts falling due after more than one year",
    "Provisions for liabilities",
    "Deferred tax liability",
    "Net assets",
    "Called up share capital",
    "Share premium account",
    "Profit and loss account",
    "Total equity",
]


def _mapped(reval: str | None) -> dict[str, Decimal]:
    mapped = {
        "CASH": Decimal("100.00"),
        "SHARE_CAPITAL": Decimal("-100.00"),
    }
    if reval is not None:
        mapped["CASH"] += Decimal(reval)
        mapped["REVALUATION_RESERVE"] = -Decimal(reval)
    return mapped


def test_revaluation_reserve_is_a_registered_equity_line() -> None:
    assert "REVALUATION_RESERVE" in engine_lines.BALANCE_SHEET
    assert "REVALUATION_RESERVE" in engine_lines.CONSUMED


def test_consumed_reserve_no_longer_refuses_as_stray() -> None:
    sofp = build_sofp(_mapped("10000.00"), {})
    assert sofp["articulates"] is True


def test_reserve_row_sits_between_share_premium_and_profit_and_loss() -> None:
    sofp = build_sofp(_mapped("10000.00"), {})
    labels = [label for label, _current, _prior in sofp["rows"]]
    reserve = labels.index("Revaluation reserve")
    assert labels[reserve - 1] == "Share premium account"
    assert labels[reserve + 1] == "Profit and loss account"
    row = next(r for r in sofp["rows"] if r[0] == "Revaluation reserve")
    assert row[1] == Decimal("10000.00")  # credit balance presents positive
    assert sofp["equity"] == Decimal("10100.00")
    assert sofp["net_assets"] == sofp["equity"]


def test_nil_reserve_renders_byte_identically() -> None:
    sofp = build_sofp(_mapped(None), {})
    labels = [label for label, _current, _prior in sofp["rows"]]
    assert labels == _LABELS_WITHOUT_RESERVE


def test_prior_reserve_keeps_the_row_even_when_current_is_nil() -> None:
    prior = {"REVALUATION_RESERVE": Decimal("10000.00")}
    sofp = build_sofp(_mapped(None), prior)
    row = next(r for r in sofp["rows"] if r[0] == "Revaluation reserve")
    assert row[1] == Decimal("0.00")
    assert row[2] == Decimal("10000.00")


def test_prior_from_mapped_carries_the_reserve_comparative() -> None:
    prior = prior_from_mapped(_mapped("10000.00"))
    assert prior["REVALUATION_RESERVE"] == Decimal("10000.00")
    assert SOFP_KEYS["Revaluation reserve"] == "REVALUATION_RESERVE"


def test_prior_from_mapped_without_reserve_has_no_reserve_key() -> None:
    prior = prior_from_mapped(_mapped(None))
    assert "REVALUATION_RESERVE" not in prior


def test_unconsumed_nonzero_line_still_refuses() -> None:
    mapped = _mapped(None)
    mapped["OTHER_RESERVES"] = Decimal("-1.00")
    with pytest.raises(ValueError, match="not presented by any statement"):
        build_sofp(mapped, {})
