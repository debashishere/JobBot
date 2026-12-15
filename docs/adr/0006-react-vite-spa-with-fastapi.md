# React TypeScript SPA served by local FastAPI API

JobBot's `Pipeline Cockpit` requires a stateful split-pane review workspace (live PDF and `confirmation.png` inspection, keyboard triage, and streaming run progress) while remaining a zero-config local tool (`0001`). We chose a React + TypeScript + Vite SPA served statically by a thin local FastAPI/Starlette API (`jobbot ui`) over server-rendered HTMX templates or a TUI, trading a Node build toolchain for type-safe client state and clean artifact rendering inside a single local command.
