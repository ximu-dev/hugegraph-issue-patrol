"""Declarative rule loading, conflict detection, and rule evaluation engine."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from patrol.config import SCHEMA_VERSION
from patrol.features import ExtractedFeatures, extract_features
from patrol.schemas import (
    PRStateCategory,
    PatrolStatus,
    Prediction,
    RuleDefinition,
    RuleSet,
    Snapshot,
)


class RuleConflictError(ValueError):
    """Raised when two rules in the same stage can match simultaneously with conflicting actions."""


def _conditions_can_overlap(
    cond_a: dict[str, bool | str],
    cond_b: dict[str, bool | str],
) -> bool:
    """Return True if there exists an input assignment satisfying both condition dicts."""
    shared_keys = set(cond_a.keys()) & set(cond_b.keys())
    for key in shared_keys:
        if cond_a[key] != cond_b[key]:
            return False
    return True


def detect_rule_conflicts(rules: list[RuleDefinition]) -> list[str]:
    """Detect pairwise conflicts among rules in the same execution stage."""
    conflicts: list[str] = []
    for idx, rule_a in enumerate(rules):
        for rule_b in rules[idx + 1 :]:
            if rule_a.stage != rule_b.stage:
                continue
            if not _conditions_can_overlap(rule_a.when, rule_b.when):
                continue

            if rule_a.stage == "classify":
                if rule_a.then.status != rule_b.then.status:
                    conflicts.append(
                        f"Classify conflict between '{rule_a.rule_id}' ({rule_a.then.status}) "
                        f"and '{rule_b.rule_id}' ({rule_b.then.status})"
                    )
            else:
                if (
                    rule_a.then.set_good_first_issue
                    and rule_b.then.set_good_first_issue
                    and rule_a.then.good_first_issue != rule_b.then.good_first_issue
                ):
                    conflicts.append(
                        f"Post-filter conflict between '{rule_a.rule_id}' "
                        f"(good_first_issue={rule_a.then.good_first_issue}) and "
                        f"'{rule_b.rule_id}' (good_first_issue={rule_b.then.good_first_issue})"
                    )
    return conflicts


def load_ruleset(path: Path, *, allow_unapproved: bool = False) -> RuleSet:
    """Load and validate a YAML ruleset with strict Pydantic schema and conflict checking."""
    raw_text = path.read_text(encoding="utf-8")
    loaded: Any = yaml.safe_load(raw_text)
    ruleset = RuleSet.model_validate(loaded)

    if not allow_unapproved and ruleset.approval_status != "approved":
        raise ValueError(
            f"Ruleset {ruleset.ruleset_id} ({ruleset.version}) has approval_status="
            f"{ruleset.approval_status!r} and cannot be activated without approval."
        )

    conflicts = detect_rule_conflicts(ruleset.rules)
    if conflicts:
        raise RuleConflictError("; ".join(conflicts))

    return ruleset


def save_ruleset(ruleset: RuleSet, path: Path) -> None:
    """Persist a validated RuleSet cleanly as YAML."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = ruleset.model_dump(mode="json")
    path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def _matches_when(
    when: dict[str, bool | str],
    feature_map: dict[str, bool],
    current_status: PatrolStatus | None = None,
) -> bool:
    for key, expected in when.items():
        if key == "status":
            if current_status is None or current_status.value != expected:
                return False
        else:
            if feature_map.get(key) != expected:
                return False
    return True


def evaluate_classify_rules(
    snapshot: Snapshot,
    ruleset: RuleSet,
    features: ExtractedFeatures | None = None,
) -> Prediction | None:
    """Run deterministic pre-LLM rules. Returns None if no rule matches cleanly.

    Safety guarantees:
    - Never reads Gold labels.
    - If multiple classify rules disagree on status, abstains cleanly.
    - Every non-ABSTAIN recommendation attaches verified snapshot evidence IDs.
    """
    feats = features or extract_features(snapshot)
    feature_map = feats.as_condition_dict()
    allowed_ids = snapshot.allowed_evidence_ids()
    version_tag = f"{ruleset.version}:{ruleset.content_hash()}"

    matched: list[RuleDefinition] = [
        rule
        for rule in ruleset.rules
        if rule.stage == "classify" and _matches_when(rule.when, feature_map)
    ]

    if not matched:
        return None

    distinct_statuses = {r.then.status for r in matched if r.then.status is not None}
    if len(distinct_statuses) > 1:
        return Prediction(
            snapshot_id=snapshot.snapshot_id,
            issue_number=snapshot.issue_number,
            status=PatrolStatus.ABSTAIN,
            good_first_issue=None,
            good_first_issue_reason="Not applicable because conflicting rules matched.",
            reason="Multiple rules produced conflicting classifications; requires manual review.",
            evidence_ids=[feats.issue_evidence_id]
            if feats.issue_evidence_id in allowed_ids
            else [],
            source="guard",
            matched_rule_id="conflict_guard",
            rule_version=version_tag,
            schema_version=SCHEMA_VERSION,
            failure_reason="Conflicting classify rules matched simultaneously",
        )

    rule = matched[0]
    assert rule.then.status is not None
    status = rule.then.status
    evidence_ids = [
        eid
        for eid in feats.resolve_evidence_selectors(rule.then.evidence_selectors)
        if eid in allowed_ids
    ]
    if status != PatrolStatus.ABSTAIN and not evidence_ids:
        if feats.issue_evidence_id in allowed_ids:
            evidence_ids = [feats.issue_evidence_id]
        else:
            return Prediction(
                snapshot_id=snapshot.snapshot_id,
                issue_number=snapshot.issue_number,
                status=PatrolStatus.ABSTAIN,
                good_first_issue=None,
                good_first_issue_reason="Not applicable due to missing verifiable evidence.",
                reason="Rule matched but no verifiable evidence ID was present in snapshot.",
                evidence_ids=[],
                source="guard",
                matched_rule_id=rule.rule_id,
                rule_version=version_tag,
                schema_version=SCHEMA_VERSION,
                failure_reason="Missing snapshot evidence ID for rule output",
            )

    gfi_val: bool | None = None
    gfi_reason = rule.then.good_first_issue_reason
    if status == PatrolStatus.VALID:
        gfi_val = rule.then.good_first_issue
    else:
        gfi_val = None
        if not gfi_reason:
            gfi_reason = f"Not applicable because status is {status.value}."

    source_kind: str = "guard" if status == PatrolStatus.ABSTAIN and feats.is_incomplete_critical else "rule"
    failure_reason = (
        "; ".join(snapshot.completeness.failure_reasons)
        if feats.is_incomplete_critical and snapshot.completeness.failure_reasons
        else None
    )

    prediction = Prediction(
        snapshot_id=snapshot.snapshot_id,
        issue_number=snapshot.issue_number,
        status=status,
        good_first_issue=gfi_val,
        good_first_issue_reason=gfi_reason,
        reason=rule.then.reason or f"Matched deterministic rule {rule.rule_id}.",
        evidence_ids=evidence_ids,
        source="guard" if source_kind == "guard" else "rule",
        matched_rule_id=rule.rule_id,
        rule_version=version_tag,
        schema_version=SCHEMA_VERSION,
        failure_reason=failure_reason,
    )
    return apply_post_filter_rules(snapshot, prediction, ruleset, feats)


def apply_post_filter_rules(
    snapshot: Snapshot,
    prediction: Prediction,
    ruleset: RuleSet,
    features: ExtractedFeatures | None = None,
) -> Prediction:
    """Apply deterministic post-classification rules (e.g. good_first_issue guards)."""
    feats = features or extract_features(snapshot)
    feature_map = feats.as_condition_dict()
    updated = prediction.model_copy(deep=True)

    # A model (including replay) cannot turn an unverified contributor reply
    # into a fix. It may still cite an independent merged PR or reporter reply.
    if updated.source == "llm" and updated.status == PatrolStatus.LIKELY_FIXED:
        cited = set(updated.evidence_ids)
        merged = any(
            p.is_confirmed_link and p.state_category == PRStateCategory.MERGED
            and p.evidence_id in cited for p in snapshot.linked_prs
        )
        reporter = feats.confirm_comment_evidence_id in cited and feats.reporter_confirmed_resolved
        contributor = feats.contributor_fix_comment_id in cited
        weak_only = (
            any(c.author.casefold() != snapshot.author.casefold() for c in snapshot.comments)
            or feats.has_inactive_label or feats.has_duplicate_label
            or feats.has_bot_close_only or feats.has_closed_unmerged_pr
        )
        if (
            feats.has_post_merge_repro or feats.has_workaround_only
            or feats.linked_implementation_active or feats.is_incomplete_critical
            or (weak_only and not (merged or reporter or contributor))
        ):
            updated.status = PatrolStatus.ABSTAIN
            updated.source = "guard"
            updated.matched_rule_id = "fix_evidence_guard"
            updated.reason = "Resolution evidence is insufficient or contradicted. Review the original issue."
            updated.failure_reason = updated.reason

    # Hard invariant: good_first_issue is only applicable when status == VALID.
    if updated.status != PatrolStatus.VALID:
        updated.good_first_issue = None
        if not updated.good_first_issue_reason:
            updated.good_first_issue_reason = (
                f"Not applicable because status is {updated.status.value}."
            )
        return updated

    for rule in ruleset.rules:
        if rule.stage != "post_filter":
            continue
        if _matches_when(rule.when, feature_map, current_status=updated.status):
            if rule.then.set_good_first_issue:
                updated.good_first_issue = rule.then.good_first_issue
                if rule.then.good_first_issue_reason:
                    updated.good_first_issue_reason = rule.then.good_first_issue_reason
                elif rule.description:
                    updated.good_first_issue_reason = rule.description
            if rule.then.status is not None:
                updated.status = rule.then.status
                if updated.status != PatrolStatus.VALID:
                    updated.good_first_issue = None
            if updated.matched_rule_id is None:
                updated.matched_rule_id = rule.rule_id
            elif rule.rule_id not in updated.matched_rule_id:
                updated.matched_rule_id = f"{updated.matched_rule_id}+{rule.rule_id}"

    return updated
