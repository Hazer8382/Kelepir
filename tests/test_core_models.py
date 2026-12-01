"""Shared pydantic models: validation rules and JSON round trips."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from kelepir.core.enums import (
    Category,
    Channel,
    Confidence,
    Delivery,
    FactSource,
    FilterStep,
    ListingSource,
    Part,
    PartStatus,
    PriceStatus,
    Severity,
    Stage,
    Tier,
    Visibility,
)
from kelepir.core.models import (
    DamagePart,
    Evaluation,
    Fact,
    FactSheet,
    FairValue,
    FilterResult,
    Listing,
    Negotiation,
    PriceInfo,
    Question,
    RawInput,
    RawListing,
    Reason,
    Scenario,
    Scores,
    TramerInfo,
    TramerRecord,
    canonical_json,
    damage_field,
    dumps,
    loads,
    parse_damage_field,
)
from kelepir.core.timeutil import to_tr


def _listing(**kwargs: object) -> Listing:
    base: dict[str, object] = {
        "source": ListingSource.SAHIBINDEN,
        "source_listing_id": "1234567890",
        "visibility": Visibility.USER_SUBMITTED,
    }
    base.update(kwargs)
    return Listing(**base)  # type: ignore[arg-type]


def test_dumps_handles_special_types_and_turkish() -> None:
    dt = to_tr(datetime(2026, 11, 29, 10, 15))
    text = dumps(
        {"when": dt, "day": date(2026, 12, 1), "cat": Category.ARA, "path": Path("a/b.png"),
         "set": {"b", "a"}, "msg": "kaput boyalı", "model": Reason(code="x", message="ğüşiöç")}
    )
    data = loads(text)
    assert data["when"] == "2026-11-29T10:15:00.000000+03:00"
    assert data["day"] == "2026-12-01"
    assert data["cat"] == "ARA"
    assert data["path"].replace("\\", "/") == "a/b.png"
    assert data["set"] == ["a", "b"]
    assert "kaput boyalı" in text  # ensure_ascii=False
    assert data["model"]["message"] == "ğüşiöç"
    assert loads(None) is None and loads("") is None


def test_canonical_json_is_order_independent() -> None:
    assert canonical_json({"b": 1, "a": [2, 1]}) == canonical_json({"a": [2, 1], "b": 1})


def test_damage_field_helpers() -> None:
    assert damage_field(Part.HOOD) == "damage.hood"
    assert parse_damage_field("damage.front_left_door") is Part.FRONT_LEFT_DOOR
    assert parse_damage_field("damage.nope") is None
    assert parse_damage_field("heavy_damage") is None


def test_fact_damage_round_trip() -> None:
    fact = Fact.damage(Part.HOOD, PartStatus.PAINTED, source=FactSource.REPORT, microns=260, evidence="sayfa 3")
    assert fact.field == "damage.hood"
    assert fact.value == {"status": "painted", "microns": 260}
    dp = fact.as_damage_part()
    assert dp == DamagePart(part=Part.HOOD, status=PartStatus.PAINTED, microns=260,
                            source=FactSource.REPORT, confidence=1.0, evidence="sayfa 3")
    assert Fact(field="heavy_damage", value=True, source=FactSource.LISTING).as_damage_part() is None
    assert Fact.from_json(fact.to_json()) == fact


def test_fact_confidence_bounds() -> None:
    with pytest.raises(ValidationError):
        Fact(field="lpg", value="present", source=FactSource.PHOTO, confidence=1.5)


def test_tramer_known_total() -> None:
    assert TramerInfo().known_total is None
    assert TramerInfo(declared_none=True).known_total == 0
    assert TramerInfo(total_tl=18500).known_total == 18500
    info = TramerInfo(records=[TramerRecord(amount_tl=12000, year=2023), TramerRecord(amount_tl=3000)])
    assert info.known_total == 15000


def test_listing_strict_fields_and_label() -> None:
    listing = _listing(model="Corolla", engine_text="1.8 Hybrid", model_year=2020)
    assert listing.car_label == "Corolla 1.8 Hybrid 2020"
    assert _listing().car_label == "Araç"
    with pytest.raises(ValidationError):
        _listing(modle="Corolla")  # unknown field
    with pytest.raises(ValidationError):
        _listing(source_listing_id="")
    with pytest.raises(ValidationError):
        _listing(km=-5)


def test_listing_json_round_trip() -> None:
    listing = _listing(
        make="Toyota", model="Corolla", km=148000, price=PriceInfo(raw="1.199.000 TL", status=PriceStatus.NAKIT,
                                                                   amount=1199000, cash=1199000),
        provenance={"km": FactSource.LISTING}, listing_date=date(2026, 11, 28),
        first_seen=to_tr(datetime(2026, 11, 29, 9, 0)),
    )
    again = Listing.from_json(listing.to_json())
    assert again == listing
    assert listing.to_jsonable()["provenance"] == {"km": "listing"}


def test_raw_input_requires_content() -> None:
    with pytest.raises(ValidationError):
        RawInput(channel=Channel.PANEL)
    raw = RawInput(channel=Channel.PANEL, text="Corolla 2020")
    assert raw.user_submitted and raw.received_at.tzinfo is not None
    assert not RawInput(channel=Channel.IMAP, links=["https://example.com/x"]).user_submitted
    assert RawInput(channel=Channel.TELEGRAM, listing_id=7, note="kaput orijinal").listing_id == 7


def test_raw_listing_fields() -> None:
    raw = RawListing(source=ListingSource.USER, visibility=Visibility.USER_SUBMITTED, channel=Channel.CLI,
                     fields={"make": "Toyota", "version": "1.8 Hybrid Dream"})
    assert raw.fields["version"] == "1.8 Hybrid Dream"
    assert raw.source_listing_id is None and not raw.row_level


def test_filter_result_consistency() -> None:
    assert FilterResult.ok(tier=Tier.P1).passed
    failed = FilterResult.fail(FilterStep.F4, [Reason(code="lpg", message="LPG'li", severity=Severity.R)])
    assert failed.failed_step is FilterStep.F4
    with pytest.raises(ValidationError):
        FilterResult(passed=True, failed_step=FilterStep.F1)
    with pytest.raises(ValidationError):
        FilterResult(passed=False)
    with pytest.raises(ValidationError):
        FilterResult(passed=False, failed_step=FilterStep.F5)


def test_fair_value_must_be_ordered() -> None:
    FairValue(p25=1_000_000, p50=1_100_000, p75=1_200_000, n=12, confidence=Confidence.MEDIUM)
    with pytest.raises(ValidationError):
        FairValue(p25=1_200_000, p50=1_100_000, p75=1_300_000)


def test_evaluation_failed_filter_has_no_category() -> None:
    failed = FilterResult.fail(FilterStep.F2, [Reason(code="price_above_band", message="1.4M TL: bant dışı")])
    Evaluation(filter_result=failed)
    with pytest.raises(ValidationError):
        Evaluation(filter_result=failed, category=Category.ALINMAZ)


def test_evaluation_json_round_trip() -> None:
    ev = Evaluation(
        listing_id=3,
        stage=Stage.DEEP,
        category=Category.ARA,
        tier=Tier.P1,
        delivery=Delivery.BUNDLE,
        rule_row=7,
        reasons=[Reason(code="hood_unknown", message="kaput belirtilmemiş", severity=Severity.F2, part=Part.HOOD)],
        filter_result=FilterResult.ok(tier=Tier.P1),
        fair_value=FairValue(p25=1_100_000, p50=1_200_000, p75=1_300_000, n=9, confidence=Confidence.MEDIUM),
        negotiation=Negotiation(prior_pct=6.0, prior_range_pct=(5.0, 8.0), p_final_le_budget=0.55,
                                scenarios=[Scenario(name="olasi", final_price=1_130_000, probability=0.5)]),
        scores=Scores(r=-0.12, r_threshold=-0.08, scam_level="low", price_confidence=Confidence.MEDIUM),
        questions=[Question(code="hood", text="Kaput orijinal mi?", priority=1)],
        facts=[Fact(field="lpg", value="none", source=FactSource.SELLER_PHONE)],
        report={"ozet": "İyi aday"},
        ai_category=Category.ARA,
    )
    again = Evaluation.from_json(ev.to_json())
    assert again == ev
    assert again.negotiation is not None and again.negotiation.prior_range_pct == (5.0, 8.0)


def test_fact_sheet_defaults_are_unknown() -> None:
    sheet = FactSheet()
    assert sheet.part_status(Part.HOOD) is PartStatus.UNKNOWN
    assert sheet.heavy_damage is None and sheet.lpg.value == "unknown"
    sheet.damage[Part.ROOF] = DamagePart(part=Part.ROOF, status=PartStatus.ORIGINAL)
    again = FactSheet.from_json(sheet.to_json())
    assert again.part_status(Part.ROOF) is PartStatus.ORIGINAL
