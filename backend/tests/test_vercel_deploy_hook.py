"""Deploy hook retries only on 429 or 5xx, and not when the commit is already deploying."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import vercel_deploy_hook as hook  # noqa: E402


def test_only_429_and_5xx_are_retried() -> None:
    assert hook.retryable(429) is True
    assert hook.retryable(500) is True
    assert hook.retryable(503) is True
    assert hook.retryable(200) is False
    assert hook.retryable(404) is False
    assert hook.retryable(400) is False


def test_project_id_comes_from_the_hook_url() -> None:
    url = "https://api.vercel.com/v1/integrations/deploy/prj_abc/hk_def"
    assert hook.project_id_from_hook(url) == "prj_abc"


def test_a_matching_deployment_is_recognised() -> None:
    payload = {
        "deployments": [
            {"meta": {"githubCommitSha": "abc123def456"}},
            {"gitSource": {"sha": "other"}},
        ]
    }
    assert hook.deployment_for_sha(payload, "abc123def456") is True
    assert hook.deployment_for_sha(payload, "missing") is False


def test_live_page_sha_matches() -> None:
    html = '<meta name="kastree-git-sha" content="abc123def456">'
    assert hook.live_sha_matches(html, "abc123def456") is True
    assert hook.live_sha_matches("<html></html>", "abc123def456") is False


def test_success_posts_once() -> None:
    posts = {"n": 0}

    def post() -> tuple[int, str]:
        posts["n"] += 1
        return 201, "{}"

    result = hook.post_hook(post, lambda: False, lambda _seconds: None, backoff=(5,))
    assert result.status == 201
    assert result.attempts == 1
    assert result.skipped_retry is False
    assert posts["n"] == 1


def test_429_does_not_post_again_when_the_commit_is_already_deploying() -> None:
    posts = {"n": 0}
    slept: list[float] = []

    def post() -> tuple[int, str]:
        posts["n"] += 1
        return 429, "rate"

    result = hook.post_hook(post, lambda: True, slept.append, backoff=(5, 15))
    assert result.skipped_retry is True
    assert result.attempts == 1
    assert posts["n"] == 1
    assert slept == []


def test_5xx_retries_with_backoff_until_accepted() -> None:
    statuses = iter((503, 503, 201))
    slept: list[float] = []

    def post() -> tuple[int, str]:
        return next(statuses), ""

    result = hook.post_hook(
        post, lambda: False, slept.append, backoff=(5, 15, 45)
    )
    assert result.status == 201
    assert result.attempts == 3
    assert slept == [5, 15]


def test_other_client_errors_are_not_retried() -> None:
    posts = {"n": 0}

    def post() -> tuple[int, str]:
        posts["n"] += 1
        return 404, "missing"

    result = hook.post_hook(post, lambda: False, lambda _seconds: None, backoff=(5,))
    assert result.status == 404
    assert result.attempts == 1
    assert posts["n"] == 1


def test_retries_stop_after_the_backoff_is_used() -> None:
    posts = {"n": 0}

    def post() -> tuple[int, str]:
        posts["n"] += 1
        return 500, "down"

    result = hook.post_hook(post, lambda: False, lambda _seconds: None, backoff=(5, 15))
    assert result.status == 500
    assert result.attempts == 3
    assert result.skipped_retry is False
    assert posts["n"] == 3
