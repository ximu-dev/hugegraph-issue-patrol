"""Stratified historical sample collection, annotation CSV export, and Gold import."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from patrol.collector import (
    build_snapshot_from_issue,
    compute_patrol_cutoff,
    parse_github_timestamp,
)
from patrol.github_client import GitHubFetchError, GitHubReadOnlyClient
from patrol.schemas import (
    Gold,
    LabeledSample,
    PatrolStatus,
    Snapshot,
    ensure_utc,
    iso_utc,
)

STRATUM_LABELS: tuple[str, ...] = (
    "bug",
    "feature",
    "question",
    "duplicate",
    "inactive",
    "help wanted",
    "good first issue",
)

ANNOTATION_CSV_COLUMNS: tuple[str, ...] = (
    "snapshot_id",
    "issue_number",
    "issue_url",
    "stratum_label",
    "cutoff_time_utc",
    "created_at_utc",
    "updated_at_at_cutoff_utc",
    "title",
    "visible_labels",
    "visible_assignees",
    "human_comment_count",
    "bot_comment_count",
    "linked_prs_summary",
    "completeness_status",
    "evidence_preview",
    "gold_status",
    "gold_good_first_issue",
    "annotation_reason",
    "disputed",
    "review_status",
    "duplicate_group",
    "exclude_reason",
)


def assert_no_post_cutoff_leakage(snapshot: Snapshot) -> list[str]:
    """Verify that no comment, PR, timeline event, or evidence post-dates cutoff_time."""
    violations: list[str] = []
    cutoff = ensure_utc(snapshot.cutoff_time)

    for comment in snapshot.comments:
        if comment.created_at > cutoff:
            violations.append(
                f"Comment {comment.comment_id} created_at {iso_utc(comment.created_at)} > cutoff {iso_utc(cutoff)}"
            )
        if comment.updated_at > cutoff:
            violations.append(
                f"Comment {comment.comment_id} updated_at {iso_utc(comment.updated_at)} > cutoff {iso_utc(cutoff)}"
            )

    for pr in snapshot.linked_prs:
        if pr.created_at > cutoff:
            violations.append(
                f"PR #{pr.pr_number} created_at {iso_utc(pr.created_at)} > cutoff {iso_utc(cutoff)}"
            )
        if pr.merged_at is not None and pr.merged_at > cutoff:
            violations.append(
                f"PR #{pr.pr_number} merged_at {iso_utc(pr.merged_at)} > cutoff {iso_utc(cutoff)}"
            )
        if pr.closed_at is not None and pr.closed_at > cutoff:
            violations.append(
                f"PR #{pr.pr_number} closed_at {iso_utc(pr.closed_at)} > cutoff {iso_utc(cutoff)}"
            )

    for ev in snapshot.timeline_events:
        if ev.created_at > cutoff:
            violations.append(
                f"Timeline event {ev.event} at {iso_utc(ev.created_at)} > cutoff {iso_utc(cutoff)}"
            )

    for item in snapshot.evidence_table:
        if item.visible_at > cutoff:
            violations.append(
                f"Evidence {item.evidence_id} visible_at {iso_utc(item.visible_at)} > cutoff {iso_utc(cutoff)}"
            )

    return violations


def collect_stratified_historical_samples(
    client: GitHubReadOnlyClient,
    *,
    repo: str,
    target_count: int = 40,
    run_time: datetime | None = None,
) -> list[tuple[str, Snapshot]]:
    """Collect stratified real issues from GitHub for manual human annotation.

    Balances across Section 6 label strata (bug, feature, question, duplicate,
    inactive, help wanted, good first issue) using minimal API listing calls
    without fabricating any Gold labels. Each issue receives a fixed historical
    cutoff timestamp before any closure.
    """
    utc_now = ensure_utc(run_time or datetime.now(timezone.utc))
    default_open_cutoff = compute_patrol_cutoff(utc_now)

    # Fetch open backlog pool in at most 2 listing pages to conserve rate limit.
    open_items, open_ok, open_err = client.get_paginated(
        f"/repos/{repo}/issues",
        params={
            "state": "open",
            "sort": "updated",
            "direction": "asc",
            "per_page": 100,
        },
        max_pages=2,
    )
    if not open_items and not open_ok:
        raise GitHubFetchError(
            f"Unable to fetch open issues from {repo}: {open_err or 'unknown error'}"
        )

    # Bucket eligible stale open issues by Section 6 strata.
    buckets: dict[str, list[dict[str, Any]]] = {lbl: [] for lbl in STRATUM_LABELS}
    fallback_open: list[dict[str, Any]] = []
    for item in open_items:
        if "pull_request" in item:
            continue
        num = item.get("number")
        updated_raw = item.get("updated_at")
        if not isinstance(num, int) or not isinstance(updated_raw, str):
            continue
        if parse_github_timestamp(updated_raw) >= default_open_cutoff:
            continue
        lower_names = {
            str(lbl.get("name", "")).strip().lower()
            for lbl in item.get("labels", [])
            if isinstance(lbl, dict) and lbl.get("name")
        }
        matched_any = False
        for stratum in STRATUM_LABELS:
            if stratum in lower_names:
                buckets[stratum].append(item)
                matched_any = True
        if not matched_any:
            fallback_open.append(item)

    # Reserve ~25% of target_count for recently closed issues observed strictly
    # before closure so annotators also see real LIKELY_FIXED candidates.
    closed_quota = min(max(6, target_count // 4), target_count // 2)
    open_quota = max(1, target_count - closed_quota)

    selected_raw: list[tuple[str, dict[str, Any], datetime]] = []
    seen_numbers: set[int] = set()

    # Round-robin across strata for balanced coverage.
    progress = True
    while len(selected_raw) < open_quota and progress:
        progress = False
        for stratum in STRATUM_LABELS:
            if len(selected_raw) >= open_quota:
                break
            while buckets[stratum]:
                candidate = buckets[stratum].pop(0)
                num = int(candidate["number"])
                if num in seen_numbers:
                    continue
                seen_numbers.add(num)
                selected_raw.append((stratum, candidate, default_open_cutoff))
                progress = True
                break

    # Supplement with closed issues at pre-close historical cutoff (closed_at - 1s).
    if closed_quota > 0 and (
        client.rate_limit.remaining is None or client.rate_limit.remaining > 10
    ):
        closed_items, _, _ = client.get_paginated(
            f"/repos/{repo}/issues",
            params={
                "state": "closed",
                "sort": "updated",
                "direction": "desc",
                "per_page": 100,
            },
            max_pages=1,
        )
        closed_added = 0
        for item in closed_items:
            if len(selected_raw) >= target_count or closed_added >= closed_quota:
                break
            if "pull_request" in item:
                continue
            num = item.get("number")
            closed_raw = item.get("closed_at")
            created_raw = item.get("created_at")
            if (
                not isinstance(num, int)
                or not isinstance(closed_raw, str)
                or not isinstance(created_raw, str)
                or num in seen_numbers
            ):
                continue
            closed_dt = parse_github_timestamp(closed_raw)
            created_dt = parse_github_timestamp(created_raw)
            if (closed_dt - created_dt) < timedelta(days=7):
                continue
            historical_cutoff = closed_dt - timedelta(seconds=1)
            lower_names = {
                str(lbl.get("name", "")).strip().lower()
                for lbl in item.get("labels", [])
                if isinstance(lbl, dict) and lbl.get("name")
            }
            stratum = next(
                (lbl for lbl in STRATUM_LABELS if lbl in lower_names),
                "closed_pre_close",
            )
            seen_numbers.add(num)
            selected_raw.append((stratum, item, historical_cutoff))
            closed_added += 1

    # Fill any remaining slots from unlabeled stale open issues.
    for item in fallback_open:
        if len(selected_raw) >= target_count:
            break
        num = int(item["number"])
        if num in seen_numbers:
            continue
        seen_numbers.add(num)
        selected_raw.append(("unlabeled_backlog", item, default_open_cutoff))

    results: list[tuple[str, Snapshot]] = []
    for stratum, issue_data, cutoff_dt in selected_raw:
        snap = build_snapshot_from_issue(
            client,
            repo=repo,
            issue_data=issue_data,
            cutoff_time=cutoff_dt,
            point_in_time=True,
        )
        results.append((stratum, snap))

    return results


def write_snapshots_jsonl(samples: list[LabeledSample], path: Path) -> None:
    """Write LabeledSample records to JSONL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for sample in samples:
            handle.write(sample.model_dump_json() + "\n")


def load_dataset_jsonl(path: Path) -> list[LabeledSample]:
    """Load LabeledSample records from JSONL."""
    samples: list[LabeledSample] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                data = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON on line {line_no} of {path}: {exc}") from exc
            if "snapshot" in data:
                samples.append(LabeledSample.model_validate(data))
            else:
                # Support bare Snapshot JSONL rows as unannotated samples.
                snap = Snapshot.model_validate(data)
                samples.append(LabeledSample(snapshot=snap, gold=None))
    return samples


def _build_evidence_preview(snapshot: Snapshot) -> str:
    """Create a concise, cutoff-safe evidence summary for human annotators."""
    parts: list[str] = []
    body_snippet = " ".join(snapshot.body.strip().split())[:220]
    if body_snippet:
        parts.append(f"Body: {body_snippet}")
    human_comments = [c for c in snapshot.comments if not c.is_bot]
    if human_comments:
        latest = human_comments[-1]
        c_snippet = " ".join(latest.body.strip().split())[:180]
        parts.append(
            f"Latest human comment ({latest.author}, {iso_utc(latest.created_at)}): {c_snippet}"
        )
    elif snapshot.comments:
        latest_bot = snapshot.comments[-1]
        parts.append(
            f"Only bot comments ({len(snapshot.comments)}); latest by {latest_bot.author}"
        )
    if snapshot.linked_prs:
        pr_bits = [
            f"PR #{pr.pr_number} [{pr.state_category.value}, closing={pr.is_closing_reference}] {pr.title[:60]}"
            for pr in snapshot.linked_prs
        ]
        parts.append("Linked PRs: " + "; ".join(pr_bits))
    return " | ".join(parts)


def export_annotation_csv(
    stratified_snapshots: list[tuple[str, Snapshot]],
    csv_path: Path,
) -> None:
    """Export real snapshots into a UTF-8-BOM CSV spreadsheet for manual labeling.

    Leaves all Gold columns intentionally blank so the human annotator supplies
    all ground truth labels.
    """
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    # UTF-8 with BOM ensures Microsoft Excel on Windows displays text cleanly.
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(ANNOTATION_CSV_COLUMNS))
        writer.writeheader()
        for stratum, snap in stratified_snapshots:
            human_count = sum(1 for c in snap.comments if not c.is_bot)
            bot_count = sum(1 for c in snap.comments if c.is_bot)
            pr_summary = "; ".join(
                f"#{pr.pr_number}:{pr.state_category.value}"
                + ("(closing)" if pr.is_closing_reference else "")
                for pr in snap.linked_prs
            )
            completeness_str = (
                "complete"
                if snap.completeness.is_complete
                else "incomplete:" + ",".join(snap.completeness.missing_fields)
            )
            writer.writerow(
                {
                    "snapshot_id": snap.snapshot_id,
                    "issue_number": snap.issue_number,
                    "issue_url": snap.issue_url,
                    "stratum_label": stratum,
                    "cutoff_time_utc": iso_utc(snap.cutoff_time),
                    "created_at_utc": iso_utc(snap.created_at),
                    "updated_at_at_cutoff_utc": iso_utc(snap.updated_at),
                    "title": snap.title,
                    "visible_labels": ", ".join(snap.labels),
                    "visible_assignees": ", ".join(snap.assignees),
                    "human_comment_count": human_count,
                    "bot_comment_count": bot_count,
                    "linked_prs_summary": pr_summary,
                    "completeness_status": completeness_str,
                    "evidence_preview": _build_evidence_preview(snap),
                    "gold_status": "",
                    "gold_good_first_issue": "",
                    "annotation_reason": "",
                    "disputed": "false",
                    "review_status": "unannotated",
                    "duplicate_group": f"issue-{snap.issue_number}",
                    "exclude_reason": "",
                }
            )


def _parse_optional_bool(raw: str) -> bool | None:
    cleaned = raw.strip().lower()
    if cleaned in ("", "null", "none", "n/a"):
        return None
    if cleaned in ("true", "yes", "1", "y"):
        return True
    if cleaned in ("false", "no", "0", "n"):
        return False
    raise ValueError(f"Invalid boolean value in annotation CSV: {raw!r}")


def import_gold_from_csv(
    snapshots_jsonl_path: Path,
    csv_path: Path,
    output_jsonl_path: Path,
) -> tuple[int, int, int]:
    """Merge manually annotated CSV rows with frozen snapshots into demo.jsonl.

    Returns (total_snapshots, labeled_count, excluded_count).
    """
    base_samples = load_dataset_jsonl(snapshots_jsonl_path)
    by_id: dict[str, Snapshot] = {s.snapshot.snapshot_id: s.snapshot for s in base_samples}

    gold_by_id: dict[str, Gold] = {}
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            sid = (row.get("snapshot_id") or "").strip()
            if not sid or sid not in by_id:
                continue
            snap = by_id[sid]
            status_raw = (row.get("gold_status") or "").strip().upper()
            exclude_reason = (row.get("exclude_reason") or "").strip() or None
            gold_status = PatrolStatus(status_raw) if status_raw else None
            gold_gfi = _parse_optional_bool(row.get("gold_good_first_issue") or "")
            disputed = _parse_optional_bool(row.get("disputed") or "false") or False
            review_raw = (row.get("review_status") or "").strip().lower()
            if exclude_reason:
                review_status = "excluded"
                gold_status = None
                gold_gfi = None
            elif review_raw in (
                "unannotated",
                "draft",
                "reviewed",
                "spot_checked",
                "dispute_resolved",
                "excluded",
            ):
                review_status = review_raw
            else:
                review_status = "draft" if gold_status is not None else "unannotated"

            dup_group = (row.get("duplicate_group") or "").strip() or f"issue-{snap.issue_number}"
            gold_by_id[sid] = Gold(
                snapshot_id=sid,
                issue_number=snap.issue_number,
                gold_status=gold_status,
                gold_good_first_issue=gold_gfi,
                annotation_reason=(row.get("annotation_reason") or "").strip(),
                disputed=disputed,
                review_status=review_status,
                duplicate_group=dup_group,
                split="demo",
                exclude_reason=exclude_reason,
            )

    merged: list[LabeledSample] = []
    labeled_count = 0
    excluded_count = 0
    for sample in base_samples:
        gold = gold_by_id.get(sample.snapshot.snapshot_id)
        if gold is not None:
            if gold.review_status == "excluded":
                excluded_count += 1
            elif gold.gold_status is not None:
                labeled_count += 1
        merged.append(LabeledSample(snapshot=sample.snapshot, gold=gold))

    write_snapshots_jsonl(merged, output_jsonl_path)
    return len(merged), labeled_count, excluded_count
