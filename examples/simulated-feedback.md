# Simulated Feedback & Rule Governance Demo Report

> **IMPORTANT — SIMULATED FEEDBACK ONLY (NOT FORMAL GROUP C):**
> This demonstration uses an explicitly labeled **simulated feedback** fixture (`source="simulated"`) to prove the correction -> candidate rule -> pre-approval non-activation -> same-batch replay -> approval -> rollback workflow.
> Per Frozen Spec v1.2 Section 1 & Section 6, simulated feedback is **strictly excluded** from formal Group C evaluation.

## 1. Simulated Correction Input

- **Feedback ID:** `sim-fb-001` (`source=simulated`)
- **Trigger Issue:** `#90001` (`apache__hugegraph#90001@20260918T000000Z`)
- **Original Prediction:** `status=ABSTAIN`, `good_first_issue=None`
- **Simulated Correction:** `status=VALID`, `good_first_issue=False`
- **Reason:** Simulated correction: a human reporter confirmed the bug still reproduces after the closing PR was merged, so the issue remains VALID and is not a good_first_issue.

## 2. Candidate Rule Proposal & Diff

- **Proposal ID:** `prop-r0_post_merge_repro_valid-v1` (`source_type=simulated`)
- **Version Change:** `r0.2-demo` -> `r0.2-sim` (`content_hash=5b420684967dc48f`)
- **Rule ID:** `r0_post_merge_repro_valid` (`added`)
- **Scope:** Issues with a merged closing PR where a subsequent human comment reports the bug is still reproducible.
- **Conditions (`when`) After:** `{'is_incomplete_critical': False, 'has_merged_closing_pr': True, 'has_post_merge_repro': True, 'linked_implementation_active': False}`
- **Actions (`then`) After:** `{'status': 'VALID', 'good_first_issue': False, 'set_good_first_issue': True, 'good_first_issue_reason': 'Post-merge regression requires maintainer investigation before newcomer assignment.', 'reason': 'A closing PR was merged, but a later human comment reports the issue is still reproducible; keep VALID.', 'evidence_selectors': ['issue', 'merged_pr', 'post_merge_repro_comment']}`

## 3. Approval & Rollback Lifecycle Verification

| Stage | Active Ruleset Version | Verified Behavior |
| --- | --- | --- |
| Before Approval (Proposal `pending`) | `r0.2-demo` | Candidate rule does NOT take effect before maintainer approval. |
| After Approval (`simulated-maintainer-demo`, `2026-12-21T17:47:32Z`) | `r0.2-sim` | Only exact reviewed `content_hash=5b420684967dc48f` activated. |
| After Rollback | `r0.2-demo` | Previous version preserved and cleanly restored. |

## 4. Same-Batch Replay Comparison

| Metric | Active (`old`) | Candidate (`new`) | Delta / Details |
| --- | --- | --- | --- |
| Batch Size | 4 | 4 | Trigger issue(s): [90001] |
| Status Accuracy (Labeled) | 50.0% | 100.0% | 50.0% |
| False-Close (`LIKELY_FIXED` FP) Count | 0 | 0 | New false closes: [] |
| `ABSTAIN` Count | 2 | 0 | Delta: -2 |
| Fixed Issues | — | — | [90001, 90002] |
| Regressed Issues | — | — | [] |
| `good_first_issue` Changed Issues | — | — | [90001, 90002] |

### Triggering Error Case (Shown Separately — Not Generalization Evidence)

| Issue | Gold | Before (`old`) | After (`new`) |
| --- | --- | --- | --- |
| #90001 | `VALID` / gfi=`False` | `ABSTAIN` / gfi=`None` | `VALID` / gfi=`False` |

### Non-Trigger Replay Samples

| Issue | Gold | Before (`old`) | After (`new`) |
| --- | --- | --- | --- |
| #90002 | `VALID` / gfi=`False` | `ABSTAIN` / gfi=`None` | `VALID` / gfi=`False` |
| #90003 | `LIKELY_FIXED` / gfi=`None` | `LIKELY_FIXED` / gfi=`None` | `LIKELY_FIXED` / gfi=`None` |
| #90004 | `VALID` / gfi=`False` | `VALID` / gfi=`False` | `VALID` / gfi=`False` |
