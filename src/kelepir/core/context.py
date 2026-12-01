"""Runtime context shared by the web panel, CLI, scheduler and pipeline.

``AppContext`` is built by ``kelepir.app.main`` (integration) and handed to ``ui.app.create_app``,
the Telegram bot, the scheduler and the CLI. Imports of heavy modules are type-only so ``core``
stays the bottom layer (no runtime dependency on db/config/net).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from kelepir.core.enums import JobLane
from kelepir.core.timeutil import now

if TYPE_CHECKING:
    import httpx

    from kelepir.config.loader import ConfigBundle
    from kelepir.core.models import Evaluation, ProcessResult, RawInput
    from kelepir.db.connection import Database


class PipelineProtocol(Protocol):
    """What interfaces (panel, Telegram, CLI, watchers) may ask the pipeline to do."""

    async def process_input(self, raw: RawInput) -> ProcessResult:
        """Run a new input through F1-F5 (and enqueue F6). Returns quick verdicts/messages."""
        ...

    async def reevaluate(self, listing_id: int, *, reason: str = "") -> Evaluation | None:
        """Re-merge facts and recompute the category deterministically."""
        ...

    async def request_deep(self, listing_id: int, *, lane: JobLane = JobLane.U) -> int | None:
        """Enqueue an F6 deep analysis ('Yeniden analiz'); returns the job id."""
        ...

    async def add_user_note(self, listing_id: int, text: str) -> Evaluation | None:
        """Store a user/seller note as facts and re-evaluate (spec 8: replies become facts)."""
        ...


@dataclass
class AppContext:
    """Live objects of one running app instance."""

    config: ConfigBundle
    db: Database
    http: httpx.AsyncClient
    pipeline: PipelineProtocol | None = None
    started_at: datetime = field(default_factory=now)
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def settings(self) -> Any:
        """Shortcut for ``config.settings``."""
        return self.config.settings
