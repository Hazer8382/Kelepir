"""Telegram bot logic without Telegram: sending (photo, split texts, buttons, parse-error
fallback, error mapping), commands, buttons, replies-as-notes and intake sessions."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers_ui import FakePipeline, FakeSessions, FakeTelegramBot, make_ctx, make_evaluation, seed_listing
from helpers_ui import telegram_secrets
from telegram.error import BadRequest, Conflict, Forbidden, TimedOut

from kelepir.config.settings import ResolvedPaths, Secrets, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import (
    CallStatus,
    Category,
    Confidence,
    FactSource,
    FilterStep,
    ListingSource,
    OutcomeKind,
    Part,
    PartStatus,
    Visibility,
)
from kelepir.core.models import Fact, Listing, OutboxItem, ProcessResult, Question
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest import gozcu as gozcu_state
from kelepir.notify import actions, queries
from kelepir.notify.outbox import DeliveryError
from kelepir.notify.telegram_bot import (
    COMMANDS,
    HELP_TEXT,
    TelegramBot,
    card_keyboard,
    detail_keyboard,
    help_text,
    main_keyboard,
    outcome_keyboard,
    skip_keyboard,
    source_keyboard,
    to_markup,
)


def _ctx(db: Database, settings: Settings, paths: ResolvedPaths, *, pipeline: object = None,
         secrets: Secrets | None = None, enabled: bool = True) -> AppContext:
    s = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"enabled": enabled})})
    return make_ctx(db, s, paths, pipeline=pipeline, secrets=secrets or telegram_secrets())


def _item(**payload: object) -> OutboxItem:
    base: dict[str, object] = {"texts": ["<b>Başlık</b>", "ikinci"], "buttons": True, "silent": False}
    base.update(payload)
    return OutboxItem(id=1, dedupe_key="k", kind="verdict", listing_id=9, chat_id="4242", payload=base,
                      created_at=now())


# --------------------------------------------------------------------------- configuration


def test_configured_requires_enabled_token_and_chat(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    assert TelegramBot(_ctx(db, settings, paths)).configured
    assert not TelegramBot(_ctx(db, settings, paths, enabled=False)).configured
    assert not TelegramBot(_ctx(db, settings, paths, secrets=Secrets())).configured


async def test_start_is_noop_when_not_configured(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths, enabled=False))
    await bot.start()
    assert bot.running is False
    await bot.stop()


def test_keyboards_and_commands() -> None:
    assert main_keyboard(5)[0] == [("⭐ Takibe al", "t:5"), ("💬 Not ekle", "n:5"), ("❌ Elendi", "x:5")]
    assert {d for row in main_keyboard(5) for _, d in row} == {"t:5", "n:5", "x:5", "g:5", "s:5", "r:5", "e:5"}
    assert [d for _, d in skip_keyboard(5)[0]] == ["g:5:pahali", "g:5:uzak"]
    assert outcome_keyboard(5)[1][0] == ("X'e iner", "s:5:fiyat_iner")
    switches = source_keyboard([("nissan_nic", "Nissan 2. El", True), ("renew", "Renew", False)])
    assert switches == [[("Nissan 2. El: açık ✅", "kaynak:nissan_nic:0")], [("Renew: kapalı ⏸", "kaynak:renew:1")]]
    for row in main_keyboard(123456789) + skip_keyboard(123456789) + outcome_keyboard(123456789) + switches:
        for _, data in row:
            assert len(data.encode()) <= 64  # Telegram callback_data limit
    markup = to_markup(main_keyboard(5))
    assert markup is not None and markup.inline_keyboard[0][0].callback_data == "t:5"
    names = [n for n, _ in COMMANDS]
    assert {"bugun", "aranacaklar", "stok", "ara", "takip", "karsilastir", "piyasa", "durum", "rapor", "yardim",
            "ekspertizler", "ayar", "kaynak", "sessiz", "duraklat", "devam", "aldim", "eklenti", "bitti"} <= set(names)
    assert names[:3] == ["bugun", "aranacaklar", "stok"]  # the daily commands first in Telegram's menu
    assert all(re.fullmatch(r"[a-z0-9_]{1,32}", n) for n in names)  # BotCommand name rules


def test_token_is_never_leaked(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    assert bot._sanitize("Token 123456:TEST-TOKEN-abcdef rejected") == "Token *** rejected"


# --------------------------------------------------------------------------- sending


async def test_send_texts_with_buttons_on_last_message(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)
    ids = await bot.send(_item(reply_to_message_id=77, silent=True))
    assert ids == [501, 502]
    first, second = fake.calls[0][1], fake.calls[1][1]
    assert first["parse_mode"] == "HTML" and first["disable_notification"] is True
    assert first["reply_parameters"].message_id == 77 and first["reply_markup"] is None
    assert second["reply_parameters"] is None and second["reply_markup"] is not None
    assert first["link_preview_options"].is_disabled is True


async def test_send_photo_then_texts(db: Database, settings: Settings, paths: ResolvedPaths, tmp_path: Path) -> None:
    photo = tmp_path / "foto.jpg"
    photo.write_bytes(b"\xff\xd8fakejpeg")
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)
    ids = await bot.send(_item(photo=str(photo), caption="<b>kısa</b>", texts=["metin"]))
    assert [c[0] for c in fake.calls] == ["send_photo", "send_message"]
    assert fake.calls[0][1]["caption"] == "<b>kısa</b>" and len(ids) == 2


async def test_parse_error_is_resent_as_plain_text(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    fake = FakeTelegramBot(fail_first=BadRequest("Can't parse entities: unsupported start tag"))
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)
    ids = await bot.send(_item(texts=["<b>1 &lt; 2</b>"], buttons=False))
    assert len(ids) == 1
    retry = fake.calls[1][1]
    assert "parse_mode" not in retry and retry["text"] == "1 < 2"


async def test_errors_map_to_delivery_errors(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = _ctx(db, settings, paths)
    with pytest.raises(DeliveryError) as transient:
        await TelegramBot(ctx, bot=FakeTelegramBot(fail_always=TimedOut())).send(_item())
    assert transient.value.permanent is False
    with pytest.raises(DeliveryError) as blocked:
        await TelegramBot(ctx, bot=FakeTelegramBot(fail_always=Forbidden("bot was blocked"))).send(_item())
    assert blocked.value.permanent is True
    with pytest.raises(DeliveryError) as no_bot:
        await TelegramBot(ctx).send(_item())
    assert no_bot.value.permanent is False


async def test_partial_delivery_returns_sent_ids(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    fake = FakeTelegramBot(fail_on_call=1)
    ids = await TelegramBot(_ctx(db, settings, paths), bot=fake).send(_item())
    assert ids == [501]  # the second part failed: never resend the first


async def test_send_test_message(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)
    assert await bot.send_test_message() is True
    assert fake.calls[0][1]["chat_id"] == 4242
    unconfigured = TelegramBot(_ctx(db, settings, paths, secrets=Secrets()), bot=fake)
    assert await unconfigured.send_test_message() is False
    assert "ayarlı değil" in (unconfigured.last_error or "")


# --------------------------------------------------------------------------- commands


async def test_ara_and_takip_commands(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    assert (await bot.handle_command("ara", []))[0].text == "Aranacak ilan yok."
    lid = await seed_listing(db, model="Corolla <Hybrid>", category=Category.ALINIR)
    await repo.set_call_status(db, lid, CallStatus.MESAJ_ATILDI)
    text = (await bot.handle_command("ara", []))[0].text
    assert "📞 <b>Aranacaklar</b>" in text and "Corolla &lt;Hybrid&gt;" in text and "[Mesaj atıldı]" in text
    assert f"#{lid}" in text
    assert "Takipte ilan yok" in (await bot.handle_command("takip", []))[0].text
    await repo.set_tracked(db, lid, True)
    assert "Corolla" in (await bot.handle_command("takip", []))[0].text


async def test_help_unknown_and_misc_commands(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    help_reply = (await bot.handle_command("yardim", []))[0]
    assert help_reply.reply_keyboard and "Analiz et" in help_reply.text
    assert "Bilinmeyen komut" in (await bot.handle_command("xyz", []))[0].text
    assert "Chrome eklentisi" in (await bot.handle_command("eklenti", []))[0].text
    assert "fiyat verisi" in (await bot.handle_command("piyasa", []))[0].text
    assert "Karşılaştırılacak ilan yok" in (await bot.handle_command("karsilastir", []))[0].text
    lid = await seed_listing(db)
    assert f"#{lid}" in (await bot.handle_command("karsilastir", [str(lid)]))[0].text
    assert "Kuyruk" in (await bot.handle_command("durum", []))[0].text
    assert "Akşam raporu" in (await bot.handle_command("rapor", []))[0].text


async def test_silent_pause_and_bought_commands(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    assert "sessiz" in (await bot.handle_command("sessiz", ["3"]))[0].text
    assert await actions.silent_until(db) is not None
    await bot.handle_command("sessiz", ["kapat"])
    assert await actions.silent_until(db) is None
    assert "Kullanım" in (await bot.handle_command("sessiz", ["abc"]))[0].text
    await bot.handle_command("duraklat", [])
    assert await actions.is_paused(db)
    await bot.handle_command("devam", [])
    assert not await actions.is_paused(db)
    lid = await seed_listing(db)
    await bot.handle_command("aldim", [str(lid)])
    assert await actions.is_paused(db)
    assert (await repo.list_user_outcomes(db, lid))[0]["outcome"] == OutcomeKind.ALDIM.value


async def test_ayar_and_kaynak_commands(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = _ctx(db, settings, paths)
    bot = TelegramBot(ctx)
    reply = (await bot.handle_command("ayar", []))[0]
    assert reply.keyboard is not None and reply.keyboard[0][0][1] == "ayar:az"
    await bot.handle_command("ayar", ["çok"])
    assert ctx.config.settings.notifications.loud_budget_preset == "cok"
    assert "Kaynaklar" in (await bot.handle_command("kaynak", []))[0].text
    assert "kapalı" in (await bot.handle_command("kaynak", ["kapat", "otokoc"]))[0].text
    assert ctx.config.settings.sources.otokoc.enabled is False
    assert "bilinmeyen kaynak" in (await bot.handle_command("kaynak", ["ac", "sahibinden"]))[0].text


# --------------------------------------------------------------------------- buttons


async def test_buttons_track_skip_outcome(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    lid = await seed_listing(db, category=Category.ARA)
    assert (await bot.handle_callback(f"t:{lid}")).toast == "⭐ Takibe alındı"
    assert await repo.is_tracked(db, lid)
    assert (await bot.handle_callback(f"g:{lid}")).keyboard == skip_keyboard(lid)
    outcome = await bot.handle_callback(f"g:{lid}:uzak")
    assert outcome.toast == "🙈 Geçildi: uzak" and outcome.keyboard == main_keyboard(lid)
    assert (await bot.handle_callback(f"s:{lid}")).keyboard == outcome_keyboard(lid)
    assert "satılmış" in ((await bot.handle_callback(f"s:{lid}:satilmis")).toast or "")
    assert (await bot.handle_callback(f"m:{lid}")).keyboard == main_keyboard(lid)
    assert (await bot.handle_callback("t:999999")).toast == "İlan bulunamadı"
    assert (await bot.handle_callback("garbage")).toast == "Geçersiz buton"
    kinds = [o["outcome"] for o in await repo.list_user_outcomes(db, lid)]
    assert kinds == ["gec", "satilmis"]


async def test_price_drop_button_waits_for_amount(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    lid = await seed_listing(db, category=Category.ARA)
    outcome = await bot.handle_callback(f"s:{lid}:fiyat_iner")
    assert "kaça iner" in outcome.replies[0].text.lower()
    reply = await bot.handle_text("1.080.000")
    assert "1.080.000 TL" in reply[0].text
    stored = await repo.list_user_outcomes(db, lid)
    assert stored[-1]["outcome"] == "fiyat_iner" and stored[-1]["note"] == "1.080.000 TL"


async def test_deep_button_uses_pipeline(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    pipeline = FakePipeline()
    bot = TelegramBot(_ctx(db, settings, paths, pipeline=pipeline))
    lid = await seed_listing(db)
    assert "kuyruğa" in ((await bot.handle_callback(f"r:{lid}")).toast or "")
    assert pipeline.deep_requests[0][0] == lid
    assert (await TelegramBot(_ctx(db, settings, paths)).handle_callback(f"r:{lid}")).toast == "İşlem hattı hazır değil"


async def test_ekspertiz_button_sends_descriptive_file(db: Database, settings: Settings, paths: ResolvedPaths,
                                                       tmp_path: Path) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    lid = await seed_listing(db, sid="1188776655", km=148_000)
    assert (await bot.handle_callback(f"e:{lid}")).toast == "Bu ilan için ekspertiz dosyası yok"
    outside = tmp_path / "rapor.pdf"  # outside the data folder: never sent
    outside.write_bytes(b"%PDF-1.4 fake")
    await repo.add_attachment(db, lid, kind="ekspertiz", path=str(outside), sha256="out")
    assert (await bot.handle_callback(f"e:{lid}")).toast == "Bu ilan için ekspertiz dosyası yok"
    pdf = paths.analiz_dir / str(lid) / "x" / "rapor.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 fake")
    await repo.add_attachment(db, lid, kind="ekspertiz", path=f"analiz/{lid}/x/rapor.pdf", sha256="abc")  # relative
    outcome = await bot.handle_callback(f"e:{lid}")
    doc = outcome.replies[0]
    assert doc.document is not None and doc.document.samefile(pdf)
    assert doc.filename is not None and doc.filename.endswith("_Corolla-1.8-Hybrid-2020_148bin_Konya_1188776655.pdf")


# --------------------------------------------------------------------------- notes and intake


async def test_reply_to_notification_becomes_note_with_delta(db: Database, settings: Settings,
                                                             paths: ResolvedPaths) -> None:
    lid = await seed_listing(db, category=Category.ARA,
                             questions=[Question(code="hood", text="Kaput boyalı mı?", priority=10)])
    item_id, _ = await repo.outbox_add(db, dedupe_key="v", kind="verdict", payload={}, chat_id="4242", listing_id=lid)
    await repo.outbox_mark_sent(db, item_id, [321])
    new = make_evaluation(listing_id=lid, category=Category.ALINIR,
                          facts=[Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.SELLER_PHONE)])
    pipeline = FakePipeline(note_result=new)
    bot = TelegramBot(_ctx(db, settings, paths, pipeline=pipeline), sessions=FakeSessions())
    replies = await bot.handle_text("kaput orijinal", reply_to_message_id=321)
    assert pipeline.notes == [(lid, "kaput orijinal")]
    assert replies[0].text.startswith("📝 ARA → ✅ ALINIR: motor kaputu orijinal (satıcı, telefon)")


async def test_marketplace_link_goes_to_the_gozcu_without_checklist_or_session(
        db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    """U29: a sahibinden/arabam link is a Gözcü request; one short reply line, nothing else."""
    sessions = FakeSessions()
    seen: list[str] = []

    async def link_reply(url: str) -> str | None:
        seen.append(url)
        return "Kontrol listesi: bilgi tablosu, boya şeması…"

    bot = TelegramBot(_ctx(db, settings, paths), sessions=sessions, link_reply=link_reply)
    url = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-1188776655/detay"
    replies = await bot.handle_text(f"bu nasıl {url}", message_id=77)
    assert seen == [] and sessions.added == []
    assert [(r.text, r.reply_to, r.keyboard) for r in replies] == [
        ("👁 Gözcü'ye gönderildi, inceleyince buraya yazacağım.", 77, None)]


async def test_album_acknowledged_once_and_analysed_on_button(db: Database, settings: Settings, paths: ResolvedPaths,
                                                              tmp_path: Path) -> None:
    sessions = FakeSessions()
    pipeline = FakePipeline(result=ProcessResult(listing_ids=[1], messages=["Hızlı karar hazırlanıyor"]))
    bot = TelegramBot(_ctx(db, settings, paths, pipeline=pipeline), sessions=sessions)
    files = [tmp_path / f"{i}.jpg" for i in range(3)]
    replies = [await bot.handle_file(f, media_group_id="album1") for f in files]
    assert [len(r) for r in replies] == [1, 0, 0]
    await bot.handle_file(tmp_path / "e.pdf", caption="ekspertiz raporu")
    outcome = await bot.handle_callback("analiz")
    assert outcome.toast == "🔍 Analiz ediliyor…"
    assert [r.text for r in outcome.replies] == ["Hızlı karar hazırlanıyor"]
    raw = pipeline.inputs[0]
    assert len(raw.files) == 4 and raw.text == "ekspertiz raporu"
    assert (await bot.handle_callback("analiz")).toast == "Açık gönderim yok"


async def test_bitti_without_pipeline_or_session(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    sessions = FakeSessions()
    bot = TelegramBot(_ctx(db, settings, paths), sessions=sessions)
    assert "Açık gönderim yok" in (await bot.handle_command("bitti", []))[0].text
    await bot.handle_text("Corolla 2020 1.2M temiz")
    replies = await bot.handle_command("bitti", [])
    assert "İşlem hattı henüz hazır değil" in replies[0].text


async def test_keyboard_words_map_to_commands(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths), sessions=FakeSessions())
    assert (await bot.handle_text("Aranacaklar"))[0].text == "Aranacak ilan yok."
    assert "Kuyruk" in (await bot.handle_text("durum"))[0].text


async def test_default_collaborators_from_ingest(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    """The bot works with ingest's real link parser and session manager (both offline)."""
    pipeline = FakePipeline(result=ProcessResult(messages=["tamam"]))
    bot = TelegramBot(_ctx(db, settings, paths, pipeline=pipeline))
    url = "https://www.renewturkiye.com/ilan/toyota-corolla-1-8-hybrid-1188776"  # corporate: checklist + session
    try:
        replies = await bot.handle_text(url)
    except NotImplementedError:  # pragma: no cover - ingest not implemented yet
        pytest.skip("ingest links/intake not implemented yet")
    assert replies and replies[-1].keyboard == [[("🔍 Analiz et", "analiz")]]  # a non-Gözcü link opens a session
    pasted = "Toyota Corolla 1.8 Hybrid Dream 2020\n148.000 km\nKonya\nBoyasız, tramer yok, kaput orijinal\n" * 3
    await bot.handle_text(pasted)
    outcome = await bot.handle_callback("analiz")
    assert [r.text for r in outcome.replies] == ["tamam"]
    raw = pipeline.inputs[0]
    assert raw.links == [url] and "Corolla" in ((raw.text or "") + (raw.note or ""))


# --------------------------------------------------------------------------- usage scenarios (round 2c)


async def _make_stock(db: Database, lid: int) -> None:
    listing = await repo.get_listing(db, lid)
    assert listing is not None
    await repo.upsert_listing(db, listing.model_copy(update={"extra": {**listing.extra, "baseline": True}}))


async def test_bugun_lists_todays_new_candidates_only(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    from datetime import timedelta

    bot = TelegramBot(_ctx(db, settings, paths))
    assert "Bugün yeni" in (await bot.handle_command("bugun", []))[0].text
    today = await seed_listing(db, model="Corolla", category=Category.ARA)
    best = await seed_listing(db, model="Auris", category=Category.ALINIR, r=-0.12)
    await seed_listing(db, model="Eski", category=Category.ARA, created_at=now() - timedelta(days=2))
    await seed_listing(db, model="Pahali", category=Category.ALINMAZ)
    stock = await seed_listing(db, model="Stok", category=Category.ALINIR)
    await _make_stock(db, stock)
    gone = await seed_listing(db, model="Vazgecilen", category=Category.ARA)
    await repo.set_call_status(db, gone, CallStatus.ELENDI)
    text = (await bot.handle_command("bugun", []))[0].text
    assert text.startswith("📅 <b>Bugün</b> — 2 aday")
    assert text.index(f"#{best}") < text.index(f"#{today}")  # ✅ ALINIR before 📞 ARA
    for absent in ("Eski", "Pahali", "Stok", "Vazgecilen"):
        assert absent not in text, absent
    assert (await bot.handle_text("Bugün"))[0].text == text  # the reply keyboard word works too


async def test_aranacaklar_and_stok_commands(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    assert "stokta şu an" in (await bot.handle_command("stok", []))[0].text
    stock = await seed_listing(db, model="Clio", category=Category.ALINIR)
    await _make_stock(db, stock)
    new = await seed_listing(db, model="Egea", category=Category.ARA)
    calls = (await bot.handle_command("aranacaklar", []))[0].text
    assert calls == (await bot.handle_command("ara", []))[0].text and "📞 <b>Aranacaklar</b>" in calls
    stok = (await bot.handle_command("stok", []))[0].text
    assert "Kurumsal stoktaki en iyi adaylar" in stok and f"#{stock}" in stok and f"#{new}" not in stok
    assert (await bot.handle_text("Stok"))[0].text == stok


async def test_note_button_turns_the_next_message_into_a_note(db: Database, settings: Settings,
                                                              paths: ResolvedPaths) -> None:
    lid = await seed_listing(db, category=Category.ARA)
    new = make_evaluation(listing_id=lid, category=Category.ALINIR,
                          facts=[Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.USER)])
    pipeline = FakePipeline(note_result=new)
    sessions = FakeSessions()
    bot = TelegramBot(_ctx(db, settings, paths, pipeline=pipeline), sessions=sessions)
    outcome = await bot.handle_callback(f"n:{lid}")
    assert outcome.toast == "Notunu yaz" and "notunu yaz" in outcome.replies[0].text
    replies = await bot.handle_text("kaput orijinal")
    assert pipeline.notes == [(lid, "kaput orijinal")] and replies[0].text.startswith("📝 ARA → ✅ ALINIR")
    assert sessions.added == []  # the note never opens an intake session
    await bot.handle_text("bir sonraki mesaj")  # only one message is the note
    assert len(pipeline.notes) == 1 and sessions.added
    await bot.handle_callback(f"n:{lid}")
    await bot.handle_command("durum", [])  # a command cancels the pending note
    await bot.handle_text("iptal edilmiş not")
    assert len(pipeline.notes) == 1
    await bot.handle_callback(f"n:{lid}")
    from datetime import timedelta

    await bot.handle_text("çok geç gelen not", at=now() + timedelta(minutes=11))  # waited too long
    assert len(pipeline.notes) == 1


async def test_eliminated_button_takes_the_listing_off_the_lists(db: Database, settings: Settings,
                                                                 paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    lid = await seed_listing(db, category=Category.ARA)
    assert f"#{lid}" in (await bot.handle_command("bugun", []))[0].text
    outcome = await bot.handle_callback(f"x:{lid}")
    assert outcome.toast is not None and "Elendi" in outcome.toast
    assert (await repo.list_call_list(db))[0]["status"] == CallStatus.ELENDI.value
    assert f"#{lid}" not in (await bot.handle_command("bugun", []))[0].text
    assert "Aranacak ilan yok" in (await bot.handle_command("aranacaklar", []))[0].text
    assert (await bot.handle_callback("x:999999")).toast == "İlan bulunamadı"


async def test_kaynak_buttons_switch_sources(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = _ctx(db, settings, paths)
    bot = TelegramBot(ctx)
    reply = (await bot.handle_command("kaynak", []))[0]
    datas = [row[0][1] for row in reply.keyboard or []]
    # U27: no corporate crawler runs (only sahibinden + arabam via the browser); every crawler keeps a
    # switch (off -> the button switches it on)
    assert "kaynak:renew:1" in datas and "kaynak:otoshops:1" in datas
    assert "kaynak:nissan_nic:1" in datas and "kaynak:intercity:1" in datas and "Nissan 2. El (nissan_nic)" in reply.text
    assert not any("plan2" in d for d in datas)
    outcome = await bot.handle_callback("kaynak:otokoc:1")
    assert outcome.toast == "Otokoç: açıldı" and ctx.config.settings.sources.otokoc.enabled is True
    assert ("Otokoç: açık ✅", "kaynak:otokoc:0") in [row[0] for row in outcome.keyboard or []]
    assert (await bot.handle_callback("kaynak:otokoc:0")).toast == "Otokoç: kapatıldı"
    assert ctx.config.settings.sources.otokoc.enabled is False
    assert "bilinmeyen kaynak" in ((await bot.handle_callback("kaynak:sahibinden:1")).toast or "")
    assert (await bot.handle_callback("kaynak:renew:x")).toast == "Geçersiz buton"


async def test_restart_applies_new_settings(db: Database, settings: Settings, paths: ResolvedPaths,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(db, settings, paths, enabled=False)
    bot = TelegramBot(ctx)
    starts: list[int] = []

    async def fake_start_once() -> None:
        starts.append(1)
        bot.running = True

    monkeypatch.setattr(bot, "_start_once", fake_start_once)
    await bot.restart()
    assert bot.running is False and starts == []  # still switched off: nothing starts
    await actions.apply_setting(ctx, "telegram.enabled", True)
    await bot.restart()
    assert bot.running is True and starts == [1]
    await actions.apply_setting(ctx, "telegram.enabled", False)
    await bot.restart()
    assert bot.running is False and starts == [1]


async def test_user_facing_errors_are_turkish(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    from telegram.error import NetworkError

    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake, sessions=FakeSessions())
    bot._on_polling_error(NetworkError("httpx.ConnectError: [Errno 11001] getaddrinfo failed"))
    assert bot.last_error is not None and "bağlanılamadı" in bot.last_error
    assert "NetworkError" not in bot.last_error and "Errno" not in bot.last_error
    await bot._on_error(None, SimpleNamespace(error=RuntimeError("iç ayrıntı C:\\gizli")))
    assert bot.last_error is not None and "gizli" not in bot.last_error and "RuntimeError" not in bot.last_error

    async def get_file(file_id: str) -> None:
        raise NetworkError("httpx.ReadTimeout: 123456:TEST-TOKEN-abcdef")

    document = SimpleNamespace(file_id="f1", file_name="rapor.pdf", file_size=100)
    await bot._on_file(_update(4242, document=document), SimpleNamespace(bot=SimpleNamespace(get_file=get_file)))
    text = fake.calls[-1][1]["text"]
    assert text.startswith("⚠️ Dosya indirilemedi: Telegram'a bağlanılamadı") and "httpx" not in text
    assert "TEST-TOKEN" not in text
    with pytest.raises(DeliveryError) as err:
        await TelegramBot(_ctx(db, settings, paths), bot=FakeTelegramBot(
            fail_always=BadRequest("Chat not found"))).send(_item())
    assert str(err.value).startswith("chat_id bulunamadı") and err.value.permanent


# --------------------------------------------------------------------------- PTB wiring (no network)


def test_application_is_built_without_network(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    import certifi

    bot = TelegramBot(_ctx(db, settings, paths))
    app = bot._build_application()
    bot._register_handlers(app)
    assert len(app.handlers[0]) == 5
    http = settings.http.model_copy(update={"proxy": "http://proxy.local:8080", "ca_bundle": certifi.where()})
    with_ca = settings.model_copy(update={"http": http, "telegram": settings.telegram.model_copy(update={"enabled": True})})
    assert TelegramBot(make_ctx(db, with_ca, paths, secrets=telegram_secrets()))._build_application() is not None
    proxy_only = with_ca.model_copy(update={"http": http.model_copy(update={"ca_bundle": None})})
    assert TelegramBot(make_ctx(db, proxy_only, paths, secrets=telegram_secrets()))._build_application() is not None


async def test_start_retries_in_background_after_network_error(db: Database, settings: Settings,
                                                               paths: ResolvedPaths,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from telegram.error import InvalidToken, NetworkError

    from kelepir.notify import telegram_bot as tb

    monkeypatch.setattr(tb, "RETRY_START_S", 0.01)
    bot = TelegramBot(_ctx(db, settings, paths))
    attempts: list[int] = []

    async def flaky() -> None:
        attempts.append(1)
        if len(attempts) < 3:
            raise NetworkError("offline")
        bot.running = True

    monkeypatch.setattr(bot, "_start_once", flaky)
    await bot.start()
    assert bot.running is False and "bağlanılamadı" in (bot.last_error or "")
    for _ in range(200):
        if bot.running:
            break
        await asyncio.sleep(0.01)
    assert bot.running and len(attempts) == 3
    await bot.stop()

    bad = TelegramBot(_ctx(db, settings, paths))

    async def invalid() -> None:
        raise InvalidToken("rejected")

    monkeypatch.setattr(bad, "_start_once", invalid)
    await bad.start()
    assert "geçersiz" in (bad.last_error or "") and bad._retry_task is None


def _update(chat_id: int, **message: object) -> SimpleNamespace:
    defaults: dict[str, object] = {"message_id": 10, "reply_to_message": None, "text": None, "caption": None,
                                   "document": None, "photo": [], "media_group_id": None}
    defaults.update(message)
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id), effective_message=SimpleNamespace(**defaults),
                           callback_query=None)


async def test_adapters_reply_only_to_the_configured_chat(db: Database, settings: Settings,
                                                          paths: ResolvedPaths) -> None:
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake, sessions=FakeSessions())
    await bot._on_command(_update(1, text="/ara"), SimpleNamespace(args=[]))
    assert fake.calls == []  # foreign chat ignored
    await bot._on_command(_update(4242, text="/ara@KelepirRadarBot"), SimpleNamespace(args=[]))
    assert fake.calls[-1][1]["text"] == "Aranacak ilan yok."
    await bot._on_text(_update(4242, text="Durum"), SimpleNamespace(args=[]))
    assert "Kuyruk" in fake.calls[-1][1]["text"]


async def test_callback_adapter_answers_and_edits_keyboard(db: Database, settings: Settings,
                                                           paths: ResolvedPaths) -> None:
    lid = await seed_listing(db)
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)
    answered: list[object] = []
    edited: list[object] = []

    async def answer(text: object = None) -> None:
        answered.append(text)

    async def edit(reply_markup: object = None) -> None:
        edited.append(reply_markup)

    query = SimpleNamespace(data=f"g:{lid}", answer=answer, edit_message_reply_markup=edit,
                            message=SimpleNamespace(message_id=9))
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=4242), callback_query=query)
    await bot._on_callback(update, SimpleNamespace())
    assert answered == [None] and edited[0].inline_keyboard[0][0].callback_data == f"g:{lid}:pahali"
    foreign = SimpleNamespace(effective_chat=SimpleNamespace(id=1), callback_query=query)
    await bot._on_callback(foreign, SimpleNamespace())
    assert len(edited) == 1 and len(answered) == 2


async def test_file_adapter_downloads_into_raw_dir(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    sessions = FakeSessions()
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake, sessions=sessions)

    class TgFile:
        async def download_to_drive(self, custom_path: Path) -> Path:
            Path(custom_path).write_bytes(b"%PDF")
            return Path(custom_path)

    async def get_file(file_id: str) -> TgFile:
        assert file_id == "f1"
        return TgFile()

    document = SimpleNamespace(file_id="f1", file_name="../Ekspertiz Raporu.pdf", file_size=1000)
    await bot._on_file(_update(4242, document=document), SimpleNamespace(bot=SimpleNamespace(get_file=get_file)))
    saved = sessions.added[0][1]
    assert isinstance(saved, Path) and saved.is_file() and saved.name.endswith("_10_Ekspertiz-Raporu.pdf")
    assert saved.is_relative_to(paths.raw_dir / "telegram")
    assert fake.calls[-1][1]["reply_markup"].inline_keyboard[0][0].callback_data == "analiz"
    big = SimpleNamespace(file_id="f2", file_name="x.pdf", file_size=30 * 1024 * 1024)
    await bot._on_file(_update(4242, document=big), SimpleNamespace(bot=SimpleNamespace(get_file=get_file)))
    assert "20 MB" in fake.calls[-1][1]["text"]


# --------------------------------------------------------------------------- simple card (U13)

CARD = ("✅ <b>ALINIR</b>\n<b>Toyota Corolla 1.8 Hybrid</b>\n2020 · 120.000 km\n💰 <b>1.199.000 TL</b>\n"
        "🎨 Boya: yok\n🔧 Değişen: yok\n🧾 Tramer: yok")
LISTING_URL = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1234567890/detay"


def _card_item(**payload: object) -> OutboxItem:
    base: dict[str, object] = {"card": CARD, "caption": CARD, "texts": [CARD], "buttons": True, "silent": False,
                               "photo": None, "photo_refs": [], "category": "ALINIR", "stage": "quick"}
    base.update(payload)
    return OutboxItem(id=3, dedupe_key="c", kind="verdict", listing_id=9, chat_id="4242", payload=base,
                      created_at=now())


def test_detail_keyboard_and_help_text() -> None:
    assert detail_keyboard(5) == [[("📋 Detay", "d:5")]]
    assert len("d:123456789".encode()) <= 64
    assert "📋 Detay" in HELP_TEXT and "❌ ALINMAZ kart olarak gelmez" in HELP_TEXT and "Analiz et" in HELP_TEXT
    assert "🔗 İlana git" in HELP_TEXT and "Sade mod" in HELP_TEXT and "P1/P2" in HELP_TEXT  # U14 default


def test_card_keyboard_is_one_row_with_the_link_and_detail_buttons() -> None:
    follow = [("⭐ Takibe al", "tk:5")]
    assert card_keyboard(5, LISTING_URL) == [[("🔗 İlana git", LISTING_URL), ("📋 Detay", "d:5")], follow]
    assert card_keyboard(5) == card_keyboard(5, "javascript:alert(1)") == [[("📋 Detay", "d:5")], follow]
    assert card_keyboard(5, tracked=True)[1] == [("✅ Takipte", "tk:5")]
    markup = to_markup(card_keyboard(5, LISTING_URL))
    assert markup is not None and len(markup.inline_keyboard) == 2
    link, detail = markup.inline_keyboard[0]
    assert (link.text, link.url, link.callback_data) == ("🔗 İlana git", LISTING_URL, None)
    assert (detail.text, detail.callback_data, detail.url) == ("📋 Detay", "d:5", None)


def test_help_text_follows_the_mode(settings: Settings) -> None:
    minimal = help_text(settings.telegram)
    assert settings.telegram.minimal and "Sade mod" in minimal and "en az %3 altında" in minimal
    assert "⭐ FIRSAT" in minimal and "🤝 açılış teklifi" in minimal and "⏳ İnceleniyor" in minimal
    assert "fiyat güveni" not in minimal and "bütçeye girme" not in minimal  # off in the repo settings
    strict = settings.telegram.model_copy(update={"firsat": settings.telegram.firsat.model_copy(update={
        "min_confidence": Confidence.MEDIUM, "min_budget_p": 0.5})})
    assert "fiyat güveni en az orta" in help_text(strict) and "bütçeye girme olasılığı en az %50" in help_text(strict)
    legacy = help_text(settings.telegram.model_copy(update={"minimal": False}))
    assert "Sade mod" not in legacy and "21:30 özetinde listelenir" in legacy


async def test_card_is_one_photo_with_the_detail_button(db: Database, settings: Settings,
                                                        paths: ResolvedPaths) -> None:
    photo = paths.data_dir / "foto" / "9" / "01.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"\xff\xd8fakejpeg")
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)
    ids = await bot.send(_card_item(photo_refs=["foto/9/yok.jpg", "foto/9/01.jpg"], silent=True, url=LISTING_URL))
    assert ids == [501] and [c[0] for c in fake.calls] == ["send_photo"]  # the card is the caption: one message
    call = fake.calls[0][1]
    assert call["caption"] == CARD and call["parse_mode"] == "HTML" and call["disable_notification"] is True
    assert len(call["reply_markup"].inline_keyboard) == 2  # [🔗 İlana git] [📋 Detay] / [⭐ Takibe al]
    assert call["reply_markup"].inline_keyboard[1][0].callback_data == "tk:9"
    link, button = call["reply_markup"].inline_keyboard[0]
    assert (link.text, link.url) == ("🔗 İlana git", LISTING_URL)
    assert (button.text, button.callback_data) == ("📋 Detay", "d:9")


async def test_card_without_photo_is_one_message(db: Database, settings: Settings, paths: ResolvedPaths,
                                                 tmp_path: Path) -> None:
    outside = tmp_path / "baska.jpg"  # not inside the data folder: never sent
    outside.write_bytes(b"\xff\xd8fakejpeg")
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)
    ids = await bot.send(_card_item(photo_refs=[str(outside), "../baska.jpg"], reply_to_message_id=77))
    assert ids == [501] and [c[0] for c in fake.calls] == ["send_message"]
    call = fake.calls[0][1]
    assert call["text"] == CARD and call["link_preview_options"].is_disabled is True
    assert call["reply_parameters"].message_id == 77
    assert call["reply_markup"].inline_keyboard[0][0].callback_data == "d:9"
    no_buttons = await TelegramBot(_ctx(db, settings, paths), bot=fake).send(_card_item(buttons=False))
    assert len(no_buttons) == 1 and fake.calls[-1][1]["reply_markup"] is None


async def test_a_refused_link_button_never_costs_the_card(db: Database, settings: Settings,
                                                         paths: ResolvedPaths) -> None:
    fake = FakeTelegramBot(fail_first=BadRequest("Wrong HTTP URL specified"))
    ids = await TelegramBot(_ctx(db, settings, paths), bot=fake).send(_card_item(url=LISTING_URL))
    assert ids == [501] and [c[0] for c in fake.calls] == ["send_message", "send_message"]
    first, second = fake.calls[0][1]["reply_markup"], fake.calls[1][1]["reply_markup"]
    assert [b.text for b in first.inline_keyboard[0]] == ["🔗 İlana git", "📋 Detay"]
    assert [(b.text, b.callback_data) for b in second.inline_keyboard[0]] == [("📋 Detay", "d:9")]
    assert fake.calls[1][1]["text"] == CARD and fake.calls[1][1]["link_preview_options"].is_disabled is True
    with pytest.raises(DeliveryError):  # without a link button a refusal stays a refusal
        await TelegramBot(_ctx(db, settings, paths), bot=FakeTelegramBot(fail_always=BadRequest("chat not found"))
                          ).send(_card_item())


async def test_conflict_notice_only_outside_minimal_mode(db: Database, settings: Settings,
                                                         paths: ResolvedPaths) -> None:
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)
    assert settings.telegram.minimal
    bot._on_polling_error(Conflict("terminated by other getUpdates request"))
    assert bot.conflict and "409" in (bot.last_error or "") and not bot._background and fake.calls == []
    legacy = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"minimal": False})})
    old = TelegramBot(_ctx(db, legacy, paths), bot=fake)
    old._on_polling_error(Conflict("terminated by other getUpdates request"))
    for task in list(old._background):
        await task
    assert [c[0] for c in fake.calls] == ["send_message"] and "409" in fake.calls[0][1]["text"]


async def test_refused_photo_falls_back_to_the_text_card(db: Database, settings: Settings, paths: ResolvedPaths,
                                                         tmp_path: Path) -> None:
    photo = tmp_path / "ana.jpg"
    photo.write_bytes(b"\xff\xd8fakejpeg")
    fake = FakeTelegramBot(fail_first=BadRequest("Image_process_failed"))
    ids = await TelegramBot(_ctx(db, settings, paths), bot=fake).send(_card_item(photo=str(photo)))
    assert [c[0] for c in fake.calls] == ["send_photo", "send_message"] and ids == [501]
    assert fake.calls[1][1]["text"] == CARD
    with pytest.raises(DeliveryError) as down:  # a network problem is retried later, never downgraded
        await TelegramBot(_ctx(db, settings, paths), bot=FakeTelegramBot(fail_always=TimedOut())).send(
            _card_item(photo=str(photo)))
    assert down.value.permanent is False


async def test_detail_button_sends_the_full_analysis_as_a_reply(db: Database, settings: Settings,
                                                                paths: ResolvedPaths) -> None:
    lid = await seed_listing(db, category=Category.ARA,
                             questions=[Question(code="hood", text="Kaput boyalı mı?", priority=10)])
    pipeline = FakePipeline()
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths, pipeline=pipeline), bot=fake, sessions=FakeSessions())
    outcome = await bot.handle_callback(f"d:{lid}", message_id=321)
    assert outcome.toast == "📋 Ayrıntılar gönderiliyor" and outcome.keyboard is None
    first, last = outcome.replies[0], outcome.replies[-1]
    assert first.reply_to == 321 and first.text.startswith("<b>📞 ARA · Corolla 1.8 Hybrid 2020 · 1.199.000 TL")
    assert "Kaput boyalı mı?" in "\n".join(r.text for r in outcome.replies)
    assert last.keyboard == main_keyboard(lid) and all(r.listing_id == lid for r in outcome.replies)
    ids = await bot._send_replies(4242, outcome.replies)
    assert fake.calls[0][1]["reply_parameters"].message_id == 321
    assert fake.calls[-1][1]["reply_markup"].inline_keyboard[0][0].callback_data == f"t:{lid}"
    # the Detay answer is recorded: a reply to it is a note for the listing
    assert await queries.listing_for_message(db, ids[0], chat_id="4242") == lid
    await bot.handle_text("kaput orijinal", reply_to_message_id=ids[-1])
    assert pipeline.notes == [(lid, "kaput orijinal")]


async def test_detail_of_filtered_or_unevaluated_listings(db: Database, settings: Settings,
                                                          paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    filtered = await seed_listing(db, category=None, filter_step=FilterStep.F2)
    outcome = await bot.handle_callback(f"d:{filtered}")
    assert len(outcome.replies) == 1 and outcome.replies[0].text.startswith("Elendi (F2 · fiyat bandı)")
    bare = await repo.upsert_listing(db, Listing(source=ListingSource.USER, source_listing_id="yok-1",
                                                 visibility=Visibility.USER_SUBMITTED, model="Corolla"))
    assert (await bot.handle_callback(f"d:{bare}")).toast == "Bu ilan için değerlendirme yok"
    assert (await bot.handle_callback("d:999999")).toast == "İlan bulunamadı"


async def test_callback_adapter_passes_the_card_message(db: Database, settings: Settings,
                                                        paths: ResolvedPaths) -> None:
    lid = await seed_listing(db)
    fake = FakeTelegramBot()
    bot = TelegramBot(_ctx(db, settings, paths), bot=fake)

    async def answer(text: object = None) -> None:
        return None

    async def edit(reply_markup: object = None) -> None:
        return None

    query = SimpleNamespace(data=f"d:{lid}", answer=answer, edit_message_reply_markup=edit,
                            message=SimpleNamespace(message_id=9))
    await bot._on_callback(SimpleNamespace(effective_chat=SimpleNamespace(id=4242), callback_query=query),
                           SimpleNamespace())
    assert fake.calls and fake.calls[0][1]["reply_parameters"].message_id == 9


async def test_lists_use_the_card_wording(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    lid = await seed_listing(db, model="Corolla", category=Category.ARA)
    await repo.add_facts(db, lid, [Fact.damage(Part.HOOD, PartStatus.PAINTED, source=FactSource.LISTING)])
    text = (await bot.handle_command("aranacaklar", []))[0].text
    entry = text.split("\n", 1)[1]
    assert entry.startswith(f"1. 📞 <b>ARA</b> · <b>Toyota Corolla 1.8 Hybrid</b> <i>#{lid}</i>")
    assert "    2020 · 120.000 km · 💰 <b>1.199.000 TL</b> · 🤝 Teklif: 1.160.000 TL · 🔗 <a href=" in entry
    assert "    🎨 Boya: kaput · 🔧 Değişen: bilinmiyor · 🧾 Tramer: bilinmiyor" in entry
    assert "Konya" not in entry  # no city / distance in the list entries
    today = (await bot.handle_command("bugun", []))[0].text
    assert "🎨 Boya: kaput" in today and "📋 Detay" in today


async def test_durum_carries_the_gozcu_line(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    bot = TelegramBot(_ctx(db, settings, paths))
    assert "👁 Gözcü: henüz veri yok" in (await bot.handle_command("durum", []))[0].text
    at = now()
    await repo.set_state(db, gozcu_state.STATE_SITES, {"sahibinden": {"state": "izleniyor"},
                                                       "arabam": {"state": "dogrulama"},
                                                       "spoticar": {"state": "dogrulama"}})  # removed (U22)
    await repo.set_state(db, gozcu_state.STATE_HEARTBEAT, {"at": to_db(at)})

    async def status_text() -> str:
        return "Her şey çalışıyor ✅"

    with_status = TelegramBot(_ctx(db, settings, paths), status_text=status_text)
    lines = (await with_status.handle_command("durum", []))[0].text.splitlines()
    assert lines[0] == "Her şey çalışıyor ✅"
    assert lines[1].startswith("👁 Gözcü: 1 site izleniyor") and "⚠️ arabam doğrulama bekliyor" in lines[1]
    assert "spoticar" not in lines[1].lower()
