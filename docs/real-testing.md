# Real-Data Sandbox Testing & Golden Evaluation Checklist

Use this smoke flow to validate **JobBot** end-to-end against real public ATS boards (Greenhouse, Lever, Ashby, RSS) and real embedding/LLM providers in complete isolation from production workspace state before enabling live submissions.

---

## Sandbox Isolation Modes

- `--sandbox-db <path/to/sandbox.sqlite3>`: Isolates the SQLite queue/embeddings DB at `<path>`, tailored artifacts at `<parent>/<stem>-artifacts/`, and Playwright browser profile at `<parent>/<stem>-browser-profile/`.
- `--sandbox-dir <dir>`: Isolates all three under `<dir>/jobbot.sqlite3`, `<dir>/artifacts/`, and `<dir>/browser-profile/`.
- `jobbot eval`: Automatically defaults to `.jobbot/sandbox/` when neither `--sandbox-db` nor `--sandbox-dir` (nor `--db-path`/`--artifacts-dir`) is provided, so production `.jobbot/` state is never modified.

---

## Step-by-Step Smoke Flow

### 1. Environment & Provider Preflight (`jobbot doctor`)

Verify configuration, `Master Profile` integrity, SQLite health, Chromium launch, provider JSON-mode + embedding dimensions, and read-only ATS board connectivity before running the pipeline:

```bash
jobbot --config jobbot.config.json --sandbox-db .jobbot/sandbox-eval.sqlite3 doctor --check-providers --check-sources
```

Confirm:
- `[PASS]` on `config`, `master_profile`, and `chromium`.
- `[PASS]` on embedding dimensions and LLM JSON-mode probes.
- `[PASS]` HTTP 200 and non-zero sample postings on each enabled Greenhouse, Lever, Ashby, and RSS source.

### 2. Bounded Sandbox Run & Golden Evaluation (`jobbot eval` / sandbox `jobbot run`)

Run a bounded real-board evaluation (`--limit` postings per source) to measure stage latencies, LLM call counts, `Hard Constraints` rejection breakdown, `EmbeddingStore` pre-filter pass rate, `Provenance Checker` fallback rate, and 1-page PDF verification pass rate:

```bash
jobbot --config jobbot.config.json --sandbox-db .jobbot/sandbox-eval.sqlite3 eval --limit 3
```

*(Alternatively, run `jobbot --config jobbot.config.json --sandbox-db .jobbot/sandbox-eval.sqlite3 run --limit 3` for raw stage execution without writing `eval_report.json`.)*

Inspect the generated report (`eval_report.json` or `<stem>-eval_report.json`) and queue state:

```bash
jobbot --config jobbot.config.json --sandbox-db .jobbot/sandbox-eval.sqlite3 status
jobbot --config jobbot.config.json --sandbox-db .jobbot/sandbox-eval.sqlite3 show <application_id>
```

### 3. Human-in-the-Loop Approval Gate (`jobbot review`)

Review each `AWAITING_APPROVAL` dossier, press `o` to open `resume.pdf` and `cover_letter.pdf` in Preview to verify visual layout and 1-page fit, check any provenance fallback warnings, and approve (`a`) or skip (`s`):

```bash
jobbot --config jobbot.config.json --sandbox-db .jobbot/sandbox-eval.sqlite3 review
```

### 4. Browser Form-Fill Dry-Run (`jobbot submit --stop-before-submit`)

Run Stage 5 in a real headed Chromium window with `--stop-before-submit` so `ATSSubmitter` fills fields, uploads `resume.pdf` and `cover_letter.pdf`, pauses before clicking Submit, captures `pre_submit.png`, and returns applications to `PENDING_SUBMISSION`:

```bash
jobbot --config jobbot.config.json --sandbox-db .jobbot/sandbox-eval.sqlite3 submit --stop-before-submit --limit 2
```

Open and visually inspect `<sandbox-artifacts>/<application_id>/pre_submit.png` to verify:
- Name, email, phone, location, and portfolio/GitHub/LinkedIn fields are populated accurately.
- `resume.pdf` and `cover_letter.pdf` (or cover letter text) are attached cleanly.
- Screening questions and EEO answers match `master_profile.json` with no unexpected blanks or mis-selected radios/dropdowns.

---

## Pre-Live-Submission Sign-Off Checklist

Complete every check before running `jobbot submit` without `--stop-before-submit`:

- [ ] `jobbot doctor --check-providers --check-sources` exits `0` with no `[FAIL]` checks.
- [ ] Golden `eval_report.json` shows `pdf_verification.pass_rate == 1.0`, acceptable `provenance.fallback_rate`, and expected `hard_constraints.breakdown`.
- [ ] `resume.pdf` and `cover_letter.pdf` opened in Preview (`jobbot review`) render cleanly in white/black on a single page with verified metrics preserved verbatim.
- [ ] `jobbot submit --stop-before-submit` completed with `submitted=0` and `pre_submit.png` visually verified for every target ATS adapter (Greenhouse, Lever, Ashby).
- [ ] Production `.jobbot/jobbot.sqlite3` and `.jobbot/artifacts/` remain untouched during sandbox testing.
