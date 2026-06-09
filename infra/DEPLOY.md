# Deployment & local development

## Process model

Two long-running services plus scheduled cron, all from the `backend/` directory:

| Process | Command | Purpose |
|---|---|---|
| `web` | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` | FastAPI API + OAuth + webhooks |
| `worker` | `python -m app.jobs.worker` | Drains the Postgres job queue |
| `cron: poll` | `python -m app.jobs.cron poll` | Backstop: enqueue `gmail.sync` for all users |
| `cron: renew` | `python -m app.jobs.cron renew-channels` | Re-issue Gmail `watch` before channel expiry |

Process types are declared in `backend/Procfile`. The `web` service also runs
`alembic upgrade head` on deploy (see `backend/railway.json`).

## Gmail capture (Phase 2)

Capture is **push-enabled, layered on the poll/cursor engine** (the cursor is always the
source of truth; push and cron poll are just nudges).

1. **OAuth**: register the redirect URI `${PUBLIC_BASE_URL}/api/auth/google/callback` and
   set `GOOGLE_CLIENT_ID/SECRET`. Visit `/api/auth/google/login` to connect Gmail.
2. **Sync now / cursor engine**: `POST /api/sync/gmail` (or the cron `poll`) enqueues a
   `gmail.sync`. First run does a bounded full backfill (`newer_than:90d`) and anchors the
   `historyId`; later runs are incremental, with a 404 → full-sync fallback.
3. **Push (Pub/Sub)**: create a topic, grant `gmail-api-push@system.gserviceaccount.com`
   the Publisher role, and create a **push subscription** whose endpoint is
   `${PUBLIC_BASE_URL}/api/webhooks/google/gmail?token=${GOOGLE_PUBSUB_VERIFICATION_TOKEN}`.
   Set `GMAIL_PUBSUB_TOPIC` and call `POST /api/sync/gmail/watch` to register the channel.
4. **Renewal cron**: schedule `cron: renew` daily; it re-issues `watch` for channels within
   2 days of expiry.

## Calendar capture (Phase 3)

Same cursor-first model as Gmail, using `syncToken` (full-sync bootstrap bounded by a
90-day `timeMin`, then incremental `events.list`, with **410 → full re-sync** recovery).

1. **Sync now / cursor engine**: `POST /api/sync/calendar` (or cron `poll`) enqueues a
   `calendar.sync`. Events upsert into `raw_calendar_event` (they mutate); cancelled events
   are recorded but produce no interaction; attendees + organizer resolve into people/orgs.
2. **Push (channels)**: set `GOOGLE_CALENDAR_CHANNEL_TOKEN`, then `POST /api/sync/calendar/watch`
   registers an `events.watch` channel pointing at
   `${PUBLIC_BASE_URL}/api/webhooks/google/calendar`. The webhook verifies the
   `X-Goog-Channel-Token` header and syncs from the stored `syncToken` (delivery is a nudge).
   `cron: renew` re-registers channels before expiry (stopping the old one first).

Calendar `meeting` interactions appear in each person's history, and a meeting's resolved
attendees are the candidate set used for Phase 4 transcript-speaker resolution.

## Meetings via Recall.ai (Phase 4)

Capture runs in the `desktop/` Tauri host (Recall Desktop SDK, no bot joins the call);
the backend handles everything after upload.

1. **Webhook**: in the Recall webhooks dashboard, point a Svix endpoint at
   `${PUBLIC_BASE_URL}/api/webhooks/recall` and set `RECALL_WEBHOOK_SECRET` to its signing
   secret (`whsec_...`). The endpoint verifies the `webhook-id`/`webhook-timestamp`/
   `webhook-signature` headers over the raw body.
2. **Config**: set `RECALL_API_KEY` and `RECALL_API_BASE` (your region, e.g.
   `https://us-east-1.recall.ai`).
3. **Flow**: `sdk_upload.complete` / `transcript.done` → `recall.ingest` (lands
   `raw_recording`) → on confirmed transcript, `recall.process` (resolve speakers vs the
   calendar candidate set, write the `meeting` interaction) **and** `recall.purge_audio`.
4. **Audio lifecycle**: `recall.purge_audio` deletes the Recall media **only** when
   `transcript_status == done` and the transcript is stored, then stamps `audio_deleted_at`.
   Audio is never retained long-term (Granola posture).

The desktop app attaches `{ workspace_id, user_id }` recording metadata so the webhook can
map a recording back to its owner; see `desktop/README.md`.

## Resolution hardening (Phase 5)

- **Duplicate scan**: `POST /api/resolution/scan` (body `{auto_merge: bool}`) enqueues
  `resolution.scan`, which blocks trigram-similar people, scores each pair with the
  Fellegi-Sunter model, auto-merges the high band (reversibly) and queues the mid band.
  Run it after a sync, or on a cron.
- **Merge queue UI**: `/merge-candidates` — confirm (reversible merge), reject (suppresses
  re-suggestion), or undo a prior merge via `POST /api/merges/{id}/undo`.
- **Tuning knobs**: `resolution/scoring.py` (`PRIOR_MATCH`, per-feature m/u weights) and
  `resolution/decide.py` (`AUTO_THRESHOLD`, `CONFIRM_THRESHOLD`).
- **Enrichment**: set `HARMONIC_API_KEY`, then enqueue `enrich.organization` /
  `enrich.person`; results land in the `enrichment` JSONB column. No key → no-op.

## Intelligence & surfacing (Phase 6)

- **Semantic search**: needs the `vector` extension (in the 0001 baseline; Railway Postgres
  supports pgvector). Set `VOYAGE_API_KEY` for real embeddings (`voyage-3`, 1024-d) — with
  no key a deterministic non-semantic fallback runs so the infra works in dev/CI. Each
  interaction write enqueues `embed.raw`; query via `POST /api/search {query, k}`.
  Embedding dimension is fixed at `EMBEDDING_DIM` (1024) — changing it needs a migration.
- **Reconnect nudges**: `GET /api/nudges?days=30` (UI at `/nudges`) — stale relationships
  ranked oldest-first with an interaction-count strength.
- **Action items (Loop)**: `GET /api/action-items?status=open`, `PATCH /api/action-items/{id}`
  (UI at `/action-items`).
- **Intro tracker**: `GET/POST /api/intros`, `PATCH /api/intros/{id}`.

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

## Verify the email slice (Phase 2)

```bash
# With Postgres running and TEST_DATABASE_URL set, the slice is covered by:
TEST_DATABASE_URL=postgresql+psycopg://... pytest -q
#   tests/test_pipeline.py     extract -> resolve -> write, free-mail skip, idempotency
#   tests/test_sync_fallback.py expired historyId -> full re-sync recovery
#   tests/test_gmail_parse.py / test_normalize.py  pure parsing + normalization

# Live: connect Gmail, then POST /api/sync/gmail and watch people populate at /people.
```
