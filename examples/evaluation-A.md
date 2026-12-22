# HugeGraph Issue Patrol — Offline Evaluation Report (Demo Preliminary Experiment)

> **Scope Note:** Demo-stage preliminary experiment using frozen historical snapshots only (no live GitHub API calls). Small-sample results MUST NOT be extrapolated to the full repository. Samples used in Demo and their duplicates must not enter the formal holdout set.

> **Reference provenance.** A single applicant reviewed AI drafts before saving. #33 was subsequently adjudicated by the assistant at the applicant's request. Of 30 snapshots, 24 have provisional Demo labels and 6 are disputed. The sample includes 23 backlog cases (2/17 scored cases covered) and 7 pre-close cases (6/7 covered). #1887 informed this baseline. #3500 and #3503 share a test PR. Independent maintainer review and live B evaluation are pending.
>
> See [per-issue evidence and outcomes](issue-review.csv) for all 30 records. #1051 received a suggestion but has no reliable reference class. The nine raw suggestions therefore yield eight scored recommendations.

## Evaluation Metadata

| Field | Value |
| --- | --- |
| Generated At (UTC) | `2026-12-21T17:47:32Z` |
| Dataset Path | `data/demo.jsonl` |
| Groups Evaluated | `A` |
| Model Provider / Model | `unconfigured` / `unconfigured` |
| Temperature / Prompt / Schema | `T=0.0`, `v1.1`, `v1.2` |
| Total Snapshot Records | 30 |

## Dataset Isolation Checks

- Post-cutoff evidence leakage check: **PASS** (0 violations)
- Duplicate-group cross-split leakage check: **PASS** (0 violations)

## Summary Metrics by Group

| Metric | Group A |
| --- | --- |
| Ruleset Version | `r0.2-demo:e78495ac641c03f0` |
| Total Snapshots | 30 |
| Predictions (All Snapshots: LF/NI/V/ABS) | 6/2/1/21 |
| Scored Reference Labels | 24 |
| Unlabeled Count | 0 |
| Excluded Count | 6 |
| Full-Sample Accuracy | 33.3% (8/24) |
| Coverage (3 Business Classes) | 33.3% (8/24) |
| Recommended-Sample Accuracy | 100.0% (8/8) |
| `ABSTAIN` Count (on Gold) | 16 |
| Schema/Format Failure Count | 0 |
| Lost Results Count | 0 |
| Uncached Rule / Guard Outcomes (Includes Abstentions) | 30 |
| Cache Hits | 0 |
| Actual Live LLM Calls | 0 |
| Structured Output (First Try) | N/A (no live LLM calls executed) |
| Structured Output (After Retry) | N/A (no live LLM calls executed) |
| Measured Total Tokens | 0 |
| `good_first_issue` Precision (Gold VALID) | N/A (no positive good_first_issue predictions in Gold VALID set) |
| `good_first_issue` Recall (Gold VALID) | N/A (no Gold good_first_issue=true samples) |
| `good_first_issue` Valid Judgment Rate | 11.1% (1/9) |
| Inappropriate `good_first_issue` Issues | [] |
| False-Close (`LIKELY_FIXED` FP) Issues | [] |

### Group A — Per-Class Precision, Recall & FPR

| Class | Support | TP | FP | FN | TN | Precision | Recall | FPR |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `LIKELY_FIXED` | 7 | 6 | 0 | 1 | 17 | 100.0% (6/6) | 85.7% (6/7) | 0.0% (0/17) |
| `NEEDS_INFO` | 6 | 1 | 0 | 5 | 18 | 100.0% (1/1) | 16.7% (1/6) | 0.0% (0/18) |
| `VALID` | 11 | 1 | 0 | 10 | 13 | 100.0% (1/1) | 9.1% (1/11) | 0.0% (0/13) |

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
