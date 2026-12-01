"""Content model shared by the synthetic artifact renderers (ekspertiz PDF, listing PNG).

Everything is derived from the golden case YAML, so the artifacts always match the case data.
All artifacts are generic and unbranded: no real site names, logos, colour schemes, firms,
plates, VINs or people. Fonts come from the OS (Windows: C:/Windows/Fonts; Linux: DejaVu).
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

GOLDEN_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = GOLDEN_DIR.parents[1]
_SRC = REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from kelepir.core.enums import DIAGRAM_PARTS, Part  # noqa: E402

REPORT_TITLE = "ARAÇ EKSPERTİZ RAPORU (ÖRNEK - SENTETİK)"
DISCLAIMER = (
    "Bu belge test amaçlı SENTETİK bir örnektir; gerçek bir ekspertiz firmasına, araca veya kişiye ait değildir."
)
MONTHS_TR = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim",
             "Kasım", "Aralık")

STATUS_LABEL = {
    "orijinal": "Orijinal",
    "lokal_boyali": "Lokal Boyalı",
    "boyali": "Boyalı",
    "degisen": "Değişen",
    "sokulup_takilmis": "Sökülüp Takılmış",
    "belirtilmemis": "Belirtilmemiş",
    "macunlu": "Macunlu",
    "duzeltme": "Düzeltme",
    "kaynakli": "Kaynaklı",
    "boyasiz_gocuk": "Boyasız Göçük Düzeltme",
}
# Report table columns; other statuses go to the "Diğer" column with their label.
TABLE_STATUSES = ("orijinal", "lokal_boyali", "boyali", "degisen")

# Diagram order used by tables and the grid layout.
DIAGRAM_ORDER = (
    "front_bumper", "hood", "roof", "trunk_lid", "rear_bumper",
    "front_left_fender", "front_left_door", "rear_left_door", "rear_left_fender",
    "front_right_fender", "front_right_door", "rear_right_door", "rear_right_fender",
)
EXTRA_BODY = ("front_panel", "rear_panel", "headlight_left", "headlight_right", "glass_roof")

STRUCTURAL_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Şasi", ("chassis_front_left", "chassis_front_right", "chassis_rear_left", "chassis_rear_right")),
    ("Podye", ("podye_left", "podye_right")),
    ("Direkler", ("a_pillar_left", "a_pillar_right", "b_pillar_left", "b_pillar_right", "c_pillar_left",
                  "c_pillar_right")),
    ("Marşpiyel", ("sill_left", "sill_right")),
    ("Bagaj havuzu / taban", ("trunk_floor", "floor")),
    ("Ön göğüs / tavan rayları", ("front_bulkhead", "roof_rail_left", "roof_rail_right")),
)
TYRE_LABELS = {"on_sol": "Sol ön", "on_sag": "Sağ ön", "arka_sol": "Sol arka", "arka_sag": "Sağ arka"}


def part_label(part: str) -> str:
    label = Part(part).label_tr
    return label[0].upper() + label[1:]


def tl(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + " TL"


def km_text(km: int | None) -> str:
    return "-" if km is None else f"{km:,}".replace(",", ".")


def date_tr(text: str | None, *, long: bool = False) -> str:
    if not text:
        return "-"
    d = date.fromisoformat(str(text))
    return f"{d.day} {MONTHS_TR[d.month - 1]} {d.year}" if long else d.strftime("%d.%m.%Y")


def listing_id(case: dict[str, Any]) -> str:
    url = case["input"].get("url") or ""
    digits = re.findall(r"(\d{6,})", url)
    return digits[-1] if digits else f"G{case['id']}"


def find_font(*names: str) -> Path:
    """First existing font file among Windows and common Linux locations."""
    dirs = [Path("C:/Windows/Fonts"), Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/TTF")]
    for name in names:
        for d in dirs:
            p = d / name
            if p.exists():
                return p
    raise FileNotFoundError(f"font bulunamadı: {names}")


@dataclass
class Fonts:
    regular: Path
    bold: Path
    ui: Path
    ui_bold: Path
    mono: Path
    emoji: Path | None


def discover_fonts() -> Fonts:
    regular = find_font("arial.ttf", "DejaVuSans.ttf")
    bold = find_font("arialbd.ttf", "DejaVuSans-Bold.ttf")
    try:
        emoji: Path | None = find_font("seguiemj.ttf", "NotoColorEmoji.ttf")
    except FileNotFoundError:
        emoji = None
    return Fonts(
        regular=regular,
        bold=bold,
        ui=find_font("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"),
        ui_bold=find_font("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"),
        mono=find_font("consola.ttf", "cour.ttf", "DejaVuSansMono.ttf"),
        emoji=emoji,
    )


@dataclass
class ReportContent:
    """What the synthetic ekspertiz report shows (all values derived from the case)."""

    case_id: str
    firm: str
    report_no: str
    date_text: str
    vehicle: list[tuple[str, str]]
    parts: list[tuple[str, str, str]]  # (part value, label, status word)
    microns: list[tuple[str, str, int]]  # (part value, label, µm)
    structural: list[tuple[str, str]]  # (label, status text)
    obd: list[str]
    tyres: list[tuple[str, str]]
    tramer: list[str]
    comment: str
    title: str = REPORT_TITLE
    disclaimer: str = DISCLAIMER

    @property
    def status_of(self) -> dict[str, str]:
        return {p: s for p, _, s in self.parts}

    @property
    def micron_of(self) -> dict[str, int]:
        return {p: um for p, _, um in self.microns}


def report_content(case: dict[str, Any]) -> ReportContent:
    inp = case["input"]
    ek = inp["ekspertiz"]
    explicit = {p["part"]: p["status"] for p in ek.get("parts") or []}
    microns_in = {k: int(v) for k, v in (ek.get("microns") or {}).items()}
    default = ek.get("default_status", "orijinal")
    body = [p for p in DIAGRAM_ORDER] + [p for p in EXTRA_BODY if p in explicit]
    parts = [(p, part_label(p), explicit.get(p, default)) for p in body]
    micron_rows = [(p, part_label(p), microns_in[p]) for p in (*DIAGRAM_ORDER, *sorted(microns_in)) if p in microns_in]
    seen: set[str] = set()
    microns = []
    for row in micron_rows:
        if row[0] not in seen:
            seen.add(row[0])
            microns.append(row)
    structural: list[tuple[str, str]] = []
    for group, members in STRUCTURAL_GROUPS:
        worked = [(m, explicit[m]) for m in members if m in explicit and explicit[m] != "orijinal"]
        if worked:
            text = "; ".join(f"{part_label(m)}: {STATUS_LABEL[s]}" for m, s in worked)
            structural.append((group, f"İŞLEMLİ — {text}"))
        elif ek.get("structural_ok") or any(m in explicit for m in members):
            structural.append((group, "Orijinal"))
        else:
            structural.append((group, "Kontrol edilmedi"))
    obd = list(ek.get("obd") or []) or ["Kayıtlı hata kodu yok"]
    tyres = [(TYRE_LABELS.get(k, k), f"{float(v):.1f} mm".replace(".", ",")) for k, v in (ek.get("tyres_mm") or {}).items()]
    tramer: list[str] = []
    for rec in ek.get("tramer_records") or []:
        note = f" ({rec['note']})" if rec.get("note") else ""
        year = rec.get("year") or "yıl bilinmiyor"
        tramer.append(f"{year} — {tl(int(rec['amount_tl']))}{note}")
    if not tramer and ek.get("tramer_none"):
        tramer.append("SBM sorgusu: hasar kaydı yok")
    if ek.get("bolt_on_only") is True:
        tramer.append("PARCA sorgusu: yalnız civatalı (sökülüp takılan) parçalar")
    elif ek.get("bolt_on_only") is False:
        tramer.append("PARCA sorgusu: yapısal / kaynaklı parça içeriyor")
    vehicle = [
        ("Marka", str(inp.get("make") or "-")),
        ("Model", f"{inp.get('model') or ''} {inp.get('version') or ''}".strip() or "-"),
        ("Model yılı", str(inp.get("model_year") or "-")),
        ("Kilometre", km_text(inp.get("km"))),
        ("Yakıt", str(inp.get("fuel") or "-")),
        ("Vites", str(inp.get("gearbox_text") or "-")),
        ("Renk", str(inp.get("color") or "-")),
        ("Plaka", "42 XXX 000 (maskeli)"),
        ("Şasi no", f"XXXXXXXXXXXXX{int(case['id']):04d}"),
    ]
    return ReportContent(
        case_id=str(case["id"]),
        firm=str(ek.get("firm") or "Örnek Ekspertiz (sentetik)"),
        report_no=str(ek.get("report_no") or f"SNT-{case['id']}"),
        date_text=date_tr(ek.get("date")),
        vehicle=vehicle,
        parts=parts,
        microns=microns,
        structural=structural,
        obd=obd,
        tyres=tyres,
        tramer=tramer,
        comment=str(ek.get("comment") or "").strip(),
    )


@dataclass
class ListingContent:
    """What the synthetic listing screenshot shows."""

    case_id: str
    title: str
    price: str
    location: str
    breadcrumb: str
    rows: list[tuple[str, str]]
    description: str
    damage_groups: list[tuple[str, list[str]]] = field(default_factory=list)
    damage_status: dict[str, str] = field(default_factory=dict)


def listing_content(case: dict[str, Any]) -> ListingContent:
    inp = case["input"]
    damage = inp.get("damage") or {}
    status: dict[str, str] = {}
    if damage.get("default"):
        for p in DIAGRAM_PARTS:
            status[p.value] = damage["default"]
    for item in damage.get("parts") or []:
        status[item["part"]] = item["status"]
    groups: list[tuple[str, list[str]]] = []
    for word in ("orijinal", "lokal_boyali", "boyali", "degisen", "sokulup_takilmis", "belirtilmemis"):
        names = [part_label(p) for p in DIAGRAM_ORDER if status.get(p) == word]
        if names:
            groups.append((STATUS_LABEL[word], names))
    price = inp.get("price_text") or (tl(int(inp["price_tl"])) if inp.get("price_tl") is not None else "-")
    rows = [
        ("İlan No", listing_id(case)),
        ("İlan Tarihi", date_tr(inp.get("listing_date"), long=True)),
        ("Marka", str(inp.get("make") or "-")),
        ("Seri", str(inp.get("model") or "-")),
        ("Model", str(inp.get("version") or "-")),
        ("Yıl", str(inp.get("model_year") or "-")),
        ("Yakıt", str(inp.get("fuel") or "-")),
        ("Vites", str(inp.get("gearbox_text") or "-")),
        ("KM", km_text(inp.get("km"))),
        ("Kasa Tipi", str(inp.get("body") or "-")),
        ("Motor Gücü", str(inp.get("engine_power") or "-")),
        ("Renk", str(inp.get("color") or "-")),
        ("Garanti", str(inp.get("warranty") or "-")),
        ("Ağır Hasar Kayıtlı", str(damage.get("heavy_damage_text") or "-")),
        # Tramer row so that input.damage.tramer_text is visible on the PNG (EXTRACT comparisons).
        ("Tramer", str(damage.get("tramer_text") or "-")),
        ("Kimden", str(inp.get("seller_text") or "-")),
    ]
    location = " / ".join(x for x in (inp.get("city"), inp.get("district")) if x)
    breadcrumb = " › ".join(x for x in ("Vasıta", "Otomobil", inp.get("make"), inp.get("model"), inp.get("version")) if x)
    return ListingContent(
        case_id=str(case["id"]),
        title=str(inp.get("listing_title") or ""),
        price=str(price),
        location=location,
        breadcrumb=breadcrumb,
        rows=rows,
        description=str(inp.get("description") or "").strip(),
        damage_groups=groups,
        damage_status=status,
    )
