#!/usr/bin/env python3
"""List commits on open pull-request branches that are not on main.

The list is the result. A non-empty list does not fail the run. A warning
is printed so a scheduled run is visible. Requires `gh` and a fetch of the
pull-request heads.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable


def render(rows: list[tuple[int, str, list[str]]]) -> str:
    """Markdown for the step summary. Each row is number, title, commit lines."""
    if not rows:
        return "No open pull request has a commit that is not on main.\n"
    lines = ["Commits on open pull-request branches that are not on main.", ""]
    for number, title, commits in rows:
        lines.append(f"### #{number} {title}")
        if not commits:
            lines.append("")
            lines.append("No commits beyond main.")
            lines.append("")
            continue
        lines.append("")
        for commit in commits:
            lines.append(f"- `{commit}`")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def commits_beyond_main(ref: str, log: Callable[[str], str]) -> list[str]:
    text = log(ref).strip()
    if not text:
        return []
    return [line for line in text.splitlines() if line.strip()]


def main() -> int:
    listed = subprocess.run(
        [
            "gh",
            "pr",
            "list",
            "--state",
            "open",
            "--limit",
            "100",
            "--json",
            "number,title,headRefName",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(listed.stdout or "[]")
    if not isinstance(payload, list):
        print("Could not read open pull requests.", file=sys.stderr)
        return 1

    def log(ref: str) -> str:
        completed = subprocess.run(
            ["git", "log", "--format=%h %s", f"origin/main..{ref}"],
            check=True,
            capture_output=True,
            text=True,
        )
        return completed.stdout

    rows: list[tuple[int, str, list[str]]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        number = item.get("number")
        title = str(item.get("title") or "")
        if not isinstance(number, int):
            continue
        ref = f"pr-{number}"
        fetched = subprocess.run(
            ["git", "fetch", "--quiet", "origin", f"pull/{number}/head:{ref}"],
            capture_output=True,
            text=True,
        )
        if fetched.returncode != 0:
            rows.append((number, title, [f"could not fetch pull/{number}/head"]))
            continue
        commits = commits_beyond_main(ref, log)
        if commits:
            rows.append((number, title, commits))

    summary = render(rows)
    summary_path = sys.argv[1] if len(sys.argv) > 1 else ""
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(summary)
    print(summary, end="")
    if rows:
        print(
            "::warning title=Unmerged pull request commits::"
            f"{len(rows)} open pull request(s) have commits that are not on main.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
