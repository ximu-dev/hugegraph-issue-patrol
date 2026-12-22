"""Tests for deterministic rule safety invariants and conflict detection (Section 3 & 8)."""

from __future__ import annotations

from datetime import datetime, timezone

from patrol.rules import (
    apply_post_filter_rules,
    detect_rule_conflicts,
    evaluate_classify_rules,
)
from patrol.schemas import (
    CommentRecord,
    CompletenessInfo,
    PRStateCategory,
    PatrolStatus,
    Prediction,
    RuleAction,
    RuleDefinition,
    RuleSet,
)
from tests.conftest import make_pr, make_snapshot


def test_inactive_duplicate_bot_close_workaround_unmerged_pr_never_cause_likely_fixed(
    r0_ruleset: RuleSet,
) -> None:
    # 1. inactive + duplicate + bot stale close comment
    snap_inactive = make_snapshot(
        issue_number=201,
        labels=["inactive", "duplicate"],
        comments=[
            CommentRecord(
                comment_id=1,
                evidence_id="comment-1",
                author="stale[bot]",
                is_bot=True,
                body="This issue is stale and will be automatically closed.",
                created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
                updated_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
                url="https://github.com/apache/hugegraph/issues/201#issuecomment-1",
            )
        ],
    )
    pred_inactive = evaluate_classify_rules(snap_inactive, r0_ruleset)
    assert pred_inactive is None or pred_inactive.status != PatrolStatus.LIKELY_FIXED

    # 2. Temporary workaround comment by reporter
    snap_workaround = make_snapshot(
        issue_number=202,
        comments=[
            CommentRecord(
                comment_id=2,
                evidence_id="comment-2",
                author="alice",
                is_bot=False,
                body="As a temporary workaround I disabled cache, works now for bypass only.",
                created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
                updated_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
                url="https://github.com/apache/hugegraph/issues/202#issuecomment-2",
            )
        ],
    )
    pred_workaround = evaluate_classify_rules(snap_workaround, r0_ruleset)
    assert pred_workaround is None or pred_workaround.status != PatrolStatus.LIKELY_FIXED

    # 3. Unmerged PRs (DRAFT, OPEN, CLOSED_UNMERGED) never cause LIKELY_FIXED
    for idx, state in enumerate(
        (PRStateCategory.DRAFT, PRStateCategory.OPEN, PRStateCategory.CLOSED_UNMERGED),
        start=203,
    ):
        snap_pr = make_snapshot(
            issue_number=idx,
            linked_prs=[make_pr(900 + idx, state_category=state, is_closing_reference=True)],
        )
        pred_pr = evaluate_classify_rules(snap_pr, r0_ruleset)
        assert pred_pr is None or pred_pr.status != PatrolStatus.LIKELY_FIXED


def test_merged_pr_with_post_merge_repro_blocks_likely_fixed(r0_ruleset: RuleSet) -> None:
    snap = make_snapshot(
        issue_number=210,
        linked_prs=[
            make_pr(
                910,
                state_category=PRStateCategory.MERGED,
                is_closing_reference=True,
                merged_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
            )
        ],
        comments=[
            CommentRecord(
                comment_id=10,
                evidence_id="comment-10",
                author="bob",
                is_bot=False,
                body="I upgraded after PR #910 merged and this bug still reproduces.",
                created_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
                updated_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
                url="https://github.com/apache/hugegraph/issues/210#issuecomment-10",
            )
        ],
    )
    pred = evaluate_classify_rules(snap, r0_ruleset)
    assert pred is None or pred.status != PatrolStatus.LIKELY_FIXED


def test_merged_closing_pr_without_repro_returns_likely_fixed_with_evidence(
    r0_ruleset: RuleSet,
) -> None:
    snap = make_snapshot(
        issue_number=211,
        linked_prs=[
            make_pr(
                911,
                state_category=PRStateCategory.MERGED,
                is_closing_reference=True,
                merged_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
            )
        ],
    )
    pred = evaluate_classify_rules(snap, r0_ruleset)
    assert pred is not None
    assert pred.status == PatrolStatus.LIKELY_FIXED
    assert pred.good_first_issue is None
    assert "pr-911" in pred.evidence_ids
    assert pred.matched_rule_id == "r0_merged_closing_pr"


def test_active_pr_and_assigned_and_umbrella_never_recommend_good_first_issue(
    r0_ruleset: RuleSet,
) -> None:
    # Active Draft PR (matches spec #3148 / PR #3144 scenario)
    snap_draft = make_snapshot(
        issue_number=3148,
        labels=["good first issue", "feature"],
        linked_prs=[make_pr(3144, state_category=PRStateCategory.DRAFT, is_closing_reference=False)],
    )
    pred_draft = evaluate_classify_rules(snap_draft, r0_ruleset)
    assert pred_draft is not None
    assert pred_draft.status == PatrolStatus.VALID
    assert pred_draft.good_first_issue is False
    assert "pr-3144" in pred_draft.evidence_ids

    # Assigned issue post-filter
    snap_assigned = make_snapshot(
        issue_number=212,
        labels=["good first issue"],
        assignees=["contributor1"],
    )
    llm_like_pred = Prediction(
        snapshot_id=snap_assigned.snapshot_id,
        issue_number=212,
        status=PatrolStatus.VALID,
        good_first_issue=True,
        reason="Clear task.",
        evidence_ids=["issue-212"],
        source="llm",
        rule_version="r0.1",
        schema_version="v1.2",
    )
    filtered_assigned = apply_post_filter_rules(snap_assigned, llm_like_pred, r0_ruleset)
    assert filtered_assigned.status == PatrolStatus.VALID
    assert filtered_assigned.good_first_issue is False

    # Parent umbrella issue labeled good first issue
    snap_umbrella = make_snapshot(
        issue_number=213,
        title="Umbrella tracker for storage refactor",
        body="- [ ] Subtask 1\n- [ ] Subtask 2\n- [ ] Subtask 3",
        labels=["good first issue"],
    )
    pred_umbrella = llm_like_pred.model_copy(
        update={
            "snapshot_id": snap_umbrella.snapshot_id,
            "issue_number": 213,
            "evidence_ids": ["issue-213"],
        }
    )
    filtered_umbrella = apply_post_filter_rules(snap_umbrella, pred_umbrella, r0_ruleset)
    assert filtered_umbrella.good_first_issue is False


def test_incomplete_data_routes_to_abstain_guard(r0_ruleset: RuleSet) -> None:
    snap = make_snapshot(
        issue_number=215,
        completeness=CompletenessInfo(
            is_complete=False,
            missing_fields=["timeline"],
            failure_reasons=["HTTP 403 rate limit"],
        ),
    )
    pred = evaluate_classify_rules(snap, r0_ruleset)
    assert pred is not None
    assert pred.status == PatrolStatus.ABSTAIN
    assert pred.source == "guard"
    assert pred.failure_reason is not None


def test_unanswered_info_request_vs_answered(r0_ruleset: RuleSet) -> None:
    snap_unanswered = make_snapshot(
        issue_number=220,
        author="alice",
        comments=[
            CommentRecord(
                comment_id=20,
                evidence_id="comment-20",
                author="maintainer1",
                is_bot=False,
                body="Could you provide the HugeGraph version and full stack trace?",
                created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
                updated_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
                url="https://github.com/apache/hugegraph/issues/220#issuecomment-20",
            )
        ],
    )
    pred = evaluate_classify_rules(snap_unanswered, r0_ruleset)
    assert pred is not None
    assert pred.status == PatrolStatus.NEEDS_INFO
    assert "comment-20" in pred.evidence_ids

    # Once reporter replies substantively, rule does not auto-classify NEEDS_INFO.
    snap_answered = make_snapshot(
        issue_number=220,
        author="alice",
        comments=snap_unanswered.comments
        + [
            CommentRecord(
                comment_id=21,
                evidence_id="comment-21",
                author="alice",
                is_bot=False,
                body="HugeGraph 1.3.0 with RocksDB backend. Stacktrace: NullPointerException at GraphTransaction.java:214",
                created_at=datetime(2026, 2, 2, tzinfo=timezone.utc),
                updated_at=datetime(2026, 2, 2, tzinfo=timezone.utc),
                url="https://github.com/apache/hugegraph/issues/220#issuecomment-21",
            )
        ],
    )
    pred_answered = evaluate_classify_rules(snap_answered, r0_ruleset)
    assert pred_answered is None


def test_rule_conflict_detector_flags_overlapping_disagreeing_rules() -> None:
    r1 = RuleDefinition(
        rule_id="rule_a",
        stage="classify",
        when={"has_merged_pr": True},
        then=RuleAction(status=PatrolStatus.LIKELY_FIXED, evidence_selectors=["issue"]),
    )
    r2 = RuleDefinition(
        rule_id="rule_b",
        stage="classify",
        when={"has_merged_pr": True},
        then=RuleAction(status=PatrolStatus.VALID, evidence_selectors=["issue"]),
    )
    conflicts = detect_rule_conflicts([r1, r2])
    assert len(conflicts) == 1
    assert "rule_a" in conflicts[0] and "rule_b" in conflicts[0]
