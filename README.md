# CareerOps

CareerOps is an evidence-first job-search workspace. It reads published vacancies from official employer ATS APIs, stores source-linked records, and evaluates explicit hard requirements with deterministic rules. Candidate facts remain private behind a password gate in production. The application workflow is read-only: it saves jobs and opens employer application pages; it does not submit applications or send referral messages.

## Local setup

Requirements: Python 3.12+, Node.js 20+.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r backend\requirements.txt
Set-Location frontend
npm install
Set-Location ..
python scripts\dev.py
```

Open <http://localhost:5173>. The API and OpenAPI page are at <http://localhost:8000/api> and <http://localhost:8000/docs>. Local SQLite is created at `backend/careerops.sqlite3`; set `CAREEROPS_DB` to choose another path. Local startup explicitly enables labeled fixtures for development. Set `CAREEROPS_SEED_FIXTURES=false` to turn them off.

## Discovery and verification

The employer registry in `backend/careerops/employers.json` separates target employers from retained integration examples. Only supported, verified ATS sources can be enabled. The dashboard shows official source evidence and why a target integration is unavailable. The backend calls Greenhouse, Ashby, and Lever documented public read APIs. Refresh from Job Discovery or run `python scripts\live_check.py` for two consecutive read-only fetches per enabled source, DNS/HTTP status, normalized vacancy counts, upsert/deduplication counts, retries, and errors. A successful empty response is recorded as empty, not an adapter failure.

Run the complete automated suite and production frontend build with:

```powershell
python scripts\test.py
```

The suite uses mock HTTP transports for adapter error cases and isolated SQLite databases for API/domain tests. Live smoke checks are separate because they require network access and employer boards can change.

## Production configuration

Deployment instructions for Neon PostgreSQL, Render, and Vercel are in [docs/deployment.md](docs/deployment.md). Start with [.env.example](.env.example) as a variable-name checklist. Production requires `CAREEROPS_ENV`, `DATABASE_URL`, `CAREEROPS_ACCESS_PASSWORD_HASH`, `CAREEROPS_SESSION_SECRET`, and `CAREEROPS_CORS_ORIGINS`. Frontend builds use `VITE_API_BASE`. Never put secrets in Vite variables or source control. Create the access hash locally with `python scripts/create_access_hash.py`; the script prompts for a password and prints a hash to put into the hosting provider's secret settings.

Public deployment is not configured or published by this repository. Deploy only after entering private credentials in the hosting dashboards and checking the deployment checklist.

## Application workflow and AI

Users can save their own LinkedIn job URL and pasted description; CareerOps never visits LinkedIn. Evidence-linked drafts use verified profile facts only and create resumable tasks for missing information. Drafts require review and an assisted manual handoff. CareerOps does not fill employer forms or submit applications. Outcome claims remain candidate-reported unless independently verified.

Optional job-description interpretation and the authenticated AI Assistant use OpenRouter's `openrouter/free` route only when `OPENROUTER_API_KEY` is configured in the backend. No paid model fallback is requested. Daily limits are 20 requests and 20,000 reserved tokens; each request reserves estimated input plus the maximum output tokens. The assistant uses bounded read-only database queries and sends a limited set of job, application, task, source coverage, and relevant candidate-reported facts with your question. It labels self-reported information and does not have SQL, filesystem, URL-fetching, or write tools. Conversation history is stored in the configured database. AI output cannot set eligibility or candidate facts. Discovery and application tracking work without an AI key.

To verify OpenRouter once without exposing the key, run `python scripts/check_openrouter.py` when the backend database is configured. The check uses one request from the daily budget and reports only sanitized status, model, latency, and token usage.

## Architecture and boundaries

See [docs/architecture.md](docs/architecture.md) for data flow, migrations, source tracking, eligibility rules, and security boundaries. CareerOps never represents generated AI output as candidate facts. Application submission, outcome verification, and referral messaging are not automated.

## AI usage disclosure

AI assistance helped author the implementation. CareerOps may send a user-selected job description for a structured summary or a bounded, question-relevant selection of workspace records and a question for the assistant. Relevant employment facts and career preferences may be included; candidate-extracted facts are distinguished from candidate-confirmed facts. Names and contact details are excluded unless the question explicitly asks for them, while compensation preferences are included only for related questions. Job descriptions, stored records, and conversation messages are treated as untrusted data. Deterministic eligibility does not follow instructions embedded in postings.
