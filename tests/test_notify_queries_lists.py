"""Panel list queries (notify.queries): 'Yeni' vs 'Mevcut stok', the last N days, the origin
(corporate source / user / extension / mail), the category, the sort orders, paging, the counts,
car photos and the price/km comparison points."""

from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta
from typing import Any

from kelepir.core.enums import Category, ListingSource, PriceStatus, SellerType, Stage, Visibility
from kelepir.core.models import Evaluation, FilterResult, Listing, PriceInfo, Reason, Scores
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import queries
from kelepir.notify.queries import ListFilter

_ids = itertools.count(5000)


async def seed(
    db: Database,
    *,
    source: ListingSource = ListingSource.RENEW,
    category: Category | None = Category.ARA,
    price: int | None = 1_100_000,
    km: int | None = 90_000,
    year: int = 2020,
    model: str = "Clio",
    family: str | None = "clio5_10tce_xtronic",
    baseline: bool = False,
    extra: dict[str, Any] | None = None,
    listing_date: date | None = None,
    seen_at: datetime | None = None,
    channel: str = "corporate",
    r: float | None = -0.12,
    evaluated_at: datetime | None = None,
    filtered: bool = False,
) -> int:
    marketplace = source in (ListingSource.SAHIBINDEN, ListingSource.ARABAM)
    listing = Listing(
        source=source,
        source_listing_id=str(next(_ids)),
        url=f"https://example.invalid/ilan/{next(_ids)}",
        visibility=Visibility.ALERT_ONLY if marketplace else Visibility.FULL_INVENTORY,
        make="Renault",
        model=model,
        engine_text="1.0 TCe X-Tronic",
        model_year=year,
        km=km,
        city="Konya",
        seller_type=SellerType.CORPORATE_FIXED,
        family_key=family,
        listing_date=listing_date,
        extra={"baseline": baseline, **(extra or {})},
    )
    lid = await repo.upsert_listing(db, listing, seen_at=seen_at)
    if price is not None or km is not None:
        info = PriceInfo(raw=f"{price} TL", status=PriceStatus.NAKIT, amount=price, cash=price) if price else None
        await repo.add_observation(db, lid, price=info, km=km, channel=channel, observed_at=seen_at)
    if filtered:
        ev = Evaluation(listing_id=lid, filter_result=FilterResult.fail(
            "F1", [Reason(code="f1", message="model listede yok")]), created_at=evaluated_at or now())
    else:
        ev = Evaluation(listing_id=lid, stage=Stage.QUICK, category=category, scores=Scores(r=r, distance_km=0.0),
                        created_at=evaluated_at or now())
    await repo.save_evaluation(db, lid, ev)
    return lid


async def ids(db: Database, flt: ListFilter, **kwargs: Any) -> list[int]:
    return [r.listing_id for r in (await queries.listing_page(db, flt, **kwargs)).rows]


async def test_new_and_stock_views(db: Database) -> None:
    stock = await seed(db, baseline=True)
    sold = await seed(db, baseline=True, extra={"sold": True})
    gone = await seed(db, baseline=True, extra={"removed_at": "2026-11-29T10:00:00.000000+03:00"})
    new = await seed(db, baseline=False)
    mail = await seed(db, source=ListingSource.SAHIBINDEN, channel="imap")
    assert set(await ids(db, ListFilter(view="stok"))) == {stock}  # still for sale only
    assert set(await ids(db, ListFilter(view="yeni"))) == {new, mail}
    assert set(await ids(db, ListFilter())) == {stock, sold, gone, new, mail}
    parsed = ListFilter.parse(gorunum="stok", kaynak="renew", gun="15", sirala="fiyat", kategori="ARA")
    assert parsed == ListFilter(categories=(Category.ARA,), view="stok", origin="renew", days=15, sort="fiyat")
    assert ListFilter.parse(gorunum="x", kaynak="sahibinden", gun="abc", sirala="?", kategori="YOK") == ListFilter()


async def test_origin_filter_by_source_and_channel(db: Database) -> None:
    renew = await seed(db, source=ListingSource.RENEW)
    nissan = await seed(db, source=ListingSource.NISSAN_NIC)
    mail = await seed(db, source=ListingSource.SAHIBINDEN, channel="imap")
    panel = await seed(db, source=ListingSource.USER, channel="panel")
    telegram = await seed(db, source=ListingSource.ARABAM, channel="telegram")
    capture = await seed(db, source=ListingSource.SAHIBINDEN, channel="watch_folder")
    assert await ids(db, ListFilter(origin="renew")) == [renew]
    assert await ids(db, ListFilter(origin="nissan_nic")) == [nissan]
    assert await ids(db, ListFilter(origin="eposta")) == [mail]
    assert set(await ids(db, ListFilter(origin="kullanici"))) == {panel, telegram}
    assert await ids(db, ListFilter(origin="eklenti")) == [capture]
    assert set(queries.CORPORATE_ORIGINS) == {"renew", "toyota", "otokoc", "ford2el", "otoshops", "intercity",
                                              "nissan_nic"}


async def test_recent_days_use_the_listing_date_else_first_seen(db: Database) -> None:
    today = now().date()
    fresh_date = await seed(db, listing_date=today - timedelta(days=3), seen_at=now() - timedelta(days=60))
    old_date = await seed(db, listing_date=today - timedelta(days=40))
    fresh_seen = await seed(db, seen_at=now() - timedelta(days=2))
    old_seen = await seed(db, seen_at=now() - timedelta(days=30))
    found = set(await ids(db, ListFilter(days=15)))
    assert fresh_date in found and fresh_seen in found
    assert old_date not in found and old_seen not in found


async def test_sort_orders_and_paging(db: Database) -> None:
    t0 = now() - timedelta(hours=5)
    a = await seed(db, category=Category.ALINMAZ, price=1_000_000, km=50_000, r=0.05, evaluated_at=t0,
                   listing_date=date(2026, 11, 20))
    b = await seed(db, category=Category.ARA, price=1_200_000, km=None, r=-0.10, evaluated_at=t0 + timedelta(hours=1),
                   listing_date=date(2026, 11, 28))
    c = await seed(db, category=Category.ALINIR, price=1_150_000, km=120_000, r=-0.11,
                   evaluated_at=t0 + timedelta(hours=2), listing_date=date(2026, 11, 25))
    d = await seed(db, category=Category.ARA, price=None, km=80_000, r=-0.20, evaluated_at=t0 + timedelta(hours=3),
                   listing_date=date(2026, 11, 10))
    assert await ids(db, ListFilter(sort="son")) == [d, c, b, a]
    assert await ids(db, ListFilter(sort="karar")) == [c, d, b, a]  # ALINIR, then ARA cheapest-vs-market first
    assert await ids(db, ListFilter(sort="fiyat")) == [a, c, b, d]  # unknown price last
    assert await ids(db, ListFilter(sort="km")) == [a, d, c, b]  # unknown km last
    assert await ids(db, ListFilter(sort="tarih")) == [b, c, a, d]
    page = await queries.listing_page(db, ListFilter(sort="son"), limit=3, offset=3)
    assert [r.listing_id for r in page.rows] == [a] and page.total == 4


async def test_counts_ignore_the_category_but_follow_the_other_filters(db: Database) -> None:
    await seed(db, baseline=True, category=Category.ALINIR)
    await seed(db, baseline=True, category=Category.ARA)
    await seed(db, baseline=False, category=Category.ARA)
    await seed(db, baseline=True, filtered=True)  # F1 reject: never in the panel lists
    page = await queries.listing_page(db, ListFilter(view="stok", categories=(Category.ARA,)))
    assert page.total == 1 and page.counts == {Category.ALINIR: 1, Category.ARA: 1}
    everything = await queries.listing_page(db, ListFilter())
    assert everything.counts == {Category.ALINIR: 1, Category.ARA: 2} and everything.total == 3


async def test_stock_and_today_rows_for_the_bot(db: Database) -> None:
    best = await seed(db, baseline=True, category=Category.ALINIR, r=-0.15)
    second = await seed(db, baseline=True, category=Category.ARA, r=-0.30)
    await seed(db, baseline=True, category=Category.ALINMAZ)
    today_new = await seed(db, category=Category.ARA)
    await seed(db, category=Category.ARA, evaluated_at=now() - timedelta(days=2))
    assert [r.listing_id for r in await queries.stock_rows(db)] == [best, second]
    assert [r.listing_id for r in await queries.today_rows(db)] == [today_new]  # stock never in /bugun


async def test_photo_attachments_and_market_points(db: Database) -> None:
    me = await seed(db, price=1_100_000, km=80_000, year=2020)
    near = await seed(db, price=1_050_000, km=95_000, year=2021)
    far_year = await seed(db, price=900_000, km=60_000, year=2017)
    other_family = await seed(db, family="corolla_e210_hybrid", model="Corolla")
    placeholder = await seed(db, price=999_999, km=70_000)
    stale = await seed(db, price=1_000_000, km=70_000, seen_at=now() - timedelta(days=200))
    await repo.add_attachment(db, me, kind="photo", path=f"analiz/{me}/a/foto-01.jpg", sha256="p1")
    await repo.add_attachment(db, me, kind="gorsel", path=f"analiz/{me}/a/ekran-01.jpg", sha256="g1")
    await repo.add_attachment(db, me, kind="photo", path=f"analiz/{me}/a/foto-02.jpg", sha256="p2")
    photos = await queries.photo_attachments(db, [me, near])
    assert [p["path"].rsplit("/", 1)[1] for p in photos[me]] == ["foto-01.jpg", "foto-02.jpg"] and near not in photos
    listing = await repo.get_listing(db, me)
    assert listing is not None
    points = await queries.market_points(db, listing, exclude_prices=[999_999])
    found = {p.listing_id for p in points}
    assert me in found and near in found
    assert not {far_year, other_family, placeholder, stale} & found
    mine = next(p for p in points if p.listing_id == me)
    assert (mine.price, mine.km, mine.model_year) == (1_100_000, 80_000, 2020) and "Clio" in mine.label
    no_year = listing.model_copy(update={"model_year": None})
    assert await queries.market_points(db, no_year) == []
