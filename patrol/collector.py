"""Issue backlog collector and point-in-time snapshot builder (Section 2 & 6)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from patrol.config import DEFAULT_STALE_DAYS
from patrol.github_client import GitHubFetchError, GitHubReadOnlyClient
from patrol.schemas import (
    CommentRecord,
    CompletenessInfo,
    EvidenceItem,
    EvidenceKind,
    LinkedPRRecord,
    PRStateCategory,
    Snapshot,
    TimelineEventRecord,
    compute_content_digest,
    ensure_utc,
    iso_utc,
)

KNOWN_BOT_LOGINS: frozenset[str] = frozenset(
    {
        "asfgit",
        "bors",
        "claassistant",
        "codecov",
        "codecov-commenter",
        "dependabot",
        "github-actions",
        "mergify",
        "stale",
    }
)

_CLOSING_KEYWORD_TEMPLATE = (
    r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+"
    r"(?:{repo_escaped})?#{issue_number}\b"
)


def compute_patrol_cutoff(
    run_time: datetime,
    stale_days: int = DEFAULT_STALE_DAYS,
) -> datetime:
    """Compute UTC midnight N calendar days before patrol date (Section 2)."""
    utc_run = ensure_utc(run_time)
    day_start = datetime(
        utc_run.year,
        utc_run.month,
        utc_run.day,
        0,
        0,
        0,
        tzinfo=timezone.utc,
    )
    return day_start - timedelta(days=stale_days)


def parse_github_timestamp(raw: str) -> datetime:
    """Parse ISO-8601 GitHub timestamp into UTC datetime."""
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    return ensure_utc(datetime.fromisoformat(cleaned))


def is_bot_actor(user: dict[str, Any] | None) -> bool:
    """Identify bot accounts reliably from GitHub user objects."""
    if not user:
        return False
    user_type = str(user.get("type", "")).strip()
    if user_type.lower() == "bot":
        return True
    login = str(user.get("login", "")).strip().lower()
    if login.endswith("[bot]"):
        return True
    return login in KNOWN_BOT_LOGINS


def is_closing_reference(
    pr_title: str,
    pr_body: str,
    repo: str,
    issue_number: int,
) -> bool:
    """Return True if PR title/body contains a GitHub closing keyword for the issue."""
    text = f"{pr_title}\n{pr_body}"
    pattern = _CLOSING_KEYWORD_TEMPLATE.format(
        repo_escaped=re.escape(repo),
        issue_number=issue_number,
    )
    return bool(re.search(pattern, text, flags=re.IGNORECASE))


@dataclass
class CollectionResult:
    """Result container for an online backlog patrol collection run."""

    repo: str
    run_time: datetime
    cutoff_time: datetime
    query_params: dict[str, object]
    snapshots: list[Snapshot]
    total_fetched_raw: int
    total_matching_before_limit: int
    pagination_complete: bool
    pagination_error: str | None = None
    incomplete_issue_numbers: list[int] = field(default_factory=list)


def filter_and_select_backlog_issues(
    raw_items: list[dict[str, Any]],
    *,
    cutoff_time: datetime,
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    """Filter raw GitHub /issues payload per Section 2 rules.

    - Excludes pull requests ('pull_request' key present).
    - Excludes non-open items.
    - Deduplicates by issue number.
    - Enforces strict updated_at < cutoff_time.
    - Sorts deterministically by (updated_at ascending, issue_number ascending).
    - Applies limit strictly AFTER filtering.
    """
    utc_cutoff = ensure_utc(cutoff_time)
    seen_numbers: set[int] = set()
    eligible: list[tuple[datetime, int, dict[str, Any]]] = []

    for item in raw_items:
        if "pull_request" in item:
            continue
        if str(item.get("state", "")).lower() != "open":
            continue
        number = item.get("number")
        updated_raw = item.get("updated_at")
        if not isinstance(number, int) or not isinstance(updated_raw, str):
            continue
        if number in seen_numbers:
            continue
        updated_dt = parse_github_timestamp(updated_raw)
        if not (updated_dt < utc_cutoff):
            continue
        seen_numbers.add(number)
        eligible.append((updated_dt, number, item))

    eligible.sort(key=lambda entry: (entry[0], entry[1]))
    total_matching = len(eligible)
    selected = [entry[2] for entry in eligible[:limit]]
    return selected, total_matching


def _extract_linked_pr_refs_from_timeline(
    timeline_raw: list[dict[str, Any]],
    *,
    repo: str,
    cutoff_time: datetime | None = None,
) -> dict[int, tuple[bool, dict[str, Any] | None]]:
    """Extract confirmed same-repo linked PR numbers -> (is_connected, embedded_pr_data)."""
    repo_lower = repo.lower()
    linked: dict[int, tuple[bool, dict[str, Any] | None]] = {}

    for event in timeline_raw:
        event_type = str(event.get("event", ""))
        created_raw = event.get("created_at")
        if cutoff_time is not None and isinstance(created_raw, str):
            if parse_github_timestamp(created_raw) > cutoff_time:
                continue

        if event_type == "cross-referenced":
            source = event.get("source")
            if not isinstance(source, dict):
                continue
            source_issue = source.get("issue")
            if not isinstance(source_issue, dict):
                continue
            if "pull_request" not in source_issue:
                continue
            src_repo_url = str(source_issue.get("repository_url", "")).lower().rstrip("/")
            src_html_url = str(source_issue.get("html_url", "")).lower()
            is_same_repo = src_repo_url.endswith(
                f"/repos/{repo_lower}"
            ) or (f"github.com/{repo_lower}/pull/" in src_html_url)
            if not is_same_repo:
                continue
            pr_num = source_issue.get("number")
            if isinstance(pr_num, int):
                prev = linked.get(pr_num)
                is_conn = prev[0] if prev is not None else False
                linked[pr_num] = (is_conn, source_issue)
        elif event_type == "connected":
            subject = event.get("subject") or event.get("source")
            if isinstance(subject, dict):
                pr_num = subject.get("number")
                if isinstance(pr_num, int):
                    prev = linked.get(pr_num)
                    embedded = prev[1] if prev is not None else None
                    linked[pr_num] = (True, embedded)
    return linked


def _normalize_embedded_pr(source_issue: dict[str, Any] | None) -> dict[str, Any] | None:
    """Use embedded cross-referenced PR metadata when all required state fields exist."""
    if not source_issue:
        return None
    pr_block = source_issue.get("pull_request")
    if (
        isinstance(pr_block, dict)
        and "merged_at" in pr_block
        and "draft" in source_issue
        and "state" in source_issue
        and "created_at" in source_issue
        and "updated_at" in source_issue
    ):
        normalized = dict(source_issue)
        normalized["merged_at"] = pr_block.get("merged_at")
        normalized["merged"] = pr_block.get("merged_at") is not None
        return normalized
    return None


def _classify_pr_state_live(pr_data: dict[str, Any]) -> PRStateCategory:
    """Classify current PR state into DRAFT / OPEN / MERGED / CLOSED_UNMERGED."""
    merged_at = pr_data.get("merged_at")
    if merged_at or pr_data.get("merged") is True:
        return PRStateCategory.MERGED
    state = str(pr_data.get("state", "")).lower()
    if state == "open":
        return PRStateCategory.DRAFT if pr_data.get("draft") is True else PRStateCategory.OPEN
    if state == "closed":
        return PRStateCategory.CLOSED_UNMERGED
    return PRStateCategory.UNKNOWN


def _classify_pr_state_at_cutoff(
    pr_data: dict[str, Any],
    pr_timeline: list[dict[str, Any]] | None,
    cutoff_time: datetime,
) -> tuple[PRStateCategory, datetime | None, datetime | None, str | None]:
    """Reconstruct historical PR state strictly at cutoff_time without leakage.

    Never infers historical Draft status solely from a later Merged state.
    Returns (state_category, visible_merged_at, visible_closed_at, missing_reason).
    """
    utc_cutoff = ensure_utc(cutoff_time)
    merged_raw = pr_data.get("merged_at")
    closed_raw = pr_data.get("closed_at")
    merged_at = parse_github_timestamp(merged_raw) if isinstance(merged_raw, str) else None
    closed_at = parse_github_timestamp(closed_raw) if isinstance(closed_raw, str) else None

    if merged_at is not None and merged_at <= utc_cutoff:
        visible_closed = (
            closed_at if (closed_at is not None and closed_at <= utc_cutoff) else None
        )
        return PRStateCategory.MERGED, merged_at, visible_closed, None

    if closed_at is not None and closed_at <= utc_cutoff and merged_at is None:
        return PRStateCategory.CLOSED_UNMERGED, None, closed_at, None

    # PR was still open at cutoff_time (either currently open, or closed/merged after cutoff).
    is_currently_open = str(pr_data.get("state", "")).lower() == "open"
    if pr_timeline is None:
        if is_currently_open and pr_data.get("draft") is not None:
            # Check if PR wasn't mutated after cutoff; if updated after cutoff, cannot guarantee draft state.
            pr_updated = parse_github_timestamp(str(pr_data["updated_at"]))
            if pr_updated <= utc_cutoff:
                state_cat = (
                    PRStateCategory.DRAFT
                    if pr_data.get("draft") is True
                    else PRStateCategory.OPEN
                )
                return state_cat, None, None, None
        return (
            PRStateCategory.UNKNOWN,
            None,
            None,
            "PR timeline unavailable to prove Draft vs Open status at cutoff",
        )

    # Reconstruct Draft vs Open transitions around cutoff_time from PR timeline.
    post_cutoff_draft_events = [
        ev
        for ev in pr_timeline
        if ev.get("event") in ("convert_to_draft", "ready_for_review")
        and isinstance(ev.get("created_at"), str)
        and parse_github_timestamp(str(ev["created_at"])) > utc_cutoff
    ]
    pre_cutoff_draft_events = [
        ev
        for ev in pr_timeline
        if ev.get("event") in ("convert_to_draft", "ready_for_review")
        and isinstance(ev.get("created_at"), str)
        and parse_github_timestamp(str(ev["created_at"])) <= utc_cutoff
    ]

    if pre_cutoff_draft_events:
        last_ev = sorted(
            pre_cutoff_draft_events,
            key=lambda e: parse_github_timestamp(str(e["created_at"])),
        )[-1]
        if last_ev.get("event") == "convert_to_draft":
            return PRStateCategory.DRAFT, None, None, None
        return PRStateCategory.OPEN, None, None, None

    if post_cutoff_draft_events:
        first_post = sorted(
            post_cutoff_draft_events,
            key=lambda e: parse_github_timestamp(str(e["created_at"])),
        )[0]
        if first_post.get("event") == "ready_for_review":
            # Became ready_for_review after cutoff => was DRAFT at cutoff.
            return PRStateCategory.DRAFT, None, None, None
        # Converted to draft after cutoff => was OPEN at cutoff.
        return PRStateCategory.OPEN, None, None, None

    # No draft-transition events in timeline.
    if is_currently_open:
        state_cat = PRStateCategory.DRAFT if pr_data.get("draft") is True else PRStateCategory.OPEN
        return state_cat, None, None, None

    # PR was later merged/closed without draft-transition events. Per Section 6:
    # do not blindly rewrite historical Draft state from a later merge if uncertain;
    # GitHub emits 'ready_for_review' before merging a draft PR, yet older/unusual
    # PR timelines can still omit events, so treat merged-after-cutoff PRs conservatively.
    if merged_at is not None and merged_at > utc_cutoff:
        return (
            PRStateCategory.UNKNOWN,
            None,
            None,
            "PR merged after cutoff; historical Draft vs Open state not rewritten from later merge",
        )
    return PRStateCategory.OPEN, None, None, None


def _reconstruct_labels_at_cutoff(
    issue_data: dict[str, Any],
    timeline_raw: list[dict[str, Any]],
    cutoff_time: datetime,
) -> list[str]:
    """Reconstruct labels visible at cutoff_time using timeline labeled/unlabeled events."""
    utc_cutoff = ensure_utc(cutoff_time)
    current_labels = {
        str(lbl.get("name", ""))
        for lbl in issue_data.get("labels", [])
        if isinstance(lbl, dict) and lbl.get("name")
    }
    # Roll back label events that happened strictly after cutoff_time.
    post_events = [
        ev
        for ev in timeline_raw
        if ev.get("event") in ("labeled", "unlabeled")
        and isinstance(ev.get("created_at"), str)
        and parse_github_timestamp(str(ev["created_at"])) > utc_cutoff
    ]
    post_events.sort(
        key=lambda e: parse_github_timestamp(str(e["created_at"])),
        reverse=True,
    )
    reconstructed = set(current_labels)
    for ev in post_events:
        label_obj = ev.get("label")
        name = str(label_obj.get("name", "")) if isinstance(label_obj, dict) else ""
        if not name:
            continue
        if ev.get("event") == "labeled":
            reconstructed.discard(name)
        elif ev.get("event") == "unlabeled":
            reconstructed.add(name)
    return sorted(reconstructed)


def _reconstruct_assignees_at_cutoff(
    issue_data: dict[str, Any],
    timeline_raw: list[dict[str, Any]],
    cutoff_time: datetime,
) -> list[str]:
    """Reconstruct assignees visible at cutoff_time using timeline assigned/unassigned events."""
    utc_cutoff = ensure_utc(cutoff_time)
    current_assignees = {
        str(user.get("login", ""))
        for user in issue_data.get("assignees", [])
        if isinstance(user, dict) and user.get("login")
    }
    post_events = [
        ev
        for ev in timeline_raw
        if ev.get("event") in ("assigned", "unassigned")
        and isinstance(ev.get("created_at"), str)
        and parse_github_timestamp(str(ev["created_at"])) > utc_cutoff
    ]
    post_events.sort(
        key=lambda e: parse_github_timestamp(str(e["created_at"])),
        reverse=True,
    )
    reconstructed = set(current_assignees)
    for ev in post_events:
        assignee_obj = ev.get("assignee")
        login = str(assignee_obj.get("login", "")) if isinstance(assignee_obj, dict) else ""
        if not login:
            continue
        if ev.get("event") == "assigned":
            reconstructed.discard(login)
        elif ev.get("event") == "unassigned":
            reconstructed.add(login)
    return sorted(reconstructed)


def build_snapshot_from_issue(
    client: GitHubReadOnlyClient,
    *,
    repo: str,
    issue_data: dict[str, Any],
    cutoff_time: datetime,
    point_in_time: bool = False,
) -> Snapshot:
    """Fetch comments, timeline, and linked PRs for one issue and construct Snapshot.

    When point_in_time=True, strictly strips all comments, events, labels,
    assignees, and PR state transitions occurring after cutoff_time.
    """
    utc_cutoff = ensure_utc(cutoff_time)
    issue_number = int(issue_data["number"])
    issue_url = str(issue_data.get("html_url", f"https://github.com/{repo}/issues/{issue_number}"))
    title = str(issue_data.get("title", "")).strip()
    body = str(issue_data.get("body") or "")
    author = str((issue_data.get("user") or {}).get("login", ""))
    created_at = parse_github_timestamp(str(issue_data["created_at"]))
    updated_at = parse_github_timestamp(str(issue_data["updated_at"]))

    missing_fields: list[str] = []
    failure_reasons: list[str] = []

    # 1. Fetch comments (skip API call only when GitHub reports comments == 0).
    raw_comments: list[dict[str, Any]] = []
    comment_count_hint = int(issue_data.get("comments", 0) or 0)
    if comment_count_hint > 0:
        raw_comments, comments_ok, comments_err = client.get_paginated(
            f"/repos/{repo}/issues/{issue_number}/comments",
            params={"per_page": 100},
        )
        if not comments_ok:
            missing_fields.append("comments")
            failure_reasons.append(comments_err or "Incomplete comments pagination")

    comments: list[CommentRecord] = []
    for raw_c in raw_comments:
        cid = raw_c.get("id")
        c_created_raw = raw_c.get("created_at")
        c_updated_raw = raw_c.get("updated_at") or c_created_raw
        if not isinstance(cid, int) or not isinstance(c_created_raw, str):
            continue
        c_created = parse_github_timestamp(c_created_raw)
        c_updated = parse_github_timestamp(str(c_updated_raw))

        if point_in_time:
            if c_created > utc_cutoff:
                continue
            if c_updated > utc_cutoff:
                missing_fields.append(f"comment_edited_after_cutoff:{cid}")
                failure_reasons.append(
                    f"Comment {cid} was edited after cutoff {iso_utc(utc_cutoff)}; excluded to prevent leakage"
                )
                continue

        raw_user = raw_c.get("user")
        user_obj: dict[str, Any] = raw_user if isinstance(raw_user, dict) else {}
        comments.append(
            CommentRecord(
                comment_id=cid,
                evidence_id=f"comment-{cid}",
                author=str(user_obj.get("login", "")),
                author_association=str(raw_c.get("author_association", "NONE")),
                is_bot=is_bot_actor(user_obj),
                body=str(raw_c.get("body") or ""),
                created_at=c_created,
                updated_at=c_updated,
                url=str(raw_c.get("html_url", f"{issue_url}#issuecomment-{cid}")),
            )
        )
    comments.sort(key=lambda c: (c.created_at, c.comment_id))

    # 2. Fetch timeline for confirmed linked PRs & historical events.
    raw_timeline, timeline_ok, timeline_err = client.get_paginated(
        f"/repos/{repo}/issues/{issue_number}/timeline",
        params={"per_page": 100},
    )
    if not timeline_ok:
        missing_fields.append("timeline")
        failure_reasons.append(timeline_err or "Incomplete timeline pagination")

    if point_in_time:
        labels = _reconstruct_labels_at_cutoff(issue_data, raw_timeline, utc_cutoff)
        assignees = _reconstruct_assignees_at_cutoff(issue_data, raw_timeline, utc_cutoff)
    else:
        labels = sorted(
            str(lbl.get("name", ""))
            for lbl in issue_data.get("labels", [])
            if isinstance(lbl, dict) and lbl.get("name")
        )
        assignees = sorted(
            str(u.get("login", ""))
            for u in issue_data.get("assignees", [])
            if isinstance(u, dict) and u.get("login")
        )

    timeline_events: list[TimelineEventRecord] = []
    for ev in raw_timeline:
        ev_type = str(ev.get("event", ""))
        ev_created_raw = ev.get("created_at")
        if not ev_type or not isinstance(ev_created_raw, str):
            continue
        ev_created = parse_github_timestamp(ev_created_raw)
        if point_in_time and ev_created > utc_cutoff:
            continue
        raw_actor = ev.get("actor")
        actor_obj: dict[str, Any] = raw_actor if isinstance(raw_actor, dict) else {}
        detail = ""
        if ev_type in ("labeled", "unlabeled") and isinstance(ev.get("label"), dict):
            detail = str(ev["label"].get("name", ""))
        elif ev_type == "cross-referenced" and isinstance(ev.get("source"), dict):
            src_issue = ev["source"].get("issue")
            if isinstance(src_issue, dict) and src_issue.get("number"):
                detail = f"#{src_issue['number']}"
        timeline_events.append(
            TimelineEventRecord(
                event=ev_type,
                actor=str(actor_obj.get("login", "")),
                is_bot=is_bot_actor(actor_obj),
                created_at=ev_created,
                detail=detail,
            )
        )
    timeline_events.sort(key=lambda e: e.created_at)

    # 3. Fetch details for confirmed linked PRs.
    linked_pr_refs = _extract_linked_pr_refs_from_timeline(
        raw_timeline,
        repo=repo,
        cutoff_time=utc_cutoff if point_in_time else None,
    )
    linked_prs: list[LinkedPRRecord] = []
    for pr_num, (is_connected, embedded_src) in sorted(linked_pr_refs.items()):
        pr_data = _normalize_embedded_pr(embedded_src)
        if pr_data is None:
            try:
                fetched = client.get_json(f"/repos/{repo}/pulls/{pr_num}")
            except GitHubFetchError as exc:
                missing_fields.append(f"linked_pr:{pr_num}")
                failure_reasons.append(f"Failed to fetch PR #{pr_num}: {exc}")
                continue
            if not isinstance(fetched, dict):
                missing_fields.append(f"linked_pr:{pr_num}")
                failure_reasons.append(f"Unexpected payload for PR #{pr_num}")
                continue
            pr_data = fetched

        pr_created = parse_github_timestamp(str(pr_data["created_at"]))
        pr_updated = parse_github_timestamp(str(pr_data["updated_at"]))
        if point_in_time and pr_created > utc_cutoff:
            continue

        pr_title = str(pr_data.get("title", "")).strip()
        pr_body = str(pr_data.get("body") or "")
        pr_author = str((pr_data.get("user") or {}).get("login", ""))
        pr_url = str(pr_data.get("html_url", f"https://github.com/{repo}/pull/{pr_num}"))
        closing_ref = is_connected or is_closing_reference(
            pr_title, pr_body, repo, issue_number
        )

        if point_in_time:
            pr_tl: list[dict[str, Any]] | None = None
            pr_merged_raw = pr_data.get("merged_at")
            pr_closed_raw = pr_data.get("closed_at")
            needs_pr_timeline = True
            if isinstance(pr_merged_raw, str) and parse_github_timestamp(pr_merged_raw) <= utc_cutoff:
                needs_pr_timeline = False
            elif isinstance(pr_closed_raw, str) and not pr_merged_raw and parse_github_timestamp(pr_closed_raw) <= utc_cutoff:
                needs_pr_timeline = False

            if needs_pr_timeline:
                tl_items, tl_ok, _ = client.get_paginated(
                    f"/repos/{repo}/issues/{pr_num}/timeline",
                    params={"per_page": 100},
                    max_pages=5,
                )
                if tl_ok:
                    pr_tl = tl_items

            state_cat, vis_merged, vis_closed, state_gap = _classify_pr_state_at_cutoff(
                pr_data, pr_tl, utc_cutoff
            )
            if state_gap is not None:
                missing_fields.append(f"linked_pr_state_at_cutoff:{pr_num}")
                failure_reasons.append(f"PR #{pr_num}: {state_gap}")
            visible_updated = min(pr_updated, utc_cutoff)
        else:
            state_cat = _classify_pr_state_live(pr_data)
            vis_merged = (
                parse_github_timestamp(str(pr_data["merged_at"]))
                if pr_data.get("merged_at")
                else None
            )
            vis_closed = (
                parse_github_timestamp(str(pr_data["closed_at"]))
                if pr_data.get("closed_at")
                else None
            )
            visible_updated = pr_updated

        linked_prs.append(
            LinkedPRRecord(
                pr_number=pr_num,
                evidence_id=f"pr-{pr_num}",
                title=pr_title,
                body=pr_body,
                author=pr_author,
                state_category=state_cat,
                is_confirmed_link=True,
                is_closing_reference=closing_ref,
                created_at=pr_created,
                updated_at=visible_updated,
                merged_at=vis_merged,
                closed_at=vis_closed,
                url=pr_url,
            )
        )

    # 4. Build snapshot-scoped verifiable evidence table.
    evidence_table: list[EvidenceItem] = [
        EvidenceItem(
            evidence_id=f"issue-{issue_number}",
            kind=EvidenceKind.ISSUE,
            source_url=issue_url,
            visible_at=created_at,
            author=author,
            is_bot=is_bot_actor(
                issue_data.get("user") if isinstance(issue_data.get("user"), dict) else None
            ),
            excerpt=title[:200],
        )
    ]
    for comment in comments:
        evidence_table.append(
            EvidenceItem(
                evidence_id=comment.evidence_id,
                kind=EvidenceKind.COMMENT,
                source_url=comment.url,
                visible_at=comment.created_at,
                author=comment.author,
                is_bot=comment.is_bot,
                excerpt=" ".join(comment.body.strip().split())[:200],
            )
        )
    for pr in linked_prs:
        vis_time = pr.merged_at or pr.closed_at or pr.updated_at or pr.created_at
        evidence_table.append(
            EvidenceItem(
                evidence_id=pr.evidence_id,
                kind=EvidenceKind.PR,
                source_url=pr.url,
                visible_at=vis_time,
                author=pr.author,
                is_bot=False,
                excerpt=f"[{pr.state_category.value}] {pr.title}"[:200],
            )
        )

    completeness = CompletenessInfo(
        is_complete=len(missing_fields) == 0,
        missing_fields=sorted(set(missing_fields)),
        failure_reasons=failure_reasons,
    )

    visible_issue_updated = updated_at
    if point_in_time:
        candidate_ts = [created_at]
        candidate_ts.extend(c.created_at for c in comments)
        candidate_ts.extend(e.created_at for e in timeline_events)
        visible_issue_updated = min(max(candidate_ts), utc_cutoff)

    digest = compute_content_digest(
        repo=repo,
        issue_number=issue_number,
        title=title,
        body=body,
        labels=labels,
        assignees=assignees,
        comments=comments,
        linked_prs=linked_prs,
        completeness=completeness,
    )
    cutoff_tag = utc_cutoff.strftime("%Y%m%dT%H%M%SZ")
    snapshot_id = f"{repo.replace('/', '__')}#{issue_number}@{cutoff_tag}"

    return Snapshot(
        snapshot_id=snapshot_id,
        repo=repo,
        issue_number=issue_number,
        issue_url=issue_url,
        cutoff_time=utc_cutoff,
        title=title,
        body=body,
        labels=labels,
        author=author,
        created_at=created_at,
        updated_at=visible_issue_updated,
        assignees=assignees,
        comments=comments,
        linked_prs=linked_prs,
        timeline_events=timeline_events,
        evidence_table=evidence_table,
        completeness=completeness,
        content_digest=digest,
    )


def collect_online_backlog(
    client: GitHubReadOnlyClient,
    *,
    repo: str,
    limit: int = 50,
    stale_days: int = DEFAULT_STALE_DAYS,
    run_time: datetime | None = None,
) -> CollectionResult:
    """Collect open backlog issues strictly older than the 90-day UTC cutoff."""
    actual_run_time = ensure_utc(run_time or datetime.now(timezone.utc))
    cutoff_time = compute_patrol_cutoff(actual_run_time, stale_days=stale_days)
    query_params: dict[str, str | int] = {
        "state": "open",
        "sort": "updated",
        "direction": "asc",
        "per_page": 100,
    }

    # Fetch pages incrementally and stop once we have passed cutoff_time.
    raw_items: list[dict[str, Any]] = []
    pagination_complete = True
    pagination_error: str | None = None
    page = 1
    max_pages = 15

    while page <= max_pages:
        page_params = dict(query_params)
        page_params["page"] = page
        try:
            response = client.request(
                "GET",
                f"/repos/{repo}/issues",
                params=page_params,
            )
        except GitHubFetchError as exc:
            pagination_complete = False
            pagination_error = str(exc)
            break

        batch = response.json()
        if not isinstance(batch, list) or len(batch) == 0:
            break

        dict_batch = [item for item in batch if isinstance(item, dict)]
        raw_items.extend(dict_batch)

        # Because items are sorted by updated ascending, once the last item on
        # a page has updated_at >= cutoff_time, no subsequent page can qualify.
        last_updated_raw = dict_batch[-1].get("updated_at")
        if isinstance(last_updated_raw, str):
            if parse_github_timestamp(last_updated_raw) >= cutoff_time:
                break

        link_header = response.headers.get("Link")
        if not link_header or 'rel="next"' not in link_header:
            break
        page += 1
    else:
        pagination_complete = False
        pagination_error = f"Issue listing stopped at max_pages={max_pages}"

    selected, total_matching = filter_and_select_backlog_issues(
        raw_items,
        cutoff_time=cutoff_time,
        limit=limit,
    )

    snapshots: list[Snapshot] = []
    incomplete_numbers: list[int] = []
    for issue_data in selected:
        snap = build_snapshot_from_issue(
            client,
            repo=repo,
            issue_data=issue_data,
            cutoff_time=cutoff_time,
            point_in_time=False,
        )
        if not snap.completeness.is_complete:
            incomplete_numbers.append(snap.issue_number)
        snapshots.append(snap)

    return CollectionResult(
        repo=repo,
        run_time=actual_run_time,
        cutoff_time=cutoff_time,
        query_params={
            "state": "open",
            "exclude_pull_requests": True,
            "updated_at_lt": iso_utc(cutoff_time),
            "sort": "updated_at ASC, issue_number ASC",
            "limit": limit,
        },
        snapshots=snapshots,
        total_fetched_raw=len(raw_items),
        total_matching_before_limit=total_matching,
        pagination_complete=pagination_complete,
        pagination_error=pagination_error,
        incomplete_issue_numbers=incomplete_numbers,
    )
