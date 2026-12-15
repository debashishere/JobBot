"""Shared Typer CLI router and subcommand registration hooks for JobBot."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Annotated, Any

import typer

from jobbot.browser import ChromiumNotInstalledError
from jobbot.config import ConfigValidationError, JobBotConfig, load_config
from jobbot.discovery import (
    JobSpyNotInstalledError,
    discover_from_config,
    format_discovery_report,
)
from jobbot.doctor import doctor_from_config_path, format_doctor_report
from jobbot.evaluation import (
    default_eval_report_path,
    default_eval_sandbox_dir,
    evaluate_from_config,
    format_evaluation_report,
)
from jobbot.models import ApplicationStatus, SubmissionMode
from jobbot.ops import (
    format_application_details,
    format_queue_status,
    retry_from_config,
    show_from_config,
    status_from_config,
)
from jobbot.pipeline import format_pipeline_summary, run_pipeline_from_config
from jobbot.profile import ProfileValidationError
from jobbot.providers import ProviderError
from jobbot.review import review_from_config
from jobbot.submission import format_submission_summary, submit_from_config


SUBCOMMAND_DESCRIPTIONS: dict[str, str] = {
    "discover": "Poll configured Job Sources and enqueue normalized Job Listings.",
    "review": "Interactively review and approve/skip AWAITING_APPROVAL applications.",
    "submit": "Run Stage.SUBMISSION against approved applications in Playwright.",
    "run": "Execute recovery, discovery, embedding sync, matching, and tailoring.",
    "status": "Inspect Durable Job Queue counts and filter applications by status.",
    "show": "Display full audit history, artifacts, and details for one application.",
    "retry": "Explicitly requeue a FAILED or inspected stale SUBMISSION application.",
    "doctor": "Validate config, Master Profile, SQLite schema, and runtime health.",
    "eval": "Run bounded isolated sandbox evaluation and emit a golden metrics report.",
}

SUBCOMMAND_NAMES: tuple[str, ...] = tuple(SUBCOMMAND_DESCRIPTIONS.keys())


@dataclass(frozen=True, slots=True)
class CliContext:
    """Shared root CLI options and lazy configuration loader for subcommands."""

    config_path: Path | None = None
    db_path: Path | None = None
    artifacts_dir: Path | None = None
    sandbox_dir: Path | None = None
    sandbox_db: Path | None = None

    def load_config(self) -> JobBotConfig:
        """Load JobBotConfig applying root CLI config and sandbox/path overrides."""
        return load_config(
            self.config_path,
            db_path=self.db_path,
            artifacts_dir=self.artifacts_dir,
            sandbox_dir=self.sandbox_dir,
            sandbox_db=self.sandbox_db,
        )


def _make_placeholder(command_name: str, description: str) -> Callable[[], None]:
    def _stub() -> None:
        typer.echo(f"Command '{command_name}' is not yet implemented.", err=True)
        raise typer.Exit(code=2)

    _stub.__name__ = command_name
    _stub.__doc__ = description
    return _stub


def create_app() -> typer.Typer:
    """Create a configured root Typer application with all pipeline command hooks."""
    root = typer.Typer(
        name="jobbot",
        help="Local single-machine automated job discovery, matching, tailoring, and submission pipeline.",
        no_args_is_help=True,
    )

    @root.callback()
    def _root_options(
        ctx: typer.Context,
        config: Annotated[
            Path | None,
            typer.Option(
                "--config",
                help="Path to JobBot configuration JSON (defaults to jobbot.config.json).",
            ),
        ] = None,
        db_path: Annotated[
            Path | None,
            typer.Option(
                "--db-path",
                help="Override the SQLite queue and embedding database path.",
            ),
        ] = None,
        artifacts_dir: Annotated[
            Path | None,
            typer.Option(
                "--artifacts-dir",
                help="Override the tailored PDF and package artifacts directory.",
            ),
        ] = None,
        sandbox_dir: Annotated[
            Path | None,
            typer.Option(
                "--sandbox-dir",
                help="Isolate DB, artifacts, and browser profile under one directory.",
            ),
        ] = None,
        sandbox_db: Annotated[
            Path | None,
            typer.Option(
                "--sandbox-db",
                help="Use an isolated sandbox SQLite DB path and isolate artifacts/browser profile alongside it.",
            ),
        ] = None,
    ) -> None:
        ctx.obj = CliContext(
            config_path=config,
            db_path=db_path,
            artifacts_dir=artifacts_dir,
            sandbox_dir=sandbox_dir,
            sandbox_db=sandbox_db,
        )

    for name, description in SUBCOMMAND_DESCRIPTIONS.items():
        root.command(name=name, help=description)(_make_placeholder(name, description))

    return root


app = create_app()


def register_command(
    name: str,
    handler: Callable[..., Any],
    *,
    target_app: typer.Typer | None = None,
    help: str | None = None,
) -> None:
    """Replace a reserved pipeline subcommand hook on the shared Typer app."""
    if name not in SUBCOMMAND_DESCRIPTIONS:
        allowed = ", ".join(SUBCOMMAND_NAMES)
        raise ValueError(f"Unknown subcommand {name!r}; expected one of: {allowed}")

    cli_app = app if target_app is None else target_app
    cli_app.registered_commands = [
        cmd for cmd in cli_app.registered_commands if cmd.name != name
    ]
    cli_app.command(name=name, help=help or SUBCOMMAND_DESCRIPTIONS[name])(handler)


def _load_cli_config(ctx: typer.Context) -> JobBotConfig:
    cli_ctx = ctx.obj
    if not isinstance(cli_ctx, CliContext):
        cli_ctx = CliContext()
    try:
        return cli_ctx.load_config()
    except ConfigValidationError as exc:
        typer.echo(f"Configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _discover_command(ctx: typer.Context) -> None:
    """Poll configured Job Sources and enqueue normalized Job Listings."""
    config = _load_cli_config(ctx)
    try:
        report = asyncio.run(discover_from_config(config))
    except JobSpyNotInstalledError as exc:
        typer.echo(f"JobSpy error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(format_discovery_report(report))
    if report.sources and report.total_errors == len(report.sources):
        raise typer.Exit(code=1)


def _review_command(ctx: typer.Context) -> None:
    """Interactively review and approve/skip AWAITING_APPROVAL applications."""
    config = _load_cli_config(ctx)
    asyncio.run(review_from_config(config, output=typer.echo))


def _submit_command(
    ctx: typer.Context,
    stop_before_submit: Annotated[
        bool,
        typer.Option(
            "--stop-before-submit",
            help="Fill forms and capture pre_submit.png without clicking Submit or marking SUBMITTED.",
        ),
    ] = False,
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            min=1,
            help="Maximum number of PENDING_SUBMISSION applications to process.",
        ),
    ] = None,
    headless: Annotated[
        bool,
        typer.Option(
            "--headless/--headed",
            help="Run Playwright Chromium headless instead of headed (default: headed).",
        ),
    ] = False,
) -> None:
    """Run Stage.SUBMISSION against approved applications in Playwright."""
    config = _load_cli_config(ctx)
    mode = SubmissionMode.STOP_BEFORE_SUBMIT if stop_before_submit else SubmissionMode.LIVE
    try:
        summary = asyncio.run(
            submit_from_config(
                config,
                mode=mode,
                headless=headless,
                limit=limit,
                output=typer.echo,
            )
        )
    except ProfileValidationError as exc:
        typer.echo(f"Profile error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except ChromiumNotInstalledError as exc:
        typer.echo(f"Browser error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(format_submission_summary(summary))


def _run_command(
    ctx: typer.Context,
    skip_discover: Annotated[
        bool,
        typer.Option(
            "--skip-discover",
            help="Skip polling external Job Sources and process already-queued applications.",
        ),
    ] = False,
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            min=1,
            help="Maximum number of applications to process per matching/tailoring stage.",
        ),
    ] = None,
) -> None:
    """Execute recovery, discovery, embedding sync, matching, and tailoring."""
    config = _load_cli_config(ctx)
    try:
        summary = asyncio.run(
            run_pipeline_from_config(
                config,
                skip_discover=skip_discover,
                limit=limit,
            )
        )
    except ProfileValidationError as exc:
        typer.echo(f"Profile error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except ChromiumNotInstalledError as exc:
        typer.echo(f"Browser error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except ProviderError as exc:
        typer.echo(f"Provider error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except JobSpyNotInstalledError as exc:
        typer.echo(f"JobSpy error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(format_pipeline_summary(summary))


def _parse_application_status(value: str) -> ApplicationStatus:
    normalized = value.strip().lower()
    try:
        return ApplicationStatus(normalized)
    except ValueError as exc:
        allowed = ", ".join(member.value for member in ApplicationStatus)
        raise typer.BadParameter(
            f"Invalid status {value!r}; expected one of: {allowed}"
        ) from exc


def _status_command(
    ctx: typer.Context,
    status: Annotated[
        str | None,
        typer.Option(
            "--status",
            help="Filter and list applications matching this ApplicationStatus.",
        ),
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            min=1,
            help="Maximum number of filtered applications to display.",
        ),
    ] = None,
) -> None:
    """Inspect Durable Job Queue counts and filter applications by status."""
    parsed_status = _parse_application_status(status) if status is not None else None
    config = _load_cli_config(ctx)
    report = asyncio.run(status_from_config(config, status=parsed_status, limit=limit))
    typer.echo(format_queue_status(report))


def _show_command(
    ctx: typer.Context,
    application_id: Annotated[
        str,
        typer.Argument(help="Application ID to inspect."),
    ],
) -> None:
    """Display full audit history, artifacts, and details for one application."""
    config = _load_cli_config(ctx)
    try:
        application = asyncio.run(show_from_config(config, application_id))
    except KeyError as exc:
        typer.echo(f"Application not found: {application_id}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(format_application_details(application))


def _retry_command(
    ctx: typer.Context,
    application_id: Annotated[
        str,
        typer.Argument(help="Application ID to manually requeue."),
    ],
    to: Annotated[
        str,
        typer.Option(
            "--to",
            help="Target pending status (pending_matching, pending_tailoring, or pending_submission).",
        ),
    ],
    detail: Annotated[
        str | None,
        typer.Option(
            "--detail",
            help="Audit detail explaining why the application is being requeued.",
        ),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Confirm retrying a stale SUBMISSION application without interactive prompt.",
        ),
    ] = False,
) -> None:
    """Explicitly requeue a FAILED or inspected stale SUBMISSION application."""
    target_status = _parse_application_status(to)
    config = _load_cli_config(ctx)
    try:
        result = asyncio.run(
            retry_from_config(
                config,
                application_id,
                target_status,
                detail=detail,
                yes=yes,
                output=typer.echo,
            )
        )
    except KeyError as exc:
        typer.echo(f"Application not found: {application_id}", err=True)
        raise typer.Exit(code=1) from exc
    except ValueError as exc:
        typer.echo(f"Retry error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if result.cancelled:
        raise typer.Exit(code=1)


def _doctor_command(
    ctx: typer.Context,
    check_providers: Annotated[
        bool,
        typer.Option(
            "--check-providers",
            help="Probe configured embedding and LLM endpoints for latency, dimensions, and JSON mode.",
        ),
    ] = False,
    check_sources: Annotated[
        bool,
        typer.Option(
            "--check-sources",
            help="Perform read-only HTTP GET checks against configured Job Source boards and feeds.",
        ),
    ] = False,
) -> None:
    """Validate config, Master Profile, SQLite schema, Chromium, and optional endpoints."""
    cli_ctx = ctx.obj
    if not isinstance(cli_ctx, CliContext):
        cli_ctx = CliContext()
    try:
        report = asyncio.run(
            doctor_from_config_path(
                cli_ctx.config_path,
                db_path=cli_ctx.db_path,
                artifacts_dir=cli_ctx.artifacts_dir,
                sandbox_dir=cli_ctx.sandbox_dir,
                sandbox_db=cli_ctx.sandbox_db,
                check_providers=check_providers,
                check_sources=check_sources,
            )
        )
    except ConfigValidationError as exc:
        typer.echo(f"Configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(format_doctor_report(report))
    if report.has_failures:
        raise typer.Exit(code=report.exit_code)


def _eval_command(
    ctx: typer.Context,
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            min=1,
            help="Maximum postings per source during discovery (or stage claims when --skip-discover).",
        ),
    ] = None,
    skip_discover: Annotated[
        bool,
        typer.Option(
            "--skip-discover",
            help="Skip polling Job Sources and evaluate already-queued sandbox applications.",
        ),
    ] = False,
    sandbox_dir: Annotated[
        Path | None,
        typer.Option(
            "--sandbox-dir",
            help="Isolate sandbox DB, artifacts, and browser profile under this directory.",
        ),
    ] = None,
    sandbox_db: Annotated[
        Path | None,
        typer.Option(
            "--sandbox-db",
            help="Use an isolated sandbox SQLite DB path and isolate artifacts/browser profile alongside it.",
        ),
    ] = None,
    report_json: Annotated[
        Path | None,
        typer.Option(
            "--report-json",
            help="Write the structured JSON evaluation report to this path.",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Print the structured evaluation report as JSON to stdout.",
        ),
    ] = False,
    dry_run_submit: Annotated[
        bool,
        typer.Option(
            "--dry-run-submit",
            help="Also run Stage.SUBMISSION with --stop-before-submit for PENDING_SUBMISSION items.",
        ),
    ] = False,
    headless: Annotated[
        bool,
        typer.Option(
            "--headless/--headed",
            help="Run optional --dry-run-submit browser dry-runs headless instead of headed.",
        ),
    ] = False,
) -> None:
    """Run bounded isolated sandbox evaluation and emit a golden metrics report."""
    cli_ctx = ctx.obj
    if not isinstance(cli_ctx, CliContext):
        cli_ctx = CliContext()

    effective_sandbox_dir = sandbox_dir if sandbox_dir is not None else cli_ctx.sandbox_dir
    effective_sandbox_db = sandbox_db if sandbox_db is not None else cli_ctx.sandbox_db

    try:
        config = load_config(
            cli_ctx.config_path,
            db_path=cli_ctx.db_path,
            artifacts_dir=cli_ctx.artifacts_dir,
            sandbox_dir=effective_sandbox_dir,
            sandbox_db=effective_sandbox_db,
        )
    except ConfigValidationError as exc:
        typer.echo(f"Configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    if (
        cli_ctx.db_path is None
        and cli_ctx.artifacts_dir is None
        and effective_sandbox_dir is None
        and effective_sandbox_db is None
    ):
        config = config.with_overrides(sandbox_dir=default_eval_sandbox_dir(config.workspace_dir))

    output_report_path = report_json if report_json is not None else default_eval_report_path(config)
    per_source_limit = None if skip_discover else limit
    stage_limit = limit if skip_discover else None

    try:
        report = asyncio.run(
            evaluate_from_config(
                config,
                per_source_limit=per_source_limit,
                skip_discover=skip_discover,
                limit=stage_limit,
                dry_run_submit=dry_run_submit,
                headless_submit=headless,
                report_json_path=output_report_path,
            )
        )
    except ProfileValidationError as exc:
        typer.echo(f"Profile error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except ChromiumNotInstalledError as exc:
        typer.echo(f"Browser error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except ProviderError as exc:
        typer.echo(f"Provider error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except JobSpyNotInstalledError as exc:
        typer.echo(f"JobSpy error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    if json_output:
        typer.echo(json.dumps(report.to_dict(), indent=2))
    else:
        typer.echo(format_evaluation_report(report))
        typer.echo(f"Report JSON: {output_report_path}")


register_command("discover", _discover_command)
register_command("review", _review_command)
register_command("submit", _submit_command)
register_command("run", _run_command)
register_command("status", _status_command)
register_command("show", _show_command)
register_command("retry", _retry_command)
register_command("doctor", _doctor_command)
register_command("eval", _eval_command)
