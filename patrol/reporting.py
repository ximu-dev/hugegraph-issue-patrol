"""Markdown patrol report and feedback.csv generation (Section 4)."""

from __future__ import annotations

import csv
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from patrol.config import DEFAULT_MAX_EXPANDED_ITEMS
from patrol.schemas import (
    Feedback,
    PatrolStatus,
    Prediction,
    Snapshot,
    VALID_RECOMMENDATION_STATUSES,
    iso_utc,
)

ACTIONABILITY_PRIORITY: dict[PatrolStatus, int] = {
    PatrolStatus.LIKELY_FIXED: 1,
    PatrolStatus.NEEDS_INFO: 2,
    PatrolStatus.VALID: 3,
    PatrolStatus.ABSTAIN: 99,
}

FEEDBACK_CSV_COLUMNS: tuple[str, ...] = (
    "report_id",
    "snapshot_id",
    "snapshot_digest",
    "issue_number",
    "issue_url",
    "title",
    "original_status",
    "original_good_first_issue",
    "reason",
    "action",
    "corrected_status",
    "corrected_good_first_issue",
    "feedback_reason",
    "feedback_source",
)


@dataclass
class PatrolReportSummary:
    """Aggregated counts verified to add up cleanly."""

    report_id: str
    total_processed: int
    likely_fixed_count: int
    needs_info_count: int
    valid_count: int
    abstain_count: int
    good_first_issue_true_count: int
    incomplete_count: int
    suppressed_confirmed_count: int
    expanded_count: int
    rule_hit_count: int
    llm_call_count: int
    llm_retry_count: int
    cache_hit_count: int
    total_tokens: int


def format_evidence_links(snapshot: Snapshot, evidence_ids: list[str]) -> str:
    """Resolve evidence IDs exclusively via snapshot.evidence_table into Markdown links.

    Hallucinated or unknown IDs can never become clickable URLs.
    """
    ev_map = snapshot.evidence_map()
    links: list[str] = []
    for eid in evidence_ids:
        item = ev_map.get(eid)
        if item is not None:
            links.append(f"[{eid}]({item.source_url})")
    return ", ".join(links) if links else "(none)"


def _format_gfi_display(pred: Prediction) -> str:
    if pred.good_first_issue is True:
        return "`true`"
    if pred.good_first_issue is False:
        return "`false`"
    if pred.good_first_issue_reason:
        return f"`null` ({pred.good_first_issue_reason})"
    return "`null`"


def select_priority_items(
    pairs: list[tuple[Snapshot, Prediction]],
    *,
    prior_feedback: dict[int, Feedback] | None = None,
    max_expanded: int = DEFAULT_MAX_EXPANDED_ITEMS,
) -> tuple[list[tuple[Snapshot, Prediction]], int]:
    """Select and stably sort actionable priority items for report expansion.

    Rules (Section 4):
    - Exclude ABSTAIN items (never pad top-N without sufficient evidence).
    - Exclude items previously confirmed by maintainers when snapshot_digest
      is unchanged (no new evidence).
    - Sort by actionability tier (LIKELY_FIXED -> NEEDS_INFO -> VALID),
      then by updated_at ascending, then issue_number ascending.
    """
    suppressed_confirmed = 0
    actionable: list[tuple[Snapshot, Prediction]] = []

    for snap, pred in pairs:
        if pred.status not in VALID_RECOMMENDATION_STATUSES:
            continue
        if prior_feedback and snap.issue_number in prior_feedback:
            fb = prior_feedback[snap.issue_number]
            if (
                fb.action == "confirm"
                and fb.snapshot_digest == snap.content_digest
            ):
                suppressed_confirmed += 1
                continue
        actionable.append((snap, pred))

    actionable.sort(
        key=lambda item: (
            ACTIONABILITY_PRIORITY[item[1].status],
            item[0].updated_at,
            item[0].issue_number,
        )
    )
    return actionable[:max_expanded], suppressed_confirmed


def generate_patrol_report_and_feedback(
    *,
    repo: str,
    run_time: datetime,
    cutoff_time: datetime,
    query_params: dict[str, object],
    pairs: list[tuple[Snapshot, Prediction]],
    report_path: Path,
    feedback_csv_path: Path,
    prior_feedback: dict[int, Feedback] | None = None,
    max_expanded: int = DEFAULT_MAX_EXPANDED_ITEMS,
    pagination_complete: bool = True,
    pagination_error: str | None = None,
    report_id: str | None = None,
) -> PatrolReportSummary:
    """Write report.md and feedback.csv and return verified summary metrics."""
    resolved_report_id = report_id or f"patrol-{run_time.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"

    expanded, suppressed_confirmed = select_priority_items(
        pairs,
        prior_feedback=prior_feedback,
        max_expanded=max_expanded,
    )

    counts = {
        PatrolStatus.LIKELY_FIXED: 0,
        PatrolStatus.NEEDS_INFO: 0,
        PatrolStatus.VALID: 0,
        PatrolStatus.ABSTAIN: 0,
    }
    gfi_true_count = 0
    incomplete_count = 0
    rule_hit_count = 0
    llm_call_count = 0
    llm_retry_count = 0
    cache_hit_count = 0
    total_tokens = 0

    for snap, pred in pairs:
        counts[pred.status] += 1
        if pred.good_first_issue is True:
            gfi_true_count += 1
        if not snap.completeness.is_complete:
            incomplete_count += 1
        if pred.from_cache:
            cache_hit_count += 1
        elif pred.llm_attempts > 0:
            # Count the call even if a post-filter replaced the model decision.
            llm_call_count += 1
            if pred.llm_attempts > 1:
                llm_retry_count += 1
        elif pred.source in ("rule", "guard"):
            rule_hit_count += 1
        total_tokens += pred.total_tokens

    total_processed = len(pairs)
    assert (
        counts[PatrolStatus.LIKELY_FIXED]
        + counts[PatrolStatus.NEEDS_INFO]
        + counts[PatrolStatus.VALID]
        + counts[PatrolStatus.ABSTAIN]
        == total_processed
    ), "Status breakdown must sum to total_processed"

    summary = PatrolReportSummary(
        report_id=resolved_report_id,
        total_processed=total_processed,
        likely_fixed_count=counts[PatrolStatus.LIKELY_FIXED],
        needs_info_count=counts[PatrolStatus.NEEDS_INFO],
        valid_count=counts[PatrolStatus.VALID],
        abstain_count=counts[PatrolStatus.ABSTAIN],
        good_first_issue_true_count=gfi_true_count,
        incomplete_count=incomplete_count,
        suppressed_confirmed_count=suppressed_confirmed,
        expanded_count=len(expanded),
        rule_hit_count=rule_hit_count,
        llm_call_count=llm_call_count,
        llm_retry_count=llm_retry_count,
        cache_hit_count=cache_hit_count,
        total_tokens=total_tokens,
    )

    remaining_actionable = (
        counts[PatrolStatus.LIKELY_FIXED]
        + counts[PatrolStatus.NEEDS_INFO]
        + counts[PatrolStatus.VALID]
        - suppressed_confirmed
        - len(expanded)
    )

    lines: list[str] = [
        f"# HugeGraph Issue Backlog Patrol Report ({repo})",
        "",
        "> **Read-Only Notice:** This run performed read-only GitHub API queries only. No comments, labels, assignments, or issue closures were written.",
        "> **Sampling Notice:** Online top-N selection (`updated_at ASC, issue_number ASC`) is strictly for pipeline verification and is NOT a random repository sample.",
        "",
        "## Run Metadata & Summary",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Report ID | `{resolved_report_id}` |",
        f"| Repository | `{repo}` |",
        f"| Run Time (UTC) | `{iso_utc(run_time)}` |",
        f"| 90-Day Cutoff (UTC, `updated_at < cutoff`) | `{iso_utc(cutoff_time)}` |",
        f"| Query Parameters | `{query_params}` |",
        f"| Listing Pagination Complete | `{pagination_complete}`"
        + (f" ({pagination_error})" if pagination_error else "")
        + " |",
        f"| Total Processed Issues | **{summary.total_processed}** |",
        f"| `LIKELY_FIXED` | {summary.likely_fixed_count} |",
        f"| `NEEDS_INFO` | {summary.needs_info_count} |",
        f"| `VALID` | {summary.valid_count} |",
        f"| `ABSTAIN` (Human Review) | {summary.abstain_count} |",
        f"| `good_first_issue = true` | {summary.good_first_issue_true_count} |",
        f"| Incomplete Collection Count | {summary.incomplete_count} |",
        f"| Suppressed (Previously Confirmed, Unchanged) | {summary.suppressed_confirmed_count} |",
        f"| Expanded Priority Items | {summary.expanded_count} (max {max_expanded}) |",
        f"| Unexpanded Actionable Items | {max(0, remaining_actionable)} |",
        "",
        "## Execution Telemetry (Measured)",
        "",
        "| Telemetry | Measured Value |",
        "| --- | --- |",
        f"| Deterministic Rule / Guard Decisions (No LLM) | {summary.rule_hit_count} |",
        f"| Live LLM Calls | {summary.llm_call_count} |",
        f"| LLM Validation Retries | {summary.llm_retry_count} |",
        f"| Cache Hits | {summary.cache_hit_count} |",
        f"| Measured Total Tokens | {summary.total_tokens} |",
        "",
        f"## Priority Recommendations (Top {len(expanded)} of {max_expanded} Max)",
        "",
    ]

    if not expanded:
        lines.append(
            "_No actionable items met evidence criteria for expansion. "
            "No placeholder recommendations were added._"
        )
        lines.append("")
    else:
        lines.extend(
            [
                "| Issue | Recommendation | `good_first_issue` | Reason | Source Evidence |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for snap, pred in expanded:
            safe_title = snap.title.replace("|", "\\|").replace("\n", " ")
            safe_reason = pred.reason.replace("|", "\\|").replace("\n", " ")
            links = format_evidence_links(snap, pred.evidence_ids)
            lines.append(
                f"| [#{snap.issue_number}]({snap.issue_url}) {safe_title} | "
                f"`{pred.status.value}` ({pred.source}) | "
                f"{_format_gfi_display(pred)} | "
                f"{safe_reason} | "
                f"{links} |"
            )
        lines.append("")

    # Separate breakdown of abstained / incomplete items for transparency.
    incomplete_pairs = [
        (snap, pred) for snap, pred in pairs if not snap.completeness.is_complete
    ]
    if incomplete_pairs:
        lines.extend(
            [
                f"## Incomplete Evidence Items ({len(incomplete_pairs)})",
                "",
                "These items had incomplete GitHub fetches and were NOT treated as unassigned, PR-free, or resolved:",
                "",
                "| Issue | Missing Fields | Failure Reasons |",
                "| --- | --- | --- |",
            ]
        )
        for snap, _ in incomplete_pairs:
            mf = ", ".join(snap.completeness.missing_fields) or "unknown"
            fr = "; ".join(snap.completeness.failure_reasons).replace("|", "\\|")
            lines.append(
                f"| [#{snap.issue_number}]({snap.issue_url}) | `{mf}` | {fr} |"
            )
        lines.append("")

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8")

    # Write feedback.csv containing ONLY the expanded priority items (Section 4).
    feedback_csv_path.parent.mkdir(parents=True, exist_ok=True)
    with feedback_csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(FEEDBACK_CSV_COLUMNS))
        writer.writeheader()
        for snap, pred in expanded:
            gfi_str = (
                "true"
                if pred.good_first_issue is True
                else ("false" if pred.good_first_issue is False else "null")
            )
            writer.writerow(
                {
                    "report_id": resolved_report_id,
                    "snapshot_id": snap.snapshot_id,
                    "snapshot_digest": snap.content_digest,
                    "issue_number": snap.issue_number,
                    "issue_url": snap.issue_url,
                    "title": snap.title,
                    "original_status": pred.status.value,
                    "original_good_first_issue": gfi_str,
                    "reason": pred.reason,
                    "action": "",
                    "corrected_status": "",
                    "corrected_good_first_issue": "",
                    "feedback_reason": "",
                    "feedback_source": "real",
                }
            )

    return summary
