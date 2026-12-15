"""Tests for the shared Typer CLI router and subcommand registration hooks."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest
import typer
from typer.testing import CliRunner

from jobbot.cli import (
    SUBCOMMAND_NAMES,
    CliContext,
    app,
    create_app,
    register_command,
)


runner = CliRunner()
REPO_ROOT = Path(__file__).resolve().parent.parent


def test_root_help_lists_all_pipeline_subcommands() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    for command_name in SUBCOMMAND_NAMES:
        assert command_name in result.output

    assert set(SUBCOMMAND_NAMES) == {
        "discover",
        "review",
        "submit",
        "run",
        "status",
        "show",
        "retry",
        "doctor",
        "eval",
        "ui",
    }


def test_unimplemented_subcommand_exits_with_clear_message() -> None:
    placeholder_app = create_app()
    result = runner.invoke(placeholder_app, ["doctor"])

    assert result.exit_code != 0
    assert "not yet implemented" in result.output.lower()


def test_all_pipeline_subcommands_are_registered_on_shared_app() -> None:
    registered_names = {cmd.name for cmd in app.registered_commands}
    assert set(SUBCOMMAND_NAMES).issubset(registered_names)
    for command_name in SUBCOMMAND_NAMES:
        result = runner.invoke(app, [command_name, "--help"])
        assert result.exit_code == 0, f"{command_name} --help failed: {result.output}"


def test_register_command_replaces_hook_and_forwards_config_and_sandbox_overrides(
    tmp_path: Path,
) -> None:
    config_file = tmp_path / "custom.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", config_file)
    override_db = tmp_path / "sandbox.sqlite3"
    override_artifacts = tmp_path / "sandbox-artifacts"

    test_app = create_app()
    captured: dict[str, object] = {}

    def custom_discover(ctx: typer.Context) -> None:
        cli_ctx = ctx.obj
        assert isinstance(cli_ctx, CliContext)
        cfg = cli_ctx.load_config()
        captured["db_path"] = cfg.db_path
        captured["artifacts_dir"] = cfg.artifacts_dir
        typer.echo(f"discovered using {cfg.db_path}")

    register_command("discover", custom_discover, target_app=test_app, help="Custom discover")

    result = runner.invoke(
        test_app,
        [
            "--config",
            str(config_file),
            "--db-path",
            str(override_db),
            "--artifacts-dir",
            str(override_artifacts),
            "discover",
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured["db_path"] == override_db.resolve()
    assert captured["artifacts_dir"] == override_artifacts.resolve()
    assert sum(1 for cmd in test_app.registered_commands if cmd.name == "discover") == 1


def test_register_command_rejects_unknown_subcommand_name() -> None:
    test_app = create_app()
    with pytest.raises(ValueError, match="Unknown subcommand"):
        register_command("nonexistent", lambda: None, target_app=test_app)


def test_root_sandbox_db_option_isolates_db_artifacts_and_browser_profile(
    tmp_path: Path,
) -> None:
    config_file = tmp_path / "custom.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", config_file)
    sandbox_db = tmp_path / "sandbox" / "golden.sqlite3"

    test_app = create_app()
    captured: dict[str, object] = {}

    def custom_status(ctx: typer.Context) -> None:
        cli_ctx = ctx.obj
        assert isinstance(cli_ctx, CliContext)
        cfg = cli_ctx.load_config()
        captured["db_path"] = cfg.db_path
        captured["artifacts_dir"] = cfg.artifacts_dir
        captured["browser_profile_dir"] = cfg.browser_profile_dir
        typer.echo("ok")

    register_command("status", custom_status, target_app=test_app)

    result = runner.invoke(
        test_app,
        [
            "--config",
            str(config_file),
            "--sandbox-db",
            str(sandbox_db),
            "status",
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured["db_path"] == sandbox_db.resolve()
    assert captured["artifacts_dir"] == (sandbox_db.parent / "golden-artifacts").resolve()
    assert captured["browser_profile_dir"] == (
        sandbox_db.parent / "golden-browser-profile"
    ).resolve()


def test_discover_cli_exits_with_actionable_error_when_jobspy_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    config_file = tmp_path / "jobbot.config.json"
    raw = json.loads((REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"))
    raw["sources"] = [{"type": "jobspy", "search_term": "Python Engineer"}]
    config_file.write_text(json.dumps(raw), encoding="utf-8")

    real_import = builtins.__import__

    def _missing_jobspy_import(name: str, *args, **kwargs):
        if name == "jobspy" or name.startswith("jobspy."):
            raise ModuleNotFoundError("No module named 'jobspy'", name="jobspy")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _missing_jobspy_import)

    result = runner.invoke(
        app,
        ["--config", str(config_file), "--db-path", str(tmp_path / "db.sqlite3"), "discover"],
    )

    assert result.exit_code == 2
    assert "[jobspy]" in result.output
    assert "python-jobspy" in result.output
