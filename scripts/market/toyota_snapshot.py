"""Toyota Xchange market snapshot (task M2; one-off research script, not part of the app).

Collects the public used-car stock of "Xchange by Toyota" (https://www.toyota.com.tr/ikinci-el)
through robots.txt -> sitemap-cars.xml -> car detail pages (/ikinci-el/arac-detay.<slug>-<uuid>)
and, for the most relevant cars, the dealer inspection page on ekspertiz.toyota.com.tr. Writes
into ``--out``:

    listings.jsonl   one normalized record per fetched car (keys: RECORD_KEYS, null = unknown)
    sitemap.jsonl    every sitemap URL with lastmod, slug fields, scope and fetch status
    summary.json     counts (make/model/year, price band, gearbox, naive F1-F4 funnel, comps)
    notes.md         fields found, inferred code mappings, quirks, request count, errors (Turkish)
    raw/             5 representative cars: scrubbed page JSON, inspection HTML, damage diagram
    pdfs/            inspection PDFs, only if the source offers any (Toyota does not: notes.md)

Data sources on a detail page (all server-rendered, no JavaScript needed):
    * schema.org JSON-LD (``Car``/``Product``): name, price, km, VIN (zero-padded), seller.
    * hidden state JSON ``<div id="tor-...-data">`` (HTML-escaped): ``vehicle.result`` (price incl.
      and excl. VAT, plate, warranty, documents[DAMAGE_HISTORY], product.engine/transmission ...)
      and ``dealer.dealer`` (name, city).
    * visible spec table (``HighlightSpecs``): Plaka, Tescil, Garanti, Haciz-rehin durum, Ekspertiz
      link, Bir sonraki muayene tarihi ...
The inspection page (``ekspertiz.aspx?AracId=N``) is HTML: TRAMER sentence, lien sentence and a
damage diagram JPEG (base64) with letter markers (O/B/Y/D/P) pasted at fixed panel positions;
the markers are classified by colour (see DIAGRAM_POSITIONS / classify_marker).

Rules (docs/spec.md 1, 4.3): every request goes through ``kelepir.net.http.make_client``
(sahibinden/arabam denylist, polite UA, per-host pacing >= 1.5 s), robots.txt is honoured with
Google-style wildcards, /api/ and /search are never requested, a hard request cap applies and
the run stops at the first sign of a bot challenge. KVKK: phone numbers, e-mail addresses and
engine numbers are dropped before anything is written; VINs are masked.

Usage (PowerShell, repo root):
    .\\.venv\\Scripts\\python.exe scripts\\market\\toyota_snapshot.py --cache-dir <scratch>\\toyota_cache
    .\\.venv\\Scripts\\python.exe scripts\\market\\toyota_snapshot.py --cache-dir <scratch>\\toyota_cache --offline
``--cache-dir`` keeps response bodies (outside the repo!) so re-runs cost no requests; the cap
counts every network request logged in that cache directory (``requests.log``).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html as htmllib
import io
import json
import math
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from kelepir.net.http import make_client

SOURCE = "toyota_xchange"
BASE_URL = "https://www.toyota.com.tr"
SITEMAP_URL = f"{BASE_URL}/sitemap-cars.xml"
EKSPERTIZ_HOST = "ekspertiz.toyota.com.tr"
SNAPSHOT_DATE = "2026-11-29"
DEFAULT_OUT = Path("samples/market") / SNAPSHOT_DATE / "toyota"
MIN_INTERVAL_S = 1.5  # task rule: never faster than this per host
DEFAULT_INTERVAL_S = 2.0
DEFAULT_MAX_REQUESTS = 450
TR_TZ = timezone(timedelta(hours=3))  # Europe/Istanbul has no DST since 2016

# User's buying rules (docs/spec.md 0).
PRICE_MIN_TL = 950_000
PRICE_MAX_TL = 1_300_000
BUDGET_AFTER_NEGOTIATION_TL = 1_150_000

RECORD_KEYS = (
    "source", "url", "lastmod", "title", "make", "model", "version", "model_year", "km", "price_tl",
    "gearbox_raw", "gearbox_type", "fuel", "body", "color", "city", "dealer", "plate", "damage_parts",
    "tramer_tl", "damage_count", "heavy_damage", "lien_flags", "report_pdf_url", "warranty", "raw_ref",
)
GEARBOX_TYPES = ("torque_converter", "cvt", "dct", "amt", "manual", "hybrid_ecvt", "unknown")
AUTOMATIC_TYPES = frozenset({"torque_converter", "cvt", "dct", "hybrid_ecvt"})
PART_STATUSES = ("orijinal", "boyali", "lokal_boyali", "degisen", "sokulup_takilmis", "belirtilmemis")

UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?90[\s-]?)?0?\(?[2-5]\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)")
# KVKK: keys dropped from stored raw JSON (matched on the lower-cased key name).
_DROP_KEYS = frozenset({"phone", "phonenumber", "telephone", "email", "e-mail", "fax", "mobile", "gsm",
                        "enginenumber"})
_VIN_KEYS = frozenset({"vin", "vehicleidentificationnumber"})

# =========================================================================== text helpers

_TR_FOLD = str.maketrans("ıİşŞğĞçÇöÖüÜâÂîÎûÛ", "iIsSgGcCoOuUaAiIuU")


def fold(text: Any) -> str:
    """Upper-case ASCII folding for matching only ('Yarı Otomatik' -> 'YARI OTOMATIK')."""
    return str(text or "").translate(_TR_FOLD).upper()


def tok(folded: str, *patterns: str) -> str | None:
    """First pattern found on token boundaries (letters/digits never glue to a match)."""
    for pattern in patterns:
        m = re.search(rf"(?<![A-Z0-9])(?:{pattern})(?![A-Z0-9])", folded)
        if m:
            return m.group(0)
    return None


def clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text or text.lower() in ("null", "undefined", "none", "-"):
        return None
    return text


def to_int(value: Any) -> int | None:
    """'1.665.000' / 1665000 / 1665000.0 -> 1665000; junk -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    digits = re.sub(r"[^\d]", "", str(value))
    return int(digits) if digits else None


def parse_tl(text: str) -> int | None:
    """'12.345,67' -> 12346 (whole TL); '12345' -> 12345."""
    raw = text.strip().replace(" ", "")
    if "," in raw:
        whole, _, frac = raw.partition(",")
        whole = whole.replace(".", "")
        if not whole.isdigit():
            return None
        return int(whole) + (1 if frac[:1].isdigit() and int(frac[:1]) >= 5 else 0)
    digits = raw.replace(".", "")
    return int(digits) if digits.isdigit() else None


_CITY_ALIASES = {"K.MARAS": "Kahramanmaraş", "K. MARAS": "Kahramanmaraş", "S.URFA": "Şanlıurfa",
                 "G.ANTEP": "Gaziantep", "A.KARAHISAR": "Afyonkarahisar", "AFYON": "Afyonkarahisar"}


def turkish_title(text: str | None) -> str | None:
    """'ELAZIĞ' -> 'Elazığ', 'İSTANBUL' -> 'İstanbul', 'ISPARTA' -> 'Isparta', 'K.MARAŞ' -> 'Kahramanmaraş'."""
    text = clean_str(text)
    if not text:
        return None
    if fold(text) in _CITY_ALIASES:
        return _CITY_ALIASES[fold(text)]
    parts = re.split(r"(\s+|-|/)", text)
    out = []
    for part in parts:
        if not part or part.isspace() or part in "-/":
            out.append(part)
            continue
        low = part.replace("I", "ı").replace("İ", "i").lower()
        first = {"i": "İ", "ı": "I"}.get(low[0], low[0].upper())
        out.append(first + low[1:])
    return "".join(out)


def strip_tags(fragment: str) -> str:
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", fragment, flags=re.S | re.I)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", htmllib.unescape(text)).strip()


def normalize_plate(value: Any) -> str | None:
    plate = re.sub(r"[^0-9A-Z]", "", fold(value))
    return plate or None


def mask_vin(value: Any) -> Any:
    if not isinstance(value, str) or len(value) < 7:
        return value
    return "*" * (len(value) - 6) + value[-6:]


def scrub(obj: Any) -> Any:
    """KVKK scrub for stored raw JSON: drop contact/engine-number keys, mask VINs, blank phones."""
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            low = str(key).lower()
            if low in _DROP_KEYS:
                continue
            out[key] = mask_vin(value) if low in _VIN_KEYS else scrub(value)
        return out
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    if isinstance(obj, str):
        return _PHONE_RE.sub("<tel silindi>", obj)
    return obj


def now_tr() -> datetime:
    return datetime.now(TR_TZ).replace(microsecond=0)


def log(msg: str) -> None:
    print(f"[{datetime.now(TR_TZ):%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


# =========================================================================== robots.txt


def parse_robots(text: str, agent: str = "kelepirradar") -> list[tuple[bool, str]]:
    """Rules (allow?, pattern) of the group for ``agent`` (falls back to ``*``)."""
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[bool, str]] = []
    last_was_agent = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not last_was_agent and (agents or rules):
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
            last_was_agent = True
        elif key in ("allow", "disallow"):
            last_was_agent = False
            if value:  # an empty Disallow allows everything
                rules.append((key == "allow", value))
    if agents or rules:
        groups.append((agents, rules))
    specific = [r for names, r in groups if any(n != "*" and n in agent for n in names)]
    chosen = specific or [r for names, r in groups if "*" in names]
    return [rule for group in chosen for rule in group]


def _robots_regex(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    return re.compile("".join(".*" if ch == "*" else re.escape(ch) for ch in body) + ("$" if anchored else ""))


def robots_allowed(rules: list[tuple[bool, str]], path: str) -> bool:
    """Google semantics: the longest matching pattern wins, Allow wins a tie."""
    best_len, verdict = -1, True
    for allow, pattern in rules:
        if _robots_regex(pattern).match(path):
            if len(pattern) > best_len or (len(pattern) == best_len and allow):
                best_len, verdict = len(pattern), allow
    return verdict


# =========================================================================== fetching


class BudgetExhausted(Exception):
    pass


class BotChallenge(Exception):
    pass


@dataclass
class Page:
    url: str
    status: int
    final_url: str
    content: bytes
    headers: dict[str, str]
    from_cache: bool

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


_CHALLENGE_TITLE_RE = re.compile(
    r"just a moment|attention required|access denied|bir dakika|robot|captcha|güvenlik doğrulaması|"
    r"request rejected|too many requests", re.I)


class Fetcher:
    """Guarded, paced, budgeted GET with an optional on-disk cache (outside the repo)."""

    def __init__(self, *, max_requests: int, interval_s: float, cache_dir: Path | None, offline: bool) -> None:
        self.max_requests = max_requests
        self.cache_dir = cache_dir
        self.offline = offline
        self.requests_run = 0
        self.by_host: Counter[str] = Counter()
        self.by_kind: Counter[str] = Counter()
        self.status_counts: Counter[int] = Counter()
        self.cache_hits = 0
        self.errors: list[str] = []
        self.stopped: str | None = None
        self.bytes_down = 0
        self._robots: dict[str, list[tuple[bool, str]] | None] = {}
        self._client: httpx.Client | None = None
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)
        if not offline:
            self._client = make_client(
                min_interval_s=max(MIN_INTERVAL_S, interval_s),
                timeout=30.0,
                headers={"Accept-Language": "tr-TR,tr;q=0.9,en;q=0.5"},
            )

    # ---- accounting
    @property
    def log_path(self) -> Path | None:
        return self.cache_dir / "requests.log" if self.cache_dir else None

    def requests_logged(self) -> int:
        """Every network request recorded in the cache log (all runs, incl. exploration)."""
        path = self.log_path
        if path is None or not path.exists():
            return self.requests_run
        return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())

    def remaining(self) -> int:
        return self.max_requests - self.requests_logged()

    def log_breakdown(self) -> dict[str, Any]:
        """All logged requests (every run incl. exploration) by kind, host and status."""
        path = self.log_path
        if path is None or not path.exists():
            return {}
        kinds: Counter[str] = Counter()
        hosts: Counter[str] = Counter()
        statuses: Counter[str] = Counter()
        urls: Counter[str] = Counter()
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 4:
                continue
            url, status = parts[-1], parts[-3] if parts[0] == "explore" else parts[1]
            urls[url] += 1
            statuses[status] += 1
            hosts[urlsplit(url).netloc.lower()] += 1
            kinds["robots" if url.endswith("/robots.txt") else "sitemap" if "sitemap" in url
                  else "detay" if "/arac-detay." in url else "ekspertiz" if "ekspertiz.aspx" in url else "diger"] += 1
        return {"total": sum(urls.values()), "by_kind": dict(kinds), "by_host": dict(hosts),
                "by_status": dict(statuses), "repeated_urls": sum(1 for n in urls.values() if n > 1),
                "exploration": sum(1 for line in path.read_text(encoding="utf-8-sig").splitlines()
                                   if line.startswith("explore"))}

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    # ---- cache
    def _cache_base(self, url: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / hashlib.sha1(url.encode("utf-8")).hexdigest()[:24]

    def _read_cache(self, url: str) -> Page | None:
        base = self._cache_base(url)
        if base is None:
            return None
        meta_path, body_path = base.with_suffix(".meta.json"), base.with_suffix(".body")
        if not (meta_path.exists() and body_path.exists()):
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return Page(url, meta["status"], meta["final_url"], body_path.read_bytes(), meta.get("headers", {}), True)

    def _write_cache(self, page: Page) -> None:
        base = self._cache_base(page.url)
        if base is None:
            return
        base.with_suffix(".body").write_bytes(page.content)
        meta = {"url": page.url, "status": page.status, "final_url": page.final_url,
                "headers": page.headers, "fetched_at": now_tr().isoformat()}
        base.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    # ---- robots
    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = parts.netloc.lower()
        if host not in self._robots:
            self._robots[host] = self._load_robots(f"{parts.scheme}://{host}/robots.txt")
        rules = self._robots[host]
        if rules is None:
            return True
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        return robots_allowed(rules, path)

    def _load_robots(self, robots_url: str) -> list[tuple[bool, str]] | None:
        page = self.get(robots_url, kind="robots", check_robots=False)
        if page is None:
            return [(False, "/")]  # unknown -> be conservative
        if page.status == 200:
            return parse_robots(page.text)
        if 400 <= page.status < 500:
            return None  # no robots.txt -> everything allowed
        return [(False, "/")]  # 5xx -> treat as full disallow (Google semantics)

    def robots_rules(self, host: str) -> list[tuple[bool, str]] | None:
        return self._robots.get(host)

    # ---- GET
    def get(self, url: str, *, kind: str, check_robots: bool = True, bypass_cache: bool = False) -> Page | None:
        if self.stopped:
            return None
        cached = None if bypass_cache else self._read_cache(url)
        if cached is not None:
            self.cache_hits += 1
            return cached
        if self.offline or self._client is None:
            return None
        if check_robots and not self.allowed(url):
            self.errors.append(f"robots.txt izin vermiyor, istenmedi: {url}")
            return None
        for attempt in range(2):
            if self.remaining() <= 0:
                raise BudgetExhausted(url)
            host = urlsplit(url).netloc.lower()
            self.requests_run += 1
            self.by_host[host] += 1
            self.by_kind[kind] += 1
            started = time.monotonic()
            try:
                resp = self._client.get(url)
            except httpx.HTTPError as exc:
                self._log_request(url, "ERR", 0)
                self.errors.append(f"ağ hatası ({type(exc).__name__}) {url}")
                if attempt == 0:
                    time.sleep(5)
                    continue
                return None
            self.status_counts[resp.status_code] += 1
            self.bytes_down += len(resp.content)
            self._log_request(url, str(resp.status_code), len(resp.content), time.monotonic() - started)
            if self._is_challenge(resp):
                self.stopped = f"bot kontrolü / engel işareti: HTTP {resp.status_code} {url}"
                raise BotChallenge(self.stopped)
            if resp.status_code >= 500 and attempt == 0:
                self.errors.append(f"HTTP {resp.status_code} (tekrar denendi) {url}")
                time.sleep(10)
                continue
            page = Page(url, resp.status_code, str(resp.url), resp.content,
                        {k.lower(): v for k, v in resp.headers.items() if k.lower() in ("content-type", "last-modified", "etag", "date")},
                        False)
            if resp.status_code in (200, 404, 410):
                self._write_cache(page)
            return page
        return None

    def _log_request(self, url: str, status: str, size: int, elapsed: float = 0.0) -> None:
        path = self.log_path
        if path is None:
            return
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{now_tr().isoformat()}\t{status}\t{size}\t{elapsed:.2f}\t{url}\n")

    @staticmethod
    def _is_challenge(resp: httpx.Response) -> bool:
        if resp.headers.get("cf-mitigated") or resp.status_code in (403, 429):
            return True
        if resp.status_code == 503:
            return True
        if "html" in resp.headers.get("content-type", ""):
            m = re.search(r"<title[^>]*>(.*?)</title>", resp.text[:20000], re.S | re.I)
            if m and _CHALLENGE_TITLE_RE.search(m.group(1)):
                return True
        return False


# =========================================================================== sitemap + slugs

ASLA_MAKES = frozenset({
    "BMW", "MERCEDES", "MERCEDES-BENZ", "AUDI", "VOLVO", "LAND ROVER", "PORSCHE", "JEEP", "ALFA ROMEO", "DS",
    "MINI", "CHEVROLET", "MITSUBISHI", "SUBARU", "LADA", "PROTON", "TATA", "SSANGYONG", "KGM", "CHRYSLER",
    "BUICK", "DODGE", "CADILLAC", "MG", "CHERY", "JAECOO", "OMODA", "BYD", "GEELY", "TOGG",
})  # plan "Asla" brands; Jaecoo/Omoda are Chery brands
LCV_MODELS = frozenset({
    "PROACE", "PROACE CITY", "PROACE CITY VERSO", "PROACE VERSO", "PROACE MAX", "HILUX", "DOBLO", "FIORINO",
    "TOURNEO COURIER", "TOURNEO CONNECT", "TOURNEO CUSTOM", "TRANSIT", "TRANSIT CUSTOM", "TRANSIT COURIER",
    "TRANSIT CONNECT", "COMBO", "BERLINGO", "RIFTER", "PARTNER", "CADDY", "TRANSPORTER", "CARAVELLE",
    "MULTIVAN", "VITO", "V-CLASS", "SPRINTER", "KANGOO", "DOKKER", "JUMPY", "JUMPER", "DUCATO", "MASTER",
    "TRAFIC", "RANGER", "D-MAX", "L200", "NAVARA", "AMAROK", "EXPERT", "BOXER", "MOVANO", "VIVARO", "STARIA",
    "H-1", "TOWNSTAR", "NV200", "CITAN", "TALENTO", "SCUDO", "QUBO", "BIPPER", "NEMO", "COURIER", "CONNECT",
    "CRAFTER", "DAILY",
})
_SLUG_LCV = frozenset(m.replace(" ", "-").lower() for m in LCV_MODELS)
_MULTI_WORD_MAKES = {("land", "rover"): "land-rover", ("alfa", "romeo"): "alfa-romeo",
                     ("mercedes", "benz"): "mercedes-benz"}
_SLUG_RE = re.compile(rf"/ikinci-el/arac-detay\.(?P<body>.+)-(?P<uuid>{UUID_RE})/?$", re.I)


def parse_slug(url: str) -> dict[str, Any]:
    """'.../arac-detay.toyota-corolla-2019-sedan-otomatik-hibrit-<uuid>' -> slug fields."""
    out: dict[str, Any] = {"uuid": None, "slug_make": None, "slug_model": None, "slug_year": None,
                           "slug_body": None, "slug_gearbox": None, "slug_fuel": None}
    m = _SLUG_RE.search(unquote(urlsplit(url).path))
    if not m:
        return out
    out["uuid"] = m.group("uuid").lower()
    toks = m.group("body").lower().split("-")
    if len(toks) < 4:
        return out
    gear_idx = len(toks) - 2
    out["slug_fuel"] = toks[-1]
    out["slug_gearbox"] = toks[gear_idx]
    if gear_idx >= 2 and toks[gear_idx - 1] == "yari":  # 'yari-otomatik'
        gear_idx -= 1
        out["slug_gearbox"] = "yari-otomatik"
    years = [i for i, t in enumerate(toks[:gear_idx]) if i > 0 and re.fullmatch(r"19[5-9]\d|20[0-3]\d", t)]
    if not years:
        return out
    yi = years[-1]
    out["slug_year"] = int(toks[yi])
    name = toks[:yi]
    make = _MULTI_WORD_MAKES.get(tuple(name[:2]))
    if make:
        out["slug_make"], out["slug_model"] = make, "-".join(name[2:]) or None
    else:
        out["slug_make"], out["slug_model"] = name[0], "-".join(name[1:]) or None
    out["slug_body"] = "-".join(toks[yi + 1:gear_idx]) or None
    return out


def parse_sitemap(xml_text: str) -> list[dict[str, Any]]:
    entries = []
    for block in re.findall(r"<url>(.*?)</url>", xml_text, re.S):
        loc = re.search(r"<loc>\s*([^<]+?)\s*</loc>", block)
        lastmod = re.search(r"<lastmod>\s*([^<]+?)\s*</lastmod>", block)
        if not loc:
            continue
        url = htmllib.unescape(loc.group(1))
        if "/ikinci-el/arac-detay." not in url:
            continue
        entries.append({"url": url, "lastmod": lastmod.group(1) if lastmod else None, **parse_slug(url)})
    return entries


# Slug-level relevance for fetch ordering (detail pages give the real data).
_P1_SLUG = (("toyota", "corolla", None, "hibrit"), ("toyota", "c-hr", None, "hibrit"),
            ("toyota", "auris", None, "hibrit"), ("toyota", "prius", None, None),
            ("toyota", "corolla-cross", None, "hibrit"), ("toyota", "corolla", (2019, 2020), "benzin"),
            ("renault", "megane", (2016, 2026), None), ("renault", "clio", (2020, 2024), None),
            ("fiat", "egea", (2015, 2019), "benzin"), ("fiat", "egea", (2016, 2026), "dizel"))
_P2_SLUG_MODELS = {("toyota", "corolla"), ("toyota", "auris"), ("toyota", "yaris"), ("toyota", "yaris-cross"),
                   ("toyota", "c-hr"), ("honda", "civic"), ("hyundai", "elantra"), ("hyundai", "i20"),
                   ("hyundai", "bayon"), ("kia", "stonic"), ("kia", "sportage"), ("kia", "cerato"),
                   ("suzuki", "vitara"), ("renault", "captur"), ("fiat", "egea"), ("volkswagen", "golf"),
                   ("volkswagen", "jetta"), ("volkswagen", "polo"), ("skoda", "octavia")}


def slug_scope(entry: dict[str, Any]) -> str:
    make, model = entry.get("slug_make") or "", entry.get("slug_model") or ""
    if fold(make.replace("-", " ")) in ASLA_MAKES or make in ("land-rover", "alfa-romeo", "mercedes-benz"):
        return "asla_marka"
    if (entry.get("slug_fuel") or "").startswith("elektrik"):
        return "elektrikli"
    if model in _SLUG_LCV:
        return "ticari"
    if entry.get("slug_gearbox") == "manuel":
        return "manuel"
    return "otomatik_binek"


def slug_priority(entry: dict[str, Any]) -> int:
    """0 = P1-like, 1 = P2-like, 2 = other automatic, 3 = manual (P models), 4 = other manual, 9 = out."""
    scope = entry["scope"]
    make, model, year, fuel = (entry.get("slug_make"), entry.get("slug_model"), entry.get("slug_year"),
                               entry.get("slug_fuel"))
    if scope == "otomatik_binek":
        for p_make, p_model, years, p_fuel in _P1_SLUG:
            if make == p_make and model == p_model and (p_fuel is None or fuel == p_fuel) and (
                    years is None or (year is not None and years[0] <= year <= years[1])):
                return 0
        return 1 if (make, model) in _P2_SLUG_MODELS else 2
    if scope == "manuel":
        return 3 if (make, model) in _P2_SLUG_MODELS else 4
    return 9


# =========================================================================== detail page parsing

_LD_RE = re.compile(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I)
_STATE_RE = re.compile(r'<div id="tor-[^"]*-data"[^>]*>(.*?)</div>', re.S)
_HIGHLIGHT_RE = re.compile(
    r'SpecWrapper[^"]*"\s*>\s*<span[^>]*>(?P<label>[^<]*)</span>\s*<div[^>]*SpecValueWrapper[^"]*"\s*>'
    r'(?P<value>.*?)</div>\s*</div>\s*</li>', re.S)
_SPECITEM_RE = re.compile(r'SpecItem[^"]*"\s*>\s*<dt[^>]*>(?P<label>.*?)</dt>\s*<dd[^>]*>(?P<value>.*?)</dd>', re.S)


def _walk_ld(node: Any) -> Iterable[dict[str, Any]]:
    if isinstance(node, list):
        for item in node:
            yield from _walk_ld(item)
    elif isinstance(node, dict):
        if "@graph" in node:
            yield from _walk_ld(node["@graph"])
        yield node


def parse_json_ld(html_text: str) -> list[dict[str, Any]]:
    out = []
    for block in _LD_RE.findall(html_text):
        try:
            out.extend(_walk_ld(json.loads(block.strip())))
        except json.JSONDecodeError:
            continue
    return out


def parse_state(html_text: str) -> dict[str, Any] | None:
    """The hidden ``tor-*-data`` state JSON that carries ``vehicle.result``."""
    for block in _STATE_RE.findall(html_text):
        try:
            data = json.loads(htmllib.unescape(block))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and isinstance(data.get("vehicle"), dict):
            return data
    return None


def parse_visible_specs(html_text: str) -> dict[str, dict[str, Any]]:
    """Visible spec table: label -> {'text': ..., 'href': ...} (highlights first, then details)."""
    specs: dict[str, dict[str, Any]] = {}
    for m in _HIGHLIGHT_RE.finditer(html_text):
        label = strip_tags(m.group("label"))
        hrefs = re.findall(r'href="([^"]+)"', m.group("value"))
        if label and label not in specs:
            specs[label] = {"text": strip_tags(m.group("value")), "href": htmllib.unescape(hrefs[0]) if hrefs else None}
    for m in _SPECITEM_RE.finditer(html_text):
        label = strip_tags(m.group("label"))
        if label and label not in specs:
            specs[label] = {"text": strip_tags(m.group("value")), "href": None}
    return specs


def _get(obj: Any, *path: Any) -> Any:
    for key in path:
        if isinstance(obj, dict):
            obj = obj.get(key)
        elif isinstance(obj, list) and isinstance(key, int) and -len(obj) <= key < len(obj):
            obj = obj[key]
        else:
            return None
    return obj


def _desc(obj: Any) -> str | None:
    """{'code': .., 'description': 'Otomatik'} -> 'Otomatik'; plain strings pass through."""
    if isinstance(obj, dict):
        return clean_str(obj.get("description"))
    return clean_str(obj)


def clean_model(model: str | None, make: str | None) -> str | None:
    """'Toyota C-HR' -> 'C-HR' (the feed sometimes repeats the brand in the model name)."""
    model = clean_str(model)
    if model and make and fold(model).startswith(fold(make) + " "):
        return model[len(make) + 1:].strip() or model
    return model


def clean_version(version: str | None, make: str | None, model: str | None) -> str | None:
    """'2026 Toyota C-HR 1.8 Hybrid 4x2 Passion e-CVT 140HP (5 K)' -> '1.8 Hybrid 4x2 Passion e-CVT 140HP'."""
    version = clean_str(version)
    if not version:
        return version
    out = re.sub(r"\s*\(\d\s*K\)$", "", version)  # '(5 K)' = door count
    if model:
        prefix = r"^(?:(?:19|20)\d{2}\s+)?" + (rf"(?:{re.escape(make)}\s+)?" if make else "") + rf"{re.escape(model)}\s+"
        stripped = re.sub(prefix, "", out, count=1, flags=re.I)
        if stripped.strip():
            out = stripped
    return out.strip() or version


def warranty_text(package: str | None, distributor: str | None) -> str | None:
    """Warranty package (Driveline 6/12, Select 12 ...) plus a still valid distributor warranty."""
    valid_distributor = distributor if distributor and "BITTI" not in fold(distributor) else None
    if package and "DISTRIBUTOR" in fold(package):
        return f"Distribütör garantisi: {valid_distributor}" if valid_distributor else package
    parts = [package] if package else []
    if valid_distributor:
        parts.append(f"Distribütör garantisi: {valid_distributor}")
    return " | ".join(parts) or None


def clean_body(value: Any) -> str | None:
    body = clean_str(value)
    return body if body and re.search(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü]", body) else None


# Toyota/Lexus katashiki (model code) prefixes seen 2026-11-29. The katashiki is the most reliable
# powertrain signal in this feed: engine blocks / hybrid flags were wrong on 3 cars where it was right.
_KATASHIKI_HYBRID = frozenset({"ZWE", "ZYX", "ZVG", "ZVW", "MXPH", "MXPJ", "NHP", "TALH", "UVF", "AXAH", "AXVH",
                               "MXWH", "MXGH", "AYH", "GWL", "GYL", "AVV", "AXZH"})
_KATASHIKI_NON_HYBRID = frozenset({"MZEA", "ZRE", "NRE", "NGX", "MXPB", "MXPA", "NSP", "KSP", "NDE", "ADE", "WWE",
                                   "AGL", "GDJ", "GUN", "ZN", "ZZE", "NZE", "ZRT", "MXAA"})


def katashiki_hybrid(katashiki: Any) -> bool | None:
    m = re.match(r"[A-Z]+", str(katashiki or "").upper())
    if not m:
        return None
    if m.group(0) in _KATASHIKI_HYBRID:
        return True
    if m.group(0) in _KATASHIKI_NON_HYBRID:
        return False
    return None


_LCV_CAR_TYPES = frozenset({"LCV", "CV", "VAN", "PU", "PICKUP", "TRUCK", "COMMERCIAL"})


def is_lcv(car_type: str | None, car_type_desc: str | None, model: str | None) -> bool:
    return (fold(car_type) in _LCV_CAR_TYPES or "TICARI" in fold(car_type_desc) or "COMMERCIAL" in fold(car_type_desc)
            or fold(model) in LCV_MODELS)


@dataclass
class Detail:
    """Everything parsed from one detail page (kept in memory for records and raw dumps)."""

    url: str
    status: str  # ok | gone | no_data | error
    http_status: int | None = None
    json_ld: dict[str, Any] | None = None
    vehicle: dict[str, Any] | None = None
    dealer: dict[str, Any] | None = None
    specs: dict[str, dict[str, Any]] = field(default_factory=dict)
    canonical: str | None = None
    fetched_at: str | None = None
    note: str | None = None
    meta: dict[str, str] = field(default_factory=dict)


def _meta_content(html_text: str, prop: str) -> str | None:
    m = re.search(rf'<meta (?:property|name)="{re.escape(prop)}" content="([^"]*)"', html_text)
    return clean_str(htmllib.unescape(m.group(1))) if m else None


def meta_fallback(meta: dict[str, str]) -> dict[str, Any]:
    """Fields from og:title / og:description when the car component was not server-rendered.

    og:description: '<Make> <Model> <Year> - <Version>, <CITY> , <Dealer> güvencesiyle satılık. ...'
    og:title:       '<Make> <Model> <Year> <Otomatik|Manuel> <Fuel> - Toyota Türkiye'
    """
    out: dict[str, Any] = {}
    desc = meta.get("og:description") or ""
    m = re.match(r"^(?P<name>.+?)\s+(?P<year>(?:19|20)\d{2})\s+-\s+(?P<version>[^,]+),\s*(?P<city>[^,]+?)\s*,\s*"
                 r"(?P<dealer>.+?)\s+güvencesiyle", desc)
    if m:
        out.update(name=m.group("name"), model_year=int(m.group("year")), version=clean_str(m.group("version")),
                   city=turkish_title(m.group("city")), dealer=clean_str(m.group("dealer")))
    t = re.match(r"^.+?\s(?:19|20)\d{2}\s+(?P<gear>Otomatik|Manuel|Yarı Otomatik)\s+(?P<fuel>.+?)\s+-\s", meta.get("og:title") or "")
    if t:
        out.update(gearbox_raw=t.group("gear"), fuel_raw=t.group("fuel"))
    return out


def parse_detail(page: Page) -> Detail:
    if page.status in (404, 410):
        return Detail(page.url, "gone", page.status, note=f"HTTP {page.status}")
    if page.status != 200:
        return Detail(page.url, "error", page.status, note=f"HTTP {page.status}")
    text = page.text
    lds = parse_json_ld(text)
    car_ld = next((d for d in lds if "Car" in (d.get("@type") if isinstance(d.get("@type"), list) else [d.get("@type")])), None)
    state = parse_state(text) or {}
    vehicle_box = state.get("vehicle") if isinstance(state.get("vehicle"), dict) else {}
    vehicle = vehicle_box.get("result") if isinstance(vehicle_box.get("result"), dict) else None
    dealer = _get(state, "dealer", "dealer")
    canonical = re.search(r'<link rel="canonical" href="([^"]+)"', text)
    detail = Detail(page.url, "ok", page.status, car_ld, vehicle, dealer if isinstance(dealer, dict) else None,
                    parse_visible_specs(text), htmllib.unescape(canonical.group(1)) if canonical else None)
    detail.meta = {k: v for k in ("og:title", "og:description") if (v := _meta_content(text, k))}
    if vehicle is None and car_ld is None:
        detail.status = "no_data"
        detail.note = "JSON-LD ve state JSON yok" + (" (fetchClientSide)" if vehicle_box.get("fetchClientSide") else "")
    elif vehicle is None:
        detail.note = "state JSON yok, yalnız JSON-LD (plaka/ekspertiz/garanti eksik)"
    elif vehicle_box.get("fetchFailed"):
        detail.note = "state.vehicle.fetchFailed=true"
    if page.final_url.rstrip("/") != page.url.rstrip("/"):
        detail.note = ((detail.note + "; ") if detail.note else "") + f"yönlendirme: {page.final_url}"
        if "arac-detay" not in page.final_url:
            detail.status = "gone"
    return detail


# =========================================================================== ekspertiz page

# Unfolded-car diagram (580x475 JPEG): top strip = right side rotated 180 deg, middle = top view
# with the front at the left, bottom strip = left side. Marker centres measured with a ring
# detector on 2026-11-29 (marker ring radius 12 px); classify_marker re-centres within +-6 px.
DIAGRAM_REF_SIZE = (580, 475)
DIAGRAM_POSITIONS: dict[str, tuple[int, int]] = {
    "sag_marspiyel": (308, 21), "sag_on_kapi": (256, 68), "sag_arka_kapi": (347, 69),
    "sag_on_camurluk": (145, 97), "sag_arka_camurluk": (450, 101),
    "on_tampon": (45, 237), "kaput": (129, 237), "tavan": (309, 237), "bagaj_kapagi": (462, 237),
    "arka_tampon": (527, 237),
    "sol_on_camurluk": (145, 377), "sol_on_kapi": (256, 407), "sol_arka_kapi": (347, 407),
    "sol_arka_camurluk": (450, 374), "sol_marspiyel": (308, 453),
}
# Legend sprite /Assets/Inspectionparts/inspection_status_k.png = icons B D Y P O (30 px each);
# site.css maps status-o -> O, status-b -> B, status-d -> D, status-lb ("Lokal Boya") -> Y.
# P (blue) is not in the legend: meaning unknown -> 'belirtilmemis' (never assume original).
MARKER_STATUS = {"O": "orijinal", "B": "boyali", "Y": "lokal_boyali", "D": "degisen", "P": "belirtilmemis"}


def _pixel_class(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb[:3]
    if r >= 200 and 90 <= g <= 175 and b <= 100 and r - b >= 140:
        return "orange"
    if r >= 190 and 30 <= g <= 135 and 30 <= b <= 145 and r - g >= 90 and abs(g - b) <= 55:
        return "red"
    if b >= 190 and g >= 140 and r <= 170 and b - r >= 70:
        return "blue"
    if r >= 215 and g >= 215 and b >= 215:
        return "white"
    return "other"


def _ring_score(px: Any, size: tuple[int, int], cx: float, cy: float, radius: float, n: int = 48) -> float:
    w, h = size
    dark = 0
    for i in range(n):
        angle = 2 * math.pi * i / n
        darkest = 255.0
        for rr in (radius - 0.7, radius, radius + 0.7):
            x, y = int(round(cx + rr * math.cos(angle))), int(round(cy + rr * math.sin(angle)))
            if 0 <= x < w and 0 <= y < h:
                r, g, b = px[x, y][:3]
                darkest = min(darkest, 0.299 * r + 0.587 * g + 0.114 * b)
        if darkest < 150:
            dark += 1
    return dark / n


def classify_marker(px: Any, size: tuple[int, int], cx: float, cy: float, scale: float) -> tuple[str | None, dict[str, Any]]:
    """Letter of the marker near (cx, cy) or None, plus debug info."""
    radius = 12 * scale
    search = max(2, int(round(6 * scale)))
    best = (-1.0, cx, cy)
    for dy in range(-search, search + 1):
        for dx in range(-search, search + 1):
            score = _ring_score(px, size, cx + dx, cy + dy, radius)
            if score > best[0]:
                best = (score, cx + dx, cy + dy)
    ring, bx, by = best
    inner = max(3, int(round(9 * scale)))
    counts: Counter[str] = Counter()
    w, h = size
    for dy in range(-inner, inner + 1):
        for dx in range(-inner, inner + 1):
            if dx * dx + dy * dy <= inner * inner:
                x, y = int(bx + dx), int(by + dy)
                if 0 <= x < w and 0 <= y < h:
                    counts[_pixel_class(px[x, y])] += 1
    total = sum(counts.values()) or 1
    frac = {k: round(counts[k] / total, 2) for k in ("orange", "red", "blue", "white")}
    info = {"ring": round(ring, 2), "center": [int(bx), int(by)], **frac}
    if frac["blue"] >= 0.35:
        return "P", info
    if frac["red"] >= 0.35:
        return "D", info
    if frac["orange"] >= 0.58 and frac["white"] < 0.15:
        return "B", info
    if frac["orange"] >= 0.2 and frac["white"] >= 0.15:
        return "Y", info
    if frac["white"] >= 0.55 and ring >= 0.6:
        return "O", info
    return None, info


def _unmapped_markers(px: Any, size: tuple[int, int], centres: list[tuple[int, int]], scale: float) -> list[list[int]]:
    """Coloured (B/D/Y/P) marker blobs far from every known panel position (template drift check)."""
    w, h = size
    cells: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if _pixel_class(px[x, y]) in ("orange", "red", "blue"):
                cells[(x // 24, y // 24)].append((x, y))
    out = []
    for pts in cells.values():
        if len(pts) < 12:
            continue
        mx, my = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        if all(math.hypot(mx - cx, my - cy) > 22 * scale for cx, cy in centres):
            out.append([int(mx), int(my)])
    return out


def read_diagram(image_bytes: bytes) -> dict[str, Any]:
    from PIL import Image  # local import: Pillow is only needed for the inspection pages

    with Image.open(io.BytesIO(image_bytes)) as img:
        fmt = img.format
        rgb = img.convert("RGB")
    size = rgb.size
    px = rgb.load()
    sx, sy = size[0] / DIAGRAM_REF_SIZE[0], size[1] / DIAGRAM_REF_SIZE[1]
    scale = min(sx, sy)
    codes: dict[str, str | None] = {}
    debug: dict[str, Any] = {}
    centres = []
    for part, (x, y) in DIAGRAM_POSITIONS.items():
        letter, info = classify_marker(px, size, x * sx, y * sy, scale)
        codes[part] = letter
        debug[part] = info
        centres.append((int(x * sx), int(y * sy)))
    return {"format": fmt, "size": list(size), "codes": codes, "debug": debug,
            "unmapped": _unmapped_markers(px, size, centres, scale)}


def _section_lines(html_text: str) -> list[str]:
    body = re.sub(r'<input[^>]*name="__(?:VIEWSTATE|EVENTVALIDATION)[^"]*"[^>]*>', " ", html_text)
    body = re.sub(r"<(script|style)\b.*?</\1>", " ", body, flags=re.S | re.I)
    body = re.sub(r"<img[^>]*>", " ", body)
    text = htmllib.unescape(re.sub(r"<[^>]+>", "\n", body))
    return [ln for ln in (re.sub(r"\s+", " ", x).strip() for x in text.split("\n")) if ln]


_NEG = r"(?:BULUNMAMAKTADIR|BULUNMAMAKTA|YOKTUR|YOK|DEGILDIR|OLMAMISTIR|GORULMEMISTIR|MEVCUT DEGIL)"


# One TRAMER claim per line: '10.07.2026  ERP-Çarpma  36.500,00' (type may be missing: '27.03.2019 0,00').
_TRAMER_ROW_RE = re.compile(r"^(?P<date>\d{2}\.\d{2}\.\d{4})\s+(?:(?P<kind>.*?)\s+)?(?P<amount>\d{1,3}(?:\.\d{3})*,\d{2})$")


def parse_tramer(lines: list[str]) -> dict[str, Any]:
    """TRAMER block: query date line, then claim rows, or a 'no record' sentence."""
    text = " ".join(lines)
    folded = fold(text)
    out: dict[str, Any] = {"text": text or None, "tramer_tl": None, "damage_count": None, "heavy_damage": None,
                           "date": None, "records": None}
    date = re.search(r"\b(\d{2}\.\d{2}\.\d{4})\b", text)
    if date:
        out["date"] = date.group(1)
    if not folded:
        return out
    rows = []
    for line in lines:
        m = _TRAMER_ROW_RE.match(line.strip())
        if m:
            rows.append({"date": m.group("date"), "type": clean_str(m.group("kind")), "tl": parse_tl(m.group("amount"))})
    if rows:
        out.update(records=rows, tramer_tl=sum(r["tl"] or 0 for r in rows), damage_count=len(rows))
        heavy = re.search(r"(?<![A-Z0-9])(AGIR HASAR|PERT|CEKME BELGE|HURDA|TAM HASAR)(?![A-Z0-9])", folded)
        out["heavy_damage"] = True if heavy else None  # ordinary claim rows say nothing about the heavy-damage flag
        return out
    no_record = re.search(r"(HASARI|HASAR KAYDI|KAYDI|KAYIT)\s+" + _NEG, folded)
    amounts = [parse_tl(a) for a in re.findall(r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:TL|₺)", text)]
    amounts = [a for a in amounts if a is not None]
    total = re.search(r"TOPLAM[^0-9]{0,40}(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:TL|₺)?", folded)
    count = re.search(r"(\d+)\s*(?:ADET|KEZ|KAYIT|HASAR KAYDI)", folded)
    if no_record and not amounts:
        out.update(tramer_tl=0, damage_count=0)
    else:
        if total:
            out["tramer_tl"] = parse_tl(total.group(1))
        elif amounts:
            out["tramer_tl"] = sum(amounts)
        if count:
            out["damage_count"] = int(count.group(1))
        elif amounts:
            out["damage_count"] = len(amounts) - (1 if total and len(amounts) > 1 else 0)
    # Heavy damage: explicit phrase (negation-aware); 'no SBM record at all' implies no heavy-damage record.
    heavy = re.search(r"(?<![A-Z0-9])(AGIR HASAR|PERT|CEKME BELGE|HURDA)(?![A-Z0-9])[^.]{0,60}", folded)
    if heavy:
        out["heavy_damage"] = not re.search(_NEG, heavy.group(0))
    elif out["tramer_tl"] == 0 and out["damage_count"] == 0:
        out["heavy_damage"] = False
    return out


def parse_rehin(lines: list[str]) -> dict[str, Any]:
    text = " ".join(lines)
    folded = fold(text)
    out: dict[str, Any] = {"text": text or None, "flags": None}
    if not folded:
        return out
    if re.search(r"(HACIZ|REHIN)[^.]{0,30}" + _NEG, folded):
        out["flags"] = []
    else:
        flags = [w for w in ("haciz", "rehin") if fold(w) in folded]
        out["flags"] = flags or None
    return out


def parse_ekspertiz(html_text: str) -> dict[str, Any]:
    lines = _section_lines(html_text)
    out: dict[str, Any] = {"title": None, "tramer": parse_tramer([]), "rehin": parse_rehin([]),
                           "diagram": None, "image_bytes": None, "image_ext": None, "sections": []}
    head = re.search(r'class="[^"]*\bheader\b[^"]*"\s*>(.*?)</div>', html_text, re.S)
    if head:
        out["title"] = strip_tags(head.group(1)) or None
    names = {"BOYA/KAPORTA DURUMU": "boya", "TRAMER DURUMU": "tramer", "REHIN DURUMU": "rehin"}
    idx = {names[fold(ln)]: i for i, ln in enumerate(lines) if fold(ln) in names}
    out["sections"] = sorted(idx, key=idx.get)

    def block(name: str) -> list[str]:
        if name not in idx:
            return []
        start = idx[name] + 1
        later = [i for i in idx.values() if i > idx[name]]
        return lines[start:min(later) if later else len(lines)]

    out["tramer"] = parse_tramer(block("tramer"))
    out["rehin"] = parse_rehin(block("rehin"))
    img = re.search(r'id="img_CoverStatus"[^>]*src="data:image/[a-zA-Z]+;base64,([^"]+)"', html_text)
    if img:
        try:
            data = base64.b64decode(img.group(1))
        except (ValueError, TypeError):
            data = b""
        if data:
            out["image_bytes"] = data
            out["image_ext"] = "jpg" if data[:3] == b"\xff\xd8\xff" else ("png" if data[:4] == b"\x89PNG" else "bin")
            try:
                out["diagram"] = read_diagram(data)
            except Exception as exc:  # noqa: BLE001 - a broken image must not stop the snapshot
                out["diagram"] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


# =========================================================================== normalization


def normalize_fuel(*texts: Any, make: str | None = None, version: str | None = None) -> tuple[str | None, str | None]:
    """(fuel, lpg_cue). fuel in benzin|dizel|hibrit|plugin_hibrit|hafif_hibrit|elektrik|lpg|cng|diger."""
    joined = " | ".join(clean_str(t) or "" for t in texts)
    folded = fold(joined + " | " + (version or ""))
    lpg = tok(folded, r"LPG(?:'?LI)?", r"OTOGAZ", r"BI-?FUEL", r"ECO-?G", r"BRC", r"PRINS", r"LANDI RENZO",
              r"ATIKER", r"TOMASETTO", r"LOVATO", r"LPGTEC")
    if lpg is None and fold(make) == "HONDA" and tok(fold(version), r"ECO"):
        lpg = "Honda ECO (fabrika LPG)"
    if lpg:
        return "lpg", lpg
    f = fold(joined)
    if not f.strip(" |"):
        return None, None
    if tok(f, r"BASINCLI DOGALGAZ", r"DOGALGAZ", r"CNG"):
        # The feed labels some hybrids "Basınçlı Doğalgaz" (Lexus 300h/500h, Qashqai e-POWER, Suzuki SHVS):
        # trust the package name when it names a hybrid system.
        ver = fold(version)
        if tok(ver, r"MILD HYBRID", r"MHEV", r"SHVS", r"48V"):
            return "hafif_hibrit", None
        if tok(ver, r"HYBRID", r"HIBRIT", r"E-?POWER", r"\d{3}H", r"E:HEV", r"E-?CVT"):
            return "hibrit", None
        return "cng", None
    if tok(f, r"PLUG-?IN", r"PHEV"):
        return "plugin_hibrit", None
    if tok(f, r"HAFIF HIBRIT", r"MILD HYBRID", r"MHEV"):
        return "hafif_hibrit", None
    if tok(f, r"HIBRIT", r"HYBRID"):
        return "hibrit", None
    if tok(f, r"ELEKTRIK", r"ELEKTRIKLI", r"ELECTRIC", r"EV"):
        return "elektrik", None
    if tok(f, r"DIZEL", r"DIESEL"):
        return "dizel", None
    if tok(f, r"BENZIN", r"BENZINLI", r"PETROL", r"GASOLINE"):
        return "benzin", None
    return "diger", None


_AMT = (r"EASY[\s'-]?R", r"ESASY[\s-]?R", r"QUICK[\s-]?SHIFT", r"DUALOGIC", r"M-?MT", r"M/M", r"M-M", r"MM",
        r"MULTI[\s-]?MODE", r"EASYTRONIC", r"I-?SHIFT", r"ETG\d?", r"EGS\d?", r"MCP\d?", r"SENSODRIVE",
        r"\d?AMT", r"ASG", r"AGS", r"AUTO6R", r"2-?TRONIC", r"BMP\d?", r"SELESPEED", r"DURASHIFT", r"SOFTOUCH",
        r"SOFTIP", r"ALLSHIFT", r"MTA", r"SMG")
_DCT = (r"EDC\d?", r"\d?DSG", r"\d?-?DCT\d?", r"DDCT", r"TCT", r"S[\s-]?TRONIC", r"POWERSHIFT", r"\dG-?DCT",
        r"DKG")
_CVT = (r"X-?TRONIC", r"MULTI[\s-]?DRIVE(?:[\s-]?S)?", r"MDS", r"CVT", r"IVT", r"LINEARTRONIC", r"MULTITRONIC")
_ECVT = (r"E-?CVT", r"E:HEV", r"E-HEV")
_TC = (r"AT", r"A/T", r"\d{1,2}[\s-]?AT", r"AT\d{1,2}", r"EAT\d", r"TIPTRONIC", r"STEPTRONIC", r"\dG-?TRONIC",
       r"SKYACTIV-?DRIVE", r"TORQUE CONVERTER")

# Variant fallbacks when no gearbox token is present and the label says automatic:
# (make, model regex, engine regex or None, year_min, year_max, fuel or None, type, rule)
_VARIANT_RULES: tuple[tuple[str, str, str | None, int | None, int | None, str | None, str, str], ...] = (
    ("FIAT", r"EGEA", r"E-?TORQ|ETORQ", None, None, None, "torque_converter", "egea_1.6_etorq_6at"),
    ("FIAT", r"EGEA", r"MULTIJET|MJET|M-?JET", None, None, None, "dct", "egea_multijet_dct (otomatik yalnız DCT)"),
    ("FIAT", r"EGEA", r"HYBRID|HIBRIT", None, None, None, "dct", "egea_1.5_hybrid_dct"),
    ("FIAT", r"EGEA", r"1[.,]6", None, None, "benzin", "torque_converter", "egea_1.6_benzin_6at"),
    ("RENAULT", r"CLIO", r"1[.,]0|TCE ?(?:90|100)", 2020, None, None, "cvt", "clio5_1.0tce_xtronic"),
    ("RENAULT", r"CLIO", r"1[.,]3", 2020, None, None, "dct", "clio5_1.3tce_edc"),
    ("RENAULT", r"CLIO", r"1[.,]5|DCI|1[.,]2", None, 2019, None, "dct", "clio4_edc"),
    ("RENAULT", r"MEGANE", r"TCE|DCI|BLUE", 2016, None, None, "dct", "megane4_edc"),
    ("RENAULT", r"MEGANE", r"1[.,]6", 2016, None, "benzin", "cvt", "megane4_1.6_xtronic"),
    ("RENAULT", r"TALIANT", None, None, None, None, "cvt", "taliant_xtronic"),
    ("RENAULT", r"CAPTUR", r"TCE", 2020, None, None, "dct", "captur2_tce_edc"),
    ("RENAULT", r"AUSTRAL", r"MILD|MHEV|1[.,]3|TCE", None, None, None, "cvt", "austral_mhev_xtronic"),
    ("RENAULT", r"KOLEOS", r"1[.,]3|TCE", None, None, None, "dct", "koleos_1.3tce_edc7"),
    ("RENAULT", r"KOLEOS", None, None, None, None, "cvt", "koleos_dci_xtronic"),
    ("DACIA", r"DUSTER", r"TCE|DCI", None, None, None, "dct", "duster_edc"),
    ("DACIA", r"SANDERO|JOGGER", r"TCE", None, None, None, "cvt", "dacia_tce_cvt"),
    ("TOYOTA", r"COROLLA|AURIS|YARIS|C-HR|AVENSIS|VERSO|RAV4", None, 2013, None, "benzin", "cvt", "toyota_multidrive_s"),
    ("TOYOTA", r"COROLLA|AURIS|YARIS", r"D-?4D|1[.,]4 D", None, None, "dizel", "amt", "toyota_1.4_d4d_mmt"),
    ("TOYOTA", r"LAND CRUISER|HILUX|PROACE|GT86|GR86|HIGHLANDER", None, None, None, None, "torque_converter", "toyota_at"),
    ("HONDA", r"CIVIC", None, None, 2016, "benzin", "torque_converter", "civic_fb_5at"),
    ("HONDA", r"CIVIC", None, 2017, None, "benzin", "cvt", "civic_fc_cvt"),
    ("HONDA", r"JAZZ|CITY|HR-V|CR-V", None, None, None, "benzin", "cvt", "honda_cvt"),
    ("HONDA", r".", r"I-?DTEC", None, None, None, "torque_converter", "honda_idtec_9at"),
    ("HYUNDAI", r"I20|BAYON", r"1[.,]4|MPI", None, None, None, "torque_converter", "hyundai_1.4_mpi_at"),
    ("HYUNDAI", r"I20|BAYON|KONA", r"1[.,]0|T-?GDI", None, None, None, "dct", "hyundai_tgdi_7dct"),
    ("HYUNDAI", r"ELANTRA", None, 2021, None, "benzin", "cvt", "elantra_ivt"),
    ("HYUNDAI", r"ELANTRA", None, None, 2020, "benzin", "torque_converter", "elantra_6at"),
    ("HYUNDAI", r"TUCSON", r"T-?GDI|CRDI", 2016, None, None, "dct", "tucson_7dct"),
    ("HYUNDAI", r"TUCSON|IX35", r"GDI|MPI|2[.,]0", None, None, None, "torque_converter", "tucson_gdi_6at"),
    ("KIA", r"STONIC|RIO", r"1[.,]4|MPI", None, None, None, "torque_converter", "kia_1.4_mpi_at"),
    ("KIA", r"STONIC|RIO|CEED|XCEED", r"1[.,]0|T-?GDI|CRDI", None, None, None, "dct", "kia_7dct"),
    ("KIA", r"SPORTAGE", r"T-?GDI|CRDI", 2016, None, None, "dct", "sportage_7dct"),
    ("VOLKSWAGEN|SKODA|SEAT|CUPRA", r".", r"MPI", None, None, None, "torque_converter", "vw_mpi_6at"),
    ("VOLKSWAGEN|SKODA|SEAT|CUPRA", r".", r"TSI|TDI|TFSI|ETSI", None, None, None, "dct", "vw_group_dsg"),
    ("OPEL", r"CORSA|ASTRA|MOKKA|CROSSLAND|GRANDLAND|INSIGNIA|ZAFIRA", None, 2015, None, None, "torque_converter", "opel_at"),
    ("PEUGEOT", r"2008|208", None, 2020, None, None, "torque_converter", "psa_eat8"),
    ("PEUGEOT", r"3008|5008|308", None, 2017, None, None, "torque_converter", "psa_eat6_eat8"),
    ("PEUGEOT", r"408", None, 2022, None, None, "torque_converter", "psa_eat8"),
    ("PEUGEOT", r"508", None, 2019, None, None, "torque_converter", "psa_eat8"),
    ("CITROEN", r"C5 AIRCROSS|C4|C3 AIRCROSS", None, 2018, None, None, "torque_converter", "psa_eat6_eat8"),
    ("CITROEN", r"C3", None, 2021, None, None, "torque_converter", "psa_eat6"),
    ("FORD", r"FOCUS", None, 2019, None, None, "torque_converter", "focus4_8at"),
    ("FORD", r"FOCUS", None, None, 2018, None, "dct", "focus3_powershift"),
    ("FORD", r"PUMA", None, None, None, None, "dct", "puma_7dct"),
    ("FORD", r"KUGA", None, 2020, None, None, "torque_converter", "kuga3_8at"),
    ("FORD", r"KUGA", r"ECOBOOST", 2013, 2019, None, "torque_converter", "kuga2_ecoboost_6at"),
    ("NISSAN", r"QASHQAI", r"1[.,]3", 2019, None, None, "dct", "qashqai_1.3_7dct"),
    ("NISSAN", r"QASHQAI", r"1[.,]2|1[.,]5|1[.,]6", None, None, None, "cvt", "qashqai_xtronic"),
    ("NISSAN", r"MICRA", None, None, None, None, "cvt", "micra_xtronic"),
    ("NISSAN", r"JUKE", None, 2020, None, None, "dct", "juke2_7dct"),
    ("SUZUKI", r"VITARA", r"1[.,]4|BOOSTERJET", None, None, None, "torque_converter", "vitara_1.4_6at (48V SHVS dahil)"),
    ("SUZUKI", r"VITARA", r"1[.,]5|AGS|DUALJET", None, None, None, "amt", "vitara_1.5_hybrid_ags"),
    ("SUZUKI", r"SWIFT", None, 2017, None, None, "cvt", "swift_cvt"),
    ("MAZDA", r".", None, None, None, None, "torque_converter", "mazda_skyactiv_drive"),
    ("LEXUS", r".", None, None, None, None, "torque_converter", "lexus_benzinli_at"),
)


def classify_gearbox(*, make: str | None, model: str | None, version: str | None, label: str | None,
                     fuel: str | None, hybrid_flag: bool | None, year: int | None,
                     extra_text: str | None = None) -> tuple[str, str]:
    """(gearbox_type, rule) - version tokens first, the gearbox label is the weakest signal."""
    mk, md = fold(make), fold(model)
    text = fold(" ".join(x for x in (version, extra_text) if x))
    lab = fold(label)
    if fuel == "elektrik":
        return "unknown", "elektrikli (tek oranlı)"
    if tok(text, r"E-?TECH") and (hybrid_flag or tok(text, r"HYBRID|HIBRIT|FULL HYBRID")):
        return "unknown", "renault_etech_multimode (otomatik, sınıf tanımsız)"
    if tok(text, r"E-?POWER"):
        return "unknown", "nissan_epower_seri_hibrit (tek oran, vites kutusu yok)"
    is_hybrid = bool(hybrid_flag) or fuel in ("hibrit", "plugin_hibrit") or bool(tok(text, r"HYBRID", r"HIBRIT", r"HEV"))
    if mk == "LEXUS" and tok(text, r"\d{3}H"):
        if tok(text, r"500H"):
            return "torque_converter", "lexus_500h_6at (hibrit + 6AT)"
        is_hybrid = True
    if mk in ("TOYOTA", "LEXUS") and is_hybrid and fuel != "hafif_hibrit":
        return "hybrid_ecvt", "toyota_hybrid_ecvt"
    hit = tok(text, *_ECVT)
    if hit:
        return "hybrid_ecvt", f"token:{hit}"
    if mk == "HONDA" and is_hybrid and fuel != "hafif_hibrit":
        return "hybrid_ecvt", "honda_ehev_ecvt"
    for kind, patterns in (("amt", _AMT), ("dct", _DCT), ("cvt", _CVT), ("torque_converter", _TC)):
        hit = tok(text, *patterns)
        if hit:
            return kind, f"token:{hit}"
    if lab in ("MANUEL", "MANUAL", "DUZ", "DUZ VITES"):
        return "manual", "label:manuel"
    if lab and "OTOMATIK" not in lab and "AUTOMATIC" not in lab:
        return "unknown", f"label:{label}"
    for makes, model_rx, engine_rx, y_min, y_max, need_fuel, kind, rule in _VARIANT_RULES:
        if mk not in makes.split("|") or not re.search(model_rx, md):
            continue
        if engine_rx and not re.search(engine_rx, text):
            continue
        if year is not None and ((y_min and year < y_min) or (y_max and year > y_max)):
            continue
        if year is None and (y_min or y_max):
            continue
        if need_fuel and fuel != need_fuel and not (need_fuel == "benzin" and fuel == "lpg"):
            continue
        return kind, f"varyant:{rule}"
    if lab.startswith("YARI"):
        return "unknown", "label:yari_otomatik (AMT ya da DCT)"
    return "unknown", "label:otomatik (token yok)"


def f1_tier(rec: dict[str, Any], *, car_type: str | None, car_type_desc: str | None, displacement: int | None,
            power_hp: int | None) -> tuple[str, str]:
    """Naive F1 (plan list): ('P1'|'P2'|'Dikkat'|'Asla', reason)."""
    mk, md = fold(rec.get("make")), fold(rec.get("model"))
    ver = fold(rec.get("version"))
    year = rec.get("model_year") or 0
    gear, fuel = rec.get("gearbox_type"), rec.get("fuel")
    ccm = displacement or 0
    if mk in ASLA_MAKES:
        return "Asla", f"marka: {rec.get('make')}"
    if fuel == "elektrik":
        return "Asla", "elektrikli"
    if is_lcv(car_type, car_type_desc, rec.get("model")):
        return "Asla", f"hafif ticari ({car_type_desc or car_type or rec.get('model')})"
    if gear == "amt":
        return "Asla", "robotize (AMT)"
    if mk in ("PEUGEOT", "CITROEN", "DS") and (tok(ver, r"THP") or (tok(ver, r"PURETECH|PURE TECH") and tok(ver, r"1[.,]2"))):
        return "Asla", "PSA 1.6 THP / 1.2 PureTech"
    if mk == "FORD" and (tok(ver, r"POWERSHIFT") or (tok(ver, r"ECOBOOST") and (tok(ver, r"1[.,]0") or 980 <= ccm <= 1010))):
        return "Asla", "Ford PowerShift / 1.0 EcoBoost"
    if mk == "FORD" and gear == "dct" and tok(md, r"FOCUS|C-MAX|KUGA|FIESTA|B-MAX"):
        return "Asla", "Ford PowerShift (kuru DCT)"
    if mk == "VOLKSWAGEN" and tok(ver, r"1[.,]4 TSI") and (power_hp in (160, 158, 170) or tok(ver, r"160|170")):
        return "Asla", "VW 1.4 TSI twincharger"
    if mk == "RENAULT" and gear == "dct" and ((md == "CLIO" and year <= 2019) or md == "FLUENCE"):
        return "Asla", "Clio 4 / Fluence kuru EDC"
    hybrid = gear == "hybrid_ecvt" or fuel in ("hibrit", "plugin_hibrit")
    if mk == "TOYOTA" and hybrid and (tok(ver, r"1[.,]8") or 1790 <= ccm <= 1800) and tok(md, r"COROLLA|C-HR|CHR|AURIS|PRIUS"):
        return "P1", "Toyota 1.8 Hybrid (her kasa)"
    if mk == "TOYOTA" and md == "COROLLA" and gear == "cvt" and (tok(ver, r"1[.,]6") or 1590 <= ccm <= 1600):
        if 2019 <= year <= 2020:
            return "P1", "Corolla 1.6 Multidrive S (2019-20)"
        if 2013 <= year <= 2018:
            return "P2", "Corolla 1.6 eski kasa (2013-18)"
    if mk == "RENAULT" and md.startswith("MEGANE") and gear == "dct" and year >= 2016:
        if tok(ver, r"1[.,]3") or tok(ver, r"1[.,]5") or tok(ver, r"DCI"):
            return "P1", "Megane 4 1.3 TCe / 1.5 dCi EDC"
    if mk == "RENAULT" and md == "CLIO":
        if gear == "dct" and year == 2020 and tok(ver, r"1[.,]3"):
            return "P1", "Clio 5 1.3 TCe EDC (MY2020)"
        if gear == "cvt" and 2020 <= year <= 2024 and (tok(ver, r"1[.,]0") or tok(ver, r"TCE ?(?:90|100)")):
            return "P1", "Clio 5 1.0 TCe X-Tronic (2020-24)"
    if mk == "FIAT" and md == "EGEA":
        if gear == "torque_converter" and 2015 <= year <= 2019:
            return "P1", "Egea 1.6 E-torQ otomatik (2015-19)"
        if gear == "dct" and tok(ver, r"MULTIJET|MJET|M-?JET|1[.,]6"):
            if year >= 2022:
                return "P1", "Egea 1.6 Multijet DCT (2022+)"
            if 2016 <= year <= 2020:
                return "P2", "Egea 1.6 Multijet 120 DCT (2016-20)"
    if gear not in AUTOMATIC_TYPES and gear != "unknown":
        return "Dikkat", "otomatik değil"
    if mk == "TOYOTA":
        if md == "COROLLA" and gear == "cvt" and 2021 <= year <= 2022 and tok(ver, r"1[.,]5"):
            return "P2", "Corolla 1.5 (2021-22)"
        if md == "AURIS" and gear == "cvt":
            return "P2", "Auris 1.6"
        if md.startswith("YARIS"):
            return "P2", "Yaris otomatik/hibrit"
    if mk == "HONDA" and md == "CIVIC" and 2012 <= year <= 2018 and fuel != "lpg":
        return "P2", "Civic 1.6 otomatik (2012-18, Eco hariç)"
    if mk in ("HYUNDAI", "KIA"):
        if md in ("ELANTRA", "CERATO") or (md in ("I20", "BAYON", "STONIC") and tok(ver, r"1[.,]4")):
            return "P2", f"{rec.get('model')} (P2)"
        if md == "SPORTAGE" and fuel == "benzin" and tok(ver, r"1[.,]6"):
            return "P2", "Sportage 1.6 benzinli otomatik"
    if mk == "SUZUKI" and md == "VITARA":
        return "P2", "Suzuki Vitara"
    if mk == "RENAULT" and md == "CAPTUR" and gear == "dct" and 2020 <= year <= 2021:
        return "P2", "Captur 1.3 TCe EDC (2020-21)"
    if mk in ("VOLKSWAGEN", "SKODA") and gear == "dct" and (md in ("JETTA", "OCTAVIA", "POLO") or (md == "GOLF" and 2013 <= year <= 2020)):
        return "P2", "VW grubu DSG (Golf 7/Jetta/Octavia/Polo)"
    return "Dikkat", "listede olmayan otomatik"


# =========================================================================== record building


@dataclass
class Eks:
    url: str
    status: str  # ok | error | not_fetched
    title: str | None = None
    tramer: dict[str, Any] = field(default_factory=dict)
    rehin: dict[str, Any] = field(default_factory=dict)
    diagram: dict[str, Any] | None = None
    image_bytes: bytes | None = None
    image_ext: str | None = None
    html: str | None = None
    note: str | None = None


def ekspertiz_url_of(detail: Detail) -> str | None:
    for doc in (detail.vehicle or {}).get("documents") or []:
        url = clean_str(doc.get("url")) if isinstance(doc, dict) else None
        if url and (_get(doc, "label", "code") == "DAMAGE_HISTORY" or EKSPERTIZ_HOST in url):
            return url
    spec = detail.specs.get("Ekspertiz")
    return spec.get("href") if spec else None


def build_record(entry: dict[str, Any], detail: Detail, eks: Eks | None) -> dict[str, Any]:
    v = detail.vehicle or {}
    ld = detail.json_ld or {}
    product = v.get("product") or {}
    engine = product.get("engine") or {}
    transmission = product.get("transmission") or {}
    dealer = detail.dealer or {}
    specs = {k: (s.get("text") if isinstance(s, dict) else s) for k, s in detail.specs.items()}

    # Without the state JSON, the JSON-LD/og description still names version, city and dealer.
    fb = meta_fallback({"og:description": clean_str(ld.get("description")) or detail.meta.get("og:description") or "",
                        "og:title": detail.meta.get("og:title") or ""}) if detail.vehicle is None else {}
    make = _desc(product.get("brand")) or clean_str(_get(ld, "brand", "name")) or turkish_title(entry.get("slug_make"))
    fb_model = None
    if fb.get("name") and make and fold(fb["name"]).startswith(fold(make) + " "):
        fb_model = fb["name"][len(make) + 1:]
    model = clean_model(_desc(product.get("model")) or clean_str(ld.get("model")) or fb_model, make)
    version_raw = clean_str(product.get("versionName")) or clean_str(ld.get("vehicleConfiguration")) or fb.get("version")
    version = clean_version(version_raw, make, model)
    if version and re.match(r"(?i)cross\s", version) and model and fold(make) == "TOYOTA":
        # 'Corolla' + 'Cross 1.8 Hybrid ...' is a Corolla Cross; 'Yaris Cross' + 'Cross 1.5 ...' repeats it.
        model = model if fold(model).endswith(" CROSS") else f"{model} Cross"
        version = version[6:].strip() or version
    year = (to_int(product.get("modelYear")) or to_int(ld.get("vehicleModelDate")) or to_int(specs.get("Model yılı"))
            or fb.get("model_year") or entry.get("slug_year"))
    km = to_int(_get(v, "mileage", "value"))
    if km is None:
        km = to_int(_get(ld, "mileageFromOdometer", "value")) or to_int(specs.get("Kilometre"))
    price = to_int(_get(v, "price", "sellingPriceInclVAT"))
    if price is None and fold(_get(ld, "offers", "priceCurrency")) in ("TRY", "TL", ""):
        price = to_int(_get(ld, "offers", "price"))
    label = (_desc(transmission.get("transmissionType")) or clean_str(transmission.get("name"))
             or clean_str(ld.get("vehicleTransmission")) or specs.get("Şanzıman") or fb.get("gearbox_raw"))
    fuel_raw = (clean_str(engine.get("displayFuelType")) or clean_str(_get(ld, "vehicleEngine", "fuelType"))
                or specs.get("Yakıt") or fb.get("fuel_raw"))
    fuel, lpg_cue = normalize_fuel(fuel_raw, _desc(engine.get("marketingFuelType")), make=make, version=version)
    if lpg_cue is None:
        title_fuel, title_lpg = normalize_fuel(clean_str(ld.get("name")), make=make, version=None)
        if title_lpg:
            fuel, lpg_cue = title_fuel, title_lpg
    hybrid_flag = engine.get("hybrid")
    engine_text = clean_str(engine.get("description"))
    conflict = None
    kat = _get(product, "katashiki", "fullKatashiki")
    kat_hybrid = katashiki_hybrid(kat) if fold(make) in ("TOYOTA", "LEXUS") else None
    engine_hybrid = bool(hybrid_flag) or fuel in ("hibrit", "plugin_hibrit") or "HYBRID" in fold(_desc(engine.get("engineKey")))
    if kat_hybrid is False and engine_hybrid:
        conflict = f"motor verisi hibrit, katashiki {kat} hibrit değil → katashiki esas alındı (paket: {version})"
        hybrid_flag, engine_text = False, None
        fuel = "dizel" if tok(fold(version), r"D-?4D", r"DIZEL", r"DIESEL") else "benzin"
    elif kat_hybrid is True and not engine_hybrid:
        conflict = f"motor verisi hibrit demiyor ama katashiki {kat} hibrit → hibrit sayıldı"
        hybrid_flag = True
        fuel = "hibrit" if fuel in (None, "benzin", "diger", "cng") else fuel
    gear_type, gear_rule = classify_gearbox(make=make, model=model, version=version, label=label, fuel=fuel,
                                            hybrid_flag=hybrid_flag, year=year, extra_text=engine_text)
    city = turkish_title(_get(dealer, "address", "city")) or fb.get("city")
    plate = normalize_plate(v.get("licensePlate") or specs.get("Plaka"))
    report_url = ekspertiz_url_of(detail)
    warranty = warranty_text(_desc(v.get("warranty")) or specs.get("Garanti"), specs.get("Distribütör garantisi"))

    # Liens: listing field (state isPledgedSale / visible 'Haciz-rehin durum') + inspection sentence.
    lien_sources: dict[str, Any] = {}
    pledged = v.get("isPledgedSale")
    visible_lien = specs.get("Haciz-rehin durum")
    if isinstance(pledged, bool):
        lien_sources["ilan_isPledgedSale"] = pledged
    if visible_lien:
        lien_sources["ilan_haciz_rehin"] = visible_lien
    lien_flags: list[str] | None = None
    listing_positive = pledged is True or fold(visible_lien) == "EVET"
    listing_negative = pledged is False or fold(visible_lien) == "HAYIR"
    if listing_positive:
        lien_flags = ["haciz_rehin (ilan)"]
    elif listing_negative:
        lien_flags = []

    damage_parts = tramer_tl = damage_count = heavy = None
    eks_ref: dict[str, Any] | None = None
    if eks is not None and eks.status == "ok":
        tram, reh, diag = eks.tramer or {}, eks.rehin or {}, eks.diagram or {}
        tramer_tl, damage_count, heavy = tram.get("tramer_tl"), tram.get("damage_count"), tram.get("heavy_damage")
        if reh.get("flags") is not None:
            if reh["flags"]:
                lien_flags = sorted(set((lien_flags or []) + [f"{f} (ekspertiz)" for f in reh["flags"]]))
            elif lien_flags is None:
                lien_flags = []
        codes = diag.get("codes") or {}
        if codes:
            damage_parts = [{"part": part, "status": MARKER_STATUS.get(code or "", "belirtilmemis")}
                            for part, code in codes.items()]
        eks_ref = {"title": eks.title, "tramer_text": tram.get("text"), "tramer_records": tram.get("records"),
                   "rehin_text": reh.get("text"), "sorgu_tarihi": tram.get("date"), "diagram_codes": codes or None,
                   "diagram_unmapped": diag.get("unmapped") or None, "diagram_error": diag.get("error")}
    elif eks is not None:
        eks_ref = {"status": eks.status, "note": eks.note}

    history = v.get("history") or {}
    raw_ref = {
        "uuid": entry.get("uuid"),
        "detail_status": detail.status,
        "vehicle_status": _desc(v.get("vehicleStatus")),
        "fetched_at": detail.fetched_at,
        "price_excl_vat_tl": to_int(_get(v, "price", "sellingPriceExclVAT")),
        "reclaimable_vat": _get(v, "price", "reclaimableVAT"),
        "pricing_source": _get(v, "price", "pricingSource", "code"),
        "fuel_raw": fuel_raw,
        "fuel_note": ("ilanın yakıt alanı 'Basınçlı Doğalgaz'; paket adına göre hibrit sayıldı"
                      if "DOGALGAZ" in fold(fuel_raw) and fuel in ("hibrit", "hafif_hibrit") else None),
        "lpg_cue": lpg_cue,
        "gearbox_rule": gear_rule,
        "transmission_code": _get(transmission, "transmissionType", "code"),
        "drive": clean_str(transmission.get("gearbox")),
        "engine": _desc(engine.get("engineKey")) or clean_str(engine.get("description")),
        "displacement_cc": to_int(_get(engine, "displacement", "value")),
        "power_hp": to_int(_get(engine, "powerOutputHorsepower", "value")),
        "hybrid_flag": engine.get("hybrid"),
        "data_conflict": conflict,
        "version_raw": version_raw if version_raw != version else None,
        "car_type": _get(product, "carType", "code"),
        "car_type_desc": _get(product, "carType", "description"),
        "katashiki": _get(product, "katashiki", "fullKatashiki"),
        "registration": specs.get("Tescil (ay/yıl)") or clean_str(history.get("registrationDate")),
        "next_inspection": clean_str(v.get("nextInspectionDate")) or specs.get("Bir sonraki muayene tarihi"),
        "previous_usage": history.get("previousUsage"),
        "previous_owners": history.get("previousOwners"),
        "previous_accident": history.get("previousAccident"),
        "warranty_code": _get(v, "warranty", "code"),
        "distributor_warranty": specs.get("Distribütör garantisi"),
        "uc_program": _get(v, "ucProgram", "code"),
        "ownership": _desc(v.get("ownership")),
        "dealer_auth_no": specs.get("Yetki belge no"),
        "lien_sources": lien_sources or None,
        "ekspertiz_id": (parse_qs(urlsplit(report_url).query).get("AracId") or [None])[0] if report_url else None,
        "ekspertiz": eks_ref,
        "sales_arguments": v.get("salesArguments") or None,
        "external_attributes": v.get("externalVehicleAttributes") or None,
        "note": detail.note,
    }
    rec = {
        "source": SOURCE,
        "url": entry["url"],
        "lastmod": entry.get("lastmod"),
        "title": clean_str(ld.get("name")) or clean_str(engine.get("description")) or detail.meta.get("og:title"),
        "make": make,
        "model": model,
        "version": version,
        "model_year": year,
        "km": km,
        "price_tl": price,
        "gearbox_raw": label,
        "gearbox_type": gear_type,
        "fuel": fuel,
        "body": clean_body(product.get("bodyType")) or clean_body(ld.get("bodyType")),
        "color": clean_str(v.get("exteriorColour")) or clean_str(ld.get("color")),
        "city": city,
        "dealer": clean_str(dealer.get("name")) or clean_str(_get(ld, "offers", "seller", "name")) or fb.get("dealer"),
        "plate": plate,
        "damage_parts": damage_parts,
        "tramer_tl": tramer_tl,
        "damage_count": damage_count,
        "heavy_damage": heavy,
        "lien_flags": lien_flags,
        "report_pdf_url": report_url,
        "warranty": warranty,
        "raw_ref": {k: val for k, val in raw_ref.items() if val is not None},
    }
    assert tuple(rec) == RECORD_KEYS
    return rec


# =========================================================================== naive filters


def naive_filters(rec: dict[str, Any]) -> dict[str, Any]:
    ref = rec.get("raw_ref") or {}
    tier, reason = f1_tier(rec, car_type=ref.get("car_type"), car_type_desc=ref.get("car_type_desc"),
                           displacement=ref.get("displacement_cc"), power_hp=ref.get("power_hp"))
    price = rec.get("price_tl")
    f2 = price is not None and PRICE_MIN_TL <= price <= PRICE_MAX_TL
    gear = rec.get("gearbox_type")
    f3_strict = gear in AUTOMATIC_TYPES
    f3_lenient = f3_strict or (gear == "unknown" and "OTOMATIK" in fold(rec.get("gearbox_raw")))
    usage = fold(json.dumps(ref.get("previous_usage"), ensure_ascii=False)) if ref.get("previous_usage") else ""
    plate = rec.get("plate") or ""
    f4_reasons = []
    if rec.get("heavy_damage") is True:
        f4_reasons.append("ağır hasar")
    if rec.get("fuel") == "lpg":
        f4_reasons.append("LPG")
    if tok(usage, r"TAKSI", r"TICARI", r"KIRALIK", r"RENT A CAR"):
        f4_reasons.append("taksi/ticari geçmiş")
    if re.fullmatch(r"\d{2}MA\d+", plate):
        f4_reasons.append("MA plaka")
    return {"tier": tier, "tier_reason": reason, "f1": tier != "Asla", "f2": f2, "f3": f3_strict,
            "f3_lenient": f3_lenient, "f4": not f4_reasons, "f4_reasons": f4_reasons,
            "has_detail": ref.get("detail_status") == "ok",
            "on_sale": ref.get("detail_status") == "ok" and fold(ref.get("vehicle_status")) in ("SATISTA", "")}


# =========================================================================== orchestration


@dataclass
class Run:
    started: datetime
    stop_reason: str | None = None
    phases: list[str] = field(default_factory=list)


def _record_line(entry: dict[str, Any], detail: Detail) -> str:
    v = detail.vehicle or {}
    price = to_int(_get(v, "price", "sellingPriceInclVAT"))
    name = f"{_desc(_get(v, 'product', 'brand')) or ''} {_desc(_get(v, 'product', 'model')) or ''} {_get(v, 'product', 'modelYear') or ''}"
    return f"{detail.status:7s} {name.strip()[:34]:34s} {price if price is not None else '-':>9}"


def fetch_details(fetcher: Fetcher, queue: list[dict[str, Any]], details: dict[str, Detail], limit: int | None,
                  refetch_no_data: bool = False) -> None:
    done = 0
    for entry in queue:
        if entry["uuid"] in details:
            continue
        if limit is not None and done >= limit:
            break
        page = fetcher.get(entry["url"], kind="detail")
        if page is None:
            if fetcher.offline or fetcher.stopped:
                continue
            details[entry["uuid"]] = Detail(entry["url"], "error", note="istek başarısız")
            continue
        detail = parse_detail(page)
        partial = detail.status == "no_data" or (detail.status == "ok" and detail.vehicle is None)
        if partial and page.from_cache and refetch_no_data and not fetcher.offline:
            retry = fetcher.get(entry["url"], kind="detail_retry", bypass_cache=True)
            if retry is not None:
                page, detail = retry, parse_detail(retry)
                detail.note = ((detail.note + "; ") if detail.note else "") + "veri yoktu, bir kez yeniden istendi"
        detail.fetched_at = _fetched_at(fetcher, entry["url"])
        details[entry["uuid"]] = detail
        done += 1
        if not page.from_cache:
            log(f"[{fetcher.requests_logged()}/{fetcher.max_requests}] detay {_record_line(entry, detail)}")


def _fetched_at(fetcher: Fetcher, url: str) -> str | None:
    base = fetcher._cache_base(url)  # noqa: SLF001 - same module
    if base is not None and base.with_suffix(".meta.json").exists():
        return json.loads(base.with_suffix(".meta.json").read_text(encoding="utf-8")).get("fetched_at")
    return now_tr().isoformat()


def fetch_ekspertiz(fetcher: Fetcher, url: str) -> Eks:
    if urlsplit(url).netloc.lower() != EKSPERTIZ_HOST:
        return Eks(url, "error", note="beklenmeyen ekspertiz adresi, istenmedi")
    page = fetcher.get(url, kind="ekspertiz")
    if page is None:
        return Eks(url, "not_fetched", note="önbellekte yok / istek yapılmadı")
    if page.status != 200:
        return Eks(url, "error", note=f"HTTP {page.status}")
    parsed = parse_ekspertiz(page.text)
    eks = Eks(url, "ok", parsed["title"], parsed["tramer"], parsed["rehin"], parsed["diagram"],
              parsed["image_bytes"], parsed["image_ext"], page.text)
    if not parsed["sections"]:
        eks.status, eks.note = "error", "beklenen bölümler yok (Tramer/Rehin)"
    if not page.from_cache:
        codes = (parsed["diagram"] or {}).get("codes") or {}
        marks = "".join(c or "?" for c in codes.values())
        log(f"[{fetcher.requests_logged()}/{fetcher.max_requests}] ekspertiz {url.rsplit('=', 1)[-1]} "
            f"tramer={parsed['tramer'].get('tramer_tl')} panel={marks}")
    return eks


def _priority_key(rec: dict[str, Any], flt: dict[str, Any]) -> tuple[int, int]:
    order = {"P1": 0, "P2": 1, "Dikkat": 2, "Asla": 3}
    return order.get(flt["tier"], 4), abs((rec.get("price_tl") or 0) - 1_150_000)


def run_snapshot(args: argparse.Namespace) -> int:
    out: Path = args.out
    cache = args.cache_dir
    fetcher = Fetcher(max_requests=args.max_requests, interval_s=args.interval, cache_dir=cache, offline=args.offline)
    run = Run(started=now_tr())
    entries: list[dict[str, Any]] = []
    details: dict[str, Detail] = {}
    eks_by_uuid: dict[str, Eks] = {}
    pdf_candidates: list[str] = []
    try:
        log(f"başlıyor: cap={args.max_requests}, önceki kayıtlı istek={fetcher.requests_logged()}, offline={args.offline}")
        if not fetcher.allowed(SITEMAP_URL):
            raise SystemExit("robots.txt sitemap-cars.xml'i yasaklıyor")
        sitemap = fetcher.get(SITEMAP_URL, kind="sitemap")
        if sitemap is None or sitemap.status != 200:
            raise SystemExit(f"sitemap alınamadı: {sitemap.status if sitemap else 'yok'}")
        entries = parse_sitemap(sitemap.text)
        for e in entries:
            e["scope"] = slug_scope(e)
            e["priority"] = slug_priority(e)
        log(f"sitemap: {len(entries)} araç URL'si")
        queue = sorted((e for e in entries if e["priority"] <= 2),
                       key=lambda e: (e["priority"], -(e.get("slug_year") or 0), e["url"]))
        run.phases.append("A: otomatik binek detayları" + (" (+ verisiz sayfalara 1 tekrar)" if args.refetch_no_data else ""))
        fetch_details(fetcher, queue, details, args.detail_limit, refetch_no_data=args.refetch_no_data)

        # Records so far -> ekspertiz candidates (naive F1-F3 pass + price band first).
        def current() -> list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
            rows = []
            for e in entries:
                d = details.get(e["uuid"])
                if d is None or d.status != "ok":
                    continue
                rec = build_record(e, d, None)
                rows.append((e, rec, naive_filters(rec)))
            return rows

        rows = current()
        for e in entries:  # any document besides the inspection page (PDF fixtures wanted)
            d = details.get(e["uuid"])
            for doc in ((d.vehicle or {}).get("documents") or []) if d else []:
                url = clean_str(doc.get("url")) if isinstance(doc, dict) else None
                if url and (url.lower().endswith(".pdf") or (_get(doc, "label", "code") != "DAMAGE_HISTORY"
                                                            and EKSPERTIZ_HOST not in url)):
                    pdf_candidates.append(url)

        def eks_quota_left() -> bool:
            return args.ekspertiz_limit is None or len(eks_by_uuid) < args.ekspertiz_limit

        def take_eks(e: dict[str, Any], rec: dict[str, Any]) -> None:
            eks_by_uuid[e["uuid"]] = fetch_ekspertiz(fetcher, rec["report_pdf_url"])

        candidates = [(e, rec, f) for e, rec, f in rows
                      if f["f1"] and f["f2"] and f["f3_lenient"] and f["on_sale"] and rec["report_pdf_url"]]
        candidates.sort(key=lambda t: _priority_key(t[1], t[2]))
        run.phases.append(f"B: ekspertiz, fiyat bandı + F1-F3 adayları ({len(candidates)})")
        for e, rec, _ in candidates:
            if not eks_quota_left():
                break
            take_eks(e, rec)

        # C: other bodies/makes so the diagram reader sees more variants (layout drift check).
        run.phases.append(f"C: ekspertiz çeşitliliği (kasa/marka, en çok {args.diversity})")
        seen = {(rec["body"], rec["make"]) for e, rec, _ in candidates if e["uuid"] in eks_by_uuid}
        extra = [(e, rec, f) for e, rec, f in rows if e["uuid"] not in eks_by_uuid and rec["report_pdf_url"]
                 and f["on_sale"]]
        extra.sort(key=lambda t: (_priority_key(t[1], t[2])[0], abs((t[1]["price_tl"] or 0) - PRICE_MAX_TL)))
        n_div = 0
        for e, rec, _ in extra:
            if n_div >= args.diversity or not eks_quota_left():
                break
            key = (rec["body"], rec["make"])
            if key in seen:
                continue
            seen.add(key)
            take_eks(e, rec)
            n_div += 1

        # D: automatics just above the band (price cuts bring them in; also damage comps).
        run.phases.append(f"D: bandın hemen üstündeki otomatiklerin ekspertizi (<= {args.near_band_max} TL)")
        near = [(e, rec, f) for e, rec, f in rows if e["uuid"] not in eks_by_uuid and rec["report_pdf_url"]
                and f["f1"] and f["f3_lenient"] and f["on_sale"] and (rec["price_tl"] or 0) <= args.near_band_max]
        near.sort(key=lambda t: (_priority_key(t[1], t[2])[0], abs((t[1]["price_tl"] or 0) - PRICE_MAX_TL)))
        for e, rec, _ in near:
            if not eks_quota_left():
                break
            take_eks(e, rec)

        if args.fill_manual:
            run.phases.append("E: kalan bütçeyle manuel araç detayları")
            rest = sorted((e for e in entries if 3 <= e["priority"] <= 4),
                          key=lambda e: (e["priority"], -(e.get("slug_year") or 0), e["url"]))
            fetch_details(fetcher, rest, details, None)
    except BudgetExhausted:
        run.stop_reason = f"istek sınırı ({args.max_requests}) doldu"
    except BotChallenge as exc:
        run.stop_reason = str(exc)
    except KeyboardInterrupt:
        run.stop_reason = "kullanıcı durdurdu"
    finally:
        fetcher.close()

    # Offline re-runs must also see inspection pages fetched by later phases of earlier runs.
    if fetcher.cache_dir:
        for e in entries:
            d = details.get(e["uuid"])
            if d is None or d.status != "ok" or e["uuid"] in eks_by_uuid:
                continue
            url = ekspertiz_url_of(d)
            if url and fetcher._read_cache(url) is not None:  # noqa: SLF001
                eks_by_uuid[e["uuid"]] = fetch_ekspertiz(fetcher, url)

    # Placeholders for pages never requested (offline / robots / budget) are not data.
    eks_by_uuid = {k: v for k, v in eks_by_uuid.items() if v.status != "not_fetched"}
    if args.offline:
        run.phases.insert(0, "offline yeniden üretim (yalnız önbellek okundu)")
    if run.stop_reason is None and fetcher.requests_logged() >= args.max_requests:
        run.stop_reason = (f"istek sınırı ({args.max_requests}) doldu; kalan ekspertiz sayfaları ve manuel araç "
                           "detayları alınmadı")
    pdf_candidates = sorted(set(pdf_candidates))
    write_outputs(out, entries, details, eks_by_uuid, fetcher, run, args, pdf_candidates)
    log(f"bitti: bu çalışmada {fetcher.requests_run} istek, önbellek kaydında toplam {fetcher.requests_logged()}; "
        f"durma nedeni: {run.stop_reason or '-'}")
    return 0


# =========================================================================== outputs


def _counter(items: Iterable[Any]) -> dict[str, int]:
    return dict(sorted(Counter(str(x) for x in items).items(), key=lambda kv: (-kv[1], kv[0])))


def _price_stats(values: list[int]) -> dict[str, Any]:
    values = sorted(values)
    if not values:
        return {"n": 0}
    return {"n": len(values), "min": values[0], "median": int(statistics.median(values)), "max": values[-1]}


def select_representatives(rows: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]],
                           eks_by_uuid: dict[str, Eks]) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """Five cars that cover the interesting shapes (P1 hybrid, Renault EDC/X-Tronic, Egea, damage, edge)."""
    chosen: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    used: set[str] = set()

    def has_eks(e: dict[str, Any]) -> bool:
        return e["uuid"] in eks_by_uuid and eks_by_uuid[e["uuid"]].status == "ok"

    def worked(rec: dict[str, Any]) -> int:
        return sum(1 for p in rec.get("damage_parts") or [] if p["status"] != "orijinal")

    def damaged(rec: dict[str, Any]) -> bool:
        return bool(rec.get("tramer_tl")) or worked(rec) > 0

    def hood_bad(rec: dict[str, Any]) -> bool:
        return any(p["part"] == "kaput" and p["status"] != "orijinal" for p in rec.get("damage_parts") or [])

    def sort_key(label: str):
        if label == "hasarli_veya_tramerli":  # most informative damage sample first
            return lambda t: (not has_eks(t[0]), -(worked(t[1]) + (3 if t[1].get("tramer_tl") else 0) + (3 if hood_bad(t[1]) else 0)))
        return lambda t: (not has_eks(t[0]), not t[2]["f2"], hood_bad(t[1]), _priority_key(t[1], t[2]))

    picks = [
        ("p1_toyota_hybrid", lambda e, r, f: f["tier"] == "P1" and r["gearbox_type"] == "hybrid_ecvt" and has_eks(e)),
        ("p1_renault", lambda e, r, f: f["tier"] == "P1" and fold(r["make"]) == "RENAULT"),
        ("egea_otomatik", lambda e, r, f: fold(r["model"]) == "EGEA" and r["gearbox_type"] in AUTOMATIC_TYPES),
        ("hasarli_veya_tramerli", lambda e, r, f: has_eks(e) and damaged(r)),
        ("fabrika_lpg", lambda e, r, f: r["fuel"] == "lpg"),
        ("robotize_veya_belirsiz_vites", lambda e, r, f: r["gearbox_type"] in ("amt", "unknown", "manual")),
    ]
    for label, pred in picks:
        if len(chosen) >= 5:
            break
        pool = [t for t in rows if t[0]["uuid"] not in used and pred(*t)]
        pool.sort(key=sort_key(label))
        if pool:
            e, rec, _ = pool[0]
            used.add(e["uuid"])
            chosen.append((label, e, rec))
    for e, rec, f in sorted(rows, key=lambda t: (not has_eks(t[0]), _priority_key(t[1], t[2]))):
        if len(chosen) >= 5:
            break
        if e["uuid"] not in used:
            used.add(e["uuid"])
            chosen.append(("ek", e, rec))
    return chosen[:5]


def write_raw(out: Path, chosen: list[tuple[str, dict[str, Any], dict[str, Any]]], details: dict[str, Detail],
              eks_by_uuid: dict[str, Eks]) -> list[str]:
    raw_dir = out / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    for old in raw_dir.iterdir():
        if old.is_file():
            old.unlink()
    written = []
    for i, (label, e, rec) in enumerate(chosen, 1):
        d = details[e["uuid"]]
        year = rec.get("model_year") or e.get("slug_year")
        stem = f"{i:02d}_{label}_{e.get('slug_make')}-{e.get('slug_model')}-{year}_{e['uuid'][:8]}"
        specs = {k: v for k, v in d.specs.items() if k != "Motor numarası"}
        if "Şasi numarası" in specs:
            specs["Şasi numarası"] = {**specs["Şasi numarası"], "text": mask_vin(specs["Şasi numarası"].get("text"))}
        doc = {
            "_note": "toyota.com.tr arac-detay sayfasından ham veri (KVKK: telefon/e-posta/motor no silindi, VIN maskeli)",
            "label": label,
            "url": e["url"],
            "lastmod": e.get("lastmod"),
            "fetched_at": d.fetched_at,
            "canonical": d.canonical,
            "json_ld": scrub(d.json_ld),
            "state_vehicle_result": scrub(d.vehicle),
            "state_dealer": scrub(d.dealer),
            "visible_specs": scrub(specs),
        }
        path = raw_dir / f"{stem}.json"
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        written.append(path.name)
        eks = eks_by_uuid.get(e["uuid"])
        if eks and eks.status == "ok" and eks.html:
            html_doc = re.sub(r'(name="__(?:VIEWSTATE|EVENTVALIDATION)"[^>]*value=")[^"]*(")', r"\1\2", eks.html)
            (raw_dir / f"{stem}_ekspertiz.html").write_text(html_doc, encoding="utf-8")
            written.append(f"{stem}_ekspertiz.html")
            if eks.image_bytes:
                (raw_dir / f"{stem}_diagram.{eks.image_ext or 'bin'}").write_bytes(eks.image_bytes)
                written.append(f"{stem}_diagram.{eks.image_ext or 'bin'}")
    return written


def write_outputs(out: Path, entries: list[dict[str, Any]], details: dict[str, Detail], eks_by_uuid: dict[str, Eks],
                  fetcher: Fetcher, run: Run, args: argparse.Namespace, pdf_candidates: list[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rows: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    records = []
    for e in entries:
        d = details.get(e["uuid"])
        if d is None or d.status not in ("ok", "no_data"):
            continue
        rec = build_record(e, d, eks_by_uuid.get(e["uuid"]))
        records.append(rec)
        if d.status == "ok":
            rows.append((e, rec, naive_filters(rec)))
    records.sort(key=lambda r: (fold(r["make"]), fold(r["model"]), r["model_year"] or 0, r["price_tl"] or 0, r["url"]))
    with (out / "listings.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    with (out / "sitemap.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
        for e in entries:
            d = details.get(e["uuid"])
            eks = eks_by_uuid.get(e["uuid"])
            row = {k: e.get(k) for k in ("url", "lastmod", "uuid", "slug_make", "slug_model", "slug_year", "slug_body",
                                         "slug_gearbox", "slug_fuel", "scope", "priority")}
            row["detail"] = d.status if d else "alinmadi"
            row["ekspertiz"] = eks.status if eks else None
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    chosen = select_representatives(rows, eks_by_uuid) if rows else []
    raw_files = write_raw(out, chosen, details, eks_by_uuid) if chosen else []
    summary = build_summary(entries, details, eks_by_uuid, rows, fetcher, run, args, raw_files, pdf_candidates)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "notes.md").write_text(build_notes(summary, rows), encoding="utf-8", newline="\n")


def build_summary(entries, details, eks_by_uuid, rows, fetcher: Fetcher, run: Run, args, raw_files, pdf_candidates) -> dict[str, Any]:
    on_sale = [(e, r, f) for e, r, f in rows if f["on_sale"]]
    recs = [r for _, r, _ in on_sale]
    detail_status = Counter(d.status for d in details.values())
    eks_status = Counter(x.status for x in eks_by_uuid.values())
    unfetched = [e for e in entries if e["uuid"] not in details]
    automatic = [r for r in recs if r["gearbox_type"] in AUTOMATIC_TYPES]
    in_band = [r for r in recs if r["price_tl"] is not None and PRICE_MIN_TL <= r["price_tl"] <= PRICE_MAX_TL]
    f1 = [t for t in on_sale if t[2]["f1"]]
    f12 = [t for t in f1 if t[2]["f2"]]
    f123 = [t for t in f12 if t[2]["f3"]]
    f123l = [t for t in f12 if t[2]["f3_lenient"]]
    f1234 = [t for t in f123l if t[2]["f4"]]
    passing = []
    for e, r, f in sorted(f1234, key=lambda t: _priority_key(t[1], t[2])):
        parts = r.get("damage_parts")
        painted = [p["part"] for p in parts or [] if p["status"] in ("boyali", "lokal_boyali")]
        replaced = [p["part"] for p in parts or [] if p["status"] == "degisen"]
        unknown = [p["part"] for p in parts or [] if p["status"] == "belirtilmemis"]
        hood = next((p["status"] for p in parts or [] if p["part"] == "kaput"), None)
        roof = next((p["status"] for p in parts or [] if p["part"] == "tavan"), None)
        passing.append({
            "tier": f["tier"], "model": f"{r['make']} {r['model']}", "version": r["version"], "year": r["model_year"],
            "km": r["km"], "price_tl": r["price_tl"], "gearbox_type": r["gearbox_type"], "fuel": r["fuel"],
            "city": r["city"], "dealer": r["dealer"], "plate": r["plate"],
            "ekspertiz": "var" if parts is not None else "alinmadi",
            "kaput": hood, "tavan": roof, "boyali": painted, "degisen": replaced, "belirsiz": unknown,
            "tramer_tl": r["tramer_tl"], "lien_flags": r["lien_flags"], "warranty": r["warranty"],
            "f3_note": None if f["f3"] else r["raw_ref"].get("gearbox_rule"), "url": r["url"],
        })
    by_family_year: dict[str, list[int]] = defaultdict(list)
    km_by_family_year: dict[str, list[int]] = defaultdict(list)
    for r in automatic:
        if r["price_tl"]:
            disp = re.search(r"(?<![\d.,])(\d[.,]\d{1,2})(?![\d.,])", r.get("version") or "")
            cc = r["raw_ref"].get("displacement_cc")
            liters = disp.group(1).replace(",", ".") if disp else (f"{cc / 1000:.1f}" if cc else "?")
            key = f"{r['make']} {r['model']} {liters} {r['gearbox_type']} | {r['model_year']}"
            by_family_year[key].append(r["price_tl"])
            if r["km"] is not None:
                km_by_family_year[key].append(r["km"])
    comps = {k: {**_price_stats(v), "median_km": int(statistics.median(km_by_family_year[k])) if km_by_family_year[k] else None}
             for k, v in sorted(by_family_year.items())}
    diag_letters = Counter()
    diag_missing = 0
    unmapped = 0
    tramer_values = []
    record_counts: Counter[str] = Counter()
    claim_types: Counter[str] = Counter()
    hood_roof: Counter[str] = Counter()
    query_ages: list[int] = []
    snap = datetime.strptime(SNAPSHOT_DATE, "%Y-%m-%d").date()
    for x in eks_by_uuid.values():
        if x.status != "ok":
            continue
        codes = (x.diagram or {}).get("codes") or {}
        diag_letters.update(c or "yok" for c in codes.values())
        diag_missing += sum(1 for c in codes.values() if c is None)
        unmapped += 1 if (x.diagram or {}).get("unmapped") else 0
        hood_roof[f"kaput {MARKER_STATUS.get(codes.get('kaput') or '', 'belirtilmemis')}"] += 1
        hood_roof[f"tavan {MARKER_STATUS.get(codes.get('tavan') or '', 'belirtilmemis')}"] += 1
        if x.tramer.get("tramer_tl") is not None:
            tramer_values.append(x.tramer["tramer_tl"])
        if x.tramer.get("damage_count") is not None:
            record_counts[str(x.tramer["damage_count"])] += 1
        for row in x.tramer.get("records") or []:
            claim_types[row.get("type") or "(tür yok)"] += 1
        if x.tramer.get("date"):
            try:
                query_ages.append((snap - datetime.strptime(x.tramer["date"], "%d.%m.%Y").date()).days)
            except ValueError:
                pass
    lastmods = sorted(e["lastmod"] for e in entries if e.get("lastmod"))
    return {
        "generated_at": now_tr().isoformat(),
        "snapshot_date": SNAPSHOT_DATE,
        "source": SOURCE,
        "sitemap_url": SITEMAP_URL,
        "sitemap": {
            "url_count": len(entries),
            "lastmod_min": lastmods[0] if lastmods else None,
            "lastmod_max": lastmods[-1] if lastmods else None,
            "lastmod_by_month": _counter(lm[:7] for lm in lastmods),
            "by_scope": _counter(e["scope"] for e in entries),
            "by_make": _counter(e.get("slug_make") for e in entries),
            "by_make_model": _counter(f"{e.get('slug_make')} {e.get('slug_model')}" for e in entries),
            "by_year": dict(sorted(Counter(str(e.get("slug_year")) for e in entries).items())),
            "by_slug_gearbox": _counter(e.get("slug_gearbox") for e in entries),
            "by_slug_fuel": _counter(e.get("slug_fuel") for e in entries),
            "otomatik_label": sum(1 for e in entries if e.get("slug_gearbox") == "otomatik"),
        },
        "fetch": {
            "detail_status": dict(detail_status),
            "detail_not_fetched": len(unfetched),
            "detail_not_fetched_by_scope": _counter(e["scope"] for e in unfetched),
            "ekspertiz_status": dict(eks_status),
            "pdf_documents_found": pdf_candidates[:20],
            "pdf_documents_count": len(pdf_candidates),
        },
        "detail": {
            "records": len(rows),
            "records_without_vehicle_data": detail_status.get("no_data", 0),
            "on_sale": len(on_sale),
            "vehicle_status": _counter(r["raw_ref"].get("vehicle_status") for _, r, _ in rows),
            "by_make": _counter(r["make"] for r in recs),
            "by_make_model": _counter(f"{r['make']} {r['model']}" for r in recs),
            "by_make_model_year": _counter(f"{r['make']} {r['model']} {r['model_year']}" for r in recs),
            "by_gearbox_type": _counter(r["gearbox_type"] for r in recs),
            "by_gearbox_rule": _counter((r["raw_ref"].get("gearbox_rule") or "").split(":")[0] for r in recs),
            "unknown_gearbox_examples": sorted({f"{r['make']} {r['model']} {r['model_year']} | {r['version']} | {r['gearbox_raw']}"
                                                 for r in recs if r["gearbox_type"] == "unknown"})[:40],
            "by_fuel": _counter(r["fuel"] for r in recs),
            "fuel_raw": _counter(r["raw_ref"].get("fuel_raw") for r in recs),
            "by_body": _counter(r["body"] for r in recs),
            "by_car_type": _counter(f"{r['raw_ref'].get('car_type')}:{r['raw_ref'].get('car_type_desc')}" for r in recs),
            "by_city": _counter(r["city"] for r in recs),
            "by_warranty": _counter(r["warranty"] for r in recs),
            "by_tier": _counter(f["tier"] for _, _, f in on_sale),
            "plates_missing": sum(1 for r in recs if not r["plate"]),
            "data_conflicts": [f"{r['make']} {r['model']} {r['model_year']}: {r['raw_ref']['data_conflict']}"
                               for r in recs if r["raw_ref"].get("data_conflict")],
            "slug_year_ne_model_year": sum(1 for e, r, _ in on_sale if e.get("slug_year") != r["model_year"]),
            "slug_year_eq_registration_year": sum(
                1 for e, r, _ in on_sale if e.get("slug_year") != r["model_year"]
                and str(e.get("slug_year")) in str(r["raw_ref"].get("registration") or "")),
            "lien_listing": _counter((r["raw_ref"].get("lien_sources") or {}).get("ilan_haciz_rehin") for r in recs),
        },
        "price_band": {
            "min_tl": PRICE_MIN_TL, "max_tl": PRICE_MAX_TL,
            "in_band": len(in_band),
            "below": sum(1 for r in recs if r["price_tl"] is not None and r["price_tl"] < PRICE_MIN_TL),
            "above": sum(1 for r in recs if r["price_tl"] is not None and r["price_tl"] > PRICE_MAX_TL),
            "no_price": sum(1 for r in recs if r["price_tl"] is None),
            "in_band_automatic": sum(1 for r in in_band if r["gearbox_type"] in AUTOMATIC_TYPES),
            "in_band_at_or_under_1150000": sum(1 for r in in_band if r["price_tl"] <= BUDGET_AFTER_NEGOTIATION_TL),
            "all_prices": _price_stats([r["price_tl"] for r in recs if r["price_tl"]]),
        },
        "automatic": {
            "detail_automatic": len(automatic),
            "detail_unknown": sum(1 for r in recs if r["gearbox_type"] == "unknown"),
            "detail_amt": sum(1 for r in recs if r["gearbox_type"] == "amt"),
            "detail_manual": sum(1 for r in recs if r["gearbox_type"] == "manual"),
            "sitemap_otomatik_label": sum(1 for e in entries if e.get("slug_gearbox") == "otomatik"),
            "sitemap_manuel_label": sum(1 for e in entries if e.get("slug_gearbox") == "manuel"),
        },
        "naive_funnel": {
            "_note": "yalnız detay sayfası alınmış ve 'Satışta' olan araçlar; F3_lenient = sınıfı bilinmeyen 'Otomatik' de geçer",
            "base": len(on_sale),
            "F1": len(f1),
            "F1_F2": len(f12),
            "F1_F3_strict": len(f123),
            "F1_F3_lenient": len(f123l),
            "F1_F4": len(f1234),
            "F4_rejects": _counter(x for _, _, f in f123l for x in f["f4_reasons"]),
            "not_fetched_note": (
                "detayı alınmayanlar slug'a göre zaten F1 (Asla marka/ticari/elektrikli) ya da F3 (manuel) dışı"
                if not any(e["scope"] == "otomatik_binek" for e in unfetched)
                else "DİKKAT: detayı alınmamış otomatik binek araç var; huni eksik"),
            "not_fetched_by_scope": _counter(e["scope"] for e in unfetched),
        },
        "passing_f1_f4": passing,
        "comps_automatic_by_family_year": comps,
        "ekspertiz": {
            "fetched_ok": eks_status.get("ok", 0),
            "diagram_letters": dict(diag_letters),
            "diagram_positions_without_marker": diag_missing,
            "diagrams_with_unmapped_markers": unmapped,
            "tramer_zero": sum(1 for t in tramer_values if t == 0),
            "tramer_positive": sum(1 for t in tramer_values if t > 0),
            "tramer_unknown": eks_status.get("ok", 0) - len(tramer_values),
            "tramer_positive_tl": _price_stats([t for t in tramer_values if t > 0]),
            "tramer_record_counts": dict(sorted(record_counts.items(), key=lambda kv: int(kv[0]))),
            "tramer_claim_types": _counter(claim_types.elements()),
            "tramer_query_age_days": {"n": len(query_ages), "same_day": sum(1 for a in query_ages if a <= 0),
                                      "older_than_30": sum(1 for a in query_ages if a > 30),
                                      "max": max(query_ages) if query_ages else None},
            "hood_roof_status": dict(sorted(hood_roof.items())),
        },
        "run": {
            "started_at": run.started.isoformat(),
            "offline": bool(args.offline),
            "phases": run.phases,
            "stop_reason": run.stop_reason,
            "requests_this_run": fetcher.requests_run,
            "requests_logged_total": fetcher.requests_logged(),
            "request_log": fetcher.log_breakdown(),
            "max_requests": args.max_requests,
            "interval_s": max(MIN_INTERVAL_S, args.interval),
            "by_host": dict(fetcher.by_host),
            "by_kind": dict(fetcher.by_kind),
            "status_counts": {str(k): v for k, v in fetcher.status_counts.items()},
            "cache_hits": fetcher.cache_hits,
            "megabytes_down": round(fetcher.bytes_down / 1e6, 1),
            "errors": fetcher.errors[:50],
            "error_count": len(fetcher.errors),
            "detail_notes": sorted({d.note for d in details.values() if d.note})[:30],
            "raw_files": raw_files,
        },
    }


def _fmt_tl(value: Any) -> str:
    return f"{value:,}".replace(",", ".") if isinstance(value, int) else "-"


def build_notes(s: dict[str, Any], rows: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]) -> str:
    sm, fe, de, pb, au, fu, ek, rn = (s["sitemap"], s["fetch"], s["detail"], s["price_band"], s["automatic"],
                                      s["naive_funnel"], s["ekspertiz"], s["run"])
    lines = [
        f"# Toyota Xchange (2. el) piyasa fotoğrafı — {s['snapshot_date']}",
        "",
        "Kaynak: `https://www.toyota.com.tr/sitemap-cars.xml` → `/ikinci-el/arac-detay.<slug>-<uuid>` sayfaları →",
        "ekspertiz sayfası `https://ekspertiz.toyota.com.tr/ekspertiz.aspx?AracId=<n>`. Betik:",
        "`scripts/market/toyota_snapshot.py` (`--offline --cache-dir …` ile istek atmadan yeniden üretilir).",
        "",
        "## Özet",
        "",
        "| Ölçü | Sayı |",
        "|---|---|",
        f"| Sitemap'teki araç | {sm['url_count']} (otomatik etiketli {sm['otomatik_label']}) |",
        f"| Detayı alınan / satışta | {de['records']} / {de['on_sale']} |",
        f"| Detayı alınmayan (kapsam dışı) | {fe['detail_not_fetched']} — {', '.join(f'{k} {v}' for k, v in fe['detail_not_fetched_by_scope'].items()) or '-'} |",
        f"| Fiyat bandında (950 bin–1,3 M) | {pb['in_band']} (otomatik {pb['in_band_automatic']}, ≤1,15 M: {pb['in_band_at_or_under_1150000']}) |",
        f"| Gerçek otomatik (detay) | {au['detail_automatic']} · bilinmeyen {au['detail_unknown']} · AMT {au['detail_amt']} · manuel {au['detail_manual']} |",
        f"| Naif F1 / F1–F2 / F1–F3 / F1–F4 | {fu['F1']} / {fu['F1_F2']} / {fu['F1_F3_lenient']} / {fu['F1_F4']} |",
        f"| Ekspertiz sayfası okunan | {ek['fetched_ok']} (tramer 0: {ek['tramer_zero']}, tramer > 0: {ek['tramer_positive']}) |",
        f"| İstek (bu çalışma / önbellek kaydı toplamı, keşif dahil) | {rn['requests_this_run']} / {rn['requests_logged_total']} (sınır {rn['max_requests']}) |",
        f"| Durma nedeni | {rn['stop_reason'] or 'yok (plan tamamlandı)'} |",
        "",
    ]
    passing = s["passing_f1_f4"]
    if passing:
        worked = [p for p in passing if p["kaput"] in ("boyali", "lokal_boyali", "degisen")
                  or p["tavan"] not in (None, "orijinal")]
        clean = [p for p in passing if p["tier"] in ("P1", "P2") and p not in worked]
        lines += [f"## Naif F1–F4: {len(passing)} araç geçti", "",
                  f"- {len(worked)} tanesinde kaput/tavan işlemli → kurala göre kesin ALINMAZ.",
                  f"- {sum(1 for p in passing if p['ekspertiz'] != 'var')} tanesinin ekspertizi okunmadı (bütçe bitti ya da sayfada state yok).",
                  "- Tam liste: `summary.json` → `passing_f1_f4`. Direk/podye/şase/bagaj havuzu diyagramda yok → hepsi için sorulmalı.",
                  "",
                  f"### Öne çıkanlar: P1/P2, kaput ve tavan orijinal ya da bilinmiyor ({len(clean)})", "",
                  "| Öncelik | Araç | Yıl | Km | Fiyat | Şehir | Kaput / tavan | Boyalı / değişen | Tramer | Not |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for p in clean:
            hood_roof = f"{p['kaput'] or '?'} / {p['tavan'] or '?'}" if p["ekspertiz"] == "var" else "ekspertiz alınmadı"
            pr = f"{len(p['boyali'])} / {len(p['degisen'])}" if p["ekspertiz"] == "var" else "-"
            note = p["f3_note"] or ""
            lines.append(f"| {p['tier']} | {p['model']} {p['version'] or ''} | {p['year']} | {_fmt_tl(p['km'])} | "
                         f"{_fmt_tl(p['price_tl'])} | {p['city'] or '-'} | {hood_roof} | {pr} | {_fmt_tl(p['tramer_tl'])} | {note} |")
        lines.append("")
    lines += NOTES_STATIC.strip("\n").splitlines()
    rl = rn.get("request_log") or {}
    lines += ["", "## İstek sayımı ve bu çalışmanın sayıları", "",
              f"- Önbellek kaydındaki tüm istekler (keşif dahil): {rl.get('total', rn['requests_logged_total'])} — tür: "
              f"{json.dumps(rl.get('by_kind', {}), ensure_ascii=False)}; host: {json.dumps(rl.get('by_host', {}), ensure_ascii=False)}; "
              f"HTTP: {json.dumps(rl.get('by_status', {}))}; ikinci kez istenen URL: {rl.get('repeated_urls', 0)}; "
              f"betik öncesi elle keşif isteği: {rl.get('exploration', 0)}. Aynı hosta istekler arası ≥ {rn['interval_s']} sn.",
              f"- Bu çalışma: {rn['requests_this_run']} ağ isteği (host {json.dumps(rn['by_host'], ensure_ascii=False)}, tür "
              f"{json.dumps(rn['by_kind'], ensure_ascii=False)}, HTTP {json.dumps(rn['status_counts'])}); "
              f"önbellekten {rn['cache_hits']}; indirilen ~{rn['megabytes_down']} MB.",
              f"- Fazlar: {' → '.join(rn['phases'])}.",
              f"- Detay durumları: {json.dumps(fe['detail_status'], ensure_ascii=False)}; ekspertiz: "
              f"{json.dumps(fe['ekspertiz_status'], ensure_ascii=False)}.",
              f"- Slug yılı ≠ model yılı: {de['slug_year_ne_model_year']} araç ({de['slug_year_eq_registration_year']} "
              f"tanesinde slug yılı = tescil yılı). Tramer sorgu tarihi 30 günden eski: "
              f"{ek['tramer_query_age_days']['older_than_30']}/{ek['tramer_query_age_days']['n']} (en eski "
              f"{ek['tramer_query_age_days']['max']} gün).",
              f"- Vites kuralı dağılımı: {json.dumps(de['by_gearbox_rule'], ensure_ascii=False)}.",
              f"- Diyagram harfleri: {json.dumps(ek['diagram_letters'], ensure_ascii=False)}; işaretsiz konum "
              f"{ek['diagram_positions_without_marker']}; bilinmeyen yerde işaret olan diyagram {ek['diagrams_with_unmapped_markers']}.",
              f"- PDF belge bağlantısı: {fe['pdf_documents_count']} (Toyota ekspertizi HTML; `pdfs/` bu yüzden boş/yok).",
              f"- Hatalar ({rn['error_count']}): " + ("; ".join(rn["errors"][:10]) if rn["errors"] else "yok") + ".",
              f"- Detay notları: " + ("; ".join(rn["detail_notes"][:10]) if rn["detail_notes"] else "yok") + ".",
              f"- raw/: {', '.join(rn['raw_files']) if rn['raw_files'] else '-'}.",
              ""]
    return "\n".join(lines)


NOTES_STATIC = """
## Bulunan alanlar (detay sayfası)

| Alan | Nereden | Not |
|---|---|---|
| fiyat | state `vehicle.result.price.sellingPriceInclVAT` (= JSON-LD `offers.price`) | KDV dahil nakit fiyat; `sellingPriceExclVAT` ve `reclaimableVAT` raw_ref'te. Görünür HTML'de fiyat "Yükleniyor" (JS ile gelir) |
| km | `mileage.value` (= JSON-LD `mileageFromOdometer`, `KMT`) | |
| marka / model / paket | `product.brand/model.description`, `product.versionName` | paket adı vites tokenını çoğu zaman içerir (E-CVT, EDC, DCT, X-Tronic, Multidrive S) |
| vites etiketi | `product.transmission.transmissionType` (`AT`=Otomatik, `MT`=Manuel) | Toyota sisteminde "Yarı Otomatik" yok; DCT'ler de "Otomatik" |
| yakıt | `engine.displayFuelType` ("Benzin", "Dizel", "Hibrit Benzin" …), `engine.hybrid`, `engine.marketingFuelType` | |
| plaka | `licensePlate` (+ görünür "Plaka") | boşluksuz büyük harf yazıldı |
| şehir / bayi | `dealer.dealer.address.city`, `dealer.dealer.name` | bayi telefon/e-posta yazılmadı |
| garanti | `warranty.description` (Driveline 6 / 12, Select 12 …) + görünür "Distribütör garantisi" | |
| haciz/rehin | `isPledgedSale` + görünür "Haciz-rehin durum" (Evet/Hayır) | ekspertiz sayfasındaki cümleyle birleştirildi |
| ekspertiz | `documents[label.code=DAMAGE_HISTORY].url` | PDF değil, HTML sayfa |
| diğer | tescil (ay/yıl), sonraki muayene, yetki belge no, motor (`engineKey`), cc, HP, katashiki | raw_ref'te |

Ekspertiz sayfası (`ekspertiz.aspx?AracId=n`; robots.txt yok → 404 → serbest): başlık, **Boya/Kaporta Durumu**
(gömülü JPEG diyagram), **Tramer Durumu**, **Rehin Durumu**. `__VIEWSTATE` şifreli, veri taşımıyor.

- Tramer bloğu: ilk satır bayinin **sorgu tarihi**, sonra her hasar bir satır: `10.07.2026  ERP-Çarpma  36.500,00`
  (tür boş olabilir, tutar "TL"siz, Türkçe ondalık). Kayıt yoksa: "Bu aracın TRAMER kayıtlarına geçmiş bir hasarı
  bulunmamaktadır."
- Rehin bloğu: sorgu tarihi + "Bu araç üzerinde haciz/rehin bulunmamaktadır." (okunan 80 sayfanın hepsi bu).

## Çıkarılan kod eşlemeleri

- **Diyagram harfleri** (lejant sprite'ı `/Assets/Inspectionparts/inspection_status_k.png` + `site.css`):
  `O` yeşil halka = orijinal, `B` turuncu = boyalı, `Y` yarı turuncu = lokal boya (`status-lb`), `D` kırmızı =
  değişmiş, `P` mavi = lejantta yok → `belirtilmemis` (80 diyagramda hiç çıkmadı; anlamı teyit edilmeli).
- **Diyagram düzeni** (580×475, açılmış araç): üst şerit = **sağ** yan (180° döndürülmüş), orta = üstten görünüş
  (ön solda), alt şerit = **sol** yan. 15 panel: ön/arka tampon, kaput, tavan, bagaj kapağı, 4 çamurluk, 4 kapı,
  2 marşpiyel. Okuma: halka tespiti + renk oranı; 2 diyagram gözle doğrulandı (15/15). 80 diyagramın hepsinde aynı
  şablon (bilinmeyen yerde işaret yok).
- **Diyagramda olmayanlar**: A/B/C direk, podye, şase, bagaj havuzu, ön panel. Kullanıcının kesin kuralları için
  bu ekspertiz yetmez → ARA sorusu gerekir.
- **Vites sınıfı**: önce paket/motor metnindeki token (AMT → DCT → CVT → tork konvertör); Toyota/Lexus hibrit →
  `hybrid_ecvt` (Lexus 500h → 6AT); token yoksa model-motor-yıl tablosu (`_VARIANT_RULES`, ör. Egea Multijet → DCT,
  Clio 5 1.0 TCe → X-Tronic, Hyundai/Kia 1.4 MPI → AT, Tucson 1.6 GDI → 6AT, Vitara 1.4 Boosterjet → 6AT, Koleos
  1.3 TCe → EDC); o da yoksa `unknown`. Nissan e-POWER ve Renault E-Tech → `unknown` (otomatik ama sınıf dışı).
- **Yakıt**: `Hibrit Benzin` → `hibrit`; LPG tokenları (LPG, otogaz, ECO-G, Bi-Fuel, BRC …) ve Honda "Eco" paketi
  (fabrika LPG) → `lpg`; "Basınçlı Doğalgaz" → paket adı hibrit diyorsa `hibrit`/`hafif_hibrit`, yoksa `cng`.
- **Tramer**: satırlar toplanır → `tramer_tl`; satır sayısı (0,00 TL satırlar dahil) → `damage_count`; satırlar
  `raw_ref.ekspertiz.tramer_records`'ta. Kayıt yoksa `tramer_tl=0`, `damage_count=0`, `heavy_damage=false` (hiç SBM
  kaydı yoksa ağır hasar kaydı da olamaz). Kayıt varsa ve "ağır hasar/pert/çekme" geçmiyorsa `heavy_damage=null`.
- **Haciz/rehin**: ilan alanı "Hayır" ve/veya ekspertiz cümlesi olumsuz → `lien_flags=[]`; bilgi yoksa `null`.
- **Naif F1**: plan listesi (P1/P2/Dikkat/Asla). Asla = marka listesi (+ Jaecoo/Omoda = Chery), elektrikli, hafif
  ticari (`carType=CV` / model listesi), AMT, PSA 1.6 THP / 1.2 PureTech, Ford PowerShift / 1.0 EcoBoost, VW 1.4 TSI
  160, Clio 4 / Fluence EDC. Toyota 1.8 Hybrid "her kasa": Corolla, Corolla Cross, C-HR, Auris, Prius.
  "Yaris otomatik/hibrit" (P2) yorumu Yaris Cross'u da kapsıyor. Yıl aralığı dışındaki P1/P2 varyantları Dikkat.
  Naif F4 = ağır hasar, LPG, taksi/ticari geçmiş, MA plaka (vekalet/ÖTV muafiyeti bu kaynakta görünmüyor).

## Tuhaflıklar

- Sitemap 679 URL (lastmod 2025-10 … 2026-11); detay sayfası ~780 KB, asıl veri gizli `<div id="tor-…-data">`
  içinde HTML-escape'li JSON. Görünür fiyat "Yükleniyor" (JS); sunucu verisi yeterli, headless gerekmiyor.
- **Bazı sayfalar eksik geliyor**: 15 sayfada (≈%4) yalnız JSON-LD var (plaka, garanti, ekspertiz linki, durum
  yok); 1 sayfada hiç araç verisi yok (yalnız og:description'dan model/şehir/bayi). Verisiz gelen 3 sayfa bir kez
  yeniden istenince tam geldi → geçici sunucu hatası; üretimde bir kez tekrar denemek yeterli.
- Model adında marka tekrar ediyor ("Toyota C-HR"); bazı paket adları "2026 Toyota C-HR … (5 K)" biçiminde
  ("5 K" = kapı sayısı) → temizlendi, ham hali `raw_ref.version_raw`'da.
- `carType`: `PC` (binek), `SUV`, `CV` (hafif ticari). SUV kasası bazen "4x2"/"AWD" yazıyor.
- **Motor bloğu yanlış olabiliyor**: 2 Corolla 2023'te paket "1.5 Multidrive S" ve katashiki `MZEA11L` (1.5 benzin)
  iken motor bloğu "1.8 L Hybrid"; bir Lexus RX 500h'de `hybrid=false`. Toyota/Lexus için en güvenilir sinyal
  **katashiki** öneki (ZWE/ZYX/ZVG/MXPH/MXPJ/NHP/TALH/UVF = hibrit; MZEA/ZRE/NGX/MXPB/NSP/NDE/AGL = değil);
  çelişki `raw_ref.data_conflict`'te. "Corolla" + paket "Cross 1.8 …" = Corolla Cross olarak düzeltildi.
- 6 hibrit/hafif hibritte yakıt alanı "Basınçlı Doğalgaz" (Lexus 300h/500h, Qashqai e-POWER, Suzuki SHVS) → veri
  hatası; paket adına göre düzeltildi (`raw_ref.fuel_note`).
- Honda Civic "Eco" (4 araç) fabrika LPG'li → F4; hepsi 1,3 M üstünde.
- Tramer **sorgu tarihi eski olabilir** (bayi aylar önce sorgulamış) → güncel SBM/TRAMER sorgusu şart. Bir satırda
  hasar tarihi sorgu tarihinden sonra (veri tuhaflığı).
- Aynı bayide aynı model/yıl toplu stok var (ör. Adana'da 6× Egea 2024 1.6 Multijet DCT, 1,185–1,21 M) → değerlemede
  tek emsal sayılmalı (spec 6.5).
- Bayi şehri kısaltmalı gelebiliyor ("K.MARAŞ") → "Kahramanmaraş".
- URL slug'ındaki yıl çoğu zaman **ilk tescil yılı**, model yılı değil (ör. MY2024, tescil 01-2025 → slug "2025");
  model yılı için state `product.modelYear` kullanıldı, tescil `raw_ref.registration`'da (spec 5.6: model_year ≠
  first_reg_year). Slug'da model adı da sayı olabilir (Peugeot 2008/3008): yıl = vites kelimesinden önceki son yıl.
- Fiyatlar KDV dahil; çoğu bayi stoku (`reclaimableVAT=true`, `ownership=Retailer owned`).
- JSON-LD VIN'i sonu sıfırlı (kısaltılmış) tam uzunluk; state'te maskeli. raw/ dosyalarında VIN maskelendi; motor
  no, telefon, e-posta silindi. Plakalar bayi stoku olduğu için tutuldu (tekilleştirme anahtarı).
- `pdfs/` yok: Toyota ekspertizi PDF değil; gömülü JPEG diyagramlı HTML. EXTRACT testleri için raw/ altındaki
  `*_ekspertiz.html` + `*_diagram.jpg` kullanılabilir.
"""


# =========================================================================== CLI


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Toyota Xchange (toyota.com.tr/ikinci-el) piyasa fotoğrafı")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="çıktı klasörü (varsayılan: %(default)s)")
    p.add_argument("--cache-dir", type=Path, default=None, help="yanıt önbelleği (depo DIŞINDA olmalı)")
    p.add_argument("--offline", action="store_true", help="yalnız önbellekten çalış, hiç istek atma")
    p.add_argument("--max-requests", type=int, default=DEFAULT_MAX_REQUESTS,
                   help="önbellek kaydındaki tüm istekler dahil üst sınır (varsayılan: %(default)s)")
    p.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S, help="aynı hosta istekler arası saniye (>=1.5)")
    p.add_argument("--detail-limit", type=int, default=None, help="A fazında en çok kaç detay sayfası")
    p.add_argument("--ekspertiz-limit", type=int, default=None, help="toplam en çok kaç ekspertiz sayfası (B+C+D)")
    p.add_argument("--diversity", type=int, default=12, help="C fazında çeşitlilik için ek ekspertiz sayısı")
    p.add_argument("--near-band-max", type=int, default=1_500_000,
                   help="D fazı: bu fiyata kadar otomatiklerin ekspertizi (varsayılan: %(default)s)")
    p.add_argument("--no-fill-manual", dest="fill_manual", action="store_false",
                   help="E fazında manuel araç detaylarını alma")
    p.add_argument("--refetch-no-data", action="store_true",
                   help="önbellekte araç verisi olmayan detay sayfalarını bir kez yeniden iste")
    args = p.parse_args(argv)
    if args.interval < MIN_INTERVAL_S:
        p.error(f"--interval en az {MIN_INTERVAL_S} sn olmalı")
    if args.cache_dir is not None:
        repo = Path(__file__).resolve().parents[2]
        try:
            args.cache_dir.resolve().relative_to(repo)
        except ValueError:
            pass
        else:
            p.error("--cache-dir depo içinde olamaz (ham sayfa kopyası tutulmaz)")
    return args


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    return run_snapshot(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
