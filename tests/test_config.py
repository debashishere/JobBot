"""Tests for packaging metadata, JobBotConfig validation, and overrides."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

import pytest

from jobbot.config import (
    DEFAULT_CONFIG_PATH,
    AshbySourceConfig,
    AutoApproveConfig,
    ConfigValidationError,
    EmbeddingProviderConfig,
    GreenhouseSourceConfig,
    JobBotConfig,
    JobSpySourceConfig,
    LeverSourceConfig,
    LLMProviderConfig,
    MatchingConfig,
    ProvidersConfig,
    RssSourceConfig,
    load_config,
    resolve_config_path,
)


REPO_ROOT = Path(__file__).resolve().parent.parent


def _valid_config_payload() -> dict:
    return {
        "workspace_dir": ".",
        "profile_path": "master_profile.json",
        "db_path": ".jobbot/jobbot.sqlite3",
        "artifacts_dir": ".jobbot/artifacts",
        "browser_profile_dir": ".jobbot/browser-profile",
        "max_age_days": 14,
        "matching": {
            "min_embedding_similarity": 0.35,
            "min_fit_score": 0.72,
            "top_k_bullets": 8,
        },
        "providers": {
            "embedding": {
                "provider": "ollama",
                "model": "nomic-embed-text",
                "base_url": "http://localhost:11434",
                "timeout_seconds": 20.0,
                "dimensions": 768,
            },
            "matching": {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "base_url": "https://api.openai.com/v1",
                "api_key_env": "OPENAI_API_KEY",
                "temperature": 0.0,
                "max_tokens": 1024,
                "timeout_seconds": 30.0,
            },
            "tailoring": {
                "provider": "anthropic",
                "model": "claude-3-5-sonnet-latest",
                "api_key_env": "ANTHROPIC_API_KEY",
                "temperature": 0.2,
                "max_tokens": 2048,
                "timeout_seconds": 60.0,
            },
        },
        "sources": [
            {"type": "greenhouse", "board_token": "acme-eng", "name": "Acme Greenhouse"},
            {"type": "lever", "site": "northwind", "name": "Northwind Lever", "enabled": False},
            {"type": "ashby", "board_name": "localtech"},
            {"type": "rss", "feed_url": "https://jobs.example.com/feed.xml", "name": "Example RSS"},
        ],
        "auto_approve": {
            "enabled": False,
            "allowed_ats": ["greenhouse"],
            "allowed_companies": ["Acme"],
            "min_fit_score": 0.88,
        },
    }


def test_pyproject_declares_runtime_deps_scripts_and_integration_marker() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    project = pyproject["project"]
    deps = {dep.split(">=")[0].split("==")[0].split("<")[0].strip().lower() for dep in project["dependencies"]}
    assert {"numpy", "httpx", "pydantic", "typer", "rich", "playwright"}.issubset(deps)

    dev_deps = {
        dep.split(">=")[0].split("==")[0].split("<")[0].strip().lower()
        for dep in project["optional-dependencies"]["dev"]
    }
    assert "pytest" in dev_deps

    assert project["scripts"]["jobbot"] == "jobbot.cli:app"

    markers = pyproject["tool"]["pytest"]["ini_options"]["markers"]
    assert any(marker.startswith("integration:") for marker in markers)


def test_load_config_validates_and_resolves_paths_providers_sources_and_thresholds(
    tmp_path: Path,
) -> None:
    config_dir = tmp_path / "workspace"
    config_dir.mkdir()
    config_file = config_dir / "jobbot.config.json"
    config_file.write_text(json.dumps(_valid_config_payload()), encoding="utf-8")

    cfg = load_config(config_file)

    assert isinstance(cfg, JobBotConfig)
    assert cfg.workspace_dir == config_dir.resolve()
    assert cfg.profile_path == (config_dir / "master_profile.json").resolve()
    assert cfg.db_path == (config_dir / ".jobbot/jobbot.sqlite3").resolve()
    assert cfg.artifacts_dir == (config_dir / ".jobbot/artifacts").resolve()
    assert cfg.browser_profile_dir == (config_dir / ".jobbot/browser-profile").resolve()

    assert cfg.max_age_days == 14
    assert isinstance(cfg.matching, MatchingConfig)
    assert cfg.matching.min_embedding_similarity == 0.35
    assert cfg.matching.min_fit_score == 0.72
    assert cfg.matching.top_k_bullets == 8

    assert isinstance(cfg.providers, ProvidersConfig)
    assert isinstance(cfg.providers.embedding, EmbeddingProviderConfig)
    assert cfg.providers.embedding.provider == "ollama"
    assert cfg.providers.embedding.dimensions == 768
    assert isinstance(cfg.providers.matching, LLMProviderConfig)
    assert cfg.providers.matching.provider == "openai"
    assert isinstance(cfg.providers.tailoring, LLMProviderConfig)
    assert cfg.providers.tailoring.provider == "anthropic"

    assert len(cfg.sources) == 4
    assert isinstance(cfg.sources[0], GreenhouseSourceConfig)
    assert cfg.sources[0].board_token == "acme-eng"
    assert isinstance(cfg.sources[1], LeverSourceConfig)
    assert cfg.sources[1].enabled is False
    assert isinstance(cfg.sources[2], AshbySourceConfig)
    assert cfg.sources[2].board_name == "localtech"
    assert isinstance(cfg.sources[3], RssSourceConfig)
    assert cfg.sources[3].feed_url == "https://jobs.example.com/feed.xml"

    assert isinstance(cfg.auto_approve, AutoApproveConfig)
    assert cfg.auto_approve.enabled is False
    assert cfg.auto_approve.allowed_ats == ("greenhouse",)
    assert cfg.auto_approve.allowed_companies == ("Acme",)
    assert cfg.auto_approve.min_fit_score == 0.88


@pytest.mark.parametrize(
    ("mutator", "expected_fragment"),
    [
        (lambda p: p.update({"unknown_key": 1}), "unknown_key"),
        (lambda p: p.update({"max_age_days": 0}), "max_age_days"),
        (lambda p: p["matching"].update({"min_embedding_similarity": 1.2}), "matching.min_embedding_similarity"),
        (lambda p: p["matching"].update({"min_fit_score": -0.1}), "matching.min_fit_score"),
        (lambda p: p["providers"]["embedding"].update({"model": "   "}), "providers.embedding.model"),
        (lambda p: p["providers"]["matching"].update({"base_url": "ftp://bad.local"}), "providers.matching.base_url"),
        (lambda p: p["providers"]["tailoring"].update({"api_key_env": "BAD KEY"}), "providers.tailoring.api_key_env"),
        (lambda p: p["sources"][0].update({"board_token": ""}), "board_token"),
        (lambda p: p["sources"][3].update({"feed_url": "not-a-url"}), "feed_url"),
        (lambda p: p.update({"sources": [{"type": "unknown", "name": "x"}]}), "sources"),
        (
            lambda p: p.update(
                {"auto_approve": {"enabled": True, "allowed_ats": [], "allowed_companies": [], "min_fit_score": 0.9}}
            ),
            "auto_approve",
        ),
        (lambda p: p.update({"profile_path": "  "}), "profile_path"),
    ],
)
def test_load_config_raises_clear_validation_error_on_invalid_values(
    tmp_path: Path,
    mutator,
    expected_fragment: str,
) -> None:
    payload = _valid_config_payload()
    mutator(payload)
    config_file = tmp_path / "jobbot.config.json"
    config_file.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ConfigValidationError) as exc_info:
        load_config(config_file)

    assert isinstance(exc_info.value, ValueError)
    assert expected_fragment in str(exc_info.value)


def test_load_config_raises_clear_error_for_missing_or_malformed_file(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    with pytest.raises(ConfigValidationError, match="missing.json"):
        load_config(missing)

    malformed = tmp_path / "broken.json"
    malformed.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="Invalid JSON"):
        load_config(malformed)


def test_resolve_config_path_defaults_to_local_project_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert DEFAULT_CONFIG_PATH == Path("jobbot.config.json")
    assert resolve_config_path() == Path("jobbot.config.json")
    custom = tmp_path / "custom.json"
    assert resolve_config_path(custom) == custom

    (tmp_path / "jobbot.config.json").write_text(
        json.dumps(_valid_config_payload()), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    cfg = load_config()
    assert cfg.workspace_dir == tmp_path.resolve()


def test_load_config_applies_db_artifacts_and_sandbox_overrides(tmp_path: Path) -> None:
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    config_file = prod_dir / "jobbot.config.json"
    config_file.write_text(json.dumps(_valid_config_payload()), encoding="utf-8")

    custom_db = tmp_path / "override.sqlite3"
    custom_artifacts = tmp_path / "override-artifacts"
    overridden = load_config(
        config_file,
        db_path=custom_db,
        artifacts_dir=custom_artifacts,
    )
    assert overridden.db_path == custom_db.resolve()
    assert overridden.artifacts_dir == custom_artifacts.resolve()
    assert overridden.profile_path == (prod_dir / "master_profile.json").resolve()
    assert overridden.browser_profile_dir == (prod_dir / ".jobbot/browser-profile").resolve()

    sandbox_dir = tmp_path / "sandbox"
    sandboxed = load_config(
        config_file,
        sandbox_dir=sandbox_dir,
        db_path=custom_db,
    )
    assert sandboxed.db_path == custom_db.resolve()
    assert sandboxed.artifacts_dir == (sandbox_dir / "artifacts").resolve()
    assert sandboxed.browser_profile_dir == (sandbox_dir / "browser-profile").resolve()
    assert sandboxed.profile_path == (prod_dir / "master_profile.json").resolve()


def test_load_config_applies_sandbox_db_isolation_and_precedence(tmp_path: Path) -> None:
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    config_file = prod_dir / "jobbot.config.json"
    config_file.write_text(json.dumps(_valid_config_payload()), encoding="utf-8")

    # Even if sandbox_db lives inside the production .jobbot directory,
    # artifacts_dir and browser_profile_dir stay isolated from production dirs.
    sandbox_db = prod_dir / ".jobbot" / "eval-run.sqlite3"
    isolated = load_config(config_file, sandbox_db=sandbox_db)
    assert isolated.db_path == sandbox_db.resolve()
    assert isolated.artifacts_dir == (prod_dir / ".jobbot" / "eval-run-artifacts").resolve()
    assert isolated.browser_profile_dir == (
        prod_dir / ".jobbot" / "eval-run-browser-profile"
    ).resolve()
    assert isolated.artifacts_dir != (prod_dir / ".jobbot" / "artifacts").resolve()
    assert isolated.browser_profile_dir != (prod_dir / ".jobbot" / "browser-profile").resolve()
    assert isolated.profile_path == (prod_dir / "master_profile.json").resolve()

    # Combining sandbox_dir and sandbox_db is rejected as mutually exclusive.
    sandbox_dir = tmp_path / "sandbox-dir"
    with pytest.raises(ConfigValidationError, match="sandbox_dir.*sandbox_db|mutually exclusive"):
        load_config(config_file, sandbox_dir=sandbox_dir, sandbox_db=sandbox_db)

    # Explicit db_path/artifacts_dir still take highest precedence over sandbox_db.
    explicit_db = tmp_path / "explicit.sqlite3"
    explicit_artifacts = tmp_path / "explicit-artifacts"
    overridden = load_config(
        config_file,
        sandbox_db=sandbox_db,
        db_path=explicit_db,
        artifacts_dir=explicit_artifacts,
    )
    assert overridden.db_path == explicit_db.resolve()
    assert overridden.artifacts_dir == explicit_artifacts.resolve()
    assert overridden.browser_profile_dir == (
        prod_dir / ".jobbot" / "eval-run-browser-profile"
    ).resolve()


def test_committed_example_config_passes_validation() -> None:
    example_path = REPO_ROOT / "jobbot.config.example.json"
    cfg = load_config(example_path)

    assert cfg.workspace_dir == REPO_ROOT.resolve()
    assert cfg.auto_approve.enabled is False
    assert {source.type for source in cfg.sources} == {"greenhouse", "lever", "ashby", "rss"}


def test_pyproject_declares_optional_jobspy_extra_and_validates_jobspy_source_config(
    tmp_path: Path,
) -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    jobspy_extra = {
        dep.split(">=")[0].split("==")[0].split("<")[0].strip().lower()
        for dep in pyproject["project"]["optional-dependencies"]["jobspy"]
    }
    assert "python-jobspy" in jobspy_extra

    payload = _valid_config_payload()
    payload["sources"].append(
        {
            "type": "jobspy",
            "name": "JobSpy Python",
            "search_term": "Senior Python Engineer",
            "sites": ["Indeed", "LinkedIn"],
            "location": "San Francisco, CA",
            "results_wanted": 15,
            "hours_old": 48,
            "country_indeed": "USA",
            "is_remote": True,
            "job_type": "fulltime",
            "linkedin_fetch_description": True,
        }
    )
    config_file = tmp_path / "jobbot.config.json"
    config_file.write_text(json.dumps(payload), encoding="utf-8")

    cfg = load_config(config_file)
    jobspy_cfg = cfg.sources[-1]
    assert isinstance(jobspy_cfg, JobSpySourceConfig)
    assert jobspy_cfg.name == "JobSpy Python"
    assert jobspy_cfg.search_term == "Senior Python Engineer"
    assert jobspy_cfg.sites == ("indeed", "linkedin")
    assert jobspy_cfg.location == "San Francisco, CA"
    assert jobspy_cfg.results_wanted == 15
    assert jobspy_cfg.hours_old == 48
    assert jobspy_cfg.country_indeed == "USA"
    assert jobspy_cfg.is_remote is True
    assert jobspy_cfg.job_type == "fulltime"
    assert jobspy_cfg.linkedin_fetch_description is True
    assert jobspy_cfg.enabled is True

    # Invalid values fail fast with clear field paths.
    for invalid_patch, expected_field in (
        ({"search_term": "   "}, "search_term"),
        ({"sites": []}, "sites"),
        ({"sites": ["indeed", "  "]}, "sites"),
        ({"results_wanted": 0}, "results_wanted"),
        ({"hours_old": 0}, "hours_old"),
    ):
        bad_payload = _valid_config_payload()
        bad_entry = {"type": "jobspy", "search_term": "Backend Engineer", **invalid_patch}
        bad_payload["sources"] = [bad_entry]
        config_file.write_text(json.dumps(bad_payload), encoding="utf-8")
        with pytest.raises(ConfigValidationError, match=expected_field):
            load_config(config_file)


def test_with_overrides_resolves_relative_paths_against_workspace_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    other_cwd = tmp_path / "other_cwd"
    workspace.mkdir()
    other_cwd.mkdir()
    config_file = workspace / "jobbot.config.json"
    config_file.write_text(json.dumps(_valid_config_payload()), encoding="utf-8")

    monkeypatch.chdir(other_cwd)
    cfg = load_config(config_file)
    overridden = cfg.with_overrides(sandbox_dir=".jobbot/sandbox")

    assert overridden.db_path == (workspace / ".jobbot" / "sandbox" / "jobbot.sqlite3").resolve()
    assert overridden.artifacts_dir == (workspace / ".jobbot" / "sandbox" / "artifacts").resolve()
    assert overridden.browser_profile_dir == (
        workspace / ".jobbot" / "sandbox" / "browser-profile"
    ).resolve()

    with pytest.raises(ConfigValidationError, match="mutually exclusive"):
        cfg.with_overrides(sandbox_dir="sb-dir", sandbox_db="sb.sqlite3")
