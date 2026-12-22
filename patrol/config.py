"""Configuration loading and secret redaction utilities."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

PROMPT_VERSION = "v1.1"
SCHEMA_VERSION = "v1.2"
DEFAULT_MAX_BODY_CHARS = 3000
DEFAULT_MAX_COMMENT_CHARS = 1200
DEFAULT_MAX_COMMENTS_IN_PROMPT = 12
DEFAULT_MAX_PRS_IN_PROMPT = 8
DEFAULT_STALE_DAYS = 90
DEFAULT_MAX_EXPANDED_ITEMS = 10
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RETRIES = 3


@dataclass(frozen=True)
class PatrolConfig:
    """Runtime configuration loaded strictly from environment variables."""

    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_temperature: float
    github_token: str
    cache_dir: Path
    rules_path: Path
    max_body_chars: int = DEFAULT_MAX_BODY_CHARS
    max_comment_chars: int = DEFAULT_MAX_COMMENT_CHARS
    max_comments_in_prompt: int = DEFAULT_MAX_COMMENTS_IN_PROMPT
    max_prs_in_prompt: int = DEFAULT_MAX_PRS_IN_PROMPT
    request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_MAX_RETRIES

    @property
    def llm_configured(self) -> bool:
        """Return True when LLM credentials and endpoint are present."""
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)

    @property
    def model_provider_id(self) -> str:
        """Return a safe, secret-free provider identifier derived from base URL."""
        if not self.llm_base_url:
            return "unconfigured"
        parsed = urlparse(self.llm_base_url)
        host = parsed.netloc or parsed.path
        return host.lower().strip("/")

    def model_params_dict(self) -> dict[str, object]:
        """Return deterministic parameters affecting LLM output for cache keying."""
        return {
            "temperature": self.llm_temperature,
            "max_body_chars": self.max_body_chars,
            "max_comment_chars": self.max_comment_chars,
            "max_comments_in_prompt": self.max_comments_in_prompt,
            "max_prs_in_prompt": self.max_prs_in_prompt,
        }

    def secrets(self) -> tuple[str, ...]:
        """Return non-empty secret values for redaction checks."""
        return tuple(s for s in (self.llm_api_key, self.github_token) if s)


def redact_secrets(text: str, secrets: tuple[str, ...]) -> str:
    """Replace any configured secret strings before logging or writing outputs."""
    sanitized = text
    for secret in secrets:
        if secret and secret in sanitized:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    return sanitized


def load_config(
    env_file: Path | None = None,
    cache_dir: Path | None = None,
    rules_path: Path | None = None,
) -> PatrolConfig:
    """Load configuration from optional .env file and environment variables."""
    if env_file is not None and env_file.exists():
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        default_env = Path(".env")
        if default_env.exists():
            load_dotenv(dotenv_path=default_env, override=False)

    temp_raw = os.getenv("LLM_TEMPERATURE", "0").strip() or "0"
    try:
        temperature = float(temp_raw)
    except ValueError as exc:
        raise ValueError(f"Invalid LLM_TEMPERATURE value: {temp_raw!r}") from exc

    resolved_cache_dir = cache_dir if cache_dir is not None else Path(".patrol_cache")
    resolved_rules_path = (
        rules_path if rules_path is not None else Path("rules") / "r0.yaml"
    )

    return PatrolConfig(
        llm_base_url=os.getenv("LLM_BASE_URL", "").strip().rstrip("/"),
        llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
        llm_model=os.getenv("LLM_MODEL", "").strip(),
        llm_temperature=temperature,
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        cache_dir=resolved_cache_dir,
        rules_path=resolved_rules_path,
    )
