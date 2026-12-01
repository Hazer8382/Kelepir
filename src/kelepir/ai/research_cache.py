"""Model-level research cache (spec 7): family + engine + gearbox + generation, 7-day TTL.

Owner: E (ai). Backed by the ``model_research_cache`` table via repo.research_cache_get/put.
A separate ``model_research`` job fills it: :func:`enqueue_research` queues one (lane A by
default, at most one per key and day, skipped while the cache is fresh) and
:func:`make_research_handler` is the JobRunner handler that runs claude and stores the result.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from kelepir.ai import claude_cli, providers
from kelepir.ai.facts import fold_tr, normalize_research
from kelepir.ai.queue import PRIORITY_DEFAULT, JobHandler, enqueue
from kelepir.ai.tasks import build_research_request
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind, JobLane
from kelepir.core.hashing import short_hash
from kelepir.core.models import Job
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database

DEFAULT_TTL_DAYS = 7.0


def _norm_part(value: str | None) -> str:
    if value is None:
        return "-"
    text = re.sub(r"\s+", " ", fold_tr(str(value))).strip()
    return text.replace("|", "/") or "-"


def research_key(family_key: str | None, engine: str | None, gearbox: str | None, generation: str | None) -> str:
    """Stable cache key from the folded parts, e.g. 'corolla_e210_sedan|1.8 hybrid|e_cvt|e210'."""
    return "|".join(_norm_part(part) for part in (family_key, engine, gearbox, generation))


async def get_research(db: Database, key: str, *, ttl_days: float = DEFAULT_TTL_DAYS) -> dict[str, Any] | None:
    """Cached research content or None (expired/missing)."""
    return await repo.research_cache_get(db, key, ttl_days=ttl_days)


async def put_research(db: Database, key: str, content: dict[str, Any]) -> None:
    """Store research content (sources included)."""
    await repo.research_cache_put(db, key, dict(content))


async def enqueue_research(
    db: Database,
    settings: Settings,
    *,
    family_key: str | None,
    engine: str | None,
    gearbox: str | None,
    generation: str | None,
    make: str | None = None,
    model: str | None = None,
    years: Sequence[int] | None = None,
    lane: JobLane = JobLane.A,
    priority: int = PRIORITY_DEFAULT,
    ctx: Any = None,
) -> tuple[int, bool] | None:
    """Queue a ``model_research`` job unless the cache is fresh. Returns ``(job_id, created)``.

    The idempotency key changes daily, so an expired entry is refreshed at most once a day.
    Release 1.1: with ``ai.provider: none`` (``ctx`` = the AppContext; else ``settings``) nothing
    is queued (None).
    """
    if not providers.ai_enabled(ctx if ctx is not None else settings):
        return None
    key = research_key(family_key, engine, gearbox, generation)
    if await get_research(db, key, ttl_days=settings.claude.research_cache_ttl_days) is not None:
        return None
    payload = {
        "key": key,
        "family_key": family_key,
        "make": make,
        "model": model,
        "engine": engine,
        "gearbox": gearbox,
        "generation": generation,
        "years": list(years) if years else [],
    }
    day = now().date().isoformat()
    return await enqueue(
        db,
        kind=JobKind.MODEL_RESEARCH,
        lane=lane,
        listing_id=None,
        content_hash=short_hash(key, day, length=24),
        priority=priority,
        payload=payload,
    )


def make_research_handler(
    db: Database,
    settings: Settings,
    *,
    workdir_root: Path,
    binary: Path | str | Sequence[str | Path] | None = None,
    ctx: Any = None,
) -> JobHandler:
    """JobRunner handler for ``model_research`` jobs (payload from :func:`enqueue_research`).

    Release 1.1: with ``ctx`` (the AppContext) the selected provider runs the request (read per job:
    ``claude_cli`` = ``run_claude`` exactly as before, an API provider via
    :func:`kelepir.ai.providers.run_api_request`, ``none`` = the job finishes as skipped). Without
    ``ctx`` it is always ``run_claude``."""

    async def handler(job: Job) -> dict[str, Any]:
        payload: Mapping[str, Any] = job.payload or {}
        key = str(payload.get("key") or research_key(payload.get("family_key"), payload.get("engine"),
                                                     payload.get("gearbox"), payload.get("generation")))
        cached = await get_research(db, key, ttl_days=settings.claude.research_cache_ttl_days)
        if cached is not None:
            return {"key": key, "cached": True}
        provider = providers.get_provider(ctx, binary=binary, settings=settings) if ctx is not None else None
        if provider is not None and not provider.enabled:
            return {"key": key, "skipped": providers.AI_DISABLED_TEXT, "provider": provider.name}
        cwd = Path(workdir_root) / f"arastirma_{short_hash(key, length=12)}"
        request = build_research_request(
            cwd=cwd,
            settings=settings,
            make=payload.get("make"),
            model=payload.get("model"),
            family_key=payload.get("family_key"),
            engine=payload.get("engine"),
            gearbox=payload.get("gearbox"),
            generation=payload.get("generation"),
            years=payload.get("years") or (),
        )
        if provider is None or provider.name == providers.PROVIDER_CLAUDE_CLI:
            result = await claude_cli.run_claude(request, settings, binary=binary, db=db, job_id=job.id, lane=job.lane)
        else:
            result = await providers.run_api_request(provider, request, db=db, job_id=job.id, lane=job.lane)
        content = normalize_research(result.structured_output)
        content["fetched_at"] = to_db(now())
        await put_research(db, key, content)
        return {
            "key": key,
            "cached": False,
            "sources": len(content.get("kaynaklar") or []),
            "usage": result.usage_summary(),
            "num_turns": result.num_turns,
        }

    return handler
