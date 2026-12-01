"""Shared helpers for workstream G tests (test_ui_*, test_notify_*, test_ops_*)."""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from kelepir.config.loader import ConfigBundle
from kelepir.config.schemas import (
    CitiesFile,
    KaskoRatioPriorFile,
    KeywordsFile,
    ModelsFile,
    PanelMaterialFile,
    RulesFile,
)
from kelepir.config.settings import ResolvedPaths, Secrets, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import (
    Category,
    Delivery,
    FilterStep,
    JobLane,
    ListingSource,
    PriceStatus,
    Severity,
    Stage,
    Visibility,
)
from kelepir.core.models import (
    Evaluation,
    FilterResult,
    Listing,
    OutboxItem,
    PriceInfo,
    ProcessResult,
    Question,
    RawInput,
    Reason,
    Scores,
)
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.net.http import make_async_client


def make_config(settings: Settings, paths: ResolvedPaths, *, secrets: Secrets | None = None) -> ConfigBundle:
    """ConfigBundle with empty content files (independent of other workstreams' YAML)."""
    return ConfigBundle(
        settings=settings,
        paths=paths,
        secrets=secrets or Secrets(),
        models=ModelsFile(),
        rules=RulesFile(),
        keywords=KeywordsFile(),
        cities=CitiesFile(),
        kasko_prior=KaskoRatioPriorFile(),
        panel_material=PanelMaterialFile(),
    )


class NoHttp:
    """Placeholder for ``ctx.http`` in tests that make no HTTP calls (pass a real client otherwise)."""

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"unexpected HTTP use in test: http.{name}")


def make_ctx(
    db: Database,
    settings: Settings,
    paths: ResolvedPaths,
    *,
    pipeline: Any = None,
    secrets: Secrets | None = None,
    http: Any = None,
) -> AppContext:
    return AppContext(
        config=make_config(settings, paths, secrets=secrets),
        db=db,
        http=http if http is not None else NoHttp(),
        pipeline=pipeline,
    )


def guarded_client(settings: Settings | None = None, **kwargs: Any) -> Any:
    """Real guarded client (kelepir.net.http) for tests that need ``ctx.http``."""
    return make_async_client(settings, min_interval_s=0, **kwargs)


def telegram_secrets(chat_id: int = 4242, token: str = "123456:TEST-TOKEN-abcdef") -> Secrets:
    return Secrets.model_validate({"telegram": {"token": token, "chat_id": chat_id}})


def make_listing(**kwargs: Any) -> Listing:
    base: dict[str, Any] = {
        "id": 1,
        "source": ListingSource.SAHIBINDEN,
        "source_listing_id": "1234567890",
        "visibility": Visibility.USER_SUBMITTED,
        "make": "Toyota",
        "model": "Corolla",
        "engine_text": "1.8 Hybrid",
        "model_year": 2020,
        "km": 120_000,
        "city": "Konya",
        "price": PriceInfo(raw="1.199.000 TL", status=PriceStatus.NAKIT, amount=1_199_000, cash=1_199_000),
    }
    base.update(kwargs)
    return Listing(**base)


def make_evaluation(**kwargs: Any) -> Evaluation:
    base: dict[str, Any] = {
        "listing_id": 1,
        "category": Category.ALINIR,
        "delivery": Delivery.LOUD,
        "rule_row": 6,
        "scores": Scores(r=-0.10, distance_km=0.0),
    }
    base.update(kwargs)
    return Evaluation(**base)


_ids = itertools.count(1000)


async def seed_listing(
    db: Database,
    *,
    sid: str | None = None,
    model: str = "Corolla",
    engine: str = "1.8 Hybrid",
    year: int = 2020,
    km: int = 120_000,
    city: str = "Konya",
    price: int | None = 1_199_000,
    category: Category | None = Category.ALINIR,
    delivery: Delivery = Delivery.LOUD,
    filter_step: FilterStep | None = None,
    reasons: Sequence[Reason] = (),
    questions: Sequence[Question] = (),
    r: float | None = -0.10,
    stage: Stage = Stage.QUICK,
    created_at: datetime | None = None,
    rule_row: int | None = None,
) -> int:
    """Insert a listing + price observation + one evaluation; returns the listing id."""
    sid = sid or str(next(_ids))
    listing = Listing(
        source=ListingSource.SAHIBINDEN,
        source_listing_id=sid,
        visibility=Visibility.USER_SUBMITTED,
        make="Toyota",
        model=model,
        engine_text=engine,
        model_year=year,
        km=km,
        city=city,
        url=f"https://www.sahibinden.com/ilan/{sid}/detay",
    )
    listing_id = await repo.upsert_listing(db, listing)
    if price is not None:
        await repo.add_observation(
            db,
            listing_id,
            price=PriceInfo(raw=f"{price} TL", status=PriceStatus.NAKIT, amount=price, cash=price),
            km=km,
            channel="panel",
            observed_at=created_at,
        )
    if filter_step is not None:
        evaluation = Evaluation(
            listing_id=listing_id,
            filter_result=FilterResult.fail(
                filter_step, list(reasons) or [Reason(code="band", message="fiyat bandı dışında", step=filter_step)]
            ),
            created_at=created_at or now(),
        )
    else:
        evaluation = Evaluation(
            listing_id=listing_id,
            stage=stage,
            category=category,
            delivery=delivery,
            rule_row=rule_row,
            reasons=list(reasons),
            questions=list(questions),
            scores=Scores(r=r, distance_km=0.0),
            created_at=created_at or now(),
        )
    await repo.save_evaluation(db, listing_id, evaluation)
    return listing_id


@dataclass
class FakePipeline:
    """Records calls; returns configurable results (PipelineProtocol)."""

    result: ProcessResult = field(default_factory=ProcessResult)
    note_result: Evaluation | None = None
    deep_job: int | None = 77
    inputs: list[RawInput] = field(default_factory=list)
    notes: list[tuple[int, str]] = field(default_factory=list)
    deep_requests: list[tuple[int, JobLane]] = field(default_factory=list)
    reevaluations: list[int] = field(default_factory=list)

    async def process_input(self, raw: RawInput) -> ProcessResult:
        self.inputs.append(raw)
        return self.result

    async def reevaluate(self, listing_id: int, *, reason: str = "") -> Evaluation | None:
        self.reevaluations.append(listing_id)
        return None

    async def request_deep(self, listing_id: int, *, lane: JobLane = JobLane.U) -> int | None:
        self.deep_requests.append((listing_id, lane))
        return self.deep_job

    async def add_user_note(self, listing_id: int, text: str) -> Evaluation | None:
        self.notes.append((listing_id, text))
        return self.note_result


@dataclass
class FakeSender:
    """Outbox sender: records delivered items and returns increasing message ids."""

    fail_with: Exception | None = None
    items: list[OutboxItem] = field(default_factory=list)
    _next: int = 100

    async def send(self, item: OutboxItem) -> Sequence[int]:
        if self.fail_with is not None:
            raise self.fail_with
        self.items.append(item)
        texts = item.payload.get("texts") or [""]
        ids = list(range(self._next, self._next + len(texts)))
        self._next += len(texts)
        return ids


@dataclass
class _Message:
    message_id: int


@dataclass
class FakeTelegramBot:
    """PTB-Bot-like fake recording send_* calls (optionally failing the first call)."""

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    fail_first: Exception | None = None
    fail_always: Exception | None = None
    fail_on_call: int | None = None
    _next: int = 500

    async def _record(self, name: str, kwargs: dict[str, Any]) -> _Message:
        index = len(self.calls)
        self.calls.append((name, kwargs))
        if self.fail_always is not None:
            raise self.fail_always
        if self.fail_first is not None and index == 0:
            raise self.fail_first
        if self.fail_on_call is not None and index == self.fail_on_call:
            from telegram.error import NetworkError

            raise NetworkError("connection reset")
        self._next += 1
        return _Message(self._next)

    async def send_message(self, **kwargs: Any) -> _Message:
        return await self._record("send_message", kwargs)

    async def send_photo(self, **kwargs: Any) -> _Message:
        return await self._record("send_photo", kwargs)

    async def send_document(self, **kwargs: Any) -> _Message:
        return await self._record("send_document", kwargs)


@dataclass
class FakeSessions:
    """IntakeSessionManager stand-in."""

    added: list[tuple[str, Any, str | None]] = field(default_factory=list)
    due: list[RawInput] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)

    def add(self, chat_id: str, item: Path | str, *, at: datetime, media_group_id: str | None = None) -> None:
        self.added.append((chat_id, item, media_group_id))

    def close_due(self, *, at: datetime) -> list[RawInput]:
        due, self.due = self.due, []
        return due

    def close(self, chat_id: str) -> RawInput | None:
        self.closed.append(chat_id)
        items = [i for c, i, _ in self.added if c == chat_id]
        self.added = [a for a in self.added if a[0] != chat_id]
        if not items:
            return None
        texts = [i for i in items if isinstance(i, str)]
        files = [i for i in items if isinstance(i, Path)]
        return RawInput(files=files, text="\n".join(texts) or None, channel="telegram", chat_id=chat_id)


def reason(message: str, *, code: str | None = None, severity: Severity | None = None, part: Any = None) -> Reason:
    return Reason(code=code or message.replace(" ", "_")[:30], message=message, severity=severity, part=part)
