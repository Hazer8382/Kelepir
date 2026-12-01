"""User actions shared by the web panel and the Telegram bot (spec 8 buttons). Owner: G.

- Takip toggle, 'Geç' with a reason, 'Sonuç' outcomes (user_outcome + call list status).
- Runtime settings overrides (validated against the whole Settings model, persisted in
  ``settings_override``, applied to the live ``AppContext``; last-known-good on error).
- Runtime switches in ``app_state``: silent mode (``/sessiz``) and pause (``/duraklat``).

State keys (read by notify.outbox / notify.digests; INTEGRATION should honour ``app.paused`` in
automatic pollers and lane A):

- ``notify.silent_until``: ISO datetime; until then every notification is sent without sound.
- ``app.paused``: bool; automatic sources/lane A should not start new work while True.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import datetime
from typing import Any

from kelepir.config.loader import apply_overrides, load_settings
from kelepir.config.profile import apply_profile_settings
from kelepir.core.context import AppContext
from kelepir.core.enums import CallStatus, OutcomeKind
from kelepir.core.timeutil import from_db, now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database

STATE_SILENT_UNTIL = "notify.silent_until"
STATE_PAUSED = "app.paused"

GEC_REASONS: dict[str, str] = {
    "pahali": "pahalı",
    "uzak": "uzak",
    "km": "km yüksek",
    "renk": "renk",
    "diger": "diğer",
}

OUTCOME_LABELS: dict[OutcomeKind, str] = {
    OutcomeKind.SATILMIS: "satılmış",
    OutcomeKind.CEVAP_YOK: "cevap yok",
    OutcomeKind.FIYAT_INER: "fiyat iner",
    OutcomeKind.EKSPERTIZ_GONDERECEK: "ekspertiz gönderecek",
    OutcomeKind.GEC: "geç",
    OutcomeKind.ALDIM: "aldım",
}

_CALL_STATUS_FOR_OUTCOME: dict[OutcomeKind, CallStatus] = {
    OutcomeKind.SATILMIS: CallStatus.ELENDI,
    OutcomeKind.GEC: CallStatus.ELENDI,
    OutcomeKind.ALDIM: CallStatus.ELENDI,
    OutcomeKind.CEVAP_YOK: CallStatus.CEVAP_BEKLENIYOR,
    OutcomeKind.EKSPERTIZ_GONDERECEK: CallStatus.CEVAP_BEKLENIYOR,
}

SOURCE_SWITCHES: tuple[str, ...] = (
    "renew", "toyota", "otokoc", "ford2el", "otoshops", "intercity", "nissan_nic", "imap", "watch_folder", "tsb",
)
# ``sources.*`` sections that are inputs but not corporate crawlers (shown after the crawlers).
NON_CORPORATE_SOURCES: tuple[str, ...] = ("imap", "watch_folder", "tsb")


def source_switch_names(settings: Any) -> list[str]:
    """Every ``sources.<name>`` section with an ``enabled`` switch: corporate crawlers first.

    Derived from the settings model; a corporate section is listed only when a crawler is
    registered for it (``kelepir.sources.registry.SOURCE_NAMES``): sections kept for later
    sources without an adapter (2plan, SUV Market, Ayvens) get no switch, since turning them on
    would do nothing. Falls back to :data:`SOURCE_SWITCHES`.
    """
    sources = getattr(settings, "sources", None)
    fields = getattr(type(sources), "model_fields", None) if sources is not None else None
    if not fields:
        return list(SOURCE_SWITCHES)
    from kelepir.sources.registry import SOURCE_NAMES  # lazy: keeps this module light to import

    names = [name for name in fields if isinstance(getattr(getattr(sources, name, None), "enabled", None), bool)]
    corporate = [n for n in names if n not in NON_CORPORATE_SOURCES and n in SOURCE_NAMES]
    return corporate + [n for n in NON_CORPORATE_SOURCES if n in names]


# --------------------------------------------------------------------------- listing actions


async def toggle_tracked(db: Database, listing_id: int) -> bool:
    """Flip 'Takip'; returns the new state."""
    tracked = not await repo.is_tracked(db, listing_id)
    await repo.set_tracked(db, listing_id, tracked)
    return tracked


async def record_outcome(db: Database, listing_id: int, outcome: OutcomeKind, note: str | None = None) -> None:
    """Store an outcome tap and move the listing on the call list accordingly."""
    outcome = OutcomeKind(outcome)
    await repo.add_user_outcome(db, listing_id, outcome.value, note)
    status = _CALL_STATUS_FOR_OUTCOME.get(outcome)
    if status is not None:
        label = OUTCOME_LABELS[outcome] + (f": {note}" if note else "")
        await repo.set_call_status(db, listing_id, status, note=label)


async def eliminate_listing(db: Database, listing_id: int, note: str | None = None) -> None:
    """'❌ Elendi' (Telegram button): the listing leaves the call list ('Aranacaklar', /bugun)."""
    await repo.set_call_status(db, listing_id, CallStatus.ELENDI, note=note or "elendi (Telegram)")


async def set_user_verdict(db: Database, listing_id: int, verdict: str | None) -> str:
    """'Benim kararım: Alınır / Ara / Alınmaz' (decisions.md U21): the user's own mark, stored in
    ``listing.extra['benim_kararim']`` (+ the time); the panel groups by it. ``None`` / 'sil' removes
    it. Returns the Turkish confirmation; raises ``ValueError`` for an unknown value or listing."""
    from kelepir.notify import verdicts as vv  # lazy: verdicts is pure, keeps import order simple

    value = (verdict or "").strip().lower() or None
    if value in ("sil", "kaldir", "yok"):
        value = None
    if value is not None and value not in vv.USER_VERDICT_LABELS:
        raise ValueError(f"unknown user verdict: {verdict!r}")
    listing = await repo.get_listing(db, listing_id)
    if listing is None:
        raise ValueError(f"listing {listing_id} not found")
    stamp = to_db(now()) if value is not None else None
    # JSON null removes the key in the stored extra (repo.upsert_listing merges with json_patch)
    updated = listing.model_copy(update={"extra": {**listing.extra, vv.USER_VERDICT_KEY: value,
                                                   vv.USER_VERDICT_AT_KEY: stamp}})
    await repo.upsert_listing(db, updated)
    # U25: every decision of the user is kept as a user_outcome (later calibration) with the system's
    # verdict at that moment.
    evaluation = await repo.latest_evaluation(db, listing_id)
    context = f"sistem: {vv.display_label(evaluation)}"
    why = vv.inceleme_reason(evaluation) or vv.ai_short_reason(evaluation)
    if why:
        context += f" ({why})"
    await repo.add_user_outcome(db, listing_id, f"{vv.USER_OUTCOME_PREFIX}:{value or 'sil'}", context[:500])
    if value is None:
        return "Benim kararım kaldırıldı; ilan sistemin kararına göre gruplanır."
    where = "Elenenler'e alındı" if value == "alinmaz" else "panelde bu gruba alındı"
    return f"Benim kararım: {vv.USER_VERDICT_EMOJI[value]} {vv.USER_VERDICT_LABELS[value]} ({where})."


async def skip_listing(db: Database, listing_id: int, reason_key: str, note: str | None = None) -> str:
    """'Geç' with a reason (pahalı/uzak/km/renk/diğer); returns the Turkish reason label."""
    label = GEC_REASONS.get(reason_key, GEC_REASONS["diger"])
    detail = f"{label}: {note.strip()}" if note and note.strip() else label
    await record_outcome(db, listing_id, OutcomeKind.GEC, detail)
    return label


_AMOUNT_RE = re.compile(r"(\d+(?:[.,]\d+)*)\s*(?:(milyon|mn|m|bin|k)\b)?", re.IGNORECASE)
_THOUSANDS_RE = re.compile(r"\d{1,3}(?:[.,]\d{3})+")


def _to_float(number: str) -> float:
    """'1,15' / '1.15' -> 1.15; '1.150,5' -> 1150.5."""
    text = number.replace(".", "").replace(",", ".") if ("," in number and "." in number) else number.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return float(re.sub(r"[.,]", "", number))


def parse_amount(text: str | None) -> int | None:
    """'1.100.000', '1,1 milyon', '1100 bin', '1.1M' -> 1100000 (None if no amount)."""
    if not text:
        return None
    match = _AMOUNT_RE.search(text.replace("₺", " "))
    if match is None:
        return None
    number, unit = match.group(1), (match.group(2) or "").lower()
    if unit in ("milyon", "mn", "m"):
        return int(round(_to_float(number) * 1_000_000))
    if unit in ("bin", "k"):
        if _THOUSANDS_RE.fullmatch(number):
            return int(re.sub(r"[.,]", "", number)) * 1_000
        return int(round(_to_float(number) * 1_000))
    return int(re.sub(r"[.,]", "", number))


# --------------------------------------------------------------------------- settings overrides


def replace_config(ctx: AppContext, **changes: Any) -> None:
    """Swap fields of the (frozen) ConfigBundle on the live context."""
    ctx.config = dataclasses.replace(ctx.config, **changes)


async def apply_setting(ctx: AppContext, key: str, value: Any) -> list[str]:
    """Validate, persist and apply one dotted-key override. Returns Turkish errors (empty = ok)."""
    new_settings, errors = apply_overrides(ctx.config.settings, {key: value})
    if errors:
        return errors
    await repo.set_settings_override(ctx.db, key, value)
    replace_config(ctx, settings=new_settings)
    return []


async def reset_setting(ctx: AppContext, key: str) -> list[str]:
    """Remove an override and rebuild settings from settings.yaml + the profile (release 1.1, if
    any) + the remaining overrides."""
    await repo.delete_settings_override(ctx.db, key)
    overrides = await repo.get_settings_overrides(ctx.db)
    base = load_settings(cfg_dir=ctx.config.paths.config_dir)
    profile = getattr(ctx.config, "profile", None)
    if profile is not None:
        base, _profile_errors = apply_profile_settings(base, profile)
    new_settings, errors = apply_overrides(base, overrides)
    replace_config(ctx, settings=new_settings)
    return errors


async def set_loud_preset(ctx: AppContext, preset: str) -> list[str]:
    """Notification preset (az / normal / cok)."""
    if preset not in ctx.config.settings.notifications.loud_budget_presets:
        return [f"{preset}: bilinmeyen ön ayar"]
    return await apply_setting(ctx, "notifications.loud_budget_preset", preset)


async def set_source_enabled(ctx: AppContext, name: str, enabled: bool) -> list[str]:
    """'/kaynak kapat|ac' and the panel switches."""
    if name not in source_switch_names(ctx.config.settings):
        return [f"{name}: bilinmeyen kaynak"]
    return await apply_setting(ctx, f"sources.{name}.enabled", bool(enabled))


# --------------------------------------------------------------------------- runtime switches


async def set_silent(db: Database, until: datetime | None) -> None:
    """Silent mode until ``until`` (None = off)."""
    if until is None:
        await repo.delete_state(db, STATE_SILENT_UNTIL)
    else:
        await repo.set_state(db, STATE_SILENT_UNTIL, to_db(until))


async def silent_until(db: Database, *, at: datetime | None = None) -> datetime | None:
    """End of the active silent mode, or None."""
    value = await repo.get_state(db, STATE_SILENT_UNTIL)
    try:
        until = from_db(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if until is not None and until > (at or now()):
        return until
    return None


async def set_paused(db: Database, paused: bool) -> None:
    if paused:
        await repo.set_state(db, STATE_PAUSED, True)
    else:
        await repo.delete_state(db, STATE_PAUSED)


async def is_paused(db: Database) -> bool:
    return bool(await repo.get_state(db, STATE_PAUSED, False))
