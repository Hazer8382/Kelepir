"""Deep report rendering (rules-spec review, minor 2): Turkish titles for every report key and
TL amounts formatted with format_tl ('1.150.000 TL'), in Telegram texts and on the panel."""

from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any

from helpers_ui import make_config, make_evaluation, make_listing

with warnings.catch_warnings():
    warnings.simplefilter("ignore", UserWarning)
    from fastapi.testclient import TestClient

from kelepir.ai.facts import report_from_analyze
from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import FactSource, PriceStatus, Stage
from kelepir.core.models import Fact, PriceInfo
from kelepir.notify import templates as t
from kelepir.ui.backend import ListingDetail, VerdictCard

ANALYZE: dict[str, Any] = {
    "karar": "ARA",
    "karar_gerekceleri": [{"kod": "tavan", "mesaj": "Tavan şemada bulanık; teyit edilmeli."}],
    "fiyat_itirazi": "Benzer ilanlar 1.245.000 TL civarında.",
    "rapor": {
        "ozet": "Fiyatı uygun, tavan teyit edilmeli.",
        "hasar_yorumu": "Sol ön kapı değişen; kaput orijinal.",
        "kirmizi_bayraklar": ["Kapora istendi"],
        "saticiya_sorular": ["Tavanda boya var mı?"],
        "pazarlik": {
            "acilis": 1_100_000,
            "hedef": 1_130_000,
            "tavan": 1_190_000,
            "kozlar": ["Değişen kapı", "Aralık MTV"],
            "satici_derse": [{"satici": "Son fiyat", "cevap": "Değişen kapıyı hatırlat."}],
        },
        "senaryolar": [{"baslik": "İyi", "aciklama": "1.120.000 TL'ye anlaşma"}],
        "yakin_masraflar": [
            {"kalem": "Balata", "tutar_alt_tl": 3000, "tutar_ust_tl": 5000},
            {"kalem": "Triger seti", "tutar_alt_tl": 12000, "tutar_ust_tl": 12000, "not": "90 bin km'de"},
        ],
        "satis_kolayligi": {"seviye": "orta", "engeller": ["Değişen kapı"]},
        "model_arastirmasi": {
            "ozet": "Güvenilir hibrit.",
            "kronik_sorunlar": ["12V akü zayıflığı [1]"],
            "fiyat_gozlemleri": ["2020 150 bin km 1.245.000 TL [2]"],
            "kaynaklar": [{"baslik": "Toyota", "url": "https://www.toyota.com.tr"},
                          {"baslik": "otonomi", "url": "https://www.otonomi.com"}],
        },
    },
}

UNTRANSLATED = ("Acilis", "Satici", "Baslik", "Aciklama", "Tutar alt", "Tutar ust", "gozlemleri", "Ai karar",
                "Ai gerekceler", "Fiyat itirazi", "Kronik sorunlar:\n", "Geri cagirmalar")


def _sections() -> dict[str, str]:
    return t.report_sections(report_from_analyze(ANALYZE, budget=1_150_000))


def test_report_titles_are_turkish_and_amounts_formatted() -> None:
    sections = _sections()
    assert list(sections)[0] == "Özet"
    for title in ("Pazarlık", "Senaryolar", "Yakın masraflar", "Satış kolaylığı", "Model araştırması", "AI kararı",
                  "AI gerekçeleri", "Fiyat itirazı"):
        assert title in sections, title
    pazarlik = sections["Pazarlık"].splitlines()
    assert pazarlik[:3] == ["Açılış: 1.100.000 TL", "Hedef: 1.130.000 TL", "Tavan: 1.150.000 TL"]  # capped to budget
    assert "Satıcı derse: “Son fiyat” → Değişen kapıyı hatırlat." in pazarlik
    assert any(line.startswith("Notlar:") and "1.150.000 TL" in line and "• " not in line for line in pazarlik)
    assert sections["Senaryolar"] == "• İyi: 1.120.000 TL'ye anlaşma"
    assert sections["Yakın masraflar"].splitlines() == ["• Balata: 3.000 – 5.000 TL", "• Triger seti: 12.000 TL (90 bin km'de)"]
    research = sections["Model araştırması"]
    assert "Fiyat gözlemleri: 2020 150 bin km 1.245.000 TL [2]" in research
    assert "[1] Toyota — https://www.toyota.com.tr" in research and "[2] otonomi — https://www.otonomi.com" in research
    assert sections["AI kararı"] == "📞 ARA"
    assert sections["AI gerekçeleri"] == "• Tavan şemada bulanık; teyit edilmeli."
    text = "\n".join(f"{k}\n{v}" for k, v in sections.items())
    for raw in UNTRANSLATED:
        assert raw not in text, raw


def test_money_helpers() -> None:
    assert t.money_amount(1_150_000) == 1_150_000 and t.money_amount("1.150.000") == 1_150_000
    assert t.money_amount("1150000 TL") == 1_150_000 and t.money_amount("1.150.000 ₺") == 1_150_000
    assert t.money_amount(True) is None and t.money_amount("1,5 milyon") is None and t.money_amount("+KDV 1.050.000") is None
    assert t.format_money_text("1199000") == "1.199.000 TL"
    assert t.format_money_text("+KDV 1.050.000") == "+KDV 1.050.000"
    assert t.format_money_text(None) == ""


def test_unknown_report_shapes_still_render() -> None:
    sections = t.report_sections({"ozet": "x", "yeni_alan": {"tutar_tl": "250000", "evet": True, "sayi": 3},
                                  "ai_karar": "BILINMEYEN"})
    assert sections["Yeni alan"].splitlines() == ["Tutar tl: 250.000 TL", "Evet: evet", "Sayi: 3"]
    assert sections["AI kararı"] == "BILINMEYEN"


def test_price_texts_are_formatted_in_verdicts(settings: Settings) -> None:
    listing = make_listing(price=PriceInfo(raw="1250000", status=PriceStatus.BELIRSIZ, amount=None, cash=None))
    verdict = t.build_verdict(listing, make_evaluation(), settings=settings)
    assert "1.250.000 TL" in verdict.headline
    assert "İlan fiyatı: 1.250.000 TL" in verdict.sections["Fiyat"]
    fact = Fact(field="price_text", value="1099000", source=FactSource.LISTING)
    assert t.describe_fact(fact, with_source=False) == "fiyat: 1.099.000 TL"


def test_deep_verdict_and_panel_show_the_turkish_report(settings: Settings, paths: ResolvedPaths, tmp_path: Path) -> None:
    from kelepir.ui.app import create_app

    report = report_from_analyze(ANALYZE, budget=1_150_000)
    deep = make_evaluation(stage=Stage.DEEP, report=report)
    listing = make_listing()
    verdict = t.build_verdict(listing, deep, settings=settings)
    assert verdict.sections["Pazarlık"].startswith("Açılış: 1.100.000 TL")
    plain = t.plain_text(verdict)
    assert "AI gerekçeleri:" in plain and "Acilis" not in plain

    class Backend:
        pipeline_ready = True

        async def detail(self, listing_id: int) -> ListingDetail:
            card = VerdictCard(listing=listing, evaluation=deep, verdict=verdict)
            return ListingDetail(card=card, report=t.report_sections(report))

    ctx = AppContext(config=make_config(settings, paths), db=None, http=None)  # type: ignore[arg-type]
    with TestClient(create_app(ctx, backend=Backend()), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 5000)) as client:
        page = client.get("/ilan/1").text
    assert "Açılış: 1.100.000 TL" in page and "AI kararı" in page and "Fiyat gözlemleri" in page
    assert "Acilis" not in page and "Satici derse" not in page
