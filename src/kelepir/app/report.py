"""Stand-alone HTML report of one listing (``rapor.html`` in the processed watch folder). Owner: INTEGRATION.

Pure rendering: every external string is HTML-escaped; no scripts, no external resources, so the
file opens offline in any browser. The deep (Claude) report is rendered here with Turkish titles
and TL amounts in the Turkish thousands format (``1.100.000 TL``), not as raw keys/numbers.
"""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from typing import Any

from kelepir.config.settings import Settings
from kelepir.core.enums import Category, Stage
from kelepir.core.models import Evaluation, Fact, Listing
from kelepir.notify.templates import (
    build_verdict,
    describe_fact,
    filtered_text,
    format_km,
    format_tl,
    report_sections,
)

_CSS = """
body{font-family:Segoe UI,Roboto,Arial,sans-serif;max-width:860px;margin:24px auto;padding:0 16px;
color:#1d1d1f;background:#fff;line-height:1.45}
h1{font-size:1.25rem;margin:0 0 .3rem}h2{font-size:1.02rem;margin:1.2rem 0 .3rem;border-bottom:1px solid #ddd}
.head{font-weight:600;padding:.6rem .8rem;border-radius:8px;background:#f3f4f6}
pre{white-space:pre-wrap;font-family:inherit;margin:0}table{border-collapse:collapse}
td{padding:2px 12px 2px 0;vertical-align:top}.muted{color:#666;font-size:.88rem}
ul{margin:.2rem 0;padding-left:1.2rem}
@media (prefers-color-scheme:dark){body{background:#111;color:#eee}.head{background:#222}h2{border-color:#333}
.muted{color:#aaa}}
"""

# Deep-report keys (ai.facts.report_from_analyze) in display order -> Turkish section titles.
REPORT_TITLES: dict[str, str] = {
    "ozet": "Özet",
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
    "fiyat_itirazi": "Fiyat itirazı",
    "ai_karar": "Yapay zekâ kararı",
    "ai_gerekceler": "Yapay zekâ gerekçeleri",
}
# Nested keys -> Turkish labels.
FIELD_TITLES: dict[str, str] = {
    "acilis": "Açılış",
    "hedef": "Hedef",
    "tavan": "Tavan",
    "kozlar": "Kozlar",
    "satici_derse": "Satıcı derse",
    "satici": "Satıcı",
    "cevap": "Cevap",
    "notlar": "Notlar",
    "baslik": "Başlık",
    "aciklama": "Açıklama",
    "kalem": "Kalem",
    "tutar_alt_tl": "Alt tutar",
    "tutar_ust_tl": "Üst tutar",
    "not": "Not",
    "seviye": "Seviye",
    "engeller": "Engeller",
    "ozet": "Özet",
    "kronik_sorunlar": "Kronik sorunlar",
    "geri_cagirmalar": "Geri çağırmalar",
    "fiyat_gozlemleri": "Fiyat gözlemleri",
    "kaynaklar": "Kaynaklar",
    "kontrol_listesi": "Kontrol listesi",
    "url": "Adres",
}
_MONEY_KEYS = frozenset({"acilis", "hedef", "tavan", "fiyat", "tutar"})
_SKIP_KEYS = frozenset({"fetched_at", "from"})
_LEVELS_TR = {"kolay": "kolay", "orta": "orta", "zor": "zor", "bilinmiyor": "bilinmiyor"}


def _e(text: object) -> str:
    return html.escape(str(text), quote=True)


def _title(key: str) -> str:
    known = REPORT_TITLES.get(key) or FIELD_TITLES.get(key)
    if known:
        return known
    text = key.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else key


def _is_money_key(key: str) -> bool:
    return key in _MONEY_KEYS or key.endswith("_tl")


def _scalar(key: str, value: Any) -> str:
    """One value as display text (TL amounts and km in the Turkish format)."""
    if isinstance(value, bool):
        return "evet" if value else "hayır"
    if isinstance(value, int) and _is_money_key(key):
        return format_tl(value)
    if isinstance(value, int) and key == "km":
        return format_km(value)
    if isinstance(value, float) and value.is_integer() and _is_money_key(key):
        return format_tl(int(value))
    return str(value)


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _cost_item(item: Mapping[str, Any]) -> str:
    low, high = item.get("tutar_alt_tl"), item.get("tutar_ust_tl")
    amounts = [format_tl(v) for v in (low, high) if isinstance(v, int)]
    text = str(item.get("kalem") or "")
    if amounts:
        text += ": " + " – ".join(dict.fromkeys(amounts))
    if item.get("not"):
        text += f" ({item['not']})"
    return _e(text)


def _seller_reply(item: Mapping[str, Any]) -> str:
    return f"Satıcı “{_e(item.get('satici') or '')}” derse → {_e(item.get('cevap') or '')}"


def _scenario(item: Mapping[str, Any]) -> str:
    return f"<b>{_e(item.get('baslik') or '')}</b>: {_e(item.get('aciklama') or '')}"


def _source(item: Mapping[str, Any]) -> str:
    # Shown as text, never as a link: the report must not lead to any request by itself.
    title, url = item.get("baslik"), item.get("url")
    return _e(f"{title} — {url}" if title and url and title != url else (url or title or ""))


_ITEM_RENDERERS = {
    "yakin_masraflar": _cost_item,
    "satici_derse": _seller_reply,
    "senaryolar": _scenario,
    "kaynaklar": _source,
}


def _render(key: str, value: Any) -> str:
    """HTML for one report value (recursive; mappings become tables, lists become bullets)."""
    if isinstance(value, Mapping):
        rows = []
        for sub_key, sub in value.items():
            if sub_key in _SKIP_KEYS or _empty(sub):
                continue
            rows.append(f"<tr><td>{_e(_title(str(sub_key)))}</td><td>{_render(str(sub_key), sub)}</td></tr>")
        return "<table>" + "".join(rows) + "</table>" if rows else ""
    if isinstance(value, (list, tuple)):
        renderer = _ITEM_RENDERERS.get(key)
        items = []
        for item in value:
            if _empty(item):
                continue
            if renderer is not None and isinstance(item, Mapping):
                items.append(renderer(item))
            else:
                items.append(_render(key, item))
        return "<ul>" + "".join(f"<li>{i}</li>" for i in items if i) + "</ul>" if items else ""
    if isinstance(value, str):
        return f"<pre>{_e(value.strip())}</pre>"
    return _e(_scalar(key, value))


def deep_report_html(
    report: Mapping[str, Any] | None, *, only: Sequence[str] = (), skip: Sequence[str] = ()
) -> str:
    """The Claude report as HTML sections: Turkish titles, TL amounts as '1.100.000 TL'."""
    if not report:
        return ""
    order = list(REPORT_TITLES)
    keys = sorted(report, key=lambda k: (order.index(k) if k in order else len(order), str(k)))
    parts: list[str] = []
    for key in keys:
        value = report[key]
        if key in _SKIP_KEYS or key in skip or (only and key not in only) or _empty(value):
            continue
        if key == "ai_karar" and isinstance(value, str):
            try:
                body = _e(Category(value).label_tr)
            except ValueError:
                body = _e(value)
        elif key == "satis_kolayligi" and isinstance(value, Mapping):
            level = _LEVELS_TR.get(str(value.get("seviye") or ""), str(value.get("seviye") or "bilinmiyor"))
            body = f"<p>{_e(level)}</p>"
            blockers = [b for b in value.get("engeller") or [] if isinstance(b, str) and b.strip()]
            if blockers:
                body += "<p>Engeller:</p>" + _render("engeller", blockers)
        else:
            body = _render(str(key), value)
        if body:
            parts.append(f"<h2>{_e(_title(str(key)))}</h2>{body}")
    return "".join(parts)


def _facts_table(facts: Sequence[Fact], *, limit: int = 60) -> str:
    rows = []
    for fact in list(facts)[:limit]:
        try:
            text = describe_fact(fact)
        except Exception:  # noqa: BLE001 - one odd fact must not break the report
            text = f"{fact.field}: {fact.value}"
        rows.append(f"<tr><td>{_e(text)}</td></tr>")
    return "<table>" + "".join(rows) + "</table>" if rows else "<p class='muted'>Olgu yok.</p>"


def report_html(
    listing: Listing,
    evaluation: Evaluation | None,
    *,
    settings: Settings,
    facts: Sequence[Fact] = (),
    panel_url: str | None = None,
) -> str:
    """Full HTML document for one listing (verdict sections, deep report, facts, panel link)."""
    title = listing.car_label
    parts: list[str] = [f"<h1>{_e(title)}</h1>"]
    meta = [
        format_tl(listing.price.cash) if listing.price and listing.price.cash is not None else None,
        f"{format_km(listing.km)}" if listing.km is not None else None,
        listing.city,
        f"{listing.source.value} · {listing.source_listing_id}",
    ]
    parts.append("<p class='muted'>" + _e(" · ".join(m for m in meta if m)) + "</p>")
    if evaluation is None:
        parts.append("<p class='head'>Henüz karar yok.</p>")
    elif evaluation.category is None:
        parts.append(f"<p class='head'>{_e(filtered_text(listing, evaluation))}</p>")
    else:
        verdict = build_verdict(listing, evaluation, settings=settings)
        parts.append(f"<p class='head'>{_e(verdict.headline)}</p>")
        deep = evaluation.report if evaluation.stage is Stage.DEEP else None
        report_titles = set(report_sections(deep)) if deep else set()
        if deep:
            parts.append(deep_report_html(deep, only=("ozet",)))
        for name, body in verdict.sections.items():
            if name in report_titles:
                continue  # rendered from the report itself (Turkish labels, TL formatting)
            parts.append(f"<h2>{_e(name)}</h2><pre>{_e(body)}</pre>")
        if verdict.seller_message:
            parts.append(f"<h2>Satıcıya mesaj</h2><pre>{_e(verdict.seller_message)}</pre>")
        tail = [line for line in (verdict.cost_line, verdict.resale_line) if line]
        if tail:
            parts.append("<h2>Masraf ve satış</h2><pre>" + _e("\n".join(tail)) + "</pre>")
        if deep:
            parts.append(deep_report_html(deep, skip=("ozet",)))
    if facts:
        parts.append("<h2>Olgular (kaynaklı)</h2>" + _facts_table(facts))
    links = []
    if listing.url:
        # The listing's own page, opened by the user in the browser (the app never requests it).
        if listing.url.lower().startswith(("https://", "http://")):
            links.append(f"İlan: <a href='{_e(listing.url)}' rel='noopener noreferrer'>{_e(listing.url)}</a>")
        else:
            links.append(f"İlan: {_e(listing.url)}")
    if panel_url:
        links.append(f"Panel: <a href='{_e(panel_url)}'>{_e(panel_url)}</a>")
    if links:
        parts.append("<p class='muted'>" + "<br>".join(links) + "</p>")
    body = "\n".join(parts)
    return (
        "<!doctype html><html lang='tr'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{_e(title)} — Kelepir Radar</title><style>{_CSS}</style></head>"
        f"<body>{body}<p class='muted'>Kelepir Radar raporu</p></body></html>"
    )
