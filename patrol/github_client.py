"""Strictly read-only GitHub REST API client with bounded rate-limit retries."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from patrol.config import DEFAULT_MAX_RETRIES, DEFAULT_REQUEST_TIMEOUT_SECONDS, redact_secrets

GITHUB_API_BASE = "https://api.github.com"
FORBIDDEN_DEMO_REPOS: frozenset[str] = frozenset({"apache/hugegraph-doc"})


class ReadOnlyViolationError(RuntimeError):
    """Raised when any non-GET GitHub request or forbidden repo access is attempted."""


class GitHubFetchError(RuntimeError):
    """Raised when a GitHub API request fails after bounded retries."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class RateLimitState:
    """Tracks latest GitHub REST rate-limit headers."""

    remaining: int | None = None
    reset_epoch: int | None = None


class GitHubReadOnlyClient:
    """Read-only GitHub REST client.

    Enforces two hard boundaries:
    1. Only HTTP GET requests are permitted.
    2. Demo mode forbids requests to documentation repositories such as
       apache/hugegraph-doc.
    """

    def __init__(
        self,
        *,
        token: str = "",
        timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_retry_wait_seconds: float = 15.0,
        allow_doc_repo: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._token = token.strip()
        self._max_retries = max_retries
        self._max_retry_wait_seconds = max_retry_wait_seconds
        self._allow_doc_repo = allow_doc_repo
        self._secrets: tuple[str, ...] = (self._token,) if self._token else ()
        self.request_count = 0
        self.rate_limit = RateLimitState()

        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "hugegraph-issue-patrol-demo/0.1.0",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"

        self._client = httpx.Client(
            base_url=GITHUB_API_BASE,
            headers=headers,
            timeout=timeout_seconds,
            transport=transport,
        )

    def close(self) -> None:
        """Close underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> GitHubReadOnlyClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _guard_path(self, path: str) -> None:
        lowered = path.lower()
        if not self._allow_doc_repo:
            for forbidden in FORBIDDEN_DEMO_REPOS:
                if f"/repos/{forbidden}" in lowered or forbidden in lowered:
                    raise ReadOnlyViolationError(
                        f"Demo scope forbids accessing repository {forbidden!r}"
                    )

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Execute a strictly read-only GET request with bounded rate-limit retries."""
        if method.upper() != "GET":
            raise ReadOnlyViolationError(
                f"GitHub client is strictly read-only; method {method!r} is forbidden."
            )
        self._guard_path(path)

        last_error: str = "Unknown GitHub request error"
        last_status: int | None = None

        for attempt in range(self._max_retries + 1):
            try:
                self.request_count += 1
                response = self._client.get(
                    path,
                    params=params,
                    headers=extra_headers,
                )
            except httpx.HTTPError as exc:
                last_error = redact_secrets(str(exc), self._secrets)
                if attempt < self._max_retries:
                    time.sleep(min(1.0 * (2**attempt), self._max_retry_wait_seconds))
                    continue
                raise GitHubFetchError(
                    f"Network error fetching {path}: {last_error}"
                ) from exc

            last_status = response.status_code
            self._update_rate_limit(response)

            if response.status_code == 200:
                return response

            if response.status_code in (403, 429) and self._is_rate_limited(response):
                wait_seconds = self._compute_retry_wait(response, attempt)
                last_error = (
                    f"GitHub API rate limit hit (HTTP {response.status_code}, "
                    f"remaining={self.rate_limit.remaining})"
                )
                if (
                    attempt < self._max_retries
                    and wait_seconds is not None
                    and wait_seconds <= self._max_retry_wait_seconds
                ):
                    time.sleep(wait_seconds)
                    continue
                raise GitHubFetchError(last_error, status_code=response.status_code)

            if response.status_code >= 500 and attempt < self._max_retries:
                last_error = f"GitHub server error HTTP {response.status_code}"
                time.sleep(min(1.0 * (2**attempt), self._max_retry_wait_seconds))
                continue

            snippet = redact_secrets(response.text[:300], self._secrets)
            raise GitHubFetchError(
                f"GitHub API error HTTP {response.status_code} for {path}: {snippet}",
                status_code=response.status_code,
            )

        raise GitHubFetchError(last_error, status_code=last_status)

    def _update_rate_limit(self, response: httpx.Response) -> None:
        rem_raw = response.headers.get("X-RateLimit-Remaining")
        reset_raw = response.headers.get("X-RateLimit-Reset")
        remaining = int(rem_raw) if rem_raw and rem_raw.isdigit() else None
        reset_epoch = int(reset_raw) if reset_raw and reset_raw.isdigit() else None
        self.rate_limit = RateLimitState(remaining=remaining, reset_epoch=reset_epoch)

    def _is_rate_limited(self, response: httpx.Response) -> bool:
        if response.status_code == 429:
            return True
        if self.rate_limit.remaining == 0:
            return True
        if "Retry-After" in response.headers:
            return True
        return "rate limit" in response.text.lower()

    def _compute_retry_wait(self, response: httpx.Response, attempt: int) -> float | None:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return max(0.0, float(retry_after))
            except ValueError:
                pass

        if self.rate_limit.reset_epoch is not None:
            delta = float(self.rate_limit.reset_epoch) - time.time() + 1.0
            if delta > self._max_retry_wait_seconds:
                return None
            return max(0.0, delta)

        return min(1.0 * (2**attempt), self._max_retry_wait_seconds)

    def get_json(
        self,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        """Fetch a single JSON object or list via GET."""
        response = self.request("GET", path, params=params, extra_headers=extra_headers)
        return response.json()

    def get_paginated(
        self,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        extra_headers: dict[str, str] | None = None,
        max_pages: int = 20,
    ) -> tuple[list[dict[str, Any]], bool, str | None]:
        """Fetch paginated list endpoints via GET.

        Returns (items, is_complete, failure_reason). If a later page fails,
        partial items are preserved and is_complete is False so callers never
        mistake truncated pagination for missing data.
        """
        items: list[dict[str, Any]] = []
        base_params: dict[str, str | int] = dict(params or {})
        base_params.setdefault("per_page", 100)
        page = int(base_params.get("page", 1))

        for _ in range(max_pages):
            page_params = dict(base_params)
            page_params["page"] = page
            try:
                response = self.request(
                    "GET",
                    path,
                    params=page_params,
                    extra_headers=extra_headers,
                )
            except GitHubFetchError as exc:
                return items, False, str(exc)

            payload = response.json()
            if not isinstance(payload, list):
                return items, False, f"Expected JSON list from {path}, got {type(payload).__name__}"

            for entry in payload:
                if isinstance(entry, dict):
                    items.append(entry)

            next_page = _parse_next_page(response.headers.get("Link"))
            if next_page is None:
                return items, True, None
            page = next_page

        return items, False, f"Pagination reached max_pages={max_pages} for {path}"


def _parse_next_page(link_header: str | None) -> int | None:
    """Extract next page number from GitHub Link header."""
    if not link_header:
        return None
    for part in link_header.split(","):
        segments = [seg.strip() for seg in part.split(";")]
        if len(segments) < 2:
            continue
        if 'rel="next"' in segments[1:]:
            url_part = segments[0].strip("<>")
            parsed = urlparse(url_part)
            page_vals = parse_qs(parsed.query).get("page")
            if page_vals and page_vals[0].isdigit():
                return int(page_vals[0])
    return None
