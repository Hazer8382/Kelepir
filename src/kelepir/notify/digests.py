"""Scheduled messages (spec 8). Owner: G (interface).

07:45 'Gece gelenler — ilk iş bunları ara'; 21:30: (1) yarın aranacaklar (/ara), (2) en iyi 5 yeni
aday, (3) takiptekilerde fiyat değişimleri, (4) tek satır sağlık + the Gözcü line (sites watched,
last data, incidents today; U12), (5) 'bugün N ilan filtre 1–4'te elendi' counts, (6) today's
❌ ALINMAZ, one line each (model · year · price · main reason): since U13 they get no Telegram
card, so this is where the user sees them. Hourly ARA bundles (quiet; only items queued by older
versions: U13 cards are never bundled).

Corporate stock (``listing.extra.baseline``: listings already online at a source's first crawl,
evaluated quietly) is not 'new': the morning list, the 'en iyi 5 yeni aday' and the ALINMAZ
sections leave it out and only say how many stock candidates were evaluated (details: /stok,
panel 'Mevcut stok').

All functions return Telegram HTML (external strings escaped); the scheduler (INTEGRATION) sends
them with :func:`kelepir.notify.outbox.enqueue_text` + ``flush`` - except in Telegram minimal mode
(decisions.md U14, the default), where nothing is scheduled and ``/rapor`` sends the evening report
on demand. The bundle functions consume pending ``bundle`` outbox items (marked sent, they are
delivered inside the digest).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from kelepir.config.settings import Settings
from kelepir.core.enums import CallStatus, FilterStep
from kelepir.core.timeutil import start_of_day, to_db, to_tr, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import actions, queries
from kelepir.notify import verdicts as vv
from kelepir.notify.outbox import VERDICT_KIND
from kelepir.notify.queries import CALL_CATEGORIES, CATEGORY_ORDER, ListingRow
from kelepir.notify.templates import alinmaz_line, build_verdict, escape_html, format_pct, format_tl

log = logging.getLogger(__name__)

STATE_LAST_BUNDLE = "notify.last_bundle_at"
MORNING_MAX = 10
BUNDLE_MAX = 15
ALINMAZ_MAX = 15


def _headline(row: ListingRow, settings: Settings) -> str:
    if row.evaluation is None or row.evaluation.category is None:
        return row.listing.car_label
    try:
        return build_verdict(row.listing, row.evaluation, settings=settings).headline
    except Exception:  # a broken row must not kill the digest
        log.warning("digest: cannot build verdict for listing %s", row.listing.id, exc_info=True)
        return row.listing.car_label


def _first_question(row: ListingRow) -> str | None:
    if row.evaluation is None or not row.evaluation.questions:
        return None
    return min(row.evaluation.questions, key=lambda q: q.priority).text


def _is_stock(row: ListingRow) -> bool:
    """Corporate stock: a baseline listing, or a quiet 'Mevcut stok' evaluation (the pipeline's
    ``scores.extra['current_stock']``, e.g. stock stored by an older version and evaluated later)."""
    if row.listing.extra.get("baseline"):
        return True
    return bool(row.evaluation is not None and row.evaluation.scores.extra.get("current_stock"))


def _stock_line(count: int) -> str:
    return f"🏢 Kurumsal stokta {count} aday değerlendirildi (bildirim gelmez): /stok"


async def pending_bundle_items(db: Database, *, at: datetime) -> list:
    """Pending ``bundle`` verdict items created up to ``at`` (oldest first)."""
    return [
        item
        for item in await repo.outbox_pending(db, limit=1000)
        if item.kind == VERDICT_KIND and item.payload.get("delivery") == "bundle" and item.created_at <= at
    ]


async def _consume_bundles(db: Database, *, at: datetime) -> int:
    items = await pending_bundle_items(db, at=at)
    for item in items:
        await repo.outbox_mark_sent(db, item.id, [])
    return len(items)


async def morning_digest(
    db: Database, settings: Settings, *, at: datetime, consume_bundles: bool = True
) -> str | None:
    """Morning message text (None if there is nothing to say)."""
    at = to_tr(at)
    since = datetime.combine(at.date() - timedelta(days=1), settings.notifications.evening_digest_time, tzinfo=tr_tz())
    rows = await queries.latest_rows(db, categories=CALL_CATEGORIES, since=since, until=at, limit=200)
    rows = [r for r in rows if r.call_status is not CallStatus.ELENDI
            and vv.is_call_candidate(r.listing, r.evaluation)]  # never ⏳ İnceleniyor / hidden (U15/U16)
    stock = sum(1 for r in rows if _is_stock(r))
    rows = queries.sort_call_rows([r for r in rows if not _is_stock(r)])
    if consume_bundles:
        await _consume_bundles(db, at=at)
    if not rows and not stock:
        return None
    lines = ["🌅 <b>Gece gelenler — ilk iş bunları ara</b>", ""]
    for i, row in enumerate(rows[:MORNING_MAX], 1):
        lines.append(f"{i}. {escape_html(_headline(row, settings))}")
        question = _first_question(row)
        if question:
            lines.append(f"    ❓ {escape_html(question)}")
    if len(rows) > MORNING_MAX:
        lines.append(f"… ve {len(rows) - MORNING_MAX} ilan daha (panel: Aranacaklar)")
    if not rows:
        lines.append("Gece yeni aday gelmedi.")
    if stock:
        lines.extend(["", _stock_line(stock)])
    return "\n".join(lines)


async def _state_lines(db: Database, *, at: datetime) -> list[str]:
    lines = []
    if await actions.is_paused(db):
        lines.append("⏸ Otomatik tarama duraklatıldı (/devam ile açılır).")
    until = await actions.silent_until(db, at=at)
    if until is not None:
        lines.append(f"🔕 Sessiz mod açık ({until:%H:%M} saatine kadar).")
    return lines


async def evening_digest(
    db: Database, settings: Settings, *, at: datetime, health_line: str | None = None
) -> str:
    """Evening report text. ``health_line``: one line from ops.health (passed by the scheduler)."""
    at = to_tr(at)
    day_start = start_of_day(at)
    lines = [f"🌙 <b>Akşam raporu</b> · {at:%d.%m.%Y}"]
    lines.extend(await _state_lines(db, at=at))

    lines.extend(["", "<b>1) Yarın aranacaklar</b> (/ara)"])
    calls = await queries.call_list_rows(db, at=at, limit=10)
    if calls:
        for i, row in enumerate(calls, 1):
            status = f" [{row.call_status.label_tr}]" if row.call_status not in (None, CallStatus.ARANMADI) else ""
            lines.append(f"{i}. {escape_html(_headline(row, settings))}{escape_html(status)}")
    else:
        lines.append("Aranacak ilan yok.")

    lines.extend(["", "<b>2) En iyi 5 yeni aday</b>"])
    today_all = [r for r in await queries.latest_rows(db, categories=CALL_CATEGORIES, since=day_start, limit=300)
                 if vv.is_call_candidate(r.listing, r.evaluation)]
    stock_today = sum(1 for r in today_all if _is_stock(r))
    today = [r for r in today_all if not _is_stock(r)]

    def _rank(row: ListingRow) -> tuple[float, int]:
        r = row.evaluation.scores.r if row.evaluation is not None else None
        order = CATEGORY_ORDER.get(row.category, 9) if row.category else 9
        return (r if r is not None else 9.0, order)

    best = sorted(today, key=_rank)[:5]
    if best:
        lines.extend(f"{i}. {escape_html(_headline(row, settings))}" for i, row in enumerate(best, 1))
    else:
        lines.append("Bugün yeni aday yok.")
    if stock_today:
        lines.append(_stock_line(stock_today))

    lines.extend(["", "<b>3) Takiptekilerde fiyat değişimleri</b>"])
    tracked_ids = await repo.list_tracked_ids(db)
    changes = await queries.price_changes(db, tracked_ids, since=day_start) if tracked_ids else []
    if changes:
        for change in changes:
            listing = await repo.get_listing(db, change.listing_id)
            label = listing.car_label if listing is not None else f"ilan #{change.listing_id}"
            sign = "+" if change.change_fraction > 0 else "−"
            lines.append(
                f"• {escape_html(label)}: {format_tl(change.old_price)} → {format_tl(change.new_price)}"
                f" ({sign}{format_pct(change.change_fraction, decimals=1)})"
            )
    else:
        lines.append("Değişiklik yok." if tracked_ids else "Takipte ilan yok.")

    lines.extend(["", f"<b>4) Sağlık:</b> {escape_html(health_line or 'bilgi yok')}"])
    lines.append(escape_html(await _gozcu_line(db, settings, at=at)))

    counts = await queries.filter_counts(db, since=day_start, until=at + timedelta(seconds=1))
    total = sum(counts.values())
    detail = ""
    if total:
        detail = " (" + " · ".join(f"{s.value}: {counts.get(s, 0)}" for s in (
            FilterStep.F1, FilterStep.F2, FilterStep.F3, FilterStep.F4)) + ")"
    lines.extend(["", f"<b>5) Bugün {total} ilan filtre 1–4'te elendi</b>{detail}"])
    hidden = await queries.hidden_count(db, since=day_start, until=at + timedelta(seconds=1))
    if hidden:  # U15: hard-rule failures and scam suspects are listed on Elenenler, never as ❌ below
        lines.append(f"Kesin kurala takılan (kaput, tavan, direk, ağır hasar, şüpheli …) {hidden} ilan: panel → Elenenler")
    lines.extend(["", *await _alinmaz_lines(db, since=day_start, at=at)])
    return "\n".join(lines)


async def _gozcu_line(db: Database, settings: Settings, *, at: datetime) -> str:
    """'👁 Gözcü: …' (plain text); a broken state document must not kill the report."""
    try:
        return (await queries.gozcu_status(db, settings, at=at)).one_line(at=at)
    except Exception:
        log.warning("digest: Gözcü state unreadable", exc_info=True)
        return "👁 Gözcü: durum okunamadı"


async def _alinmaz_lines(db: Database, *, since: datetime, at: datetime) -> list[str]:
    """Section 6: today's ❌ ALINMAZ (latest verdict ALINMAZ, evaluated today, not corporate stock:
    the panel's 'Yeni' view), newest first; the count is exact, the list stops at ALINMAZ_MAX."""
    flt = queries.ListFilter(groups=(vv.GROUP_ALINMAZ,), view="yeni", evaluated_since=since)
    page = await queries.listing_page(db, flt, limit=ALINMAZ_MAX, at=at, with_counts=False)
    lines = [f"<b>6) Bugün ❌ ALINMAZ: {page.total} ilan</b>"]
    for row in page.rows:
        if row.evaluation is None:
            continue
        try:
            lines.append(f"• {alinmaz_line(row.listing, row.evaluation)}")
        except Exception:  # one broken row must not kill the report
            log.warning("digest: ALINMAZ line failed for listing %s", row.listing.id, exc_info=True)
            lines.append(f"• {escape_html(row.listing.car_label)}")
    if page.total > len(page.rows):
        lines.append(f"… ve {page.total - len(page.rows)} ilan daha (panel: ❌ ALINMAZ)")
    if not page.total:
        lines.append("Bugün ALINMAZ olan yeni ilan yok.")
    return lines


async def hourly_bundle(db: Database, settings: Settings, *, at: datetime, force: bool = False) -> str | None:
    """Bundle of non-loud ARA verdicts since the last bundle (None if empty).

    During quiet hours nothing is bundled (the 07:45 digest picks the items up) unless ``force``.
    Bundled outbox items are marked sent.
    """
    at = to_tr(at)
    if not force and settings.notifications.quiet_hours.contains(at.time()):
        return None
    items = await pending_bundle_items(db, at=at)
    if not items:
        return None
    lines = [f"📞 <b>Saatlik ARA paketi</b> — {len(items)} ilan"]
    for item in items[:BUNDLE_MAX]:
        lines.append(f"• {escape_html(str(item.payload.get('headline') or 'ilan'))}")
    if len(items) > BUNDLE_MAX:
        lines.append(f"… ve {len(items) - BUNDLE_MAX} ilan daha")
    lines.append("Tüm liste: /ara")
    for item in items:
        await repo.outbox_mark_sent(db, item.id, [])
    await repo.set_state(db, STATE_LAST_BUNDLE, to_db(at))
    return "\n".join(lines)
