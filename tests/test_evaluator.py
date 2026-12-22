"""Tests for offline replay, dataset isolation, A/B metrics, and annotation round-trip."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from patrol.cache import PatrolCache
from patrol.config import PatrolConfig
from patrol.dataset import (
    assert_no_post_cutoff_leakage,
    export_annotation_csv,
    import_gold_from_csv,
    write_snapshots_jsonl,
)
from patrol.evaluator import (
    check_dataset_integrity,
    compute_group_metrics,
    run_offline_evaluation,
    write_evaluation_report,
)
from patrol.llm import OpenAICompatibleLLMClient
from patrol.reporting import generate_patrol_report_and_feedback
from patrol.schemas import (
    Prediction,
    CommentRecord,
    Gold,
    LabeledSample,
    PRStateCategory,
    PatrolStatus,
    RuleSet,
)
from tests.conftest import make_pr, make_snapshot


def test_group_a_never_calls_llm_and_metrics_compute_exact_denominators(
    test_config: PatrolConfig,
    r0_ruleset: RuleSet,
    tmp_path: Path,
) -> None:
    # Sample 1: Rule R0 matches LIKELY_FIXED (merged closing PR) -> Gold LIKELY_FIXED (TP)
    s1 = make_snapshot(
        issue_number=401,
        linked_prs=[make_pr(701, state_category=PRStateCategory.MERGED, is_closing_reference=True)],
    )
    g1 = Gold(
        snapshot_id=s1.snapshot_id,
        issue_number=401,
        gold_status=PatrolStatus.LIKELY_FIXED,
        gold_good_first_issue=None,
        review_status="reviewed",
        duplicate_group="grp-401",
        split="demo",
    )

    # Sample 2: Rule R0 abstains -> Group B calls LLM -> predicts VALID + good_first_issue=True (Gold VALID, True)
    s2 = make_snapshot(issue_number=402, title="Add metrics counter")
    g2 = Gold(
        snapshot_id=s2.snapshot_id,
        issue_number=402,
        gold_status=PatrolStatus.VALID,
        gold_good_first_issue=True,
        review_status="reviewed",
        duplicate_group="grp-402",
        split="demo",
    )

    # Sample 3: Rule R0 abstains -> Group B calls LLM -> falsely predicts LIKELY_FIXED (False Close!)
    s3 = make_snapshot(issue_number=403, title="Still failing query")
    g3 = Gold(
        snapshot_id=s3.snapshot_id,
        issue_number=403,
        gold_status=PatrolStatus.VALID,
        gold_good_first_issue=False,
        review_status="reviewed",
        duplicate_group="grp-403",
        split="demo",
    )

    samples = [
        LabeledSample(snapshot=s1, gold=g1),
        LabeledSample(snapshot=s2, gold=g2),
        LabeledSample(snapshot=s3, gold=g3),
    ]

    llm_calls = {"count": 0}

    def llm_handler(request: httpx.Request) -> httpx.Response:
        llm_calls["count"] += 1
        req_text = request.content.decode("utf-8")
        if "ISSUE_NUMBER: 402" in req_text:
            payload = {
                "status": "VALID",
                "good_first_issue": True,
                "reason": "Clear scoped enhancement.",
                "evidence_ids": ["issue-402"],
            }
        else:
            payload = {
                "status": "LIKELY_FIXED",
                "good_first_issue": None,
                "reason": "Incorrectly assumed fixed.",
                "evidence_ids": ["issue-403"],
            }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125},
            },
        )

    cache = PatrolCache(test_config.cache_dir)
    with OpenAICompatibleLLMClient(
        test_config, transport=httpx.MockTransport(llm_handler)
    ) as client:
        # Run Group A alone first to prove LLM is NEVER called.
        res_a_only, warnings = run_offline_evaluation(
            samples=samples,
            groups=["A"],
            ruleset_r0=r0_ruleset,
            config=test_config,
            cache=cache,
            llm_client=client,
        )
        assert llm_calls["count"] == 0
        assert warnings == []

        # Run Group A and B together.
        results, _ = run_offline_evaluation(
            samples=samples,
            groups=["A", "B"],
            ruleset_r0=r0_ruleset,
            config=test_config,
            cache=cache,
            llm_client=client,
        )

    # Group A checks
    res_a = results["A"]
    assert res_a.actual_llm_calls == 0
    assert res_a.full_sample_accuracy.numerator == 1
    assert res_a.full_sample_accuracy.denominator == 3  # ABSTAIN counts in denominator!
    assert res_a.coverage.numerator == 1
    assert res_a.coverage.denominator == 3
    assert res_a.recommended_accuracy.numerator == 1
    assert res_a.recommended_accuracy.denominator == 1
    # Gold VALID had 2 samples, Group A abstained on both -> FN = 2 -> Recall = 0/2
    assert res_a.per_class[PatrolStatus.VALID].fn == 2
    assert res_a.per_class[PatrolStatus.VALID].recall.numerator == 0
    assert res_a.per_class[PatrolStatus.VALID].recall.denominator == 2
    # Structured output denominator is 0 -> N/A
    assert res_a.structured_first_try_rate.format().startswith("N/A")

    # Group B checks
    res_b = results["B"]
    # Rule handled #401 (NOT counted in LLM denominator!), LLM called for #402 and #403.
    assert res_b.actual_llm_calls == 2
    assert res_b.structured_first_try_rate.numerator == 2
    assert res_b.structured_first_try_rate.denominator == 2
    assert res_b.full_sample_accuracy.numerator == 2
    assert res_b.full_sample_accuracy.denominator == 3
    assert res_b.false_close_issues == [403]
    # LIKELY_FIXED FPR: 1 FP out of 2 non-LIKELY_FIXED samples
    assert res_b.per_class[PatrolStatus.LIKELY_FIXED].fpr.numerator == 1
    assert res_b.per_class[PatrolStatus.LIKELY_FIXED].fpr.denominator == 2
    # good_first_issue precision/recall on Gold VALID samples (#402 True->True, #403 False->None)
    assert res_b.gfi_precision.numerator == 1
    assert res_b.gfi_precision.denominator == 1
    assert res_b.gfi_recall.numerator == 1
    assert res_b.gfi_recall.denominator == 1

    out_md = tmp_path / "evaluation.md"
    write_evaluation_report(
        dataset_path=tmp_path / "demo.jsonl",
        samples=samples,
        results=results,
        integrity_warnings=warnings,
        config=test_config,
        output_path=out_md,
    )
    text = out_md.read_text(encoding="utf-8")
    assert "A/B Comparison (`B - A`)" in text
    assert "[403]" in text


def test_leakage_and_cross_split_duplicate_checks() -> None:
    cutoff = datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)
    leaked_snap = make_snapshot(
        issue_number=410,
        cutoff_time=cutoff,
        comments=[
            CommentRecord(
                comment_id=999,
                evidence_id="comment-999",
                author="bob",
                is_bot=False,
                body="Comment after cutoff",
                created_at=datetime(2026, 7, 1, 0, 0, 0, tzinfo=timezone.utc),
                updated_at=datetime(2026, 7, 1, 0, 0, 0, tzinfo=timezone.utc),
                url="https://github.com/apache/hugegraph/issues/410#issuecomment-999",
            )
        ],
    )
    assert len(assert_no_post_cutoff_leakage(leaked_snap)) >= 1

    clean_a = make_snapshot(issue_number=411, cutoff_time=cutoff)
    clean_b = make_snapshot(issue_number=412, cutoff_time=cutoff)
    samples = [
        LabeledSample(
            snapshot=clean_a,
            gold=Gold(
                snapshot_id=clean_a.snapshot_id,
                issue_number=411,
                gold_status=PatrolStatus.VALID,
                duplicate_group="dup-shared",
                split="dev",
                review_status="reviewed",
            ),
        ),
        LabeledSample(
            snapshot=clean_b,
            gold=Gold(
                snapshot_id=clean_b.snapshot_id,
                issue_number=412,
                gold_status=PatrolStatus.VALID,
                duplicate_group="dup-shared",
                split="holdout",
                review_status="reviewed",
            ),
        ),
    ]
    warnings = check_dataset_integrity(samples)
    assert any("crosses dataset splits" in w for w in warnings)


def test_annotation_csv_export_leaves_gold_blank_and_imports_manual_labels(
    tmp_path: Path,
) -> None:
    snap = make_snapshot(issue_number=420, labels=["bug"])
    snap_jsonl = tmp_path / "snapshots.jsonl"
    csv_path = tmp_path / "annotation_sheet.csv"
    out_jsonl = tmp_path / "demo.jsonl"

    write_snapshots_jsonl([LabeledSample(snapshot=snap, gold=None)], snap_jsonl)
    export_annotation_csv([("bug", snap)], csv_path)

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["gold_status"] == ""
    assert rows[0]["gold_good_first_issue"] == ""

    # Simulate human filling in Gold annotation.
    rows[0]["gold_status"] = "VALID"
    rows[0]["gold_good_first_issue"] = "false"
    rows[0]["annotation_reason"] = "Human verified reproducible bug."
    rows[0]["review_status"] = "reviewed"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    total, labeled, excluded = import_gold_from_csv(snap_jsonl, csv_path, out_jsonl)
    assert (total, labeled, excluded) == (1, 1, 0)


def test_post_filter_cannot_hide_a_live_call(tmp_path: Path, r0_ruleset: RuleSet) -> None:
    snap = make_snapshot()
    pred = Prediction(
        snapshot_id=snap.snapshot_id, issue_number=snap.issue_number,
        status=PatrolStatus.ABSTAIN, source="guard", matched_rule_id="fix_evidence_guard",
        reason="Conflicting evidence.", rule_version=r0_ruleset.version, schema_version="v1.2",
        llm_attempts=1, first_try_valid=True, total_tokens=125,
    )
    for cached in (False, True):
        pred.from_cache = cached
        expected = 0 if cached else 1
        evaluation = compute_group_metrics(
            group="B", ruleset=r0_ruleset, use_llm=True, samples=[LabeledSample(snapshot=snap, gold=None)],
            predictions={snap.snapshot_id: pred},
        )
        online = generate_patrol_report_and_feedback(
            repo=snap.repo, run_time=snap.cutoff_time, cutoff_time=snap.cutoff_time,
            query_params={}, pairs=[(snap, pred)], report_path=tmp_path / "report.md",
            feedback_csv_path=tmp_path / "feedback.csv",
        )
        assert evaluation.actual_llm_calls == online.llm_call_count == expected
        assert evaluation.structured_first_try_rate.denominator == expected
        assert evaluation.structured_first_try_rate.numerator == expected
        assert evaluation.rule_hit_count == online.rule_hit_count == 0
