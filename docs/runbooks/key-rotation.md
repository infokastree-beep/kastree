# Key rotation

The order we followed after the October 2026 incident (pre-launch checklist
item 4 in `docs/tracked-gaps.md`). Variable names only — **never** values.
Rotate one credential at a time and verify before moving to the next.

## Order and verification

### 1. OpenAI

- **Variables:** `OPENAI_API_KEY` (optional: `OPENAI_MODEL`, `OPENAI_FALLBACK_MODEL` — model names, not secrets).
- **Held by:** Railway backend service env. The key itself is issued in the OpenAI dashboard. A separate key is used as the Cloud Agent dev secret.
- **Verify:** `GET /health` returns `ok`; then a test upload whose account mapping exercises the LLM tie-breaker. LLM failures are fail-soft (statements generate without commentary), so also confirm commentary appears rather than relying on the absence of errors.

### 2. Stripe

- **Variables:** `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` (price IDs `STRIPE_PRICE_ID_STARTER` / `STRIPE_PRICE_ID_PRO` / `STRIPE_PRICE_ID_SCALE` are identifiers, not secrets, and do not rotate).
- **Held by:** Railway backend service env. Issued in the Stripe dashboard (the webhook secret belongs to the endpoint registration).
- **Verify:** `GET /health`; send a test event from the Stripe dashboard to the webhook endpoint and confirm a 200 and a new `subscription_events` row.

### 3. Clerk

- **Variables:** backend `CLERK_SECRET_KEY`, `CLERK_WEBHOOK_SECRET`, `CLERK_PUBLISHABLE_KEY`; frontend `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` (publishable, but must match the new instance keys).
- **Held by:** Railway backend service env (secret key, webhook secret) and Vercel frontend env (publishable key — redeploy the frontend after changing any `NEXT_PUBLIC_*` value so it is baked into the bundle).
- **Verify:** `GET /health`; sign in at the production sign-in page and confirm Clerk hydrates with no `origin_invalid` errors; confirm an org webhook event is accepted.

### 4. Cloudflare R2 (object storage for exports)

- **Variables:** `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `S3_ENDPOINT_URL` (`S3_BUCKET` is a name, not a secret).
- **Held by:** Railway backend service env. The R2 Account API token is minted in the Cloudflare dashboard — see the R2 token rotation section in `docs/tracked-gaps.md` (the token expires and needs a calendar reminder).
- **Verify:** a test upload, then generate an export and download it through the signed URL. A lapsed/wrong token fails loudly with the "Object storage credentials are not configured…" error.

### 5. Railway database (findraft role password)

- **Variables:** `DATABASE_URL`, `DATABASE_URL_SYNC` (the non-superuser `findraft` role). `DATABASE_SUPERUSER_URL` is admin-only for migrations/bootstrap and must never be set on the running service.
- **Held by:** Railway backend service env; the role password is changed on the Railway Postgres instance itself.
- **Verify:** `GET /health` — it checks the database connection and reports `revision_matches: true`; then a test upload and confirm the trial balance persists.

### 6. Resend

- **Variables:** `RESEND_API_KEY` (`RESEND_FROM_EMAIL` is an address, not a secret).
- **Held by:** Railway backend service env. Issued in the Resend dashboard.
- **Verify:** a test email — trigger a notification and confirm delivery to a founder/test mailbox.

### 7. GitHub token

- **Variables:** the fine-grained personal access token used for repository access (surfaced as `GITHUB_TOKEN` in agent environments), plus any GitHub Actions secrets that embed tokens (`VERCEL_TOKEN`, `VERCEL_DEPLOY_HOOK_URL`, `DOCKERHUB_TOKEN`).
- **Held by:** GitHub settings (fine-grained PAT) and the repository's Actions secrets.
- **Verify:** `gh auth status` reports a valid login; push a trivial branch and confirm CI runs; confirm Railway and Vercel still deploy from `infokastree-beep/kastree`.

## Never do

- **Never paste a credential value into chat**, an issue, a PR, a commit, or a log — anywhere outside the secret store that holds it. Reference variables by name only.
- **Never delete the only backup** (of the database, or the last working credential) during a rotation. Keep the old key valid until the new one is verified, then revoke the old one.
- Never set `DATABASE_SUPERUSER_URL` on the running backend service — the app must run as the non-superuser `findraft` role or RLS is silently bypassed.
- Never commit `.env` files; `.env.production.example` carries dummy values only.

After any rotation, log the event per the audit requirement in `.cursorrules`
§8.5 (secret rotation events go to `audit_logs`).
