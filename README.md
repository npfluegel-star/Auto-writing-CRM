# Auto-Capture CRM

A CRM that **writes itself**. Email, calendar, and meeting transcripts are ingested
automatically, resolved to the right person and organization, and surfaced as interaction
history, action items, and reconnect nudges — with zero manual data entry.

The CRM tables are commodity; the value is the **ingestion + entity-resolution pipeline**.

## Architecture

Three logical layers in one Postgres database:

1. **Raw landing layer** — immutable, append-only, deduplicated on source-system IDs. The
   system of record for *what happened*. Reprocessable.
2. **Core CRM layer** — resolved, deduplicated, normalized data the UI reads. Every
   interaction carries a backpointer to the raw row it came from (the audit trail).
3. **Ops layer** — the plumbing: a Postgres-backed job queue and incremental-sync cursors.
   Orchestration is deterministic code; the LLM is called *inside* jobs for judgment only.

See `/root/.claude/plans/swirling-churning-narwhal.md` (the implementation plan) for the full
design and phased build sequence.

## Repository layout

```
/backend     FastAPI app, SQLAlchemy models, Alembic migrations, workers, integrations
/frontend    Next.js (App Router) UI
/desktop     Tauri + Recall.ai Desktop Recording SDK host (Phase 4)
/infra       Railway config, cron definitions, deploy docs
```

## Process model (Railway)

- **web** — FastAPI API service (`uvicorn app.main:app`).
- **worker** — always-on process draining the Postgres job queue (`python -m app.jobs.worker`).
- **cron** — scheduled polling (Gmail/Calendar backstop) + push-channel renewal.

## Local development

See `infra/DEPLOY.md`. In short:

```bash
cd backend
cp ../.env.example .env        # fill in values
uv sync                        # or: pip install -e .
alembic upgrade head
uvicorn app.main:app --reload  # web
python -m app.jobs.worker      # worker (separate shell)
```

## Status

- **Phase 1 — Foundation** ✅ three-layer schema (incl. the reversible/auditable
  entity-resolution model), workspace/user + Google OAuth, the Postgres job queue + worker,
  and the deployable web/worker skeleton.
- **Phase 2 — Email vertical slice** ✅ the full pipeline on Gmail: cursor engine
  (full-sync bootstrap + incremental `history.list` with 404 → full-sync fallback) plus
  Pub/Sub push and a cron backstop; `extract` (Anthropic forced tool-use) → `resolve`
  (deterministic email/domain anchoring) → `write` (interaction + participants + action
  items, with raw backpointers); and a minimal people/profile UI.

- **Phase 3 — Calendar ingest** ✅ Google Calendar on the same cursor-first model:
  `syncToken` engine (full-sync bootstrap + incremental `events.list` with 410 → full-resync
  recovery) plus push channels and the cron backstop/renewal; events upsert into the raw
  layer, and organizer + attendees resolve into people/orgs as `meeting` interactions —
  the attendee set being the candidate pool for Phase 4 transcript-speaker resolution.

- **Phase 4 — Meetings via Recall.ai** ✅ Svix-verified recording webhook →
  `recall.ingest` → `recall.process` (transcript-speaker resolution against the calendar
  attendee candidate set: email-anchored speakers resolve deterministically, name-only
  speakers only on a unique candidate match, never auto-created) → `meeting` interaction.
  Audio is purged at Recall **only after** the transcript is confirmed stored (Granola
  posture), stamping `audio_deleted_at`. A thin `desktop/` Tauri scaffold hosts the Recall
  Desktop SDK and attaches workspace/user metadata.

- **Phase 5 — Resolution hardening** ✅ a probabilistic match layer and the human-confirm
  loop. An in-house **Fellegi-Sunter** scorer (the same model Splink implements:
  per-feature match/unmatch weights, term-frequency adjustment, log-Bayes-factor sum →
  probability) runs over `pg_trgm`-blocked candidates and routes pairs three ways
  (auto-merge / confirm queue / no-match). Name agreement *alone* never auto-merges —
  auto requires a corroborating signal. **Merges are fully reversible** (the merged row is
  never destroyed; every repointed row id is logged for exact un-merge), surfaced through a
  merge-confirm UI. Harmonic enrichment is wired in, gated behind a key.

  *Why in-house Fellegi-Sunter instead of Splink:* resolution here is incremental (one
  record vs. a small blocked set), where Splink's batch/EM design is awkward; the in-house
  scorer is dependency-light, tunable, and unit-testable. Splink remains the right tool for
  periodic offline whole-dataset dedup.

- **Phase 6 — Intelligence & surfacing** ✅ the payoff layer. **Reconnect nudges** from
  `last_interaction_at` recency (ranked by staleness, weighted by relationship strength);
  **semantic search** over raw content via `pgvector` (HNSW cosine index) with a pluggable
  embeddings provider (Voyage AI, with a deterministic dev fallback so the infra runs
  key-free); an **action-item / Loop tracker** (open items with done/dismiss); and a
  **favor/intro tracker**. Embeddings are generated by an `embed.raw` job enqueued as each
  interaction is written.

All six phases are implemented. The system writes itself from Gmail, Calendar, and meeting
recordings; resolves entities deterministically and probabilistically with a reversible
human-confirm loop; and surfaces history, nudges, action items, and semantic search.
