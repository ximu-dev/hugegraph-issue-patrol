"""Tests enforcing strict read-only GitHub boundary and Demo doc-repo prohibition (Section 8)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from patrol.github_client import GitHubReadOnlyClient, ReadOnlyViolationError


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_github_client_forbids_all_write_methods(method: str) -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={}))
    with GitHubReadOnlyClient(transport=transport) as gh:
        with pytest.raises(ReadOnlyViolationError):
            gh.request(method, "/repos/apache/hugegraph/issues/1/comments")


def test_demo_client_forbids_hugegraph_doc_repo() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=[]))
    with GitHubReadOnlyClient(transport=transport, allow_doc_repo=False) as gh:
        with pytest.raises(ReadOnlyViolationError, match="apache/hugegraph-doc"):
            gh.get_json("/repos/apache/hugegraph-doc/issues")


def test_source_code_contains_no_github_write_calls() -> None:
    patrol_dir = Path("patrol")
    for py_file in patrol_dir.glob("*.py"):
        if py_file.name == "llm.py":
            # llm.py only POSTs to configured LLM_BASE_URL/chat/completions, never GitHub.
            continue
        source = py_file.read_text(encoding="utf-8")
        assert ".post(" not in source, f"Unexpected HTTP POST in {py_file}"
        assert ".put(" not in source, f"Unexpected HTTP PUT in {py_file}"
        assert ".patch(" not in source, f"Unexpected HTTP PATCH in {py_file}"
        assert ".delete(" not in source, f"Unexpected HTTP DELETE in {py_file}"
