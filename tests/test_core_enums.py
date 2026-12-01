"""Enum values are part of the contract (DB CHECKs, YAML, module boundaries)."""

from __future__ import annotations

from enum import StrEnum

import pytest

from kelepir.core import enums
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    Category,
    Channel,
    FactSource,
    FilterStep,
    GearboxClass,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Severity,
    Tier,
    max_severity,
    stricter_category,
)


def _values(enum_cls: type[StrEnum]) -> list[str]:
    return [m.value for m in enum_cls]


def test_required_enum_values() -> None:
    assert _values(GearboxClass) == [
        "torque_converter", "cvt", "e_cvt", "dct_wet", "dct_dry", "amt", "manual", "unknown",
    ]
    assert _values(PriceStatus) == [
        "nakit", "kdv_haric", "pesinat", "kredili", "takasli", "placeholder", "belirsiz",
    ]
    assert _values(SellerType) == ["corporate_fixed", "gallery", "private", "unknown"]
    assert _values(Tier) == ["P1", "P2", "P3", "P4", "X"]
    assert _values(Category) == ["ALINIR", "ARA", "RISKLI_UCUZ", "ALINMAZ", "DOLANDIRICILIK"]
    assert _values(FilterStep) == ["F1", "F2", "F3", "F4", "F5", "F6"]
    assert _values(FactSource) == [
        "listing", "report", "seller_phone", "photo", "user", "corporate_json", "alert_mail",
    ]
    assert _values(Severity) == ["A", "F1", "F2", "X", "R"]


def test_str_enum_compares_with_string() -> None:
    assert Category.ALINIR == "ALINIR"
    assert GearboxClass("e_cvt") is GearboxClass.E_CVT


def test_gearbox_f3_semantics() -> None:
    accepted = {g for g in GearboxClass if g.is_real_automatic}
    assert accepted == {
        GearboxClass.TORQUE_CONVERTER, GearboxClass.CVT, GearboxClass.E_CVT,
        GearboxClass.DCT_WET, GearboxClass.DCT_DRY,
    }
    assert GearboxClass.AMT.fails_f3 and GearboxClass.MANUAL.fails_f3
    assert not GearboxClass.UNKNOWN.fails_f3


def test_price_status_band_and_bait() -> None:
    assert {p for p in PriceStatus if p.enters_band} == {PriceStatus.NAKIT, PriceStatus.KDV_HARIC}
    assert PriceStatus.PLACEHOLDER.is_bait and PriceStatus.TAKASLI.is_bait
    assert not PriceStatus.BELIRSIZ.is_bait and not PriceStatus.NAKIT.is_bait


def test_category_strictness_and_stricter() -> None:
    order = sorted(Category, key=lambda c: c.strictness)
    assert order == [
        Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ, Category.DOLANDIRICILIK, Category.ALINMAZ,
    ]
    # The AI can never upgrade: stricter wins in both argument orders.
    assert stricter_category(Category.ALINMAZ, Category.ALINIR) is Category.ALINMAZ
    assert stricter_category(Category.ALINIR, Category.ALINMAZ) is Category.ALINMAZ
    assert stricter_category(Category.ARA, None) is Category.ARA
    assert Category.ALINIR.label_tr == "✅ ALINIR"
    assert Category.ARA.emoji == "📞"


def test_severity_rank_and_max() -> None:
    assert [s.rank for s in Severity] == [0, 1, 2, 3, 4]
    assert max_severity(Severity.F1, None, Severity.X, Severity.A) is Severity.X
    assert max_severity() is Severity.A


def test_part_status_rank_order() -> None:
    ranked = [s for s in PartStatus if s.rank is not None]
    assert [s.rank for s in ranked] == sorted(s.rank for s in ranked)
    assert PartStatus.UNKNOWN.rank is None
    assert PartStatus.PAINTED.rank > PartStatus.LOCAL_PAINTED.rank > PartStatus.ORIGINAL.rank
    assert PartStatus.WELDED.rank > PartStatus.REPLACED.rank


def test_part_side_and_diagram() -> None:
    assert Part.FRONT_LEFT_FENDER.side == "left"
    assert Part.B_PILLAR_RIGHT.side == "right"
    assert Part.CHASSIS_REAR_LEFT.side == "left"
    assert Part.HOOD.side is None and Part.FLOOR.side is None
    assert len(DIAGRAM_PARTS) == 13
    assert Part.HOOD.is_diagram_part and not Part.PODYE_LEFT.is_diagram_part


def test_fact_source_trust() -> None:
    assert FactSource.REPORT.trust > FactSource.LISTING.trust > FactSource.PHOTO.trust
    assert FactSource.ALERT_MAIL.trust == min(s.trust for s in FactSource)


def test_channel_user_flag() -> None:
    assert Channel.PANEL.is_user_channel and Channel.WATCH_FOLDER.is_user_channel
    assert not Channel.IMAP.is_user_channel and not Channel.CORPORATE.is_user_channel


@pytest.mark.parametrize(
    "enum_cls",
    [GearboxClass, PriceStatus, SellerType, Category, Part, PartStatus, enums.CallStatus, enums.Confidence],
)
def test_every_member_has_turkish_label(enum_cls: type[StrEnum]) -> None:
    for member in enum_cls:
        assert member.label_tr  # type: ignore[attr-defined]
