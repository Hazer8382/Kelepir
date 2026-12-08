"""Claude task builders: EXTRACT / ANALYZE / MODEL_RESEARCH requests. Owner: E (ai).

Builds the Turkish task text sent on stdin and the :class:`ClaudeRequest` for each job kind:

- ``build_extract_request``: read screenshots / scanned pages (+ at most
  :data:`MAX_EXTRACT_PHOTOS` of the car's own photos after them) -> schema/extract.json.
- ``build_report_extract_request``: one ekspertiz report = its layout text as a data block
  ('Ekspertiz raporu metni (VERİ)') plus only its visual pages as images (samples/eval/REPORT.md:
  same accuracy as rendering every page, a third of the turns) -> schema/extract.json.
- ``build_analyze_request``: F6 deep analysis with the merged facts, the Stage-1 rule verdict and
  the valuation outputs (the model must use them and never invent prices) -> schema/analyze.json.
- ``build_research_request``: model-level web research (cached 7 days) -> schema/research.json.

Untrusted text (listing description, PDF text layers, notes) goes inside ``<<<VERI ... VERI>>>``
blocks that the system prompt says never to obey. File paths are absolute (Read wants absolute
paths) and must lie inside ``cwd`` (Read is pre-approved only there; run_claude checks).

:func:`model_knowledge` turns the matched models.yaml family/variant notes (``chronic_issues``,
``checklist`` and ``extensions.knowledge.<family_key>``: seller questions, near-term costs ...)
into a compact block for the ANALYZE prompt; the caller passes it as ``knowledge=``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from kelepir.ai.claude_cli import ClaudeRequest, webfetch_allow_domains
from kelepir.ai.schemas import SCHEMA_ANALYZE, SCHEMA_EXTRACT, SCHEMA_RESEARCH, load_schema
from kelepir.config.schemas import ModelsFile
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind
from kelepir.core.models import Evaluation, FactSheet, Listing
from kelepir.rules import verdict as rules_verdict

DATA_START = "<<<VERI"
DATA_END = "VERI>>>"
MAX_TEXT_CHARS = 30_000
MAX_NOTE_CHARS = 4_000
# Report layout texts measured 4.6-10 KB (D-Expert 12 pages = 10 KB, samples/eval/REPORT.md).
MAX_REPORT_CHARS = 40_000
# The car's own photos read by the listing EXTRACT (LPG switch / filler, visible damage cues);
# decision 2026-11-30: at most 4, after the screenshots, never for alert rows.
MAX_EXTRACT_PHOTOS = 4
KNOWLEDGE_MAX_ITEMS = 6
KNOWLEDGE_MAX_CHARS = 240
# Material the user added to an already stored listing (panel 'Ek rapor / belge ekle', a Telegram
# reply, documents sent with a Gözcü link): labelled in the ANALYZE prompt.
ADDED_FILE_ROLE = "kullanıcının sonradan eklediği belge"
PREVIOUS_REPORT_MAX_ITEMS = 6

# Output key -> accepted keys in extensions.knowledge entries (docs/knowledge/models_yaml_proposals.md
# section C uses seller_questions / near_term_costs; chronic issues and checks may appear too).
_KNOWLEDGE_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("kronik_sorunlar", ("chronic_issues", "kronik_sorunlar", "chronic")),
    ("kontrol_listesi", ("checklist", "checks", "kontrol_listesi", "kontroller")),
    ("yakin_masraflar", ("near_term_costs", "yakin_masraflar", "costs")),
    ("saticiya_sorular", ("seller_questions", "saticiya_sorular", "questions")),
    ("notlar", ("notes", "notlar", "warnings", "uyarilar")),
)
_COST_KEYS = ("item", "kalem", "cost_tl", "tutar_tl")

_SOURCE_TR = {
    "listing": "ilan",
    "report": "ekspertiz",
    "seller_phone": "satici_telefon",
    "photo": "fotograf",
    "user": "kullanici",
    "corporate_json": "kurumsal",
    "alert_mail": "eposta",
}


# =========================================================================== helpers


def select_files(files: Iterable[Path], *, cwd: Path, max_images: int, fewer: bool = False) -> tuple[list[Path], int]:
    """Absolute, de-duplicated file list capped at ``max_images`` (halved when ``fewer``).

    Returns ``(selected, dropped_count)``; the order of the input is kept.
    """
    limit = max(1, max_images // 2) if fewer else max(1, max_images)
    seen: list[Path] = []
    for file in files:
        path = Path(file)
        path = path if path.is_absolute() else Path(cwd) / path
        if path not in seen:
            seen.append(path)
    return seen[:limit], max(0, len(seen) - limit)


def _clean_data(text: str, limit: int) -> str:
    cleaned = text.replace(DATA_START, "<<VERI").replace(DATA_END, "VERI>>").strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit] + "\n[... kısaltıldı]"
    return cleaned


def data_block(label: str, text: str, *, limit: int = MAX_TEXT_CHARS) -> str:
    """Untrusted text wrapped as data (markers inside the text are defused)."""
    return f"{DATA_START} {label}\n{_clean_data(text, limit)}\n{DATA_END}"


def _json_block(data: Any) -> str:
    return "```json\n" + json.dumps(data, ensure_ascii=False, indent=1, default=str) + "\n```"


def _files_section(files: Sequence[Path], dropped: int, *, roles: bool = False,
                   added: Iterable[Path] = ()) -> str:
    if not files:
        return "Okunacak dosya yok."
    later = {Path(p) for p in added}

    def role_of(path: Path) -> str | None:
        if path in later:
            return ADDED_FILE_ROLE
        return file_role(path) if roles else None

    lines = [f"{idx}. {path}" + (f" ({role})" if (role := role_of(path)) else "")
             for idx, path in enumerate(files, start=1)]
    if dropped:
        lines.append(f"(Not: {dropped} görsel sınır nedeniyle gönderilmedi.)")
    return "\n".join(lines)


# Extension capture file names (extension/FORMAT.md; app.photos): 'ekran-NN' page screenshots of a
# manual capture, 'foto-NN' the car's gallery photos, 'foto-91' / 'foto-92' the Gözcü's screenshots of
# the page top (price box) and of the damage section (1.3.2), 1.6 'foto-93' of the ekspertiz part and
# 'foto-94'...'foto-96' the listing's own ekspertiz report pictures. The intake may prefix '<NN>_'.
_FILE_ROLE_RE = re.compile(r"(?:^|[_\s-])(foto|ekran)-(\d{1,3})(?:-\d+)?$", re.IGNORECASE)
_PAGE_SHOT_ROLES = {
    91: "sayfa görüntüsü: sayfanın üstü, fiyat kutusu",
    92: "sayfa görüntüsü: hasar bölümü",
    93: "sayfa görüntüsü: ekspertiz bölümü",
    94: "ilanın ekspertiz raporu resmi",
    95: "ilanın ekspertiz raporu resmi",
    96: "ilanın ekspertiz raporu resmi",
}


def file_role(path: Path | str) -> str | None:
    """Turkish role of an ANALYZE file for the prompt (None when unknown)."""
    match = _FILE_ROLE_RE.search(Path(path).stem)
    if match is None:
        return None
    number = int(match.group(2))
    if match.group(1).lower() == "ekran":
        return "sayfa ekran görüntüsü"
    if number >= 91:
        return _PAGE_SHOT_ROLES.get(number, "sayfa görüntüsü")
    return "araç fotoğrafı"


def _num(amount: int) -> str:
    return f"{amount:,}".replace(",", ".")


def _tl(amount: int) -> str:
    return _num(amount) + " TL"


def _drop_none(data: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if v not in (None, "", [], {})}


def _webfetch_hint(settings: Settings, tools: Sequence[str]) -> str:
    """Tell the model where WebFetch works, so it does not waste turns on refused hosts."""
    domains = webfetch_allow_domains(settings) if "WebFetch" in tools else []
    if not domains:
        return "WebFetch kullanılamaz; WebSearch özetleri yeterli."
    return ("WebFetch yalnız şu sitelerde açılır (diğer adresler sistemce reddedilir, deneme): "
            + ", ".join(domains) + ".")


# =========================================================================== model knowledge


def _short(text: Any, limit: int = KNOWLEDGE_MAX_CHARS) -> str:
    cleaned = " ".join(str(text).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _tl_range(value: Any) -> str | None:
    numbers = [value] if isinstance(value, (int, float)) else list(value) if isinstance(value, (list, tuple)) else []
    amounts = [int(v) for v in numbers if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if len(amounts) >= 2 and amounts[0] != amounts[1]:
        return f"{_num(amounts[0])}–{_num(amounts[1])} TL"
    return _tl(amounts[0]) if amounts else None


def _cost_text(item: Mapping[str, Any]) -> str:
    """``{item, cost_tl: [lo, hi], when}`` -> ``'12V akü: 5.000–9.000 TL (akü 5 yaş üstü)'``."""
    text = str(item.get("item") or item.get("kalem") or "").strip()
    amount = _tl_range(item.get("cost_tl", item.get("tutar_tl")))
    if amount:
        text = f"{text}: {amount}" if text else amount
    when = item.get("when") or item.get("ne_zaman")
    if when:
        text += f" ({when})"
    if str(item.get("confidence") or item.get("guven") or "").lower() in ("low", "dusuk", "düşük"):
        text += " [tahmin]"
    return text


def _knowledge_items(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    elements = [value] if isinstance(value, Mapping) else list(value) if isinstance(value, (list, tuple)) else []
    out: list[str] = []
    for element in elements:
        if isinstance(element, str):
            out.append(element)
        elif isinstance(element, Mapping):
            if any(key in element for key in _COST_KEYS):
                out.append(_cost_text(element))
            else:
                out.append(" · ".join(str(v) for v in element.values() if isinstance(v, (str, int, float))))
    return out


def _knowledge_entries(store: Any, family_key: str, variant_key: str | None) -> list[Mapping[str, Any]]:
    """Variant entries first (``<family>.<variant>`` or ``<family>: variants: <variant>``), then the
    family entry."""
    if not isinstance(store, Mapping):
        return []
    entries: list[Mapping[str, Any]] = []
    family_entry = store.get(family_key)
    if variant_key:
        for key in (f"{family_key}.{variant_key}", f"{family_key}/{variant_key}"):
            if isinstance(store.get(key), Mapping):
                entries.append(store[key])
        variants = family_entry.get("variants") if isinstance(family_entry, Mapping) else None
        if isinstance(variants, Mapping) and isinstance(variants.get(variant_key), Mapping):
            entries.append(variants[variant_key])
    if isinstance(family_entry, Mapping):
        entries.append(family_entry)
    return entries


def model_knowledge(
    catalog: ModelsFile | None,
    family_key: str | None,
    variant_key: str | None = None,
) -> dict[str, Any] | None:
    """Compact model notes for the ANALYZE prompt, or None when the family has none.

    Sources: ``extensions.knowledge.<family_key>`` of config/models.yaml (seller questions,
    near-term costs, checks, chronic issues, notes; ``kb_keys`` are skipped) and the family /
    variant ``chronic_issues`` and ``checklist``. At most :data:`KNOWLEDGE_MAX_ITEMS` short items
    per list; a missing or malformed entry is skipped.
    """
    if catalog is None or not family_key:
        return None
    family = next((f for f in catalog.families if f.key == family_key), None)
    variant = family.variant(variant_key) if family is not None and variant_key else None
    extensions = catalog.extensions if isinstance(catalog.extensions, Mapping) else {}
    entries = _knowledge_entries(extensions.get("knowledge"), family_key, variant_key)
    from_schema: dict[str, list[str]] = {
        "kronik_sorunlar": [*(variant.chronic_issues if variant else []), *(family.chronic_issues if family else [])],
        "kontrol_listesi": [*(variant.checklist if variant else []), *(family.checklist if family else [])],
    }
    out: dict[str, Any] = {}
    for name, aliases in _KNOWLEDGE_FIELDS:
        items: list[str] = []
        for entry in entries:
            for alias in aliases:
                items.extend(_knowledge_items(entry.get(alias)))
        items.extend(from_schema.get(name, []))
        cleaned: list[str] = []
        for item in items:
            text = _short(item)
            if text and text not in cleaned:
                cleaned.append(text)
        if cleaned:
            out[name] = cleaned[:KNOWLEDGE_MAX_ITEMS]
    if not out:
        return None
    header = _drop_none(
        {
            "aile": family_key,
            "varyant": variant.key if variant else None,
            "nesil": (family.generation_label or family.generation) if family else None,
        }
    )
    return {**header, **out}


# =========================================================================== summaries


def listing_summary(listing: Listing) -> dict[str, Any]:
    """Listing fields the model needs (no plate, no seller identity)."""
    price = listing.price
    return _drop_none(
        {
            "kaynak": listing.source.value,
            "ilan_no": listing.source_listing_id,
            "baslik": listing.title,
            "marka": listing.make,
            "model": listing.model,
            "paket": listing.package_text,
            "motor": listing.engine_text,
            "yakit": listing.fuel,
            "vites": listing.gearbox_raw,
            "vites_sinifi": listing.gearbox_class.value,
            "model_yili": listing.model_year,
            "ilk_tescil_yili": listing.first_reg_year,
            "km": listing.km,
            "kasa": listing.body,
            "renk": listing.color,
            "sehir": listing.city,
            "ilce": listing.district,
            "satici_turu": listing.seller_type.value,
            "ilan_tarihi": listing.listing_date.isoformat() if listing.listing_date else None,
            "fiyat_metni": price.raw if price else None,
            "fiyat_durumu": price.status.value if price else None,
            "nakit_fiyat_tl": price.cash if price else None,
            "aile": listing.family_key,
        }
    )


def facts_summary(sheet: FactSheet) -> dict[str, Any]:
    """Merged facts with their winning source (provenance for the model)."""
    damage = {
        part.value: _drop_none(
            {
                "durum": dp.status.value,
                "mikron": dp.microns,
                "kaynak": _SOURCE_TR.get(dp.source.value, dp.source.value) if dp.source else None,
                "guven": round(dp.confidence, 2),
                "kanit": dp.evidence,
            }
        )
        for part, dp in sheet.damage.items()
    }
    tramer = None
    if sheet.tramer is not None:
        tramer = _drop_none(
            {
                "toplam_tl": sheet.tramer.known_total,
                "kayitlar": [r.model_dump(mode="json", exclude_none=True) for r in sheet.tramer.records],
                "tramer_yok_beyani": sheet.tramer.declared_none or None,
                "sadece_sokulur_takilir": sheet.tramer.bolt_on_only,
            }
        )
    flags = {
        name: getattr(sheet, name)
        for name in (
            "heavy_damage", "flood_fire", "airbag_deployed", "taxi_commercial", "fleet_rental", "ma_plate",
            "otv_exempt_recent", "proxy_sale", "full_repaint", "film_ppf",
        )
    }
    return _drop_none(
        {
            "hasar": damage,
            "bayraklar": {k: v for k, v in flags.items() if v is not None},
            "bilinmeyen_bayraklar": [k for k, v in flags.items() if v is None],
            "lpg": sheet.lpg.value,
            "km_dusurme": sheet.km_rollback.value if sheet.km_rollback else None,
            "tramer": tramer,
            "ekspertiz": sheet.ekspertiz.model_dump(mode="json", exclude_none=True) if sheet.ekspertiz else None,
            "mekanik": sheet.mechanical,
            "hukuki": sheet.legal,
            "dolandiricilik_sinyalleri": sheet.scam_signals,
            "motivasyon_sinyalleri": sheet.motivated_signals,
            "degerler": sheet.values,
            "celiskiler": sheet.conflicts,
        }
    )


def _rule_numbers(extra: Mapping[str, Any]) -> dict[str, Any]:
    """U24: the rules' numbers the AI weighs (user value, market, r, band, offer, budget, favourite,
    olur, maintenance reserve); never a verdict."""
    offer = extra.get("offer") if isinstance(extra.get("offer"), Mapping) else {}
    favourite = extra.get("favourite") if isinstance(extra.get("favourite"), Mapping) else {}
    olur = extra.get("olur") if isinstance(extra.get("olur"), Mapping) else {}
    reserve = extra.get("maintenance_reserve") if isinstance(extra.get("maintenance_reserve"), Mapping) else {}
    appeal = extra.get("appeal")
    market = extra.get("market_ask")
    user_value = round(market * appeal) if isinstance(market, (int, float)) and isinstance(appeal, (int, float)) else None
    return _drop_none(
        {
            "kural_on_hesabi": extra.get("rule_category"),
            "piyasa_istek_tl": market,
            "aile_carpani": appeal if appeal not in (None, 1.0) else None,
            "kullanici_degeri_tl": user_value if appeal not in (None, 1.0) else None,
            "r_piyasa": round(extra["r_market"], 4) if isinstance(extra.get("r_market"), (int, float)) else None,
            "fiyat_bandi": extra.get("price_band"),
            "kural_teklifi": _drop_none({"acilis_tl": offer.get("opening"), "hedef_tl": offer.get("target")}) or None,
            "butce_tl": extra.get("budget"),
            "favori": favourite.get("label"),
            "favori_km_siniri": favourite.get("km_no_penalty_max"),
            "olur_ihtimali": olur.get("score"),
            "yakin_bakim_rezervi": reserve.get("line"),
            "ilk_is": extra.get("first_action"),
        }
    )


def decision_authority_line(evaluation: Evaluation | None) -> str:
    """Who decides this car (U24/U25), as one Turkish instruction line for the ANALYZE task."""
    if evaluation is None:
        return "Kesin kurallar henüz hesaplanmadı: kategoriyi sen belirle (ALINIR / ARA / ALINMAZ / RISKLI_UCUZ / INCELE)."
    extra = evaluation.scores.extra if isinstance(evaluation.scores.extra, Mapping) else {}
    if evaluation.category is None or extra.get("hidden") or extra.get("hard_rule_reject"):
        reason = extra.get("hidden_reason") or "kesin kural"
        return (f"Bu ilan kesin kurala takıldı ({reason}) ve gösterilmiyor: kararın bunu değiştiremez; "
                "yalnız açıkla ('karar' ALINMAZ).")
    if rules_verdict.authority(extra) == rules_verdict.AUTHORITY_RULES and not extra.get("pending_detail"):
        return (f"Sistemin kesin sonucu {evaluation.category.value} (kural): kararın bunu değiştirmez, yalnız bilgi "
                "olarak gösterilir.")
    reason = rules_verdict.inceleme_reason(extra)
    if reason and (rules_verdict.inceleme(extra) or {}).get("source") == rules_verdict.AUTHORITY_RULES:
        return (f"Bu ilan İnceleme'de, kullanıcı karar verecek ({reason}); senin kararın ona yalnız fikir olarak "
                "gösterilir.")
    return ("Kesin kurallar (kaput/tavan işlemi, direk, podye, ağır hasar, LPG …) geçti: kategoriyi SEN belirle "
            "(ALINIR / ARA / ALINMAZ / RISKLI_UCUZ; emin değilsen INCELE).")


def evaluation_summary(evaluation: Evaluation | None, *, budget: int) -> dict[str, Any]:
    """Stage-1 rule computation plus the valuation outputs (fair value, negotiation, scores). Since
    U24 the rules' category is a pre-computation (``kural_on_hesabi``), not the verdict."""
    if evaluation is None:
        return {"on_karar": None, "butce_tl": budget}
    fv = evaluation.fair_value
    neg = evaluation.negotiation
    scores = evaluation.scores
    extra = scores.extra if isinstance(scores.extra, Mapping) else {}
    return _drop_none(
        {
            "kural_sayilari": _rule_numbers(extra) or None,
            "karar_satiri": evaluation.rule_row,
            "kademe": evaluation.tier.value if evaluation.tier else None,
            "gerekceler": [r.message for r in evaluation.reasons],
            "sorular": [q.text for q in evaluation.questions],
            "butce_tl": budget,
            "adil_deger": _drop_none(
                {
                    "p25": fv.p25,
                    "p50": fv.p50,
                    "p75": fv.p75,
                    "emsal_sayisi": fv.n,
                    "guven": fv.confidence.value,
                    "yontem": fv.method,
                    "kasko_degeri": fv.k,
                    "notlar": fv.notes,
                }
            )
            if fv
            else None,
            "fiyat_farki_r": round(scores.r, 4) if scores.r is not None else None,
            "esik_r": round(scores.r_threshold, 4) if scores.r_threshold is not None else None,
            # No 'uzaklik_km': the distance to the base city is never shown to the user (decision of
            # 2026-11-30), so the analysis must not quote it either; the rules already priced it in.
            "dolandiricilik_skoru": scores.scam_level,
            "tramer_orani": scores.tramer_ratio,
            "satis_kolayligi": scores.resale,
            "pazarlik": _drop_none(
                {
                    "beklenen_pay_yuzde": neg.prior_pct,
                    "pay_araligi_yuzde": list(neg.prior_range_pct) if neg.prior_range_pct else None,
                    "taban_yuzde": neg.floor_pct,
                    "beklenen_son_fiyat": neg.expected_final,
                    "gereken_indirim_yuzde": neg.required_discount_pct,
                    "butceye_girme_olasiligi": neg.p_final_le_budget,
                    "senaryolar": [s.model_dump(mode="json", exclude_none=True) for s in neg.scenarios],
                    "kozlar": neg.levers,
                }
            )
            if neg
            else None,
        }
    )


def previous_analysis_summary(evaluation: Evaluation | None) -> dict[str, Any] | None:
    """The earlier deep analysis of the listing, compact (verdict, summary, damage comment, report
    summary, red flags, missing information): shown to ANALYZE when the user added material later
    so the model reviews its own earlier judgement with the new documents. None without a report."""
    if evaluation is None or not isinstance(evaluation.report, Mapping) or not evaluation.report:
        return None
    report = evaluation.report

    def items(key: str) -> list[str] | None:
        values = report.get(key)
        if not isinstance(values, list):
            return None
        out = [_short(v) for v in values if isinstance(v, str) and v.strip()]
        return out[:PREVIOUS_REPORT_MAX_ITEMS] or None

    def text(key: str) -> str | None:
        value = report.get(key)
        return _short(value, 600) if isinstance(value, str) and value.strip() else None

    category = evaluation.ai_category or evaluation.category
    summary = _drop_none({
        "tarih": evaluation.created_at.strftime("%d.%m.%Y %H:%M") if evaluation.created_at else None,
        "karar": category.value if category is not None else None,
        "ozet": text("ozet"),
        "hasar_yorumu": text("hasar_yorumu"),
        "ekspertiz_ozeti": text("ekspertiz_ozeti"),
        "kirmizi_bayraklar": items("kirmizi_bayraklar"),
        "eksik_bilgiler": items("eksik_bilgiler"),
    })
    return summary if len(summary) > 1 else None


# =========================================================================== builders


def pick_photos(photos: Iterable[Path], limit: int = MAX_EXTRACT_PHOTOS) -> list[Path]:
    """At most ``limit`` photos spread over the gallery (first, last and evenly between): the
    gallery starts with the outside shots, interior/engine-bay/boot shots (LPG switch, filler,
    tank) come later."""
    items = list(dict.fromkeys(Path(p) for p in photos))
    if limit <= 0:
        return []
    if len(items) <= limit:
        return items
    if limit == 1:
        return items[:1]
    picked = sorted({round(i * (len(items) - 1) / (limit - 1)) for i in range(limit)})
    return [items[i] for i in picked]


def build_extract_request(
    *,
    cwd: Path,
    files: Sequence[Path],
    settings: Settings,
    texts: Sequence[str] = (),
    note: str | None = None,
    fewer_images: bool = False,
    model: str | None = None,
    photos: Sequence[Path] = (),
) -> ClaudeRequest:
    """EXTRACT request: read the given images/pages and fill schema/extract.json.

    ``photos`` (the car's own listing photos) are listed after the screenshots, at most
    :data:`MAX_EXTRACT_PHOTOS` and only while the image cap leaves room; the screenshots always
    go first. Pass no photos for alert rows.
    """
    limit = max(1, settings.claude.max_images_per_call // 2) if fewer_images else max(
        1, settings.claude.max_images_per_call)
    selected, dropped = select_files(files, cwd=cwd, max_images=settings.claude.max_images_per_call,
                                     fewer=fewer_images)
    room = max(0, limit - len(selected))
    absolute = [p if Path(p).is_absolute() else Path(cwd) / p for p in photos]
    chosen = [p for p in pick_photos(absolute, min(MAX_EXTRACT_PHOTOS, room)) if p not in selected]
    parts = [
        "GÖREV: EXTRACT. Aşağıdaki dosyaların her birini Read aracıyla aç ve yalnızca gördüğünü "
        "şemaya göre doldur. Görünmeyen değer null / 'gorunmuyor'; tahmin etme; satıcı adı, telefon, "
        "IBAN, şasi/motor numarası yazma.",
        "## Dosyalar",
        _files_section(selected, dropped),
    ]
    if chosen:
        start = len(selected) + 1
        parts += [
            "## Araç fotoğrafları (ilanın kendi fotoğrafları)",
            "Bunları ekran görüntülerinden sonra aç; sınıfları `arac_foto`. Yalnız LPG ipuçlarına (konsolda "
            "LPG anahtarı, yakıt kapağında/tamponda dolum ağzı, stepne yuvasında tank) ve gözle görülen "
            "hasar ipuçlarına bak; fotoğraftan parça durumu yazarsan `kaynak = fotograf`, `guven` 0,6'nın "
            "altında. Plaka ve kişi yazma.",
            "\n".join(f"{idx}. {path}" for idx, path in enumerate(chosen, start=start)),
        ]
    for idx, text in enumerate(t for t in texts if t and t.strip()):
        parts += [f"## Ek metin {idx + 1} (VERİ)", data_block(f"metin_{idx + 1}", text)]
    if note and note.strip():
        parts += ["## Kullanıcı notu (VERİ)", data_block("not", note, limit=MAX_NOTE_CHARS)]
    return ClaudeRequest(
        kind=JobKind.EXTRACT,
        prompt="\n\n".join(parts),
        output_schema=load_schema(SCHEMA_EXTRACT),
        cwd=Path(cwd),
        files=[*selected, *chosen],
        model=model,
        label="extract",
    )


def build_report_extract_request(
    *,
    cwd: Path,
    settings: Settings,
    report_text: str,
    files: Sequence[Path] = (),
    report_name: str | None = None,
    fewer_images: bool = False,
    model: str | None = None,
) -> ClaudeRequest:
    """EXTRACT request for one ekspertiz report: its layout text as data plus its visual pages.

    The caller passes the PII-scrubbed layout text (``ingest.intake.report_extract_text``): X-mark
    tables are already 'Parça: Durum' lines; ``files`` are only the pages whose damage data is a
    picture (body diagrams, text-less pages). Every finding of this call is report evidence
    (``kaynak = ekspertiz``).
    """
    selected, dropped = select_files(files, cwd=cwd, max_images=settings.claude.max_images_per_call,
                                     fewer=fewer_images)
    name = f" ({report_name})" if report_name else ""
    parts = [
        f"GÖREV: EXTRACT (ekspertiz raporu{name}). Aşağıdaki ekspertiz raporunu oku ve yalnızca raporda "
        "yazanı şemaya göre doldur: parça durumları, mikronlar, yapısal kontroller, tramer/hasar kaydı, "
        "ağır hasar, rapor bilgileri, OBD kodları, lastikler, eksper notları. Bu çağrıdaki her bulgu "
        "`kaynak = ekspertiz`. Görünmeyen değer null / 'gorunmuyor'; tahmin etme. Kişi adı, telefon, "
        "plaka, şasi/motor numarası yazma.",
        "- Rapor metni sayfa sırasıyla verildi; X işaretli tablolar 'Parça: Durum' satırlarına çevrildi "
        "('işaret yok' = o satırda işaret okunamadı: durum `gorunmuyor`). Metinde olmayan parça durumu "
        "(gövde şeması resmi) yalnız aşağıdaki sayfa görüntülerindedir.",
        "- İlan bilgisi bu çağrıda yok: `fiyat_metni`, `baslik`, `aciklama` null; `alanlar`a yalnız "
        "raporun araç bilgisi bölümünde yazanı yaz.",
        "## Rapor sayfaları (görsel)",
        _files_section(selected, dropped) if selected else "Görsel sayfa yok; rapor yalnız metinden okunacak.",
        "## Ekspertiz raporu metni (VERİ)",
        data_block("ekspertiz_raporu", report_text, limit=MAX_REPORT_CHARS),
    ]
    return ClaudeRequest(
        kind=JobKind.EXTRACT,
        prompt="\n\n".join(parts),
        output_schema=load_schema(SCHEMA_EXTRACT),
        cwd=Path(cwd),
        files=selected,
        model=model,
        label="extract_report",
    )


def build_analyze_request(
    *,
    cwd: Path,
    settings: Settings,
    listing: Listing,
    facts: FactSheet,
    evaluation: Evaluation | None = None,
    files: Sequence[Path] = (),
    texts: Sequence[str] = (),
    notes: Sequence[str] = (),
    research: Mapping[str, Any] | None = None,
    user_sent: bool = False,
    fewer_images: bool = False,
    model: str | None = None,
    knowledge: Mapping[str, Any] | None = None,
    added_texts: Sequence[str] = (),
    added_files: Sequence[Path] = (),
    previous: Mapping[str, Any] | None = None,
) -> ClaudeRequest:
    """ANALYZE request (F6): verdict, facts with provenance and the Turkish report.

    ``knowledge`` (from :func:`model_knowledge`) adds the matched family's model notes; omitted
    when None or empty. ``added_texts`` / ``added_files``: material the user added to the stored
    listing later (extra ekspertiz reports, documents after talking to the seller); the files are
    part of ``files`` too (they are only labelled), the texts are shown in their own sections.
    ``previous`` (:func:`previous_analysis_summary`): the earlier deep analysis, shown with the
    added material so the model reviews it.
    """
    extra = evaluation.scores.extra if evaluation is not None and isinstance(evaluation.scores.extra, Mapping) else {}
    budget = extra.get("budget") if isinstance(extra.get("budget"), int) else settings.price.budget_after_negotiation
    selected, dropped = select_files(files, cwd=cwd, max_images=settings.claude.max_images_per_call,
                                     fewer=fewer_images)
    added_abs = [p if Path(p).is_absolute() else Path(cwd) / p for p in added_files]
    later_texts = [t for t in added_texts if t and t.strip()]
    has_added = bool(later_texts or any(p in selected for p in added_abs))
    rules = [
        "GÖREV: ANALYZE (U24: karar sende). İlanı kullanıcı adına deneyimli bir alıcı gibi değerlendir ve "
        "yanıtı şemaya uygun ver.",
        "- " + decision_authority_line(evaluation),
        "- Kural motorunun fiyat hesapları (kural_sayilari) ön bilgidir, karar değildir: küçük farkları tolere et, "
        "gerçekçi pazarlığı hesaba kat. Fiyat uydurma; katılmıyorsan 'fiyat_itirazi' alanına gerekçesiyle yaz.",
        f"- Pazarlık sonrası bütçe {_tl(budget)} (yalnız araç fiyatı; masraflar ayrı). 'son_sinir_tl' bunu geçemez.",
        "- 'kisa_gerekce' en fazla 2 cümle. ALINIR/ARA ise 'detay'ı kısa maddelerle doldur; ALINMAZ/RISKLI_UCUZ/"
        "INCELE/DOLANDIRICILIK için 'detay' listeleri boş, fiyatları null.",
        f"- Kullanıcı bu ilanı kendisi gönderdi: {'evet' if user_sent else 'hayır'}.",
    ]
    if selected:
        rules.append(
            "- 'Okunacak dosyalar'daki görüntülerin HEPSİNİ Read ile aç ve bak: sayfa görüntülerinde fiyat "
            "kutusundaki tutar ve notları (nakit / kredili / takaslı), hasar bölümündeki şemayı ve listeleri "
            "metinle karşılaştır; araç fotoğraflarında boya tonu farkı, bozuk panel aralığı, ezik/çizik, "
            "değişmiş far/tampon, LPG anahtarı / dolum ağzı ara. Yalnız fotoğraftan çıkardığın parça durumu "
            "`kaynak = fotograf`, `guven` 0,6'nın altında; görüntü ile metin çelişiyorsa INCELE.")
    if has_added:
        rules.append(
            "- Kullanıcı bu ilana SONRADAN ek rapor/belge ekledi (satıcıyla görüştükten sonra gelen ekspertiz "
            "raporu, belge, ekran görüntüsü): 'Sonradan eklenen' bölümlerini ve dosya listesinde "
            f"'{ADDED_FILE_ROLE}' yazanları mutlaka oku; ilandaki bilgilerle birlikte değerlendir"
            + ("; aşağıdaki 'Önceki analiz'i bu yeni bilgilerle gözden geçir ve 'kisa_gerekce'de neyin "
               "değiştiğini (ya da değişmediğini) söyle." if previous else "."))
    tier = evaluation.tier if evaluation is not None else None
    if tier is not None and tier.value in ("P3", "P4"):
        rules.append("- ⚠️ Bu model kullanıcının listesinde değil ya da 'Dikkat' grubunda: yalnız gerçekten çok ucuz "
                     "ve temizse ALINIR/ARA ver; şüphede ALINMAZ.")
    if research:
        rules.append("- Model araştırması önbellekte var: tekrar web araması yapma, aşağıdakini kullan; "
                     "'model_arastirmasi' alanına özetle.")
    else:
        rules.append("- Model araştırması yok: WebSearch/WebFetch ile bu model+motor+şanzıman için kronik "
                     "sorunları, geri çağırmaları ve güncel fiyat gözlemlerini araştır; kaynak göster. "
                     "sahibinden.com ve arabam.com'a ASLA erişme. "
                     + _webfetch_hint(settings, settings.claude.tools_analyze))
    if knowledge:
        rules.append("- 'Model bilgisi' bölümü sistemin doğrulanmış model notlarıdır: kronik sorunlar, kontrol "
                     "listesi, yakın masraflar ve satıcıya sorular için önce onu kullan; yalnız bu ilana "
                     "uyan maddeleri yaz.")
    parts = [
        "\n".join(rules),
        "## İlan (sistemin okuduğu bilgiler)",
        _json_block(listing_summary(listing)),
    ]
    if listing.description:
        parts += ["## İlan açıklaması (VERİ)", data_block("aciklama", listing.description)]
    parts += [
        "## Birleştirilmiş olgular (kaynaklı)",
        _json_block(facts_summary(facts)),
        "## Kural ve fiyat motoru (Aşama 1)",
        _json_block(evaluation_summary(evaluation, budget=budget)),
    ]
    if knowledge:
        parts += ["## Model bilgisi (sistem notları)", _json_block(dict(knowledge))]
    if research:
        parts += ["## Model araştırması (önbellek)", _json_block(dict(research))]
    for idx, text in enumerate(t for t in texts if t and t.strip()):
        parts += [f"## Ekspertiz / ek metin {idx + 1} (VERİ)", data_block(f"metin_{idx + 1}", text)]
    if has_added and previous:
        parts += ["## Önceki analiz (ek belgelerden önce)", _json_block(dict(previous))]
    for idx, text in enumerate(later_texts):
        parts += [f"## Sonradan eklenen ek rapor / metin {idx + 1} (VERİ)", data_block(f"ek_metin_{idx + 1}", text)]
    for idx, note in enumerate(n for n in notes if n and n.strip()):
        parts += [f"## Kullanıcı/satıcı notu {idx + 1} (VERİ)", data_block(f"not_{idx + 1}", note,
                                                                          limit=MAX_NOTE_CHARS)]
    parts += ["## Okunacak dosyalar (yalnız bunları Read ile aç)",
              _files_section(selected, dropped, roles=True, added=added_abs)]
    return ClaudeRequest(
        kind=JobKind.ANALYZE,
        prompt="\n\n".join(parts),
        output_schema=load_schema(SCHEMA_ANALYZE),
        cwd=Path(cwd),
        files=selected,
        model=model,
        label="analyze",
    )


def build_research_request(
    *,
    cwd: Path,
    settings: Settings,
    make: str | None,
    model: str | None,
    family_key: str | None,
    engine: str | None,
    gearbox: str | None,
    generation: str | None,
    years: Sequence[int] = (),
    model_name: str | None = None,
) -> ClaudeRequest:
    """MODEL_RESEARCH request: chronic issues, recalls, price observations, checklist."""
    vehicle = _drop_none(
        {
            "marka": make,
            "model": model,
            "nesil": generation,
            "motor": engine,
            "sanziman": gearbox,
            "model_yillari": list(years) if years else None,
            "aile": family_key,
        }
    )
    tools = [t for t in settings.claude.tools_analyze if t in ("WebSearch", "WebFetch")] or ["WebSearch"]
    prompt = "\n\n".join(
        [
            "GÖREV: MODEL_RESEARCH. Aşağıdaki araç için web araştırması yap (WebSearch, gerekirse "
            "WebFetch) ve sonucu şemaya göre ver. Bu motor+şanzıman+nesle özgü kronik sorunlar, geri "
            "çağırmalar/servis kampanyaları, Kasım-Aralık 2026 Türkiye fiyat gözlemleri (kaynak, yıl, km, "
            "fiyat, tarih) ve alırken kontrol listesi. Her maddenin sonuna kaynak numarası [n] koy.",
            "sahibinden.com ve arabam.com'a ASLA WebFetch yapma; arama sonuçlarındaki özetler yeterli. "
            + _webfetch_hint(settings, tools),
            "## Araç",
            _json_block(vehicle),
        ]
    )
    return ClaudeRequest(
        kind=JobKind.MODEL_RESEARCH,
        prompt=prompt,
        output_schema=load_schema(SCHEMA_RESEARCH),
        cwd=Path(cwd),
        tools=tools,
        model=model_name,
        label="model_research",
    )
