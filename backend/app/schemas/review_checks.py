"""On-request review checks. Results are read-only."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ReviewStatus = Literal["pass", "notice", "blocker"]
ReviewGroup = Literal["arithmetic", "agreement", "disclosures"]


class ReviewWorkingLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    amount: str


class ReviewFixOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section: str
    note: str | None = None
    anchor: str | None = None


class ReviewResultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    group: ReviewGroup
    status: ReviewStatus
    title: str
    detail: str
    working: list[ReviewWorkingLine] = Field(default_factory=list)
    sum: str | None = None
    difference: str | None = None
    how_to: str | None = None
    example: str | None = None
    wording_status: str | None = None
    fix: ReviewFixOut | None = None


class ReviewRunOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ran_by: str | None = None
    ran_at: datetime | None = None


class ReviewChecksResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    last_run: ReviewRunOut
    results: list[ReviewResultOut]
    wording_banner: str


def _group(value: str) -> ReviewGroup:
    if value == "arithmetic":
        return "arithmetic"
    if value == "agreement":
        return "agreement"
    if value == "disclosures":
        return "disclosures"
    raise ValueError("review group is unknown")


def _status(value: str) -> ReviewStatus:
    if value == "pass":
        return "pass"
    if value == "notice":
        return "notice"
    if value == "blocker":
        return "blocker"
    raise ValueError("review status is unknown")


def review_checks_response(report: object) -> ReviewChecksResponse:
    """Pack a review report. Amounts stay the engine decimals, as text."""
    from app.schemas.year_end import amount_text
    from app.services.review_checks import WORDING_BANNER, ReviewReport

    if not isinstance(report, ReviewReport):
        raise TypeError("review report is missing")
    return ReviewChecksResponse(
        last_run=ReviewRunOut(
            ran_by=report.last_run.ran_by,
            ran_at=report.last_run.ran_at,
        ),
        results=[
            ReviewResultOut(
                id=item.id,
                group=_group(item.group),
                status=_status(item.status),
                title=item.title,
                detail=item.detail,
                working=[
                    ReviewWorkingLine(label=line.label, amount=amount_text(line.amount))
                    for line in item.working
                ],
                sum=None if item.sum is None else amount_text(item.sum),
                difference=None
                if item.difference is None
                else amount_text(item.difference),
                how_to=item.how_to,
                example=item.example,
                wording_status=item.wording_status,
                fix=None
                if item.fix is None
                else ReviewFixOut(
                    section=item.fix.section,
                    note=item.fix.note,
                    anchor=item.fix.anchor,
                ),
            )
            for item in report.results
        ],
        wording_banner=WORDING_BANNER,
    )
