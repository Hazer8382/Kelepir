"""The Gözcü's model list at runtime (release 1.1, CONTRACT-1.1.md section 4; extension 1.5.1).

- ``kelepir.config.gozcu_whitelist`` builds the same data as extension/lib/models-whitelist.js (the
  build script uses it too); without a profile the running config gives exactly the baked list;
- with a profile: its favourites (only those, P1), ``makes`` allowlist, ``show_risky`` (the X entry
  leaves the exclusions), price band, km limit and model years;
- ``GET /api/gozcu/whitelist`` needs the pairing code like the other Gözcü routes and answers
  ``{format, rev, whitelist}``; ``/api/gozcu/ping`` carries the same ``whitelist_rev``.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import os
import sys
import warnings
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore", UserWarning)
    from fastapi.testclient import TestClient

from kelepir.config import gozcu_whitelist as wl
from kelepir.config.loader import ConfigBundle, load_all
from kelepir.config.profile import FiltersProfile, Profile, profile_from_config
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.ui import api_gozcu
from kelepir.ui.api_gozcu import PING_PATH, WHITELIST_PATH
from kelepir.ui.app import create_app

REPO = Path(__file__).resolve().parents[1]


def config_dir() -> Path:
    """The configuration the test runs on, read at call time (tmp_env sets it): the repo's config/, or
    the reference profile the public export's conftest selects (tests/fixtures/config_ref)."""
    return Path(os.environ.get("KELEPIR_CONFIG_DIR") or REPO / "tests" / "fixtures" / "config_ref")


def shipped_config() -> bool:
    # joinpath, not "/": the public export rewrites REPO / "tests" / "fixtures" / "config_ref" to the reference profile in tests
    return config_dir().resolve() == REPO.joinpath("config").resolve()

BASE = "http://127.0.0.1:8765"
TOKEN = "gozcu-pairing-code-0123456789abcdef"


def _make_whitelist() -> ModuleType:
    path = REPO / "extension" / "tools" / "make_whitelist.py"
    spec = importlib.util.spec_from_file_location("make_whitelist_runtime", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no extension/tools/__pycache__
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def bundle(profile: Profile | None = None) -> ConfigBundle:
    return load_all(config_dir(), profile=profile)


def baked_build(script: ModuleType) -> dict[str, Any]:
    """What make_whitelist.py builds from the configuration the suite runs on."""
    cfg = config_dir()
    return script.build(cfg / "models.yaml", cfg / "settings.yaml", cfg / "rules.yaml")


def families(data: dict[str, Any]) -> list[str]:
    return [e["family"] for e in data["entries"]]


def entry(data: dict[str, Any], family: str) -> dict[str, Any]:
    return next(e for e in data["entries"] if e["family"] == family)


def client_for(config: ConfigBundle, *, token: str | None = TOKEN) -> TestClient:
    secrets = Secrets.model_validate({"gozcu_token": token} if token is not None else {})
    ctx = AppContext(config=dataclasses.replace(config, secrets=secrets), db=None, http=None)  # type: ignore[arg-type]
    return TestClient(create_app(ctx, backend=object()), base_url=BASE, client=("127.0.0.1", 50000))


# --------------------------------------------------------------------------- builder


def test_no_profile_gives_exactly_the_baked_list(tmp_env: dict[str, str]) -> None:
    script = _make_whitelist()
    baked = baked_build(script)
    runtime = wl.whitelist_for_config(bundle())
    assert runtime == baked
    # ... and the generated module is that data (make_whitelist.py --check)
    if shipped_config():
        assert script.OUTPUT.read_text(encoding="utf-8") == script.render(runtime)
        assert runtime["favourites"] == "models.yaml"
    assert runtime["source"] == "config/models.yaml"
    assert wl.whitelist_rev(runtime) == wl.whitelist_rev(dict(baked))
    assert len(wl.whitelist_rev(runtime)) == 16


def test_profile_favourites_makes_risky_band_km_and_years(tmp_env: dict[str, str]) -> None:
    profile = Profile(filters=FiltersProfile(
        price_min=700_000, price_max=1_000_000, budget=900_000, km_max=150_000, year_min=2018,
        makes=["Fiat", "Toyota"], favourites=["egea_16_etorq_at", "clio5_13tce"], show_risky=["corolla_cross"],
    ))
    data = wl.whitelist_for_config(bundle(profile))
    makes = {m for e in data["entries"] for m in e["makes"]}
    assert makes == {"fiat", "toyota"}  # Renault/Honda/... are outside the allowlist
    assert "clio5_13tce" not in families(data)  # a favourite of a make outside the allowlist
    assert [e["family"] for e in data["entries"] if e["fav"]] == ["egea_16_etorq_at"]
    assert not entry(data, "corolla_e210_sedan_hybrid")["fav"]  # the owner's favourites are not the user's
    assert data["favourites"] == "profil" and data["source"] == "config/models.yaml + profile.yaml"
    assert data["priceBand"] == {"min": 700_000, "max": 1_000_000}
    assert {e["kmMax"] for e in data["entries"]} == {150_000}  # no km_max_exempt: one limit for all
    assert "prius_xw30_hybrid" not in families(data)  # 2011-2015, before year_min
    assert entry(data, "auris_e180_hybrid")["years"] == [2018, 2018]
    assert entry(data, "egea_16_etorq_at")["years"] == [2018, 2019]
    assert "corolla_cross" not in [x["id"] for x in data["exclude"]]  # shown as P3 + warning by the rules
    assert "engine_10_litre" in [x["id"] for x in data["exclude"]]
    assert wl.whitelist_rev(data) != wl.whitelist_rev(wl.whitelist_for_config(bundle()))


def test_profile_without_favourites_has_none_and_no_km_limit(tmp_env: dict[str, str]) -> None:
    data = wl.whitelist_for_config(bundle(Profile(filters=FiltersProfile(km_max=None))))
    assert data["entries"] and not any(e["fav"] for e in data["entries"])  # never the U19 default
    assert {e["kmMax"] for e in data["entries"]} == {None}
    defaults = FiltersProfile()
    assert data["priceBand"] == {"min": defaults.price_min, "max": defaults.price_max}  # the profile's defaults


def test_profile_reproducing_the_config_lists_the_same_families(tmp_env: dict[str, str]) -> None:
    today = bundle()
    same = wl.whitelist_for_config(bundle(profile_from_config(today)))
    baked = wl.whitelist_for_config(today)
    for key in ("priceBand", "entries", "exclude"):
        assert same[key] == baked[key], key


def test_year_clipping_and_condition_fields() -> None:
    assert wl.clip_years([2016, None], (2018, None)) == [2018, None]
    assert wl.clip_years([None, None], (None, 2020)) == [None, 2020]
    assert wl.clip_years([2011, 2015], (2018, None)) is None
    assert wl.clip_years([2019, 2022], (None, None)) == [2019, 2022]
    # the pydantic form of an X entry always carries an open year range: not a condition
    assert not wl._present({"min": None, "max": None}) and wl._present({"min": 2019, "max": None})
    assert not wl._present([]) and wl._present(["1.0"])


# --------------------------------------------------------------------------- endpoint


def test_whitelist_endpoint_needs_the_token(tmp_env: dict[str, str]) -> None:
    config = bundle()
    with client_for(config) as client:
        assert client.get(WHITELIST_PATH).status_code == 401
        assert client.get(WHITELIST_PATH, headers={"X-Kelepir-Token": "x" * 40}).status_code == 401
    with client_for(config, token=None) as client:
        off = client.get(WHITELIST_PATH, headers={"X-Kelepir-Token": TOKEN})
        assert off.status_code == 403 and "eşleşme kodu yok" in off.json()["detail"]


def test_whitelist_endpoint_and_ping_rev(tmp_env: dict[str, str]) -> None:
    config = bundle()
    with client_for(config) as client:
        answer = client.get(WHITELIST_PATH, headers={"X-Kelepir-Token": TOKEN})
        ping = client.get(PING_PATH, headers={"X-Kelepir-Token": TOKEN})
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["format"] == "kelepir-whitelist/1"
    assert body["whitelist"] == baked_build(_make_whitelist())
    assert body["rev"] == wl.whitelist_rev(body["whitelist"]) == ping.json()["whitelist_rev"]


def test_whitelist_endpoint_follows_the_profile(tmp_env: dict[str, str]) -> None:
    profile = Profile(filters=FiltersProfile(makes=["Renault"], favourites=["captur_mk2_13tce"]))
    plain_rev = wl.whitelist_rev(wl.whitelist_for_config(bundle()))
    with client_for(bundle(profile)) as client:
        body = client.get(WHITELIST_PATH, headers={"X-Kelepir-Token": TOKEN}).json()
        ping = client.get(PING_PATH, headers={"X-Kelepir-Token": TOKEN}).json()
    data = body["whitelist"]
    assert {m for e in data["entries"] for m in e["makes"]} == {"renault"}
    captur = entry(data, "captur_mk2_13tce")
    assert captur["fav"] and captur["tier"] == "P1"  # favourite -> P1 (apply_profile_to_models)
    assert [e["family"] for e in data["entries"] if e["fav"]] == ["captur_mk2_13tce"]
    assert ping["whitelist_rev"] == body["rev"] != plain_rev


def test_a_broken_list_does_not_break_the_ping(tmp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(config: Any) -> dict[str, Any]:
        raise RuntimeError("test")

    monkeypatch.setattr(api_gozcu, "whitelist_for_config", boom)
    monkeypatch.setattr(api_gozcu, "_whitelist_cache", None)
    with client_for(bundle()) as client:
        ping = client.get(PING_PATH, headers={"X-Kelepir-Token": TOKEN})
        answer = client.get(WHITELIST_PATH, headers={"X-Kelepir-Token": TOKEN})
    assert ping.status_code == 200 and ping.json()["whitelist_rev"] is None
    assert answer.status_code == 503 and "Model listesi" in answer.json()["detail"]
