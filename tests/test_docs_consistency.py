"""The docs keep the promises the code relies on (DOCS owner, round 2c, 2026-11-30).

Checks relations between docs and code, not wording: every golden proposal K1-K12 has a status in
docs/decisions.md and the decisions of 2026-11-30 are logged (U15-U21 with the user's own words and
the acceptance examples); every ListingSource, registered corporate source and allowlisted corporate
domain is documented, and the sites dropped from the Gözcü (U20) are named in no current doc; the
MacroDroid push prefixes in the spec are the ones the router accepts; extension/FORMAT.md's fallback
wait equals the watcher's constant; every CLI subcommand and Telegram command is documented; the
README quick start keeps its pointers. No network, no data dir.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pytest

from kelepir.config.loader import load_settings
from kelepir.core.enums import ListingSource
from kelepir.inbox.router import is_push_subject
from kelepir.ingest import watch_folder
from kelepir.ingest.gozcu import REMOVED_SITES
from kelepir.ingest.links import BROWSER_ONLY_DOMAINS, CORPORATE_DOMAINS
from kelepir.notify.queries import REMOVED_SOURCES
from kelepir.sources.registry import SOURCE_NAMES

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "tests" / "fixtures" / "config_ref" / "settings.yaml"


def _read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def _section(text: str, start: str, end: str) -> str:
    """The part of ``text`` between the heading ``start`` and the next heading ``end``."""
    assert start in text, f"heading {start!r} missing"
    tail = text.split(start, 1)[1]
    return tail.split(end, 1)[0] if end in tail else tail


@pytest.mark.parametrize("number", range(1, 13))
def test_every_golden_proposal_has_a_status(number: int) -> None:
    text = _read("docs/decisions.md")
    row = re.search(rf"^\| K{number} \|(?P<rest>.+)$", text, re.MULTILINE)
    assert row is not None, f"K{number} is not logged in docs/decisions.md"
    assert re.search(r"\*\*(Adopted|Not adopted|Valid|Rejected)", row.group("rest")), f"K{number} has no status"


def test_adopted_proposals_match_tonights_decision() -> None:
    text = _read("docs/decisions.md")
    for number in (1, 2, 3, 4, 5, 6, 7, 9, 10, 12):
        row = re.search(rf"^\| K{number} \|(?P<rest>.+)$", text, re.MULTILINE)
        assert row is not None and "**Adopted" in row.group("rest"), f"K{number} should be adopted"


def test_decisions_of_2026_11_30_are_logged() -> None:
    text = _read("docs/decisions.md")
    for needle in (
        "K3, K5, K6, K7 and K12 are adopted",       # D9
        "its own claude process slot",               # D10 EXTRACT slot
        "Araç hâlâ satışta mı?",                     # D11 reserved/sold badge
        "never pruned automatically",                # D12 islenen
        "section B",                                 # D13 models.yaml policy
        'the "never below p25" cap is removed too',  # D3 addition (K1)
        "P3/P4 keep the stricter tier threshold",    # D2 revised (K2)
    ):
        assert needle in text, needle
    for user_decision in ("U6", "U7", "U8", "U9", "U10", "U11"):
        assert re.search(rf"^\| {user_decision} \|", text, re.MULTILINE), user_decision
    assert "Downloads\\Kelepir\\islenen`: keep the processed originals" not in text  # answered by D12


def test_afternoon_user_decisions_are_logged() -> None:
    """U15-U21 (2026-11-30 afternoon) carry the user's own words and the acceptance examples."""
    text = _read("docs/decisions.md")
    for number in range(12, 22):
        assert re.search(rf"^\| U{number} \|", text, re.MULTILINE), f"U{number}"
    for quote in (
        "kaput değişmiş arabayı gösterme direk",                       # U15
        "ekleme kesme saç değişimi mi var? GÖSTERME",                  # U15
        "ilanı açmadan alınmaz işaretlemişsin, nerden biliyorsun?",    # U16
        "bi aç bak açıklamasında ne yazıyor",                          # U20
        "sil, aklında kalmasın",                                       # U20
    ):
        assert quote in text, quote
    for example in (
        "at 1,100,000 → 📞 ARA", "at 1,080,000 → ✅ ALINIR", "at ≤ 1,030,000 → ⭐ FIRSAT",  # U17 Clio
        "asking 1,220,000 → 📞 ARA", "at 1,190,000 with a normal report",                   # U19 Corolla
    ):
        assert example in text, example
    assert "Telegram policy after U15–U21" in text


def test_k12_is_partly_superseded_by_u18() -> None:
    row = re.search(r"^\| K12 \|(?P<rest>.+)$", _read("docs/decisions.md"), re.MULTILINE)
    assert row is not None and "partly superseded by U18" in row.group("rest")


def _living_docs() -> list[str]:
    """Docs that describe the current system (dated research evidence and review journals excluded)."""
    rels = ["README.md", "CLAUDE.md"]
    for folder in ("docs", "docs/kurulum", "docs/knowledge"):
        rels += sorted(p.relative_to(REPO).as_posix() for p in (REPO / folder).glob("*.md"))
    return rels


def test_removed_gozcu_sites_are_gone_from_the_living_docs() -> None:
    """U20: the two sites dropped from the Gözcü are named nowhere in the current docs."""
    pattern = re.compile(r"\bdod\b|dod\.com|carvak", re.IGNORECASE)
    for rel in _living_docs():
        hits = sorted({m.group(0) for m in pattern.finditer(_read(rel))})
        assert not hits, f"{rel}: {hits}"


def test_gozcu_setup_guide_documents_detail_reading() -> None:
    text = _read("docs/kurulum/07-gozcu.md")
    for site in ("sahibinden", "arabam", "Borusan Next", "Spoticar"):
        assert site in text, site
    for needle in ("20 dk", "45 dk", "en çok 3", "en çok 2", "saatte en çok 8", "en az 20 sn", "2. sayfaya",
                   "⏳ İnceleniyor", "telefonu göster"):
        assert needle in text, needle


def test_spec_documents_the_afternoon_rules() -> None:
    spec = _read("docs/spec.md")
    telegram = _section(spec, "## 8. Telegram UX", "## 9. Operations")
    for needle in ("⭐ FIRSAT", "🤝 Teklif", "⏳ İnceleniyor", "⭐ Favori · Olur"):
        assert needle in telegram, needle
    decision = _section(spec, "### 6.6", "## 7.")
    for needle in ("⭐ FIRSAT", "⏳ İnceleniyor", "Elenenler"):
        assert needle in decision, needle


def test_no_unfilled_placeholders_in_the_living_docs() -> None:
    """Drafting markers (``IMPL-U15``, ``CARD-IMPL`` …) never reach a commit."""
    marker = re.compile(r"\bIMPL-U\d+\b|\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-IMPL\b|\bGOZCU-DETAIL-APP\b")
    for rel in _living_docs():
        hits = sorted(set(marker.findall(_read(rel))))
        assert not hits, f"{rel}: {hits}"


def test_every_listing_source_is_in_the_contracts() -> None:
    text = _read("docs/contracts.md")
    for source in ListingSource:
        assert re.search(rf"\b{re.escape(source.value)}\b", text), source.value


def test_removed_sources_of_the_code_are_named_in_no_living_doc() -> None:
    """U20 'sil, aklında kalmasın': the site tags the code still skips (stored rows, old captures and
    tabs) are named in no current doc, and none of them is a Gözcü site or a ListingSource any more."""
    removed = set(REMOVED_SOURCES) | set(REMOVED_SITES)
    assert removed and not removed & {s.value for s in ListingSource}
    assert not removed & set(load_settings(CONFIG).gozcu.sites)
    assert not removed & {s.value for s in BROWSER_ONLY_DOMAINS.values()}
    for rel in _living_docs():
        text = _read(rel)
        for tag in sorted(removed):
            assert not re.search(rf"\b{re.escape(tag)}\b", text, re.IGNORECASE), (rel, tag)


def _gozcu_sites_js(js: str) -> dict[str, dict[str, object]]:
    block = js.split("export const GOZCU_SITES", 1)[1].split("]);", 1)[0]
    pattern = re.compile(r"tag:\s*'(?P<tag>[a-z]+)',\s*label:\s*'(?P<label>[^']+)'"
                         r".*?intervalMin:\s*(?P<interval>\d+)"
                         r".*?detailsPerRefresh:\s*(?P<details>\d+)", re.S)
    return {m["tag"]: {"label": m["label"], "interval": int(m["interval"]), "details": int(m["details"])}
            for m in pattern.finditer(block)}


def test_gozcu_numbers_in_the_docs_match_the_extension() -> None:
    """U20 per-site intervals and detail caps: extension/lib/constants.js is the source, the setup
    guide and spec 4.4 repeat them, settings.yaml gozcu.sites names the same four sites."""
    js = _read("extension/lib/constants.js")
    sites = _gozcu_sites_js(js)
    assert set(sites) == set(load_settings(CONFIG).gozcu.sites)
    guide = _read("docs/kurulum/07-gozcu.md")
    spec = _section(_read("docs/spec.md"), "### 4.4", "## 5.")
    for tag, site in sites.items():
        assert site["label"] in guide and f"{site['label']} {site['interval']} min" in spec, tag
        assert f"{site['interval']} dk" in guide and f"en çok {site['details']}" in guide, tag

    def const(name: str) -> int:
        match = re.search(rf"\b{name}:\s*([\d_]+)", js)
        assert match is not None, name
        return int(match.group(1).replace("_", ""))

    assert f"at most {const('detailsPerHour')} per site in any 60 minutes" in spec
    assert f"≥ {const('visitGapMs') // 1000} s between two pages" in spec
    assert f"up to {const('detailPhotos')} photos" in spec
    assert f"page {const('maxPages')} at most" in spec
    assert f"saatte en çok {const('detailsPerHour')}" in guide
    assert f"en çok {const('detailPhotos')} fotoğraf" in guide


def test_every_registered_corporate_source_is_in_spec_4_3() -> None:
    section = _section(_read("docs/spec.md"), "### 4.3", "### 4.4")
    assert len(SOURCE_NAMES) == 7
    for name in SOURCE_NAMES:
        assert f"`{name}`" in section, name


def test_corporate_link_allowlist_is_documented_in_spec_4_1() -> None:
    section = _section(_read("docs/spec.md"), "### 4.1", "### 4.2")
    domains = set(CORPORATE_DOMAINS) | set(load_settings(CONFIG).http.corporate_domains)
    for domain in sorted(domains):
        assert domain in section, domain


def test_spec_push_prefixes_are_the_router_rule() -> None:
    section = _section(_read("docs/spec.md"), "### 4.2", "### 4.3")
    assert "`[PUSH]`" in section and "`[KELEPIR-PUSH]`" in section and "D6" in section
    assert is_push_subject("[PUSH] sahibinden")
    assert is_push_subject("Fwd: [kelepir-push] arabam.com")
    assert not is_push_subject("sahibinden.com: 3 yeni ilan")


def test_format_fallback_wait_matches_the_watcher() -> None:
    text = _read("extension/FORMAT.md")
    rule = _section(text, "2. Fallback:", "3. Never pick up")
    assert watch_folder.CAPTURE_FALLBACK_S == 300
    assert "**5 minutes**" in rule and "CAPTURE_FALLBACK_S = 300" in rule
    assert watch_folder.CAPTURE_FALLBACK_S >= 120  # the format's own minimum ("at least 2 minutes")


def _cli_commands() -> list[str]:
    from kelepir.cli import build_parser

    parser = build_parser()
    subparsers = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return sorted(subparsers.choices)


def test_every_cli_command_is_documented() -> None:
    spec_cli = _section(_read("docs/spec.md"), "- **CLI**", "- **Watched folder input:**")
    readme = _read("README.md")
    for command in _cli_commands():
        assert f"`{command}" in spec_cli, f"spec 0.5 CLI list lacks {command}"
        assert command in readme, f"README lacks {command}"


def test_every_telegram_command_is_in_spec_8() -> None:
    from kelepir.notify.telegram_bot import COMMANDS

    section = _section(_read("docs/spec.md"), "## 8. Telegram UX", "## 9. Operations")
    for name, _description in COMMANDS:
        assert f"/{name}" in section, name


def test_kurulum_order_has_the_extension_and_the_15_day_step() -> None:
    text = _read("docs/kurulum/00-sira.md")
    assert "Chrome eklentisi (hazır)" in text
    assert "son 15 gün" in text.lower()


