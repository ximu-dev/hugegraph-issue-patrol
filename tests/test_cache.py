"""Tests for deterministic cache hit, invalidation, isolation, and failure non-caching (Section 8)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx

from patrol.cache import PatrolCache, build_prediction_cache_key
from patrol.config import PatrolConfig
from patrol.llm import OpenAICompatibleLLMClient
from patrol.pipeline import classify_snapshot
from patrol.schemas import (
    CommentRecord,
    PRStateCategory,
    PatrolStatus,
    RuleAction,
    RuleDefinition,
    RuleSet,
)
from tests.conftest import make_pr, make_snapshot


def _mock_valid_llm(counter: dict[str, int], evidence_id: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        counter["calls"] += 1
        body = json.dumps(
            {
                "status": "VALID",
                "good_first_issue": True,
                "reason": "Clear scoped task suitable for newcomers.",
                "evidence_ids": [evidence_id],
            }
        )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": body}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65},
            },
        )

    return httpx.MockTransport(handler)


def test_same_input_hits_cache_and_report_date_alone_does_not_invalidate(
    test_config: PatrolConfig,
    r0_ruleset: RuleSet,
) -> None:
    snap_day1 = make_snapshot(
        issue_number=301,
        cutoff_time=datetime(2026, 9, 18, 0, 0, 0, tzinfo=timezone.utc),
    )
    snap_day2 = make_snapshot(
        issue_number=301,
        cutoff_time=datetime(2026, 9, 25, 0, 0, 0, tzinfo=timezone.utc),
    )
    # Content digest excludes runtime clock / patrol cutoff date when visible evidence is identical.
    assert snap_day1.content_digest == snap_day2.content_digest

    calls = {"calls": 0}
    cache = PatrolCache(test_config.cache_dir)
    with OpenAICompatibleLLMClient(
        test_config, transport=_mock_valid_llm(calls, "issue-301")
    ) as client:
        p1 = classify_snapshot(
            snap_day1,
            ruleset=r0_ruleset,
            config=test_config,
            cache=cache,
            namespace="online",
            use_llm=True,
            llm_client=client,
        )
        p2 = classify_snapshot(
            snap_day2,
            ruleset=r0_ruleset,
            config=test_config,
            cache=cache,
            namespace="online",
            use_llm=True,
            llm_client=client,
        )

    assert calls["calls"] == 1
    assert p1.from_cache is False
    assert p2.from_cache is True
    assert p2.status == PatrolStatus.VALID


def test_cache_invalidates_on_comment_assignee_pr_model_and_rule_changes(
    test_config: PatrolConfig,
    r0_ruleset: RuleSet,
) -> None:
    base_snap = make_snapshot(issue_number=302)
    base_key = build_prediction_cache_key(
        snapshot=base_snap, ruleset=r0_ruleset, config=test_config, use_llm=True
    )
    # Secret must never be in cache key.
    assert test_config.llm_api_key not in base_key
    assert test_config.github_token not in base_key

    # 1. New comment
    snap_comment = make_snapshot(
        issue_number=302,
        comments=[
            CommentRecord(
                comment_id=99,
                evidence_id="comment-99",
                author="bob",
                is_bot=False,
                body="Additional detail",
                created_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
                updated_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
                url="https://github.com/apache/hugegraph/issues/302#issuecomment-99",
            )
        ],
    )
    assert (
        build_prediction_cache_key(
            snapshot=snap_comment, ruleset=r0_ruleset, config=test_config, use_llm=True
        )
        != base_key
    )

    # 2. Assignee change
    snap_assigned = make_snapshot(issue_number=302, assignees=["dev2"])
    assert (
        build_prediction_cache_key(
            snapshot=snap_assigned, ruleset=r0_ruleset, config=test_config, use_llm=True
        )
        != base_key
    )

    # 3. Linked PR state change
    snap_pr_draft = make_snapshot(
        issue_number=302,
        linked_prs=[make_pr(555, state_category=PRStateCategory.DRAFT)],
    )
    snap_pr_merged = make_snapshot(
        issue_number=302,
        linked_prs=[make_pr(555, state_category=PRStateCategory.MERGED)],
    )
    assert build_prediction_cache_key(
        snapshot=snap_pr_draft, ruleset=r0_ruleset, config=test_config, use_llm=True
    ) != build_prediction_cache_key(
        snapshot=snap_pr_merged, ruleset=r0_ruleset, config=test_config, use_llm=True
    )

    # 4. Model change
    other_model_cfg = PatrolConfig(
        llm_base_url=test_config.llm_base_url,
        llm_api_key=test_config.llm_api_key,
        llm_model="other-model-v2",
        llm_temperature=0.0,
        github_token="",
        cache_dir=test_config.cache_dir,
        rules_path=test_config.rules_path,
    )
    assert (
        build_prediction_cache_key(
            snapshot=base_snap, ruleset=r0_ruleset, config=other_model_cfg, use_llm=True
        )
        != base_key
    )

    # 5. Rule version change re-evaluates rules and replays identical LLM payload without re-billing.
    new_rule = RuleDefinition(
        rule_id="r1_post_dup_not_gfi",
        stage="post_filter",
        when={"status": "VALID", "has_duplicate_label": True},
        then=RuleAction(good_first_issue=False),
    )
    r1_ruleset = RuleSet(
        ruleset_id=r0_ruleset.ruleset_id,
        version="r0.2",
        approval_status="approved",
        rules=r0_ruleset.rules + [new_rule],
    )
    assert (
        build_prediction_cache_key(
            snapshot=base_snap, ruleset=r1_ruleset, config=test_config, use_llm=True
        )
        != base_key
    )

    dup_snap = make_snapshot(issue_number=303, labels=["duplicate"])
    calls = {"calls": 0}
    cache = PatrolCache(test_config.cache_dir)
    with OpenAICompatibleLLMClient(
        test_config, transport=_mock_valid_llm(calls, "issue-303")
    ) as client:
        p_r0 = classify_snapshot(
            dup_snap,
            ruleset=r0_ruleset,
            config=test_config,
            cache=cache,
            namespace="replay",
            use_llm=True,
            llm_client=client,
        )
        p_r1 = classify_snapshot(
            dup_snap,
            ruleset=r1_ruleset,
            config=test_config,
            cache=cache,
            namespace="replay",
            use_llm=True,
            llm_client=client,
        )

    # Identical LLM request replayed from llm_replay without calling LLM again,
    # yet new post-filter rule applied to change good_first_issue from True -> False!
    assert calls["calls"] == 1
    assert p_r0.good_first_issue is True
    assert p_r1.good_first_issue is False


def test_online_and_replay_caches_are_isolated_and_failures_not_cached(
    test_config: PatrolConfig,
    r0_ruleset: RuleSet,
) -> None:
    snap = make_snapshot(issue_number=304)
    calls = {"calls": 0}
    cache = PatrolCache(test_config.cache_dir)

    with OpenAICompatibleLLMClient(
        test_config, transport=_mock_valid_llm(calls, "issue-304")
    ) as client:
        classify_snapshot(
            snap,
            ruleset=r0_ruleset,
            config=test_config,
            cache=cache,
            namespace="online",
            use_llm=True,
            llm_client=client,
        )
        # Replay namespace must NOT hit online cache.
        classify_snapshot(
            snap,
            ruleset=r0_ruleset,
            config=test_config,
            cache=cache,
            namespace="replay",
            use_llm=True,
            llm_client=client,
        )
    assert calls["calls"] == 2

    # Failing LLM call must NOT be cached.
    snap_fail = make_snapshot(issue_number=305)
    fail_calls = {"calls": 0}

    def fail_handler(request: httpx.Request) -> httpx.Response:
        fail_calls["calls"] += 1
        return httpx.Response(500, text="server error")

    with OpenAICompatibleLLMClient(
        test_config, transport=httpx.MockTransport(fail_handler)
    ) as fail_client:
        p1 = classify_snapshot(
            snap_fail,
            ruleset=r0_ruleset,
            config=test_config,
            cache=cache,
            namespace="online",
            use_llm=True,
            llm_client=fail_client,
        )
        p2 = classify_snapshot(
            snap_fail,
            ruleset=r0_ruleset,
            config=test_config,
            cache=cache,
            namespace="online",
            use_llm=True,
            llm_client=fail_client,
        )
    assert p1.status == PatrolStatus.ABSTAIN
    assert p2.status == PatrolStatus.ABSTAIN
    assert fail_calls["calls"] == 2
