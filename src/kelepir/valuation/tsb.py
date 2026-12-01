"""TSB kasko value list import (spec 6.5). Owner: B (valuation).

Endpoints (docs/research/valuation_market.json + verify_valuation_market.json, re-checked
2026-11-29; always via ``kelepir.net.http``):

- ``GET {base}/InsuranceData/GetMonthList`` -> JSON array ``[{"MonthOrder": 1, "Name": "Ocak",
  "Id": 2}, ...]``. ``Id`` is NOT the calendar month (Ekim=1, Ocak=2 ... Eylül=10, Kasım=11,
  Aralık=12); ``MonthOrder``/``Name`` give the calendar month. The list has no year.
- ``GET {base}/InsuranceData/GetInsuranceDataArchiveFile?Year=&MonthId=`` -> JSON string
  ``"/content/InsuranceExcelFiles/202611R3.xlsx"`` or ``null`` (month not published yet).
- The XLSX: one sheet 'Smarka', A1 = month label ('Kasım 2026', merged A1:D1), row 2 headers
  ``Marka Kodu | Tip Kodu | Marka Adı | Tip Adı | 2026 ... 2012`` (15 model years), whole TL,
  0 = no value. Two encodings: newer files use inlineStr cells with codes as text, older files
  use sharedStrings with numeric codes and years. ~28.2k rows, ~80k non-zero values.

Revisions: TSB publishes 1-5 versions of a month (``R1``..``Rn``) and the archive endpoint may
re-export past months on demand with a new R number, so :func:`check_for_updates` asks for the
current month first and only falls back to the previous month while the current one is not
published. Every downloaded file is kept on disk (dated name) and recorded in ``tsb_file`` with
its sha256; ``tsb_value`` keeps the values of the newest revision of each month (older revisions
of the same month are pruned on import). Staleness: :func:`freshness` flags the newest list when
it is more than ``sources.tsb.stale_alert_days`` (45) days past the middle of its month.

Blocking work (sha256, openpyxl) runs via ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import math
import re
import sqlite3
import warnings
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import Field

from kelepir.config.settings import Settings
from kelepir.core.errors import KelepirError, NotReadyError
from kelepir.core.hashing import sha256_file
from kelepir.core.models import KModel
from kelepir.core.timeutil import now, to_db, to_tr
from kelepir.db.connection import Database
from kelepir.valuation._text import fold

SHEET_NAME = "Smarka"
HEADER_SCAN_ROWS = 10
MAX_XLSX_BYTES = 60 * 1024 * 1024

# Year smoothing (spec 6.5 'smooth noisy cells'): a model year is normally worth 0-15 % more
# than the previous one (valuation_market.json: median step 6.8 % for all types, 5.0 % for
# priority models); a cell more than 12 % away from what its neighbouring years imply is clipped.
MAX_YEAR_STEP = 0.15
SMOOTH_MAX_DEV = 0.12

# Brand codes named in the spec (Marka Kodu); locally built cars have their own codes.
BRAND_TOFAS_FIAT = 100  # Egea
BRAND_RENAULT_OYAK = 122  # Bursa: Clio, Megane Sedan
BRAND_RENAULT = 123  # imports: Megane HB (exclude E-Tech EV)
BRAND_TOYOTA = 144

ARCHIVE_PATH_RE = re.compile(r"^/?content/InsuranceExcelFiles/[A-Za-z0-9_.\-]+\.xlsx$")
REV_RE = re.compile(r"(20\d{2})(0[1-9]|1[0-2])R(\d{1,3})", re.IGNORECASE)

MONTHS_TR: dict[str, int] = {
    "ocak": 1,
    "subat": 2,
    "mart": 3,
    "nisan": 4,
    "mayis": 5,
    "haziran": 6,
    "temmuz": 7,
    "agustos": 8,
    "eylul": 9,
    "ekim": 10,
    "kasim": 11,
    "aralik": 12,
}
MONTH_LABELS_TR = (
    "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
)  # fmt: skip


class TsbError(KelepirError):
    """A TSB endpoint or file did not look as expected (message is Turkish)."""


class TsbMonth(KModel):
    """One entry of GetMonthList. ``year`` is supplied by the caller (the list has none)."""

    year: int
    month_id: int
    label: str
    calendar_month: int | None = Field(default=None, ge=1, le=12)


class TsbRow(KModel):
    """One 'Smarka' row; ``values`` maps model year -> TL (zero cells dropped)."""

    brand_code: int
    type_code: int
    brand_name: str
    type_name: str
    values: dict[int, int] = Field(default_factory=dict)


class TsbImportResult(KModel):
    rev: str
    month: str
    rows: int
    values: int
    sha256: str
    already_imported: bool = False


class TsbFreshness(KModel):
    """Newest imported list and whether it is stale (spec 6.5: alert if > 45 days old)."""

    rev: str | None = None
    month: str | None = None
    age_days: int | None = None
    stale: bool = True
    message: str = ""


# =========================================================================== small helpers


def month_from_name(name: str | None) -> int | None:
    """Turkish month name -> calendar month ('Kasım' -> 11)."""
    return MONTHS_TR.get(fold(name).strip())


def month_label_tr(month: str | None) -> str:
    """'2026-11' -> 'Kasım 2026' (unknown input is returned unchanged)."""
    if not month:
        return "?"
    m = re.fullmatch(r"(\d{4})-(\d{2})", month)
    if not m or not 1 <= int(m.group(2)) <= 12:
        return month
    return f"{MONTH_LABELS_TR[int(m.group(2)) - 1]} {m.group(1)}"


def parse_month_label(label: str | None) -> tuple[int, int] | None:
    """'Kasım 2026' -> (2026, 11); also '2026-11', '11/2026'. ``None`` if not recognised."""
    text = fold(label)
    if not text:
        return None
    names = "|".join(MONTHS_TR)
    m = re.search(rf"({names})\D{{0,3}}((?:19|20)\d{{2}})", text)
    if m:
        return int(m.group(2)), MONTHS_TR[m.group(1)]
    m = re.search(r"\b((?:19|20)\d{2})[-/.](0?[1-9]|1[0-2])\b", text)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"\b(0?[1-9]|1[0-2])[-/.]((?:19|20)\d{2})\b", text)
    if m:
        return int(m.group(2)), int(m.group(1))
    return None


def rev_from_name(name: str | None) -> str | None:
    """Revision from a file name or path: '.../202611R3.xlsx' -> '202611R3'."""
    if not name:
        return None
    m = REV_RE.search(name)
    if m is None:
        return None
    return f"{m.group(1)}{m.group(2)}R{int(m.group(3))}"


def month_of_rev(rev: str | None) -> tuple[int, int] | None:
    """'202611R3' (or a synthesized '202611U...') -> (2026, 11)."""
    if not rev:
        return None
    m = re.match(r"(20\d{2})(0[1-9]|1[0-2])", rev)
    return (int(m.group(1)), int(m.group(2))) if m else None


def rev_number(rev: str) -> int:
    """Revision number ('202611R3' -> 3); user-supplied revisions without one sort first (0)."""
    m = REV_RE.search(rev)
    return int(m.group(3)) if m else 0


def rev_sort_key(rev: str, month: str | None, downloaded_at: str | None) -> tuple[str, int, str]:
    """Order of revisions: month, then revision number, then download time."""
    return (month or "", rev_number(rev), downloaded_at or "")


def _key(brand_code: int, type_code: int) -> str:
    # Same format as tsb_match.tsb_key (tsb_match imports this module, not the other way).
    return f"{brand_code}-{type_code}"


def _url(base_url: str, path: str) -> str:
    return base_url.rstrip("/") + "/" + path.lstrip("/")


def _previous_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


# =========================================================================== network


async def fetch_month_list(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    year: int | None = None,
) -> list[TsbMonth]:
    """Call GetMonthList (network). ``year`` (default: current year) is attached to each entry."""
    resp = await client.get(_url(base_url, "/InsuranceData/GetMonthList"))
    resp.raise_for_status()
    data: Any = resp.json()
    items = data.get("Result") if isinstance(data, Mapping) else data
    if not isinstance(items, list):
        raise TsbError("TSB ay listesi beklenmeyen biçimde geldi")
    the_year = year if year is not None else now().year
    months: list[TsbMonth] = []
    for item in items:
        if not isinstance(item, Mapping) or not isinstance(item.get("Id"), int):
            continue
        name = str(item.get("Name") or "")
        order = item.get("MonthOrder")
        calendar = month_from_name(name)
        if calendar is None and isinstance(order, int) and 1 <= order <= 12:
            calendar = order
        months.append(TsbMonth(year=the_year, month_id=item["Id"], label=name, calendar_month=calendar))
    if not months:
        raise TsbError("TSB ay listesi boş geldi")
    return months


async def fetch_archive_path(client: httpx.AsyncClient, *, base_url: str, year: int, month_id: int) -> str:
    """Call GetInsuranceDataArchiveFile and return the XLSX path (network).

    Raises :class:`NotReadyError` when TSB has not published that month yet (``null``).
    """
    resp = await client.get(
        _url(base_url, "/InsuranceData/GetInsuranceDataArchiveFile"),
        params={"Year": year, "MonthId": month_id},
    )
    resp.raise_for_status()
    data: Any = resp.json() if resp.content.strip() else None
    if isinstance(data, Mapping):
        data = data.get("Result")
    if data is None or (isinstance(data, str) and not data.strip()):
        raise NotReadyError(f"TSB {year} yılı (ay kimliği {month_id}) listesi henüz yayımlanmadı")
    if not isinstance(data, str) or not ARCHIVE_PATH_RE.match(data.strip()):
        raise TsbError("TSB arşiv dosya yolu beklenmeyen biçimde geldi")
    return "/" + data.strip().lstrip("/")


async def download_xlsx(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    path: str,
    dest_dir: Path,
    day: date | None = None,
) -> Path:
    """Download the XLSX into ``dest_dir`` as ``<rev>_<YYYYMMDD>.xlsx`` and return the local path."""
    if not ARCHIVE_PATH_RE.match(path):
        raise TsbError("TSB dosya yolu geçersiz")
    resp = await client.get(_url(base_url, path))
    resp.raise_for_status()
    content = resp.content
    if len(content) > MAX_XLSX_BYTES:
        raise TsbError("TSB dosyası beklenenden büyük")
    if not content.startswith(b"PK"):
        raise TsbError("TSB dosyası bir XLSX (zip) değil")
    stamp = (day or now().date()).strftime("%Y%m%d")
    target = Path(dest_dir) / f"{Path(path).stem}_{stamp}.xlsx"
    await asyncio.to_thread(_write_atomic, target, content)
    return target


def _write_atomic(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    tmp.write_bytes(content)
    tmp.replace(target)


# =========================================================================== parsing


class _Header(KModel):
    brand_code: int
    type_code: int
    brand_name: int | None = None
    type_name: int | None = None
    years: list[tuple[int, int]] = Field(default_factory=list)  # (column index, model year)


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"\d+(?:\.0+)?", text):
            return int(float(text))
    return None


def _to_amount(value: Any) -> int | None:
    """Whole TL from a numeric cell or text ('1.234.567', '1234567', '1,234,567')."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    if isinstance(value, str):
        text = value.strip().replace(" ", "")
        if re.fullmatch(r"\d+", text):
            return int(text)
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", text):
            return int(re.sub(r"[.,]", "", text))
        if re.fullmatch(r"\d+[.,]\d{1,2}", text):
            return int(round(float(text.replace(",", "."))))
    return None


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _detect_header(row: Sequence[Any]) -> _Header | None:
    names: dict[str, int] = {}
    years: list[tuple[int, int]] = []
    for idx, value in enumerate(row):
        if value is None:
            continue
        label = " ".join(fold(_text(value)).split())
        if label in ("marka kodu", "tip kodu", "marka adi", "tip adi"):
            names.setdefault(label, idx)
            continue
        year = _to_int(value)
        if year is not None and 1990 <= year <= 2100:
            years.append((idx, year))
    if "marka kodu" not in names or "tip kodu" not in names or not years:
        return None
    return _Header(
        brand_code=names["marka kodu"],
        type_code=names["tip kodu"],
        brand_name=names.get("marka adi"),
        type_name=names.get("tip adi"),
        years=years,
    )


def _parse_data_row(row: Sequence[Any], header: _Header) -> TsbRow | None:
    def cell(idx: int | None) -> Any:
        return row[idx] if idx is not None and idx < len(row) else None

    brand_code = _to_int(cell(header.brand_code))
    type_code = _to_int(cell(header.type_code))
    if brand_code is None or type_code is None:
        return None
    values: dict[int, int] = {}
    for col, year in header.years:
        amount = _to_amount(cell(col))
        if amount is not None and amount > 0:
            values[year] = amount
    return TsbRow(
        brand_code=brand_code,
        type_code=type_code,
        brand_name=_text(cell(header.brand_name)),
        type_name=_text(cell(header.type_name)),
        values=values,
    )


def parse_rows(rows: Iterable[Sequence[Any]], *, source: str = "TSB") -> tuple[str, list[TsbRow]]:
    """Parse sheet rows (title rows, then the header row, then data) -> (title, rows).

    Pure helper behind :func:`parse_xlsx`; the header is searched in the first rows, so a
    missing title row or extra blank rows are tolerated.
    """
    title = ""
    header: _Header | None = None
    out: list[TsbRow] = []
    for idx, row in enumerate(rows):
        if header is None:
            if idx >= HEADER_SCAN_ROWS:
                break
            header = _detect_header(row)
            if header is None and not title:
                title = next((_text(v) for v in row if _text(v)), "")
            continue
        parsed = _parse_data_row(row, header)
        if parsed is not None:
            out.append(parsed)
    if header is None:
        raise TsbError(f"{source}: 'Marka Kodu' / 'Tip Kodu' başlık satırı bulunamadı")
    return title, out


def parse_xlsx(path: Path) -> tuple[str, list[TsbRow]]:
    """Parse sheet 'Smarka' -> (month label from A1, rows). Zero cells are dropped.

    Handles both encodings (inlineStr and sharedStrings) and text or numeric codes/years.
    Blocking: call through ``asyncio.to_thread`` from async code.
    """
    import openpyxl
    from openpyxl.utils.exceptions import InvalidFileException

    path = Path(path)
    with warnings.catch_warnings():
        # TSB files carry a minimal styles part ("Workbook contains no default style").
        warnings.simplefilter("ignore", category=UserWarning)
        try:
            workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except (zipfile.BadZipFile, InvalidFileException, KeyError, OSError, ValueError) as exc:
            raise TsbError(f"TSB dosyası okunamadı: {path.name}") from exc
        try:
            sheet = next(
                (workbook[name] for name in workbook.sheetnames if fold(name).strip() == fold(SHEET_NAME)),
                workbook.worksheets[0] if workbook.worksheets else None,
            )
            if sheet is None:
                raise TsbError(f"TSB dosyasında sayfa yok: {path.name}")
            return parse_rows(sheet.iter_rows(values_only=True), source=path.name)
        finally:
            workbook.close()


def _expected_log(series: Mapping[int, int], year: int) -> float | None:
    """Log K implied by the neighbouring model years, or ``None`` when it cannot be told."""
    previous, following = series.get(year - 1), series.get(year + 1)
    if previous and following:  # both sides: geometric mean (the year step cancels out)
        return (math.log(previous) + math.log(following)) / 2.0
    after2, before2 = series.get(year + 2), series.get(year - 2)
    if following and after2:  # one side: extrapolate the neighbours' own step if plausible
        step = math.log(after2 / following)
        return math.log(following) - step if 0.0 <= step <= MAX_YEAR_STEP else None
    if previous and before2:
        step = math.log(previous / before2)
        return math.log(previous) + step if 0.0 <= step <= MAX_YEAR_STEP else None
    return None  # a single neighbour cannot tell which of the two cells is noisy


def smooth_k(series: Mapping[int, int], year: int, *, max_dev: float = SMOOTH_MAX_DEV) -> tuple[int | None, bool]:
    """K of ``year`` checked against the type's neighbouring model years -> (K, smoothed?).

    A cell further than ``max_dev`` (log) from what its neighbours imply is clipped to the band
    edge, e.g. Corolla HB 1.8 Hybrid Dream 2020 1.375.785 next to 2021 1.861.045 and 2022
    2.035.000 (verify_valuation_market.json: TSB cells are noisy; smooth across years). Trim-level
    smoothing is not done yet.
    """
    value = series.get(year)
    if not value or value <= 0:
        return None, False
    expected = _expected_log(series, year)
    if expected is None:
        return value, False
    deviation = math.log(value) - expected
    if abs(deviation) <= max_dev:
        return value, False
    return int(round(math.exp(expected + math.copysign(max_dev, deviation)))), True


def availability_from_rows(rows: Iterable[TsbRow]) -> dict[str, set[int]]:
    """``{tsb_key: {model years with a value}}`` (spec 5.6 variant x model-year availability)."""
    out: dict[str, set[int]] = {}
    for row in rows:
        if row.values:
            out.setdefault(_key(row.brand_code, row.type_code), set()).update(row.values)
    return out


# =========================================================================== database


async def import_xlsx(
    db: Database,
    path: Path,
    *,
    rev: str | None = None,
    downloaded_at: datetime | None = None,
) -> TsbImportResult:
    """Import a TSB file into tsb_file/tsb_value (idempotent by rev + sha256).

    ``rev`` defaults to the revision in the file name ('202611R3'); a user-supplied file
    without one gets ``<YYYYMM>U<sha8>``. The month comes from A1 ('Kasım 2026'), else from the
    revision. Values of older revisions of the same month are pruned in the same transaction.
    """
    path = Path(path)
    sha = await asyncio.to_thread(sha256_file, path)
    label, rows = await asyncio.to_thread(parse_xlsx, path)
    year_month = parse_month_label(label) or month_of_rev(rev) or month_of_rev(rev_from_name(path.name))
    if year_month is None:
        raise TsbError(f"{path.name}: listenin ayı belirlenemedi")
    month = f"{year_month[0]:04d}-{year_month[1]:02d}"
    the_rev = rev or rev_from_name(path.name) or f"{year_month[0]:04d}{year_month[1]:02d}U{sha[:8]}"
    value_rows = [
        (r.brand_code, r.type_code, year, amount, r.brand_name, r.type_name, the_rev)
        for r in rows
        for year, amount in r.values.items()
    ]
    if not value_rows:
        raise TsbError(f"{path.name}: listede hiç değer yok")
    stamp = to_db(downloaded_at or now())

    def _tx(conn: sqlite3.Connection) -> tuple[bool, int]:
        existing = conn.execute("SELECT sha256 FROM tsb_file WHERE rev = ?", (the_rev,)).fetchone()
        if existing is not None and existing["sha256"] == sha:
            count = conn.execute("SELECT COUNT(*) FROM tsb_value WHERE file_rev = ?", (the_rev,)).fetchone()[0]
            return True, int(count)
        conn.execute(
            "INSERT INTO tsb_file (rev, month, downloaded_at, sha256) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(rev) DO UPDATE SET month = excluded.month, downloaded_at = excluded.downloaded_at, "
            "sha256 = excluded.sha256",
            (the_rev, month, stamp, sha),
        )
        conn.execute("DELETE FROM tsb_value WHERE file_rev = ?", (the_rev,))
        conn.executemany(
            "INSERT INTO tsb_value (brand_code, type_code, model_year, amount, brand_name, type_name, file_rev) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(brand_code, type_code, model_year, file_rev) DO UPDATE SET "
            "amount = excluded.amount, brand_name = excluded.brand_name, type_name = excluded.type_name",
            value_rows,
        )
        _prune_older_same_month(conn, the_rev, month, stamp)
        count = conn.execute("SELECT COUNT(*) FROM tsb_value WHERE file_rev = ?", (the_rev,)).fetchone()[0]
        return False, int(count)

    already, count = await db.write(_tx)
    return TsbImportResult(
        rev=the_rev, month=month, rows=len(rows), values=count, sha256=sha, already_imported=already
    )


def _prune_older_same_month(conn: sqlite3.Connection, rev: str, month: str, stamp: str) -> None:
    mine = rev_sort_key(rev, month, stamp)
    others = conn.execute("SELECT rev, downloaded_at FROM tsb_file WHERE month = ? AND rev != ?", (month, rev))
    for other in others.fetchall():
        if rev_sort_key(other["rev"], month, other["downloaded_at"]) < mine:
            conn.execute("DELETE FROM tsb_value WHERE file_rev = ?", (other["rev"],))


async def _file_rows(db: Database) -> list[dict[str, Any]]:
    return await db.fetchall("SELECT rev, month, downloaded_at, sha256 FROM tsb_file")


async def latest_rev(db: Database) -> str | None:
    """Newest imported revision (e.g. '202611R3'): latest month, then highest R number.

    Only the newest revision of a month keeps values (older ones are pruned on import) and
    empty files are refused, so the newest file row always has values.
    """
    rows = await _file_rows(db)
    if not rows:
        return None
    best = max(rows, key=lambda r: rev_sort_key(r["rev"], r["month"], r["downloaded_at"]))
    return str(best["rev"])


async def get_k(
    db: Database,
    brand_code: int,
    type_code: int,
    model_year: int,
    *,
    rev: str | None = None,
) -> int | None:
    """Kasko value K (TL) of a type and model year from the newest (or given) file revision.

    Without ``rev`` the newest revision that has a value for this type/year is used (e.g. the
    oldest model year drops out of the list at the January rollover).
    """
    if rev is not None:
        value = await db.fetchval(
            "SELECT amount FROM tsb_value WHERE brand_code = ? AND type_code = ? AND model_year = ? "
            "AND file_rev = ?",
            (brand_code, type_code, model_year, rev),
        )
        return int(value) if value is not None else None
    rows = await db.fetchall(
        "SELECT v.amount, v.file_rev, f.month, f.downloaded_at FROM tsb_value v "
        "JOIN tsb_file f ON f.rev = v.file_rev "
        "WHERE v.brand_code = ? AND v.type_code = ? AND v.model_year = ?",
        (brand_code, type_code, model_year),
    )
    if not rows:
        return None
    best = max(rows, key=lambda r: rev_sort_key(r["file_rev"], r["month"], r["downloaded_at"]))
    return int(best["amount"])


async def k_series(db: Database, brand_code: int, type_code: int, *, rev: str | None = None) -> dict[int, int]:
    """All model-year values of one type in the newest (or given) revision."""
    the_rev = rev or await latest_rev(db)
    if the_rev is None:
        return {}
    rows = await db.fetchall(
        "SELECT model_year, amount FROM tsb_value WHERE brand_code = ? AND type_code = ? AND file_rev = ?",
        (brand_code, type_code, the_rev),
    )
    return {int(r["model_year"]): int(r["amount"]) for r in rows}


async def get_k_smoothed(db: Database, brand_code: int, type_code: int, model_year: int) -> tuple[int | None, bool]:
    """:func:`get_k` passed through :func:`smooth_k` -> (K, smoothed?)."""
    raw = await get_k(db, brand_code, type_code, model_year)
    if raw is None:
        return None, False
    series = await k_series(db, brand_code, type_code)
    series[model_year] = raw
    return smooth_k(series, model_year)


async def get_k_by_key(
    db: Database,
    tsb_key: str | None,
    model_year: int | None,
    *,
    smooth: bool = False,
) -> int | None:
    """:func:`get_k` for a ``'brand-type'`` key (``listing.tsb_key``); ``None`` if unparseable."""
    if not tsb_key or model_year is None:
        return None
    m = re.fullmatch(r"\s*(\d+)-(\d+)\s*", tsb_key)
    if m is None:
        return None
    brand_code, type_code = int(m.group(1)), int(m.group(2))
    if smooth:
        return (await get_k_smoothed(db, brand_code, type_code, model_year))[0]
    return await get_k(db, brand_code, type_code, model_year)


async def k_history(db: Database, brand_code: int, type_code: int, model_year: int) -> dict[int, int]:
    """K of one type/model year per list year ``{2025: K, 2026: K}`` from the newest file of each
    year in the DB (input for the tramer ratio with the claim year, spec 6.3)."""
    rows = await db.fetchall(
        "SELECT v.amount, v.file_rev, f.month, f.downloaded_at FROM tsb_value v "
        "JOIN tsb_file f ON f.rev = v.file_rev "
        "WHERE v.brand_code = ? AND v.type_code = ? AND v.model_year = ?",
        (brand_code, type_code, model_year),
    )
    best: dict[int, tuple[tuple[str, int, str], int]] = {}
    for r in rows:
        year = int(str(r["month"])[:4])
        key = rev_sort_key(r["file_rev"], r["month"], r["downloaded_at"])
        if year not in best or key > best[year][0]:
            best[year] = (key, int(r["amount"]))
    return {year: amount for year, (_, amount) in sorted(best.items())}


async def availability(
    db: Database,
    *,
    brand_codes: Sequence[int] | None = None,
    rev: str | None = None,
) -> dict[str, set[int]]:
    """``{tsb_key: {model years with a value}}`` from the newest (or given) revision.

    Spec 5.6: 'a type code with a value in that year existed' -> input for
    ``normalize.generation.match_model(tsb_years=...)``.
    """
    the_rev = rev or await latest_rev(db)
    if the_rev is None:
        return {}
    sql = "SELECT brand_code, type_code, model_year FROM tsb_value WHERE file_rev = ?"
    params: list[Any] = [the_rev]
    if brand_codes:
        sql += f" AND brand_code IN ({', '.join('?' for _ in brand_codes)})"
        params.extend(int(b) for b in brand_codes)
    out: dict[str, set[int]] = {}
    for r in await db.fetchall(sql, params):
        out.setdefault(_key(r["brand_code"], r["type_code"]), set()).add(int(r["model_year"]))
    return out


async def brand_codes_for_make(db: Database, make: str | None, *, rev: str | None = None) -> list[int]:
    """TSB brand codes whose 'Marka Adı' contains the make as a word.

    'Renault' -> [122 RENAULT (OYAK), 123 RENAULT]; 'Fiat' -> FIAT and TOFAS-FIAT (100);
    'Toyota' -> [144]. Uses the newest (or given) revision.
    """
    wanted = fold(make).replace("-", " ").split()
    if not wanted:
        return []
    the_rev = rev or await latest_rev(db)
    if the_rev is None:
        return []
    rows = await db.fetchall(
        "SELECT DISTINCT brand_code, brand_name FROM tsb_value WHERE file_rev = ?", (the_rev,)
    )
    out: list[int] = []
    for r in rows:
        name_tokens = re.findall(r"[a-z0-9]+", fold(r["brand_name"]))
        if all(w in name_tokens for w in wanted):
            out.append(int(r["brand_code"]))
    return sorted(set(out))


async def freshness(db: Database, *, settings: Settings, at: datetime | None = None) -> TsbFreshness:
    """Age of the newest list, counted from the 15th of its month (TSB publishes mid-month).

    Stale when older than ``settings.sources.tsb.stale_alert_days`` (spec: 45 days).
    """
    rev = await latest_rev(db)
    if rev is None:
        return TsbFreshness(stale=True, message="TSB kasko listesi henüz içe aktarılmadı")
    month = await db.fetchval("SELECT month FROM tsb_file WHERE rev = ?", (rev,))
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(month or ""))
    if m is None:
        return TsbFreshness(rev=rev, month=month, stale=True, message=f"TSB listesinin ayı okunamadı ({rev})")
    reference = date(int(m.group(1)), int(m.group(2)), 15)
    today = to_tr(at or now()).date()
    age = (today - reference).days
    stale = age > settings.sources.tsb.stale_alert_days
    message = f"TSB kasko listesi: {month_label_tr(month)} ({rev})"
    if stale:
        message += f" — {age} gündür yeni liste yok, kontrol edin"
    return TsbFreshness(rev=rev, month=month, age_days=age, stale=stale, message=message)


async def check_for_updates(
    db: Database,
    client: httpx.AsyncClient,
    *,
    settings: Settings,
    dest_dir: Path,
    at: datetime | None = None,
) -> list[TsbImportResult]:
    """Weekly poll (spec 6.5): import the current month's newest file if it is new to us.

    The previous month is asked for only while the current month is not published yet,
    because asking the archive endpoint for past months can trigger TSB re-exports.
    """
    base = settings.sources.tsb.base_url
    today = to_tr(at or now())
    months = await fetch_month_list(client, base_url=base, year=today.year)
    month_ids = {m.calendar_month: m.month_id for m in months if m.calendar_month}
    known = {r["rev"] for r in await _file_rows(db)}
    results: list[TsbImportResult] = []
    for year, month in ((today.year, today.month), _previous_month(today.year, today.month)):
        month_id = month_ids.get(month)
        if month_id is None:
            continue
        try:
            path = await fetch_archive_path(client, base_url=base, year=year, month_id=month_id)
        except NotReadyError:
            continue
        rev = rev_from_name(path)
        if rev is None or rev not in known:
            local = await download_xlsx(client, base_url=base, path=path, dest_dir=dest_dir, day=today.date())
            results.append(await import_xlsx(db, local, rev=rev))
        break
    return results


async def update_from_tsb(
    db: Database,
    *,
    settings: Settings,
    dest_dir: Path,
    client: httpx.AsyncClient | None = None,
    at: datetime | None = None,
) -> list[TsbImportResult]:
    """:func:`check_for_updates` with a guarded client from ``kelepir.net.http`` when none is given
    (used by ``python -m kelepir tsb-import`` and the weekly scheduler job)."""
    if client is not None:
        return await check_for_updates(db, client, settings=settings, dest_dir=dest_dir, at=at)
    from kelepir.net.http import make_async_client

    async with make_async_client(settings) as own:
        return await check_for_updates(db, own, settings=settings, dest_dir=dest_dir, at=at)
