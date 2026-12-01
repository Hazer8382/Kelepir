"""normalize.lpg (spec 5.4): fuel field, strong/weak cues, negation, removal, factory trims."""

from __future__ import annotations

import pytest

from helpers_normalize import real_engine
from kelepir.config.schemas import LpgConfig, NegationConfig
from kelepir.core.enums import LpgState
from kelepir.normalize.lpg import LpgDecision, detect_lpg

ENGINE = real_engine()


def lpg(
    fuel: str | None = None,
    title: str | None = None,
    description: str | None = None,
    package: str | None = None,
    make: str | None = None,
    model: str | None = None,
) -> LpgDecision:
    return detect_lpg(
        fuel=fuel, title=title, description=description, package_text=package, make=make, model=model,
        cfg=ENGINE.cfg.lpg, negation=ENGINE.cfg.negation, extras=ENGINE.extensions.lpg,
        context=ENGINE.extensions.context,
    )


@pytest.mark.parametrize("fuel", ["Benzin & LPG", "LPG & Benzin", "LPG-Benzin", "Benzin/LPG"])
def test_fuel_field_lpg(fuel: str) -> None:
    decision = lpg(fuel=fuel)
    assert decision.state is LpgState.PRESENT and decision.evidence[0] == f"Yakıt: {fuel}"


@pytest.mark.parametrize(
    "text",
    [
        "LPG'li, BRC sıralı sistem.",
        "Ruhsata işli LPG mevcuttur.",
        "Prins LPG takılı.",
        "Landi Renzo sistem var.",
        "Otogazlı, ekonomik.",
        "LPG tüpü stepne yerinde.",
    ],
)
def test_strong_cues_mean_present(text: str) -> None:
    assert lpg(fuel="Benzin", description=text).state is LpgState.PRESENT


@pytest.mark.parametrize(
    "text",
    [
        "LPG yoktur.",
        "Benzinli, LPG'siz.",
        "LPG'li araçlarla takas yapılmaz.",
        "LPG'li ve hasarlı araçlar takasa alınmaz.",
        "LPG'ye uygun motor.",
        "LPG takılabilir, altyapısı hazır.",
        "LPG var mı diye soranlar için yok.",
        "LPG takılmamıştır.",
        "Temiz aile aracı.",
    ],
)
def test_clean_petrol_is_none(text: str) -> None:
    decision = lpg(fuel="Benzin", description=text)
    assert decision.state is LpgState.NONE and decision.question is None


def test_removed_variants() -> None:
    assert lpg(fuel="Benzin", description="LPG söküldü, ruhsattan düşürüldü.").state is LpgState.REMOVED
    assert lpg(fuel="Benzin", description="LPG iptal edildi.").state is LpgState.REMOVED
    in_window = lpg(fuel="Benzin", description="LPG'li idi, geçen yıl söktürüldü.")
    assert in_window.state is LpgState.REMOVED and in_window.question is not None
    # A removal statement wins over a stale fuel field.
    assert lpg(fuel="LPG & Benzin", description="LPG söküldü").state is LpgState.REMOVED


def test_weak_cues_ask() -> None:
    weak = lpg(fuel="Benzin", description="Stag marka sistem.")
    assert weak.state is LpgState.UNKNOWN and weak.question is not None and weak.question.code == "lpg"
    bare = lpg(fuel="Benzin", description="Benzin LPG")
    assert bare.state is LpgState.UNKNOWN


def test_fuel_rules_for_none() -> None:
    unknown = lpg(description="Temiz araç.")
    assert unknown.state is LpgState.UNKNOWN and unknown.question is not None
    assert lpg(fuel="Dizel").state is LpgState.NONE
    assert lpg(fuel="Hibrit").state is LpgState.NONE


def test_factory_trims() -> None:
    honda = lpg(fuel="Benzin", title="Civic 1.6 i-VTEC Eco Elegance", make="Honda", model="Civic")
    assert honda.state is LpgState.PRESENT and "fabrika" in honda.evidence[0]
    assert lpg(fuel="Benzin", title="Corolla 1.6 Eco", make="Toyota").state is LpgState.NONE
    # 'ECO modu' in a Honda description is not the trim (trim fields: title/package/model).
    assert lpg(fuel="Benzin", description="ECO modu var.", make="Honda").state is LpgState.NONE
    assert lpg(fuel="Benzin", title="Clio 1.0 TCe ECO-G Touch", make="Renault").state is LpgState.PRESENT


def test_defaults_without_extensions() -> None:
    cfg = LpgConfig.model_validate({"tokens": ["LPG'li", "LPG"], "brands": ["BRC"], "fuel_values": ["Benzin & LPG"]})
    negation = NegationConfig.model_validate({"words": ["yok", "yoktur"], "suffixes": ["siz", "sız"]})
    present = detect_lpg(fuel="Benzin", title=None, description="BRC takılı", package_text=None, make=None,
                         model=None, cfg=cfg, negation=negation)
    assert present.state is LpgState.PRESENT
    none = detect_lpg(fuel="Benzin", title=None, description="LPG yoktur", package_text=None, make=None,
                      model=None, cfg=cfg, negation=negation)
    assert none.state is LpgState.NONE
