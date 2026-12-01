"""Scam (spec 6.4), motivated seller (spec 6.4) and resale ease (spec 6.5) scores."""

from __future__ import annotations

from datetime import date, timedelta

from helpers_rules import AS_OF, kw, make_listing, real_rules

from kelepir.core.enums import FactSource, GearboxClass, KeywordGroup, Severity
from kelepir.core.models import Fact, FactSheet, Observation
from kelepir.rules._config import rules_extensions
from kelepir.rules.damage import DamageAssessment
from kelepir.rules.motivated import assess_motivated, count_price_cuts
from kelepir.rules.resale import assess_resale
from kelepir.rules.scam import VERY_CHEAP_BANNER, assess_scam
from kelepir.rules.tramer import TramerAssessment

RULES = real_rules()
EXT = rules_extensions(RULES)


def _scam(facts: FactSheet | None = None, hits=(), r: float | None = None):  # type: ignore[no-untyped-def]
    return assess_scam(make_listing(), facts or FactSheet(), list(hits), r=r, very_cheap_r=-0.25, rules=RULES.scam)


# --------------------------------------------------------------------------- scam


def test_one_decisive_signal_is_high() -> None:
    result = _scam(FactSheet(scam_signals=["deposit_request"]))
    assert result.level == "high" and result.decisive == ["deposit_request"]
    assert result.signals_tr() == ["kapora / ön ödeme isteniyor"]


def test_two_soft_signals_are_high_one_is_medium() -> None:
    soft = [kw(KeywordGroup.SCAM_SOFT, "whatsapp_only", "sadece whatsapp"),
            kw(KeywordGroup.SCAM_SOFT, "dont_negotiate", "fiyat konuşmayın")]
    assert _scam(hits=soft).level == "high"
    assert _scam(hits=soft[:1]).level == "medium"


def test_negated_hits_and_low_price_alone_do_not_score() -> None:
    negated = kw(KeywordGroup.SCAM_DECISIVE, "kapora", "kapora istemiyoruz", negated=True)
    result = _scam(hits=[negated], r=-0.40)
    assert result.level == "low" and result.score == 0
    assert result.banner == VERY_CHEAP_BANNER  # low price only produces a banner
    assert _scam(r=-0.20).banner is None


def test_signals_are_counted_once_and_free_text_is_soft() -> None:
    facts = FactSheet(scam_signals=["deposit_request", "Deposit_Request", "satıcı yurt dışında"])
    hits = [kw(KeywordGroup.SCAM_DECISIVE, "deposit_request", "kapora gönderin")]
    result = _scam(facts, hits)
    assert result.decisive == ["deposit_request"] and result.soft == ["satici yurt disinda"]
    assert result.score == 1.5


def test_hit_and_its_own_fact_count_once() -> None:
    """normalize may emit both a keyword hit and a scam_signal fact (evidence = matched text)."""
    fact = Fact(field="scam_signal", value="whatsapp_only", source=FactSource.LISTING, evidence="Sadece WhatsApp")
    facts = FactSheet(scam_signals=["whatsapp_only"], provenance={"scam_signal": [fact]})
    hit = kw(KeywordGroup.SCAM_SOFT, "sadece_whatsapp", "sadece whatsapp")
    result = _scam(facts, [hit])
    assert result.soft == ["whatsapp_only"] and result.level == "medium"  # not two soft signals -> not high


# --------------------------------------------------------------------------- motivated


def _obs(day: int, price: int | None) -> Observation:
    return Observation(listing_id=1, observed_at=AS_OF - timedelta(days=day), price_cash=price, channel="imap")


def test_motivated_cues_and_firm_price() -> None:
    hits = [kw(KeywordGroup.MOTIVATED, "acil", "acil satılık"), kw(KeywordGroup.MOTIVATED, "tayin", "tayin nedeniyle"),
            kw(KeywordGroup.NEGOTIATION_FIRM, "son_fiyat", "son fiyattır"),
            kw(KeywordGroup.MOTIVATED, "borc", "borç", negated=True)]
    result = assess_motivated(make_listing(), FactSheet(), hits, [], rules=RULES.motivated, as_of=AS_OF)
    assert result.signals == ["acil", "tayin"] and result.score == 2.0 and result.firm_price
    assert result.signals_tr() == ["acil satış", "tayin"]


def test_price_cuts_long_listing_and_relisting() -> None:
    history = [_obs(40, 1_300_000), _obs(20, 1_250_000), _obs(10, 1_260_000), _obs(2, 1_200_000)]
    assert count_price_cuts(history) == 2
    listing = make_listing(extra={"relisted": True})
    result = assess_motivated(listing, FactSheet(motivated_signals=["nakit ihtiyacı"]), [], history,
                              rules=RULES.motivated, options=EXT.motivated, as_of=AS_OF)
    assert {"nakit_ihtiyaci", "relisted", "long_listed", "price_cut"} <= set(result.signals)
    assert result.price_cuts == 2 and result.days_listed == 40
    assert result.score == 1.0 + 1.0 + 0.5 + 0.5 * 2


def test_listing_date_drives_days_listed() -> None:
    listing = make_listing(listing_date=(AS_OF - timedelta(days=35)).date())
    result = assess_motivated(listing, FactSheet(), [], [], rules=RULES.motivated, as_of=AS_OF)
    assert "long_listed" in result.signals
    fresh = make_listing(listing_date=date(2026, 12, 1))
    assert "long_listed" not in assess_motivated(fresh, FactSheet(), [], [], rules=RULES.motivated,
                                                 as_of=AS_OF).signals


# --------------------------------------------------------------------------- resale


def _resale(listing=None, facts=None, damage=None, tramer=None, liquidity=None):  # type: ignore[no-untyped-def]
    return assess_resale(listing or make_listing(), facts or FactSheet(), damage or DamageAssessment(),
                         tramer or TramerAssessment(), None, liquidity=liquidity, rules=RULES.resale,
                         options=EXT.resale)


def test_clean_liquid_car_is_easy() -> None:
    result = _resale(make_listing(km=60_000), liquidity="very_high")
    assert result.level == "kolay" and result.line == "Satış: kolay"


def test_damaged_high_km_car_is_hard_with_blockers() -> None:
    damage = DamageAssessment(painted_count=4, replaced_count=1)
    tramer = TramerAssessment(known=True, ratio_low=0.15, ratio_high=0.15, severity=Severity.F2)
    result = _resale(make_listing(km=160_000, color="Sarı"), damage=damage, tramer=tramer, liquidity="medium")
    assert result.level == "zor"
    assert "yüksek tramer (%15)" in result.blockers and "4 boyalı parça" in result.blockers
    assert "1 değişen parça" in result.blockers and "az tercih edilen renk (Sarı)" in result.blockers
    assert any(b.startswith("satışta km çok yüksek") for b in result.blockers)
    assert result.line.startswith("Satış: zor — engeller: ")


def test_resale_middle_band_and_gearbox() -> None:
    result = _resale(make_listing(km=90_000, gearbox_class=GearboxClass.DCT_DRY), liquidity="high",
                     facts=FactSheet(fleet_rental=True))
    assert result.level == "orta"
    assert result.blockers == ["filo/kiralık geçmişi", "kuru çift kavramalı şanzıman"]
