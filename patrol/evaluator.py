"""Offline historical replay and A/B evaluation engine (Section 1 & Section 6)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from patrol.cache import PatrolCache
from patrol.config import PROMPT_VERSION, SCHEMA_VERSION, PatrolConfig
from patrol.dataset import assert_no_post_cutoff_leakage
from patrol.llm import OpenAICompatibleLLMClient
from patrol.pipeline import classify_snapshot
from patrol.schemas import (
    LabeledSample,
    PatrolStatus,
    Prediction,
    RuleSet,
    VALID_RECOMMENDATION_STATUSES,
    iso_utc,
)

BUSINESS_CLASSES: tuple[PatrolStatus, ...] = (
    PatrolStatus.LIKELY_FIXED,
    PatrolStatus.NEEDS_INFO,
    PatrolStatus.VALID,
)


@dataclass(frozen=True)
class RatioMetric:
    """Metric with explicit numerator, denominator, and zero-denominator reason."""

    numerator: int
    denominator: int
    zero_reason: str

    @property
    def value(self) -> float | None:
        if self.denominator == 0:
            return None
        return self.numerator / self.denominator

    def format(self) -> str:
        if self.denominator == 0:
            return f"N/A ({self.zero_reason})"
        return f"{self.numerator / self.denominator * 100:.1f}% ({self.numerator}/{self.denominator})"


@dataclass(frozen=True)
class ClassMetrics:
    """Per-class Precision, Recall, and FPR per Section 6."""

    status: PatrolStatus
    support: int
    tp: int
    fp: int
    fn: int
    tn: int
    precision: RatioMetric
    recall: RatioMetric
    fpr: RatioMetric


@dataclass
class GroupEvaluationResult:
    """Complete evaluation report for one experimental group (A, B, or formal C)."""

    group: str
    ruleset_version: str
    use_llm: bool
    total_samples: int
    labeled_count: int
    unlabeled_count: int
    excluded_count: int
    abstain_count: int
    format_failure_count: int
    lost_result_count: int
    rule_hit_count: int
    cache_hit_count: int
    actual_llm_calls: int
    total_tokens: int
    full_sample_accuracy: RatioMetric
    coverage: RatioMetric
    recommended_accuracy: RatioMetric
    per_class: dict[PatrolStatus, ClassMetrics]
    false_close_issues: list[int]
    gfi_precision: RatioMetric
    gfi_recall: RatioMetric
    gfi_valid_judgment_rate: RatioMetric
    gfi_inappropriate_issues: list[int]
    structured_first_try_rate: RatioMetric
    structured_after_retry_rate: RatioMetric
    predictions: dict[str, Prediction] = field(default_factory=dict)
    error_cases: list[tuple[int, str, str, str]] = field(default_factory=list)


def check_dataset_integrity(samples: Sequence[LabeledSample]) -> list[str]:
    """Validate dataset isolation: no post-cutoff leakage and no duplicate group crossing splits."""
    issues: list[str] = []
    group_splits: dict[str, set[str]] = {}

    for sample in samples:
        leakage = assert_no_post_cutoff_leakage(sample.snapshot)
        for msg in leakage:
            issues.append(f"Issue #{sample.snapshot.issue_number}: {msg}")
        if sample.gold is not None and sample.gold.duplicate_group:
            group_splits.setdefault(sample.gold.duplicate_group, set()).add(
                sample.gold.split
            )

    for dup_group, splits in sorted(group_splits.items()):
        if len(splits) > 1:
            issues.append(
                f"Duplicate group {dup_group!r} crosses dataset splits: {sorted(splits)}"
            )
    return issues


def compute_group_metrics(
    *,
    group: str,
    ruleset: RuleSet,
    use_llm: bool,
    samples: Sequence[LabeledSample],
    predictions: dict[str, Prediction],
) -> GroupEvaluationResult:
    """Compute every evaluation metric and denominator mandated by Section 6."""
    labeled_pairs: list[tuple[LabeledSample, Prediction]] = []
    unlabeled_count = 0
    excluded_count = 0
    lost_result_count = 0

    for sample in samples:
        pred = predictions.get(sample.snapshot.snapshot_id)
        if pred is None:
            lost_result_count += 1
            continue
        if sample.gold is None or sample.gold.review_status == "unannotated":
            unlabeled_count += 1
            continue
        if sample.gold.review_status == "excluded" or sample.gold.gold_status is None:
            excluded_count += 1
            continue
        labeled_pairs.append((sample, pred))

    labeled_total = len(labeled_pairs)
    all_preds = list(predictions.values())

    abstain_count = sum(1 for _, p in labeled_pairs if p.status == PatrolStatus.ABSTAIN)
    format_failure_count = sum(
        1
        for p in all_preds
        if p.failure_reason is not None and "schema validation" in p.failure_reason.lower()
    )
    rule_hit_count = sum(
        1 for p in all_preds
        if not p.from_cache and p.llm_attempts == 0 and p.source in ("rule", "guard")
    )
    cache_hit_count = sum(1 for p in all_preds if p.from_cache)

    # A post-filter can change the final source to "guard" after a real call.
    # Count each uncached model decision once, even if validation needed a retry.
    actual_llm_preds = [p for p in all_preds if not p.from_cache and p.llm_attempts > 0]
    actual_llm_calls = len(actual_llm_preds)
    first_try_ok = sum(1 for p in actual_llm_preds if p.first_try_valid is True)
    after_retry_ok = sum(
        1
        for p in actual_llm_preds
        if p.first_try_valid is True or p.retry_valid is True
    )
    total_tokens = sum(p.total_tokens for p in all_preds)

    recommended_pairs = [
        (s, p)
        for s, p in labeled_pairs
        if p.status in VALID_RECOMMENDATION_STATUSES
    ]
    correct_count = sum(
        1
        for s, p in labeled_pairs
        if s.gold is not None and p.status == s.gold.gold_status
    )

    full_acc = RatioMetric(
        numerator=correct_count,
        denominator=labeled_total,
        zero_reason="no human-labeled Gold samples",
    )
    coverage = RatioMetric(
        numerator=len(recommended_pairs),
        denominator=labeled_total,
        zero_reason="no human-labeled Gold samples",
    )
    rec_acc = RatioMetric(
        numerator=sum(
            1
            for s, p in recommended_pairs
            if s.gold is not None and p.status == s.gold.gold_status
        ),
        denominator=len(recommended_pairs),
        zero_reason="no non-ABSTAIN recommendations issued",
    )

    per_class: dict[PatrolStatus, ClassMetrics] = {}
    false_close_issues: list[int] = []
    for cls_status in BUSINESS_CLASSES:
        tp = 0
        fp = 0
        fn = 0
        tn = 0
        support = 0
        for s, p in labeled_pairs:
            assert s.gold is not None and s.gold.gold_status is not None
            gold_is_cls = s.gold.gold_status == cls_status
            pred_is_cls = p.status == cls_status
            if gold_is_cls:
                support += 1
                if pred_is_cls:
                    tp += 1
                else:
                    # Gold is this class, but predicted another class OR ABSTAIN => FN.
                    fn += 1
            else:
                if pred_is_cls:
                    fp += 1
                    if cls_status == PatrolStatus.LIKELY_FIXED:
                        false_close_issues.append(s.snapshot.issue_number)
                else:
                    tn += 1

        per_class[cls_status] = ClassMetrics(
            status=cls_status,
            support=support,
            tp=tp,
            fp=fp,
            fn=fn,
            tn=tn,
            precision=RatioMetric(
                tp, tp + fp, f"no predictions of {cls_status.value}"
            ),
            recall=RatioMetric(
                tp, tp + fn, f"no Gold samples of {cls_status.value}"
            ),
            fpr=RatioMetric(
                fp, fp + tn, f"no negative Gold samples for {cls_status.value}"
            ),
        )

    # Newcomer (good_first_issue) metrics: strictly over Gold VALID samples with non-null Gold GFI.
    gfi_eval_pairs = [
        (s, p)
        for s, p in labeled_pairs
        if s.gold is not None
        and s.gold.gold_status == PatrolStatus.VALID
        and s.gold.gold_good_first_issue is not None
    ]
    gfi_tp = sum(
        1
        for s, p in gfi_eval_pairs
        if s.gold is not None
        and s.gold.gold_good_first_issue is True
        and p.good_first_issue is True
    )
    gfi_fp = sum(
        1
        for s, p in gfi_eval_pairs
        if s.gold is not None
        and s.gold.gold_good_first_issue is False
        and p.good_first_issue is True
    )
    gfi_fn = sum(
        1
        for s, p in gfi_eval_pairs
        if s.gold is not None
        and s.gold.gold_good_first_issue is True
        and p.good_first_issue is not True
    )
    gfi_judged = sum(1 for _, p in gfi_eval_pairs if p.good_first_issue is not None)

    gfi_inappropriate = [
        s.snapshot.issue_number
        for s, p in labeled_pairs
        if p.good_first_issue is True
        and s.gold is not None
        and (
            s.gold.gold_status != PatrolStatus.VALID
            or s.gold.gold_good_first_issue is False
        )
    ]

    error_cases: list[tuple[int, str, str, str]] = []
    for s, p in labeled_pairs:
        assert s.gold is not None and s.gold.gold_status is not None
        if p.status != s.gold.gold_status:
            error_cases.append(
                (
                    s.snapshot.issue_number,
                    s.gold.gold_status.value,
                    p.status.value,
                    p.reason,
                )
            )

    return GroupEvaluationResult(
        group=group,
        ruleset_version=f"{ruleset.version}:{ruleset.content_hash()}",
        use_llm=use_llm,
        total_samples=len(samples),
        labeled_count=labeled_total,
        unlabeled_count=unlabeled_count,
        excluded_count=excluded_count,
        abstain_count=abstain_count,
        format_failure_count=format_failure_count,
        lost_result_count=lost_result_count,
        rule_hit_count=rule_hit_count,
        cache_hit_count=cache_hit_count,
        actual_llm_calls=actual_llm_calls,
        total_tokens=total_tokens,
        full_sample_accuracy=full_acc,
        coverage=coverage,
        recommended_accuracy=rec_acc,
        per_class=per_class,
        false_close_issues=sorted(false_close_issues),
        gfi_precision=RatioMetric(
            gfi_tp, gfi_tp + gfi_fp, "no positive good_first_issue predictions in Gold VALID set"
        ),
        gfi_recall=RatioMetric(
            gfi_tp, gfi_tp + gfi_fn, "no Gold good_first_issue=true samples"
        ),
        gfi_valid_judgment_rate=RatioMetric(
            gfi_judged,
            len(gfi_eval_pairs),
            "no Gold VALID samples with good_first_issue annotation",
        ),
        gfi_inappropriate_issues=sorted(gfi_inappropriate),
        structured_first_try_rate=RatioMetric(
            first_try_ok, actual_llm_calls, "no live LLM calls executed"
        ),
        structured_after_retry_rate=RatioMetric(
            after_retry_ok, actual_llm_calls, "no live LLM calls executed"
        ),
        predictions=predictions,
        error_cases=error_cases,
    )


def run_offline_evaluation(
    *,
    samples: Sequence[LabeledSample],
    groups: Sequence[str],
    ruleset_r0: RuleSet,
    config: PatrolConfig,
    cache: PatrolCache,
    llm_client: OpenAICompatibleLLMClient | None = None,
    ruleset_r1: RuleSet | None = None,
) -> tuple[dict[str, GroupEvaluationResult], list[str]]:
    """Run offline evaluation over frozen snapshots (NEVER calls GitHub API).

    Group A: pure R0 rules (no LLM).
    Group B: same R0 rules + LLM fallback.
    Group C: R1 rules (strictly real approved feedback only; rejects simulated feedback) + LLM fallback.
    """
    integrity_warnings = check_dataset_integrity(samples)
    results: dict[str, GroupEvaluationResult] = {}

    for raw_group in groups:
        grp = raw_group.strip().upper()
        if grp == "A":
            active_rules = ruleset_r0
            use_llm = False
        elif grp == "B":
            active_rules = ruleset_r0
            use_llm = True
        elif grp == "C":
            if ruleset_r1 is None:
                raise ValueError("Group C requires an approved candidate ruleset R1.")
            if ruleset_r1.source_type == "simulated_feedback":
                raise ValueError(
                    "Simulated feedback rulesets are strictly forbidden in formal Group C evaluation."
                )
            if ruleset_r1.approval_status != "approved":
                raise ValueError(
                    "Unapproved candidate rulesets cannot be evaluated as active formal Group C."
                )
            active_rules = ruleset_r1
            use_llm = True
        else:
            raise ValueError(f"Unsupported evaluation group: {raw_group!r}")

        preds: dict[str, Prediction] = {}
        for sample in samples:
            # IMPORTANT: pass ONLY sample.snapshot (NEVER sample.gold!).
            pred = classify_snapshot(
                sample.snapshot,
                ruleset=active_rules,
                config=config,
                cache=cache,
                namespace="replay",
                use_llm=use_llm,
                llm_client=llm_client if use_llm else None,
            )
            preds[sample.snapshot.snapshot_id] = pred

        results[grp] = compute_group_metrics(
            group=grp,
            ruleset=active_rules,
            use_llm=use_llm,
            samples=samples,
            predictions=preds,
        )

    return results, integrity_warnings


def write_evaluation_report(
    *,
    dataset_path: Path,
    samples: Sequence[LabeledSample],
    results: dict[str, GroupEvaluationResult],
    integrity_warnings: list[str],
    config: PatrolConfig,
    output_path: Path,
) -> None:
    """Render evaluation.md strictly following Section 1 & Section 6."""
    now_str = iso_utc(datetime.now(timezone.utc))
    lines: list[str] = [
        "# HugeGraph Issue Patrol — Offline Evaluation Report (Demo Preliminary Experiment)",
        "",
        "> **Scope Note:** Demo-stage preliminary experiment using frozen historical snapshots only (no live GitHub API calls). "
        "Small-sample results MUST NOT be extrapolated to the full repository. "
        "Samples used in Demo and their duplicates must not enter the formal holdout set.",
        "",
        "## Evaluation Metadata",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Generated At (UTC) | `{now_str}` |",
        f"| Dataset Path | `{dataset_path}` |",
        f"| Groups Evaluated | `{', '.join(results.keys())}` |",
        f"| Model Provider / Model | `{config.model_provider_id}` / `{config.llm_model or 'unconfigured'}` |",
        f"| Temperature / Prompt / Schema | `T={config.llm_temperature}`, `{PROMPT_VERSION}`, `{SCHEMA_VERSION}` |",
        f"| Total Snapshot Records | {len(samples)} |",
        "",
    ]

    if integrity_warnings:
        lines.extend(["## Dataset Isolation Warnings", ""])
        for warn in integrity_warnings:
            lines.append(f"- WARNING: {warn}")
        lines.append("")
    else:
        lines.extend(
            [
                "## Dataset Isolation Checks",
                "",
                "- Post-cutoff evidence leakage check: **PASS** (0 violations)",
                "- Duplicate-group cross-split leakage check: **PASS** (0 violations)",
                "",
            ]
        )

    lines.extend(["## Summary Metrics by Group", ""])
    group_keys = list(results.keys())
    header = "| Metric | " + " | ".join(f"Group {g}" for g in group_keys) + " |"
    sep = "| --- | " + " | ".join("---" for _ in group_keys) + " |"
    lines.extend([header, sep])

    def _row(label: str, extractor: list[str]) -> str:
        return f"| {label} | " + " | ".join(extractor) + " |"

    lines.append(_row("Ruleset Version", [f"`{results[g].ruleset_version}`" for g in group_keys]))
    lines.append(_row("Total Snapshots", [str(results[g].total_samples) for g in group_keys]))
    lines.append(
        _row(
            "Predictions (All Snapshots: LF/NI/V/ABS)",
            [
                f"{sum(1 for p in results[g].predictions.values() if p.status == PatrolStatus.LIKELY_FIXED)}/"
                f"{sum(1 for p in results[g].predictions.values() if p.status == PatrolStatus.NEEDS_INFO)}/"
                f"{sum(1 for p in results[g].predictions.values() if p.status == PatrolStatus.VALID)}/"
                f"{sum(1 for p in results[g].predictions.values() if p.status == PatrolStatus.ABSTAIN)}"
                for g in group_keys
            ],
        )
    )
    lines.append(_row("Scored Reference Labels", [str(results[g].labeled_count) for g in group_keys]))
    lines.append(_row("Unlabeled Count", [str(results[g].unlabeled_count) for g in group_keys]))
    lines.append(_row("Excluded Count", [str(results[g].excluded_count) for g in group_keys]))
    lines.append(_row("Full-Sample Accuracy", [results[g].full_sample_accuracy.format() for g in group_keys]))
    lines.append(_row("Coverage (3 Business Classes)", [results[g].coverage.format() for g in group_keys]))
    lines.append(_row("Recommended-Sample Accuracy", [results[g].recommended_accuracy.format() for g in group_keys]))
    lines.append(_row("`ABSTAIN` Count (on Gold)", [str(results[g].abstain_count) for g in group_keys]))
    lines.append(_row("Schema/Format Failure Count", [str(results[g].format_failure_count) for g in group_keys]))
    lines.append(_row("Lost Results Count", [str(results[g].lost_result_count) for g in group_keys]))
    lines.append(_row("Uncached Rule / Guard Outcomes Without LLM (Includes Abstentions)", [str(results[g].rule_hit_count) for g in group_keys]))
    lines.append(_row("Cache Hits", [str(results[g].cache_hit_count) for g in group_keys]))
    lines.append(_row("Actual Live LLM Calls", [str(results[g].actual_llm_calls) for g in group_keys]))
    lines.append(_row("Structured Output (First Try)", [results[g].structured_first_try_rate.format() for g in group_keys]))
    lines.append(_row("Structured Output (After Retry)", [results[g].structured_after_retry_rate.format() for g in group_keys]))
    lines.append(_row("Measured Total Tokens", [str(results[g].total_tokens) for g in group_keys]))
    lines.append(_row("`good_first_issue` Precision (Gold VALID)", [results[g].gfi_precision.format() for g in group_keys]))
    lines.append(_row("`good_first_issue` Recall (Gold VALID)", [results[g].gfi_recall.format() for g in group_keys]))
    lines.append(_row("`good_first_issue` Valid Judgment Rate", [results[g].gfi_valid_judgment_rate.format() for g in group_keys]))
    lines.append(
        _row(
            "Inappropriate `good_first_issue` Issues",
            [str(results[g].gfi_inappropriate_issues) for g in group_keys],
        )
    )
    lines.append(
        _row(
            "False-Close (`LIKELY_FIXED` FP) Issues",
            [str(results[g].false_close_issues) for g in group_keys],
        )
    )
    lines.append("")

    # Per-class breakdown.
    for g in group_keys:
        res = results[g]
        lines.extend(
            [
                f"### Group {g} — Per-Class Precision, Recall & FPR",
                "",
                "| Class | Support | TP | FP | FN | TN | Precision | Recall | FPR |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for cls_status in BUSINESS_CLASSES:
            cm = res.per_class[cls_status]
            lines.append(
                f"| `{cls_status.value}` | {cm.support} | {cm.tp} | {cm.fp} | {cm.fn} | {cm.tn} | "
                f"{cm.precision.format()} | {cm.recall.format()} | {cm.fpr.format()} |"
            )
        lines.append("")

    # Explicit B - A Comparison when both A and B are present.
    if "A" in results and "B" in results:
        res_a = results["A"]
        res_b = results["B"]
        b_fixed: list[int] = []
        b_new_errors: list[tuple[int, str, str, str]] = []
        b_new_false_close: list[int] = []

        for sample in samples:
            if sample.gold is None or sample.gold.gold_status is None:
                continue
            sid = sample.snapshot.snapshot_id
            pa = res_a.predictions.get(sid)
            pb = res_b.predictions.get(sid)
            if pa is None or pb is None:
                continue
            gold_s = sample.gold.gold_status
            a_ok = pa.status == gold_s
            b_ok = pb.status == gold_s
            if (not a_ok) and b_ok:
                b_fixed.append(sample.snapshot.issue_number)
            elif (not b_ok) and pb.status != PatrolStatus.ABSTAIN:
                if pa.status == PatrolStatus.ABSTAIN or a_ok:
                    b_new_errors.append(
                        (
                            sample.snapshot.issue_number,
                            gold_s.value,
                            pb.status.value,
                            pb.reason,
                        )
                    )
                    if (
                        gold_s != PatrolStatus.LIKELY_FIXED
                        and pb.status == PatrolStatus.LIKELY_FIXED
                    ):
                        b_new_false_close.append(sample.snapshot.issue_number)

        cov_delta = (
            f"{(res_b.coverage.value - res_a.coverage.value) * 100:+.1f} pp"
            if res_a.coverage.value is not None and res_b.coverage.value is not None
            else "N/A (denominator is 0)"
        )
        acc_delta = (
            f"{(res_b.full_sample_accuracy.value - res_a.full_sample_accuracy.value) * 100:+.1f} pp"
            if res_a.full_sample_accuracy.value is not None
            and res_b.full_sample_accuracy.value is not None
            else "N/A (denominator is 0)"
        )
        lines.extend(
            [
                "## A/B Comparison (`B - A`)",
                "",
                f"- **Coverage Delta (`B - A`):** {cov_delta}",
                f"- **Full-Sample Accuracy Delta (`B - A`):** {acc_delta}",
                f"- **Newly Correct in Group B (missed/abstained in A):** `{sorted(b_fixed)}`",
                f"- **New False-Close Errors in Group B:** `{sorted(b_new_false_close)}`",
                f"- **New Non-ABSTAIN Misclassifications in Group B:** {len(b_new_errors)}",
                "",
            ]
        )
        if b_new_errors:
            lines.extend(
                [
                    "| Issue | Gold | Group B Prediction | Reason |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for issue_no, g_s, b_s, reason in b_new_errors[:15]:
                safe_r = reason.replace("|", "\\|")
                lines.append(f"| #{issue_no} | `{g_s}` | `{b_s}` | {safe_r} |")
            lines.append("")

    # Typical error cases per group.
    lines.extend(["## Typical Error Cases", ""])
    any_errors = False
    for g in group_keys:
        errs = results[g].error_cases
        if not errs:
            continue
        any_errors = True
        lines.extend(
            [
                f"### Group {g} Misclassifications / Abstentions ({len(errs)} total)",
                "",
                "| Issue | Gold | Predicted | Reason |",
                "| --- | --- | --- | --- |",
            ]
        )
        for issue_no, g_s, p_s, reason in errs:
            safe_r = reason.replace("|", "\\|")
            lines.append(f"| #{issue_no} | `{g_s}` | `{p_s}` | {safe_r} |")
        lines.append("")

    if not any_errors:
        if all(results[g].labeled_count == 0 for g in group_keys):
            lines.append(
                "_No human-labeled Gold answers are present in this dataset yet. "
                "Complete manual labeling in `data/annotation_sheet.csv` and run "
                "`python -m patrol import-gold` to produce real A/B accuracy metrics._"
            )
        else:
            lines.append("_No misclassifications or abstentions recorded on labeled samples._")
        lines.append("")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")
