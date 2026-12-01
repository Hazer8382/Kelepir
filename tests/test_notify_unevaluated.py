"""'Değerlendirilemeyenler' store (decisions.md U21, ``kelepir.notify.unevaluated``): inputs the app
received but could not evaluate, with their link and pictures; newest first, one entry per link,
bounded in count, pictures and age; dismissed by the user or resolved once the link is evaluated."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import unevaluated as un

LINK = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-1310355999/detay"
OTHER = "https://www.arabam.com/ilan/sahibinden-satilik-renault-clio/temiz/38123456"


def _files(base: Path, *names: str) -> list[Path]:
    out = []
    for name in names:
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        out.append(path)
    return out


async def test_record_list_get_and_dismiss(db: Database, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    files = _files(data_dir / "analiz" / "_gelen_1", "ekran-01.png", "ekran-02.JPG", "sayfa.txt", "rapor.pdf")
    item_id = await un.record_unevaluated(
        db, channel="telegram", reason="  Görseller okunamadı:\n Claude kullanım sınırı. ", data_dir=data_dir,
        link=LINK, files=files, title="Toyota  Corolla\n1.8 Hybrid")
    [item] = await un.list_unevaluated(db)
    assert item.id == item_id and item.channel == "telegram" and item.channel_label == "Telegram"
    assert item.reason == "Görseller okunamadı: Claude kullanım sınırı."  # one line
    assert item.link == LINK and item.title == "Toyota Corolla 1.8 Hybrid"
    # pictures only, stored relative to the data folder (portable to the server)
    assert item.files == ["analiz/_gelen_1/ekran-01.png", "analiz/_gelen_1/ekran-02.JPG"]
    assert await un.get_unevaluated(db, item_id) == item
    assert await un.get_unevaluated(db, "yok") is None
    assert await un.dismiss_unevaluated(db, item_id) is True
    assert await un.dismiss_unevaluated(db, item_id) is False
    assert await un.list_unevaluated(db) == []


async def test_one_entry_per_link_newest_first(db: Database, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    at = now()
    first = await un.record_unevaluated(db, channel="panel", reason="ilk", data_dir=data_dir, link=LINK,
                                        at=at - timedelta(hours=2))
    await un.record_unevaluated(db, channel="panel", reason="başka", data_dir=data_dir, link=OTHER,
                                at=at - timedelta(hours=1))
    again = await un.record_unevaluated(db, channel="gozcu", reason="ikinci", data_dir=data_dir, link=LINK, at=at)
    items = await un.list_unevaluated(db)
    assert [i.reason for i in items] == ["ikinci", "başka"] and again == first
    assert items[0].channel_label == "Gözcü"
    # no usable link (not http): kept without it; an empty reason gets a default text
    plain = await un.record_unevaluated(db, channel="cli", reason="  ", data_dir=data_dir, link="javascript:alert(1)")
    item = await un.get_unevaluated(db, plain)
    assert item is not None and item.link is None and item.reason == "Değerlendirilemedi."


async def test_limits_pictures_count_and_age(db: Database, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    many = _files(data_dir / "raw" / "gelen" / "x", *(f"ekran-{i:02d}.png" for i in range(12)))
    item_id = await un.record_unevaluated(db, channel="panel", reason="r", data_dir=data_dir, files=many)
    item = await un.get_unevaluated(db, item_id)
    assert item is not None and len(item.files) == un.MAX_FILES
    at = now()
    for index in range(un.MAX_ITEMS + 3):
        await un.record_unevaluated(db, channel="panel", reason=f"r{index}", data_dir=data_dir,
                                    link=f"{OTHER}{index}", at=at + timedelta(seconds=index))
    items = await un.list_unevaluated(db, at=at)
    assert len(items) == un.MAX_ITEMS and items[0].reason == f"r{un.MAX_ITEMS + 2}"  # newest first
    # older than KEEP_DAYS days: no longer listed
    old = at - timedelta(days=un.KEEP_DAYS + 1)
    await repo.set_state(db, un.STATE_KEY, [])
    await un.record_unevaluated(db, channel="panel", reason="eski", data_dir=data_dir, link=LINK, at=old)
    assert await un.list_unevaluated(db) == []
    assert [i.reason for i in await un.list_unevaluated(db, at=old)] == ["eski"]


async def test_resolved_links_leave_the_list_and_broken_state_is_ignored(db: Database, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    await un.record_unevaluated(db, channel="panel", reason="a", data_dir=data_dir, link=LINK)
    await un.record_unevaluated(db, channel="panel", reason="b", data_dir=data_dir, link=OTHER)
    assert await un.resolve_links(db, []) == 0 and await un.resolve_links(db, ["ftp://x"]) == 0
    assert await un.resolve_links(db, [LINK, LINK]) == 1
    assert [i.link for i in await un.list_unevaluated(db)] == [OTHER]
    await repo.set_state(db, un.STATE_KEY, [{"id": 5}, "x", {"id": "a", "at": "bozuk"}, {"at": "2026-11-30"}])
    assert await un.list_unevaluated(db) == []
