"""Keyword engine additions from the 2026-11-29 review (B1, B2 safety net, minor 3, golden).

- ``Hit.truly_negated`` separates a real negation from a neutral context (question, condition,
  trade-in boilerplate), so a note can answer 'no' without a question doing it;
- ``KeywordEngine.note_facts``: record facts of user/seller notes (positive and negated);
- new rules: unsided body-panel safety net (F2, no fact), roof hail only with a roof word,
  hood hail, roof PDR fact, airbag/km seller claims, note-only fleet mention, 'hayırdır'.
"""

from __future__ import annotations

import pytest

from helpers_normalize import real_engine
from kelepir.core.enums import FactSource, LpgState, Severity
from kelepir.core.models import KeywordHit


def _hits(text: str, field: str = "description") -> list[KeywordHit]:
    engine = real_engine()
    if field == "note":
        return engine.scan(None, None, note=text)
    return engine.scan(None, text)


def _active(text: str, field: str = "description") -> dict[str, KeywordHit]:
    return {h.keyword_id: h for h in _hits(text, field) if h.active}


def _note(text: str, source: FactSource = FactSource.USER) -> dict[str, list[object]]:
    out: dict[str, list[object]] = {}
    for fact in real_engine().note_facts(text, source=source):
        out.setdefault(fact.field, []).append(fact.value)
    return out


# --------------------------------------------------------------------------- negation state


def test_truly_negated_vs_neutral() -> None:
    engine = real_engine()
    negated = engine.scan_detailed("LPG yok", "note")
    assert negated and all(h.truly_negated for h in negated if h.rule.group == "lpg")
    question = engine.scan_detailed("LPG var mı?", "note")
    assert all(not h.truly_negated for h in question)
    trade_in = engine.scan_detailed("LPG'li araçla takas yapılmaz", "note")
    assert trade_in and all(h.negated and not h.truly_negated for h in trade_in)


def test_hayirdir_is_a_negation_but_hayirli_is_not() -> None:
    assert _note("Ağır hasar kaydı hayırdır")["heavy_damage"] == [False]
    assert _note("LPG'li, hayırlı olsun")["lpg"] == [LpgState.PRESENT.value]


# --------------------------------------------------------------------------- note facts


@pytest.mark.parametrize(
    ("text", "field", "value"),
    [
        ("Ağır hasar kaydı: Hayır", "heavy_damage", False),
        ("ağır hasar: hayır", "heavy_damage", False),
        ("ağır hasar kaydı bulunmuyor", "heavy_damage", False),
        ("LPG bulunmuyor", "lpg", "none"),
        ("LPG'siz", "lpg", "none"),
        ("vekaletle satılmaz", "proxy_sale", False),
        ("taksi olarak kullanılmaz", "taxi_commercial", False),
        ("MA plakalı değil", "ma_plate", False),
        ("komple boyalı değil", "full_repaint", False),
        ("km düşürülmemiş", "km_rollback", False),
    ],
)
def test_note_negations(text: str, field: str, value: object) -> None:
    assert _note(text).get(field) == [value], (text, _note(text))


def test_note_lpg_none_only_for_note_like_sources() -> None:
    assert _note("LPG bulunmuyor", FactSource.SELLER_PHONE)["lpg"] == ["none"]
    assert "lpg" not in _note("LPG bulunmuyor", FactSource.LISTING)  # spec 5.4: needs fuel 'Benzin'


def test_note_facts_leave_damage_to_the_part_parser() -> None:
    assert "damage.hood" not in _note("kaput orijinal")
    assert "damage.hood" in {f.field for f in real_engine().note_facts("kaput orijinal", source=FactSource.USER,
                                                                         include_damage=True)}


def test_km_and_fleet_note_rules() -> None:
    assert _note("km düşürülmüş")["km_rollback"] == ["documented"]  # a note counts as documented
    assert "km_rollback" not in {f.field for f in real_engine().facts_from_hits(
        _hits("Km düşürülmüş olabilir, kontrol edin."), source=FactSource.LISTING)}
    assert _note("kiralıkmış")["fleet_rental"] == [True]
    assert _note("kiralık değil")["fleet_rental"] == [False]
    # the note-only rule never fires on listing text ('kiralık araç hizmeti' adverts)
    assert "kiralik_not" not in _active("Günlük kiralık araç hizmeti de veriyoruz.")


def test_airbag_and_km_seller_claims() -> None:
    assert _note("airbag sağlam")["airbag_deployed"] == [False]
    assert _note("hava yastıkları açılmamış")["airbag_deployed"] == [False]
    claim = _active("Km'si orijinaldir.")
    assert "km_orijinal" in claim and claim["km_orijinal"].severity is None
    assert "km_rollback" not in {f.field for f in real_engine().facts_from_hits(
        _hits("Km'si orijinaldir."), source=FactSource.LISTING)}


# --------------------------------------------------------------------------- B2 safety net


@pytest.mark.parametrize(
    "text",
    [
        "Arka çamurluk değişen.",
        "Çamurluk değişmiştir.",
        "Kapı değişen.",
        "Arka kapı değişen, fiyat ona göre.",
        "2 parça değişen var.",
        "Değişen parça var.",
        "Ön ve arka çamurluk değişti.",
    ],
)
def test_unsided_heavy_work_is_an_f2_question(text: str) -> None:
    hits = [h for h in _hits(text) if h.active and h.keyword_id in
            {"panel_degisen_belirsiz", "parca_degisen_belirsiz", "cok_parca_boyali"}]
    assert hits and all(h.severity is Severity.F2 and h.question for h in hits), text
    facts = real_engine().facts_from_hits(_hits(text), source=FactSource.LISTING)
    assert not [f for f in facts if f.field.startswith("damage.")]  # no fact: the parser decides parts


def test_five_or_more_painted_panels_in_text_hide_the_listing() -> None:
    """U15 (2026-11-30): '6 parça boyalı' = a largely painted body -> R (hidden), no part fact."""
    hits = [h for h in _hits("6 parça boyalı.") if h.active and h.keyword_id == "cok_parca_boyali"]
    assert hits and all(h.severity is Severity.R for h in hits)
    facts = real_engine().facts_from_hits(_hits("6 parça boyalı."), source=FactSource.LISTING)
    assert not [f for f in facts if f.field.startswith("damage.")]


@pytest.mark.parametrize(
    "text",
    [
        "Sağ arka çamurluk değişen.",       # sided: normalize.damage_text makes a fact
        "Sol kapılar değişen.",
        "Sol ön çamurluk, sol kapılar değişen.",
        "Bagaj kapısı değişen.",
        "Değişen parça yoktur, 2 parça lokal boyalı.",
        "Kapı değişen var mı?",
        "Kapı değişen araçlara dikkat edin.",
        "Kapı kolu değişti.",
        "4 parça boyalı.",                  # 3-4 painted is only F1 (damage table)
    ],
)
def test_safety_net_stays_quiet_when_not_needed(text: str) -> None:
    ids = {"panel_degisen_belirsiz", "parca_degisen_belirsiz", "cok_parca_boyali"}
    assert not [h for h in _hits(text) if h.active and h.keyword_id in ids], text


# --------------------------------------------------------------------------- roof / hood hail


def test_hail_without_roof_word_does_not_ask_about_the_roof() -> None:
    """Review minor 3 (golden 055): 'Kaputta dolu izi' must not raise a roof question."""
    hood = _active("Kaputta dolu izi var.")
    assert "kaput_dolu" in hood and hood["kaput_dolu"].severity is Severity.F2
    assert "dolu_mention" not in hood and "tavan_mention" not in hood
    assert "dolu_mention" not in _active("Bagajda dolu izi var.")
    assert "dolu_mention" in _active("Dolu hasarı var.")
    assert "tavan_mention" in _active("Tavanda dolu izi var.")


def test_roof_pdr_rule_gives_a_pdr_fact() -> None:
    hits = _hits("Tavanda boyasız göçük düzeltme var.")
    facts = real_engine().facts_from_hits(hits, source=FactSource.LISTING)
    assert [f.value for f in facts if f.field == "damage.roof"] == [{"status": "pdr", "microns": None}]
    assert not [h for h in hits if h.active and h.severity is Severity.R]
    assert "tavan_pdr" not in _active("Cam tavanda boyasız göçük düzeltme var.")
