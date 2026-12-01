"""Validated ``extensions:`` section of config/keywords.yaml (owner A) with built-in defaults.

The shared :class:`~kelepir.config.schemas.KeywordsFile` schema keeps a free-form
``extensions`` mapping for owner data. Workstream A stores the grammar helpers of the negation
window, per-rule options, suffix sets and the gearbox/LPG extras there and validates them here
(unknown keys are errors, so YAML typos surface instead of being ignored).

Word lists are compared after Turkish folding (:func:`kelepir.normalize.text.fold`, apostrophes
removed). A trailing ``*`` marks a prefix: ``"değil*"`` matches 'değil', 'değildir', 'değiller'.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from kelepir.config.schemas import FactMapping, KeywordsFile
from kelepir.core.enums import FactSource
from kelepir.core.errors import ConfigError
from kelepir.normalize.text import fold, normalize_token


class _Ext(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Groups whose hits are neutralised when the window reaches a trade-in word ('LPG'li araçlarla
# takas yapılmaz' describes the trade-in car, not this one). Spec 1.4 / review finding 1.
_RECORD_AND_DAMAGE_GROUPS = [
    "heavy_damage",
    "flood_fire",
    "airbag",
    "lpg",
    "lpg_removed",
    "taxi_commercial",
    "fleet_rental",
    "ma_plate",
    "otv_exempt",
    "proxy_sale",
    "km_rollback",
    "full_repaint",
    "structural",
    "hood",
    "roof",
    "mechanical",
    "legal",
]

# Groups where 'sorgula/sorgusu' means "you can check the record", not "there is a record".
_INQUIRY_GROUPS = [
    "heavy_damage",
    "flood_fire",
    "km_rollback",
    "legal",
    "taxi_commercial",
    "ma_plate",
    "otv_exempt",
    "proxy_sale",
    "airbag",
]


class ContextExtras(_Ext):
    """Grammar helpers of the negation window (spec 1.4: ~4 tokens after a hit)."""

    connectors: list[str] = Field(
        default_factory=lambda: ["ve", "veya", "ya", "da", "de", "ile", "yahut", "hem", "ne", "yada", "ayrica"]
    )
    fillers: list[str] = Field(
        default_factory=lambda: [
            "kaydi", "kayit", "kayitli", "kayitlari", "kaydina", "belgesi", "belge", "olarak", "kesinlikle",
            "kesin", "asla", "hicbir", "hic", "herhangi", "bir", "sekilde", "soz", "konusu", "ibaresi",
            "bilgisi", "gecmisi", "dahi", "bile", "olan", "oldugu", "falan", "filan", "vs", "vb",
            "vesaire", "tamamen", "katiyen", "suan", "simdiye", "kadar", "itibariyle",
            "sey", "seyi", "turden", "tarzi", "gibisinden", "ozellikle", "kesinkes", "maalesef", "cok",
            "satilik", "aracimiz*", "arac*", "oto", "otomobil*", "islem*", "durum*", "kabul",
            "edil*", "yapil*", "tescil*", "talep*", "hasarli", "kazali",
        ]
    )
    # Positive predicates close the clause ('rötuş var, başka işlem yok' keeps the hit); the
    # next token is still checked ('mevcut değil' negates, 'var mı' is a question).
    closers: list[str] = Field(
        default_factory=lambda: ["var", "vardir", "vardi", "mevcut", "mevcuttur", "bulunmaktadir", "bulunuyor",
                                 "bulunmakta"]
    )
    # Groups whose hits are dropped (not kept as info) when a negation is only indirect: a false
    # scam alarm hides a good car ('kapora talep edilmez' is a warning, not a request).
    strict_groups: list[str] = Field(default_factory=lambda: ["scam_decisive", "scam_soft", "price_bait"])
    but_words: list[str] = Field(default_factory=lambda: ["ama", "fakat", "ancak", "lakin", "oysa", "halbuki"])
    pre_negators: list[str] = Field(default_factory=lambda: ["ne"])
    question_particles: list[str] = Field(
        default_factory=lambda: [
            "mi", "mu", "midir", "mudur", "miydi", "muydu", "misiniz", "musunuz", "misin", "musun", "miyiz",
            "muyuz", "miymis", "muymus",
        ]
    )
    conditional_words: list[str] = Field(
        default_factory=lambda: ["halinde", "durumunda", "takdirde", "taktirde", "eger", "sartiyla", "olsa",
                                 "ise", "iseniz", "isen"]
    )
    # Conditional verb endings: 'varsa', 'çıkarsa', 'olursa', 'çıkmışsa' (not 'kasa', 'masa');
    # counterfactuals 'olsaydı', 'bilseydim'.
    conditional_patterns: list[str] = Field(
        default_factory=lambda: [r"^.+(?:[aeiou]r|var|yok|yor|mis|mus|di|du|ecek|acak)s[ae]$", r"^.+s[ae]yd[iu]"]
    )
    hedges: list[str] = Field(
        default_factory=lambda: [
            "gibi", "olabilir", "olabilmekte", "sanirim", "galiba", "muhtemelen", "olasi", "ihtimal",
            "ihtimali", "suphe*", "denildi", "soylendi", "soyleniyor", "duydum", "deniyor", "denmis*",
            "gorunuyor", "goruluyor", "gorunmekte", "iddia*",
        ]
    )
    # Generic statements about *other* cars right after a hit ('LPG'li araçlarımız da var',
    # 'tavanı boyalı araçlara dikkat', 'pert kayıtlı araç almak isteyenler'): the hit is neutral.
    generic_words: list[str] = Field(
        default_factory=lambda: ["araclar*", "arabalar*", "otomobiller*", "modeller*", "vasitalar*", "isteyen*",
                                 "arayan*", "dusunen*", "almak", "alacak*", "alim*", "alinir", "alinmaktadir",
                                 "aliyoruz", "aliniyor", "satin"]
    )
    # Participle plurals 'isteyenler', 'soranlar', 'düşünenlere' (those who ...).
    generic_patterns: list[str] = Field(default_factory=lambda: [r"^.+(?:y?an|y?en)l[ae]r(?:a|e|i|in|dan|den)?$"])
    # Generic-statement rule applies to record/damage/LPG groups only ('önce kapora alınır' stays a
    # deposit request).
    generic_groups: list[str] = Field(default_factory=lambda: list(_RECORD_AND_DAMAGE_GROUPS))
    trade_in_prefixes: list[str] = Field(default_factory=lambda: ["takas*"])
    trade_in_groups: list[str] = Field(default_factory=lambda: list(_RECORD_AND_DAMAGE_GROUPS))
    inquiry_words: list[str] = Field(default_factory=lambda: ["sorgu*", "kontrol*", "baktir*", "bakilabilir"])
    inquiry_groups: list[str] = Field(default_factory=lambda: list(_INQUIRY_GROUPS))
    # Negators that apply only to some groups ('ağır hasar kaydı temiz' yes, 'kaput boyalı, motor
    # temiz' no).
    scoped_negators: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "temiz*": ["heavy_damage", "flood_fire", "km_rollback", "legal", "structural", "otv_exempt",
                       "proxy_sale", "ma_plate"],
            "sifir": ["heavy_damage", "flood_fire", "legal"],
        }
    )
    abbreviations: list[str] = Field(
        default_factory=lambda: ["vs", "vb", "vd", "no", "sn", "ltd", "sti", "tel", "dr", "bkz", "yy", "mah", "cad", "sok"]
    )


class RuleOptions(_Ext):
    """Per-rule options keyed by rule id (``extensions.rule_options.<id>``)."""

    not_followed_by: list[str] = Field(default_factory=list)
    not_preceded_by: list[str] = Field(default_factory=list)
    neutral_words: list[str] = Field(default_factory=list)
    fact_sources: list[FactSource] | None = None
    fields: list[Literal["title", "description", "note", "other"]] | None = None
    # More facts for the same hit ('kaput ve tavan orijinal' -> hood and roof original).
    extra_facts: list[FactMapping] = Field(default_factory=list)


class MildHybridRule(_Ext):
    """Mild hybrids are manual unless an accept token is present (spec 5.3)."""

    makes: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    tokens: list[str] = Field(default_factory=list)
    requires: list[str] = Field(default_factory=list)
    label: str = "Hafif hibrit (manuel şanzıman)"


def _default_mild_hybrids() -> list[MildHybridRule]:
    return [
        MildHybridRule(makes=["Fiat"], models=["500", "panda"], requires=["hybrid", "hibrit"],
                       label="Fiat 500/Panda Hybrid (hafif hibrit, 6 ileri manuel)"),
        MildHybridRule(tokens=["shvs"], label="Suzuki SHVS (hafif hibrit, manuel)"),
        MildHybridRule(tokens=["mhev", "mild hybrid", "mild hibrit", "48v"], label="Hafif hibrit (mHEV/48V)"),
        MildHybridRule(makes=["Ford"], tokens=["ecoboost hybrid"], label="Ford EcoBoost Hybrid (mHEV, manuel)"),
    ]


class GearboxExtras(_Ext):
    """Gearbox helpers beyond :class:`~kelepir.config.schemas.GearboxTokens` (spec 5.3)."""

    uppercase_only: list[str] = Field(default_factory=lambda: ["AT", "A/T", "MM", "M/M", "M-M", "MT", "BMP"])
    semi_automatic: list[str] = Field(default_factory=lambda: ["yarı otomatik", "yarı-otomatik", "yariotomatik"])
    full_hybrid_tokens: list[str] = Field(default_factory=lambda: ["hybrid", "hibrit"])
    full_hybrid_makes: list[str] = Field(default_factory=lambda: ["Toyota", "Lexus"])
    full_hybrid_models: list[str] = Field(
        default_factory=lambda: ["corolla", "c-hr", "chr", "yaris", "auris", "prius", "rav4", "camry", "ct200h"]
    )
    mild_hybrid_manual: list[MildHybridRule] = Field(default_factory=_default_mild_hybrids)
    electric_fuels: list[str] = Field(default_factory=lambda: ["elektrik", "elektrikli", "electric"])
    hybrid_fuels: list[str] = Field(default_factory=lambda: ["hibrit", "hybrid", "benzin hibrit", "hibrit benzin"])
    manual_not_followed_by: list[str] = Field(
        default_factory=lambda: ["klima*", "koltuk*", "mod*", "ayar*", "vites modu", "katlan*", "park*", "el freni"]
    )
    # Context guards for short tokens in all-caps titles ('MESAJ AT', 'İLANA GÖZ AT', 'A/T lastik').
    token_not_preceded_by: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "AT": ["mesaj*", "sms", "dm", "whatsapp*", "wp", "telefon*", "bir", "göz", "yorum*", "teklif*", "ses*",
                   "adım*", "tur", "kafa", "imza*", "el", "gol", "puan", "fırsat*", "kaçırma*", "ilan*"],
        }
    )
    token_not_followed_by: dict[str, list[str]] = Field(
        default_factory=lambda: {"AT": ["lastik*", "jant*"], "A/T": ["lastik*", "jant*"]}
    )


class LpgExtras(_Ext):
    """LPG helpers beyond :class:`~kelepir.config.schemas.LpgConfig` (spec 5.4)."""

    weak_tokens: list[str] = Field(default_factory=lambda: ["lpg"])
    weak_suffixes: list[str] = Field(
        default_factory=lambda: ["e", "ye", "ya", "de", "den", "si", "i", "dir", "le", "yle", "li"]
    )
    weak_brands: list[str] = Field(default_factory=lambda: ["stag", "kme", "romano"])
    neutral_words: list[str] = Field(
        default_factory=lambda: [
            "uygun*", "takilabil*", "taktirilabil*", "donusturul*", "donusum*", "takmaya", "taktirmaya",
            "monte", "hazirlik*", "altyapi*", "dusunen*", "isteyen*", "dusunulebilir",
        ]
    )
    removal_words: list[str] = Field(
        default_factory=lambda: [
            "sokul*", "sokuldu", "sokturul*", "iptal*", "kaldiril*", "cikaril*", "cikartil*", "dusurul*", "silin*",
        ]
    )
    trim_fields: list[Literal["title", "package", "model", "description"]] = Field(
        default_factory=lambda: ["title", "package", "model"]
    )


class KeywordExtensions(_Ext):
    """``keywords.yaml: extensions``."""

    suffix_sets: dict[str, list[str]] = Field(default_factory=dict)
    context: ContextExtras = Field(default_factory=ContextExtras)
    rule_options: dict[str, RuleOptions] = Field(default_factory=dict)
    gearbox: GearboxExtras = Field(default_factory=GearboxExtras)
    lpg: LpgExtras = Field(default_factory=LpgExtras)


def parse_extensions(cfg: KeywordsFile) -> KeywordExtensions:
    """Parse ``cfg.extensions``; invalid content raises :class:`ConfigError` (Turkish message)."""
    try:
        return KeywordExtensions.model_validate(cfg.extensions or {})
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', 'geçersiz')}" for err in exc.errors()
        )
        raise ConfigError(f"config/keywords.yaml extensions geçersiz: {details}") from None


# --------------------------------------------------------------------------- word sets


def norm_word(word: str) -> str:
    """Folded matching form of a configured word ('LPG'li' -> 'lpgli', 'Değil' -> 'degil')."""
    return normalize_token(fold(word).strip())


@dataclass(frozen=True)
class WordSet:
    """Exact words plus ``*`` prefixes, compared against normalised tokens."""

    exact: frozenset[str]
    prefixes: tuple[str, ...]

    @classmethod
    def of(cls, words: Iterable[str]) -> WordSet:
        exact: set[str] = set()
        prefixes: list[str] = []
        for word in words:
            if not word or not word.strip():
                continue
            if word.strip().endswith("*"):
                prefix = norm_word(word.strip()[:-1])
                if prefix:
                    prefixes.append(prefix)
            else:
                exact.add(norm_word(word))
        return cls(frozenset(exact), tuple(sorted(set(prefixes), key=len, reverse=True)))

    def __contains__(self, token: object) -> bool:
        if not isinstance(token, str) or not token:
            return False
        return token in self.exact or any(token.startswith(p) for p in self.prefixes)

    def __bool__(self) -> bool:
        return bool(self.exact or self.prefixes)


EMPTY_WORDS = WordSet(frozenset(), ())
