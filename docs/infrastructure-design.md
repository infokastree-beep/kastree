# Infrastructure — design

Status: **waiting for approval**. Nothing in this document is built.

Item 18 has three parts. Pull-request tests are already running. The Product 1 row-level security change is a migration, and this pull request does not contain that revision. The account items are ownership work outside the repository.

No engine change. Golden figures stay 455812.00 net assets and 157650.00 profit.

## Part 1 — pull-request tests

Leave this as it is.

`.github/workflows/pr-tests.yml` already starts Postgres 15. The backend job migrates and runs pytest. The parity job migrates as the postgres superuser, provisions `findraft` as `LOGIN NOSUPERUSER NOBYPASSRLS`, and runs the files in `backend/scripts/parity_http_tests.txt`. The frontend test scripts, `ruff check app`, and `mypy --strict` on `backend/mypy_clean_modules.txt` already fail the pull request when they fail. A push to `main` already runs `verify-production-frontend.yml` against www.kastree.ie.

There is no further change in this part.

## Part 2 — Product 1 policies cast an empty org id

This part is a migration. It is not written here. Production stays on revision `o1p2q3r4s5` until that revision is approved and applied.

`clients_org_isolation` uses `org_id = current_setting('app.current_org_id')::UUID`. `companies_org_isolation` uses the same cast inside the client lookup. There is no `NULLIF`. `set_config('app.current_org_id', ..., true)` is transaction-local, so `commit()` leaves the setting as `''`. The next statement on that connection raises `invalid input syntax for type uuid: ""`.

Newer tables use `NULLIF(current_setting('app.current_org_id', true), '')::uuid`, which matches no rows when the setting is missing or empty. `audit_logs_org_isolation` already uses that form. `organisations_self_isolation` stays the strict cast. An earlier attempt to broaden that policy was rejected, and this design leaves it unchanged.

The proposed migration, when it is approved as its own pull request, replaces the cast on these two policies only:

- `clients_org_isolation`: `org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid`
- `companies_org_isolation`: the same expression in the client lookup

`USING` and `WITH CHECK` both use that expression where the policy has a check. An empty or missing org id then matches no rows. A connection that forgot to set the org id updates zero rows and continues. That is the behaviour change. Application queries still filter by `org_id`. No `GRANT ALL`. No new table and no new column.

The same bare cast remains on the other Product 1 policies, including `trial_balances_org_isolation`, `account_mappings_org_isolation`, the statement and variance child policies, `users`, `notifications`, `archived_records`, `subscription_events`, `organisations_self_isolation`, and `copilot_turns_org_isolation`. Those stay as they are in this part. Widening the replacement to them is a separate choice, because a partial replacement leaves the raise on any statement that touches a policy this part does not change.

Tests for the migration, when it is written: as `findraft` with `NOBYPASSRLS`, a transaction that sets the org id and commits, then selects from `clients` and `companies` on the same connection, returns no rows. A transaction that sets the org id and selects before commit still returns that org's rows. Another org's id still returns no rows.

## Part 3 — account ownership

These are account actions. There is no repository change.

- Vercel project transfer. The Hobby plan allows one member, so a transfer to the business account needs Pro for the time the two members share the team. www.kastree.ie stays live on the current project.
- `kastree.ie` registrant. The registration stays on the original account until a .ie registrant change, which needs identity verification.
- Google Workspace for `@kastree.ie`. Deferred until the business name is settled. It is a mailbox change for GitHub, Clerk, and `PLATFORM_ADMIN_EMAILS`, done as its own task with proof that the old address loses `/admin` and the new address gains it.

## Migration

Part 2 needs a new Alembic revision. This design does not add it. Parts 1 and 3 need no revision.
