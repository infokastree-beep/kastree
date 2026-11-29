"""Pydantic Settings and environment variables."""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_env: str = "development"
    app_version: str = "0.1.0"

    # Deployed revision. Baked into the image at build time as GIT_SHA
    # (infra/docker/Dockerfile.backend) and/or provided by Railway at runtime as
    # RAILWAY_GIT_COMMIT_SHA. Surfaced via GET /health (git_sha field) and
    # GET /version so the running backend's exact revision is verifiable over
    # HTTP, mirroring the frontend's <meta name="kastree-git-sha"> tag.
    git_sha: str | None = None
    railway_git_commit_sha: str | None = None
    database_url: str = "postgresql+asyncpg://findraft:local@localhost/findraft_dev"
    database_url_sync: str = "postgresql://findraft:local@localhost/findraft_dev"

    # Clerk — production/request auth verifies session JWTs via JWKS (RS256 only).
    clerk_secret_key: str | None = None
    clerk_publishable_key: str | None = None
    clerk_webhook_secret: str | None = None
    # JWKS URL for Clerk RS256. When unset, derived from clerk_publishable_key.
    clerk_jwks_url: str | None = None
    # HS256 secret used ONLY by pytest (decode_test_hs256_token / make_access_token).
    # Never accepted by the live request auth path (decode_clerk_rs256_token).
    auth_jwt_secret: str = "findraft-dev-jwt-secret-change-me"
    auth_jwt_algorithm: str = "HS256"

    # Browser CORS — frontend origin(s) only (Product Spec §12 / Cursor Rules).
    # Comma-separated list, e.g. "http://127.0.0.1:43123,http://localhost:43123"
    cors_origins: str = "http://127.0.0.1:43123,http://localhost:43123"

    # Trial balance upload storage (local path). Override with UPLOAD_DIR env var —
    # e.g. mount a Railway volume at /data/uploads and set UPLOAD_DIR=/data/uploads.
    # S3 for TB files is a tracked gap; exports already use S3 below.
    upload_dir: str = "/tmp/findraft-uploads"

    # Object storage (S3 or R2). 30-day export deletion requires bucket lifecycle
    # via scripts/configure_s3_lifecycle.py — not put_object(Expires=...).
    s3_bucket: str = "findraft-uploads-dev"
    s3_region: str = "eu-west-1"
    s3_endpoint_url: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    export_file_ttl_days: int = 30
    export_signed_url_ttl_seconds: int = 3600

    def normalized_s3_endpoint_url(self) -> str | None:
        """Account-level R2/S3 endpoint URL (no bucket path).

        Railway/dashboard setups sometimes append ``/{bucket}`` to S3_ENDPOINT_URL;
        boto3 expects the account endpoint only and takes the bucket separately.
        """
        url = self.s3_endpoint_url
        if not url:
            return None
        base = url.rstrip("/")
        bucket_suffix = f"/{self.s3_bucket}"
        if base.endswith(bucket_suffix):
            return base[: -len(bucket_suffix)]
        return base

    # Stripe billing (§4.5). Webhook signature verification uses stripe_webhook_secret.
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_price_id_starter: str | None = None
    stripe_price_id_pro: str | None = None
    stripe_price_id_scale: str | None = None

    # Public site origin (emails, absolute links).
    frontend_base_url: str = "https://www.kastree.ie"

    # Public POST /waitlist — per-IP cap (in-memory, process-local).
    waitlist_rate_limit_per_ip_per_hour: int = 10

    # Resend — waitlist confirmation + founder notification emails (optional).
    resend_api_key: str | None = None
    # Verified sender in Resend (e.g. "Kastree <hello@kastree.ie>").
    # Defaults to Resend's onboarding address until your domain is verified.
    resend_from_email: str = "Kastree <onboarding@resend.dev>"
    # Founder inbox for new waitlist / signup alerts (optional; skip if unset).
    founder_notification_email: str | None = None

    # Platform admin allowlist — comma-separated emails and/or Clerk user ids (user_…)
    # permitted to access /admin in addition to require_roles("owner").
    # Production Product 2 (statutory year-ends) uses the same allowlist.
    platform_admin_emails: str = ""

    # When true, creating a trial-balance version queues parsing after the
    # 202 response. Tests turn this off and call the worker themselves so the
    # import is still pending when the response returns.
    tb_import_background: bool = True

    # Product 1 uploads are an in-process background task. A redeploy in the
    # gap after the 202 drops that task and leaves the trial balance pending.
    # The API process claims those rows on startup and about once a minute.
    # Tests turn the loop off and call the sweep themselves.
    pending_upload_sweep_enabled: bool = True
    pending_upload_sweep_seconds: int = 60

    # Observability — Sentry error tracking (optional; unset = disabled).
    sentry_dsn: str | None = None
    # Gated deliberate-error endpoint for verifying capture. When unset,
    # GET /sentry-debug always 404s. Set temporarily on Railway for a proof,
    # then clear.
    sentry_debug_token: str | None = None

    def resolved_git_sha(self) -> str:
        """Best available deployed commit SHA (build-baked, else Railway, else unknown)."""
        for candidate in (self.git_sha, self.railway_git_commit_sha):
            if (
                candidate
                and candidate.strip()
                and candidate.strip().lower() != "unknown"
            ):
                return candidate.strip()
        return "unknown"

    class Config:
        env_file = ".env"


settings = Settings()
