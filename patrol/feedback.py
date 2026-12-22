"""Maintainer feedback ingestion, metrics, rule proposals, replay, and approval/rollback (Section 4 & 5)."""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from patrol.cache import PatrolCache
from patrol.config import PatrolConfig
from patrol.llm import OpenAICompatibleLLMClient
from patrol.pipeline import classify_snapshot
from patrol.rules import detect_rule_conflicts, load_ruleset, save_ruleset
from patrol.schemas import (
    Feedback,
    LabeledSample,
    PatrolStatus,
    Prediction,
    ReplayComparison,
    RuleDefinition,
    RuleDiff,
    RuleProposal,
    RuleSet,
    ensure_utc,
    iso_utc,
)


@dataclass(frozen=True)
class FeedbackMetrics:
    """Usage metrics defined in Section 4 (unanswered is unknown, never confirm)."""

    shown_priority_count: int
    valid_feedback_count: int
    confirm_count: int
    correct_count: int
    no_response_count: int
    feedback_rate: float | None
    confirmation_rate: float | None


def compute_feedback_metrics(
    feedback_rows: list[Feedback],
    *,
    shown_priority_count: int,
) -> FeedbackMetrics:
    """Compute feedback_rate and confirmation_rate per Section 4.

    - Unanswered rows (`no_response`) are counted as unknown, NEVER as confirm.
    - confirmation_rate denominator is strictly `confirm + correct` (received feedback).
    """
    confirm_count = sum(1 for fb in feedback_rows if fb.action == "confirm")
    correct_count = sum(1 for fb in feedback_rows if fb.action == "correct")
    valid_feedback_count = confirm_count + correct_count
    no_response_count = max(0, shown_priority_count - valid_feedback_count)

    feedback_rate = (
        valid_feedback_count / shown_priority_count
        if shown_priority_count > 0
        else None
    )
    confirmation_rate = (
        confirm_count / valid_feedback_count
        if valid_feedback_count > 0
        else None
    )
    return FeedbackMetrics(
        shown_priority_count=shown_priority_count,
        valid_feedback_count=valid_feedback_count,
        confirm_count=confirm_count,
        correct_count=correct_count,
        no_response_count=no_response_count,
        feedback_rate=feedback_rate,
        confirmation_rate=confirmation_rate,
    )


def _parse_optional_bool(raw: str) -> bool | None:
    cleaned = raw.strip().lower()
    if cleaned in ("", "null", "none", "n/a"):
        return None
    if cleaned in ("true", "yes", "1"):
        return True
    if cleaned in ("false", "no", "0"):
        return False
    raise ValueError(f"Invalid boolean value in feedback CSV: {raw!r}")


def load_feedback_csv(path: Path) -> list[Feedback]:
    """Load feedback rows from feedback.csv; blank action maps to no_response."""
    records: list[Feedback] = []
    now_utc = datetime.now(timezone.utc)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for idx, row in enumerate(reader, start=1):
            action_raw = (row.get("action") or "").strip().lower()
            action: Literal["confirm", "correct", "no_response"]
            if action_raw in ("confirm", "correct"):
                action = action_raw  # type: ignore[assignment]
            else:
                action = "no_response"

            orig_status = PatrolStatus((row.get("original_status") or "ABSTAIN").strip().upper())
            orig_gfi = _parse_optional_bool(row.get("original_good_first_issue") or "")
            corr_status_raw = (row.get("corrected_status") or "").strip().upper()
            corr_status = PatrolStatus(corr_status_raw) if corr_status_raw else None
            corr_gfi = _parse_optional_bool(row.get("corrected_good_first_issue") or "")

            # Per Section 4: when only correcting good_first_issue, keep original_status.
            if action == "correct" and corr_status is None and corr_gfi is not None:
                corr_status = orig_status

            src_raw = (row.get("feedback_source") or "real").strip().lower()
            source: Literal["real", "simulated"] = (
                "simulated" if src_raw == "simulated" else "real"
            )
            records.append(
                Feedback(
                    feedback_id=f"fb-{idx}",
                    report_id=(row.get("report_id") or "").strip() or "unknown",
                    snapshot_id=(row.get("snapshot_id") or "").strip(),
                    snapshot_digest=(row.get("snapshot_digest") or "").strip(),
                    issue_number=int((row.get("issue_number") or "0").strip()),
                    original_status=orig_status,
                    original_good_first_issue=orig_gfi,
                    action=action,
                    corrected_status=corr_status,
                    corrected_good_first_issue=corr_gfi,
                    reason=(row.get("feedback_reason") or "").strip(),
                    timestamp=now_utc,
                    source=source,
                )
            )
    return records


def create_rule_proposal(
    *,
    base_ruleset: RuleSet,
    candidate_rule: RuleDefinition,
    source_feedback: list[Feedback],
    new_version: str,
    scope: str,
    proposal_id: str | None = None,
) -> tuple[RuleProposal, RuleSet]:
    """Create a validated, conflict-checked pending RuleProposal and local candidate RuleSet.

    Enforces Section 5 guarantees:
    - Candidate rule is strictly validated by Pydantic (no arbitrary code/network/write).
    - Checked for conflicts against the full ruleset.
    - Candidate ruleset starts with approval_status='pending' and NEVER mutates the active ruleset.
    - Tracks real vs simulated feedback source so simulated feedback cannot enter formal Group C.
    """
    if not source_feedback:
        raise ValueError("Rule proposal requires at least one source feedback record")

    source_types = {fb.source for fb in source_feedback}
    source_type: Literal["real", "simulated"] = (
        "simulated" if "simulated" in source_types else "real"
    )

    candidate_pending = candidate_rule.model_copy(update={"approval": "pending"})

    existing_rule: RuleDefinition | None = None
    updated_rules: list[RuleDefinition] = []
    for existing in base_ruleset.rules:
        if existing.rule_id == candidate_pending.rule_id:
            existing_rule = existing
            updated_rules.append(candidate_pending)
        else:
            updated_rules.append(existing)
    if existing_rule is None:
        updated_rules.append(candidate_pending)

    conflicts = detect_rule_conflicts(updated_rules)
    if conflicts:
        raise ValueError("Candidate rule conflicts with existing rules: " + "; ".join(conflicts))

    diff = RuleDiff(
        rule_id=candidate_pending.rule_id,
        change_type="modified" if existing_rule is not None else "added",
        when_before=existing_rule.when if existing_rule is not None else None,
        when_after=candidate_pending.when,
        then_before=(
            existing_rule.then.model_dump(mode="json") if existing_rule is not None else None
        ),
        then_after=candidate_pending.then.model_dump(mode="json"),
    )

    candidate_ruleset = RuleSet(
        ruleset_id=base_ruleset.ruleset_id,
        version=new_version,
        approval_status="pending",
        source_type="simulated_feedback" if source_type == "simulated" else "real_feedback",
        previous_version=base_ruleset.version,
        rules=updated_rules,
    )

    resolved_id = (
        proposal_id
        or f"prop-{candidate_pending.rule_id}-v{candidate_pending.version}"
    )
    proposal = RuleProposal(
        proposal_id=resolved_id,
        source_feedback_ids=[fb.feedback_id for fb in source_feedback],
        source_type=source_type,
        old_version=base_ruleset.version,
        new_version=new_version,
        scope=scope,
        rule_diff=diff,
        candidate_rule=candidate_pending,
        replay_summary=None,
        approval_status="pending",
        approver=None,
        approved_at=None,
    )
    return proposal, candidate_ruleset


def replay_rule_proposal(
    *,
    proposal: RuleProposal,
    active_ruleset: RuleSet,
    candidate_ruleset: RuleSet,
    samples: list[LabeledSample],
    config: PatrolConfig,
    cache: PatrolCache,
    use_llm: bool = False,
    llm_client: OpenAICompatibleLLMClient | None = None,
    trigger_issue_numbers: list[int] | None = None,
) -> tuple[RuleProposal, list[tuple[LabeledSample, Prediction, Prediction]]]:
    """Replay active vs candidate rulesets on the exact same batch (Section 5 #3).

    Separately tracks triggering error cases so they are never conflated with
    generalization evidence.
    """
    triggers = list(trigger_issue_numbers or [])
    per_sample: list[tuple[LabeledSample, Prediction, Prediction]] = []

    labeled_count = 0
    correct_before = 0
    correct_after = 0
    false_close_before = 0
    false_close_after = 0
    new_false_close: list[int] = []
    fixed_issues: list[int] = []
    regressed_issues: list[int] = []
    gfi_changed: list[int] = []
    abstain_before = 0
    abstain_after = 0

    for sample in samples:
        pred_before = classify_snapshot(
            sample.snapshot,
            ruleset=active_ruleset,
            config=config,
            cache=cache,
            namespace="replay",
            use_llm=use_llm,
            llm_client=llm_client,
        )
        pred_after = classify_snapshot(
            sample.snapshot,
            ruleset=candidate_ruleset,
            config=config,
            cache=cache,
            namespace="replay",
            use_llm=use_llm,
            llm_client=llm_client,
        )
        per_sample.append((sample, pred_before, pred_after))

        if pred_before.status == PatrolStatus.ABSTAIN:
            abstain_before += 1
        if pred_after.status == PatrolStatus.ABSTAIN:
            abstain_after += 1
        if pred_before.good_first_issue != pred_after.good_first_issue:
            gfi_changed.append(sample.snapshot.issue_number)

        if sample.gold is not None and sample.gold.gold_status is not None:
            labeled_count += 1
            gold_status = sample.gold.gold_status
            gold_gfi = sample.gold.gold_good_first_issue

            ok_before = pred_before.status == gold_status
            ok_after = pred_after.status == gold_status
            if ok_before:
                correct_before += 1
            if ok_after:
                correct_after += 1

            # Also track full-decision improvement including good_first_issue on VALID items.
            gfi_ok_before = (
                gold_gfi is None or pred_before.good_first_issue == gold_gfi
            )
            gfi_ok_after = (
                gold_gfi is None or pred_after.good_first_issue == gold_gfi
            )
            full_before = ok_before and gfi_ok_before
            full_after = ok_after and gfi_ok_after
            if (not full_before) and full_after:
                fixed_issues.append(sample.snapshot.issue_number)
            elif full_before and (not full_after):
                regressed_issues.append(sample.snapshot.issue_number)

            fc_before = (
                gold_status != PatrolStatus.LIKELY_FIXED
                and pred_before.status == PatrolStatus.LIKELY_FIXED
            )
            fc_after = (
                gold_status != PatrolStatus.LIKELY_FIXED
                and pred_after.status == PatrolStatus.LIKELY_FIXED
            )
            if fc_before:
                false_close_before += 1
            if fc_after:
                false_close_after += 1
            if (not fc_before) and fc_after:
                new_false_close.append(sample.snapshot.issue_number)

    acc_before = correct_before / labeled_count if labeled_count > 0 else None
    acc_after = correct_after / labeled_count if labeled_count > 0 else None
    acc_delta = (
        (acc_after - acc_before)
        if acc_before is not None and acc_after is not None
        else None
    )

    summary = ReplayComparison(
        sample_count=len(samples),
        trigger_issue_numbers=triggers,
        accuracy_before=acc_before,
        accuracy_after=acc_after,
        accuracy_delta=acc_delta,
        false_close_before=false_close_before,
        false_close_after=false_close_after,
        new_false_close_issues=new_false_close,
        fixed_issue_numbers=fixed_issues,
        regressed_issue_numbers=regressed_issues,
        gfi_changed_issues=gfi_changed,
        abstain_before=abstain_before,
        abstain_after=abstain_after,
    )
    updated_proposal = proposal.model_copy(update={"replay_summary": summary})
    return updated_proposal, per_sample


class RuleRegistry:
    """Manages active ruleset version, candidate proposals, approval, and rollback."""

    def __init__(self, state_dir: Path, initial_active_path: Path) -> None:
        self._state_dir = state_dir
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._active_pointer = self._state_dir / "active_state.json"
        self._versions_dir = self._state_dir / "versions"
        self._versions_dir.mkdir(parents=True, exist_ok=True)

        if not self._active_pointer.exists():
            initial = load_ruleset(initial_active_path, allow_unapproved=False)
            saved_initial = self._versions_dir / f"{initial.version}.yaml"
            save_ruleset(initial, saved_initial)
            self._write_pointer(
                active_version=initial.version,
                previous_version=None,
                history=[initial.version],
            )

    def _write_pointer(
        self,
        *,
        active_version: str,
        previous_version: str | None,
        history: list[str],
    ) -> None:
        payload = {
            "active_version": active_version,
            "previous_version": previous_version,
            "history": history,
        }
        self._active_pointer.write_text(
            json.dumps(payload, indent=2), encoding="utf-8"
        )

    def _read_pointer(self) -> dict[str, object]:
        return json.loads(self._active_pointer.read_text(encoding="utf-8"))  # type: ignore[no-any-return]

    def get_active_ruleset(self) -> RuleSet:
        """Load the currently approved active ruleset."""
        ptr = self._read_pointer()
        active_ver = str(ptr["active_version"])
        return load_ruleset(self._versions_dir / f"{active_ver}.yaml", allow_unapproved=False)

    def save_candidate(self, candidate_ruleset: RuleSet) -> Path:
        """Persist a pending candidate ruleset locally without activating it."""
        if candidate_ruleset.approval_status != "pending":
            raise ValueError("Candidate ruleset must start with approval_status='pending'")
        path = self._versions_dir / f"{candidate_ruleset.version}.pending.yaml"
        save_ruleset(candidate_ruleset, path)
        return path

    def approve_proposal(
        self,
        *,
        proposal: RuleProposal,
        candidate_ruleset: RuleSet,
        expected_content_hash: str,
        approver: str,
        approved_at: datetime | None = None,
    ) -> tuple[RuleProposal, RuleSet]:
        """Approve a specific reviewed rule version, preserving previous version for rollback.

        If the candidate rule content changed after review (content_hash mismatch),
        approval is rejected and re-replay/re-review is required (Section 5 #4).
        """
        current_hash = hashlib.sha256(
            json.dumps(
                proposal.candidate_rule.model_dump(mode="json"),
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()[:16]
        if current_hash != expected_content_hash or proposal.content_hash != expected_content_hash:
            raise ValueError(
                "Rule content changed since review; approval rejected. "
                "Re-replay and re-review the modified version before approving."
            )
        if proposal.replay_summary is None:
            raise ValueError("Cannot approve a proposal before same-batch replay has run.")

        ts = ensure_utc(approved_at or datetime.now(timezone.utc))
        approved_rules = [
            r.model_copy(update={"approval": "approved"})
            if r.rule_id == proposal.candidate_rule.rule_id
            else r
            for r in candidate_ruleset.rules
        ]
        approved_ruleset = candidate_ruleset.model_copy(
            update={
                "approval_status": "approved",
                "rules": approved_rules,
            }
        )
        # Validate conflicts one more time before activation.
        conflicts = detect_rule_conflicts(approved_ruleset.rules)
        if conflicts:
            raise ValueError("Cannot activate conflicting ruleset: " + "; ".join(conflicts))

        ptr = self._read_pointer()
        old_active = str(ptr["active_version"])
        history = [str(v) for v in ptr.get("history", [])]  # type: ignore[attr-defined]
        history.append(approved_ruleset.version)

        save_ruleset(approved_ruleset, self._versions_dir / f"{approved_ruleset.version}.yaml")
        self._write_pointer(
            active_version=approved_ruleset.version,
            previous_version=old_active,
            history=history,
        )

        approved_proposal = proposal.model_copy(
            update={
                "approval_status": "approved",
                "approver": approver,
                "approved_at": ts,
                "candidate_rule": proposal.candidate_rule.model_copy(
                    update={"approval": "approved"}
                ),
            }
        )
        return approved_proposal, approved_ruleset

    def rollback(self) -> RuleSet:
        """Roll back to the immediately preceding approved ruleset version."""
        ptr = self._read_pointer()
        prev = ptr.get("previous_version")
        if not prev or not isinstance(prev, str):
            raise ValueError("No previous approved ruleset version available for rollback.")
        current_active = str(ptr["active_version"])
        history = [str(v) for v in ptr.get("history", [])]  # type: ignore[attr-defined]
        history.append(f"rollback->{prev}")
        self._write_pointer(
            active_version=prev,
            previous_version=current_active,
            history=history,
        )
        return self.get_active_ruleset()


def render_simulated_feedback_report(
    *,
    proposal: RuleProposal,
    feedback_record: Feedback,
    active_before_approval: str,
    active_after_approval: str,
    active_after_rollback: str,
    per_sample: list[tuple[LabeledSample, Prediction, Prediction]],
    output_path: Path,
) -> None:
    """Write a transparent Markdown report for the Demo simulated correction loop."""
    summary = proposal.replay_summary
    assert summary is not None

    trigger_set = set(summary.trigger_issue_numbers)
    trigger_rows = [row for row in per_sample if row[0].snapshot.issue_number in trigger_set]
    other_rows = [row for row in per_sample if row[0].snapshot.issue_number not in trigger_set]

    def _fmt_pct(val: float | None) -> str:
        return f"{val * 100:.1f}%" if val is not None else "N/A"

    lines = [
        "# Simulated Feedback & Rule Governance Demo Report",
        "",
        "> **IMPORTANT — SIMULATED FEEDBACK ONLY (NOT FORMAL GROUP C):**",
        "> This demonstration uses an explicitly labeled **simulated feedback** fixture (`source=\"simulated\"`) to prove the correction -> candidate rule -> pre-approval non-activation -> same-batch replay -> approval -> rollback workflow.",
        "> Per Frozen Spec v1.2 Section 1 & Section 6, simulated feedback is **strictly excluded** from formal Group C evaluation.",
        "",
        "## 1. Simulated Correction Input",
        "",
        f"- **Feedback ID:** `{feedback_record.feedback_id}` (`source={feedback_record.source}`)",
        f"- **Trigger Issue:** `#{feedback_record.issue_number}` (`{feedback_record.snapshot_id}`)",
        f"- **Original Prediction:** `status={feedback_record.original_status.value}`, `good_first_issue={feedback_record.original_good_first_issue}`",
        f"- **Simulated Correction:** `status={(feedback_record.corrected_status or feedback_record.original_status).value}`, `good_first_issue={feedback_record.corrected_good_first_issue}`",
        f"- **Reason:** {feedback_record.reason}",
        "",
        "## 2. Candidate Rule Proposal & Diff",
        "",
        f"- **Proposal ID:** `{proposal.proposal_id}` (`source_type={proposal.source_type}`)",
        f"- **Version Change:** `{proposal.old_version}` -> `{proposal.new_version}` (`content_hash={proposal.content_hash}`)",
        f"- **Rule ID:** `{proposal.rule_diff.rule_id}` (`{proposal.rule_diff.change_type}`)",
        f"- **Scope:** {proposal.scope}",
        f"- **Conditions (`when`) After:** `{proposal.rule_diff.when_after}`",
        f"- **Actions (`then`) After:** `{proposal.rule_diff.then_after}`",
        "",
        "## 3. Approval & Rollback Lifecycle Verification",
        "",
        "| Stage | Active Ruleset Version | Verified Behavior |",
        "| --- | --- | --- |",
        f"| Before Approval (Proposal `pending`) | `{active_before_approval}` | Candidate rule does NOT take effect before maintainer approval. |",
        f"| After Approval (`{proposal.approver}`, `{iso_utc(proposal.approved_at) if proposal.approved_at else 'N/A'}`) | `{active_after_approval}` | Only exact reviewed `content_hash={proposal.content_hash}` activated. |",
        f"| After Rollback | `{active_after_rollback}` | Previous version preserved and cleanly restored. |",
        "",
        "## 4. Same-Batch Replay Comparison",
        "",
        "| Metric | Active (`old`) | Candidate (`new`) | Delta / Details |",
        "| --- | --- | --- | --- |",
        f"| Batch Size | {summary.sample_count} | {summary.sample_count} | Trigger issue(s): {summary.trigger_issue_numbers} |",
        f"| Status Accuracy (Labeled) | {_fmt_pct(summary.accuracy_before)} | {_fmt_pct(summary.accuracy_after)} | {_fmt_pct(summary.accuracy_delta)} |",
        f"| False-Close (`LIKELY_FIXED` FP) Count | {summary.false_close_before} | {summary.false_close_after} | New false closes: {summary.new_false_close_issues} |",
        f"| `ABSTAIN` Count | {summary.abstain_before} | {summary.abstain_after} | Delta: {summary.abstain_after - summary.abstain_before:+d} |",
        f"| Fixed Issues | — | — | {summary.fixed_issue_numbers} |",
        f"| Regressed Issues | — | — | {summary.regressed_issue_numbers} |",
        f"| `good_first_issue` Changed Issues | — | — | {summary.gfi_changed_issues} |",
        "",
        "### Triggering Error Case (Shown Separately — Not Generalization Evidence)",
        "",
        "| Issue | Gold | Before (`old`) | After (`new`) |",
        "| --- | --- | --- | --- |",
    ]

    for sample, p_old, p_new in trigger_rows:
        g_str = (
            f"`{sample.gold.gold_status.value}` / gfi=`{sample.gold.gold_good_first_issue}`"
            if sample.gold and sample.gold.gold_status
            else "unlabeled"
        )
        lines.append(
            f"| #{sample.snapshot.issue_number} | {g_str} | "
            f"`{p_old.status.value}` / gfi=`{p_old.good_first_issue}` | "
            f"`{p_new.status.value}` / gfi=`{p_new.good_first_issue}` |"
        )

    lines.extend(
        [
            "",
            "### Non-Trigger Replay Samples",
            "",
            "| Issue | Gold | Before (`old`) | After (`new`) |",
            "| --- | --- | --- | --- |",
        ]
    )
    for sample, p_old, p_new in other_rows:
        g_str = (
            f"`{sample.gold.gold_status.value}` / gfi=`{sample.gold.gold_good_first_issue}`"
            if sample.gold and sample.gold.gold_status
            else "unlabeled"
        )
        lines.append(
            f"| #{sample.snapshot.issue_number} | {g_str} | "
            f"`{p_old.status.value}` / gfi=`{p_old.good_first_issue}` | "
            f"`{p_new.status.value}` / gfi=`{p_new.good_first_issue}` |"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
