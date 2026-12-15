# Never auto-retry crashed Submission claims

Crash recovery on startup can safely requeue stale `MATCHING` and `TAILORING` claims because those stages are idempotent, whereas `SUBMISSION` triggers irreversible external HTTP/form side effects on employer ATS portals. We decided that stale or failed `SUBMISSION` records must never be auto-requeued—requiring explicit human inspection before any retry—while storing confirmation screenshots (`confirmation.png`) and metadata in `submission_outcome` to prevent accidental double-submissions.
