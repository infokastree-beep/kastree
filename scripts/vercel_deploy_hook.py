#!/usr/bin/env python3
"""POST the Vercel production deploy hook.

Retry only on HTTP 429 or 5xx, with backoff. Before each retry, if a
deployment for this commit already exists, do not POST again.

A deployment is one of:
- a Vercel API row whose git SHA is this commit (VERCEL_TOKEN), or
- www.kastree.ie already serving that SHA.

Other HTTP statuses are not retried. The hook URL is never printed.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

BACKOFF_SECONDS = (5, 15, 45)
_SHA = re.compile(
    r'<meta\s+(?:name=["\']kastree-git-sha["\']\s+content=["\']([0-9a-fA-F]{7,40})["\']'
    r'|content=["\']([0-9a-fA-F]{7,40})["\']\s+name=["\']kastree-git-sha["\'])',
    re.I,
)


@dataclass(frozen=True)
class HookResult:
    status: int
    attempts: int
    skipped_retry: bool
    body: str


def retryable(status: int) -> bool:
    """Only a rate limit or a server error is worth another POST."""
    return status == 429 or 500 <= status <= 599


def project_id_from_hook(url: str) -> str | None:
    parts = url.rstrip("/").split("/")
    for index, part in enumerate(parts):
        if part == "deploy" and index + 1 < len(parts):
            return parts[index + 1]
    return None


def sha_matches(found: str, expected: str) -> bool:
    left = found.strip().lower()
    right = expected.strip().lower()
    if not left or not right:
        return False
    return left == right or left.startswith(right) or right.startswith(left)


def deployment_for_sha(payload: object, sha: str) -> bool:
    if not isinstance(payload, dict):
        return False
    rows = payload.get("deployments")
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict):
            continue
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        git = row.get("gitSource") if isinstance(row.get("gitSource"), dict) else {}
        found = str(
            meta.get("githubCommitSha")
            or git.get("sha")
            or meta.get("gitlabCommitSha")
            or ""
        )
        if sha_matches(found, sha):
            return True
    return False


def live_sha_matches(html: str, sha: str) -> bool:
    match = _SHA.search(html)
    if match is None:
        return False
    found = match.group(1) or match.group(2) or ""
    return sha_matches(found, sha)


def post_hook(
    post: Callable[[], tuple[int, str]],
    deployment_exists: Callable[[], bool],
    sleep: Callable[[float], None],
    *,
    backoff: tuple[int, ...] = BACKOFF_SECONDS,
) -> HookResult:
    """POST, then retry only while the status is retryable and no deployment exists."""
    waits = list(backoff)
    attempts = 0
    while True:
        status, body = post()
        attempts += 1
        if not retryable(status):
            return HookResult(status, attempts, False, body)
        if deployment_exists():
            return HookResult(status, attempts, True, body)
        if not waits:
            return HookResult(status, attempts, False, body)
        sleep(waits.pop(0))


def _read(url: str, token: str | None) -> tuple[int, str]:
    request = urllib.request.Request(url, method="GET")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError:
        return 0, ""


def _post(url: str) -> tuple[int, str]:
    request = urllib.request.Request(url, data=b"", method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _deployment_exists(hook_url: str, sha: str, site: str, token: str) -> bool:
    project_id = project_id_from_hook(hook_url)
    if token and project_id:
        api = (
            "https://api.vercel.com/v6/deployments"
            f"?projectId={project_id}&limit=20&target=production"
        )
        status, body = _read(api, token)
        if status == 200:
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                payload = None
            if deployment_for_sha(payload, sha):
                return True
    status, html = _read(site.rstrip("/") + "/", None)
    return status == 200 and live_sha_matches(html, sha)


def main() -> int:
    hook = os.environ.get("VERCEL_DEPLOY_HOOK_URL", "").strip()
    sha = os.environ.get("EXPECTED_SHA", "").strip()
    site = os.environ.get("VERCEL_SITE_URL", "https://www.kastree.ie").strip()
    token = os.environ.get("VERCEL_TOKEN", "").strip()
    response_path = os.environ.get(
        "HOOK_RESPONSE_FILE", "/tmp/vercel_hook_response.json"
    )
    if not hook:
        print("VERCEL_DEPLOY_HOOK_URL is not set")
        return 2
    if not sha:
        print("EXPECTED_SHA is not set")
        return 2

    result = post_hook(
        lambda: _post(hook),
        lambda: _deployment_exists(hook, sha, site, token),
        time.sleep,
    )
    with open(response_path, "w", encoding="utf-8") as handle:
        handle.write(result.body)
    print(f"status={result.status}")
    print(f"attempts={result.attempts}")
    print(f"skipped_retry={str(result.skipped_retry).lower()}")
    if result.skipped_retry:
        print("A deployment for this commit already exists. Not posting again.")
        return 0
    if 200 <= result.status < 300:
        print("Deploy hook accepted.")
        return 0
    if retryable(result.status):
        print(
            f"Deploy hook still HTTP {result.status} after {result.attempts} attempts.",
            file=sys.stderr,
        )
    else:
        print(
            f"Deploy hook returned HTTP {result.status}. Not retrying.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
