"""Verdict texts (spec 8). Owner: G (interface).

First line (lock screen) = verdict + car + price + city + action, e.g.
``✅ ALINIR · Corolla Hybrid 2020 · 1.199.000 TL · Konya · piyasanın %10 altı → HEMEN ARA``
``❌ ALINMAZ · Megane 1.5 dCi 2018 · 1.050.000 TL · kaput boyalı, tramer %18``. The distance to the
base city is never shown (user decision 2026-11-30; it only tightens the price threshold).
Body: bütçe senaryoları, hasar özeti, fiyat ('benzer 23 ilan · güven orta'), teyit edilecekler,
sorular (elimination order), copyable seller message (``<code>``), masraf satırı, satış
kolaylığı. Photo caption <= 900 chars; text <= 4096 (split). HTML-escape every external string.

Design: :class:`~kelepir.core.models.Verdict` fields hold *plain* text. Only :func:`caption`,
:func:`full_text` and :func:`split_html_lines` produce Telegram HTML (everything escaped here);
the web panel renders the same plain fields through Jinja2 autoescaping. Lengths are measured
in UTF-16 code units, the way Telegram counts them (``📞`` = 2).

Simple Telegram card (U13; layout of U14, docs/decisions.md): :func:`listing_card` is the whole
listing message (photo caption or plain message), one item per line: verdict, make model package,
year · km, 💰 price, 🎨 boya, 🔧 değişen, 🧾 tramer (a row-level listing without damage data: one
'ilanda bak' line) and, for 🚨 only, one warning line; under it one row of inline buttons
'🔗 İlana git' (:func:`card_url`) and '📋 Detay'. The full analysis (:func:`full_text` of the
verdict) is sent on demand (:func:`detail_texts`). The same items are used by the bot's lists
(:func:`card_row`) and the ❌ ALINMAZ lines of /rapor (:func:`alinmaz_line`). Gözcü (U12): :func:`gozcu_challenge_text`, :func:`gozcu_silent_text`,
:func:`gozcu_recovered_text` are short forms; the alerts actually sent (incident with the
extension's reason, reminder, recovery, silence) are built in ``kelepir.app.gozcu``.
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kelepir.config.settings import Settings
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    Category,
    FactField,
    FactSource,
    FilterStep,
    LpgState,
    Part,
    PartStatus,
    PriceStatus,
    Severity,
    Stage,
)
from kelepir.core.models import (
    Evaluation,
    Fact,
    FactSheet,
    Listing,
    Negotiation,
    PriceInfo,
    Reason,
    Scores,
    TramerInfo,
    Verdict,
)
from kelepir.core.timeutil import to_db, to_tr
from kelepir.notify import verdicts as vv
from kelepir.rules.labels import part_text
from kelepir.valuation.costs import format_cost_line, purchase_costs

log = logging.getLogger(__name__)

TELEGRAM_CAPTION_LIMIT = 1024
TELEGRAM_TEXT_LIMIT = 4096
DEFAULT_CAPTION_MAX = 900
DEFAULT_TEXT_MAX = 4096

CATEGORY_NAMES_TR: dict[Category, str] = {
    Category.ALINIR: "ALINIR",
    Category.ARA: "ARA",
    Category.RISKLI_UCUZ: "RİSKLİ AMA UCUZ",
    Category.ALINMAZ: "ALINMAZ",
    Category.DOLANDIRICILIK: "DOLANDIRICILIK ŞÜPHESİ",
}

SOURCE_LABELS_TR: dict[FactSource, str] = {
    FactSource.LISTING: "ilan",
    FactSource.REPORT: "ekspertiz raporu",
    FactSource.SELLER_PHONE: "satıcı, telefon",
    FactSource.PHOTO: "fotoğraf",
    FactSource.USER: "kullanıcı notu",
    FactSource.CORPORATE_JSON: "kurumsal ilan",
    FactSource.ALERT_MAIL: "uyarı e-postası",
}

# Where a listing is published (ListingSource values; shown on panel rows and the listing page).
LISTING_SOURCE_LABELS_TR: dict[str, str] = {
    "sahibinden": "sahibinden",
    "arabam": "arabam",
    "renew": "Renew",
    "toyota": "Toyota 2. El",
    "otokoc": "Otokoç",
    "ford2el": "Ford 2.El",
    "otoshops": "Otoshops",
    "intercity": "Intercity",
    "nissan_nic": "Nissan 2. El",
    "user": "kendi gönderdiğin",
    "other": "diğer site",
}

FILTER_STEP_LABELS_TR: dict[FilterStep, str] = {
    FilterStep.F1: "model listesi",
    FilterStep.F2: "fiyat bandı",
    FilterStep.F3: "gerçek otomatik vites",
    FilterStep.F4: "ağır hasar / LPG / ticari geçmiş",
    FilterStep.F5: "genel değerlendirme",
    FilterStep.F6: "derin analiz",
}

SEVERITY_MARKS: dict[Severity, str] = {
    Severity.R: "❌",
    Severity.X: "⚠️",
    Severity.F2: "❓",
    Severity.F1: "•",
    Severity.A: "✓",
}

_SCENARIO_LABELS = {"iyi": "İyi", "olasi": "Olası", "kotu": "Kötü"}

_BOOL_FACT_TEXTS: dict[str, tuple[str, str]] = {
    FactField.HEAVY_DAMAGE.value: ("ağır hasar kaydı var", "ağır hasar kaydı yok"),
    FactField.FLOOD_FIRE.value: ("sel/yangın hasarı var", "sel/yangın hasarı yok"),
    FactField.AIRBAG_DEPLOYED.value: ("hava yastığı açılmış", "hava yastığı açılmamış"),
    FactField.TAXI_COMMERCIAL.value: ("taksi/ticari geçmiş var", "taksi/ticari geçmiş yok"),
    FactField.FLEET_RENTAL.value: ("filo/kiralık geçmişi var", "filo/kiralık geçmişi yok"),
    FactField.MA_PLATE.value: ("MA plaka", "MA plaka değil"),
    FactField.OTV_EXEMPT_RECENT.value: ("ÖTV muafiyetli (5 yıldan yeni)", "ÖTV muafiyeti yok"),
    FactField.PROXY_SALE.value: ("vekaletle satış", "vekaletle satış değil"),
    FactField.FULL_REPAINT.value: ("komple boyalı", "komple boya yok"),
    FactField.FILM_PPF.value: ("kaplama/PPF var", "kaplama/PPF yok"),
}

_LPG_TEXTS = {
    LpgState.NONE: "LPG yok",
    LpgState.PRESENT: "LPG var",
    LpgState.REMOVED: "LPG sökülmüş",
    LpgState.UNKNOWN: "LPG durumu bilinmiyor",
}

_FIELD_LABELS_TR = {
    FactField.KM.value: "km",
    FactField.FUEL.value: "yakıt",
    FactField.MODEL_YEAR.value: "model yılı",
    FactField.FIRST_REG_YEAR.value: "ilk tescil",
    FactField.PACKAGE.value: "paket",
    FactField.ENGINE.value: "motor",
    FactField.GEARBOX.value: "vites",
    FactField.BODY.value: "kasa",
    FactField.COLOR.value: "renk",
    FactField.PLATE.value: "plaka",
    FactField.PRICE_TEXT.value: "fiyat",
    FactField.OWNER_COUNT.value: "sahip sayısı",
    FactField.LISTING_DATE.value: "ilan tarihi",
    FactField.KM_ROLLBACK.value: "km düşürme",
}

# Known deep-report keys (ai.facts.report_from_analyze, top level and nested) -> Turkish titles;
# unknown keys are humanised ("b_kisim" -> "B kisim").
_REPORT_TITLES = {
    "ozet": "Özet",
    "özet": "Özet",
    "hasar_yorumu": "Hasar yorumu",
    "ekspertiz_ozeti": "Ekspertiz özeti",
    "kirmizi_bayraklar": "Kırmızı bayraklar",
    "eksik_bilgiler": "Eksik bilgiler",
    "saticiya_sorular": "Satıcıya sorular",
    "pazarlik": "Pazarlık",
    "senaryolar": "Senaryolar",
    "yakin_masraflar": "Yakın masraflar",
    "satis_kolayligi": "Satış kolaylığı",
    "model_arastirmasi": "Model araştırması",
    "model_arastirmasi_ozeti": "Model araştırması",
    "kaynaklar": "Kaynaklar",
    "ai_karar": "AI kararı",
    "ai_gerekceler": "AI gerekçeleri",
    "fiyat_itirazi": "Fiyat itirazı",
    "acilis": "Açılış",
    "hedef": "Hedef",
    "tavan": "Tavan",
    "kozlar": "Kozlar",
    "satici_derse": "Satıcı derse",
    "satici": "Satıcı",
    "cevap": "Cevap",
    "notlar": "Notlar",
    "not": "Not",
    "baslik": "Başlık",
    "aciklama": "Açıklama",
    "kalem": "Kalem",
    "tutar": "Tutar",
    "tutar_alt_tl": "Tutar (en az)",
    "tutar_ust_tl": "Tutar (en çok)",
    "seviye": "Seviye",
    "engeller": "Engeller",
    "kronik_sorunlar": "Kronik sorunlar",
    "geri_cagirmalar": "Geri çağırmalar",
    "fiyat_gozlemleri": "Fiyat gözlemleri",
    "kontrol_listesi": "Kontrol listesi",
    "url": "Adres",
}
# Report keys whose values are TL amounts (plus every key ending in "_tl").
_MONEY_KEYS = frozenset({"acilis", "hedef", "tavan", "tutar", "fiyat"})
_AMOUNT_TEXT_RE = re.compile(r"(\d{1,3}(?:[.,]\d{3})+|\d+)\s*(?:tl|₺)?", re.IGNORECASE)

_TAG_RE = re.compile(r"<[^>]+>")


# =========================================================================== small formatters


def escape_html(text: str) -> str:
    """Escape &, <, > for Telegram HTML parse mode."""
    return html.escape(str(text), quote=False)


def escape_attr(text: str) -> str:
    """Escape a value placed inside an HTML attribute (also quotes)."""
    return html.escape(str(text), quote=True)


def strip_html(text: str) -> str:
    """Telegram HTML -> plain text (fallback after a parse error; our own markup only)."""
    return html.unescape(_TAG_RE.sub("", text))


def tg_len(text: str) -> int:
    """Length as Telegram counts it (UTF-16 code units)."""
    return len(text.encode("utf-16-le")) // 2


def format_tl(amount: int | None) -> str:
    """Turkish thousands format: 1199000 -> '1.199.000 TL'."""
    if amount is None:
        return "fiyat belirsiz"
    value = int(amount)
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value):,}".replace(",", ".") + " TL"


def money_amount(value: Any) -> int | None:
    """TL amount of 1150000 / '1.150.000' / '1150000 TL' / '1.150.000 ₺'; None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    if isinstance(value, str):
        match = _AMOUNT_TEXT_RE.fullmatch(value.strip())
        if match:
            return int(re.sub(r"[.,]", "", match.group(1)))
    return None


def format_money_text(text: Any) -> str:
    """A price as written: a bare amount is shown as '1.150.000 TL'; other text stays as it is."""
    amount = money_amount(text)
    if amount is not None:
        return format_tl(amount)
    return "" if text is None else str(text)


def format_km(km: int | float | None) -> str:
    """148000 -> '148.000 km'; None -> 'km bilinmiyor'."""
    if km is None:
        return "km bilinmiyor"
    return f"{round(km):,}".replace(",", ".") + " km"


def format_number(value: float, *, decimals: int = 1) -> str:
    """Turkish decimal comma without trailing zeros: 7.5 -> '7,5', 8.0 -> '8', 10 -> '10'."""
    text = f"{value:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return text.replace(".", ",")


def format_pct(fraction: float, *, decimals: int = 0) -> str:
    """Fraction -> Turkish percent text: 0.1 -> '%10' (sign dropped)."""
    return "%" + format_number(abs(fraction) * 100, decimals=decimals)


def r_phrase(r: float | None) -> str | None:
    """'piyasanın %10 altı' / 'piyasanın %5 üstü' / 'piyasa fiyatında' (r is a fraction)."""
    if r is None:
        return None
    pct = round(abs(r) * 100)
    if pct == 0:
        return "piyasa fiyatında"
    return f"piyasanın %{pct} {'altı' if r < 0 else 'üstü'}"


def category_name(category: Category | None) -> str:
    """Name without emoji ('ARA'); 'Elendi' for filtered evaluations."""
    return CATEGORY_NAMES_TR[category] if category is not None else "Elendi"


def listing_source_label(source: Any) -> str:
    """'Renew', 'sahibinden', 'kendi gönderdiğin' ... for a ListingSource (or its value)."""
    value = str(getattr(source, "value", source) or "")
    return LISTING_SOURCE_LABELS_TR.get(value, value or "—")


def _clip(text: str | None, limit: int) -> str:
    if not text:
        return ""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: max(1, limit - 1)].rstrip() + "…"


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = " ".join(item.split()).casefold()
        if item and key not in seen:
            seen.add(key)
            out.append(item.strip())
    return out


# =========================================================================== fact descriptions


def _tramer_text(value: Any) -> str:
    try:
        info = value if isinstance(value, TramerInfo) else TramerInfo.model_validate(value)
    except Exception:
        return f"tramer: {value}"
    total = info.known_total
    if info.declared_none and not info.records and info.total_tl is None:
        return "tramer yok (beyan)"
    if total is None:
        return "tramer bilinmiyor"
    years = sorted({r.year for r in info.records if r.year})
    suffix = f" ({', '.join(str(y) for y in years)})" if years else ""
    return f"tramer {format_tl(total)}{suffix}"


def describe_fact(fact: Fact, *, with_source: bool = True) -> str:
    """Short Turkish description, e.g. 'motor kaputu orijinal (satıcı, telefon)'."""
    part = fact.part
    value = fact.value
    if part is not None:
        status_raw = value.get("status") if isinstance(value, Mapping) else value
        try:
            status = PartStatus(status_raw)
            status_text = status.label_tr.lower()
        except ValueError:
            status_text = str(status_raw)
        microns = value.get("microns") if isinstance(value, Mapping) else None
        text = f"{part.label_tr.lower()} {status_text}" + (f" ({microns} µm)" if microns else "")
    elif fact.field in _BOOL_FACT_TEXTS and isinstance(value, bool):
        yes, no = _BOOL_FACT_TEXTS[fact.field]
        text = yes if value else no
    elif fact.field == FactField.LPG.value:
        try:
            text = _LPG_TEXTS[LpgState(value)]
        except ValueError:
            text = f"LPG: {value}"
    elif fact.field == FactField.TRAMER.value:
        text = _tramer_text(value)
    elif fact.field == FactField.EKSPERTIZ.value:
        text = "ekspertiz raporu var"
    elif fact.field in (
        FactField.NOTE.value,
        FactField.MECHANICAL.value,
        FactField.LEGAL.value,
        FactField.SCAM_SIGNAL.value,
        FactField.MOTIVATED_SIGNAL.value,
    ):
        text = str(value)
    else:
        label = _FIELD_LABELS_TR.get(fact.field, fact.field.replace("_", " "))
        if fact.field == FactField.KM.value and isinstance(value, int):
            shown: Any = format_km(value)
        elif fact.field == FactField.PRICE_TEXT.value:
            shown = format_money_text(value)
        else:
            shown = value
        text = f"{label}: {shown}"
    if with_source:
        text += f" ({SOURCE_LABELS_TR.get(fact.source, str(fact.source))})"
    return text


# =========================================================================== verdict building


def _sorted_reasons(reasons: Sequence[Reason]) -> list[Reason]:
    return sorted(reasons, key=lambda r: -(r.severity.rank if r.severity is not None else -1))


def _first_reason(reasons: Sequence[Reason], severity: Severity) -> str | None:
    for reason in reasons:
        if reason.severity is severity:
            return reason.message
    return None


REPORT_ACTION = "📄 Ekspertiz raporu iste"


def _base_action(evaluation: Evaluation, questions: Sequence[str]) -> str | None:
    cat = evaluation.category
    row = evaluation.rule_row
    if vv.is_pending(evaluation):
        return vv.PENDING_ACTION
    if vv.is_inceleme(evaluation):
        return "🔍 İNCELE · kararı sen ver"
    if vv.is_ai_pending(evaluation):
        return f"{vv.AI_PENDING_LINE} · ara, teklif ver" if row != 2 else f"{vv.AI_PENDING_LINE} · nakit fiyatı sor"
    if cat is Category.ARA and vv.ai_decision(evaluation) is not None:
        return "ARA · teklif ver"
    if cat is Category.ALINIR:
        # U18: no ekspertiz report while hood, roof and pillars are clean from the listing -> the
        # first action is to ask for the report (the rules' 'first_action'; older evaluations: their
        # 'report_evidence', else unchanged).
        given = vv.first_action(evaluation)
        if given:
            return given
        extra = evaluation.scores.extra
        if "report_evidence" in extra and not extra.get("report_evidence"):
            return REPORT_ACTION
        return "HEMEN ARA"
    if cat is Category.ARA:
        if row == 2:
            return "nakit fiyatı sor"
        if row == 5:
            return "ilanı aç, ekran görüntüsü at"
        if row == 8:
            return "ARA · pazarlıkla bütçeye girebilir"
        if row == 9:
            return "ARA · fiyat teyidi gerekli"
        return f"ARA · sor: {_clip(questions[0], 60)}" if questions else "ARA"
    if cat is Category.RISKLI_UCUZ:
        return "DİKKATLİ İNCELE"
    if cat is Category.DOLANDIRICILIK:
        return "UZAK DUR · kapora gönderme"
    return None


def compose_action(evaluation: Evaluation, reasons: Sequence[Reason], questions: Sequence[str]) -> str | None:
    """Action part of the headline, e.g. 'piyasanın %10 altı → HEMEN ARA'."""
    act = _base_action(evaluation, questions)
    if act is None:
        return None
    if vv.is_pending(evaluation):
        return act  # a row price says little before the listing page was read (U16)
    lead = [r_phrase(evaluation.scores.r)]
    if evaluation.category is Category.RISKLI_UCUZ:
        lead.append(_first_reason(reasons, Severity.X))
    elif evaluation.category is Category.DOLANDIRICILIK and reasons:
        lead.append(_clip(reasons[0].message, 50))
    prefix = " · ".join(p for p in lead if p)
    return f"{prefix} → {act}" if prefix else act


def _scenario_lines(neg: Negotiation | None) -> list[str]:
    if neg is None:
        return []
    lines = []
    for sc in neg.scenarios:
        line = f"{_SCENARIO_LABELS.get(sc.name, sc.name)}: {format_tl(sc.final_price)}"
        if sc.probability is not None:
            line += f" (olasılık {format_pct(sc.probability)})"
        if sc.note:
            line += f" — {sc.note}"
        lines.append(line)
    if neg.expected_final is not None:
        lines.append(f"Beklenen son fiyat: {format_tl(neg.expected_final)}")
    if neg.p_final_le_budget is not None:
        budget = f" ({format_tl(neg.budget)})" if neg.budget else ""
        lines.append(f"Bütçe{budget} içinde kalma olasılığı: {format_pct(neg.p_final_le_budget)}")
    if neg.prior_range_pct:
        low, high = neg.prior_range_pct
        lines.append(f"Beklenen pazarlık payı: %{format_number(low)}–{format_number(high)}")
    elif neg.prior_pct:
        lines.append(f"Beklenen pazarlık payı: %{format_number(neg.prior_pct)}")
    if neg.required_discount_pct is not None and neg.required_discount_pct > 0:
        lines.append(f"Bütçe için gereken indirim: %{format_number(neg.required_discount_pct)}")
    if neg.levers:
        lines.append("Kozlar: " + "; ".join(neg.levers))
    return lines


def _price_lines(listing: Listing, evaluation: Evaluation) -> list[str]:
    lines: list[str] = []
    price = listing.price
    if price is not None:
        if price.cash is not None and price.status is PriceStatus.NAKIT:
            lines.append(f"İlan fiyatı: {format_tl(price.cash)} (nakit)")
        elif price.cash is not None:
            written = format_money_text(price.raw) if price.raw else format_tl(price.amount)
            lines.append(f"İlan fiyatı: {written} → nakit karşılığı {format_tl(price.cash)}")
        elif price.raw:
            lines.append(f"İlan fiyatı: {format_money_text(price.raw)} ({price.status.label_tr.lower()})")
    fv = evaluation.fair_value
    sc = evaluation.scores
    if fv is not None:
        line = f"Adil değer: {format_tl(fv.p50)} (aralık {format_tl(fv.p25)} – {format_tl(fv.p75)})"
        line += f" · benzer {fv.n} ilan" if fv.n else " · emsal yok"
        line += f" · güven {fv.confidence.label_tr}"
        lines.append(line)
        if fv.k:
            lines.append(f"Kasko değeri (TSB): {format_tl(fv.k)}")
    if sc.r is not None:
        line = f"Fark: {r_phrase(sc.r)}"
        if sc.r_threshold is not None:
            line += f" (eşik: {format_pct(sc.r_threshold)} altı)"
        lines.append(line)
    # No distance line: the distance to the base city is never shown (user decision 2026-11-30).
    if sc.row_level and vv.is_pending(evaluation):
        lines.append("⏳ Yalnız arama sonucu satırı biliniyor (hasar bilinmiyor): karar, Gözcü ilan sayfasını "
                     "okuyunca ya da ilanı eklentiyle gönderince verilir")
    elif sc.row_level:  # a row whose listing page is not coming (rows.json detail_queued False)
        lines.append("Yalnız arama sonucu satırı biliniyor (hasar bilinmiyor): Gözcü bu ilanın sayfasını "
                     "açmayacak; ilanı açıp eklentiyle gönderirsen tam karar verilir")
    if sc.price_confidence is not None and fv is None:
        lines.append(f"Fiyat güveni: {sc.price_confidence.label_tr}")
    return lines


def _one_line(value: Any) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _is_money_key(key: str | None) -> bool:
    lowered = (key or "").lower()
    return lowered in _MONEY_KEYS or lowered.endswith("_tl")


def _amount_range(low: Any, high: Any) -> str | None:
    """'3.000 – 5.000 TL', '3.000 TL' or None."""
    lo, hi = money_amount(low), money_amount(high)
    if lo is not None and hi is not None and lo != hi:
        return f"{format_tl(min(lo, hi)).removesuffix(' TL')} – {format_tl(max(lo, hi))}"
    single = lo if lo is not None else hi
    return format_tl(single) if single is not None else None


def _report_item_line(value: Mapping[str, Any]) -> str | None:
    """One readable line for the known report item shapes; None for anything else."""
    keys = {str(k) for k in value}
    if keys == {"satici", "cevap"}:
        seller, answer = _one_line(value.get("satici")), _one_line(value.get("cevap"))
        if seller and answer:
            return f"“{seller}” → {answer}"
    if keys == {"baslik", "aciklama"}:
        title, text = _one_line(value.get("baslik")), _one_line(value.get("aciklama"))
        if title and text:
            return f"{title}: {text}"
    if "kalem" in keys and keys <= {"kalem", "tutar_alt_tl", "tutar_ust_tl", "tutar", "not"}:
        item = _one_line(value.get("kalem"))
        if item:
            amount = _amount_range(value.get("tutar_alt_tl"), value.get("tutar_ust_tl"))
            if amount is None and value.get("tutar") is not None:
                amount = format_money_text(value.get("tutar"))
            note = _one_line(value.get("not"))
            return item + (f": {amount}" if amount else "") + (f" ({note})" if note else "")
    if "url" in keys and keys <= {"baslik", "url"}:
        url, title = _one_line(value.get("url")), _one_line(value.get("baslik"))
        if url:
            return f"{title} — {url}" if title and title != url else url
    return None


def _strip_bullet(line: str) -> str:
    return line[2:] if line.startswith("• ") else line


def _report_value_lines(value: Any, *, indent: str = "", key: str | None = None) -> list[str]:
    """Plain Turkish lines for one report value; ``key`` (its report key) picks money/verdict formats."""
    if value is None or value == "" or value == [] or value == {}:
        return []
    if _is_money_key(key):
        amount = money_amount(value)
        if amount is not None:
            return [indent + format_tl(amount)]
    if (key or "").lower() == "ai_karar" and isinstance(value, str):
        try:
            return [indent + Category(value.strip()).label_tr]
        except ValueError:
            pass
    if isinstance(value, str):
        return [indent + line for line in value.strip().splitlines() if line.strip()]
    if isinstance(value, bool):
        return [indent + ("evet" if value else "hayır")]
    if isinstance(value, (int, float)):
        return [indent + str(value)]
    if isinstance(value, Mapping):
        special = _report_item_line(value)
        if special is not None:
            return [indent + special]
        lines: list[str] = []
        for sub_key, sub in value.items():
            title = _humanize_key(str(sub_key))
            sub_lines = _report_value_lines(sub, indent=indent + "  ", key=str(sub_key))
            if len(sub_lines) == 1:
                lines.append(f"{indent}{title}: {_strip_bullet(sub_lines[0].strip())}")
            elif sub_lines:
                lines.append(f"{indent}{title}:")
                lines.extend(sub_lines)
        return lines
    if isinstance(value, (list, tuple)):
        numbered = (key or "").lower() == "kaynaklar"  # research cites sources as [1], [2] ...
        lines = []
        for index, item in enumerate(value, 1):
            sub_lines = _report_value_lines(item, indent=indent + "  ")
            if sub_lines:
                mark = f"[{index}]" if numbered else "•"
                lines.append(f"{indent}{mark} {sub_lines[0].strip()}")
                lines.extend(sub_lines[1:])
        return lines
    return [indent + str(value)]


def _humanize_key(key: str) -> str:
    known = _REPORT_TITLES.get(key.lower())
    if known:
        return known
    text = key.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else key


def report_sections(report: Mapping[str, Any] | None) -> dict[str, str]:
    """Deep-report dict -> ordered {title: plain text} ('Özet' first)."""
    if not report:
        return {}
    sections: dict[str, str] = {}
    keys = sorted(report, key=lambda k: 0 if _humanize_key(str(k)) == "Özet" else 1)
    for key in keys:
        lines = _report_value_lines(report[key], key=str(key))
        if lines:
            # U17: 'pazarlığa gerek yok' never appears, whatever the AI wrote.
            sections[_humanize_key(str(key))] = vv.fix_negotiation_text("\n".join(lines))
    return sections


def _is_hybrid(listing: Listing) -> bool:
    text = " ".join(p for p in (listing.engine_text, listing.package_text, listing.model, listing.fuel) if p)
    folded = text.casefold()
    return "hybrid" in folded or "hibrit" in folded or "e-cvt" in folded


def purchase_checklist(listing: Listing, settings: Settings | None = None) -> list[str]:
    """✅ purchase checklist (spec 8): own ekspertiz, SBM query, muayene, insurance, GÖS, no deposit."""
    sbm = getattr(getattr(settings, "costs", None), "sbm_query_tl", 660)
    ekspertiz = "Kendi seçtiğin bağımsız ekspertizi yaptır"
    if _is_hybrid(listing) and (listing.make or "").casefold() == "toyota":
        ekspertiz += " (+ Toyota Plaza'da hibrit sistem kontrolü)"
    return [
        ekspertiz,
        f"SBM/TRAMER sorgusu: TRAMER360 ({format_tl(sbm)}) veya SMS 5664",
        "Muayene barkodu ve km kaydını kontrol et",
        "Noterden önce trafik sigortasını yaptır",
        "Ödeme yalnız noterde GÖS ile (\"TB…\" referanslı)",
        "Havale ile kapora yok, ruhsat sahibi dışındaki IBAN'a ödeme yok, satış bedeli düşük gösterilmez",
    ]


def seller_message(questions: Sequence[str], *, limit: int = 5) -> str | None:
    """Copyable message for the seller built from the questions (elimination order)."""
    picked = [q.strip().rstrip("?") + "?" for q in questions[:limit] if q.strip()]
    if not picked:
        return None
    body = " ".join(f"{i}) {q}" for i, q in enumerate(picked, 1))
    return f"Merhaba, ilanınızla ilgileniyorum. Birkaç sorum olacak: {body} Teşekkürler."


def _cost_line(listing: Listing, evaluation: Evaluation, settings: Settings) -> str | None:
    extra = evaluation.scores.extra.get("cost_line")
    if isinstance(extra, str) and extra.strip():
        return extra.strip()
    price = listing.price.cash if listing.price else None
    if price is None:
        return None
    try:
        breakdown = purchase_costs(
            price,
            purchase_date=evaluation.created_at.date(),
            distance_km=evaluation.scores.distance_km,
            settings=settings,
        )
        return format_cost_line(breakdown)
    except NotImplementedError:
        return None
    except Exception:  # a cost estimate must never block a notification
        log.warning("cost line failed for listing %s", listing.id, exc_info=True)
        return None


def _resale_line(evaluation: Evaluation) -> str | None:
    sc = evaluation.scores
    if sc.resale is None:
        return None
    line = f"Satış: {sc.resale}"
    if sc.resale_blockers:
        line += " — engeller: " + ", ".join(sc.resale_blockers)
    return line


def build_verdict(
    listing: Listing,
    evaluation: Evaluation,
    *,
    settings: Settings,
    deep_pending: bool = False,
    previous: Evaluation | None = None,
) -> Verdict:
    """Presentation-ready verdict (headline, sections, questions, seller message, cost line).

    ``previous`` (e.g. the quick verdict when building the deep one) adds a leading
    'Değişiklik' section with :func:`delta_text`. Raises ``ValueError`` for an evaluation that
    failed F1-F4 (it is not shown; see :func:`filtered_text`).
    """
    if evaluation.category is None:
        raise ValueError("filtered evaluation (failed F1-F4) has no verdict")
    reasons_sorted = _sorted_reasons(evaluation.reasons)
    questions = _dedupe(q.text for q in sorted(evaluation.questions, key=lambda q: q.priority))
    # The distance to the base city never appears (U21), not even as 'uzaklık +2 puan'.
    reasons = _dedupe(vv.clean_reasons([r.message for r in reasons_sorted]))

    def mark(r: Reason) -> str:
        return f"{SEVERITY_MARKS.get(r.severity, '•') if r.severity else '•'} {vv.clean_reason(r.message)}"

    sections: dict[str, str] = {}
    if previous is not None:
        sections["Değişiklik"] = delta_text(previous, evaluation)
    ai_lines = ai_section_lines(evaluation)
    if ai_lines:
        sections[AI_SECTION_TITLE] = "\n".join(ai_lines)
    if ai_alinmaz_only(evaluation):
        # U24: 'alınmaması için 2 cümlelik sebep varsa yaz geç' - an AI ❌ shows its short reason only.
        verdict = Verdict(
            listing_id=listing.id if listing.id is not None else evaluation.listing_id, stage=evaluation.stage,
            category=evaluation.category, delivery=evaluation.delivery, headline="", car_label=listing.car_label,
            price_cash=listing.price.cash if listing.price else None,
            price_text=listing.price.raw if listing.price else None, city=listing.city, distance_km=None,
            action=None, reasons=reasons[:1], questions=[], sections=sections, deep_pending=deep_pending,
            url=listing.url, created_at=evaluation.created_at,
        )
        return verdict.model_copy(update={"headline": headline(verdict, label=vv.display_label(evaluation))})
    report = report_sections(evaluation.report) if evaluation.stage is Stage.DEEP else {}
    if "Özet" in report:
        sections["Özet"] = report.pop("Özet")
    user_mark = vv.user_verdict_label(listing)
    if user_mark:
        sections["Benim kararım"] = f"{user_mark} (sistemin kararı: {vv.display_label(evaluation)})"
    offer = vv.offer_for(evaluation, listing)
    if offer is not None:
        sections["Teklif"] = "\n".join(offer_lines(offer))
    olur = olur_lines(evaluation)
    if olur:
        sections["Olur ihtimali"] = "\n".join(olur)
    reserve = reserve_lines(evaluation)
    if reserve:
        sections["Yakın bakım rezervi"] = "\n".join(reserve)
    scenario = _scenario_lines(evaluation.negotiation)
    if scenario:
        sections["Bütçe senaryoları"] = "\n".join(scenario)
    damage_summary = evaluation.scores.extra.get("damage_summary")
    damage_reasons = [r for r in reasons_sorted if r.part is not None]
    if isinstance(damage_summary, str) and damage_summary.strip():
        sections["Hasar özeti"] = damage_summary.strip()
    elif damage_reasons:
        sections["Hasar özeti"] = "\n".join(mark(r) for r in damage_reasons)
    other = [r for r in reasons_sorted if r.part is None and r.severity is not Severity.F2]
    if other:
        sections["Gerekçeler"] = "\n".join(mark(r) for r in other)
    price_lines = _price_lines(listing, evaluation)
    if price_lines:
        sections["Fiyat"] = "\n".join(price_lines)
    confirm = _dedupe(vv.clean_reasons([r.message for r in reasons_sorted
                                        if r.severity is Severity.F2 and r.part is None]))
    if confirm:
        sections["Teyit edilecekler"] = "\n".join(f"• {c}" for c in confirm)
    if questions:
        sections["Sorular"] = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
    if evaluation.category is Category.ALINIR:
        sections["Satın alma kontrol listesi"] = "\n".join(f"☐ {item}" for item in purchase_checklist(listing, settings))
    sections.update(report)

    message = None
    if evaluation.category in (Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ):
        message = seller_message(questions)

    verdict = Verdict(
        listing_id=listing.id if listing.id is not None else evaluation.listing_id,
        stage=evaluation.stage,
        category=evaluation.category,
        delivery=evaluation.delivery,
        headline="",
        car_label=listing.car_label,
        price_cash=listing.price.cash if listing.price else None,
        price_text=listing.price.raw if listing.price else None,
        city=listing.city,
        distance_km=None,  # never shown (U21); the rules use it only for the threshold
        action=compose_action(evaluation, reasons_sorted, questions),
        reasons=reasons,
        questions=questions,
        sections=sections,
        seller_message=message,
        cost_line=_cost_line(listing, evaluation, settings),
        resale_line=_resale_line(evaluation),
        deep_pending=deep_pending,
        url=listing.url,
        created_at=evaluation.created_at,
    )
    return verdict.model_copy(update={"headline": headline(verdict, label=vv.display_label(evaluation))})


AI_SECTION_TITLE = "Yapay zekâ"
AI_VERDICT_LABELS = {"ALINIR": "✅ ALINIR", "ARA": "📞 ARA", "RISKLI_UCUZ": "⚠️ RİSKLİ AMA UCUZ",
                      "ALINMAZ": "❌ ALINMAZ", "DOLANDIRICILIK": "🚨 DOLANDIRICILIK", "INCELE": "🔍 İNCELE"}


def ai_alinmaz_only(evaluation: Evaluation) -> bool:
    """U24: an ❌ decided by the AI shows only its one or two sentences (no details, no questions)."""
    decision = vv.ai_decision(evaluation)
    return (evaluation.category is Category.ALINMAZ and decision is not None
            and evaluation.scores.extra.get("authority") == "yz")


def ai_section_lines(evaluation: Evaluation) -> list[str]:
    """The 'Yapay zekâ' block (U24/U25): the AI's verdict and short reason; for an AI ALINIR/ARA its
    details (why, ekspertiz checks, açılış / hedef / son sınır, seller questions; compact bullets);
    '🤖 AI değerlendiriyor' before it decides; the İnceleme reason (the user decides)."""
    lines: list[str] = []
    reason = vv.inceleme_reason(evaluation)
    if reason:
        lines.append(f"{vv.INCELEME_LABEL}: {reason} — kararı sen ver (✅ Alınır / 📞 Ara / ❌ Alınmaz)")
    if vv.is_ai_pending(evaluation):
        first = evaluation.reasons[0].message if evaluation.reasons else vv.AI_PENDING_LINE
        lines.append(first)
        rule = evaluation.scores.extra.get("rule_category")
        try:
            lines.append(f"Kuralların ön hesabı: {Category(str(rule)).label_tr} (karar değildir)")
        except ValueError:
            pass
        return lines
    decision = vv.ai_decision(evaluation)
    if decision is None:
        if vv.is_ai_outage(evaluation):
            lines.append("🤖 AI şu an yapılamıyor: kurallara göre ✅ (yapay zekâ dönünce karar verecek)")
        return lines
    label = AI_VERDICT_LABELS.get(str(decision.get("verdict")), str(decision.get("verdict")))
    short = vv.ai_short_reason(evaluation)
    prefix = "🤖 Yapay zekânın görüşü" if reason else "🤖 Karar"
    lines.append(f"{prefix}: {label}" + (f" — {short}" if short else ""))
    details = vv.ai_details(evaluation)
    if details:
        for title, key in (("Neden değer", "why"), ("Ekspertizde bak", "checks")):
            items = [str(i) for i in details.get(key) or [] if str(i).strip()]
            if items:
                lines.append(f"{title}:")
                lines.extend(f"• {item}" for item in items)
        prices = [(name, details.get(key)) for name, key in
                  (("açılış", "opening"), ("hedef", "target"), ("son sınır", "ceiling"))]
        shown = [f"{name} {format_tl(value)}" for name, value in prices if isinstance(value, int) and value > 0]
        if shown:
            lines.append("🤝 " + " · ".join(shown))
        questions = [str(q) for q in details.get("questions") or [] if str(q).strip()]
        if questions:
            lines.append("Satıcıya sor:")
            lines.extend(f"{i}. {q}" for i, q in enumerate(questions, 1))
    return lines


def offer_lines(offer: vv.Offer) -> list[str]:
    """'🤝 Açılış teklifi: 1.065.000 TL', '🎯 Hedef (beklenen son fiyat): 1.090.000 TL' and the reminder
    that a price is always negotiated (U17)."""
    lines = [f"🤝 Açılış teklifi: {format_tl(offer.opening)}"]
    if offer.target is not None:
        lines.append(f"🎯 Hedef (beklenen son fiyat): {format_tl(offer.target)}")
    lines.append("Pazarlık her zaman yapılır: açılış teklifiyle başla.")
    return lines


def olur_lines(evaluation: Evaluation) -> list[str]:
    """'Olur ihtimali: 🟢 yüksek (78/100)' and, for a favourite (U19), its ceiling and km limit."""
    olur = vv.olur_of(evaluation)
    favourite = vv.favourite_of(evaluation)
    lines: list[str] = []
    if olur is not None:
        lines.append(f"{olur.text} ({olur.score}/100)")
    if favourite is not None:
        text = "⭐ Favori model" + (f": {favourite.label}" if favourite.label else "")
        notes = []
        if favourite.ceiling:
            notes.append(f"pazarlık sonrası tavan {format_tl(favourite.ceiling)}")
        if favourite.km_free:
            notes.append(f"{format_km(favourite.km_free)}'ye kadar km cezası yok")
        lines.append(text + (f" ({', '.join(notes)})" if notes else ""))
    return lines


def reserve_lines(evaluation: Evaluation) -> list[str]:
    """The favourite's near-term maintenance reserve (U19; ``scores.extra['bakim_rezervi']``)."""
    items, total, note = vv.reserve_of(evaluation)
    if not items and total is None and not note:
        return []
    lines = [f"• {item}" for item in items]
    if total is not None:
        lines.append(f"Toplam ayırın: {format_tl(total[0]).removesuffix(' TL')}–{format_tl(total[1])}")
    if note:
        lines.append(note)
    return lines


def headline(verdict: Verdict, *, label: str | None = None) -> str:
    """The single lock-screen line (``label``: '⭐ FIRSAT' / '⏳ İnceleniyor' instead of the category)."""
    if verdict.price_cash is not None:
        price = format_tl(verdict.price_cash)
    elif verdict.price_text:
        price = _clip(format_money_text(verdict.price_text), 30)
    else:
        price = "fiyat belirsiz"
    parts = [label or verdict.category.label_tr, _clip(verdict.car_label, 48) or "Araç", price]
    if verdict.category is Category.ALINMAZ and label in (None, verdict.category.label_tr):
        if verdict.reasons:
            parts.append(_clip(", ".join(verdict.reasons[:2]), 90))
    else:
        # The city only: the distance to the base city is never shown (user decision 2026-11-30).
        city = (verdict.city or "").strip()
        if city:
            parts.append(city)
        if verdict.action:
            parts.append(_clip(verdict.action, 100))
    return " · ".join(p for p in parts if p)


def filtered_text(listing: Listing, evaluation: Evaluation) -> str:
    """One line for an F1-F4 reject, e.g. 'Elendi (F2 · fiyat bandı): Corolla 2020 · 1.400.000 TL — …'."""
    step = evaluation.filter_result.failed_step
    step_text = f"{step.value} · {FILTER_STEP_LABELS_TR.get(step, '')}" if step else "filtre"
    price = format_tl(listing.price.cash) if listing.price and listing.price.cash is not None else (
        format_money_text(listing.price.raw) if listing.price and listing.price.raw else "fiyat belirsiz"
    )
    reasons = ", ".join(_dedupe(r.message for r in evaluation.filter_result.reasons)) or "gerekçe yok"
    return f"Elendi ({step_text}): {listing.car_label} · {price} — {reasons}"


# =========================================================================== Telegram HTML


def _status_line(verdict: Verdict) -> str | None:
    if verdict.stage is Stage.DEEP:
        return "🔎 Derin analiz sonucu"
    if verdict.deep_pending:
        return "⏳ Derin analiz sürüyor…"
    return None


def _truncate_escaped(text: str, limit: int) -> str:
    """Escape ``text`` and cut it so the escaped form fits ``limit`` (adds '…')."""
    escaped = escape_html(text)
    if tg_len(escaped) <= limit:
        return escaped
    out: list[str] = []
    used = 0
    budget = max(0, limit - 1)
    for char in text:
        piece = escape_html(char)
        size = tg_len(piece)
        if used + size > budget:
            break
        out.append(piece)
        used += size
    return "".join(out) + "…"


def caption(verdict: Verdict, *, max_len: int = DEFAULT_CAPTION_MAX) -> str:
    """Short photo caption (HTML, <= max_len)."""
    max_len = min(max_len, TELEGRAM_CAPTION_LIMIT)
    head = f"<b>{_truncate_escaped(verdict.headline, max_len - len('<b></b>'))}</b>"
    lines = [head]
    extra = []
    status = _status_line(verdict)
    if status:
        extra.append(escape_html(status))
    extra.extend("• " + escape_html(r) for r in verdict.reasons[:3])
    extra.extend("❓ " + escape_html(q) for q in verdict.questions[:2])
    for line in extra:
        candidate = "\n".join([*lines, line])
        if tg_len(candidate) > max_len:
            break
        lines.append(line)
    return "\n".join(lines)


@dataclass(frozen=True)
class _Block:
    """One self-contained piece of a message: optional bold title + body lines + wrapper tag."""

    title: str | None
    lines: tuple[str, ...]
    wrap: str | None = None
    prefix_html: str = ""


def _wrap(tag: str | None, inner: str) -> str:
    return f"<{tag}>{inner}</{tag}>" if tag else inner


def _hard_split(text: str, limit: int) -> list[str]:
    """Split plain ``text`` so that each escaped piece fits ``limit``."""
    pieces: list[str] = []
    current: list[str] = []
    used = 0
    for char in text:
        size = tg_len(escape_html(char))
        if current and used + size > limit:
            pieces.append(escape_html("".join(current)))
            current, used = [], 0
        current.append(char)
        used += size
    if current:
        pieces.append(escape_html("".join(current)))
    return pieces


def _render_block(block: _Block, max_len: int) -> list[str]:
    """Render a block into one or more HTML pieces, each <= max_len."""
    title_html = f"<b>{escape_html(block.title)}</b>{block.prefix_html}\n" if block.title else ""
    open_close = tg_len(_wrap(block.wrap, ""))
    escaped = [escape_html(line) for line in block.lines]
    whole = title_html + _wrap(block.wrap, "\n".join(escaped))
    if tg_len(whole) <= max_len:
        return [whole]
    pieces: list[str] = []
    current: list[str] = []
    first = True

    def limit_now() -> int:
        return max_len - open_close - (tg_len(title_html) if first else 0)

    def flush_current() -> None:
        nonlocal current, first
        if current:
            pieces.append((title_html if first else "") + _wrap(block.wrap, "\n".join(current)))
            first = False
            current = []

    for plain, esc in zip(block.lines, escaped, strict=True):
        limit = limit_now()
        if limit < 8:
            raise ValueError("max_len too small for Telegram message splitting")
        candidate = "\n".join([*current, esc])
        if tg_len(candidate) <= limit:
            current.append(esc)
            continue
        flush_current()
        limit = limit_now()
        if tg_len(esc) <= limit:
            current.append(esc)
            continue
        for chunk in _hard_split(plain, limit):
            current.append(chunk)
            flush_current()
    flush_current()
    return pieces


def _pack(blocks: Sequence[_Block], max_len: int) -> list[str]:
    messages: list[str] = []
    current = ""
    for block in blocks:
        for piece in _render_block(block, max_len):
            candidate = f"{current}\n\n{piece}" if current else piece
            if tg_len(candidate) <= max_len:
                current = candidate
            else:
                if current:
                    messages.append(current)
                current = piece
    if current:
        messages.append(current)
    return messages


def _blocks(verdict: Verdict) -> list[_Block]:
    head_lines = [verdict.headline]
    blocks = [_Block(title=None, lines=tuple(head_lines), wrap="b")]
    status = _status_line(verdict)
    if status:
        blocks.append(_Block(title=None, lines=(status,)))
    for title, body in verdict.sections.items():
        lines = tuple(line for line in body.splitlines() if line.strip()) or ("—",)
        blocks.append(_Block(title=title, lines=lines))
    if verdict.seller_message:
        blocks.append(
            _Block(
                title="Satıcıya mesaj",
                prefix_html=" <i>(dokunup kopyalayın)</i>",
                lines=(verdict.seller_message,),
                wrap="code",
            )
        )
    tail = [line for line in (verdict.cost_line, verdict.resale_line) if line]
    if tail:
        blocks.append(_Block(title=None, lines=tuple(tail)))
    if verdict.url:
        blocks.append(_Block(title=None, lines=(f"🔗 {verdict.url}",)))
    return blocks


def full_text(verdict: Verdict, *, max_len: int = DEFAULT_TEXT_MAX) -> list[str]:
    """Full report split into Telegram-sized HTML messages."""
    return _pack(_blocks(verdict), min(max_len, TELEGRAM_TEXT_LIMIT))


def split_html_lines(text: str, *, max_len: int = DEFAULT_TEXT_MAX) -> list[str]:
    """Split HTML whose lines are self-contained (digests) into messages <= max_len.

    Lines are kept whole; a single over-long line is stripped to plain text and hard-split.
    """
    max_len = min(max_len, TELEGRAM_TEXT_LIMIT)
    messages: list[str] = []
    current = ""
    for line in text.split("\n"):
        pieces = [line] if tg_len(line) <= max_len else _hard_split(strip_html(line), max_len)
        for piece in pieces:
            candidate = f"{current}\n{piece}" if current else piece
            if tg_len(candidate) <= max_len:
                current = candidate
            else:
                if current.strip():
                    messages.append(current)
                current = piece
    if current.strip():
        messages.append(current)
    return messages


def plain_text(verdict: Verdict) -> str:
    """The whole verdict as plain text (CLI output, panel export, parse-error fallback)."""
    lines = [verdict.headline]
    status = _status_line(verdict)
    if status:
        lines.append(status)
    for title, body in verdict.sections.items():
        lines.extend(["", f"{title}:", body])
    if verdict.seller_message:
        lines.extend(["", "Satıcıya mesaj:", verdict.seller_message])
    tail = [line for line in (verdict.cost_line, verdict.resale_line) if line]
    if tail:
        lines.extend(["", *tail])
    if verdict.url:
        lines.extend(["", verdict.url])
    return "\n".join(lines)


# =========================================================================== deltas


def _changes(old: Evaluation, new: Evaluation, *, limit: int = 4) -> list[str]:
    changes = [describe_fact(f) for f in new.facts]
    old_q = {q.code: q.text for q in old.questions}
    new_q = {q.code for q in new.questions}
    changes.extend(f"netleşti: {text}" for code, text in old_q.items() if code not in new_q)
    old_r = {r.code for r in old.reasons}
    changes.extend(f"+ {r.message}" for r in _sorted_reasons(new.reasons) if r.code not in old_r)
    new_r = {r.code for r in new.reasons}
    changes.extend(f"− {r.message}" for r in old.reasons if r.code not in new_r)
    changes = _dedupe(changes)
    if len(changes) > limit:
        changes = [*changes[:limit], f"(+{len(changes) - limit} değişiklik)"]
    return changes


def _evaluation_label(ev: Evaluation, *, emoji: bool) -> str:
    if ev.category is None:
        step = ev.filter_result.failed_step
        return f"Elendi ({step.value})" if step else "Elendi"
    return ev.category.label_tr if emoji else CATEGORY_NAMES_TR[ev.category]


def delta_text(old: Evaluation, new: Evaluation) -> str:
    """Re-evaluation delta, e.g. 'ARA → ✅ ALINIR: motor kaputu orijinal (satıcı, telefon)'."""
    if old.category == new.category and old.filter_result.failed_step == new.filter_result.failed_step:
        head = f"{_evaluation_label(new, emoji=True)} (değişmedi)"
    else:
        head = f"{_evaluation_label(old, emoji=False)} → {_evaluation_label(new, emoji=True)}"
    changes = _changes(old, new)
    return f"{head}: {'; '.join(changes)}" if changes else head


# =========================================================================== simple card (U13, layout U14)

CARD_MAX_PARTS = 3
CARD_TITLE_MAX = 60
CARD_LINK_TEXT = "İlana git"
DETAIL_BUTTON_TEXT = "📋 Detay"
LINK_BUTTON_TEXT = "🔗 İlana git"  # the card's link button (U14), next to '📋 Detay'
CARD_UNKNOWN = "bilinmiyor"
CARD_URL_MAX = 2000  # longer listing URLs get no '🔗 İlana git' button (Telegram rejects odd URL buttons)
# A row-level listing (Gözcü / alert-mail row, result page) whose damage the app has not seen yet:
# paint, replaced parts and tramer collapse into this one line (decisions.md U14).
CARD_ROW_DAMAGE_LINE = "🎨 Boya / değişen / tramer: ilanda bak"
_PART_NOTE_RE = re.compile(r"\s*\([^)]*\)\s*$")
# Part statuses listed after '🎨 Boya' / '🔧 Değişen', with a short note for the other variants.
_CARD_PAINT_NOTES: dict[PartStatus, str] = {
    PartStatus.PAINTED: "",
    PartStatus.LOCAL_PAINTED: " (lokal)",
    PartStatus.PUTTY: " (macun)",
    PartStatus.STRAIGHTENED: " (düzeltme)",
}
_CARD_REPLACED_NOTES: dict[PartStatus, str] = {
    PartStatus.REPLACED: "",
    PartStatus.WELDED: " (işlemli)",
}


def http_url(url: str | None) -> str | None:
    """The URL when it is http(s); listing data never becomes a javascript:/data: link."""
    text = str(url or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else None


def card_title(listing: Listing, *, max_len: int = CARD_TITLE_MAX) -> str:
    """'Toyota Corolla 1.8 Hybrid Dream': make, model, engine and package without repeated words."""
    seen: set[str] = set()
    words: list[str] = []
    for piece in (listing.make, listing.model, listing.engine_text, listing.package_text):
        for word in str(piece or "").split():
            key = word.casefold()
            if key not in seen:
                seen.add(key)
                words.append(word)
    return _clip(" ".join(words), max_len) or "Araç"


def card_label(category: Category | None, *, deep: bool = False) -> str:
    """'✅ ALINIR', '📞 ARA (derin analiz)', 'Elendi' (plain text)."""
    label = category.label_tr if category is not None else "Elendi"
    return f"{label} (derin analiz)" if deep else label


def card_verdict_html(category: Category, *, deep: bool = False, evaluation: Evaluation | None = None) -> str:
    """Line 1 of a card (HTML): '✅ <b>ALINIR</b>', '⭐ <b>FIRSAT</b>' (U17), '⏳ <b>İnceleniyor</b>' (U16),
    '📞 <b>ARA</b> (derin analiz)'. ``evaluation`` decides FIRSAT / İnceleniyor."""
    if evaluation is not None and evaluation.category is category:
        text = f"{vv.display_emoji(evaluation)} <b>{escape_html(vv.display_name(evaluation))}</b>"
    else:
        text = f"{category.emoji} <b>{escape_html(CATEGORY_NAMES_TR[category])}</b>"
    return f"{text} (derin analiz)" if deep else text


def card_offer_line(evaluation: Evaluation | None, listing: Listing | None = None, *,
                    price: int | None = None) -> str | None:
    """The card's line after the price (U17): '🤝 Teklif: 1.050.000 TL' (✅/⭐/📞/⚠️ only)."""
    offer = vv.offer_for(evaluation, listing, price=price)
    return f"🤝 Teklif: {format_tl(offer.opening)}" if offer is not None else None


CARD_SUMMARY_MAX = 160


def card_summary_line(evaluation: Evaluation | None) -> str | None:
    """The card's one-line summary (U24): '🤖 <the AI's short reason>', '🤖 AI değerlendiriyor' or the
    '🔍 İnceleme' reason; None for verdicts made before U24."""
    line = vv.summary_line(evaluation)
    return _clip(line, CARD_SUMMARY_MAX) if line else None


def card_year_km_text(listing: Listing) -> str:
    """Line 3 of a card: '2020 · 120.000 km'; an unknown value reads 'yıl bilinmiyor' / 'km bilinmiyor'."""
    year = str(listing.model_year) if listing.model_year else f"yıl {CARD_UNKNOWN}"
    return f"{year} · {format_km(listing.km)}"


def _card_price_parts(price: PriceInfo | None) -> tuple[str, str | None] | None:
    """(amount, note) of a price on a card ('1.260.000 TL', 'KDV dahil'); None when it is unknown."""
    if price is None:
        return None
    if price.cash is not None:
        return format_tl(price.cash), ("KDV dahil" if price.status is PriceStatus.KDV_HARIC else None)
    if price.raw:
        note = None if price.status in (PriceStatus.NAKIT, PriceStatus.BELIRSIZ) else price.status.label_tr.lower()
        return _clip(format_money_text(price.raw), 30), note
    return None


def card_price_text(price: PriceInfo | None) -> str:
    """'1.199.000 TL'; '1.260.000 TL (KDV dahil)'; '850.000 TL (peşinat fiyatı)'; 'fiyat belirsiz'."""
    parts = _card_price_parts(price)
    if parts is None:
        return "fiyat belirsiz"
    amount, note = parts
    return f"{amount} ({note})" if note else amount


def card_price_html(price: PriceInfo | None) -> str:
    """Line 4 of a card (HTML): '💰 <b>1.199.000 TL</b>', '💰 <b>1.260.000 TL</b> (KDV dahil)',
    '💰 bilinmiyor'."""
    parts = _card_price_parts(price)
    if parts is None:
        return f"💰 {CARD_UNKNOWN}"
    amount, note = parts
    text = f"💰 <b>{escape_html(amount)}</b>"
    return f"{text} ({escape_html(note)})" if note else text


def card_part_name(part: Part) -> str:
    """Short part name on a card: 'kaput', 'sol ön kapı', 'sol B direği' (no explanation in brackets)."""
    return _PART_NOTE_RE.sub("", part_text(part))


def _card_parts(facts: FactSheet | None, notes: Mapping[PartStatus, str]) -> list[str]:
    """Short part names whose merged status is one of ``notes`` (hood and roof first: enum order)."""
    if facts is None:
        return []
    found: list[str] = []
    for part in Part:
        damage = facts.damage.get(part)
        if damage is not None and damage.status in notes:
            found.append(card_part_name(part) + notes[damage.status])
    return found


def _diagram_known(facts: FactSheet | None) -> bool:
    """All 13 paint-diagram parts have a known status (only then 'yok' is safe, like the rules)."""
    return facts is not None and all(facts.part_status(p) is not PartStatus.UNKNOWN for p in DIAGRAM_PARTS)


def _parts_summary(items: Sequence[str]) -> str:
    """At most :data:`CARD_MAX_PARTS` names, then '+N'."""
    shown = ", ".join(items[:CARD_MAX_PARTS])
    extra = len(items) - CARD_MAX_PARTS
    return f"{shown} +{extra}" if extra > 0 else shown


def card_paint_text(facts: FactSheet | None) -> str:
    """'kaput, sol ön kapı (lokal)', 'komple boya', 'yok' (only when all 13 diagram parts are
    known) or 'bilinmiyor'."""
    if facts is not None and facts.full_repaint:
        return "komple boya"
    items = _card_parts(facts, _CARD_PAINT_NOTES)
    if items:
        return _parts_summary(items)
    return "yok" if _diagram_known(facts) else CARD_UNKNOWN


def card_replaced_text(facts: FactSheet | None) -> str:
    """'sol ön çamurluk, ön tampon', 'yok' or 'bilinmiyor'."""
    items = _card_parts(facts, _CARD_REPLACED_NOTES)
    if items:
        return _parts_summary(items)
    return "yok" if _diagram_known(facts) else CARD_UNKNOWN


def card_tramer_text(facts: FactSheet | None) -> str:
    """'12.000 TL', 'yok' (declared none / zero) or 'bilinmiyor'."""
    info = facts.tramer if facts is not None else None
    total = info.known_total if info is not None else None
    if total is None:
        return CARD_UNKNOWN
    return "yok" if total == 0 else format_tl(total)


def card_tramer_line(facts: FactSheet | None) -> str:
    return f"🧾 Tramer: {card_tramer_text(facts)}"


def card_damage_lines(facts: FactSheet | None, *, row_level: bool = False) -> list[str]:
    """Lines 5-7 of a card (plain text): '🎨 Boya: …', '🔧 Değişen: …', '🧾 Tramer: …'. A row-level
    listing about whose damage nothing is known gets the single :data:`CARD_ROW_DAMAGE_LINE`."""
    paint, replaced, tramer = card_paint_text(facts), card_replaced_text(facts), card_tramer_text(facts)
    if row_level and paint == replaced == tramer == CARD_UNKNOWN:
        return [CARD_ROW_DAMAGE_LINE]
    return [f"🎨 Boya: {paint}", f"🔧 Değişen: {replaced}", f"🧾 Tramer: {tramer}"]


def card_damage_line(facts: FactSheet | None, *, row_level: bool = False) -> str:
    """The damage lines of a card on one line (bot lists): '🎨 Boya: … · 🔧 Değişen: … · 🧾 Tramer: …'."""
    return " · ".join(card_damage_lines(facts, row_level=row_level))


def is_row_level(listing: Listing | None) -> bool:
    """Known only from a result row (Gözcü / alert-mail rows, result pages): no listing page was read
    (the pipeline marks read pages with ``extra['detail_known']``)."""
    return listing is not None and not listing.extra.get("detail_known")


def card_warning_line(scam_signals: Sequence[Any] = ()) -> str:
    """The one extra line of a 🚨 card: the first scam signal (rules.scam texts) and the advice."""
    signal = next((str(s).strip() for s in scam_signals if str(s or "").strip()), None)
    if signal:
        return f"⚠️ {_clip(signal, 70)} — para göndermeyin"
    return "⚠️ Dolandırıcılık işareti var — kapora / ön ödeme göndermeyin"


def card_link_html(url: str | None, *, text: str = CARD_LINK_TEXT) -> str | None:
    """'🔗 <a href="…">İlana git</a>' for an http(s) URL, else None."""
    link = http_url(url)
    return f'🔗 <a href="{escape_attr(link)}">{escape_html(text)}</a>' if link else None


def _fit_card(lines: list[str], max_len: int, head: str) -> str:
    """Join card lines; drop trailing lines (link first) or cut ``head`` (plain text) when
    ``max_len`` is tiny."""
    while len(lines) > 1 and tg_len("\n".join(lines)) > max_len:
        lines = lines[:-1]
    text = "\n".join(lines)
    if tg_len(text) > max_len:
        text = f"<b>{_truncate_escaped(head, max(1, max_len - len('<b></b>')))}</b>"
    return text


def listing_card(
    verdict: Verdict,
    *,
    listing: Listing | None = None,
    facts: FactSheet | None = None,
    scam_signals: Sequence[Any] = (),
    max_len: int = TELEGRAM_CAPTION_LIMIT,
    row_level: bool | None = None,
    evaluation: Evaluation | None = None,
    reason_line: bool = False,
) -> str:
    """The simple listing card (U13; one item per line since U14; U17/U19 lines): Telegram HTML, at
    most ``max_len`` (<= 1024) UTF-16 units::

        ⭐ <b>FIRSAT</b>                      (✅ ALINIR, 📞 ARA, ⚠️ RİSKLİ AMA UCUZ; ❌ / 🚨 only for the user's own)
        <b>Toyota Corolla 1.8 Hybrid Dream</b>
        2020 · 148.000 km
        💰 <b>1.115.000 TL</b>
        🤝 Teklif: 1.080.000 TL               (✅ / ⭐ / 📞 / ⚠️: the opening offer, U17)
        ⭐ Favori · Olur: 🟢 yüksek            (favourites only, U19)
        🎨 Boya: sol ön kapı
        🔧 Değişen: yok
        🧾 Tramer: 16.865 TL

    The listing link is not a text line: the bot puts it on the inline button '🔗 İlana git' next
    to '📋 Detay' (:func:`card_url`). A row-level listing (``row_level``; default
    :func:`is_row_level`) about whose damage nothing is known shows :data:`CARD_ROW_DAMAGE_LINE`
    instead of the three damage lines; a 🚨 card (only ever for a listing the user sent) adds one
    warning line. Without ``listing``/``facts`` the verdict's own fields are used and unknown values
    read 'bilinmiyor'. ``evaluation`` gives ⭐ FIRSAT, the offer and the favourite line (without it the
    offer is computed from the price). Reasons, questions, the city and any distance are never on the
    card ('📋 Detay' sends the full analysis) - except ``reason_line`` (U33, the announcement of a new
    show-all listing): a ❌ / 🚨 card names its reason ('🚫 kesin kural: …') under the verdict."""
    max_len = min(max_len, TELEGRAM_CAPTION_LIMIT)
    if listing is not None:
        title = card_title(listing)
        year_km = card_year_km_text(listing)
        price = card_price_html(listing.price)
    else:
        title = _clip(verdict.car_label, CARD_TITLE_MAX) or "Araç"
        year_km = f"yıl / km {CARD_UNKNOWN}"
        if verdict.price_cash is not None:
            price = f"💰 <b>{escape_html(format_tl(verdict.price_cash))}</b>"
        elif verdict.price_text:
            price = f"💰 <b>{escape_html(_clip(format_money_text(verdict.price_text), 30))}</b>"
        else:
            price = f"💰 {CARD_UNKNOWN}"
    if row_level is None:
        row_level = is_row_level(listing)
    if evaluation is not None and evaluation.category is not verdict.category:
        evaluation = None  # a verdict built from another evaluation: no FIRSAT / offer from it
    offer_basis = evaluation or Evaluation(category=verdict.category,
                                           scores=Scores(row_level=bool(row_level)))
    offer = card_offer_line(offer_basis, listing, price=None if listing is not None else verdict.price_cash)
    favourite = vv.favourite_line(evaluation)
    summary = card_summary_line(evaluation)
    if reason_line and summary is None and evaluation is not None \
            and verdict.category in (Category.ALINMAZ, Category.DOLANDIRICILIK):
        why = vv.hidden_reason(evaluation) or main_reason(evaluation)
        summary = f"🚫 {_clip(vv.clean_reason(why), 160)}" if why else None
    # U24: the AI's decision is the normal (first) card, not a 'derin analiz' follow-up
    deep = verdict.stage is Stage.DEEP and not (evaluation is not None and evaluation.scores.extra.get("authority"))
    lines = [
        card_verdict_html(verdict.category, deep=deep, evaluation=evaluation),
        f"<b>{escape_html(title)}</b>",
        escape_html(year_km),
        price,
        *([escape_html(offer)] if offer else []),
        *([escape_html(summary)] if summary else []),
        *([escape_html(favourite)] if favourite else []),
        *(escape_html(line) for line in card_damage_lines(facts, row_level=row_level)),
    ]
    if verdict.category is Category.DOLANDIRICILIK:
        lines.append(escape_html(card_warning_line(scam_signals)))
    return _fit_card(lines, max_len, f"{verdict.category.emoji} {CATEGORY_NAMES_TR[verdict.category]}")


def card_url(listing: Listing | None, verdict: Verdict | None = None) -> str | None:
    """Target of the card's '🔗 İlana git' button: the listing's http(s) URL without whitespace and
    short enough for Telegram, else None (the card then has only '📋 Detay')."""
    raw = (listing.url if listing is not None else None) or (verdict.url if verdict is not None else None)
    link = http_url(raw)
    if link is None or any(ch.isspace() for ch in link) or len(link) > CARD_URL_MAX:
        return None
    return link


def card_row(
    listing: Listing,
    evaluation: Evaluation | None,
    facts: FactSheet | None,
    *,
    index: int,
    status: str | None = None,
) -> str:
    """A bot list entry (/bugun, /aranacaklar, /stok, /takip) with the card's items, compacted to
    three HTML lines: verdict · title [status] #id; year · km · 💰 price · 🔗 link; the damage
    lines joined (a row-level listing without damage information: '🎨 Boya / değişen / tramer:
    ilanda bak')."""
    if evaluation is not None and evaluation.category is not None:
        label = card_verdict_html(evaluation.category, evaluation=evaluation)
    else:
        label = escape_html(_evaluation_label(evaluation, emoji=True) if evaluation is not None else "Karar yok")
    first = f"{index}. {label} · <b>{escape_html(card_title(listing))}</b>"
    mark = vv.user_verdict_label(listing)
    if mark:
        first += f" {escape_html(f'[benim kararım: {mark}]')}"
    if status:
        first += f" {escape_html(f'[{status}]')}"
    if listing.id is not None:
        first += f" <i>#{listing.id}</i>"
    second = f"    {escape_html(card_year_km_text(listing))} · {card_price_html(listing.price)}"
    offer = card_offer_line(evaluation, listing)
    if offer:
        second += f" · {escape_html(offer)}"
    link = card_link_html(listing.url)
    if link:
        second += f" · {link}"
    third = "    " + escape_html(card_damage_line(facts, row_level=is_row_level(listing)))
    return "\n".join([first, second, third])


def main_reason(evaluation: Evaluation) -> str | None:
    """The most severe reason's message (the 'why' of a ❌ ALINMAZ)."""
    reasons = _sorted_reasons(evaluation.reasons)
    return reasons[0].message if reasons else None


def alinmaz_line(listing: Listing, evaluation: Evaluation) -> str:
    """21:30 summary line (HTML) of a ❌ ALINMAZ listing: model · year · price · main reason."""
    title = escape_html(card_title(listing, max_len=40))
    link = http_url(listing.url)
    parts = [f'<a href="{escape_attr(link)}">{title}</a>' if link else title]
    if listing.model_year:
        parts.append(str(listing.model_year))
    parts.append(escape_html(card_price_text(listing.price)))
    reason = main_reason(evaluation)
    if reason:
        parts.append(escape_html(_clip(reason, 70)))
    return " · ".join(parts)


def detail_texts(
    listing: Listing,
    evaluation: Evaluation,
    *,
    settings: Settings,
    deep: Evaluation | None = None,
    deep_pending: bool = False,
    max_len: int = DEFAULT_TEXT_MAX,
    ai_review: vv.AiReview | None = None,
) -> list[str]:
    """The full analysis behind '📋 Detay' (HTML messages): the verdict of the latest evaluation
    (lock-screen line, offer, olur ihtimali, maintenance reserve, budget scenarios, damage, reasons,
    price, questions, seller message, costs) plus, when that is a quick re-evaluation, the report of
    the latest deep analysis; ``ai_review`` adds the '🤖 AI incelemesi' line (U21)."""
    if evaluation.category is None:
        return split_html_lines(escape_html(filtered_text(listing, evaluation)), max_len=max_len)
    verdict = build_verdict(listing, evaluation, settings=settings, deep_pending=deep_pending)
    sections = dict(verdict.sections)
    if ai_review is not None:
        sections = {"AI incelemesi": ai_review.text.removeprefix("🤖 AI incelemesi: "), **sections}
    hidden = vv.hidden_reason(evaluation)
    if hidden and vv.shown_all(listing):  # U33: shown anyway as a visible ❌
        sections = {"Kesin kural": hidden, **sections}
    elif hidden:
        sections = {"Neden listede yok": f"Elenenler sayfasında: {hidden}", **sections}
    if deep is not None and deep.report and evaluation.stage is Stage.QUICK and deep.id != evaluation.id \
            and not ai_alinmaz_only(evaluation):
        extra = report_sections(deep.report)
        if extra:
            sections["Derin analiz"] = f"{to_tr(deep.created_at):%d.%m.%Y %H:%M} · {_evaluation_label(deep, emoji=True)}"
            for title, body in extra.items():
                sections.setdefault(title, body)
    verdict = verdict.model_copy(update={"sections": sections})
    return full_text(verdict, max_len=max_len)


# =========================================================================== Gözcü texts (U12)

# Sites watched only by the user's own Chrome in the Windows VM (U12 as narrowed by U20 and U22;
# ListingSource values = the extension's site tags).
GOZCU_SITE_LABELS_TR: dict[str, str] = {
    "sahibinden": "sahibinden",
    "arabam": "arabam",
}


def gozcu_site_label(site: str | None) -> str:
    """'sahibinden' for 'sahibinden'; an unknown tag is shown as given."""
    key = str(site or "").strip()
    return GOZCU_SITE_LABELS_TR.get(key.lower(), key or "bilinmeyen site")


def gozcu_challenge_text(site: str | None) -> str:
    """Alert (HTML): a verification/challenge/login wall stopped watching that tab. Extension 1.2
    shows "Yeniden başlat" for a stopped tab (the baseline is kept)."""
    return (f"⚠️ Gözcü durdu: {escape_html(gozcu_site_label(site))} doğrulama istiyor. Windows VM'de o sekmeyi "
            "açıp doğrulayın, sonra eklentide \"Yeniden başlat\"a basın.")


def gozcu_silent_text(minutes: int | float) -> str:
    """Alert (HTML): nothing arrived from the Gözcü for ``minutes``."""
    return f"⚠️ Gözcü sessiz: {max(0, int(minutes))} dakikadır veri gelmiyor (Windows VM açık mı?)"


def gozcu_recovered_text(site: str | None = None) -> str:
    """Notice (HTML): data arrives again (from ``site``, or in general after a silence)."""
    if site:
        return f"✅ Gözcü yeniden çalışıyor: {escape_html(gozcu_site_label(site))}"
    return "✅ Gözcü yeniden çalışıyor."


def gozcu_alert_key(kind: str, *, since: datetime, site: str | None = None) -> str:
    """Outbox dedupe key: one message per incident (``kind`` 'challenge' / 'silent' / 'error' are
    incidents, 'recovered' a note; ``since`` = when the incident began)."""
    return f"gozcu:{kind}:{(site or 'hepsi').strip().lower()}:{to_db(since)}"
