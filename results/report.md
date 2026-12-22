# HugeGraph Issue Backlog Patrol Report (apache/hugegraph)

> **Read-Only Notice:** This run performed read-only GitHub API queries only. No comments, labels, assignments, or issue closures were written.
> **Sampling Notice:** Online top-N selection (`updated_at ASC, issue_number ASC`) is strictly for pipeline verification and is NOT a random repository sample.

> **Review #230 before taking any action.** The model marked this issue LIKELY_FIXED based on PR #231. The issue reopened on 2018-12-06 after the 2018-11-27 merge. The timeline was available in the snapshot but omitted from the model prompt. The suggestion is preserved verbatim for audit. The reason for reopening has not been established.
>
> **Resumed collection.** The original online selection and cutoff were retained. GitHub throttled 7 detail fetches at the issue level. After quota recovery on 2026-12-22 UTC, we checked that all 7 were still open with unchanged title, body and update timestamp, collected their missing evidence and classified them. The first 43 completed predictions were preserved. The figures below combine both stages. The report time is the initial selection time.
>
> **Model** `deepseek-ai/DeepSeek-V4.1-Flash-1214` with `r0.2-demo`. See [all 50 decisions](online-cases.csv), [the seven supplemental cases](audit/collection-recovery.csv) and [the blank feedback form for the ten expanded items](feedback.csv).

## Run Metadata & Summary

| Metric | Value |
| --- | --- |
| Report ID | `patrol-20261221T181448Z-6fb732-complete` |
| Repository | `apache/hugegraph` |
| Run Time (UTC) | `2026-12-21T18:14:48Z` |
| 90-Day Cutoff (UTC, `updated_at < cutoff`) | `2026-09-22T00:00:00Z` |
| Query Parameters | `{'state': 'open', 'exclude_pull_requests': True, 'updated_at_lt': '2026-09-22T00:00:00Z', 'sort': 'updated_at ASC, issue_number ASC', 'limit': 50}` |
| Listing Pagination Complete | `True` |
| Total Processed Issues | **50** |
| `LIKELY_FIXED` | 3 |
| `NEEDS_INFO` | 8 |
| `VALID` | 34 |
| `ABSTAIN` (Human Review) | 5 |
| `good_first_issue = true` | 9 |
| Incomplete Collection Count | 0 |
| Suppressed (Previously Confirmed, Unchanged) | 0 |
| Expanded Priority Items | 10 (max 10) |
| Unexpanded Actionable Items | 35 |

## Execution Telemetry (Measured)

| Telemetry | Measured Value |
| --- | --- |
| Deterministic Rule / Guard Decisions (No LLM) | 2 |
| Live LLM Calls | 48 |
| LLM Validation Retries | 0 |
| Cache Hits | 0 |
| Measured Total Tokens | 55918 |

## Priority Recommendations (Top 10 of 10 Max)

| Issue | Recommendation | `good_first_issue` | Reason | Source Evidence |
| --- | --- | --- | --- | --- |
| [#445](https://github.com/apache/hugegraph/issues/445) Support https protocol | `LIKELY_FIXED` (llm) | `null` (Not applicable because status is LIKELY_FIXED.) | Merged PR #1036 'service support https access' directly implements the requested HTTPS protocol support. | [issue-445](https://github.com/apache/hugegraph/issues/445), [pr-1036](https://github.com/apache/hugegraph/pull/1036) |
| [#230](https://github.com/apache/hugegraph/issues/230) Avoid Hbase delete() masking put() with same timestamp | `LIKELY_FIXED` (llm) | `null` (Not applicable because status is LIKELY_FIXED.) | A merged PR (#231) titled exactly for this issue's fix (avoiding HBase delete() masking put() with same timestamp) is linked to the issue. | [issue-230](https://github.com/apache/hugegraph/issues/230), [pr-231](https://github.com/apache/hugegraph/pull/231) |
| [#781](https://github.com/apache/hugegraph/issues/781) Support relation operations for rest api like P.gt(18)/P.lt(3.14) | `LIKELY_FIXED` (llm) | `null` (Not applicable because status is LIKELY_FIXED.) | PR #782, titled to support range queries for the REST API like P.gt(18)/P.lt(3.14), is merged and directly addresses this feature request. | [issue-781](https://github.com/apache/hugegraph/issues/781), [pr-782](https://github.com/apache/hugegraph/pull/782) |
| [#40](https://github.com/apache/hugegraph/issues/40) cassandra 作为后端时,数据导入速度很慢  不到500/s | `NEEDS_INFO` (rule) | `null` (Not applicable because required diagnostic information is still missing.) | Required diagnostic details (version, logs, or reproduction steps) were requested and remain unanswered. | [issue-40](https://github.com/apache/hugegraph/issues/40), [comment-417180823](https://github.com/apache/hugegraph/issues/40#issuecomment-417180823) |
| [#33](https://github.com/apache/hugegraph/issues/33) 使用hugegraph如何构建数据分区？ | `NEEDS_INFO` (llm) | `null` (Not applicable because status is NEEDS_INFO.) | The issue body is empty and the only contributor reply asks the reporter to describe the problem in detail, so no version, logs, or reproduction details are available to diagnose the question. | [issue-33](https://github.com/apache/hugegraph/issues/33), [comment-428486662](https://github.com/apache/hugegraph/issues/33#issuecomment-428486662) |
| [#28](https://github.com/apache/hugegraph/issues/28) Table 'hugegraph+si' is not opened | `NEEDS_INFO` (rule) | `null` (Not applicable because required diagnostic information is still missing.) | Required diagnostic details (version, logs, or reproduction steps) were requested and remain unanswered. | [issue-28](https://github.com/apache/hugegraph/issues/28), [comment-415400177](https://github.com/apache/hugegraph/issues/28#issuecomment-415400177) |
| [#283](https://github.com/apache/hugegraph/issues/283) Run RamCacheTest may failed | `NEEDS_INFO` (llm) | `null` (Not applicable because status is NEEDS_INFO.) | The issue only contains a screenshot link with no reproduction steps, logs, or version details, and no comments provide further information. | [issue-283](https://github.com/apache/hugegraph/issues/283) |
| [#236](https://github.com/apache/hugegraph/issues/236) base label may be null when remove indexlabel in hbase tinkerpop structure test | `NEEDS_INFO` (llm) | `null` (Not applicable because status is NEEDS_INFO.) | The report only contains a screenshot link with no reproduction steps, logs, or version details, and no follow-up comments provide the missing diagnostic information. | [issue-236](https://github.com/apache/hugegraph/issues/236) |
| [#807](https://github.com/apache/hugegraph/issues/807) unexpected behavior with has(page) following lambda filter | `NEEDS_INFO` (llm) | `null` (Not applicable because status is NEEDS_INFO.) | The report only shows a query snippet with no description of the unexpected behavior, expected result, version, or logs needed to diagnose it. | [issue-807](https://github.com/apache/hugegraph/issues/807) |
| [#71](https://github.com/apache/hugegraph/issues/71) hugegraph-server 用restapi查询了多次之后,内存占用就降不下来 | `NEEDS_INFO` (llm) | `null` (Not applicable because status is NEEDS_INFO.) | Contributor asked for kneighbor/kout response sizes and total data volume to distinguish cache usage, JVM heap retention, or a leak, and the reporter never provided them. | [comment-425402951](https://github.com/apache/hugegraph/issues/71#issuecomment-425402951), [comment-425398292](https://github.com/apache/hugegraph/issues/71#issuecomment-425398292) |
