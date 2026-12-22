"""Contributor confirmations in the read-only Demo baseline."""

from datetime import datetime, timezone

import pytest

from patrol.cache import PatrolCache, build_prediction_cache_key
from patrol.config import PatrolConfig
from patrol.pipeline import classify_snapshot
from patrol.rules import apply_post_filter_rules, evaluate_classify_rules
from patrol.schemas import (
    CommentRecord, PatrolStatus, Prediction, PRStateCategory, RuleSet, TimelineEventRecord,
)
from tests.conftest import make_pr, make_snapshot


def comment(text: str, number: int = 1, role: str = "CONTRIBUTOR") -> CommentRecord:
    when = datetime(2026, 2, number, tzinfo=timezone.utc)
    return CommentRecord(
        comment_id=number, evidence_id=f"comment-{number}",
        author="dev", author_association=role, body=text,
        created_at=when, updated_at=when,
        url=f"https://github.com/apache/hugegraph/issues/1001#issuecomment-{number}",
    )


@pytest.mark.parametrize("text, role", [
    ("感谢反馈，0.12版本已经修复了该问题，建议使用新的版本试试。详见："
     "https://github.com/apache/incubator-hugegraph/issues/1626", "CONTRIBUTOR"),
    ("此问题已在 v2.1.0 中解决，见 #210。", "MEMBER"),
    ("Fixed in v1.4.3. See https://github.com/apache/hugegraph/issues/712.", "OWNER"),
    ("Resolved in version 2.0. See #89.", "COLLABORATOR"),
])
def test_versioned_fix_needs_no_reporter_reply(
    text: str, role: str, r0_ruleset: RuleSet, test_config: PatrolConfig,
) -> None:
    snapshot = make_snapshot(
        labels=["duplicate", "bug"], comments=[comment(text, role=role)]
    )
    for use_llm in (False, True):
        result = classify_snapshot(
            snapshot, ruleset=r0_ruleset, config=test_config,
            cache=PatrolCache(test_config.cache_dir), namespace="replay", use_llm=use_llm,
        )
        assert result.status == PatrolStatus.LIKELY_FIXED
        assert result.source == "rule" and result.llm_attempts == 0
        assert result.matched_rule_id == "r0_contributor_versioned_fix"
        assert result.evidence_ids == ["issue-1001", "comment-1"]
        assert result.good_first_issue is None


@pytest.mark.parametrize("text", [
    "seems it has been fixed, please check it.",
    "Seems fixed in 0.12, see #88",
    "Will be fixed in 0.12, see #88",
    "已修复，见 #88。",
    "0.12 已修复该问题。",
    "0.12 版本已修复该问题吗？见 #88",
    "Fixed in 0.12 as a temporary workaround, see #88",
    "Fixed in 0.12, see https://github.com/another/project/issues/888",
    "Fixed in 0.12, see #1001",
    "> Fixed in 0.12, see #88",
    "0.12 已修复的是另一个问题，见 #88",
    "Not fixed in 0.12, see #88",
])
def test_uncorroborated_claim_cannot_close(text: str, r0_ruleset: RuleSet) -> None:
    snapshot = make_snapshot(comments=[comment(text)])
    pred = evaluate_classify_rules(snapshot, r0_ruleset)
    assert pred is None or pred.status != PatrolStatus.LIKELY_FIXED
    model = Prediction(
        snapshot_id=snapshot.snapshot_id, issue_number=1001, status=PatrolStatus.LIKELY_FIXED,
        source="llm", reason="Confirmed.", evidence_ids=["comment-1"],
        rule_version=r0_ruleset.version, schema_version="v1.2",
    )
    filtered = apply_post_filter_rules(snapshot, model, r0_ruleset)
    assert filtered.status == PatrolStatus.ABSTAIN and filtered.failure_reason


@pytest.mark.parametrize("case", [
    "bot", "no_role", "late_edit", "missing_evidence", "reopened", "active_pr",
    "unmerged", "later_repro", "contradiction", "split_comments",
])
def test_source_and_counterevidence(case: str, r0_ruleset: RuleSet) -> None:
    c = comment("Fixed in 1.2.3, see #88.")
    s = make_snapshot(comments=[c])
    if case == "bot":
        c.is_bot = True
    elif case == "no_role":
        c.author_association = "NONE"
    elif case == "late_edit":
        c.updated_at = datetime(2027, 1, 1, tzinfo=timezone.utc)
    elif case == "missing_evidence":
        s.evidence_table = s.evidence_table[:1]
    elif case == "reopened":
        s.timeline_events.append(TimelineEventRecord(event="reopened", created_at=s.updated_at))
    elif case in ("active_pr", "unmerged"):
        state = PRStateCategory.OPEN if case == "active_pr" else PRStateCategory.CLOSED_UNMERGED
        s.linked_prs = [make_pr(88, state_category=state)]
    elif case == "later_repro":
        s.comments.append(comment("升级后仍可复现。", 2, "NONE"))
    elif case == "contradiction":
        s.comments.append(comment("This still fails on 1.2.3.", 2))
    else:
        s = make_snapshot(comments=[comment("Fixed in 1.2.3."), comment("See #88.", 2)])
    result = evaluate_classify_rules(s, r0_ruleset)
    assert result is None or result.status != PatrolStatus.LIKELY_FIXED


def test_roles_invalidate_even_a_legacy_digest(
    r0_ruleset: RuleSet, test_config: PatrolConfig,
) -> None:
    s = make_snapshot(comments=[comment("Fixed in 2.3, see #88.")])
    old_key = build_prediction_cache_key(
        snapshot=s, ruleset=r0_ruleset, config=test_config, use_llm=False,
    )
    s.comments[0].author_association = "NONE"
    assert build_prediction_cache_key(
        snapshot=s, ruleset=r0_ruleset, config=test_config, use_llm=False,
    ) != old_key
