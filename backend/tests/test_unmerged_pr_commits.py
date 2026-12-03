"""The unmerged-commit list names commits that are not on main, and does not invent any."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import list_unmerged_pr_commits as listing  # noqa: E402


def test_empty_list_says_there_are_none() -> None:
    text = listing.render([])
    assert "No open pull request" in text


def test_a_pull_request_lists_only_the_commits_it_was_given() -> None:
    text = listing.render([(41, "Set the period start", ["abc1234 record the start"])])
    assert "#41 Set the period start" in text
    assert "`abc1234 record the start`" in text


def test_log_lines_become_the_commit_list() -> None:
    commits = listing.commits_beyond_main("pr-41", lambda _ref: "aaa1111 one\nbbb2222 two\n")
    assert commits == ["aaa1111 one", "bbb2222 two"]


def test_a_branch_already_on_main_has_no_commits() -> None:
    assert listing.commits_beyond_main("pr-41", lambda _ref: "\n") == []
