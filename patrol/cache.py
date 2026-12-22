"""Deterministic file-based cache separating online runs, replay runs, and LLM replays."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Literal

from patrol.config import PROMPT_VERSION, SCHEMA_VERSION, PatrolConfig
from patrol.schemas import LLMDecisionPayload, Prediction, RuleSet, Snapshot

CacheNamespace = Literal["online", "replay"]


def _safe_filename_segment(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", raw)


def build_prediction_cache_key(
    *,
    snapshot: Snapshot,
    ruleset: RuleSet,
    config: PatrolConfig,
    use_llm: bool,
) -> str:
    """Compute a secret-free cache key covering every field mandated by Section 8.

    Covers:
    - repo, issue_number
    - cutoff-visible content_digest (comments, body, labels, assignees, PRs; excludes runtime clock)
    - linked PR states digest explicitly
    - ruleset version & content hash
    - model provider (host only, never API key), model name, model params
    - prompt_version and schema_version
    """
    payload = {
        "repo": snapshot.repo.lower(),
        "issue_number": snapshot.issue_number,
        "content_digest": snapshot.content_digest,
        # Frozen JSONL can carry a digest from before roles were included.
        "comment_roles": [(c.comment_id, c.author_association) for c in snapshot.comments],
        "reopened": [e.created_at.isoformat() for e in snapshot.timeline_events if e.event == "reopened"],
        "visible_evidence": sorted(snapshot.allowed_evidence_ids()),
        "complete": snapshot.completeness.is_complete,
        "linked_prs_digest": snapshot.linked_prs_digest(),
        "rule_version": f"{ruleset.version}:{ruleset.content_hash()}",
        "use_llm": use_llm,
        "model_provider": config.model_provider_id if use_llm else "none",
        "model_name": config.llm_model if use_llm else "none",
        "model_params": config.model_params_dict() if use_llm else {},
        "prompt_version": PROMPT_VERSION if use_llm else "none",
        "schema_version": SCHEMA_VERSION,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class PatrolCache:
    """Local JSON cache with strict online vs replay isolation.

    Invariants (Section 8):
    1. Online cache (`online/`) and replay cache (`replay/<snapshot_id>/`) never mix.
    2. Failed predictions (e.g., LLM failure / validation failure) are NEVER cached.
    3. Secret keys are never stored in cache keys or cached files.
    4. Full LLM request replay cache (`llm_replay/`) enables consistent LLM
       responses when rule versions change while the exact LLM request is unchanged.
    """

    def __init__(self, root_dir: Path) -> None:
        self._root_dir = root_dir

    def _prediction_path(
        self,
        namespace: CacheNamespace,
        snapshot: Snapshot,
        cache_key: str,
    ) -> Path:
        if namespace == "online":
            return self._root_dir / "online" / f"{cache_key}.json"
        safe_snap = _safe_filename_segment(snapshot.snapshot_id)
        return self._root_dir / "replay" / safe_snap / f"{cache_key}.json"

    def _llm_replay_path(self, namespace: CacheNamespace, request_hash: str) -> Path:
        return self._root_dir / "llm_replay" / namespace / f"{request_hash}.json"

    def get_prediction(
        self,
        namespace: CacheNamespace,
        snapshot: Snapshot,
        cache_key: str,
    ) -> Prediction | None:
        """Retrieve a cached valid prediction, marking from_cache=True."""
        path = self._prediction_path(namespace, snapshot, cache_key)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            prediction = Prediction.model_validate(data)
        except Exception:
            return None
        # Never return a failed conclusion from cache.
        if prediction.failure_reason is not None:
            return None
        return prediction.model_copy(
            update={
                "from_cache": True,
                "llm_attempts": 0,
                "first_try_valid": None,
                "retry_valid": None,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
        )

    def put_prediction(
        self,
        namespace: CacheNamespace,
        snapshot: Snapshot,
        cache_key: str,
        prediction: Prediction,
    ) -> None:
        """Store a valid prediction. Refuses to persist failed results."""
        if prediction.failure_reason is not None:
            return
        path = self._prediction_path(namespace, snapshot, cache_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            prediction.model_dump_json(indent=2),
            encoding="utf-8",
        )

    def get_llm_response(
        self,
        namespace: CacheNamespace,
        request_hash: str,
        allowed_evidence_ids: set[str],
    ) -> LLMDecisionPayload | None:
        """Replay a previously validated LLM JSON payload for an identical request."""
        path = self._llm_replay_path(namespace, request_hash)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return LLMDecisionPayload.model_validate(
                data,
                context={"allowed_evidence_ids": allowed_evidence_ids},
            )
        except Exception:
            return None

    def put_llm_response(
        self,
        namespace: CacheNamespace,
        request_hash: str,
        payload: LLMDecisionPayload,
    ) -> None:
        """Persist a validated LLM response for deterministic replay."""
        path = self._llm_replay_path(namespace, request_hash)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            payload.model_dump_json(indent=2),
            encoding="utf-8",
        )
