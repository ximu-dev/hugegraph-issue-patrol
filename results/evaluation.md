# HugeGraph Issue Patrol — Offline Evaluation Report (Demo Preliminary Experiment)

> **Scope Note:** Demo-stage preliminary experiment using frozen historical snapshots only (no live GitHub API calls). Small-sample results MUST NOT be extrapolated to the full repository. Samples used in Demo and their duplicates must not enter the formal holdout set.

> **Interpretation.** All 30 cases had AI-assisted review, including one delegated adjudication (#33). The 24 provisional reference labels have no independent maintainer verification. Six disputed records have no reference class. #1887 informed rule design. #3500 and #3503 are distinct issues that share PR #3560.
>
> **Manual review required for #230.** This excluded case received LIKELY_FIXED even though it reopened after PR #231 merged. Reopening is a reason to check the issue, without implying a confirmed recurrence. No automatic closures are performed.

## Evaluation Metadata

| Field | Value |
| --- | --- |
| Generated At (UTC) | `2026-12-22T03:18:03Z` |
| Dataset Path | `data/demo.jsonl` |
| Groups Evaluated | `A, B` |
| Model Provider / Model | `ai.ximupowers.tech` / `deepseek-ai/DeepSeek-V4.1-Flash-1214` |
| Temperature / Prompt / Schema | `T=0.0`, `v1.1`, `v1.2` |
| Total Snapshot Records | 30 |

## Dataset Isolation Checks

- Post-cutoff evidence leakage check: **PASS** (0 violations)
- Duplicate-group cross-split leakage check: **PASS** (0 violations)

## Summary Metrics by Group

| Metric | Group A | Group B |
| --- | --- | --- |
| Ruleset Version | `r0.2-demo:e78495ac641c03f0` | `r0.2-demo:e78495ac641c03f0` |
| Total Snapshots | 30 | 30 |
| Predictions (All Snapshots: LF/NI/V/ABS) | 6/2/1/21 | 8/8/10/4 |
| Scored Reference Labels | 24 | 24 |
| Unlabeled Count | 0 | 0 |
| Excluded Count | 6 | 6 |
| Full-Sample Accuracy | 33.3% (8/24) | 75.0% (18/24) |
| Coverage (3 Business Classes) | 33.3% (8/24) | 87.5% (21/24) |
| Recommended-Sample Accuracy | 100.0% (8/8) | 85.7% (18/21) |
| `ABSTAIN` Count (on Gold) | 16 | 3 |
| Schema/Format Failure Count | 0 | 0 |
| Lost Results Count | 0 | 0 |
| Uncached Rule / Guard Outcomes Without LLM (Includes Abstentions) | 30 | 9 |
| Cache Hits | 0 | 0 |
| Actual Live LLM Calls | 0 | 21 |
| Structured Output (First Try) | N/A (no live LLM calls executed) | 100.0% (21/21) |
| Structured Output (After Retry) | N/A (no live LLM calls executed) | 100.0% (21/21) |
| Measured Total Tokens | 0 | 27139 |
| `good_first_issue` Precision (Gold VALID) | N/A (no positive good_first_issue predictions in Gold VALID set) | N/A (no positive good_first_issue predictions in Gold VALID set) |
| `good_first_issue` Recall (Gold VALID) | N/A (no Gold good_first_issue=true samples) | N/A (no Gold good_first_issue=true samples) |
| `good_first_issue` Valid Judgment Rate | 11.1% (1/9) | 66.7% (6/9) |
| Inappropriate `good_first_issue` Issues | [] | [] |
| False-Close (`LIKELY_FIXED` FP) Issues | [] | [] |

### Group A — Per-Class Precision, Recall & FPR

| Class | Support | TP | FP | FN | TN | Precision | Recall | FPR |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `LIKELY_FIXED` | 7 | 6 | 0 | 1 | 17 | 100.0% (6/6) | 85.7% (6/7) | 0.0% (0/17) |
| `NEEDS_INFO` | 6 | 1 | 0 | 5 | 18 | 100.0% (1/1) | 16.7% (1/6) | 0.0% (0/18) |
| `VALID` | 11 | 1 | 0 | 10 | 13 | 100.0% (1/1) | 9.1% (1/11) | 0.0% (0/13) |

### Group B — Per-Class Precision, Recall & FPR

| Class | Support | TP | FP | FN | TN | Precision | Recall | FPR |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `LIKELY_FIXED` | 7 | 7 | 0 | 0 | 17 | 100.0% (7/7) | 100.0% (7/7) | 0.0% (0/17) |
| `NEEDS_INFO` | 6 | 3 | 1 | 3 | 17 | 75.0% (3/4) | 50.0% (3/6) | 5.6% (1/18) |
| `VALID` | 11 | 8 | 2 | 3 | 11 | 80.0% (8/10) | 72.7% (8/11) | 15.4% (2/13) |

## A/B Comparison (`B - A`)

- **Coverage Delta (`B - A`):** +54.2 pp
- **Full-Sample Accuracy Delta (`B - A`):** +41.7 pp
- **Newly Correct in Group B (missed/abstained in A):** `[31, 33, 74, 80, 86, 201, 214, 444, 445, 807]`
- **New False-Close Errors in Group B:** `[]`
- **New Non-ABSTAIN Misclassifications in Group B:** 3

| Issue | Gold | Group B Prediction | Reason |
| --- | --- | --- | --- |
| #2142 | `VALID` | `NEEDS_INFO` | The reporter was asked to provide sample data to reproduce the issue and only promised to reduce it to a simpler case, so a minimal reproducible dataset is still missing. |
| #57 | `NEEDS_INFO` | `VALID` | The issue reports an unresolved race condition in CassandraStore.open() with no linked fix or resolution evidence, and it requires deep concurrency knowledge of the Cassandra backend, making it unsuitable for newcomers. |
| #700 | `NEEDS_INFO` | `VALID` | The issue reports an unresolved bug where removing a vertex label fails with 'Undefined edge label with id: 7' during edge query, with no linked fix or resolution evidence. |

## Typical Error Cases

### Group A Misclassifications / Abstentions (16 total)

| Issue | Gold | Predicted | Reason |
| --- | --- | --- | --- |
| #80 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #31 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #33 | `NEEDS_INFO` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #74 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #2142 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #86 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #201 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #214 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #57 | `NEEDS_INFO` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #444 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #700 | `NEEDS_INFO` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #445 | `LIKELY_FIXED` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #446 | `NEEDS_INFO` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #807 | `NEEDS_INFO` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #447 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |
| #3235 | `VALID` | `ABSTAIN` | No deterministic rule matched with sufficient evidence; abstained in rule-only mode. |

### Group B Misclassifications / Abstentions (6 total)

| Issue | Gold | Predicted | Reason |
| --- | --- | --- | --- |
| #2142 | `VALID` | `NEEDS_INFO` | The reporter was asked to provide sample data to reproduce the issue and only promised to reduce it to a simpler case, so a minimal reproducible dataset is still missing. |
| #57 | `NEEDS_INFO` | `VALID` | The issue reports an unresolved race condition in CassandraStore.open() with no linked fix or resolution evidence, and it requires deep concurrency knowledge of the Cassandra backend, making it unsuitable for newcomers. |
| #700 | `NEEDS_INFO` | `VALID` | The issue reports an unresolved bug where removing a vertex label fails with 'Undefined edge label with id: 7' during edge query, with no linked fix or resolution evidence. |
| #446 | `NEEDS_INFO` | `ABSTAIN` | The issue body is empty and there are no comments or linked PRs, so the requested snapshot feature scope cannot be determined. |
| #447 | `VALID` | `ABSTAIN` | The only linked merged PR (#2662) addresses EdgeLabel parent/child types rather than the requested Vertex Label inheritance, and no comment confirms a fix for this issue. |
| #3235 | `VALID` | `ABSTAIN` | Resolution evidence is insufficient or contradicted. Review the original issue. |

## Audit of this run

The original CLI report was generated at 2026-12-21T18:14:48Z. The table above was regenerated from the same saved predictions. No labels, rules or predictions changed. The old counter showed 20 model decisions because a post-filter changed #3235 from LIKELY_FIXED to ABSTAIN and assigned the final source to the guard. The corrected counter includes all 21 validated live calls. All succeeded on the first attempt (25,711 input tokens and 1,428 output tokens). There were no GitHub requests in A/B.

| Cohort | Total | Scored | A correct | A recommendations | B correct | B recommendations |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Stale open issues | 23 | 17 | 2 | 2 | 12 | 15 |
| Pre-close snapshots | 7 | 7 | 6 | 6 | 6 | 6 |
| Total | 30 | 24 | 8 | 8 | 18 | 21 |

The 21 live requests include 16 scored records and 5 disputed ones. Group B also made 21 non-abstaining recommendations on **scored** records. The two totals refer to different sets. Model calls on excluded cases do not affect classification scores. No positive newcomer reference was available. B suggested #80 and #86 for newcomers, both with unknown reference labels for that field.

See [per-issue comparisons](ab-cases.csv) and [measured requests](audit/model-calls.csv). Keep Demo cases and their duplicates out of any formal holdout.
