# Local asyncio runtime with SQLite-backed durable queue

JobBot requires persistent local browser sessions and manual CAPTCHA intervention, which stateless cloud runners (GitHub Actions) break and distributed stacks (Celery/Redis/Docker) overcomplicate for a single user. We decided to run all pipeline stages inside a single-machine Python `asyncio` runtime backed by a durable SQLite queue, trading horizontal multi-host scaling for zero-broker operational simplicity and seamless local browser handoff.
