# 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`)

**What to build:** Update `pyproject.toml` with runtime/dev dependencies and the `jobbot` CLI entrypoint, implement a validated `JobBotConfig` loader with an example config file, and create the shared `typer` CLI router (`src/jobbot/cli.py`) so downstream commands plug in without conflicts.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] `pyproject.toml` declares required runtime dependencies (`numpy`, `httpx`, `pydantic`, `typer`, `rich`, `playwright`), defines pytest `integration` marker config, and registers `[project.scripts]` (`jobbot = "jobbot.cli:app"`).
- [x] `JobBotConfig` loads and validates workspace/DB/artifacts/browser-profile paths, per-stage `EmbeddingProvider`/`LLMClient` settings, `sources` config, `max_age_days`, matching thresholds (`min_embedding_similarity`, `min_fit_score`), and opt-in `auto_approve` allowlist rules, with clear validation errors on invalid values.
- [x] Supports `--config` path resolution (defaulting to a local project config path) plus DB/artifacts directory overrides for isolated sandbox runs.
- [x] A committed example configuration file (`jobbot.config.example.json`) passes `JobBotConfig` validation in automated tests.
- [x] `src/jobbot/cli.py` exposes the shared `typer` root app (`jobbot --help`) with clean subcommand registration hooks for `discover`, `review`, `submit`, `run`, `status`, `show`, `retry`, and `doctor`.
