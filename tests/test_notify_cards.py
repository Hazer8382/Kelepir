"""The simple Telegram card of U13 in the layout of U14 (templates.listing_card: one item per line,
no link line; the link is the '🔗 İlana git' button), the list rows with the same items, the ❌ ALINMAZ
line, the '📋 Detay' texts and the Gözcü alert texts (U12)."""

from __future__ import annotations

from datetime import datetime

import pytest
from helpers_ui import make_evaluation, make_listing, reason
from test_notify_templates import assert_valid_html

from kelepir.config.settings import Settings
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    Category,
    Delivery,
    FilterStep,
    Part,
    PartStatus,
    PriceStatus,
    Severity,
    Stage,
)
from kelepir.core.models import DamagePart, FactSheet, FilterResult, PriceInfo, TramerInfo, TramerRecord, Verdict
from kelepir.core.timeutil import tr_tz
from kelepir.notify import templates as t


def _facts(parts: dict[Part, PartStatus] | None = None, *, all_original: bool = False,
           tramer: TramerInfo | None = None, full_repaint: bool | None = None) -> FactSheet:
    damage: dict[Part, DamagePart] = {}
    if all_original:
        damage = {p: DamagePart(part=p, status=PartStatus.ORIGINAL) for p in DIAGRAM_PARTS}
    for part, status in (parts or {}).items():
        damage[part] = DamagePart(part=part, status=status)
    return FactSheet(damage=damage, tramer=tramer, full_repaint=full_repaint)


def _verdict(category: Category = Category.ALINIR, *, stage: Stage = Stage.QUICK, **kwargs: object) -> Verdict:
    base: dict[str, object] = {"listing_id": 1, "category": category, "stage": stage, "delivery": Delivery.LOUD,
                               "headline": f"{category.label_tr} · Corolla", "car_label": "Corolla 1.8 Hybrid 2020",
                               "price_cash": 1_199_000, "city": "Konya", "url": "https://www.sahibinden.com/ilan/1/detay"}
    base.update(kwargs)
    return Verdict(**base)


LISTING = make_listing(package_text="Dream", url="https://www.sahibinden.com/ilan/vasita-1234567890/detay",
                       extra={"detail_known": True})
ROW = make_listing(package_text="Dream", url="https://www.sahibinden.com/ilan/vasita-1234567890/detay", km=79_000,
                   price=PriceInfo(raw="985.000 TL", status=PriceStatus.NAKIT, amount=985_000, cash=985_000))


# --------------------------------------------------------------------------- the card


def test_card_has_exactly_the_lines_the_user_approved() -> None:
    """U14 (final, 2026-11-30): one item per line, verdict first; the link is a button, not a line.
    Since the afternoon (U17) ONE line after the price: the opening offer (price - max(25,000 TL, 3 %),
    rounded down to 5,000 TL)."""
    listing = make_listing(package_text="Dream", km=148_000, extra={"detail_known": True},
                           url="https://www.sahibinden.com/ilan/vasita-1234567890/detay",
                           price=PriceInfo(raw="1.115.000 TL", status=PriceStatus.NAKIT, amount=1_115_000,
                                           cash=1_115_000))
    facts = _facts({Part.FRONT_LEFT_DOOR: PartStatus.PAINTED}, all_original=True,
                   tramer=TramerInfo(records=[TramerRecord(amount_tl=10_000, year=2022),
                                              TramerRecord(amount_tl=6_865, year=2024)]))
    card = t.listing_card(_verdict(), listing=listing, facts=facts)
    assert card.splitlines() == [
        "✅ <b>ALINIR</b>",
        "<b>Toyota Corolla 1.8 Hybrid Dream</b>",
        "2020 · 148.000 km",
        "💰 <b>1.115.000 TL</b>",
        "🤝 Teklif: 1.080.000 TL",
        "🎨 Boya: sol ön kapı",
        "🔧 Değişen: yok",
        "🧾 Tramer: 16.865 TL",
    ]
    assert "İlana git" not in card and "href" not in card and "Konya" not in card  # no link line, city or distance
    assert_valid_html(card)
    assert t.card_url(listing) == "https://www.sahibinden.com/ilan/vasita-1234567890/detay"


def test_partly_known_damage_keeps_three_lines() -> None:
    facts = _facts({Part.HOOD: PartStatus.LOCAL_PAINTED, Part.FRONT_LEFT_DOOR: PartStatus.REPLACED},
                   tramer=TramerInfo(records=[TramerRecord(amount_tl=8_000, year=2022),
                                              TramerRecord(amount_tl=4_000, year=2024)]))
    lines = t.listing_card(_verdict(), listing=LISTING, facts=facts).splitlines()
    assert lines[4:] == ["🤝 Teklif: 1.160.000 TL", "🎨 Boya: kaput (lokal)", "🔧 Değişen: sol ön kapı",
                         "🧾 Tramer: 12.000 TL"]
    unknown = t.listing_card(_verdict(), listing=LISTING, facts=_facts({Part.HOOD: PartStatus.ORIGINAL})).splitlines()
    assert unknown[5:] == ["🎨 Boya: bilinmiyor", "🔧 Değişen: bilinmiyor", "🧾 Tramer: bilinmiyor"]  # a read page


def test_row_level_card_collapses_unknown_damage_into_one_line() -> None:
    card = t.listing_card(_verdict(Category.ARA), listing=ROW, facts=_facts())
    assert card.splitlines() == [
        "📞 <b>ARA</b>",
        "<b>Toyota Corolla 1.8 Hybrid Dream</b>",
        "2020 · 79.000 km",
        "💰 <b>985.000 TL</b>",
        "🎨 Boya / değişen / tramer: ilanda bak",
    ]
    assert t.is_row_level(ROW) and not t.is_row_level(LISTING) and not t.is_row_level(None)
    # a row whose title already told something keeps the three lines; row_level=False forces them
    known = t.listing_card(_verdict(Category.ARA), listing=ROW, facts=_facts(tramer=TramerInfo(declared_none=True)))
    assert known.splitlines()[4:] == ["🎨 Boya: bilinmiyor", "🔧 Değişen: bilinmiyor", "🧾 Tramer: yok"]
    forced = t.listing_card(_verdict(Category.ARA), listing=ROW, facts=_facts(), row_level=False)
    assert len(forced.splitlines()) == 8 and "🤝 Teklif: 955.000 TL" in forced.splitlines()
    # a row-level verdict (⏳ İnceleniyor, U16) has no offer line: nothing is known about the car yet
    assert "Teklif" not in card


@pytest.mark.parametrize(("category", "label"), [
    (Category.ARA, "📞 <b>ARA</b>"), (Category.RISKLI_UCUZ, "⚠️ <b>RİSKLİ AMA UCUZ</b>"),
    (Category.DOLANDIRICILIK, "🚨 <b>DOLANDIRICILIK ŞÜPHESİ</b>"), (Category.ALINMAZ, "❌ <b>ALINMAZ</b>"),
])
def test_card_starts_with_the_verdict(category: Category, label: str) -> None:
    card = t.listing_card(_verdict(category), listing=LISTING, facts=_facts())
    assert card.splitlines()[:2] == [label, "<b>Toyota Corolla 1.8 Hybrid Dream</b>"]
    warning = [line for line in card.splitlines() if line.startswith("⚠️ ") and "göndermeyin" in line]
    assert len(warning) == (1 if category is Category.DOLANDIRICILIK else 0)  # the one extra line of 🚨


def test_scam_card_warning_names_the_signal() -> None:
    card = t.listing_card(_verdict(Category.DOLANDIRICILIK), listing=LISTING, facts=_facts(),
                          scam_signals=["", "yabancı telefon numarası <b>"])
    assert "⚠️ yabancı telefon numarası &lt;b&gt; — para göndermeyin" in card.splitlines()
    assert t.card_warning_line() == "⚠️ Dolandırıcılık işareti var — kapora / ön ödeme göndermeyin"


def test_paint_and_replaced_texts() -> None:
    assert t.card_paint_text(None) == "bilinmiyor" and t.card_replaced_text(None) == "bilinmiyor"
    partial = _facts({Part.HOOD: PartStatus.ORIGINAL, Part.ROOF: PartStatus.ORIGINAL})
    assert t.card_paint_text(partial) == "bilinmiyor"  # 'kaput, tavan orijinal' is not 'yok'
    assert t.card_replaced_text(partial) == "bilinmiyor"
    clean = _facts(all_original=True, tramer=TramerInfo(declared_none=True))
    assert t.card_damage_lines(clean) == ["🎨 Boya: yok", "🔧 Değişen: yok", "🧾 Tramer: yok"]
    assert t.card_damage_line(clean) == "🎨 Boya: yok · 🔧 Değişen: yok · 🧾 Tramer: yok"  # bot lists
    assert t.card_damage_lines(None, row_level=True) == ["🎨 Boya / değişen / tramer: ilanda bak"]
    assert t.card_damage_lines(None) == ["🎨 Boya: bilinmiyor", "🔧 Değişen: bilinmiyor", "🧾 Tramer: bilinmiyor"]
    many = _facts({Part.REAR_BUMPER: PartStatus.PAINTED, Part.HOOD: PartStatus.PAINTED,
                   Part.FRONT_LEFT_DOOR: PartStatus.PUTTY, Part.ROOF: PartStatus.PAINTED,
                   Part.REAR_LEFT_FENDER: PartStatus.STRAIGHTENED}, all_original=True)
    assert t.card_paint_text(many) == "kaput, tavan, arka tampon +2"  # hood and roof first, then '+N'
    assert t.card_replaced_text(many) == "yok"
    worked = _facts({Part.A_PILLAR_LEFT: PartStatus.WELDED, Part.FRONT_RIGHT_FENDER: PartStatus.REPLACED})
    assert t.card_replaced_text(worked) == "sağ ön çamurluk, sol A direği (işlemli)"
    assert t.card_paint_text(_facts(full_repaint=True)) == "komple boya"
    pillar = _facts({Part.B_PILLAR_LEFT: PartStatus.PAINTED})
    assert t.card_paint_text(pillar) == "sol B direği"  # short names: no '(orta direk)' on a card
    assert t.card_part_name(Part.B_PILLAR_RIGHT) == "sağ B direği" and t.card_part_name(Part.HOOD) == "kaput"


def test_tramer_texts() -> None:
    assert t.card_tramer_text(None) == "bilinmiyor"
    assert t.card_tramer_text(_facts()) == "bilinmiyor"
    assert t.card_tramer_text(_facts(tramer=TramerInfo(declared_none=True))) == "yok"
    assert t.card_tramer_text(_facts(tramer=TramerInfo(total_tl=35_500))) == "35.500 TL"
    assert t.card_tramer_line(_facts(tramer=TramerInfo())) == "🧾 Tramer: bilinmiyor"


def test_price_and_year_km_variants() -> None:
    assert t.card_price_text(None) == "fiyat belirsiz" and t.card_price_html(None) == "💰 bilinmiyor"
    kdv = PriceInfo(raw="1.050.000 + KDV", status=PriceStatus.KDV_HARIC, amount=1_050_000, cash=1_260_000)
    assert t.card_price_text(kdv) == "1.260.000 TL (KDV dahil)"
    assert t.card_price_html(kdv) == "💰 <b>1.260.000 TL</b> (KDV dahil)"
    down = PriceInfo(raw="350000", status=PriceStatus.PESINAT, amount=350_000)
    assert t.card_price_text(down) == "350.000 TL (peşinat fiyatı)"
    assert t.card_price_html(down) == "💰 <b>350.000 TL</b> (peşinat fiyatı)"
    assert t.card_year_km_text(make_listing(km=None)) == "2020 · km bilinmiyor"
    assert t.card_year_km_text(make_listing(model_year=None, km=148_000)) == "yıl bilinmiyor · 148.000 km"


def test_title_skips_repeated_words_and_card_marks_deep_results() -> None:
    listing = make_listing(make="Renault", model="Renault Clio 1.0 TCe", engine_text="1.0 TCe X-Tronic",
                           package_text="Touch", model_year=2022)
    assert t.card_title(listing) == "Renault Clio 1.0 TCe X-Tronic Touch"
    assert t.card_title(make_listing(make=None, model=None, engine_text=None)) == "Araç"
    card = t.listing_card(_verdict(Category.ARA, stage=Stage.DEEP), listing=listing, facts=_facts())
    assert card.splitlines()[:3] == ["📞 <b>ARA</b> (derin analiz)", "<b>Renault Clio 1.0 TCe X-Tronic Touch</b>",
                                     "2022 · 120.000 km"]


def test_card_without_listing_uses_the_verdict() -> None:
    card = t.listing_card(_verdict(url="javascript:alert(1)"))
    assert card.splitlines() == [
        "✅ <b>ALINIR</b>",
        "<b>Corolla 1.8 Hybrid 2020</b>",
        "yıl / km bilinmiyor",
        "💰 <b>1.199.000 TL</b>",
        "🤝 Teklif: 1.160.000 TL",
        "🎨 Boya: bilinmiyor",
        "🔧 Değişen: bilinmiyor",
        "🧾 Tramer: bilinmiyor",
    ]
    assert t.card_url(None, _verdict(url="javascript:alert(1)")) is None  # never a javascript: button
    assert t.card_url(None, _verdict()) == "https://www.sahibinden.com/ilan/1/detay"


def test_card_url_takes_only_plain_http_links() -> None:
    assert t.card_url(make_listing(url="https://example.com/ilan 1")) is None  # whitespace: Telegram refuses it
    assert t.card_url(make_listing(url="https://example.com/" + "x" * 3000)) is None
    assert t.card_url(make_listing(url=None)) is None
    assert t.card_url(make_listing(url="http://example.com/a?x=1&y=2")) == "http://example.com/a?x=1&y=2"


def test_card_escapes_and_stays_within_the_caption_limit() -> None:
    hostile = make_listing(model="<script>alert(1)</script> & Co " * 20, city="<b>Konya</b>",
                           package_text="<i>Dream</i>", url="https://example.com/ilan?a=1&b=\"2\"" + "x" * 3000)
    card = t.listing_card(_verdict(), listing=hostile, facts=_facts())
    assert_valid_html(card)
    assert "<script>" not in card and "Konya" not in card  # the city is not on the card
    assert t.tg_len(card) <= t.TELEGRAM_CAPTION_LIMIT
    short = t.listing_card(_verdict(), listing=LISTING, facts=_facts(), max_len=40)
    assert t.tg_len(short) <= 40 and short.startswith("✅ <b>ALINIR</b>")
    assert_valid_html(short)
    tiny = t.listing_card(_verdict(), listing=LISTING, facts=_facts(), max_len=10)
    assert t.tg_len(tiny) <= 10 and tiny.startswith("<b>") and tiny.endswith("</b>")


# --------------------------------------------------------------------------- lists, summary, detail


def test_card_row_for_bot_lists() -> None:
    evaluation = make_evaluation(category=Category.ARA)
    facts = _facts({Part.TRUNK_LID: PartStatus.PAINTED}, tramer=TramerInfo(declared_none=True))
    row = t.card_row(LISTING, evaluation, facts, index=3, status="Mesaj atıldı")
    assert row.splitlines() == [
        "3. 📞 <b>ARA</b> · <b>Toyota Corolla 1.8 Hybrid Dream</b> [Mesaj atıldı] <i>#1</i>",
        '    2020 · 120.000 km · 💰 <b>1.199.000 TL</b> · 🤝 Teklif: 1.160.000 TL · 🔗 <a href="https://www.sahibinden.com/ilan/'
        'vasita-1234567890/detay">İlana git</a>',
        "    🎨 Boya: bagaj kapağı · 🔧 Değişen: bilinmiyor · 🧾 Tramer: yok",
    ]
    marked = t.card_row(make_listing(extra={"detail_known": True, "benim_kararim": "alinir"}), evaluation, facts,
                        index=1)
    assert "[benim kararım: ✅ Alınır]" in marked.splitlines()[0]  # U21: the user's mark next to the verdict
    assert_valid_html(row)
    assert "Konya" not in row  # no city / distance in the lists either
    rows_only = t.card_row(ROW, evaluation, _facts(), index=2)
    assert rows_only.splitlines()[2] == "    🎨 Boya / değişen / tramer: ilanda bak"
    filtered = make_evaluation(category=None, filter_result=FilterResult.fail(FilterStep.F2, [reason("bant dışı")]))
    assert t.card_row(LISTING, filtered, None, index=1).startswith("1. Elendi (F2) · <b>Toyota")
    assert t.card_row(LISTING, None, None, index=1).startswith("1. Karar yok · <b>Toyota")


def test_alinmaz_line_names_the_main_reason() -> None:
    listing = make_listing(model="Megane", engine_text="1.5 dCi", model_year=2018, url="https://www.arabam.com/ilan/x/123")
    evaluation = make_evaluation(category=Category.ALINMAZ, reasons=[
        reason("2 boyalı parça", severity=Severity.F1), reason("kaput boyalı", severity=Severity.R, part=Part.HOOD)])
    assert t.alinmaz_line(listing, evaluation) == (
        '<a href="https://www.arabam.com/ilan/x/123">Toyota Megane 1.5 dCi</a> · 2018 · 1.199.000 TL · kaput boyalı')
    assert t.main_reason(make_evaluation(category=Category.ALINMAZ)) is None
    assert t.alinmaz_line(make_listing(url=None, model_year=None), make_evaluation(category=Category.ALINMAZ)) == (
        "Toyota Corolla 1.8 Hybrid · 1.199.000 TL")


def test_detail_texts_hold_the_full_analysis(settings: Settings) -> None:
    evaluation = make_evaluation(reasons=[reason("sağ ön çamurluk boyalı", severity=Severity.F1,
                                                 part=Part.FRONT_RIGHT_FENDER)])
    texts = t.detail_texts(LISTING, evaluation, settings=settings, deep_pending=True)
    joined = "\n".join(texts)
    assert texts[0].startswith("<b>✅ ALINIR · Corolla 1.8 Hybrid 2020 · 1.199.000 TL")
    assert "⏳ Derin analiz sürüyor…" in joined and "Hasar özeti" in joined and "Satın alma kontrol listesi" in joined
    for text in texts:
        assert_valid_html(text)
    deep = make_evaluation(id=7, stage=Stage.DEEP, category=Category.ALINIR, report={"ozet": "Temiz araç <b>."},
                           created_at=datetime(2026, 11, 30, 14, 5, tzinfo=tr_tz()))
    later = make_evaluation(id=8, category=Category.ALINIR)
    joined = "\n".join(t.detail_texts(LISTING, later, settings=settings, deep=deep))
    assert "<b>Derin analiz</b>\n30.11.2026 14:05 · ✅ ALINIR" in joined and "Temiz araç &lt;b&gt;." in joined
    filtered = make_evaluation(category=None, filter_result=FilterResult.fail(FilterStep.F4, [reason("LPG var")]))
    assert t.detail_texts(LISTING, filtered, settings=settings) == [
        "Elendi (F4 · ağır hasar / LPG / ticari geçmiş): Corolla 1.8 Hybrid 2020 · 1.199.000 TL — LPG var"]


# --------------------------------------------------------------------------- Gözcü texts (U12)


def test_gozcu_alert_texts() -> None:
    assert t.gozcu_challenge_text("sahibinden") == (
        "⚠️ Gözcü durdu: sahibinden doğrulama istiyor. Windows VM'de o sekmeyi açıp doğrulayın, sonra eklentide "
        "\"Yeniden başlat\"a basın.")  # the popup's button for a stopped tab (extension 1.2)
    assert t.gozcu_challenge_text("arabam").startswith("⚠️ Gözcü durdu: arabam doğrulama istiyor.")
    assert t.gozcu_silent_text(45) == "⚠️ Gözcü sessiz: 45 dakikadır veri gelmiyor (Windows VM açık mı?)"
    assert t.gozcu_silent_text(61.7) == "⚠️ Gözcü sessiz: 61 dakikadır veri gelmiyor (Windows VM açık mı?)"
    assert t.gozcu_recovered_text("arabam") == "✅ Gözcü yeniden çalışıyor: arabam"
    assert t.gozcu_recovered_text() == "✅ Gözcü yeniden çalışıyor."
    assert t.gozcu_challenge_text("<b>x</b>").startswith("⚠️ Gözcü durdu: &lt;b&gt;x&lt;/b&gt; doğrulama")
    assert [t.gozcu_site_label(s) for s in ("sahibinden", "Arabam", "yeni-site", None)] == [
        "sahibinden", "arabam", "yeni-site", "bilinmeyen site"]
    since = datetime(2026, 11, 30, 9, 15, tzinfo=tr_tz())
    assert t.gozcu_alert_key("challenge", site="Arabam", since=since) == (
        "gozcu:challenge:arabam:2026-11-30T09:15:00.000000+03:00")
    assert t.gozcu_alert_key("silent", since=since).startswith("gozcu:silent:hepsi:")
    for text in (t.gozcu_challenge_text("arabam"), t.gozcu_silent_text(50), t.gozcu_recovered_text("sahibinden")):
        assert_valid_html(text)


def test_only_the_two_gozcu_sites_have_labels() -> None:
    # U20 and U22: the removed Gözcü sites have no label of their own any more
    for removed in ("dod", "carvak", "borusannext", "spoticar"):
        assert removed not in t.LISTING_SOURCE_LABELS_TR and removed not in t.GOZCU_SITE_LABELS_TR, removed
    assert set(t.GOZCU_SITE_LABELS_TR) == {"sahibinden", "arabam"}


# --------------------------------------------------------------------------- U16 / U17 / U19 card lines


def _eval_with(category: Category, **extra: object) -> object:
    from kelepir.core.models import Scores

    row_level = bool(extra.pop("row_level", False))
    return make_evaluation(category=category, scores=Scores(r=-0.10, row_level=row_level, extra=dict(extra)))


def test_firsat_card_uses_the_firsat_verdict_line() -> None:
    """U17: an ✅ ALINIR the rules mark ⭐ FIRSAT starts with '⭐ <b>FIRSAT</b>' (stored as ALINIR)."""
    evaluation = _eval_with(Category.ALINIR, firsat=True, price_band="firsat")
    card = t.listing_card(_verdict(), listing=LISTING, facts=_facts(), evaluation=evaluation)
    assert card.splitlines()[0] == "⭐ <b>FIRSAT</b>"
    assert card.splitlines()[4] == "🤝 Teklif: 1.160.000 TL"
    plain = t.listing_card(_verdict(), listing=LISTING, facts=_facts(), evaluation=_eval_with(Category.ALINIR))
    assert plain.splitlines()[0] == "✅ <b>ALINIR</b>"


def test_the_rules_offer_wins_and_favourites_get_their_line() -> None:
    """U17/U19 acceptance shape: Corolla 1.8 Hybrid favourite, 📞 ARA, olur 🟢, the rules' offer."""
    evaluation = _eval_with(
        Category.ARA, offer={"opening": 1_170_000, "target": 1_190_000, "line": "🤝 Teklif: 1.170.000 TL"},
        favourite={"key": "corolla_hybrid", "label": "Toyota 1.8 Hybrid", "budget_ceiling": 1_200_000,
                   "km_no_penalty_max": 220_000},
        olur={"score": 78, "level": "yuksek", "emoji": "🟢", "label": "🟢 yüksek"})
    listing = make_listing(package_text="Dream", model_year=2019, km=180_000, extra={"detail_known": True},
                           price=PriceInfo(raw="1.220.000 TL", status=PriceStatus.NAKIT, amount=1_220_000,
                                           cash=1_220_000))
    lines = t.listing_card(_verdict(Category.ARA, price_cash=1_220_000), listing=listing,
                           facts=_facts({Part.REAR_RIGHT_DOOR: PartStatus.PAINTED,
                                         Part.REAR_RIGHT_FENDER: PartStatus.PAINTED}, all_original=True,
                                        tramer=TramerInfo(total_tl=35_000)),
                           evaluation=evaluation).splitlines()
    assert lines[:6] == ["📞 <b>ARA</b>", "<b>Toyota Corolla 1.8 Hybrid Dream</b>", "2019 · 180.000 km",
                         "💰 <b>1.220.000 TL</b>", "🤝 Teklif: 1.170.000 TL", "⭐ Favori · Olur: 🟢 yüksek"]
    assert lines[6:] == ["🎨 Boya: sağ arka çamurluk, sağ arka kapı", "🔧 Değişen: yok", "🧾 Tramer: 35.000 TL"]


def test_no_offer_line_for_alinmaz_scam_or_pending() -> None:
    for evaluation in (_eval_with(Category.ALINMAZ), _eval_with(Category.ARA, row_level=True),
                       _eval_with(Category.ARA, hidden=True, hidden_reason="kaput değişen")):
        card = t.listing_card(_verdict(evaluation.category), listing=LISTING, facts=_facts(), evaluation=evaluation)
        assert "Teklif" not in card
    pending = _eval_with(Category.ARA, row_level=True)
    assert t.listing_card(_verdict(Category.ARA), listing=ROW, facts=_facts(),
                          evaluation=pending).splitlines()[0] == "⏳ <b>İnceleniyor</b>"
