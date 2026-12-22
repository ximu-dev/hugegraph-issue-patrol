"""Deterministic feature extraction over cutoff-visible Snapshot evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from patrol.schemas import CommentRecord, EvidenceKind, PRStateCategory, Snapshot

_WORKAROUND_RE = re.compile(
    r"\b(?:workaround|work around|temporary fix|temp fix|bypass(?:ed)?|"
    r"as a workaround|for now i just)\b|"
    r"(?:临时办法|临时解决|临时方案|绕过办法|暂时绕过|临时规避)",
    re.IGNORECASE,
)

_NEGATED_FIXED_RE = re.compile(
    r"\b(?:not fixed|not resolved|still not fixed|still fails?|still failing|"
    r"still broken|still reproduc\w*|still happen\w*|still occur\w*|"
    r"still exist\w*|still an issue|can still reproduce|didn'?t fix|doesn'?t fix)\b|"
    r"(?:依然|仍然?|还是|依旧|还)(?:能|可以|会|可)?(?:复现|存在|报错|出现|有问题)|"
    r"没有解决|未解决|未修复|没修好|未能解决|没有修复|再次复现|依然不行|还是不行",
    re.IGNORECASE,
)

_CONFIRMED_RESOLVED_RE = re.compile(
    r"\b(?:issue is (?:fixed|resolved|solved)|problem is (?:fixed|resolved|solved)|"
    r"this (?:is|was) (?:fixed|resolved|solved)|fixed for me|resolved for me|"
    r"works now|working now|resolved now|can be closed|please close|"
    r"i(?:'ve| have)? resolved|solved this issue)\b|"
    r"(?:问题已解决|已经解决|已解决|已修复|已经修复|可以关闭|问题解决了|已经好了)",
    re.IGNORECASE,
)

_INFO_REQUEST_RE = re.compile(
    r"\b(?:please (?:provide|share|attach|supply|give|upload)|"
    r"could you (?:provide|share|attach|give|paste)|"
    r"can you (?:provide|share|attach|give|paste)|"
    r"need more info(?:rmation)?|missing (?:version|logs?|repro|steps)|"
    r"reproduction steps?|steps to reproduce|minimal repro|"
    r"(?:which|what) version|full (?:log|stack ?trace|error))\b|"
    r"(?:请提供|麻烦提供|需要提供|请补充|复现步骤|版本信息|详细日志|完整日志|报错日志|堆栈信息)",
    re.IGNORECASE,
)

_UMBRELLA_TITLE_RE = re.compile(
    r"\b(?:umbrella|tracker|roadmap|epic|sub-?tasks?|checklist)\b|"
    r"(?:汇总|总览|子任务列表)",
    re.IGNORECASE,
)

_TASK_CHECKBOX_RE = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+", re.MULTILINE)

_BOT_STALE_CLOSE_RE = re.compile(
    r"\b(?:stale|inactive|no recent activity|automatically closed|will be closed)\b",
    re.IGNORECASE,
)


# Match a released version tied to a definite fix, not just any number in the thread.
_VERSION = r"(?<![a-z0-9./])v?\d+(?:\.\d+){1,3}(?![a-z0-9-]|\.\w)"
_VERSIONED_FIX = re.compile(
    rf"{_VERSION}\s*(?:版本\s*)?(?:已(?:经)?|现已)\s*(?:修复|解决)"
    rf"|(?:已(?:经)?|现已)\s*(?:在|于)\s*{_VERSION}\s*(?:版本)?(?:中)?\s*(?:修复|解决)"
    rf"|\b(?:fixed|resolved)\s+(?:in|since)\s+(?:version\s+)?{_VERSION}"
    rf"|{_VERSION}\s+(?:has\s+)?(?:fixed|resolved)\s+(?:it|this|the (?:issue|bug|problem))\b",
    re.IGNORECASE,
)
_UNCERTAIN_FIX = re.compile(
    r"[?？]|可能|似乎|貌似|应该|预计|将会|是否|据说|如果|尚未|不确定|其他问题|另一个|临时|暂时|未完全|还没|好像|看起来|有望|计划|部分修复|其他故障|别的问题|并非|据称"
    r"|\b(?:maybe|might|may|seems?|probably|should|hope|if|will|not|another|unrelated|planned|possibly|appears?|partially|tentative)\b",
    re.IGNORECASE,
)
_PROJECT_REF = re.compile(
    r"(?<![a-z0-9_/])https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/([1-9]\d*)(?![a-z0-9_/-]|\.\w)"
    r"|(?<![a-z0-9_/#])#([1-9]\d*)(?![a-z0-9_])", re.IGNORECASE,
)
_PROJECT_ROLES = {"CONTRIBUTOR", "MEMBER", "COLLABORATOR", "OWNER"}


def _has_project_reference(snapshot: Snapshot, text: str) -> bool:
    """Recognize local references and HugeGraph's pre-graduation GitHub URLs offline."""
    repos = {snapshot.repo.lower()}
    if snapshot.repo.lower() == "apache/hugegraph":
        repos.add("apache/incubator-hugegraph")
    blocked = {str(snapshot.issue_number)}
    blocked.update(
        str(p.pr_number) for p in snapshot.linked_prs
        if p.state_category != PRStateCategory.MERGED
    )
    for repo, number, short in _PROJECT_REF.findall(text):
        if (not repo or repo.lower() in repos) and (number or short) not in blocked:
            return True
    return False


def _contributor_fix(snapshot: Snapshot, comments: list[CommentRecord]) -> str | None:
    """Use only a single attributable comment. Never fetch the referenced page."""
    evidence = snapshot.evidence_map()
    for c in reversed(comments):
        if max(c.updated_at, c.created_at) > snapshot.cutoff_time:
            continue
        if _NEGATED_FIXED_RE.search(c.body) or _WORKAROUND_RE.search(c.body):
            return None  # A later contradiction vetoes earlier claims.
        if c.is_bot or c.author_association not in _PROJECT_ROLES or not c.author.strip():
            continue
        if c.author.casefold() == snapshot.author.casefold():
            continue
        item = evidence.get(c.evidence_id)
        if (
            not item or item.kind != EvidenceKind.COMMENT or item.is_bot
            or item.author != c.author or item.visible_at > snapshot.cutoff_time
        ):
            continue
        # Exclude quoted replies and code examples.
        text = "\n".join(line for line in c.body.splitlines() if not line.lstrip().startswith(">"))
        if "```" in text or _UNCERTAIN_FIX.search(text):
            continue
        if not (_VERSIONED_FIX.search(text) and _has_project_reference(snapshot, text)):
            continue
        if any(
            e.event == "reopened" and c.created_at <= e.created_at <= snapshot.cutoff_time
            for e in snapshot.timeline_events
        ):
            return None
        return c.evidence_id
    return None


@dataclass(frozen=True)
class ExtractedFeatures:
    """Pure deterministic features and supporting evidence IDs from a Snapshot."""

    is_incomplete_critical: bool
    has_inactive_label: bool
    has_duplicate_label: bool
    has_good_first_issue_label: bool
    is_parent_umbrella_issue: bool
    has_assignee: bool
    has_merged_pr: bool
    has_merged_closing_pr: bool
    linked_implementation_active: bool
    has_closed_unmerged_pr: bool
    has_post_merge_repro: bool
    reporter_confirmed_resolved: bool
    has_workaround_only: bool
    has_bot_close_only: bool
    maintainer_requested_info: bool
    author_replied_after_info_request: bool

    # Snapshot-scoped evidence pointers for traceability.
    issue_evidence_id: str
    merged_pr_evidence_id: str | None = None
    active_pr_evidence_id: str | None = None
    confirm_comment_evidence_id: str | None = None
    contributor_fix_comment_id: str | None = None
    info_request_comment_evidence_id: str | None = None
    post_merge_repro_comment_evidence_id: str | None = None
    latest_human_comment_evidence_id: str | None = None

    def as_condition_dict(self) -> dict[str, bool]:
        """Return boolean map consumed by declarative rules."""
        return {
            "is_incomplete_critical": self.is_incomplete_critical,
            "has_inactive_label": self.has_inactive_label,
            "has_duplicate_label": self.has_duplicate_label,
            "has_good_first_issue_label": self.has_good_first_issue_label,
            "is_parent_umbrella_issue": self.is_parent_umbrella_issue,
            "has_assignee": self.has_assignee,
            "has_merged_pr": self.has_merged_pr,
            "has_merged_closing_pr": self.has_merged_closing_pr,
            "linked_implementation_active": self.linked_implementation_active,
            "has_closed_unmerged_pr": self.has_closed_unmerged_pr,
            "has_post_merge_repro": self.has_post_merge_repro,
            "reporter_confirmed_resolved": self.reporter_confirmed_resolved,
            "has_contributor_fix": self.contributor_fix_comment_id is not None,
            "has_workaround_only": self.has_workaround_only,
            "has_bot_close_only": self.has_bot_close_only,
            "maintainer_requested_info": self.maintainer_requested_info,
            "author_replied_after_info_request": self.author_replied_after_info_request,
        }

    def resolve_evidence_selectors(self, selectors: list[str]) -> list[str]:
        """Resolve symbolic rule evidence selectors into concrete snapshot evidence IDs."""
        mapping: dict[str, str | None] = {
            "issue": self.issue_evidence_id,
            "merged_pr": self.merged_pr_evidence_id,
            "active_pr": self.active_pr_evidence_id,
            "confirm_comment": self.confirm_comment_evidence_id,
            "contributor_fix_comment": self.contributor_fix_comment_id,
            "info_request_comment": self.info_request_comment_evidence_id,
            "post_merge_repro_comment": self.post_merge_repro_comment_evidence_id,
            "latest_human_comment": self.latest_human_comment_evidence_id,
        }
        resolved: list[str] = []
        seen: set[str] = set()
        for sel in selectors:
            eid = mapping.get(sel)
            if eid and eid not in seen:
                seen.add(eid)
                resolved.append(eid)
        return resolved


def extract_features(snapshot: Snapshot) -> ExtractedFeatures:
    """Compute deterministic features chronologically from cutoff-visible evidence."""
    lower_labels = {lbl.strip().lower() for lbl in snapshot.labels}
    has_inactive_label = bool(
        {"inactive", "stale", "lifecycle/stale", "lifecycle/rotten"} & lower_labels
    )
    has_duplicate_label = "duplicate" in lower_labels
    has_good_first_issue_label = bool(
        {"good first issue", "good-first-issue"} & lower_labels
    )

    checkbox_count = len(_TASK_CHECKBOX_RE.findall(snapshot.body))
    is_parent_umbrella_issue = bool(
        _UMBRELLA_TITLE_RE.search(snapshot.title) or checkbox_count >= 3
    )

    has_assignee = len(snapshot.assignees) > 0

    confirmed_prs = [pr for pr in snapshot.linked_prs if pr.is_confirmed_link]
    merged_prs = [
        pr for pr in confirmed_prs if pr.state_category == PRStateCategory.MERGED
    ]
    merged_closing_prs = [pr for pr in merged_prs if pr.is_closing_reference]
    active_prs = [
        pr
        for pr in confirmed_prs
        if pr.state_category in (PRStateCategory.DRAFT, PRStateCategory.OPEN)
    ]
    closed_unmerged_prs = [
        pr
        for pr in confirmed_prs
        if pr.state_category == PRStateCategory.CLOSED_UNMERGED
    ]
    unknown_state_prs = [
        pr for pr in confirmed_prs if pr.state_category == PRStateCategory.UNKNOWN
    ]

    is_incomplete_critical = (not snapshot.completeness.is_complete) or bool(
        unknown_state_prs
    )

    merged_pr_evidence_id: str | None = None
    latest_merged_at: datetime | None = None
    if merged_closing_prs:
        latest_closing = max(
            merged_closing_prs,
            key=lambda p: p.merged_at or p.updated_at,
        )
        merged_pr_evidence_id = latest_closing.evidence_id
        latest_merged_at = latest_closing.merged_at or latest_closing.updated_at
    elif merged_prs:
        latest_merged = max(
            merged_prs,
            key=lambda p: p.merged_at or p.updated_at,
        )
        merged_pr_evidence_id = latest_merged.evidence_id
        latest_merged_at = latest_merged.merged_at or latest_merged.updated_at

    active_pr_evidence_id: str | None = None
    if active_prs:
        latest_active = max(active_prs, key=lambda p: p.updated_at)
        active_pr_evidence_id = latest_active.evidence_id

    # Sort comments chronologically.
    ordered_comments = sorted(
        snapshot.comments, key=lambda c: (c.created_at, c.comment_id)
    )
    human_comments = [c for c in ordered_comments if not c.is_bot]
    bot_comments = [c for c in ordered_comments if c.is_bot]
    latest_human_comment_evidence_id = (
        human_comments[-1].evidence_id if human_comments else None
    )

    # Check post-merge reproduction reports (human comments strictly after merge).
    has_post_merge_repro = False
    post_merge_repro_comment_evidence_id: str | None = None
    if latest_merged_at is not None:
        for comment in human_comments:
            if comment.created_at > latest_merged_at and _NEGATED_FIXED_RE.search(
                comment.body
            ):
                has_post_merge_repro = True
                post_merge_repro_comment_evidence_id = comment.evidence_id

    # Check reporter resolution confirmation vs workarounds vs later repro.
    reporter_confirmed_resolved = False
    confirm_comment_evidence_id: str | None = None
    confirm_time: datetime | None = None
    has_workaround_only = False

    author_lower = snapshot.author.strip().lower()
    for comment in human_comments:
        is_workaround = bool(_WORKAROUND_RE.search(comment.body))
        is_negated = bool(_NEGATED_FIXED_RE.search(comment.body))
        is_confirm = bool(_CONFIRMED_RESOLVED_RE.search(comment.body))

        if is_workaround and not (is_confirm and not is_negated):
            has_workaround_only = True

        if (
            author_lower
            and comment.author.strip().lower() == author_lower
            and is_confirm
            and not _UNCERTAIN_FIX.search(comment.body)
            and not is_negated
            and not is_workaround
        ):
            reporter_confirmed_resolved = True
            confirm_comment_evidence_id = comment.evidence_id
            confirm_time = comment.created_at
            has_workaround_only = False

    # Any later human comment reporting still reproducible invalidates confirmation.
    if confirm_time is not None:
        for comment in human_comments:
            if comment.created_at > confirm_time and _NEGATED_FIXED_RE.search(
                comment.body
            ):
                reporter_confirmed_resolved = False
                has_post_merge_repro = True
                post_merge_repro_comment_evidence_id = comment.evidence_id

    # Check maintainer / non-author info request and subsequent reporter reply.
    maintainer_requested_info = False
    info_request_comment_evidence_id: str | None = None
    latest_info_request_time: datetime | None = None
    for comment in human_comments:
        if comment.author.strip().lower() != author_lower and _INFO_REQUEST_RE.search(
            comment.body
        ):
            maintainer_requested_info = True
            info_request_comment_evidence_id = comment.evidence_id
            latest_info_request_time = comment.created_at

    author_replied_after_info_request = False
    if latest_info_request_time is not None:
        for comment in human_comments:
            if (
                comment.created_at > latest_info_request_time
                and comment.author.strip().lower() == author_lower
                and len("".join(comment.body.split())) >= 15
            ):
                author_replied_after_info_request = True
                break

    has_bot_close_only = (
        any(_BOT_STALE_CLOSE_RE.search(c.body) for c in bot_comments)
        and not reporter_confirmed_resolved
        and not bool(merged_closing_prs)
    )

    return ExtractedFeatures(
        is_incomplete_critical=is_incomplete_critical,
        has_inactive_label=has_inactive_label,
        has_duplicate_label=has_duplicate_label,
        has_good_first_issue_label=has_good_first_issue_label,
        is_parent_umbrella_issue=is_parent_umbrella_issue,
        has_assignee=has_assignee,
        has_merged_pr=bool(merged_prs),
        has_merged_closing_pr=bool(merged_closing_prs),
        linked_implementation_active=bool(active_prs),
        has_closed_unmerged_pr=bool(closed_unmerged_prs),
        has_post_merge_repro=has_post_merge_repro,
        reporter_confirmed_resolved=reporter_confirmed_resolved,
        has_workaround_only=has_workaround_only,
        has_bot_close_only=has_bot_close_only,
        maintainer_requested_info=maintainer_requested_info,
        author_replied_after_info_request=author_replied_after_info_request,
        issue_evidence_id=f"issue-{snapshot.issue_number}",
        merged_pr_evidence_id=merged_pr_evidence_id,
        active_pr_evidence_id=active_pr_evidence_id,
        confirm_comment_evidence_id=confirm_comment_evidence_id,
        contributor_fix_comment_id=_contributor_fix(snapshot, human_comments),
        info_request_comment_evidence_id=info_request_comment_evidence_id,
        post_merge_repro_comment_evidence_id=post_merge_repro_comment_evidence_id,
        latest_human_comment_evidence_id=latest_human_comment_evidence_id,
    )
