# In-process single-run asyncio manager with SSE over subprocesses

Running `discover`, `run`, or `submit` in separate CLI subprocesses from `jobbot ui` would create competing SQLite connections, unstructured stdout log parsing, and awkward Playwright browser-session lifecycle management. We chose an in-process `asyncio` run manager inside `jobbot ui` guarded by a single-active-run lock that streams structured events over SSE (`/api/events`), ensuring one `DurableJobQueue` connection and safe headed Playwright handoff.
