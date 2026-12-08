"""Round 5: the AI looks at the captured photos. A Gözcü detail capture's page screenshots (extension
1.3.2: foto-91 page top with the price box, foto-92 the damage section) and up to 6 gallery photos are
ANALYZE material - screenshots first - and the ANALYZE prompt names each file's role and asks the
model to open them all. No claude call: the request is only built."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers_valuation import write_inline_xlsx
from PIL import Image

from kelepir.ai.tasks import build_analyze_request, file_role
from kelepir.app.main import build_context, close_context
from kelepir.app.photos import ATT_PHOTO, MAX_ANALYZE_PHOTOS, is_page_screenshot, page_shot_order
from kelepir.app.pipeline import Pipeline
from kelepir.core.context import AppContext
from kelepir.core.enums import Channel
from kelepir.core.models import FactSheet, RawInput
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.valuation import tsb

FIXTURE = Path(__file__).parent / "fixtures" / "ingest" / "gozcu_detail_price_box.txt"
LISTING_NO = "1310355152"
URL = f"https://www.sahibinden.com/ilan/vasita-otomobil-renault-megane-1-3-tce-touch-{LISTING_NO}/detay"


class ForbiddenHttp:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def mctx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    try:
        yield ctx
    finally:
        await close_context(ctx)


def _jpeg(color: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (1200, 900), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def test_file_roles() -> None:
    assert file_role("analiz/5/a/foto-91.jpg") == "sayfa görüntüsü: sayfanın üstü, fiyat kutusu"
    assert file_role("02_foto-92.jpg") == "sayfa görüntüsü: hasar bölümü"
    assert file_role("foto-03.jpg") == "araç fotoğrafı" and file_role("ekran-01.jpg") == "sayfa ekran görüntüsü"
    assert file_role("rapor_s1.png") is None
    assert is_page_screenshot("03_foto-91.jpg") and not is_page_screenshot("foto-07.jpg")
    shots = sorted(["foto-97.jpg", "foto-91.jpg", "foto-92.jpg"], key=page_shot_order)
    assert shots == ["foto-92.jpg", "foto-91.jpg", "foto-97.jpg"]  # damage section, page top, the rest
    # extension 1.6: the ekspertiz part (93) and the listing's report pictures (94-96) right after the damage section
    shots = sorted(["foto-91.jpg", "foto-95.png", "foto-93.jpg", "foto-94.jpg", "foto-92.jpg"], key=page_shot_order)
    assert shots == ["foto-92.jpg", "foto-93.jpg", "foto-94.jpg", "foto-95.png", "foto-91.jpg"]
    assert file_role("foto-93.jpg") == "sayfa görüntüsü: ekspertiz bölümü"
    assert file_role("04_foto-94.png") == file_role("foto-96.jpg") == "ilanın ekspertiz raporu resmi"


async def test_page_screenshots_and_gallery_photos_are_analyze_material(mctx: AppContext, tmp_path: Path) -> None:
    at = now().replace(microsecond=0) - timedelta(minutes=20)
    folder = tmp_path / "gelen" / f"{at:%Y%m%d-%H%M%S}_sahibinden_{LISTING_NO}"
    folder.mkdir(parents=True)
    text = FIXTURE.read_text(encoding="utf-8")
    (folder / "sayfa.txt").write_text(text, encoding="utf-8")
    colors = ("red", "blue", "green", "maroon", "navy", "olive", "teal")
    for index, color in enumerate(colors, start=1):
        (folder / f"foto-{index:02d}.jpg").write_bytes(_jpeg(color))
    (folder / "foto-91.jpg").write_bytes(_jpeg("white"))
    (folder / "foto-92.jpg").write_bytes(_jpeg("silver"))
    raw = RawInput(files=sorted(folder.iterdir()), text=text, links=[URL], channel=Channel.WATCH_FOLDER,
                   received_at=at + timedelta(seconds=30))
    assert isinstance(mctx.pipeline, Pipeline)
    result = await mctx.pipeline.process_input(raw)
    assert result.listing_ids, (result.messages, result.errors)
    lid = result.listing_ids[0]
    attachments = await repo.list_attachments(mctx.db, lid)
    images = [Path(a["path"]).name for a in attachments if a["kind"] == "gorsel"]
    names = [n.split("_", 1)[-1] for n in images]
    assert names[:2] == ["foto-92.jpg", "foto-91.jpg"], names  # the damage section, then the page top
    assert names[2:] == [f"foto-{i:02d}.jpg" for i in range(1, MAX_ANALYZE_PHOTOS + 1)], names
    # the gallery keeps the car photos only: a page screenshot is never the thumbnail
    gallery = [a for a in attachments if a["kind"] == ATT_PHOTO]
    assert len(gallery) == len(colors)
    main = await mctx.pipeline.main_photo(lid)
    assert main is not None and main.name == "01.jpg"
    stored = Image.open(main).convert("RGB").getpixel((10, 10))
    assert stored[0] > 200 and stored[1] < 60  # foto-01 (red), not a screenshot
    listing = await repo.get_listing(mctx.db, lid)
    assert listing is not None
    material = await mctx.pipeline._material(listing)
    request = build_analyze_request(cwd=material.cwd, settings=mctx.config.settings, listing=listing,
                                    facts=FactSheet(), files=material.files)
    assert [p.name.split("_", 1)[-1] for p in request.files][:3] == ["foto-92.jpg", "foto-91.jpg", "foto-01.jpg"]
    assert len(request.files) <= mctx.config.settings.claude.max_images_per_call
    assert "(sayfa görüntüsü: hasar bölümü)" in request.prompt and "(araç fotoğrafı)" in request.prompt
    assert "görüntülerin HEPSİNİ Read ile aç" in request.prompt
