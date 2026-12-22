"""Core Pydantic v2 data schemas matching Frozen Specification v1.2."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator


def ensure_utc(dt: datetime) -> datetime:
    """Normalize any datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_utc(dt: datetime) -> str:
    """Format a UTC datetime consistently with Z suffix."""
    return ensure_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


class PatrolStatus(str, Enum):
    """Action recommendation enum (Section 3.1)."""

    LIKELY_FIXED = "LIKELY_FIXED"
    NEEDS_INFO = "NEEDS_INFO"
    VALID = "VALID"
    ABSTAIN = "ABSTAIN"


VALID_RECOMMENDATION_STATUSES: frozenset[PatrolStatus] = frozenset(
    {
        PatrolStatus.LIKELY_FIXED,
        PatrolStatus.NEEDS_INFO,
        PatrolStatus.VALID,
    }
)


class PRStateCategory(str, Enum):
    """Linked pull request states required by Section 2."""

    DRAFT = "DRAFT"
    OPEN = "OPEN"
    MERGED = "MERGED"
    CLOSED_UNMERGED = "CLOSED_UNMERGED"
    UNKNOWN = "UNKNOWN"


class EvidenceKind(str, Enum):
    """Source kind for traceable snapshot evidence."""

    ISSUE = "issue"
    COMMENT = "comment"
    PR = "pr"
    TIMELINE_EVENT = "timeline_event"


class EvidenceItem(BaseModel):
    """Single verifiable evidence entry scoped to a snapshot."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    kind: EvidenceKind
    source_url: str
    visible_at: datetime
    author: str = ""
    is_bot: bool = False
    excerpt: str = ""

    @field_validator("visible_at")
    @classmethod
    def _normalize_visible_at(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class CommentRecord(BaseModel):
    """Issue comment visible at snapshot cutoff."""

    model_config = ConfigDict(extra="forbid")

    comment_id: int
    evidence_id: str
    author: str
    author_association: str = "NONE"
    is_bot: bool = False
    body: str
    created_at: datetime
    updated_at: datetime
    url: str

    @field_validator("created_at", "updated_at")
    @classmethod
    def _normalize_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class LinkedPRRecord(BaseModel):
    """Confirmed linked pull request visible at snapshot cutoff."""

    model_config = ConfigDict(extra="forbid")

    pr_number: int
    evidence_id: str
    title: str
    body: str = ""
    author: str = ""
    state_category: PRStateCategory
    is_confirmed_link: bool = True
    is_closing_reference: bool = False
    created_at: datetime
    updated_at: datetime
    merged_at: datetime | None = None
    closed_at: datetime | None = None
    url: str

    @field_validator("created_at", "updated_at")
    @classmethod
    def _normalize_required_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("merged_at", "closed_at")
    @classmethod
    def _normalize_optional_ts(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class TimelineEventRecord(BaseModel):
    """Relevant timeline event visible at snapshot cutoff."""

    model_config = ConfigDict(extra="forbid")

    event: str
    actor: str = ""
    is_bot: bool = False
    created_at: datetime
    detail: str = ""

    @field_validator("created_at")
    @classmethod
    def _normalize_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class CompletenessInfo(BaseModel):
    """Tracks fetch or point-in-time reconstruction gaps."""

    model_config = ConfigDict(extra="forbid")

    is_complete: bool = True
    missing_fields: list[str] = Field(default_factory=list)
    failure_reasons: list[str] = Field(default_factory=list)


def compute_linked_prs_digest(linked_prs: list[LinkedPRRecord]) -> str:
    """Compute a deterministic digest solely over linked PR states."""
    canonical = [
        {
            "pr_number": pr.pr_number,
            "state_category": pr.state_category.value,
            "is_confirmed_link": pr.is_confirmed_link,
            "is_closing_reference": pr.is_closing_reference,
            "merged_at": iso_utc(pr.merged_at) if pr.merged_at else None,
            "title": pr.title,
        }
        for pr in sorted(linked_prs, key=lambda item: item.pr_number)
    ]
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_content_digest(
    *,
    repo: str,
    issue_number: int,
    title: str,
    body: str,
    labels: list[str],
    assignees: list[str],
    comments: list[CommentRecord],
    linked_prs: list[LinkedPRRecord],
    completeness: CompletenessInfo,
) -> str:
    """Compute a clock-independent SHA-256 digest of cutoff-visible evidence.

    Runtime clock values (such as patrol run_time or report date) are strictly
    excluded so changing the patrol date alone does not invalidate cached results.
    """
    payload = {
        "repo": repo.lower(),
        "issue_number": issue_number,
        "title": title,
        "body": body,
        "labels": sorted(labels),
        "assignees": sorted(assignees),
        "comments": [
            {
                "comment_id": c.comment_id,
                "author": c.author,
                "author_association": c.author_association,
                "is_bot": c.is_bot,
                "body": c.body,
                "created_at": iso_utc(c.created_at),
                "updated_at": iso_utc(c.updated_at),
            }
            for c in sorted(comments, key=lambda item: (item.created_at, item.comment_id))
        ],
        "linked_prs": [
            {
                "pr_number": pr.pr_number,
                "title": pr.title,
                "state_category": pr.state_category.value,
                "is_confirmed_link": pr.is_confirmed_link,
                "is_closing_reference": pr.is_closing_reference,
                "merged_at": iso_utc(pr.merged_at) if pr.merged_at else None,
            }
            for pr in sorted(linked_prs, key=lambda item: item.pr_number)
        ],
        "completeness": {
            "is_complete": completeness.is_complete,
            "missing_fields": sorted(completeness.missing_fields),
        },
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class Snapshot(BaseModel):
    """Point-in-time issue snapshot (Section 3.3)."""

    model_config = ConfigDict(extra="forbid")

    snapshot_id: str
    repo: str
    issue_number: int
    issue_url: str
    cutoff_time: datetime
    title: str
    body: str
    labels: list[str] = Field(default_factory=list)
    author: str = ""
    created_at: datetime
    updated_at: datetime
    assignees: list[str] = Field(default_factory=list)
    comments: list[CommentRecord] = Field(default_factory=list)
    linked_prs: list[LinkedPRRecord] = Field(default_factory=list)
    timeline_events: list[TimelineEventRecord] = Field(default_factory=list)
    evidence_table: list[EvidenceItem] = Field(default_factory=list)
    completeness: CompletenessInfo = Field(default_factory=CompletenessInfo)
    content_digest: str = ""

    @field_validator("cutoff_time", "created_at", "updated_at")
    @classmethod
    def _normalize_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _ensure_digest(self) -> Snapshot:
        if not self.content_digest:
            self.content_digest = compute_content_digest(
                repo=self.repo,
                issue_number=self.issue_number,
                title=self.title,
                body=self.body,
                labels=self.labels,
                assignees=self.assignees,
                comments=self.comments,
                linked_prs=self.linked_prs,
                completeness=self.completeness,
            )
        return self

    def evidence_map(self) -> dict[str, EvidenceItem]:
        """Return lookup table from evidence_id to EvidenceItem."""
        return {item.evidence_id: item for item in self.evidence_table}

    def allowed_evidence_ids(self) -> set[str]:
        """Return the set of valid evidence_ids in this snapshot."""
        return {item.evidence_id for item in self.evidence_table}

    def linked_prs_digest(self) -> str:
        """Return deterministic digest of linked PR states."""
        return compute_linked_prs_digest(self.linked_prs)


_URL_PATTERN = re.compile(r"https?://", re.IGNORECASE)


class LLMDecisionPayload(BaseModel):
    """Strictly validated JSON schema returned by the LLM (Section 3.2 & 3.3)."""

    model_config = ConfigDict(extra="forbid")

    status: PatrolStatus
    good_first_issue: bool | None
    reason: str
    evidence_ids: list[str]

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            raise ValueError("reason must be a non-empty string")
        return cleaned

    @field_validator("evidence_ids")
    @classmethod
    def _validate_evidence_ids(
        cls, value: list[str], info: ValidationInfo
    ) -> list[str]:
        deduped: list[str] = []
        seen: set[str] = set()
        for raw_id in value:
            eid = raw_id.strip()
            if not eid:
                raise ValueError("evidence_ids must not contain empty strings")
            if _URL_PATTERN.search(eid):
                raise ValueError("evidence_ids must be snapshot evidence IDs, not URLs")
            if eid not in seen:
                seen.add(eid)
                deduped.append(eid)

        if info.context and "allowed_evidence_ids" in info.context:
            allowed: set[str] = info.context["allowed_evidence_ids"]
            unknown = [eid for eid in deduped if eid not in allowed]
            if unknown:
                raise ValueError(
                    f"evidence_ids not present in snapshot evidence table: {unknown}"
                )
        return deduped

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> LLMDecisionPayload:
        if self.status != PatrolStatus.VALID and self.good_first_issue is not None:
            raise ValueError(
                "good_first_issue must be null when status is not VALID"
            )
        if self.status != PatrolStatus.ABSTAIN and len(self.evidence_ids) == 0:
            raise ValueError(
                "Non-ABSTAIN recommendation must cite at least one verifiable evidence_id"
            )
        return self


class Prediction(BaseModel):
    """Classification output record (Section 3.3)."""

    model_config = ConfigDict(extra="forbid")

    snapshot_id: str
    issue_number: int
    status: PatrolStatus
    good_first_issue: bool | None = None
    good_first_issue_reason: str | None = None
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)
    source: Literal["rule", "llm", "guard", "feedback_override"]
    matched_rule_id: str | None = None
    rule_version: str
    model_provider: str | None = None
    model_name: str | None = None
    prompt_version: str | None = None
    schema_version: str
    failure_reason: str | None = None
    from_cache: bool = False
    llm_attempts: int = 0
    first_try_valid: bool | None = None
    retry_valid: bool | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class Gold(BaseModel):
    """Independent human ground-truth record (Section 3.3).

    Must NEVER be passed into rules or LLM prompts.
    """

    model_config = ConfigDict(extra="forbid")

    snapshot_id: str
    issue_number: int
    gold_status: PatrolStatus | None = None
    gold_good_first_issue: bool | None = None
    annotation_reason: str = ""
    disputed: bool = False
    review_status: Literal[
        "unannotated",
        "draft",
        "reviewed",
        "spot_checked",
        "dispute_resolved",
        "excluded",
    ] = "unannotated"
    duplicate_group: str = ""
    split: Literal["demo", "dev", "val", "holdout", "unassigned"] = "demo"
    exclude_reason: str | None = None


class LabeledSample(BaseModel):
    """Offline evaluation dataset entry pairing a snapshot with independent Gold."""

    model_config = ConfigDict(extra="forbid")

    snapshot: Snapshot
    gold: Gold | None = None


class Feedback(BaseModel):
    """Maintainer confirmation or correction record (Section 3.3 & 4)."""

    model_config = ConfigDict(extra="forbid")

    feedback_id: str
    report_id: str
    snapshot_id: str
    snapshot_digest: str
    issue_number: int
    original_status: PatrolStatus
    original_good_first_issue: bool | None = None
    action: Literal["confirm", "correct", "no_response"]
    corrected_status: PatrolStatus | None = None
    corrected_good_first_issue: bool | None = None
    reason: str = ""
    timestamp: datetime
    source: Literal["real", "simulated"]

    @field_validator("timestamp")
    @classmethod
    def _normalize_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _validate_correction(self) -> Feedback:
        if self.action == "correct":
            if (
                self.corrected_status is None
                and self.corrected_good_first_issue is None
            ):
                raise ValueError(
                    "Correction feedback must specify corrected_status or corrected_good_first_issue"
                )
        return self


ALLOWED_CONDITION_KEYS: frozenset[str] = frozenset(
    {
        "status",
        "has_inactive_label",
        "has_duplicate_label",
        "has_good_first_issue_label",
        "is_parent_umbrella_issue",
        "has_assignee",
        "has_merged_pr",
        "has_merged_closing_pr",
        "linked_implementation_active",
        "has_closed_unmerged_pr",
        "has_post_merge_repro",
        "reporter_confirmed_resolved",
        "has_contributor_fix",
        "has_workaround_only",
        "has_bot_close_only",
        "maintainer_requested_info",
        "author_replied_after_info_request",
        "is_incomplete_critical",
    }
)

ALLOWED_EVIDENCE_SELECTORS: frozenset[str] = frozenset(
    {
        "issue",
        "merged_pr",
        "active_pr",
        "confirm_comment",
        "contributor_fix_comment",
        "info_request_comment",
        "post_merge_repro_comment",
        "latest_human_comment",
    }
)


class RuleAction(BaseModel):
    """Constrained rule action: only explicit classification fields are allowed."""

    model_config = ConfigDict(extra="forbid")

    status: PatrolStatus | None = None
    good_first_issue: bool | None = None
    set_good_first_issue: bool = False
    good_first_issue_reason: str | None = None
    reason: str | None = None
    evidence_selectors: list[str] = Field(default_factory=list)

    @field_validator("evidence_selectors")
    @classmethod
    def _validate_selectors(cls, value: list[str]) -> list[str]:
        invalid = [s for s in value if s not in ALLOWED_EVIDENCE_SELECTORS]
        if invalid:
            raise ValueError(f"Unsupported evidence_selectors: {invalid}")
        return value

    @model_validator(mode="after")
    def _mark_gfi_presence(self) -> RuleAction:
        if self.good_first_issue is not None:
            self.set_good_first_issue = True
        if self.status is None and not self.set_good_first_issue:
            raise ValueError(
                "Rule action must set at least status or good_first_issue"
            )
        return self


class RuleDefinition(BaseModel):
    """Constrained declarative rule (Section 5).

    Supports both pre-LLM classification rules and post-classification
    refinement rules (e.g. newcomer_active_work). Arbitrary code or external
    actions are forbidden by extra='forbid' and strict key allowlists.
    """

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    version: int = 1
    stage: Literal["classify", "post_filter"] = "classify"
    description: str = ""
    when: dict[str, bool | str]
    then: RuleAction
    approval: Literal["approved", "pending", "rejected", "rolled_back"] = "approved"

    @field_validator("when")
    @classmethod
    def _validate_when(cls, value: dict[str, bool | str]) -> dict[str, bool | str]:
        if not value:
            raise ValueError("Rule 'when' conditions cannot be empty")
        unknown = [k for k in value if k not in ALLOWED_CONDITION_KEYS]
        if unknown:
            raise ValueError(f"Unsupported rule condition keys: {unknown}")
        if "status" in value:
            status_val = value["status"]
            if not isinstance(status_val, str) or status_val not in {
                s.value for s in PatrolStatus
            }:
                raise ValueError(f"Invalid status condition value: {status_val!r}")
        for key, cond_val in value.items():
            if key != "status" and not isinstance(cond_val, bool):
                raise ValueError(
                    f"Condition {key!r} must be boolean, got {type(cond_val).__name__}"
                )
        return value

    @model_validator(mode="after")
    def _validate_stage_consistency(self) -> RuleDefinition:
        if "status" in self.when and self.stage != "post_filter":
            self.stage = "post_filter"
        if self.stage == "classify" and self.then.status is None:
            raise ValueError("Classify-stage rule must specify then.status")
        return self


class RuleSet(BaseModel):
    """Versioned collection of constrained declarative rules."""

    model_config = ConfigDict(extra="forbid")

    ruleset_id: str
    version: str
    approval_status: Literal["approved", "pending", "rejected", "rolled_back"] = "approved"
    source_type: Literal["baseline", "real_feedback", "simulated_feedback"] = "baseline"
    previous_version: str | None = None
    rules: list[RuleDefinition]

    def content_hash(self) -> str:
        """Compute deterministic hash of the rule definitions."""
        payload = [rule.model_dump(mode="json") for rule in self.rules]
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]


class RuleDiff(BaseModel):
    """Structured condition/action diff between an old rule and a candidate rule."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    change_type: Literal["added", "modified"]
    when_before: dict[str, bool | str] | None = None
    when_after: dict[str, bool | str]
    then_before: dict[str, object] | None = None
    then_after: dict[str, object]


class ReplayComparison(BaseModel):
    """Summary comparing active ruleset vs candidate ruleset on the same batch."""

    model_config = ConfigDict(extra="forbid")

    sample_count: int
    trigger_issue_numbers: list[int] = Field(default_factory=list)
    accuracy_before: float | None = None
    accuracy_after: float | None = None
    accuracy_delta: float | None = None
    false_close_before: int = 0
    false_close_after: int = 0
    new_false_close_issues: list[int] = Field(default_factory=list)
    fixed_issue_numbers: list[int] = Field(default_factory=list)
    regressed_issue_numbers: list[int] = Field(default_factory=list)
    gfi_changed_issues: list[int] = Field(default_factory=list)
    abstain_before: int = 0
    abstain_after: int = 0


class RuleProposal(BaseModel):
    """Candidate rule change awaiting human review & approval (Section 3.3 & 5)."""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    source_feedback_ids: list[str]
    source_type: Literal["real", "simulated"]
    old_version: str
    new_version: str
    scope: str
    rule_diff: RuleDiff
    candidate_rule: RuleDefinition
    replay_summary: ReplayComparison | None = None
    approval_status: Literal["pending", "approved", "rejected", "rolled_back"] = "pending"
    approver: str | None = None
    approved_at: datetime | None = None
    content_hash: str = ""

    @model_validator(mode="after")
    def _ensure_content_hash(self) -> RuleProposal:
        if not self.content_hash:
            raw = json.dumps(
                self.candidate_rule.model_dump(mode="json"),
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
            self.content_hash = hashlib.sha256(raw).hexdigest()[:16]
        return self
