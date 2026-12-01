"""Field helpers shared by the corporate adapters added on 2026-11-29. Owner: F (inputs).

Used by Ford 2.El, Otoshops, Intercity and Nissan NIC (docs/research/more_sources.json,
``integrator_notes``):

- :func:`parse_tl` reads '1.165.000,00', '1.480.000', '₺ 970.000', '1080000' and '51343TL';
- :func:`gearbox_label`: Intercity writes 'Düz' for manual and Ford 2.El labels EDC cars
  'Yarı Otomatik'; the gearbox *class* still comes from the version text (``normalize.gearbox``);
- :func:`fuel_label`: 'Benzin& LPG' (2plan), 'Benzin + LPG' (Nissan) and the slug 'benzin_lpg'
  (Ford 2.El) become 'Benzin & LPG', which ``normalize.lpg`` reads as LPG (F4 reject);
- KVKK: :func:`scrub_phones`, :func:`drop_phone_lines`, :func:`cut_contact_block` (Intercity staff
  names/phones after 'SATIŞ DEPARTMANI'), :func:`mask_vin` (only the last 3 characters are kept);
- :func:`dedupe_key`: the normalised plate where the source shows one, else make/model/year/km/price;
- :func:`parse_kz_items` / :func:`tramer_from_items`: 'KZn: dd.mm.yyyy <amount> TL' claim lines
  (Otoshops, Intercity); 'BEDELSİZ' is a claim closed without payment (0 TL);
- :func:`merge_damage`: per-part paint statuses (worst wins) plus minor damages (çizik, ezik,
  hasarlı ...) as notes -- minor damage is not paint/replacement work and never means 'original'.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from html import unescape

from kelepir.core.enums import FactSource, Part, PartStatus
from kelepir.core.models import DamagePart, KModel, TramerInfo, TramerRecord
from kelepir.normalize.listing import plate_norm
from kelepir.sources.parts import is_micro_damage, part_from_label, status_from_label
from kelepir.sources.textutil import clean, compact_key, fold, tr_lower, tr_title

# --------------------------------------------------------------------------- text / numbers

_TAG_RE = re.compile(r"<[^>]+>")
_TURKISH_LETTERS = frozenset("İıŞşĞğÇçÖöÜü")


def display_title(text: str | None) -> str | None:
    """Title case for upper-case site values: 'FIAT' -> 'Fiat', 'GRI (KURSUN)' -> 'Gri (kursun)',
    'İZMİR' -> 'İzmir'. ASCII words use plain casing (Turkish casing would give 'Fıat')."""
    value = clean(text)
    if value is None:
        return None
    words = []
    for word in value.split(" "):
        if any(ch in _TURKISH_LETTERS for ch in word):
            words.append(tr_title(word))
        else:
            words.append(word[:1].upper() + word[1:].lower())
    return " ".join(words)
_TL_NUMBER = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?(?![\d.])")


def html_text(fragment: str | None) -> str | None:
    """Visible text of an HTML fragment (tags dropped, entities decoded, whitespace collapsed)."""
    if fragment is None:
        return None
    return clean(unescape(_TAG_RE.sub(" ", fragment)))


def parse_tl(value: object) -> int | None:
    """Turkish-formatted amount -> int ('1.165.000,00' -> 1165000, '0,00' -> 0, 'yok' -> None).

    Also used for km ('111.564 Km') and engine data ('1.461 (cc)'); decimals after a comma are
    dropped.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    match = _TL_NUMBER.search(str(value).replace("\xa0", " "))
    if not match:
        return None
    return int(match.group(1).replace(".", ""))


# --------------------------------------------------------------------------- gearbox / fuel

_MANUAL_LABELS = frozenset({"duz", "duz vites", "duz sanziman", "manuel", "manual", "manuel vites"})
_SEMI_LABELS = frozenset({"yari otomatik", "yari-otomatik", "yariotomatik", "yarim otomatik"})
_AUTO_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(EDC\d?|7?DCT|DDCT|DSG|E-?CVT|CVT|X-?TRONIC|MULTI\s?DRIVE(?:\s?S)?|MDS|EAT\d|AT\d|\dAT|"
    r"S[\s-]?TRONIC|TIPTRONIC|POWERSHIFT|IVT|TCT|E:HEV)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_UPPER_AT = re.compile(r"(?<![A-Za-z0-9])AT(?![A-Za-z0-9])")


def automatic_token(*texts: str | None) -> str | None:
    """First real-automatic gearbox token (EDC, DCT, DSG, CVT, X-Tronic, e-CVT, ...) in the texts."""
    for text in texts:
        if not text:
            continue
        match = _AUTO_TOKEN.search(text) or _UPPER_AT.search(text)
        if match:
            return match.group(0)
    return None


def gearbox_label(label: str | None, *version_texts: str | None) -> str | None:
    """Site gearbox label normalised for ``normalize.gearbox``.

    'Düz' / 'Düz Vites' -> 'Manuel' (keywords.yaml knows 'manuel' and 'düz vites', not a bare
    'Düz'); 'Yarı Otomatik' with a real-automatic token in the version text (Ford 2.El calls EDC
    cars so) -> 'Otomatik'; anything else is returned unchanged.
    """
    text = clean(label)
    folded = fold(text) if text else ""
    if folded in _MANUAL_LABELS:
        return "Manuel"
    if folded in _SEMI_LABELS and automatic_token(*version_texts):
        return "Otomatik"
    return text


_SLUG_FUELS: dict[str, str] = {
    "benzin": "Benzin", "dizel": "Dizel", "elektrik": "Elektrik", "hibrit": "Hibrit", "hybrit": "Hibrit",
    "benzin_hibrit": "Hibrit (Benzin)", "dizel_hibrit": "Hibrit (Dizel)", "lpg": "Benzin & LPG",
    "benzin_lpg": "Benzin & LPG",
}
LPG_FUEL = "Benzin & LPG"


def has_lpg(text: str | None) -> bool:
    """True when 'lpg' is a word of the text ('Benzin& LPG', 'Benzin + LPG', 'benzin_lpg')."""
    return bool(text) and "lpg" in re.split(r"[^a-z]+", fold(text or ""))


def fuel_label(value: str | None, *slug_values: str | None) -> str | None:
    """Fuel text with every LPG spelling mapped to 'Benzin & LPG' (``normalize.lpg`` fuel value)."""
    if any(has_lpg(v) for v in (value, *slug_values)):
        return LPG_FUEL
    text = clean(value)
    if text:
        return text
    for slug in slug_values:
        mapped = _SLUG_FUELS.get(fold(slug or "").strip())
        if mapped:
            return mapped
    return None


# --------------------------------------------------------------------------- KVKK

# Not inside a longer number ('1.080.000,00'), but a trailing comma/period is fine ('... 0530 000 00 01,').
_PHONE_RE = re.compile(r"(?<!\d)(?<!\d[.,])(?:\+?90[\s.-]?)?\(?0?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}"
                       r"(?!\d)(?![.,]\d)")
# Start of a staff contact block: 'SATIŞ DEPARTMANI İLETİŞİM' (every Intercity row on 2026-11-29) and
# the other spellings such a block may take ('SATIŞ DANIŞMANI', 'SATIŞ TEMSİLCİSİ', 'SATIŞ EKİBİ').
# 'ARAÇ SATIŞINDA' (credit-card line) does not match.
_CONTACT_RE = re.compile(r"SAT[Iİıi][ŞSşs]\s*(?:DEPARTMAN|DAN[Iİıi][ŞSşs]MAN|TEMS[Iİıi]LC|SORUMLU|EK[Iİıi]B)",
                         re.IGNORECASE)


def scrub_phones(text: str | None) -> str | None:
    """Remove Turkish phone numbers ('0530 000 00 01', '05300000002', '(530) 000 00 03')."""
    if text is None:
        return None
    return _PHONE_RE.sub("", text)


def drop_phone_lines(text: str | None) -> str | None:
    """Drop every line holding a phone number, the whole line: a staff line ('AD SOYAD : 0555 000 11
    22') would otherwise keep the person's name once the number is gone (KVKK)."""
    if text is None:
        return None
    return "\n".join(line for line in text.splitlines() if not _PHONE_RE.search(line))


def cut_contact_block(text: str | None) -> str | None:
    """Drop everything from 'SATIŞ DEPARTMANI' on (Intercity staff names and mobile numbers)."""
    if text is None:
        return None
    match = _CONTACT_RE.search(text)
    return text[: match.start()] if match else text


def mask_vin(value: str | None) -> str | None:
    """VIN reduced to its last 3 characters ('NM4TST0000U000460' -> '**************460').

    A VIN whose last characters are already hidden by the site ('VF1R*************') carries no
    usable tail and is dropped.
    """
    text = re.sub(r"\s+", "", clean(value) or "")
    if len(text) < 4:
        return None
    tail = text[-3:]
    if not tail.isalnum():
        return None
    return "*" * (len(text) - 3) + tail.upper()


def plate_key(value: str | None) -> str | None:
    """Normalised Turkish plate ('27 TST 025' -> '27TST025'); the only plate form stored."""
    return plate_norm(value)


def dedupe_key(*, plate: str | None = None, make: str | None = None, model: str | None = None,
               year: object = None, km: object = None, price: object = None) -> str | None:
    """Cross-source de-duplication key: 'plaka:<plate>' or 'arac:<make>|<model>|<year>|<km>|<price>'."""
    norm = plate_key(plate)
    if norm:
        return f"plaka:{norm}"
    make_key, model_key = compact_key(make or ""), compact_key(model or "")
    if not make_key or year in (None, ""):
        return None
    return "arac:" + "|".join((make_key, model_key, str(year), str(km or ""), str(price or "")))


# --------------------------------------------------------------------------- tramer (KZ lines)

_KZ_RE = re.compile(
    r"(?:\bKZ\s*(?P<n>\d{1,2})\s*[:.)-]?\s*)?"
    r"(?<!\d)(?P<d>[0-3]?\d)[./-](?P<m>[01]?\d)[./-](?P<y>(?:19|20)\d\d)(?!\d)"
    r"(?P<rest>.*?)(?=\bKZ\s*\d{1,2}\s*[:.)-]|$)",
    re.IGNORECASE | re.MULTILINE,
)
_KZ_AMOUNT = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{1,2})?\s*(?:TL|₺)", re.IGNORECASE)
_CLAIM_WORDS = ("carp", "hasar", "erp", "bedelsiz", "kaza", "tl")


class KzItem(KModel):
    """One claim line of a tramer list ('KZ2: 06.06.2024 7.080 TL')."""

    index: int | None = None
    day: int
    month: int
    year: int
    amount_tl: int | None = None
    free: bool = False  # 'BEDELSİZ'
    kind: str | None = None  # 'Carpma', 'ERP-Carpma', ...

    @property
    def label(self) -> str:
        return f"KZ{self.index}" if self.index else "Kayıt"

    @property
    def date_tr(self) -> str:
        return f"{self.day:02d}.{self.month:02d}.{self.year}"

    def summary(self) -> str:
        what = "bedelsiz" if self.free else (self.kind or "kayıt")
        amount = f" {self.amount_tl:,} TL".replace(",", ".") if self.amount_tl else ""
        return f"{self.label} {self.date_tr} {what}{amount}".strip()


def parse_kz_items(text: str | None) -> list[KzItem]:
    """Claim lines of a tramer text; lines without 'KZn' count only with an amount/claim word."""
    if not text:
        return []
    items: list[KzItem] = []
    for match in _KZ_RE.finditer(text):
        day, month, year = int(match.group("d")), int(match.group("m")), int(match.group("y"))
        if not (1 <= day <= 31 and 1 <= month <= 12):
            continue
        rest = match.group("rest") or ""
        folded_rest = fold(rest)
        if match.group("n") is None and not any(word in folded_rest for word in _CLAIM_WORDS):
            continue  # a bare date (e.g. the query date) is not a claim
        free = "bedelsiz" in folded_rest
        amount_match = _KZ_AMOUNT.search(rest)
        amount = 0 if free else (parse_tl(amount_match.group(0)) if amount_match else None)
        kind_text = _KZ_AMOUNT.sub(" ", rest)
        kind_text = re.sub(r"bedels[iİı]z", " ", kind_text, flags=re.IGNORECASE)
        kind = clean(kind_text.strip(" :;,.-\t"))
        items.append(KzItem(index=int(match.group("n")) if match.group("n") else None, day=day, month=month,
                            year=year, amount_tl=amount, free=free, kind=kind))
    return items


def tramer_from_items(items: Sequence[KzItem], *, total_tl: int | None = None,
                      declared_none: bool = False) -> tuple[TramerInfo | None, list[str]]:
    """TramerInfo + notes from claim lines.

    A stated total (Intercity 'HASAR KAYDI 4.400 TL') is authoritative; claim lines are kept as
    records when they add up to it. Without a total, one claim without an amount makes the total
    unknown (None, never zero). 'BEDELSİZ' claims are 0 TL records.
    """
    notes = [f"{item.summary()}: tutar yazılmamış" for item in items if item.amount_tl is None]
    records = [TramerRecord(amount_tl=item.amount_tl, year=item.year, month=item.month,
                            note=("bedelsiz" if item.free else item.kind))
               for item in items if item.amount_tl is not None]
    if total_tl is not None:
        if records and sum(r.amount_tl for r in records) != total_tl:
            notes.append("Kayıt satırlarının toplamı belirtilen toplamla tutmuyor; belirtilen toplam esas alındı")
            records = []
        return TramerInfo(records=records, total_tl=total_tl), notes
    if declared_none and not items:
        return TramerInfo(declared_none=True), notes
    if any(item.amount_tl is None for item in items) or not records:
        return None, notes
    return TramerInfo(records=records, total_tl=sum(r.amount_tl for r in records)), notes


# --------------------------------------------------------------------------- damage

_EXTRA_STATUS: dict[str, PartStatus] = {
    "orjinal": PartStatus.ORIGINAL, "iyi": PartStatus.ORIGINAL, "temiz": PartStatus.ORIGINAL,
    "yarimboyali": PartStatus.LOCAL_PAINTED, "yarimboya": PartStatus.LOCAL_PAINTED,
    "lokalboya": PartStatus.LOCAL_PAINTED, "lokal": PartStatus.LOCAL_PAINTED, "local": PartStatus.LOCAL_PAINTED,
    "boya": PartStatus.PAINTED, "degisen": PartStatus.REPLACED,
}
_MINOR_KEYS = frozenset({"cizik", "hasarli", "ezik", "ezikparca", "gocuk", "vuruk", "kirik", "doluhasari", "tasizi",
                         "catlak", "damaged", "crushed", "scratch", "dent"})


def paint_status(label: str | None) -> PartStatus | None:
    """'Orjinal' / 'Boyalı' / 'Yarım Boyalı' / 'Değişen' / 'local' ... -> PartStatus (None if not paint work)."""
    if not label:
        return None
    return _EXTRA_STATUS.get(compact_key(label)) or status_from_label(label)


def is_minor_damage(label: str | None) -> bool:
    """Scratch / dent / 'Hasarlı' style marks (not paint or replacement work)."""
    return bool(label) and (compact_key(label or "") in _MINOR_KEYS or is_micro_damage(label))


class PartMark(KModel):
    """One mark of a damage map: the part (if mapped), the site's part text and status text."""

    part: Part | None = None
    part_text: str
    status_text: str


def merge_damage(marks: Iterable[PartMark], *, source_label: str) -> tuple[list[DamagePart], list[str]]:
    """Worst paint status per part plus minor-damage / unmapped notes (Turkish).

    'Belirtilmemiş' (unknown) is skipped, never turned into 'original'.
    """
    found: dict[Part, DamagePart] = {}
    minor: dict[str, list[str]] = {}
    unmapped: list[str] = []
    for mark in marks:
        status = paint_status(mark.status_text)
        part_name = mark.part.label_tr if mark.part is not None else mark.part_text
        if status is None:
            if is_minor_damage(mark.status_text):
                words = minor.setdefault(part_name, [])
                word = tr_lower(mark.status_text)
                if word not in words:
                    words.append(word)
            elif mark.status_text:
                unmapped.append(f"{part_name}: {mark.status_text}")
            continue
        if status.rank is None:
            continue
        if mark.part is None:
            unmapped.append(f"{mark.part_text}: {mark.status_text} (parça eşlenemedi)")
            continue
        current = found.get(mark.part)
        if current is None or (status.rank or 0) > (current.status.rank or 0):
            found[mark.part] = DamagePart(part=mark.part, status=status, source=FactSource.CORPORATE_JSON,
                                          evidence=f"{source_label} ekspertiz: {mark.part_text}: {mark.status_text}")
    notes: list[str] = []
    if minor:
        notes.append(f"{source_label} ekspertiz küçük hasarlar: "
                     + "; ".join(f"{name}: {', '.join(words)}" for name, words in minor.items()))
    if unmapped:
        notes.append(f"{source_label} ekspertiz (eşlenemeyen): " + "; ".join(dict.fromkeys(unmapped)))
    return [found[p] for p in Part if p in found], notes


def part_from_text(text: str | None) -> Part | None:
    """Part from Turkish part text ('sol ön çamurluk', 'Sag_on_camurluk', 'ön kaput', 'Bagaj')."""
    if not text:
        return None
    return part_from_label(text.replace("_", " "))
