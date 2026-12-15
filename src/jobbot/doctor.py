"""Environment, SQLite, browser, provider, and Job Source preflight checks (`jobbot doctor`)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
import logging
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

import httpx
from pydantic import BaseModel

from jobbot.browser import (
    AsyncPlaywrightFactory,
    ChromiumNotInstalledError,
    open_headless_chromium,
)
from jobbot.config import (
    AshbySourceConfig,
    ConfigValidationError,
    EmbeddingProviderConfig,
    GreenhouseSourceConfig,
    JobBotConfig,
    JobSpySourceConfig,
    LLMProviderConfig,
    LeverSourceConfig,
    RssSourceConfig,
    SourceConfig,
    load_config,
    resolve_config_path,
)
from jobbot.discovery import JobSpyNotInstalledError, probe_source
from jobbot.profile import ProfileValidationError, load_master_profile
from jobbot.providers import ProviderError, build_embedding_provider, build_llm_client

logger = logging.getLogger(__name__)


_QUEUE_CORE_COLUMNS: frozenset[str] = frozenset(
    {
        "application_id",
        "source",
        "job_id",
        "title",
        "company",
        "apply_url",
        "description",
        "posted_at",
        "status",
        "claimed_by",
        "match_assessment",
        "tailored_package",
        "approval_decision",
        "submission_outcome",
        "error",
    }
)
_QUEUE_MIGRATION_COLUMNS: frozenset[str] = frozenset(
    {"location", "work_mode", "salary_min", "salary_max", "currency", "canonical_key"}
)
_AUDIT_COLUMNS: frozenset[str] = frozenset({"id", "application_id", "stage", "status", "detail"})
_AUDIT_MIGRATION_COLUMNS: frozenset[str] = frozenset({"created_at"})
_EMBEDDING_COLUMNS: frozenset[str] = frozenset(
    {"kind", "item_id", "dimensions", "vector", "model_id", "content_hash"}
)


class CheckStatus(StrEnum):
    """Result status for one diagnostic preflight check."""

    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    """Single structured check outcome in a `jobbot doctor` report."""

    name: str
    status: CheckStatus
    summary: str
    remediation: str | None = None
    latency_ms: float | None = None


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Aggregated diagnostic checklist and exit status for `jobbot doctor`."""

    checks: tuple[DoctorCheck, ...]

    @property
    def passed_count(self) -> int:
        return sum(1 for item in self.checks if item.status is CheckStatus.PASS)

    @property
    def warn_count(self) -> int:
        return sum(1 for item in self.checks if item.status is CheckStatus.WARN)

    @property
    def fail_count(self) -> int:
        return sum(1 for item in self.checks if item.status is CheckStatus.FAIL)

    @property
    def has_failures(self) -> bool:
        return self.fail_count > 0

    @property
    def exit_code(self) -> int:
        return 1 if self.has_failures else 0

    def get(self, name: str) -> DoctorCheck | None:
        """Return the first check matching `name`, or None if absent."""
        for item in self.checks:
            if item.name == name:
                return item
        return None


def _expected_embedding_model_id(config: EmbeddingProviderConfig) -> str:
    base = f"{config.provider}:{config.model}"
    return f"{base}@{config.dimensions}" if config.dimensions is not None else base


def _check_master_profile(profile_path: Path) -> DoctorCheck:
    try:
        profile = load_master_profile(profile_path)
    except ProfileValidationError as exc:
        return DoctorCheck(
            name="master_profile",
            status=CheckStatus.FAIL,
            summary=f"Master Profile validation failed ({profile_path}): {exc}",
            remediation=(
                "Create a valid Master Profile from `master_profile.example.json` "
                f"or fix validation errors in `{profile_path}`."
            ),
        )

    bullet_count = sum(
        len(entry.bullets)
        for section in (profile.experience, profile.projects, profile.education)
        for entry in section
    )
    return DoctorCheck(
        name="master_profile",
        status=CheckStatus.PASS,
        summary=(
            f"Loaded Master Profile for {profile.identity.full_name} "
            f"({bullet_count} verified bullets) from {profile_path}"
        ),
    )


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row["name"]) for row in rows}


_SQLITE_HEADER = b"SQLite format 3\x00"


def _looks_like_sqlite_file(db_path: Path) -> bool:
    try:
        with db_path.open("rb") as fh:
            header = fh.read(len(_SQLITE_HEADER))
    except OSError:
        return False
    return len(header) == 0 or header == _SQLITE_HEADER


@contextmanager
def _open_readonly_sqlite(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a SQLite database read-only, supporting uncheckpointed WAL files on read-only paths."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        if conn is not None:
            conn.close()
            conn = None
        if not _looks_like_sqlite_file(db_path):
            raise
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_db = Path(tmp_dir) / db_path.name
            shutil.copy2(db_path, tmp_db)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{db_path}{suffix}")
                if sidecar.is_file():
                    shutil.copy2(sidecar, Path(f"{tmp_db}{suffix}"))
            temp_conn = sqlite3.connect(tmp_db)
            try:
                temp_conn.row_factory = sqlite3.Row
                temp_conn.execute("PRAGMA query_only = ON;")
                temp_conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                yield temp_conn
            finally:
                temp_conn.close()
        return

    try:
        yield conn
    finally:
        conn.close()


def _check_queue_schema(conn: sqlite3.Connection, tables: set[str]) -> DoctorCheck:
    if "applications" not in tables or "audit_events" not in tables:
        missing = sorted({"applications", "audit_events"} - tables)
        return DoctorCheck(
            name="sqlite_queue",
            status=CheckStatus.FAIL,
            summary=f"SQLite queue missing required table(s): {', '.join(missing)}",
            remediation="Inspect or reinitialize the SQLite database path before running pipeline stages.",
        )

    app_cols = _table_columns(conn, "applications")
    missing_core = sorted(_QUEUE_CORE_COLUMNS - app_cols)
    audit_cols = _table_columns(conn, "audit_events")
    missing_audit = sorted(_AUDIT_COLUMNS - audit_cols)
    if missing_core or missing_audit:
        problems: list[str] = []
        if missing_core:
            problems.append(f"applications missing {', '.join(missing_core)}")
        if missing_audit:
            problems.append(f"audit_events missing {', '.join(missing_audit)}")
        return DoctorCheck(
            name="sqlite_queue",
            status=CheckStatus.FAIL,
            summary=f"SQLite queue schema invalid: {'; '.join(problems)}",
            remediation="Point `--db-path` to a valid JobBot SQLite database or recreate it.",
        )

    missing_migration = sorted(
        (_QUEUE_MIGRATION_COLUMNS - app_cols) | (_AUDIT_MIGRATION_COLUMNS - audit_cols)
    )
    app_count = int(conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0])
    if missing_migration:
        return DoctorCheck(
            name="sqlite_queue",
            status=CheckStatus.WARN,
            summary=(
                f"Legacy queue schema ({app_count} applications) missing columns "
                f"{', '.join(missing_migration)}"
            ),
            remediation="Run `jobbot run` or `jobbot discover` to apply automatic schema migration.",
        )

    return DoctorCheck(
        name="sqlite_queue",
        status=CheckStatus.PASS,
        summary=f"DurableJobQueue schema valid ({app_count} applications)",
    )


def _check_embedding_schema(
    conn: sqlite3.Connection,
    tables: set[str],
    embedding_config: EmbeddingProviderConfig,
) -> DoctorCheck:
    if "embeddings" not in tables:
        return DoctorCheck(
            name="embedding_store",
            status=CheckStatus.WARN,
            summary="EmbeddingStore table `embeddings` not initialized yet.",
            remediation="Run `jobbot run` to initialize and sync profile embeddings.",
        )

    emb_cols = _table_columns(conn, "embeddings")
    missing_cols = sorted(_EMBEDDING_COLUMNS - emb_cols)
    if missing_cols:
        return DoctorCheck(
            name="embedding_store",
            status=CheckStatus.FAIL,
            summary=f"EmbeddingStore schema missing column(s): {', '.join(missing_cols)}",
            remediation="Recreate or migrate the `embeddings` table before running matching.",
        )

    corrupt_rows = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM embeddings
            WHERE dimensions <= 0 OR vector IS NULL OR LENGTH(vector) != dimensions * 4
            """
        ).fetchone()[0]
    )
    if corrupt_rows > 0:
        return DoctorCheck(
            name="embedding_store",
            status=CheckStatus.FAIL,
            summary=f"Found {corrupt_rows} embedding row(s) with invalid dimensions or BLOB length.",
            remediation="Clear corrupted rows from `embeddings` and run `jobbot run` to re-sync.",
        )

    mixed_groups = conn.execute(
        """
        SELECT kind, COALESCE(model_id, '<legacy>') AS model_key, COUNT(DISTINCT dimensions) AS dim_count
        FROM embeddings
        GROUP BY kind, COALESCE(model_id, '<legacy>')
        HAVING COUNT(DISTINCT dimensions) > 1
        """
    ).fetchall()
    if mixed_groups:
        labels = ", ".join(f"{row['kind']}({row['model_key']})" for row in mixed_groups)
        return DoctorCheck(
            name="embedding_store",
            status=CheckStatus.FAIL,
            summary=f"Mixed embedding vector dimensions stored for {labels}.",
            remediation="Delete inconsistent `embeddings` rows and run `jobbot run` to re-sync.",
        )

    expected_model_id = _expected_embedding_model_id(embedding_config)
    base_model_id = f"{embedding_config.provider}:{embedding_config.model}"
    if embedding_config.dimensions is not None:
        mismatched = conn.execute(
            """
            SELECT DISTINCT dimensions FROM embeddings
            WHERE model_id IN (?, ?) AND dimensions != ?
            """,
            (expected_model_id, base_model_id, embedding_config.dimensions),
        ).fetchall()
        if mismatched:
            found_dims = ", ".join(str(row["dimensions"]) for row in mismatched)
            return DoctorCheck(
                name="embedding_store",
                status=CheckStatus.FAIL,
                summary=(
                    f"Stored dimensions ({found_dims}) conflict with configured "
                    f"providers.embedding.dimensions={embedding_config.dimensions} "
                    f"for {base_model_id}."
                ),
                remediation=(
                    "Update `providers.embedding.dimensions` in config or clear stale "
                    "`embeddings` rows and re-sync via `jobbot run`."
                ),
            )

    total_rows = int(conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0])
    if total_rows == 0:
        return DoctorCheck(
            name="embedding_store",
            status=CheckStatus.WARN,
            summary="EmbeddingStore schema valid (0 vectors stored).",
            remediation="Run `jobbot run` to sync Master Profile embeddings.",
        )

    active_rows = conn.execute(
        "SELECT dimensions FROM embeddings WHERE model_id = ?",
        (expected_model_id,),
    ).fetchall()
    if not active_rows:
        stored_models = sorted(
            {
                str(row["model_id"] or "<legacy>")
                for row in conn.execute("SELECT DISTINCT model_id FROM embeddings").fetchall()
            }
        )
        return DoctorCheck(
            name="embedding_store",
            status=CheckStatus.WARN,
            summary=(
                f"Stored embeddings ({total_rows} vectors) belong to {', '.join(stored_models)}, "
                f"not configured {expected_model_id}."
            ),
            remediation="Run `jobbot run` to sync embeddings for the active provider model.",
        )

    active_dims = int(active_rows[0]["dimensions"])
    return DoctorCheck(
        name="embedding_store",
        status=CheckStatus.PASS,
        summary=(
            f"EmbeddingStore consistent ({len(active_rows)}/{total_rows} vectors, "
            f"{active_dims} dims, model={expected_model_id})"
        ),
    )


def _check_sqlite_state(config: JobBotConfig) -> tuple[DoctorCheck, DoctorCheck]:
    db_path = config.db_path
    if db_path.is_dir():
        err = f"Configured db_path points to a directory instead of a SQLite file: {db_path}"
        remed = "Set `db_path` (or `--db-path`) to a SQLite file path."
        return (
            DoctorCheck("sqlite_queue", CheckStatus.FAIL, err, remed),
            DoctorCheck("embedding_store", CheckStatus.FAIL, err, remed),
        )

    if not db_path.exists():
        for ancestor in db_path.parents:
            if ancestor.exists() and not ancestor.is_dir():
                err = f"Cannot create SQLite database at {db_path}: parent {ancestor} is a file."
                remed = "Choose a valid directory for `db_path`."
                return (
                    DoctorCheck("sqlite_queue", CheckStatus.FAIL, err, remed),
                    DoctorCheck("embedding_store", CheckStatus.FAIL, err, remed),
                )
        return (
            DoctorCheck(
                name="sqlite_queue",
                status=CheckStatus.WARN,
                summary=f"SQLite database not yet initialized at {db_path}.",
                remediation="Run `jobbot discover` or `jobbot run` to create the queue database.",
            ),
            DoctorCheck(
                name="embedding_store",
                status=CheckStatus.WARN,
                summary=f"SQLite embedding database not yet initialized at {db_path}.",
                remediation="Run `jobbot run` to initialize and sync profile embeddings.",
            ),
        )

    try:
        with _open_readonly_sqlite(db_path) as conn:
            table_rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
            tables = {str(row["name"]) for row in table_rows}
            queue_check = _check_queue_schema(conn, tables)
            emb_check = _check_embedding_schema(conn, tables, config.providers.embedding)
            return queue_check, emb_check
    except (sqlite3.DatabaseError, OSError) as exc:
        logger.warning("Doctor SQLite check failed at %s: %s", db_path, exc, exc_info=True)
        err = f"SQLite database unreadable or corrupt at {db_path}: {exc}"
        remed = "Verify `db_path` points to a valid SQLite file or move the corrupted file aside."
        return (
            DoctorCheck("sqlite_queue", CheckStatus.FAIL, err, remed),
            DoctorCheck("embedding_store", CheckStatus.FAIL, err, remed),
        )


async def _check_chromium(
    *,
    playwright_factory: AsyncPlaywrightFactory | None = None,
) -> DoctorCheck:
    start = time.perf_counter()
    try:
        async with open_headless_chromium(playwright_factory=playwright_factory):
            pass
    except ChromiumNotInstalledError as exc:
        return DoctorCheck(
            name="chromium",
            status=CheckStatus.FAIL,
            summary=str(exc),
            remediation="Run `playwright install chromium` (or `./scripts/install-chromium.sh`).",
        )
    except Exception as exc:
        logger.exception("Doctor Chromium check failed unexpectedly: %s", exc)
        return DoctorCheck(
            name="chromium",
            status=CheckStatus.FAIL,
            summary=f"Playwright Chromium launch failed: {type(exc).__name__}: {exc}",
            remediation=(
                "Verify Playwright dependencies and run `playwright install chromium` "
                "(or `./scripts/install-chromium.sh`)."
            ),
        )
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    return DoctorCheck(
        name="chromium",
        status=CheckStatus.PASS,
        summary="Playwright headless Chromium launched and closed cleanly",
        latency_ms=elapsed_ms,
    )


class _DoctorLLMProbe(BaseModel):
    """Minimal schema for verifying structured JSON-mode LLM responses."""

    ok: bool


def _provider_remediation(
    stage: str,
    provider: str,
    model: str,
    api_key_env: str | None,
) -> str:
    if provider == "ollama":
        return (
            f"Ensure Ollama is running (`ollama serve`), model `{model}` is pulled "
            f"(`ollama pull {model}`), and `providers.{stage}.base_url` is reachable."
        )
    env_hint = api_key_env or ("ANTHROPIC_API_KEY" if provider == "anthropic" else "OPENAI_API_KEY")
    return (
        f"Verify `{env_hint}` is exported in your environment, `providers.{stage}.base_url` "
        f"is reachable, and model `{model}` supports JSON responses."
    )


def _stored_dimensions_for_model(db_path: Path, model_id: str) -> set[int]:
    if not db_path.is_file():
        return set()
    try:
        with _open_readonly_sqlite(db_path) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'embeddings'"
            ).fetchone()
            if has_table is None:
                return set()
            rows = conn.execute(
                "SELECT DISTINCT dimensions FROM embeddings WHERE model_id = ?",
                (model_id,),
            ).fetchall()
            return {int(row["dimensions"]) for row in rows}
    except (sqlite3.DatabaseError, OSError):
        return set()


async def _probe_embedding_provider(
    config: JobBotConfig,
    client: httpx.AsyncClient,
) -> DoctorCheck:
    emb_cfg = config.providers.embedding
    start = time.perf_counter()
    try:
        provider = build_embedding_provider(emb_cfg, client)
        vector = await provider.embed_text("jobbot doctor health check")
    except ProviderError as exc:
        return DoctorCheck(
            name="provider:embedding",
            status=CheckStatus.FAIL,
            summary=f"Embedding probe failed ({emb_cfg.provider}:{emb_cfg.model}): {exc}",
            remediation=_provider_remediation(
                "embedding", emb_cfg.provider, emb_cfg.model, emb_cfg.api_key_env
            ),
        )
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    dims = len(vector)

    if emb_cfg.dimensions is not None and dims != emb_cfg.dimensions:
        return DoctorCheck(
            name="provider:embedding",
            status=CheckStatus.FAIL,
            summary=(
                f"Embedding probe returned {dims} dims for {provider.model_id}, "
                f"expected configured dimensions={emb_cfg.dimensions}."
            ),
            remediation=(
                "Align `providers.embedding.dimensions` in config with the model's output "
                "dimension and re-sync embeddings."
            ),
            latency_ms=elapsed_ms,
        )

    stored_dims = _stored_dimensions_for_model(config.db_path, provider.model_id)
    if stored_dims and stored_dims != {dims}:
        return DoctorCheck(
            name="provider:embedding",
            status=CheckStatus.FAIL,
            summary=(
                f"Embedding probe returned {dims} dims for {provider.model_id}, "
                f"but EmbeddingStore has {sorted(stored_dims)}."
            ),
            remediation="Clear mismatched rows in `embeddings` and run `jobbot run` to re-sync.",
            latency_ms=elapsed_ms,
        )

    return DoctorCheck(
        name="provider:embedding",
        status=CheckStatus.PASS,
        summary=f"{provider.model_id} reachable (dimensions={dims})",
        latency_ms=elapsed_ms,
    )


async def _probe_llm_provider(
    stage: str,
    llm_config: LLMProviderConfig,
    client: httpx.AsyncClient,
) -> DoctorCheck:
    check_name = f"provider:{stage}"
    start = time.perf_counter()
    try:
        llm = build_llm_client(llm_config, client)
        result = await llm.generate_json(
            'Reply with valid JSON matching {"ok": true}.',
            _DoctorLLMProbe,
            system_prompt="You are a diagnostic health check. Return JSON only.",
        )
    except ProviderError as exc:
        return DoctorCheck(
            name=check_name,
            status=CheckStatus.FAIL,
            summary=f"{stage} LLM probe failed ({llm_config.provider}:{llm_config.model}): {exc}",
            remediation=_provider_remediation(
                stage, llm_config.provider, llm_config.model, llm_config.api_key_env
            ),
        )
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    return DoctorCheck(
        name=check_name,
        status=CheckStatus.PASS,
        summary=f"{llm.model_id} reachable (json_mode=ok, ok={result.ok})",
        latency_ms=elapsed_ms,
    )


async def _probe_providers(
    config: JobBotConfig,
    client: httpx.AsyncClient,
) -> list[DoctorCheck]:
    return [
        await _probe_embedding_provider(config, client),
        await _probe_llm_provider("matching", config.providers.matching, client),
        await _probe_llm_provider("tailoring", config.providers.tailoring, client),
    ]


def _source_label(source_cfg: SourceConfig) -> str:
    if source_cfg.name:
        return source_cfg.name
    if isinstance(source_cfg, GreenhouseSourceConfig):
        return f"greenhouse:{source_cfg.board_token}"
    if isinstance(source_cfg, LeverSourceConfig):
        return f"lever:{source_cfg.site}"
    if isinstance(source_cfg, AshbySourceConfig):
        return f"ashby:{source_cfg.board_name}"
    if isinstance(source_cfg, RssSourceConfig):
        return source_cfg.name
    if isinstance(source_cfg, JobSpySourceConfig):
        return f"jobspy:{','.join(source_cfg.sites)}"
    return "unknown"


async def _probe_sources(
    config: JobBotConfig,
    client: httpx.AsyncClient,
    *,
    timeout: float,
) -> list[DoctorCheck]:
    enabled_sources = [src for src in config.sources if src.enabled]
    if not enabled_sources:
        return [
            DoctorCheck(
                name="sources",
                status=CheckStatus.WARN,
                summary="No enabled Job Sources configured.",
                remediation="Add or enable at least one entry in `sources` inside config.",
            )
        ]

    checks: list[DoctorCheck] = []
    for src_cfg in enabled_sources:
        label = _source_label(src_cfg)
        check_name = f"source:{label}"
        start = time.perf_counter()
        try:
            result = await probe_source(src_cfg, client, timeout=timeout)
        except JobSpyNotInstalledError as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            checks.append(
                DoctorCheck(
                    name=check_name,
                    status=CheckStatus.FAIL,
                    summary=str(exc),
                    remediation="Install the optional extra with `pip install -e '.[jobspy]'`.",
                    latency_ms=elapsed_ms,
                )
            )
            continue
        except httpx.HTTPStatusError as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            checks.append(
                DoctorCheck(
                    name=check_name,
                    status=CheckStatus.FAIL,
                    summary=f"{src_cfg.type} HTTP {exc.response.status_code} ({exc.request.url})",
                    remediation=(
                        f"Verify `{src_cfg.type}` source configuration ({label}) and confirm "
                        "the public board or feed endpoint is accessible."
                    ),
                    latency_ms=elapsed_ms,
                )
            )
            continue
        except Exception as exc:
            logger.exception(
                "Doctor source probe failed for %s (%s): %s",
                label,
                src_cfg.type,
                exc,
                extra={"source": label},
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            checks.append(
                DoctorCheck(
                    name=check_name,
                    status=CheckStatus.FAIL,
                    summary=f"{src_cfg.type} probe failed: {type(exc).__name__}: {exc}",
                    remediation=(
                        f"Check network connectivity and `{src_cfg.type}` source settings "
                        f"for {label}."
                    ),
                    latency_ms=elapsed_ms,
                )
            )
            continue

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        unit = "posting" if result.posting_count == 1 else "postings"
        checks.append(
            DoctorCheck(
                name=check_name,
                status=CheckStatus.PASS,
                summary=f"{result.source_type} HTTP {result.status_code} ({result.posting_count} {unit})",
                latency_ms=elapsed_ms,
            )
        )
    return checks


async def run_doctor(
    config: JobBotConfig,
    *,
    check_providers: bool = False,
    check_sources: bool = False,
    http_client: httpx.AsyncClient | None = None,
    playwright_factory: AsyncPlaywrightFactory | None = None,
    timeout: float = 15.0,
) -> DoctorReport:
    """Execute environment and configuration preflight checks for a loaded JobBotConfig."""
    queue_check, embedding_check = _check_sqlite_state(config)
    chromium_check = await _check_chromium(playwright_factory=playwright_factory)
    checks: list[DoctorCheck] = [
        DoctorCheck(
            name="config",
            status=CheckStatus.PASS,
            summary=(
                f"Configuration valid (workspace={config.workspace_dir}, "
                f"sources={len(config.sources)})"
            ),
        ),
        _check_master_profile(config.profile_path),
        queue_check,
        embedding_check,
        chromium_check,
    ]
    if check_providers or check_sources:
        if http_client is not None:
            if check_providers:
                checks.extend(await _probe_providers(config, http_client))
            if check_sources:
                checks.extend(await _probe_sources(config, http_client, timeout=timeout))
        else:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as owned_client:
                if check_providers:
                    checks.extend(await _probe_providers(config, owned_client))
                if check_sources:
                    checks.extend(await _probe_sources(config, owned_client, timeout=timeout))
    return DoctorReport(checks=tuple(checks))


async def doctor_from_config_path(
    config_path: Path | None = None,
    *,
    db_path: Path | None = None,
    artifacts_dir: Path | None = None,
    sandbox_dir: Path | None = None,
    sandbox_db: Path | None = None,
    check_providers: bool = False,
    check_sources: bool = False,
    http_client: httpx.AsyncClient | None = None,
    playwright_factory: AsyncPlaywrightFactory | None = None,
    timeout: float = 15.0,
) -> DoctorReport:
    """Load JobBotConfig from disk and execute `jobbot doctor` preflight checks."""
    resolved_path = resolve_config_path(config_path)
    try:
        config = load_config(
            config_path,
            db_path=db_path,
            artifacts_dir=artifacts_dir,
            sandbox_dir=sandbox_dir,
            sandbox_db=sandbox_db,
        )
    except ConfigValidationError as exc:
        chromium_check = await _check_chromium(playwright_factory=playwright_factory)
        return DoctorReport(
            checks=(
                DoctorCheck(
                    name="config",
                    status=CheckStatus.FAIL,
                    summary=str(exc),
                    remediation=(
                        f"Copy `jobbot.config.example.json` to `{resolved_path}` "
                        "or pass `--config <path>` with a valid configuration JSON."
                    ),
                ),
                chromium_check,
            )
        )
    return await run_doctor(
        config,
        check_providers=check_providers,
        check_sources=check_sources,
        http_client=http_client,
        playwright_factory=playwright_factory,
        timeout=timeout,
    )


def format_doctor_report(report: DoctorReport) -> str:
    """Format a DoctorReport as a structured PASS/WARN/FAIL checklist."""
    lines: list[str] = []
    for item in report.checks:
        tag = item.status.value.upper()
        latency_suffix = f" ({item.latency_ms:.1f} ms)" if item.latency_ms is not None else ""
        lines.append(f"[{tag}] {item.name}: {item.summary}{latency_suffix}")
        if item.remediation:
            lines.append(f"  Remediation: {item.remediation}")

    lines.append(
        f"Summary: {report.passed_count} passed, {report.warn_count} warned, {report.fail_count} failed"
    )
    return "\n".join(lines)
