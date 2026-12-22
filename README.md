# HugeGraph Issue Backlog Patrol

Read-only Python Demo for `apache/hugegraph`. The local baseline is `r0.2-demo`. The frozen data, annotations and baseline report are ready to use. The project runs from this directory, alongside `pyproject.toml`. GitHub access is read-only. The Demo does not post replies, change labels, close issues, repair PRs or inspect the documentation repository.

## Measured A/B and online results

The [A/B report](results/evaluation.md) uses 24 provisional references from 30 frozen snapshots. A gave 8 recommendations with 8 correct. B gave 21 with 18 correct. B scored 75.0% overall, with 87.5% coverage and 85.7% accuracy among recommendations. All ten additional correct answers came from stale open issues. Six disputed cases were excluded, including #230, where an issue reopened after a merged fix. Treat this as a manual review case. No independent holdout was used.

The model ID returned by the provider was `deepseek-ai/DeepSeek-V4.1-Flash-1214`. At temperature zero, all 21 calls for B and 48 for the online run passed validation on the first try. The [request log](results/audit/model-calls.csv) has no prompt bodies or credentials. The delivered reporting code counts uncached model decisions even when a post-filter changes the final source to a guard. This corrects B from 20 to 21 calls on #3235. Stored predictions were re-scored without changing the rules, prompt or reference data.

The [online report](results/report.md) covers 50 issues. Seven had missing detail requests due to GitHub throttling. The missing evidence was collected on resumption after verifying the original selection and unchanged issue details. The [feedback form](results/feedback.csv) covers only the ten expanded items. No human feedback is pre-filled. Keep online results and historical scores separate.

## Reproduce the baseline

Python 3.11 or newer is required. The packaged tests ran on Python 3.12. In Windows PowerShell you can use the virtual environment directly.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m patrol evaluate --dataset data/demo.jsonl --groups A --output evaluation-A.md
```

On macOS or Linux, run `python3 -m venv .venv`, then `source .venv/bin/activate` and `python -m pip install -e ".[dev]"`. The examples below assume `python` resolves to that environment. On Windows you can keep using `.\.venv\Scripts\python.exe` in its place.

```bash
python -m patrol evaluate --dataset data/demo.jsonl --groups A --output evaluation-A.md
python -m pytest
python -m mypy --strict patrol tests
```

No API key is needed for A. Compare the result with [the measured baseline](examples/evaluation-A.md). Cache counts and timestamps can vary between runs.

## What the 30 snapshots show

| Historical source | Total | Scored | Excluded | Correct / recommended | Coverage |
| --- | ---: | ---: | ---: | ---: | ---: |
| Stale open issues | 23 | 17 | 6 | 2 / 2 | 2 / 17 |
| Historical snapshots just before closing | 7 | 7 | 0 | 6 / 6 | 6 / 7 |
| Combined Demo | 30 | 24 | 6 | 8 / 8 | 8 / 24 |

The reference labels come from a single applicant's AI-assisted review. The reviewer saw an AI draft before the first save on all 30 records. One final decision (#33) was delegated to the assistant and is recorded separately. No independent maintainer review has taken place. The 24 scored records are provisional Demo references. The six disputed records have no class and do not affect classification metrics. An abstention on a scored item does count in the overall denominator.

The rule-only baseline made nine suggestions over all 30 records. One, #1051, was disputed and excluded. The other eight matched the reference, leaving 16 scored abstentions. Overall accuracy and coverage were both 33.3%. The only two covered backlog cases were #28 and #1887. This small, selected batch cannot support a repository-wide performance claim or a claim of a zero risk of false closures. No positively labeled newcomer example is available. See the [per-issue audit](examples/issue-review.csv) and [annotation notes](data/ANNOTATION_GUIDE.md).

## Run A and B together

Create a local `.env` from `.env.example` and fill in the model endpoint, key and model ID. Use an OpenAI-compatible chat completions endpoint. Keep the key private. B can send cutoff-visible public issue text to that endpoint. Evaluation does not contact GitHub. Use an empty cache for a new paid run.

```bash
python -m patrol evaluate --dataset data/demo.jsonl --groups A,B --cache-dir .patrol_cache/ab01 --output evaluation.md
```

For a fresh measurement, choose a new empty cache directory. Check the configured provider, model, actual calls, failures and token counts. On an unconfigured run, B may fall back to abstentions. Do not report that as a live comparison. Model and cache counters concern all 30 snapshots. Classification scores use 24. Never copy draft suggestions into B predictions.

## Rebuild the same dataset

The single source of reviewed labels is `data/annotation_sheet.csv`. The JSONL already includes these labels. To verify the import without touching the frozen file, use a separate destination.

```bash
python -m patrol import-gold --snapshots data/demo_snapshots.jsonl --csv data/annotation_sheet.csv --output rebuilt.jsonl
```

Expected counts are 30 total, 24 labeled, 6 excluded and 0 unannotated. CSV-only provenance fields do not enter the model prompt. All rows use split `demo`. Reserve unrelated unseen cases for any later holdout. If collecting more samples, always specify new paths for `--output-snapshots` and `--output-csv`.

## Other Demo paths

Run simulated feedback on the four synthetic records only. Each run uses an isolated subdirectory and leaves the original rules unchanged. [Example output](examples/simulated-feedback.md) covers the pending rule, replay, simulated approval and rollback. This cannot count as formal C or real community feedback.

```bash
python -m patrol simulate-feedback --fixture data/fixtures/simulated_feedback_demo.json --output simulated_feedback_report.md
```

Online patrol uses fresh public GitHub data and can call the configured model. Use a read-only GitHub token if needed. Check pagination and incomplete records before interpreting a report. Save any feedback edits before rerunning to an existing output location.

```bash
python -m patrol --repo apache/hugegraph --limit 50
```

This writes `report.md` and `feedback.csv`. Add `--rules-only` to skip the model or `--output-dir` to select a new destination. The delivered results are stored separately from these command outputs.

## Scope of this package

The classifier, prompts, evidence and R0 rules match the r0.2 Demo. The package refuses to recollect over existing data, isolates simulated state, clarifies the evaluation table headings and lists every scored abstention. It includes regression checks for dataset round-tripping and state preservation. Existing Demo limitations include evidence matching by text patterns, limited historical reconstruction of edited text, and a lack of independently reviewed labels. The SHA-256 check binds the annotations to the exact snapshot bytes. Timestamp checks alone cannot prove how each Issue or PR looked before edits.
