#!/usr/bin/env python3
"""Otokoç İkinci El market snapshot (Kelepir Radar, task M3).

Polite one-off crawl of https://www.otokocikinciel.com:

1. ``robots.txt``: the ``User-agent: *`` group is enforced for every URL we request.
2. ``/sitemap/adverts.xml``: every advert URL (no ``<lastmod>`` on this site).
3. List pages ``/ikinci-el?page=N`` (15 cards each). Every card carries price, model year, km,
   fuel, gearbox, colour, city, warranty and the advert title, so 78 requests give a census of
   the whole inventory.
4. Detail pages ``/ilan/...`` for in-scope cars, prioritised by price band and gearbox: plate,
   part-level "Boya/Değişim Özeti" diagram (SVG ``aria-label="Part: Status"``), expertise
   ``appearances`` (incl. micro damage), registration type, last service.
5. Outputs: ``listings.jsonl``, ``summary.json``, ``notes.md``, ``raw/`` (5 sanitized cars),
   ``pdfs/`` (inspection-report PDFs, if the site links any).

All HTTP goes through ``kelepir.net.http.make_client`` (sahibinden/arabam denylist, per-host
pacing). Personal data (staff and private-seller names, masked phones) is never written;
SAS signatures of expertise-photo URLs are stripped.

Usage (PowerShell, repo root)::

    .\\.venv\\Scripts\\python.exe scripts\\market\\otokoc_snapshot.py `
        --out samples\\market\\2026-11-29\\otokoc --cache-dir <scratch>\\otokoc_cache

``--cache-dir`` keeps fetched pages (they contain personal data: use a scratch folder and delete
it afterwards) so the parser can be re-run with ``--offline`` without new requests.
"""

from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import html as htmllib
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# =========================================================================== constants

BASE = "https://www.otokocikinciel.com"
ROBOTS_URL = f"{BASE}/robots.txt"
SITEMAP_URL = f"{BASE}/sitemap/adverts.xml"
LIST_URL = f"{BASE}/ikinci-el"
SOURCE = "otokoc"
SNAPSHOT_DATE = "2026-11-29"
TR_TZ = timezone(timedelta(hours=3))  # Turkey: fixed UTC+3 since 2016

PRICE_MIN = 950_000  # F2 band (spec 0)
PRICE_MAX = 1_300_000
NEAR_MIN = 850_000  # widened band used only to prioritise detail fetches
NEAR_MAX = 1_450_000

RECORD_KEYS: tuple[str, ...] = (
    "source", "url", "lastmod", "title", "make", "model", "version", "model_year", "km", "price_tl",
    "gearbox_raw", "gearbox_type", "fuel", "body", "color", "city", "dealer", "plate", "damage_parts",
    "tramer_tl", "damage_count", "heavy_damage", "lien_flags", "report_pdf_url", "warranty", "raw_ref",
)
AUTO_TYPES = frozenset({"torque_converter", "cvt", "dct", "hybrid_ecvt"})

IN_SCOPE_MAKES: dict[str, str] = {  # folded make -> canonical name (task M3 scope)
    "toyota": "Toyota", "renault": "Renault", "fiat": "Fiat", "honda": "Honda", "hyundai": "Hyundai",
    "kia": "Kia", "volkswagen": "Volkswagen", "vw": "Volkswagen", "skoda": "Skoda", "seat": "Seat",
    "suzuki": "Suzuki", "nissan": "Nissan", "dacia": "Dacia", "ford": "Ford", "opel": "Opel",
    "peugeot": "Peugeot", "citroen": "Citroen",
}
OTHER_MAKES: dict[str, str] = {
    "bmw": "BMW", "mercedes": "Mercedes-Benz", "mercedes-benz": "Mercedes-Benz", "audi": "Audi",
    "volvo": "Volvo", "mg": "MG", "jeep": "Jeep", "byd": "BYD", "alfa romeo": "Alfa Romeo",
    "alfa-romeo": "Alfa Romeo", "chevrolet": "Chevrolet", "mini": "MINI", "chery": "Chery",
    "land rover": "Land Rover", "land-rover": "Land Rover", "subaru": "Subaru", "tesla": "Tesla",
    "iveco": "Iveco", "jaecoo": "Jaecoo", "ds": "DS", "cupra": "Cupra", "lexus": "Lexus",
    "mitsubishi": "Mitsubishi", "togg": "Togg", "bmc": "BMC", "isuzu": "Isuzu", "porsche": "Porsche",
    "mazda": "Mazda", "omoda": "Omoda", "leapmotor": "Leapmotor", "skywell": "Skywell",
}
MULTIWORD_MAKE_SLUGS = ("alfa-romeo", "land-rover", "mercedes-benz", "aston-martin", "rolls-royce")

# Slug body tokens -> normalized body (same vocabulary as scripts/market/renew_snapshot.py).
BODY_SLUGS: dict[str, str | None] = {
    "yandan-yuklemeli-kasa": "pickup", "pencereli-van": "van", "sasi-kabin": "van", "pick-up": "pickup",
    "station-wagon": "station_wagon", "sedan": "sedan", "hatchback": "hatchback", "suv": "suv",
    "crossover": "crossover", "kombi": "van", "minivan": "mpv", "panelvan": "van", "camlivan": "van",
    "vagon": "station_wagon", "coupe": "coupe", "cabriolet": "cabrio", "roadster": "cabrio",
    "minibus": "van", "midibus": "van", "quadricycle": None, "kamyonet": "van", "kamyon": "van",
}
LCV_BODY_SLUGS = frozenset({"yandan-yuklemeli-kasa", "pencereli-van", "sasi-kabin", "pick-up", "kombi",
                            "panelvan", "camlivan", "minibus", "midibus", "quadricycle", "kamyonet", "kamyon"})
# Light-commercial model names (plan: "hafif ticariler" = Asla), matched on folded model names.
LCV_MODELS = frozenset({
    "doblo", "fiorino", "ducato", "scudo", "qubo", "talento", "transit", "tourneo", "tourneo courier",
    "tourneo connect", "tourneo custom", "transit courier", "transit connect", "transit custom", "ranger",
    "kangoo", "trafic", "master", "express", "berlingo", "jumpy", "jumper", "nemo", "partner", "rifter",
    "expert", "boxer", "bipper", "caddy", "transporter", "caravelle", "multivan", "crafter", "amarok",
    "combo", "vivaro", "movano", "proace", "proace city", "proace verso", "hilux", "hiace", "navara",
    "nv200", "nv300", "nv400", "primastar", "interstar", "dokker", "citan", "vito", "sprinter", "daily",
    "h350", "h-1", "starex", "bongo", "porter", "l200", "d-max", "levend",
})
BODY_DISPLAY: dict[str, str] = {
    "sedan": "sedan", "hatchback": "hatchback", "hb": "hatchback", "suv": "suv", "crossover": "crossover",
    "station wagon": "station_wagon", "stationwagon": "station_wagon", "sw": "station_wagon",
    "vagon": "station_wagon", "estate": "station_wagon", "mpv": "mpv", "minivan": "mpv", "coupe": "coupe",
    "cabrio": "cabrio", "cabriolet": "cabrio", "roadster": "cabrio", "pick-up": "pickup", "pickup": "pickup",
    "panelvan": "van", "van": "van", "kombi": "van", "camlivan": "van",
}

# Part-status vocabulary (folded label -> schema status). "Belirtilmemiş" = unknown, never clean.
STATUS_MAP: dict[str, str] = {
    "orijinal": "orijinal", "original": "orijinal",
    "boyali": "boyali", "boyanmis": "boyali", "painted": "boyali",
    "lokal boyali": "lokal_boyali", "lokal boyanmis": "lokal_boyali", "local painted": "lokal_boyali",
    "degisen": "degisen", "degisen parca": "degisen", "degismis": "degisen", "replaced": "degisen",
    "sokulup takilmis": "sokulup_takilmis", "sokulup takilan": "sokulup_takilmis",
    "sokulup takilmis parca": "sokulup_takilmis", "sok tak": "sokulup_takilmis",
    "belirtilmemis": "belirtilmemis", "unspecified": "belirtilmemis",
}
SEVERITY = {"belirtilmemis": 0, "orijinal": 1, "sokulup_takilmis": 2, "lokal_boyali": 3, "boyali": 4, "degisen": 5}
# The 13 parts of the site's "Boya/Değişim Özeti" SVG, in page order.
DIAGRAM_PARTS = ("Ön Tampon", "Sol Arka Kapı", "Sol Ön Kapı", "Sol Arka Çamurluk", "Sol Ön Çamurluk", "Sağ Ön Çamurluk",
                 "Sağ Arka Kapı", "Sağ Ön Kapı", "Sağ Arka Çamurluk", "Motor Kaputu", "Bagaj Kaputu", "Tavan",
                 "Arka Tampon")
PART_SYNONYMS = {"bagajkapagi": "bagajkaputu", "motorkapagi": "motorkaputu", "kaput": "motorkaputu"}
# Shown instead of the SVG when the expertise has no paint/replacement record (folded text).
ALL_ORIGINAL_MARKERS = ("tum parcalar orijinaldir", "degisen parca kaydi bulunmamaktadir")
NON_ORIGINAL = frozenset({"boyali", "lokal_boyali", "degisen", "sokulup_takilmis"})
STRUCTURAL_HINTS = ("direk", "sutun", "podye", "sasi", "marspiyel", "havuz", "tavan", "gogus", "taban")

CHALLENGE_MARKERS = ("cf-chl", "challenge-platform", "just a moment...", "cf_chl_opt", "attention required!")
SAS_RE = re.compile(r"(https://[a-z0-9.-]*blob\.core\.windows\.net/[^\s\"'<>?\\]+)\?(?:[^\s\"'<>\\]|\\u0026|&amp;)*",
                    re.I)

# =========================================================================== text helpers

_FOLD = str.maketrans("ıİşŞğĞçÇöÖüÜâÂîÎûÛ", "iIsSgGcCoOuUaAiIuU")


def fold(text: Any) -> str:
    """Turkish-folded lower-case text (matching only)."""
    return str(text or "").translate(_FOLD).lower()


def fold_upper(text: Any) -> str:
    return str(text or "").translate(_FOLD).upper()


def clean_str(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text or text in ("$undefined", "null", "None", "-"):
        return None
    return text


def to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value)) if math.isfinite(value) else None
    digits = re.sub(r"\D", "", str(value))
    return int(digits) if digits else None


def parse_dt(value: Any) -> str | None:
    """ISO text -> ISO 8601 in Europe/Istanbul (+03:00). Naive values are treated as UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.year < 2000:  # "0001-01-01T00:00:00" placeholders
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(TR_TZ).isoformat(timespec="seconds")


def now_tr() -> str:
    return datetime.now(TR_TZ).isoformat(timespec="seconds")


def tokens_text(*parts: Any) -> str:
    """Upper-case folded text for token regexes ('1,6' -> '1.6')."""
    text = fold_upper(" ".join(str(p) for p in parts if p))
    text = text.replace("_", " ")
    text = re.sub(r"(\d),(\d)", r"\1.\2", text)
    return re.sub(r"\s+", " ", text).strip()


def split_camel(name: str) -> str:
    """'SağArkaÇamurluk' -> 'Sağ Arka Çamurluk' (already spaced names are only trimmed)."""
    name = re.sub(r"\s+", " ", name or "").strip()
    if " " in name:
        return name
    return re.sub(r"(?<=[a-zçğıöşü])(?=[A-ZÇĞİÖŞÜ])", " ", name)


def part_key(name: str) -> str:
    key = re.sub(r"[^a-z0-9]", "", fold(name))
    return PART_SYNONYMS.get(key, key)


def canonical_make(value: Any) -> str | None:
    text = clean_str(value)
    if not text:
        return None
    key = fold(text).replace("_", " ").strip()
    if key in IN_SCOPE_MAKES:
        return IN_SCOPE_MAKES[key]
    if key in OTHER_MAKES:
        return OTHER_MAKES[key]
    return " ".join(w.capitalize() for w in key.split())


def model_display(value: Any) -> str | None:
    """'COROLLA' -> 'Corolla', 'C-HR' stays, 'I20' -> 'i20', 'X-TRAIL' -> 'X-Trail'."""
    text = clean_str(value)
    if not text:
        return None
    words = []
    for word in text.split(" "):
        upper = fold_upper(word)
        if re.fullmatch(r"I\d{2}", upper):
            words.append("i" + upper[1:])
            continue
        if any(ch.isdigit() for ch in word):
            words.append(word.upper())
            continue
        parts = [p.upper() if len(p) <= 2 else p[:1].upper() + p[1:].lower() for p in word.split("-")]
        words.append("-".join(parts))
    return " ".join(words)


def scrub_phones(text: str | None) -> str | None:
    """Mask Turkish phone numbers in free text (titles typed by private sellers)."""
    if not text:
        return text
    return re.sub(r"(?:\+?90[\s-]?)?0?\s?5\d{2}[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}", "[tel-silindi]", text)


# =========================================================================== robots.txt


def _robots_regex(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    body = re.escape(pattern[:-1] if anchored else pattern).replace(r"\*", ".*")
    return re.compile(body + ("$" if anchored else ""))


@dataclass
class Robots:
    """Google-style robots rules for one agent group (longest match wins, Allow wins ties)."""

    rules: list[tuple[bool, str]] = field(default_factory=list)

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: tuple[int, bool] | None = None
        for allow, pattern in self.rules:
            if _robots_regex(pattern).match(path):
                candidate = (len(pattern), allow)
                if best is None or candidate[0] > best[0] or (candidate[0] == best[0] and allow):
                    best = candidate
        return True if best is None else best[1]


def parse_robots(text: str, agent_token: str = "kelepirradar") -> Robots:
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[bool, str]] = []
    last_was_agent = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (s.strip() for s in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not last_was_agent and (agents or rules):
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
            last_was_agent = True
            continue
        last_was_agent = False
        if key in ("allow", "disallow") and value:
            rules.append((key == "allow", value))
    if agents or rules:
        groups.append((agents, rules))
    for names, group_rules in groups:
        if any(agent_token in name for name in names if name != "*"):
            return Robots(group_rules)
    merged: list[tuple[bool, str]] = []
    for names, group_rules in groups:
        if "*" in names:
            merged.extend(group_rules)
    return Robots(merged)


# =========================================================================== HTTP (guarded, cached, counted)


class BudgetExceeded(RuntimeError):
    pass


class ChallengeDetected(RuntimeError):
    pass


class RobotsDisallowed(RuntimeError):
    pass


@dataclass
class Page:
    url: str
    status: int
    text: str
    from_cache: bool
    fetched_at: str


class Fetcher:
    """Sequential GETs through kelepir.net.http.make_client with a hard request budget."""

    def __init__(self, *, max_requests: int, min_interval: float, cache_dir: Path | None, offline: bool,
                 timeout: float = 30.0) -> None:
        self.max_requests = max_requests
        self.min_interval = min_interval
        self.cache_dir = cache_dir
        self.offline = offline
        self.timeout = timeout
        self.robots: Robots | None = None
        self.count = 0  # network requests incl. redirect hops
        self.cache_hits = 0
        self.by_kind: Counter[str] = Counter()
        self.statuses: Counter[str] = Counter()
        self.log: list[dict[str, Any]] = []
        self._client: Any = None
        self._log_path: Path | None = None
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)
            # Persistent request log: the cap holds across runs that share the cache (census run + detail run).
            self._log_path = cache_dir / "requests.jsonl"
            if self._log_path.exists():
                for line in self._log_path.read_text(encoding="utf-8").splitlines():
                    entry = json.loads(line)
                    self.log.append(entry)
                    self.count += int(entry.get("hops", 1))
                    self.by_kind[entry.get("kind", "?")] += 1
                    if "status" in entry:
                        self.statuses[str(entry["status"])] += 1

    def _append_log(self, entry: dict[str, Any]) -> None:
        self.log.append(entry)
        if self._log_path is not None:
            with self._log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ cache
    def _cache_paths(self, url: str) -> tuple[Path, Path] | None:
        if not self.cache_dir:
            return None
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"{key}.gz", self.cache_dir / f"{key}.json"

    def cached(self, url: str) -> Page | None:
        paths = self._cache_paths(url)
        if not paths or not paths[0].exists() or not paths[1].exists():
            return None
        meta = json.loads(paths[1].read_text(encoding="utf-8"))
        text = gzip.decompress(paths[0].read_bytes()).decode("utf-8", errors="replace")
        return Page(url=url, status=int(meta.get("status", 200)), text=text, from_cache=True,
                    fetched_at=meta.get("fetched_at") or now_tr())

    def store(self, page: Page) -> None:
        paths = self._cache_paths(page.url)
        if not paths or page.status != 200:
            return
        paths[0].write_bytes(gzip.compress(page.text.encode("utf-8")))
        paths[1].write_text(json.dumps({"url": page.url, "status": page.status, "fetched_at": page.fetched_at}),
                            encoding="utf-8")

    def seed(self, url: str, path: Path) -> None:
        """Put an earlier (exploration) download into the cache so it is not fetched again."""
        stamp = datetime.fromtimestamp(path.stat().st_mtime, TR_TZ).isoformat(timespec="seconds")
        self.store(Page(url=url, status=200, text=path.read_text(encoding="utf-8", errors="replace"),
                        from_cache=False, fetched_at=stamp))

    # ------------------------------------------------------------------ network
    def _client_lazy(self) -> Any:
        if self._client is None:
            from kelepir.net.http import make_client  # stable shared client (denylist + pacing)

            def _count(_request: Any) -> None:
                self.count += 1

            self._client = make_client(min_interval_s=self.min_interval, timeout=self.timeout,
                                       event_hooks={"request": [_count]},
                                       headers={"Accept-Language": "tr-TR,tr;q=0.9"})
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def remaining(self) -> int:
        return self.max_requests - self.count

    def get(self, url: str, *, kind: str, check_robots: bool = True) -> Page:
        if check_robots and self.robots is not None and not self.robots.allowed(url):
            raise RobotsDisallowed(url)
        hit = self.cached(url)
        if hit is not None:
            self.cache_hits += 1
            return hit
        if self.offline:
            raise BudgetExceeded(f"offline and not cached: {url}")
        if self.count + 1 > self.max_requests:
            raise BudgetExceeded(f"budget {self.max_requests} reached")
        client = self._client_lazy()
        attempt = 0
        while True:
            attempt += 1
            started = time.monotonic()
            before = self.count
            try:
                response = client.get(url)
            except Exception as exc:  # network error: one polite retry
                self._append_log({"url": url, "kind": kind, "error": type(exc).__name__,
                                  "hops": max(1, self.count - before), "at": now_tr()})
                if attempt >= 2 or self.count + 1 > self.max_requests:
                    raise
                time.sleep(10)
                continue
            elapsed = round(time.monotonic() - started, 2)
            body = response.text
            self.by_kind[kind] += 1
            self.statuses[str(response.status_code)] += 1
            self._append_log({"url": url, "kind": kind, "status": response.status_code, "s": elapsed,
                              "bytes": len(response.content), "hops": max(1, self.count - before), "at": now_tr()})
            if looks_like_challenge(response.status_code, response.headers, body):
                raise ChallengeDetected(f"{response.status_code} {url}")
            if response.status_code >= 500 and attempt < 2 and self.count + 1 <= self.max_requests:
                time.sleep(10)
                continue
            page = Page(url=url, status=response.status_code, text=body, from_cache=False, fetched_at=now_tr())
            self.store(page)
            return page


def looks_like_challenge(status: int, headers: Mapping[str, str], body: str) -> bool:
    """Bot-challenge / blocking signals. Any of them stops the crawl (never bypassed)."""
    if str(headers.get("cf-mitigated", "")).lower() == "challenge":
        return True
    if status in (403, 429, 503):
        return True
    if status == 200 and "self.__next_f" not in body and "<urlset" not in body and "User-agent" not in body:
        head = body[:20000].lower()
        return any(marker in head for marker in CHALLENGE_MARKERS)
    return False


# =========================================================================== sitemap + slug


def parse_sitemap(xml_text: str) -> list[tuple[str, str | None]]:
    """Regex sitemap parser (no XML entity expansion): [(loc, lastmod)] in document order."""
    out: list[tuple[str, str | None]] = []
    for block in re.findall(r"<url>(.*?)</url>", xml_text, flags=re.S | re.I):
        loc = re.search(r"<loc>\s*(.*?)\s*</loc>", block, flags=re.S | re.I)
        if not loc:
            continue
        lastmod = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", block, flags=re.S | re.I)
        out.append((htmllib.unescape(loc.group(1)), lastmod.group(1) if lastmod else None))
    return out


_BODY_SLUGS_SORTED = sorted(BODY_SLUGS, key=len, reverse=True)


def parse_slug(url: str) -> dict[str, Any] | None:
    match = re.search(r"/ilan/vasita-(.+)-(\d+)/?$", urlsplit(url).path)
    if not match:
        return None
    rest, advert_no = match.group(1), match.group(2)
    body_slug = None
    for candidate in _BODY_SLUGS_SORTED:
        if rest.startswith(candidate + "-"):
            body_slug, rest = candidate, rest[len(candidate) + 1:]
            break
    make_slug = rest.split("-", 1)[0] if rest else None
    for multi in MULTIWORD_MAKE_SLUGS:
        if rest.startswith(multi + "-"):
            make_slug = multi
    return {"advert_no": advert_no, "body_slug": body_slug, "make_slug": make_slug, "rest": rest}


# =========================================================================== Next.js flight (RSC) helpers

_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,\s*("(?:[^"\\]|\\.)*")\]\)')


def extract_flight(html_text: str) -> str:
    """Concatenate the RSC payload strings pushed by the App Router page."""
    out = []
    for chunk in _PUSH_RE.findall(html_text):
        try:
            out.append(json.loads(chunk))
        except json.JSONDecodeError:
            continue
    return "".join(out)


def _match_end(text: str, start: int) -> int:
    """Index after the JSON object/array starting at ``start`` (string-aware bracket match)."""
    depth = 0
    in_str = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 0:
                return idx + 1
    return -1


def json_values(text: str, key: str) -> list[Any]:
    """All JSON values of ``"key":`` in ``text`` (objects/arrays parsed; string refs returned as-is)."""
    out: list[Any] = []
    for match in re.finditer(re.escape(f'"{key}":'), text):
        pos = match.end()
        if pos >= len(text):
            continue
        ch = text[pos]
        if ch in "[{":
            end = _match_end(text, pos)
            if end < 0:
                continue
            try:
                out.append(json.loads(text[pos:end]))
            except json.JSONDecodeError:
                continue
        elif ch == '"':
            end = re.match(r'"((?:[^"\\]|\\.)*)"', text[pos:])
            if end:
                try:
                    out.append(json.loads(end.group(0)))
                except json.JSONDecodeError:
                    pass
    return out


def rsc_rows(flight: str) -> dict[str, str]:
    """Split the flight into rows ``id -> payload`` (handles ``T<len>,`` text rows by UTF-8 length)."""
    data = flight.encode("utf-8")
    rows: dict[str, str] = {}
    pos, size = 0, len(data)
    while pos < size:
        colon = data.find(b":", pos)
        if colon < 0:
            break
        rid = data[pos:colon].decode("ascii", "replace")
        if not re.fullmatch(r"[0-9a-f]{1,6}", rid):
            nl = data.find(b"\n", pos)
            if nl < 0:
                break
            pos = nl + 1
            continue
        if data[colon + 1:colon + 2] == b"T":
            comma = data.find(b",", colon + 2)
            try:
                length = int(data[colon + 2:comma], 16)
            except ValueError:
                break
            rows[rid] = data[comma + 1:comma + 1 + length].decode("utf-8", "replace")
            pos = comma + 1 + length
        else:
            nl = data.find(b"\n", colon + 1)
            nl = size if nl < 0 else nl
            rows[rid] = data[colon + 1:nl].decode("utf-8", "replace")
            pos = nl + 1
    return rows


_REF_RE = re.compile(r"^\$([0-9a-f]{1,6})((?::[^:]+)*)$")


def resolve_refs(value: Any, rows: Callable[[], dict[str, str]], depth: int = 0) -> Any:
    """Replace RSC path references such as ``$4e:1:props:gtmPayload:summary:prices``."""
    if depth > 6:
        return value
    if isinstance(value, dict):
        return {k: resolve_refs(v, rows, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_refs(v, rows, depth + 1) for v in value]
    if isinstance(value, str):
        match = _REF_RE.match(value)
        if not match:
            return value
        payload = rows().get(match.group(1))
        if payload is None:
            return value
        try:
            current: Any = json.loads(payload)
        except json.JSONDecodeError:
            return value
        for seg in [s for s in match.group(2).split(":") if s]:
            if isinstance(current, list) and seg == "props" and len(current) == 4 and current[0] == "$":
                current = current[3]
            elif isinstance(current, list) and seg.isdigit() and int(seg) < len(current):
                current = current[int(seg)]
            elif isinstance(current, dict) and seg in current:
                current = current[seg]
            else:
                return value
        return resolve_refs(current, rows, depth + 1)
    return value


# =========================================================================== list pages


def parse_list_page(html_text: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    flight = extract_flight(html_text)
    paging = next((p for p in json_values(flight, "paging") if isinstance(p, dict)), None)
    vehicles = next((v for v in json_values(flight, "vehicles") if isinstance(v, list) and v), None)
    if not vehicles:
        vehicles = next((v for v in json_values(flight, "results") if isinstance(v, list) and v), [])
    return paging, [v for v in vehicles if isinstance(v, dict) and v.get("slug")]


def card_prices(card: Mapping[str, Any]) -> tuple[int | None, int | None]:
    """(retail, member) price. pricingType 2 = Perakende/RetailPrice, 1 = Üye/MemberPrice."""
    retail = member = None
    prices = [p for p in (card.get("prices") or []) if isinstance(p, dict)]
    typed = False
    for price in prices:
        kind = price.get("pricingType")
        name = fold(price.get("pricingTypeName"))
        if kind == 2 or "perakende" in name or "retail" in name:
            retail, typed = to_int(price.get("price")), True
        elif kind == 1 or "uye" in name or "member" in name:
            member, typed = to_int(price.get("price")), True
    if not typed and prices:  # compact "results" shape: [{price}, {price}] = member, retail
        retail = to_int(prices[-1].get("price"))
        member = to_int(prices[0].get("price")) if len(prices) > 1 else None
    return retail, member


# =========================================================================== detail pages


@dataclass
class Detail:
    advert_no: str | None = None
    gtm: dict[str, Any] = field(default_factory=dict)
    open_advert: dict[str, Any] = field(default_factory=dict)
    appearances: list[dict[str, Any]] = field(default_factory=list)
    json_ld: dict[str, Any] = field(default_factory=dict)
    svg_parts: list[tuple[str, str]] = field(default_factory=list)
    rows: dict[str, str] = field(default_factory=dict)
    maintenance: dict[str, str] = field(default_factory=dict)
    pdf_links: list[str] = field(default_factory=list)
    expert_section: dict[str, Any] = field(default_factory=dict)
    declared_all_original: bool = False  # "Tüm parçalar orijinaldir" box instead of the SVG

    @property
    def info(self) -> dict[str, Any]:
        info = self.gtm.get("info")
        return info if isinstance(info, dict) else {}

    @property
    def summary(self) -> dict[str, Any]:
        summary = self.gtm.get("summary")
        return summary if isinstance(summary, dict) else {}

    @property
    def adverter(self) -> dict[str, Any]:
        adverter = self.gtm.get("adverter")
        return adverter if isinstance(adverter, dict) else {}


def _strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


def parse_detail(html_text: str) -> Detail:
    flight = extract_flight(html_text)
    cache: dict[str, dict[str, str]] = {}

    def rows() -> dict[str, str]:
        if "rows" not in cache:
            cache["rows"] = rsc_rows(flight)
        return cache["rows"]

    detail = Detail()
    for gtm in json_values(flight, "gtmPayload"):
        if isinstance(gtm, dict) and isinstance(gtm.get("info"), dict) and gtm["info"].get("Marka"):
            detail.gtm = resolve_refs(gtm, rows)
            break
    appearances = next((a for a in json_values(flight, "appearances") if isinstance(a, (list, str))), [])
    appearances = resolve_refs(appearances, rows)
    detail.appearances = [a for a in appearances if isinstance(a, dict)] if isinstance(appearances, list) else []
    open_advert = next((o for o in json_values(flight, "openAdvert") if isinstance(o, dict)), {})
    detail.open_advert = resolve_refs(open_advert, rows)
    section = detail.open_advert.get("ExpertSection")
    detail.expert_section = section if isinstance(section, dict) else {}
    detail.advert_no = clean_str(detail.gtm.get("advertNo") or detail.summary.get("advertNo"))

    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html_text, flags=re.S):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Car":
            detail.json_ld = data
            break

    seen: set[str] = set()
    for part, status in re.findall(r'aria-label="([^"<>:]{2,40}): ([^"<>]{2,40})"', html_text):
        part, status = htmllib.unescape(part).strip(), htmllib.unescape(status).strip()
        if fold(status) not in STATUS_MAP and not re.search(r"(?i)boya|degis|orijinal|belirtil|sokul", fold(status)):
            continue
        key = part_key(part)
        if key in seen:
            continue
        seen.add(key)
        detail.svg_parts.append((part, status))
    folded_html = fold(html_text)
    detail.declared_all_original = any(marker in folded_html for marker in ALL_ORIGINAL_MARKERS)

    for key, value in re.findall(r'class="[^"]*_detailKey[^"]*">(.*?)</span>\s*<span class="[^"]*_detailValue[^"]*">'
                                 r"(.*?)</span>", html_text, flags=re.S):
        detail.rows.setdefault(_strip_tags(key), _strip_tags(value))
    for key, value in re.findall(r'class="[^"]*_maintenanceLabel[^"]*">(.*?)</dt>\s*<dd class="[^"]*'
                                 r'_maintenanceValue[^"]*">(.*?)</dd>', html_text, flags=re.S):
        detail.maintenance.setdefault(_strip_tags(key), _strip_tags(value))
    detail.pdf_links = sorted(set(re.findall(r"https?://[^\s\"'<>\\]+?\.pdf\b", html_text, flags=re.I)))
    return detail


# =========================================================================== normalisation

def _rx(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in patterns))


RX_AMT = _rx(r"\bE?S?ASY[\s-]?R\b", r"\bQUICK[\s-]?SHIFT\b", r"\bDUALOGIC\b", r"\bMMT\b", r"\bM-MT\b", r"\bM[-/]?M\b",
             r"\bMULTI[\s-]?MODE\b", r"\bEASYTRONIC\b", r"\bETG\d?\b", r"\bEGS\d?\b", r"\bASG\b", r"\bAGS\b",
             r"\b\d?AMT\b", r"\bI[\s-]?SHIFT\b", r"\b2[\s-]?TRONIC\b", r"\bBMP\d?\b", r"\bSENSODRIVE\b",
             r"\bDURASHIFT\b", r"\bSELESPEED\b", r"\bSOFTOUCH\b", r"\bSOFTIP\b", r"\bALLSHIFT\b", r"\bMTA\b",
             r"\bSMG\b", r"\bAUTO?6R\b", r"\bMCP\d?\b")  # AUT6R = PSA 'automatisée 6 rapports' (robotized)
RX_ECVT = _rx(r"\bE[\s-]?CVT\b", r"\bE:?HEV\b", r"\bE-HEV\b")
RX_CVT = _rx(r"\bX[\s-]?TRONIC\b", r"\bMULTI[\s-]?DRIVE\b", r"\bMULTIDRIVES?\b", r"\bMDS\b", r"\bCVT\d?\b",
             r"\bIVT\b", r"\bLINEARTRONIC\b", r"\bMULTITRONIC\b")
RX_DCT = _rx(r"\bEDC[A-Z]?\d?\b", r"\b\d?D?DCT\d?\b", r"\bTCT\b", r"\bDSG\d?\b", r"\bS[\s-]?TRONIC\b",
             r"\bPOWER[\s-]?SHIFT\b", r"\bPWS\b", r"\bE[\s-]?DCS\d?\b", r"\bDKG\b")
RX_TC = _rx(r"\bE?EAT\d?\b", r"\bE?AT\d\b", r"\b\d{1,2}[\s-]?AT\b", r"\b\d{1,2}S[\s-]AT\b", r"\bA/T\b", r"\bAT\b",
            r"\bTIPTRONIC\b", r"\bSTEPTRONIC\b", r"\bGEARTRONIC\b", r"\b\d\s?ILE\s?AT\b", r"\bTORK KONVERTOR\w*",
            r"\bAISIN\b")
RX_GENERIC_AUTO = _rx(r"\bOTOMATIK\w*", r"\bOTOM\b", r"\bOTM\b", r"\bOTO\b", r"\bAUTO\b", r"\bAUTOMATIC\b",
                      r"\bAUTOMATIK\b")
RX_MANUAL = _rx(r"\bMANUEL\b", r"\bMANUAL\b", r"\bMAN\b", r"\bM/T\b", r"\b\d?MT\d?\b", r"\bDUZ VITES\b")
RX_HYBRID = _rx(r"\bHYBRID\w*", r"\bHIBRIT\w*", r"\bHEV\b", r"\bFHEV\b", r"\bPHEV\b", r"\bPLUG[\s-]?IN\b",
                r"\bE[\s-]?POWER\b", r"\bE[\s-]?TECH\b", r"\bDM-?I\b")
RX_MILD = _rx(r"\bMHEV\b", r"\bMILD\b", r"\b48V\b", r"\bSHVS\b", r"\bIMT\b")
RX_LPG = _rx(r"\bLPG\w*", r"\bECO[\s-]?G\b", r"\bBI[\s-]?FUEL\b", r"\bOTOGAZ\b", r"\bBRC\b", r"\bPRINS\b",
             r"\bLANDI RENZO\b", r"\bATIKER\b", r"\bTOMASETTO\b", r"\bLOVATO\b", r"\bLPGTEC\b")
RX_NEG_AFTER = re.compile(r"^\W{0,3}(?:\w+\W+){0,2}(YOK|YOKTUR|DEGIL\w*|BULUNMA\w*|IPTAL\w*|SOKUL\w*)\b")
RX_DIESEL = _rx(r"\bDCI\b", r"\bBLUE ?DCI\b", r"\bTDI\b", r"\bCRDI\b", r"\bE?-?HDI\b", r"\bBLUEHDI\b",
                r"\bM ?JET\b", r"\bMULTIJET\b", r"\bD-?4D\b", r"\bTDCI\b", r"ECO ?BLUE\b", r"E-?BLUE\b", r"\bCDTI\b",
                r"\bDIZEL\w*", r"\bDIESEL\b", r"\bDSL\b", r"\b\d\.\dD\b", r"\bCRD\b", r"\bDTEC\b", r"\bI-DTEC\b")


def positive_match(rx: re.Pattern[str], text: str) -> bool:
    """True if ``rx`` matches without a negation right after it ('LPG yok', 'LPGsiz')."""
    for match in rx.finditer(text):
        word = match.group(0)
        if re.search(r"(SIZ|SUZ)$", word):
            continue
        if RX_NEG_AFTER.search(text[match.end():match.end() + 40]):
            continue
        return True
    return False


def displacement(text: str) -> str | None:
    """First plausible engine size: '1.5L', '1.4MPI', '1.5LEBLUE', '1.6I' -> '1.5' ... (not 'EU6.2')."""
    for match in re.finditer(r"(?<![\d.])(\d\.\d\d?)(?!\d)", text):
        if 0.8 <= float(match.group(1)) <= 3.5:
            return match.group(1)
    return None


def horsepower(text: str) -> int | None:
    """'HP:150' (Motor Gücü) or '150 HP' / '140 BG' / '130PS' in the version text."""
    match = re.search(r"\bHP:\s?(\d{2,3})\b", text) or re.search(r"\b(\d{2,3})\s?(?:HP|PS|BG|CV)\b", text)
    return int(match.group(1)) if match else None


def normalize_fuel(fuel_raw: Any, make: str | None, model: str | None, text: str) -> tuple[str | None, bool]:
    """-> (fuel, lpg_detected). Vocabulary: benzin|dizel|hibrit|elektrik|benzin_lpg (as renew_snapshot)."""
    raw = fold(fuel_raw)
    lpg = "lpg" in raw or positive_match(RX_LPG, text)
    if (make or "") == "Honda" and fold(model or "").startswith("civic") and re.search(r"\bECO\b", text):
        lpg = True  # Honda Civic "Eco" trims = factory LPG (plan F1/P2 note, spec 5.4)
    hybrid = bool(RX_HYBRID.search(text)) and not RX_MILD.search(text)
    if "elektrik" in raw or raw.strip() in ("ev", "electric"):
        base = "elektrik"
    elif "hibrit" in raw or "hybrid" in raw or hybrid:
        base = "hibrit"  # Otokoç labels Toyota full hybrids "Benzin": the version text decides
    elif "dizel" in raw or "diesel" in raw:
        base = "dizel"
    elif "benzin" in raw or "lpg" in raw:
        base = "benzin"
    else:
        base = "dizel" if RX_DIESEL.search(text) else clean_str(raw)
    if lpg:
        return ("benzin_lpg" if base in ("benzin", "hibrit", None) else f"{base}_lpg"), True
    return base, False


def normalize_body(value: Any) -> str | None:
    text = fold(value).strip()
    if not text:
        return None
    if text in BODY_DISPLAY:
        return BODY_DISPLAY[text]
    for key, body in BODY_DISPLAY.items():
        if text.startswith(key + " ") or text.startswith(key + "/"):
            return body
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_") or None


def normalize_plate(value: Any) -> str | None:
    text = clean_str(value)
    if not text:
        return None
    plate = re.sub(r"[^0-9A-Z]", "", fold_upper(text))
    return plate or None


def classify_gearbox(make: str | None, model: str | None, text: str, gearbox_raw: str | None,
                     year: int | None, fuel: str | None) -> tuple[str, str]:
    """-> (gearbox_type, basis). Version tokens beat the listing's gearbox field (spec 5.3)."""
    mk = make or ""
    md = fold(model)
    raw = fold(gearbox_raw)
    auto_field = raw in ("otomatik", "yari otomatik")
    tc_token = RX_TC.search(text)
    generic = bool(RX_GENERIC_AUTO.search(text))
    auto_signal = auto_field or generic or bool(tc_token or RX_DCT.search(text) or RX_CVT.search(text))
    if m := RX_AMT.search(text):
        return "amt", f"token:{m.group(0)}"
    if m := RX_ECVT.search(text):
        return "hybrid_ecvt", f"token:{m.group(0)}"
    hybrid = bool(RX_HYBRID.search(text)) and not RX_MILD.search(text)
    if hybrid:
        if mk in ("Toyota", "Lexus"):
            return "hybrid_ecvt", "family:toyota_hybrid"
        if mk == "Honda":
            return "hybrid_ecvt", "family:honda_ehev"
        if mk == "Nissan" and re.search(r"\bE[\s-]?POWER\b", text):
            return "hybrid_ecvt", "family:nissan_epower_series_hybrid"
        if mk == "Ford" and re.search(r"\b2\.5\b|\bFHEV\b|\bPHEV\b", text):
            return "hybrid_ecvt", "family:ford_25_hybrid_ecvt"
        if mk in ("Hyundai", "Kia") and auto_signal:
            return "dct", "family:hyundai_kia_hev_6dct"
        if mk == "Fiat" and auto_signal and (displacement(text) in ("1.5", None)):
            return "dct", "family:fiat_15_hybrid_7dct"
        if mk in ("Peugeot", "Citroen", "Opel") and auto_signal and displacement(text) == "1.2":
            return "dct", "family:stellantis_12_hybrid_edcs6"  # 1.2 Turbo 48V hybrid = 6-speed e-DCS6
        if mk in ("Renault", "Dacia") and re.search(r"\bE[\s-]?TECH\b|HYBRID|HIBRIT", text):
            return "unknown", "family:renault_etech_multimode"  # dog-clutch multi-mode box: not in the enum
    if mk == "Renault" and fold(model) == "austral" and RX_MILD.search(text) and auto_signal:
        return "cvt", "family:austral_mhev_xtronic"
    if m := RX_CVT.search(text):
        return "cvt", f"token:{m.group(0)}"
    if m := RX_DCT.search(text):
        return "dct", f"token:{m.group(0)}"
    if tc_token:
        if mk == "Ford" and (re.search(r"\b7[\s-]?AT\b|\bAT7\b", text) or md == "puma"):
            return "dct", "family:ford_7speed_dct"
        return "torque_converter", f"token:{tc_token.group(0)}"
    manual_token = RX_MANUAL.search(text)
    if manual_token and not (generic or auto_field):
        return "manual", f"token:{manual_token.group(0)}"
    if raw == "manuel" and not generic:
        return "manual", "field:Manuel"
    if raw == "yari otomatik" and not generic:
        return "unknown", "field:Yari_Otomatik_no_token"
    if auto_field or generic:
        found = family_default(mk, md, text, year or 0, fuel)
        if found:
            return found
        return "unknown", f"default:{fold(mk) or 'marka'}_belirsiz"
    return "unknown", "no_signal"


def family_default(mk: str, md: str, text: str, year: int, fuel: str | None) -> tuple[str, str] | None:
    """Only for 'Otomatik' adverts without a gearbox token (inferred; basis flagged 'default:')."""
    diesel = fuel in ("dizel", "dizel_lpg") or bool(RX_DIESEL.search(text))
    disp = displacement(text)
    if mk == "Toyota":
        if md in ("corolla", "auris", "yaris") and diesel:
            return "amt", "default:toyota_d4d_mmt"
        if md.startswith("proace"):
            return "torque_converter", "default:toyota_proace_eat8"
        if md in ("corolla", "auris", "c-hr", "yaris", "verso") and (year >= 2012 or not year):
            return "cvt", "default:toyota_multidrive_s"
        return None
    if mk == "Renault":
        if diesel:
            return "dct", "default:renault_dci_edc"
        if disp == "1.0" or re.search(r"\bTCE ?(90|100)\b", text):
            return "cvt", "default:renault_10tce_xtronic"
        hp = horsepower(text)
        if disp in ("1.3", "1.2", "1.33") and ("TCE" in text or (hp is not None and hp >= 110)):
            return "dct", "default:renault_tce_edc"  # 1.2/1.3 TCe 115-160 hp automatics are EDC
        if disp == "1.6":
            return "cvt", "default:renault_16_xtronic"
        return None
    if mk == "Dacia":
        if diesel:
            return ("dct", "default:duster_dci_edc") if md == "duster" else ("amt", "default:dacia_dci_easyr")
        if disp == "1.0":
            return "cvt", "default:dacia_10tce_cvt"
        if disp == "1.3":
            return "dct", "default:dacia_13tce_edc"
        return None
    if mk == "Fiat":
        if re.search(r"E-?TORQ", text):
            return "torque_converter", "default:fiat_etorq_aisin"
        if disp == "1.6" and diesel:
            return "dct", "default:fiat_16mjet_dct"
        if disp in ("1.3", "1.4", "1.2") or "TWINAIR" in text:
            return "amt", "default:fiat_dualogic"
        if disp == "1.6":
            return "torque_converter", "default:fiat_16_etorq"
        return None
    if mk == "Ford":
        if md == "puma":
            return "dct", "default:ford_puma_7dct"
        if md == "focus":
            if disp == "1.0":
                return ("dct", "default:focus_10_mhev_7dct") if year >= 2022 else ("torque_converter",
                                                                                   "default:focus_10_at")
            if diesel:
                return ("dct", "default:focus_diesel_powershift") if 0 < year <= 2018 else ("torque_converter",
                                                                                           "default:focus_diesel_8at")
            if disp == "1.6" and 0 < year <= 2018:
                return "dct", "default:focus_16_powershift"
            if disp == "1.5":
                return "torque_converter", "default:focus_15_tivct_6at"
            return None
        if md == "kuga":
            if diesel and 0 < year <= 2019:
                return "dct", "default:kuga2_diesel_powershift"
            return "torque_converter", "default:kuga_at"
        if md == "mondeo" and not diesel:
            return "torque_converter", "default:mondeo_ecoboost_6at"
        return None
    if mk in ("Hyundai", "Kia"):
        if re.search(r"T-?GDI", text):
            return "dct", "default:hyundai_kia_tgdi_dct"
        hp = horsepower(text)
        if not diesel and (disp == "1.0" or (disp == "1.6" and hp is not None and hp >= 140)):
            return "dct", "default:hyundai_kia_turbo_by_hp_dct"  # 1.0 / 1.6 T-GDI (100-180 hp) = 7DCT
        if diesel:
            if md in ("accent", "accent blue", "i20", "getz", "rio"):
                return "torque_converter", "default:hyundai_kia_small_crdi_at"
            return ("dct", "default:hyundai_kia_crdi_dct") if year >= 2016 else None
        if md == "elantra" and year >= 2021:
            return "cvt", "default:elantra_cn7_ivt"
        return "torque_converter", "default:hyundai_kia_mpi_at"
    if mk in ("Volkswagen", "Skoda", "Seat"):
        if re.search(r"\bMPI\b", text):
            return "torque_converter", "default:vag_mpi_tiptronic"
        return "dct", "default:vag_dsg"
    if mk in ("Peugeot", "Citroen", "Opel"):
        if md in ("c-elysee", "301"):
            return None
        if year >= 2017:
            return "torque_converter", "default:psa_opel_eat_at"
        if mk == "Opel" and md in ("astra", "insignia", "mokka") and year >= 2013:
            return "torque_converter", "default:opel_at6"
        return None
    if mk == "Nissan":
        if md == "qashqai":
            if diesel:
                return {"1.6": ("cvt", "default:qashqai_16dci_xtronic"),
                        "1.5": ("dct", "default:qashqai_15dci_dct")}.get(disp or "")
            if disp == "1.2":
                return "cvt", "default:qashqai_12_xtronic"
            if disp == "1.3":
                return ("dct", "default:qashqai_j11_13_dct") if 0 < year <= 2021 else ("cvt",
                                                                                      "default:qashqai_j12_xtronic")
            return None
        if md == "juke":
            return {"1.0": ("dct", "default:juke_10_dct"), "1.6": ("cvt", "default:juke_16_cvt")}.get(disp or "")
        if md in ("x-trail", "micra"):
            return "cvt", "default:nissan_xtronic"
        return None
    if mk == "Honda":
        if md.startswith("civic"):
            return ("torque_converter", "default:civic_5at") if 0 < year <= 2016 else ("cvt", "default:civic_cvt")
        if md in ("city", "jazz", "hr-v"):
            return "cvt", "default:honda_cvt"
        return None
    if mk == "Suzuki" and md in ("vitara", "s-cross", "sx4 s-cross"):
        return "torque_converter", "default:suzuki_6at"
    return None


def is_ev(fuel: str | None, make: str | None, model: str | None, text: str) -> bool:
    if fuel == "elektrik":
        return True
    md = fold(model)
    if re.search(r"\bELEKTRIK\w*|\bELECTRIC\b|\bBEV\b|\bKWH\b", text):
        return True
    ev_models = {"zoe", "leaf", "ev3", "ev6", "ev9", "e-208", "e-2008", "e-c4", "corsa-e", "mokka-e", "bz4x",
                 "enyaq", "spring", "ami", "ioniq 5", "ioniq 6", "id.3", "id.4", "id.5", "id.7", "megane e-tech",
                 "scenic e-tech", "e-niro", "kona electric", "elroq", "e-3008", "e-5008", "e-c3", "e-c4 x", "r5"}
    return md in ev_models


def is_lcv(body_slug: str | None, model: str | None, ruhsat: str | None) -> bool:
    if body_slug in LCV_BODY_SLUGS:
        return True
    if fold(ruhsat) in ("kamyonet", "kamyon", "minibus", "otobus"):
        return True
    md = fold(model)
    return md in LCV_MODELS or md.split(" ")[0] in {"doblo", "fiorino", "tourneo", "transit", "proace", "caddy",
                                                     "berlingo", "partner", "kangoo", "combo"}


# =========================================================================== naive F1-F4


def naive_tier(make: str | None, model: str | None, text: str, year: int | None, fuel: str | None,
               gearbox_type: str, ev: bool, lcv: bool) -> tuple[str, str]:
    """Simplified plan F1 list -> (P1|P2|Dikkat|X, reason). Naive: no TSB/variant-year table.

    The family tier is computed from make/model/engine; a manual gearbox only annotates the reason
    (F3 rejects it separately).
    """
    tier, reason = _family_tier(make, model, text, year, fuel, gearbox_type, ev, lcv)
    if gearbox_type == "manual" and tier != "X":
        reason = f"{reason} — manuel (F3'te elenir)"
    return tier, reason


def _family_tier(make: str | None, model: str | None, text: str, year: int | None, fuel: str | None,
                 gearbox_type: str, ev: bool, lcv: bool) -> tuple[str, str]:
    mk = make or ""
    md = fold(model)
    y = year or 0
    disp = displacement(text)
    diesel = fuel in ("dizel", "dizel_lpg") or bool(RX_DIESEL.search(text))
    if mk not in IN_SCOPE_MAKES.values():
        return "X", "marka listede yok"
    if ev:
        return "X", "elektrikli"
    if lcv:
        return "X", "hafif ticari"
    if gearbox_type == "amt":
        return "X", "robotize (tek kavrama) şanzıman"
    if mk in ("Peugeot", "Citroen", "Opel") and disp == "1.2" and (re.search(r"PURE ?TE?CH|TURBO", text) or y >= 2017):
        return "X", "1.2 PureTech motor"
    if re.search(r"\bTHP\b", text) or (mk in ("Peugeot", "Citroen") and disp == "1.6" and not diesel
                                       and re.search(r"P(?:URE)? ?TE?CH|PLUG|PHEV|HYBRID", text)):
        return "X", "1.6 THP / PureTech (EP6) motor"
    if mk == "Ford" and re.search(r"\b1\.0\s?(?:LT?)?\s?ECO\s?BOOST|\b1\.0\s?(?:LT?)?\s?EB\b", text):
        return "X", "Ford 1.0 EcoBoost"
    if mk == "Ford" and (RX_DCT.search(text) and re.search(r"POWER[\s-]?SHIFT|\bPWS\b", text)):
        return "X", "Ford PowerShift"
    if mk == "Ford" and gearbox_type == "dct" and 0 < y <= 2019 and md != "puma":
        return "X", "Ford PowerShift (yıl/motor çıkarımı)"
    if mk == "Volkswagen" and re.search(r"\b1\.4 ?TSI\b", text) and re.search(r"\b160\b", text):
        return "X", "VW 1.4 TSI 160 twincharger"
    if mk == "Renault" and md == "clio" and gearbox_type == "dct" and 0 < y <= 2019:
        return "X", "Clio 4 kuru EDC"
    if mk == "Renault" and md == "fluence" and gearbox_type == "dct":
        return "X", "Fluence kuru EDC"
    if mk == "Honda" and md.startswith("civic") and re.search(r"\bECO\b", text):
        return "X", "Civic Eco (fabrika LPG)"
    # Toyota titles like 'HYBRID DREAM E-CVT' omit the size: Corolla/C-HR/Auris hybrids in TR are 1.8 (2016-2024).
    hybrid18 = disp in ("1.8", None) and (gearbox_type == "hybrid_ecvt" or bool(RX_HYBRID.search(text)))
    if mk == "Toyota":
        if hybrid18 and md in ("corolla", "c-hr", "auris", "prius", "corolla cross"):
            ranges = {"corolla": (2019, 2022), "c-hr": (2016, 2020)}
            lo, hi = ranges.get(md, (0, 9999))
            return ("P1", "Toyota 1.8 Hybrid") if lo <= y <= hi or not y else ("P2", "Toyota 1.8 Hybrid (yıl dışı)")
        if md == "corolla" and disp == "1.6" and gearbox_type in AUTO_TYPES | {"unknown"}:
            return ("P1", "Corolla 1.6 Multidrive S") if 2019 <= y <= 2020 else ("P2", "Corolla 1.6 otomatik")
        if md == "corolla" and disp == "1.5":
            return "P2", "Corolla 1.5 Multidrive S"
        if md == "auris" and disp == "1.6":
            return "P2", "Auris 1.6 otomatik"
        if md == "yaris":
            return "P2", "Yaris otomatik/hibrit"
        return "Dikkat", "listede olmayan Toyota"
    if mk == "Renault":
        if md.startswith("megane") and (y >= 2016 or not y):
            if disp == "1.3" and "TCE" in text:
                return ("P1", "Megane 4 1.3 TCe EDC") if y >= 2019 else ("Dikkat", "Megane 1.3 TCe (yıl teyit)")
            if disp == "1.5" and "DCI" in text:
                return "P1", "Megane 4 1.5 dCi/Blue dCi EDC"
            if disp == "1.2":
                return "Dikkat", "Megane 1.2 TCe"
            return "Dikkat", "Megane (listede olmayan motor)"
        if md == "clio" and y >= 2020:
            if disp == "1.0" or gearbox_type == "cvt":
                return "P1", "Clio 5 1.0 TCe X-Tronic"
            if disp == "1.3":
                return ("P1", "Clio 5 1.3 TCe EDC (2020)") if y == 2020 else ("Dikkat", "Clio 5 1.3 TCe (yıl teyit)")
            return "Dikkat", "Clio 5 (diğer)"
        if md == "captur" and disp == "1.3" and 2020 <= y <= 2021:
            return "P2", "Captur 1.3 TCe EDC"
        if md in ("captur", "kadjar") and gearbox_type == "dct":
            return "Dikkat", "Captur/Kadjar kuru EDC"
        if md == "taliant":
            return "Dikkat", "Taliant CVT"
        return "Dikkat", "listede olmayan Renault"
    if mk == "Dacia":
        if md == "sandero":
            return "Dikkat", "Sandero CVT"
        if md == "duster":
            return "Dikkat", "Duster EDC"
        return "Dikkat", "listede olmayan Dacia"
    if mk == "Fiat":
        if md.startswith("egea"):
            if RX_HYBRID.search(text):
                return "Dikkat", "Egea 1.5 Hybrid"
            if y == 2021 and gearbox_type in AUTO_TYPES:
                return "Dikkat", "2021 otomatik Egea üretilmedi (yıl teyit)"
            if disp == "1.6" and gearbox_type == "torque_converter":
                return ("P1", "Egea 1.6 E-torQ otomatik") if 2015 <= y <= 2019 or not y else ("Dikkat",
                                                                                              "Egea 1.6 AT (yıl teyit)")
            if disp == "1.6" and gearbox_type == "dct":
                hp = horsepower(text)
                if hp == 130 or (hp is None and y >= 2022):
                    return "P1", "Egea 1.6 Multijet 130 DCT"
                return "P2", "Egea 1.6 Multijet 120 DCT" + (" (yıl teyit)" if y >= 2022 else "")
            return "Dikkat", "Egea (diğer)"
        return "Dikkat", "listede olmayan Fiat"
    if mk == "Honda":
        if md.startswith("civic") and disp == "1.6":
            return ("P2", "Civic 1.6 otomatik") if 2012 <= y <= 2018 or not y else ("Dikkat", "Civic 1.6 (yıl dışı)")
        return "Dikkat", "listede olmayan Honda"
    if mk == "Hyundai":
        if md == "elantra" and disp == "1.6" and not diesel:
            return "P2", "Elantra 1.6"
        if md in ("i20", "bayon") and disp == "1.4":
            return "P2", f"{model_display(model)} 1.4"
        if md in ("tucson", "ix35") and disp == "1.6":
            return "Dikkat", "Tucson/ix35 1.6"
        if diesel and gearbox_type == "dct":
            return "Dikkat", "Hyundai dizel DCT"
        return "Dikkat", "listede olmayan Hyundai"
    if mk == "Kia":
        if md == "cerato" and disp == "1.6":
            return "P2", "Cerato 1.6"
        if md == "stonic" and disp == "1.4":
            return "P2", "Stonic 1.4"
        if md == "sportage" and disp == "1.6" and not diesel:
            return "P2", "Sportage 1.6 benzinli otomatik"
        if diesel and gearbox_type == "dct":
            return "Dikkat", "Kia dizel DCT"
        return "Dikkat", "listede olmayan Kia"
    if mk == "Suzuki" and md == "vitara":
        return "P2", "Suzuki Vitara"
    if mk in ("Volkswagen", "Skoda"):
        if (mk, md) in (("Volkswagen", "golf"), ("Volkswagen", "jetta"), ("Skoda", "octavia"), ("Volkswagen", "polo")):
            return "P2", "VW grubu DSG"
        if mk == "Skoda" and md in ("fabia", "scala", "kamiq", "rapid"):
            return "Dikkat", "Skoda küçük DSG"
        return "Dikkat", f"listede olmayan {mk}"
    if mk == "Seat":
        return "Dikkat", "Seat DSG"
    if mk in ("Peugeot", "Citroen") and diesel:
        return "Dikkat", "PSA dizel EAT6/8"
    if mk == "Opel" and md in ("astra", "mokka"):
        return "Dikkat", "Opel Astra/Mokka otomatik"
    if mk == "Ford" and md == "focus":
        return "Dikkat", "Ford Focus 4 otomatik"
    if mk == "Nissan" and md == "qashqai" and diesel:
        return "Dikkat", "Qashqai dizel CVT"
    return "Dikkat", "listede olmayan otomatik"


def naive_steps(rec: Mapping[str, Any], tier: str, ruhsat: str | None) -> dict[str, str]:
    """F1..F4 -> pass | fail | unknown (naive, see notes.md)."""
    price = rec.get("price_tl")
    gearbox = rec.get("gearbox_type")
    plate = rec.get("plate") or ""
    f4_fail = (rec.get("heavy_damage") is True or str(rec.get("fuel") or "").endswith("_lpg")
               or bool(re.fullmatch(r"\d{2}MA\d+", plate)) or bool(re.search(r"ticari|taksi", fold(ruhsat))))
    return {
        "F1": "fail" if tier == "X" else "pass",
        "F2": "unknown" if price is None else ("pass" if PRICE_MIN <= price <= PRICE_MAX else "fail"),
        "F3": "pass" if gearbox in AUTO_TYPES else ("fail" if gearbox in ("amt", "manual") else "unknown"),
        "F4": "fail" if f4_fail else ("pass" if rec.get("heavy_damage") is False else "unknown"),
    }


# =========================================================================== damage parts + text cues

def merge_damage(detail: Detail) -> tuple[list[dict[str, str]] | None, dict[str, Any]]:
    """Diagram (SVG) parts + non-micro expertise appearances not on the diagram.

    Pages without any paint/replacement record show no SVG but the box "Araçta boya veya değişen parça
    kaydı bulunmamaktadır. Tüm parçalar orijinaldir." -> the 13 diagram parts as ``orijinal``.
    Returns (damage_parts, info); info carries the basis, micro damage, unknown labels and conflicts.
    """
    info: dict[str, Any] = {"basis": None, "micro": [], "unknown_status": [], "conflicts": [], "extra_parts": []}
    parts: dict[str, dict[str, str]] = {}
    for part, status_raw in detail.svg_parts:
        status = STATUS_MAP.get(fold(status_raw))
        if status is None:
            info["unknown_status"].append(status_raw)
            status = "belirtilmemis"
        parts[part_key(part)] = {"part": split_camel(part), "status": status}
    if parts:
        info["basis"] = "svg"
    elif detail.declared_all_original:
        info["basis"] = "box_all_original"
        for part in DIAGRAM_PARTS:
            parts[part_key(part)] = {"part": part, "status": "orijinal"}
    for item in detail.appearances:
        name = clean_str(item.get("partNameTR")) or clean_str(item.get("partName"))
        label = clean_str(item.get("damageNameTR")) or clean_str(item.get("damageName"))
        if not name or not label:
            continue
        if item.get("microDamage") is True:
            info["micro"].append({"part": split_camel(name), "damage": label})
            continue
        status = STATUS_MAP.get(fold(label))
        if status is None:
            info["unknown_status"].append(label)
            continue
        key = part_key(name)
        if key in parts:
            known = parts[key]["status"]
            if known != status and known != "belirtilmemis":
                info["conflicts"].append({"part": parts[key]["part"], "diagram": known, "appearance": status})
            if SEVERITY[status] > SEVERITY[known]:
                parts[key]["status"] = status
        else:
            parts[key] = {"part": split_camel(name), "status": status}
            info["extra_parts"].append(split_camel(name))
            info["basis"] = info["basis"] or "appearances_only"
    if not parts:
        return None, info  # no diagram, no box, no paint/replacement entries: unknown
    return list(parts.values()), info


def text_cues(text: str) -> dict[str, Any]:
    """Tramer / heavy damage / lien cues in free text (descriptions are rare on this site)."""
    t = tokens_text(text)
    out: dict[str, Any] = {"tramer_tl": None, "heavy_damage": None, "rehin": None, "haciz": None}
    if not t:
        return out
    if re.search(r"\bTRAMERSIZ\b|\bTRAMER\w*\s+(?:KAYDI\s+)?(?:YOK|YOKTUR|BULUNMAMAKTADIR)\b", t):
        out["tramer_tl"] = 0
    amount = re.search(r"\bTRAMER\w*\s*(?:KAYDI|TUTARI|BEDELI)?\s*[:=-]?\s*(\d{1,3}(?:[.\s]\d{3})+|\d{3,7})\s*(?:TL|₺)?",
                       t)
    if amount:
        out["tramer_tl"] = to_int(amount.group(1))
    if re.search(r"\bAGIR HASARSIZ\b|\bAGIR HASAR\w*\s+(?:KAYDI\s+)?(?:YOK|YOKTUR|BULUNMAMAKTADIR|DEGILDIR)\b", t):
        out["heavy_damage"] = False
    elif positive_match(re.compile(r"\bAGIR HASAR\w*\s+KAYITLI\w*|\bPERT\b|\bCEKME BELGELI\b"), t):
        out["heavy_damage"] = True
    for key, word in (("rehin", "REHIN"), ("haciz", "HACIZ")):
        if re.search(rf"\b{word}\w*\s+(?:YOK|YOKTUR|BULUNMAMAKTADIR)\b|\b{word}SIZ\b", t):
            out[key] = False
        elif positive_match(re.compile(rf"\b{word}\w*"), t):
            out[key] = True
    return out


# =========================================================================== records


@dataclass
class Listing:
    advert_no: str
    url: str
    slug: dict[str, Any]
    card: dict[str, Any] | None = None
    list_page: int | None = None
    detail: Detail | None = None
    detail_fetched_at: str | None = None
    detail_error: str | None = None


def _ld_get(data: Mapping[str, Any], *path: str) -> Any:
    current: Any = data
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def version_from_title(title: str | None, make_raw: str | None, model_raw: str | None) -> str | None:
    """Corporate titles look like 'MAKE-MODEL-VERSION' ('TOYOTA-COROLLA-1.8 HYBRID DREAM E-CVT')."""
    if not title or not make_raw or not model_raw:
        return None
    prefix = f"{make_raw}-{model_raw}-"
    if fold_upper(title).startswith(fold_upper(prefix)):
        return clean_str(title[len(prefix):].strip(" -"))
    return None


def engine_from_motor(motor: Any) -> str | None:
    """'1.6 Benzin HP:150 KW:110' -> '1.6 Benzin 150 HP'; '1 Benzin HP:90' -> '1.0 Benzin 90 HP'."""
    text = clean_str(motor)
    if not text:
        return None
    match = re.match(r"\s*(\d(?:[.,]\d)?)\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)?.*?HP:\s*(\d+)", text)
    if match:
        disp, fuel, hp = match.groups()
        disp = disp.replace(",", ".")
        disp = disp if "." in disp else f"{disp}.0"
        return " ".join(x for x in (disp, fuel, f"{hp} HP") if x)
    return text


def build_record(item: Listing, *, raw_file: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """-> (record with exactly RECORD_KEYS, extra info for summaries)."""
    card = item.card or {}
    spec = card.get("specifications") if isinstance(card.get("specifications"), dict) else {}
    det = item.detail
    info = det.info if det else {}
    summary = det.summary if det else {}
    icons = summary.get("iconProperties") if isinstance(summary.get("iconProperties"), dict) else {}
    prices = summary.get("prices") if isinstance(summary.get("prices"), dict) else {}
    ld = det.json_ld if det else {}

    make_raw = clean_str(spec.get("make")) or clean_str(info.get("Marka")) or clean_str(_ld_get(ld, "brand", "name"))
    model_raw = clean_str(spec.get("model")) or clean_str(info.get("Model")) or clean_str(ld.get("model"))
    make = canonical_make(make_raw) or canonical_make(item.slug.get("make_slug"))
    model = model_display(model_raw)
    title = scrub_phones(clean_str(card.get("advertName")) or clean_str(summary.get("title")) or clean_str(ld.get("name")))
    version = version_from_title(title, make_raw, model_raw)
    custom_title = version is None
    if version is None:
        engine = engine_from_motor(info.get("Motor Gücü"))
        trim = clean_str(info.get("Donanım")) or clean_str(spec.get("equipmentLevelName"))
        version = " ".join(x for x in (engine, trim) if x) or None
    if version is None and not item.card and not det:
        version = item.slug.get("rest")
    year = to_int(info.get("Model Yılı")) or to_int(spec.get("modelYear")) or to_int(ld.get("modelDate"))
    # Detail pages are fetched after the census: their price/km are fresher than the list card.
    km = to_int(info.get("Kilometre")) or to_int(spec.get("mileages")) or to_int(icons.get("kilometer")) \
        or to_int(_ld_get(ld, "mileageFromOdometer", "value"))
    card_retail, card_member = card_prices(card)
    det_retail, det_member = to_int(prices.get("retailPrice")), to_int(prices.get("memberPrice"))
    retail = det_retail if det_retail is not None else card_retail
    if retail is None:
        retail = to_int(_ld_get(ld, "offers", "price"))
    member = det_member if det_member is not None else card_member
    price = retail if retail is not None else member
    price_changed = det_retail is not None and card_retail is not None and det_retail != card_retail
    gearbox_raw = clean_str(spec.get("transmissionTypeName")) or clean_str(icons.get("transmissionType")) \
        or clean_str(ld.get("vehicleTransmission"))
    fuel_raw = clean_str(spec.get("fuelTypeName")) or clean_str(icons.get("fuelType")) \
        or clean_str(_ld_get(ld, "vehicleEngine", "fuelType"))
    oa_summary = det.open_advert.get("summary") if det and isinstance(det.open_advert.get("summary"), dict) else {}
    free_text = " ".join(x for x in (clean_str(oa_summary.get("content")),
                                     clean_str(oa_summary.get("additionalNote"))) if x)
    class_text = tokens_text(model_raw, version, title if custom_title else None, info.get("Motor Gücü"))
    fuel, lpg = normalize_fuel(fuel_raw, make, model, tokens_text(class_text, free_text))
    gearbox_type, basis = classify_gearbox(make, model, class_text, gearbox_raw, year, fuel)
    body_src = clean_str(info.get("Gövde/Kasa Tipi")) or (clean_str(det.open_advert.get("bodyType")) if det else None) \
        or clean_str(ld.get("bodyType"))
    body = normalize_body(body_src) if body_src else BODY_SLUGS.get(item.slug.get("body_slug") or "")
    color = clean_str(spec.get("color")) or clean_str(info.get("Renk")) or clean_str(ld.get("color"))
    location = clean_str(icons.get("location"))
    city = clean_str(card.get("cityName")) or (location.split("/")[0].strip() if location else None)
    district = location.split("/")[1].strip() if location and "/" in location else None
    adverter = det.adverter if det else {}
    corporate: bool | None = adverter.get("corporateUser") if isinstance(adverter.get("corporateUser"), bool) else None
    if det and corporate is False:
        dealer = "Bireysel satıcı"
    elif det and corporate:
        dealer = clean_str(adverter.get("branchName")) or clean_str(adverter.get("storeName")) or "Otokoç 2. El"
    else:
        dealer = clean_str(card.get("advertiserTypeName"))
    plate = normalize_plate(info.get("Plaka No"))
    damage_parts, dmg_info = merge_damage(det) if det else (None, {})
    cues = text_cues(free_text)
    warranty_raw = clean_str(info.get("Garanti Durumu")) or clean_str(spec.get("warranty"))
    warranty = None
    if warranty_raw:
        months = re.search(r"(\d+)\s*ay", fold(warranty_raw))
        warranty = {"months": int(months.group(1)) if months else None,
                    "garantili": not fold(warranty_raw).startswith("garantisiz"),
                    "package": warranty_raw}
    ruhsat = clean_str(info.get("Ruhsat Tipi"))
    ruhsat_cinsi = clean_str(info.get("Ruhsat Cinsi"))
    ev = is_ev(fuel, make, model, class_text)
    lcv = is_lcv(item.slug.get("body_slug"), model_raw, ruhsat)
    tier, tier_reason = naive_tier(make, model, class_text, year, fuel, gearbox_type, ev, lcv)
    lastmod = parse_dt(card.get("confirmationDate")) or parse_dt(summary.get("advertDate"))
    data_from = "detail" if det else ("list" if item.card else "sitemap")
    micro = dmg_info.get("micro") or []
    raw_ref = {
        "advert_no": item.advert_no,
        "data_from": data_from,
        "list_page": item.list_page,
        "raw_file": raw_file,
        "lastmod_basis": "list.confirmationDate" if card.get("confirmationDate") else (
            "detail.advertDate" if summary.get("advertDate") else None),
        "advert_date": parse_dt(summary.get("advertDate")) if det else None,
        "member_price_tl": member,
        "list_price_tl": card_retail if price_changed else None,  # set only if the price changed after the census
        "seller_corporate": corporate,
        "district": district,
        "fuel_raw": fuel_raw,
        "body_raw": body_src or item.slug.get("body_slug"),
        "trim": clean_str(info.get("Donanım")) or clean_str(spec.get("equipmentLevelName")),
        "engine": clean_str(info.get("Motor Gücü")),
        "ruhsat_tipi": ruhsat,
        "ruhsat_cinsi": ruhsat_cinsi,
        "gearbox_basis": basis,
        "lpg_detected": lpg,
        "naive_tier": tier,
        "naive_tier_reason": tier_reason,
        "damage_basis": dmg_info.get("basis"),
        "micro_damage": micro or None,
        "extra_parts_from_appearances": dmg_info.get("extra_parts") or None,
        "damage_conflicts": dmg_info.get("conflicts") or None,
        "last_service": ({"km": det.maintenance.get("Son Bakım Kilometresi"),
                          "date": det.maintenance.get("Son Bakım Tarihi")} if det and det.maintenance else None),
        "expert_section": (det.expert_section or None) if det else None,
    }
    record = {
        "source": SOURCE,
        "url": item.url,
        "lastmod": lastmod,
        "title": title,
        "make": make,
        "model": model,
        "version": version,
        "model_year": year,
        "km": km,
        "price_tl": price,
        "gearbox_raw": gearbox_raw,
        "gearbox_type": gearbox_type,
        "fuel": fuel,
        "body": body,
        "color": color,
        "city": city,
        "dealer": dealer,
        "plate": plate,
        "damage_parts": damage_parts,
        "tramer_tl": cues["tramer_tl"],
        "damage_count": None,  # Otokoç shows no insurance-claim count (Renew: hasaradedi)
        "heavy_damage": cues["heavy_damage"],
        "lien_flags": ({"rehin": cues["rehin"], "haciz": cues["haciz"]}
                       if cues["rehin"] is not None or cues["haciz"] is not None else None),
        "report_pdf_url": det.pdf_links[0] if det and det.pdf_links else None,
        "warranty": warranty,
        "raw_ref": raw_ref,
    }
    assert tuple(record) == RECORD_KEYS
    extra = {
        "price_changed": price_changed,
        "tier": tier, "tier_reason": tier_reason, "ev": ev, "lcv": lcv, "ruhsat": ruhsat,
        "ruhsat_cinsi": ruhsat_cinsi, "dmg": dmg_info, "corporate": corporate, "custom_title": custom_title,
        "label_conflict": (gearbox_type in AUTO_TYPES and fold(gearbox_raw) == "manuel")
        or (gearbox_type == "manual" and fold(gearbox_raw) in ("otomatik", "yari otomatik")),
    }
    extra["steps"] = naive_steps(record, tier, ruhsat_cinsi)
    return record, extra


# =========================================================================== scope + selection


def slug_scope(slug: Mapping[str, Any], card: Mapping[str, Any] | None) -> tuple[bool, str]:
    """In-scope = one of the 16 makes, passenger body, not an EV (decided before any detail fetch)."""
    spec = (card or {}).get("specifications") or {}
    make = canonical_make(spec.get("make")) or canonical_make(slug.get("make_slug"))
    if make not in IN_SCOPE_MAKES.values():
        return False, "brand"
    model = clean_str(spec.get("model")) or ""
    if is_lcv(slug.get("body_slug"), model, None) or fold(slug.get("rest")).startswith(
            tuple(f"{fold(make)}-{m}" for m in ("tourneo", "doblo", "transit", "proace", "fiorino", "caddy"))):
        return False, "light_commercial"
    text = tokens_text(card.get("advertName") if card else slug.get("rest"))
    fuel, _ = normalize_fuel(spec.get("fuelTypeName"), make, model, text)
    if is_ev(fuel, make, model, text):
        return False, "ev"
    return True, "in_scope"


def selection_key(item: Listing) -> tuple[int, int, int]:
    """Lower sorts first. Tier 0 = in band & automatic label ... tier 6 = rest."""
    card = item.card or {}
    spec = card.get("specifications") or {}
    retail, member = card_prices(card)
    price = retail if retail is not None else member
    raw = fold(spec.get("transmissionTypeName"))
    text = tokens_text(card.get("advertName") or item.slug.get("rest"))
    token_auto = bool(RX_DCT.search(text) or RX_CVT.search(text) or RX_ECVT.search(text) or RX_TC.search(text)
                      or RX_GENERIC_AUTO.search(text) or (RX_HYBRID.search(text) and not RX_MILD.search(text)))
    token_amt = bool(RX_AMT.search(text))
    auto = (raw in ("otomatik", "yari otomatik") or token_auto) and not token_amt
    make = canonical_make(spec.get("make")) or canonical_make(item.slug.get("make_slug"))
    model = model_display(spec.get("model"))
    year = to_int(spec.get("modelYear"))
    fuel, _ = normalize_fuel(spec.get("fuelTypeName"), make, model, text)
    gearbox, _ = classify_gearbox(make, model, text, spec.get("transmissionTypeName"), year, fuel)
    tier, _ = naive_tier(make, model, text, year, fuel, gearbox, False, False)
    family_rank = {"P1": 0, "P2": 1, "Dikkat": 2, "X": 3}.get(tier, 3)
    in_band = price is not None and PRICE_MIN <= price <= PRICE_MAX
    near = price is not None and NEAR_MIN <= price <= NEAR_MAX
    conflict = raw == "manuel" and token_auto
    if price is None:
        level = 2 if auto else 5
    elif in_band and auto:
        level = 0
    elif near and auto:
        level = 1
    elif in_band and (conflict or token_amt):
        level = 2
    elif auto and tier in ("P1", "P2"):
        level = 3
    elif in_band:
        level = 4
    else:
        level = 6
    return level, family_rank, -int(item.advert_no)


# =========================================================================== sanitising (KVKK)

ADVERTER_KEEP = ("corporateUser", "branchName", "storeName")


def sanitize_gtm(gtm: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(dict(gtm))
    adverter = out.get("adverter")
    if isinstance(adverter, dict):
        out["adverter"] = {k: adverter[k] for k in ADVERTER_KEEP if k in adverter}
    return out


def sanitize_open_advert(open_advert: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(dict(open_advert))
    if isinstance(out.get("adverter"), dict):
        out["adverter"] = {k: out["adverter"][k] for k in ADVERTER_KEEP if k in out["adverter"]}
    summary = out.get("summary")
    if isinstance(summary, dict) and clean_str(summary.get("content")):
        summary["content"] = "[açıklama çıkarıldı]"
    return out


def strip_sas(url: Any) -> Any:
    if isinstance(url, str):
        return SAS_RE.sub(r"\1", url)
    return url


def sanitize_appearances(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for item in items:
        clean = dict(item)
        clean["url"] = strip_sas(clean.get("url")) or None
        out.append(clean)
    return out


def sanitize_card(card: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(dict(card))
    images = out.pop("productImageUrls", None)
    out["productImageCount"] = len(images) if isinstance(images, list) else None
    if isinstance(out.get("advertName"), str):
        out["advertName"] = scrub_phones(out["advertName"])
    return out


def personal_strings(detail: Detail, html_text: str) -> tuple[list[str], list[str]]:
    """Names (staff advisor / private seller) and masked phones present on a detail page."""
    names: set[str] = set()
    adverter = detail.adverter
    first, last = clean_str(adverter.get("firstName")), clean_str(adverter.get("lastName"))
    for value in (first, last, " ".join(x for x in (first, last) if x)):
        if value and len(value) >= 3:
            names.add(value)
    for value in re.findall(r'advisorName[^>]*>([^<]{3,60})<', html_text):
        names.add(htmllib.unescape(value).strip())
    flight = extract_flight(html_text)
    for key in ("firstName", "lastName", "advisorName", "personelName", "staffName"):
        for value in json_values(flight, key):
            text = clean_str(value)
            if text and len(text) >= 3 and not text.startswith("$"):
                names.add(text)
    phones = {clean_str(v) for v in json_values(flight, "maskedPhone")}
    phones |= set(re.findall(r'"maskedPhone\\?"\s*:\s*\\?"([^"\\]+)', html_text))
    return sorted((n for n in names if n), key=len, reverse=True), sorted(p for p in phones if p)


def sanitize_html(html_text: str, names: list[str], phones: list[str]) -> str | None:
    """Remove names / masked phones / SAS signatures. None if a name survives (then not saved)."""
    text = html_text
    for name in names:
        variants = {name, name.upper(), fold_upper(name), json.dumps(name, ensure_ascii=True)[1:-1]}
        for variant in variants:
            if variant:
                text = re.sub(rf"(?<!\w){re.escape(variant)}(?!\w)", "[ad-silindi]", text)
    for phone in phones:
        text = text.replace(phone, "[tel-silindi]")
    # Blank any remaining (non-empty) name / phone values, escaped (inside RSC strings) or plain.
    text = re.sub(r'(\\"(?:firstName|lastName|advisorName)\\":\\")((?:(?!\\").)+)(\\")', r"\1[ad-silindi]\3", text)
    text = re.sub(r'("(?:firstName|lastName|advisorName)":")([^"\\]+)(")', r"\1[ad-silindi]\3", text)
    text = re.sub(r'(\\"maskedPhone\\":\\")((?:(?!\\").)+)(\\")', r"\1[tel-silindi]\3", text)
    text = re.sub(r'("maskedPhone":")([^"\\]+)(")', r"\1[tel-silindi]\3", text)
    text = SAS_RE.sub(r"\1", text)
    folded = fold(text)
    for name in names:
        if fold(name) and re.search(rf"(?<!\w){re.escape(fold(name))}(?!\w)", folded):
            return None
    if re.search(r"sig=[A-Za-z0-9%]{10,}", text):
        return None
    return text


# =========================================================================== summaries


def _percentile(values: list[int], q: float) -> int | None:
    if not values:
        return None
    data = sorted(values)
    pos = (len(data) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return int(round(data[lo] + (data[hi] - data[lo]) * (pos - lo)))


def family_key(rec: Mapping[str, Any]) -> str:
    text = tokens_text(rec.get("version"))
    disp = displacement(text) or "?"
    fuel = rec.get("fuel") or "?"
    tag = {"hibrit": "Hybrid", "dizel": "Dizel", "benzin": "Benzin", "benzin_lpg": "LPG"}.get(fuel, fuel)
    return f"{rec.get('make')} {rec.get('model')} {disp} {tag}"


def build_summary(records: list[dict[str, Any]], extras: list[dict[str, Any]], ctx: dict[str, Any]) -> dict[str, Any]:
    by_make = Counter(r["make"] for r in records)
    by_make_model = Counter(f"{r['make']} {r['model']}" for r in records)
    by_year = Counter(str(r["model_year"]) for r in records)
    mmy: dict[str, Counter[str]] = defaultdict(Counter)
    for r in records:
        mmy[f"{r['make']} {r['model']}"][str(r["model_year"])] += 1
    in_band = [r for r in records if r["price_tl"] is not None and PRICE_MIN <= r["price_tl"] <= PRICE_MAX]
    auto = [r for r in records if r["gearbox_type"] in AUTO_TYPES]
    auto_band = [r for r in in_band if r["gearbox_type"] in AUTO_TYPES]
    steps = [e["steps"] for e in extras]
    pass_strict, pass_lenient, passing = 0, 0, []
    for rec, ext in zip(records, extras):
        st = ext["steps"]
        strict = st["F1"] == "pass" and st["F2"] == "pass" and st["F3"] == "pass" and st["F4"] != "fail"
        lenient = st["F1"] == "pass" and st["F2"] == "pass" and st["F3"] != "fail" and st["F4"] != "fail"
        pass_strict += strict
        pass_lenient += lenient
        if lenient:
            dmg = {d["part"]: d["status"] for d in (rec["damage_parts"] or [])}
            passing.append({
                "advert_no": rec["raw_ref"]["advert_no"], "url": rec["url"], "make": rec["make"],
                "model": rec["model"], "version": rec["version"], "model_year": rec["model_year"],
                "km": rec["km"], "price_tl": rec["price_tl"], "city": rec["city"],
                "gearbox_type": rec["gearbox_type"], "tier": ext["tier"], "tier_reason": ext["tier_reason"],
                "f3_known": strict, "detail": rec["raw_ref"]["data_from"] == "detail",
                "hood": dmg.get("Motor Kaputu"), "roof": dmg.get("Tavan"),
                "non_original_parts": sum(1 for s in dmg.values() if s in NON_ORIGINAL) if dmg else None,
            })
    passing.sort(key=lambda p: ({"P1": 0, "P2": 1, "Dikkat": 2}.get(p["tier"], 3), p["price_tl"] or 0))
    by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in passing:
        if row["f3_known"]:
            by_family[f"{row['tier']} · {row['tier_reason']}"].append(row)
    passing_by_family = {}
    tier_rank = {"P1": 0, "P2": 1, "Di": 2}
    for fam, rows in sorted(by_family.items(), key=lambda kv: (tier_rank.get(kv[0][:2], 3), -len(kv[1]), kv[0])):
        price_list = [r["price_tl"] for r in rows if r["price_tl"]]
        km_list = [r["km"] for r in rows if r["km"] is not None]
        years = sorted(r["model_year"] for r in rows if r["model_year"])
        hood_roof = Counter(f"{r['hood'] or '-'}/{r['roof'] or '-'}" for r in rows if r["detail"])
        passing_by_family[fam] = {
            "n": len(rows), "price_min": min(price_list) if price_list else None,
            "price_p50": _percentile(price_list, 0.5), "price_max": max(price_list) if price_list else None,
            "km_p50": _percentile(km_list, 0.5), "years": f"{years[0]}-{years[-1]}" if years else None,
            "with_detail": sum(1 for r in rows if r["detail"]), "hood_roof_status": dict(hood_roof.most_common()),
        }

    detail_recs = [(r, e) for r, e in zip(records, extras) if r["raw_ref"]["data_from"] == "detail"]
    status_counts: Counter[str] = Counter()
    hood: Counter[str] = Counter()
    roof: Counter[str] = Counter()
    micro_types: Counter[str] = Counter()
    micro_structural = 0
    with_orijinal = 0
    hood_roof_reject = 0
    damage_by_seller: dict[str, Counter[str]] = defaultdict(Counter)
    for rec, ext in detail_recs:
        parts = rec["damage_parts"] or []
        status_counts.update(p["status"] for p in parts)
        statuses = {p["part"]: p["status"] for p in parts}
        hood[statuses.get("Motor Kaputu", "yok")] += 1
        roof[statuses.get("Tavan", "yok")] += 1
        if any(p["status"] == "orijinal" for p in parts):
            with_orijinal += 1
        if statuses.get("Motor Kaputu") in NON_ORIGINAL - {"sokulup_takilmis"} or statuses.get("Tavan") in NON_ORIGINAL:
            hood_roof_reject += 1
        seller = "bireysel" if ext["corporate"] is False else "kurumsal"
        damage_by_seller[seller].update(p["status"] for p in parts)
        micro = ext["dmg"].get("micro") or []
        micro_types.update(m["damage"] for m in micro)
        if any(any(h in part_key(m["part"]) for h in STRUCTURAL_HINTS) for m in micro):
            micro_structural += 1

    prices: dict[str, dict[str, list[tuple[int, int | None]]]] = defaultdict(lambda: defaultdict(list))
    for rec, ext in zip(records, extras):
        if rec["gearbox_type"] in AUTO_TYPES and ext["tier"] != "X" and rec["price_tl"]:
            prices[family_key(rec)][str(rec["model_year"])].append((rec["price_tl"], rec["km"]))
    price_table = {}
    for fam in sorted(prices):
        years = {}
        for year in sorted(prices[fam]):
            vals = prices[fam][year]
            p = [v[0] for v in vals]
            k = [v[1] for v in vals if v[1] is not None]
            years[year] = {"n": len(p), "min": min(p), "p50": _percentile(p, 0.5), "max": max(p),
                           "km_p50": _percentile(k, 0.5)}
        price_table[fam] = years

    def fails(step: str) -> int:
        return sum(1 for s in steps if s[step] == "fail")

    return {
        "snapshot": {"source": SOURCE, "date": SNAPSHOT_DATE, "base_url": BASE, "started_at": ctx["started_at"],
                     "finished_at": ctx["finished_at"], "stop_reason": ctx["stop_reason"]},
        "requests": ctx["requests"],
        "inventory": ctx["inventory"],
        "scope": ctx["scope"],
        "detail_selection": ctx["selection"],
        "in_scope": {
            "count": len(records),
            "by_make": dict(by_make.most_common()),
            "by_make_model": dict(by_make_model.most_common()),
            "by_year": dict(sorted(by_year.items())),
            "by_make_model_year": {k: dict(sorted(v.items())) for k, v in sorted(mmy.items())},
            "data_from": dict(Counter(r["raw_ref"]["data_from"] for r in records)),
        },
        "price_band": {
            "range_tl": [PRICE_MIN, PRICE_MAX],
            "in_band": len(in_band),
            "below": sum(1 for r in records if r["price_tl"] is not None and r["price_tl"] < PRICE_MIN),
            "above": sum(1 for r in records if r["price_tl"] is not None and r["price_tl"] > PRICE_MAX),
            "unknown": sum(1 for r in records if r["price_tl"] is None),
            "in_band_by_make_model": dict(Counter(f"{r['make']} {r['model']}" for r in in_band).most_common()),
            "member_price_differs": sum(1 for r in records if r["raw_ref"]["member_price_tl"] not in (None, r["price_tl"])),
            "price_changed_between_list_and_detail": sum(1 for e in extras if e["price_changed"]),
        },
        "gearbox": {
            "by_type": dict(Counter(r["gearbox_type"] for r in records).most_common()),
            "automatic": len(auto),
            "automatic_in_band": len(auto_band),
            "automatic_in_band_by_make_model": dict(Counter(f"{r['make']} {r['model']}" for r in auto_band).most_common()),
            "raw_labels": dict(Counter(r["gearbox_raw"] for r in records).most_common()),
            "label_conflicts": sum(1 for e in extras if e["label_conflict"]),
            "basis": dict(Counter(r["raw_ref"]["gearbox_basis"].split(":")[0] for r in records).most_common()),
        },
        "naive_f1_f4": {
            "rules": ("F1: tier != X (plan 'Asla' listesi: marka/motor/şanzıman, elektrikli, hafif ticari); "
                      "F2: 950.000 <= price_tl <= 1.300.000; F3: gearbox_type otomatik sınıflardan biri "
                      "(strict) / unknown da geçer (lenient); F4: heavy_damage != true, LPG yok, MA plaka yok, "
                      "ruhsat cinsi ticari/taksi değil (bilinmeyen = geçer)"),
            "f1_fail": fails("F1"), "f2_fail": fails("F2"), "f3_fail": fails("F3"),
            "f3_unknown": sum(1 for s in steps if s["F3"] == "unknown"), "f4_fail": fails("F4"),
            "f4_unknown": sum(1 for s in steps if s["F4"] == "unknown"),
            "pass_strict": pass_strict, "pass_lenient": pass_lenient,
            "tiers_of_passing": dict(Counter(p["tier"] for p in passing)),
            "passing_by_family": passing_by_family,
            "tier_counts_all": dict(Counter(e["tier"] for e in extras)),
            "x_reasons": dict(Counter(e["tier_reason"] for e in extras if e["tier"] == "X").most_common()),
            "passing": passing,
        },
        "detail": {
            "fetched_or_cached": len(detail_recs),
            "damage_basis": dict(Counter(r["raw_ref"]["damage_basis"] for r, _ in detail_recs).most_common()),
            "damage_conflicts": sum(1 for r, _ in detail_recs if r["raw_ref"]["damage_conflicts"]),
            "with_plate": sum(1 for r, _ in detail_recs if r["plate"]),
            "private_sellers": sum(1 for _, e in detail_recs if e["corporate"] is False),
            "diagram_status_counts": dict(status_counts.most_common()),
            "diagram_status_by_seller": {k: dict(v.most_common()) for k, v in damage_by_seller.items()},
            "hood_status": dict(hood.most_common()),
            "roof_status": dict(roof.most_common()),
            "adverts_with_any_orijinal_mark": with_orijinal,
            "hood_or_roof_painted_replaced": hood_roof_reject,
            "micro_damage_types": dict(micro_types.most_common()),
            "adverts_with_micro_damage_on_roof_pillar_etc": micro_structural,
            "pdf_links_found": ctx["pdf_links_found"],
            "ruhsat_tipi": dict(Counter(e["ruhsat"] for _, e in detail_recs).most_common()),
            "ruhsat_cinsi": dict(Counter(e["ruhsat_cinsi"] for _, e in detail_recs).most_common()),
            "warranty_values": dict(Counter((r["warranty"] or {}).get("package") for r in records).most_common()),
            "detail_errors": ctx["detail_errors"],
        },
        "prices_automatic_in_scope": price_table,
    }


# =========================================================================== notes.md (Turkish, short)


def _fmt(n: Any) -> str:
    if isinstance(n, int):
        return f"{n:,}".replace(",", ".")
    return str(n)


def build_notes(summary: dict[str, Any], ctx: dict[str, Any]) -> str:
    req = summary["requests"]
    inv = summary["inventory"]
    ins = summary["in_scope"]
    band = summary["price_band"]
    gb = summary["gearbox"]
    nf = summary["naive_f1_f4"]
    det = summary["detail"]
    lines: list[str] = []
    add = lines.append
    add(f"# Otokoç 2. El — piyasa fotoğrafı ({SNAPSHOT_DATE})")
    add("")
    add("## Kısaca")
    add(f"- Envanter: **{_fmt(inv['sitemap_adverts'])}** ilan (sitemap), liste sayfalarından "
        f"**{_fmt(inv['list_cards'])}** kart okundu.")
    add(f"- Kapsam içi (16 marka, binek, elektrikli değil): **{_fmt(ins['count'])}** ilan → `listings.jsonl`.")
    add(f"- Fiyat bandında (950.000–1.300.000 TL): **{_fmt(band['in_band'])}**; bunların "
        f"**{_fmt(gb['automatic_in_band'])}**'i gerçek otomatik.")
    add(f"- Naif F1–F4'ü geçen: **{_fmt(nf['pass_strict'])}** (vitesi belirsizler de sayılırsa "
        f"{_fmt(nf['pass_lenient'])}). Liste: `summary.json` → `naive_f1_f4.passing`.")
    basis = det["damage_basis"]
    add(f"- Detay sayfası okunan: **{_fmt(det['fetched_or_cached'])}** (plaka, boya/değişen). Şemalı: "
        f"{_fmt(basis.get('svg', 0))}, \"tüm parçalar orijinal\" kutulu: {_fmt(basis.get('box_all_original', 0))}. "
        f"Kaput veya tavanı boyalı/değişen: {_fmt(det['hood_or_roof_painted_replaced'])}.")
    add("- Ekspertiz PDF'i: sitede yok" + (" (bulunan link: " + str(det["pdf_links_found"]) + ")"
                                           if det["pdf_links_found"] else "") + ". `pdfs/` boş.")
    add("- Otokoç fiyatları sabit, pazarlık payı ~0–2 % (spec 6.5); araştırmaya göre piyasa düzeyinde/üstünde "
        "(`docs/research/arabam_and_others.json`): kelepirden çok **fiyat referansı** ve güvenli yedek.")
    add("")
    add("## Bant içinde, naif F1–F4'ü geçen otomatikler (aile bazında)")
    add("| Kademe · aile | Adet | Fiyat (min–orta–max) | Orta km | Yıl | Kaput/Tavan (detaylı olanlar) |")
    add("|---|---|---|---|---|---|")
    for fam, row in nf["passing_by_family"].items():
        price_txt = f"{_fmt(row['price_min'])}–{_fmt(row['price_p50'])}–{_fmt(row['price_max'])}"
        hood_roof = ", ".join(f"{k} ×{v}" for k, v in row["hood_roof_status"].items()) or "-"
        add(f"| {fam} | {row['n']} | {price_txt} | {_fmt(row['km_p50'])} | {row['years']} | {hood_roof} |")
    add("")
    add("Kaput/Tavan sütunu `kaput/tavan` durumudur; `belirtilmemis` = Otokoç işaretlememiş (temiz demek değil).")
    add("")
    add("## Nasıl toplandı")
    add("| Adım | İstek |")
    add("|---|---|")
    for kind in ("robots", "sitemap", "list", "detail", "pdf"):
        add(f"| {kind} | {_fmt(req['by_kind'].get(kind, 0))} |")
    add(f"| **toplam (betik)** | **{_fmt(req['total_network'])}** |")
    add(f"| betikten önce keşif (elle) | {_fmt(req['exploration_before_script'])} |")
    add(f"| önbellekten (istek yok) | {_fmt(req['cache_hits'])} |")
    add("")
    add(f"- Sıra: robots.txt → `/sitemap/adverts.xml` → `/ikinci-el?page=1..{inv['list_pages']}` (15 kart/sayfa) → "
        "öncelikli detay sayfaları. Her istek `kelepir.net.http.make_client` ile (sahibinden/arabam engeli).")
    add(f"- İstekler arası en az {req['min_interval_s']} sn, UA `KelepirRadar/1.0 (kisisel kullanim)`, "
        "robots.txt `User-agent: *` kuralları her URL için kontrol edildi (`/api/` vb. hiç istenmedi).")
    stop = summary["snapshot"]["stop_reason"] or ""
    challenge = f"**VAR — durduruldu: {stop}**" if stop.startswith("bot engeli") else "yok"
    add(f"- Bot engeli: {challenge}. HTTP durumları: {req['statuses']}."
        + (f" Not: {stop}." if stop and not stop.startswith("bot engeli") else ""))
    sel = summary["detail_selection"]
    add(f"- Detay seçimi (seviye ≤ {sel['max_level']} açıldı): 0) bant içi + otomatik, 1) 850 bin–1,45 M otomatik, "
        "2) bant içi etiket çelişkisi/robotize, 3) bant dışı P1/P2 otomatik. Bant içi manueller (4) ve diğerleri (6) "
        "açılmadı: yalnız liste kartı verisiyle (`raw_ref.data_from = \"list\"`). "
        f"Seviye sayıları: {sel['levels']}; açılan: {sel['details_by_level']}.")
    add("")
    add("## Alanlar nereden geliyor")
    add("| Alan | Kaynak |")
    add("|---|---|")
    add("| title, make, model, version | liste kartı `advertName` (`MARKA-MODEL-VERSİYON`); bireysel ilanda serbest başlık → version = motor + donanım |")
    add("| model_year, km, price_tl, gearbox_raw, fuel, color, city, warranty | liste kartı `specifications`, `prices` (Perakende), `cityName` |")
    add("| lastmod | sitemap'te `<lastmod>` yok → kart `confirmationDate` (yoksa detay `advertDate`), +03:00 |")
    add("| plate | detay `Plaka No` (bireysel ilanlarda boş) |")
    add("| body | detay `Gövde/Kasa Tipi`, yoksa URL'deki kasa kelimesi |")
    add("| dealer | detay `adverter.branchName` (kurumsal) / \"Bireysel satıcı\"; detay yoksa kart `advertiserTypeName` |")
    add("| damage_parts | detay SVG şeması `aria-label=\"Parça: Durum\"` + şemada olmayan parçalar için `appearances` "
        "(mikro hasar hariç). Şema yerine \"Tüm parçalar orijinaldir\" kutusu varsa 13 parça `orijinal` "
        "(`raw_ref.damage_basis`: `svg` / `box_all_original`) |")
    add("| tramer_tl, damage_count, heavy_damage, lien_flags | sitede yok → `null` (açıklama metni olursa ipucu aranır) |")
    add("| raw_ref | ilan no, veri kaynağı, üye fiyatı, ilçe, ruhsat, vites gerekçesi, naif kademe, mikro hasarlar, son bakım |")
    add("")
    add("## Kod eşlemeleri")
    add("- **Boya durumu:** Orijinal→`orijinal`, Boyalı/Boyanmış→`boyali`, Lokal Boyalı→`lokal_boyali`, "
        "Değişen/Değişen Parça/Değişmiş→`degisen`, Sökülüp Takılmış→`sokulup_takilmis`, Belirtilmemiş→`belirtilmemis`.")
    add("- **Mikro hasar** (`microDamage: true`: Çizik, Göçük, Ezik, Kırık, Dolu Hasarı …) boya/değişen değildir; "
        "`damage_parts`'a girmez, `raw_ref.micro_damage`'da durur.")
    add("- **Vites:** önce sürüm metnindeki kelime (Easy-R/Dualogic/MMT/M-M/Easytronic… → `amt`; E-CVT → `hybrid_ecvt`; "
        "Toyota HYBRID → `hybrid_ecvt`; X-Tronic/Multidrive S/CVT/IVT → `cvt`; EDC/DSG/DCT/PowerShift → `dct`; "
        "AT/AT6/EAT8/Tiptronic → `torque_converter`), sonra ilanın vites alanı. Yalnız \"Otomatik\" yazıyorsa marka/motor "
        "varsayılanı (`raw_ref.gearbox_basis = default:...`), bulunamazsa `unknown`. \"Yarı Otomatik\" tek başına → `unknown`.")
    add("- **Yakıt:** benzin | dizel | hibrit | elektrik | benzin_lpg. Toyota hibritler sitede \"Benzin\" yazıyor; "
        "sürümde HYBRID varsa `hibrit` yapıldı.")
    add("- **Kasa:** sedan, hatchback, suv, crossover, station_wagon, mpv, coupe, cabrio (renew betiğiyle aynı sözlük).")
    add("")
    add("## Tuhaflıklar")
    for quirk in ctx["quirks"]:
        add(f"- {quirk}")
    add("")
    add("## Hatalar")
    if ctx["errors"]:
        for err in ctx["errors"][:40]:
            add(f"- {err}")
    else:
        add("- Yok.")
    add("")
    add("## Sınırlar")
    add("- F1–F4 **naif**: TSB varyant-yıl tablosu yok, ağır hasar ve taksi geçmişi sitede yazmıyor (bilinmiyor = geçti "
        "sayıldı). Gerçek karar uygulamanın kurallarında.")
    add("- Kademe (P1/P2/Dikkat/X) plan listesinin sade bir kopyası; `config/models.yaml` dolunca oradan alınmalı.")
    add("- Fiyat = perakende fiyat (`Perakende Fiyatı`); üye fiyatı farklıysa `raw_ref.member_price_tl`.")
    add("")
    return "\n".join(lines)


# =========================================================================== main


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Otokoç İkinci El market snapshot (task M3)")
    parser.add_argument("--out", type=Path, default=Path("samples/market") / SNAPSHOT_DATE / "otokoc")
    parser.add_argument("--max-requests", type=int, default=490, help="hard cap on network requests")
    parser.add_argument("--min-interval", type=float, default=2.0, help="seconds between requests (>= 1.5)")
    parser.add_argument("--reserve", type=int, default=4, help="requests kept back for PDFs/redirects")
    parser.add_argument("--max-details", type=int, default=10_000, help="cap on detail pages fetched")
    parser.add_argument("--max-level", type=int, default=3,
                        help="fetch details only up to this selection level (0 in band+auto ... 6 rest)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="scratch cache (contains personal data!)")
    parser.add_argument("--offline", action="store_true", help="use the cache only (no network)")
    parser.add_argument("--seed", action="append", default=[], metavar="URL=PATH",
                        help="pre-load an earlier download into the cache")
    parser.add_argument("--exploration-requests", type=int, default=0,
                        help="requests made by hand before this script (reported in notes)")
    args = parser.parse_args(argv)
    if args.min_interval < 1.5:
        parser.error("--min-interval must be >= 1.5 s")
    return args


def _in_band(rec: Mapping[str, Any]) -> bool:
    return rec["price_tl"] is not None and PRICE_MIN <= rec["price_tl"] <= PRICE_MAX


RAW_PICKS: list[tuple[str, Callable[[dict[str, Any], dict[str, Any]], bool]]] = [
    ("Toyota 1.8 Hybrid (P1, kurumsal, SVG şemalı sayfa)",
     lambda r, e: r["make"] == "Toyota" and r["gearbox_type"] == "hybrid_ecvt" and e["corporate"] is True
     and r["raw_ref"]["damage_basis"] == "svg"),
    ("Megane 4 EDC (P1, bant içi)",
     lambda r, e: r["make"] == "Renault" and fold(r["model"]).startswith("megane") and r["gearbox_type"] == "dct"
     and _in_band(r)),
    ("Egea DCT (P1, bant içi) — şema yerine 'Tüm parçalar orijinaldir' kutusu olan sayfa",
     lambda r, e: r["make"] == "Fiat" and fold(r["model"]).startswith("egea") and r["gearbox_type"] in AUTO_TYPES
     and _in_band(r) and r["raw_ref"]["damage_basis"] == "box_all_original"),
    ("Bireysel satıcı (şema parça parça 'Orijinal', plaka gizli)",
     lambda r, e: e["corporate"] is False and any(p["status"] == "orijinal" for p in (r["damage_parts"] or []))
     and r["raw_ref"]["damage_basis"] == "svg"),
    ("Kaput/tavan işlemli veya lokal boya / sökülüp takılmış (kural testleri için)",
     lambda r, e: any((p["part"] in ("Motor Kaputu", "Tavan") and p["status"] in NON_ORIGINAL)
                      or p["status"] in ("lokal_boyali", "sokulup_takilmis") for p in (r["damage_parts"] or []))),
]
RAW_FALLBACKS: list[tuple[str, Callable[[dict[str, Any], dict[str, Any]], bool]]] = [
    ("Egea otomatik (bant içi)",
     lambda r, e: r["make"] == "Fiat" and fold(r["model"]).startswith("egea") and r["gearbox_type"] in AUTO_TYPES
     and _in_band(r)),
    ("Clio 5 X-Tronic (bant içi)", lambda r, e: r["make"] == "Renault" and r["gearbox_type"] == "cvt" and _in_band(r)),
    ("P1 otomatik (detaylı)", lambda r, e: e["tier"] == "P1" and r["gearbox_type"] in AUTO_TYPES),
]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    out: Path = args.out
    raw_dir, pdf_dir = out / "raw", out / "pdfs"
    fetcher = Fetcher(max_requests=args.max_requests, min_interval=args.min_interval, cache_dir=args.cache_dir,
                      offline=args.offline)
    for seed in args.seed:
        url, _, path = seed.partition("=")
        fetcher.seed(url.strip(), Path(path.strip()))
    started = now_tr()
    errors: list[str] = []
    detail_errors: list[str] = []
    stop_reason: str | None = None
    sitemap: list[tuple[str, str | None]] = []
    cards: dict[str, tuple[dict[str, Any], int]] = {}
    list_pages = 0
    html_by_advert: dict[str, str] = {}
    items: dict[str, Listing] = {}
    pdf_links: list[str] = []
    try:
        robots_page = fetcher.get(ROBOTS_URL, kind="robots", check_robots=False)
        fetcher.robots = parse_robots(robots_page.text)
        print(f"robots: {len(fetcher.robots.rules)} rules for '*'", flush=True)
        sitemap = parse_sitemap(fetcher.get(SITEMAP_URL, kind="sitemap").text)
        print(f"sitemap: {len(sitemap)} urls", flush=True)
        page_no, total_pages = 1, None
        while True:
            url = LIST_URL if page_no == 1 else f"{LIST_URL}?page={page_no}"
            page = fetcher.get(url, kind="list")
            paging, vehicles = parse_list_page(page.text)
            list_pages = page_no
            if paging and total_pages is None:
                total_pages = to_int(paging.get("totalPage"))
            for card in vehicles:
                info = parse_slug(f"{BASE}/ilan/{card['slug']}")
                advert_no = clean_str(card.get("id")) or (info or {}).get("advert_no")
                if advert_no and advert_no not in cards:
                    cards[advert_no] = (card, page_no)
            if page_no % 10 == 0:
                print(f"list page {page_no}/{total_pages}: {len(cards)} cards, {fetcher.count} requests", flush=True)
            if not vehicles or total_pages is None or page_no >= total_pages:
                break
            page_no += 1
    except ChallengeDetected as exc:
        stop_reason = f"bot engeli: {exc}"
    except BudgetExceeded as exc:
        stop_reason = f"bütçe: {exc}"
    except RobotsDisallowed as exc:
        errors.append(f"robots.txt izin vermedi: {exc}")
    except Exception as exc:  # network failure after the retry: keep what we have
        errors.append(f"liste taraması yarıda kaldı: {type(exc).__name__}: {exc}")

    # ---------------------------------------------------------------- scope
    sitemap_ids: dict[str, str] = {}
    for loc, _lastmod in sitemap:
        info = parse_slug(loc)
        if info:
            sitemap_ids.setdefault(info["advert_no"], loc)
    all_ids = set(sitemap_ids) | set(cards)
    scope_counter: Counter[str] = Counter()
    inv_make: Counter[str] = Counter()
    inv_body: Counter[str] = Counter()
    advertiser_types: Counter[str] = Counter()
    for advert_no in sorted(all_ids, key=int):
        card, page_no = cards.get(advert_no, (None, None))
        url = sitemap_ids.get(advert_no) or f"{BASE}/ilan/{card['slug']}"
        slug = parse_slug(url) or {"advert_no": advert_no, "body_slug": None, "make_slug": None, "rest": ""}
        spec = (card or {}).get("specifications") or {}
        inv_make[canonical_make(spec.get("make")) or canonical_make(slug.get("make_slug")) or "?"] += 1
        inv_body[slug.get("body_slug") or "?"] += 1
        if card:
            advertiser_types[clean_str(card.get("advertiserTypeName")) or "?"] += 1
        ok, reason = slug_scope(slug, card)
        scope_counter[reason] += 1
        if ok:
            items[advert_no] = Listing(advert_no=advert_no, url=url, slug=slug, card=card, list_page=page_no)
    print(f"in scope: {len(items)} of {len(all_ids)}", flush=True)

    # ---------------------------------------------------------------- details
    ordered = sorted(((selection_key(i), i) for i in items.values()), key=lambda pair: pair[0])
    levels = Counter(key[0] for key, _ in ordered)
    detail_levels: Counter[int] = Counter()
    fetched_details = 0
    for key, item in ordered:
        cached = fetcher.cached(item.url)
        if stop_reason and cached is None:
            continue
        if cached is None:
            if key[0] > args.max_level or fetched_details >= args.max_details \
                    or fetcher.remaining() <= args.reserve:
                continue
        try:
            page = fetcher.get(item.url, kind="detail")
        except ChallengeDetected as exc:
            stop_reason = f"bot engeli: {exc}"
            continue
        except BudgetExceeded:
            continue
        except RobotsDisallowed as exc:
            errors.append(f"robots.txt izin vermedi: {exc}")
            continue
        except Exception as exc:  # network failure on one page: record and go on
            detail_errors.append(f"{item.advert_no}: {type(exc).__name__}")
            continue
        if not page.from_cache:
            fetched_details += 1
        if page.status != 200:
            detail_errors.append(f"{item.advert_no}: HTTP {page.status}")
            item.detail_error = f"HTTP {page.status}"
            continue
        try:
            detail = parse_detail(page.text)
        except Exception as exc:  # parser bug on one page must not kill the snapshot
            detail_errors.append(f"{item.advert_no}: parse {type(exc).__name__}: {exc}")
            continue
        if not detail.gtm and not detail.json_ld:
            detail_errors.append(f"{item.advert_no}: detay verisi bulunamadı")
            continue
        item.detail = detail
        item.detail_fetched_at = page.fetched_at
        detail_levels[key[0]] += 1
        html_by_advert[item.advert_no] = page.text
        pdf_links.extend(detail.pdf_links)
        if fetched_details and fetched_details % 25 == 0 and not page.from_cache:
            print(f"details: {fetched_details} fetched, {fetcher.count} requests", flush=True)

    # ---------------------------------------------------------------- PDFs (only if the site links any)
    pdf_saved: list[str] = []
    for link in sorted(set(pdf_links))[:3]:
        if fetcher.remaining() <= 0 or stop_reason:
            break
        host = urlsplit(link).hostname or ""
        if host.endswith("otokocikinciel.com") and fetcher.robots and not fetcher.robots.allowed(link):
            continue
        try:
            page = fetcher.get(link, kind="pdf")
        except Exception as exc:
            errors.append(f"pdf {link}: {type(exc).__name__}")
            continue
        if page.status == 200 and page.text.startswith("%PDF"):
            errors.append(f"pdf bulundu ama kişisel veri kontrolü yapılmadan kaydedilmedi: {link}")

    # ---------------------------------------------------------------- records
    records: list[dict[str, Any]] = []
    extras: list[dict[str, Any]] = []
    built: list[tuple[Listing, dict[str, Any], dict[str, Any]]] = []
    for item in items.values():
        rec, ext = build_record(item, raw_file=None)
        built.append((item, rec, ext))

    # representative raw files
    raw_dir.mkdir(parents=True, exist_ok=True)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    chosen: dict[str, str] = {}
    for why, pick in RAW_PICKS + RAW_FALLBACKS:
        if len(chosen) >= 5:
            break
        for item, rec, ext in sorted(built, key=lambda t: (t[1]["price_tl"] or 0)):
            if item.detail is None or item.advert_no in chosen or item.advert_no not in html_by_advert:
                continue
            content = clean_str((item.detail.open_advert.get("summary") or {}).get("content")
                                if isinstance(item.detail.open_advert.get("summary"), dict) else None)
            if content:
                continue  # free text may carry personal data
            if pick(rec, ext):
                chosen[item.advert_no] = why
                break
    raw_written: list[str] = []
    for advert_no, why in chosen.items():
        item = items[advert_no]
        det = item.detail
        assert det is not None
        html_text = html_by_advert[advert_no]
        names, phones = personal_strings(det, html_text)
        clean_html = sanitize_html(html_text, names, phones)
        rec, ext = build_record(item, raw_file=f"raw/{advert_no}.json")
        payload = {
            "advert_no": advert_no,
            "url": item.url,
            "fetched_at": item.detail_fetched_at,
            "why": why,
            "note": "Kişisel veriler (danışman/satıcı adı, maskeli telefon) ve resim linklerinin SAS imzaları çıkarıldı.",
            "list_card": sanitize_card(item.card) if item.card else None,
            "json_ld": det.json_ld or None,
            "gtm_payload": sanitize_gtm(det.gtm) if det.gtm else None,
            "open_advert": sanitize_open_advert(det.open_advert) if det.open_advert else None,
            "appearances": sanitize_appearances(det.appearances),
            "svg_parts": [{"part": p, "status": s} for p, s in det.svg_parts],
            "detail_rows": det.rows,
            "maintenance": det.maintenance or None,
            "record": rec,
        }
        blob = json.dumps(payload, ensure_ascii=False, indent=1)
        if any(fold(n) in fold(blob) for n in names):
            errors.append(f"raw {advert_no}: kişisel veri temizlenemedi, kaydedilmedi")
            continue
        (raw_dir / f"{advert_no}.json").write_text(blob + "\n", encoding="utf-8")
        raw_written.append(f"raw/{advert_no}.json")
        if clean_html is not None:
            (raw_dir / f"{advert_no}.html.gz").write_bytes(gzip.compress(clean_html.encode("utf-8"), mtime=0))
            raw_written.append(f"raw/{advert_no}.html.gz")
        else:
            errors.append(f"raw {advert_no}: HTML temizliği doğrulanamadı, yalnız JSON kaydedildi")

    for item, rec, ext in built:
        if item.advert_no in chosen and f"raw/{item.advert_no}.json" in raw_written:
            rec["raw_ref"]["raw_file"] = f"raw/{item.advert_no}.json"
        records.append(rec)
        extras.append(ext)
    order = sorted(range(len(records)), key=lambda i: (records[i]["make"] or "", records[i]["model"] or "",
                                                       records[i]["price_tl"] or 0, records[i]["url"]))
    records = [records[i] for i in order]
    extras = [extras[i] for i in order]

    # ---------------------------------------------------------------- outputs
    out.mkdir(parents=True, exist_ok=True)
    with (out / "listings.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for rec in records:
            handle.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if not any(pdf_dir.iterdir()):
        (pdf_dir / "README.txt").write_text(
            "Otokoç 2. El ilan sayfalarında ekspertiz raporu PDF'i yok (ekspertiz bilgisi sayfada parça listesi ve\n"
            "hasar fotoğrafları olarak veriliyor). Bu yüzden bu klasör boş. Ayrıntı: ../notes.md\n",
            encoding="utf-8")

    in_sitemap_not_list = sorted(set(sitemap_ids) - set(cards), key=int)
    in_list_not_sitemap = sorted(set(cards) - set(sitemap_ids), key=int)
    quirks = [
        "Boya/değişen iki biçimde geliyor: (a) en az bir boyalı/değişen kaydı varsa SVG şema çıkıyor ve **kaydı olmayan "
        "parçalar \"Belirtilmemiş\"** yazıyor (\"Orijinal\" değil); (b) hiç kayıt yoksa şema yerine \"Araçta boya veya "
        "değişen parça kaydı bulunmamaktadır. Tüm parçalar orijinaldir.\" kutusu var. Yani (a)'daki Belirtilmemiş "
        "büyük olasılıkla \"kayıt yok\" demek; ama kural gereği bilinmiyor sayıldı → kaput/tavan için bu ilanlar "
        "📞 ARA'ya düşer. Bireysel ilanlarda şema parça parça \"Orijinal\" işaretli.",
        "Sitemap'te `<lastmod>` yok; yeni ilanı bulmak için URL kümesi karşılaştırılmalı. Fiyat değişimi sitemap'ten "
        "anlaşılmaz; liste kartındaki `confirmationDate` ve fiyat `date` alanı değişiyor.",
        "Liste sırası `confirmationDate` (yeniden onaylanan eski ilan başa çıkıyor); taramada sayfa kayması olabilir → "
        f"sitemap'te olup listede görünmeyen: {len(in_sitemap_not_list)}, listede olup sitemap'te olmayan: "
        f"{len(in_list_not_sitemap)}.",
        "Fiyat iki tane: Üye Fiyatı (pricingType 1) ve Perakende Fiyatı (2); `price_tl` = perakende. "
        "Farklı olan ilan sayısı: {member_diff}.",
        "Sitede bireysel satıcı ilanları da var (`corporateUser: false`): plaka gizli, şema \"Orijinal\" işaretli, "
        "fiyat tek. Bunlarda başlık serbest metin (version = motor + donanım).",
        "Toyota hibritlerde yakıt alanı \"Benzin\", `Motor Gücü` \"1.8 Benzin HP:122\" → hibritlik sürüm adından.",
        "Detay sayfasında danışman adı (`adverter.firstName`), bireyselde satıcı adı-soyadı ve maskeli telefon var: "
        "hiçbiri yazılmadı. Ekspertiz fotoğraf linkleri imzalı (SAS `sig=`), imzalar silindi.",
        "Mikro hasar listesinde tavan/direk göçüğü ve dolu hasarı da çıkabiliyor (ör. \"SolTavanSütunu: Göçük\"); "
        "bunlar işlem değil ama ARA sorusu için değerli.",
        "Sınıf adları hash'li CSS modülü (`bmPgNq_...`); ayrıştırıcı bunlara değil JSON-LD, RSC (`self.__next_f`) "
        "yükü ve `aria-label` metinlerine dayanıyor.",
    ]
    ctx: dict[str, Any] = {
        "started_at": started,
        "finished_at": now_tr(),
        "stop_reason": stop_reason,
        "requests": {
            "total_network": fetcher.count,
            "by_kind": dict(fetcher.by_kind),
            "statuses": dict(fetcher.statuses),
            "cache_hits": fetcher.cache_hits,
            "exploration_before_script": args.exploration_requests,
            "grand_total_incl_exploration": fetcher.count + args.exploration_requests,
            "cap": args.max_requests,
            "min_interval_s": args.min_interval,
        },
        "inventory": {
            "sitemap_adverts": len(sitemap_ids),
            "sitemap_has_lastmod": any(lm for _, lm in sitemap),
            "list_pages": list_pages,
            "list_cards": len(cards),
            "in_sitemap_not_in_list": in_sitemap_not_list[:50],
            "in_list_not_in_sitemap": in_list_not_sitemap[:50],
            "by_make": dict(inv_make.most_common()),
            "by_body_slug": dict(inv_body.most_common()),
            "advertiser_types": dict(advertiser_types.most_common()),
        },
        "scope": {"in_scope": scope_counter.get("in_scope", 0),
                  "excluded": {k: v for k, v in scope_counter.items() if k != "in_scope"}},
        "pdf_links_found": sorted(set(pdf_links))[:10],
        "detail_errors": detail_errors[:50],
        "selection": {
            "max_level": args.max_level,
            "levels": {str(k): v for k, v in sorted(levels.items())},
            "details_by_level": {str(k): v for k, v in sorted(detail_levels.items())},
            "legend": {"0": "bant içi + otomatik etiket/kelime", "1": "850 bin-1,45 M otomatik",
                       "2": "bant içi etiket çelişkisi/robotize veya fiyatsız otomatik",
                       "3": "bant dışı P1/P2 otomatik", "4": "bant içi manuel", "5": "fiyatsız manuel",
                       "6": "diğer"},
        },
    }
    summary = build_summary(records, extras, ctx)
    member_diff = _fmt(summary["price_band"]["member_price_differs"])
    ctx["quirks"] = [q.replace("{member_diff}", member_diff) for q in quirks]
    ctx["errors"] = errors + detail_errors
    summary["requests"]["log_tail"] = fetcher.log[-5:]
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (out / "notes.md").write_text(build_notes(summary, ctx), encoding="utf-8")
    fetcher.close()
    print(json.dumps({"requests": fetcher.count, "cache_hits": fetcher.cache_hits, "in_scope": len(records),
                      "details": summary["detail"]["fetched_or_cached"], "raw": raw_written,
                      "stop_reason": stop_reason, "errors": len(errors) + len(detail_errors)}, ensure_ascii=False))
    return 0 if stop_reason is None or stop_reason.startswith("bütçe") else 2


if __name__ == "__main__":
    sys.exit(main())
