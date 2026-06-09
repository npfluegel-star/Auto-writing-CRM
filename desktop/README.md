# Desktop capture host (Recall.ai Desktop Recording SDK)

A thin desktop app (Tauri) whose only job is to host the **Recall.ai Desktop Recording
SDK** — Granola-style capture with **no bot joining the call**. It records audio +
transcript + real speaker names + participant emails for Zoom/Meet/Teams and in-person
conversations, and uploads them to our Recall account. Everything else happens
server-side.

## Why it's thin

The backend is the system of record. The desktop app:

1. Initializes the Recall Desktop SDK with an **upload token** minted by our backend
   (never embeds the raw Recall API key in the client).
2. **Attaches metadata** to each recording — `{ workspace_id, user_id }` — so that when
   Recall later fires the `transcript.done` webhook, the backend can map the recording
   back to the right workspace/user (see `app/api/webhooks.py` → `recall.ingest`).
3. Records and uploads. It does **not** transcribe, resolve, or store anything locally.

## Lifecycle (server-side, not here)

```
desktop SDK records ──► Recall                     (audio + transcript)
        │
        ▼  sdk_upload.complete / transcript.done webhook (Svix-signed)
backend /api/webhooks/recall ──► recall.ingest ──► land raw_recording
        │                                   │
        │                                   ├─► recall.process     (resolve speakers vs
        │                                   │                       calendar attendees,
        │                                   │                       write meeting interaction)
        │                                   └─► recall.purge_audio  (delete audio at Recall
        │                                                            once transcript stored)
```

**Audio is never stored long-term** (Granola posture). The backend purges the Recall
media in `recall.purge_audio`, gated strictly on the transcript being confirmed `done`.

## Integration points

- `src/recorder.ts` — SDK init + metadata attachment + start/stop. The exact SDK calls
  (`@recallai/desktop-sdk`) and the backend upload-token endpoint are marked `TODO` and
  should be wired against the current Recall Desktop SDK docs at build time.
- `src-tauri/tauri.conf.json` — minimal Tauri shell.

This directory is intentionally a scaffold: the verifiable, tested logic lives in the
backend pipeline. Build out the Tauri shell when wiring real capture.
