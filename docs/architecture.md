# Architecture

## Request and data flow

The React/Vite dashboard calls the FastAPI service. The browser never calls employer ATS APIs directly. Backend adapters fetch public job-board JSON, validate provider response shapes, normalize source-specific fields, and persist complete successful snapshots. Each vacancy retains its ATS provider, board identifier, external identifier, source URL, employer posting URL, and fetch timestamp.

```text
Employer ATS public API -> provider adapter -> normalized snapshot -> SQLAlchemy -> SQLite / PostgreSQL
                                              |                                  |
                                              +-> sync run status                +-> authenticated API -> dashboard
```

Adapters support Greenhouse, Ashby, and Lever, including Lever pagination. They use bounded timeouts and retry network errors, 429, and server errors. A failed fetch changes only its sync-run record; an empty but valid full snapshot closes formerly open records for that board. Upserts use employer + source job ID, and the dashboard labels live records separately from development fixtures.

## Storage and migrations

SQLAlchemy models define profiles and separately sourced candidate facts, evidence, employers, configured ATS boards, jobs and source history, application records/events/answers, tasks, approvals, referrals, follow-ups, provider usage, and sync runs. Alembic is the schema migration mechanism. SQLite remains the local default; `DATABASE_URL` selects PostgreSQL for a hosted deployment. Legacy `CAREEROPS_DB` still selects a local SQLite path. The initial migration creates missing tables and adopts the previous SQLite jobs/facts shape without deleting its records.

Authenticated assistant conversations and messages use owner-scoped tables added by migration `0004_ai_conversations`. The assistant reads fixed SQL queries with row and character bounds, excludes direct identifiers and sensitive profile fields, and never gives model output a database execution path. OpenRouter calls share the daily 20-request and 20,000-reserved-token budget.

SQLite integration tests run on per-test databases. The PostgreSQL dialect is configured through psycopg and uses connection pre-ping/recycling. A real Neon connection is needed to validate a hosted database; no hosted database credentials are present in this repository.

## Profile and eligibility

Candidate facts store JSON values plus source, verification state, and last-updated time. The profile editor makes clear that “self-confirmed” is the candidate's declaration, not independent document review. Eligibility is deterministic: explicit supported minimum-years requirements can rule a candidate out only when a verified years fact exists; unsupported, ambiguous, or missing requirements remain unknown. Verified skills can be listed as evidence-backed overlap. No model decides candidate facts.

Job description text is external, untrusted input. It is rendered as text and is never interpreted as instructions by the eligibility code. Optional OpenRouter interpretation receives job text only; candidate facts and deterministic eligibility stay outside the model. The provider key remains server-side, the model is pinned to `openrouter/free`, paid fallbacks are disabled, and the daily budget reserves up to 20 requests and 20,000 estimated tokens. Failure does not write application state.

## Authentication and application boundary

Production requires an access-password scrypt hash and a signed-session secret. Login returns a time-limited bearer token, private API routes require it, and login attempts are rate-limited in process. Health/readiness and login are public. CORS origins are explicitly configured. One owner password gate is appropriate for a single-user competition deployment; it is not multi-user identity management, account recovery, or a full enterprise identity system.

Application drafts persist verified evidence claims, missing-information tasks, notes, follow-up dates, and workflow events. Idempotency keys prevent duplicate drafts for the same job. Only a ready-for-review draft can be handed off; a candidate cannot report submission until after handoff and must provide an HTTPS source and reference. Candidate reports remain explicitly unverified. ATS form filling, submission, and LinkedIn activity are not automated.

## Current limits

- OpenRouter is optional; no candidate profile is sent externally. Only the job description is sent after an explicit user action.
- Profile verification is self-attestation only.
- Eligibility currently handles explicit years-of-experience requirements and verified skill overlap conservatively; it does not claim full legal/work-authorization analysis.
- Boards are a small editable sample, and employers can close vacancies at any time.
- Hosted PostgreSQL and public deployment need deployment-specific credentials and a live smoke check.
