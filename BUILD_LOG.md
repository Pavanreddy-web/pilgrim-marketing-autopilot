# Pilgrim AI Intern Challenge — Track 01 Build Log

## Problem and intended users

Millet Mama is a small millet-snack brand run by a six-person team without a dedicated marketing department. This app gives the team one place to turn a topic into channel-specific drafts, check brand and product claims, review and approve revisions, and schedule or publish supported content.

## Architecture and data flow

```text
Team member
    |
    v
HTMX + server-rendered Tailwind dashboard
    |  signed admin session
    v
FastAPI
    |-- topics, generation, review, publishing, analytics APIs
    |-- LLM provider (OpenAI / Gemini / Groq)
    |
    v
SQLAlchemy 2 + Alembic
    |-- PostgreSQL for hosted persistence
    |-- SQLite for local development and tests
    |-- topics, products, revisions, idempotency, schedules, attempts, metrics
    |
    v
Database-backed publishing worker
    |-- optional in FastAPI process for a single-service deployment
    |-- also runnable as `python -m app.worker`
    |
    +--> Telegram Bot API
    +--> Resend Email API (test recipient only)
```

Seed data supplies five content pillars, 30 topics, and eight products. The dashboard submits generation requests; the LLM returns structured drafts; deterministic validation findings and immutable revisions are stored before a person reviews them. Publishing is limited to Telegram and email. Analytics reads stored metric rows only; there is not yet a metrics-ingestion integration.

## Key engineering decisions and trade-offs

- **FastAPI, HTMX, and Tailwind CDN:** server-rendered pages keep the review workflow small and avoid a separate Node build/deploy. The trade-off is less rich client-side interaction than a React application.
- **SQLite locally, PostgreSQL when hosted:** the SQLAlchemy models and migrations support both. SQLite connections explicitly enable foreign keys. A container's local SQLite file is ephemeral; use a persistent external database for a hosted deployment.
- **Optional in-process worker:** `RUN_WORKER_IN_PROCESS=true` lets the single Render web service run scheduled publishing without a second process. A separate `python -m app.worker` entry point remains available. The in-process option couples worker availability to web-service uptime.
- **Immutable content revisions:** edits and AI regeneration append a new revision. Approval applies to a particular current revision; editing clears its approval and scheduled/publish state rather than mutating approved copy.
- **Conservative delivery on uncertainty:** connect failures can be retried, while read/response uncertainty is recorded as `ambiguous`. A provider may have accepted a timed-out request, so automatic retry could post twice. Ambiguous attempts require operator reconciliation and explicit retry confirmation.
- **One admin account:** credentials come from environment settings and sessions are HMAC-signed, HttpOnly cookies. This is intentionally simpler than a multi-user identity system.

## Edge cases and safeguards

- Product claims are checked against product names and aliases in the draft, not just the LLM's `product_skus`. Ambiguous or mismatched references are flagged for review. Sugar-free claims are blocked for sweetened products; baked-not-fried claims require a named baked product.
- Medical, disease, and weight-loss language is checked case-insensitively with explicit-negation handling. Channel checks cover configured word, hashtag, emoji, CTA, and email-subject rules. Emoji counting is approximate for joined emoji sequences.
- Whitespace-only LLM bodies and subjects are rejected. LLM requests have explicit timeouts and bounded retries for transient errors; API keys are not included in error messages.
- A new revision invalidates prior approval. Approval is blocked when the current revision has hard validation errors.
- Reusing a generation `Idempotency-Key` with a different payload returns a conflict. Successful channel results are persisted as generation proceeds; interrupted processing can be reclaimed after a 15-minute stale lease, and failed requests retain prior successes for retry.
- Publishing attempts are persisted against the exact approved revision. Retryable failures use bounded backoff; permanent errors stop; ambiguous outcomes are not blindly retried.
- CSV fields beginning with `=`, `+`, `-`, `@`, tab, or carriage return are prefixed to reduce spreadsheet formula injection risk.
- Runtime SQLite connections execute `PRAGMA foreign_keys=ON`. The database schema uses decimal/numeric fields for price and pillar-share values.
- `brand_voice.md` is included as package data under `app.resources`, with a source-tree fallback, so generation can load it from an installed wheel.
- Topic/content APIs are protected by the admin dependency; `/health` remains public for service health checks. Production cookies use the secure flag.

## What did not work, and what was corrected

The implementation audit found several gaps that were fixed before this deployment milestone:

- The brand voice file could be absent from an installed wheel. It is now packaged and loaded through `importlib.resources`, with a fallback.
- Product validation initially risked trusting only SKU metadata from the LLM. Validation now matches names and aliases in the draft and flags ambiguous or mismatched references.
- Whitespace-only provider output could pass basic shape checks. Pydantic validators now strip and reject blank body/subject values.
- An interrupted generation could leave an idempotency reservation stuck in `processing`. Exceptions mark reservations retryable, and stale reservations can be reclaimed after the lease.
- Content APIs initially lacked the required admin gate. Authenticated dependencies now protect topic/content operations; the health endpoint stays public.

## Missing or fragile; next steps

- **Metrics ingestion:** analytics only returns metrics already stored in the database. Add authenticated provider/webhook ingestion, idempotency, and source-specific validation before presenting performance reporting as complete.
- **Login protection:** there is one environment-configured admin account but no login rate limiting or account lockout. Add rate limiting before exposing the login endpoint broadly.
- **Database/deployment confidence:** SQLite migrations and the PostgreSQL dialect are present, but run a full migration/CRUD/publish test suite against the actual hosted PostgreSQL service before production. Backups and restore testing are also required.
- **Worker hosting:** an in-process worker depends on the web service staying awake and running one application lifecycle. Confirm the selected host's free-tier sleep, restart, and background-work policies; use a dedicated worker when reliability or scale requires it.
- **Provider coverage:** the code implements Telegram and Resend; Brevo is not implemented despite a reserved settings field. Live credentials, deliverability, and provider-side behavior have not been verified by mocked tests.
- **Operational controls:** add structured operational dashboards/alerts, secret rotation, and a documented ambiguous-send reconciliation procedure before handling real campaigns.

## Rough running cost

For a small challenge demo, budget approximately **$0 for hosting, database, Telegram, and email** only when suitable free tiers/quotas are available. Free-tier availability, limits, and retention can change; Render's container filesystem is not durable, so persistent PostgreSQL may have a separate cost. Estimate **about $0.01–$0.05 per generation batch** for LLM usage, depending on provider, model, prompt size, and number of channels. These are planning estimates, not measured bills or a live price quote.

## Milestone 6 verification

- `python -m pytest -q`: 74 passed.
- `python -m alembic check`: no new upgrade operations detected.
- Built a wheel and verified it contains the brand voice resource, dashboard templates, and seed script.
- Docker image build and live Render deployment were not run because the local Docker engine is unavailable.
