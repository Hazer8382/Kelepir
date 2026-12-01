"""Short Turkish texts used in rule reasons and questions (e.g. ``"kaput boyalı"``).

``Part.label_tr`` is the long display label ("Motor kaputu"); verdict reasons use the short,
lower-case wording the user writes himself ("ALINMAZ, kaput boyalı").
"""

from __future__ import annotations

from kelepir.core.enums import Part, PartStatus

PART_SHORT_TR: dict[Part, str] = {
    Part.HOOD: "kaput",
    Part.ROOF: "tavan",
    Part.GLASS_ROOF: "cam tavan",
    Part.TRUNK_LID: "bagaj kapağı",
    Part.FRONT_BUMPER: "ön tampon",
    Part.REAR_BUMPER: "arka tampon",
    Part.FRONT_LEFT_FENDER: "sol ön çamurluk",
    Part.FRONT_RIGHT_FENDER: "sağ ön çamurluk",
    Part.REAR_LEFT_FENDER: "sol arka çamurluk",
    Part.REAR_RIGHT_FENDER: "sağ arka çamurluk",
    Part.FRONT_LEFT_DOOR: "sol ön kapı",
    Part.FRONT_RIGHT_DOOR: "sağ ön kapı",
    Part.REAR_LEFT_DOOR: "sol arka kapı",
    Part.REAR_RIGHT_DOOR: "sağ arka kapı",
    Part.A_PILLAR_LEFT: "sol A direği",
    Part.A_PILLAR_RIGHT: "sağ A direği",
    Part.B_PILLAR_LEFT: "sol B direği (orta direk)",
    Part.B_PILLAR_RIGHT: "sağ B direği (orta direk)",
    Part.C_PILLAR_LEFT: "sol C direği",
    Part.C_PILLAR_RIGHT: "sağ C direği",
    Part.D_PILLAR_LEFT: "sol D direği",
    Part.D_PILLAR_RIGHT: "sağ D direği",
    Part.PODYE_LEFT: "sol podye",
    Part.PODYE_RIGHT: "sağ podye",
    Part.CHASSIS_FRONT_LEFT: "sol ön şasi",
    Part.CHASSIS_FRONT_RIGHT: "sağ ön şasi",
    Part.CHASSIS_REAR_LEFT: "sol arka şasi",
    Part.CHASSIS_REAR_RIGHT: "sağ arka şasi",
    Part.SILL_LEFT: "sol marşpiyel",
    Part.SILL_RIGHT: "sağ marşpiyel",
    Part.FRONT_PANEL: "ön panel",
    Part.REAR_PANEL: "arka panel",
    Part.FRONT_BULKHEAD: "ön göğüs sacı",
    Part.ROOF_RAIL_LEFT: "sol tavan rayı",
    Part.ROOF_RAIL_RIGHT: "sağ tavan rayı",
    Part.FLOOR: "taban",
    Part.TRUNK_FLOOR: "bagaj havuzu",
    Part.WINDSHIELD: "ön cam",
    Part.HEADLIGHT_LEFT: "sol far",
    Part.HEADLIGHT_RIGHT: "sağ far",
}

STATUS_TR: dict[PartStatus, str] = {
    PartStatus.ORIGINAL: "orijinal",
    PartStatus.PDR: "boyasız göçük düzeltmeli",
    PartStatus.REMOVED_REFITTED: "sökülüp takılmış",
    PartStatus.LOCAL_PAINTED: "lokal boyalı",
    PartStatus.PAINTED: "boyalı",
    PartStatus.PUTTY: "macunlu",
    PartStatus.STRAIGHTENED: "düzeltmeli",
    PartStatus.REPLACED: "değişen",
    PartStatus.WELDED: "kaynaklı/işlemli",
    PartStatus.UNKNOWN: "belirtilmemiş",
}

SIDE_TR: dict[str, str] = {"left": "sol", "right": "sağ"}


def part_text(part: Part) -> str:
    """Short lower-case part name, e.g. ``"kaput"``."""
    return PART_SHORT_TR.get(part, part.label_tr.lower())


def part_status_text(part: Part, status: PartStatus) -> str:
    """``"kaput boyalı"``, ``"sol arka çamurluk değişen"``, ``"tavan: durum belirtilmemiş"``."""
    if status is PartStatus.UNKNOWN:
        return f"{part_text(part)}: durum belirtilmemiş"
    return f"{part_text(part)} {STATUS_TR[status]}"


def capitalize_tr(text: str) -> str:
    """Capitalise the first letter with Turkish rules (``"ilan"`` -> ``"İlan"``)."""
    if not text:
        return text
    first = text[0]
    upper = "İ" if first == "i" else ("I" if first == "ı" else first.upper())
    return upper + text[1:]


def pct_text(fraction: float) -> str:
    """``-0.123`` -> ``"%12"`` (absolute value, Turkish percent sign first)."""
    return f"%{abs(fraction) * 100:.0f}"


def ratio_pct_text(fraction: float) -> str:
    """``0.184`` -> ``"%18"``; small values keep one decimal (``0.046`` -> ``"%4,6"``)."""
    value = abs(fraction) * 100
    if value < 10:
        return "%" + f"{value:.1f}".replace(".", ",")
    return f"%{value:.0f}"


def tl_text(amount: int | float | None) -> str:
    """``1150000`` -> ``"1.150.000 TL"`` (``"?"`` when unknown)."""
    if amount is None:
        return "? TL"
    return f"{round(amount):,}".replace(",", ".") + " TL"
