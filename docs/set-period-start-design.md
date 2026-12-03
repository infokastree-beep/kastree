# Set period start — design

Status: **approved and built**. Design #176, including the adopted-but-null repair.

Legacy trial balances can have a null `period_start`. Continuation refuses those with "This trial balance has no period start". This action records the start on that trial balance. It does not change amounts or mappings. An open adopted draft takes the same start on its year end. A final, locked, or frozen draft is refused.

No new column. No migration. No LLM. Python dates only. Golden figures stay 455812.00 net assets and 157650.00 profit, because the engine does not change.

## What is true today

`trial_balances.period_start` is a nullable date. `period_end` is required. An active row is unique per company and period end (`trial_balances_company_id_period_end_active_key`).

A new upload must send both dates. The API uses "Period start must be on or before period end." (400) and, when the inclusive span passes the 18-month anniversary, "This period is longer than 18 months. Statutory accounts will use these dates." (422). `period_longer_than_18_months` is that anniversary test: the end is on or after the start plus 18 calendar months.

`POST /trial-balances/{tb_id}/statutory-year-end` calls `continue_from_trial_balance`. A null start raises "This trial balance has no period start" before a year end is created. The Statutory tab renders that sentence in the `statutory-error` panel. A viewer and a member see the same sentence. There is no date field on it.

Re-adopt lists only complete trial balances that already have a start, and `readopt_trial_balance` returns the same sentence at 422 when a start is missing. The approved switch design says a null start is not a candidate and the correction is a new upload. This design is the exception for a row that already exists.

`findraft_year_ends.adopted_trial_balance_id` is the adoption. Continuation copies the trial balance dates onto the year end only after the start is present. `require_member_work` is owner, admin, and member. A viewer is 403, "You don't have permission to access this resource."

## The action

`POST /trial-balances/{tb_id}/period-start`

Body: `{ "period_start": "YYYY-MM-DD" }`. No other field.

Who: `require_member_work`. A viewer is 403 with the sentence above.

It sets `trial_balances.period_start`. When a year end has adopted this trial balance and none of its drafts is final, locked, or frozen, that year end's `period_start` is set in the same transaction. The draft row does not store the period. `period_end`, status, currency, `parsed_data`, `raw_data`, mappings, face dates, comparatives, and `prior_year_validated` stay as they are.

Dashboard and statement checks are rebuilt on the next read from the year-end column. A non-final dashboard does not keep a check snapshot. This action does not rebuild statements and does not write a snapshot. A final snapshot is refused, so it is not left describing a different period.

Response, dates only: `{ "period_start": "YYYY-MM-DD", "period_end": "YYYY-MM-DD" }`. No amounts, no account names, no file name.

Another organisation's id, a missing id, and a soft-deleted row are 404, "Trial balance not found".

## When it is refused

Each refusal writes nothing and writes no audit row.

1. An adopting year end has a draft whose status is final or locked, or whose `is_frozen` is true. 409: "This statutory draft is final, locked, or frozen. The period cannot be changed." Nothing is written. An open draft (status draft, not frozen) is repaired by this action. Re-adopt is unchanged and still refuses a null start.
2. `period_start` is already stored. 409: "This trial balance already has a period start." A second call does not overwrite it.
3. The start is after `period_end`. 400: "Period start must be on or before period end."
4. The span is longer than 18 months, using `period_longer_than_18_months`. 422: "This period is longer than 18 months. Statutory accounts will use these dates."
5. The resulting span is not contiguous with the company's other periods. 409, using the sentences below.

Other periods are the company's other year ends (the year ends that adopted this trial balance are left out, so the repair does not collide with its own period end), and its other non-deleted trial balances. A neighbour that is both a year end and a trial balance with the same period end uses the year-end sentence. A trial balance whose period end is already one of those other year ends is not checked a second time.

Year-end neighbours keep the re-adopt sentences:

- Same period end: "A statutory draft already exists for the period ending {period_end}. Open that draft."
- Overlap: "This period overlaps the statutory draft that ends on {other period_end}." A year end with a null start overlaps only when its period end falls inside the new span.
- Previous period, start is not the day after that period end: "This trial balance starts on {start}. The previous period ended on {previous end}. The next period must start on {day after}."
- Following period, its start is not the day after this period end: "This trial balance ends on {end}. The following period starts on {next start}. The following period must start on {day after}."

A trial balance neighbour that has no year end with that period end uses the same dates and these sentences:

- Overlap: "This period overlaps the trial balance that ends on {period_end}." A null start on that neighbour overlaps only when its period end falls inside the new span.
- Previous: the same "starts on / previous period ended / must start on" sentence.
- Following: the same "ends on / following period starts / must start on" sentence.

`first_financial_period` is read only on the year ends that adopted this trial balance. If any of them is marked as the first period and another period already ends earlier, the existing first-period 409 fires. An unadopted trial balance does not read the flag.

The pack effective date is not a refusal here. Upload already allows a start before 1 January 2026 for management accounts. Continuation still refuses that start for pack `frs102-1a-ie` `2024.09` with the existing pin sentence. Recording the date does not adopt the trial balance and does not pin a pack.

## Where it is shown

On the Statutory tab, inside the `statutory-error` panel, only when the panel text is "This trial balance has no period start" and the signed-in role is owner, admin, or member.

The sentence stays. Under it: a date field labelled "Period start" and a button "Set period start". A successful POST clears the error. The existing "Generate statutory draft" control stays; it is still the continuation call. A viewer sees the sentence and no field.

The same sentence and the same form are shown on Inputs, on the trial balance panel, when the adopted page's `period_start` is null, the role can edit, and `switch_refusal` is not the lock sentence. A locked, final, or frozen draft shows the sentence and no field. The re-adopt candidate list does not gain this control. A null start stays off that list.

## Audit

One `audit_logs` row through `append_audit_log`.

- action: `period_start_recorded`
- entity type: `trial_balance`
- entity id: the trial balance
- `old_value`: `{ "period_start": null, "period_end": "YYYY-MM-DD" }`
- `new_value`: `{ "period_start": "YYYY-MM-DD", "period_end": "YYYY-MM-DD" }`

When year ends were updated, both values also carry `year_end_period_start`, a map of year-end id to the old start (null) and the new start.

No amounts, no account names, no file name, no parsed rows.

## Adopted, with a null start

A draft that adopted a trial balance before the start was required, or through the same-period adopt route, can still have a null start. This action repairs that row when no draft on that year end is final, locked, or frozen. The trial balance start and the year end start are written together. The next dashboard read rebuilds V-CO-011 and the other company checks from the year-end column. Face dates in `report_setup` are not rewritten. Re-adopt still returns "This trial balance has no period start" and still hides a null start from the candidate list.

## Migration

None. `period_start` is already on `trial_balances`.

## Tests

- A member sets a null start. The column becomes that date. `period_end` and `parsed_data` are unchanged. One audit row has the null before and the date after, and no amount.
- A viewer is 403 and the column stays null.
- Another organisation is 404 and writes nothing.
- A start after the end is 400 and writes nothing.
- A span longer than 18 months is 422 with the existing sentence and writes nothing. The day before the anniversary is accepted.
- Overlap, a previous period that does not end the day before, and a following period that does not start the day after are each 409, against a year end and against another trial balance. The column stays null.
- An open draft that has adopted this trial balance stores the start on the trial balance and on the year end. `report_setup` stays null. The next dashboard read shows V-CO-011 passing from that year-end start. The audit row names the year end.
- A final draft, a locked draft, and a frozen draft are each 409 with the lock sentence. The trial balance start and the year end start stay null, and there is no audit row.
- A second POST, after the start is stored, is 409 and does not replace the date.
- The Statutory tab source shows "Set period start" in the block that renders "This trial balance has no period start", and does not show it for a viewer.
- Golden engine tests still report net assets 455812.00 and profit 157650.00.

## Least privilege

No `GRANT ALL`. No new table and no new column. The existing `trial_balances` update grant is enough. Queries filter by the caller's organisation. Cross-organisation access stays 404.
