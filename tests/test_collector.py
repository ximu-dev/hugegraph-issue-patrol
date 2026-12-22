"""Tests for GitHub issue collection, filtering, pagination, rate limits, and incompleteness."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import httpx

from patrol.collector import (
    build_snapshot_from_issue,
    collect_online_backlog,
    compute_patrol_cutoff,
    filter_and_select_backlog_issues,
)
from patrol.github_client import GitHubReadOnlyClient
from patrol.schemas import PRStateCategory


def test_cutoff_calculation_utc_midnight() -> None:
    run_time = datetime(2026, 12, 17, 15, 45, 30, tzinfo=timezone.utc)
    cutoff = compute_patrol_cutoff(run_time, stale_days=90)
    assert cutoff == datetime(2026, 9, 18, 0, 0, 0, tzinfo=timezone.utc)


def test_filter_excludes_prs_closed_duplicates_and_applies_strict_90d_boundary_before_limit() -> None:
    cutoff = datetime(2026, 9, 18, 0, 0, 0, tzinfo=timezone.utc)
    raw: list[dict[str, Any]] = [
        # PR -> must be excluded
        {
            "number": 10,
            "state": "open",
            "updated_at": "2026-01-01T00:00:00Z",
            "pull_request": {"url": "https://api.github.com/repos/apache/hugegraph/pulls/10"},
        },
        # Closed issue -> must be excluded
        {
            "number": 11,
            "state": "closed",
            "updated_at": "2026-01-02T00:00:00Z",
        },
        # Exact boundary updated_at == cutoff -> strictly excluded (updated_at < cutoff)
        {
            "number": 12,
            "state": "open",
            "updated_at": "2026-09-18T00:00:00Z",
        },
        # After boundary -> excluded
        {
            "number": 13,
            "state": "open",
            "updated_at": "2026-10-01T00:00:00Z",
        },
        # Eligible issues (including tie timestamp & duplicate record)
        {
            "number": 25,
            "state": "open",
            "updated_at": "2026-02-01T00:00:00Z",
        },
        {
            "number": 20,
            "state": "open",
            "updated_at": "2026-02-01T00:00:00Z",
        },
        {
            "number": 20,  # duplicate record -> deduplicated
            "state": "open",
            "updated_at": "2026-02-01T00:00:00Z",
        },
        {
            "number": 30,
            "state": "open",
            "updated_at": "2026-09-17T23:59:59Z",
        },
    ]

    selected, total_matching = filter_and_select_backlog_issues(
        raw, cutoff_time=cutoff, limit=2
    )
    assert total_matching == 3
    # Sorted by (updated_at ASC, issue_number ASC), limit applied AFTER filtering.
    assert [item["number"] for item in selected] == [20, 25]


def test_pagination_rate_limit_retry_and_incomplete_tracking() -> None:
    call_counter = {"comments_101": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        page = request.url.params.get("page", "1")

        if path == "/repos/apache/hugegraph/issues":
            if page == "1":
                body = [
                    {
                        "number": 101,
                        "state": "open",
                        "title": "Issue 101",
                        "body": "Body 101",
                        "html_url": "https://github.com/apache/hugegraph/issues/101",
                        "user": {"login": "alice", "type": "User"},
                        "labels": [{"name": "bug"}],
                        "assignees": [],
                        "comments": 1,
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-02-01T00:00:00Z",
                    }
                ]
                return httpx.Response(
                    200,
                    json=body,
                    headers={
                        "Link": '<https://api.github.com/repos/apache/hugegraph/issues?page=2>; rel="next"'
                    },
                )
            body = [
                {
                    "number": 102,
                    "state": "open",
                    "title": "Issue 102",
                    "body": "Body 102",
                    "html_url": "https://github.com/apache/hugegraph/issues/102",
                    "user": {"login": "bob", "type": "User"},
                    "labels": [],
                    "assignees": [],
                    "comments": 1,
                    "created_at": "2026-01-02T00:00:00Z",
                    "updated_at": "2026-03-01T00:00:00Z",
                }
            ]
            return httpx.Response(200, json=body)

        if path == "/repos/apache/hugegraph/issues/101/comments":
            call_counter["comments_101"] += 1
            if call_counter["comments_101"] == 1:
                # Transient 429 rate limit with short Retry-After -> must retry and succeed.
                return httpx.Response(
                    429,
                    text="rate limit exceeded",
                    headers={"Retry-After": "0"},
                )
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 5001,
                        "user": {"login": "stale[bot]", "type": "Bot"},
                        "author_association": "NONE",
                        "body": "This issue is stale.",
                        "created_at": "2026-02-01T00:00:00Z",
                        "updated_at": "2026-02-01T00:00:00Z",
                        "html_url": "https://github.com/apache/hugegraph/issues/101#issuecomment-5001",
                    }
                ],
            )

        if path == "/repos/apache/hugegraph/issues/101/timeline":
            return httpx.Response(
                200,
                json=[
                    {
                        "event": "cross-referenced",
                        "created_at": "2026-01-20T00:00:00Z",
                        "source": {
                            "issue": {
                                "number": 201,
                                "title": "WIP draft fix",
                                "body": "Related to #101",
                                "state": "open",
                                "draft": True,
                                "repository_url": "https://api.github.com/repos/apache/hugegraph",
                                "html_url": "https://github.com/apache/hugegraph/pull/201",
                                "created_at": "2026-01-20T00:00:00Z",
                                "updated_at": "2026-01-25T00:00:00Z",
                                "user": {"login": "dev1", "type": "User"},
                                "pull_request": {"merged_at": None},
                            }
                        },
                    }
                ],
            )

        if path == "/repos/apache/hugegraph/issues/102/comments":
            # Permanent error -> must record missing_fields=['comments'], never fake empty.
            return httpx.Response(403, text="API rate limit exceeded", headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999"})

        if path == "/repos/apache/hugegraph/issues/102/timeline":
            return httpx.Response(200, json=[])

        return httpx.Response(404, json={"message": f"unexpected path {path}"})

    transport = httpx.MockTransport(handler)
    with GitHubReadOnlyClient(
        transport=transport, max_retries=2, max_retry_wait_seconds=1.0
    ) as gh:
        result = collect_online_backlog(
            gh,
            repo="apache/hugegraph",
            limit=50,
            run_time=datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc),
        )

    assert len(result.snapshots) == 2
    snap101, snap102 = result.snapshots
    assert snap101.completeness.is_complete is True
    assert call_counter["comments_101"] == 2
    assert snap101.comments[0].is_bot is True
    assert snap101.linked_prs[0].state_category == PRStateCategory.DRAFT

    assert snap102.completeness.is_complete is False
    assert "comments" in snap102.completeness.missing_fields
    assert result.incomplete_issue_numbers == [102]


def test_point_in_time_snapshot_excludes_post_cutoff_evidence_and_preserves_draft_uncertainty() -> None:
    cutoff = datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)
    issue_data = {
        "number": 300,
        "state": "closed",
        "title": "Historical issue",
        "body": "Original body",
        "html_url": "https://github.com/apache/hugegraph/issues/300",
        "user": {"login": "reporter", "type": "User"},
        "labels": [{"name": "bug"}, {"name": "fixed-later"}],
        "assignees": [{"login": "late-assignee"}],
        "comments": 3,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-08-01T00:00:00Z",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/apache/hugegraph/issues/300/comments":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1,
                        "user": {"login": "reporter", "type": "User"},
                        "body": "Visible comment before cutoff",
                        "created_at": "2026-02-01T00:00:00Z",
                        "updated_at": "2026-02-01T00:00:00Z",
                        "html_url": "https://github.com/apache/hugegraph/issues/300#issuecomment-1",
                    },
                    {
                        "id": 2,
                        "user": {"login": "reporter", "type": "User"},
                        "body": "Edited after cutoff!",
                        "created_at": "2026-03-01T00:00:00Z",
                        "updated_at": "2026-07-01T00:00:00Z",
                        "html_url": "https://github.com/apache/hugegraph/issues/300#issuecomment-2",
                    },
                    {
                        "id": 3,
                        "user": {"login": "maintainer", "type": "User"},
                        "body": "Post-cutoff close confirmation",
                        "created_at": "2026-07-15T00:00:00Z",
                        "updated_at": "2026-07-15T00:00:00Z",
                        "html_url": "https://github.com/apache/hugegraph/issues/300#issuecomment-3",
                    },
                ],
            )
        if path == "/repos/apache/hugegraph/issues/300/timeline":
            return httpx.Response(
                200,
                json=[
                    {
                        "event": "labeled",
                        "created_at": "2026-07-10T00:00:00Z",
                        "label": {"name": "fixed-later"},
                    },
                    {
                        "event": "assigned",
                        "created_at": "2026-07-11T00:00:00Z",
                        "assignee": {"login": "late-assignee"},
                    },
                    {
                        "event": "cross-referenced",
                        "created_at": "2026-05-01T00:00:00Z",
                        "source": {
                            "issue": {
                                "number": 400,
                                "title": "Fix PR merged after cutoff",
                                "body": "Fixes #300",
                                "state": "closed",
                                "draft": False,
                                "repository_url": "https://api.github.com/repos/apache/hugegraph",
                                "html_url": "https://github.com/apache/hugegraph/pull/400",
                                "created_at": "2026-05-01T00:00:00Z",
                                "updated_at": "2026-07-20T00:00:00Z",
                                "closed_at": "2026-07-20T00:00:00Z",
                                "user": {"login": "dev", "type": "User"},
                                "pull_request": {"merged_at": "2026-07-20T00:00:00Z"},
                            }
                        },
                    },
                ],
            )
        if path == "/repos/apache/hugegraph/issues/400/timeline":
            # No draft transition events -> merged after cutoff must NOT rewrite historical Draft state.
            return httpx.Response(200, json=[])
        return httpx.Response(404, text=json.dumps({"path": path}))

    with GitHubReadOnlyClient(transport=httpx.MockTransport(handler)) as gh:
        snap = build_snapshot_from_issue(
            gh,
            repo="apache/hugegraph",
            issue_data=issue_data,
            cutoff_time=cutoff,
            point_in_time=True,
        )

    assert [c.comment_id for c in snap.comments] == [1]
    assert "comment_edited_after_cutoff:2" in snap.completeness.missing_fields
    assert "fixed-later" not in snap.labels
    assert snap.labels == ["bug"]
    assert snap.assignees == []
    assert snap.linked_prs[0].state_category == PRStateCategory.UNKNOWN
    assert snap.linked_prs[0].merged_at is None
    assert "linked_pr_state_at_cutoff:400" in snap.completeness.missing_fields


def test_cross_repo_prs_from_hugegraph_doc_or_commons_are_excluded() -> None:
    from patrol.collector import _extract_linked_pr_refs_from_timeline

    timeline = [
        {
            "event": "cross-referenced",
            "created_at": "2026-05-01T00:00:00Z",
            "source": {
                "issue": {
                    "number": 498,
                    "repository_url": "https://api.github.com/repos/apache/hugegraph-doc",
                    "html_url": "https://github.com/apache/hugegraph-doc/pull/498",
                    "pull_request": {"merged_at": None},
                }
            },
        },
        {
            "event": "cross-referenced",
            "created_at": "2026-05-02T00:00:00Z",
            "source": {
                "issue": {
                    "number": 47,
                    "repository_url": "https://api.github.com/repos/apache/hugegraph-commons",
                    "html_url": "https://github.com/apache/hugegraph-commons/pull/47",
                    "pull_request": {"merged_at": "2026-05-03T00:00:00Z"},
                }
            },
        },
        {
            "event": "cross-referenced",
            "created_at": "2026-05-04T00:00:00Z",
            "source": {
                "issue": {
                    "number": 1036,
                    "repository_url": "https://api.github.com/repos/apache/hugegraph",
                    "html_url": "https://github.com/apache/hugegraph/pull/1036",
                    "pull_request": {"merged_at": "2026-05-05T00:00:00Z"},
                }
            },
        },
    ]
    linked = _extract_linked_pr_refs_from_timeline(timeline, repo="apache/hugegraph")
    assert list(linked.keys()) == [1036]
