"""Central rotating logging, secret redaction, and crash/issue JSONL recording."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import threading
import traceback
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jobbot.config import JobBotConfig

_MAX_LOG_BYTES = 5 * 1024 * 1024
_BACKUP_COUNT = 5
_MANAGED_HANDLER_ATTR = "_jobbot_managed"
_DEFAULT_LOG_DIR = Path(".jobbot/logs")

_LOCK = threading.RLock()
_ACTIVE_STATE: CentralLoggingState | None = None
_CURRENT_COMMAND: str | None = None
_HOOKS_INSTALLED = False
_ORIGINAL_SYS_EXCEPTHOOK = sys.excepthook
_ORIGINAL_THREADING_EXCEPTHOOK = threading.excepthook

_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+/=]+")
_OPENAI_KEY_RE = re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{12,}\b")
_HEADER_SECRET_RE = re.compile(
    r"(?i)(['\"]?(?:x-api-key|api[_-]?key|authorization)['\"]?\s*[:=]\s*['\"]?)([^'\",\s}]+)"
)


@dataclass(frozen=True, slots=True)
class CentralLoggingState:
    """Resolved paths and active state for central crash and issue logging."""

    logs_dir: Path
    log_file: Path
    issues_file: Path
    command: str | None = None


def redact_secrets(text: str) -> str:
    """Mask bearer tokens and API keys before writing log or issue records."""
    if not text:
        return text
    masked = _BEARER_RE.sub(r"\1[REDACTED]", text)
    masked = _OPENAI_KEY_RE.sub("[REDACTED_KEY]", masked)
    masked = _HEADER_SECRET_RE.sub(r"\1[REDACTED]", masked)
    return masked


def _logs_dir_from_db_path(db_path: Path) -> Path:
    resolved_db = db_path.expanduser().resolve()
    if resolved_db.name == "jobbot.sqlite3":
        return resolved_db.parent / "logs"
    return resolved_db.parent / f"{resolved_db.stem}-logs"


def resolve_logs_dir(
    config: JobBotConfig | None = None,
    *,
    db_path: Path | str | None = None,
    sandbox_dir: Path | str | None = None,
    sandbox_db: Path | str | None = None,
    config_path: Path | str | None = None,
    log_dir: Path | str | None = None,
) -> Path:
    """Resolve the central logs directory, honoring sandbox and env isolation."""
    if log_dir is not None:
        return Path(log_dir).expanduser().resolve()
    env_override = os.environ.get("JOBBOT_LOG_DIR", "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()
    if config is not None:
        return _logs_dir_from_db_path(config.db_path)
    if sandbox_dir is not None:
        return (Path(sandbox_dir).expanduser().resolve() / "logs").resolve()
    if sandbox_db is not None:
        return _logs_dir_from_db_path(Path(sandbox_db))
    if db_path is not None:
        return _logs_dir_from_db_path(Path(db_path))
    if config_path is not None:
        return (Path(config_path).expanduser().resolve().parent / ".jobbot" / "logs").resolve()
    return _DEFAULT_LOG_DIR.resolve()


class _RedactingFormatter(logging.Formatter):
    """Formatter that redacts sensitive credentials from messages and tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        return redact_secrets(rendered)


class _IssueJsonlHandler(RotatingFileHandler):
    """Rotating JSONL handler capturing warnings, errors, and crashes centrally."""

    def __init__(self, filename: Path) -> None:
        super().__init__(
            filename,
            maxBytes=_MAX_LOG_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        self.setLevel(logging.WARNING)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            exc_type_name: str | None = getattr(record, "exception_type", None)
            tb_text: str | None = getattr(record, "traceback_text", None)
            if record.exc_info and record.exc_info[0] is not None:
                if exc_type_name is None:
                    exc_type_name = record.exc_info[0].__name__
                if tb_text is None:
                    tb_text = "".join(traceback.format_exception(*record.exc_info))
            elif record.exc_text:
                tb_text = record.exc_text

            explicit_kind = getattr(record, "issue_kind", None)
            if explicit_kind in {"crash", "issue"}:
                kind = explicit_kind
            elif record.levelno >= logging.CRITICAL or (
                record.levelno >= logging.ERROR and record.exc_info is not None
            ):
                kind = "crash"
            else:
                kind = "issue"

            payload = {
                "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
                "kind": kind,
                "level": record.levelname,
                "logger": record.name,
                "command": getattr(record, "command", None) or _CURRENT_COMMAND,
                "message": redact_secrets(record.getMessage()),
                "application_id": getattr(record, "application_id", None),
                "stage": getattr(record, "stage", None),
                "source": getattr(record, "source", None),
                "exception_type": exc_type_name,
                "traceback": redact_secrets(tb_text) if tb_text else None,
            }
            line = json.dumps(payload, ensure_ascii=False)
            with self.lock:
                if self.shouldRollover(record):
                    self.doRollover()
                if self.stream is None:
                    self.stream = self._open()
                self.stream.write(line + "\n")
                self.flush()
        except Exception:
            self.handleError(record)


def _resolve_log_level(level: int | str | None) -> int:
    if isinstance(level, int):
        return level
    raw = (level if isinstance(level, str) else os.environ.get("JOBBOT_LOG_LEVEL", "INFO")).strip()
    numeric = logging.getLevelName(raw.upper())
    return numeric if isinstance(numeric, int) else logging.INFO


def _remove_managed_handlers(jobbot_logger: logging.Logger) -> None:
    for handler in list(jobbot_logger.handlers):
        if getattr(handler, _MANAGED_HANDLER_ATTR, False):
            jobbot_logger.removeHandler(handler)
            try:
                handler.flush()
            except Exception:
                pass
            try:
                handler.close()
            except Exception:
                pass


def configure_logging(
    logs_dir: Path | str | None = None,
    *,
    command: str | None = None,
    level: int | str | None = None,
    install_hooks: bool = True,
) -> CentralLoggingState:
    """Configure central rotating logs (`jobbot.log` + `issues.jsonl`) for JobBot."""
    global _ACTIVE_STATE, _CURRENT_COMMAND

    resolved_dir = resolve_logs_dir(log_dir=logs_dir) if logs_dir is not None else resolve_logs_dir()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    log_file = resolved_dir / "jobbot.log"
    issues_file = resolved_dir / "issues.jsonl"
    resolved_level = _resolve_log_level(level)

    with _LOCK:
        if command is not None:
            _CURRENT_COMMAND = command

        jobbot_logger = logging.getLogger("jobbot")
        _remove_managed_handlers(jobbot_logger)
        jobbot_logger.setLevel(resolved_level)

        text_formatter = _RedactingFormatter(
            "%(asctime)sZ %(levelname)s [%(name)s] %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
        text_formatter.converter = lambda *args: datetime.now(timezone.utc).timetuple()

        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=_MAX_LOG_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setLevel(resolved_level)
        file_handler.setFormatter(text_formatter)
        setattr(file_handler, _MANAGED_HANDLER_ATTR, True)
        jobbot_logger.addHandler(file_handler)

        issues_handler = _IssueJsonlHandler(issues_file)
        setattr(issues_handler, _MANAGED_HANDLER_ATTR, True)
        jobbot_logger.addHandler(issues_handler)

        if os.environ.get("JOBBOT_LOG_STDERR", "").strip() in {"1", "true", "TRUE", "yes"}:
            stderr_handler = logging.StreamHandler(sys.stderr)
            stderr_handler.setLevel(resolved_level)
            stderr_handler.setFormatter(text_formatter)
            setattr(stderr_handler, _MANAGED_HANDLER_ATTR, True)
            jobbot_logger.addHandler(stderr_handler)

        _ACTIVE_STATE = CentralLoggingState(
            logs_dir=resolved_dir,
            log_file=log_file,
            issues_file=issues_file,
            command=_CURRENT_COMMAND,
        )

        if install_hooks:
            install_exception_hooks()

        return _ACTIVE_STATE


def set_logging_command(command: str | None) -> None:
    """Update the active CLI command name attached to central issue records."""
    global _CURRENT_COMMAND, _ACTIVE_STATE
    with _LOCK:
        _CURRENT_COMMAND = command
        if _ACTIVE_STATE is not None:
            _ACTIVE_STATE = CentralLoggingState(
                logs_dir=_ACTIVE_STATE.logs_dir,
                log_file=_ACTIVE_STATE.log_file,
                issues_file=_ACTIVE_STATE.issues_file,
                command=command,
            )


def get_logging_state() -> CentralLoggingState | None:
    """Return the active CentralLoggingState if configured."""
    return _ACTIVE_STATE


def flush_logging() -> None:
    """Flush all managed JobBot log handlers."""
    with _LOCK:
        jobbot_logger = logging.getLogger("jobbot")
        for handler in jobbot_logger.handlers:
            if getattr(handler, _MANAGED_HANDLER_ATTR, False):
                try:
                    handler.flush()
                except Exception:
                    pass


def shutdown_logging() -> None:
    """Flush and close all managed JobBot log handlers."""
    global _ACTIVE_STATE, _CURRENT_COMMAND
    with _LOCK:
        jobbot_logger = logging.getLogger("jobbot")
        _remove_managed_handlers(jobbot_logger)
        _ACTIVE_STATE = None
        _CURRENT_COMMAND = None


def record_issue(
    message: str,
    *,
    logger_name: str = "jobbot.issues",
    level: int = logging.ERROR,
    command: str | None = None,
    application_id: str | None = None,
    stage: str | None = None,
    source: str | None = None,
    exc: BaseException | None = None,
) -> None:
    """Log an operational issue to both `jobbot.log` and `issues.jsonl`."""
    target_logger = logging.getLogger(logger_name)
    extra = {
        "issue_kind": "issue",
        "command": command,
        "application_id": application_id,
        "stage": stage,
        "source": source,
        "exception_type": type(exc).__name__ if exc is not None else None,
    }
    exc_info = (type(exc), exc, exc.__traceback__) if exc is not None else None
    target_logger.log(level, "%s", message, exc_info=exc_info, extra=extra)


def record_crash(
    message: str,
    *,
    logger_name: str = "jobbot.crash",
    command: str | None = None,
    application_id: str | None = None,
    stage: str | None = None,
    source: str | None = None,
    exc: BaseException | None = None,
    exc_info: Any = None,
) -> None:
    """Log an unhandled crash or fatal failure to both `jobbot.log` and `issues.jsonl`."""
    target_logger = logging.getLogger(logger_name)
    resolved_exc_info = (
        (type(exc), exc, exc.__traceback__)
        if exc is not None
        else exc_info
    )
    exc_type = (
        type(exc).__name__
        if exc is not None
        else (
            resolved_exc_info[0].__name__
            if isinstance(resolved_exc_info, tuple) and resolved_exc_info[0] is not None
            else None
        )
    )
    extra = {
        "issue_kind": "crash",
        "command": command,
        "application_id": application_id,
        "stage": stage,
        "source": source,
        "exception_type": exc_type,
    }
    target_logger.critical("%s", message, exc_info=resolved_exc_info, extra=extra)


def _sys_excepthook(
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb: Any,
) -> None:
    if not issubclass(exc_type, KeyboardInterrupt):
        record_crash(
            f"Unhandled {exc_type.__name__}: {exc_value}",
            logger_name="jobbot.crash.sys",
            exc_info=(exc_type, exc_value, exc_tb),
        )
        flush_logging()
    _ORIGINAL_SYS_EXCEPTHOOK(exc_type, exc_value, exc_tb)


def _threading_excepthook(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is not None and not issubclass(args.exc_type, KeyboardInterrupt):
        thread_name = args.thread.name if args.thread is not None else "unknown"
        record_crash(
            f"Unhandled thread exception in {thread_name}: {args.exc_value}",
            logger_name="jobbot.crash.thread",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )
        flush_logging()
    _ORIGINAL_THREADING_EXCEPTHOOK(args)


def install_exception_hooks() -> None:
    """Install global sys and threading exception hooks for crash logging."""
    global _HOOKS_INSTALLED
    with _LOCK:
        if _HOOKS_INSTALLED:
            return
        sys.excepthook = _sys_excepthook
        threading.excepthook = _threading_excepthook
        _HOOKS_INSTALLED = True


def install_asyncio_exception_handler(loop: asyncio.AbstractEventLoop) -> None:
    """Attach a crash-logging exception handler to an asyncio event loop."""
    previous_handler = loop.get_exception_handler()

    def _handler(active_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        exc = context.get("exception")
        message = context.get("message") or "Unhandled asyncio exception"
        task = context.get("task") or context.get("future")
        task_detail = f" ({task!r})" if task is not None else ""
        if isinstance(exc, BaseException):
            record_crash(
                f"Asyncio loop error{task_detail}: {message}: {exc}",
                logger_name="jobbot.crash.asyncio",
                exc=exc,
            )
        else:
            record_crash(
                f"Asyncio loop error{task_detail}: {message}",
                logger_name="jobbot.crash.asyncio",
            )
        flush_logging()
        if previous_handler is not None:
            previous_handler(active_loop, context)
        else:
            active_loop.default_exception_handler(context)

    loop.set_exception_handler(_handler)
