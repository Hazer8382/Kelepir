"""Gözcü (watcher) files of extension 1.2+ (decisions.md U12; U22: sahibinden and arabam only). Owner:
F inputs (round 3: APP owner).

The Gözcü is the user's own, visible Chrome in a separate Windows VM. Per tab it shows the user's
filtered search (page 1, newest first) and, at the user's interval inside the active hours, saves a
result-page capture into the watched folder: ``kelepir-capture/1`` with ``Gözcü: evet`` in the
``sayfa.txt`` header (``Gözcü ilk tarama: evet`` on a tab's first scan), the ``LİSTE SATIRLARI``
rows, an optional ``rows.json`` and one ``foto-<listing id>.<ext>`` per row. It also writes status
files ``gozcu-durum.json`` (one state per tab). It never works around a challenge: a
verification / login wall stops that tab and the status says so; the app alerts the user
(:mod:`kelepir.app.gozcu`).

Pure apart from reading files and ``app_state`` (nothing here requests anything):

- :func:`gozcu_kind`: which Gözcü input a capture is (``'liste'`` | ``'durum'`` | None);
- :func:`read_json_file` + :func:`parse_status`: tolerant reader of ``gozcu-durum.json`` (unknown
  keys ignored; Turkish or English key names; a list of tabs, a mapping per site or one tab);
- :func:`read_rows` / :func:`rows_json_lines` / :func:`row_photos`: which photo belongs to which row
  (and the rows themselves when ``sayfa.txt`` has none);
- the ``app_state`` keys the app writes (``STATE_*``) and :func:`load_state`, a snapshot with
  Turkish labels for the Durum page, the bot and the health line.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field

from kelepir.config.settings import parse_hours
from kelepir.core.enums import ListingSource
from kelepir.core.models import KModel, RawListing
from kelepir.core.timeutil import from_db, in_window, now, to_tr, tr_tz
from kelepir.db import repo
from kelepir.ingest.capture import (
    MAX_LIST_ROWS,
    gozcu_photo_id,
    is_gozcu_rows_name,
    is_gozcu_status_name,
    parse_page_text,
    site_source,
)
from kelepir.ingest.links import SOURCE_LABELS, parse_link
from kelepir.ingest.textutil import fold
from kelepir.normalize.text import scrub_pii

KIND_LIST = "liste"
KIND_STATUS = "durum"
# A listing page the Gözcü opened by itself after a refresh (decisions.md U20, 'Gözcü detay: evet').
KIND_DETAIL = "detay"
GozcuKind = Literal["liste", "durum", "detay"]
# Gözcü sites the user removed (decisions.md U20: "sil, aklında kalmasın"; named in no doc).
REMOVED_SITES = frozenset({"dod", "carvak", "kavak"})
# Gözcü sites retired by decisions.md U22 (2026-11-30: the Gözcü keeps only sahibinden and arabam);
# their hosts stay refused by kelepir.net.http, so the CLAUDE.md hard rule still names them.
RETIRED_SITES = frozenset({"borusannext", "borusan", "borusan-next", "spoticar"})
# Site keys whose status tabs, captures and stored rows are ignored.
IGNORED_SITES = REMOVED_SITES | RETIRED_SITES

# app_state keys written by kelepir.app.gozcu and read by the Durum page (values: JSON objects,
# timestamps as kelepir.core.timeutil.to_db strings, see load_state for the shapes).
STATE_SITES = "gozcu.sites"  # {site: {state, state_text, since, updated_at, tabs, last_scan_at, ...}}
STATE_HEARTBEAT = "gozcu.heartbeat"  # {at, reported_at, version, tabs}: the last status file
STATE_LAST_CAPTURE = "gozcu.last_capture"  # {at, reported_at, site, rows, new, drops, capture, initial}
STATE_ALERTS = "gozcu.alerts"  # {sites: {site: {state, since, alerted_at, reminded_at, reminders}}, silence}

MAX_STATUS_BYTES = 512_000
MAX_ROWS_BYTES = 4_000_000
MAX_TABS = 50
MAX_DETAIL_CHARS = 300
MAX_URLS = 5
_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp"})


class TabState(StrEnum):
    """State of one Gözcü tab (values stored in app_state; ASCII codes, Turkish labels)."""

    WATCHING = "izleniyor"
    VERIFICATION = "dogrulama"
    ERROR = "hata"
    STOPPED = "durduruldu"
    IDLE = "beklemede"
    UNKNOWN = "bilinmiyor"

    @property
    def label_tr(self) -> str:
        return _STATE_LABELS[self]

    @property
    def phrase_tr(self) -> str:
        """Lower-case phrase after a site name: 'arabam.com doğrulama bekliyor'."""
        return _STATE_PHRASES[self]

    @property
    def is_incident(self) -> bool:
        """States that need the user (a Telegram alert): a verification wall or an error."""
        return self in (TabState.VERIFICATION, TabState.ERROR)

    @property
    def rank(self) -> int:
        """Aggregation order per site (the worst tab decides): verification > error > watching >
        waiting > stopped > unknown."""
        return _STATE_RANKS[self]


_STATE_LABELS = {
    TabState.WATCHING: "İzleniyor",
    TabState.VERIFICATION: "Doğrulama bekliyor",
    TabState.ERROR: "Hata",
    TabState.STOPPED: "Durduruldu",
    TabState.IDLE: "Beklemede",
    TabState.UNKNOWN: "Bilinmiyor",
}
_STATE_PHRASES = {
    TabState.WATCHING: "izleniyor",
    TabState.VERIFICATION: "doğrulama bekliyor",
    TabState.ERROR: "hata veriyor",
    TabState.STOPPED: "durduruldu",
    TabState.IDLE: "beklemede",
    TabState.UNKNOWN: "durumu bilinmiyor",
}
_STATE_RANKS = {
    TabState.VERIFICATION: 5, TabState.ERROR: 4, TabState.WATCHING: 3, TabState.IDLE: 2, TabState.STOPPED: 1,
    TabState.UNKNOWN: 0,
}
# Exact state texts first (extension 1.2 writes 'izleniyor' / 'doğrulama bekliyor' / 'hata'), then
# keyword hints in priority order ('doğrulama bekliyor' must not read as 'bekliyor').
_EXACT_STATES = {
    "izleniyor": TabState.WATCHING, "dogrulama bekliyor": TabState.VERIFICATION, "dogrulama": TabState.VERIFICATION,
    "hata": TabState.ERROR, "durduruldu": TabState.STOPPED, "duraklatildi": TabState.STOPPED,
    "beklemede": TabState.IDLE, "bekliyor": TabState.IDLE,
    "watching": TabState.WATCHING, "ok": TabState.WATCHING, "verification": TabState.VERIFICATION,
    "challenge": TabState.VERIFICATION, "error": TabState.ERROR, "stopped": TabState.STOPPED,
    "paused": TabState.STOPPED, "idle": TabState.IDLE, "waiting": TabState.IDLE,
}
_STATE_HINTS: tuple[tuple[tuple[str, ...], TabState], ...] = (
    (("dogrula", "challenge", "captcha", "robot", "giris", "login", "verif", "cloudflare", "insan oldug"),
     TabState.VERIFICATION),
    (("hata", "error", "basarisiz", "fail", "cokt", "crash"), TabState.ERROR),
    (("saat dis", "uyku", "sleep", "idle"), TabState.IDLE),  # 'aktif saat dışı' is not 'aktif'
    (("durdur", "duraklat", "kapali", "pause", "stop", "disabled"), TabState.STOPPED),
    (("izleniyor", "izlem", "watch", "calisiyor", "running", "aktif"), TabState.WATCHING),
    (("bekle", "wait"), TabState.IDLE),
)

# Key aliases (compared folded, spaces/hyphens as underscores).
_TABS_KEYS = ("sekmeler", "tabs", "siteler", "sites", "durumlar", "kaynaklar")
_SITE_KEYS = ("site", "kaynak", "source", "site_adi", "name")
_STATE_KEYS = ("durum", "state", "status")
_URL_KEYS = ("url", "adres", "arama", "arama_url", "search_url", "href", "link")
_LAST_SCAN_KEYS = ("last_refresh", "son_tarama", "son_tarama_zamani", "last_scan", "last_scan_at", "son_yakalama",
                   "last_capture", "last_capture_at", "son_basarili_tarama", "son_yenileme")
_NEXT_SCAN_KEYS = ("sonraki_tarama", "next_scan", "next_scan_at", "siradaki_tarama", "next_refresh")
_SINCE_KEYS = ("state_since", "durum_baslangic", "since")
_DETAIL_KEYS = ("hata", "error", "mesaj", "message", "detay", "detail", "aciklama", "neden", "reason", "not")
_ROWS_KEYS = ("satir", "satir_sayisi", "satirlar", "rows", "row_count", "ilan_sayisi", "ilan", "listings", "count")
_TIME_KEYS = ("zaman", "time", "yazma_zamani", "yazilma_zamani", "written_at", "updated_at", "guncelleme",
              "captured_at", "yakalama_zamani", "heartbeat", "kalp_atisi", "at")
_VERSION_KEYS = ("surum", "version", "extension_version", "eklenti_surumu")


def _key(name: object) -> str:
    return re.sub(r"[\s-]+", "_", fold(str(name)).strip())


def _folded_map(data: Mapping[str, Any]) -> dict[str, Any]:
    return {_key(k): v for k, v in data.items() if isinstance(k, str)}


def _pick(data: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    return None


def _clean_text(value: object, *, limit: int = MAX_DETAIL_CHARS) -> str | None:
    if isinstance(value, Mapping):
        value = _pick(_folded_map(value), ("mesaj", "message", "detay", "detail", "text", "metin"))
    if value is None or isinstance(value, (bool, list, dict)):
        return None
    text = " ".join(unicodedata.normalize("NFC", str(value)).split())
    if not text:
        return None
    text = scrub_pii(text)  # KVKK: a page message may carry a phone number
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _http_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if re.match(r"^https?://\S+$", text, re.IGNORECASE) and len(text) <= 2000:
        return text
    return None


def parse_time(value: object) -> datetime | None:
    """ISO-8601 text (offset or 'Z'; without one = Istanbul time) or epoch seconds/milliseconds."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = float(value) / 1000.0 if value > 10_000_000_000 else float(value)
        try:
            return datetime.fromtimestamp(seconds, tr_tz())
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00").replace(" ", "T", 1)
        try:
            return to_tr(datetime.fromisoformat(text))
        except ValueError:
            return None
    return None


def _int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, list):
        return len(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def normalize_state(value: object) -> TabState:
    """A reported state text ('izleniyor', 'doğrulama bekliyor', 'hata', ...) -> :class:`TabState`."""
    if not isinstance(value, str) or not value.strip():
        return TabState.UNKNOWN
    folded = " ".join(fold(value).replace("_", " ").replace("-", " ").split())
    if folded in _EXACT_STATES:
        return _EXACT_STATES[folded]
    for hints, state in _STATE_HINTS:
        if any(hint in folded for hint in hints):
            return state
    return TabState.UNKNOWN


def _host_key(host: str) -> str | None:
    """'ornek' for 'www.ornek.com.tr': the host's name label (www/m/com/tr/net/org dropped)."""
    labels = [p for p in host.lower().split(".") if p and p not in ("www", "m", "com", "tr", "net", "org")]
    return (re.sub(r"[^a-z0-9-]+", "", labels[-1])[:40] or None) if labels else None


def site_key(value: object, url: object = None) -> str | None:
    """Stable site key of a tab: a ListingSource value ('sahibinden', 'arabam', ...) when the site
    name, host or URL is known, else a short folded name (the host's name label for a host or URL);
    None when nothing names the site."""
    text = str(value).strip() if isinstance(value, str) else ""
    if text:
        if "." in text or "/" in text:
            host = urlsplit(text if "://" in text else f"https://{text}").hostname or ""
            info = parse_link(f"https://{host}/") if host else None
            if info is not None and info.source is not ListingSource.OTHER:
                return info.source.value
            if host and (key := _host_key(host)):
                return key
        tag = re.sub(r"[^a-z0-9-]+", "", fold(text).replace(" ", "-"))
        source = site_source(tag)
        if source not in (ListingSource.OTHER, ListingSource.USER):
            return source.value
        if tag:
            return tag[:40]
    link = _http_url(url)
    if link:
        info = parse_link(link)
        if info.source is not ListingSource.OTHER:
            return info.source.value
        return _host_key(urlsplit(link).hostname or "")
    return None


def site_label(site: str) -> str:
    """'sahibinden.com', 'arabam.com', 'Renew' ... for a site key (an unknown key as given)."""
    try:
        return SOURCE_LABELS.get(ListingSource(site), site)
    except ValueError:
        return site


# --------------------------------------------------------------------------- status file


class GozcuTab(KModel):
    """One tab of a status file."""

    site: str
    state: TabState = TabState.UNKNOWN
    state_text: str | None = None
    url: str | None = None
    last_scan_at: datetime | None = None
    next_scan_at: datetime | None = None
    state_since: datetime | None = None  # reported by the extension ('state_since')
    detail: str | None = None
    rows: int | None = None


class SiteStatus(KModel):
    """The tabs of one site merged (the worst state decides)."""

    site: str
    state: TabState
    state_text: str | None = None
    tabs: int = 1
    detail: str | None = None
    last_scan_at: datetime | None = None
    next_scan_at: datetime | None = None
    state_since: datetime | None = None
    urls: list[str] = Field(default_factory=list)
    rows: int | None = None


REQUEST_RESULTS = frozenset({"ok", "gone", "failed", "no_tab"})
MAX_REQUEST_RESULTS = 200


class RequestResult(KModel):
    """One outcome of a user request (decisions.md U29) reported in a status file's
    ``request_results``: ``ok`` | ``gone`` | ``failed`` | ``no_tab``."""

    token: str
    result: str
    at: datetime | None = None
    landed_listing_id: str | None = None


def parse_request_results(value: Any) -> list[RequestResult]:
    """``request_results`` of a status file; malformed entries are skipped."""
    out: list[RequestResult] = []
    if not isinstance(value, list):
        return out
    for item in value[:MAX_REQUEST_RESULTS]:
        if not isinstance(item, Mapping):
            continue
        token = item.get("token")
        result = item.get("result")
        if not isinstance(token, str) or not re.fullmatch(r"r\d{1,9}-\d{1,6}", token.strip()):
            continue
        if not isinstance(result, str) or result.strip().lower() not in REQUEST_RESULTS:
            continue
        landed = item.get("landed_listing_id")
        if isinstance(landed, int) and not isinstance(landed, bool):
            landed = str(landed)
        landed = landed.strip() if isinstance(landed, str) and landed.strip().isdigit() else None
        out.append(RequestResult(token=token.strip(), result=result.strip().lower(), at=parse_time(item.get("at")),
                                 landed_listing_id=landed))
    return out


class GozcuStatus(KModel):
    """A parsed ``gozcu-durum.json`` (extension 1.2 writes schema ``kelepir-gozcu/1``: ``captured_at``,
    ``reason``, ``active``, ``in_active_hours``, ``interval_min``, ``active_hours {start, end}``,
    ``heartbeat_min``, ``tabs [{site, url, state, last_refresh, new_rows_24h, error, rows,
    state_since}]``, ``extension_version``). ``received_at`` = when the app got it (its own clock).
    ``complete``: the file listed every watched tab (a site missing from it is no longer watched)."""

    received_at: datetime
    reported_at: datetime | None = None
    version: str | None = None
    tabs: list[GozcuTab] = Field(default_factory=list)
    complete: bool = False
    active: bool | None = None  # any tab watched at all
    in_active_hours: bool | None = None
    active_hours: str | None = None  # the extension's own window, 'HH:MM-HH:MM'
    interval_min: int | None = None
    heartbeat_min: int | None = None
    reason: str | None = None
    request_results: list[RequestResult] = Field(default_factory=list)  # U29

    def sites(self) -> dict[str, SiteStatus]:
        """Per site: the worst tab state, its detail, the newest scan times and the tab URLs."""
        out: dict[str, SiteStatus] = {}
        for tab in self.tabs:
            current = out.get(tab.site)
            urls = [tab.url] if tab.url else []
            if current is None:
                out[tab.site] = SiteStatus(site=tab.site, state=tab.state, state_text=tab.state_text,
                                           detail=tab.detail, last_scan_at=tab.last_scan_at,
                                           next_scan_at=tab.next_scan_at, state_since=tab.state_since, urls=urls,
                                           rows=tab.rows)
                continue
            worse = tab.state.rank > current.state.rank
            merged_urls = [*current.urls, *(u for u in urls if u not in current.urls)][:MAX_URLS]
            out[tab.site] = current.model_copy(update={
                "state": tab.state if worse else current.state,
                "state_text": tab.state_text if worse else current.state_text,
                "detail": tab.detail if worse or not current.detail else current.detail,
                "state_since": tab.state_since if worse else current.state_since,
                "tabs": current.tabs + 1,
                "last_scan_at": _latest(current.last_scan_at, tab.last_scan_at),
                "next_scan_at": _earliest(current.next_scan_at, tab.next_scan_at),
                "urls": merged_urls,
                "rows": (current.rows or 0) + (tab.rows or 0) if (current.rows is not None or tab.rows is not None)
                else None,
            })
        return out

    def summary_tr(self) -> str:
        """'Gözcü durumu: sahibinden.com izleniyor, arabam.com doğrulama bekliyor.'"""
        parts = [f"{site_label(s.site)} {s.state.phrase_tr}" for s in self.sites().values()]
        return "Gözcü durumu: " + (", ".join(parts) if parts else "sekme bilgisi yok") + "."


def _latest(a: datetime | None, b: datetime | None) -> datetime | None:
    return max((x for x in (a, b) if x is not None), default=None)


def _earliest(a: datetime | None, b: datetime | None) -> datetime | None:
    return min((x for x in (a, b) if x is not None), default=None)


def read_json_file(path: Path, *, max_bytes: int = MAX_STATUS_BYTES) -> Any | None:
    """A JSON file (UTF-8, BOM allowed); None when missing, too large, incomplete or invalid."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    if not data or len(data) > max_bytes:
        return None
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None


def _tab_from(item: Mapping[str, Any], *, site_hint: str | None = None) -> GozcuTab | None:
    data = _folded_map(item)
    url = _http_url(_pick(data, _URL_KEYS))
    site = site_key(_pick(data, _SITE_KEYS) or site_hint, url)
    if site is None:
        return None
    raw_state = _pick(data, _STATE_KEYS)
    state_text = _clean_text(raw_state, limit=60) if isinstance(raw_state, str) else None
    detail_value = _pick(data, _DETAIL_KEYS)
    state = normalize_state(raw_state)
    if state in (TabState.STOPPED, TabState.IDLE, TabState.UNKNOWN) and isinstance(detail_value, str):
        # 'durduruldu' + 'doğrulama sayfası çıktı': a stopped tab that waits for the user is a
        # verification incident; without a state key the detail alone decides.
        hinted = normalize_state(detail_value)
        if hinted is TabState.VERIFICATION or raw_state is None:
            state = hinted
    return GozcuTab(site=site, state=state, state_text=state_text, url=url,
                    last_scan_at=parse_time(_pick(data, _LAST_SCAN_KEYS)),
                    next_scan_at=parse_time(_pick(data, _NEXT_SCAN_KEYS)),
                    state_since=parse_time(_pick(data, _SINCE_KEYS)),
                    detail=_clean_text(detail_value), rows=_int(_pick(data, _ROWS_KEYS)))


def _bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and fold(value).strip() in ("evet", "true", "1", "yes"):
        return True
    if isinstance(value, str) and fold(value).strip() in ("hayir", "false", "0", "no"):
        return False
    return None


def _hours_text(value: object) -> str | None:
    """The extension's ``active_hours`` ({start, end} or 'HH:MM-HH:MM') as 'HH:MM-HH:MM'."""
    if isinstance(value, Mapping):
        data = _folded_map(value)
        start, end = _pick(data, ("start", "baslangic")), _pick(data, ("end", "bitis"))
        value = f"{start}-{end}" if isinstance(start, str) and isinstance(end, str) else None
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})\s*", value)
    return f"{match.group(1)}-{match.group(2)}" if match else None


def parse_status(data: Any, *, received_at: datetime) -> GozcuStatus | None:
    """A ``gozcu-durum.json`` object -> :class:`GozcuStatus` (None when it is not an object).

    Tolerated layouts: ``{"sekmeler" | "tabs" | "siteler" | "sites": [ {site, durum, ...}, ... ]}``,
    the same keys holding a mapping ``{site: {durum, ...}}``, or a single tab at the top level.
    Unknown keys and tabs without a recognisable site are ignored.
    """
    if not isinstance(data, Mapping):
        return None
    top = _folded_map(data)
    tabs: list[GozcuTab] = []
    container = next((top[k] for k in _TABS_KEYS if k in top and isinstance(top[k], (list, Mapping))), None)
    if isinstance(container, list):
        for item in container[:MAX_TABS]:
            tab = _tab_from(item) if isinstance(item, Mapping) else None
            if tab is not None:
                tabs.append(tab)
    elif isinstance(container, Mapping):
        for name, item in list(container.items())[:MAX_TABS]:
            if isinstance(item, Mapping):
                tab = _tab_from(item, site_hint=str(name))
            elif isinstance(item, str):
                tab = _tab_from({"site": str(name), "durum": item})
            else:
                tab = None
            if tab is not None:
                tabs.append(tab)
    elif _pick(top, _STATE_KEYS) is not None and (_pick(top, _SITE_KEYS) or _pick(top, _URL_KEYS)):
        tab = _tab_from(data)
        if tab is not None:
            tabs.append(tab)
    tabs = [t for t in tabs if t.site not in IGNORED_SITES]  # removed by the user (U20, U22)
    version = _pick(top, _VERSION_KEYS)
    reason = _pick(top, ("reason", "neden", "sebep"))
    return GozcuStatus(received_at=to_tr(received_at), reported_at=parse_time(_pick(top, _TIME_KEYS)),
                       version=_clean_text(version, limit=40) if isinstance(version, (str, int, float)) else None,
                       tabs=tabs, complete=container is not None, active=_bool(top.get("active")),
                       in_active_hours=_bool(top.get("in_active_hours")),
                       active_hours=_hours_text(top.get("active_hours")), interval_min=_int(top.get("interval_min")),
                       heartbeat_min=_int(top.get("heartbeat_min")),
                       reason=_clean_text(reason, limit=60) if isinstance(reason, str) else None,
                       request_results=parse_request_results(data.get("request_results")))


def status_files(files: Iterable[Path]) -> list[Path]:
    """The status files among a capture's files (newest name last)."""
    return sorted((Path(p) for p in files if is_gozcu_status_name(Path(p).name)), key=lambda p: p.name)


def gozcu_kind(files: Iterable[Path], text: str | None = None) -> GozcuKind | None:
    """'liste' for a Gözcü result-page capture (``Gözcü: evet`` + ``Sayfa türü: liste``), 'detay' for
    a listing page the Gözcü opened by itself (``Gözcü detay: evet``, U20), 'durum' for a status-only
    capture or file, None for every other input (user captures included)."""
    page = parse_page_text(text) if text else None
    if page is not None and page.is_gozcu_detail:
        return KIND_DETAIL
    if page is not None and page.is_gozcu and page.is_list:
        return KIND_LIST
    if status_files(files):
        return KIND_STATUS
    return None


# --------------------------------------------------------------------------- rows.json and row photos


def read_rows(files: Iterable[Path]) -> list[dict[str, Any]]:
    """Row objects of the capture's ``rows.json`` ([] without one). A list at the top level or under
    ``rows`` / ``satirlar`` / ``ilanlar`` is accepted; anything else is ignored."""
    for path in sorted(Path(p) for p in files):
        if not is_gozcu_rows_name(path.name):
            continue
        data = read_json_file(path, max_bytes=MAX_ROWS_BYTES)
        if isinstance(data, Mapping):
            folded = _folded_map(data)
            data = _pick(folded, ("rows", "satirlar", "ilanlar", "items", "liste"))
        if isinstance(data, list):
            return [dict(item) for item in data[: MAX_LIST_ROWS * 2] if isinstance(item, Mapping)]
    return []


def _row_value(item: Mapping[str, Any], keys: Sequence[str]) -> str | None:
    value = _pick(_folded_map(item), keys)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    text = " ".join(value.replace("|", "/").split())
    return text or None


def _row_url(item: Mapping[str, Any]) -> str | None:
    return _http_url(_row_value(item, ("url", "link", "href", "ilan_url", "adres")))


def _row_photo_name(item: Mapping[str, Any]) -> str | None:
    value = _pick(_folded_map(item), ("foto", "photo", "foto_dosyasi", "foto_dosya", "photo_file", "dosya", "file",
                                      "resim", "image", "thumbnail"))
    if isinstance(value, Mapping):
        value = _pick(_folded_map(value), ("name", "ad", "dosya", "file", "path"))
    if not isinstance(value, str) or not value.strip() or "://" in value:
        return None
    return Path(value.strip().replace("\\", "/")).name  # a file of this capture, never a path


def rows_json_lines(items: Sequence[Mapping[str, Any]]) -> list[str]:
    """``LİSTE SATIRLARI`` lines built from ``rows.json`` objects (used only when ``sayfa.txt`` has
    no row lines): url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden."""
    lines: list[str] = []
    for item in items:
        url = _row_url(item)
        if url is None:
            continue
        location = _row_value(item, ("il_ilce", "konum", "location", "yer"))
        if location is None:
            city, district = _row_value(item, ("il", "sehir", "city")), _row_value(item, ("ilce", "district"))
            location = " / ".join(v for v in (city, district) if v) or None
        values = [
            _row_value(item, ("baslik", "title", "ad")),
            _row_value(item, ("fiyat", "price")),
            _row_value(item, ("yil", "year", "model_yili")),
            _row_value(item, ("km", "kilometre", "mileage")),
            _row_value(item, ("renk", "color", "colour")),
            location,
            _row_value(item, ("ilan_tarihi", "tarih", "date", "listing_date")),
            _row_value(item, ("kimden", "seller", "satici_tipi")),
        ]
        lines.append(" | ".join([url.replace(" ", "%20").replace("|", "%7C"), *(v or "-" for v in values)]))
    return lines


def _url_key(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = parts.path.rstrip("/").lower()
    return f"{host}{path}?{parts.query}" if parts.query else f"{host}{path}"


def row_key(row: RawListing) -> tuple[str, str]:
    """(source, listing id) of a row listing (its URL when it has no id)."""
    return row.source.value, row.source_listing_id or row.url or ""


def _id_variants(row: RawListing) -> set[str]:
    ident = (row.source_listing_id or "").lower()
    out = {ident} if ident else set()
    if ":" in ident:  # other sites are keyed '<host>:<id>'
        out.add(ident.rsplit(":", 1)[-1])
    return out


def row_photos(rows: Sequence[RawListing], files: Iterable[Path],
               items: Sequence[Mapping[str, Any]] = ()) -> dict[tuple[str, str], Path]:
    """Which photo file of the capture belongs to which row: what ``rows.json`` says (by row URL or
    listing id), else a ``foto-<listing id>.<ext>`` named after the row's id. Never a file outside
    the capture (names only), never a format-1.1 gallery photo (``foto-01``)."""
    images = [Path(p) for p in files if Path(p).suffix.lower() in _IMAGE_SUFFIXES]
    by_name = {p.name.lower(): p for p in images}
    by_id: dict[str, Path] = {}
    for path in images:
        ident = gozcu_photo_id(path.name)
        if ident is not None:
            by_id.setdefault(ident.lower(), path)
    by_url = {_url_key(r.url): row_key(r) for r in rows if r.url}
    by_row_id = {variant: row_key(r) for r in rows for variant in _id_variants(r)}
    out: dict[tuple[str, str], Path] = {}
    for item in items:
        name = _row_photo_name(item)
        path = by_name.get(name.lower()) if name else None
        if path is None:
            continue
        key = _item_row_key(item, by_url, by_row_id)
        if key is not None and key not in out:
            out[key] = path
    for row in rows:
        key = row_key(row)
        if key in out:
            continue
        for variant in _id_variants(row):
            if variant in by_id:
                out[key] = by_id[variant]
                break
    return out


def _item_row_key(item: Mapping[str, Any], by_url: Mapping[str | None, tuple[str, str]],
                  by_row_id: Mapping[str, tuple[str, str]]) -> tuple[str, str] | None:
    """The row (:func:`row_key`) a ``rows.json`` entry describes: by its URL, else its listing id."""
    key = by_url.get(_url_key(_row_url(item)))
    if key is None:
        ident = _row_value(item, ("listing_id", "ilan_no", "ilan_id", "id"))
        key = by_row_id.get(ident.lower()) if ident else None
    return key


def row_detail_queued(rows: Sequence[RawListing], items: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], bool]:
    """``detail_queued`` of each row (by :func:`row_key`) as ``rows.json`` says it (extension 1.3: the
    row went into the Gözcü's queue, so its ``Gözcü detay: evet`` capture follows within 24 h; False for
    every other row). A row whose entry lacks the field (older extension, no ``rows.json``) is absent:
    unknown."""
    by_url = {_url_key(r.url): row_key(r) for r in rows if r.url}
    by_row_id = {variant: row_key(r) for r in rows for variant in _id_variants(r)}
    out: dict[tuple[str, str], bool] = {}
    for item in items:
        flag = _bool(_pick(_folded_map(item), ("detail_queued", "detay_kuyrukta", "detay_sirada")))
        if flag is None:
            continue
        key = _item_row_key(item, by_url, by_row_id)
        if key is not None and key not in out:
            out[key] = flag
    return out


# --------------------------------------------------------------------------- Durum snapshot


class GozcuSiteView(KModel):
    """One site on the Durum page."""

    site: str
    label: str
    expected: bool = True  # listed in settings gozcu.sites
    state: TabState | None = None  # None: no status received for this site yet
    state_tr: str = "Henüz haber yok"
    state_text: str | None = None
    since: datetime | None = None
    updated_at: datetime | None = None
    tabs: int = 0
    last_scan_at: datetime | None = None
    last_capture_at: datetime | None = None
    last_capture_rows: int | None = None
    detail: str | None = None
    urls: list[str] = Field(default_factory=list)
    alerted_at: datetime | None = None
    last_detail_at: datetime | None = None  # the last listing page the Gözcü read by itself (U20)
    details_today: int = 0  # listing pages read today


class GozcuView(KModel):
    """Gözcü snapshot for the Durum page, the bot and the health line (Turkish labels)."""

    enabled: bool = True
    active: bool = True  # now inside gozcu.active_hours
    silence_alert_min: int = 45
    heartbeat_at: datetime | None = None  # the last status file (app clock)
    version: str | None = None
    last_capture_at: datetime | None = None
    last_capture_site: str | None = None
    last_activity_at: datetime | None = None
    silent_min: int | None = None
    silence_alerted_at: datetime | None = None
    sites: list[GozcuSiteView] = Field(default_factory=list)

    @property
    def level(self) -> Literal["ok", "warn", "error", "off"]:
        """'off' (disabled or never heard from), 'error' (a tab needs the user / silent), 'warn'
        (an expected site without news), else 'ok'."""
        if not self.enabled or self.last_activity_at is None:
            return "off"
        if self.silence_alerted_at is not None or any(s.state is not None and s.state.is_incident
                                                      for s in self.sites):
            return "error"
        if any(s.expected and s.state is None and s.last_capture_at is None for s in self.sites):
            return "warn"
        return "ok"

    def line_tr(self) -> str:
        """One Turkish line: 'Gözcü: 6 site izleniyor · son haber 3 dk önce'."""
        if not self.enabled:
            return "Gözcü: ayarlarda kapalı."
        if self.last_activity_at is None:
            return "Gözcü: henüz haber gelmedi (Gözcü bilgisayarı kuruldu mu?)."
        problems = [f"{s.label} {s.state.phrase_tr}" for s in self.sites
                    if s.state is not None and s.state.is_incident]
        watching = sum(1 for s in self.sites if s.state is TabState.WATCHING)
        head = "Gözcü: " + ("; ".join(problems) if problems else f"{watching} site izleniyor")
        if self.silent_min is not None:
            head += f" · son haber {self.silent_min} dk önce"
        if self.silence_alerted_at is not None:
            head += " · SESSİZ"
        return head


def _time(value: object) -> datetime | None:
    try:
        return from_db(value) if isinstance(value, str) and value else None
    except ValueError:
        return None


def _dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def active_window_start(start: time, end: time, at: datetime) -> datetime | None:
    """Start of the active window that contains ``at`` (None for a whole-day window).

    The silence timer never counts the night before: at 07:10 with '07:00-24:00' it starts at
    07:00, so the Gözcü's first scan of the day has time to arrive."""
    if start == end:
        return None
    local = to_tr(at)
    today = datetime.combine(local.date(), start, tzinfo=tr_tz())
    if start < end or local.time() >= start:
        return today
    return today - timedelta(days=1)


def last_activity(heartbeat: Mapping[str, Any], capture: Mapping[str, Any]) -> datetime | None:
    """Newest of the last status file and the last capture (app clock)."""
    return _latest(_time(heartbeat.get("at")), _time(capture.get("at")))


async def load_state(db: Any, settings: Any, *, at: datetime | None = None) -> GozcuView:
    """The Gözcü state from app_state (written by kelepir.app.gozcu) for display; read-only."""
    cfg = settings.gozcu
    at = to_tr(at or now())
    sites = _dict(await repo.get_state(db, STATE_SITES))
    heartbeat = _dict(await repo.get_state(db, STATE_HEARTBEAT))
    capture = _dict(await repo.get_state(db, STATE_LAST_CAPTURE))
    alerts = _dict(await repo.get_state(db, STATE_ALERTS))
    incidents = _dict(alerts.get("sites"))
    silence = _dict(alerts.get("silence"))
    names = [n for n in dict.fromkeys([*cfg.sites, *sorted(sites)]) if n not in IGNORED_SITES]
    views: list[GozcuSiteView] = []
    for name in names:
        entry = _dict(sites.get(name))
        try:
            state: TabState | None = TabState(entry["state"]) if entry.get("state") else None
        except ValueError:
            state = TabState.UNKNOWN
        incident = _dict(incidents.get(name))
        views.append(GozcuSiteView(
            site=name, label=site_label(name), expected=name in cfg.sites, state=state,
            state_tr=state.label_tr if state is not None else (
                "Durum bilgisi yok (yakalamalar geliyor)" if entry.get("last_capture_at") else "Henüz haber yok"),
            state_text=entry.get("state_text") if isinstance(entry.get("state_text"), str) else None,
            since=_time(entry.get("since")), updated_at=_time(entry.get("updated_at")),
            tabs=_int(entry.get("tabs")) or 0, last_scan_at=_time(entry.get("last_scan_at")),
            last_capture_at=_time(entry.get("last_capture_at")),
            last_capture_rows=_int(entry.get("last_capture_rows")),
            detail=entry.get("detail") if isinstance(entry.get("detail"), str) else None,
            urls=[u for u in entry.get("urls") or [] if isinstance(u, str)][:MAX_URLS],
            alerted_at=_time(incident.get("alerted_at")),
            last_detail_at=_time(entry.get("last_detail_at")),
            details_today=(_int(entry.get("details_today")) or 0) if entry.get("details_day") == at.date().isoformat()
            else 0,
        ))
    activity = last_activity(heartbeat, capture)
    silent_min = int((at - activity).total_seconds() // 60) if activity is not None and at >= activity else None
    active = cfg.is_active(at.time())
    reported_hours = heartbeat.get("active_hours")
    if isinstance(reported_hours, str):  # the Gözcü's own window wins (it sends nothing outside it)
        try:
            start, end = parse_hours(reported_hours)
            active = True if start == end else in_window(at.time(), start, end)
        except ValueError:
            pass
    return GozcuView(
        enabled=bool(cfg.enabled), active=active, silence_alert_min=int(cfg.silence_alert_min),
        heartbeat_at=_time(heartbeat.get("at")),
        version=heartbeat.get("version") if isinstance(heartbeat.get("version"), str) else None,
        last_capture_at=_time(capture.get("at")),
        last_capture_site=capture.get("site") if isinstance(capture.get("site"), str) else None,
        last_activity_at=activity, silent_min=silent_min,
        silence_alerted_at=_time(silence.get("alerted_at")) if silence else None, sites=views,
    )


def day_key(value: date | datetime) -> str:
    """Compact stamp for dedupe keys ('20261130-213005')."""
    if isinstance(value, datetime):
        return f"{to_tr(value):%Y%m%d-%H%M%S}"
    return f"{value:%Y%m%d}"
