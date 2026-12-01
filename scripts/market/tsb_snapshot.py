#!/usr/bin/env python3
"""TSB kasko value list snapshot for Kelepir Radar (task M4, spec 6.5).

Steps (all three run by default):

1. fetch  - checks robots.txt, reads ``GetMonthList`` (``Id`` is NOT the calendar month; the
            calendar month is ``MonthOrder``/``Name``), asks ``GetInsuranceDataArchiveFile`` for
            the current month and then the previous one, and downloads the newest list plus the
            month before it into ``samples/market/tsb/raw/``. The archive endpoint can re-export a
            month on demand under a new R number (docs/research/verify_valuation_market.json), so
            it is called at most once per month per run (3 calls at most) and a raw file that is
            already on disk is never downloaded again (``--force`` overrides).
2. parse  - reads sheet "Smarka" (title row 1, header row 2: Marka Kodu | Tip Kodu | Marka Adi |
            Tip Adi | 2026 ... 2012) with openpyxl. Both XML encodings are handled: inlineStr
            (codes as text, no <dimension>) and sharedStrings (numeric codes and years). Writes
            ``tsb_<YYYYMM>.jsonl`` with the brands in scope only:
            ``{brand_code, type_code, key, brand, type_name, values}``; ``values`` maps model
            year -> whole TL, newest year first; zero cells (= no value that year) are omitted;
            codes are ints and names are whitespace-normalised (runs of spaces -> one space).
3. report - ``priority_values.md`` (Turkish summary of the priority variants + variant-existence
            checks) and ``priority_types.json`` (matched TSB types per variant).

``manifest.json`` records, per list, the URL, revision, sha256, Last-Modified, download time, cell
encoding and row counts (spec 6.5: dated snapshots + sha256).

All HTTP goes through ``kelepir.net.http.make_client`` (sahibinden/arabam denylist, >= 2.5 s per
host). A bot challenge or an unexpected HTML page stops the run; it is never bypassed.

Usage (repo root, PowerShell):
    .\\.venv\\Scripts\\python.exe -I scripts/market/tsb_snapshot.py              # fetch+parse+report
    .\\.venv\\Scripts\\python.exe -I scripts/market/tsb_snapshot.py --offline    # reuse raw/ files
    .\\.venv\\Scripts\\python.exe -I scripts/market/tsb_snapshot.py --file X.xlsx --out-dir D
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import sys
import tempfile
import warnings
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.robotparser import RobotFileParser

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT_DIR = REPO_ROOT / "samples" / "market" / "tsb"

BASE_URL = "https://www.tsb.org.tr"
ROBOTS_URL = BASE_URL + "/robots.txt"
MONTH_LIST_URL = BASE_URL + "/InsuranceData/GetMonthList"
ARCHIVE_URL = BASE_URL + "/InsuranceData/GetInsuranceDataArchiveFile"
ARCHIVE_FILE_RE = re.compile(
    r"^/?content/InsuranceExcelFiles/(?P<ym>20\d{2}(?:0[1-9]|1[0-2]))R(?P<rev>\d{1,3})\.xlsx$", re.I
)
RAW_NAME_RE = re.compile(r"(?P<ym>20\d{2}(?:0[1-9]|1[0-2]))R(?P<rev>\d{1,3})", re.I)

SHEET_NAME = "Smarka"
HEADER_SCAN_ROWS = 10
MAX_XLSX_BYTES = 60 * 1024 * 1024
MAX_UNZIPPED_BYTES = 600 * 1024 * 1024
MIN_INTERVAL_S = 2.5  # politeness: >= 1.5 s between requests to the same host
HTTP_TIMEOUT_S = 60.0
MAX_ARCHIVE_CALLS = 3
REPORT_YEARS = tuple(range(2015, 2025))
CHALLENGE_MARKERS = (
    "cf-chl",
    "challenge-platform",
    "/cdn-cgi/challenge",
    "just a moment",
    "attention required",
    "captcha",
)

# Brand name (Marka Adi) -> Marka Kodu as seen in 202611R3 (parsed 2026-11-29). Codes are
# re-resolved from the names on every run; a mismatch is reported, never silently trusted.
# "FORD /USA" (175, US imports) and "FIAT" (52, imports) are deliberately not in scope.
BRANDS_IN_SCOPE: dict[str, int] = {
    "TOYOTA": 144,
    "RENAULT": 123,
    "RENAULT (OYAK)": 122,
    "TOFAS-FIAT": 100,
    "HONDA": 61,
    "HYUNDAI": 177,
    "KIA": 800,
    "VOLKSWAGEN": 153,
    "SKODA": 133,
    "SEAT": 19,
    "SUZUKI": 130,
    "NISSAN": 107,
    "DACIA": 445,
    "FORD": 53,
    "OPEL": 111,
    "PEUGEOT": 114,
    "CITROEN": 34,
}

MONTHS_TR = (
    "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
)  # fmt: skip
_TR_FOLD = str.maketrans(
    {"İ": "I", "ı": "I", "Ş": "S", "ş": "S", "Ğ": "G", "ğ": "G", "Ü": "U", "ü": "U",
     "Ö": "O", "ö": "O", "Ç": "C", "ç": "C", "Â": "A", "â": "A", "Î": "I", "î": "I"}
)  # fmt: skip


class TsbError(RuntimeError):
    """Fatal problem; the message (Turkish) is shown to the user."""


class BotChallengeError(TsbError):
    """The server answered with a bot challenge. Stop; never try to get around it."""


class RobotsDisallowedError(TsbError):
    """robots.txt forbids the request or could not be read safely."""


# --------------------------------------------------------------------------- small helpers


def fold_tr(text: str) -> str:
    """Upper-case ASCII fold of Turkish text with single spaces ('Kasım 2026' -> 'KASIM 2026')."""
    return " ".join(str(text).translate(_TR_FOLD).upper().split())


MONTH_BY_NAME = {fold_tr(name): number for number, name in enumerate(MONTHS_TR, start=1)}


def month_label(ym: str) -> str:
    """'202611' -> 'Kasım 2026'."""
    return f"{MONTHS_TR[int(ym[4:]) - 1]} {ym[:4]}"


def prev_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def ym_of(year: int, month: int) -> str:
    return f"{year:04d}{month:02d}"


def ym_from_title(title: str) -> str | None:
    """'Kasım 2026' -> '202611' (None if the title is not 'Month YYYY')."""
    match = re.fullmatch(r"([A-Z]+) (20\d{2})", fold_tr(title))
    if not match or match.group(1) not in MONTH_BY_NAME:
        return None
    return ym_of(int(match.group(2)), MONTH_BY_NAME[match.group(1)])


def today_tr() -> date:
    """Today's date in Europe/Istanbul (fixed UTC+3 fallback: Turkey has no DST since 2016)."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Istanbul")).date()
    except Exception:  # noqa: BLE001 - tzdata missing; the offset is constant
        return datetime.now(timezone(timedelta(hours=3))).date()


def now_iso() -> str:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Istanbul")).isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return datetime.now(timezone(timedelta(hours=3))).isoformat(timespec="seconds")


def to_int(value: Any) -> int | None:
    """Coerce an XLSX cell (int, float, numeric text) to int; None for blanks/non-numbers."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return None if value != value else int(round(value))  # NaN check
    text = str(value).strip().replace(" ", "")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+[.,]0+", text):
        return int(re.split(r"[.,]", text)[0])
    return None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def fmt_k(value: float | None) -> str:
    """Thousand TL with Turkish grouping: 1376806 -> '1.377'; None -> '—'."""
    if value is None:
        return "—"
    return f"{round(value / 1000):,}".replace(",", ".")


def fmt_int(value: int) -> str:
    """Turkish digit grouping: 12345 -> '12.345'."""
    return f"{value:,}".replace(",", ".")


def fmt_pct(value: float | None) -> str:
    """Signed percent, Turkish style: 0.4 -> '+%0,4'."""
    if value is None:
        return "—"
    sign = "+" if value > 0.05 else ("-" if value < -0.05 else "")
    return f"{sign}%{abs(value):.1f}".replace(".", ",")


def fmt_http_date(value: str | None) -> str | None:
    """'Sat, 28 Nov 2026 21:00:10 GMT' -> '29.11.2026 00:00' (Turkey time, UTC+3)."""
    if not value:
        return None
    try:
        from email.utils import parsedate_to_datetime

        stamp = parsedate_to_datetime(value).astimezone(timezone(timedelta(hours=3)))
    except (TypeError, ValueError):
        return value
    return stamp.strftime("%d.%m.%Y %H:%M")


def year_span(years: Iterable[int]) -> str:
    """[2019, 2020, 2022] -> '2019–2020, 2022'."""
    ordered = sorted(set(years))
    if not ordered:
        return "—"
    parts: list[str] = []
    start = prev = ordered[0]
    for year in ordered[1:] + [None]:  # type: ignore[list-item]
        if year is not None and year == prev + 1:
            prev = year
            continue
        parts.append(str(start) if start == prev else f"{start}–{prev}")
        if year is not None:
            start = prev = year
    return ", ".join(parts)


# --------------------------------------------------------------------------- XLSX parsing


@dataclass(frozen=True)
class TsbRow:
    brand_code: int
    type_code: int
    brand: str
    type_name: str
    values: dict[str, int]  # model year -> whole TL; zero cells omitted; newest year first

    @property
    def key(self) -> str:
        return f"{self.brand_code}-{self.type_code}"

    @property
    def key_tuple(self) -> tuple[int, int]:
        return (self.brand_code, self.type_code)

    def years(self) -> set[int]:
        return {int(y) for y in self.values}

    def to_record(self) -> dict[str, Any]:
        return {
            "brand_code": self.brand_code,
            "type_code": self.type_code,
            "key": self.key,
            "brand": self.brand,
            "type_name": self.type_name,
            "values": dict(self.values),
        }


@dataclass
class TsbSheet:
    title: str
    years: list[int]
    rows: list[TsbRow]
    skipped_rows: int = 0
    odd_cells: int = 0
    duplicate_keys: int = 0


def check_xlsx_container(path: Path) -> None:
    """Cheap sanity checks before openpyxl touches an untrusted file (size, zip, zip bomb)."""
    size = path.stat().st_size
    if size == 0 or size > MAX_XLSX_BYTES:
        raise TsbError(f"{path.name}: beklenmeyen dosya boyutu ({size} bayt)")
    with path.open("rb") as handle:
        if handle.read(4) != b"PK\x03\x04":
            raise TsbError(f"{path.name}: xlsx (zip) değil")
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            unzipped = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile as exc:
        raise TsbError(f"{path.name}: bozuk zip ({exc})") from exc
    if "xl/workbook.xml" not in names:
        raise TsbError(f"{path.name}: xl/workbook.xml yok")
    if unzipped > MAX_UNZIPPED_BYTES:
        raise TsbError(f"{path.name}: açılmış boyut çok büyük ({unzipped} bayt)")


def detect_cell_encoding(path: Path) -> str:
    """'inlineStr', 'sharedStrings', 'mixed' or 'numeric-only' (string cell storage in sheet XML)."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        sheets = sorted(n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml"))
        sample = b""
        if sheets:
            with archive.open(sheets[0]) as handle:
                sample = handle.read(1 << 20)
    inline = sample.count(b't="inlineStr"')
    shared = sample.count(b't="s"')
    if inline and not shared:
        return "inlineStr"
    if shared and not inline:
        return "sharedStrings"
    if inline and shared:
        return "mixed"
    return "sharedStrings" if "xl/sharedStrings.xml" in names else "numeric-only"


def parse_rows(rows: Iterable[Sequence[Any]]) -> TsbSheet:
    """Parse sheet rows (values only). Pure: works on any iterable of row tuples."""
    title = ""
    year_cols: list[tuple[int, int]] | None = None
    out: list[TsbRow] = []
    seen: set[str] = set()
    skipped = odd = dupes = 0
    for index, row in enumerate(rows):
        cells = list(row or ())
        if year_cols is None:
            if cells and fold_tr(str(cells[0] or "")) == "MARKA KODU":
                labels = [fold_tr(str(c or "")) for c in cells[:4]]
                if labels != ["MARKA KODU", "TIP KODU", "MARKA ADI", "TIP ADI"]:
                    raise TsbError(f"beklenmeyen başlık satırı: {cells[:4]!r}")
                year_cols = [
                    (col, year)
                    for col, cell in enumerate(cells[4:], start=4)
                    if (year := to_int(cell)) is not None and 1990 <= year <= 2100
                ]
                if not year_cols:
                    raise TsbError("başlık satırında model yılı sütunu yok")
            elif not title:
                title = next((str(c).strip() for c in cells if c not in (None, "")), "")
            if year_cols is None and index + 1 >= HEADER_SCAN_ROWS:
                raise TsbError(f"ilk {HEADER_SCAN_ROWS} satırda 'Marka Kodu' başlığı yok")
            continue
        if not cells or all(c in (None, "") for c in cells):
            continue
        brand_code = to_int(cells[0]) if len(cells) > 0 else None
        type_code = to_int(cells[1]) if len(cells) > 1 else None
        if brand_code is None or type_code is None:
            skipped += 1
            continue
        values: dict[str, int] = {}
        for col, year in year_cols:
            cell = cells[col] if col < len(cells) else None
            number = to_int(cell)
            if number is None:
                odd += cell not in (None, "")
                continue
            if (isinstance(cell, float) and not cell.is_integer()) or number < 0:
                odd += 1
            if number > 0:
                values[str(year)] = number
        row_obj = TsbRow(
            brand_code,
            type_code,
            " ".join(str(cells[2] or "").split()),
            " ".join(str(cells[3] or "").split()),
            values,
        )
        if row_obj.key in seen:
            dupes += 1
            continue
        seen.add(row_obj.key)
        out.append(row_obj)
    if year_cols is None:
        raise TsbError("'Marka Kodu' başlık satırı bulunamadı")
    return TsbSheet(title, [y for _, y in year_cols], out, skipped, odd, dupes)


def read_tsb_xlsx(path: Path) -> TsbSheet:
    """Read a TSB list with openpyxl (read-only; handles inlineStr and sharedStrings files)."""
    import openpyxl  # heavy import, only when parsing

    check_xlsx_container(path)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # "Workbook contains no default style"
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            names = workbook.sheetnames
            sheet = workbook[SHEET_NAME] if SHEET_NAME in names else workbook[names[0]]
            sheet.reset_dimensions()  # inlineStr files carry no <dimension>; read everything
            return parse_rows(sheet.iter_rows(values_only=True))
        finally:
            workbook.close()


def resolve_brand_codes(rows: Iterable[TsbRow]) -> tuple[dict[str, int], list[str]]:
    """Find the Marka Kodu of every in-scope brand name; report differences from the table."""
    seen: dict[str, set[int]] = {}
    for row in rows:
        seen.setdefault(fold_tr(row.brand), set()).add(row.brand_code)
    codes: dict[str, int] = {}
    notes: list[str] = []
    for name, expected in BRANDS_IN_SCOPE.items():
        found = seen.get(fold_tr(name))
        if not found:
            notes.append(f"{name}: dosyada yok")
            continue
        code = expected if expected in found else min(found)
        if len(found) > 1:
            notes.append(f"{name}: birden çok kod {sorted(found)}; {code} kullanıldı")
        elif code != expected:
            notes.append(f"{name}: kod {code} (beklenen {expected})")
        codes[name] = code
    return codes, notes


def write_jsonl(path: Path, rows: Iterable[TsbRow]) -> int:
    ordered = sorted(rows, key=lambda r: r.key_tuple)
    lines = [json.dumps(r.to_record(), ensure_ascii=False, separators=(",", ":")) for r in ordered]
    write_text_atomic(path, "\n".join(lines) + ("\n" if lines else ""))
    return len(lines)


# --------------------------------------------------------------------------- network


def _body_sample(text: str | None) -> str:
    return (text or "")[:65536].lower()


def ensure_no_challenge(status: int, headers: Mapping[str, str], body: str | None) -> None:
    """Raise BotChallengeError on a Cloudflare-style or captcha challenge."""
    if headers.get("cf-mitigated", "").lower() == "challenge":
        raise BotChallengeError(f"bot kontrolü (cf-mitigated: challenge, HTTP {status}); durduruldu")
    if status in (403, 429, 503) and any(m in _body_sample(body) for m in CHALLENGE_MARKERS):
        raise BotChallengeError(f"bot kontrolü sayfası (HTTP {status}); durduruldu")


class TsbClient:
    """Thin wrapper over the guarded client: robots.txt, challenge detection, JSON calls."""

    def __init__(self, log: Callable[[str], None]) -> None:
        from kelepir.net.http import USER_AGENT, make_client

        self._log = log
        self.user_agent = USER_AGENT
        self.client = make_client(
            timeout=HTTP_TIMEOUT_S,
            min_interval_s=MIN_INTERVAL_S,
            headers={"Accept": "application/json, */*;q=0.8"},
        )
        self.robots: RobotFileParser | None = None
        self.robots_status = "okunmadı"
        self.requests = 0

    def close(self) -> None:
        self.client.close()

    def load_robots(self) -> None:
        """RFC 9309: 4xx (except 401/403/429) = no rules; 5xx/401/403/429 or errors = stop."""
        resp = self.client.get(ROBOTS_URL)
        self.requests += 1
        ensure_no_challenge(resp.status_code, resp.headers, resp.text)
        if resp.status_code == 200:
            parser = RobotFileParser()
            parser.parse(resp.text.splitlines())
            self.robots = parser
            self.robots_status = "200 (kurallar uygulandı)"
        elif 400 <= resp.status_code < 500 and resp.status_code not in (401, 403, 429):
            self.robots_status = f"{resp.status_code} (robots.txt yok: kısıt yok)"
        else:
            raise RobotsDisallowedError(f"robots.txt okunamadı (HTTP {resp.status_code}); durduruldu")
        self._log(f"robots.txt: {self.robots_status}")

    def _allowed(self, url: str) -> None:
        if self.robots is not None and not self.robots.can_fetch(self.user_agent, url):
            raise RobotsDisallowedError(f"robots.txt izin vermiyor: {url}")

    def get_json(self, url: str, params: Mapping[str, Any] | None = None) -> Any:
        import httpx

        full = str(httpx.URL(url, params=params or None))
        self._allowed(full)
        resp = self.client.get(full)
        self.requests += 1
        ensure_no_challenge(resp.status_code, resp.headers, resp.text)
        if resp.status_code != 200:
            raise TsbError(f"HTTP {resp.status_code}: {full}")
        if "html" in resp.headers.get("content-type", "").lower():
            raise TsbError(f"JSON yerine HTML geldi (bot kontrolü olabilir); durduruldu: {full}")
        text = resp.text.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError as exc:
            raise TsbError(f"JSON çözülemedi: {full}") from exc

    def download(self, url: str, dest: Path) -> dict[str, Any]:
        """Stream ``url`` to ``dest`` atomically; returns size, sha256 and HTTP metadata."""
        self._allowed(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self.client.stream("GET", url) as resp:
            self.requests += 1
            if resp.status_code != 200:
                body = resp.read()[:65536].decode("utf-8", "replace")
                ensure_no_challenge(resp.status_code, resp.headers, body)
                raise TsbError(f"HTTP {resp.status_code}: {url}")
            ensure_no_challenge(resp.status_code, resp.headers, "")
            ctype = resp.headers.get("content-type", "")
            if "html" in ctype.lower():
                raise TsbError(f"xlsx yerine HTML geldi (bot kontrolü olabilir); durduruldu: {url}")
            fd, tmp_name = tempfile.mkstemp(prefix=".part-", suffix=".xlsx", dir=dest.parent)
            tmp = Path(tmp_name)
            digest = hashlib.sha256()
            size = 0
            try:
                with os.fdopen(fd, "wb") as handle:
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > MAX_XLSX_BYTES:
                            raise TsbError(f"dosya çok büyük (> {MAX_XLSX_BYTES} bayt): {url}")
                        digest.update(chunk)
                        handle.write(chunk)
                check_xlsx_container(tmp)
                os.replace(tmp, dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            return {
                "bytes": size,
                "sha256": digest.hexdigest(),
                "last_modified": resp.headers.get("last-modified"),
                "content_type": ctype,
            }


def parse_month_list(payload: Any) -> dict[int, int]:
    """GetMonthList payload -> {calendar month: TSB MonthId}. Accepts a list or {'Result': [...]}."""
    items = payload.get("Result") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise TsbError(f"GetMonthList beklenmeyen yanıt: {str(payload)[:200]}")
    mapping: dict[int, int] = {}
    for item in items:
        if not isinstance(item, dict) or item.get("Id") is None:
            continue
        by_name = MONTH_BY_NAME.get(fold_tr(str(item.get("Name", ""))))
        by_order = to_int(item.get("MonthOrder"))
        if by_name and by_order and by_name != by_order:
            raise TsbError(f"GetMonthList çelişkili ay: {item!r}")
        calendar = by_name or by_order
        if calendar and 1 <= calendar <= 12:
            mapping[calendar] = int(item["Id"])
    if len(mapping) != 12:
        raise TsbError(f"GetMonthList 12 ay döndürmedi: {sorted(mapping)}")
    return mapping


def parse_archive_payload(payload: Any) -> str | None:
    """GetInsuranceDataArchiveFile payload -> '/content/InsuranceExcelFiles/...xlsx' or None."""
    if isinstance(payload, dict):
        payload = payload.get("Result") or payload.get("FilePath") or payload.get("Path")
    if isinstance(payload, str) and payload.strip():
        return payload.strip()
    return None


def _fetch_month(
    tsb: TsbClient, raw_dir: Path, year: int, month: int, month_id: int, force: bool,
    log: Callable[[str], None],
) -> dict[str, Any] | None:  # fmt: skip
    """Ask the archive endpoint once for (year, month); download the file unless on disk."""
    ym = ym_of(year, month)
    path = parse_archive_payload(tsb.get_json(ARCHIVE_URL, {"Year": year, "MonthId": month_id}))
    if path is None:
        log(f"{month_label(ym)}: liste henüz yayımlanmamış (null)")
        return None
    match = ARCHIVE_FILE_RE.match(path)
    if not match:
        raise TsbError(f"beklenmeyen dosya yolu: {path!r}")
    if match["ym"] != ym:
        log(f"uyarı: {month_label(ym)} için {match['ym']} dosyası döndü")
    name = f"{match['ym']}R{int(match['rev'])}.xlsx"
    dest = raw_dir / name
    entry: dict[str, Any] = {
        "month": f"{match['ym'][:4]}-{match['ym'][4:]}",
        "file": name,
        "rev": int(match["rev"]),
        "url": f"{BASE_URL}/{path.lstrip('/')}",
        "archive_query": {"Year": year, "MonthId": month_id},
    }
    if dest.exists() and dest.stat().st_size > 0 and not force:
        log(f"{name}: zaten var, tekrar indirilmedi")
        entry.update(downloaded=False, bytes=dest.stat().st_size, sha256=sha256_file(dest))
        return entry
    meta = tsb.download(entry["url"], dest)
    entry.update(meta, downloaded=True, downloaded_at=now_iso())
    log(f"{name}: indirildi ({fmt_int(meta['bytes'])} bayt, Last-Modified {meta['last_modified']})")
    return entry


def fetch_latest_two(
    raw_dir: Path, *, today: date, force: bool, log: Callable[[str], None]
) -> dict[str, Any]:
    """Download the newest published list and the month before it. Returns fetch metadata."""
    import httpx

    tsb = TsbClient(log)
    files: list[dict[str, Any]] = []
    try:
        tsb.load_robots()
        month_ids = parse_month_list(tsb.get_json(MONTH_LIST_URL))
        log("GetMonthList: " + ", ".join(f"{MONTHS_TR[m - 1]}={i}" for m, i in sorted(month_ids.items())))
        year, month = today.year, today.month
        for _ in range(MAX_ARCHIVE_CALLS):  # current month first; never sweep the archive
            if len(files) == 2:
                break
            entry = _fetch_month(tsb, raw_dir, year, month, month_ids[month], force, log)
            if entry is not None:
                files.append(entry)
            year, month = prev_month(year, month)
    except httpx.HTTPError as exc:
        raise TsbError(f"ağ hatası: {type(exc).__name__}: {exc}") from exc
    finally:
        tsb.close()
    if len(files) < 2:
        log(f"uyarı: yalnız {len(files)} liste bulundu")
    return {"robots": tsb.robots_status, "requests": tsb.requests, "files": files}


# --------------------------------------------------------------------------- snapshots


@dataclass
class Snapshot:
    ym: str
    path: Path
    rev: int | None
    sheet: TsbSheet
    encoding: str
    in_scope: list[TsbRow]
    brand_codes: dict[str, int]
    brand_notes: list[str]
    jsonl: Path | None = None


def ym_rev_of(path: Path, title: str) -> tuple[str, int | None]:
    """List month from the file name (YYYYMMR{n}) or, failing that, from the title cell."""
    match = RAW_NAME_RE.search(path.name)
    if match:
        return match["ym"], int(match["rev"])
    from_title = ym_from_title(title)
    if not from_title:
        raise TsbError(f"{path.name}: ay bulunamadı (dosya adı veya A1 başlığı)")
    return from_title, None


def select_raw_files(raw_dir: Path, count: int = 2) -> list[Path]:
    """Newest ``count`` months in raw/ (highest revision per month)."""
    best: dict[str, tuple[int, Path]] = {}
    for path in raw_dir.glob("*.xlsx"):
        match = RAW_NAME_RE.fullmatch(path.stem)
        if not match:
            continue
        rev = int(match["rev"])
        if match["ym"] not in best or rev > best[match["ym"]][0]:
            best[match["ym"]] = (rev, path)
    return [best[ym][1] for ym in sorted(best, reverse=True)[:count]]


def build_snapshot(path: Path, out_dir: Path, log: Callable[[str], None]) -> Snapshot:
    sheet = read_tsb_xlsx(path)
    ym, rev = ym_rev_of(path, sheet.title)
    title_ym = ym_from_title(sheet.title)
    if title_ym and title_ym != ym:
        log(f"uyarı: {path.name} başlığı '{sheet.title}' ({title_ym}) dosya adıyla uyuşmuyor")
    codes, notes = resolve_brand_codes(sheet.rows)
    wanted = set(codes.values())
    in_scope = [row for row in sheet.rows if row.brand_code in wanted and row.values]
    snap = Snapshot(ym, path, rev, sheet, detect_cell_encoding(path), in_scope, codes, notes)
    snap.jsonl = out_dir / f"tsb_{ym}.jsonl"
    write_jsonl(snap.jsonl, in_scope)
    log(
        f"{path.name}: '{sheet.title}', {snap.encoding}, {fmt_int(len(sheet.rows))} satır, "
        f"kapsamda {fmt_int(len(in_scope))} tip -> {snap.jsonl.name}"
    )
    for note in notes:
        log(f"  marka: {note}")
    if sheet.skipped_rows or sheet.odd_cells or sheet.duplicate_keys:
        log(
            f"  uyarı: atlanan satır {sheet.skipped_rows}, sayı olmayan hücre {sheet.odd_cells}, "
            f"tekrar eden anahtar {sheet.duplicate_keys}"
        )
    return snap


def _relative(path: Path, base: Path) -> str:
    """POSIX path relative to ``base`` when inside it, else the absolute path."""
    resolved, root = path.resolve(), base.resolve()
    return resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else str(resolved)


def snapshot_manifest_entry(
    snap: Snapshot, fetched: Mapping[str, Any] | None, out_dir: Path
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "month": f"{snap.ym[:4]}-{snap.ym[4:]}",
        "label": month_label(snap.ym),
        "file": _relative(snap.path, out_dir),
        "rev": snap.rev,
        "bytes": snap.path.stat().st_size,
        "sha256": sha256_file(snap.path),
        "encoding": snap.encoding,
        "title_a1": snap.sheet.title,
        "model_years": snap.sheet.years,
        "rows_total": len(snap.sheet.rows),
        "rows_with_values_total": sum(1 for r in snap.sheet.rows if r.values),
        "rows_in_scope": len(snap.in_scope),
        "values_in_scope": sum(len(r.values) for r in snap.in_scope),
        "jsonl": _relative(snap.jsonl, out_dir) if snap.jsonl else None,
    }
    if fetched:
        for key in ("url", "last_modified", "downloaded_at", "content_type", "archive_query"):
            if fetched.get(key) is not None:
                entry[key] = fetched[key]
    return entry


# --------------------------------------------------------------------------- variant groups

R_HYB = r"\bHYB"  # HYBRID, HYB. (Corolla Cross FL)
R_MDS = r"MUL[TD]I ?DRIVE"  # MULTIDRIVE S, MULTIDRIVES, typo MULDIDRIVE S
R_EDC = r"\bEDC\b"
R_XTRONIC = r"X-?TRONIC"
R_DCT = r"DCT"  # substring on purpose: TSB writes 'M.JET130DCTGSR'
R_AT = r"\bAT\d?\b"
R_ETORQ = r"E-?TORQ"
R_E210_TRIMS = r"\b(VISION|DREAM|FLAME|PASSION)\b"
R_AUTO_ANY = r"DCT|\bAT\d?\b|OTOMAT|DUALOGIC|ROBOT|CVT|TRONIC|\bOV\b|\bAMT\b|E-?TORQ|HIBRIT"


def is_megane4(brand_code: int, name: str) -> bool:
    """Megane 4 = Bursa sedan (122 'MEGANE SEDAN') or imported HB (123), never Megane 3 rows."""
    if brand_code == 122:
        return name.startswith("MEGANE SEDAN")
    return brand_code == 123 and name.startswith("MEGANE HB") and not re.search(r"\bIII\b|\bE5\b", name)


@dataclass(frozen=True)
class Variant:
    vid: str
    label: str
    priority: str
    brands: frozenset[int]
    include: tuple[str, ...]
    exclude: tuple[str, ...] = ()
    extra: Callable[[int, str], bool] | None = None
    note: str = ""
    plan: str = ""  # model-year window as written in the approved plan ("2019–22", "2022+")

    def plan_years(self, newest: int) -> list[int]:
        """Years of the plan window; an open window ('2022+') runs to ``newest``."""
        match = re.fullmatch(r"(\d{4})(?:–(\d{2,4})|(\+))?", self.plan)
        if not match:
            return []
        start = int(match.group(1))
        if match.group(3):
            end = newest
        elif match.group(2):
            end = int(match.group(2)) if len(match.group(2)) == 4 else 2000 + int(match.group(2))
        else:
            end = start
        return list(range(start, end + 1))

    def matches(self, row: TsbRow) -> bool:
        if row.brand_code not in self.brands:
            return False
        name = fold_tr(row.type_name)
        if not all(re.search(p, name) for p in self.include):
            return False
        if any(re.search(p, name) for p in self.exclude):
            return False
        return self.extra is None or self.extra(row.brand_code, name)


VARIANTS: tuple[Variant, ...] = (
    Variant("corolla_hybrid", "Corolla 1.8 Hybrid (Sedan/HB/TS)", "Ö1", frozenset({144}),
            (r"^COROLLA\b", R_HYB, r"\b1\.8\b"), (r"\bCROSS\b", r"\bVERSO\b"), plan="2019–22"),
    Variant("chr_hybrid", "C-HR 1.8 Hybrid", "Ö1", frozenset({144}), (r"^C-?HR\b", R_HYB, r"\b1\.8\b"),
            note="2023+ satırları yeni kasa '1.8 (140)'", plan="2016–20"),
    Variant("auris_hybrid", "Auris 1.8 Hybrid (HB/TS)", "Ö1", frozenset({144}), (r"^AURIS\b", R_HYB)),
    Variant("prius_hybrid", "Prius 1.8 Hybrid", "Ö1", frozenset({144}), (r"^PRIUS\b", r"\b1\.8\b")),
    Variant("corolla_cross_hybrid", "Corolla Cross 1.8 Hybrid", "ek", frozenset({144}),
            (r"^COROLLA CROSS\b", R_HYB), note="planda adı yok; bilgi için"),
    Variant("corolla_16_mds_e210", "Corolla 1.6 Multidrive S (E210)", "Ö1", frozenset({144}),
            (r"^COROLLA\b", r"\b1\.6\b", R_MDS, R_E210_TRIMS), (r"\bHB\b", r"\bVERSO\b", r"\bCROSS\b"),
            plan="2019–20"),
    Variant("corolla_16_mds_e170", "Corolla 1.6 Multidrive S (E170, eski kasa)", "Ö2", frozenset({144}),
            (r"^COROLLA\b", r"\b1\.6\b", R_MDS), (R_E210_TRIMS, r"\bHB\b", r"\bVERSO\b", r"\bCROSS\b"),
            plan="2013–18"),
    Variant("megane4_13tce_edc", "Megane 4 1.3 TCe EDC", "Ö1", frozenset({122, 123}),
            (r"^MEGANE\b", r"\b1\.3 ?TCE\b", R_EDC), extra=is_megane4,
            note="Sedan 122 + HB 123", plan="2019+"),
    Variant("megane4_15dci_edc", "Megane 4 1.5 dCi EDC", "Ö1", frozenset({122, 123}),
            (r"^MEGANE\b", r"\b1\.5\b", R_EDC), (r"BLUE ?DCI",), extra=is_megane4,
            note="Sedan 122 + HB 123", plan="2016–19"),
    Variant("megane4_15bluedci_edc", "Megane 4 1.5 Blue dCi EDC", "Ö1", frozenset({122, 123}),
            (r"^MEGANE\b", r"BLUE ?DCI", R_EDC), extra=is_megane4,
            note="yalnız Sedan (122)", plan="2019–21"),
    Variant("clio5_13tce_edc", "Clio 5 1.3 TCe EDC", "Ö1", frozenset({122, 123}),
            (r"^CLIO\b", r"\b1\.3 ?TCE\b", R_EDC), plan="2020"),
    Variant("clio5_10tce_xtronic", "Clio 5 1.0 TCe X-Tronic", "Ö1", frozenset({122, 123}),
            (r"^CLIO\b", r"\b1\.0 ?TCE\b", R_XTRONIC), plan="2020–24"),
    Variant("egea_16_etorq_at", "Egea 1.6 E-torQ otomatik", "Ö1", frozenset({100}),
            (r"^EGEA\b", R_ETORQ, R_AT), note="tüm kasalar", plan="2015–19"),
    Variant("egea_16_mj120_dct", "Egea 1.6 Multijet 120 DCT", "Ö2", frozenset({100}),
            (r"^EGEA\b", r"\b1\.6\b", R_DCT, r"\b120\b"), note="tüm kasalar", plan="2016–20"),
    Variant("egea_16_mj130_dct", "Egea 1.6 Multijet 130 DCT", "Ö1", frozenset({100}),
            (r"^EGEA\b", r"\b1\.6\b", R_DCT), (r"\b120\b",),
            note="tüm kasalar, Cross dahil", plan="2022+"),
)  # fmt: skip


@dataclass
class VariantStats:
    variant: Variant
    rows: list[TsbRow]

    def values_in(self, year: int) -> list[int]:
        return [r.values[str(year)] for r in self.rows if str(year) in r.values]

    def years(self) -> set[int]:
        return set().union(*(r.years() for r in self.rows)) if self.rows else set()


def match_variants(rows: Sequence[TsbRow]) -> dict[str, VariantStats]:
    return {v.vid: VariantStats(v, [r for r in rows if v.matches(r)]) for v in VARIANTS}


def median_change_pct(
    cur: Sequence[TsbRow], prev: Mapping[str, TsbRow], years: Iterable[int]
) -> float | None:
    """Median % change over (type, model year) cells present in both snapshots."""
    wanted = {str(y) for y in years}
    ratios = [
        row.values[y] / prev[row.key].values[y] - 1.0
        for row in cur
        if row.key in prev
        for y in row.values
        if y in wanted and y in prev[row.key].values
    ]
    return statistics.median(ratios) * 100.0 if ratios else None


def changed_share(cur: Sequence[TsbRow], prev: Mapping[str, TsbRow]) -> tuple[int, int]:
    """(changed cells, comparable cells) between two snapshots."""
    changed = total = 0
    for row in cur:
        old = prev.get(row.key)
        if old is None:
            continue
        for year, value in row.values.items():
            if year in old.values:
                total += 1
                changed += value != old.values[year]
    return changed, total


# --------------------------------------------------------------------------- existence checks


@dataclass
class Check:
    claim: str
    observed: str
    verdict: str  # "✅ Doğru", "⚠️ Kısmen", "❌ Yanlış"


def _select(
    rows: Iterable[TsbRow],
    brands: Iterable[int],
    *include: str,
    exclude: Sequence[str] = (),
    year: int | None = None,
) -> list[TsbRow]:
    """Rows of ``brands`` whose folded type name matches all ``include`` and no ``exclude``."""
    wanted = set(brands)
    out = []
    for row in rows:
        name = fold_tr(row.type_name)
        if row.brand_code not in wanted or (year is not None and str(year) not in row.values):
            continue
        if all(re.search(p, name) for p in include) and not any(re.search(p, name) for p in exclude):
            out.append(row)
    return out


def _years(rows: Iterable[TsbRow]) -> set[int]:
    return {year for row in rows for year in row.years()}


def check_clio13(stats: VariantStats) -> Check:
    years = sorted(stats.years())
    parts = []
    for year in years:
        items = [r for r in stats.rows if str(year) in r.values]
        if len(items) == 1:
            parts.append(f"{year}: 1 tip ({items[0].type_name}, {fmt_k(items[0].values[str(year)])})")
        else:
            parts.append(f"{year}: {len(items)} tip")
    observed = "; ".join(parts) or "tip yok"
    if years == [2020]:
        verdict = "✅ Doğru"
    elif 2020 in years:
        verdict = f"⚠️ Kısmen: {', '.join(str(y) for y in years if y != 2020)} model yılı da var"
    else:
        verdict = "❌ Yanlış"
    return Check("Clio 5 1.3 TCe EDC yalnız 2020 model", observed, verdict)


def check_egea13_auto(rows: Sequence[TsbRow]) -> Check:
    egea13 = _select(rows, [100], r"^EGEA\b", r"\b1\.3\b", r"JET|\bMJ\b")
    auto = _select(egea13, [100], R_AUTO_ANY)
    observed = f"{len(egea13)} tip ({year_span(_years(egea13))}); otomatik/DCT etiketli: {len(auto)}"
    if auto:
        observed += " (" + ", ".join(r.type_name for r in auto[:3]) + ")"
    verdict = "✅ Doğru" if egea13 and not auto else ("❌ Yanlış" if auto else "⚠️ Veri yok")
    return Check("Egea 1.3 Multijet'in otomatiği yok", observed, verdict)


def check_egea_2021(rows: Sequence[TsbRow]) -> Check:
    in_2021 = _select(rows, [100], r"^EGEA\b", year=2021)
    auto_2021 = _select(in_2021, [100], R_AUTO_ANY)
    plain_16 = _select(in_2021, [100], r"\b1\.6\b", exclude=[R_AUTO_ANY])
    later_same = [r for r in plain_16 if any(int(y) >= 2022 for y in r.values)]
    dct_years = _years(_select(rows, [100], r"^EGEA\b", R_DCT))
    at_years = _years(_select(rows, [100], r"^EGEA\b", R_ETORQ))
    observed = (
        f"2021'de {len(in_2021)} tip, otomatik/DCT etiketli: {len(auto_2021)}. "
        f"Etiketsiz '1.6 M.JET 130 E6D': {len(plain_16)} tip ({len(later_same)} tanesi 2022+ da var; "
        f"o yıllarda ayrı DCT satırları da var → manuel). DCT: {year_span(dct_years)}; "
        f"E-torQ AT: {year_span(at_years)}"
    )
    verdict = "✅ Doğru" if in_2021 and not auto_2021 else ("❌ Yanlış" if auto_2021 else "⚠️ Veri yok")
    return Check("2021 model otomatik Egea yok", observed, verdict)


def check_corolla_e210(rows: Sequence[TsbRow]) -> Check:
    corolla16 = _select(rows, [144], r"^COROLLA\b", r"\b1\.6\b", exclude=[r"\bHB\b|\bVERSO\b|\bCROSS\b"])
    e210_years = _years(_select(corolla16, [144], R_E210_TRIMS))
    e170_years = _years(_select(corolla16, [144], exclude=[R_E210_TRIMS]))
    last = max(e210_years | e170_years, default=0)
    observed = (
        f"E210 paketleri (Vision/Dream/Flame/Passion) 1.6: {year_span(e210_years)}; "
        f"E170 paketleri: {year_span(e170_years)}; 1.6 Corolla son yıl: {last or '—'}"
    )
    ok = e210_years == {2019, 2020} and max(e170_years, default=0) < 2019 and last <= 2020
    return Check("Corolla E210 1.6 yalnız 2019–2020", observed, "✅ Doğru" if ok else "⚠️ Kısmen")


def check_clio_2019_edc(rows: Sequence[TsbRow]) -> Check:
    clio_2019 = _select(rows, [122, 123], r"^CLIO\b", R_EDC, year=2019)
    clio5 = _select(clio_2019, [122, 123], r"\b1\.3 ?TCE\b")
    clio4 = [r for r in clio_2019 if r not in clio5]
    observed = (
        f"2019 EDC'li Clio: Clio 4 (1.2 Turbo / 1.5 dCi) {len(clio4)} tip, Clio 5 1.3 TCe {len(clio5)} tip"
    )
    verdict = "⚠️ Tuzak: yıl tek başına ayırmaz, motor bakılmalı" if clio4 and clio5 else "✅ Çakışma yok"
    return Check("(ek) 2019 Clio EDC: Clio 4 (Asla) mı, Clio 5 (Ö1) mi?", observed, verdict)


def check_megane_2016(rows: Sequence[TsbRow]) -> Check:
    megane_2016 = _select(rows, [122, 123], r"^MEGANE\b", exclude=[r"E-TECH"], year=2016)
    m4 = [r for r in megane_2016 if is_megane4(r.brand_code, fold_tr(r.type_name))]
    m3 = [r for r in megane_2016 if r not in m4]
    observed = f"2016 değerli Megane: Megane 4 {len(m4)} tip, Megane 3 {len(m3)} tip"
    if m3:
        observed += " (" + ", ".join(r.type_name for r in m3[:2]) + ")"
    verdict = "⚠️ Tuzak: 2016'da ikisi de var" if m3 and m4 else "✅ Çakışma yok"
    return Check("(ek) 2016 Megane: 3 mü 4 mü?", observed, verdict)


def check_clio6(rows: Sequence[TsbRow]) -> Check:
    clio12 = _select(rows, [122, 123], r"^CLIO\b", r"\b1\.2 ?TCE\b", R_EDC)
    years = _years(clio12)
    observed = f"'1.2 TCE EDC' adlı Clio: {len(clio12)} tip, yıllar {year_span(years)}"
    verdict = "✅ Doğru" if years and min(years) >= 2025 else ("⚠️ Kısmen" if years else "⚠️ Veri yok")
    return Check("(ek) Clio 6 = 1.2 TCe EDC, 2025+ model", observed, verdict)


def run_checks(rows: Sequence[TsbRow], groups: Mapping[str, VariantStats]) -> list[Check]:
    return [
        check_clio13(groups["clio5_13tce_edc"]),
        check_egea13_auto(rows),
        check_egea_2021(rows),
        check_corolla_e210(rows),
        check_clio_2019_edc(rows),
        check_megane_2016(rows),
        check_clio6(rows),
    ]


# --------------------------------------------------------------------------- report


def md_table(
    headers: Sequence[str], rows: Iterable[Sequence[str]], right: Iterable[int] = ()
) -> list[str]:
    """Markdown table; columns listed in ``right`` are right-aligned."""
    right_set = set(right)
    align = ["---:" if i in right_set else "---" for i in range(len(headers))]
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(align) + "|"]
    lines += ["| " + " | ".join(cell.replace("|", "/") for cell in row) + " |" for row in rows]
    return lines


def corolla_package(name: str) -> tuple[str, str]:
    """('Sedan'|'HB'|'TS', package label) from a Corolla hybrid TSB type name."""
    text = fold_tr(name).replace("PASSIONX-PACK", "PASSION X-PACK")
    body = "HB" if re.search(r"\bHB\b", text) else ("TS" if "TOURING" in text else "Sedan")
    for pattern in (r"^COROLLA\b", r"\bHB\b", r"\bTOURING SPORTS\b", r"\bHYBRID\b", r"\b1\.8\b", r"E-CVT"):
        text = re.sub(pattern, " ", text)
    return body, " ".join(text.split()) or "(tek tip)"


def plan_window_lines(groups: Mapping[str, VariantStats], newest: int) -> list[str]:
    """One line per variant whose plan window has years without any TSB value."""
    gaps = []
    for stats in groups.values():
        missing = [y for y in stats.variant.plan_years(newest) if y not in stats.years()]
        if missing:
            gaps.append(
                f"- ❗ {stats.variant.label}: plan {stats.variant.plan}, "
                f"TSB'de değeri olmayan yıl: {year_span(missing)}"
            )
    if not gaps:
        return ["Plandaki yıl aralıklarının hepsi TSB'de var (her yılda en az bir tip)."]
    return ["Plandaki yıl aralığında TSB'de olmayan yıllar:", "", *gaps]


def _month_short(ym: str) -> str:
    return MONTHS_TR[int(ym[4:]) - 1]


def _header_section(cur: Snapshot, prev: Snapshot | None, cur_meta: Mapping[str, Any]) -> list[str]:
    src = f"- Liste: **{month_label(cur.ym)}**, dosya `{cur.path.name}`"
    if cur_meta.get("last_modified"):
        src += f" (TSB dosya tarihi: {fmt_http_date(cur_meta['last_modified'])})"
    lines = [f"# TSB kasko değerleri — öncelikli modeller ({month_label(cur.ym)})", "", src + "."]
    if prev:
        lines.append(f"- Karşılaştırma: {month_label(prev.ym)}, dosya `{prev.path.name}`.")
    return lines + [
        "- Değerler **bin TL** (1.377 = 1.377.000 TL). Kasko değeridir, ilan fiyatı değildir; "
        "km/hasar ayrımı yok.",
        "- Özet hücresi = o model yılındaki paket/kasa tiplerinin **medyanı**. Aralıklar \"Ayrıntı\"da.",
        "- İlanlar genelde kaskonun altında: Corolla Hybrid ~%15–30, Clio X-Tronic ~%0–10, "
        "Egea DCT ~%13–15 (spec §6.5, düşük güven).",
    ]


def _summary_section(
    cur: Snapshot, prev: Snapshot | None, groups: Mapping[str, VariantStats], prev_index: Mapping[str, TsbRow]
) -> list[str]:
    change_label = f"{_month_short(prev.ym)}→{_month_short(cur.ym)}" if prev else "Önceki ay"
    headers = ["Varyant", "Ö", "TSB yılları", *[str(y) for y in REPORT_YEARS], change_label]
    rows = []
    for stats in groups.values():
        cells = [fmt_k(statistics.median(v)) if (v := stats.values_in(y)) else "—" for y in REPORT_YEARS]
        change = median_change_pct(stats.rows, prev_index, REPORT_YEARS) if prev else None
        rows.append(
            [stats.variant.label, stats.variant.priority, year_span(stats.years()), *cells, fmt_pct(change)]
        )
    lines = ["## Özet (medyan, bin TL)", "", *md_table(headers, rows, right=range(3, len(headers)))]
    lines += [
        "",
        "Ö1/Ö2 = plandaki öncelik; ek = planda adı yok. \"TSB yılları\" = listede değeri olan model "
        "yılları (liste 2012–2026'yı kapsar).",
    ]
    if prev:
        changed, total = changed_share(cur.in_scope, prev_index)
        all_change = median_change_pct(cur.in_scope, prev_index, range(1990, 2101))
        lines.append(
            f"Kapsamdaki tüm markalarda {change_label}: medyan {fmt_pct(all_change)}; "
            f"değişen hücre {fmt_int(changed)} / {fmt_int(total)}."
        )
    return lines


def _checks_section(
    cur: Snapshot, prev: Snapshot | None, checks: Sequence[Check], prev_checks: Sequence[Check]
) -> list[str]:
    rows = []
    for index, check in enumerate(checks):
        verdict = check.verdict
        if prev and prev_checks and prev_checks[index].verdict.split(":")[0] != verdict.split(":")[0]:
            verdict += f" ({month_label(prev.ym)}: {prev_checks[index].verdict})"
        rows.append([check.claim, check.observed, verdict])
    lines = [f"## Plan notları — TSB ile kontrol ({month_label(cur.ym)})", ""]
    lines += md_table(["Not", "TSB'de görülen", "Sonuç"], rows)
    if prev and prev_checks:
        same = all(a.verdict == b.verdict for a, b in zip(checks, prev_checks, strict=True))
        lines += [
            "",
            f"{month_label(prev.ym)} listesi de aynı sonucu veriyor."
            if same
            else f"{month_label(prev.ym)} listesiyle fark var (parantez içinde).",
        ]
    return lines


def _corolla_packages(stats: VariantStats) -> list[str]:
    years = [y for y in REPORT_YEARS if stats.values_in(y)]
    order = {"Sedan": 0, "HB": 1, "TS": 2}
    packaged = sorted(
        ((corolla_package(r.type_name), r) for r in stats.rows),
        key=lambda item: (order[item[0][0]], min(item[1].years()), min(item[1].values.values())),
    )
    rows = [
        [body, pkg, *[fmt_k(r.values.get(str(y))) for y in years]]
        for (body, pkg), r in packaged
        if any(str(y) in r.values for y in years)
    ]
    table = md_table(["Kasa", "Paket", *[str(y) for y in years]], rows, right=range(2, 2 + len(years)))
    return ["Paketler (TSB tip adı, bin TL):", "", *table, ""]


def _details_section(groups: Mapping[str, VariantStats]) -> list[str]:
    lines = ["## Ayrıntı (bin TL)", ""]
    for vid, stats in groups.items():
        variant = stats.variant
        info = f"Plan: {variant.plan or '—'} · TSB yılları: {year_span(stats.years())}"
        info += f" · {len(stats.rows)} tip"
        if variant.note:
            info += f" · {variant.note}"
        lines += [f"### {variant.label} — {variant.priority}", info, ""]
        rows = [
            [str(y), str(len(v)), fmt_k(min(v)), fmt_k(statistics.median(v)), fmt_k(max(v))]
            for y in REPORT_YEARS
            if (v := stats.values_in(y))
        ]
        if rows:
            lines += md_table(["Yıl", "Tip", "En düşük", "Medyan", "En yüksek"], rows, right=range(1, 5))
        else:
            lines.append("2015–2024 arasında değer yok.")
        lines.append("")
        if vid == "corolla_hybrid" and stats.rows:
            lines += _corolla_packages(stats)
    return lines


TECH_NOTES = (
    "## Teknik notlar",
    "",
    "- Eşleşen tiplerin anahtarları (`marka-tip`) ve tüm yıl değerleri: `priority_types.json`.",
    "- TSB tip adlarında yazım farkları var: `MULDIDRIVE S`, `MULTIDRIVES`, `XTRONIC`/`X-TRONIC`, "
    "`M.JET130DCTGSR` (DCT bitişik), `1.6 .JET 120 DCT`, `HYB.PASSIONX-PACK`, `HATCBACK`. "
    "Eşleştirme kelime sınırına körü körüne güvenmemeli.",
    "- 2021 Egea `1.6 M.JET 130 E6D` satırlarında vites yazmıyor; bunlar manuel kabul edildi "
    "(yukarıdaki kontrol).",
    "- Megane 4 = 122 `MEGANE SEDAN` + 123 `MEGANE HB`. 122 altındaki `MEGANE HB ...` satırları "
    "(2012–2016) Megane 3'tür.",
    "- 2019 Clio 5 1.3 TCe EDC satırının adı `CLIO HB ICON 1.3 TCE EDC 130`: Clio 4 adlarıyla aynı "
    "`CLIO HB` önekini taşıyor; kasa ayrımı motordan (1.3 TCe) yapılmalı.",
    "",
)


def _types_json(cur: Snapshot, groups: Mapping[str, VariantStats], checks: Sequence[Check]) -> dict[str, Any]:
    return {
        "source": {
            "month": f"{cur.ym[:4]}-{cur.ym[4:]}",
            "file": cur.path.name,
            "sha256": sha256_file(cur.path),
            "generated_at": now_iso(),
        },
        "note": "values: model yılı -> TL (TSB kasko değeri); 0 (değer yok) hücreler yazılmadı.",
        "variants": [
            {
                "id": vid,
                "label": stats.variant.label,
                "priority": stats.variant.priority,
                "plan_years": stats.variant.plan or None,
                "brand_codes": sorted(stats.variant.brands),
                "tsb_years": sorted(stats.years()),
                "types": [r.to_record() for r in sorted(stats.rows, key=lambda r: r.key_tuple)],
            }
            for vid, stats in groups.items()
        ],
        "checks": [{"claim": c.claim, "observed": c.observed, "verdict": c.verdict} for c in checks],
    }


def render_report(
    cur: Snapshot, prev: Snapshot | None, fetched: Mapping[str, Mapping[str, Any]]
) -> tuple[str, dict[str, Any]]:
    """priority_values.md text and the priority_types.json payload for the newest snapshot."""
    groups = match_variants(cur.in_scope)
    prev_index = {r.key: r for r in prev.in_scope} if prev else {}
    checks = run_checks(cur.in_scope, groups)
    prev_checks = run_checks(prev.in_scope, match_variants(prev.in_scope)) if prev else []
    lines = _header_section(cur, prev, fetched.get(cur.path.name, {}))
    lines += ["", *_summary_section(cur, prev, groups, prev_index)]
    lines += ["", *_checks_section(cur, prev, checks, prev_checks)]
    lines += ["", *plan_window_lines(groups, max(cur.sheet.years))]
    lines += ["", *_details_section(groups), *TECH_NOTES]
    return "\n".join(lines), _types_json(cur, groups, checks)


# --------------------------------------------------------------------------- main


def _log(message: str) -> None:
    print(message, flush=True)


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="TSB kasko değer listesi anlık görüntüsü (Kelepir Radar)")
    add = parser.add_argument
    add("--offline", action="store_true", help="ağ yok; raw/ içindeki en yeni iki ayı kullan")
    add("--force", action="store_true", help="raw/ içinde olsa da yeniden indir")
    add("--file", action="append", type=Path, default=[], help="yerel xlsx (tekrarlanabilir)")
    add("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="çıktı klasörü")
    add("--no-report", action="store_true", help="priority_values.md yazma")
    add("--today", type=date.fromisoformat, default=None, help="ay seçimi için tarih (test)")
    return parser


def _load_manifest(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _known_files(manifest: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Per raw file name: metadata of earlier fetches (URL, Last-Modified, download time)."""
    files = manifest.get("files", [])
    return {Path(str(f.get("file", ""))).name: dict(f) for f in files if isinstance(f, dict)}


def _write_manifest(
    path: Path, snapshots: Sequence[Snapshot], fetched: Mapping[str, Mapping[str, Any]],
    fetch_info: Mapping[str, Any], old: Mapping[str, Any],
) -> None:  # fmt: skip
    manifest = {
        "generated_at": now_iso(),
        "tool": "scripts/market/tsb_snapshot.py",
        "source": {
            "month_list": MONTH_LIST_URL,
            "archive": ARCHIVE_URL + "?Year=<y>&MonthId=<GetMonthList Id>",
            "robots_txt": fetch_info.get("robots", old.get("source", {}).get("robots_txt")),
            "requests_this_run": fetch_info.get("requests", 0),
        },
        "jsonl_format": "{brand_code, type_code, key: 'brand_code-type_code', brand, type_name, "
        "values: {model_year: TL}}; 0 cells omitted; brands in scope only",
        "brand_codes": snapshots[0].brand_codes,
        "brand_notes": snapshots[0].brand_notes,
        "files": [snapshot_manifest_entry(s, fetched.get(s.path.name), path.parent) for s in snapshots],
    }
    write_text_atomic(path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdout()
    args = build_parser().parse_args(argv)
    out_dir: Path = args.out_dir
    raw_dir = out_dir / "raw"
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"
    old_manifest = _load_manifest(manifest_path)
    fetched = _known_files(old_manifest)
    fetch_info: dict[str, Any] = {}
    try:
        if args.file:
            paths = [p.resolve() for p in args.file]
        else:
            if not args.offline:
                today = args.today or today_tr()
                fetch_info = fetch_latest_two(raw_dir, today=today, force=args.force, log=_log)
                for entry in fetch_info["files"]:
                    known = fetched.setdefault(entry["file"], {})
                    known.update({k: v for k, v in entry.items() if v is not None})
            paths = select_raw_files(raw_dir) if raw_dir.exists() else []
        if not paths:
            raise TsbError("işlenecek xlsx yok (raw/ boş; --offline olmadan çalıştırın veya --file verin)")
        snapshots = sorted((build_snapshot(p, out_dir, _log) for p in paths), key=lambda s: s.ym)[::-1]
    except TsbError as exc:
        _log(f"HATA: {exc}")
        return 2

    _write_manifest(manifest_path, snapshots, fetched, fetch_info, old_manifest)
    _log(f"manifest: {manifest_path}")
    if not args.no_report:
        previous = snapshots[1] if len(snapshots) > 1 else None
        report, types_json = render_report(snapshots[0], previous, fetched)
        write_text_atomic(out_dir / "priority_values.md", report)
        types_text = json.dumps(types_json, ensure_ascii=False, indent=1) + "\n"
        write_text_atomic(out_dir / "priority_types.json", types_text)
        _log(f"rapor: {out_dir / 'priority_values.md'}")
        for check in types_json["checks"]:
            _log(f"  {check['verdict']}  {check['claim']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
