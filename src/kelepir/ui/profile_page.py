"""Panel 'Ayarlar' → profile form (release 1.1, CONTRACT-1.1 section 1). Owner: workstream A.

The form edits every field of ``<data_dir>/profile.yaml``. Saving writes the file atomically,
drops DB overrides that would hide a value the user just changed (precedence: settings.yaml <
profile < DB override), rebuilds the live configuration and re-evaluates every stored listing in
the background, silently (no Telegram card; ``Pipeline.reevaluate_all``).

Without a profile file the form shows the running configuration (:func:`profile_from_config`), so
saving it unchanged changes nothing.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from kelepir.ai import providers as ai_providers
from kelepir.config.profile import (
    AI_PROVIDER_LABELS_TR,
    WEEKDAY_LABELS_TR,
    FamilyInfo,
    Profile,
    RiskyEntry,
    catalog_families,
    catalog_makes,
    profile_error_text,
    profile_from_config,
    profile_overrides,
    profile_path,
    rebuild_bundle,
    risky_entries,
    save_profile,
    setting_value,
)
from kelepir.config.settings import GOZCU_SITES
from kelepir.core.context import AppContext
from kelepir.core.enums import Tier
from kelepir.db import repo

log = logging.getLogger(__name__)

PROFILE_FORM_FIELDS = 800  # many checkboxes (makes, favourites, risky list)
REEVAL_KEY = "profile_reevaluation"
PLATFORM_LABELS_TR: dict[str, str] = {"sahibinden": "sahibinden.com", "arabam": "arabam.com"}
MODE_LABELS_TR: dict[str, str] = {
    "local": "Yerel (yalnız bu bilgisayar)",
    "server": "Sunucu (ev ağındaki cihazlardan erişim; panel parolası gerekir)",
}


class ProfileInputError(ValueError):
    """Turkish message about the profile form (shown as it is)."""


@dataclass
class ProfileForm:
    """Everything the 'Ayarlar → Profil' template needs."""

    profile: Profile
    exists: bool
    path: str
    families: list[FamilyInfo] = field(default_factory=list)
    makes: list[str] = field(default_factory=list)
    risky: list[RiskyEntry] = field(default_factory=list)
    cities: list[str] = field(default_factory=list)
    providers: list[tuple[str, str]] = field(default_factory=lambda: list(AI_PROVIDER_LABELS_TR.items()))
    weekdays: list[tuple[str, str]] = field(default_factory=lambda: list(WEEKDAY_LABELS_TR.items()))
    platforms: list[tuple[str, str]] = field(default_factory=lambda: [(s, PLATFORM_LABELS_TR.get(s, s)) for s in GOZCU_SITES])
    modes: list[tuple[str, str]] = field(default_factory=lambda: list(MODE_LABELS_TR.items()))
    reevaluating: bool = False
    cli_available: bool = True  # the claude program is here (else 'claude_cli' is disabled)
    cli_missing_text: str = ai_providers.CLAUDE_CLI_MISSING_TEXT

    @property
    def shown_families(self) -> list[FamilyInfo]:
        return [f for f in self.families if f.tier != Tier.X.value]


def form_context(ctx: AppContext) -> ProfileForm:
    """The profile form for the running configuration (stored profile or derived defaults)."""
    config = ctx.config
    path = profile_path(config.paths)
    state = ctx.extras.get(REEVAL_KEY) or {}
    task = state.get("task") if isinstance(state, Mapping) else None
    return ProfileForm(
        profile=profile_from_config(config),
        exists=config.profile is not None or path.exists(),
        path=str(path),
        families=sorted(catalog_families(config.models), key=lambda f: (f.make, f.model, f.key)),
        makes=catalog_makes(config.models),
        risky=risky_entries(config.models),
        cities=sorted((c.name for c in config.cities.cities), key=lambda n: n.replace("İ", "I")),
        reevaluating=task is not None and not task.done(),
        cli_available=ai_providers.claude_cli_available(config.settings),
    )


def cli_choice_problem(new: Profile, current: Profile, settings: Any) -> str | None:
    """Switching to ``claude_cli`` without the claude program (e.g. the generic Docker image) is refused;
    a profile that already uses it keeps saving (the owner's server)."""
    if new.ai.provider != ai_providers.PROVIDER_CLAUDE_CLI or current.ai.provider == ai_providers.PROVIDER_CLAUDE_CLI:
        return None
    if ai_providers.claude_cli_available(settings):
        return None
    return "Ayarlar kaydedilmedi: " + ai_providers.CLAUDE_CLI_MISSING_TEXT


# --------------------------------------------------------------------------- parsing

_NUMBER_CLEAN = re.compile(r"[\s.,]|tl$", re.IGNORECASE)


def _text(form: Any, name: str) -> str:
    value = form.get(name)
    return value.strip() if isinstance(value, str) else ""


def _list(form: Any, name: str) -> list[str]:
    return [v.strip() for v in form.getlist(name) if isinstance(v, str) and v.strip()]


def _int(form: Any, name: str, label: str, *, optional: bool = False) -> int | None:
    raw = _text(form, name)
    cleaned = _NUMBER_CLEAN.sub("", raw.lower().replace("tl", ""))
    if not cleaned:
        if optional:
            return None
        raise ProfileInputError(f"{label} boş bırakılamaz.")
    if not cleaned.isdigit():
        raise ProfileInputError(f"{label} bir sayı olmalı (ör. 1150000).")
    return int(cleaned)


def parse_profile_form(form: Any, current: Profile) -> Profile:
    """Build the new profile from the posted form (every field; unchecked boxes = off)."""
    data = current.model_dump(mode="json")
    mode = _text(form, "mode") or data["mode"]
    provider = _text(form, "ai_provider") or data["ai"]["provider"]
    data["mode"] = mode
    data["ai"] = {
        "provider": provider,
        "model": _text(form, "ai_model") or None,
        "daily_limit": _int(form, "ai_daily_limit", "Günlük otomatik analiz sınırı"),
        "hourly_user_limit": _int(form, "ai_hourly_limit", "Saatlik elle analiz sınırı"),
    }
    data["platforms"] = _list(form, "platform")
    paint = {
        "hide_hood_roof": _text(form, "hide_hood_roof") == "1",
        "hide_heavy_paint": _text(form, "hide_heavy_paint") == "1",
        "hide_structural": True,
    }
    data["filters"] = {
        "price_min": _int(form, "price_min", "En düşük fiyat"),
        "price_max": _int(form, "price_max", "En yüksek fiyat"),
        "budget": _int(form, "budget", "Bütçe", optional=True),
        "year_min": _int(form, "year_min", "En eski model yılı", optional=True),
        "year_max": _int(form, "year_max", "En yeni model yılı", optional=True),
        "km_max": _int(form, "km_max", "En yüksek km", optional=True),  # blank = no limit
        "km_max_exempt": _list(form, "km_exempt"),
        "automatic_only": _text(form, "automatic_only") == "1",
        "makes": _list(form, "make"),
        "favourites": _list(form, "favourite"),
        "show_risky": _list(form, "risky"),
        "base_city": _text(form, "base_city") or None,
        "paint": paint,
    }
    data["schedule"] = {
        "active_hours": {"start": _text(form, "active_start"), "end": _text(form, "active_end")},
        "days": _list(form, "day"),
    }
    data["storage"] = {"data_dir": _text(form, "data_dir") or None}
    data["notify"] = {"telegram": _text(form, "telegram") == "1"}
    try:
        return Profile.model_validate(data)
    except ValidationError as exc:
        raise ProfileInputError(f"Ayarlar kaydedilmedi: {profile_error_text(exc)}.") from None


# --------------------------------------------------------------------------- saving


def schedule_reevaluation(ctx: AppContext, *, runner: Callable[..., Any] | None = None) -> bool:
    """Re-evaluate every stored listing in the background, silently (no Telegram card). A save
    while a run is going marks one more run. False when no pipeline can do it."""
    run = runner or getattr(ctx.pipeline, "reevaluate_all", None)
    if run is None:
        return False
    state = ctx.extras.get(REEVAL_KEY)
    if not isinstance(state, dict):
        state = {"task": None, "again": False}
        ctx.extras[REEVAL_KEY] = state
    task = state.get("task")
    if task is not None and not task.done():
        state["again"] = True
        return True

    async def worker() -> None:
        while True:
            state["again"] = False
            try:
                summary = await run(queue_ai=True)
                log.info("profil sonrası yeniden değerlendirme: %s", getattr(summary, "message", lambda: summary)())
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - logged; the panel stays usable
                log.exception("re-evaluation after the profile save failed")
            if not state["again"]:
                return

    state["task"] = asyncio.get_running_loop().create_task(worker(), name="kelepir-profile-reevaluate")
    return True


async def save_profile_change(ctx: AppContext, profile: Profile) -> str:
    """Write the profile, apply it to the live configuration and start the re-evaluation."""
    old_settings = ctx.config.settings
    path = profile_path(ctx.config.paths)
    await asyncio.to_thread(save_profile, path, profile)
    overrides = await repo.get_settings_overrides(ctx.db)
    dropped: list[str] = []
    for key, value in profile_overrides(profile).items():
        # The user just changed this value in the profile: a DB override on the same key would hide
        # it (DB > profile), so it goes. Unchanged values keep their override.
        if key in overrides and setting_value(old_settings, key) != value:
            await repo.delete_settings_override(ctx.db, key)
            dropped.append(key)
    if dropped:
        overrides = await repo.get_settings_overrides(ctx.db)
        log.info("profile save removed panel overrides: %s", ", ".join(dropped))
    ctx.config = await asyncio.to_thread(rebuild_bundle, ctx.config, profile, overrides)
    for warning in ctx.config.warnings:
        log.warning("ayar uyarısı: %s", warning)
    started = schedule_reevaluation(ctx)
    message = "Ayarlar kaydedildi."
    if started:
        message += " Kayıtlı ilanlar yeni ayarlarla arka planda yeniden değerlendiriliyor (bildirim gönderilmez)."
    if ctx.config.warnings:
        message += " Uyarı: " + "; ".join(ctx.config.warnings[:3])
    return message
