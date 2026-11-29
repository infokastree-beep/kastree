"""Preparer omissions and additions for pack narrative blocks.

NULL on the draft means the preparer has not omitted or added a block.
The engine still chooses the default set. This module only drops a
disclosure block the engine included, or prints one the engine left out.
"""

from __future__ import annotations

import importlib.util
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
from typing import Literal

from findraft.engine.notes import ANSWER_FLAGS, DERIVED
from findraft.engine.pack import pack_dir
from findraft.engine.predicates import Unanswered, evaluate

from app.services.note_classes import class_label, note_class_for

from app.services.reconciliation import ReconciliationCheck

ReasonName = Literal[
    "always",
    "trial_balance",
    "disclosure_yes",
    "unanswered",
    "disclosure_no",
    "omitted",
    "added",
]
LibraryAction = Literal["omit", "restore", "add", "remove"]
_KEYWORDS = frozenset({"AND", "OR", "NOT", "TRUE", "FALSE"})
_NAME = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")
_COMMITMENT_PARENT = "N9_COMMITMENTS"
_RELATED_PARTY = "N7_RPT"
_TAXATION_NOTE = "taxation_note"
_STOCKS_CARRYING_AMOUNT = "stocks_carrying_amount"
_DEFINED_CONTRIBUTION_PENSION = "defined_contribution_pension"
_GOVERNMENT_GRANT = "government_grant"
_PROVISIONS = "provisions_other_than_tax"
_DEFERRED_TAX = "deferred_tax"
_OPTIONAL_FOR_SMALL_ENTITY = frozenset(
    {
        _TAXATION_NOTE,
        _STOCKS_CARRYING_AMOUNT,
        _DEFINED_CONTRIBUTION_PENSION,
        _GOVERNMENT_GRANT,
        _PROVISIONS,
        _DEFERRED_TAX,
    }
)
_AMOUNT_AND_PARTICULAR = frozenset({_GOVERNMENT_GRANT, _PROVISIONS})
_POSTED_CHARGES = frozenset(
    {_DEFINED_CONTRIBUTION_PENSION, _DEFERRED_TAX} | _AMOUNT_AND_PARTICULAR
)
_CONTROLLING_PARTY = "controlling_party"
_FAIR_VALUE_DESIGNATION = "fair_value_designation"
_FORMAT_COMBINED = "format_combined"
_SET_OFF = "set_off"
_DEBTORS = "N3_DEBTORS"
_POLICIES = "N1_POLICIES"
_NAME_LIMIT = 120
_PARTICULAR_LIMIT = 240
_CENTS = Decimal("0.01")

_COMMITMENT_SPECS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "capital_commitments",
        "Capital commitments",
        "UNCOMMITTED != 0",
        ("UNCOMMITTED",),
    ),
    (
        "pension_commitments",
        "Retirement benefit commitments",
        "PENSION_COMMITMENT == true",
        ("PENSION_COMMITMENT",),
    ),
    (
        "guarantee_particulars",
        "Guarantees and security",
        "GUARANTEES_EXIST == true",
        ("GUARANTEES_EXIST",),
    ),
    (
        "charge_particulars",
        "Charges on assets",
        "CHARGES_EXIST == true",
        ("CHARGES_EXIST",),
    ),
    (
        "subsequent_events",
        "Subsequent events",
        "SUBSEQUENT_EVENTS == true",
        ("SUBSEQUENT_EVENTS",),
    ),
)


class LibraryRejected(Exception):
    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class LineSplit:
    """One face line in a breakdown. The amount is the practice's figure."""

    line: str
    amount: Decimal
    particular: str


@dataclass(frozen=True)
class NoteLibrary:
    omitted: tuple[str, ...]
    added: tuple[str, ...]
    amounts: tuple[tuple[str, Decimal], ...] = ()
    names: tuple[tuple[str, str], ...] = ()
    splits: tuple[LineSplit, ...] = ()


@dataclass(frozen=True)
class BlockSpec:
    block_id: str
    title: str
    kind: Literal["always", "trial_balance", "disclosure"]
    predicate: str
    question_flags: tuple[str, ...]
    placeholder_key: str | None
    pack_heading: str | None
    controllable: bool
    parent: str | None
    note_class: str
    row_kind: Literal["Note", "Policy"]


@dataclass(frozen=True)
class LibraryRow:
    block_id: str
    title: str
    reason: ReasonName
    sentence: str
    can_omit: bool
    can_restore: bool
    can_add: bool
    can_remove: bool
    kind: Literal["Note", "Policy"]
    note_class: str
    note_class_label: str
    posted_amount: str | None = None
    posted_name: str | None = None


@dataclass(frozen=True)
class PrintedBlock:
    block_id: str
    title: str
    heading: str
    placeholder_key: str
    added: bool


@dataclass(frozen=True)
class CommitmentPrint:
    mode: Literal["pending", "blocks", "absent"]
    blocks: tuple[PrintedBlock, ...]


def parse_note_library(raw: object) -> NoteLibrary:
    """Read the stored object. NULL is an empty library."""
    if raw is None:
        return NoteLibrary((), ())
    if not isinstance(raw, dict):
        raise LibraryRejected("note library is unreadable")
    if set(raw) - {"omitted", "added", "amounts", "names", "splits"}:
        raise LibraryRejected("note library is unreadable")
    omitted = _id_list(raw.get("omitted", []))
    added = _id_list(raw.get("added", []))
    if set(omitted) & set(added):
        raise LibraryRejected("note library is unreadable")
    return NoteLibrary(
        tuple(omitted),
        tuple(added),
        _amounts(raw.get("amounts")),
        _names(raw.get("names")),
        _splits(raw.get("splits")),
    )


def to_storage(library: NoteLibrary) -> dict[str, object] | None:
    """NULL when the preparer has neither omitted nor added a block."""
    if (
        not library.omitted
        and not library.added
        and not library.amounts
        and not library.names
        and not library.splits
    ):
        return None
    stored: dict[str, object] = {
        "omitted": list(library.omitted),
        "added": list(library.added),
    }
    if library.amounts:
        stored["amounts"] = {
            block_id: format(amount, "f") for block_id, amount in library.amounts
        }
    if library.names:
        stored["names"] = {key: value for key, value in library.names}
    if library.splits:
        stored["splits"] = [
            {
                "line": split.line,
                "amount": format(split.amount, "f"),
                "particular": split.particular,
            }
            for split in library.splits
        ]
    return stored


def posted_charge(library: NoteLibrary, block_id: str) -> Decimal | None:
    """The charge the practice posted. None when it has not been recorded."""
    for key, amount in library.amounts:
        if key == block_id:
            return amount
    return None


def record_posted_charge(
    library: NoteLibrary,
    *,
    block_id: str,
    action: LibraryAction,
    ctx: dict[str, object],
    amount: str,
) -> NoteLibrary:
    """Store a posted charge. Kastree does not calculate it.

    An existing addition is updated. A new one is added in the same write.
    A blank is not a nil.
    """
    if block_id not in _POSTED_CHARGES:
        raise LibraryRejected("this note has no posted charge")
    parsed = _parse_posted_amount(amount)
    if block_id in library.added:
        return _with_amount(library, block_id, parsed)
    if action != "add":
        raise LibraryRejected("add the note before recording the charge")
    added = apply_library_action(library, block_id=block_id, action="add", ctx=ctx)
    return _with_amount(added, block_id, parsed)


def record_amount_and_particular(
    library: NoteLibrary,
    *,
    block_id: str,
    action: LibraryAction,
    ctx: dict[str, object],
    amount: str | None,
    particular: str | None,
) -> NoteLibrary:
    """Store a posted amount and a short particular. Kastree does not calculate it.

    The note stays off until the practice adds it and posts an amount.
    A blank amount is not a nil. A blank particular is left out.
    """
    if block_id not in _AMOUNT_AND_PARTICULAR:
        raise LibraryRejected("this note has no posted amount")
    updated = library
    if block_id not in updated.added:
        if action != "add":
            raise LibraryRejected("add the note before recording the amount")
        updated = apply_library_action(
            updated, block_id=block_id, action="add", ctx=ctx
        )
    if amount is not None and amount.strip() != "":
        updated = _with_amount(updated, block_id, _parse_posted_amount(amount))
    if particular is not None:
        updated = _with_name(
            updated,
            block_id,
            _parse_party_name(particular, limit=_PARTICULAR_LIMIT),
        )
    return updated


def record_government_grant(
    library: NoteLibrary,
    *,
    action: LibraryAction,
    ctx: dict[str, object],
    amount: str | None,
    particular: str | None,
) -> NoteLibrary:
    """Store a posted grant and a short particular. Kastree does not calculate it."""
    return record_amount_and_particular(
        library,
        block_id=_GOVERNMENT_GRANT,
        action=action,
        ctx=ctx,
        amount=amount,
        particular=particular,
    )


def _posted_name(library: NoteLibrary, block_id: str) -> str | None:
    if block_id == _DEBTORS:
        key = _FAIR_VALUE_DESIGNATION
    elif block_id == _POLICIES:
        key = _FORMAT_COMBINED
    elif block_id == _RELATED_PARTY:
        key = _CONTROLLING_PARTY
    elif block_id in _AMOUNT_AND_PARTICULAR:
        key = block_id
    else:
        return None
    for stored, text in library.names:
        if stored == key:
            return text
    return None


def controlling_party_name(library: NoteLibrary) -> str | None:
    """The recorded name. None means the nil, which is the directors."""
    for key, name in library.names:
        if key == _CONTROLLING_PARTY:
            return name
    return None


def fair_value_designation_text(library: NoteLibrary) -> str | None:
    """The particular the practice wrote. None means it has not been recorded."""
    for key, text in library.names:
        if key == _FAIR_VALUE_DESIGNATION:
            return text
    return None


def record_fair_value_designation(library: NoteLibrary, text: str) -> NoteLibrary:
    """Store the particular, or clear it. A blank is not a recorded particular."""
    parsed = _parse_party_name(text, limit=_PARTICULAR_LIMIT)
    return _with_name(library, _FAIR_VALUE_DESIGNATION, parsed)


def fair_value_designation_block(
    library: NoteLibrary, *, designated: bool
) -> str | None:
    """A block on the debtors note, only when the existing answer is Yes.

    A No or an unanswered question leaves the debtors note as it is. The
    wording is the practice's particular. A blank Yes prints the placeholder.
    """
    if not designated:
        return None
    text = fair_value_designation_text(library)
    if text is None:
        text = "[fair value designation particulars not recorded]"
    return f"Fair value designation\n{text}"


def fair_value_designation_check(
    flags: Mapping[str, bool] | None,
    library: NoteLibrary,
) -> ReconciliationCheck | None:
    """A Yes with an empty particular blocks FINAL. Any other answer is quiet."""
    if flags is None or flags.get("FV_DESIGNATION") is not True:
        return None
    recorded = fair_value_designation_text(library) is not None
    return ReconciliationCheck(
        code="V-CO-044",
        severity="WARNING",
        passed=recorded,
        message=(
            "Fair value designation particulars are recorded."
            if recorded
            else "Fair value designation particulars have not been recorded."
        ),
    )


def combined_format_text(library: NoteLibrary) -> str | None:
    """The particular the practice wrote. None means it has not been recorded."""
    for key, text in library.names:
        if key == _FORMAT_COMBINED:
            return text
    return None


def record_combined_format(library: NoteLibrary, text: str) -> NoteLibrary:
    """Store the particular, or clear it. A blank is not a recorded particular."""
    parsed = _parse_party_name(text, limit=_PARTICULAR_LIMIT)
    return _with_name(library, _FORMAT_COMBINED, parsed)


def combined_format_block(library: NoteLibrary, *, combined: bool) -> str | None:
    """A block on the accounting policies note, only when the existing answer is Yes.

    A No or an unanswered question leaves that note as it is. The wording is
    the practice's particular. A blank Yes prints the placeholder.
    """
    if not combined:
        return None
    text = combined_format_text(library)
    if text is None:
        text = "[combined format line particulars not recorded]"
    return f"Combined format lines\n{text}"


def combined_format_check(
    flags: Mapping[str, bool] | None,
    library: NoteLibrary,
) -> ReconciliationCheck | None:
    """A Yes with an empty particular blocks FINAL. Any other answer is quiet."""
    if flags is None or flags.get("FORMAT_COMBINED") is not True:
        return None
    recorded = combined_format_text(library) is not None
    return ReconciliationCheck(
        code="V-CO-046",
        severity="WARNING",
        passed=recorded,
        message=(
            "Combined format line particulars are recorded."
            if recorded
            else "Combined format line particulars have not been recorded."
        ),
    )


def set_off_text(library: NoteLibrary) -> str | None:
    """The particular the practice wrote. None means it has not been recorded."""
    for key, text in library.names:
        if key == _SET_OFF:
            return text
    return None


def record_set_off(library: NoteLibrary, text: str) -> NoteLibrary:
    """Store the particular, or clear it. A blank is not a recorded particular."""
    parsed = _parse_party_name(text, limit=_PARTICULAR_LIMIT)
    return _with_name(library, _SET_OFF, parsed)


def set_off_block(library: NoteLibrary, *, used: bool) -> str | None:
    """A block on the accounting policies note, only when the existing answer is Yes.

    A No or an unanswered question leaves that note as it is. The wording is
    the practice's particular. A blank Yes prints the placeholder.
    """
    if not used:
        return None
    text = set_off_text(library)
    if text is None:
        text = "[set-off particulars not recorded]"
    return f"Set-off\n{text}"


def set_off_check(
    flags: Mapping[str, bool] | None,
    library: NoteLibrary,
) -> ReconciliationCheck | None:
    """A Yes with an empty particular blocks FINAL. Any other answer is quiet."""
    if flags is None or flags.get("SET_OFF_USED") is not True:
        return None
    recorded = set_off_text(library) is not None
    return ReconciliationCheck(
        code="V-CO-047",
        severity="WARNING",
        passed=recorded,
        message=(
            "Set-off particulars are recorded."
            if recorded
            else "Set-off particulars have not been recorded."
        ),
    )


def record_line_splits(library: NoteLibrary, raw: object) -> NoteLibrary:
    """Replace the breakdown. An empty list clears it."""
    return NoteLibrary(
        library.omitted,
        library.added,
        library.amounts,
        library.names,
        _splits(raw),
    )


def line_splits_agree(
    splits: tuple[LineSplit, ...],
    face: Mapping[str, Decimal],
) -> bool:
    """At least two lines, and each amount is that face line."""
    if len(splits) < 2:
        return False
    for split in splits:
        amount = face.get(split.line)
        if amount is None:
            return False
        if abs(abs(split.amount) - abs(amount)) > Decimal("0.01"):
            return False
    return True


def statement_line_check(
    flags: Mapping[str, bool] | None,
    library: NoteLibrary,
    face: Mapping[str, Decimal],
) -> ReconciliationCheck | None:
    """A Yes whose breakdown does not tie blocks FINAL. Any other answer is quiet."""
    if flags is None or flags.get("MULTI_ITEM_ASSET") is not True:
        return None
    agreed = line_splits_agree(library.splits, face)
    return ReconciliationCheck(
        code="V-CO-045",
        severity="WARNING",
        passed=agreed,
        message=(
            "The statement-line breakdown agrees with the face."
            if agreed
            else (
                "The statement-line breakdown has not been recorded, "
                "or it does not agree with the face."
            )
        ),
    )


def statement_line_paragraph(
    note_code: str,
    library: NoteLibrary,
    *,
    face: Mapping[str, Decimal],
    designated: bool,
    note_for_line: Mapping[str, str],
) -> str | None:
    """Line-level breakdown on the note that owns each face line.

    A No leaves the note unchanged. A Yes that does not tie prints the
    placeholder on the debtors note only, with no amount.
    """
    if not designated:
        return None
    if not line_splits_agree(library.splits, face):
        if note_code == "N3_DEBTORS":
            return (
                "More than one statement line\n"
                "[statement line breakdown not recorded]"
            )
        return None
    owned = [
        split
        for split in library.splits
        if note_for_line.get(split.line, "N3_DEBTORS") == note_code
    ]
    if not owned:
        return None
    from app.services.statutory_display import format_whole

    lines = ["More than one statement line"]
    for split in owned:
        lines.append(f"{split.line}: {format_whole(face[split.line])}")
        lines.append(split.particular)
    return "\n".join(lines)


def controlling_party_sentence(library: NoteLibrary) -> str:
    """One sentence on the related-party note. A blank name is the nil.

    The wording is researched (public source). It is not a reviewer sign-off.
    1AD.51 stays on that note and is not cited in this sentence.
    """
    name = controlling_party_name(library)
    if name is None:
        return "The controlling party is the directors."
    return f"The controlling party is {name}."


def record_controlling_party(library: NoteLibrary, name: str) -> NoteLibrary:
    """Store a name, or clear it. Clearing restores the directors nil."""
    parsed = _parse_party_name(name)
    return _with_name(library, _CONTROLLING_PARTY, parsed)


def present_rows(
    ctx: dict[str, object],
    library: NoteLibrary,
) -> tuple[LibraryRow, ...]:
    pending_parent = _parent_pending(ctx)
    return tuple(
        _row(spec, ctx, library, parent_pending=pending_parent) for spec in _catalogue()
    )


def apply_library_action(
    library: NoteLibrary,
    *,
    block_id: str,
    action: LibraryAction,
    ctx: dict[str, object],
) -> NoteLibrary:
    """Return the next library. Raises LibraryRejected and writes nothing."""
    spec = _spec(block_id)
    if spec is None:
        raise LibraryRejected("unknown note block")
    if not spec.controllable:
        if spec.kind == "always":
            raise LibraryRejected("this note is always included")
        if spec.kind == "trial_balance":
            raise LibraryRejected("this note follows the trial balance")
        raise LibraryRejected("this note is changed one block at a time")
    row = _row(spec, ctx, library, parent_pending=_parent_pending(ctx))
    omitted = set(library.omitted)
    added = set(library.added)
    if action == "omit":
        if not row.can_omit:
            _refuse_control(row, "omit")
        omitted.add(block_id)
        added.discard(block_id)
    elif action == "restore":
        if not row.can_restore:
            _refuse_control(row, "restore")
        omitted.discard(block_id)
    elif action == "add":
        if not row.can_add:
            _refuse_control(row, "add")
        added.add(block_id)
        omitted.discard(block_id)
    else:
        if not row.can_remove:
            _refuse_control(row, "remove")
        added.discard(block_id)
    amounts = library.amounts
    names = library.names
    if action == "remove":
        amounts = tuple(pair for pair in amounts if pair[0] != block_id)
        names = tuple(pair for pair in names if pair[0] != block_id)
    return NoteLibrary(
        tuple(sorted(omitted)),
        tuple(sorted(added)),
        amounts,
        names,
        library.splits,
    )


def library_notices(
    ctx: dict[str, object],
    library: NoteLibrary,
) -> tuple[ReconciliationCheck, ...]:
    """NOTICE checks. None of these block FINAL."""
    pending_parent = _parent_pending(ctx)
    omitted_titles: list[str] = []
    added_titles: list[str] = []
    blank_titles: list[str] = []
    for spec in _catalogue():
        if not spec.controllable:
            continue
        reason = _reason(spec, ctx, library, parent_pending=pending_parent)
        if reason == "omitted":
            omitted_titles.append(spec.title)
        elif reason == "added":
            added_titles.append(spec.title)
            if spec.placeholder_key is not None:
                blank_titles.append(spec.title)
    notices: list[ReconciliationCheck] = []
    if omitted_titles:
        notices.append(
            ReconciliationCheck(
                code="V-NOTE-001",
                severity="NOTICE",
                passed=False,
                message="Omitted as immaterial: "
                + ", ".join(sorted(omitted_titles))
                + ".",
            )
        )
    if added_titles:
        notices.append(
            ReconciliationCheck(
                code="V-NOTE-002",
                severity="NOTICE",
                passed=False,
                message=(
                    "Added by the preparer: " + ", ".join(sorted(added_titles)) + "."
                ),
            )
        )
    if blank_titles:
        notices.append(
            ReconciliationCheck(
                code="V-NOTE-003",
                severity="NOTICE",
                passed=False,
                message=(
                    ", ".join(sorted(blank_titles)) + ": particulars are not recorded."
                ),
            )
        )
    return tuple(notices)


def include_policy(
    policy_id: str,
    predicate: str,
    ctx: dict[str, object],
    library: NoteLibrary,
) -> bool:
    """Whether this policy paragraph prints. Unanswered policies stay out."""
    kind = _predicate_kind(predicate)
    if kind == "always":
        return True
    state = _predicate_state(predicate, ctx)
    if state == "unanswered":
        return False
    if kind == "trial_balance":
        return state == "yes"
    if state == "yes":
        return policy_id not in library.omitted
    return policy_id in library.added


def related_party_override(
    ctx: dict[str, object],
    library: NoteLibrary,
) -> Literal["keep", "drop", "force"]:
    spec = _spec(_RELATED_PARTY)
    if spec is None:
        return "keep"
    reason = _reason(spec, ctx, library, parent_pending=False)
    if reason == "omitted":
        return "drop"
    if reason == "added":
        return "force"
    return "keep"


def commitment_print(
    template: dict[str, object],
    ctx: dict[str, object],
    library: NoteLibrary,
) -> CommitmentPrint:
    """Pending line, the blocks that print, or no commitments note."""
    condition = template.get("includeWhen")
    if not isinstance(condition, str):
        raise LibraryRejected("commitments note has no includeWhen")
    if _any_unanswered(condition, ctx):
        return CommitmentPrint("pending", ())
    printed: list[PrintedBlock] = []
    for spec in _catalogue():
        if spec.parent != _COMMITMENT_PARENT or spec.placeholder_key is None:
            continue
        reason = _reason(spec, ctx, library, parent_pending=False)
        if reason not in {"disclosure_yes", "omitted", "added"}:
            continue
        if reason == "omitted":
            continue
        # The pack ``blocks`` strings are internal checklist labels
        # (``1AD.28 — ...``). The printed heading is the plain catalogue title.
        printed.append(
            PrintedBlock(
                block_id=spec.block_id,
                title=spec.title,
                heading=spec.title,
                placeholder_key=spec.placeholder_key,
                added=reason == "added",
            )
        )
    if not printed:
        return CommitmentPrint("absent", ())
    return CommitmentPrint("blocks", tuple(printed))


def effective_ids(
    ctx: dict[str, object],
    library: NoteLibrary,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Ids that changed the print, for the statement payload."""
    pending_parent = _parent_pending(ctx)
    omitted: list[str] = []
    added: list[str] = []
    for spec in _catalogue():
        if not spec.controllable:
            continue
        reason = _reason(spec, ctx, library, parent_pending=pending_parent)
        if reason == "omitted":
            omitted.append(spec.block_id)
        elif reason == "added":
            added.append(spec.block_id)
    return tuple(omitted), tuple(added)


def _refuse_control(row: LibraryRow, action: str) -> None:
    if row.reason == "unanswered":
        raise LibraryRejected("this note is waiting for a disclosure answer")
    if action == "omit":
        raise LibraryRejected("this block is not included")
    if action == "add":
        raise LibraryRejected("this block is already included")
    if action == "restore":
        raise LibraryRejected("this block is not omitted")
    raise LibraryRejected("this block was not added")


def _row(
    spec: BlockSpec,
    ctx: dict[str, object],
    library: NoteLibrary,
    *,
    parent_pending: bool,
) -> LibraryRow:
    reason = _reason(spec, ctx, library, parent_pending=parent_pending)
    sentence = _sentence(spec, reason, ctx)
    controllable = spec.controllable and not parent_pending
    charge = posted_charge(library, spec.block_id)
    return LibraryRow(
        block_id=spec.block_id,
        title=spec.title,
        reason=reason,
        sentence=sentence,
        can_omit=controllable and reason == "disclosure_yes",
        can_restore=controllable and reason == "omitted",
        can_add=controllable and reason == "disclosure_no",
        can_remove=controllable and reason == "added",
        kind=spec.row_kind,
        note_class=spec.note_class,
        note_class_label=class_label(spec.note_class),
        posted_amount=None if charge is None else format(charge, "f"),
        posted_name=_posted_name(library, spec.block_id),
    )


def _reason(
    spec: BlockSpec,
    ctx: dict[str, object],
    library: NoteLibrary,
    *,
    parent_pending: bool,
) -> ReasonName:
    if spec.kind == "always":
        return "always"
    if spec.parent == _COMMITMENT_PARENT and parent_pending:
        return "unanswered"
    state = _predicate_state(spec.predicate, ctx)
    if spec.kind == "trial_balance":
        return "trial_balance"
    if state == "unanswered":
        return "unanswered"
    if state == "yes":
        if spec.controllable and spec.block_id in library.omitted:
            return "omitted"
        return "disclosure_yes"
    if spec.controllable and spec.block_id in library.added:
        return "added"
    return "disclosure_no"


def _sentence(spec: BlockSpec, reason: ReasonName, ctx: dict[str, object]) -> str:
    if spec.block_id in _OPTIONAL_FOR_SMALL_ENTITY:
        if reason == "added":
            return "This note is optional for a small entity. Added by the preparer."
        return (
            "This note is optional for a small entity and is left out "
            "until the practice adds it."
        )
    if reason == "always":
        return "This note is always included."
    if reason == "trial_balance":
        label = _balance_label(spec, ctx)
        state = _predicate_state(spec.predicate, ctx)
        if state == "yes":
            return f"Included because {label} has a balance."
        return f"Left out because {label} has no balance."
    question = _question(spec, ctx)
    if reason == "disclosure_yes":
        return f"Included because the answer to “{question}” is Yes."
    if reason == "unanswered":
        return f"Waiting for an answer to “{question}”."
    if reason == "disclosure_no":
        return f"Left out because the answer to “{question}” is No."
    if reason == "omitted":
        return f"Omitted as immaterial. The answer to “{question}” is still Yes."
    return f"Added by the preparer. The answer to “{question}” is No."


def _question(spec: BlockSpec, ctx: dict[str, object]) -> str:
    questions = _questions()
    for flag in spec.question_flags:
        if ctx.get(flag) is None:
            return questions.get(flag, flag)
    for flag in spec.question_flags:
        value = ctx.get(flag)
        if value is True:
            return questions.get(flag, flag)
    if spec.question_flags:
        return questions.get(spec.question_flags[0], spec.question_flags[0])
    return spec.title


def _balance_label(spec: BlockSpec, ctx: dict[str, object]) -> str:
    labels = _reason_labels()
    names = [name for name in _predicate_names(spec.predicate) if name in DERIVED]
    for name in names:
        state = _predicate_state(f"{name} != 0", ctx)
        if state == "yes":
            return labels.get(name, name)
    if names:
        return labels.get(names[0], names[0])
    return spec.title


def _parent_pending(ctx: dict[str, object]) -> bool:
    spec = _spec(_COMMITMENT_PARENT)
    if spec is None:
        return False
    return _any_unanswered(spec.predicate, ctx)


def _predicate_state(
    predicate: str,
    ctx: dict[str, object],
) -> Literal["yes", "no", "unanswered"]:
    if predicate == "always":
        return "yes"
    if _any_unanswered(predicate, ctx):
        return "unanswered"
    try:
        affirmed = evaluate(predicate, ctx)
    except Unanswered:
        return "unanswered"
    return "yes" if affirmed else "no"


def _any_unanswered(predicate: str, ctx: dict[str, object]) -> bool:
    if predicate == "always":
        return False
    return any(ctx.get(name) is None for name in _predicate_names(predicate))


def _predicate_names(predicate: str) -> tuple[str, ...]:
    return tuple(name for name in _NAME.findall(predicate) if name not in _KEYWORDS)


def _predicate_kind(predicate: str) -> Literal["always", "trial_balance", "disclosure"]:
    if predicate == "always":
        return "always"
    names = _predicate_names(predicate)
    if names and all(name in DERIVED for name in names):
        return "trial_balance"
    return "disclosure"


def _spec(block_id: str) -> BlockSpec | None:
    for spec in _catalogue():
        if spec.block_id == block_id:
            return spec
    return None


def _with_amount(library: NoteLibrary, block_id: str, amount: Decimal) -> NoteLibrary:
    kept = tuple(pair for pair in library.amounts if pair[0] != block_id)
    return NoteLibrary(
        library.omitted,
        library.added,
        tuple(sorted((*kept, (block_id, amount)))),
        library.names,
        library.splits,
    )


def _with_name(library: NoteLibrary, key: str, name: str | None) -> NoteLibrary:
    kept = tuple(pair for pair in library.names if pair[0] != key)
    names = kept if name is None else tuple(sorted((*kept, (key, name))))
    return NoteLibrary(
        library.omitted, library.added, library.amounts, names, library.splits
    )


def _amounts(raw: object) -> tuple[tuple[str, Decimal], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise LibraryRejected("note library is unreadable")
    parsed: list[tuple[str, Decimal]] = []
    for key, value in raw.items():
        if not isinstance(key, str) or key not in _POSTED_CHARGES:
            raise LibraryRejected("note library is unreadable")
        if isinstance(value, bool) or isinstance(value, float):
            raise LibraryRejected("note library is unreadable")
        if isinstance(value, int):
            text = str(value)
        elif isinstance(value, Decimal):
            text = format(value, "f")
        elif isinstance(value, str):
            text = value
        else:
            raise LibraryRejected("note library is unreadable")
        parsed.append((key, _parse_posted_amount(text)))
    return tuple(sorted(parsed))


def _parse_posted_amount(value: str) -> Decimal:
    """A posted charge in cents. A blank is refused. Floats never arrive here."""
    cleaned = (
        value.strip()
        .replace(",", "")
        .replace("€", "")
        .replace("£", "")
        .replace("$", "")
        .replace(" ", "")
    )
    if not cleaned or any(char in cleaned for char in "eE"):
        raise LibraryRejected("posted charge must be a decimal amount")
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise LibraryRejected("posted charge must be a decimal amount") from exc
    cents = amount.quantize(_CENTS, rounding=ROUND_HALF_UP)
    if cents != amount:
        raise LibraryRejected("posted charge must be in cents")
    return cents


def _splits(raw: object) -> tuple[LineSplit, ...]:
    """A breakdown of face lines. Floats are refused. A blank list is empty."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > 8:
        raise LibraryRejected("note library is unreadable")
    parsed: list[LineSplit] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"line", "amount", "particular"}:
            raise LibraryRejected("note library is unreadable")
        line = item.get("line")
        if not isinstance(line, str):
            raise LibraryRejected("note library is unreadable")
        label = line.strip()
        if not label or len(label) > 80 or label in seen:
            raise LibraryRejected("note library is unreadable")
        seen.add(label)
        amount_raw = item.get("amount")
        if isinstance(amount_raw, bool) or isinstance(amount_raw, float):
            raise LibraryRejected("note library is unreadable")
        if isinstance(amount_raw, int):
            amount_text = str(amount_raw)
        elif isinstance(amount_raw, str):
            amount_text = amount_raw
        else:
            raise LibraryRejected("note library is unreadable")
        particular = item.get("particular")
        if not isinstance(particular, str):
            raise LibraryRejected("note library is unreadable")
        text = _parse_party_name(particular, limit=_PARTICULAR_LIMIT)
        if text is None:
            raise LibraryRejected("each line needs a particular")
        parsed.append(LineSplit(label, _parse_posted_amount(amount_text), text))
    return tuple(parsed)


def _names(raw: object) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise LibraryRejected("note library is unreadable")
    parsed: list[tuple[str, str]] = []
    for key, value in raw.items():
        if key == _CONTROLLING_PARTY:
            limit = _NAME_LIMIT
        elif (
            key == _FAIR_VALUE_DESIGNATION
            or key == _FORMAT_COMBINED
            or key == _SET_OFF
            or key in _AMOUNT_AND_PARTICULAR
        ):
            limit = _PARTICULAR_LIMIT
        else:
            raise LibraryRejected("note library is unreadable")
        if not isinstance(value, str):
            raise LibraryRejected("note library is unreadable")
        name = _parse_party_name(value, limit=limit)
        if name is None:
            raise LibraryRejected("note library is unreadable")
        parsed.append((key, name))
    return tuple(sorted(parsed))


def _parse_party_name(value: str, *, limit: int = _NAME_LIMIT) -> str | None:
    text = value.strip()
    if not text:
        return None
    if any(ord(char) < 32 for char in text) or len(text) > limit:
        raise LibraryRejected("this text cannot be stored")
    return text


def _id_list(raw: object) -> list[str]:
    if not isinstance(raw, list):
        raise LibraryRejected("note library is unreadable")
    seen: set[str] = set()
    ids: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item in seen:
            raise LibraryRejected("note library is unreadable")
        seen.add(item)
        ids.append(item)
    return ids


@lru_cache(maxsize=1)
def _catalogue() -> tuple[BlockSpec, ...]:
    directory = pack_dir()
    notes = _note_templates(directory)
    questions = _questions()
    labels = _reason_labels()
    del questions, labels
    rows: list[BlockSpec] = []
    for code in (
        "N0_ENTITY",
        "N1_POLICIES",
        "N2_FA",
        "N3_DEBTORS",
        "N4_CREDITORS",
        "N5_LOANS",
        "N6_CAPITAL",
        "N7_RPT",
        "N8_EMPLOYEES",
        "N9_COMMITMENTS",
    ):
        template = notes[code]
        condition = template.get("includeWhen")
        if not isinstance(condition, str) or not condition:
            raise LibraryRejected(f"note {code} has no includeWhen")
        kind = _predicate_kind(condition)
        title = _plain_title(template.get("title"), code)
        flags = tuple(
            name for name in _predicate_names(condition) if name in ANSWER_FLAGS
        )
        rows.append(
            BlockSpec(
                block_id=code,
                title=title,
                kind=kind,
                predicate=condition,
                question_flags=flags,
                placeholder_key=None,
                pack_heading=None,
                controllable=code == _RELATED_PARTY,
                parent=None,
                note_class=note_class_for(code),
                row_kind="Note",
            )
        )
        if code == "N1_POLICIES":
            rows.extend(_policy_specs())
        if code == _COMMITMENT_PARENT:
            headings = template.get("blocks")
            pack_headings = headings if isinstance(headings, dict) else {}
            for block_id, title, predicate, flag_names in _COMMITMENT_SPECS:
                heading = pack_headings.get(block_id)
                rows.append(
                    BlockSpec(
                        block_id=block_id,
                        title=title,
                        kind="disclosure",
                        predicate=predicate,
                        question_flags=flag_names,
                        placeholder_key=block_id,
                        pack_heading=heading if isinstance(heading, str) else None,
                        controllable=True,
                        parent=_COMMITMENT_PARENT,
                        note_class=note_class_for(_COMMITMENT_PARENT),
                        row_kind="Note",
                    )
                )
    rows.append(
        BlockSpec(
            block_id=_TAXATION_NOTE,
            title="Taxation",
            kind="disclosure",
            predicate="false",
            question_flags=(),
            placeholder_key=None,
            pack_heading=None,
            controllable=True,
            parent=None,
            note_class="other",
            row_kind="Note",
        )
    )
    rows.append(
        BlockSpec(
            block_id=_STOCKS_CARRYING_AMOUNT,
            title="Stocks carrying amount",
            kind="disclosure",
            predicate="false",
            question_flags=(),
            placeholder_key=None,
            pack_heading=None,
            controllable=True,
            parent="N1_POLICIES",
            note_class="policies",
            row_kind="Policy",
        )
    )
    rows.append(
        BlockSpec(
            block_id=_DEFINED_CONTRIBUTION_PENSION,
            title="Defined-contribution pension",
            kind="disclosure",
            predicate="false",
            question_flags=(),
            placeholder_key=None,
            pack_heading=None,
            controllable=True,
            parent=None,
            note_class="other",
            row_kind="Note",
        )
    )
    rows.append(
        BlockSpec(
            block_id=_GOVERNMENT_GRANT,
            title="Government grants",
            kind="disclosure",
            predicate="false",
            question_flags=(),
            placeholder_key=None,
            pack_heading=None,
            controllable=True,
            parent=None,
            note_class="other",
            row_kind="Note",
        )
    )
    rows.append(
        BlockSpec(
            block_id=_PROVISIONS,
            title="Provisions other than tax",
            kind="disclosure",
            predicate="false",
            question_flags=(),
            placeholder_key=None,
            pack_heading=None,
            controllable=True,
            parent=None,
            note_class="other",
            row_kind="Note",
        )
    )
    rows.append(
        BlockSpec(
            block_id=_DEFERRED_TAX,
            title="Deferred tax",
            kind="disclosure",
            predicate="false",
            question_flags=(),
            placeholder_key=None,
            pack_heading=None,
            controllable=True,
            parent=None,
            note_class="other",
            row_kind="Note",
        )
    )
    return tuple(rows)


def _policy_specs() -> tuple[BlockSpec, ...]:
    specs: list[BlockSpec] = []
    for policy in _load_policies():
        policy_id = policy.get("id")
        predicate = policy.get("appliesWhen")
        title = policy.get("title")
        if not isinstance(policy_id, str) or not isinstance(predicate, str):
            raise LibraryRejected("pack policy is malformed")
        if not isinstance(title, str) or not title.strip():
            raise LibraryRejected("pack policy has no title")
        kind = _predicate_kind(predicate)
        flags = tuple(
            name for name in _predicate_names(predicate) if name in ANSWER_FLAGS
        )
        specs.append(
            BlockSpec(
                block_id=policy_id,
                title=title.strip(),
                kind=kind,
                predicate=predicate,
                question_flags=flags,
                placeholder_key=None,
                pack_heading=None,
                controllable=kind == "disclosure",
                parent="N1_POLICIES",
                note_class="policies",
                row_kind="Policy",
            )
        )
    return tuple(specs)


def _plain_title(raw: object, code: str) -> str:
    if isinstance(raw, str):
        text = raw.strip()
        if ". " in text and text.split(".", 1)[0].isdigit():
            return text.split(". ", 1)[1]
        if text:
            return text
    return code


def _note_templates(directory: object) -> dict[str, dict[str, object]]:
    from pathlib import Path

    notes_dir = Path(str(directory)) / "notes"
    templates: dict[str, dict[str, object]] = {}
    for path in sorted(notes_dir.glob("*.json")):
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            templates[path.stem] = loaded
    return templates


def _load_policies() -> tuple[dict[str, object], ...]:
    path = pack_dir() / "policies.py"
    spec = importlib.util.spec_from_file_location(
        "findraft_note_library_policies", path
    )
    if spec is None or spec.loader is None:
        raise LibraryRejected("pack policies are missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    policies = getattr(module, "POLICIES", None)
    if not isinstance(policies, list):
        raise LibraryRejected("pack policies are missing")
    typed: list[dict[str, object]] = []
    for item in policies:
        if not isinstance(item, dict):
            raise LibraryRejected("pack policy is malformed")
        typed.append(item)
    return tuple(typed)


@lru_cache(maxsize=1)
def _questions() -> dict[str, str]:
    directory = pack_dir()
    found: dict[str, str] = {}
    checklist = json.loads(
        (directory / "disclosure-checklist.json").read_text(encoding="utf-8")
    )
    items = checklist.get("items") if isinstance(checklist, dict) else None
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            flag = item.get("flag")
            question = item.get("question")
            if (
                isinstance(flag, str)
                and flag not in found
                and isinstance(question, str)
                and question.strip()
            ):
                found[flag] = question.strip()
    extra = json.loads(
        (directory / "disclosure-questions.json").read_text(encoding="utf-8")
    )
    questions = extra.get("questions") if isinstance(extra, dict) else None
    if isinstance(questions, list):
        for item in questions:
            if not isinstance(item, dict):
                continue
            flag = item.get("flag")
            question = item.get("question")
            if isinstance(flag, str) and isinstance(question, str) and question.strip():
                found[flag] = question.strip()
    return found


@lru_cache(maxsize=1)
def _reason_labels() -> dict[str, str]:
    loaded = json.loads((pack_dir() / "reason-labels.json").read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise LibraryRejected("reason labels are missing")
    labels: dict[str, str] = {}
    for key, value in loaded.items():
        if isinstance(key, str) and isinstance(value, str):
            labels[key] = value
    return labels
