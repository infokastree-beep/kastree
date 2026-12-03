# Infrastructure — design

Status: **approved**. Part 2 is not written. Part 3 is not a repository change.

No engine change. Golden figures stay 455812.00 net assets and 157650.00 profit.

## Part 1 — four pull requests

Pull-request tests already run. These four changes are separate pull requests. None of them is a migration.

**Production-image smoke.** A workflow of its own, and not a required check. It builds `infra/docker/Dockerfile.backend` and runs that image with nothing from the checkout mounted. The smoke talks to it over HTTP as `findraft` (`NOSUPERUSER`, `NOBYPASSRLS`). Fonts are named in the Dockerfile. Each contents entry is compared with the page that heading is actually on. An unacknowledged practice receives 403. Another practice's row is not returned. A second finalise, with a new idempotency key, is refused.

**Deploy hook.** Retry the production deploy hook only on HTTP 429 or 5xx, with backoff. Before a retry, if a deployment for that commit already exists, do not POST again.

**Unmerged commits.** A scheduled job lists commits that are on open pull-request branches and are not on `main`. The check that the live site serves the pushed SHA is a warning, not a failure.

**OpenAI missing key.** Variance commentary, business health, and Copilot construct the client inside the existing failure handler. The log line stays. The reader sees "commentary unavailable".

## Part 2 — Product 1 policies

Deferred. Recorded in `docs/tracked-gaps.md` as: all Product 1 policies in one migration with a guard, if ever. Do not write that migration. Production stays on revision `o1p2q3r4s5`.

`clients_org_isolation` and `companies_org_isolation` still cast `current_setting('app.current_org_id')` to uuid with no `NULLIF`. An empty setting raises `invalid input syntax for type uuid: ""`. That failure is loud. A `NULLIF` form on its own would match no rows, so an UPDATE or DELETE would report success and write nothing. The other Product 1 policies use the same bare cast, including trial balances, mappings, statements, users, notifications, and `organisations_self_isolation`. If this is ever changed, every one of those policies moves in the same migration, and a guard asserts `app.current_org_id` is set before any write. A test covers the write routes as `findraft`.

## Part 3 — account ownership

No repository change. A new Pro project on the business account already builds from this repo. Do not transfer the current Vercel project. The owner tests sign-in on a staging hostname of the new project, then moves `www.kastree.ie` and `kastree.ie`. Rollback is to point both hostnames back at the current project. The `.ie` registrant change and Google Workspace stay deferred.

## Migration

None. Part 2 is not a revision in this design.
