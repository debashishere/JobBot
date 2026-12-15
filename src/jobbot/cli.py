"""Shared Typer CLI router and subcommand registration hooks for JobBot."""

import asyncio
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
import json
import logging
from pathlib import Path
from typing import Annotated, Any, NoReturn, TypeVar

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
from jobbot.logs import (
    configure_logging,
    flush_logging,
    install_asyncio_exception_handler,
    record_crash,
    record_issue,
    resolve_logs_dir,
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
from jobbot.ui_server import create_ui_app, is_loopback_host


T = TypeVar("T")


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
    "ui": "Start the local loopback Pipeline Cockpit HTTP/SSE backend.",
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
        configure_logging(
            resolve_logs_dir(
                config_path=config,
                db_path=db_path,
                sandbox_dir=sandbox_dir,
                sandbox_db=sandbox_db,
            ),
            command=ctx.invoked_subcommand,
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


def _exit_with_issue(
    message: str,
    *,
    command: str,
    code: int = 2,
    exc: BaseException | None = None,
) -> NoReturn:
    record_issue(message, logger_name="jobbot.cli", command=command, exc=exc)
    flush_logging()
    typer.echo(message, err=True)
    raise typer.Exit(code=code) from exc


def _run_cli_async(
    coro: Coroutine[Any, Any, T],
    *,
    command: str,
    error_map: Mapping[type[Exception], tuple[str | Callable[[Exception], str], int]] | None = None,
) -> T:
    started = False

    async def _runner() -> T:
        nonlocal started
        started = True
        install_asyncio_exception_handler(asyncio.get_running_loop())
        return await coro

    try:
        return asyncio.run(_runner())
    except typer.Exit:
        raise
    except Exception as exc:
        if not started:
            coro.close()
        if error_map:
            for exc_type, (formatter, exit_code) in error_map.items():
                if isinstance(exc, exc_type):
                    msg = formatter(exc) if callable(formatter) else f"{formatter}: {exc}"
                    _exit_with_issue(msg, command=command, code=exit_code, exc=exc)
        record_crash(
            f"Unhandled crash in `{command}`: {exc}",
            logger_name="jobbot.cli",
            command=command,
            exc=exc,
        )
        flush_logging()
        typer.echo(f"Unexpected error in `{command}`: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    except BaseException:
        if not started:
            coro.close()
        raise
    finally:
        flush_logging()


def _load_cli_config(ctx: typer.Context, *, command: str | None = None) -> JobBotConfig:
    cli_ctx = ctx.obj
    if not isinstance(cli_ctx, CliContext):
        cli_ctx = CliContext()
    cmd_name = command or (ctx.info_name if ctx.info_name else "jobbot")
    try:
        config = cli_ctx.load_config()
    except ConfigValidationError as exc:
        _exit_with_issue(f"Configuration error: {exc}", command=cmd_name, code=2, exc=exc)
    configure_logging(resolve_logs_dir(config), command=cmd_name)
    return config


def _discover_command(ctx: typer.Context) -> None:
    """Poll configured Job Sources and enqueue normalized Job Listings."""
    config = _load_cli_config(ctx, command="discover")
    report = _run_cli_async(
        discover_from_config(config),
        command="discover",
        error_map={JobSpyNotInstalledError: ("JobSpy error", 2)},
    )
    typer.echo(format_discovery_report(report))
    if report.sources and report.total_errors == len(report.sources):
        record_issue(
            f"All {len(report.sources)} discovery sources failed.",
            logger_name="jobbot.cli",
            command="discover",
            stage="discovery",
        )
        flush_logging()
        raise typer.Exit(code=1)


def _review_command(ctx: typer.Context) -> None:
    """Interactively review and approve/skip AWAITING_APPROVAL applications."""
    config = _load_cli_config(ctx, command="review")
    _run_cli_async(review_from_config(config, output=typer.echo), command="review")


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
    config = _load_cli_config(ctx, command="submit")
    mode = SubmissionMode.STOP_BEFORE_SUBMIT if stop_before_submit else SubmissionMode.LIVE
    summary = _run_cli_async(
        submit_from_config(
            config,
            mode=mode,
            headless=headless,
            limit=limit,
            output=typer.echo,
        ),
        command="submit",
        error_map={
            ProfileValidationError: ("Profile error", 2),
            ChromiumNotInstalledError: ("Browser error", 2),
        },
    )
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
    config = _load_cli_config(ctx, command="run")
    summary = _run_cli_async(
        run_pipeline_from_config(
            config,
            skip_discover=skip_discover,
            limit=limit,
        ),
        command="run",
        error_map={
            ProfileValidationError: ("Profile error", 2),
            ChromiumNotInstalledError: ("Browser error", 2),
            ProviderError: ("Provider error", 2),
            JobSpyNotInstalledError: ("JobSpy error", 2),
        },
    )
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
    config = _load_cli_config(ctx, command="status")
    report = _run_cli_async(
        status_from_config(config, status=parsed_status, limit=limit),
        command="status",
    )
    typer.echo(format_queue_status(report))


def _show_command(
    ctx: typer.Context,
    application_id: Annotated[
        str,
        typer.Argument(help="Application ID to inspect."),
    ],
) -> None:
    """Display full audit history, artifacts, and details for one application."""
    config = _load_cli_config(ctx, command="show")
    application = _run_cli_async(
        show_from_config(config, application_id),
        command="show",
        error_map={
            KeyError: (lambda _exc: f"Application not found: {application_id}", 1),
        },
    )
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
    config = _load_cli_config(ctx, command="retry")
    result = _run_cli_async(
        retry_from_config(
            config,
            application_id,
            target_status,
            detail=detail,
            yes=yes,
            output=typer.echo,
        ),
        command="retry",
        error_map={
            KeyError: (lambda _exc: f"Application not found: {application_id}", 1),
            ValueError: ("Retry error", 2),
        },
    )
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
    report = _run_cli_async(
        doctor_from_config_path(
            cli_ctx.config_path,
            db_path=cli_ctx.db_path,
            artifacts_dir=cli_ctx.artifacts_dir,
            sandbox_dir=cli_ctx.sandbox_dir,
            sandbox_db=cli_ctx.sandbox_db,
            check_providers=check_providers,
            check_sources=check_sources,
        ),
        command="doctor",
        error_map={ConfigValidationError: ("Configuration error", 2)},
    )
    typer.echo(format_doctor_report(report))
    if report.has_failures:
        failed_names = ", ".join(
            check.name for check in report.checks if check.status.value == "fail"
        )
        record_issue(
            f"Doctor reported {report.fail_count} failed check(s): {failed_names}",
            logger_name="jobbot.cli",
            command="doctor",
        )
        flush_logging()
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
        _exit_with_issue(f"Configuration error: {exc}", command="eval", code=2, exc=exc)

    if (
        cli_ctx.db_path is None
        and cli_ctx.artifacts_dir is None
        and effective_sandbox_dir is None
        and effective_sandbox_db is None
    ):
        config = config.with_overrides(sandbox_dir=default_eval_sandbox_dir(config.workspace_dir))

    configure_logging(resolve_logs_dir(config), command="eval")

    output_report_path = report_json if report_json is not None else default_eval_report_path(config)
    per_source_limit = None if skip_discover else limit
    stage_limit = limit if skip_discover else None

    report = _run_cli_async(
        evaluate_from_config(
            config,
            per_source_limit=per_source_limit,
            skip_discover=skip_discover,
            limit=stage_limit,
            dry_run_submit=dry_run_submit,
            headless_submit=headless,
            report_json_path=output_report_path,
        ),
        command="eval",
        error_map={
            ProfileValidationError: ("Profile error", 2),
            ChromiumNotInstalledError: ("Browser error", 2),
            ProviderError: ("Provider error", 2),
            JobSpyNotInstalledError: ("JobSpy error", 2),
        },
    )

    if json_output:
        typer.echo(json.dumps(report.to_dict(), indent=2))
    else:
        typer.echo(format_evaluation_report(report))
        typer.echo(f"Report JSON: {output_report_path}")


def _ui_command(
    ctx: typer.Context,
    host: Annotated[
        str,
        typer.Option(
            "--host",
            help="Loopback bind host (127.0.0.1, localhost, or ::1).",
        ),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option(
            "--port",
            min=1,
            max=65535,
            help="TCP port to bind the local Pipeline Cockpit server.",
        ),
    ] = 8765,
) -> None:
    """Start the local loopback Pipeline Cockpit HTTP/SSE backend."""
    if not is_loopback_host(host):
        _exit_with_issue(
            f"Refusing non-loopback host {host!r}; `jobbot ui` only binds to loopback (127.0.0.1, localhost, ::1).",
            command="ui",
            code=2,
        )
    config = _load_cli_config(ctx, command="ui")
    import uvicorn

    ui_app = create_ui_app(config)
    typer.echo(f"Starting JobBot Pipeline Cockpit backend on http://{host}:{port}")
    uvicorn.run(ui_app, host=host, port=port, log_level="warning")


register_command("discover", _discover_command)
register_command("review", _review_command)
register_command("submit", _submit_command)
register_command("run", _run_command)
register_command("status", _status_command)
register_command("show", _show_command)
register_command("retry", _retry_command)
register_command("doctor", _doctor_command)
register_command("eval", _eval_command)
register_command("ui", _ui_command)
