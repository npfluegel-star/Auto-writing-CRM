"""Job-type -> handler registry.

A handler is an async callable ``(session, job) -> None``. Handlers run inside the
worker's transaction; raising propagates to the retry/backoff logic in the worker loop.
Later phases register ingest/extract/resolve/write handlers here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ops import Job

JobHandler = Callable[[AsyncSession, Job], Awaitable[None]]

_REGISTRY: dict[str, JobHandler] = {}


def register(job_type: str) -> Callable[[JobHandler], JobHandler]:
    def decorator(fn: JobHandler) -> JobHandler:
        if job_type in _REGISTRY:
            raise ValueError(f"Handler already registered for job type {job_type!r}")
        _REGISTRY[job_type] = fn
        return fn

    return decorator


def get_handler(job_type: str) -> JobHandler | None:
    return _REGISTRY.get(job_type)


def registered_types() -> list[str]:
    return sorted(_REGISTRY)
