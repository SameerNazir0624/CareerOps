# Free-tier deployment preparation

The repository contains configuration for Vercel (frontend), Render (API), and Neon (PostgreSQL). This configuration has not been deployed or verified against hosted accounts. Free-tier eligibility, limits, and sleep behavior can change; confirm current plans before creating services. Render documents that free web services sleep after 15 minutes idle and lose local files on restart, while Neon currently lists a $0 Free plan with per-project compute/storage/transfer limits and scale-to-zero. Vercel Hobby is intended for personal, non-commercial projects; check that its terms fit the competition use before deploying. [Render free service limits](https://render.com/docs/free), [Neon plan limits](https://neon.com/docs/introduction/plans), [Vercel Hobby plan](https://vercel.com/docs/plans/hobby). The Render free filesystem is ephemeral, so the application must use Neon for persistence.

## 1. Create Neon database

1. Create a Neon project and database in the Neon console.
2. Copy its pooled connection string from the dashboard and keep it private.
3. In Render, set `DATABASE_URL` to the string. The backend accepts `postgresql://`, `postgres://`, and `postgresql+psycopg://` forms and selects psycopg.
4. Use Neon’s pooled URL for the application and include `sslmode=require` if it is not already included. SQLAlchemy uses psycopg, pre-ping, a 3-connection pool with at most 2 overflow connections, and a 20-second pool wait.
5. The Render start command applies Alembic migrations before starting FastAPI. Check `/api/ready` after deployment.

No database URL is included in the repository. Local SQLite is the default without `DATABASE_URL`.

## 2. Create Render API

1. Create a Render web service from this repository and use the included `render.yaml` blueprint settings.
2. Add the Neon `DATABASE_URL` as a secret environment value.
3. Generate an access hash locally with `python scripts/create_access_hash.py`; set the resulting value as `CAREEROPS_ACCESS_PASSWORD_HASH` in Render.
4. Render generates `CAREEROPS_SESSION_SECRET` for the blueprint. Regenerate it if it may have been exposed; rotating it signs out sessions.
5. Set `CAREEROPS_CORS_ORIGINS` to the exact Vercel origin, such as `https://your-project.vercel.app`, with no trailing slash. Add local origins only when needed for development.
6. Confirm logs contain no migration or startup errors. Check `https://<render-host>/api/ready` returns ready.
7. Add `OPENROUTER_API_KEY` only as an optional Render secret if the assistant and job interpretation are enabled. Missing or exhausted free usage disables AI responses while the rest of CareerOps remains available.

The Render filesystem is not persistent. Do not remove `DATABASE_URL` or rely on its local SQLite path in production.

## 3. Create Vercel frontend

1. Import the repository in Vercel and set the project Root Directory to `frontend`.
2. Use `npm run build` as the build command and `dist` as the output directory; Vite framework preset is supported. The production build requires an absolute HTTPS `VITE_API_BASE`.
3. Set `VITE_API_BASE` to `https://<render-host>/api` before building. The Vercel rewrite sends frontend paths to `index.html` for SPA navigation and refresh.
4. Deploy the frontend and add its exact origin to Render's `CAREEROPS_CORS_ORIGINS`, then redeploy/restart the API.
5. Open the frontend URL, sign in with the configured password, refresh jobs, save one, and verify readiness/source status.

Only `VITE_API_BASE` belongs in frontend build variables. Vite variables are public in the compiled bundle; never place database credentials, passwords, session secrets, or provider keys there.

## 4. Verify OpenRouter and the assistant

Set `OPENROUTER_API_KEY` in the backend environment only. After local migrations have run, `python scripts/check_openrouter.py` sends one small request through the existing daily request/token budget, asks only for a fixed connection confirmation, and reports the returned model and usage without printing credentials. It makes no retries and uses `openrouter/free` with paid fallbacks disabled. Run the command only when you intend to use one request from the daily allowance.

The authenticated AI Assistant page reads a bounded set of current workspace rows. It sends those selected facts plus the question to OpenRouter. Candidate facts are excluded unless relevant profile fields are present, and are labeled as candidate-reported. Conversation records are stored in the configured database and belong to the single authenticated workspace owner.

## 5. Deployment checklist

- [ ] Neon connection string is present only in Render secret settings.
- [ ] Render is using PostgreSQL and `/api/ready` succeeds after migrations.
- [ ] Strong owner password hash and random session secret are configured.
- [ ] Exact frontend origin is configured for CORS.
- [ ] `CAREEROPS_SEED_FIXTURES=false` in production.
- [ ] Login works and unauthenticated profile/jobs/tasks requests return 401.
- [ ] Frontend can refresh configured employer sources and displays partial failures.
- [ ] Records survive an API restart.
- [ ] `OPENROUTER_API_KEY` is stored only in Render secret settings when AI is enabled.
- [ ] No secrets appear in source control or frontend assets.
- [ ] Open the final deployed URL and perform a real smoke check before claiming deployment success.

This repository does not deploy itself. No public deployment URL is currently configured.

## Environment-variable checklist

Set the following in the named host. Do not copy secret values into this repository.

| Host | Variable | Purpose |
| --- | --- | --- |
| Vercel | `VITE_API_BASE` | Public HTTPS Render API base ending in `/api` |
| Render | `CAREEROPS_ENV` | Set to `production` |
| Render | `CAREEROPS_SEED_FIXTURES` | Set to `false` |
| Render | `DATABASE_URL` | Private Neon pooled PostgreSQL URL with SSL enabled |
| Render | `CAREEROPS_ACCESS_PASSWORD_HASH` | Private scrypt hash created locally |
| Render | `CAREEROPS_SESSION_SECRET` | Private random signing secret with at least 32 characters |
| Render | `CAREEROPS_CORS_ORIGINS` | Exact Vercel HTTPS origin, with no trailing slash |
| Render, optional | `OPENROUTER_API_KEY` | Private provider credential for free-only AI features |
| Render | `PORT` | Supplied by Render and consumed by the start command |

The application does not need a `PORT` value entered manually. `.env.example` is for local development and safe variable names only. `VITE_API_BASE` is included in browser assets by Vite, so it must contain only the public API address.
