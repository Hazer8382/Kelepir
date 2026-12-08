"""Pydantic models for ``config/settings.yaml`` and ``data/secrets.yaml``.

Defaults equal the spec values, so a missing key falls back to the spec. Unknown keys are
rejected (catches YAML typos). Thresholds in settings.yaml are percentage points (``-8`` =
8 % below fair value); use :meth:`TierThresholds.fraction_for` to get the fraction used in code.
"""

from __future__ import annotations

import fnmatch
import re
import unicodedata
from datetime import time
from pathlib import Path
from typing import Any, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from kelepir.core.enums import Confidence, JobKind, SellerType, Tier
from kelepir.core.timeutil import in_window


class ConfigModel(BaseModel):
    """Base for config sections: unknown keys are errors."""

    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- sections


class AppSection(ConfigModel):
    timezone: str = "Europe/Istanbul"
    base_city: str | None = None  # set by the profile (setup wizard)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"


class PathsSection(ConfigModel):
    """Raw path strings; ``%VAR%``, ``$VAR``, ``${VAR}`` and ``~`` are expanded by the loader.

    Relative paths are relative to the repo root. ``KELEPIR_DATA_DIR`` overrides ``data_dir``.
    """

    data_dir: str = "data"
    watch_dir: str = "%USERPROFILE%/Downloads/Kelepir/gelen"
    processed_dir: str = "%USERPROFILE%/Downloads/Kelepir/islenen"


class PriceSection(ConfigModel):
    """F2 price band and the hard budget (spec 0)."""

    band_min: int = 500_000
    band_max: int = 2_000_000
    budget_after_negotiation: int = 2_000_000  # no budget = the band's upper end
    kdv_multiplier: float = 1.20
    placeholder_prices: list[int] = Field(
        default_factory=lambda: [1, 111_111, 999_999, 1_111_111, 1_234_567, 9_999_999, 12_345_678]
    )

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.band_min >= self.band_max:
            raise ValueError("price.band_min must be below price.band_max")
        if not (self.band_min <= self.budget_after_negotiation <= self.band_max):
            raise ValueError("price.budget_after_negotiation must lie inside the price band")
        if not (1.0 <= self.kdv_multiplier <= 1.5):
            raise ValueError("price.kdv_multiplier must be between 1.0 and 1.5")
        return self


class TierThresholds(ConfigModel):
    """r thresholds per tier in percentage points (negative)."""

    P1: float
    P2: float
    P3: float
    P4: float

    @model_validator(mode="after")
    def _negative(self) -> Self:
        for name in ("P1", "P2", "P3", "P4"):
            if getattr(self, name) >= 0:
                raise ValueError(f"threshold {name} must be negative (percentage points)")
        return self

    def pp_for(self, tier: Tier) -> float:
        """Threshold in percentage points; tier X has no threshold (it fails F1)."""
        if tier is Tier.X:
            raise ValueError("tier X has no price threshold (it fails F1)")
        return float(getattr(self, Tier(tier).value))

    def fraction_for(self, tier: Tier) -> float:
        """Threshold as a fraction (``-8`` pp -> ``-0.08``)."""
        return self.pp_for(tier) / 100.0


class LoudAraRule(ConfigModel):
    """Decision rows 7-9: loud only if <= max_km, seller type, r <= max_r_pp and confidence."""

    max_km: float = 300
    seller_types: list[SellerType] = Field(default_factory=lambda: [SellerType.PRIVATE])
    max_r_pp: float = -10
    min_confidence: Confidence = Confidence.MEDIUM


class ThresholdsSection(ConfigModel):
    """Named thresholds of spec 6.5/6.6 (percentage points unless noted)."""

    detail: TierThresholds = Field(default_factory=lambda: TierThresholds(P1=-8, P2=-10, P3=-15, P4=-15))
    row: TierThresholds = Field(default_factory=lambda: TierThresholds(P1=-10, P2=-12, P3=-18, P4=-18))
    risky_cheap_pp: float = -22
    low_confidence_pp: float = -12
    very_cheap_banner_pp: float = -25
    p_budget_alinir: float = Field(default=0.5, ge=0, le=1)
    p_budget_ara_min: float = Field(default=0.2, ge=0, le=1)
    loud_ara: LoudAraRule = Field(default_factory=LoudAraRule)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.p_budget_ara_min > self.p_budget_alinir:
            raise ValueError("thresholds.p_budget_ara_min must not exceed p_budget_alinir")
        return self


class DistanceBand(ConfigModel):
    max_km: float = Field(gt=0)
    pp: float = Field(ge=0)


class DistanceSection(ConfigModel):
    """Distance strictness (spec 6.5): pp are added to the strictness of the r threshold.

    effective_threshold_pp = tier_threshold_pp - distance_pp (e.g. -8 - 2 = -10).
    """

    base_city: str | None = None  # null = no distance rule (the profile sets it)
    same_city_pp: float = 0
    bands: list[DistanceBand] = Field(
        default_factory=lambda: [DistanceBand(max_km=300, pp=2), DistanceBand(max_km=600, pp=4)]
    )
    beyond_pp: float = 6
    unknown_pp: float = 4

    @field_validator("bands")
    @classmethod
    def _sorted(cls, bands: list[DistanceBand]) -> list[DistanceBand]:
        limits = [b.max_km for b in bands]
        if limits != sorted(limits) or len(set(limits)) != len(limits):
            raise ValueError("distance.bands must be strictly ascending by max_km")
        return bands


class TimeWindow(ConfigModel):
    """Daily window [start, end); may wrap midnight."""

    start: time
    end: time

    def contains(self, t: time) -> bool:
        return in_window(t, self.start, self.end)


class NotificationsSection(ConfigModel):
    quiet_hours: TimeWindow = Field(default_factory=lambda: TimeWindow(start=time(23, 0), end=time(8, 0)))
    loud_budget_preset: str = "normal"
    loud_budget_presets: dict[str, int] = Field(default_factory=lambda: {"az": 4, "normal": 8, "cok": 15})
    alinmaz_group_per_hour: int = 3
    bundle_interval_min: int = 60
    morning_digest_time: time = time(7, 45)
    evening_digest_time: time = time(21, 30)
    windows_toast: bool = False

    @model_validator(mode="after")
    def _preset(self) -> Self:
        if self.loud_budget_preset not in self.loud_budget_presets:
            raise ValueError("notifications.loud_budget_preset must be a key of loud_budget_presets")
        return self

    @property
    def loud_budget(self) -> int:
        """Maximum loud notifications per day for the active preset."""
        return self.loud_budget_presets[self.loud_budget_preset]


class ClaudeTimeouts(ConfigModel):
    extract: int = 180
    analyze: int = 600
    model_research: int = 600
    test: int = 90

    def for_kind(self, kind: JobKind) -> int:
        return int(getattr(self, JobKind(kind).value))


class ClaudeCaps(ConfigModel):
    """Automatic lane cap per day; the user lane is rate limited. U24 (decisions.md, 2026-11-30
    evening): the AI decides every listing the hard rules do not, so the automatic lane runs ~100
    new listings a day plus the backlog: 150 in both phases; the overflow waits in the persistent
    queue for the next day."""

    phase: Literal["development", "production"] = "development"
    auto_daily_development: int = 150
    auto_daily_production: int = 150
    user_hourly: int = 20

    @property
    def auto_daily_cap(self) -> int:
        if self.phase == "development":
            return self.auto_daily_development
        return self.auto_daily_production


class ClaudeSection(ConfigModel):
    """``claude -p`` settings (spec 0.5, 7). ``binary: auto`` discovers the VS Code bundle.

    ``webfetch_allow``: the only hosts claude's WebFetch may open (default-deny; a ``www.`` twin
    is added for registrable domains). sahibinden.com / arabam.com / shbdn.com are refused even
    if listed (kelepir.ai.claude_cli drops entries that overlap a blocked domain).
    """

    binary: str = "auto"
    model: str = "opus"
    model_overrides: dict[JobKind, str] = Field(default_factory=dict)
    max_turns: int = 12
    max_turns_extract: int = 8
    timeouts_s: ClaudeTimeouts = Field(default_factory=ClaudeTimeouts)
    caps: ClaudeCaps = Field(default_factory=ClaudeCaps)
    max_concurrent: int = Field(default=2, ge=1, le=4)
    usage_limit_probe_min: int = 30
    tools_extract: list[str] = Field(default_factory=lambda: ["Read"])
    tools_analyze: list[str] = Field(default_factory=lambda: ["Read", "WebSearch", "WebFetch"])
    blocked_web_domains: list[str] = Field(default_factory=lambda: ["sahibinden.com", "arabam.com"])
    webfetch_allow: list[str] = Field(
        default_factory=lambda: [
            # Turkish sites of the makes in config/models.yaml (trim lists, brochures, recalls)
            "toyota.com.tr", "renault.com.tr", "dacia.com.tr", "fiat.com.tr", "honda.com.tr", "hyundai.com",
            "kia.com", "vw.com.tr", "skoda.com.tr", "seat.com.tr", "suzuki.com.tr", "nissan.com.tr",
            "peugeot.com.tr", "citroen.com.tr", "opel.com.tr", "ford.com.tr",
            # kasko list, owner complaints and forum threads, generation/engine facts
            "tsb.org.tr", "sikayetvar.com", "donanimhaber.com", "tr.wikipedia.org", "en.wikipedia.org",
        ]
    )
    research_cache_ttl_days: int = 7
    # extension 1.6: room for the Gözcü's damage / ekspertiz images (foto-91...96) and 6 gallery photos
    max_images_per_call: int = 14
    api_fallback_enabled: bool = False

    @field_validator("webfetch_allow")
    @classmethod
    def _bare_hosts(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            host = str(raw).strip().lower().strip(".")
            labels = host.split(".")
            ok = len(labels) >= 2 and labels[-1].isalpha() and all(
                0 < len(label) <= 63 and label[0] != "-" and label[-1] != "-"
                and all(ch.isascii() and (ch.isalnum() or ch == "-") for ch in label)
                for label in labels
            )
            if not ok:
                raise ValueError(f"claude.webfetch_allow: {raw!r} is not a bare host name (e.g. toyota.com.tr)")
            if host not in out:
                out.append(host)
        return out

    def model_for(self, kind: JobKind) -> str:
        return self.model_overrides.get(JobKind(kind), self.model)


class FirsatSection(ConfigModel):
    """What makes an automatic 📞 ARA verdict a Telegram card in minimal mode (the Telegram policy
    after decisions.md U15–U21: ⭐ FIRSAT / ✅ ALINIR loud and ⚠️ RİSKLİ AMA UCUZ silent always are
    one, ⏳ İnceleniyor and hidden verdicts never; a favourite with olur 🟢 passes anyway): every
    condition must hold. ``min_discount_pct`` is percent (3 = r <= -0.03); ``min_confidence`` low
    and ``min_budget_p`` 0 mean no condition."""

    tiers: list[Tier] = Field(default_factory=lambda: [Tier.P1, Tier.P2])
    min_discount_pct: float = Field(default=3.0, ge=0, le=50)
    min_confidence: Confidence = Confidence.LOW
    min_budget_p: float = Field(default=0.0, ge=0, le=1)

    @field_validator("tiers")
    @classmethod
    def _priority_tiers(cls, values: list[Tier]) -> list[Tier]:
        out: list[Tier] = []
        for tier in values:
            if tier is Tier.X:
                raise ValueError("telegram.firsat.tiers may only list P1, P2, P3, P4 (X never passes F1)")
            if tier not in out:
                out.append(tier)
        if not out:
            raise ValueError("telegram.firsat.tiers needs at least one tier (e.g. [P1, P2])")
        return out

    @property
    def max_r(self) -> float:
        """The highest r (fraction) that still counts as a discount: 3 % -> -0.03."""
        return -self.min_discount_pct / 100.0


class TelegramSection(ConfigModel):
    """Telegram is optional locally; token and chat_id live in data/secrets.yaml.

    ``minimal`` (decisions.md U14, default on): automatic messages are only real opportunities
    (the Telegram policy after decisions.md U15–U21: ⭐ FIRSAT / ✅ ALINIR loud and ⚠️ RİSKLİ AMA
    UCUZ silent always, 📞 ARA only when it passes ``firsat``, ⏳ İnceleniyor and hidden verdicts
    never; a favourite with olur 🟢 passes anyway; one card per listing, again only after an
    upgrade 📞 -> ✅/⭐ or a price drop of at least 3 %) and the critical alerts (Gözcü verification
    wall, Gözcü silent, Claude login); no digests, bundles, backups, recovery or status notices.
    Off = the U13 behaviour. Listings the user sent always get their card; commands answer on
    demand."""

    enabled: bool = False
    minimal: bool = True
    poll_timeout_s: int = 25
    caption_max: int = 900
    text_max: int = 4096
    firsat: FirsatSection = Field(default_factory=FirsatSection)


class CorporateSourceSection(ConfigModel):
    """A compliant corporate source (spec 4.3). First crawl = current stock, evaluated quietly
    ('Mevcut stok': panel only, no alerts, no automatic AI)."""

    enabled: bool = True
    sitemap_url: str
    interval_min: int = 120
    max_details_per_run: int = 20
    # Initial phase (current stock): detail pages per run until every listed URL was processed
    # once; None = sources.base.FIRST_RUN_BUDGET (400), 0 = the regular budget only.
    first_run_max_details: int | None = Field(default=None, ge=0)
    delay_s: float = 2.5
    baseline_first_run: bool = True


def make_key(value: str | None) -> str:
    """'Toyota' / 'TOYOTA' / ' toyota ' -> 'toyota' (also 'İ'/'ı' -> 'i', accents dropped)."""
    text = unicodedata.normalize("NFKD", (value or "").replace("İ", "I").replace("ı", "i"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).casefold().split())


class IntercitySection(CorporateSourceSection):
    """Intercity 2.El (decisions.md U33). ``makes``: read the whole stock of these makes only (the
    site's ``marka`` search parameter, no price band); other makes are never stored or shown. Empty =
    every make inside the F2 price band (the behaviour before U33). ``show_all``: every listing of
    the source (of ``makes`` when set) is shown and announced: the model list (F1) and the price band
    (F2) become notes, a hard-rule verdict is a visible ❌ with its reason, every new listing is a
    Telegram card + panel notice, a sale / price change is told like a ⭐ Takip listing."""

    makes: list[str] = Field(default_factory=list)
    show_all: bool = False

    def make_allowed(self, make: str | None) -> bool:
        """True when ``makes`` is empty or holds ``make`` (case/diacritic-insensitive)."""
        if not self.makes:
            return True
        return make_key(make) in {make_key(m) for m in self.makes if make_key(m)}


class ImapSection(ConfigModel):
    enabled: bool = False
    host: str = "imap.gmail.com"
    port: int = 993
    folder: str = "INBOX"
    idle_reissue_min: int = 22
    poll_fallback_min: int = 5
    silence_alert_h: int = 36


class WatchFolderSection(ConfigModel):
    enabled: bool = True
    group_window_s: int = 90
    poll_interval_s: float = 5.0


class TsbSection(ConfigModel):
    enabled: bool = True
    base_url: str = "https://www.tsb.org.tr"
    check_interval_h: int = 168
    stale_alert_days: int = 45


class SourcesSection(ConfigModel):
    renew: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            sitemap_url="https://renewturkiye.com/sitemap.xml", interval_min=120
        )
    )
    toyota: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            sitemap_url="https://www.toyota.com.tr/sitemap-cars.xml", interval_min=240
        )
    )
    otokoc: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            sitemap_url="https://www.otokocikinciel.com/sitemap/adverts.xml", interval_min=120
        )
    )
    # Added 2026-11-29 (docs/research/more_sources.json). For Intercity / Nissan NIC 'sitemap_url' is
    # the entry URL (JSON search endpoint / city list page): those sites have no usable sitemap.
    # Intervals = the research's polling budget (integrator_notes): Intercity 3 h, the others 4 h.
    ford2el: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            sitemap_url="https://www.fordikinciel.com/sitemap.xml", interval_min=240
        )
    )
    otoshops: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            sitemap_url="https://www.otoshops.com/sitemap-araclar.xml", interval_min=240
        )
    )
    intercity: IntercitySection = Field(
        default_factory=lambda: IntercitySection(
            sitemap_url="https://intercity2.com/api/search/", interval_min=180, max_details_per_run=10, delay_s=3.0
        )
    )
    nissan_nic: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            sitemap_url="https://ikinciel.nissan.com.tr/ikinci-el/konya", interval_min=240, max_details_per_run=10,
            delay_s=3.0,
        )
    )
    # MAYBE verdicts: no adapter yet, shipped disabled (enabling them has no effect today).
    plan2: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            enabled=False, sitemap_url="https://www.2plan.com.tr/sitemap.xml", interval_min=1440
        )
    )
    suvmarket: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            enabled=False, sitemap_url="https://www.suvmarket.com/sitemap.xml", interval_min=1440
        )
    )
    ayvens: CorporateSourceSection = Field(
        default_factory=lambda: CorporateSourceSection(
            enabled=False, sitemap_url="https://usedcars.ayvens.com/tr-tr/sitemap_0.xml", interval_min=1440
        )
    )
    imap: ImapSection = Field(default_factory=ImapSection)
    watch_folder: WatchFolderSection = Field(default_factory=WatchFolderSection)
    tsb: TsbSection = Field(default_factory=TsbSection)


class HttpSection(ConfigModel):
    """Shared HTTP client settings. The built-in denylist cannot be removed, only extended."""

    user_agent: str = "KelepirRadar/1.0 (kisisel kullanim)"
    timeout_s: float = 20.0
    min_interval_s: float = 2.5
    extra_denylist: list[str] = Field(default_factory=list)
    corporate_domains: list[str] = Field(
        default_factory=lambda: ["renewturkiye.com", "toyota.com.tr", "otokocikinciel.com", "fordikinciel.com",
                                 "otoshops.com", "intercity2.com", "ikinciel.nissan.com.tr"]
    )
    proxy: str | None = None
    ca_bundle: str | None = None

    @field_validator("user_agent")
    @classmethod
    def _ascii(cls, value: str) -> str:
        if not value.isascii():
            raise ValueError("http.user_agent must be ASCII (HTTP header)")
        return value


class NegotiationPrior(ConfigModel):
    """Expected discount from the ask, in percent (spec 6.5)."""

    low_pct: float = Field(ge=0, le=50)
    high_pct: float = Field(ge=0, le=50)
    floor_pct: float = Field(default=0, ge=0, le=50)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.low_pct > self.high_pct or self.floor_pct > self.high_pct:
            raise ValueError("negotiation prior needs floor_pct <= high_pct and low_pct <= high_pct")
        return self


def _default_negotiation() -> dict[SellerType, NegotiationPrior]:
    return {
        SellerType.CORPORATE_FIXED: NegotiationPrior(low_pct=0, high_pct=2, floor_pct=0),
        SellerType.GALLERY: NegotiationPrior(low_pct=3, high_pct=5, floor_pct=1),
        SellerType.PRIVATE: NegotiationPrior(low_pct=5, high_pct=8, floor_pct=2),
        SellerType.UNKNOWN: NegotiationPrior(low_pct=3, high_pct=6, floor_pct=1),
    }


class ValuationSection(ConfigModel):
    km_knots: list[int] = Field(default_factory=lambda: [50_000, 100_000, 150_000, 200_000])
    min_sigma: float = 0.05
    min_comps: int = 8
    learned_damage_min_rows: int = 30
    comps_window_days: int = 45
    negotiation: dict[SellerType, NegotiationPrior] = Field(default_factory=_default_negotiation)

    @model_validator(mode="after")
    def _all_seller_types(self) -> Self:
        missing = [s.value for s in SellerType if s not in self.negotiation]
        if missing:
            raise ValueError(f"valuation.negotiation is missing seller types: {missing}")
        return self


class CostsSection(ConfigModel):
    """Purchase cost estimates (spec 6.5 costs line); ranges are (low, high) TL."""

    noter_tl: tuple[int, int] = (4_000, 4_500)
    noter_increase_2027_pct: float = 28
    gos_tl: int = 244
    ekspertiz_tl: tuple[int, int] = (10_000, 12_000)
    sbm_query_tl: int = 660
    traffic_insurance_tl: tuple[int, int] = (9_000, 38_000)
    kasko_tl: int = 13_000
    mtv_annual_tl: tuple[int, int] = (12_800, 15_400)
    travel_tl_per_km: float = 3.5


class UiSection(ConfigModel):
    """Local web panel (spec 0.5: bound to 127.0.0.1:8765).

    A non-loopback ``host`` is refused at startup unless ``allow_remote`` is true AND
    data/secrets.yaml holds ``panel.token`` (>= 16 characters). With ``allow_remote`` on, every
    request needs a session: the login page takes the token once and sets an HttpOnly,
    SameSite=Strict cookie valid ``session_days`` days (``kelepir.ui.auth``). ``allowed_hosts`` are
    extra Host-header names for remote use (e.g. the PC's Tailscale/MagicDNS name).
    Upload limits: per file (MB) and per submission (count); the request size limit follows them.
    """

    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    allow_remote: bool = False
    allowed_hosts: list[str] = Field(default_factory=list)
    session_days: int = Field(default=30, ge=1, le=365)
    max_upload_mb: int = Field(default=40, ge=1, le=200)
    max_upload_files: int = Field(default=30, ge=1, le=100)

    @field_validator("host")
    @classmethod
    def _bare_host(cls, value: str) -> str:
        text = value.strip()
        if not text or "://" in text or any(ch in text for ch in "/\\ \t"):
            raise ValueError("ui.host must be a bare address such as 127.0.0.1")
        return text

    @field_validator("allowed_hosts")
    @classmethod
    def _host_names(cls, values: list[str]) -> list[str]:
        names = [v.strip().lower() for v in values if v.strip()]
        if any(n == "*" or "://" in n or "/" in n for n in names):
            raise ValueError("ui.allowed_hosts entries must be plain host names (no '*', scheme or path)")
        return names


class OpsSection(ConfigModel):
    heartbeat_s: int = 10
    watchdog_stale_s: int = 120
    backup_time: time = time(3, 30)
    backup_keep: int = 14
    analiz_retention_days: int = 30
    raw_retention_days: int = 14
    healthchecks_interval_min: int = 5


# Browser-only sites the Gözcü watches by default (ListingSource values): decisions.md U12, U20, U22
# (2026-11-30: only sahibinden/arabam in the Gözcü).
GOZCU_SITES: tuple[str, ...] = ("sahibinden", "arabam")
_HOURS_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})\s*$")


def parse_hours(value: str) -> tuple[time, time]:
    """``"07:00-24:00"`` -> (07:00, 00:00): a daily window [start, end); ``24:00`` = end of day."""
    match = _HOURS_RE.match(str(value or ""))
    if match is None:
        raise ValueError("expected a daily window such as 07:00-24:00")
    h1, m1, h2, m2 = (int(g) for g in match.groups())
    if not (0 <= h1 <= 23 and 0 <= m1 <= 59 and 0 <= m2 <= 59 and (0 <= h2 <= 23 or (h2, m2) == (24, 0))):
        raise ValueError("hours must be 00:00-23:59 (24:00 only as the end)")
    return time(h1, m1), time(0, 0) if h2 == 24 else time(h2, m2)


class GozcuSection(ConfigModel):
    """Gözcü (decisions.md U12): the user's own, visible Chrome in a separate Windows VM watches the
    browser-only sites (extension 1.2 'Gözcü modu'); the app never requests them. The app evaluates
    its list captures and reads its status files (``gozcu-durum.json``): a Telegram alert when a tab
    waits for a verification or reports an error (reminder after 2 h, a note when it recovers) and
    when neither a status nor a capture arrived for ``silence_alert_min`` minutes inside
    ``active_hours`` (the window the Gözcü reports in its status files wins when it sends one).
    ``notify_baseline``: the rows of a tab's first scan are notified too (default:
    evaluated quietly, panel only). ``enabled: false`` turns the Gözcü alerts off; captures that
    still arrive are evaluated as usual."""

    enabled: bool = True
    active_hours: str = "07:00-24:00"
    silence_alert_min: int = Field(default=45, ge=10, le=1440)
    sites: list[str] = Field(default_factory=lambda: list(GOZCU_SITES))
    notify_baseline: bool = False
    # U29: listings the user asked about (a sahibinden/arabam link in Telegram or the panel)
    # re-open a followed listing this often (2026-12-01, user: "takip ettiğim her ilanı saatte bir tara")
    request_followup_h: int = Field(default=1, ge=1, le=72)
    request_open_note_min: int = Field(default=30, ge=5, le=1440)  # one 'Gözcü henüz açmadı' note
    request_reai_price_pct: float = Field(default=2.0, ge=0.0, le=50.0)  # AI again only after this price move

    @field_validator("active_hours")
    @classmethod
    def _hours(cls, value: str) -> str:
        parse_hours(value)
        return str(value).strip()

    @field_validator("sites")
    @classmethod
    def _browser_only_sites(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            name = str(raw).strip().lower()
            if name not in GOZCU_SITES:
                raise ValueError("gozcu.sites may only list " + ", ".join(GOZCU_SITES))
            if name not in out:
                out.append(name)
        return out

    @property
    def window(self) -> TimeWindow:
        start, end = parse_hours(self.active_hours)
        return TimeWindow(start=start, end=end)

    def is_active(self, t: time) -> bool:
        """Inside the active hours (a window whose start equals its end covers the whole day)."""
        start, end = parse_hours(self.active_hours)
        return True if start == end else in_window(t, start, end)


class AiSection(ConfigModel):
    """The AI switch of settings.yaml / a DB override (decisions.md U34). ``provider`` None = not set
    here (the profile's ``ai.provider``, else ``claude_cli``); ``none`` switches the AI off and wins
    over the profile: no ANALYZE / EXTRACT / MODEL_RESEARCH call, the verdicts are the rules' own
    ('yapay zekâ kapalı'), queued AI jobs wait unclaimed. ``model``: the provider's model (optional)."""

    provider: Literal["none", "claude_cli", "anthropic", "openai", "gemini"] | None = None
    model: str | None = None

    @field_validator("provider", mode="before")
    @classmethod
    def _provider(cls, value: Any) -> Any:
        if value is None:
            return None
        text = str(value).strip().lower()
        return text or None

    @property
    def off(self) -> bool:
        """``provider: none``: the AI is switched off."""
        return self.provider == "none"


def _family_key_text(value: str | None) -> str:
    return str(value or "").strip().lower()


class FocusSection(ConfigModel):
    """Focus families (decisions.md U34, the owner: "only Corolla Hybrid, every one to Telegram").

    ``families``: models.yaml family keys or glob patterns (``corolla*hybrid*``; case-insensitive);
    empty = no focus (everything below is off). ``label``: the Turkish name in reasons and messages.
    ``only``: F1 rejects every listing outside the focus ("yalnız <label> aranıyor"), the Gözcü's model
    list holds only the focus families (a source's ``show_all`` then applies only through the focus).
    ``notify_all``: every focus listing is shown like a U33 show-all listing (F1/F2 are notes, a
    hard-rule reject is a visible ❌ with its reason) and every NEW one (not baseline stock) is one
    loud Telegram card + panel notice whatever its verdict; its sale / price changes are told. These
    focus messages ring inside the quiet hours too (the silent mode still mutes them)."""

    families: list[str] = Field(default_factory=list)
    label: str = "seçili model"
    only: bool = False
    notify_all: bool = False

    @field_validator("families")
    @classmethod
    def _patterns(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            text = _family_key_text(raw)
            if text and text not in out:
                out.append(text)
        return out

    @property
    def active(self) -> bool:
        return bool(self.families)

    @property
    def only_active(self) -> bool:
        """F1 rejects listings outside the focus (and the Gözcü list holds only its families)."""
        return self.active and self.only

    @property
    def notify_active(self) -> bool:
        """Every focus listing is shown and announced (U34)."""
        return self.active and self.notify_all

    def matches(self, family_key: str | None) -> bool:
        """Whether a models.yaml family key is a focus family (exact key or glob pattern)."""
        key = _family_key_text(family_key)
        return bool(key) and any(fnmatch.fnmatchcase(key, pattern) for pattern in self.families)


class FiltersSection(ConfigModel):
    """Release 1.1 profile filters (``kelepir.config.profile``; decision U31). The defaults are
    today's behaviour: only real automatics pass F3 and no model-year range is applied."""

    automatic_only: bool = True  # F3: manual / single-clutch AMT fail; false = allowed (a note)
    year_min: int | None = Field(default=None, ge=1950, le=2100)
    year_max: int | None = Field(default=None, ge=1950, le=2100)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.year_min is not None and self.year_max is not None and self.year_min > self.year_max:
            raise ValueError("filters.year_min must not exceed filters.year_max")
        return self


class Settings(ConfigModel):
    """Validated ``config/settings.yaml`` (plus runtime overrides from the DB)."""

    version: int = 1
    app: AppSection = Field(default_factory=AppSection)
    paths: PathsSection = Field(default_factory=PathsSection)
    price: PriceSection = Field(default_factory=PriceSection)
    thresholds: ThresholdsSection = Field(default_factory=ThresholdsSection)
    distance: DistanceSection = Field(default_factory=DistanceSection)
    notifications: NotificationsSection = Field(default_factory=NotificationsSection)
    claude: ClaudeSection = Field(default_factory=ClaudeSection)
    telegram: TelegramSection = Field(default_factory=TelegramSection)
    sources: SourcesSection = Field(default_factory=SourcesSection)
    http: HttpSection = Field(default_factory=HttpSection)
    valuation: ValuationSection = Field(default_factory=ValuationSection)
    costs: CostsSection = Field(default_factory=CostsSection)
    ui: UiSection = Field(default_factory=UiSection)
    ops: OpsSection = Field(default_factory=OpsSection)
    gozcu: GozcuSection = Field(default_factory=GozcuSection)
    filters: FiltersSection = Field(default_factory=FiltersSection)
    ai: AiSection = Field(default_factory=AiSection)  # U34: 'provider: none' = rules only
    focus: FocusSection = Field(default_factory=FocusSection)  # U34: focus families (default: none)


class ResolvedPaths(ConfigModel):
    """Absolute paths derived from settings + environment (see ``loader.resolve_paths``)."""

    repo_root: Path
    config_dir: Path
    data_dir: Path
    db_path: Path
    analiz_dir: Path
    raw_dir: Path
    backups_dir: Path
    logs_dir: Path
    secrets_path: Path
    watch_dir: Path
    processed_dir: Path

    @property
    def tsb_dir(self) -> Path:
        """Dated TSB XLSX snapshots (kept outside ``raw``, whose 14-day retention would delete them)."""
        return self.data_dir / "tsb"

    def data_dirs(self) -> list[Path]:
        """Directories created on first run (data, analiz, raw, backups, logs, watch, processed)."""
        return [
            self.data_dir,
            self.analiz_dir,
            self.raw_dir,
            self.backups_dir,
            self.logs_dir,
            self.watch_dir,
            self.processed_dir,
        ]


# --------------------------------------------------------------------------- secrets


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str) and value.strip() == "":
        return None
    return value


class _SecretsModel(ConfigModel):
    @model_validator(mode="before")
    @classmethod
    def _blanks(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: _blank_to_none(v) for k, v in data.items()}
        return data


class TelegramSecrets(_SecretsModel):
    token: SecretStr | None = None
    chat_id: int | None = None
    test_token: SecretStr | None = None
    test_chat_id: int | None = None


class ImapSecrets(_SecretsModel):
    user: str | None = None
    app_password: SecretStr | None = None


class HealthchecksSecrets(_SecretsModel):
    ping_url: SecretStr | None = None


class ExtensionSecrets(_SecretsModel):
    bearer_token: SecretStr | None = None


class PanelSecrets(_SecretsModel):
    """Remote panel password; used only with ``ui.allow_remote: true`` and only when it has at least
    :data:`MIN_LENGTH` characters (a shorter value is kept but ignored: remote access stays refused
    with a Turkish message, the secrets file still loads). Set it in Ayarlar → Uzaktan erişim."""

    MIN_LENGTH: ClassVar[int] = 16

    token: SecretStr | None = None

    @property
    def usable(self) -> bool:
        """True when a token of at least MIN_LENGTH characters is set."""
        return self.token is not None and len(self.token.get_secret_value().strip()) >= self.MIN_LENGTH


class AiKeysSecrets(_SecretsModel):
    """Release 1.1 AI provider API keys (``ai_keys``; kelepir.ai.providers reads them). Blank = unset.
    Never logged, never put in the claude CLI environment."""

    anthropic: SecretStr | None = None
    openai: SecretStr | None = None
    gemini: SecretStr | None = None


class Secrets(ConfigModel):
    """Validated ``data/secrets.yaml``. Values are SecretStr: never logged, never sent to claude."""

    telegram: TelegramSecrets = Field(default_factory=TelegramSecrets)
    imap: ImapSecrets = Field(default_factory=ImapSecrets)
    healthchecks: HealthchecksSecrets = Field(default_factory=HealthchecksSecrets)
    extension: ExtensionSecrets = Field(default_factory=ExtensionSecrets)
    panel: PanelSecrets = Field(default_factory=PanelSecrets)
    # Release 1.1 (docs/release/CONTRACT-1.1.md section 2), both optional:
    # gozcu_token: the Gözcü pairing code (X-Kelepir-Token of /api/gozcu/*, kelepir.ui.api_gozcu);
    # panel_password: the panel password of server mode, accepted like panel.token (kelepir.ui.auth).
    gozcu_token: SecretStr | None = None
    panel_password: SecretStr | None = None
    ai_keys: AiKeysSecrets = Field(default_factory=AiKeysSecrets)

    @model_validator(mode="before")
    @classmethod
    def _blank_top_level(cls, data: Any) -> Any:
        if isinstance(data, dict):
            out = {k: _blank_to_none(v) if k in ("gozcu_token", "panel_password") else v for k, v in data.items()}
            for section in ("telegram", "imap", "healthchecks", "extension", "panel", "ai_keys"):
                if section in out and out[section] is None:  # 'ai_keys:' with every key commented out
                    out.pop(section)
            return out
        return data

    @property
    def telegram_configured(self) -> bool:
        return self.telegram.token is not None and self.telegram.chat_id is not None

    @property
    def imap_configured(self) -> bool:
        return self.imap.user is not None and self.imap.app_password is not None
