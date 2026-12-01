"""U24 'AI karar verir' and U25 İnceleme in rules.decision.evaluate (decisions.md, user decisions of
2026-11-30 evening) with a fake AI decision (no claude call anywhere)."""

from __future__ import annotations

import pytest

from helpers_rules import (
    cash_price,
    clean_facts,
    context,
    diagram,
    dp,
    kw,
    make_listing,
    real_materials,
    real_rules,
    real_settings,
    with_parts,
)
from kelepir.config.loader import load_models
from kelepir.core.enums import Category, Delivery, FactSource, KeywordGroup, Part, PartStatus, Stage, Tier
from kelepir.core.models import Fact, FactSheet, ModelMatch
from kelepir.rules.decision import TIER_NOT_CHEAP_TEXT, evaluate
from kelepir.rules.verdict import (
    ai_details,
    ai_short_reason,
    hidden_reason,
    inceleme_reason,
    is_ai_outage,
    is_ai_pending,
    is_hidden,
    is_inceleme,
    verdict_label,
)
from helpers_rules import CONFIG_DIR

SETTINGS = real_settings()
RULES = real_rules()
MATERIALS = real_materials()
CATALOG = load_models(cfg_dir=CONFIG_DIR)


def _ev(ctx):  # type: ignore[no-untyped-def]
    return evaluate(ctx, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=CATALOG)


def _ai(verdict: str, short: str = "Temiz, fiyatı değerinin altında; ekspertizle alınır.", **extra):  # type: ignore[no-untyped-def]
    details = {"why": ["kaput ve tavan orijinal"], "checks": ["podye ve direkler"], "opening": 1_080_000,
               "target": 1_110_000, "ceiling": 1_140_000,
               "questions": ["Ekspertiz raporu var mı?", "Tramer kaydı ne kadar?"]}
    return {"verdict": verdict, "short_reason": short, "strong": extra.pop("strong", False),
            "details": extra.pop("details", details), **extra}


# --------------------------------------------------------------------------- provisional verdict


def test_rule_clear_car_waits_for_the_ai_as_ara() -> None:
    """U24 point 2: inside the band the provisional verdict is 📞 ARA '🤖 AI değerlendiriyor', also for
    a car the rules alone would call ✅ (r -14.8 %, ⭐ band)."""
    ev = _ev(context())
    assert ev.category is Category.ARA and ev.rule_row == 6 and ev.scores.extra["rule_category"] == "ALINIR"
    assert is_ai_pending(ev) and ev.scores.extra["authority"] == "yz" and ev.delivery is Delivery.SILENT
    assert ev.reasons[0].code == "yz_bekleniyor" and "🤖 AI değerlendiriyor" in ev.reasons[0].message
    assert ev.scores.extra["offer"]["opening"] == 1_115_000 and verdict_label(ev) == "📞 ARA"
    assert not ev.scores.extra["firsat"]


def test_expensive_car_is_never_rejected_for_its_price() -> None:
    """'1.300.000 bile olsa neden direk eliyorsun, belki adam indirecek': r +15 % is 📞, not ❌."""
    ev = _ev(context(listing=make_listing(price=cash_price(1_290_000)), p50=1_120_000))
    assert ev.rule_row == 10 and ev.scores.extra["rule_category"] == "ALINMAZ"
    assert ev.category is Category.ARA and is_ai_pending(ev) and not is_hidden(ev)
    assert not any(r.code in ("pahali", "butce_disi") for r in ev.reasons)
    assert any(r.code == "fiyat_bilgi" and "üstünde" in r.message for r in ev.reasons)


def test_placeholder_price_of_an_automatic_listing_is_asked_not_rejected() -> None:
    from kelepir.core.enums import PriceStatus

    listing = make_listing(price=cash_price(None, PriceStatus.PLACEHOLDER, amount=999_999))
    ev = _ev(context(listing=listing, user_sent=False))
    assert ev.rule_row == 2 and ev.category is Category.ARA and is_ai_pending(ev)
    assert any(q.code == "soru_nakit_fiyat" for q in ev.questions)


# --------------------------------------------------------------------------- the AI decides


def test_ai_alinir_becomes_the_category_with_its_details() -> None:
    ev = _ev(context(listing=make_listing(price=cash_price(1_140_000)), p50=1_190_000, stage=Stage.DEEP,
                     ai_decision=_ai("ALINIR")))
    assert ev.category is Category.ALINIR and ev.ai_category is Category.ALINIR and ev.delivery is Delivery.LOUD
    assert ev.scores.extra["authority"] == "yz" and not is_ai_pending(ev)
    assert ai_short_reason(ev) == "Temiz, fiyatı değerinin altında; ekspertizle alınır."
    assert ev.reasons[0].code == "yz_karari" and ev.reasons[0].message == ai_short_reason(ev)
    assert [q.code for q in ev.questions[:2]] == ["soru_yz_1", "soru_yz_2"]
    details = ai_details(ev)
    assert details is not None and details["opening"] == 1_080_000
    offer = ev.scores.extra["offer"]  # the AI's açılış / hedef / son sınır are the offer shown
    assert offer["opening"] == 1_080_000 and offer["target"] == 1_110_000 and offer["ceiling"] == 1_140_000


def test_ai_alinmaz_shows_only_its_short_reason() -> None:
    short = "Bu km'de debriyaj ve DPF masrafı yaklaşıyor. Fiyat bu yüzden yüksek kalıyor."
    ev = _ev(context(stage=Stage.DEEP, ai_decision=_ai("ALINMAZ", short)))
    assert ev.category is Category.ALINMAZ and not is_hidden(ev) and ev.delivery is Delivery.SILENT
    assert [r.message for r in ev.reasons] == [short] and not ev.questions
    assert ai_details(ev) is None  # details only for ALINIR/ARA


def test_ai_cannot_unhide_a_hard_rule_car() -> None:
    for status in (PartStatus.PAINTED, PartStatus.LOCAL_PAINTED, PartStatus.PUTTY, PartStatus.REPLACED):
        ev = _ev(context(facts=clean_facts(damage=diagram(hood=status)), stage=Stage.DEEP,
                         ai_decision=_ai("ALINIR")))
        assert ev.category is Category.ALINMAZ and is_hidden(ev), status
        assert ev.scores.extra["authority"] == "kural" and ev.scores.extra["ai"] is None
    roof = _ev(context(facts=clean_facts(damage=diagram(roof=PartStatus.LOCAL_PAINTED)), ai_decision=_ai("ALINIR")))
    assert is_hidden(roof)


def test_paintless_dent_repair_on_hood_and_roof_is_no_hide() -> None:
    ev = _ev(context(facts=clean_facts(damage=diagram(hood=PartStatus.PDR, roof=PartStatus.PDR))))
    assert not is_hidden(ev) and is_ai_pending(ev)


def test_ai_scam_verdict_hides() -> None:
    ev = _ev(context(stage=Stage.DEEP, ai_decision=_ai("DOLANDIRICILIK", "Kapora istiyor.")))
    assert ev.category is Category.DOLANDIRICILIK


# --------------------------------------------------------------------------- outage


def test_outage_shows_a_rule_clear_alinir_and_keeps_the_rest_pending() -> None:
    clear = _ev(context(ai_outage=True))
    assert clear.category is Category.ALINIR and is_ai_outage(clear) and clear.delivery is Delivery.LOUD
    assert clear.reasons[0].code == "yz_yapilamadi_kural"
    ara = _ev(context(listing=make_listing(price=cash_price(1_290_000)), p50=1_120_000, ai_outage=True))
    assert ara.category is Category.ARA and is_ai_pending(ara) and not is_ai_outage(ara)
    assert "yapılamıyor" in ara.reasons[0].message


# --------------------------------------------------------------------------- hard rules that stay


def test_favourite_km_ceiling_stays_a_visible_alinmaz() -> None:
    match = ModelMatch(family_key="megane4_13tce", tier=Tier.P1, make="Renault", model="Megane")
    listing = make_listing(make="Renault", model="Megane", title="Renault Megane", engine_text=None, package_text=None,
                           fuel="Benzin", km=190_000, price=cash_price(980_000), family_key="megane4_13tce")
    ev = _ev(context(listing=listing, match=match, p50=1_150_000, ai_decision=_ai("ALINIR")))
    assert ev.category is Category.ALINMAZ and ev.reasons[0].code == "km_cok_yuksek" and not is_hidden(ev)
    assert len(ev.reasons) == 1 and ev.scores.extra["authority"] == "kural"


def test_row_level_listing_still_waits_for_its_page() -> None:
    ev = _ev(context(facts=FactSheet(), row_level=True, user_sent=False))
    assert ev.rule_row == 5 and ev.scores.extra["pending_detail"] is True and not is_ai_pending(ev)


# --------------------------------------------------------------------------- P3/P4 only when very cheap


def _p4(price: int, p50: int):  # type: ignore[no-untyped-def]
    listing = make_listing(make="Opel", model="Grandland X", title="Opel Grandland X 1.5 Turbo AT8", engine_text="1.5",
                           package_text=None, fuel="Dizel", family_key=None, price=cash_price(price))
    match = ModelMatch(tier=Tier.P4, make="Opel", model="Grandland X")
    return _ev(context(listing=listing, match=match, tier=Tier.P4, p50=p50))


def test_off_list_model_that_is_not_very_cheap_is_hidden() -> None:
    """Round-5 rule (server: 'Opel Grandland X 1.5 Turbo AT8 2021 → ALINMAZ P4'): never a visible ❌,
    never sent to the AI - hidden on Elenenler."""
    ev = _p4(1_150_000, 1_250_000)  # r -8 %: not under the P3/P4 ✅ edge (-15 %)
    assert is_hidden(ev) and ev.category is Category.ALINMAZ and not is_ai_pending(ev)
    assert hidden_reason(ev).startswith(TIER_NOT_CHEAP_TEXT)
    assert _p4(1_150_000, None).scores.extra["hidden"] is True  # no market value: not proven cheap


def test_off_list_model_that_is_very_cheap_goes_to_the_ai() -> None:
    ev = _p4(1_000_000, 1_250_000)  # r -20 %
    assert not is_hidden(ev) and is_ai_pending(ev) and ev.category is Category.ARA


# --------------------------------------------------------------------------- U25 İnceleme


@pytest.mark.parametrize(
    ("parts", "reason"),
    [
        ({"front_left_fender": PartStatus.REPLACED}, "sol ön çamurluk değişen"),
        ({"front_right_fender": PartStatus.UNKNOWN}, "sağ ön çamurluk: durum belirtilmemiş"),
        ({"hood": PartStatus.UNKNOWN}, "kaput: durum belirtilmemiş"),
        ({"roof": PartStatus.UNKNOWN}, "tavan: durum belirtilmemiş"),
    ],
)
def test_inceleme_triggers_on_the_diagram(parts: dict, reason: str) -> None:
    ev = _ev(context(facts=clean_facts(damage=diagram(**parts)), ai_decision=_ai("ALINIR")))
    assert ev.category is Category.ARA and is_inceleme(ev) and reason in inceleme_reason(ev)
    assert ev.scores.extra["authority"] == "inceleme" and verdict_label(ev) == "🔍 İnceleme"
    assert ev.delivery is Delivery.SILENT and ev.scores.extra["ai"]["verdict"] == "ALINIR"  # advisory only


@pytest.mark.parametrize("part", [Part.A_PILLAR_LEFT, Part.B_PILLAR_RIGHT, Part.C_PILLAR_LEFT, Part.PODYE_LEFT,
                                  Part.SILL_RIGHT])
def test_local_paint_on_pillar_podye_or_sill_is_inceleme(part: Part) -> None:
    ev = _ev(context(facts=clean_facts(damage=with_parts(diagram(), dp(part, PartStatus.LOCAL_PAINTED)))))
    assert not is_hidden(ev) and is_inceleme(ev) and "lokal boyalı" in inceleme_reason(ev)


@pytest.mark.parametrize("status", [PartStatus.PAINTED, PartStatus.REPLACED, PartStatus.WELDED])
def test_other_pillar_work_stays_hidden(status: PartStatus) -> None:
    ev = _ev(context(facts=clean_facts(damage=with_parts(diagram(), dp(Part.A_PILLAR_LEFT, status)))))
    assert is_hidden(ev)


def test_contradictory_sources_and_a_clean_claim_are_inceleme() -> None:
    listing_says = Fact.damage(Part.FRONT_LEFT_FENDER, PartStatus.ORIGINAL, source=FactSource.LISTING)
    report_says = Fact.damage(Part.FRONT_LEFT_FENDER, PartStatus.PAINTED, source=FactSource.REPORT)
    facts = clean_facts(damage=diagram(front_left_fender=PartStatus.PAINTED),
                        provenance={"damage.front_left_fender": [listing_says, report_says]})
    ev = _ev(context(facts=facts))
    assert is_inceleme(ev) and "çelişiyor" in inceleme_reason(ev)
    claim = kw(KeywordGroup.SELLER_CLAIM, "hatasiz_boyasiz", "hatasız")
    painted = clean_facts(damage=diagram(front_right_fender=PartStatus.PAINTED))
    claimed = _ev(context(facts=painted, keyword_hits=[claim]))
    assert is_inceleme(claimed) and "hatasız" in inceleme_reason(claimed)
    assert not is_inceleme(_ev(context(facts=painted)))  # a painted front fender alone is fine (U25)


def test_paint_vs_replaced_and_other_part_conflicts_are_inceleme() -> None:
    """Round 5: contradiction between sources -> İnceleme, never a silent pick of the worst reading."""
    painted = Fact.damage(Part.FRONT_RIGHT_FENDER, PartStatus.PAINTED, source=FactSource.LISTING)
    replaced = Fact.damage(Part.FRONT_RIGHT_FENDER, PartStatus.REPLACED, source=FactSource.REPORT)
    fender = clean_facts(damage=diagram(front_right_fender=PartStatus.REPLACED),
                         provenance={"damage.front_right_fender": [painted, replaced]})
    ev = _ev(context(facts=fender))
    assert is_inceleme(ev) and "kaynaklar çelişiyor (boyalı ve değişen)" in inceleme_reason(ev)
    # a trunk lid 'orijinal' on the diagram but 'boyalı' in the page's list (A vs F1): İnceleme
    trunk_listed = Fact.damage(Part.TRUNK_LID, PartStatus.PAINTED, source=FactSource.LISTING)
    trunk = clean_facts(damage=diagram(trunk_lid=PartStatus.ORIGINAL),
                        provenance={"damage.trunk_lid": [trunk_listed]})
    trunk_ev = _ev(context(facts=trunk))
    assert is_inceleme(trunk_ev) and "bagaj kapağı: kaynaklar çelişiyor" in inceleme_reason(trunk_ev)
    # a door painted vs replaced is A either way: no conflict worth the user's time
    door_painted = Fact.damage(Part.REAR_LEFT_DOOR, PartStatus.PAINTED, source=FactSource.LISTING)
    door = clean_facts(damage=diagram(rear_left_door=PartStatus.REPLACED),
                       provenance={"damage.rear_left_door": [door_painted]})
    assert not is_inceleme(_ev(context(facts=door)))


def test_ai_incele_hands_the_car_to_the_user() -> None:
    ev = _ev(context(stage=Stage.DEEP, ai_decision=_ai("INCELE", "Fotoğraflarda sol podye ezik görünüyor.")))
    assert ev.category is Category.ARA and ev.ai_category is Category.ARA and is_inceleme(ev)
    assert ev.scores.extra["inceleme"] == {"reason": "Fotoğraflarda sol podye ezik görünüyor.", "source": "yz"}


def test_rules_only_view_keeps_the_decision_list() -> None:
    ev = evaluate(context(), settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=CATALOG, rules_only=True)
    assert ev.category is Category.ALINIR and ev.scores.extra["authority"] == "kural"
