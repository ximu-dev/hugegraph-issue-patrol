"""Tests for feedback metrics, correction preservation, approval gate, rollback, and C-group guard."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from patrol.cache import PatrolCache
from patrol.config import PatrolConfig
from patrol.evaluator import run_offline_evaluation
from patrol.feedback import (
    RuleRegistry,
    compute_feedback_metrics,
    create_rule_proposal,
    replay_rule_proposal,
)
from patrol.pipeline import classify_snapshot
from patrol.reporting import select_priority_items
from patrol.rules import apply_post_filter_rules
from patrol.schemas import (
    Feedback,
    Gold,
    LabeledSample,
    PRStateCategory,
    PatrolStatus,
    Prediction,
    RuleAction,
    RuleDefinition,
    RuleSet,
)
from tests.conftest import make_pr, make_snapshot


def test_unanswered_feedback_not_counted_as_confirmation() -> None:
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    rows = [
        Feedback(
            feedback_id="f1",
            report_id="r1",
            snapshot_id="s1",
            snapshot_digest="d1",
            issue_number=1,
            original_status=PatrolStatus.LIKELY_FIXED,
            action="confirm",
            timestamp=now,
            source="real",
        ),
        Feedback(
            feedback_id="f2",
            report_id="r1",
            snapshot_id="s2",
            snapshot_digest="d2",
            issue_number=2,
            original_status=PatrolStatus.VALID,
            original_good_first_issue=True,
            action="correct",
            corrected_status=PatrolStatus.VALID,
            corrected_good_first_issue=False,
            reason="Active PR exists",
            timestamp=now,
            source="real",
        ),
        Feedback(
            feedback_id="f3",
            report_id="r1",
            snapshot_id="s3",
            snapshot_digest="d3",
            issue_number=3,
            original_status=PatrolStatus.NEEDS_INFO,
            action="no_response",
            timestamp=now,
            source="real",
        ),
    ]
    metrics = compute_feedback_metrics(rows, shown_priority_count=5)
    assert metrics.valid_feedback_count == 2
    assert metrics.no_response_count == 3
    assert metrics.feedback_rate == pytest.approx(2 / 5)
    # Confirmation rate is strictly 1 / 2 (NEVER counts 3 unanswered as confirm!).
    assert metrics.confirmation_rate == pytest.approx(1 / 2)


def test_confirmed_item_suppressed_until_new_evidence_and_correction_preserved(
    test_config: PatrolConfig,
    r0_ruleset: RuleSet,
) -> None:
    snap = make_snapshot(
        issue_number=501,
        linked_prs=[make_pr(801, state_category=PRStateCategory.MERGED, is_closing_reference=True)],
    )
    cache = PatrolCache(test_config.cache_dir)
    pred = classify_snapshot(
        snap,
        ruleset=r0_ruleset,
        config=test_config,
        cache=cache,
        namespace="online",
        use_llm=False,
    )
    assert pred.status == PatrolStatus.LIKELY_FIXED

    # Confirmed feedback with matching digest suppresses repeat display.
    confirm_fb = Feedback(
        feedback_id="fb-confirm",
        report_id="rep-1",
        snapshot_id=snap.snapshot_id,
        snapshot_digest=snap.content_digest,
        issue_number=501,
        original_status=PatrolStatus.LIKELY_FIXED,
        action="confirm",
        timestamp=datetime(2026, 12, 17, tzinfo=timezone.utc),
        source="real",
    )
    expanded, suppressed = select_priority_items(
        [(snap, pred)], prior_feedback={501: confirm_fb}
    )
    assert expanded == []
    assert suppressed == 1

    # Corrected feedback with matching digest preserves human judgment on rerun.
    correct_fb = Feedback(
        feedback_id="fb-correct",
        report_id="rep-1",
        snapshot_id=snap.snapshot_id,
        snapshot_digest=snap.content_digest,
        issue_number=501,
        original_status=PatrolStatus.LIKELY_FIXED,
        action="correct",
        corrected_status=PatrolStatus.VALID,
        corrected_good_first_issue=False,
        reason="Human verified issue still open.",
        timestamp=datetime(2026, 12, 17, tzinfo=timezone.utc),
        source="real",
    )
    preserved = classify_snapshot(
        snap,
        ruleset=r0_ruleset,
        config=test_config,
        cache=cache,
        namespace="online",
        use_llm=False,
        prior_feedback={501: correct_fb},
    )
    assert preserved.source == "feedback_override"
    assert preserved.status == PatrolStatus.VALID
    assert preserved.good_first_issue is False

    # Once snapshot content changes (new evidence), stale correction is NOT blindly applied.
    snap_changed = make_snapshot(
        issue_number=501,
        body="Updated evidence body",
        linked_prs=[make_pr(801, state_category=PRStateCategory.MERGED, is_closing_reference=True)],
    )
    recomputed = classify_snapshot(
        snap_changed,
        ruleset=r0_ruleset,
        config=test_config,
        cache=cache,
        namespace="online",
        use_llm=False,
        prior_feedback={501: correct_fb},
    )
    assert recomputed.source == "rule"


def test_simulated_feedback_blocked_from_formal_group_c_and_approval_rollback_lifecycle(
    test_config: PatrolConfig,
    r0_ruleset: RuleSet,
    tmp_path: Path,
) -> None:
    # Demonstrates exact Section 5 newcomer_active_work rule structure.
    snap = make_snapshot(
        issue_number=2764,
        linked_prs=[make_pr(2789, state_category=PRStateCategory.OPEN, is_closing_reference=False)],
    )
    sim_fb = Feedback(
        feedback_id="sim-1",
        report_id="rep-sim",
        snapshot_id=snap.snapshot_id,
        snapshot_digest=snap.content_digest,
        issue_number=2764,
        original_status=PatrolStatus.VALID,
        original_good_first_issue=True,
        action="correct",
        corrected_status=PatrolStatus.VALID,
        corrected_good_first_issue=False,
        reason="Simulated feedback: PR #2789 already active.",
        timestamp=datetime(2026, 12, 17, tzinfo=timezone.utc),
        source="simulated",
    )
    candidate_rule = RuleDefinition(
        rule_id="newcomer_active_work",
        version=2,
        when={"status": "VALID", "linked_implementation_active": True},
        then=RuleAction(good_first_issue=False),
        approval="pending",
    )
    # Verify exact Section 5 post-filter behavior preserves VALID status and overrides GFI=False.
    raw_pred = Prediction(
        snapshot_id=snap.snapshot_id,
        issue_number=2764,
        status=PatrolStatus.VALID,
        good_first_issue=True,
        reason="Subtask open.",
        evidence_ids=["issue-2764"],
        source="llm",
        rule_version="test",
        schema_version="v1.2",
    )
    minimal_rs = RuleSet(
        ruleset_id="test",
        version="v2",
        approval_status="approved",
        rules=[candidate_rule],
    )
    after_pf = apply_post_filter_rules(snap, raw_pred, minimal_rs)
    assert after_pf.status == PatrolStatus.VALID
    assert after_pf.good_first_issue is False

    registry = RuleRegistry(tmp_path / "reg", Path("rules/r0.yaml"))
    active_before = registry.get_active_ruleset()

    proposal, candidate_ruleset = create_rule_proposal(
        base_ruleset=active_before,
        candidate_rule=candidate_rule,
        source_feedback=[sim_fb],
        new_version="r0.2-sim",
        scope="Active PR newcomer exclusion",
    )
    registry.save_candidate(candidate_ruleset)

    # Candidate rule MUST NOT take effect before approval.
    assert registry.get_active_ruleset().version == active_before.version

    # Replay on batch first (required before approval).
    sample = LabeledSample(
        snapshot=snap,
        gold=Gold(
            snapshot_id=snap.snapshot_id,
            issue_number=2764,
            gold_status=PatrolStatus.VALID,
            gold_good_first_issue=False,
            review_status="reviewed",
            duplicate_group="grp-2764",
            split="demo",
        ),
    )
    cache = PatrolCache(test_config.cache_dir)
    proposal, _ = replay_rule_proposal(
        proposal=proposal,
        active_ruleset=active_before,
        candidate_ruleset=candidate_ruleset,
        samples=[sample],
        config=test_config,
        cache=cache,
        use_llm=False,
        trigger_issue_numbers=[2764],
    )

    # Mutated content hash must fail approval (forces re-replay & re-review).
    with pytest.raises(ValueError, match="Rule content changed"):
        registry.approve_proposal(
            proposal=proposal,
            candidate_ruleset=candidate_ruleset,
            expected_content_hash="tampered-hash",
            approver="maintainer",
        )

    # Exact reviewed hash succeeds.
    approved_prop, approved_rs = registry.approve_proposal(
        proposal=proposal,
        candidate_ruleset=candidate_ruleset,
        expected_content_hash=proposal.content_hash,
        approver="maintainer",
    )
    assert approved_prop.approval_status == "approved"
    assert registry.get_active_ruleset().version == "r0.2-sim"

    # Simulated feedback ruleset MUST be rejected from formal Group C!
    with pytest.raises(ValueError, match="Simulated feedback rulesets are strictly forbidden"):
        run_offline_evaluation(
            samples=[sample],
            groups=["C"],
            ruleset_r0=r0_ruleset,
            ruleset_r1=approved_rs,
            config=test_config,
            cache=cache,
        )

    # Rollback cleanly restores previous approved version.
    restored = registry.rollback()
    assert restored.version == active_before.version
