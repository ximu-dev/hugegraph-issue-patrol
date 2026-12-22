# Demo annotation record

Use only information available at each snapshot cutoff. Decide which action a maintainer could reasonably take at that time. Labels and references to other issues are context. A link alone cannot establish a fix or a duplicate.

## What was decided

- `VALID` (11). There is a clear unresolved request, a concrete path for investigation or active implementation work.
- `NEEDS_INFO` (6). A particular piece of information is missing and later replies have not supplied it.
- `LIKELY_FIXED` (7). A maintainer has grounds to check whether the issue can be closed. This does not establish that the reporter's deployed version is fixed.
- Disputed (6). Blank class, `disputed=true`, `review_status=excluded` and an explanation in `exclude_reason`. #1051 mixes requests, #230 reopened after a merge, #319 has a tentative statement and inaccessible images, and #283, #236 and #979 rely on external screenshots. Keep these rows for inspection. A program abstention is never a reference class.

The baseline labeling guide accepts a reporter confirmation, a merged fix that addresses the original problem, or a contributor's explicit versioned fix statement with a traceable project reference, absent contrary evidence. Review the scope of changes as well as their merge status. For instance, #447 requests vertex label inheritance while its related PR concerns edge labels. The unresolved parts of #3235 remain in the linked PR's TODOs.

## Decision history

1. #33 was originally saved as VALID. The body is empty. In comment-428486662, zhoney asks for details, and the reporter supplies none in the snapshot. Under delegated adjudication the status changed to NEEDS_INFO. The saved rationale, first choice, group and other fields remain available.
2. The applicant marked #3500 and #3503 LIKELY_FIXED. Merged PR #3560 explicitly names both issues, describes how master handles each symptom and adds matching regression cases. Its reported local command only compiled the tests. Neither the actual repair commit nor a successful REST run was independently established. Keep these as **case-specific judgments** beyond the strict merged-repair criterion. The classifier already fires on a merged closing reference. Do not infer that every merged test PR establishes a fix. These are distinct problems sharing one PR, so they have different duplicate groups. When splitting future datasets, keep shared evidence together to reduce leakage.
3. #1887 informed r0.2. The contributor explicitly names 0.12 and #1626. This record is in-sample. None of the 30 cases or their duplicates may enter the formal holdout.

## Provenance and files

- `demo_snapshots.jsonl` contains the original unlabeled snapshots. SHA-256 is `fbf57120d9c406e60f1c744cb5f43c3774aafa1ac5f2a53c1ef912b52a0e6346`.
- `annotation_sheet.csv` uses UTF-8 with BOM. Each unique `snapshot_id` maps to one record. Review status is `draft` for scored Demo labels and `excluded` for disputed cases. The first-saved status and rationale are audit history. `annotation_method=ai_assisted` means the applicant saw a draft before saving. `decision_source` distinguishes user decisions and the delegated change to #33. Review provenance is in this CSV, not in the prompt. No additional reviewer or Apache endorsement is claimed.
- `demo.jsonl` is the direct import of those answers using the project's Gold schema. The evaluator passes only the snapshot for classification. In the exported CSV and JSONL, a blank newcomer label means unknown or inapplicable. Of 11 VALID cases, 9 explicitly say false and 2 are unknown (#80 and #86). No positive reference is available.
- `../examples/issue-review.csv` is the audit trail for the frozen batch. Its prediction and evidence columns describe A or the audit, never B. Pre-close sampling is reported separately because it overrepresents recent merged PRs. Reviews were made against the saved snapshots. External screenshots were not retrieved.
