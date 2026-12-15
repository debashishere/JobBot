# 19: `python-jobspy` `Job Source` adapter (optional extra)

**What to build:** Implement an optional `python-jobspy` `Job Source` adapter conforming to the shared `Job Source` protocol from `#03`, packaged under an optional `[project.optional-dependencies]` `jobspy` extra in `pyproject.toml` so `CONTEXT.md` source coverage is complete without forcing `python-jobspy` on minimal installs.

**Blocked by:** 03: Direct ATS & RSS Job Source discovery (`jobbot discover`)

**Status:** done

- [x] Adds `[project.optional-dependencies] jobspy = [...]` in `pyproject.toml` and fails with a clear, actionable installation message only if a `jobspy` source is configured without the extra installed.
- [x] `JobSpySource` implements the shared `Job Source` protocol, mapping query/location/site parameters into canonical `Job Listing` records (including `location`, `work_mode`, and salary metadata when present).
- [x] Executes blocking `jobspy.scrape_jobs` calls via `asyncio.to_thread` so `Discovery Runner` concurrency and per-source error isolation remain non-blocking.
- [x] Verified with unit tests mocking `jobspy.scrape_jobs` and confirming cross-source deduplication against direct ATS sources in `DurableJobQueue`.
