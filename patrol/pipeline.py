"""Rule-first classification pipeline orchestrating rules, cache, and LLM fallback."""

from __future__ import annotations

from patrol.cache import CacheNamespace, PatrolCache, build_prediction_cache_key
from patrol.config import PROMPT_VERSION, SCHEMA_VERSION, PatrolConfig
from patrol.features import extract_features
from patrol.llm import (
    OpenAICompatibleLLMClient,
    build_llm_messages,
    compute_llm_request_hash,
)
from patrol.rules import apply_post_filter_rules, evaluate_classify_rules
from patrol.schemas import (
    Feedback,
    PatrolStatus,
    Prediction,
    RuleSet,
    Snapshot,
)


def classify_snapshot(
    snapshot: Snapshot,
    *,
    ruleset: RuleSet,
    config: PatrolConfig,
    cache: PatrolCache,
    namespace: CacheNamespace,
    use_llm: bool,
    llm_client: OpenAICompatibleLLMClient | None = None,
    prior_feedback: dict[int, Feedback] | None = None,
) -> Prediction:
    """Classify a single Snapshot with strict rule-first, cache-aware semantics.

    Order of execution:
    1. Preserve prior human correction if bound to the exact same snapshot digest.
    2. Check prediction cache (keyed by content digest, PR state, rule version, model, prompt, schema).
    3. Run deterministic rules (R0 / active ruleset). If matched, NEVER call LLM.
    4. If rule cannot decide:
       - If use_llm is False (Group A): ABSTAIN immediately without LLM.
       - If use_llm is True (Group B/C): check full-request LLM replay cache;
         if miss, invoke LLM with 1 validation retry. On failure, ABSTAIN (never cache failure).
    5. Apply deterministic post-filter rules (e.g. good_first_issue guards).
    6. Persist valid conclusion to cache.
    """
    version_tag = f"{ruleset.version}:{ruleset.content_hash()}"

    # 1. Preserve maintainer correction if evidence has not changed (Section 4).
    if prior_feedback and snapshot.issue_number in prior_feedback:
        fb = prior_feedback[snapshot.issue_number]
        if (
            fb.action == "correct"
            and fb.snapshot_digest == snapshot.content_digest
        ):
            preserved_status = fb.corrected_status or fb.original_status
            preserved_gfi = (
                fb.corrected_good_first_issue
                if fb.corrected_good_first_issue is not None
                else (
                    fb.original_good_first_issue
                    if preserved_status == PatrolStatus.VALID
                    else None
                )
            )
            if preserved_status != PatrolStatus.VALID:
                preserved_gfi = None
            return Prediction(
                snapshot_id=snapshot.snapshot_id,
                issue_number=snapshot.issue_number,
                status=preserved_status,
                good_first_issue=preserved_gfi,
                good_first_issue_reason=(
                    "Preserved from maintainer correction."
                    if fb.corrected_good_first_issue is not None
                    else None
                ),
                reason=fb.reason or "Preserved human correction from prior feedback.",
                evidence_ids=[f"issue-{snapshot.issue_number}"]
                if f"issue-{snapshot.issue_number}" in snapshot.allowed_evidence_ids()
                else [],
                source="feedback_override",
                matched_rule_id=f"feedback:{fb.feedback_id}",
                rule_version=version_tag,
                schema_version=SCHEMA_VERSION,
            )

    # 2. Check prediction cache.
    cache_key = build_prediction_cache_key(
        snapshot=snapshot,
        ruleset=ruleset,
        config=config,
        use_llm=use_llm,
    )
    cached = cache.get_prediction(namespace, snapshot, cache_key)
    if cached is not None:
        return cached

    # 3. Rule-first evaluation (deterministic; never calls LLM when matched).
    features = extract_features(snapshot)
    rule_prediction = evaluate_classify_rules(snapshot, ruleset, features=features)
    if rule_prediction is not None:
        cache.put_prediction(namespace, snapshot, cache_key, rule_prediction)
        return rule_prediction

    # 4a. Group A (pure rules): abstain when rules cannot decide.
    if not use_llm:
        abstain_pred = Prediction(
            snapshot_id=snapshot.snapshot_id,
            issue_number=snapshot.issue_number,
            status=PatrolStatus.ABSTAIN,
            good_first_issue=None,
            good_first_issue_reason="Not applicable because pure rules could not decide.",
            reason="No deterministic rule matched with sufficient evidence; abstained in rule-only mode.",
            evidence_ids=[features.issue_evidence_id]
            if features.issue_evidence_id in snapshot.allowed_evidence_ids()
            else [],
            source="rule",
            matched_rule_id="no_rule_match_abstain",
            rule_version=version_tag,
            schema_version=SCHEMA_VERSION,
        )
        cache.put_prediction(namespace, snapshot, cache_key, abstain_pred)
        return abstain_pred

    # 4b. LLM fallback (Group B / online patrol with LLM).
    messages = build_llm_messages(snapshot, config)
    request_hash = compute_llm_request_hash(config=config, messages=messages)
    replayed_payload = cache.get_llm_response(
        namespace, request_hash, snapshot.allowed_evidence_ids()
    )
    if replayed_payload is not None:
        replayed_pred = Prediction(
            snapshot_id=snapshot.snapshot_id,
            issue_number=snapshot.issue_number,
            status=replayed_payload.status,
            good_first_issue=replayed_payload.good_first_issue,
            reason=replayed_payload.reason,
            evidence_ids=replayed_payload.evidence_ids,
            source="llm",
            matched_rule_id=None,
            rule_version=version_tag,
            model_provider=config.model_provider_id,
            model_name=config.llm_model,
            prompt_version=PROMPT_VERSION,
            schema_version=SCHEMA_VERSION,
            from_cache=True,
            llm_attempts=0,
        )
        final_replayed = apply_post_filter_rules(
            snapshot, replayed_pred, ruleset, features=features
        )
        cache.put_prediction(namespace, snapshot, cache_key, final_replayed)
        return final_replayed

    if llm_client is None or not config.llm_configured:
        return Prediction(
            snapshot_id=snapshot.snapshot_id,
            issue_number=snapshot.issue_number,
            status=PatrolStatus.ABSTAIN,
            good_first_issue=None,
            good_first_issue_reason="Not applicable because LLM is not configured.",
            reason="No deterministic rule matched and LLM is not configured; requires manual review.",
            evidence_ids=[features.issue_evidence_id]
            if features.issue_evidence_id in snapshot.allowed_evidence_ids()
            else [],
            source="guard",
            matched_rule_id="llm_unconfigured",
            rule_version=version_tag,
            model_provider=config.model_provider_id,
            model_name=config.llm_model or None,
            prompt_version=PROMPT_VERSION,
            schema_version=SCHEMA_VERSION,
            failure_reason="LLM endpoint/API key not configured in environment",
        )

    call_result = llm_client.classify_snapshot(snapshot)
    if call_result.payload is None:
        # Never cache failed LLM results (Section 8).
        return Prediction(
            snapshot_id=snapshot.snapshot_id,
            issue_number=snapshot.issue_number,
            status=PatrolStatus.ABSTAIN,
            good_first_issue=None,
            good_first_issue_reason="Not applicable because LLM output failed validation or request failed.",
            reason="LLM call or strict schema validation failed; escalated to human review.",
            evidence_ids=[features.issue_evidence_id]
            if features.issue_evidence_id in snapshot.allowed_evidence_ids()
            else [],
            source="llm",
            matched_rule_id=None,
            rule_version=version_tag,
            model_provider=config.model_provider_id,
            model_name=config.llm_model,
            prompt_version=PROMPT_VERSION,
            schema_version=SCHEMA_VERSION,
            failure_reason=call_result.failure_reason,
            from_cache=False,
            llm_attempts=call_result.attempts,
            first_try_valid=call_result.first_try_valid,
            retry_valid=call_result.retry_valid,
            prompt_tokens=call_result.prompt_tokens,
            completion_tokens=call_result.completion_tokens,
            total_tokens=call_result.total_tokens,
        )

    llm_pred = Prediction(
        snapshot_id=snapshot.snapshot_id,
        issue_number=snapshot.issue_number,
        status=call_result.payload.status,
        good_first_issue=call_result.payload.good_first_issue,
        reason=call_result.payload.reason,
        evidence_ids=call_result.payload.evidence_ids,
        source="llm",
        matched_rule_id=None,
        rule_version=version_tag,
        model_provider=config.model_provider_id,
        model_name=config.llm_model,
        prompt_version=PROMPT_VERSION,
        schema_version=SCHEMA_VERSION,
        failure_reason=None,
        from_cache=False,
        llm_attempts=call_result.attempts,
        first_try_valid=call_result.first_try_valid,
        retry_valid=call_result.retry_valid,
        prompt_tokens=call_result.prompt_tokens,
        completion_tokens=call_result.completion_tokens,
        total_tokens=call_result.total_tokens,
    )
    final_pred = apply_post_filter_rules(
        snapshot, llm_pred, ruleset, features=features
    )
    if final_pred.failure_reason is None:
        cache.put_llm_response(namespace, request_hash, call_result.payload)
    cache.put_prediction(namespace, snapshot, cache_key, final_pred)
    return final_pred
