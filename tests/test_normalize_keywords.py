"""normalize.keywords (spec 1.4, 5.5): matching, negation window, facts, config validation."""

from __future__ import annotations

from typing import Any

import pytest

from helpers_normalize import active, active_ids, real_engine, real_keywords
from kelepir.config.schemas import KeywordsFile
from kelepir.core.enums import FactSource, KeywordGroup, Severity
from kelepir.core.errors import ConfigError
from kelepir.normalize.keywords import KEYWORD_FACT_CONFIDENCE, KeywordEngine, compile_keywords

NEGATION = {
    "window_tokens": 4,
    "words": ["yok", "yoktur", "değil*", "hayır", "bulunmamaktadır", "olmayan"],
    "suffixes": ["sız", "siz", "suz", "süz", "mamış", "memiş", "madı", "medi", "maz", "mez", "mıyor", "miyor",
                 "mayan", "meyen", "mamakta", "mayın", "meyin"],
    "phrases": ["ile takas yapılmaz"],
}


def engine(groups: dict[str, Any], extensions: dict[str, Any] | None = None, **extra: Any) -> KeywordEngine:
    data = {"negation": NEGATION, "groups": groups, "extensions": extensions or {}, **extra}
    return compile_keywords(KeywordsFile.model_validate(data))


MINI = engine(
    {
        "heavy_damage": [
            {"id": "agir_kayitli", "phrases": ["ağır hasar kayıtlı", "ağır hasar kaydı var|mevcut"],
             "suffixes": ["@copula"], "severity": "R", "fact": {"field": "heavy_damage", "value": True}},
            {"id": "agir_mention", "phrases": ["ağır hasar"], "suffixes": ["i", "dir"], "severity": "F2",
             "question": "Ağır hasar kaydı var mı?"},
            {"id": "pert", "phrases": ["pert"], "suffixes": ["e", "ten"], "severity": "F2"},
        ],
        "lpg": [
            {"id": "lpg_var", "phrases": ["lpg'li", "lpg takılı", "eco-g"], "suffixes": ["@copula"], "severity": "R",
             "fact": {"field": "lpg", "value": "present"}},
            {"id": "lpg_mention", "phrases": ["lpg"], "suffixes": ["ye", "si"], "severity": "F2"},
        ],
        "hood": [
            {"id": "kaput_boyali", "phrases": ["kaput|kaputu boyalı"], "suffixes": ["@copula"], "severity": "R",
             "fact": {"field": "damage.hood", "value": {"status": "painted"}}},
        ],
        "flood_fire": [
            {"id": "yangin", "phrases": ["yangın"], "severity": "F2"},
        ],
        "scam_decisive": [
            {"id": "kapora_iste", "phrases": ["kapora gönderin"], "fact": {"field": "scam_signal", "value": "deposit_request"}},
            {"id": "noter_kapora", "phrases": ["noter onayı için kapora"], "fact": {"field": "scam_signal", "value": "notary_deposit"}},
        ],
        "motivated": [
            {"id": "acil", "phrases": ["acil satılık"], "fact": {"field": "motivated_signal", "value": "urgent"}},
        ],
        "negotiation_firm": [
            {"id": "pazarlik_yok", "phrases": ["pazarlık yok"], "negatable": False},
        ],
        "seller_claim": [
            {"id": "kaput_tavan", "phrases": ["kaput ve tavan orijinal"],
             "fact": {"field": "damage.hood", "value": {"status": "original"}}},
            {"id": "lpg_yok", "phrases": ["lpg yok"], "fact": {"field": "lpg", "value": "none"}},
        ],
    },
    {
        "suffix_sets": {"copula": ["dir", "dur", "tir", "tur"]},
        "rule_options": {
            "yangin": {"not_followed_by": ["tüp*"]},
            "kaput_boyali": {"not_preceded_by": ["arka"]},
            "kaput_tavan": {"extra_facts": [{"field": "damage.roof", "value": {"status": "original"}}]},
            "lpg_yok": {"fact_sources": ["user"]},
        },
    },
)


def scan(text: str, eng: KeywordEngine = MINI) -> dict[str, tuple[Severity | None, bool]]:
    return {h.keyword_id: (h.severity, h.negated) for h in eng.scan(None, text)}


# --------------------------------------------------------------------------- token boundaries


def test_never_raw_substrings() -> None:
    assert scan("Ekspertiz raporu mevcut, expertiz garantili.") == {}
    assert scan("pertinaks") == {}
    assert scan("Perte çıkmış") == {"pert": (Severity.F2, False)}


def test_suffixes_only_on_last_token() -> None:
    assert scan("Ağır hasar kayıtlıdır.")["agir_kayitli"] == (Severity.R, False)
    assert scan("Ağır hasarı var") == {"agir_mention": (Severity.F2, False)}
    assert scan("Ağır hasarlıdır") == {}  # 'lı' is not in the F2 rule's suffix list


def test_alternatives_and_hyphen_compact_form() -> None:
    assert scan("Kaputu boyalı")["kaput_boyali"] == (Severity.R, False)
    assert scan("Clio TCe ECO-G")["lpg_var"][0] is Severity.R
    assert scan("Clio TCe ECOG")["lpg_var"][0] is Severity.R


def test_phrase_tokens_need_soft_gaps() -> None:
    assert scan("Kaput: boyalı")["kaput_boyali"] == (Severity.R, False)
    assert scan("Orijinal: tavan, kaput. Boyalı: sol kapı.") == {}
    assert scan("Kaput,\nboyalı") == {}


# --------------------------------------------------------------------------- negation window


@pytest.mark.parametrize(
    "text",
    [
        "Ağır hasar kaydı var mı?",
        "Ağır hasar kayıtlı değildir.",
        "Ağır Hasar Kayıtlı: Hayır",
        "Ağır Hasar Kayıtlı\nHayır",
        "Ağır hasar kayıtlı çıkarsa iade.",
        "Ağır hasar kayıtlı olmayan araç",
        "Ağır hasar kayıtlı araçlarla takas yapılmaz.",
    ],
)
def test_r_phrase_negated_or_neutral(text: str) -> None:
    severity, negated = scan(text)["agir_kayitli"]
    assert severity is Severity.R and negated


def test_privative_suffix_negates() -> None:
    assert scan("LPG'siz araç")["lpg_mention"] == (Severity.F2, True)


def test_verb_negation_suffix() -> None:
    assert scan("Pert olmamıştır.")["pert"][1] is True
    assert scan("Yangın geçirmedi")["yangin"][1] is True


def test_indirect_negation_downgrades_r_drops_f2_keeps_info() -> None:
    assert scan("Kaput boyalı, değişen yok.")["kaput_boyali"] == (Severity.F2, False)
    assert scan("Pert, boya ve değişen yoktur.")["pert"] == (Severity.F2, True)
    assert scan("Acil satılık, tramer yok.")["acil"] == (None, False)


def test_strict_groups_drop_indirect_scam_hits() -> None:
    assert scan("Noter onayı için kapora talep edilmez.")["noter_kapora"][1] is True
    assert scan("Noter onayı için kapora istenirse dikkat, ödeme yapılmaz.")["noter_kapora"][1] is True
    assert scan("Kapora gönderin, yeriniz ayrılsın.")["kapora_iste"] == (None, False)


def test_lists_share_the_negation() -> None:
    hits = scan("Pert, ağır hasar ve LPG yoktur.")
    assert hits["pert"][1] and hits["agir_mention"][1]


def test_ne_ne_construction() -> None:
    hits = scan("Ne pert ne de ağır hasar kaydı vardır.")
    assert hits["pert"][1] and hits["agir_kayitli"][1]
    assert scan("Ne yazık ki ağır hasar kayıtlı.")["agir_kayitli"] == (Severity.R, False)


def test_but_words_and_sentence_end_stop_the_window() -> None:
    assert scan("Kaput boyalı ama tavan değişmedi.")["kaput_boyali"] == (Severity.R, False)
    assert scan("Ağır hasar kayıtlıdır. Boya yok.")["agir_kayitli"] == (Severity.R, False)
    assert scan("Ağır hasar kayıtlı vs. değildir")["agir_kayitli"][1] is True  # 'vs.' is not a sentence end


def test_positive_predicate_closes_the_clause() -> None:
    assert scan("Ağır hasar ve boya var, başka işlem yok")["agir_mention"] == (Severity.F2, False)
    assert scan("Ağır hasar kaydı mevcut değil")["agir_kayitli"][1] is True
    assert scan("Ağır hasar kaydı var mı")["agir_kayitli"][1] is True


def test_trade_in_context() -> None:
    assert scan("LPG'li araçlarla takas yapılmaz.")["lpg_var"][1] is True
    assert scan("LPG'li, hasarlı araçlarla takas yapılmaz.")["lpg_var"][1] is True
    assert scan("LPG'li araç, takas olur.")["lpg_var"] == (Severity.F2, False)
    assert scan("LPG ile takas yapılmaz")["lpg_mention"][1] is True


def test_hedge_downgrades_r() -> None:
    assert scan("Kaput boyalı gibi duruyor")["kaput_boyali"] == (Severity.F2, False)


def test_non_negatable_rule() -> None:
    assert scan("Son fiyat, pazarlık yok.")["pazarlik_yok"] == (None, False)


def test_rule_options_guards() -> None:
    assert scan("Yangın tüpü mevcut.") == {}
    assert scan("Arka kaput boyalı.") == {}


def test_overlap_longest_and_explicit_win() -> None:
    hits = MINI.scan(None, "Kaput ve tavan orijinal.")
    assert [h.keyword_id for h in hits] == ["kaput_tavan"]
    lpg = MINI.scan(None, "LPG yok.")
    assert active_ids(lpg) == {"lpg_yok"}


def test_offsets_and_fields() -> None:
    title = "TEMİZ ARAÇ AĞIR HASAR KAYITLI DEĞİL"
    description = "Açıklama: kaputu boyalıdır."
    hits = MINI.scan(title, description, note="pert")
    by_field = {h.field: h for h in hits}
    assert set(by_field) == {"title", "description", "note"}
    hood = by_field["description"]
    assert description[hood.start : hood.end] == hood.matched_text == "kaputu boyalıdır"
    assert by_field["title"].negated


# --------------------------------------------------------------------------- facts


def test_facts_from_hits() -> None:
    hits = MINI.scan("LPG'li", "Ağır hasar kayıtlıdır. Kaput ve tavan orijinal. Acil satılık.")
    facts = MINI.facts_from_hits(hits, source=FactSource.LISTING)
    by_field = {f.field: f for f in facts}
    assert by_field["heavy_damage"].value is True and by_field["heavy_damage"].evidence == "Ağır hasar kayıtlıdır"
    assert by_field["lpg"].value == "present"
    assert by_field["damage.hood"].value == {"status": "original", "microns": None}
    assert by_field["damage.roof"].value == {"status": "original", "microns": None}
    assert by_field["motivated_signal"].value == "urgent"
    assert all(f.source is FactSource.LISTING and f.confidence == KEYWORD_FACT_CONFIDENCE for f in facts)


def test_no_facts_for_negated_or_downgraded_hits() -> None:
    negated = MINI.scan(None, "Ağır hasar kayıtlı değildir.")
    assert MINI.facts_from_hits(negated, source=FactSource.LISTING) == []
    downgraded = MINI.scan(None, "Kaput boyalı, değişen yok.")
    assert active(downgraded) and MINI.facts_from_hits(downgraded, source=FactSource.LISTING) == []


def test_fact_sources_option() -> None:
    hits = MINI.scan(None, "LPG yok.")
    assert MINI.facts_from_hits(hits, source=FactSource.LISTING) == []
    assert MINI.facts_from_hits(hits, source=FactSource.USER)[0].value == "none"


def test_downgraded_hit_gets_a_question() -> None:
    hit = next(h for h in MINI.scan(None, "Kaput boyalı, değişen yok.") if h.keyword_id == "kaput_boyali")
    assert hit.question and "Kaput boyalı" in hit.question


# --------------------------------------------------------------------------- config validation


@pytest.mark.parametrize(
    ("groups", "extensions", "match"),
    [
        ({"x": [{"id": "a", "phrases": ["p"], "suffixes": ["@nope"]}]}, {}, "ek kümesi"),
        ({"x": [{"id": "a", "phrases": ["p"], "fact": {"field": "colour_x", "value": True}}]}, {}, "fact alanı"),
        ({"x": [{"id": "a", "phrases": ["p"], "fact": {"field": "damage.kaput", "value": {"status": "painted"}}}]},
         {}, "parça"),
        ({"x": [{"id": "a", "phrases": ["p"], "fact": {"field": "lpg", "value": "maybe"}}]}, {}, "lpg"),
        ({"x": [{"id": "a", "phrases": ["p"], "fact": {"field": "heavy_damage", "value": "yes"}}]}, {}, "true/false"),
        ({"x": [{"id": "a", "phrases": ["p"]}]}, {"rule_options": {"b": {}}}, "bilinmeyen kural"),
        ({"x": [{"id": "a", "phrases": ["p"]}]}, {"bogus": 1}, "extensions"),
        ({"x": [{"id": "a", "phrases": ["  "]}]}, {}, "boş"),
    ],
)
def test_config_errors(groups: dict[str, Any], extensions: dict[str, Any], match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        engine(groups, extensions)


# --------------------------------------------------------------------------- shipped keywords.yaml


def test_real_config_compiles_and_uses_canonical_groups() -> None:
    eng = real_engine()
    groups = set(real_keywords().groups)
    assert groups <= {g.value for g in KeywordGroup}
    for needed in ("heavy_damage", "flood_fire", "lpg", "lpg_removed", "taxi_commercial", "ma_plate", "otv_exempt",
                   "proxy_sale", "scam_decisive", "scam_soft", "motivated", "negotiation_firm"):
        assert needed in groups
    assert isinstance(eng, KeywordEngine)


def test_real_config_r_rules_are_explicit() -> None:
    """R only for multi-word positive phrases or unambiguous single tokens (spec 5.5)."""
    single_token_r = {"lpg_var"}  # 'LPG'li', brand names, 'otogaz', 'ECO-G'
    for group, rules in real_keywords().groups.items():
        for rule in rules:
            if rule.severity is not Severity.R or rule.id in single_token_r:
                continue
            for phrase in rule.phrases:
                assert len(phrase.split()) >= 2 or phrase.replace("'", "").endswith("siz"), (group, rule.id, phrase)


@pytest.mark.parametrize(
    "text",
    ["ağır hasar kaydı yoktur", "LPG yoktur", "ekspertiz raporu var", "Selçuklu'da", "direksiyon simidi",
     "direkt sahibinden", "şasi no ile sorgulayın", "bireysel kullanım"],
)
def test_spec_no_r_examples(text: str) -> None:
    hits = real_engine().scan(None, text)
    assert not any(h.active and h.severity is Severity.R for h in hits)


@pytest.mark.parametrize("text", ["pert kayıtlı", "çekme belgeli", "ağır hasar kayıtlıdır", "sel hasarlı"])
def test_spec_r_examples(text: str) -> None:
    hits = real_engine().scan(None, text)
    assert any(h.active and h.severity is Severity.R for h in hits)
