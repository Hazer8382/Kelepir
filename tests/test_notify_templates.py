"""Verdict texts: headline format, HTML escaping, Telegram length limits and splitting."""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest
from helpers_ui import make_evaluation, make_listing, reason

from kelepir.core.enums import (
    Category,
    Delivery,
    FactSource,
    FilterStep,
    LpgState,
    Part,
    PartStatus,
    PriceStatus,
    Severity,
    Stage,
)
from kelepir.config.settings import Settings
from kelepir.core.models import (
    Fact,
    FairValue,
    FilterResult,
    Negotiation,
    PriceInfo,
    Question,
    Scenario,
    Scores,
    Verdict,
)
from kelepir.notify import templates as t


class _TagChecker(HTMLParser):
    """Checks that a Telegram HTML fragment only uses allowed tags and is balanced."""

    ALLOWED = {"b", "i", "code", "a", "pre", "u", "s"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self.ALLOWED:
            self.errors.append(f"tag {tag}")
        self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unbalanced {tag}")
        else:
            self.stack.pop()


def assert_valid_html(fragment: str) -> None:
    checker = _TagChecker()
    checker.feed(fragment)
    checker.close()
    assert not checker.errors and not checker.stack, (checker.errors, checker.stack, fragment[:200])
    # every '<' that is not a tag of ours must be escaped
    assert not re.search(r"<(?!/?(b|i|code|a|pre|u|s)[ >])", fragment)


# --------------------------------------------------------------------------- formatters


def test_format_tl_and_km() -> None:
    assert t.format_tl(1_199_000) == "1.199.000 TL"
    assert t.format_tl(950) == "950 TL"
    assert t.format_tl(-12_500) == "-12.500 TL"
    assert t.format_tl(None) == "fiyat belirsiz"
    assert t.format_km(148_000) == "148.000 km"
    assert t.format_km(None) == "km bilinmiyor"


def test_number_and_percent_formatting() -> None:
    assert t.format_number(7.5) == "7,5"
    assert t.format_number(8.0) == "8"
    assert t.format_number(10, decimals=0) == "10"
    assert t.format_pct(-0.10) == "%10"
    assert t.format_pct(0.055, decimals=1) == "%5,5"


def test_r_phrase_and_no_distance() -> None:
    assert t.r_phrase(-0.10) == "piyasanın %10 altı"
    assert t.r_phrase(0.05) == "piyasanın %5 üstü"
    assert t.r_phrase(-0.004) == "piyasa fiyatında"
    assert t.r_phrase(None) is None
    # U21: the distance to Konya is never shown; the old distance formatter is gone
    assert not hasattr(t, "distance_phrase")


def test_escape_html_and_strip() -> None:
    assert t.escape_html("A & B <x>") == "A &amp; B &lt;x&gt;"
    assert t.escape_html('"tırnak"') == '"tırnak"'
    assert t.strip_html("<b>1 &lt; 2</b> &amp; <i>3</i>") == "1 < 2 & 3"


def test_tg_len_counts_utf16_units() -> None:
    assert t.tg_len("abc") == 3
    assert t.tg_len("📞") == 2  # outside the BMP
    assert t.tg_len("✅") == 1


# --------------------------------------------------------------------------- headline


def test_headline_alinir_matches_spec_example(settings: Settings) -> None:
    listing = make_listing(engine_text="Hybrid")
    ev = make_evaluation()
    verdict = t.build_verdict(listing, ev, settings=settings)
    # the city, never the distance to it (user decision 2026-11-30, spec 8)
    assert verdict.headline == "✅ ALINIR · Corolla Hybrid 2020 · 1.199.000 TL · Konya · piyasanın %10 altı → HEMEN ARA"


def test_headline_alinmaz_lists_reasons_instead_of_action(settings: Settings) -> None:
    listing = make_listing(model="Megane", engine_text="1.5 dCi", model_year=2018, price=PriceInfo(
        raw="1.050.000", status=PriceStatus.NAKIT, amount=1_050_000, cash=1_050_000))
    ev = make_evaluation(
        category=Category.ALINMAZ,
        delivery=Delivery.SILENT,
        rule_row=1,
        reasons=[reason("kaput boyalı", severity=Severity.R, part=Part.HOOD), reason("tramer %18", severity=Severity.R)],
    )
    verdict = t.build_verdict(listing, ev, settings=settings)
    assert verdict.headline == "❌ ALINMAZ · Megane 1.5 dCi 2018 · 1.050.000 TL · kaput boyalı, tramer %18"
    assert verdict.action is None
    assert verdict.seller_message is None


def test_ara_action_uses_first_question_in_priority_order(settings: Settings) -> None:
    ev = make_evaluation(
        category=Category.ARA,
        rule_row=7,
        scores=Scores(r=-0.12, distance_km=120),
        questions=[Question(code="lpg", text="LPG var mı?", priority=40), Question(code="hood", text="Kaput boyalı mı?", priority=10)],
    )
    verdict = t.build_verdict(make_listing(city="Ankara"), ev, settings=settings)
    assert verdict.questions == ["Kaput boyalı mı?", "LPG var mı?"]
    assert verdict.action == "piyasanın %12 altı → ARA · sor: Kaput boyalı mı?"
    assert "· Ankara ·" in verdict.headline and "120 km" not in verdict.headline  # no distance anywhere
    detail = "\n".join(t.full_text(verdict))
    assert "120 km" not in detail and "Uzaklık" not in detail
    assert verdict.seller_message is not None and "1) Kaput boyalı mı?" in verdict.seller_message


@pytest.mark.parametrize(
    ("row", "expected"),
    [(5, "ilanı aç, ekran görüntüsü at"), (8, "pazarlıkla bütçeye girebilir"), (9, "fiyat teyidi gerekli"),
     (2, "nakit fiyatı sor")],
)
def test_ara_rows_have_spec_actions(row: int, expected: str, settings: Settings) -> None:
    ev = make_evaluation(category=Category.ARA, rule_row=row)
    verdict = t.build_verdict(make_listing(), ev, settings=settings)
    assert expected in (verdict.action or "")


def test_risky_and_scam_actions(settings: Settings) -> None:
    risky = make_evaluation(category=Category.RISKLI_UCUZ, rule_row=4, scores=Scores(r=-0.25),
                            reasons=[reason("C direğinde lokal işlem", severity=Severity.X)])
    v1 = t.build_verdict(make_listing(), risky, settings=settings)
    assert v1.action == "piyasanın %25 altı · C direğinde lokal işlem → DİKKATLİ İNCELE"
    scam = make_evaluation(category=Category.DOLANDIRICILIK, rule_row=3, scores=Scores(r=-0.4),
                           reasons=[reason("kapora istiyor", severity=Severity.R)])
    v2 = t.build_verdict(make_listing(), scam, settings=settings)
    assert v2.headline.startswith("🚨 DOLANDIRICILIK ŞÜPHESİ")
    assert "UZAK DUR" in (v2.action or "")


def test_filtered_evaluation_has_no_verdict_but_a_line(settings: Settings) -> None:
    ev = make_evaluation(category=None, filter_result=FilterResult.fail(
        FilterStep.F2, [reason("nakit fiyat 1.400.000 TL, bant dışı")]))
    with pytest.raises(ValueError):
        t.build_verdict(make_listing(), ev, settings=settings)
    line = t.filtered_text(make_listing(), ev)
    assert line.startswith("Elendi (F2 · fiyat bandı)") and "bant dışı" in line


# --------------------------------------------------------------------------- sections


def _rich_evaluation() -> object:
    return make_evaluation(
        negotiation=Negotiation(
            prior_pct=6.5,
            prior_range_pct=(5.0, 8.0),
            expected_final=1_130_000,
            p_final_le_budget=0.62,
            budget=1_150_000,
            scenarios=[Scenario(name="iyi", final_price=1_100_000, probability=0.3),
                       Scenario(name="olasi", final_price=1_130_000), Scenario(name="kotu", final_price=1_170_000)],
            levers=["sol arka çamurluk boyalı"],
        ),
        fair_value=FairValue(p25=1_250_000, p50=1_330_000, p75=1_400_000, n=23, k=1_420_000),
        scores=Scores(r=-0.10, r_threshold=-0.08, distance_km=0.0, resale="kolay", resale_blockers=[]),
        reasons=[reason("sağ ön çamurluk boyalı", severity=Severity.F1, part=Part.FRONT_RIGHT_FENDER),
                 reason("tramer kaydı teyit edilecek", severity=Severity.F2)],
        questions=[Question(code="tramer", text="Tramer kaydı ne kadar?", priority=20)],
    )


def test_sections_contain_spec_body_parts(settings: Settings) -> None:
    verdict = t.build_verdict(make_listing(), _rich_evaluation(), settings=settings)
    titles = list(verdict.sections)
    # U17: every ✅/⭐/📞 carries its offer first (opening = price - max(25,000 TL, 3 %), down to 5,000)
    assert titles[:3] == ["Teklif", "Bütçe senaryoları", "Hasar özeti"]
    assert verdict.sections["Teklif"].splitlines()[0] == "🤝 Açılış teklifi: 1.160.000 TL"
    assert "Pazarlık her zaman yapılır" in verdict.sections["Teklif"]
    assert {"Fiyat", "Teyit edilecekler", "Sorular"} <= set(titles)
    assert "İyi: 1.100.000 TL (olasılık %30)" in verdict.sections["Bütçe senaryoları"]
    assert "Bütçe (1.150.000 TL) içinde kalma olasılığı: %62" in verdict.sections["Bütçe senaryoları"]
    assert "benzer 23 ilan · güven düşük" in verdict.sections["Fiyat"]
    assert "Fark: piyasanın %10 altı (eşik: %8 altı)" in verdict.sections["Fiyat"]
    assert verdict.resale_line == "Satış: kolay"


def test_deep_report_sections_come_with_ozet_first(settings: Settings) -> None:
    ev = make_evaluation(stage=Stage.DEEP, report={
        "kirmizi_bayraklar": ["yok"],
        "ozet": "Temiz araç.",
        "pazarlik": {"acilis": "1.120.000", "kozlar": ["lastikler eski", "bakım yaklaşıyor"]},
    })
    verdict = t.build_verdict(make_listing(), ev, settings=settings)
    assert list(verdict.sections)[0] == "Özet"
    assert verdict.sections["Pazarlık"].splitlines()[0] == "Açılış: 1.120.000 TL"
    assert "• lastikler eski" in verdict.sections["Pazarlık"]
    assert t.caption(verdict).count("🔎 Derin analiz sonucu") == 1


# --------------------------------------------------------------------------- escaping and limits


def _hostile_verdict(sections: dict[str, str] | None = None) -> Verdict:
    return Verdict(
        category=Category.ARA,
        headline="📞 ARA · <script>alert(1)</script> & Co · 1.000.000 TL",
        car_label="<script>alert(1)</script> & Co",
        reasons=["kaput <b>boyalı</b> & tavan?"] * 3,
        questions=["Tramer < 10.000 mi?", "LPG & CNG?"],
        sections=sections or {"Gerekçeler": "a <i>b</i> & c"},
        seller_message="Merhaba <b>test</b> & selam",
        url="https://example.com/ilan?a=1&b=2",
    )


def test_caption_escapes_and_respects_limit() -> None:
    verdict = _hostile_verdict()
    cap = t.caption(verdict)
    assert t.tg_len(cap) <= 900
    assert "<script>" not in cap and "&lt;script&gt;" in cap
    assert "&amp;" in cap
    assert_valid_html(cap)


def test_caption_truncates_an_overlong_headline() -> None:
    verdict = _hostile_verdict().model_copy(update={"headline": "✅ " + "çok uzun & <başlık> " * 200})
    cap = t.caption(verdict, max_len=300)
    assert t.tg_len(cap) <= 300
    assert cap.startswith("<b>") and cap.endswith("</b>") or "</b>\n" in cap
    assert_valid_html(cap)


def test_full_text_splits_long_reports_into_valid_chunks() -> None:
    long_body = "\n".join(f"{i}. satır <tehlikeli> & işaret — " + "x" * 60 for i in range(400))
    one_long_line = "y&" * 5000
    verdict = _hostile_verdict({"Uzun bölüm": long_body, "Tek satır": one_long_line, "Kısa": "ok"})
    chunks = t.full_text(verdict)
    assert len(chunks) > 3
    for chunk in chunks:
        assert t.tg_len(chunk) <= 4096
        assert_valid_html(chunk)
    joined = "".join(t.strip_html(c) for c in chunks)
    assert "399. satır <tehlikeli> & işaret" in joined
    assert joined.count("y&") == 5000
    assert chunks[0].startswith("<b>📞 ARA · &lt;script&gt;")
    assert "<code>Merhaba &lt;b&gt;test&lt;/b&gt; &amp; selam</code>" in "".join(chunks)


def test_full_text_with_small_limit() -> None:
    verdict = _hostile_verdict({"Bölüm": "kelime " * 300})
    chunks = t.full_text(verdict, max_len=200)
    assert all(t.tg_len(c) <= 200 for c in chunks)
    for chunk in chunks:
        assert_valid_html(chunk)


def test_full_text_never_exceeds_telegram_limit_even_if_asked() -> None:
    verdict = _hostile_verdict({"Bölüm": "z" * 9000})
    assert all(t.tg_len(c) <= 4096 for c in t.full_text(verdict, max_len=10_000))


def test_split_html_lines_keeps_lines_whole() -> None:
    text = "\n".join(f"<b>{i}</b> satır" for i in range(1000))
    parts = t.split_html_lines(text, max_len=500)
    assert all(t.tg_len(p) <= 500 for p in parts)
    for part in parts:
        assert_valid_html(part)
    assert sum(p.count("satır") for p in parts) == 1000


def test_plain_text_contains_everything_without_tags(settings: Settings) -> None:
    verdict = t.build_verdict(make_listing(url="https://example.com/x"), _rich_evaluation(), settings=settings)
    text = t.plain_text(verdict)
    assert text.splitlines()[0] == verdict.headline
    assert "Sorular:" in text and "Tramer kaydı ne kadar?" in text
    assert "<b>" not in text and text.rstrip().endswith("https://example.com/x")


# --------------------------------------------------------------------------- facts and deltas


def test_describe_fact_variants() -> None:
    hood = Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.SELLER_PHONE)
    assert t.describe_fact(hood) == "motor kaputu orijinal (satıcı, telefon)"
    assert t.describe_fact(Fact(field="lpg", value=LpgState.NONE.value, source=FactSource.USER)) == "LPG yok (kullanıcı notu)"
    tramer = Fact(field="tramer", value={"records": [{"amount_tl": 12000, "year": 2023}]}, source=FactSource.USER)
    assert t.describe_fact(tramer, with_source=False) == "tramer 12.000 TL (2023)"
    assert t.describe_fact(Fact(field="heavy_damage", value=False, source=FactSource.REPORT)) == (
        "ağır hasar kaydı yok (ekspertiz raporu)")
    assert t.describe_fact(Fact(field="km", value=148000, source=FactSource.LISTING), with_source=False) == "km: 148.000 km"


def test_delta_text_matches_spec_shape() -> None:
    old = make_evaluation(category=Category.ARA, questions=[Question(code="hood", text="Kaput boyalı mı?")])
    new = make_evaluation(
        category=Category.ALINIR,
        facts=[Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.SELLER_PHONE)],
    )
    text = t.delta_text(old, new)
    assert text.startswith("ARA → ✅ ALINIR: motor kaputu orijinal (satıcı, telefon)")
    assert "netleşti: Kaput boyalı mı?" in text


def test_delta_text_unchanged_and_filtered() -> None:
    same = make_evaluation(category=Category.ARA)
    assert t.delta_text(same, same) == "📞 ARA (değişmedi)"
    filtered = make_evaluation(category=None, filter_result=FilterResult.fail(FilterStep.F4, [reason("LPG var")]))
    assert t.delta_text(same, filtered).startswith("ARA → Elendi (F4)")


def test_alinir_has_purchase_checklist(settings: Settings) -> None:
    verdict = t.build_verdict(make_listing(), make_evaluation(), settings=settings)
    checklist = verdict.sections["Satın alma kontrol listesi"]
    assert "Toyota Plaza" in checklist and "TRAMER360 (660 TL) veya SMS 5664" in checklist
    assert "GÖS" in checklist and "kapora yok" in checklist
    clio = make_listing(make="Renault", model="Clio", engine_text="1.0 TCe X-Tronic")
    assert "Toyota Plaza" not in t.build_verdict(clio, make_evaluation(), settings=settings).sections[
        "Satın alma kontrol listesi"]
    ara = t.build_verdict(make_listing(), make_evaluation(category=Category.ARA), settings=settings)
    assert "Satın alma kontrol listesi" not in ara.sections


def test_previous_evaluation_adds_leading_delta(settings: Settings) -> None:
    quick = make_evaluation(category=Category.ARA)
    deep = make_evaluation(stage=Stage.DEEP, category=Category.ALINIR, report={"ozet": "Temiz."})
    verdict = t.build_verdict(make_listing(), deep, settings=settings, previous=quick)
    assert list(verdict.sections)[:2] == ["Değişiklik", "Özet"]
    assert verdict.sections["Değişiklik"].startswith("ARA → ✅ ALINIR")


def test_seller_message_and_report_sections_helpers() -> None:
    assert t.seller_message([]) is None
    msg = t.seller_message(["Kaput boyalı mı", "Tramer?"])
    assert msg == "Merhaba, ilanınızla ilgileniyorum. Birkaç sorum olacak: 1) Kaput boyalı mı? 2) Tramer? Teşekkürler."
    assert t.report_sections(None) == {}
    assert list(t.report_sections({"b_kisim": "x", "ozet": "y"})) == ["Özet", "B kisim"]


# --------------------------------------------------------------------------- U15-U21 presentation


def test_firsat_and_pending_headlines(settings: Settings) -> None:
    firsat = make_evaluation(scores=Scores(r=-0.12, extra={"firsat": True, "report_evidence": "belge"}))
    v = t.build_verdict(make_listing(), firsat, settings=settings)
    assert v.headline.startswith("⭐ FIRSAT · Corolla 1.8 Hybrid 2020 · 1.199.000 TL · Konya · piyasanın %12 altı")
    assert v.headline.endswith("→ HEMEN ARA")
    pending = make_evaluation(category=Category.ARA, rule_row=5, scores=Scores(r=-0.2, row_level=True))
    pv = t.build_verdict(make_listing(), pending, settings=settings)
    assert pv.headline.startswith("⏳ İnceleniyor · Corolla") and "ilan detayı bekleniyor" in pv.headline
    assert "Teklif" not in pv.sections  # nothing is known about the car yet (U16)
    row_alinmaz = make_evaluation(category=Category.ALINMAZ, rule_row=10, scores=Scores(r=0.3, row_level=True),
                                  reasons=[reason("pahalı")])
    assert t.build_verdict(make_listing(), row_alinmaz, settings=settings).headline.startswith("⏳ İnceleniyor")


def test_u18_first_action_asks_for_the_report(settings: Settings) -> None:
    by_rules = make_evaluation(scores=Scores(r=-0.05, extra={"first_action": "📄 Ekspertiz raporu iste"}))
    assert t.build_verdict(make_listing(), by_rules, settings=settings).action.endswith("→ 📄 Ekspertiz raporu iste")
    no_report = make_evaluation(scores=Scores(r=-0.05, extra={"report_evidence": None}))
    assert t.build_verdict(make_listing(), no_report, settings=settings).action.endswith(
        "→ 📄 Ekspertiz raporu iste")


def test_favourite_olur_and_reserve_sections(settings: Settings) -> None:
    evaluation = make_evaluation(category=Category.ARA, scores=Scores(r=0.04, extra={
        "favourite": {"key": "corolla_hybrid", "label": "Toyota 1.8 Hybrid", "budget_ceiling": 1_200_000,
                      "km_no_penalty_max": 220_000},
        "olur": {"score": 78, "level": "yuksek"},
        "maintenance_reserve": {"items": ["motor + invertör antifrizi", "e-CVT yağı"], "cost_tl": [30_000, 50_000],
                                "note": "Hibrit batarya 10 yaşına kadar güvencede."}}))
    sections = t.build_verdict(make_listing(), evaluation, settings=settings).sections
    assert sections["Olur ihtimali"].splitlines() == [
        "🟢 yüksek (78/100)",
        "⭐ Favori model: Toyota 1.8 Hybrid (pazarlık sonrası tavan 1.200.000 TL, 220.000 km'ye kadar km cezası yok)"]
    assert sections["Yakın bakım rezervi"].splitlines() == [
        "• motor + invertör antifrizi", "• e-CVT yağı", "Toplam ayırın: 30.000–50.000 TL",
        "Hibrit batarya 10 yaşına kadar güvencede."]


def test_the_users_mark_the_distance_term_and_no_negotiation_never_show_wrong(settings: Settings) -> None:
    listing = make_listing(extra={"benim_kararim": "alinmaz"})
    evaluation = make_evaluation(category=Category.ALINMAZ, rule_row=10, scores=Scores(r=0.02),
                                 reasons=[reason("pahalı: piyasanın %2 üstü (eşik %8; P1 kademe; uzaklık +2 puan)")],
                                 report={"pazarlik": "Fiyat iyi, pazarlığa gerek yok."}, stage=Stage.DEEP)
    v = t.build_verdict(listing, evaluation, settings=settings)
    assert v.sections["Benim kararım"] == "❌ Alınmaz (sistemin kararı: ❌ ALINMAZ)"
    text = t.plain_text(v)
    assert "uzaklık" not in text and "pazarlığa gerek yok" not in text and "pazarlık yine de yapılır" in text
    assert v.distance_km is None


def test_detail_texts_carry_the_ai_review_and_the_hidden_reason(settings: Settings) -> None:
    from kelepir.notify.verdicts import AiReview

    hidden = make_evaluation(category=Category.ALINMAZ, rule_row=1, scores=Scores(r=-0.3, extra={
        "hard_rule_reject": True, "hidden": True, "hidden_reason": "kesin kural: kaput değişen"}))
    joined = "\n".join(t.detail_texts(make_listing(), hidden, settings=settings,
                                      ai_review=AiReview("yok", "kesin kurala takıldı, gerek yok")))
    assert "<b>Neden listede yok</b>\nElenenler sayfasında: kesin kural: kaput değişen" in joined
    assert "<b>AI incelemesi</b>\nyapılmadı (kesin kurala takıldı, gerek yok)" in joined
    for text in t.detail_texts(make_listing(), hidden, settings=settings):
        assert_valid_html(text)
