"""Turkish part / paint-status labels of corporate damage summaries -> ``Part`` / ``PartStatus``.

Labels come in many spellings (with or without spaces: 'Sağ Ön Kapı', 'SağÖnKapı', 'ÖnTampon';
English fallbacks: 'Right Front Door', 'Car Top', 'Left Front Mudguard'), so they are compared as
folded, space-free keys. 'Belirtilmemiş' is unknown, never original (spec 6.1). Mini damages
(dent, scratch, hail, broken) are not paint/replacement work and do not map to a status.
"""

from __future__ import annotations

from kelepir.core.enums import Part, PartStatus
from kelepir.sources.textutil import compact_key

_PART_KEYS: dict[str, Part] = {
    # hood / roof / trunk
    "motorkaputu": Part.HOOD, "kaput": Part.HOOD, "onkaput": Part.HOOD, "motorkapagi": Part.HOOD, "hood": Part.HOOD,
    "tavan": Part.ROOF, "cartop": Part.ROOF, "roof": Part.ROOF,
    "camtavan": Part.GLASS_ROOF, "sunroof": Part.GLASS_ROOF,
    "bagajkaputu": Part.TRUNK_LID, "bagajkapagi": Part.TRUNK_LID, "arkakaput": Part.TRUNK_LID,
    "arkakapak": Part.TRUNK_LID, "bagaj": Part.TRUNK_LID, "trunk": Part.TRUNK_LID, "trunklid": Part.TRUNK_LID,
    # bumpers
    "ontampon": Part.FRONT_BUMPER, "frontbumper": Part.FRONT_BUMPER,
    "arkatampon": Part.REAR_BUMPER, "rearbumper": Part.REAR_BUMPER, "backbumper": Part.REAR_BUMPER,
    # fenders
    "soloncamurluk": Part.FRONT_LEFT_FENDER, "leftfrontmudguard": Part.FRONT_LEFT_FENDER,
    "leftfrontfender": Part.FRONT_LEFT_FENDER,
    "sagoncamurluk": Part.FRONT_RIGHT_FENDER, "rightfrontmudguard": Part.FRONT_RIGHT_FENDER,
    "rightfrontfender": Part.FRONT_RIGHT_FENDER,
    "solarkacamurluk": Part.REAR_LEFT_FENDER, "leftbackmudguard": Part.REAR_LEFT_FENDER,
    "leftrearmudguard": Part.REAR_LEFT_FENDER, "leftrearfender": Part.REAR_LEFT_FENDER,
    "sagarkacamurluk": Part.REAR_RIGHT_FENDER, "rightbackmudguard": Part.REAR_RIGHT_FENDER,
    "rightrearmudguard": Part.REAR_RIGHT_FENDER, "rightrearfender": Part.REAR_RIGHT_FENDER,
    # doors
    "solonkapi": Part.FRONT_LEFT_DOOR, "leftfrontdoor": Part.FRONT_LEFT_DOOR,
    "sagonkapi": Part.FRONT_RIGHT_DOOR, "rightfrontdoor": Part.FRONT_RIGHT_DOOR,
    "solarkakapi": Part.REAR_LEFT_DOOR, "leftbackdoor": Part.REAR_LEFT_DOOR, "leftreardoor": Part.REAR_LEFT_DOOR,
    "sagarkakapi": Part.REAR_RIGHT_DOOR, "rightbackdoor": Part.REAR_RIGHT_DOOR, "rightreardoor": Part.REAR_RIGHT_DOOR,
    # structure
    "solmarspiyel": Part.SILL_LEFT, "sagmarspiyel": Part.SILL_RIGHT,
    "solpodye": Part.PODYE_LEFT, "sagpodye": Part.PODYE_RIGHT,
    "onpanel": Part.FRONT_PANEL, "arkapanel": Part.REAR_PANEL,
    "ongogus": Part.FRONT_BULKHEAD, "ongogussaci": Part.FRONT_BULKHEAD, "torpidosaci": Part.FRONT_BULKHEAD,
    "taban": Part.FLOOR, "bagajhavuzu": Part.TRUNK_FLOOR,
    "solonsasi": Part.CHASSIS_FRONT_LEFT, "sagonsasi": Part.CHASSIS_FRONT_RIGHT,
    "solarkasasi": Part.CHASSIS_REAR_LEFT, "sagarkasasi": Part.CHASSIS_REAR_RIGHT,
    "soladirek": Part.A_PILLAR_LEFT, "sagadirek": Part.A_PILLAR_RIGHT, "solbdirek": Part.B_PILLAR_LEFT,
    "sagbdirek": Part.B_PILLAR_RIGHT, "solcdirek": Part.C_PILLAR_LEFT, "sagcdirek": Part.C_PILLAR_RIGHT,
    "solddirek": Part.D_PILLAR_LEFT, "sagddirek": Part.D_PILLAR_RIGHT,
    "solortadirek": Part.B_PILLAR_LEFT, "sagortadirek": Part.B_PILLAR_RIGHT,
    "solustdirek": Part.ROOF_RAIL_LEFT, "sagustdirek": Part.ROOF_RAIL_RIGHT,
    "soltavanrayi": Part.ROOF_RAIL_LEFT, "sagtavanrayi": Part.ROOF_RAIL_RIGHT,
    # glass / lights
    "oncam": Part.WINDSHIELD, "windshield": Part.WINDSHIELD,
    "solonfar": Part.HEADLIGHT_LEFT, "solfar": Part.HEADLIGHT_LEFT,
    "sagonfar": Part.HEADLIGHT_RIGHT, "sagfar": Part.HEADLIGHT_RIGHT,
}

_STATUS_KEYS: dict[str, PartStatus] = {
    "orijinal": PartStatus.ORIGINAL, "original": PartStatus.ORIGINAL, "hasarsiz": PartStatus.ORIGINAL,
    "boyali": PartStatus.PAINTED, "boyanmis": PartStatus.PAINTED, "painted": PartStatus.PAINTED,
    "lokalboyali": PartStatus.LOCAL_PAINTED, "lokalboyanmis": PartStatus.LOCAL_PAINTED,
    "localpainted": PartStatus.LOCAL_PAINTED,
    "degisen": PartStatus.REPLACED, "degismis": PartStatus.REPLACED, "degistirilmis": PartStatus.REPLACED,
    "changed": PartStatus.REPLACED, "replaced": PartStatus.REPLACED,
    "sokuluptakilmis": PartStatus.REMOVED_REFITTED, "soktak": PartStatus.REMOVED_REFITTED,
    "duzeltme": PartStatus.STRAIGHTENED, "duzeltilmis": PartStatus.STRAIGHTENED,
    "macunlu": PartStatus.PUTTY, "kaynak": PartStatus.WELDED, "kaynakli": PartStatus.WELDED,
    "boyasizgocukduzeltme": PartStatus.PDR, "pdr": PartStatus.PDR,
    "belirtilmemis": PartStatus.UNKNOWN, "bilinmiyor": PartStatus.UNKNOWN,
}

# Mini damages shown by Otokoç next to the paint diagram (not paint/replacement work).
MICRO_DAMAGE_KEYS = frozenset({"gocuk", "cizik", "kirik", "doluhasari", "tasizi", "catlak", "ezik", "yirtik",
                               "dent", "scratch", "broken", "haildamage"})


def part_from_label(label: str | None) -> Part | None:
    """'Sağ Ön Kapı' / 'SağÖnKapı' / 'Right Front Door' -> Part.FRONT_RIGHT_DOOR; None if unknown."""
    if not label:
        return None
    return _PART_KEYS.get(compact_key(label))


def status_from_label(label: str | None) -> PartStatus | None:
    """'Boyalı' -> PAINTED, 'Belirtilmemiş' -> UNKNOWN; None for mini damages / unknown labels."""
    if not label:
        return None
    return _STATUS_KEYS.get(compact_key(label))


def is_micro_damage(label: str | None) -> bool:
    return bool(label) and compact_key(label or "") in MICRO_DAMAGE_KEYS
