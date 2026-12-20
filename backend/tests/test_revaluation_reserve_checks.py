"""Static revaluation reserve: V-REVAL-001/002, notes keyed off the TB figure,
and golden fixture 2 (the golden TB plus a 10,000.00 reserve against land and
buildings — the original golden TB is never edited).
"""

from __future__ import annotations

from decimal import Decimal

from app.services.draft_workflow import (
    _checklist,
    _revaluation_answer_checks,
    _templates,
)
from app.services.reconciliation import build_reconciliation
from app.services.statutory_statements import (
    StatementEntity,
    build_statutory_statements,
)
from findraft.engine.notes import (
    ANSWER_FLAGS,
    DERIVED,
    build_note_context,
    check_disclosure_answers,
)
from findraft.engine.pack import pack_dir
from findraft.engine.reconciliation import check_revaluation_reserve_static
from tests.test_reconciliation import _FA_REGISTER, _MAPPINGS, _TB, _lines

_TB_REVAL = _TB + (
    ("1510", "Freehold land & buildings - cost", 10000, 0),
    ("3200", "Revaluation reserve", 0, 10000),
)
_MAPPINGS_REVAL = {
    **_MAPPINGS,
    "1510": "FA_LAND_BUILDINGS",
    "3200": "REVALUATION_RESERVE",
}
_FA_REGISTER_REVAL = {
    **_FA_REGISTER,
    "Land & buildings": {
        "opening_cost": Decimal("10000"),
        "additions": Decimal("0"),
        "disposals": Decimal("0"),
        "opening_dep": Decimal("0"),
        "charge": Decimal("0"),
    },
}
_PRIOR_REVAL = {
    "FA_PLANT_COST": Decimal("111400.00"),
    "RETAINED_EARNINGS": Decimal("-322062.00"),
    "REVALUATION_RESERVE": Decimal("-10000.00"),
}


def _reval_report(
    prior_canonical: dict[str, Decimal],
    *,
    first_financial_period: bool = False,
):
    return build_reconciliation(
        prior_year_validated=True,
        tb_lines=_lines(_TB_REVAL),
        mappings=_MAPPINGS_REVAL,
        prior_retained_earnings=Decimal("-322062.00"),
        prior_canonical=prior_canonical,
        fa_register=_FA_REGISTER_REVAL,
        first_financial_period=first_financial_period,
    )


def _check(report, code):
    return next((item for item in report.checks if item.code == code), None)


def test_static_reserve_check_passes_and_no_reserve_stays_silent() -> None:
    passed = check_revaluation_reserve_static(
        Decimal("10000.00"), Decimal("10000.00")
    )
    assert passed is not None and passed.passed is True
    assert check_revaluation_reserve_static(Decimal("0"), Decimal("0")) is None
    assert (
        check_revaluation_reserve_static(
            Decimal("0"), Decimal("0"), first_financial_period=True
        )
        is None
    )


def test_moved_reserve_refuses_naming_the_unsupported_movements() -> None:
    moved = check_revaluation_reserve_static(
        Decimal("12000.00"), Decimal("10000.00")
    )
    assert moved is not None and moved.passed is False
    assert moved.severity == "CRITICAL"
    assert "The revaluation reserve moved during this period" in moved.message
    assert "opening 10,000.00 — closing 12,000.00" in moved.message
    assert "in-year revaluation" in moved.message
    assert "depreciation transfer to retained earnings" in moved.message
    assert "deferred tax on revaluation" in moved.message


def test_first_period_refuses_a_brought_forward_reserve() -> None:
    first = check_revaluation_reserve_static(
        Decimal("10000.00"), Decimal("0"), first_financial_period=True
    )
    assert first is not None and first.passed is False
    assert (
        "A first financial period cannot carry a brought-forward revaluation "
        "reserve" in first.message
    )
    assert "in-year revaluation" in first.message


def test_golden_fixture_two_reconciles_with_the_reserve() -> None:
    report = _reval_report(_PRIOR_REVAL)
    assert report.blocked is False and report.build_error is None
    reval = _check(report, "V-REVAL-001")
    assert reval is not None and reval.passed is True
    assert report.net_assets == Decimal("465812.00")
    assert report.profit == Decimal("157650.00")
    for code in ("V-TB-001", "V-BS-001", "V-FA-001", "V-RE-001"):
        item = _check(report, code)
        assert item is not None and item.passed is True, code


def test_golden_fixture_one_report_has_no_reserve_check() -> None:
    report = build_reconciliation(
        prior_year_validated=True,
        tb_lines=_lines(_TB),
        mappings=_MAPPINGS,
        prior_retained_earnings=Decimal("-322062.00"),
        prior_canonical={
            "FA_PLANT_COST": Decimal("111400.00"),
            "RETAINED_EARNINGS": Decimal("-322062.00"),
        },
        fa_register=_FA_REGISTER,
    )
    assert _check(report, "V-REVAL-001") is None
    assert report.net_assets == Decimal("455812.00")
    assert report.profit == Decimal("157650.00")


def test_a_moved_reserve_withholds_the_draft() -> None:
    moved_prior = {**_PRIOR_REVAL, "REVALUATION_RESERVE": Decimal("-8000.00")}
    report = _reval_report(moved_prior)
    reval = _check(report, "V-REVAL-001")
    assert reval is not None and reval.passed is False
    document = build_statutory_statements(
        prior_year_validated=True,
        tb_lines=_lines(_TB_REVAL),
        mappings=_MAPPINGS_REVAL,
        prior_retained_earnings=Decimal("-322062.00"),
        prior_canonical=moved_prior,
        fa_register=_FA_REGISTER_REVAL,
        entity=_entity(),
        period_start="2025-01-01",
        period_end="2025-12-31",
    )
    assert document.renderable is False


def _entity() -> StatementEntity:
    return StatementEntity(
        name="Northwind Limited",
        registered_office="1 Harbour Road, Dublin",
        company_number="123456",
        directors_list="Ada Lovelace",
        currency="EUR",
        average_employees="",
    )


def test_golden_fixture_two_renders_with_the_reserve_row() -> None:
    document = build_statutory_statements(
        prior_year_validated=True,
        tb_lines=_lines(_TB_REVAL),
        mappings=_MAPPINGS_REVAL,
        prior_retained_earnings=Decimal("-322062.00"),
        prior_canonical=_PRIOR_REVAL,
        fa_register=_FA_REGISTER_REVAL,
        entity=_entity(),
        period_start="2025-01-01",
        period_end="2025-12-31",
    )
    assert document.renderable is True
    assert document.net_assets == Decimal("465812.00")
    assert document.profit == Decimal("157650.00")
    rows = {row.label: row for row in document.sofp}
    assert rows["Revaluation reserve"].current == Decimal("10000.00")
    assert rows["Revaluation reserve"].prior == Decimal("10000.00")
    assert rows["Profit and loss account"].current == Decimal("455712.00")
    assert rows["Total equity"].current == Decimal("465812.00")
    labels = [row.label for row in document.sofp]
    assert labels.index("Revaluation reserve") == labels.index(
        "Share premium account"
    ) + 1


def test_reval_transfer_yes_is_refused_and_other_answers_are_not() -> None:
    (check,) = _revaluation_answer_checks({"REVAL_TRANSFER": True}, ())
    assert check.code == "V-REVAL-002"
    assert check.severity == "CRITICAL" and check.passed is False
    assert "unchanged brought-forward revaluation reserve" in check.message
    assert "depreciation transfer to retained earnings" in check.message
    assert _revaluation_answer_checks({"REVAL_TRANSFER": False}, ()) == ()
    assert _revaluation_answer_checks({}, ()) == ()


def test_reserve_answer_must_agree_with_the_trial_balance() -> None:
    document = build_statutory_statements(
        prior_year_validated=True,
        tb_lines=_lines(_TB_REVAL),
        mappings=_MAPPINGS_REVAL,
        prior_retained_earnings=Decimal("-322062.00"),
        prior_canonical=_PRIOR_REVAL,
        fa_register=_FA_REGISTER_REVAL,
        entity=_entity(),
        period_start="2025-01-01",
        period_end="2025-12-31",
    )
    sofp = tuple(document.sofp)
    # A reserve on the face with a "no" answer is refused.
    (check,) = _revaluation_answer_checks({"REVALUATION_RESERVE": False}, sofp)
    assert check.code == "V-REVAL-003" and check.passed is False
    assert "trial balance carries a revaluation reserve" in check.message
    # A "yes" answer with no reserve on the face is refused.
    (check,) = _revaluation_answer_checks({"REVALUATION_RESERVE": True}, ())
    assert check.code == "V-REVAL-003" and check.passed is False
    assert "the trial balance carries none" in check.message
    # Matching answers raise nothing; unanswered stays with V-DISC-001.
    assert _revaluation_answer_checks({"REVALUATION_RESERVE": True}, sofp) == ()
    assert _revaluation_answer_checks({"REVALUATION_RESERVE": False}, ()) == ()
    assert _revaluation_answer_checks({}, sofp) == ()


def test_reserve_stays_a_question_keying_the_reval_notes() -> None:
    """Pack immutability: 1AD.15/16/18 stay keyed off the preparer answer;
    V-REVAL-003 pins that answer to the trial balance."""
    assert "REVALUATION_RESERVE" in ANSWER_FLAGS
    assert "REVALUATION_RESERVE" not in DERIVED
    assert "REVAL_TRANSFER" in ANSWER_FLAGS
    directory = pack_dir()
    templates = _templates(directory)
    context = build_note_context(
        {"REVALUATION_RESERVE": Decimal("-10000.00")}, templates
    )
    result = check_disclosure_answers(context, templates, _checklist(directory))
    assert result is not None
    assert "REVALUATION_RESERVE" in result.message
    assert "REVAL_TRANSFER" in result.message
