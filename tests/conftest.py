"""Shared fixtures for HugeGraph Issue Backlog Patrol tests."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from patrol.config import PatrolConfig
from patrol.rules import load_ruleset
from patrol.schemas import (
    CommentRecord,
    CompletenessInfo,
    EvidenceItem,
    EvidenceKind,
    LinkedPRRecord,
    PRStateCategory,
    RuleSet,
    Snapshot,
)


def make_snapshot(
    *,
    issue_number: int = 1001,
    repo: str = "apache/hugegraph",
    title: str = "Sample backlog issue",
    body: str = "Detailed bug description with steps to reproduce on HugeGraph 1.3.0.",
    labels: list[str] | None = None,
    assignees: list[str] | None = None,
    author: str = "alice",
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    cutoff_time: datetime | None = None,
    comments: list[CommentRecord] | None = None,
    linked_prs: list[LinkedPRRecord] | None = None,
    completeness: CompletenessInfo | None = None,
) -> Snapshot:
    """Build a valid Snapshot with deterministic evidence table for testing."""
    c_time = created_at or datetime(2026, 1, 10, 0, 0, 0, tzinfo=timezone.utc)
    u_time = updated_at or datetime(2026, 3, 1, 0, 0, 0, tzinfo=timezone.utc)
    cut = cutoff_time or datetime(2026, 9, 18, 0, 0, 0, tzinfo=timezone.utc)
    issue_url = f"https://github.com/{repo}/issues/{issue_number}"

    comment_list = list(comments or [])
    pr_list = list(linked_prs or [])

    evidence_table: list[EvidenceItem] = [
        EvidenceItem(
            evidence_id=f"issue-{issue_number}",
            kind=EvidenceKind.ISSUE,
            source_url=issue_url,
            visible_at=c_time,
            author=author,
            is_bot=False,
            excerpt=title[:120],
        )
    ]
    for comment in comment_list:
        evidence_table.append(
            EvidenceItem(
                evidence_id=comment.evidence_id,
                kind=EvidenceKind.COMMENT,
                source_url=comment.url,
                visible_at=comment.created_at,
                author=comment.author,
                is_bot=comment.is_bot,
                excerpt=comment.body[:120],
            )
        )
    for pr in pr_list:
        evidence_table.append(
            EvidenceItem(
                evidence_id=pr.evidence_id,
                kind=EvidenceKind.PR,
                source_url=pr.url,
                visible_at=pr.merged_at or pr.updated_at,
                author=pr.author,
                is_bot=False,
                excerpt=pr.title[:120],
            )
        )

    return Snapshot(
        snapshot_id=f"{repo.replace('/', '__')}#{issue_number}@{cut.strftime('%Y%m%dT%H%M%SZ')}",
        repo=repo,
        issue_number=issue_number,
        issue_url=issue_url,
        cutoff_time=cut,
        title=title,
        body=body,
        labels=list(labels or []),
        author=author,
        created_at=c_time,
        updated_at=u_time,
        assignees=list(assignees or []),
        comments=comment_list,
        linked_prs=pr_list,
        timeline_events=[],
        evidence_table=evidence_table,
        completeness=completeness or CompletenessInfo(),
    )


@pytest.fixture()
def r0_ruleset() -> RuleSet:
    return load_ruleset(Path("rules/r0.yaml"), allow_unapproved=False)


@pytest.fixture()
def test_config(tmp_path: Path) -> PatrolConfig:
    return PatrolConfig(
        llm_base_url="https://mock-llm.example.com/v1",
        llm_api_key="sk-test-secret-key-999999",
        llm_model="mock-gpt-4o-mini",
        llm_temperature=0.0,
        github_token="ghp_test_secret_token_888888",
        cache_dir=tmp_path / "cache",
        rules_path=Path("rules/r0.yaml"),
    )


def make_pr(
    pr_number: int,
    *,
    state_category: PRStateCategory,
    is_closing_reference: bool = True,
    merged_at: datetime | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    repo: str = "apache/hugegraph",
) -> LinkedPRRecord:
    c_ts = created_at or datetime(2026, 2, 1, 0, 0, 0, tzinfo=timezone.utc)
    u_ts = updated_at or datetime(2026, 2, 15, 0, 0, 0, tzinfo=timezone.utc)
    m_ts = merged_at
    if state_category == PRStateCategory.MERGED and m_ts is None:
        m_ts = u_ts
    return LinkedPRRecord(
        pr_number=pr_number,
        evidence_id=f"pr-{pr_number}",
        title=f"PR #{pr_number}",
        body="Fixes #1001" if is_closing_reference else "Related work",
        author="dev1",
        state_category=state_category,
        is_confirmed_link=True,
        is_closing_reference=is_closing_reference,
        created_at=c_ts,
        updated_at=u_ts,
        merged_at=m_ts,
        closed_at=m_ts if state_category == PRStateCategory.MERGED else None,
        url=f"https://github.com/{repo}/pull/{pr_number}",
    )
