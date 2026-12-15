"""Unified configuration loader and Pydantic schema validation for JobBot."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


_STRICT_MODEL_CONFIG = ConfigDict(extra="forbid", frozen=True)
_ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_CONFIG_PATH = Path("jobbot.config.json")


class ConfigValidationError(ValueError):
    """Raised when a JobBot configuration file is missing, malformed, or invalid."""


def _require_non_empty(value: str, field_name: str = "value") -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must be a non-empty string")
    return stripped


def _require_http_url(value: str, field_name: str = "url") -> str:
    stripped = _require_non_empty(value, field_name)
    parsed = urlsplit(stripped)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{field_name} must be a valid http:// or https:// URL")
    return stripped


def _require_non_empty_path(value: Path) -> Path:
    if not str(value).strip():
        raise ValueError("path must not be empty or whitespace")
    return value


def _validate_api_key_env(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = _require_non_empty(value, "api_key_env")
    if not _ENV_VAR_RE.match(stripped):
        raise ValueError("api_key_env must be a valid environment variable identifier")
    return stripped


class _BaseProviderConfig(BaseModel):
    """Shared settings and validators for model provider configurations."""

    model_config = _STRICT_MODEL_CONFIG

    model: str
    base_url: str | None = None
    api_key_env: str | None = None

    @field_validator("model")
    @classmethod
    def _check_model(cls, value: str) -> str:
        return _require_non_empty(value, "model")

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str | None) -> str | None:
        return None if value is None else _require_http_url(value, "base_url")

    @field_validator("api_key_env")
    @classmethod
    def _check_api_key_env(cls, value: str | None) -> str | None:
        return _validate_api_key_env(value)


class EmbeddingProviderConfig(_BaseProviderConfig):
    """Per-stage settings for an EmbeddingProvider implementation."""

    provider: Literal["openai", "ollama"]
    timeout_seconds: float = Field(default=30.0, gt=0.0)
    dimensions: int | None = Field(default=None, gt=0)


class LLMProviderConfig(_BaseProviderConfig):
    """Per-stage settings for an LLMClient implementation."""

    provider: Literal["openai", "anthropic", "ollama"]
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2048, gt=0)
    timeout_seconds: float = Field(default=60.0, gt=0.0)


class ProvidersConfig(BaseModel):
    """Provider configuration grouped by pipeline stage."""

    model_config = _STRICT_MODEL_CONFIG

    embedding: EmbeddingProviderConfig
    matching: LLMProviderConfig
    tailoring: LLMProviderConfig


class _OptionalNamedSourceConfig(BaseModel):
    """Shared optional name and enabled flags for ATS job board sources."""

    model_config = _STRICT_MODEL_CONFIG

    name: str | None = None
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str | None) -> str | None:
        return None if value is None else _require_non_empty(value, "name")


class GreenhouseSourceConfig(_OptionalNamedSourceConfig):
    """Greenhouse ATS job board source configuration."""

    type: Literal["greenhouse"]
    board_token: str

    @field_validator("board_token")
    @classmethod
    def _check_board_token(cls, value: str) -> str:
        return _require_non_empty(value, "board_token")


class LeverSourceConfig(_OptionalNamedSourceConfig):
    """Lever ATS job board source configuration."""

    type: Literal["lever"]
    site: str

    @field_validator("site")
    @classmethod
    def _check_site(cls, value: str) -> str:
        return _require_non_empty(value, "site")


class AshbySourceConfig(_OptionalNamedSourceConfig):
    """Ashby ATS job board source configuration."""

    type: Literal["ashby"]
    board_name: str

    @field_validator("board_name")
    @classmethod
    def _check_board_name(cls, value: str) -> str:
        return _require_non_empty(value, "board_name")


class RssSourceConfig(BaseModel):
    """RSS/Atom job feed source configuration."""

    model_config = _STRICT_MODEL_CONFIG

    type: Literal["rss"]
    feed_url: str
    name: str
    enabled: bool = True

    @field_validator("feed_url")
    @classmethod
    def _check_feed_url(cls, value: str) -> str:
        return _require_http_url(value, "feed_url")

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _require_non_empty(value, "name")


class JobSpySourceConfig(_OptionalNamedSourceConfig):
    """Optional python-jobspy multi-board job discovery source configuration."""

    type: Literal["jobspy"]
    search_term: str
    sites: tuple[str, ...] = ("indeed", "linkedin")
    location: str | None = None
    results_wanted: int = Field(default=25, gt=0)
    hours_old: int | None = Field(default=None, gt=0)
    country_indeed: str = "USA"
    is_remote: bool = False
    job_type: str | None = None
    linkedin_fetch_description: bool = False

    @field_validator("search_term", "country_indeed")
    @classmethod
    def _check_required_text(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)

    @field_validator("location", "job_type")
    @classmethod
    def _check_optional_text(cls, value: str | None, info) -> str | None:
        return None if value is None else _require_non_empty(value, info.field_name)

    @field_validator("sites")
    @classmethod
    def _check_sites(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("sites must contain at least one site name")
        return tuple(_require_non_empty(item, "sites").lower() for item in value)


SourceConfig = Annotated[
    GreenhouseSourceConfig
    | LeverSourceConfig
    | AshbySourceConfig
    | RssSourceConfig
    | JobSpySourceConfig,
    Field(discriminator="type"),
]


class MatchingConfig(BaseModel):
    """Thresholds controlling Stage.MATCHING filtering and retrieval."""

    model_config = _STRICT_MODEL_CONFIG

    min_embedding_similarity: float = Field(default=0.35, ge=0.0, le=1.0)
    min_fit_score: float = Field(default=0.7, ge=0.0, le=1.0)
    top_k_bullets: int = Field(default=8, gt=0)


class AutoApproveConfig(BaseModel):
    """Opt-in allowlist rules for bypassing the Approval Gate on trusted ATS portals."""

    model_config = _STRICT_MODEL_CONFIG

    enabled: bool = False
    allowed_ats: tuple[Literal["greenhouse", "lever", "ashby"], ...] = ()
    allowed_companies: tuple[str, ...] = ()
    min_fit_score: float = Field(default=0.85, ge=0.0, le=1.0)

    @field_validator("allowed_companies")
    @classmethod
    def _check_companies(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_require_non_empty(item, "allowed_companies") for item in value)

    @model_validator(mode="after")
    def _require_allowlist_when_enabled(self) -> AutoApproveConfig:
        if self.enabled and not self.allowed_ats and not self.allowed_companies:
            raise ValueError(
                "auto_approve.enabled=true requires at least one entry in allowed_ats or allowed_companies"
            )
        return self


class JobBotConfig(BaseModel):
    """Root validated configuration for the local JobBot pipeline."""

    model_config = _STRICT_MODEL_CONFIG

    workspace_dir: Path = Path(".")
    profile_path: Path = Path("master_profile.json")
    db_path: Path = Path(".jobbot/jobbot.sqlite3")
    artifacts_dir: Path = Path(".jobbot/artifacts")
    browser_profile_dir: Path = Path(".jobbot/browser-profile")
    providers: ProvidersConfig
    sources: tuple[SourceConfig, ...] = ()
    max_age_days: int = Field(default=14, gt=0)
    matching: MatchingConfig = MatchingConfig()
    auto_approve: AutoApproveConfig = AutoApproveConfig()

    @field_validator(
        "workspace_dir",
        "profile_path",
        "db_path",
        "artifacts_dir",
        "browser_profile_dir",
    )
    @classmethod
    def _check_non_empty_path(cls, value: Path) -> Path:
        return _require_non_empty_path(value)

    def with_overrides(
        self,
        *,
        db_path: Path | str | None = None,
        artifacts_dir: Path | str | None = None,
        browser_profile_dir: Path | str | None = None,
        sandbox_dir: Path | str | None = None,
        sandbox_db: Path | str | None = None,
    ) -> JobBotConfig:
        """Return a copy with DB, artifacts, browser-profile, or sandbox overrides applied."""
        if sandbox_dir is not None and sandbox_db is not None:
            raise ConfigValidationError(
                "sandbox_dir and sandbox_db are mutually exclusive; specify only one."
            )

        updates: dict[str, Path] = {}
        if sandbox_db is not None:
            resolved_sandbox_db = _resolve_override_path(
                sandbox_db, "sandbox_db", workspace_dir=self.workspace_dir
            )
            updates["db_path"] = resolved_sandbox_db
            updates["artifacts_dir"] = (
                resolved_sandbox_db.parent / f"{resolved_sandbox_db.stem}-artifacts"
            )
            updates["browser_profile_dir"] = (
                resolved_sandbox_db.parent / f"{resolved_sandbox_db.stem}-browser-profile"
            )

        if sandbox_dir is not None:
            resolved_sandbox = _resolve_override_path(
                sandbox_dir, "sandbox_dir", workspace_dir=self.workspace_dir
            )
            updates["db_path"] = resolved_sandbox / "jobbot.sqlite3"
            updates["artifacts_dir"] = resolved_sandbox / "artifacts"
            updates["browser_profile_dir"] = resolved_sandbox / "browser-profile"

        if db_path is not None:
            updates["db_path"] = _resolve_override_path(
                db_path, "db_path", workspace_dir=self.workspace_dir
            )
        if artifacts_dir is not None:
            updates["artifacts_dir"] = _resolve_override_path(
                artifacts_dir, "artifacts_dir", workspace_dir=self.workspace_dir
            )
        if browser_profile_dir is not None:
            updates["browser_profile_dir"] = _resolve_override_path(
                browser_profile_dir, "browser_profile_dir", workspace_dir=self.workspace_dir
            )

        return self.model_copy(update=updates) if updates else self


def _resolve_override_path(
    value: Path | str,
    field_name: str,
    *,
    workspace_dir: Path,
) -> Path:
    path = Path(value)
    if not str(path).strip():
        raise ConfigValidationError(f"{field_name} override must not be empty")
    return _resolve_under(workspace_dir, path)


def resolve_config_path(config_path: Path | str | None = None) -> Path:
    """Resolve explicit --config path or default to the local project config path."""
    if config_path is None:
        return DEFAULT_CONFIG_PATH
    path = Path(config_path)
    if not str(path).strip():
        raise ConfigValidationError("config_path must not be empty")
    return path


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(segment) for segment in err.get("loc", ()))
        msg = err.get("msg", "Invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts)


def _resolve_under(base: Path, target: Path) -> Path:
    return target.resolve() if target.is_absolute() else (base / target).resolve()


def load_config(
    config_path: Path | str | None = None,
    *,
    db_path: Path | str | None = None,
    artifacts_dir: Path | str | None = None,
    browser_profile_dir: Path | str | None = None,
    sandbox_dir: Path | str | None = None,
    sandbox_db: Path | str | None = None,
) -> JobBotConfig:
    """Load, validate, and resolve workspace paths and overrides from a JobBot config file."""
    resolved_config_path = resolve_config_path(config_path).resolve()
    if not resolved_config_path.is_file():
        raise ConfigValidationError(f"Configuration file not found: {resolved_config_path}")

    try:
        raw = json.loads(resolved_config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigValidationError(
            f"Invalid JSON in configuration file {resolved_config_path}: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise ConfigValidationError(
            f"Configuration root in {resolved_config_path} must be a JSON object"
        )

    try:
        parsed = JobBotConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigValidationError(
            f"Invalid configuration in {resolved_config_path}: {_format_validation_error(exc)}"
        ) from exc

    workspace_dir = _resolve_under(resolved_config_path.parent, parsed.workspace_dir)
    resolved = parsed.model_copy(
        update={
            "workspace_dir": workspace_dir,
            "profile_path": _resolve_under(workspace_dir, parsed.profile_path),
            "db_path": _resolve_under(workspace_dir, parsed.db_path),
            "artifacts_dir": _resolve_under(workspace_dir, parsed.artifacts_dir),
            "browser_profile_dir": _resolve_under(workspace_dir, parsed.browser_profile_dir),
        }
    )
    return resolved.with_overrides(
        db_path=db_path,
        artifacts_dir=artifacts_dir,
        browser_profile_dir=browser_profile_dir,
        sandbox_dir=sandbox_dir,
        sandbox_db=sandbox_db,
    )
