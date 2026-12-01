"""Renew Türkiye market snapshot (task M1; one-off research script, not part of the app).

Collects the public used-car stock of https://renewturkiye.com (Renault's used-car platform),
parses the embedded ``window.__remixContext`` JSON and writes into ``--out``:

    listings.jsonl          one normalized record per car (keys: RECORD_KEYS)
    sitemap_entries.jsonl   the /ilan/ URLs the sitemap lists (only a handful, see notes.md)
    summary.json            counts (make/model/year, price band, automatic, naive F1-F4, candidates)
    run_log.json            pages, request counts, list-vs-detail diffs, PDF choice/redaction report
    raw/                    scrubbed raw JSON (list row + detail object) of 5 representative cars
    pdfs/                   up to 3 ekspertiz PDFs (personal data redacted) as EXTRACT fixtures
(notes.md next to them is the hand-written analysis of the 2026-11-29 run; it is not generated.)

Discovery: robots.txt -> sitemap.xml (it lists only ~4 /ilan/ URLs and ~3,650 filter pages, all
with today's lastmod) -> the list pages ``/otomobil?sort=priceasc&page=N`` (21 cars each, full
car JSON incl. eksper codes) -> detail pages ``/ilan/<slug>-<id>`` of the in-scope cars in the
price band (detail object + 24 related cars).

Rules (docs/spec.md §1, §4.3): every request goes through ``kelepir.net.http.make_client``
(sahibinden/arabam denylist), >= 1.5 s between requests to one host (default 2.5 s), robots.txt
is respected, a hard request cap applies and the run stops at the first sign of a bot challenge.
KVKK: staff GSM, phone numbers, engine numbers and person names are dropped before anything is
written; PDFs are redacted (phones, TC numbers, e-mails, names next to person labels, VIN,
engine number).

Usage (PowerShell, repo root):
    .\\.venv\\Scripts\\python.exe scripts\\market\\renew_snapshot.py --cache-dir <scratch>\\cache
    .\\.venv\\Scripts\\python.exe scripts\\market\\renew_snapshot.py --cache-dir <scratch>\\cache --offline
``--cache-dir`` keeps response bodies (outside the repo; they contain staff phone numbers, delete
them afterwards) so re-runs cost no requests; the cap counts every network request ever logged in
that cache directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
import time
import unicodedata
import urllib.robotparser
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from kelepir.net.http import ForbiddenDomainError, check_url, make_client

BASE_URL = "https://renewturkiye.com"
SOURCE = "renew"
SNAPSHOT_DATE = "2026-11-29"
DEFAULT_OUT = Path("samples/market") / SNAPSHOT_DATE / "renew"
MIN_INTERVAL_S = 1.5  # task rule: never faster than this per host
DEFAULT_INTERVAL_S = 2.5  # another agent probed the same host in parallel; stay well above the floor
DEFAULT_MAX_REQUESTS = 450
LIST_SORT = "priceasc"  # explicit sort: research saw unstable paging without one (verify_arabam_and_others.json)
LIST_SORT_FALLBACK = "newarrivals"
TR_TZ = timezone(timedelta(hours=3))  # Europe/Istanbul, no DST since 2016

# User's buying rules (docs/spec.md §0).
PRICE_MIN_TL = 950_000
PRICE_MAX_TL = 1_300_000
BUDGET_AFTER_NEGOTIATION_TL = 1_150_000
CORPORATE_MAX_DISCOUNT = 0.02  # spec §4.3/§6.5: corporate_fixed negotiation prior 0-2 %
REACHABLE_ASK_TL = int(BUDGET_AFTER_NEGOTIATION_TL / (1 - CORPORATE_MAX_DISCOUNT))  # 1,173,469

RECORD_KEYS = (
    "source", "url", "lastmod", "title", "make", "model", "version", "model_year", "km", "price_tl",
    "gearbox_raw", "gearbox_type", "fuel", "body", "color", "city", "dealer", "plate", "damage_parts",
    "tramer_tl", "damage_count", "heavy_damage", "lien_flags", "report_pdf_url", "warranty", "raw_ref",
)
AUTOMATIC_TYPES = frozenset({"torque_converter", "cvt", "dct", "hybrid_ecvt"})
PAINT_OR_REPLACED = frozenset({"boyali", "lokal_boyali", "degisen"})

# KVKK: keys dropped (recursively) from every stored JSON (matched on the folded key name).
_PERSONAL_KEY_RE = re.compile(r"(gsm|telefon|phone|mobile|email|eposta|e_posta|adsoyad|motorno|tckn|tcno|"
                              r"kimlik|personel|musteri|customer|satici)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?90[\s-]?)?\(?0?[2-5]\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)")


# =========================================================================== text helpers

_TR_FOLD = str.maketrans("ıİşŞğĞçÇöÖüÜâÂîÎûÛ", "iissggccoouuaaiiuu")


def fold(text: Any) -> str:
    """Lower-case ASCII folding for matching only. Renew writes 'İ' decomposed ('I' + U+0307) while
    config/cities.yaml uses U+0130, so combining marks are stripped after NFKD."""
    value = unicodedata.normalize("NFKD", str(text or "").translate(_TR_FOLD))
    return "".join(ch for ch in value if not unicodedata.combining(ch)).lower()


def tokens_re(words: Iterable[str]) -> re.Pattern[str]:
    """Phrase regex on token boundaries (letters/digits never glue to a match)."""
    # re.escape leaves spaces alone since Python 3.7; a space in a phrase matches space/'-'/'_' runs
    alternatives = sorted({re.escape(w).replace("\\ ", " ").replace(" ", r"[\s\-_]*") for w in words},
                          key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(alternatives) + r")(?![a-z0-9])")


def to_int(value: Any) -> int | None:
    """Counts/km: '122282' / 122282 / '4' -> int; junk -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"\d+\.\d+", text):
        return int(float(text))
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def to_money(value: Any) -> int | None:
    """TL amounts: 1310000 / '52522.67' (decimal point!) / '1.059.000' / '52.522,67' -> int TL."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    text = str(value).replace("₺", "").replace("TL", "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d{1,2})?", text):
        return int(round(float(text)))
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d{1,2})?", text):
        return int(round(float(text.replace(".", "").replace(",", "."))))
    if re.fullmatch(r"\d+(,\d{1,2})?", text):
        return int(round(float(text.replace(",", "."))))
    return None


def to_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = fold(value).strip()
    if text in ("true", "1", "evet", "var"):
        return True
    if text in ("false", "0", "hayir", "yok"):
        return False
    return None


def clean_str(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text or text.lower() in ("null", "undefined", "none", "-"):
        return None
    return text


def normalize_plate(value: Any) -> str | None:
    text = re.sub(r"[^0-9A-Za-zÇĞİÖŞÜçğıöşü]", "", str(value or "")).upper()
    text = text.translate(str.maketrans("ÇĞİÖŞÜ", "CGIOSU"))
    return text or None


def scrub(obj: Any) -> Any:
    """Drop personal keys (staff GSM, phones, engine no., names) recursively; mask phone-like strings."""
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if not _PERSONAL_KEY_RE.search(fold(k))}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    if isinstance(obj, str) and not obj.startswith("http") and _PHONE_RE.search(obj):
        return _PHONE_RE.sub("[tel]", obj)
    return obj


def trim_photos(obj: dict[str, Any], keep: int = 2) -> dict[str, Any]:
    """Shorten photo arrays in stored raw samples (they are ~80 % of the bytes)."""
    out = dict(obj)
    for key in ("photos", "photosv2"):
        if isinstance(out.get(key), list) and len(out[key]) > keep:
            out[key] = out[key][:keep] + [f"... {len(obj[key]) - keep} more trimmed"]
    return out


def now_tr() -> datetime:
    return datetime.now(TR_TZ)


def sane_min_price(price: int | None, min_price: int | None) -> int | None:
    """``satisfiyatimin`` only when plausible (80-100 % of the asking price); typos exist (295000 vs 2950000)."""
    if not price or not min_price:
        return None
    return min_price if 0.8 * price <= min_price <= price else None


# =========================================================================== fetching


class StopRun(RuntimeError):
    """Abort all further network activity (bot challenge, blocked, budget)."""


class BotChallengeError(StopRun):
    pass


class BudgetExhaustedError(StopRun):
    pass


class RobotsDisallowedError(RuntimeError):
    pass


class OfflineMissError(RuntimeError):
    pass


@dataclass
class Fetched:
    url: str
    status: int
    content_type: str
    body: bytes
    from_cache: bool

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


_CHALLENGE_MARKERS = ("cf-chl", "challenge-platform", "cf_chl_opt", "just a moment", "attention required",
                      "px-captcha", "_incapsula_resource", "datadome", "verify you are human",
                      "access denied", "request unsuccessful", "robot olmadiginizi")


def looks_like_challenge(status: int, content_type: str, body: bytes, *, expect: str | None) -> bool:
    """401/403/429, or an HTML answer without the expected marker but with a challenge marker."""
    if status in (401, 403, 429):
        return True
    if "html" not in content_type:
        return False
    head = fold(body[:300_000].decode("utf-8", errors="replace"))
    if expect and expect.lower() in head:
        return False
    return any(marker in head for marker in _CHALLENGE_MARKERS)


class Fetcher:
    """Guarded GET: denylist, robots.txt, hard request cap, crawl delay, optional disk cache."""

    def __init__(self, client: httpx.Client | None, *, cache_dir: Path | None, max_requests: int,
                 offline: bool, interval_s: float) -> None:
        self.client = client
        self.cache_dir = cache_dir
        self.max_requests = max_requests
        self.offline = offline
        self.interval_s = interval_s
        self.robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.robots_text: dict[str, str] = {}
        self.index: dict[str, dict[str, Any]] = {}
        self.prior_requests = 0
        self.prior_by_kind: Counter[str] = Counter()
        self.network_requests = 0
        self.cache_hits = 0
        self.by_kind: Counter[str] = Counter()
        self.status_counts: Counter[int] = Counter()
        self.errors: list[str] = []
        self.bytes_downloaded = 0
        self._last_at: dict[str, float] = {}
        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)
            for line in self._read_lines(cache_dir / "index.jsonl"):
                self.index[line["url"]] = line
            for line in self._read_lines(cache_dir / "requests.jsonl"):
                self.prior_requests += 1
                self.prior_by_kind[line.get("kind", "?")] += 1
                self.status_counts[int(line.get("status", 0))] += 1
                self.bytes_downloaded += int(line.get("bytes", 0))

    @staticmethod
    def _read_lines(path: Path) -> Iterator[dict[str, Any]]:
        if not path.exists():
            return
        for raw in path.read_text(encoding="utf-8").splitlines():
            if raw.strip():
                yield json.loads(raw)

    @property
    def total_requests(self) -> int:
        return self.prior_requests + self.network_requests

    @property
    def remaining(self) -> int:
        return max(0, self.max_requests - self.total_requests)

    @staticmethod
    def key(url: str) -> str:
        return hashlib.sha1(url.encode("utf-8")).hexdigest()[:24]

    def is_cached(self, url: str) -> bool:
        return url in self.index

    def _append(self, name: str, row: Mapping[str, Any]) -> None:
        if self.cache_dir is None:
            return
        with (self.cache_dir / name).open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _from_cache(self, url: str) -> Fetched | None:
        meta = self.index.get(url)
        if meta is None or self.cache_dir is None:
            return None
        path = self.cache_dir / meta["file"]
        if not path.exists():
            return None
        self.cache_hits += 1
        return Fetched(meta.get("final_url") or url, int(meta["status"]), meta.get("content_type", ""),
                       path.read_bytes(), True)

    # ------------------------------------------------------------------ robots.txt

    def load_robots(self, any_url: str) -> urllib.robotparser.RobotFileParser | None:
        """Fetch/parse ``robots.txt`` once per host (404 = allow all, 401/403 = deny all)."""
        parts = urlsplit(any_url)
        host = parts.hostname or ""
        if host in self.robots:
            return self.robots[host]
        url = f"{parts.scheme}://{host}/robots.txt"
        parser = urllib.robotparser.RobotFileParser(url)
        try:
            res = self.get(url, kind="robots", check_robots=False)
        except (OfflineMissError, httpx.HTTPError) as exc:
            self.errors.append(f"robots.txt alınamadı ({host}): {type(exc).__name__}")
            self.robots[host] = None
            return None
        if res.status in (401, 403):
            parser.disallow_all = True
        elif res.status >= 400:
            parser.allow_all = True
        else:
            self.robots_text[host] = res.text
            parser.parse(res.text.splitlines())
        self.robots[host] = parser
        return parser

    def allowed(self, url: str) -> bool:
        host = urlsplit(url).hostname or ""
        parser = self.robots.get(host)
        if parser is None:
            return False  # robots.txt could not be read: be conservative
        return parser.can_fetch(self._ua(), url)

    def _ua(self) -> str:
        if self.client is not None:
            return str(self.client.headers.get("User-Agent", "*"))
        return "KelepirRadar/1.0"

    def crawl_delay(self, host: str) -> float:
        parser = self.robots.get(host)
        if parser is None:
            return 0.0
        try:
            return float(parser.crawl_delay(self._ua()) or 0.0)
        except Exception:  # noqa: BLE001 - malformed robots.txt
            return 0.0

    # ------------------------------------------------------------------ GET

    def get(self, url: str, *, kind: str, check_robots: bool = True, expect: str | None = None) -> Fetched:
        check_url(url)  # raises ForbiddenDomainError for sahibinden/arabam (nothing is sent)
        cached = self._from_cache(url)
        if cached is not None:
            return cached
        if self.offline or self.client is None:
            raise OfflineMissError(url)
        host = urlsplit(url).hostname or ""
        if check_robots:
            if host not in self.robots:
                self.load_robots(url)
            if not self.allowed(url):
                raise RobotsDisallowedError(url)
        if self.total_requests >= self.max_requests:
            raise BudgetExhaustedError(f"istek sınırı doldu ({self.max_requests})")
        delay = self.crawl_delay(host)
        last = self._last_at.get(host)
        if delay > self.interval_s and last is not None:  # make_client already enforces interval_s
            wait = last + delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        started = time.monotonic()
        try:
            response = self.client.get(url)
        finally:
            self._last_at[host] = time.monotonic()
            self.network_requests += 1
            self.by_kind[kind] += 1
        body = response.content
        self.bytes_downloaded += len(body)
        ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
        self.status_counts[response.status_code] += 1
        self._append("requests.jsonl", {"ts": now_tr().isoformat(timespec="seconds"), "url": url, "kind": kind,
                                        "status": response.status_code, "bytes": len(body),
                                        "ms": int((time.monotonic() - started) * 1000)})
        if looks_like_challenge(response.status_code, ctype, body, expect=expect):
            raise BotChallengeError(f"bot engeli / erişim reddi şüphesi: HTTP {response.status_code} {url}")
        if response.status_code == 503:
            raise StopRun(f"sunucu meşgul (HTTP 503), tarama durduruldu: {url}")
        result = Fetched(str(response.url), response.status_code, ctype, body, False)
        if self.cache_dir is not None and response.status_code in (200, 404, 410):
            name = f"{self.key(url)}.body"
            (self.cache_dir / name).write_bytes(body)
            meta = {"url": url, "file": name, "status": response.status_code, "content_type": ctype,
                    "final_url": str(response.url), "fetched_at": now_tr().isoformat(timespec="seconds"),
                    "bytes": len(body)}
            self.index[url] = meta
            self._append("index.jsonl", meta)
        return result


# =========================================================================== sitemap / pages

_URL_BLOCK_RE = re.compile(r"<(url|sitemap)\b[^>]*>(.*?)</\1\s*>", re.S | re.I)


def parse_sitemap(xml_text: str) -> tuple[list[tuple[str, str | None]], list[str]]:
    """Tolerant regex sitemap parser -> ([(loc, lastmod)], [child sitemap URLs])."""
    urls: list[tuple[str, str | None]] = []
    children: list[str] = []
    for match in _URL_BLOCK_RE.finditer(xml_text):
        loc_m = re.search(r"<loc>\s*(.*?)\s*</loc>", match.group(2), re.S | re.I)
        if not loc_m:
            continue
        loc = loc_m.group(1).replace("&amp;", "&").strip()
        mod_m = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", match.group(2), re.S | re.I)
        if match.group(1).lower() == "sitemap":
            children.append(loc)
        else:
            urls.append((loc, mod_m.group(1).strip() if mod_m else None))
    return urls, children


def sitemap_kind(url: str) -> str:
    """Rough class of a sitemap URL (for the notes)."""
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if not parts:
        return "ana sayfa"
    if parts[0] == "ilan":
        return "ilan (detay)"
    if parts[0] != "otomobil":
        return "diğer sayfa"
    return {1: "otomobil (liste)", 2: "otomobil/<filtre>", 3: "otomobil/<marka>/<model> | <il>/<bayi>"}.get(
        len(parts), "otomobil/<marka>/<model>/<versiyon>")


def extract_remix_context(html: str) -> dict[str, Any] | None:
    """Decode the JSON assigned to ``window.__remixContext`` (None when absent/invalid)."""
    m = re.search(r"window\.__remixContext\s*=\s*", html)
    if not m:
        return None
    start = html.find("{", m.end())
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(html, start)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _route_data(ctx: Mapping[str, Any]) -> Mapping[str, Any]:
    data = ctx.get("routeData")
    if isinstance(data, Mapping):
        return data
    state = ctx.get("state")
    if isinstance(state, Mapping) and isinstance(state.get("loaderData"), Mapping):
        return state["loaderData"]  # Remix v2 / React Router shape (future-proofing)
    return {}


def find_list_results(ctx: Mapping[str, Any]) -> dict[str, Any] | None:
    for data in _route_data(ctx).values():
        if isinstance(data, Mapping) and isinstance(data.get("results"), Mapping) \
                and isinstance(data["results"].get("carList"), list):
            return dict(data["results"])
    return None


_ILAN_LINK_RE = re.compile(r"href=\"(/ilan/[^\"?#]*?-(\d+))\"")


def parse_list_page(html: str) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, str]]:
    """-> (carList rows, results meta (count/pagination/facets), {renew_id: detail URL})."""
    ctx = extract_remix_context(html)
    results = find_list_results(ctx) if ctx else None
    if not results:
        return [], {}, {}
    links = {m.group(2): BASE_URL + m.group(1) for m in _ILAN_LINK_RE.finditer(html)}
    rows = [r for r in results.get("carList") or [] if isinstance(r, dict)]
    meta = {k: v for k, v in results.items() if k != "carList"}
    return rows, meta, links


def find_detail_payload(ctx: Mapping[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any]]:
    """-> (carDetailResponse.car, relatedcars, carDetailResponse meta) of a detail page."""
    for route_id, data in _route_data(ctx).items():
        if not isinstance(data, Mapping):
            continue
        resp = data.get("carDetailResponse")
        if isinstance(resp, Mapping):
            car = resp.get("car") if isinstance(resp.get("car"), dict) else None
            related = resp.get("relatedcars") or data.get("relatedcars") or []
            meta = {k: v for k, v in resp.items() if k not in ("car", "relatedcars")}
            meta["route_id"] = route_id
            return car, [r for r in related if isinstance(r, dict)], meta
    return None, [], {}


def slugify_title(make: str, model: str, version: str, renew_id: str) -> str:
    """Best-effort detail URL when no link was seen (pattern: lower-case words joined by '-')."""
    words = fold(f"{make} {model} {version}")
    words = re.sub(r"[^a-z0-9.+]+", "-", words).strip("-")
    return f"{BASE_URL}/ilan/{words}-{renew_id}"


# =========================================================================== eksper codes -> parts

# Panel keys (list rows: flat; detail: ekspertiz.kaportaPart / farPart) -> kelepir.core.enums.Part.
EKSPER_PARTS: dict[str, str] = {
    "eksperOncamurluksol": "front_left_fender",
    "eksperOnkapisol": "front_left_door",
    "eksperArkakapisol": "rear_left_door",
    "eksperArkacamurluksol": "rear_left_fender",
    "eksperMarspiyelsol": "sill_left",
    "eksperMarspiyelsag": "sill_right",
    "eksperOncamurluksag": "front_right_fender",
    "eksperOnkapisag": "front_right_door",
    "eksperArkakapisag": "rear_right_door",
    "eksperArkacamurluksag": "rear_right_fender",
    "eksperOnkaputdiger": "hood",
    "eksperArkakaputdiger": "trunk_lid",
    "eksperOntampondiger": "front_bumper",
    "eksperArkatampondiger": "rear_bumper",
    "eksperTavandiger": "roof",
}
LAMP_PARTS: dict[str, str] = {  # taillight_* is not a kelepir Part member (notes.md)
    "eksperSolfar": "headlight_left",
    "eksperSagfar": "headlight_right",
    "eksperSolstop": "taillight_left",
    "eksperSagstop": "taillight_right",
}
# Site's own enums, renewturkiye.com /build/_shared/chunk-MY5U6PGT.js (fetched 2026-11-29):
#   y = {1:"B", 2:"Ç", 3:"D", 4:"E", 6:"V", 8:"L"}                       (letter drawn on the diagram)
#   $ = {BOYALI:"1", CIZIK:"2", DEGISEN:"3", EZIK:"4", HASARSIZ:"4", VURUK:"6", LOKAL_BOYA:"8"}
#   p = {6:"D"}, C = {DEGISEN:"6"}                                        (lamp list: only 6 = replaced)
# Code "5" is in no enum: it gets no colour/letter on the diagram, whose legend shows "Orijinal" as
# the unmarked grey -> original (~94 % of body panels on 2026-11-29). Cross-checked against 3 ekspertiz
# PDFs of the same cars (1 = Boyalı, 3 = Değişen confirmed; dealers sometimes skip bumpers/sills or
# enter local paint as 1) and against lamp 6 + replaced bumper/fender clusters (front impacts).
BODY_CODES: dict[str, tuple[str, str]] = {  # code -> (site label, our status)
    "1": ("Boyalı", "boyali"),
    "2": ("Çizik", "orijinal"),          # scratch only: no paint / replacement recorded
    "3": ("Değişen", "degisen"),
    "4": ("Ezik (enum'da HASARSIZ da 4)", "belirtilmemis"),  # dent OR undamaged: ambiguous -> ask
    "5": ("Orijinal (işaretsiz)", "orijinal"),
    "6": ("Vuruk", "belirtilmemis"),     # impact damage, repair state unknown -> ask
    "8": ("Lokal boya", "lokal_boyali"),
}
LAMP_CODES: dict[str, tuple[str, str]] = {
    "1": ("Normal (işaretsiz)", "orijinal"),
    "6": ("Değişen", "degisen"),
}


def code_status(code: Any, table: Mapping[str, tuple[str, str]]) -> str:
    text = clean_str(code)
    if text is None or text not in table:
        return "belirtilmemis"
    return table[text][1]


# =========================================================================== gearbox / fuel / body

AMT_RE = tokens_re(["easy-r", "easy r", "easyr", "esasy-r", "quickshift", "quick shift", "dualogic", "mmt", "m-mt",
                    "m/m", "m-m", "multimode", "easytronic", "i-shift", "etg", "etg5", "etg6", "egs", "egs6",
                    "mcp", "mcp6", "sensodrive", "selespeed", "durashift", "asg", "ags", "amt", "5amt", "bmp",
                    "bmp6", "2-tronic", "2tronic", "auto6r", "softouch", "softip", "allshift", "mta", "smg"])
ECVT_RE = tokens_re(["e-cvt", "ecvt", "e cvt", "e:hev", "ehev", "e-hev"])
DCT_RE = tokens_re(["edc", "edc6", "edc7", "dsg", "dct", "6dct", "7dct", "dct6", "dct7", "ddct", "tct", "s tronic",
                    "s-tronic", "stronic", "powershift", "pws", "dkg", "7g-dct", "8g-dct", "e-dcs6", "edcs6", "dcs6",
                    "e-dct6", "e-dct", "edct", "edct6"])
CVT_RE = tokens_re(["x-tronic", "xtronic", "x tronic", "cvt", "multidrive", "multidrive s", "multidrives", "mds",
                    "ivt", "multitronic", "lineartronic", "cvt7", "cvt8"])
TC_RE = tokens_re(["tiptronic", "steptronic", "geartronic", "eat6", "eat8", "eat", "at", "a/t", "6at", "at6", "8at",
                   "at8", "9at", "at9", "eag9", "4at", "5at", "7at", "6s at", "8s at", "7g-tronic", "9g-tronic",
                   "aisin", "torque converter", "tork konvertor"])
MILD_HYBRID_RE = tokens_re(["mild hybrid", "mhev", "mild hibrit", "e-tec", "etsi", "e-tsi"])
FULL_HYBRID_RE = tokens_re(["hybrid", "hibrit", "hev", "full hybrid", "e-tech", "plug-in", "phev", "e-power"])
LPG_RE = tokens_re(["lpg", "lpgli", "lpg'li", "eco-g", "ecog", "bi-fuel", "bifuel", "otogaz", "brc", "prins",
                    "landi renzo", "atiker", "tomasetto", "lovato", "stag", "kme", "zavoli", "romano", "lpgtec"])


def classify_gearbox(make: str, model: str, version: str, vites: str | None, fuel: str | None,
                     model_year: int | None) -> tuple[str, str]:
    """-> (gearbox_type, basis). Version tokens beat the listing's gearbox field (spec §5.3)."""
    text = fold(f"{model} {version}")
    mk = fold(make)
    vf = fold(vites)
    fuel_f = fold(fuel)
    full_hybrid = bool(FULL_HYBRID_RE.search(text)) and not MILD_HYBRID_RE.search(text)
    if "elektrik" in fuel_f or "electric" in fuel_f:
        return "unknown", "ev_tek_oranli"  # EVs have a single-ratio reduction gear (F1 drops them anyway)
    if m := AMT_RE.search(text):
        return "amt", f"token:{m.group(0)}"
    if m := ECVT_RE.search(text):
        return "hybrid_ecvt", f"token:{m.group(0)}"
    if mk in ("toyota", "lexus") and (full_hybrid or "hybrid" in fuel_f or "hibrit" in fuel_f):
        return "hybrid_ecvt", "toyota_hybrid"
    if m := DCT_RE.search(text):
        return "dct", f"token:{m.group(0)}"
    if m := CVT_RE.search(text):
        return "cvt", f"token:{m.group(0)}"
    if m := TC_RE.search(text):
        return "torque_converter", f"token:{m.group(0)}"
    if mk in ("renault", "dacia") and (full_hybrid or ("hybrid" in fuel_f and not MILD_HYBRID_RE.search(text))):
        return "unknown", "renault_etech_multimode"  # dog-clutch multi-mode hybrid box, not in the enum
    if "manuel" in vf or "manual" in vf:
        return "manual", "field:Manuel"
    if not vf:
        return "unknown", "field:yok"
    # "Otomatik" / "Yarı Otomatik" without a token: make/engine defaults (inferred, flagged as such).
    year = model_year or 0
    if mk == "toyota":
        if "proace" in text:
            return "torque_converter", "default:proace_eat8"
        if "d-4d" in text or "d4d" in text:
            return "amt", "default:toyota_d4d_mmt"
        return "cvt", "default:toyota_multidrive"
    if mk == "renault":
        if MILD_HYBRID_RE.search(text):
            if "austral" in text:
                return "cvt", "default:austral_mhev160_xtronic"
            return "unknown", "default:renault_mhev_edc_or_xtronic"
        if "dci" in text:
            return "dct", "default:renault_dci_edc"
        if re.search(r"1[.,]0 ?(tce|turbo)", text):
            return "cvt", "default:renault_10tce_xtronic"
        if re.search(r"1[.,][23]3? ?(tce|turbo)", text):
            return "dct", "default:renault_tce_edc"
        if re.search(r"1[.,]6", text):
            return "cvt", "default:renault_16_xtronic"
        return "unknown", "default:renault_belirsiz"
    if mk == "dacia":
        if "eco-g" in text or "ecog" in text:
            return "dct", "default:dacia_ecog120_dct"  # 2025+ ECO-G 120 automatic is a 6-speed dual clutch
        if "dci" in text:
            return ("dct", "default:duster_dci_edc") if "duster" in text else ("amt", "default:dacia_dci_easyr")
        if re.search(r"1[.,]0 ?(tce|turbo)", text):
            return "cvt", "default:dacia_10tce_cvt"
        if re.search(r"0[.,]9 ?tce", text):
            return "amt", "default:dacia_09tce_easyr"
        if re.search(r"1[.,]3 ?(tce|turbo)", text):
            return "dct", "default:dacia_13tce_edc"
        return "unknown", "default:dacia_belirsiz"
    if mk == "fiat":
        if "e-torq" in text or "etorq" in text:
            return "torque_converter", "default:fiat_etorq_aisin"
        if re.search(r"1[.,]6 ?(m ?jet|multijet|mjet)", text):
            return "dct", "default:fiat_16mjet_dct"
        if re.search(r"1[.,]5", text) and FULL_HYBRID_RE.search(text):
            return "dct", "default:fiat_15hybrid_dct"
        if re.search(r"1[.,]3 ?(m ?jet|multijet|mjet)|1[.,]4 ?fire|1[.,]2|twinair", text):
            return "amt", "default:fiat_dualogic"
        if re.search(r"1[.,]6", text):
            return "torque_converter", "default:fiat_16_etorq"
        return "unknown", "default:fiat_belirsiz"
    if mk in ("opel", "peugeot", "citroen", "ds") and FULL_HYBRID_RE.search(text):
        return "dct", "default:stellantis_12hybrid_edcs6"  # 1.2 Hybrid 136/145 uses the 6-speed e-DCS6
    if mk == "opel":
        if "corsa" in text and 0 < year <= 2019:
            return "unknown", "default:corsa_easytronic_or_at"
        return "torque_converter", "default:opel_at"
    if mk in ("peugeot", "citroen", "ds"):
        return ("torque_converter", "default:psa_eat") if year >= 2017 else ("unknown", "default:psa_eski")
    if mk == "ford":
        if re.search(r"1[.,]0 ?l? ?eco ?bo+st", text):
            return "dct", "default:ford_10ecoboost_7dct"
        if year >= 2019:
            return "torque_converter", "default:ford_2019plus_at"
        if "tdci" in text or re.search(r"1[.,]6 ?ti-?vct", text):
            return "dct", "default:ford_powershift"
        return "unknown", "default:ford_belirsiz"
    if mk in ("volkswagen", "skoda", "seat", "cupra", "audi"):
        return "dct", "default:vag_dsg"
    if mk in ("hyundai", "kia"):
        if full_hybrid:
            return "unknown", "default:hyundai_kia_hybrid"
        if re.search(r"picanto|i10", text) and year >= 2021:
            return "unknown", "default:picanto_i10_amt_or_at"
        if re.search(r"t-?gdi|crdi|1[.,]0 ?t", text):
            return "dct", "default:hyundai_kia_turbo_dct"
        return "torque_converter", "default:hyundai_kia_at"
    if mk == "honda":
        if "civic" in text:
            return ("torque_converter", "default:civic_5at") if 0 < year <= 2016 else ("cvt", "default:civic_cvt")
        return "cvt", "default:honda_cvt"
    if mk == "nissan" and "e-power" in text:
        return "unknown", "default:nissan_epower_reduction_gear"
    if mk == "mazda":
        return "torque_converter", "default:mazda_skyactiv"
    if mk == "suzuki" and "vitara" in text:
        if re.search(r"1[.,]5", text) and full_hybrid:
            return "amt", "default:vitara_15hybrid_ags"
        return "torque_converter", "default:vitara_6at"
    return "unknown", f"default:{mk or 'marka'}_belirsiz"


def normalize_fuel(yakit: Any, make: str, version: str) -> tuple[str | None, bool]:
    """-> (fuel, lpg_detected). Honda 'Eco' trims are factory LPG (spec §5.4)."""
    raw = fold(yakit)
    text = fold(version)
    lpg = bool(LPG_RE.search(raw) or LPG_RE.search(text)
               or (fold(make) == "honda" and re.search(r"(?<![a-z0-9])eco(?![a-z0-9])", text)))
    if "elektrik" in raw or raw.strip() in ("ev", "electric"):
        base: str | None = "elektrik"
    elif "mhev" in raw:
        base = "mhev"
    elif "hibrit" in raw or "hybrid" in raw:
        base = "hibrit"
    elif "dizel" in raw or "diesel" in raw:
        base = "dizel"
    elif "benzin" in raw or "petrol" in raw or "lpg" in raw:
        base = "benzin"
    else:
        base = clean_str(raw)
    if lpg:
        return ("benzin_lpg" if base in ("benzin", None) else f"{base}_lpg"), True
    return base, False


_BODY_MAP = (
    ("station wagon", "station_wagon"), ("hatchback", "hatchback"), ("sedan", "sedan"), ("suv", "suv"),
    ("crossover", "crossover"), ("mpv", "mpv"), ("coupe", "coupe"), ("cabrio", "cabrio"), ("camlivan", "van"),
    ("panelvan", "van"), ("kombi", "van"), ("minibus", "minibus"), ("kamyon", "truck"), ("pick", "pickup"),
)


def normalize_body(kasatipi: Any) -> str | None:
    text = fold(kasatipi).strip()
    if not text:
        return None
    for key, value in _BODY_MAP:
        if text.startswith(key):
            return value
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_") or None


# =========================================================================== naive F1-F4 (plan model list)

# Plan "Asla" brands; Omoda/Jaecoo are Chery brands. EV-only brands added.
EXCLUDED_MAKES = frozenset({
    "bmw", "mercedes", "mercedes-benz", "audi", "volvo", "land rover", "porsche", "jeep", "alfa romeo", "ds",
    "mini", "chevrolet", "mitsubishi", "subaru", "lada", "proton", "tata", "ssangyong", "chrysler", "buick",
    "dodge", "cadillac", "mg", "chery", "omoda", "jaecoo", "byd", "geely", "togg", "tesla", "polestar",
})
EV_MODEL_RE = tokens_re(["zoe", "twizy", "spring", "megane e-tech", "scenic ev", "scenic e-tech", "e-c4", "e-208",
                         "e-2008", "id.3", "id.4", "ix1", "ix", "kona electric", "ioniq 5", "ioniq 6", "ev6",
                         "e-golf", "leaf", "r5", "r 5"])
EV_VERSION_RE = tokens_re(["ev60", "ev40", "ev87", "electric", "elektrik", "elektrikli", "100 kw", "bev"])
LCV_MODEL_RE = tokens_re(["kangoo", "trafic", "master", "express", "dokker", "doblo", "fiorino", "combo", "partner",
                          "berlingo", "rifter", "caddy", "transporter", "caravelle", "multivan", "crafter", "transit",
                          "tourneo", "proace", "jumpy", "expert", "scudo", "vivaro", "movano", "ducato", "boxer",
                          "jumper", "sprinter", "vito", "citan", "staria", "hiace", "talento", "nv200", "nv300",
                          "townstar", "amarok", "hilux", "ranger", "navara", "l200", "d-max"])


def _engine(text: str, pattern: str) -> bool:
    return re.search(pattern, text) is not None


def naive_tier(rec: Mapping[str, Any]) -> tuple[str, str]:
    """Plan model list (P1/P2/Dikkat/Asla) on make/model/version/year; gearbox handled by F3."""
    mk = fold(rec.get("make"))
    md = fold(rec.get("model"))
    v = fold(rec.get("version"))
    text = f"{md} {v}"
    year = rec.get("model_year") or 0
    gb = rec.get("gearbox_type")
    fuel = rec.get("fuel") or ""
    binek = fold((rec.get("raw_ref") or {}).get("binekticari"))
    # --- Asla
    if mk in EXCLUDED_MAKES:
        return "asla", f"hariç marka ({rec.get('make')})"
    if fuel.startswith("elektrik") or EV_MODEL_RE.search(md) or EV_VERSION_RE.search(v):
        return "asla", "elektrikli"
    if binek in ("hafif ticari", "ticari") or LCV_MODEL_RE.search(md):
        return "asla", "hafif ticari"
    if gb == "amt":
        return "asla", "robotize (tek kavrama) şanzıman"
    opel_12 = mk == "opel" and _engine(v, r"1[.,]2") and year >= 2018 and not FULL_HYBRID_RE.search(v)
    if mk in ("peugeot", "citroen", "ds", "opel") and ("puretech" in v or opel_12):
        return "asla", "1.2 PureTech"  # Opel 1.2 petrol since 2018 = PureTech; 1.2 Hybrid (chain) -> dikkat
    if "thp" in v:
        return "asla", "1.6 THP"
    if mk == "ford" and (_engine(v, r"1[.,]0 ?l? ?eco ?bo+st") or "powershift" in v):
        return "asla", "Ford 1.0 EcoBoost / PowerShift"
    if mk == "ford" and gb == "dct":
        return "asla", "Ford PowerShift"
    if mk == "volkswagen" and _engine(v, r"1[.,]4 ?tsi") and "160" in v:
        return "asla", "VW 1.4 TSI 160 twincharger"
    if mk == "renault" and gb == "dct" and ((md == "clio" and 0 < year <= 2019) or md == "fluence"):
        return "asla", "Clio 4 / Fluence kuru EDC"
    # --- P1
    if mk == "toyota":
        if gb == "hybrid_ecvt" and _engine(v, r"1[.,]8") and re.search(r"corolla|c-?hr|auris|prius", md):
            return "P1", "Toyota 1.8 Hybrid"
        if md == "corolla" and _engine(v, r"1[.,]6"):
            if year in (2019, 2020):
                return "P1", "Corolla 1.6 Multidrive S (2019-20)"
            if 2013 <= year <= 2018:
                return "P2", "Corolla 1.6 eski kasa (2013-18)"
        if md == "corolla" and _engine(v, r"1[.,]5"):
            return "P2", "Corolla 1.5 (2021+)"
        if md == "auris" and _engine(v, r"1[.,]6"):
            return "P2", "Auris 1.6"
        if md.startswith("yaris"):
            return "P2", "Yaris otomatik/hibrit"
    if mk == "renault" and md == "megane":
        if year and year < 2016:
            return "dikkat", "Megane 3 (kuru EDC)"
        if _engine(v, r"1[.,]3 ?tce"):
            return ("P1", "Megane 4 1.3 TCe EDC") if year >= 2019 else ("dikkat", "Megane 1.3 TCe yıl teyit")
        if _engine(v, r"1[.,]5 ?(blue ?dci|dci)"):
            return "P1", "Megane 4 1.5 (Blue) dCi EDC"
        if _engine(v, r"1[.,]2 ?tce"):
            return "dikkat", "Megane 1.2 TCe"
        return "dikkat", "Megane (listede olmayan motor)"
    if mk == "renault" and md == "clio":
        if year >= 2025 and (_engine(v, r"1[.,]2 ?tce") or FULL_HYBRID_RE.search(v)):
            return "dikkat", "Clio 6 (spec §5.6: 1.2 TCe EDC / E-Tech, MY2025+; listede yok)"
        if FULL_HYBRID_RE.search(v):
            return "dikkat", "Clio E-Tech hibrit (listede yok)"
        if _engine(v, r"1[.,]3 ?tce") and year >= 2020:
            return ("P1", "Clio 5 1.3 TCe EDC (2020)") if year == 2020 else ("dikkat", "Clio 1.3 TCe EDC yıl teyit (yalnız 2020)")
        if _engine(v, r"1[.,]0 ?(tce|turbo)") and year >= 2020:
            # plan: 2020-24; MY2025-26 is the same Clio 5 powertrain, the price band does the rest
            return "P1", "Clio 5 1.0 TCe X-Tronic" + ("" if year <= 2024 else " (yıl planda 2020-24)")
        return "dikkat", "Clio (listede olmayan motor/yıl)"
    if mk == "fiat" and md.startswith("egea"):
        if FULL_HYBRID_RE.search(v):
            return "dikkat", "Egea 1.5 Hybrid"
        if _engine(v, r"1[.,]6 ?(m ?jet|multijet|mjet)"):
            if year >= 2022:
                return "P1", "Egea 1.6 Multijet 130 DCT (2022+)"
            if year == 2021:
                return "dikkat", "2021 otomatik Egea yok (yıl teyit)"
            return "P2", "Egea 1.6 Multijet 120 DCT (2016-20)"
        if _engine(v, r"1[.,]6") and (2015 <= year <= 2019 or "e-torq" in v):
            return "P1", "Egea 1.6 E-torQ otomatik (2015-19)"
        return "dikkat", "Egea (otomatiği olmayan motor)"
    # --- P2
    if mk == "honda" and md == "civic" and _engine(v, r"1[.,]6") and 2012 <= year <= 2018:
        return "P2", "Civic 1.6 otomatik (2012-18)"
    if (mk, md) in (("hyundai", "elantra"), ("kia", "cerato")) and _engine(v, r"1[.,]6"):
        return "P2", f"{rec.get('model')} 1.6"
    if (mk, md) in (("hyundai", "i20"), ("hyundai", "bayon"), ("kia", "stonic")) and _engine(v, r"1[.,]4"):
        return "P2", f"{rec.get('model')} 1.4"
    if (mk, md) == ("kia", "sportage") and _engine(v, r"1[.,]6") and not fuel.startswith("dizel"):
        return "P2", "Sportage 1.6 benzin"
    if mk == "suzuki" and md.startswith("vitara"):
        return "P2", "Suzuki Vitara"
    if (mk, md) == ("renault", "captur") and _engine(v, r"1[.,]3 ?tce") and 2020 <= year <= 2021:
        return "P2", "Captur 1.3 TCe EDC (2020-21)"
    if (mk, md) in (("volkswagen", "golf"), ("volkswagen", "jetta"), ("skoda", "octavia"), ("volkswagen", "polo")):
        return "P2", f"{rec.get('model')} DSG"
    # --- Dikkat (named) / unlisted automatics
    if (mk, md) in (("renault", "taliant"), ("dacia", "sandero"), ("dacia", "sandero stepway")):
        return "dikkat", "Taliant / Sandero CVT"
    if (mk, md) in (("renault", "captur"), ("renault", "kadjar"), ("dacia", "duster")):
        return "dikkat", "Captur / Kadjar / Duster (kuru EDC)"
    return "dikkat", "listede olmayan otomatik"


def naive_filters(rec: Mapping[str, Any]) -> dict[str, Any]:
    tier, tier_reason = naive_tier(rec)
    price = rec.get("price_tl")
    gb = rec.get("gearbox_type")
    lpg = bool((rec.get("raw_ref") or {}).get("lpg_detected"))
    f1 = tier != "asla"
    f2 = price is not None and PRICE_MIN_TL <= price <= PRICE_MAX_TL
    f3_strict = gb in AUTOMATIC_TYPES
    f3 = f3_strict or gb == "unknown"  # spec §5.3: unknown never fails F3 (question instead)
    f4 = not lpg and rec.get("heavy_damage") is not True
    parts = {p["part"]: p["status"] for p in rec.get("damage_parts") or []}
    hard: list[str] = []
    ask: list[str] = []
    for part, label in (("hood", "kaput"), ("roof", "tavan")):
        status = parts.get(part)
        if status in PAINT_OR_REPLACED:
            hard.append(f"{label} {status}")
        elif status in (None, "belirtilmemis"):
            ask.append(f"{label} durumu")
    for part in ("sill_left", "sill_right"):
        if parts.get(part) == "degisen":
            hard.append(f"{part} degisen")
        elif parts.get(part) in ("boyali", "lokal_boyali"):
            ask.append(f"{part} boyalı (dış boya mı?)")
    if rec.get("tramer_tl") is None:
        ask.append("tramer tutarı")
    acquired = fold((rec.get("raw_ref") or {}).get("alissekli"))
    if "ihale" in acquired:  # auction stock: Renew shows no heavy-damage field, so ask explicitly
        ask.append("ihaleden alınmış: ağır hasar / pert kaydı sorgulanmalı")
    if "kiralama" in acquired or "sirket" in acquired:
        ask.append("kiralık/şirket aracı geçmişi: bakım kayıtları")
    return {
        "tier": tier, "tier_reason": tier_reason,
        "f1": f1, "f2": f2, "f3": f3, "f3_strict": f3_strict, "f4": f4,
        "pass_f1_f4": f1 and f2 and f3 and f4,
        "pass_f1_f4_strict": f1 and f2 and f3_strict and f4,
        "f5_hard_reject": hard,
        "f5_questions": ask,
        "reachable_with_2pct": price is not None and price <= REACHABLE_ASK_TL,
    }


# =========================================================================== record building


def flatten_detail(car: Mapping[str, Any]) -> dict[str, Any]:
    """Merge the nested detail object (arac / lokasyon / ekspertiz) into the flat list-row shape."""
    flat: dict[str, Any] = {k: v for k, v in car.items() if not isinstance(v, (dict, list))}
    arac = car.get("arac")
    if isinstance(arac, Mapping):
        flat.update({k: v for k, v in arac.items() if not isinstance(v, (dict, list))})
    loc = car.get("lokasyon")
    if isinstance(loc, Mapping):
        flat.update({k: v for k, v in loc.items() if not isinstance(v, (dict, list))})
    elif isinstance(loc, str):
        flat["lokasyon"] = loc
    eks = car.get("ekspertiz")
    if isinstance(eks, Mapping):
        flat["ekspertizdosya"] = eks.get("raporurl")
        for group in eks.values():
            if isinstance(group, Mapping):
                flat.update({k: v for k, v in group.items() if str(k).startswith("eksper")})
        if isinstance(eks.get("inspectionFindings"), list):
            flat["inspectionFindings"] = eks["inspectionFindings"]
    if isinstance(car.get("inspectionFindings"), list):
        flat["inspectionFindings"] = car["inspectionFindings"]
    if isinstance(car.get("ekipman"), list):
        flat["ekipman"] = car["ekipman"]
    return flat


# Fields compared between a list row and the detail object of the same car (quirk report).
COMPARE_KEYS = ("km", "satisfiyati", "versiyon", "modelyili", "yakit", "vites", "kasatipi", "renk", "plaka",
                "rehin", "haciz", "hasaradedi", "hasartutari", "ekspertizdosya", *EKSPER_PARTS, *LAMP_PARTS)


def merge_rows(list_row: Mapping[str, Any] | None, detail: Mapping[str, Any] | None,
               diffs: Counter[str] | None = None) -> dict[str, Any]:
    """List row is the base (richest, faithful nulls); fresher detail values override, except that the
    detail endpoint turns an unknown tramer (list: null) into "0" -> keep null."""
    base = dict(list_row or {})
    if not detail:
        return base
    for key in COMPARE_KEYS:
        lv, dv = base.get(key), detail.get(key)
        if diffs is not None and list_row is not None and str(lv) != str(dv):
            diffs[f"{key}: liste={_short(lv)} / detay={_short(dv)}"
                  if key in ("hasartutari", "hasaradedi", "ekspertizdosya")
                  else f"{key}: farklı"] += 1
    for key, value in detail.items():
        if key in ("hasartutari", "hasaradedi") and list_row is not None and base.get(key) is None \
                and to_money(value) == 0:
            continue  # detail endpoint renders unknown (list: null) as "0"
        if key == "ekspertizdosya" and not clean_str(value):
            continue
        if isinstance(value, (list, dict)):
            if value or key not in base:
                base[key] = value
            continue
        if clean_str(value) is not None:
            base[key] = value
        elif key not in base:
            base[key] = value
    return base


def _short(value: Any) -> str:
    if value is None:
        return "null"
    text = str(value)
    if text.startswith("http"):
        return "url"
    if text == "":
        return "boş"
    return "değer" if len(text) > 12 else text


def build_record(flat: Mapping[str, Any], *, url: str | None, lastmod: str | None, data_from: str,
                 raw_file: str | None = None) -> dict[str, Any]:
    make = clean_str(flat.get("marka")) or ""
    model = clean_str(flat.get("model")) or ""
    version = clean_str(flat.get("versiyon")) or ""
    model_year = to_int(flat.get("modelyili"))
    fuel, lpg = normalize_fuel(flat.get("yakit"), make, version)
    gearbox_type, gearbox_basis = classify_gearbox(make, model, version, clean_str(flat.get("vites")),
                                                   clean_str(flat.get("yakit")), model_year)
    damage_parts = [{"part": part, "status": code_status(flat.get(key), BODY_CODES)}
                    for key, part in EKSPER_PARTS.items() if key in flat]
    damage_parts += [{"part": part, "status": code_status(flat.get(key), LAMP_CODES)}
                     for key, part in LAMP_PARTS.items() if key in flat]
    codes = {key: clean_str(flat.get(key)) for key in (*EKSPER_PARTS, *LAMP_PARTS) if key in flat}
    tramer_raw = flat.get("hasartutari")
    rehin, haciz = to_bool(flat.get("rehin")), to_bool(flat.get("haciz"))
    pdf = clean_str(flat.get("ekspertizdosya"))
    findings = flat.get("inspectionFindings")
    equipment = flat.get("ekipman")
    warranty = {
        "months": to_int(flat.get("satisgarantisuresi")),
        "garantili": to_bool(flat.get("garantili")),
        "package": clean_str(flat.get("markaStandartlarinaUygunGaranti")),
    }
    raw_ref = {
        "renew_id": clean_str(flat.get("id")),
        "data_from": data_from,
        "raw_file": raw_file,
        "dealer_id": clean_str(flat.get("anabayi")),
        "dealer_short": clean_str(flat.get("lokasyonkisa") or flat.get("lokasyonKisa")),
        "district": clean_str(flat.get("ilce")),
        "yakit": clean_str(flat.get("yakit")),
        "kasatipi": clean_str(flat.get("kasatipi")),
        "binekticari": clean_str(flat.get("binekticari")),
        "satisfiyatimin": to_money(flat.get("satisfiyatimin")),
        "alissekli": clean_str(flat.get("alissekli")),
        "notertarihi": clean_str(flat.get("notertarihi")),
        "sasi_masked": clean_str(flat.get("sasi")),
        "hasartutari_raw": tramer_raw,
        "kaynak": clean_str(flat.get("kaynak")),
        "gearbox_basis": gearbox_basis,
        "lpg_detected": lpg,
        "eksper_codes": codes,
        "inspection_findings": scrub(findings) if isinstance(findings, list) and findings else None,
        "equipment_count": len(equipment) if isinstance(equipment, list) else None,
    }
    record: dict[str, Any] = {
        "source": SOURCE,
        "url": url,
        "lastmod": lastmod,
        "title": " ".join(x for x in (make, model, version) if x) or None,
        "make": make or None,
        "model": model or None,
        "version": version or None,
        "model_year": model_year,
        "km": to_int(flat.get("km")),
        "price_tl": to_money(flat.get("satisfiyati")),
        "gearbox_raw": clean_str(flat.get("vites")),
        "gearbox_type": gearbox_type,
        "fuel": fuel,
        "body": normalize_body(flat.get("kasatipi")),
        "color": clean_str(flat.get("renk")),
        "city": clean_str(flat.get("sehir")),
        "dealer": clean_str(flat.get("lokasyon")),
        "plate": normalize_plate(flat.get("plaka")),
        "damage_parts": damage_parts or None,
        "tramer_tl": to_money(tramer_raw),
        "damage_count": to_int(flat.get("hasaradedi")),
        "heavy_damage": None,  # Renew exposes no heavy-damage field (notes.md)
        "lien_flags": {"rehin": rehin, "haciz": haciz} if (rehin is not None or haciz is not None) else None,
        "report_pdf_url": pdf if pdf and pdf.lower().startswith("http") else None,
        "warranty": warranty if any(v is not None for v in warranty.values()) else None,
        "raw_ref": raw_ref,
    }
    assert tuple(record) == RECORD_KEYS
    raw_ref["naive"] = naive_filters(record)
    return record


# =========================================================================== crawl state


@dataclass
class RunState:
    sitemap_ilan: list[tuple[str, str | None]] = field(default_factory=list)
    sitemap_kinds: Counter[str] = field(default_factory=Counter)
    sitemap_lastmods: Counter[str] = field(default_factory=Counter)
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)  # renew_id -> list row (first seen)
    row_seen: Counter[str] = field(default_factory=Counter)
    links: dict[str, str] = field(default_factory=dict)  # renew_id -> detail URL (from list HTML)
    list_pages: list[dict[str, Any]] = field(default_factory=list)
    list_meta: dict[str, Any] = field(default_factory=dict)  # page-1 meta (carCount, facets)
    details: dict[str, dict[str, Any]] = field(default_factory=dict)  # renew_id -> flat detail
    detail_raw: dict[str, dict[str, Any]] = field(default_factory=dict)  # renew_id -> scrubbed car object
    detail_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    related_ids: dict[str, int] = field(default_factory=dict)  # renew_id -> related-car count on its page
    related_seen: set[str] = field(default_factory=set)
    diffs: Counter[str] = field(default_factory=Counter)
    detail_keys: Counter[str] = field(default_factory=Counter)
    list_keys: Counter[str] = field(default_factory=Counter)
    gone: list[str] = field(default_factory=list)
    parse_errors: list[str] = field(default_factory=list)
    stop_reason: str | None = None
    detail_plan: list[str] = field(default_factory=list)
    pdf_report: list[dict[str, Any]] = field(default_factory=list)


# =========================================================================== crawl steps


def discover_sitemap(fetcher: Fetcher, state: RunState) -> None:
    robots = fetcher.load_robots(BASE_URL)
    sitemaps = list(robots.site_maps() or []) if robots is not None else []
    queue = sitemaps or [f"{BASE_URL}/sitemap.xml"]
    seen: set[str] = set()
    while queue and len(seen) < 5:
        sm_url = queue.pop(0)
        if sm_url in seen:
            continue
        seen.add(sm_url)
        res = fetcher.get(sm_url, kind="sitemap")
        if res.status != 200:
            fetcher.errors.append(f"sitemap HTTP {res.status}: {sm_url}")
            continue
        urls, children = parse_sitemap(res.text)
        queue.extend(c for c in children if urlsplit(c).hostname == urlsplit(BASE_URL).hostname)
        for loc, lastmod in urls:
            state.sitemap_kinds[sitemap_kind(loc)] += 1
            if lastmod:
                state.sitemap_lastmods[lastmod[:10]] += 1
            if urlsplit(loc).path.startswith("/ilan/"):
                state.sitemap_ilan.append((loc, lastmod))


def list_url(sort: str, page: int) -> str:
    return f"{BASE_URL}/otomobil?sort={sort}" + (f"&page={page}" if page > 1 else "")


def crawl_lists(fetcher: Fetcher, state: RunState, *, sort: str, max_pages: int | None) -> None:
    page, pagecount = 1, None
    while True:
        if max_pages is not None and page > max_pages:
            break
        url = list_url(sort, page)
        try:
            res = fetcher.get(url, kind="list", expect="__remixContext")
        except StopRun as exc:
            state.stop_reason = str(exc)
            return
        except OfflineMissError:
            return
        if res.status != 200:
            fetcher.errors.append(f"liste HTTP {res.status}: {url}")
            return
        rows, meta, links = parse_list_page(res.text)
        if not rows:
            state.parse_errors.append(f"liste sayfası boş/okunamadı: {url}")
            return
        new = 0
        for row in rows:
            rid = clean_str(row.get("id"))
            if not rid:
                continue
            state.row_seen[rid] += 1
            state.list_keys.update(row.keys())
            if rid not in state.rows:
                state.rows[rid] = row
                new += 1
        state.links.update(links)
        pag = meta.get("pagination") or {}
        if not state.list_meta:
            state.list_meta = meta
        state.list_pages.append({"sort": sort, "page": page, "rows": len(rows), "new": new,
                                 "activepage": pag.get("activepage"), "carCount": meta.get("carCount")})
        pagecount = to_int(pag.get("pagecount")) or pagecount or 1
        if page >= pagecount:
            break
        page += 1


def plan_details(state: RunState, records: Mapping[str, dict[str, Any]]) -> list[str]:
    """In-scope cars the user would actually see (naive F1-F4 lenient), best tier first, then price."""
    tier_rank = {"P1": 0, "P2": 1, "dikkat": 2, "asla": 3}
    chosen = [rid for rid, rec in records.items() if rec["raw_ref"]["naive"]["pass_f1_f4"]]
    chosen.sort(key=lambda rid: (tier_rank.get(records[rid]["raw_ref"]["naive"]["tier"], 9),
                                 records[rid]["price_tl"] or 0))
    return chosen


def fetch_details(fetcher: Fetcher, state: RunState, plan: list[str], *, reserve: int,
                  max_details: int | None) -> None:
    done = 0
    for rid in plan:
        if max_details is not None and done >= max_details:
            break
        url = state.links.get(rid)
        if not url:
            row = state.rows.get(rid, {})
            url = slugify_title(str(row.get("marka", "")), str(row.get("model", "")), str(row.get("versiyon", "")), rid)
        if not fetcher.is_cached(url) and fetcher.remaining <= reserve:
            state.stop_reason = state.stop_reason or "istek sınırı: detay sayfalarının bir kısmı alınmadı"
            break
        try:
            res = fetcher.get(url, kind="detail", expect="__remixContext")
        except StopRun as exc:
            state.stop_reason = str(exc)
            break
        except OfflineMissError:
            continue
        except (RobotsDisallowedError, ForbiddenDomainError) as exc:
            fetcher.errors.append(f"{type(exc).__name__}: {url}")
            continue
        except httpx.HTTPError as exc:
            fetcher.errors.append(f"{type(exc).__name__}: {url}")
            continue
        done += 1
        if res.status in (404, 410):
            state.gone.append(url)
            continue
        if res.status != 200:
            fetcher.errors.append(f"detay HTTP {res.status}: {url}")
            continue
        ingest_detail(state, rid, url, res.text)


def ingest_detail(state: RunState, rid: str, url: str, html: str) -> None:
    ctx = extract_remix_context(html)
    if ctx is None:
        state.parse_errors.append(f"__remixContext yok: {url}")
        return
    car, related, meta = find_detail_payload(ctx)
    state.related_ids[rid] = len(related)
    for rel in related:
        if clean_str(rel.get("id")):
            state.related_seen.add(str(rel.get("id")))
    if not car:
        state.gone.append(url)
        state.parse_errors.append(f"araç verisi yok (satılmış olabilir): {url} | {meta.get('message')}")
        return
    flat = flatten_detail(car)
    state.detail_keys.update(flat.keys())
    state.details[rid] = flat
    state.detail_raw[rid] = scrub(trim_photos(car))
    state.detail_meta[rid] = {k: v for k, v in meta.items() if not isinstance(v, (dict, list))}


# =========================================================================== PDFs

# Labels (folded) whose value is personal: matched only at the start of a line or right before ':'.
PDF_PERSON_LABELS = (
    "vergi / tc numarasi", "vergi/tc numarasi", "vergi / tc no", "tc kimlik no", "tc kimlik", "tc numarasi",
    "tc no", "t.c. kimlik", "t.c", "tckn", "vergi numarasi", "vergi no", "vkn", "kimlik no",
    "is yeri yetkilisi", "isyeri yetkilisi", "yetkili imza", "yetkilisi", "yetkili",
    "ad soyad", "adi soyadi", "ad-soyad", "isim", "musteri adi", "musteri", "arac sahibi",
    "ruhsat sahibi", "talep eden", "teslim eden", "teslim alan", "eksper adi", "eksper", "teknisyen", "personel",
    "kontrol eden", "onaylayan", "hazirlayan", "duzenleyen", "sorumlu mudur", "sorumlu eksper", "sorumlu", "imza",
    "telefon", "tel", "gsm", "cep", "faks", "e-posta", "eposta", "email", "e-mail", "adres", "motor no",
    "motor numarasi", "sasi no", "sase no", "sasi numarasi", "vin", "lisans numarasi",
)  # bare 'adi' / 'sasi' are left out on purpose ('Parça Adı', 'Şasi Numaralı Aracın' headings); VIN regex covers VINs


def is_signature_word(token: str) -> bool:
    """Words next to which a signature/stamp image may sit (exact words, so 'Ekspertiz' does not count)."""
    norm = _norm_tok(token)
    return norm in ("eksper", "yetkili", "kase", "onaylayan", "imzasi") or norm.startswith("imza")
_TC_RE = re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_VIN_RE = re.compile(r"(?<![A-Z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])")
_MASKED_RE = re.compile(r"\w*\*{3,}\w*")  # source-masked names/numbers ('R*****R', '333*****236')
# Image-only pages are dropped from kept PDFs unless they were looked at and hold no personal data.
REVIEWED_IMAGE_PAGES: dict[str, set[int]] = {
    "356841": {5},  # Garanti Oto Check-Up 'KAPORTA DETAY EKSPERTİZİ' body diagram (reviewed 2026-11-29)
}
# Ekspertiz firm / template detection on page 1 (layout key for choosing distinct fixtures).
PDF_LAYOUTS = (
    ("dexpert", ("d-expert", "dexpert")),
    ("garanti-oto-checkup", ("garanti oto check",)),
    ("arabam-oto-ekspertiz", ("sasi numarali aracin", "oto ekspertiz raporu")),
    ("tuv-sud", ("tuv sud", "tuv-sud")),
    ("dekra", ("dekra",)),
    ("pilot-garage", ("pilot garage",)),
    ("otorapor", ("otorapor",)),
)


def pdf_signature(data: bytes) -> dict[str, Any]:
    """Layout fingerprint of a PDF (producer, creator, page count/size, text or scan, header words)."""
    import pymupdf  # local import: only needed for the PDF step

    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        meta = doc.metadata or {}
        first = doc[0] if doc.page_count else None
        text = first.get_text("text") if first is not None else ""
        words = [w for w in re.split(r"\s+", text) if w]
        images = len(first.get_images()) if first is not None else 0
        folded = fold(text)
        layout = next((key for key, cues in PDF_LAYOUTS if any(c in folded for c in cues)), None)
        if layout is None:
            producer = re.sub(r"[^a-z0-9]+", "-", fold((meta.get("producer") or "x").split()[0])).strip("-")
            creator = re.sub(r"[^a-z0-9]+", "-", fold((meta.get("creator") or "x").split()[0])).strip("-")
            layout = f"{producer}-{creator}"
        return {
            "pages": doc.page_count,
            "producer": (meta.get("producer") or "")[:60],
            "creator": (meta.get("creator") or "")[:60],
            "size": [round(first.rect.width), round(first.rect.height)] if first is not None else None,
            "text_chars": len(text),
            "images_p1": images,
            "kind": "metin" if len(text) > 300 else "tarama/görsel",
            "layout": layout,
        }
    finally:
        doc.close()


def _band(rect_like: Any) -> Any:
    """Middle band of a word box: redaction never bites into the lines above/below."""
    import pymupdf

    r = pymupdf.Rect(rect_like[:4]) if not isinstance(rect_like, pymupdf.Rect) else rect_like
    inset = r.height * 0.22
    return pymupdf.Rect(r.x0, r.y0 + inset, r.x1, r.y1 - inset)


def _norm_tok(token: str) -> str:
    return fold(token).strip(":;,.()[]")


def _label_span(tokens: list[str], label: str) -> tuple[int, int] | None:
    """(first, last) token index of ``label`` inside a line's normalized tokens."""
    parts = [_norm_tok(p) for p in label.split()]
    n = len(parts)
    for i in range(len(tokens) - n + 1):
        if tokens[i:i + n] == parts:
            return i, i + n - 1
    return None


def redact_pdf(data: bytes, *, renew_id: str) -> tuple[bytes, dict[str, Any]]:
    """Redact personal data in a text PDF -> (bytes, report).

    Removes (text layer, characters really deleted): phone numbers, 11-digit numbers, e-mails,
    VINs, source-masked tokens and the value after person/contact labels (label at line start or
    followed by ':'); blanks small images next to signature labels; strips metadata. Image-only
    pages are reported and must be listed in REVIEWED_IMAGE_PAGES to be kept.
    """
    import pymupdf

    doc = pymupdf.open(stream=data, filetype="pdf")
    report: dict[str, Any] = {"redactions": Counter(), "image_only_pages": [], "reviewed_image_pages": [],
                              "pages": doc.page_count, "images_blanked": 0}
    reviewed = REVIEWED_IMAGE_PAGES.get(renew_id, set())
    try:
        for page in doc:
            words = page.get_text("words")  # x0, y0, x1, y1, word, block, line, wno
            if len(" ".join(w[4] for w in words)) < 50 and page.get_images():
                key = "reviewed_image_pages" if page.number + 1 in reviewed else "image_only_pages"
                report[key].append(page.number + 1)
                continue
            rects: list[Any] = []
            for w in words:  # 1) patterns anywhere
                token = w[4].strip(".,;:")
                compact = re.sub(r"[\s()-]", "", token)
                if _EMAIL_RE.search(token):
                    kind = "e-posta"
                elif _VIN_RE.fullmatch(token.upper()):
                    kind = "şasi no"
                elif _TC_RE.fullmatch(compact):
                    kind = "11 haneli no"
                elif "*" in token and _MASKED_RE.fullmatch(token):
                    kind = "maskeli veri"
                else:
                    continue
                rects.append(_band(w))
                report["redactions"][kind] += 1
            for hit in _phone_hits(words):
                rects.append(_band(hit))
                report["redactions"]["telefon"] += 1
            lines: dict[tuple[int, int], list[Any]] = defaultdict(list)  # 2) values after labels
            for w in words:
                lines[(w[5], w[6])].append(w)
            for line_words in lines.values():
                line_words.sort(key=lambda w: w[0])
                tokens = [_norm_tok(w[4]) for w in line_words]
                for label in PDF_PERSON_LABELS:
                    span = _label_span(tokens, label)
                    if span is None:
                        continue
                    first, last = span
                    raw_last = line_words[last][4].strip()
                    nxt = line_words[last + 1][4].strip() if last + 1 < len(line_words) else ""
                    colon = raw_last.endswith(":") or nxt.startswith(":")
                    if not (colon or (first <= 1 and len(tokens) <= 6)):
                        continue  # label word inside a sentence ("... sorumlu değildir")
                    value = _value_rects(line_words, last, words)
                    if value:
                        rects.extend(value)
                        report["redactions"][f"etiket:{label}"] += 1
                    break
            image_rects: list[Any] = []  # 3) signature images next to signature labels
            sig_words = [w for w in words if is_signature_word(w[4])]
            if sig_words:
                for info in page.get_image_info():
                    bbox = pymupdf.Rect(info["bbox"])
                    if bbox.is_empty or bbox.get_area() > 0.15 * page.rect.get_area():
                        continue
                    for lw in sig_words:
                        lr = pymupdf.Rect(lw[:4])
                        if bbox.x1 >= lr.x0 - 150 and bbox.x0 <= lr.x1 + 250 and bbox.y1 >= lr.y0 - 130 \
                                and bbox.y0 <= lr.y1 + 40:
                            image_rects.append(bbox)
                            break
            for rect in rects + image_rects:
                page.add_redact_annot(rect, fill=(0, 0, 0))
            if rects or image_rects:
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS if image_rects
                                      else pymupdf.PDF_REDACT_IMAGE_NONE)
            report["images_blanked"] += len(image_rects)
        doc.set_metadata({})
        try:
            doc.del_xml_metadata()
        except Exception:  # noqa: BLE001 - not every PDF has XMP
            pass
        out = doc.tobytes(garbage=4, deflate=True, clean=True)
    finally:
        doc.close()
    report["redactions"] = dict(report["redactions"])
    report["leftovers"] = pdf_leftovers(out)
    return out, report


def pdf_leftovers(data: bytes) -> list[str]:
    """Personal-data patterns still present in the text layer (should be empty)."""
    import pymupdf

    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        found: list[str] = []
        for page in doc:
            text = page.get_text("text")
            compact = re.sub(r"[ \t()-]", "", text)
            for label, pattern, haystack in (("telefon", re.compile(r"(?<!\d)(\+?90)?0?5\d{9}(?!\d)"), compact),
                                             ("11 haneli no", _TC_RE, compact), ("e-posta", _EMAIL_RE, text),
                                             ("şasi no", _VIN_RE, text.upper()), ("maskeli veri", re.compile(r"\w\*{3,}"), text)):
                if pattern.search(haystack):
                    found.append(f"s{page.number + 1}:{label}")
        return found
    finally:
        doc.close()


def _phone_hits(words: list[Any]) -> list[Any]:
    """Phone numbers may span several words ('0532 123 45 67'): scan joined neighbours per line."""
    import pymupdf

    hits: list[Any] = []
    by_line: dict[tuple[int, int], list[Any]] = defaultdict(list)
    for w in words:
        by_line[(w[5], w[6])].append(w)
    for line_words in by_line.values():
        line_words.sort(key=lambda w: w[0])
        for i in range(len(line_words)):
            joined = ""
            for j in range(i, min(i + 5, len(line_words))):
                joined += line_words[j][4]
                digits = re.sub(r"[^\d+]", "", joined)
                if re.fullmatch(r"(\+?90)?0?[2-5]\d{9}", digits):
                    rect = pymupdf.Rect(line_words[i][:4])
                    for k in range(i + 1, j + 1):
                        rect |= pymupdf.Rect(line_words[k][:4])
                    hits.append(rect)
                    break
    return hits


def _value_rects(line_words: list[Any], last: int, all_words: list[Any]) -> list[Any]:
    """Rects of the value after a label: rest of its line, else words on the same row to the right."""
    rest = [w for w in line_words[last + 1:] if w[4].strip(":.-/") != ""]
    if rest:
        return [_band(w) for w in rest]
    lw = line_words[last]
    y_mid = (lw[1] + lw[3]) / 2
    row = sorted((w for w in all_words if w[0] > lw[2] and w[1] <= y_mid <= w[3]), key=lambda w: w[0])
    picked: list[Any] = []
    prev_x1 = lw[2]
    for w in row:  # value cell = contiguous words near the label; stop at the next column
        gap = w[0] - prev_x1
        if (not picked and gap > 120) or (picked and gap > 25) or len(picked) >= 6:
            break
        picked.append(w)
        prev_x1 = w[2]
    return [_band(w) for w in picked]


def pdf_step(fetcher: Fetcher, state: RunState, records: Mapping[str, dict[str, Any]], out_dir: Path, *,
             candidates: int, keep: int) -> list[str]:
    """Download up to ``candidates`` ekspertiz PDFs (diverse dealers), keep ``keep`` distinct layouts."""
    pool = [rec for rec in records.values() if rec.get("report_pdf_url")]
    tier_rank = {"P1": 0, "P2": 1, "dikkat": 2, "asla": 3}
    pool.sort(key=lambda r: (0 if r["raw_ref"]["naive"]["pass_f1_f4"] else 1,
                             tier_rank.get(r["raw_ref"]["naive"]["tier"], 9), r["price_tl"] or 0))
    chosen: list[dict[str, Any]] = []
    seen_dealers: set[str] = set()
    for rec in pool:  # one candidate per dealer first (different dealers -> different ekspertiz firms)
        dealer = rec["raw_ref"].get("dealer_id") or ""
        if dealer not in seen_dealers:
            seen_dealers.add(dealer)
            chosen.append(rec)
        if len(chosen) >= candidates:
            break
    kept: list[str] = []
    layouts: set[str] = set()
    pdf_dir = out_dir / "pdfs"
    for old in pdf_dir.glob("*.pdf") if pdf_dir.exists() else []:
        old.unlink()  # outputs of an earlier run (layout choice may change)
    for rec in chosen:
        url = rec["report_pdf_url"]
        entry: dict[str, Any] = {"renew_id": rec["raw_ref"]["renew_id"], "url": url, "title": rec["title"]}
        state.pdf_report.append(entry)
        try:
            res = fetcher.get(url, kind="pdf")
        except StopRun as exc:
            entry["error"] = str(exc)
            state.stop_reason = state.stop_reason or str(exc)
            break
        except (OfflineMissError, RobotsDisallowedError, ForbiddenDomainError, httpx.HTTPError) as exc:
            entry["error"] = type(exc).__name__
            continue
        if res.status != 200 or not res.body.startswith(b"%PDF"):
            entry["error"] = f"HTTP {res.status} / PDF değil ({res.content_type})"
            continue
        try:
            sig = pdf_signature(res.body)
        except Exception as exc:  # noqa: BLE001 - broken PDF
            entry["error"] = f"PDF açılamadı: {type(exc).__name__}"
            continue
        entry["signature"] = sig
        entry["bytes"] = len(res.body)
        if len(kept) >= keep or sig["layout"] in layouts or len(res.body) > 15_000_000:
            entry["kept"] = False
            entry["skip"] = "aynı düzen zaten var / sınır" if len(res.body) <= 15_000_000 else "çok büyük"
            continue
        redacted, rep = redact_pdf(res.body, renew_id=str(rec["raw_ref"]["renew_id"]))
        entry["redaction"] = rep
        if rep["image_only_pages"]:
            entry["kept"] = False
            entry["error"] = "taranmış/görsel sayfa var (incelenmemiş): kişisel veri karartılamıyor, saklanmadı"
            continue
        if rep["leftovers"]:
            entry["kept"] = False
            entry["error"] = f"karartma sonrası kişisel veri kalıntısı: {rep['leftovers']}"
            continue
        layouts.add(sig["layout"])
        name = f"{rec['raw_ref']['renew_id']}_{sig['layout']}.pdf"
        pdf_dir.mkdir(parents=True, exist_ok=True)
        (pdf_dir / name).write_bytes(redacted)
        entry["kept"] = True
        entry["file"] = f"pdfs/{name}"
        kept.append(name)
    return kept


# =========================================================================== outputs


def choose_raw_samples(records: Mapping[str, dict[str, Any]], state: RunState,
                       kept_pdfs: list[str]) -> list[tuple[str, str]]:
    """Five representative cars: the kept-PDF cars first (JSON + PDF pairs for EXTRACT tests), then
    a clean P1 car, a hood-painted car (hard reject) and special codes, all with a detail page."""
    picks: list[tuple[str, str]] = []
    for name in kept_pdfs:  # '<renew_id>_<layout>.pdf'
        rid, layout = name[:-4].split("_", 1)
        if rid in records:
            picks.append((rid, f"pdf_{layout}"))
    with_detail = [rid for rid in state.details if rid in records]

    def take(tag: str, pred: Any) -> None:
        for rid in with_detail:
            if rid not in {p[0] for p in picks} and pred(records[rid]):
                picks.append((rid, tag))
                return

    def parts(rec: Mapping[str, Any]) -> dict[str, str]:
        return {p["part"]: p["status"] for p in rec.get("damage_parts") or []}

    take("p1_temiz", lambda r: r["raw_ref"]["naive"]["tier"] == "P1" and not r["raw_ref"]["naive"]["f5_hard_reject"]
         and all(s == "orijinal" for s in parts(r).values()) and r["tramer_tl"] is not None)
    take("kaput_boyali_ret", lambda r: parts(r).get("hood") in PAINT_OR_REPLACED)
    take("ozel_kod_4_6", lambda r: any(c in ("4", "6") for c in r["raw_ref"]["eksper_codes"].values()))
    take("boyali_degisen_tramer", lambda r: {"boyali", "degisen"} <= set(parts(r).values()) and (r["tramer_tl"] or 0) > 0)
    take("diger", lambda r: True)
    return picks[:5]


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> int:
    n = 0
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def load_city_distances(repo_root: Path) -> dict[str, int]:
    """Province -> km to Konya from config/cities.yaml (read-only; empty if unavailable)."""
    try:
        import yaml

        data = yaml.safe_load((repo_root / "config" / "cities.yaml").read_text(encoding="utf-8"))
        return {fold(c["name"]): int(c["distance_km"]) for c in data.get("cities", [])}
    except Exception:  # noqa: BLE001 - optional enrichment
        return {}


def build_summary(records: list[dict[str, Any]], state: RunState, fetcher: Fetcher, *, kept_pdfs: list[str],
                  distances: Mapping[str, int]) -> dict[str, Any]:
    def cnt(values: Iterable[Any], top: int | None = None) -> dict[str, int]:
        c = Counter(v if v is not None else "?" for v in values)
        return dict(c.most_common(top))

    total = len(records)
    in_band = [r for r in records if r["raw_ref"]["naive"]["f2"]]
    auto = [r for r in records if r["gearbox_type"] in AUTOMATIC_TYPES]
    nv = [r["raw_ref"]["naive"] for r in records]
    funnel_lenient = {
        "toplam": total,
        "f1_model_listesi": sum(1 for n in nv if n["f1"]),
        "f1_f2_fiyat_bandi": sum(1 for n in nv if n["f1"] and n["f2"]),
        "f1_f3_otomatik": sum(1 for n in nv if n["f1"] and n["f2"] and n["f3"]),
        "f1_f4_lpg_agir_hasar_yok": sum(1 for n in nv if n["pass_f1_f4"]),
    }
    funnel_strict = sum(1 for n in nv if n["pass_f1_f4_strict"])
    passers = [r for r in records if r["raw_ref"]["naive"]["pass_f1_f4"]]
    by_make_model_year: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(dict))
    mmy = Counter((r["make"] or "?", r["model"] or "?", str(r["model_year"] or "?")) for r in records)
    for (mk, md, yr), n in sorted(mmy.items()):
        by_make_model_year[mk][md][yr] = n
    prices = [r["price_tl"] for r in records if r["price_tl"]]
    discounts = []
    min_price_outliers = 0
    for r in records:
        pmin, p = r["raw_ref"].get("satisfiyatimin"), r["price_tl"]
        sane = sane_min_price(p, pmin)
        if sane is not None:
            discounts.append(1 - sane / p)
        elif pmin and p:
            min_price_outliers += 1
    hood = Counter(next((p["status"] for p in r["damage_parts"] or [] if p["part"] == "hood"), None) for r in passers)
    roof = Counter(next((p["status"] for p in r["damage_parts"] or [] if p["part"] == "roof"), None) for r in passers)
    clean = [r for r in passers if not r["raw_ref"]["naive"]["f5_hard_reject"]]

    def worked(r: Mapping[str, Any]) -> int:
        """Painted/replaced/unclear body panels (lamps and plain originals excluded)."""
        return sum(1 for p in r["damage_parts"] or [] if p["part"] in EKSPER_PARTS.values() and p["status"] != "orijinal")

    # best first: tier, then fewest worked panels, then reachable with <=2 % discount, then price
    candidates = sorted(clean, key=lambda r: ({"P1": 0, "P2": 1}.get(r["raw_ref"]["naive"]["tier"], 2), worked(r),
                                              not r["raw_ref"]["naive"]["reachable_with_2pct"], r["price_tl"] or 0))

    def cand_row(r: Mapping[str, Any]) -> dict[str, Any]:
        parts = Counter(p["status"] for p in r["damage_parts"] or [] if p["part"] in EKSPER_PARTS.values())
        city_km = distances.get(fold(r["city"])) if r["city"] else None
        return {
            "renew_id": r["raw_ref"]["renew_id"], "url": r["url"], "title": r["title"], "year": r["model_year"],
            "km": r["km"], "price_tl": r["price_tl"],
            "min_price_tl": sane_min_price(r["price_tl"], r["raw_ref"].get("satisfiyatimin")),
            "tier": r["raw_ref"]["naive"]["tier"], "gearbox_type": r["gearbox_type"], "city": r["city"],
            "km_to_konya": city_km, "tramer_tl": r["tramer_tl"], "damage_count": r["damage_count"],
            "acquired": r["raw_ref"].get("alissekli"),
            "worked_panels": worked(r),
            "panels": {k: v for k, v in parts.items() if k != "orijinal"},
            "questions": r["raw_ref"]["naive"]["f5_questions"],
            "reachable_with_2pct": r["raw_ref"]["naive"]["reachable_with_2pct"],
            "report_pdf": bool(r["report_pdf_url"]),
        }

    code_counts: Counter[str] = Counter()
    lamp_counts: Counter[str] = Counter()
    for r in records:
        for key, code in r["raw_ref"]["eksper_codes"].items():
            (lamp_counts if key in LAMP_PARTS else code_counts)[str(code)] += 1
    site_count = state.list_meta.get("carCount")
    return {
        "snapshot": {
            "source": SOURCE, "date": SNAPSHOT_DATE, "generated_at": now_tr().isoformat(timespec="seconds"),
            "site_car_count": site_count, "cars_collected": total,
            "coverage": round(total / site_count, 3) if site_count else None,
            "list_pages": len(state.list_pages), "detail_pages_parsed": len(state.details),
            "detail_plan": len(state.detail_plan), "requests_total": fetcher.total_requests,
            "requests_by_kind": dict(fetcher.prior_by_kind + fetcher.by_kind),
            "stop_reason": state.stop_reason, "pdfs_kept": kept_pdfs,
        },
        "rules": {"price_band_tl": [PRICE_MIN_TL, PRICE_MAX_TL], "budget_after_negotiation_tl": BUDGET_AFTER_NEGOTIATION_TL,
                  "reachable_ask_tl_with_2pct": REACHABLE_ASK_TL},
        "by_make": cnt(r["make"] for r in records),
        "by_make_model": cnt(f"{r['make']} {r['model']}" for r in records),
        "by_year": dict(sorted(cnt(r["model_year"] for r in records).items())),
        "by_make_model_year": {mk: dict(v) for mk, v in by_make_model_year.items()},
        "by_fuel": cnt(r["fuel"] for r in records),
        "by_gearbox_raw": cnt(r["gearbox_raw"] for r in records),
        "by_gearbox_type": cnt(r["gearbox_type"] for r in records),
        "gearbox_basis_top": cnt((r["raw_ref"]["gearbox_basis"] for r in records), 25),
        "by_body": cnt(r["body"] for r in records),
        "by_city": cnt(r["city"] for r in records),
        "by_tier": cnt(n["tier"] for n in nv),
        "price": {
            "min": min(prices) if prices else None, "median": int(statistics.median(prices)) if prices else None,
            "max": max(prices) if prices else None,
            "in_band": len(in_band),
            "in_band_automatic": sum(1 for r in in_band if r["gearbox_type"] in AUTOMATIC_TYPES),
            "in_band_automatic_or_unknown": sum(1 for r in in_band if r["raw_ref"]["naive"]["f3"]),
            "below_band": sum(1 for p in prices if p < PRICE_MIN_TL), "above_band": sum(1 for p in prices if p > PRICE_MAX_TL),
        },
        "automatic": {"strict": len(auto), "unknown": sum(1 for r in records if r["gearbox_type"] == "unknown"),
                      "manual": sum(1 for r in records if r["gearbox_type"] == "manual"),
                      "amt": sum(1 for r in records if r["gearbox_type"] == "amt")},
        "naive_funnel": funnel_lenient,
        "naive_pass_f1_f4_strict_gearbox": funnel_strict,
        "naive_f1_f4_by_tier": cnt(r["raw_ref"]["naive"]["tier"] for r in passers),
        "naive_f1_f4_by_model": cnt(f"{r['make']} {r['model']}" for r in passers),
        "f5_preview_for_f1_f4": {
            "hood": cnt(hood.elements()), "roof": cnt(roof.elements()),
            "hard_reject": sum(1 for r in passers if r["raw_ref"]["naive"]["f5_hard_reject"]),
            "no_hard_reject": len(clean),
            "no_hard_reject_reachable_2pct": sum(1 for r in clean if r["raw_ref"]["naive"]["reachable_with_2pct"]),
            "tramer_unknown": sum(1 for r in passers if r["tramer_tl"] is None),
            "with_report_pdf": sum(1 for r in passers if r["report_pdf_url"]),
            "in_konya": sum(1 for r in passers if fold(r["city"]) == "konya"),
            "within_300_km_of_konya": sum(1 for r in passers if (distances.get(fold(r["city"])) or 9999) <= 300),
            "acquired": cnt((r["raw_ref"].get("alissekli") for r in passers), 10),
        },
        "hidden_min_price": {
            "rows_with_value": sum(1 for r in records if r["raw_ref"].get("satisfiyatimin")),
            "implausible_ignored": min_price_outliers,
            "below_price": sum(1 for d in discounts if d > 0),
            "min_price_reaches_budget": sum(
                1 for r in records if r["raw_ref"]["naive"]["pass_f1_f4"]
                and (sane_min_price(r["price_tl"], r["raw_ref"].get("satisfiyatimin")) or 10**9) <= BUDGET_AFTER_NEGOTIATION_TL),
            "discount_median_pct": round(100 * statistics.median([d for d in discounts if d > 0]), 2) if any(d > 0 for d in discounts) else None,
            "discount_max_pct": round(100 * max(discounts), 2) if discounts else None,
        },
        "data_quality": {
            "tramer_null": sum(1 for r in records if r["tramer_tl"] is None),
            "tramer_zero": sum(1 for r in records if r["tramer_tl"] == 0),
            "tramer_decimal": sum(1 for r in records if isinstance(r["raw_ref"]["hasartutari_raw"], str) and "." in r["raw_ref"]["hasartutari_raw"]),
            "damage_count_null": sum(1 for r in records if r["damage_count"] is None),
            "report_pdf_url": sum(1 for r in records if r["report_pdf_url"]),
            "rehin_true": sum(1 for r in records if (r["lien_flags"] or {}).get("rehin")),
            "haciz_true": sum(1 for r in records if (r["lien_flags"] or {}).get("haciz")),
            "inspection_findings_nonempty": sum(1 for r in records if r["raw_ref"]["inspection_findings"]),
            "plate_missing": sum(1 for r in records if not r["plate"]),
            "body_codes": dict(code_counts.most_common()), "lamp_codes": dict(lamp_counts.most_common()),
            "alissekli": cnt((r["raw_ref"]["alissekli"] for r in records), 15),
            "warranty_package": cnt(((r["warranty"] or {}).get("package") for r in records)),
            "list_vs_detail_diffs": dict(state.diffs.most_common(30)),
        },
        "site_facets": {k: (v if not isinstance(v, list) else {str(x.get("label") or x.get("val")): x.get("count") for x in v[:40]})
                        for k, v in (state.list_meta.get("sidebarFacets") or {}).items() if k in ("marka", "yakit", "vites", "binekticari", "kasatipi", "sehir")},
        "candidates_top": [cand_row(r) for r in candidates[:30]],
    }


# =========================================================================== main


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Renew Türkiye pazar görüntüsü (tek seferlik araştırma betiği)")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument("--cache-dir", type=Path, default=None, help="yanıt önbelleği (repo dışında tutun)")
    p.add_argument("--max-requests", type=int, default=DEFAULT_MAX_REQUESTS)
    p.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    p.add_argument("--max-list-pages", type=int, default=None)
    p.add_argument("--max-details", type=int, default=None)
    p.add_argument("--pdf-candidates", type=int, default=6, help="indirilecek en fazla ekspertiz PDF sayısı")
    p.add_argument("--pdfs", type=int, default=3, help="saklanacak en fazla PDF sayısı")
    p.add_argument("--no-pdfs", action="store_true")
    p.add_argument("--no-details", action="store_true")
    p.add_argument("--offline", action="store_true", help="yalnız önbellek, ağ yok")
    p.add_argument("--probe", action="append", default=[], help="yalnız bu adresleri al (keşif), sonra çık")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    args = parse_args(argv)
    interval = max(MIN_INTERVAL_S, float(args.interval))
    client = None if args.offline else make_client(min_interval_s=interval, timeout=30.0)
    fetcher = Fetcher(client, cache_dir=args.cache_dir, max_requests=args.max_requests, offline=args.offline,
                      interval_s=interval)
    state = RunState()
    out_dir: Path = args.out
    try:
        if args.probe:
            for url in args.probe:
                res = fetcher.get(url, kind="probe", expect="__remixContext" if "renewturkiye" in url else None)
                print(res.status, len(res.body), res.content_type, "cache" if res.from_cache else "net", url)
            print("requests_total", fetcher.total_requests)
            return 0
        reserve_pdf = 0 if args.no_pdfs else args.pdf_candidates + 1  # +1: robots.txt of the PDF host
        try:
            discover_sitemap(fetcher, state)
        except StopRun as exc:
            state.stop_reason = str(exc)
        if state.stop_reason is None:
            crawl_lists(fetcher, state, sort=LIST_SORT, max_pages=args.max_list_pages)
            site_count = to_int(state.list_meta.get("carCount")) or 0
            if state.stop_reason is None and site_count and len(state.rows) < 0.97 * site_count:
                crawl_lists(fetcher, state, sort=LIST_SORT_FALLBACK, max_pages=args.max_list_pages)
        sitemap_lastmod = dict(state.sitemap_ilan)
        url_of = lambda rid: state.links.get(rid) or slugify_title(  # noqa: E731
            str(state.rows[rid].get("marka", "")), str(state.rows[rid].get("model", "")),
            str(state.rows[rid].get("versiyon", "")), rid)
        base_records = {rid: build_record(row, url=url_of(rid), lastmod=sitemap_lastmod.get(url_of(rid)), data_from="list")
                        for rid, row in state.rows.items()}
        state.detail_plan = plan_details(state, base_records)
        if not args.no_details and state.stop_reason is None:
            fetch_details(fetcher, state, state.detail_plan, reserve=reserve_pdf, max_details=args.max_details)
        records: dict[str, dict[str, Any]] = {}
        for rid, row in state.rows.items():
            detail = state.details.get(rid)
            flat = merge_rows(row, detail, state.diffs)
            records[rid] = build_record(flat, url=url_of(rid), lastmod=sitemap_lastmod.get(url_of(rid)),
                                        data_from="list+detail" if detail else "list")
        kept_pdfs: list[str] = []
        if not args.no_pdfs and (state.stop_reason is None or "istek sınırı" in (state.stop_reason or "")):
            kept_pdfs = pdf_step(fetcher, state, records, out_dir, candidates=args.pdf_candidates, keep=args.pdfs)
    finally:
        if client is not None:
            client.close()
    write_outputs(out_dir, state, fetcher, records, kept_pdfs)
    return 0


def write_outputs(out_dir: Path, state: RunState, fetcher: Fetcher, records: dict[str, dict[str, Any]],
                  kept_pdfs: list[str]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(exist_ok=True)
    for old in raw_dir.glob("*.json"):
        old.unlink()
    for rid, tag in choose_raw_samples(records, state, kept_pdfs):
        name = f"{rid}_{tag}.json"
        sample = {
            "url": records[rid]["url"], "renew_id": rid, "tag": tag, "snapshot": SNAPSHOT_DATE,
            "note": "KVKK: telefon/personel/motor no alanları silindi; foto listeleri kısaltıldı",
            "list_row": scrub(trim_photos(state.rows.get(rid, {}))),
            "detail_car": state.detail_raw.get(rid),
            "detail_meta": state.detail_meta.get(rid),
            "detail_relatedcars_count": state.related_ids.get(rid),
            "record": records[rid],
        }
        (raw_dir / name).write_text(json.dumps(sample, ensure_ascii=False, indent=1), encoding="utf-8")
        records[rid]["raw_ref"]["raw_file"] = f"raw/{name}"
    ordered = sorted(records.values(), key=lambda r: -int(r["raw_ref"]["renew_id"] or 0))
    write_jsonl(out_dir / "listings.jsonl", ordered)
    write_jsonl(out_dir / "sitemap_entries.jsonl",
                ({"url": u, "lastmod": m, "renew_id": (re.search(r"-(\d+)$", u) or [None, None])[1]} for u, m in state.sitemap_ilan))
    repo_root = Path(__file__).resolve().parents[2]
    summary = build_summary(list(records.values()), state, fetcher, kept_pdfs=kept_pdfs,
                            distances=load_city_distances(repo_root))
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "run_log.json").write_text(json.dumps({
        "list_pages": state.list_pages, "sitemap_kinds": dict(state.sitemap_kinds),
        "sitemap_lastmods": dict(state.sitemap_lastmods), "detail_plan": len(state.detail_plan),
        "details_parsed": len(state.details), "gone": state.gone, "parse_errors": state.parse_errors[:50],
        "fetch_errors": fetcher.errors[:50], "status_counts": {str(k): v for k, v in fetcher.status_counts.items()},
        "requests_total": fetcher.total_requests, "requests_this_run": fetcher.network_requests,
        "requests_by_kind": dict(fetcher.prior_by_kind + fetcher.by_kind), "cache_hits": fetcher.cache_hits,
        "bytes_downloaded": fetcher.bytes_downloaded, "stop_reason": state.stop_reason,
        "related_ids_seen": len(state.related_seen), "row_seen_multi": sum(1 for v in state.row_seen.values() if v > 1),
        "detail_keys": dict(state.detail_keys), "list_keys": dict(state.list_keys), "pdf_report": state.pdf_report,
        "robots": fetcher.robots_text,
    }, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(summary["snapshot"], ensure_ascii=False, indent=1))
    print("funnel", json.dumps(summary["naive_funnel"], ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
