"""Shared enumerations.

These string values are stored in the database (see ``db/migrations/001_init.sql`` CHECK
constraints), written to YAML config files and exchanged between modules, so they are part of
the contract (docs/contracts.md). Add members only through a contract change; never rename one.

Every enum is a :class:`enum.StrEnum`, so members compare equal to their string value.
``label_tr`` properties return the Turkish text shown to the user.
"""

from __future__ import annotations

from enum import StrEnum


class GearboxClass(StrEnum):
    """Gearbox classification (spec 5.3). Single-clutch robotized AMT counts as manual for F3."""

    TORQUE_CONVERTER = "torque_converter"
    CVT = "cvt"
    E_CVT = "e_cvt"
    DCT_WET = "dct_wet"
    DCT_DRY = "dct_dry"
    AMT = "amt"
    MANUAL = "manual"
    UNKNOWN = "unknown"

    @property
    def is_real_automatic(self) -> bool:
        """True for the classes F3 accepts (torque converter, CVT, e-CVT, dual clutch)."""
        return self in _REAL_AUTOMATIC

    @property
    def fails_f3(self) -> bool:
        """True when F3 must reject the listing (AMT or manual). ``unknown`` never fails F3."""
        return self in (GearboxClass.AMT, GearboxClass.MANUAL)

    @property
    def label_tr(self) -> str:
        return _GEARBOX_LABELS[self]


_REAL_AUTOMATIC = frozenset(
    {
        GearboxClass.TORQUE_CONVERTER,
        GearboxClass.CVT,
        GearboxClass.E_CVT,
        GearboxClass.DCT_WET,
        GearboxClass.DCT_DRY,
    }
)

_GEARBOX_LABELS = {
    GearboxClass.TORQUE_CONVERTER: "Tork konvertörlü otomatik",
    GearboxClass.CVT: "CVT",
    GearboxClass.E_CVT: "e-CVT (hibrit)",
    GearboxClass.DCT_WET: "Çift kavrama (ıslak)",
    GearboxClass.DCT_DRY: "Çift kavrama (kuru)",
    GearboxClass.AMT: "Robotize (tek kavrama)",
    GearboxClass.MANUAL: "Manuel",
    GearboxClass.UNKNOWN: "Bilinmiyor",
}


class PriceStatus(StrEnum):
    """How the asking price is meant (spec 5.1). Only nakit and kdv_haric enter F2/valuation."""

    NAKIT = "nakit"
    KDV_HARIC = "kdv_haric"
    PESINAT = "pesinat"
    KREDILI = "kredili"
    TAKASLI = "takasli"
    PLACEHOLDER = "placeholder"
    BELIRSIZ = "belirsiz"

    @property
    def enters_band(self) -> bool:
        """True when a cash-equivalent price can be derived (nakit, or kdv_haric x 1.20)."""
        return self in (PriceStatus.NAKIT, PriceStatus.KDV_HARIC)

    @property
    def is_bait(self) -> bool:
        """Down-payment, credit, trade-in or placeholder prices (decision row 2)."""
        return self in (
            PriceStatus.PESINAT,
            PriceStatus.KREDILI,
            PriceStatus.TAKASLI,
            PriceStatus.PLACEHOLDER,
        )

    @property
    def label_tr(self) -> str:
        return _PRICE_STATUS_LABELS[self]


_PRICE_STATUS_LABELS = {
    PriceStatus.NAKIT: "Nakit",
    PriceStatus.KDV_HARIC: "KDV hariç",
    PriceStatus.PESINAT: "Peşinat fiyatı",
    PriceStatus.KREDILI: "Kredili fiyat",
    PriceStatus.TAKASLI: "Takaslı fiyat",
    PriceStatus.PLACEHOLDER: "Yer tutucu fiyat",
    PriceStatus.BELIRSIZ: "Belirsiz",
}


class SellerType(StrEnum):
    """Seller type; drives the negotiation prior (spec 6.5)."""

    CORPORATE_FIXED = "corporate_fixed"
    GALLERY = "gallery"
    PRIVATE = "private"
    UNKNOWN = "unknown"

    @property
    def label_tr(self) -> str:
        return _SELLER_LABELS[self]


_SELLER_LABELS = {
    SellerType.CORPORATE_FIXED: "Kurumsal (sabit fiyat)",
    SellerType.GALLERY: "Galeri",
    SellerType.PRIVATE: "Sahibinden",
    SellerType.UNKNOWN: "Bilinmiyor",
}


class Tier(StrEnum):
    """Model priority tier from config/models.yaml. X = excluded (fails F1); P4 = not listed."""

    P1 = "P1"
    P2 = "P2"
    P3 = "P3"
    P4 = "P4"
    X = "X"

    @property
    def passes_f1(self) -> bool:
        return self is not Tier.X


class Category(StrEnum):
    """Verdict category (spec 6.6)."""

    ALINIR = "ALINIR"
    ARA = "ARA"
    RISKLI_UCUZ = "RISKLI_UCUZ"
    ALINMAZ = "ALINMAZ"
    DOLANDIRICILIK = "DOLANDIRICILIK"

    @property
    def label_tr(self) -> str:
        """Display label with emoji, e.g. ``"✅ ALINIR"``."""
        return _CATEGORY_LABELS[self]

    @property
    def emoji(self) -> str:
        return _CATEGORY_LABELS[self].split(" ", 1)[0]

    @property
    def strictness(self) -> int:
        """Higher = stricter. Used to combine rule and AI verdicts (the AI can never upgrade)."""
        return _CATEGORY_STRICTNESS[self]


_CATEGORY_LABELS = {
    Category.ALINIR: "✅ ALINIR",
    Category.ARA: "📞 ARA",
    Category.RISKLI_UCUZ: "⚠️ RİSKLİ AMA UCUZ",
    Category.ALINMAZ: "❌ ALINMAZ",
    Category.DOLANDIRICILIK: "🚨 DOLANDIRICILIK ŞÜPHESİ",
}

_CATEGORY_STRICTNESS = {
    Category.ALINIR: 0,
    Category.ARA: 1,
    Category.RISKLI_UCUZ: 2,
    Category.DOLANDIRICILIK: 3,
    Category.ALINMAZ: 4,
}


def stricter_category(a: Category, b: Category | None) -> Category:
    """Return the stricter of two categories (spec 1.3: final = stricter of rule and AI)."""
    if b is None:
        return a
    return a if a.strictness >= b.strictness else b


class FilterStep(StrEnum):
    """Pipeline steps (spec 0). F1-F4 reject silently; F5 quick verdict; F6 deep analysis."""

    F1 = "F1"
    F2 = "F2"
    F3 = "F3"
    F4 = "F4"
    F5 = "F5"
    F6 = "F6"


class FactSource(StrEnum):
    """Where a fact came from (DB CHECK on fact.source)."""

    LISTING = "listing"
    REPORT = "report"
    SELLER_PHONE = "seller_phone"
    PHOTO = "photo"
    USER = "user"
    CORPORATE_JSON = "corporate_json"
    ALERT_MAIL = "alert_mail"

    @property
    def trust(self) -> int:
        """Default trust rank (higher = more trusted) used by the facts merge.

        A lower-trust source can never clear a higher-severity finding (spec 7).
        """
        return _FACT_SOURCE_TRUST[self]


_FACT_SOURCE_TRUST = {
    FactSource.REPORT: 5,
    FactSource.CORPORATE_JSON: 4,
    FactSource.USER: 4,
    FactSource.SELLER_PHONE: 3,
    FactSource.LISTING: 3,
    FactSource.PHOTO: 2,
    FactSource.ALERT_MAIL: 1,
}


class Severity(StrEnum):
    """Rule severity (spec 6.1): A accept < F1 note < F2 question < X exception < R reject."""

    A = "A"
    F1 = "F1"
    F2 = "F2"
    X = "X"
    R = "R"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


_SEVERITY_RANK = {Severity.A: 0, Severity.F1: 1, Severity.F2: 2, Severity.X: 3, Severity.R: 4}


def max_severity(*values: Severity | None) -> Severity:
    """Return the most severe of the given values (``A`` when none is given)."""
    present = [v for v in values if v is not None]
    if not present:
        return Severity.A
    return max(present, key=lambda s: s.rank)


class Visibility(StrEnum):
    """How a listing is observed (DB CHECK on listing.visibility)."""

    FULL_INVENTORY = "full_inventory"
    ALERT_ONLY = "alert_only"
    USER_SUBMITTED = "user_submitted"


class ListingSource(StrEnum):
    """Origin platform of a listing. ``user`` = user-sent material without a known platform ID."""

    SAHIBINDEN = "sahibinden"
    ARABAM = "arabam"
    RENEW = "renew"
    TOYOTA = "toyota"
    OTOKOC = "otokoc"
    # Added 2026-11-29 (docs/research/more_sources.json, USE verdicts).
    FORD2EL = "ford2el"
    OTOSHOPS = "otoshops"
    INTERCITY = "intercity"
    NISSAN_NIC = "nissan_nic"
    USER = "user"
    OTHER = "other"

    @property
    def is_marketplace(self) -> bool:
        """sahibinden/arabam: never fetched (spec 1.1)."""
        return self in (ListingSource.SAHIBINDEN, ListingSource.ARABAM)

    @property
    def is_browser_only(self) -> bool:
        """Read only in the user's own browser (extension click or the Gözcü; decisions.md U12, U20,
        U22: sahibinden and arabam). Never requested by the app."""
        return self in _BROWSER_ONLY_SOURCES

    @property
    def is_corporate(self) -> bool:
        return self in _CORPORATE_SOURCES


_CORPORATE_SOURCES = frozenset({
    ListingSource.RENEW, ListingSource.TOYOTA, ListingSource.OTOKOC, ListingSource.FORD2EL, ListingSource.OTOSHOPS,
    ListingSource.INTERCITY, ListingSource.NISSAN_NIC,
})
_BROWSER_ONLY_SOURCES = frozenset({ListingSource.SAHIBINDEN, ListingSource.ARABAM})


class Channel(StrEnum):
    """Input channel of a RawInput / observation (stored in observation.channel)."""

    PANEL = "panel"
    CLI = "cli"
    WATCH_FOLDER = "watch_folder"
    TELEGRAM = "telegram"
    IMAP = "imap"
    CORPORATE = "corporate"
    EXTENSION = "extension"
    USER_SCREEN = "user_screen"
    # Added 2026-11-30 (decisions.md U20): a listing page the Gözcü opened and captured by itself
    # (``Gözcü detay: evet``). Not user material: no forced card, the normal delivery rules apply.
    GOZCU = "gozcu"

    @property
    def is_user_channel(self) -> bool:
        """Material sent by the user (always gets F6, spec 0)."""
        return self in (
            Channel.PANEL,
            Channel.CLI,
            Channel.WATCH_FOLDER,
            Channel.TELEGRAM,
            Channel.EXTENSION,
        )


class Stage(StrEnum):
    """Evaluation stage: quick (Stage 1, rules) or deep (Stage 2, Claude)."""

    QUICK = "quick"
    DEEP = "deep"


class Delivery(StrEnum):
    """How a verdict is delivered (spec 6.6 'Delivery' column). Quiet hours applied by notify."""

    LOUD = "loud"
    BUNDLE = "bundle"
    SILENT = "silent"


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def rank(self) -> int:
        return {Confidence.LOW: 0, Confidence.MEDIUM: 1, Confidence.HIGH: 2}[self]

    @property
    def label_tr(self) -> str:
        return {Confidence.LOW: "düşük", Confidence.MEDIUM: "orta", Confidence.HIGH: "yüksek"}[self]


class LpgState(StrEnum):
    """LPG status (spec 5.4). ``none`` requires positive evidence (fuel exactly 'Benzin', no cue)."""

    NONE = "none"
    PRESENT = "present"
    REMOVED = "removed"
    UNKNOWN = "unknown"


class KmRollback(StrEnum):
    """Odometer rollback evidence: documented -> R; inferred (fuzzy, plate match) -> F2."""

    DOCUMENTED = "documented"
    INFERRED = "inferred"


class Part(StrEnum):
    """Canonical body/structure parts (shared by EXTRACT, facts, rules.yaml, panel_material.yaml)."""

    HOOD = "hood"
    ROOF = "roof"
    GLASS_ROOF = "glass_roof"
    TRUNK_LID = "trunk_lid"
    FRONT_BUMPER = "front_bumper"
    REAR_BUMPER = "rear_bumper"
    FRONT_LEFT_FENDER = "front_left_fender"
    FRONT_RIGHT_FENDER = "front_right_fender"
    REAR_LEFT_FENDER = "rear_left_fender"
    REAR_RIGHT_FENDER = "rear_right_fender"
    FRONT_LEFT_DOOR = "front_left_door"
    FRONT_RIGHT_DOOR = "front_right_door"
    REAR_LEFT_DOOR = "rear_left_door"
    REAR_RIGHT_DOOR = "rear_right_door"
    A_PILLAR_LEFT = "a_pillar_left"
    A_PILLAR_RIGHT = "a_pillar_right"
    B_PILLAR_LEFT = "b_pillar_left"
    B_PILLAR_RIGHT = "b_pillar_right"
    C_PILLAR_LEFT = "c_pillar_left"
    C_PILLAR_RIGHT = "c_pillar_right"
    D_PILLAR_LEFT = "d_pillar_left"
    D_PILLAR_RIGHT = "d_pillar_right"
    PODYE_LEFT = "podye_left"
    PODYE_RIGHT = "podye_right"
    CHASSIS_FRONT_LEFT = "chassis_front_left"
    CHASSIS_FRONT_RIGHT = "chassis_front_right"
    CHASSIS_REAR_LEFT = "chassis_rear_left"
    CHASSIS_REAR_RIGHT = "chassis_rear_right"
    SILL_LEFT = "sill_left"
    SILL_RIGHT = "sill_right"
    FRONT_PANEL = "front_panel"
    REAR_PANEL = "rear_panel"
    FRONT_BULKHEAD = "front_bulkhead"
    ROOF_RAIL_LEFT = "roof_rail_left"
    ROOF_RAIL_RIGHT = "roof_rail_right"
    FLOOR = "floor"
    TRUNK_FLOOR = "trunk_floor"
    WINDSHIELD = "windshield"
    HEADLIGHT_LEFT = "headlight_left"
    HEADLIGHT_RIGHT = "headlight_right"

    @property
    def side(self) -> str | None:
        """``"left"``, ``"right"`` or ``None`` (for same-side cluster rules)."""
        if self.value.endswith("_left") or "_left_" in self.value:
            return "left"
        if self.value.endswith("_right") or "_right_" in self.value:
            return "right"
        return None

    @property
    def is_diagram_part(self) -> bool:
        """One of the 13 parts of the sahibinden/arabam paint diagram."""
        return self in DIAGRAM_PARTS

    @property
    def label_tr(self) -> str:
        return _PART_LABELS[self]


DIAGRAM_PARTS = frozenset(
    {
        Part.FRONT_BUMPER,
        Part.HOOD,
        Part.ROOF,
        Part.FRONT_LEFT_DOOR,
        Part.FRONT_RIGHT_DOOR,
        Part.REAR_LEFT_DOOR,
        Part.REAR_RIGHT_DOOR,
        Part.FRONT_LEFT_FENDER,
        Part.FRONT_RIGHT_FENDER,
        Part.REAR_LEFT_FENDER,
        Part.REAR_RIGHT_FENDER,
        Part.TRUNK_LID,
        Part.REAR_BUMPER,
    }
)

_PART_LABELS = {
    Part.HOOD: "Motor kaputu",
    Part.ROOF: "Tavan",
    Part.GLASS_ROOF: "Cam tavan",
    Part.TRUNK_LID: "Bagaj kapağı",
    Part.FRONT_BUMPER: "Ön tampon",
    Part.REAR_BUMPER: "Arka tampon",
    Part.FRONT_LEFT_FENDER: "Sol ön çamurluk",
    Part.FRONT_RIGHT_FENDER: "Sağ ön çamurluk",
    Part.REAR_LEFT_FENDER: "Sol arka çamurluk",
    Part.REAR_RIGHT_FENDER: "Sağ arka çamurluk",
    Part.FRONT_LEFT_DOOR: "Sol ön kapı",
    Part.FRONT_RIGHT_DOOR: "Sağ ön kapı",
    Part.REAR_LEFT_DOOR: "Sol arka kapı",
    Part.REAR_RIGHT_DOOR: "Sağ arka kapı",
    Part.A_PILLAR_LEFT: "Sol A direği",
    Part.A_PILLAR_RIGHT: "Sağ A direği",
    Part.B_PILLAR_LEFT: "Sol B direği (orta direk)",
    Part.B_PILLAR_RIGHT: "Sağ B direği (orta direk)",
    Part.C_PILLAR_LEFT: "Sol C direği",
    Part.C_PILLAR_RIGHT: "Sağ C direği",
    Part.D_PILLAR_LEFT: "Sol D direği",
    Part.D_PILLAR_RIGHT: "Sağ D direği",
    Part.PODYE_LEFT: "Sol podye",
    Part.PODYE_RIGHT: "Sağ podye",
    Part.CHASSIS_FRONT_LEFT: "Sol ön şasi",
    Part.CHASSIS_FRONT_RIGHT: "Sağ ön şasi",
    Part.CHASSIS_REAR_LEFT: "Sol arka şasi",
    Part.CHASSIS_REAR_RIGHT: "Sağ arka şasi",
    Part.SILL_LEFT: "Sol marşpiyel",
    Part.SILL_RIGHT: "Sağ marşpiyel",
    Part.FRONT_PANEL: "Ön panel",
    Part.REAR_PANEL: "Arka panel",
    Part.FRONT_BULKHEAD: "Ön göğüs (torpido) sacı",
    Part.ROOF_RAIL_LEFT: "Sol tavan rayı",
    Part.ROOF_RAIL_RIGHT: "Sağ tavan rayı",
    Part.FLOOR: "Taban",
    Part.TRUNK_FLOOR: "Bagaj havuzu",
    Part.WINDSHIELD: "Ön cam",
    Part.HEADLIGHT_LEFT: "Sol far",
    Part.HEADLIGHT_RIGHT: "Sağ far",
}


class PartStatus(StrEnum):
    """Status of one part. ``unknown`` = 'belirtilmemiş' / not visible, never 'original'."""

    ORIGINAL = "original"
    PDR = "pdr"
    REMOVED_REFITTED = "removed_refitted"
    LOCAL_PAINTED = "local_painted"
    PAINTED = "painted"
    PUTTY = "putty"
    STRAIGHTENED = "straightened"
    REPLACED = "replaced"
    WELDED = "welded"
    UNKNOWN = "unknown"

    @property
    def rank(self) -> int | None:
        """Generic work-intensity order for max-severity merging; ``None`` for unknown.

        original < pdr < removed_refitted < local_painted < painted < putty < straightened
        < replaced < welded. Per-part severities live in config/rules.yaml.
        """
        return _PART_STATUS_RANK.get(self)

    @property
    def label_tr(self) -> str:
        return _PART_STATUS_LABELS[self]


_PART_STATUS_RANK = {
    PartStatus.ORIGINAL: 0,
    PartStatus.PDR: 1,
    PartStatus.REMOVED_REFITTED: 2,
    PartStatus.LOCAL_PAINTED: 3,
    PartStatus.PAINTED: 4,
    PartStatus.PUTTY: 5,
    PartStatus.STRAIGHTENED: 6,
    PartStatus.REPLACED: 7,
    PartStatus.WELDED: 8,
}

_PART_STATUS_LABELS = {
    PartStatus.ORIGINAL: "Orijinal",
    PartStatus.PDR: "Boyasız göçük düzeltme",
    PartStatus.REMOVED_REFITTED: "Sökülüp takılmış",
    PartStatus.LOCAL_PAINTED: "Lokal boyalı",
    PartStatus.PAINTED: "Boyalı",
    PartStatus.PUTTY: "Macunlu",
    PartStatus.STRAIGHTENED: "Düzeltme",
    PartStatus.REPLACED: "Değişen",
    PartStatus.WELDED: "Kaynak / işlemli",
    PartStatus.UNKNOWN: "Belirtilmemiş",
}


class PanelMaterial(StrEnum):
    """Panel material for micron interpretation (config/panel_material.yaml)."""

    STEEL = "steel"
    ALUMINIUM = "aluminium"
    PLASTIC = "plastic"
    COMPOSITE = "composite"
    GLASS = "glass"
    UNKNOWN = "unknown"


class JobLane(StrEnum):
    """Claude job lanes: U = user submissions/replies, A = automatic (spec 2, 7)."""

    U = "U"
    A = "A"


class JobKind(StrEnum):
    EXTRACT = "extract"
    ANALYZE = "analyze"
    MODEL_RESEARCH = "model_research"
    TEST = "test"


class JobState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    PARKED = "parked"


class OutboxState(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class CallStatus(StrEnum):
    """Status of an item on the 'Aranacaklar' (ARA) list."""

    ARANMADI = "aranmadi"
    MESAJ_ATILDI = "mesaj_atildi"
    CEVAP_BEKLENIYOR = "cevap_bekleniyor"
    ELENDI = "elendi"

    @property
    def label_tr(self) -> str:
        return {
            CallStatus.ARANMADI: "Aranmadı",
            CallStatus.MESAJ_ATILDI: "Mesaj atıldı",
            CallStatus.CEVAP_BEKLENIYOR: "Cevap bekleniyor",
            CallStatus.ELENDI: "Elendi",
        }[self]


class OutcomeKind(StrEnum):
    """User outcome taps (spec 8 buttons); details (amount, Geç reason) go into the note."""

    SATILMIS = "satilmis"
    CEVAP_YOK = "cevap_yok"
    FIYAT_INER = "fiyat_iner"
    EKSPERTIZ_GONDERECEK = "ekspertiz_gonderecek"
    GEC = "gec"
    ALDIM = "aldim"


class FactField(StrEnum):
    """Canonical fact field names (``fact.field``). Damage facts use ``damage.<Part>``.

    Value shapes (JSON): booleans for flags; ``lpg`` -> LpgState value; ``km_rollback`` ->
    KmRollback value; ``tramer`` -> TramerInfo dict; ``ekspertiz`` -> EkspertizInfo dict;
    ``mechanical``/``legal``/``scam_signal``/``motivated_signal``/``note`` -> str (one fact per
    item); listing-level fields (km, fuel, ...) -> the plain value as reported by that source.
    """

    HEAVY_DAMAGE = "heavy_damage"
    FLOOD_FIRE = "flood_fire"
    AIRBAG_DEPLOYED = "airbag_deployed"
    LPG = "lpg"
    TAXI_COMMERCIAL = "taxi_commercial"
    FLEET_RENTAL = "fleet_rental"
    MA_PLATE = "ma_plate"
    OTV_EXEMPT_RECENT = "otv_exempt_recent"
    PROXY_SALE = "proxy_sale"
    KM_ROLLBACK = "km_rollback"
    FULL_REPAINT = "full_repaint"
    FILM_PPF = "film_ppf"
    TRAMER = "tramer"
    EKSPERTIZ = "ekspertiz"
    MECHANICAL = "mechanical"
    LEGAL = "legal"
    SCAM_SIGNAL = "scam_signal"
    MOTIVATED_SIGNAL = "motivated_signal"
    NOTE = "note"
    KM = "km"
    FUEL = "fuel"
    MODEL_YEAR = "model_year"
    FIRST_REG_YEAR = "first_reg_year"
    PACKAGE = "package"
    ENGINE = "engine"
    GEARBOX = "gearbox"
    BODY = "body"
    COLOR = "color"
    PLATE = "plate"
    PRICE_TEXT = "price_text"
    OWNER_COUNT = "owner_count"
    LISTING_DATE = "listing_date"


DAMAGE_FIELD_PREFIX = "damage."


class KeywordGroup(StrEnum):
    """Canonical keyword group names used in config/keywords.yaml (``groups`` keys).

    Producers (normalize.keywords) and consumers (rules) agree on these names. Other group
    names are allowed in YAML but no consumer reads them unless documented.
    """

    HEAVY_DAMAGE = "heavy_damage"
    FLOOD_FIRE = "flood_fire"
    AIRBAG = "airbag"
    LPG = "lpg"
    LPG_REMOVED = "lpg_removed"
    TAXI_COMMERCIAL = "taxi_commercial"
    FLEET_RENTAL = "fleet_rental"
    MA_PLATE = "ma_plate"
    OTV_EXEMPT = "otv_exempt"
    PROXY_SALE = "proxy_sale"
    KM_ROLLBACK = "km_rollback"
    FULL_REPAINT = "full_repaint"
    FILM_PPF = "film_ppf"
    STRUCTURAL = "structural"
    HOOD = "hood"
    ROOF = "roof"
    MECHANICAL = "mechanical"
    LEGAL = "legal"
    SCAM_DECISIVE = "scam_decisive"
    SCAM_SOFT = "scam_soft"
    MOTIVATED = "motivated"
    NEGOTIATION_FIRM = "negotiation_firm"
    SELLER_CLAIM = "seller_claim"
    PRICE_BAIT = "price_bait"


class RawField(StrEnum):
    """Canonical keys of :attr:`kelepir.core.models.RawListing.fields`.

    Producers map their own labels to these keys (unknown labels may be kept verbatim).
    Note the sahibinden naming trap: its 'Seri' (e.g. Corolla) maps to ``model`` and its
    'Model' (e.g. '1.8 Hybrid Dream') maps to ``version``.
    """

    MAKE = "make"
    MODEL = "model"
    VERSION = "version"
    ENGINE = "engine"
    PACKAGE = "package"
    YEAR = "year"
    FIRST_REG_YEAR = "first_reg_year"
    KM = "km"
    GEARBOX = "gearbox"
    FUEL = "fuel"
    BODY = "body"
    COLOR = "color"
    SELLER = "seller"
    CITY = "city"
    DISTRICT = "district"
    HEAVY_DAMAGE = "heavy_damage"
    TRAMER = "tramer"
    LISTING_DATE = "listing_date"
    PLATE = "plate"
    ENGINE_POWER = "engine_power"
    ENGINE_VOLUME = "engine_volume"
    DRIVE = "drive"
    WARRANTY = "warranty"
    SWAP = "swap"
    CONDITION = "condition"
