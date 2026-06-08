# Deployment & local development

## Process model

Two long-running services plus scheduled cron, all from the `backend/` directory:

| Process | Command | Purpose |
|---|---|---|
| `web` | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` | FastAPI API + OAuth + webhooks |
| `worker` | `python -m app.jobs.worker` | Drains the Postgres job queue |
| `cron` | (later) poll backstop + push-channel renewal | Phase 2/3 |

Process types are declared in `backend/Procfile`. The `web` service also runs
`alembic upgrade head` on deploy (see `backend/railway.json`).

## Railway setup

1. Create a Postgres plugin; it injects `DATABASE_URL` (coerced to the async psycopg
   driver in `app/core/config.py`).
2. Create two services from this repo, both rooted at `backend/`:
   - **web** — start command from `railway.json` (migrates, then serves).
   - **worker** — start command `python -m app.jobs.worker`.
3. Set the environment variables from `.env.example` on both services (at minimum
   `DATABASE_URL`, `SECRET_KEY`, `PUBLIC_BASE_URL`, `FRONTEND_ORIGINS`).
4. (Phase 2) Add `GOOGLE_CLIENT_ID/SECRET` and register the redirect URI
   `${PUBLIC_BASE_URL}/api/auth/google/callback` in the GCP OAuth consent screen.

## Local development

```bash
# Postgres (any local instance works)
createdb crm

cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e .                      # or: pip install -e '.[dev]'
cp ../.env.example .env                # edit values

alembic upgrade head                   # create the schema

# Terminal 1 — web
uvicorn app.main:app --reload

# Terminal 2 — worker
python -m app.jobs.worker
```

## Verify the foundation (Phase 1)

```bash
curl localhost:8000/health           # {"status":"ok"}
curl localhost:8000/health/db        # {"status":"ok","db":"ok"}
curl -X POST localhost:8000/api/dev/enqueue-noop   # returns a job_id (status: queued)
# the worker logs "noop job <id> ran"; then:
curl localhost:8000/api/dev/jobs     # the job shows status: done
```
