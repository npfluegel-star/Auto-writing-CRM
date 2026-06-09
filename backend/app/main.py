"""FastAPI application entry point (the ``web`` Railway service).

Run with: ``uvicorn app.main:app``.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.api import auth, dev, health, intelligence, merge, people, sync, webhooks
from app.core.config import settings

app = FastAPI(title="Auto-Capture CRM", version="0.1.0")

# Signed session cookie (used for the app session and OAuth state).
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    https_only=settings.is_production,
    same_site="lax",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(dev.router)
app.include_router(people.router)
app.include_router(sync.router)
app.include_router(webhooks.router)
app.include_router(merge.router)
app.include_router(intelligence.router)


@app.get("/")
async def root() -> dict:
    return {"service": "auto-capture-crm", "status": "ok"}
