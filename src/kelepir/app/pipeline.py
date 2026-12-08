"""Pipeline orchestration (spec 0, docs/contracts.md "Data flow"). Owner: INTEGRATION.

RawInput -> ingest.intake.prepare_input -> [images: ai EXTRACT (inline, lane U)] / [pasted text:
normalize.listing.raw_from_text] / [corporate link: sources.*.fetch_detail] -> RawListing
-> normalize.listing.normalize_listing -> repo.upsert_listing/add_observation/add_facts
-> ai.facts.merge_facts -> rules.filters.run_filters (F1-F4; failure = not shown, stored for
'Elenenler') -> valuation (tsb_match.lookup_k, fair_value, negotiation, distance)
-> rules.decision.evaluate (quick) -> repo.save_evaluation -> notify (panel always; Telegram
outbox when configured) -> F6 ANALYZE job (skipped for definitive hard-rule ALINMAZ unless
user-sent; never for row-level or baseline listings) -> deep: facts merge, deterministic
recompute, the AI can only downgrade -> save + reply with the delta.

Design notes:
- Every evaluation is recomputed from the stored state (listing row + all facts), so notes,
  deep results and new observations go through exactly the same deterministic path.
- Derived material of a listing (tiles, rendered pages, the PII-scrubbed ``metin.txt``) lives in
  ``data/analiz/<listing_id>/<input>/``; that folder is the ``cwd`` of the ANALYZE call
  (``--restricted`` confines Read to it). Originals and page copies (``kaynak/``) never go
  there: they live under ``data/raw`` (14-day KVKK retention, spec 1.6/9).
- A later quick re-evaluation keeps the AI category of the newest deep evaluation in force
  (final = stricter of rules and AI) only while the state the AI judged is unchanged
  (``scores.extra["ai_basis"]``: cash price + non-AI facts). After a material change (price
  drop, new facts) the stale AI category is dropped and, when it would have bound the result,
  one new ANALYZE is queued.
- The AI can never upgrade: AI facts that would clear a hard-rule item (hood/roof/structure
  original, hard flags false, LPG none, no km rollback, no tramer, fuel) are kept only when they
  come from a real ekspertiz report or from the user's own notes.
- AI facts carry the evidence prefix ``[YZ]`` (provenance shown to the user; also lets the job
  idempotency key ignore them).
- Current stock (user request 2026-11-30): listings of a corporate source's first (baseline)
  crawl get a quiet quick verdict (F1-F5; no alert, no AI unless the user sent them). Their
  evaluations carry ``scores.extra["current_stock"] = True`` and ``delivery = silent`` so the
  panel shows them as 'Mevcut stok' and nothing sends them to Telegram.
  :meth:`Pipeline.evaluate_stock` catches up stored listings that never got an evaluation
  (``kelepir stok-degerlendir``, after every baseline crawl, and the scheduler's hourly stock job).
- Photos: corporate listings that pass F1-F4 get their main photo and up to 3 more (background
  worker, one request at a time, see :mod:`kelepir.app.photos`); extension capture photos
  (``foto-NN``) are stored the same way. Both are ``photo`` attachments.
- Telegram card (:func:`card_policy`, the Telegram policy after decisions.md U15-U21): minimal mode
  (``telegram.minimal``, U14, the default) sends an automatic listing's card only for ⭐ FIRSAT /
  ✅ ALINIR (loud), ⚠️ RİSKLİ AMA UCUZ (silent) and a 📞 ARA of a P1/P2 model at least 3 % below the
  market or of a favourite with olur 🟢 (silent, ``notify.outbox.automatic_card``; the reasons for
  no card go to ``scores.extra['card_skip']``); one card per listing unless it is an upgrade
  (📞 -> ✅/⭐) or the price falls at least 3 % (outbox); otherwise U13: ✅ loud, 📞 / ⚠️ / 🚨
  silent. In both modes a listing the user did not send gets no card while it is ⏳ İnceleniyor
  (row level, U16) or hidden (U15: hard-rule failure, 🚨; such a listing is only on 'Elenenler' and
  gets no automatic AI review). ❌ ALINMAZ never gets a card unless the user sent the listing himself
  (the follow-up correcting an earlier card is off since D17). The user's own listings always get
  their card. ``evaluation.delivery`` carries the policy and ``scores.extra['card']`` = 'loud' |
  'silent' | 'none'. A deep result of an automatic listing goes through the same policy, and only
  when it changes the category.
- Gözcü (decisions.md U12, extension 1.2): its result-page captures become row-level listings
  (``extra.gozcu``, ⏳ İnceleniyor until a page is read); a known listing with the same price only
  gets ``last_seen``, a price drop is a material change (re-evaluated, card per the policy above),
  the rows of a tab's first scan are evaluated quietly ('Mevcut stok'). Its row photos
  (``foto-<id>``) become the listing's photo 99. A listing page the Gözcü opened by itself
  (``Gözcü detay: evet``, U20) is merged into its row listing and fully evaluated (card per the
  policy, automatic AI review queued). Captures of the two sites the user removed (U20) are ignored.
  Status files update the Gözcü state and alerts (:mod:`kelepir.app.gozcu`).
- Inputs that could not be evaluated (e.g. screenshots while Claude is unavailable, an unreadable
  Gözcü page) are kept for the panel's 'Değerlendirilemeyenler' (U21, :mod:`kelepir.notify.unevaluated`).
- :meth:`Pipeline.reevaluate_all` (``kelepir stok-degerlendir --hepsi``): every stored listing again
  with the current rules after a deploy, silently and idempotently.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import re
import shutil
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx

from kelepir.ai import claude_cli
from kelepir.ai.facts import (
    HARD_FLAGS,
    HARD_RULE_PARTS,
    ai_decision_from_analyze,
    ai_verdict_from_analyze,
    facts_from_analyze,
    facts_from_note,
    merge_facts,
    raw_listing_from_extract,
    raw_listings_from_result_rows,
    report_from_analyze,
)
from kelepir.ai.queue import (
    ALERT_PAUSED_SUFFIX,
    ALERT_USAGE_LIMIT,
    ai_priority,
    default_priority,
    enqueue,
    job_wants_fewer_images,
    lane_a_parked,
    park_lane_a,
    pause_all,
    paused_state,
    wake_runners,
)
from kelepir.ai.prompt_profile import PROMPT_DIR_NAME, profile_of, profiled_prompt_file
from kelepir.ai.providers import (
    AI_DISABLED_TEXT,
    PROVIDER_CLAUDE_CLI,
    AiDisabledError,
    AnalyzeProvider,
    get_provider,
    make_provider,
    run_api_request,
)
from kelepir.ai.providers import ai_enabled as provider_ai_enabled
from kelepir.ai.research_cache import get_research, put_research, research_key
from kelepir.ai.tasks import (
    build_analyze_request,
    build_extract_request,
    model_knowledge,
    previous_analysis_summary,
)
from kelepir.app import gozcu as gozcu_app
from kelepir.app import istek as istek_app
from kelepir.app.photos import (
    ATT_PHOTO,
    ATT_PHOTO_THUMB,
    MAX_ANALYZE_PHOTOS,
    MAX_CAPTURE_PHOTOS,
    MAX_CORPORATE_PHOTOS,
    MAX_LISTING_PHOTOS,
    MIN_PHOTO_SIDE,
    PHOTO_SUBDIR,
    ROW_PHOTO_INDEX,
    ROW_PHOTO_MIN_SIDE,
    download_photo,
    encode_photo,
    existing_indices,
    is_capture_photo,
    is_page_screenshot,
    page_shot_order,
    photo_host_allowed,
    photo_index,
    photo_name,
    photo_urls,
    write_photo_files,
)
from kelepir.app.report import report_html
from kelepir.app.runtime import (
    flush_outbox,
    resolve_stored_path,
    send_alert,
    send_text,
    stored_path,
    telegram_enabled,
    user_error,
)
from kelepir.app.runtime import chat_id as telegram_chat_id
from kelepir.core.context import AppContext
from kelepir.core.enums import (
    Category,
    Channel,
    Delivery,
    FactField,
    FactSource,
    FilterStep,
    JobKind,
    JobLane,
    ListingSource,
    LpgState,
    PartStatus,
    Severity,
    Stage,
    Visibility,
)
from kelepir.core.hashing import sha256_file, short_hash
from kelepir.core.models import (
    Evaluation,
    EvaluationContext,
    Fact,
    FilterResult,
    Job,
    Listing,
    NormalizedListing,
    ProcessResult,
    Question,
    RawInput,
    RawListing,
    Reason,
    Scores,
)
from kelepir.core.timeutil import from_db, now, to_db, to_tr
from kelepir.db import repo
from kelepir.inbox.passthrough import ListingRef, parse_mail
from kelepir.inbox.router import MailKind
from kelepir.ingest.capture import CapturePage, list_raw_listings, parse_page_text, row_identity
from kelepir.ingest.gozcu import (
    IGNORED_SITES,
    KIND_DETAIL,
    KIND_LIST,
    GozcuStatus,
    gozcu_kind,
    parse_status,
    read_json_file,
    read_rows,
    row_detail_queued,
    row_key,
    row_photos,
    rows_json_lines,
    site_key,
    site_label,
    status_files,
)
from kelepir.ingest.intake import PreparedInput, apply_page_damage, prepare_input, report_extract_text
from kelepir.ingest.links import LinkInfo, checklist_message
from kelepir.ingest.pdf import read_pdf_text
from kelepir.ingest.watch_folder import ProcessedInfo
from kelepir.normalize.generation import AvailabilityFn, match_model
from kelepir.normalize.keywords import KeywordEngine, compile_keywords
from kelepir.normalize.listing import normalize_listing, raw_from_text
from kelepir.normalize.price_status import classify_price, keeps_stored_price
from kelepir.net.http import ForbiddenDomainError
from kelepir.normalize.text import fold, scrub_pii
from kelepir.notify import actions, istek_belgeler, notice, queries, unevaluated
from kelepir.notify import verdicts as vv
from kelepir.notify.outbox import ALINMAZ_FOLLOW_UP, automatic_card, card_issues, enqueue_verdict
from kelepir.notify.templates import (
    build_verdict,
    card_price_text,
    card_title,
    card_year_km_text,
    escape_html,
    filtered_text,
    main_reason,
)
from kelepir.rules import verdict as rv
from kelepir.rules.decision import evaluate
from kelepir.rules.filters import fuel_has_lpg, run_filters
from kelepir.rules.focus import focus_member
from kelepir.rules.verdict import EXTRA_HIDDEN, EXTRA_HIDDEN_REASON
from kelepir.sources.base import link_source_url
from kelepir.sources.blocking import SourceBlockedError, blocked_until, record_block
from kelepir.sources.registry import build_source, scoped_source_names, source_scope
from kelepir.valuation import tsb as tsb_mod
from kelepir.valuation.distance import distance_km
from kelepir.valuation.fair_value import fair_value_for_listing
from kelepir.valuation.negotiation import estimate_negotiation
from kelepir.valuation.tsb_match import TsbMatch, lookup_k, variant_availability

log = logging.getLogger(__name__)

INTAKE_PREFIX = "_gelen_"
# Release 1.1, ai.provider 'none': no EXTRACT call, so pictures cannot be read (text and links still work)
SCREENSHOTS_NEED_AI_TEXT = ("Ekran görüntüleri yapay zekâ olmadan okunamıyor (yapay zekâ kapalı). İlan metnini "
                            "yapıştırın veya ilan linkini gönderin; görsel okumak için Ayarlar'dan bir yapay zekâ "
                            "sağlayıcısı seçin.")
REPORT_NEEDS_AI_TEXT = "ekspertiz raporu yapay zekâ kapalı olduğu için okunamadı"
TEXT_FILE = "metin.txt"
REPORT_TEXT_FILE = "ekspertiz_metin.txt"
AI_EVIDENCE_PREFIX = "[YZ] "
ATT_IMAGE = "gorsel"
ATT_PDF = "pdf"
ATT_TEXT = "metin"
ATT_FILE = "dosya"
ATT_REPORT_PDF = "ekspertiz"
# Originals / page copies written by older intake versions inside the work folder; they belong
# under data/raw (14-day retention), never in data/analiz (safety review, finding 2 / D7).
LEGACY_SOURCE_SUBDIR = "kaynak"
# Material added to a stored listing later (reply, panel 'Ek rapor / belge ekle', documents sent with
# a Gözcü link) lives in 'data/analiz/<id>/<stamp>_ek/'; ANALYZE labels it as added by the user.
ADDED_DIR_SUFFIX = "_ek"
RAW_LISTING_SUBDIR = "ilan"
RAW_REPORT_SUBDIR = "kurumsal_ekspertiz"
MAX_ROW_LINES = 8
# A cash price that fell at least this much since the ANALYZE run makes its verdict stale (M4).
AI_PRICE_DROP_MIN = 0.01
ACTIVE_JOB_STATES = ("pending", "parked", "running")
_EXTRACT_DETAIL_FIELDS = ("marka", "seri", "model", "yil", "km")
# AI facts from these sources may clear a hard-rule item (report only with real report material,
# user/seller only when a note exists; facts_from_analyze(allowed_sources=) enforces both).
_CLEARING_TRUSTED_SOURCES = frozenset({FactSource.REPORT, FactSource.USER, FactSource.SELLER_PHONE})
_CLEARED_PART_STATUSES = frozenset({PartStatus.ORIGINAL.value, PartStatus.PDR.value})
# Marker of a quiet 'Mevcut stok' evaluation (baseline crawl): shown in the panel, never sent.
CURRENT_STOCK_KEY = "current_stock"
# Telegram card policy of an evaluation (decisions.md U13 / U14): 'loud' | 'silent' | 'none'.
CARD_KEY = "card"
# Minimal mode (U14): why an automatic 📞 ARA / ⚠️ RİSKLİ AMA UCUZ got no card (outbox.firsat_issues).
CARD_SKIP_KEY = "card_skip"
# U33: this verdict is the announcement of a new show-all listing (one loud card whatever it says).
SHOW_ALL_CARD_KEY = "show_all_card"
# U34: listings re-evaluated per call of Pipeline.ai_off_sweep (the stock job repeats it).
AI_OFF_SWEEP_BATCH = 300
# Gözcü rows.json ``detail_queued`` (extension 1.3) on a row-level listing: True = the row waits in the
# Gözcü's queue for its listing page (a 'Gözcü detay' capture), so it is ⏳ İnceleniyor; False = no page
# is coming (not queued, or the wait is over), the rules give a visible row-level verdict (decision row
# 5); absent = unknown (⏳ as before). The extension drops a queue entry after 24 h.
DETAIL_QUEUED_KEY = "detail_queued"
DETAIL_QUEUED_AT_KEY = "detail_queued_at"  # when the row was queued (the capture time)
DETAIL_QUEUE_TTL = timedelta(hours=24)
CORPORATE_SOURCE_VALUES: tuple[str, ...] = tuple(s.value for s in ListingSource if s.is_corporate)
# Main photo download before a corporate verdict goes to Telegram (the rest comes in the background).
MAIN_PHOTO_TIMEOUT_S = 25.0
_SQL_CHUNK = 400

ClaudeBinary = Path | str | Sequence[str | Path] | None


@dataclass(frozen=True)
class AiVerdict:
    """The AI part of an evaluation (category, F6 reasons, Turkish report and - U24 - the AI decision
    ``{verdict, short_reason, strong, details}`` that decides a car the hard rules do not)."""

    category: Category | None
    reasons: list[Reason] = field(default_factory=list)
    report: dict[str, Any] | None = None
    decision: dict[str, Any] | None = None


@dataclass
class Outcome:
    """What processing one RawListing produced."""

    listing_id: int
    listing: Listing | None = None
    evaluation: Evaluation | None = None
    job_id: int | None = None
    job_created: bool = False
    baseline: bool = False
    warnings: list[str] = field(default_factory=list)


@dataclass
class Material:
    """Files and texts the ANALYZE call may read (all inside ``cwd``)."""

    cwd: Path
    files: list[Path] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    has_report: bool = False
    # Material the user added later ('<stamp>_ek' folders): ``added_files`` are in ``files`` too (first,
    # so the image cap never drops them); ``added_texts`` are NOT in ``texts``.
    added_files: list[Path] = field(default_factory=list)
    added_texts: list[str] = field(default_factory=list)


def _stamp() -> str:
    return f"{now():%Y%m%d-%H%M%S}"


def _is_ai_fact(fact: Fact) -> bool:
    return bool(fact.evidence and fact.evidence.startswith(AI_EVIDENCE_PREFIX))


def mark_ai_facts(facts: Iterable[Fact]) -> list[Fact]:
    """Prefix the evidence of AI-produced facts with ``[YZ]`` (provenance)."""
    out = []
    for fact in facts:
        evidence = fact.evidence or "AI analizi"
        if not evidence.startswith(AI_EVIDENCE_PREFIX):
            evidence = AI_EVIDENCE_PREFIX + evidence
        out.append(fact.model_copy(update={"evidence": evidence[:500]}))
    return out


def note_source(text: str) -> FactSource:
    """A note that relays the seller ('satıcı dedi ki ...') is ``seller_phone``, else ``user``."""
    return FactSource.SELLER_PHONE if re.search(r"\bsatici", fold(text)) else FactSource.USER


def _extract_has_detail(extract: Mapping[str, Any]) -> bool:
    fields = extract.get("alanlar") if isinstance(extract.get("alanlar"), Mapping) else {}
    known = 0
    for key in _EXTRACT_DETAIL_FIELDS:
        value = fields.get(key) if isinstance(fields, Mapping) else None
        if isinstance(value, Mapping) and value.get("deger"):
            known += 1
    return known >= 2 or bool(extract.get("hasar"))


def _is_result_list(extract: Mapping[str, Any]) -> bool:
    rows = [r for r in extract.get("sonuc_satirlari") or [] if isinstance(r, Mapping)]
    if not rows:
        return False
    classes = [g.get("sinif") for g in extract.get("gorseller") or [] if isinstance(g, Mapping)]
    listing_shots = sum(1 for c in classes if c not in ("sonuc_listesi", "diger"))
    return len(rows) >= 2 and (listing_shots == 0 or not _extract_has_detail(extract))


def _has_listing_data(rl: RawListing) -> bool:
    """Enough to be a listing (info-table fields, a price or a title); a lone word is not."""
    return bool(rl.fields or rl.price_text or rl.title or rl.damage or rl.source_listing_id)


def clears_hard_rule(fact: Fact) -> bool:
    """True for a fact that, if believed, would clear a hard-rule item (rules-spec M1): a
    hard-rule part original/PDR, a hard flag false, LPG none, no km rollback, 'tramer yok', or a
    fuel value (it can close the LPG question; only an LPG fuel is a downgrade)."""
    part = fact.part
    value = fact.value
    if part is not None:
        if part not in HARD_RULE_PARTS:
            return False
        status = value.get("status") if isinstance(value, Mapping) else value
        return str(status) in _CLEARED_PART_STATUSES
    name = fact.field
    if name == FactField.LPG.value:
        return value == LpgState.NONE.value
    if name == FactField.KM_ROLLBACK.value:
        return value is False or value in ("none", "no", "false")
    if name == FactField.TRAMER.value:
        data = value if isinstance(value, Mapping) else {}
        no_amounts = not data.get("records") and not data.get("total_tl")
        return (bool(data.get("declared_none")) and no_amounts) or data.get("bolt_on_only") is True
    if name == FactField.FUEL.value:
        return not (isinstance(value, str) and fuel_has_lpg(value))
    if name in HARD_FLAGS:
        return value is False
    return False


def neutralize_clearing(fact: Fact) -> Fact | None:
    """An untrusted AI fact without its clearing content: unchanged when it clears nothing, a
    tramer fact keeps its amounts but loses 'tramer yok'/'only bolt-on', else ``None``."""
    if not clears_hard_rule(fact):
        return fact
    if fact.field == FactField.TRAMER.value and isinstance(fact.value, Mapping):
        data = dict(fact.value)
        if data.get("records") or data.get("total_tl"):
            data.update({"declared_none": False, "bolt_on_only": None})
            return fact.model_copy(update={"value": data})
    return None


def ai_basis_changed(basis: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    """True when the state an AI verdict was based on changed materially: the cash price fell
    by at least ``AI_PRICE_DROP_MIN`` (or became known) or the non-AI facts changed."""
    old_cash, new_cash = basis.get("price_cash"), current.get("price_cash")
    if isinstance(new_cash, int):
        if not isinstance(old_cash, int):
            return True
        if new_cash <= old_cash * (1 - AI_PRICE_DROP_MIN):
            return True
    return basis.get("facts") != current.get("facts")


def _ai_basis_of(listing: Listing, facts: Iterable[Fact]) -> dict[str, Any]:
    """What an AI verdict depends on: the cash price and the set of non-AI facts."""
    ids = sorted(str(f.id) for f in facts if not _is_ai_fact(f))
    return {
        "price_cash": listing.price.cash if listing.price is not None else None,
        "facts": short_hash(*ids, length=16),
    }


RESERVED_QUESTION = Question(
    code="soru_rezerve", priority=1,
    text="Araç hâlâ satışta mı? (İlan 'Rezerve' / 'Satıldı' olarak işaretli; opsiyon düştü mü?)",
)


def availability_notes(listing: Listing) -> tuple[list[Reason], list[Question]]:
    """Corporate badges (Otokoç 'Rezerve Edildi', Toyota vehicleStatus 'Rezerve'/'Satıldı'): the
    car may not be for sale, so ALINIR is blocked (F2) and the first question asks about it. The
    sources write the flags on every crawl, so a dropped reservation clears them."""
    extra = listing.extra
    if extra.get("reserved") is True:
        message = "İlan 'Rezerve Edildi' olarak işaretli; aracın hâlâ satılık olduğu teyit edilmeli"
    elif extra.get("sold") is True:
        message = "İlan 'Satıldı' olarak işaretli; aracın hâlâ satılık olduğu teyit edilmeli"
    else:
        return [], []
    reason = Reason(code="rezerve", message=message, severity=Severity.F2, step=FilterStep.F5)
    return [reason], [RESERVED_QUESTION]


def research_family(listing: Listing) -> str | None:
    """Model identity for the research cache key: the catalogue family, else make/model."""
    if listing.family_key:
        return listing.family_key
    if listing.make and listing.model:
        return f"{listing.make}/{listing.model}"
    return None


def blocked_link_text(link: LinkInfo, until: datetime) -> str:
    """Turkish reply for a corporate link whose site is in a bot-challenge back-off."""
    return (f"{link.url}: {link.source.value} sitesi bot doğrulaması gösterdiği için "
            f"{to_tr(until):%d.%m %H:%M} sonrasına kadar istek gönderilmiyor; ilanın ekran görüntülerini "
            "veya metnini gönderin.")


def scope_flags(settings: Any, source: ListingSource, make: str | None, *, user_sent: bool) -> dict[str, Any]:
    """U33 ``listing.extra`` flags of a listing of a source with scope settings (Intercity
    ``makes`` / ``show_all``): ``show_all`` True for an in-scope listing of a show-all source,
    ``out_of_scope`` True for a make the source no longer watches (a listing the user sent himself
    stays visible). None deletes a stale flag (json_patch); other sources: no flags at all."""
    if source.value not in scoped_source_names(settings):
        return {}
    in_scope, show = source_scope(settings, source, make)
    return {vv.SHOW_ALL_KEY: True if show else None,
            vv.OUT_OF_SCOPE_KEY: True if not in_scope and not user_sent else None}


SHOW_ALL_NOTICE_PREFIX = "hepsi"  # notice dedupe keys of U33 show-all listings ('hepsi:<id>:yeni')


def show_all_verdict_text(evaluation: Evaluation) -> str:
    """'❌ ALINMAZ — kesin kural: kaput değişen' / '📞 ARA · 🤖 AI değerlendiriyor' (plain text)."""
    label = vv.display_label(evaluation)
    why = vv.hidden_reason(evaluation)
    if why is None and evaluation.category is Category.ALINMAZ:
        why = main_reason(evaluation)
    if why:
        return f"{label} — {vv.clean_reason(why)}"
    line = vv.summary_line(evaluation)
    return f"{label} · {line}" if line else label


def show_all_notice_text(listing: Listing, evaluation: Evaluation, *, focus_label: str | None = None) -> str:
    """U33 panel notice of a new show-all listing: '🆕 Yeni Intercity ilanı: Toyota Corolla … · 2023 ·
    154.644 km · 1.350.000 TL · ❌ ALINMAZ — …' (plain text; the template escapes it). U34 a focus
    listing (``focus_label``): '🆕 Yeni Corolla Hybrid ilanı (Sahibinden): …'."""
    origin = queries.ORIGIN_LABELS_TR.get(listing.source.value, listing.source.value)
    parts = [card_title(listing, max_len=60), card_year_km_text(listing), card_price_text(listing.price),
             show_all_verdict_text(evaluation)]
    head = f"🆕 Yeni {focus_label} ilanı ({origin}): " if focus_label else f"🆕 Yeni {origin} ilanı: "
    return head + " · ".join(p for p in parts if p)


def is_current_stock(evaluation: Evaluation | None) -> bool:
    """A quiet 'Mevcut stok' evaluation (baseline crawl): shown in the panel, never sent."""
    return bool(evaluation is not None and evaluation.scores.extra.get(CURRENT_STOCK_KEY))


def card_delivery(category: Category | None, *, user_sent: bool, shown_before: bool = False) -> Delivery | None:
    """Telegram card of a verdict by category (decisions.md U13; ``telegram.minimal: false`` and
    every listing the user sent): ✅ ALINIR loud; 📞 ARA, ⚠️ RİSKLİ AMA UCUZ and 🚨 DOLANDIRICILIK
    silent; ❌ ALINMAZ no card unless the user sent the listing himself (the correction of an earlier
    card, ``shown_before``, only while ``outbox.ALINMAZ_FOLLOW_UP`` is on: off since D17).
    None = no card (also for a listing filtered out at F1-F4)."""
    if category is None:
        return None
    if category is Category.ALINIR:
        return Delivery.LOUD
    if category is Category.ALINMAZ:
        return Delivery.SILENT if (user_sent or (shown_before and ALINMAZ_FOLLOW_UP)) else None
    return Delivery.SILENT


def card_policy(evaluation: Evaluation, *, user_sent: bool, settings: Any, shown_before: bool = False) -> Delivery | None:
    """The Telegram card of a verdict. A listing the user sent always gets its card
    (:func:`card_delivery`); in minimal mode (``telegram.minimal``, decisions.md U14) an automatic
    listing gets one only for ✅ ALINIR (loud) or a 📞 ARA / ⚠️ RİSKLİ AMA UCUZ that is a real
    opportunity (silent, ``outbox.automatic_card``); otherwise U13 (:func:`card_delivery`). The
    outbox adds the U14 one-card-per-listing rule. In both modes a listing the user did not send gets
    no card while it is ⏳ İnceleniyor (U16) or hidden (U15)."""
    if user_sent:
        return card_delivery(evaluation.category, user_sent=True, shown_before=shown_before)
    if vv.is_hidden(evaluation) or vv.is_pending(evaluation):
        return None
    if not settings.telegram.minimal and evaluation.scores.extra.get("authority") is None:
        return card_delivery(evaluation.category, user_sent=False, shown_before=shown_before)
    # U24 verdicts follow the U24 card policy in both modes (AI ✅ loud, strong/favourite AI 📞 silent).
    return automatic_card(evaluation, settings)


def had_card(evaluation: Evaluation | None) -> bool:
    """Whether a verdict of the listing was a Telegram card (its category had one and it was not a
    quiet 'Mevcut stok' evaluation); older evaluations without the marker: every category but ❌."""
    if evaluation is None or evaluation.category is None or is_current_stock(evaluation):
        return False
    card = evaluation.scores.extra.get(CARD_KEY)
    if isinstance(card, str):
        return card != "none"
    return evaluation.category is not Category.ALINMAZ


def _row_km(text: str | None) -> int | None:
    match = re.search(r"\d[\d.]*", text or "")
    digits = match.group(0).replace(".", "") if match else ""
    return int(digits) if digits.isdigit() else None


def gozcu_change(existing: Listing, row: RawListing, settings: Any) -> str:
    """How a Gözcü row of a known listing differs from the stored listing: ``'drop'`` (the cash
    price fell or became known: a material change, re-evaluated and sent per the card policy),
    ``'changed'`` (another price, km or title: re-evaluated quietly) or ``'same'`` (only
    ``last_seen`` is refreshed)."""
    info = classify_price(row.price_text, context=row.title, settings=settings.price)
    old = existing.price
    old_cash = old.cash if old is not None else None
    if info.cash is not None and (old_cash is None or info.cash < old_cash):
        return "drop"
    if info.amount is not None and (info.cash != old_cash or (old is not None and info.status != old.status)):
        return "changed"  # dearer, or a non-cash price now (an unreadable price compares nothing)
    title = " ".join(fold(scrub_pii(row.title)).split()) if row.title else ""
    if title and title != " ".join(fold(existing.title or "").split()):
        return "changed"
    km = _row_km(row.fields.get("km"))
    if km is not None and existing.km is not None and km != existing.km:
        return "changed"
    return "same"


def detail_queue_expired(extra: Mapping[str, Any], *, first_seen: datetime | None, at: datetime) -> bool:
    """Whether a queued row's wait for its listing page is over: queued (``detail_queued_at``, else
    the listing's first sighting) at least :data:`DETAIL_QUEUE_TTL` before ``at``."""
    since: datetime | None = None
    stamp = extra.get(DETAIL_QUEUED_AT_KEY)
    if isinstance(stamp, str) and stamp:
        try:
            since = from_db(stamp)
        except ValueError:
            since = None
    since = since or first_seen
    return since is not None and at - since >= DETAIL_QUEUE_TTL


def detail_queue_update(flag: bool | None, stored: Mapping[str, Any] | None, *, first_seen: datetime | None,
                        at: datetime) -> dict[str, Any]:
    """``listing.extra`` update for a Gözcü row's ``detail_queued`` flag (``at`` = the capture time):
    True starts the wait (again); False ends it, except while an earlier True of the stored listing
    is younger than :data:`DETAIL_QUEUE_TTL` (a re-priced row says False although its listing still
    waits in the queue); None (rows.json without the field) changes nothing."""
    if flag is None:
        return {}
    if flag:
        return {DETAIL_QUEUED_KEY: True, DETAIL_QUEUED_AT_KEY: to_db(at)}
    stored = stored or {}
    if stored.get(DETAIL_QUEUED_KEY) is False:
        return {}
    if stored.get(DETAIL_QUEUED_KEY) is True and not detail_queue_expired(stored, first_seen=first_seen, at=at):
        return {}
    return {DETAIL_QUEUED_KEY: False}


_MONTHS_TR = {
    "ocak": 1, "subat": 2, "mart": 3, "nisan": 4, "mayis": 5, "haziran": 6, "temmuz": 7, "agustos": 8,
    "eylul": 9, "ekim": 10, "kasim": 11, "aralik": 12,
}
_RELATIVE_UNITS_DAYS = {"gun": 1, "hafta": 7, "ay": 30}


def _without_year(day: int, month: int, today: date) -> date | None:
    """A day/month shown without a year: this year, or last year when that is in the future."""
    for year in (today.year, today.year - 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            return None
        if candidate <= today:
            return candidate
    return None


def resolve_listing_date(text: str | None, observed: datetime) -> date | None:
    """Listing date the normaliser cannot read, resolved against the observation time (Istanbul):
    relative ('Bugün', 'Dün 18:20', '3 gün önce', '5 saat önce', '2 hafta önce') or without a
    year ('28 Kasım', '28.11'). Full dates are left to ``normalize.listing.parse_listing_date``
    (None here). Used for the panel's 'son 15 gün' filter on result rows and list captures."""
    folded = " ".join(fold(text or "").split())
    if not folded:
        return None
    seen = to_tr(observed)
    today = seen.date()
    if re.match(r"^(bugun|bu gun|simdi|az once|yeni)\b", folded):
        return today
    if re.match(r"^dun\b", folded):
        return today - timedelta(days=1)
    if re.match(r"^(evvelsi|onceki) gun\b", folded):
        return today - timedelta(days=2)
    match = re.match(r"^(\d{1,3}) ?(dakika|dk|saat|sa)\b(?: once)?", folded)
    if match:
        amount = int(match.group(1))
        delta = timedelta(hours=amount) if match.group(2) in ("saat", "sa") else timedelta(minutes=amount)
        return (seen - delta).date()
    match = re.match(r"^(\d{1,3}) ?(gun|hafta|ay) once\b", folded)
    if match:
        return today - timedelta(days=int(match.group(1)) * _RELATIVE_UNITS_DAYS[match.group(2)])
    match = re.fullmatch(r"(\d{1,2}) ([a-z]+)", folded)
    if match and match.group(2) in _MONTHS_TR:
        return _without_year(int(match.group(1)), _MONTHS_TR[match.group(2)], today)
    match = re.fullmatch(r"(\d{1,2})[./](\d{1,2})", folded)
    if match:
        return _without_year(int(match.group(1)), int(match.group(2)), today)
    return None


@dataclass
class StockSummary:
    """What :meth:`Pipeline.evaluate_stock` did (Turkish :meth:`message` for the CLI and logs)."""

    total: int = 0
    evaluated: int = 0
    filtered: int = 0
    errors: int = 0
    deep_jobs: int = 0
    categories: dict[Category, int] = field(default_factory=dict)
    listing_ids: list[int] = field(default_factory=list)
    photo_listing_ids: list[int] = field(default_factory=list)

    @property
    def shown(self) -> int:
        return sum(self.categories.values())

    def add(self, evaluation: Evaluation) -> None:
        self.evaluated += 1
        if evaluation.category is None:
            self.filtered += 1
        else:
            self.categories[evaluation.category] = self.categories.get(evaluation.category, 0) + 1

    def message(self) -> str:
        if not self.total:
            return "Mevcut stok: değerlendirilmemiş kurumsal ilan yok."
        text = f"Mevcut stok: {self.evaluated} ilan sessizce değerlendirildi (bildirim yok)"
        parts = [f"{self.categories[c]} {c.label_tr}" for c in Category if self.categories.get(c)]
        if parts:
            text += ": " + ", ".join(parts)
        if self.filtered:
            text += f"; {self.filtered} ilan F1–F4'te elendi"
        if self.errors:
            text += f"; {self.errors} ilan işlenemedi (ayrıntılar günlük dosyasında)"
        return text + "."

    def to_dict(self) -> dict[str, Any]:
        return {"total": self.total, "evaluated": self.evaluated, "shown": self.shown, "filtered": self.filtered,
                "errors": self.errors, "deep_jobs": self.deep_jobs,
                "categories": {c.value: n for c, n in self.categories.items()},
                "photos_queued": len(self.photo_listing_ids)}


SILENT_REEVALUATION_TR = "sessiz yeniden değerlendirme (stok-degerlendir --hepsi): bildirim yok"
# Card bookkeeping that differs between a normal and a silent run of the same verdict.
_FINGERPRINT_SKIP_EXTRA = frozenset({CARD_KEY, CARD_SKIP_KEY})


def evaluation_fingerprint(evaluation: Evaluation) -> str:
    """What an evaluation says (category, reasons, questions, scores, valuation, filter result),
    without its id, time, delivery and card bookkeeping: equal fingerprints = nothing changed."""
    data = evaluation.model_dump(mode="json", exclude={"id", "listing_id", "created_at", "facts", "delivery"})
    scores = data.get("scores") or {}
    extra = scores.get("extra") if isinstance(scores.get("extra"), dict) else {}
    scores["extra"] = {k: v for k, v in extra.items() if k not in _FINGERPRINT_SKIP_EXTRA}
    data["scores"] = scores
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _summary_group(listing: Listing, evaluation: Evaluation) -> str:
    """Panel group of a re-evaluated listing for the summary: a ⏳ row is counted as 'inceleniyor'
    (round 5: never listed, only counted), hidden / filtered ones as 'elenen'."""
    group = vv.group_key(listing, evaluation)
    if group is None and vv.is_pending(evaluation) and vv.user_verdict(listing) is None:
        return vv.GROUP_INCELENIYOR
    return group or "elenen"


@dataclass
class ReevalSummary:
    """What :meth:`Pipeline.reevaluate_all` did (Turkish :meth:`message`)."""

    total: int = 0
    saved: int = 0
    unchanged: int = 0
    changed: int = 0  # the panel group / category changed
    errors: int = 0
    ai_jobs: int = 0  # U24: AI decisions queued (``queue_ai``)
    groups: Counter[str] = field(default_factory=Counter)  # verdicts.GROUP_KEYS + 'elenen'

    def add(self, listing: Listing, previous: Evaluation | None, evaluation: Evaluation, *, saved: bool) -> None:
        if saved:
            self.saved += 1
        else:
            self.unchanged += 1
        group = _summary_group(listing, evaluation)
        self.groups[group] += 1
        before = _summary_group(listing, previous) if previous is not None else None
        if previous is None or before != group or previous.category != evaluation.category:
            self.changed += 1

    def message(self) -> str:
        if not self.total:
            return "Yeniden değerlendirilecek ilan yok."
        labels = (("alinabilir", "⭐/✅ Alınabilir"), ("aranacaklar", "📞 Aranacaklar"),
                  ("inceleme", "🔍 İnceleme"), ("inceleniyor", "⏳ İnceleniyor"), ("alinmaz", "❌ Alınmaz"),
                  ("elenen", "Elenenler"))
        groups = " · ".join(f"{label} {self.groups.get(key, 0)}" for key, label in labels)
        text = (f"Tüm ilanlar güncel kurallarla sessizce yeniden değerlendirildi (bildirim yok): "
                f"{self.saved + self.unchanged} ilan; {self.changed} ilanın kararı değişti, "
                f"{self.unchanged} ilan zaten günceldi. Gruplar: {groups}.")
        if self.ai_jobs:
            text += (f" {self.ai_jobs} ilanın AI kararı kuyruğa alındı (günde en çok "
                     "otomatik sınır kadar; kalanı ertesi gün).")
        if self.errors:
            text += f" {self.errors} ilan işlenemedi (ayrıntılar günlük dosyasında)."
        return text

    def to_dict(self) -> dict[str, Any]:
        return {"total": self.total, "saved": self.saved, "unchanged": self.unchanged, "changed": self.changed,
                "errors": self.errors, "ai_jobs": self.ai_jobs, "groups": dict(self.groups)}


def _ai_would_bind(stale: AiVerdict | None, evaluation: Evaluation) -> bool:
    """A dropped (stale) AI category that is stricter than the new result: the AI must re-judge."""
    if stale is None or stale.category is None or evaluation.category is None:
        return False
    return stale.category.strictness > evaluation.category.strictness


def _unique_dir(target: Path) -> Path:
    candidate, counter = target, 2
    while candidate.exists():
        candidate = target.with_name(f"{target.name}-{counter}")
        counter += 1
    return candidate


def _rewrite_pdf(pdf: Any, mapping: Callable[[Path], Path]) -> Any:
    update: dict[str, Any] = {}
    if pdf.path:
        update["path"] = mapping(Path(pdf.path))
    pages = getattr(pdf, "page_images", None)  # a text report's rendered visual pages (intake)
    if isinstance(pages, list) and pages and "page_images" in type(pdf).model_fields:
        update["page_images"] = [mapping(Path(p)) for p in pages]
    return pdf.model_copy(update=update) if update else pdf


def _rewrite_paths(prepared: PreparedInput, mapping: Callable[[Path], Path], workdir: Path) -> PreparedInput:
    pdfs = [_rewrite_pdf(pdf, mapping) for pdf in prepared.pdfs]
    update: dict[str, Any] = {
        "workdir": workdir,
        "images": [mapping(Path(p)) for p in prepared.images],
        "other_files": [mapping(Path(p)) for p in prepared.other_files],
        "pdfs": pdfs,
    }
    # Extension capture photos, when intake hands them over separately (PreparedInput.photos).
    if "photos" in type(prepared).model_fields and isinstance(getattr(prepared, "photos", None), list):
        update["photos"] = [mapping(Path(p)) for p in prepared.photos]  # type: ignore[attr-defined]
    return prepared.model_copy(update=update)


def list_capture_rows(prepared: PreparedInput) -> list[RawListing]:
    """Row-level listings of an extension results page (``PreparedInput.list_rows``, one per
    'LİSTE SATIRLARI' line; empty for every other input)."""
    rows = getattr(prepared, "list_rows", None)
    return [r for r in rows if isinstance(r, RawListing)] if isinstance(rows, list) else []


def capture_photo_paths(prepared: PreparedInput) -> list[Path]:
    """The car's own photos of an extension capture (meta kind ``photo``, files ``foto-NN.*``):
    ``PreparedInput.photos`` when intake provides it, else the ``foto-NN`` images."""
    explicit = getattr(prepared, "photos", None)
    candidates = [Path(p) for p in explicit] if isinstance(explicit, list) and explicit else [
        Path(p) for p in prepared.images if is_capture_photo(p)]
    unique: list[Path] = []
    for path in candidates:
        if path not in unique:
            unique.append(path)
    return unique


def _mapper(old: Path, new: Path) -> Callable[[Path], Path]:
    """Path under ``old`` -> the same relative path under ``new`` (when that file exists)."""

    def moved(path: Path) -> Path:
        try:
            candidate = new / Path(path).relative_to(old)
        except ValueError:
            return Path(path)
        return candidate if candidate.exists() else Path(path)

    return moved


def _split_originals_sync(prepared: PreparedInput, raw_target: Path) -> PreparedInput:
    """Move ``<workdir>/kaynak`` (originals, saved pages) under ``data/raw``; derived material stays.

    No-op when the intake already keeps its originals outside the work folder.
    """
    workdir = Path(prepared.workdir)
    source = workdir / LEGACY_SOURCE_SUBDIR
    if not source.is_dir():
        return prepared
    target = _unique_dir(raw_target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(source), str(target))
    except OSError:  # e.g. a file still open on Windows; retention prunes the intake folder later
        log.warning("originals could not be moved to the raw folder", exc_info=True)
        if not target.is_dir():
            return prepared
    return _rewrite_paths(prepared, _mapper(source, target), workdir)


def _relocate_sync(prepared: PreparedInput, target: Path, raw_target: Path | None = None) -> PreparedInput:
    """Move the intake folder into the listing folder and rewrite every path.

    Originals go to ``raw_target`` first (never into data/analiz). When the folder cannot be
    moved (a file still open on Windows), it is copied (``dirs_exist_ok``: shutil.move may already
    have created the target); when even that fails the files are used where they are.
    """
    if raw_target is not None:
        prepared = _split_originals_sync(prepared, raw_target)
    old = Path(prepared.workdir)
    target.parent.mkdir(parents=True, exist_ok=True)
    candidate = _unique_dir(target)
    keep_out = shutil.ignore_patterns(LEGACY_SOURCE_SUBDIR)
    try:
        if (old / LEGACY_SOURCE_SUBDIR).exists():
            raise OSError("originals still inside the work folder")  # copy without them
        shutil.move(str(old), str(candidate))
    except OSError:
        log.warning("intake folder could not be moved; copying instead", exc_info=True)
        try:
            shutil.copytree(old, candidate, dirs_exist_ok=True, ignore=keep_out)
        except (OSError, shutil.Error):
            log.warning("intake folder copy incomplete; missing files stay where they are", exc_info=True)
        if not candidate.is_dir():
            return prepared
    return _rewrite_paths(prepared, _mapper(old, candidate), candidate)


def _write_text_sync(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _is_added_material(path: Path, cwd: Path) -> bool:
    """True for a file of a '<stamp>_ek' folder: material the user added to the stored listing."""
    try:
        parts = path.resolve().relative_to(cwd.resolve()).parts
    except (ValueError, OSError):
        return False
    return len(parts) > 1 and parts[0].endswith(ADDED_DIR_SUFFIX)


class Pipeline:
    """Implements :class:`kelepir.core.context.PipelineProtocol` (plus job handlers for the queue)."""

    def __init__(self, ctx: AppContext, *, claude_binary: ClaudeBinary = None) -> None:
        self.ctx = ctx
        self.claude_binary = claude_binary
        self._engine: KeywordEngine | None = None
        self._engine_source: object | None = None
        self._availability_key: tuple[str, int] | None = None
        self._availability_map: dict[str, set[int]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._background: set[asyncio.Task[Any]] = set()
        # Photo downloads: one background worker, one listing (and one request) at a time.
        self.photos_enabled = True
        self._photo_queue: dict[int, None] = {}
        self._photo_worker: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ small helpers

    @property
    def db(self) -> Any:
        return self.ctx.db

    @property
    def settings(self) -> Any:
        return self.ctx.config.settings

    def keyword_engine(self) -> KeywordEngine:
        """The keyword engine, compiled once per keywords configuration object."""
        source = self.ctx.config.keywords
        if self._engine is None or self._engine_source is not source:
            self._engine = compile_keywords(source)
            self._engine_source = source
        return self._engine

    async def availability(self) -> AvailabilityFn | None:
        """TSB variant x model-year availability for generation decisions (cached per revision)."""
        try:
            rev = await tsb_mod.latest_rev(self.db)
        except Exception:  # noqa: BLE001 - valuation data is optional
            log.exception("TSB revision lookup failed")
            return None
        if rev is None:
            return None
        key = (rev, id(self.ctx.config.models))
        if self._availability_key != key:
            self._availability_map = await variant_availability(self.db, self.ctx.config.models, rev=rev)
            self._availability_key = key
        mapping = self._availability_map

        def available(family_key: str, variant_key: str | None, year: int) -> bool | None:
            if not variant_key:
                return None
            years = mapping.get(f"{family_key}.{variant_key}")
            if not years:  # no TSB evidence for this variant at all: unknown, never 'did not exist'
                return None
            return year in years

        return available

    def _lock(self, listing_id: int) -> asyncio.Lock:
        lock = self._locks.get(listing_id)
        if lock is None:
            lock = self._locks[listing_id] = asyncio.Lock()
        return lock

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def startup_cleanup(self) -> int:
        """One-off repair at app start: research cache rows keyed without a model identity
        ('-|engine|gearbox|-') served one car's research to other cars (robustness review 4)."""
        try:
            res = await self.db.execute("DELETE FROM model_research_cache WHERE key LIKE ?", ("-|%",))
        except Exception:  # noqa: BLE001 - a repair must never stop the start
            log.exception("research cache cleanup failed")
            return 0
        removed = int(getattr(res, "rowcount", 0) or 0)
        if removed:
            log.info("removed %d research cache rows without a model identity", removed)
        return removed

    async def aclose(self) -> None:
        """Wait briefly for background notification tasks (app shutdown); queued photo downloads
        are dropped (the stock job fills missing photos after the next start)."""
        worker, self._photo_worker = self._photo_worker, None
        self._photo_queue.clear()
        if worker is not None and not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        tasks = list(self._background)
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=5)
            for task in pending:
                task.cancel()

    def listing_dir(self, listing_id: int) -> Path:
        return self.ctx.config.paths.analiz_dir / str(int(listing_id))

    def photo_dir(self, listing_id: int) -> Path:
        """``data/foto/<listing_id>/`` (photos ``NN.jpg`` + thumbnails ``NN_k.jpg``)."""
        return self.ctx.config.paths.data_dir / PHOTO_SUBDIR / str(int(listing_id))

    def _intake_dir(self) -> Path:
        # A direct child of data/analiz (non-numeric name): retention prunes each intake folder by
        # age; once the listing is known the folder moves to data/analiz/<listing_id>/.
        stamp = f"{_stamp()}_{short_hash(str(now().timestamp()), length=6)}"
        return self.ctx.config.paths.analiz_dir / f"{INTAKE_PREFIX}{stamp}"

    def raw_listing_dir(self, listing_id: int, name: str) -> Path:
        """Where originals of one input of a listing live (``data/raw``: 14-day retention)."""
        return self.ctx.config.paths.raw_dir / RAW_LISTING_SUBDIR / str(int(listing_id)) / name

    def _stored(self, path: Path) -> str:
        return stored_path(path, self.ctx.config.paths.data_dir)

    def _resolved(self, value: Any) -> Path:
        return resolve_stored_path(value, self.ctx.config.paths.data_dir)

    # ------------------------------------------------------------------ PipelineProtocol

    async def process_input(self, raw: RawInput, *, deep: bool | None = None) -> ProcessResult:
        """Run user material through F1-F5 (and queue F6). ``deep=False`` skips F6 (CLI --hizli).

        Gözcü output (extension 1.2: result pages with ``Gözcü: evet``, ``gozcu-durum.json``) is not
        user material: it goes to :meth:`process_gozcu` (no intake copy, no EXTRACT)."""
        result = ProcessResult()
        if raw.listing_id is not None:
            return await self._process_followup(raw, result, deep=deep)
        kind = gozcu_kind(raw.files, raw.text)
        if kind is not None:
            return await self.process_gozcu(raw, kind=kind)
        prepared = await prepare_input(raw, workdir=self._intake_dir(), settings=self.settings)
        result.messages.extend(prepared.messages)
        if prepared.structured or raw.structured:
            result.messages.append("Eklenti (JSON) verisi bu sürümde ilan olarak okunmuyor; ekran görüntüsü gönderin.")

        raw_listings: list[RawListing] = []
        for link in prepared.fetchable_links:
            fetched = await self._fetch_corporate(link, result)
            if fetched is not None:
                raw_listings.append(fetched)
        # Extension results page ('Sayfa türü: liste'): its rows are row-level listings (like an
        # alert mail); the page text is not one listing and its screenshots need no EXTRACT.
        rows: list[RawListing] = list_capture_rows(prepared)
        if (prepared.needs_extract or prepared.images) and not rows:
            detail, rows = await self._extract(prepared, raw, result)
            if detail is not None:
                raw_listings.append(detail)
        elif prepared.raw_listing is not None and not rows:
            raw_listings.append(prepared.raw_listing)
        raw_listings = [rl for rl in raw_listings if _has_listing_data(rl)]

        if not raw_listings and not rows:
            self._no_listing_messages(prepared, raw, result)
            known = await self._known_marketplace_listing(prepared)
            parked = await self._park_originals(prepared)  # the pictures' final place first
            if known is not None:
                result.listing_ids.append(known)
            elif parked.images or parked.photos or result.errors:
                # U21 'Değerlendirilemeyenler': e.g. screenshots while Claude is unavailable.
                reason = "; ".join(result.errors) or next(
                    (m for m in reversed(result.messages) if "bulunamadı" in m or "okunamadı" in m),
                    "İlan bilgisi okunamadı.")
                await self._record_unevaluated(parked, raw, reason=reason)
            return result

        identity = prepared.marketplace_link
        single = len(raw_listings) == 1 and not rows
        for rl in raw_listings:
            if identity is not None and identity.listing_id and rl.source is ListingSource.USER:
                rl = rl.model_copy(update={"source": identity.source, "source_listing_id": identity.listing_id,
                                           "url": rl.url or identity.url})
            try:
                outcome = await self._process_listing(
                    rl,
                    user_sent=raw.user_submitted,
                    notify=True,
                    deep=deep is not False,
                    prepared=prepared if single else None,
                    note=raw.note if single else None,
                )
            except Exception as exc:  # noqa: BLE001 - report, keep the other listings
                log.exception("listing processing failed")
                result.errors.append(user_error("İlan işlenemedi", exc))
                continue
            self._collect(result, outcome, channel=raw.channel)
        if rows:
            await self._process_rows(rows, raw, result)
        if result.listing_ids and prepared.links:  # evaluated now: no longer 'Değerlendirilemeyenler'
            try:
                await unevaluated.resolve_links(self.db, [link.url for link in prepared.links])
            except Exception:  # noqa: BLE001 - bookkeeping only
                log.warning("could not update the unevaluated inputs", exc_info=True)
        await self._park_originals(prepared)
        return result

    async def _record_unevaluated(self, prepared: PreparedInput, raw: RawInput, *, reason: str,
                                  link: str | None = None) -> None:
        """Remember an input the app could not evaluate (U21 'Değerlendirilemeyenler': link + pictures)."""
        if link is None:
            marketplace = prepared.marketplace_link
            link = marketplace.url if marketplace is not None else next(
                (ln.url for ln in prepared.links if ln.url), None) or next(iter(raw.links), None)
        try:
            await unevaluated.record_unevaluated(
                self.db, channel=raw.channel.value, reason=reason, data_dir=self.ctx.config.paths.data_dir,
                link=link, files=[*prepared.images, *prepared.photos], at=raw.received_at)
        except Exception:  # noqa: BLE001 - bookkeeping must not hide the result
            log.warning("could not record the unevaluated input", exc_info=True)

    async def _park_originals(self, prepared: PreparedInput) -> PreparedInput:
        """Originals of an intake folder that was not attached to one listing (no listing found,
        result-list rows, several listings) go under data/raw too (14-day retention). Returns the
        input with its paths where the files are now."""
        workdir = Path(prepared.workdir)
        if not (workdir / LEGACY_SOURCE_SUBDIR).is_dir():
            return prepared
        target = self.ctx.config.paths.raw_dir / "gelen" / workdir.name
        try:
            return await asyncio.to_thread(_split_originals_sync, prepared, target)
        except Exception:  # noqa: BLE001 - housekeeping must not hide the result
            log.warning("could not move intake originals to the raw folder", exc_info=True)
            return prepared

    async def reevaluate(self, listing_id: int, *, reason: str = "") -> Evaluation | None:
        """Re-merge facts and recompute deterministically; publish when the category changed."""
        async with self._lock(listing_id):
            previous = await repo.latest_evaluation(self.db, listing_id)
            carried, stale = await self._ai_state(listing_id)
            res = await self._evaluate(listing_id, ai=carried)
        if res is None:
            return None
        listing, evaluation = res
        job_id = None
        if _ai_would_bind(stale, evaluation):
            job_id, _created = await self._maybe_deep(listing, evaluation,
                                                      user_sent=bool(listing.extra.get("user_sent")), stale=stale)
        if previous is None or previous.category != evaluation.category:
            await self._publish(listing, evaluation, previous=previous, deep_pending=job_id is not None)
        if reason:
            log.info("listing %s re-evaluated (%s): %s", listing_id, reason, evaluation.category)
        return evaluation

    async def request_user_ai(self, listing_id: int, *, category: Category | None = None) -> int | None:
        """U29: ANALYZE in lane U for a followed listing whose price moved / damage data changed
        (keyed by content: never a second job for the same material)."""
        return (await self._enqueue_deep_job(listing_id, lane=JobLane.U, requeue=False, category=category))[0]

    async def request_deep(self, listing_id: int, *, lane: JobLane = JobLane.U) -> int | None:
        """'Yeniden analiz': (re)queue an F6 ANALYZE job; returns the job id."""
        return await self._enqueue_deep(listing_id, lane=lane, requeue=True)

    async def add_user_note(self, listing_id: int, text: str) -> Evaluation | None:
        """Store a user/seller note as facts and re-evaluate (the caller shows the delta).

        The note is PII-scrubbed before parsing and storing (KVKK). When the note makes the last
        AI verdict stale and that verdict would have bound the result, a new ANALYZE is queued.
        """
        if await repo.get_listing(self.db, listing_id) is None:
            return None
        clean = scrub_pii(text)
        facts = facts_from_note(clean, source=note_source(clean), engine=self.keyword_engine())
        if not facts:
            return None
        await repo.add_facts(self.db, listing_id, facts)
        async with self._lock(listing_id):
            carried, stale = await self._ai_state(listing_id)
            res = await self._evaluate(listing_id, ai=carried, new_facts=facts)
        if res is None:
            return None
        _listing, evaluation = res
        if _ai_would_bind(stale, evaluation):
            await self._enqueue_deep(listing_id, lane=JobLane.U, requeue=False, category=evaluation.category)
        return evaluation

    # ------------------------------------------------------------------ automatic inputs

    async def process_raw_listings(self, listings: Sequence[RawListing], *, user_sent: bool = False) -> ProcessResult:
        """Corporate source runs and mail rows. Baseline listings (current stock) get a quiet
        quick verdict (no alert, no AI); while '/duraklat' is active verdicts are stored but not
        sent and no photo is downloaded."""
        result = ProcessResult()
        paused = await actions.is_paused(self.db)
        for rl in listings:
            try:
                outcome = await self._process_listing(rl, user_sent=user_sent, notify=not paused, deep=not paused,
                                                      photos=not paused)
            except Exception as exc:  # noqa: BLE001
                log.exception("raw listing processing failed")
                result.errors.append(user_error("İlan işlenemedi", exc))
                continue
            self._collect(result, outcome, channel=rl.channel)
        stored = len(result.listing_ids)
        baseline = 0 if user_sent else sum(1 for rl in listings if rl.extra.get("baseline"))
        shown = [e for e in result.evaluations if e.category is not None]
        parts = [f"{stored} ilan kaydedildi"]
        if baseline:
            parts.append(f"{baseline} mevcut stok ilanı sessizce değerlendirildi (temel kayıt: bildirim yok; "
                         "AI kararı sırayla gelir)")
        if result.evaluations:
            parts.append(f"{len(shown)} karar, {len(result.evaluations) - len(shown)} elendi")
        result.messages.append(", ".join(parts) + ".")
        return result

    async def process_mail(self, msg: EmailMessage) -> ProcessResult:
        """IMAP handler: route, parse rows (links never followed), evaluate row-level."""
        parsed = parse_mail(msg, observed_at=now())
        if parsed.kind is MailKind.FAVOURITE_REMOVED:
            marked = await self._mark_removed(parsed.refs)
            return ProcessResult(listing_ids=marked, messages=[f"{len(marked)} favori ilan yayından kalktı."])
        result = await self.process_raw_listings(parsed.rows) if parsed.rows else ProcessResult()
        if parsed.warning:
            await send_alert(self.ctx, "mail_truncated", parsed.warning)
        return result

    async def handle_mail(self, msg: EmailMessage) -> None:
        """``ImapWatcher`` handler signature."""
        await self.process_mail(msg)

    async def watch_report(self, raw: RawInput, result: ProcessResult) -> ProcessedInfo | None:
        """``FolderWatcher`` report provider: label, platform id and ``rapor.html``."""
        if not result.listing_ids:
            return None
        listing_id = result.listing_ids[0]
        listing = await repo.get_listing(self.db, listing_id)
        if listing is None:
            return None
        evaluation = await repo.latest_evaluation(self.db, listing_id)
        facts = await repo.get_facts(self.db, listing_id)
        ui = self.settings.ui
        html = report_html(listing, evaluation, settings=self.settings, facts=facts,
                           panel_url=f"http://{ui.host}:{ui.port}/ilan/{listing_id}")
        platform = listing.source_listing_id if listing.source is not ListingSource.USER else listing_id
        pdfs = []
        for att in await repo.list_attachments(self.db, listing_id):
            path = self._resolved(att["path"])
            if att["kind"] == ATT_REPORT_PDF and path.is_file():
                pdfs.append(path)
        return ProcessedInfo(label=listing.car_label, listing_id=platform, report_html=html, extra_files=pdfs)

    # ------------------------------------------------------------------ Gözcü (decisions.md U12)

    async def process_gozcu(self, raw: RawInput, *, kind: str | None = None) -> ProcessResult:
        """A Gözcü capture: status files update the Gözcü state (alerts in :mod:`kelepir.app.gozcu`);
        a result page's rows become row-level listings (:meth:`_gozcu_rows`). Nothing is fetched:
        row URLs and photo URLs are only parsed."""
        result = ProcessResult()
        kind = kind or gozcu_kind(raw.files, raw.text)
        for path in status_files(raw.files):
            await self._gozcu_status(path, raw, result)
        if kind in (KIND_LIST, KIND_DETAIL):
            page = parse_page_text(raw.text)
            site = site_key(page.site, page.url) if page is not None else None
            if page is not None and site in IGNORED_SITES:  # removed by the user (U20, U22)
                result.messages.append(f"Gözcü ({site}): bu site izlenmiyor (kullanıcı kaldırdı); yakalama yok sayıldı.")
            elif page is not None and kind == KIND_DETAIL:
                await self._gozcu_detail(raw, page, result)
            elif page is not None:
                await self._gozcu_rows(raw, page, result)
        return result

    async def _gozcu_detail(self, raw: RawInput, page: CapturePage, result: ProcessResult) -> None:
        """A listing page the Gözcü opened by itself (decisions.md U20, ``Gözcü detay: evet``): read like
        the user's own capture (page text, hidden damage sections, HASAR ŞEMASI, fields, photos, report
        links; no EXTRACT, no screenshots) but it is NOT user material: merged into the row listing it
        was opened from (same source + listing id, else the same URL), fully evaluated, the normal card
        policy applies (⏳ İnceleniyor -> ✅/⭐/📞 can become a card) and the automatic AI review is
        queued. Never fetches anything."""
        detail_raw = raw.model_copy(update={"channel": Channel.GOZCU, "note": None})
        prepared = await prepare_input(detail_raw, workdir=self._intake_dir(), settings=self.settings)
        site = site_key(page.site, page.url) or "bilinmiyor"
        rl = prepared.raw_listing
        has_report: bool | None = None
        if prepared.report_pdfs and rl is not None:
            # Report PDFs saved with the page are read now (D14) so the gate sees their findings; a
            # report that could not be read is no report evidence (U18: then 'ekspertiz raporu iste').
            detail, _rows = await self._extract(prepared.model_copy(update={"images": []}), detail_raw, result)
            rl = detail if detail is not None else rl
            has_report = any(isinstance(e, Mapping) and e.get("durum") == "okundu"
                             for e in rl.extra.get("rapor_okuma") or [])
        if rl is None or not _has_listing_data(rl):
            reason = "Gözcü ilan sayfasını açtı ama sayfa metninden ilan bilgisi okunamadı."
            result.errors.append(reason)
            parked = await self._park_originals(prepared)
            await self._record_unevaluated(parked, detail_raw, reason=reason, link=page.row_url or page.url)
            return
        existing, identity = await self._detail_target(page, rl)
        update: dict[str, Any] = {
            "visibility": Visibility.ALERT_ONLY,
            "channel": Channel.GOZCU,
            "row_level": False,
            "extra": {**rl.extra, "gozcu": True, "gozcu_detay": True,
                      "gozcu_detay_at": to_db(page.captured_at or raw.received_at),
                      # a detail read never makes a listing 'Mevcut stok', nor takes that away
                      "baseline": bool(existing.extra.get("baseline")) if existing is not None else False},
        }
        if existing is not None:
            update.update({"source": existing.source, "source_listing_id": existing.source_listing_id,
                           "url": rl.url or existing.url})
        elif identity is not None:  # keyed like the result rows, so a later row of it merges here
            update.update({"source": identity[0], "source_listing_id": identity[1]})
        rl = rl.model_copy(update=update)
        paused = await actions.is_paused(self.db)
        # U29: the answer to a link the user sent (token header or an open request of this listing):
        # the user asked about this car (user_sent: AI in lane U on the first read, his own card),
        # the reply and the follow-up notes come from kelepir.app.istek instead of the card policy.
        match: istek_app.Match | None = None
        before: dict[str, Any] = {}
        try:
            match = await istek_app.match_capture(self.db, page, rl, site=site, identity=identity,
                                                  existing=existing)
            if match is not None:
                before = match.request.snapshot or await istek_app.snapshot_for(
                    self.db, existing.id if existing is not None else None)
        except Exception:  # noqa: BLE001 - a request lookup must never lose the capture
            log.warning("Gözcü request lookup failed", exc_info=True)
            match = None
        # Documents the user sent with the link (panel 'Yeni analiz'): attached before the AI review.
        docs: istek_belgeler.PendingDocs | None = None
        if match is not None and match.first:
            try:
                docs = await istek_belgeler.get(self.db, match.request.id)
            except Exception:  # noqa: BLE001 - the capture itself must never be lost
                log.warning("pending documents of request %s unreadable", match.request.id, exc_info=True)
        if match is not None:
            notify, deep = False, match.first and docs is None
        else:
            notify, deep = not paused, not paused
        try:
            outcome = await self._process_listing(rl, user_sent=match is not None, notify=notify, deep=deep,
                                                  prepared=prepared, photos=False, has_report=has_report)
        except Exception as exc:  # noqa: BLE001 - report, keep the watcher going
            log.exception("Gözcü detail capture failed")
            result.errors.append(user_error("Gözcü ilan sayfası işlenemedi", exc))
            await self._park_originals(prepared)
            return
        if docs is not None and match is not None:
            try:
                outcome = await self._attach_request_docs(outcome, docs, result)
                await istek_belgeler.discard(self.db, match.request.id)
            except Exception as exc:  # noqa: BLE001 - the listing is stored; the documents stay waiting
                log.exception("documents of request %s could not be attached", match.request.id)
                result.errors.append(user_error("İstekle gönderilen belgeler eklenemedi", exc))
                if outcome.job_id is None and outcome.listing is not None and outcome.evaluation is not None:
                    job_id, created = await self._maybe_deep(outcome.listing, outcome.evaluation, user_sent=True)
                    outcome = dataclasses.replace(outcome, job_id=job_id, job_created=created)
        self._collect(result, outcome, channel=Channel.GOZCU)
        await self._park_originals(prepared)
        try:
            await gozcu_app.record_detail(self.ctx, site=site, received_at=raw.received_at,
                                          listing_id=outcome.listing_id,
                                          capture=Path(raw.files[0]).parent.name if raw.files else None)
        except Exception:  # noqa: BLE001 - bookkeeping only
            log.warning("Gözcü detail bookkeeping failed", exc_info=True)
        if match is not None:
            try:
                await istek_app.after_detail(self.ctx, match, listing=outcome.listing, evaluation=outcome.evaluation,
                                             job_id=outcome.job_id, before=before, pipeline=self)
            except Exception:  # noqa: BLE001 - the evaluation is stored; the reply is best effort
                log.exception("Gözcü request answer failed (request %s)", match.request.id)
            result.messages.append(f"Kullanıcı isteği No {match.request.id} cevaplandı.")
        label = vv.display_label(outcome.evaluation) if outcome.evaluation is not None else "karar yok"
        if outcome.evaluation is not None and outcome.evaluation.category is None:
            label = "elendi"
        elif outcome.evaluation is not None and vv.is_hidden(outcome.evaluation):
            label = "elendi (Elenenler)"
        car = outcome.listing.car_label if outcome.listing is not None else "ilan"
        merged = " (satırla birleşti)" if existing is not None else ""
        result.messages.append(f"Gözcü detay ({site_label(site)}): {car} okundu{merged} → {label}"
                               + (" (duraklatıldı: bildirim yok)" if paused else "") + ".")

    async def _detail_target(self, page: CapturePage, rl: RawListing
                             ) -> tuple[Listing | None, tuple[ListingSource, str] | None]:
        """``(row listing, row identity)`` of a Gözcü detail capture: the listing found by the row
        identity of the row URL / page URL (the same key the result rows got), by the parsed listing
        identity, then by the same URL; plus the row identity to key a new listing with."""
        identities: list[tuple[ListingSource, str]] = []
        for url in (page.row_url, page.url, rl.url):
            identity = row_identity(url)
            if identity is not None and identity not in identities:
                identities.append(identity)
        candidates = [(s.value, i) for s, i in identities]
        if rl.source_listing_id and (rl.source.value, rl.source_listing_id) not in candidates:
            candidates.append((rl.source.value, rl.source_listing_id))
        first = identities[0] if identities else None
        for source, ident in candidates:
            found = await repo.find_listing(self.db, source, ident)
            if found is not None:
                return found, first
        for url in dict.fromkeys(u for u in (page.row_url, page.url, rl.url) if u):
            value = await self.db.fetchval("SELECT id FROM listing WHERE url = ? ORDER BY id LIMIT 1", (url,))
            if value is not None:
                return await repo.get_listing(self.db, int(value)), first
        return None, first

    async def _gozcu_status(self, path: Path, raw: RawInput, result: ProcessResult) -> None:
        data = await asyncio.to_thread(read_json_file, Path(path))
        status = parse_status(data, received_at=raw.received_at) if data is not None else None
        if status is None:
            result.errors.append(f"{Path(path).name}: Gözcü durum dosyası okunamadı.")
            status = GozcuStatus(received_at=raw.received_at)  # still a sign of life (heartbeat)
        try:
            await gozcu_app.record_status(self.ctx, status)
        except Exception as exc:  # noqa: BLE001 - the watcher must keep going
            log.exception("Gözcü status could not be recorded")
            result.errors.append(user_error("Gözcü durumu kaydedilemedi", exc))
            return
        if status.request_results:  # U29: outcomes of the user's link requests
            try:
                await istek_app.apply_results(self.ctx, status)
            except Exception:  # noqa: BLE001 - the watcher must keep going
                log.exception("Gözcü request results could not be applied")
        if status.tabs:
            result.messages.append(status.summary_tr())

    async def _gozcu_rows(self, raw: RawInput, page: CapturePage, result: ProcessResult) -> None:
        """One Gözcü result page: every row is a row-level listing keyed by its URL (source from the
        URL host). New listings and price drops are evaluated and sent per the card policy; the
        rows of a tab's first scan ('Gözcü ilk tarama: evet') are evaluated quietly unless
        ``gozcu.notify_baseline``; a known listing without a material change only gets
        ``last_seen``; while '/duraklat' is active nothing is sent. ``rows.json``'s ``detail_queued``
        lands in the listing's extra (:func:`detail_queue_update`)."""
        files = [Path(p) for p in raw.files]
        items = await asyncio.to_thread(read_rows, files)
        if not page.list_lines and items:
            page = dataclasses.replace(page, list_lines=rows_json_lines(items))
        rows = list_raw_listings(page, observed_at=raw.received_at)
        photos = row_photos(rows, files, items)
        queued = row_detail_queued(rows, items)
        initial = page.gozcu_initial
        quiet_initial = initial and not self.settings.gozcu.notify_baseline
        paused = await actions.is_paused(self.db)
        counts: Counter[str] = Counter()
        touched: list[int] = []
        for row in rows:
            extra = {**row.extra, "gozcu": True}
            if initial:
                extra["gozcu_ilk_tarama"] = True
            key = row_key(row)
            row = row.model_copy(update={"extra": extra})
            try:
                change = await self._gozcu_row(row, photo=photos.get(key), queued=queued.get(key),
                                               quiet_initial=quiet_initial, paused=paused, touched=touched,
                                               result=result)
            except Exception as exc:  # noqa: BLE001 - one broken row must not lose the others
                log.exception("Gözcü row failed")
                result.errors.append(user_error("Gözcü satırı işlenemedi", exc))
                continue
            counts[change] += 1
        seen_at = page.captured_at or raw.received_at
        if touched:
            await repo.touch_listings_seen(self.db, touched, at=seen_at)
        site = site_key(page.site, page.url) or (rows[0].source.value if rows else "bilinmiyor")
        capture = Path(files[0]).parent.name if files else None
        try:
            await gozcu_app.record_capture(self.ctx, site=site, received_at=raw.received_at,
                                           reported_at=page.captured_at, rows=len(rows), new=counts["new"],
                                           drops=counts["drop"], capture=capture, initial=initial)
        except Exception as exc:  # noqa: BLE001
            log.exception("Gözcü capture could not be recorded")
            result.errors.append(user_error("Gözcü yakalaması kaydedilemedi", exc))
        text = (f"Gözcü ({site_label(site)}): {len(rows)} satır — {counts['new']} yeni, "
                f"{counts['drop']} fiyatı düşen, {counts['changed']} değişen, {counts['same']} aynı")
        if quiet_initial:
            text += " (ilk tarama: sessizce değerlendirildi, bildirim yok)"
        elif paused:
            text += " (duraklatıldı: bildirim yok)"
        result.messages.append(text + ".")

    async def _gozcu_row(self, row: RawListing, *, photo: Path | None, quiet_initial: bool, paused: bool,
                         touched: list[int], result: ProcessResult, queued: bool | None = None) -> str:
        """One Gözcü row; returns 'new' | 'drop' | 'changed' | 'same' (see :func:`gozcu_change`).
        ``queued``: the row's rows.json ``detail_queued`` (None = unknown)."""
        existing = (await repo.find_listing(self.db, row.source.value, row.source_listing_id)
                    if row.source_listing_id else None)
        change = "new" if existing is None else gozcu_change(existing, row, self.settings)
        queue = detail_queue_update(queued, existing.extra if existing is not None else None,
                                    first_seen=existing.first_seen if existing is not None else None,
                                    at=row.observed_at or now())
        if existing is not None and existing.id is not None and change == "same":
            touched.append(existing.id)
            result.listing_ids.append(existing.id)
            update: dict[str, Any] = dict(queue)
            if existing.extra.get("removed_at"):
                update["removed_at"] = None  # listed again
            if update:
                await self._set_extra(existing, update)
            if queue.get(DETAIL_QUEUED_KEY) is False:  # no listing page is coming: leave ⏳
                await self._leave_detail_queue(existing.id, paused=paused)
            if photo is not None:
                await self._store_row_photo(existing.id, photo, only_shown=True)
            return change
        if existing is None:
            baseline = quiet_initial  # a tab's first scan: the listings that were already online
        else:  # a price drop is news, other changes keep the listing's stock flag
            baseline = bool(existing.extra.get("baseline")) if quiet_initial or change == "changed" else False
        row = row.model_copy(update={"extra": {**row.extra, "baseline": baseline, **queue}})
        notify = not paused and not quiet_initial and change in ("new", "drop")
        outcome = await self._process_listing(row, user_sent=False, notify=notify, deep=False, photos=False,
                                              row_photo=photo)
        self._collect(result, outcome, channel=row.channel)
        return change

    async def _leave_detail_queue(self, listing_id: int, *, paused: bool | None = None,
                                  expired_at: datetime | None = None) -> Evaluation | None:
        """A row-level listing whose listing page is not coming (``detail_queued`` False): while it is
        still ⏳ İnceleniyor it is re-evaluated, so the rules give their visible row-level verdict; a
        Telegram card only when the card policy gives one for that verdict (none while '/duraklat' is
        active). ``expired_at``: first end a queue wait that is over at that moment (still queued,
        still row level, :func:`detail_queue_expired`; else nothing happens). Returns the new
        evaluation (None when nothing was to do)."""
        async with self._lock(listing_id):
            if expired_at is not None:
                listing = await repo.get_listing(self.db, listing_id)
                if listing is None or listing.extra.get(DETAIL_QUEUED_KEY) is not True \
                        or listing.extra.get("detail_known") \
                        or not detail_queue_expired(listing.extra, first_seen=listing.first_seen, at=expired_at):
                    return None
                await self._set_extra(listing, {DETAIL_QUEUED_KEY: False})
            previous = await repo.latest_evaluation(self.db, listing_id)
            if previous is None or not vv.is_pending(previous):
                return None
            carried, _stale = await self._ai_state(listing_id)
            res = await self._evaluate(listing_id, ai=carried)
        if res is None:
            return None
        listing, evaluation = res
        if paused is None:
            paused = await actions.is_paused(self.db)
        if not paused:
            await self._publish(listing, evaluation, previous=previous)
        return evaluation

    async def expire_detail_queue(self, *, at: datetime | None = None) -> list[int]:
        """Gözcü rows queued for their listing page (``detail_queued`` True) whose 'Gözcü detay' capture
        did not come within :data:`DETAIL_QUEUE_TTL` (the extension drops a queue entry after 24 h):
        ``detail_queued`` becomes False and the listing leaves ⏳ İnceleniyor
        (:meth:`_leave_detail_queue`). Scheduler job; returns the listing ids whose wait ended."""
        at = to_tr(at or now())
        rows = await self.db.fetchall(
            "SELECT id FROM listing WHERE json_extract(extra_json, '$.detail_queued') = 1 "
            "AND COALESCE(json_extract(extra_json, '$.detail_known'), 0) = 0 "
            "AND COALESCE(json_extract(extra_json, '$.detail_queued_at'), first_seen) <= ? ORDER BY id",
            (to_db(at - DETAIL_QUEUE_TTL),))
        ended: list[int] = []
        paused = await actions.is_paused(self.db)
        for row in rows:
            listing_id = int(row["id"])
            try:
                await self._leave_detail_queue(listing_id, paused=paused, expired_at=at)
            except Exception:  # noqa: BLE001 - one broken listing must not stop the others
                log.exception("detail queue expiry failed for listing %s", listing_id)
                continue
            ended.append(listing_id)
        if ended:
            log.info("Gözcü detail queue: the wait of %d row listing(s) for their page is over", len(ended))
        return ended

    # ------------------------------------------------------------------ current stock

    async def stock_listing_ids(self, *, source: str | None = None, limit: int | None = None) -> list[int]:
        """Stored corporate listings (still online) that never got an evaluation, oldest first."""
        sources = [str(source)] if source else list(CORPORATE_SOURCE_VALUES)
        marks = ", ".join("?" for _ in sources)
        sql = (f"SELECT l.id FROM listing l WHERE l.source IN ({marks}) "
               "AND NOT EXISTS (SELECT 1 FROM evaluation e WHERE e.listing_id = l.id) "
               "AND json_extract(l.extra_json, '$.removed_at') IS NULL ORDER BY l.id")
        params: list[Any] = list(sources)
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))
        return [int(r["id"]) for r in await self.db.fetchall(sql, params)]

    async def evaluate_stock(
        self,
        *,
        source: str | None = None,
        limit: int | None = None,
        photos: bool = True,
        progress: Callable[[int, int], None] | None = None,
    ) -> StockSummary:
        """Quiet quick verdict (F1-F5; no alert) for stored corporate listings that never got an
        evaluation: the current stock of a baseline crawl, also listings stored by older versions.
        Idempotent (only listings without any evaluation); user-sent ones still get F6, and (U24)
        every shown one gets its automatic AI decision queued in lane A (``deep_jobs``).
        ``progress(done, total)`` is called after each listing (CLI output)."""
        ids = await self.stock_listing_ids(source=source, limit=limit)
        summary = StockSummary(total=len(ids))
        for index, listing_id in enumerate(ids, start=1):
            try:
                outcome = await self._quiet_evaluate(listing_id, photos=photos)
            except Exception:  # noqa: BLE001 - one broken row must not stop the stock run
                log.exception("current stock: listing %s could not be evaluated", listing_id)
                summary.errors += 1
            else:
                if outcome is not None:
                    listing, evaluation, job_id = outcome
                    summary.add(evaluation)
                    summary.listing_ids.append(listing_id)
                    summary.deep_jobs += 1 if job_id is not None else 0
                    if photos and evaluation.category is not None and self._has_photo_urls(listing):
                        summary.photo_listing_ids.append(listing_id)
            if progress is not None:
                progress(index, len(ids))
        if summary.total:
            log.info("%s", summary.message())
        return summary

    async def _quiet_evaluate(self, listing_id: int, *, photos: bool) -> tuple[Listing, Evaluation, int | None] | None:
        async with self._lock(listing_id):
            if await repo.latest_evaluation(self.db, listing_id) is not None:
                return None  # evaluated meanwhile (idempotent)
            stored = await repo.get_listing(self.db, listing_id)
            if stored is None:
                return None
            carried, _stale = await self._ai_state(listing_id)
            # 'Mevcut stok' marker for everything but the user's own listings
            res = await self._evaluate(listing_id, ai=carried, quiet=not stored.extra.get("user_sent"))
        if res is None:
            return None
        listing, evaluation = res
        # spec 0: user-sent listings always get F6; U24: the stock's AI decision is queued in lane A
        job_id, _created = await self._maybe_deep(listing, evaluation, user_sent=bool(listing.extra.get("user_sent")))
        if photos and evaluation.category is not None and self._has_photo_urls(listing):
            self.schedule_photos(listing_id)
        return listing, evaluation, job_id

    async def all_listing_ids(self, *, source: str | None = None, limit: int | None = None) -> list[int]:
        """Every stored listing (oldest first; the Gözcü sites the user removed are left out)."""
        removed = sorted(IGNORED_SITES)
        sql = f"SELECT id FROM listing WHERE source NOT IN ({', '.join('?' for _ in removed)})"
        params: list[Any] = list(removed)
        if source:
            sql += " AND source = ?"
            params.append(str(source))
        sql += " ORDER BY id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))
        return [int(r["id"]) for r in await self.db.fetchall(sql, params)]

    async def reevaluate_all(
        self,
        *,
        source: str | None = None,
        limit: int | None = None,
        progress: Callable[[int, int], None] | None = None,
        queue_ai: bool = False,
    ) -> ReevalSummary:
        """Re-evaluate every stored listing with the current rules, silently (``stok-degerlendir
        --hepsi``, run after a deploy to clean the database): no Telegram card, no photo download; the
        AI verdict of a deep analysis stays in force while its basis is unchanged. ``queue_ai`` (U24):
        every shown, detail-known listing without an AI decision gets its ANALYZE queued in lane A
        (throttled by the daily cap and the U24 priority; hidden listings never). Idempotent: a listing
        whose newest evaluation already says the same gets no new row. ``progress(done, total)`` is
        called after each listing."""
        ids = await self.all_listing_ids(source=source, limit=limit)
        summary = ReevalSummary(total=len(ids))
        for index, listing_id in enumerate(ids, start=1):
            try:
                async with self._lock(listing_id):
                    previous = await repo.latest_evaluation(self.db, listing_id)
                    carried, stale = await self._ai_state(listing_id)
                    res = await self._evaluate(listing_id, ai=carried, silent=True, skip_unchanged=True)
                if queue_ai and res is not None:
                    job_id, created = await self._maybe_deep(res[0], res[1], user_sent=False, stale=stale)
                    summary.ai_jobs += 1 if job_id is not None and created else 0
            except Exception:  # noqa: BLE001 - one broken listing must not stop the run
                log.exception("re-evaluation of listing %s failed", listing_id)
                summary.errors += 1
            else:
                if res is not None:
                    listing, evaluation = res
                    saved = previous is None or evaluation.id != previous.id
                    summary.add(listing, previous, evaluation, saved=saved)
            if progress is not None:
                progress(index, len(ids))
        if summary.total:
            log.info("%s", summary.message())
        return summary

    async def apply_source_scope(self, *, source: str | None = None) -> dict[str, int]:
        """U33: the ``show_all`` / ``out_of_scope`` flags of stored listings follow the settings
        (``sources.<name>.makes`` / ``show_all``; e.g. Intercity listings of other makes stored before
        the setting leave every list, without deleting them). A listing whose ``show_all`` changed is
        re-evaluated quietly (its F1/F2 are notes now, or filters again) and, as usual, queued for
        the AI. Cheap: one query per source; only changed listings are loaded. Returns counts."""
        settings = self.settings
        changed = reevaluated = 0
        for name in scoped_source_names(settings):
            if source is not None and name != source:
                continue
            rows = await self.db.fetchall(
                "SELECT id, make, json_extract(extra_json, '$.user_sent') AS user_sent, "
                f"json_extract(extra_json, '$.{vv.SHOW_ALL_KEY}') AS show_all, "
                f"json_extract(extra_json, '$.{vv.OUT_OF_SCOPE_KEY}') AS out_of_scope FROM listing WHERE source = ?",
                (name,))
            for row in rows:
                flags = scope_flags(settings, ListingSource(name), row["make"], user_sent=bool(row["user_sent"]))
                current = {vv.SHOW_ALL_KEY: True if row["show_all"] in (1, True, "1", "true") else None,
                           vv.OUT_OF_SCOPE_KEY: True if row["out_of_scope"] in (1, True, "1", "true") else None}
                if current == flags:
                    continue
                listing_id = int(row["id"])
                listing = await repo.get_listing(self.db, listing_id)
                if listing is None:
                    continue
                await self._set_extra(listing, flags)
                changed += 1
                if current[vv.SHOW_ALL_KEY] == flags[vv.SHOW_ALL_KEY] \
                        or await repo.latest_evaluation(self.db, listing_id) is None:
                    continue
                try:
                    async with self._lock(listing_id):
                        res = await self._evaluate(listing_id, quiet=True)
                    if res is not None:
                        reevaluated += 1
                        if not await actions.is_paused(self.db):
                            await self._maybe_deep(res[0], res[1], user_sent=False)
                except Exception:  # noqa: BLE001 - one listing must not stop the others
                    log.exception("listing %s could not be re-evaluated after a scope change", listing_id)
        if changed:
            log.info("source scope (U33): %d listing(s) re-flagged, %d re-evaluated", changed, reevaluated)
        return {"changed": changed, "reevaluated": reevaluated}

    async def mark_removed_urls(self, source: str, urls: Sequence[str]) -> list[int]:
        """Listings whose detail URL left the source's inventory (sitemap removal, 404/410): their
        ``extra.removed_at`` is set so the panel can leave them out of the current stock; seeing
        the listing again clears it (:meth:`_ingest`). Returns the newly marked listing ids."""
        unique = list(dict.fromkeys(u for u in urls if u))
        found: list[int] = []
        for start in range(0, len(unique), _SQL_CHUNK):
            chunk = unique[start:start + _SQL_CHUNK]
            marks = ", ".join("?" for _ in chunk)
            rows = await self.db.fetchall(
                f"SELECT DISTINCT listing_id FROM source_url WHERE source = ? AND listing_id IS NOT NULL "
                f"AND url IN ({marks})", [str(source), *chunk])
            found.extend(int(r["listing_id"]) for r in rows)
        stamp = to_db(now())
        marked: list[int] = []
        for listing_id in dict.fromkeys(found):
            listing = await repo.get_listing(self.db, listing_id)
            if listing is None or listing.extra.get("removed_at"):
                continue
            await self._set_extra(listing, {"removed_at": stamp})
            marked.append(listing_id)
        if marked:
            log.info("%s: %d listing(s) left the inventory", source, len(marked))
        return marked

    # ------------------------------------------------------------------ photos

    @staticmethod
    def _has_photo_urls(listing: Listing) -> bool:
        return listing.source.is_corporate and bool(photo_urls(listing.extra, limit=1))

    @property
    def photos_pending(self) -> int:
        """Listings waiting for the photo worker."""
        return len(self._photo_queue)

    def schedule_photos(self, listing_id: int) -> bool:
        """Queue a listing for the background photo worker (one listing and one request at a
        time; the guarded client adds the per-host pause). False when already queued or off."""
        if not self.photos_enabled or int(listing_id) in self._photo_queue:
            return False
        self._photo_queue[int(listing_id)] = None
        if self._photo_worker is None or self._photo_worker.done():
            self._photo_worker = asyncio.ensure_future(self._photo_loop())
        return True

    async def _photo_loop(self) -> None:
        while self._photo_queue:
            listing_id = next(iter(self._photo_queue))
            try:
                await self.fetch_photos(listing_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - photos are optional
                log.warning("photo download failed for listing %s", listing_id, exc_info=True)
            finally:
                self._photo_queue.pop(listing_id, None)

    async def drain_photos(self, *, timeout: float | None = None) -> bool:
        """Wait for the queued photo downloads (the CLI before it exits); False on timeout."""
        worker = self._photo_worker
        if worker is None or worker.done():
            return True
        try:
            await asyncio.wait_for(asyncio.shield(worker), timeout)
        except TimeoutError:
            return False
        return True

    async def queue_missing_photos(self, *, limit: int = 100) -> list[int]:
        """Corporate listings in the panel (passed F1-F4, still online) whose photos were never
        fetched (e.g. downloads dropped at shutdown): queued for the worker."""
        marks = ", ".join("?" for _ in CORPORATE_SOURCE_VALUES)
        rows = await self.db.fetchall(
            "SELECT l.id FROM listing l JOIN evaluation e ON e.id = (SELECT e2.id FROM evaluation e2 "
            "WHERE e2.listing_id = l.id ORDER BY e2.created_at DESC, e2.id DESC LIMIT 1) "
            f"WHERE e.category IS NOT NULL AND l.source IN ({marks}) "
            "AND json_extract(l.extra_json, '$.removed_at') IS NULL "
            "AND json_extract(l.extra_json, '$.photos_checked_at') IS NULL "
            "AND (json_extract(l.extra_json, '$.photos') IS NOT NULL "
            "OR json_extract(l.extra_json, '$.photo_urls') IS NOT NULL) "
            "AND NOT EXISTS (SELECT 1 FROM attachment a WHERE a.listing_id = l.id AND a.kind = ?) "
            "ORDER BY e.created_at DESC LIMIT ?",
            [*CORPORATE_SOURCE_VALUES, ATT_PHOTO, max(0, int(limit))],
        )
        ids = [int(r["id"]) for r in rows]
        for listing_id in ids:
            self.schedule_photos(listing_id)
        return ids

    async def fetch_photos(self, listing_id: int, *, limit: int = MAX_CORPORATE_PHOTOS) -> int:
        """Download the main photo and up to 3 more of a corporate listing from the URLs its
        source stored: allowed hosts only, guarded client, no request during a bot-challenge
        back-off (a new challenge starts one). Idempotent: stored photos are not fetched again.
        Returns the number of new photos."""
        listing = await repo.get_listing(self.db, listing_id)
        if listing is None or not listing.source.is_corporate:
            return 0
        wanted = max(1, min(int(limit), MAX_CORPORATE_PHOTOS))
        urls = photo_urls(listing.extra, limit=wanted)
        if not urls:
            return 0
        attachments = await repo.list_attachments(self.db, listing_id)
        folder = self.photo_dir(listing_id)
        stored_names = {path.name for path in (self._resolved(a["path"]) for a in attachments
                                               if a["kind"] == ATT_PHOTO) if path.parent == folder}
        todo = [(index, url) for index, url in enumerate(urls, start=1) if photo_name(index) not in stored_names]
        name = listing.source.value
        if todo and await blocked_until(self.db, name) is not None:
            return 0  # the site showed a bot challenge: not a single request until the back-off ends
        source: Any = None
        if todo:
            try:
                source = build_source(listing.source, self.settings)
            except Exception:  # noqa: BLE001 - unknown/unregistered source: no photos
                log.warning("photos: no source adapter for %s", name, exc_info=True)
                return 0
        known = {str(a["sha256"]) for a in attachments}
        stored = 0
        for index, url in todo:
            if not photo_host_allowed(url, source):
                log.info("photo %d of listing %s skipped: host not allowed for %s", index, listing_id, name)
                continue
            try:
                data = await download_photo(self.ctx.http, url, source_name=name)
            except SourceBlockedError as exc:
                until = await record_block(self.db, name, exc)
                log.warning("%s (photo); next request after %s", exc.message, to_db(until))
                return stored  # not marked as checked: retried after the back-off
            except ForbiddenDomainError:
                continue
            except (httpx.HTTPError, OSError) as exc:
                log.info("photo %d of listing %s not downloaded (%s)", index, listing_id, type(exc).__name__)
                continue
            if data is not None and await self._store_photo(listing_id, index, data, known):
                stored += 1
        if wanted >= MAX_CORPORATE_PHOTOS:
            fresh = await repo.get_listing(self.db, listing_id)
            if fresh is not None and not fresh.extra.get("photos_checked_at"):
                await self._set_extra(fresh, {"photos_checked_at": to_db(now())})
        return stored

    async def _main_photo_now(self, listing_id: int) -> None:
        """Fetch only the main photo before a Telegram verdict (bounded wait; failures ignored)."""
        try:
            await asyncio.wait_for(self.fetch_photos(listing_id, limit=1), MAIN_PHOTO_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - the verdict goes out without a photo
            log.info("main photo of listing %s not fetched in time", listing_id, exc_info=True)

    async def _store_photo(self, listing_id: int, index: int, data: bytes, known: set[str], *,
                           min_side: int = MIN_PHOTO_SIDE) -> bool:
        """Re-encode (metadata dropped) and store ``NN.jpg`` + ``NN_k.jpg``; register both."""
        try:
            full, thumb = await asyncio.to_thread(encode_photo, data, min_side=min_side)
        except ValueError:
            return False
        digest = hashlib.sha256(full).hexdigest()
        if digest in known:
            return False
        try:
            full_path, thumb_path = await asyncio.to_thread(write_photo_files, self.photo_dir(listing_id), index,
                                                            full, thumb)
        except OSError:
            log.warning("photo of listing %s could not be written", listing_id, exc_info=True)
            return False
        await repo.add_attachment(self.db, listing_id, kind=ATT_PHOTO, path=self._stored(full_path), sha256=digest)
        await repo.add_attachment(self.db, listing_id, kind=ATT_PHOTO_THUMB, path=self._stored(thumb_path),
                                  sha256=hashlib.sha256(thumb).hexdigest())
        known.add(digest)
        return True

    async def _store_capture_photos(self, listing_id: int, prepared: PreparedInput) -> int:
        """The car photos of an extension capture (``foto-NN``) as ``photo`` attachments, numbered
        after the photos the listing already has (a repeated capture adds no duplicates). The Gözcü's
        page screenshots (foto-91 / foto-92) are AI material only, never a gallery photo or the
        listing's thumbnail (round 5; they stay listed among the listing's files)."""
        paths = [p for p in capture_photo_paths(prepared)
                 if p.is_file() and not is_page_screenshot(p)][:MAX_CAPTURE_PHOTOS]
        if not paths:
            return 0
        attachments = await repo.list_attachments(self.db, listing_id)
        have = [a for a in attachments if a["kind"] == ATT_PHOTO]
        if len(have) >= MAX_LISTING_PHOTOS:
            return 0
        known = {str(a["sha256"]) for a in attachments}
        used = await asyncio.to_thread(existing_indices, self.photo_dir(listing_id))
        used |= {i for i in (photo_index(str(a["path"])) for a in have) if i is not None}
        # A Gözcü row thumbnail (photo 99) never pushes the listing's own gallery behind it: the
        # capture photos start at 01 and become the main photo.
        next_index = max((i for i in used if i != ROW_PHOTO_INDEX), default=0) + 1
        stored = 0
        for path in paths:
            if len(have) + stored >= MAX_LISTING_PHOTOS:
                break
            try:
                data = await asyncio.to_thread(path.read_bytes)
            except OSError:
                continue
            if await self._store_photo(listing_id, next_index, data, known):
                stored += 1
                next_index += 1
        return stored

    async def _store_row_photo(self, listing_id: int, path: Path, *, only_shown: bool = False) -> bool:
        """A Gözcü row photo (``foto-<id>``, the result page's thumbnail) as the listing's photo 99,
        only while the listing has no photo yet (one picture is enough for a row; a capture of the
        listing page later adds its gallery as 01, 02 ...). ``only_shown``: only for a listing whose
        latest verdict passed F1-F4 (filtered cars get no photo). Never raises."""
        try:
            attachments = await repo.list_attachments(self.db, listing_id)
            if any(a["kind"] == ATT_PHOTO for a in attachments):
                return False
            if only_shown:
                latest = await repo.latest_evaluation(self.db, listing_id)
                if latest is None or latest.category is None:
                    return False
            data = await asyncio.to_thread(Path(path).read_bytes)
            known = {str(a["sha256"]) for a in attachments}
            return await self._store_photo(listing_id, ROW_PHOTO_INDEX, data, known, min_side=ROW_PHOTO_MIN_SIDE)
        except Exception:  # noqa: BLE001 - photos are for display; never lose the listing over one
            log.warning("Gözcü row photo of listing %s could not be stored", listing_id, exc_info=True)
            return False

    # ------------------------------------------------------------------ deep job (F6)

    async def handle_analyze(self, job: Job) -> dict[str, Any]:
        """JobRunner handler for ANALYZE: claude -> facts -> deterministic recompute -> reply."""
        listing_id = job.listing_id
        if listing_id is None:
            return {"skipped": "ilan yok"}
        listing = await repo.get_listing(self.db, listing_id)
        if listing is None:
            return {"skipped": "ilan bulunamadı"}
        settings = self.settings
        provider = get_provider(self.ctx, binary=self.claude_binary, settings=settings)  # profile ai.provider
        if not provider.enabled:  # 'none': rules only; a listing waiting for the AI gets the rule verdict
            await self.ai_fallback(listing_id)
            return {"skipped": AI_DISABLED_TEXT, "provider": provider.name}
        facts = await repo.get_facts(self.db, listing_id)
        sheet = merge_facts(facts)
        basis = _ai_basis_of(listing, facts)  # the state this ANALYZE judges (rules-spec M4)
        quick = await repo.latest_evaluation(self.db, listing_id)
        match = match_model(listing, self.ctx.config.models, availability=await self.availability(),
                            current_year=now().year)
        family = research_family(listing)
        key = (research_key(family, listing.engine_text, listing.gearbox_class.value, match.generation)
               if family else None)  # no model identity -> no shared cache entry (robustness 4)
        research = await get_research(self.db, key, ttl_days=settings.claude.research_cache_ttl_days) if key else None
        material = await self._material(listing)
        notes = [scrub_pii(str(f.value)) for f in facts if f.field == FactField.NOTE.value and isinstance(f.value, str)]
        previous = None
        if material.added_files or material.added_texts:  # the user added documents: review the earlier analysis
            previous = previous_analysis_summary(await repo.latest_evaluation(self.db, listing_id, stage=Stage.DEEP))
        request = build_analyze_request(
            cwd=material.cwd,
            settings=settings,
            listing=listing,
            facts=sheet,
            evaluation=quick,
            files=material.files,
            texts=material.texts,
            notes=notes,
            research=research,
            user_sent=bool(listing.extra.get("user_sent")),
            added_texts=material.added_texts,
            added_files=material.added_files,
            previous=previous,
            fewer_images=job_wants_fewer_images(job),
            knowledge=model_knowledge(self.ctx.config.models, match.family_key or listing.family_key,
                                      match.variant_key),
        )
        request = await self._profiled_request(request)
        claude_result = await provider.analyze(request)  # claude_cli = claude_cli.run_claude, unchanged
        output = claude_result.structured_output or {}
        allowed = {FactSource.LISTING}
        if material.files:
            allowed.add(FactSource.PHOTO)
        if material.has_report:
            allowed.add(FactSource.REPORT)
        if notes:
            allowed.update({FactSource.USER, FactSource.SELLER_PHONE})
        proposed = facts_from_analyze(output, allowed_sources=allowed)
        admitted = [self._admissible_ai_fact(f) for f in proposed]
        neutralized = sum(1 for orig, new in zip(proposed, admitted, strict=True) if new is not orig)
        ai_facts = mark_ai_facts(f for f in admitted if f is not None)
        ai_category, ai_reasons = ai_verdict_from_analyze(output)
        quick_extra = quick.scores.extra if quick is not None else {}
        budget = quick_extra.get("budget") if isinstance(quick_extra.get("budget"), int) \
            else settings.price.budget_after_negotiation  # U19: a favourite's own ceiling
        report = report_from_analyze(output, budget=budget)
        decision = ai_decision_from_analyze(output, budget=budget)  # U24: the AI decides
        if key is not None and research is None:
            await self._store_research(key, report.get("model_arastirmasi"))
        await repo.add_facts(self.db, listing_id, ai_facts)
        async with self._lock(listing_id):
            previous = await repo.latest_evaluation(self.db, listing_id)
            res = await self._evaluate(listing_id, stage=Stage.DEEP,
                                       ai=AiVerdict(ai_category, ai_reasons, report, decision),
                                       new_facts=ai_facts, ai_basis=basis)
        if res is None:
            return {"skipped": "ilan bulunamadı"}
        new_listing, evaluation = res
        user_sent = bool(new_listing.extra.get("user_sent"))
        if user_sent or not new_listing.extra.get("baseline"):
            if evaluation.category is None and previous is not None and previous.category is not None:
                # Shown before, filtered now (e.g. the AI found an LPG cue): tell the user once about
                # his own listing; an automatic listing's card is not corrected any more (D17).
                if user_sent or (ALINMAZ_FOLLOW_UP and had_card(previous)):
                    await send_text(self.ctx, "🔎 Derin analiz: " + escape_html(filtered_text(new_listing, evaluation)),
                                    key=f"deep_filtered:{listing_id}:{evaluation.id}", silent=True)
            elif user_sent or previous is None or previous.category != evaluation.category \
                    or rv.is_ai_pending(previous) or rv.is_ai_outage(previous):
                # The user waits for the final verdict of his own listing; an automatic listing's deep
                # result is sent when it is the AI's first decision (U24: the card policy then sends
                # AI ALINIR loud and a strong/favourite AI ARA silent) or changes the category
                # (decisions.md U13: simple cards, the full analysis comes with the 'Detay' button).
                if self._will_publish(new_listing, evaluation, previous) and self._has_photo_urls(new_listing) \
                        and await self.main_photo(listing_id) is None:
                    await self._main_photo_now(listing_id)  # U24: the first card often comes now
                await self._publish(new_listing, evaluation, previous=previous)
        return {
            "evaluation_id": evaluation.id,
            "category": evaluation.category.value if evaluation.category else None,
            "ai_category": ai_category.value if ai_category else None,
            "ai_verdict": decision.get("verdict") if decision else None,
            "facts": len(ai_facts),
            "facts_neutralized": neutralized,
            "research_cached": research is not None,
            "usage": claude_result.usage_summary(),
            "num_turns": claude_result.num_turns,
            "cost_usd": claude_result.total_cost_usd,
            "schema_errors": claude_result.schema_errors[:5],
            "provider": claude_result.provider,
            "model": claude_result.model,
        }

    def job_handlers(self) -> dict[JobKind, Callable[[Job], Awaitable[dict[str, Any]]]]:
        """Handlers this pipeline provides to :class:`kelepir.ai.queue.JobRunner`."""
        return {JobKind.ANALYZE: self.handle_analyze}

    # ------------------------------------------------------------------ U24 AI outage fallback

    async def handle_job_failed(self, job: Job) -> None:
        """JobRunner ``on_failed``: an ANALYZE that will not run again. The listing stays '📞 ARA ·
        🤖 AI yapılamadı' (never ❌ for its price); a rule-clear ✅ becomes ✅ and gets its card (U24)."""
        if JobKind(job.kind) is not JobKind.ANALYZE or job.listing_id is None:
            return
        await self.ai_fallback(job.listing_id)

    async def ai_fallback(self, listing_id: int) -> Evaluation | None:
        """Re-evaluate a listing still waiting for its AI decision while the AI cannot run (outage):
        the rules then show a rule-clear ✅ (decision row 6) as ✅ and the card policy sends it.
        Returns the new evaluation (None when nothing was to do)."""
        async with self._lock(listing_id):
            previous = await repo.latest_evaluation(self.db, listing_id)
            if previous is None or not rv.is_ai_pending(previous):
                return None
            carried, _stale = await self._ai_state(listing_id)
            res = await self._evaluate(listing_id, ai=carried)
        if res is None:
            return None
        listing, evaluation = res
        if evaluation.category != previous.category and not await actions.is_paused(self.db):
            await self._publish(listing, evaluation, previous=previous)
        return evaluation

    async def ai_outage_fallback(self, *, limit: int = 100) -> list[int]:
        """Usage limit / login problem (the queue's alert): every listing waiting for its AI decision
        whose rules alone say ✅ (decision row 6) is shown as ✅ now and gets its card (U24 outage rule);
        the others stay '📞 ARA · 🤖 AI bekleniyor'. Returns the listing ids that changed."""
        rows = await self.db.fetchall(
            "SELECT l.id AS id FROM listing l JOIN evaluation e ON e.id = (SELECT e2.id FROM evaluation e2 "
            "WHERE e2.listing_id = l.id ORDER BY e2.created_at DESC, e2.id DESC LIMIT 1) "
            "WHERE e.rule_row = 6 AND json_extract(e.scores_json, '$.extra.ai_pending') = 1 "
            "AND COALESCE(json_extract(l.extra_json, '$.baseline'), 0) = 0 ORDER BY l.id DESC LIMIT ?",
            (int(limit),),
        )
        changed: list[int] = []
        for row in rows:
            listing_id = int(row["id"])
            try:
                evaluation = await self.ai_fallback(listing_id)
            except Exception:  # noqa: BLE001 - one broken listing must not stop the others
                log.exception("AI outage fallback failed for listing %s", listing_id)
                continue
            if evaluation is not None and rv.is_ai_outage(evaluation):
                changed.append(listing_id)
        if changed:
            log.info("AI outage: %d rule-clear listing(s) shown as ✅ meanwhile", len(changed))
        return changed

    async def ai_off_sweep(self, *, limit: int = AI_OFF_SWEEP_BATCH) -> list[int]:
        """U34: while the AI is switched off (``ai.provider: none``), listings still waiting for an AI
        decision ('📞 ARA · 🤖 AI değerlendiriyor', made while it was on) get the rules' own verdict
        ('🤖 yapay zekâ kapalı: karar kurallara göre'), silently: no Telegram card, no job. At most
        ``limit`` per call (the stock job calls it at the start and then periodically). Returns their ids."""
        if self.ai_enabled():
            return []
        rows = await self.db.fetchall(
            "SELECT l.id AS id FROM listing l JOIN evaluation e ON e.id = (SELECT e2.id FROM evaluation e2 "
            "WHERE e2.listing_id = l.id ORDER BY e2.created_at DESC, e2.id DESC LIMIT 1) "
            "WHERE lower(COALESCE(json_extract(e.scores_json, '$.extra.ai_pending'), '')) IN ('1', 'true') "
            "ORDER BY l.id DESC LIMIT ?", (int(limit),))
        changed: list[int] = []
        for row in rows:
            listing_id = int(row["id"])
            try:
                async with self._lock(listing_id):
                    carried, _stale = await self._ai_state(listing_id)
                    res = await self._evaluate(listing_id, ai=carried, silent=True, skip_unchanged=True)
            except Exception:  # noqa: BLE001 - one broken listing must not stop the others
                log.exception("AI off: listing %s could not be re-evaluated", listing_id)
                continue
            if res is not None:
                changed.append(listing_id)
        if changed:
            log.info("AI off: %d listing(s) waiting for the AI got the rules' own verdict", len(changed))
        return changed

    # ------------------------------------------------------------------ internals: inputs

    async def _fetch_corporate(self, link: LinkInfo, result: ProcessResult) -> RawListing | None:
        """A user-sent corporate link, fetched through the source (never during a bot-challenge
        back-off; a new challenge starts one: no request to that site for at least 24 h)."""
        name = link.source.value
        until = await blocked_until(self.db, name)
        if until is not None:
            result.errors.append(blocked_link_text(link, until))
            return None
        try:
            source = build_source(link.source, self.settings)
            listing = await source.fetch_detail(self.ctx.http, link.url)
        except SourceBlockedError as exc:
            until = await record_block(self.db, name, exc)
            log.warning("%s (user link); next request after %s", exc.message, to_db(until))
            result.errors.append(blocked_link_text(link, until))
            return None
        except Exception as exc:  # noqa: BLE001 - network or parser problem
            log.warning("corporate link fetch failed (%s)", link.url, exc_info=True)
            result.errors.append(user_error(f"Kurumsal ilan okunamadı ({link.url})", exc))
            return None
        if listing is None:
            result.messages.append(f"{link.url}: ilan sayfasında araç bilgisi bulunamadı.")
        return listing

    async def _run_extract_request(
        self, build: Callable[[bool], claude_cli.ClaudeRequest], *, what: str
    ) -> tuple[claude_cli.ClaudeResult | None, claude_cli.ClaudeError | None]:
        """One inline EXTRACT run (lane U; its own claude slot, claude_cli.EXTRACT_EXTRA_SLOTS) plus
        one retry with ``build(fewer=True)`` after max turns / schema / timeout (spec 7). Other claude
        errors are returned at once (the caller records usage-limit / auth trouble).

        Release 1.1: the selected provider reads the images (``claude_cli`` = ``run_claude`` exactly as
        before; an API provider gets them inline); ``none`` makes no call (AiDisabledError returned;
        :meth:`_extract` does not get here then)."""
        provider = self._ai_provider()
        if not provider.enabled:
            return None, AiDisabledError()
        error: claude_cli.ClaudeError | None = None
        for attempt in range(2):
            request = build(attempt > 0)
            try:
                if provider.name != PROVIDER_CLAUDE_CLI:
                    return await run_api_request(provider, request, db=self.db, lane=JobLane.U), None
                return await claude_cli.run_claude(request, self.settings, binary=self.claude_binary, db=self.db,
                                                   lane=JobLane.U), None
            except (claude_cli.ClaudeMaxTurnsError, claude_cli.ClaudeSchemaError,
                    claude_cli.ClaudeTimeoutError) as exc:
                error = exc
                log.warning("%s failed (%s)%s", what, exc.error_class,
                            "; retrying with fewer images" if attempt == 0 else "")
            except claude_cli.ClaudeError as exc:
                return None, exc
        return None, error

    async def _run_extract(
        self, prepared: PreparedInput, raw: RawInput
    ) -> tuple[claude_cli.ClaudeResult | None, claude_cli.ClaudeError | None]:
        """The listing EXTRACT: screenshots / scans (``prepared.listing_images``), then at most
        tasks.MAX_EXTRACT_PHOTOS of the car's own photos, the texts and the note (PII-scrubbed).
        The retry sends half the images and no photos. Text reports are not part of it: each one
        gets its own EXTRACT (:meth:`_run_report_extract`)."""
        settings = self.settings
        texts = [scrub_pii(t) for t in prepared.texts]
        note = scrub_pii(raw.note) if raw.note else None
        # round 5: the Gözcü's page screenshots (foto-92 damage section, foto-91 page top) are page
        # screenshots for EXTRACT too, never 'car photos'
        shots = sorted((Path(p) for p in prepared.photos if is_page_screenshot(p)), key=page_shot_order)
        images = [*shots, *prepared.listing_images]
        photos = [Path(p) for p in prepared.photos if not is_page_screenshot(p)]

        def build(fewer: bool) -> claude_cli.ClaudeRequest:
            files = images if not fewer else images[: max(1, (len(images) + 1) // 2)]
            return build_extract_request(cwd=prepared.workdir, files=files, settings=settings, texts=texts,
                                         note=note, fewer_images=fewer, photos=() if fewer else photos)

        return await self._run_extract_request(build, what="EXTRACT")

    async def _run_report_extract(
        self, prepared: PreparedInput, pdf: Any
    ) -> tuple[claude_cli.ClaudeResult | None, claude_cli.ClaudeError | None]:
        """One ekspertiz report's EXTRACT (samples/eval/REPORT.md): its PII-scrubbed layout text as
        'Ekspertiz raporu metni (VERİ)' plus only its visual pages; the retry drops the pages."""
        from kelepir.ai.tasks import build_report_extract_request

        settings = self.settings
        text = await asyncio.to_thread(report_extract_text, pdf)
        pages = [Path(p) for p in pdf.page_images if Path(p).is_file()]
        name = Path(pdf.path).name if pdf.path else None

        def build(fewer: bool) -> claude_cli.ClaudeRequest:
            return build_report_extract_request(cwd=prepared.workdir, settings=settings, report_text=text,
                                                files=[] if fewer else pages, report_name=name)

        return await self._run_extract_request(build, what="report EXTRACT")

    async def _claude_trouble(self, exc: claude_cli.ClaudeError) -> None:
        """Queue-wide consequence of an inline claude failure (spec 7): usage limit -> lane A parked
        + alert; auth / binary missing -> every lane paused + alert (the queue probes and resumes)."""
        at = now()
        probe_at = at + timedelta(minutes=self.settings.claude.usage_limit_probe_min)
        try:
            if isinstance(exc, claude_cli.ClaudeUsageLimitError):
                if await park_lane_a(self.db, until=probe_at, reason=exc.error_class, message=exc.message, at=at):
                    await send_alert(self.ctx, f"queue_{exc.error_class}", ALERT_USAGE_LIMIT)
            elif isinstance(exc, (claude_cli.ClaudeAuthError, claude_cli.ClaudeNotFoundError)):
                if await pause_all(self.db, reason=exc.error_class, message=exc.message, next_probe=probe_at, at=at):
                    await send_alert(self.ctx, f"queue_{exc.error_class}", exc.message + ALERT_PAUSED_SUFFIX)
        except Exception:  # noqa: BLE001 - bookkeeping must not hide the user's result
            log.exception("could not record the claude failure state")

    def _extract_text_listing(self, prepared: PreparedInput, raw: RawInput) -> RawListing | None:
        """The listing without the listing EXTRACT: pasted text / extension page (already parsed by
        intake, page diagram included) or the texts through the text parser."""
        listing = prepared.raw_listing
        if listing is None and prepared.texts:
            listing = raw_from_text("\n\n".join(prepared.texts), channel=raw.channel,
                                    source=raw.source or ListingSource.USER, observed_at=raw.received_at)
        return listing if listing is not None and _has_listing_data(listing) else None

    async def _followup_report_facts(self, prepared: PreparedInput, result: ProcessResult) -> list[Fact]:
        """Report EXTRACT for ekspertiz PDFs sent later for a known listing (reply, 'Ekspertiz
        ekle'): one call per report, its parts and facts as ``report``-sourced Fact rows for the
        caller to store (then the usual re-evaluation). A failed call only adds a message."""
        reports = list(prepared.report_pdfs)
        if not reports:
            return []
        if not self.ai_enabled():  # 'none': no EXTRACT call; the report stays an attachment
            result.messages.extend(f"{self._report_name(pdf)}: {REPORT_NEEDS_AI_TEXT}." for pdf in reports)
            return []
        outcomes = await asyncio.gather(*(self._run_report_extract(prepared, pdf) for pdf in reports))
        facts: list[Fact] = []
        for pdf, (report_result, report_exc) in zip(reports, outcomes, strict=True):
            name = re.sub(r"^\d{2,3}_", "", Path(pdf.path).name) if pdf.path else "ekspertiz.pdf"
            if report_result is None:
                if report_exc is not None:
                    await self._claude_trouble(report_exc)
                reason = report_exc.message if report_exc else "Claude yanıt vermedi"
                result.messages.append(f"{name}: ekspertiz raporu okunamadı ({reason}); derin analizde okunacak.")
                continue
            report = raw_listing_from_extract(report_result.structured_output or {}, source=ListingSource.USER,
                                              channel=prepared.raw.channel, observed_at=prepared.raw.received_at)
            facts.extend(Fact.damage(dp.part, dp.status, source=FactSource.REPORT, microns=dp.microns,
                                     evidence=dp.evidence, confidence=dp.confidence) for dp in report.damage)
            facts.extend(f.model_copy(update={"source": FactSource.REPORT}) for f in report.facts)
            result.messages.append(f"{name}: ekspertiz raporu okundu ({len(report.damage)} parça).")
        return facts

    @staticmethod
    def _with_report_findings(listing: RawListing, report: RawListing, name: str) -> RawListing:
        """A report EXTRACT's damage parts and facts added to the listing as report evidence.

        The call saw only the report, so every finding is ``report``-sourced whatever the model
        wrote; listing fields of the report call (its vehicle-info block) are not used (the facts
        keep the report km). The facts merge lets the most severe reading of a part win."""
        damage = [dp.model_copy(update={"source": FactSource.REPORT}) for dp in report.damage]
        facts = [f.model_copy(update={"source": FactSource.REPORT}) for f in report.facts]
        extra = dict(listing.extra)
        classes = [*(extra.get("gorsel_siniflari") or []), *(report.extra.get("gorsel_siniflari") or [])]
        if classes:
            extra["gorsel_siniflari"] = classes
        extra["rapor_okuma"] = [*(extra.get("rapor_okuma") or []), {"dosya": name, "durum": "okundu",
                                                                     "parca": len(damage)}]
        return listing.model_copy(update={"damage": [*listing.damage, *damage], "facts": [*listing.facts, *facts],
                                          "extra": extra})

    async def _extract(
        self, prepared: PreparedInput, raw: RawInput, result: ProcessResult
    ) -> tuple[RawListing | None, list[RawListing]]:
        """Stage-1 reading of user material -> one detail listing or result-list rows.

        - Extension result page with rows: the rows, no claude call (normally handled before).
        - Listing images (screenshots, scans; + at most 4 of the car's own photos): the listing
          EXTRACT; without listing images the text listing (pasted text / extension page) is the
          base.
        - Every ekspertiz report with a text layer: its own EXTRACT (layout text + visual pages,
          lane U, concurrent with the listing EXTRACT; samples/eval/REPORT.md), merged into the
          listing as report evidence. A failed report call never loses the listing.
        - The extension page's paint diagram (HASAR ŞEMASI) replaces EXTRACT's listing-sourced
          reading of the same parts (deterministic page classes).
        """
        if prepared.list_rows:
            return None, list(prepared.list_rows)
        reports = list(prepared.report_pdfs)
        listing_images = prepared.listing_images
        listing: RawListing | None = None
        if not self.ai_enabled():
            return self._extract_without_ai(prepared, raw, result), []
        if not listing_images:
            listing = self._extract_text_listing(prepared, raw)
            if listing is None:
                return None, []  # a report alone is no listing (no price): never spend a claude call on it
        calls: list[Awaitable[tuple[claude_cli.ClaudeResult | None, claude_cli.ClaudeError | None]]] = []
        if listing_images:
            calls.append(self._run_extract(prepared, raw))
        calls.extend(self._run_report_extract(prepared, pdf) for pdf in reports)
        outcomes = list(await asyncio.gather(*calls)) if calls else []
        listing_outcome = outcomes.pop(0) if listing_images else None

        if listing_outcome is not None:
            claude_result, exc = listing_outcome
            if claude_result is None:
                if exc is not None:
                    await self._claude_trouble(exc)
                result.errors.append(f"Görseller okunamadı: {exc.message if exc else 'Claude yanıt vermedi.'}")
                listing = self._extract_text_listing(prepared, raw)
                if listing is not None:
                    result.messages.append("Yalnız ilan metniyle devam edildi.")
            else:
                output = claude_result.structured_output or {}
                if _is_result_list(output):
                    rows = raw_listings_from_result_rows(output, channel=Channel.USER_SCREEN,
                                                         observed_at=raw.received_at)
                    return None, rows
                identity = prepared.listing_identity()
                source = identity[0] if identity else (raw.source or ListingSource.USER)
                listing = raw_listing_from_extract(output, source=source, channel=raw.channel,
                                                   observed_at=raw.received_at)
                # Extension captures: the page's own paint diagram (HASAR ŞEMASI) is deterministic
                # listing-sourced part status; it replaces EXTRACT's reading of the same parts.
                listing = apply_page_damage(listing, prepared)
                if identity and not listing.source_listing_id and listing.source is identity[0]:
                    listing = listing.model_copy(update={"source_listing_id": identity[1]})
                if not (listing.title or listing.price_text or listing.fields):
                    hashes = await asyncio.to_thread(
                        lambda: sorted(sha256_file(p) for p in listing_images if Path(p).is_file()))
                    listing = listing.model_copy(update={"extra": {**listing.extra, "attachment_hashes": hashes}})
                warnings = listing.extra.get("uyarilar") or []
                result.messages.extend(f"Görsel okuma notu: {w}" for w in warnings[:3])

        for pdf, (report_result, report_exc) in zip(reports, outcomes, strict=True):
            # intake names copies '<NN>_<slug>.pdf': show the user's file name without the index
            name = re.sub(r"^\d{2,3}_", "", Path(pdf.path).name) if pdf.path else "ekspertiz.pdf"
            if report_result is None:
                if report_exc is not None:
                    await self._claude_trouble(report_exc)
                reason = report_exc.message if report_exc else "Claude yanıt vermedi"
                result.messages.append(f"{name}: ekspertiz raporu ilk aşamada okunamadı ({reason}); "
                                       "derin analizde okunacak.")
                continue
            if listing is None:
                continue  # a report alone is no listing (no price): the caller asks for the listing
            report = raw_listing_from_extract(report_result.structured_output or {}, source=listing.source,
                                              channel=raw.channel, observed_at=raw.received_at)
            listing = self._with_report_findings(listing, report, name)
            notes = report.extra.get("uyarilar") or []
            result.messages.extend(f"Rapor okuma notu ({name}): {w}" for w in notes[:2])
        return listing, []

    @staticmethod
    def _report_name(pdf: Any) -> str:
        # intake names copies '<NN>_<slug>.pdf': show the user's file name without the index
        return re.sub(r"^\d{2,3}_", "", Path(pdf.path).name) if pdf.path else "ekspertiz.pdf"

    def _extract_without_ai(self, prepared: PreparedInput, raw: RawInput, result: ProcessResult) -> RawListing | None:
        """Stage-1 reading with ``ai.provider: none``: no EXTRACT call. The text listing (pasted text,
        extension page) is used as it is; screenshots get a Turkish note (an error when nothing else
        was readable, so the input lands in 'Değerlendirilemeyenler'); reports stay attachments."""
        listing = self._extract_text_listing(prepared, raw)
        if prepared.listing_images:
            if listing is None:
                result.errors.append(SCREENSHOTS_NEED_AI_TEXT)
            else:
                result.messages.append(SCREENSHOTS_NEED_AI_TEXT + " Yalnız ilan metniyle devam edildi.")
        result.messages.extend(f"{self._report_name(pdf)}: {REPORT_NEEDS_AI_TEXT}." for pdf in prepared.report_pdfs)
        return listing

    def _no_listing_messages(self, prepared: PreparedInput, raw: RawInput, result: ProcessResult) -> None:
        link = prepared.marketplace_link
        if link is not None:
            if raw.channel is not Channel.TELEGRAM:  # the bot already answered the link
                result.messages.append(checklist_message(link, None, None))
            return
        if result.errors:
            return
        if prepared.report_pdfs:
            result.messages.append("Ekspertiz raporu alındı ama ilan bilgisi yok: ilan metnini veya ekran "
                                   "görüntülerini de gönderin ya da raporu ilanın sayfasından ekleyin.")
            return
        result.messages.append("İlan bilgisi bulunamadı: ilan metnini, ekran görüntülerini veya kurumsal ilan "
                               "linkini gönderin.")

    async def _known_marketplace_listing(self, prepared: PreparedInput) -> int | None:
        link = prepared.marketplace_link
        if link is None or not link.listing_id:
            return None
        known = await repo.find_listing(self.db, link.source.value, link.listing_id)
        return known.id if known is not None else None

    async def _process_followup(self, raw: RawInput, result: ProcessResult, *, deep: bool | None) -> ProcessResult:
        """New material or a note for an existing listing (reply, 'Not ekle', extra ekspertiz)."""
        listing_id = int(raw.listing_id or 0)
        listing = await repo.get_listing(self.db, listing_id)
        if listing is None:
            result.errors.append(f"İlan #{listing_id} bulunamadı.")
            return result
        material = bool(raw.files or raw.links)
        if material:
            await self._add_material(listing, raw, result)
        note = "\n".join(t for t in (raw.text, raw.note) if t and t.strip())
        evaluation = await self.add_user_note(listing_id, note) if note else await self.reevaluate(
            listing_id, reason="yeni belge")
        if material and deep is not False:
            job_id, created = await self._enqueue_deep_job(listing_id, lane=JobLane.U, requeue=False)
            if job_id is not None:
                result.job_ids.append(job_id)
                result.messages.append(f"🔎 Yeni belgelerle derin analiz kuyruğa alındı (iş #{job_id})." if created
                                       else f"🔎 Derin analiz zaten kuyrukta (iş #{job_id}).")
        result.listing_ids.append(listing_id)
        if evaluation is not None:
            result.evaluations.append(evaluation)
        return result

    async def _add_material(self, listing: Listing, raw: RawInput, result: ProcessResult) -> None:
        """Files added to a stored listing ('<stamp>_ek' folder): prepared, registered as attachments
        (originals under data/raw), ekspertiz reports read at once as report facts. No evaluation."""
        assert listing.id is not None
        listing_id = listing.id
        name = f"{_stamp()}{ADDED_DIR_SUFFIX}"
        workdir = self.listing_dir(listing_id) / name
        prepared = await prepare_input(raw.model_copy(update={"text": None, "note": None}), workdir=workdir,
                                       settings=self.settings)
        result.messages.extend(prepared.messages)
        prepared = await asyncio.to_thread(_split_originals_sync, prepared, self.raw_listing_dir(listing_id, name))
        await self._register_material(listing_id, prepared)
        if prepared.report_pdfs:  # only a real ekspertiz report is report evidence (rules-spec M1)
            await self._set_extra(listing, {"has_report": True})
            # Read the report now (one EXTRACT per report, lane U, its own slot) so the
            # re-evaluation below sees its findings: 'has_report' alone opens the K12 gate,
            # and a painted hood in the report must not wait for the deep analysis.
            report_facts = await self._followup_report_facts(prepared, result)
            if report_facts:
                await repo.add_facts(self.db, listing_id, report_facts)

    async def _attach_request_docs(self, outcome: Outcome, docs: istek_belgeler.PendingDocs,
                                   result: ProcessResult) -> Outcome:
        """Documents the user sent with his Gözcü link (panel 'Yeni analiz'), attached to the listing the
        Gözcü capture produced: material + report facts + the text as a note, one re-evaluation (no card:
        the request's answer comes from kelepir.app.istek) and then the AI review in lane U, so one AI
        run sees the listing page and the documents together."""
        listing = outcome.listing or await repo.get_listing(self.db, outcome.listing_id)
        if listing is None or listing.id is None:
            return outcome
        files = docs.paths(self.ctx.config.paths.data_dir)
        if files:
            raw = RawInput(files=files, channel=Channel.PANEL, received_at=docs.at or now(), listing_id=listing.id)
            await self._add_material(listing, raw, result)
        elif docs.files:
            result.messages.append("İstekle gönderilen dosyalar artık yok (saklama süresi dolmuş olabilir).")
        note_facts: list[Fact] = []
        if docs.text and docs.text.strip():
            clean = scrub_pii(docs.text)  # KVKK (stored scrubbed already; a second pass is harmless)
            note_facts = facts_from_note(clean, source=note_source(clean), engine=self.keyword_engine())
            await repo.add_facts(self.db, listing.id, note_facts)
        async with self._lock(listing.id):
            carried, stale = await self._ai_state(listing.id)
            res = await self._evaluate(listing.id, ai=carried, new_facts=note_facts)
        if res is None:
            return outcome
        new_listing, evaluation = res
        job_id, created = await self._maybe_deep(new_listing, evaluation, user_sent=True, stale=stale)
        count = len(files) + (1 if note_facts else 0)
        result.messages.append(f"İstekle gönderilen {count} belge/not ilana eklendi.")
        return dataclasses.replace(outcome, listing=new_listing, evaluation=evaluation, job_id=job_id,
                                   job_created=created)

    async def _process_rows(self, rows: Sequence[RawListing], raw: RawInput, result: ProcessResult) -> None:
        """Result-list screenshot rows: store as row-level comps and reply with a triage list."""
        outcomes: list[Outcome] = []
        for row in rows:
            try:
                outcomes.append(await self._process_listing(row, user_sent=False, notify=False, deep=False))
            except Exception as exc:  # noqa: BLE001
                log.exception("result row failed")
                result.errors.append(user_error("Satır işlenemedi", exc))
        for outcome in outcomes:
            result.listing_ids.append(outcome.listing_id)
            if outcome.evaluation is not None:
                result.evaluations.append(outcome.evaluation)
        picks = [o for o in outcomes if o.evaluation is not None and o.evaluation.category in
                 (Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ) and o.listing is not None]
        head = f"Bu ekrandaki {len(outcomes)} ilandan {len(picks)} tanesine bak"
        if not picks:
            result.messages.append(head + " (hiçbiri bütçe/fiyat eşiğine uymadı).")
            return
        lines = [head + ":"]
        for o in picks[:MAX_ROW_LINES]:
            assert o.listing is not None and o.evaluation is not None
            verdict = build_verdict(o.listing, o.evaluation, settings=self.settings)
            lines.append(f"• {verdict.headline}")
        result.messages.append("\n".join(lines))

    # ------------------------------------------------------------------ internals: one listing

    async def _process_listing(
        self,
        rl: RawListing,
        *,
        user_sent: bool,
        notify: bool,
        deep: bool,
        prepared: PreparedInput | None = None,
        note: str | None = None,
        photos: bool = True,
        row_photo: Path | None = None,
        has_report: bool | None = None,
    ) -> Outcome:
        """Ingest, evaluate and (``notify``) publish one listing. ``row_photo``: a Gözcü row's photo
        file, stored for listings that pass F1-F4 before the card is queued (so it carries it).
        ``has_report``: whether real ekspertiz material was read (None = derived from the input)."""
        baseline = bool(rl.extra.get("baseline")) and not user_sent  # user-sent: always a verdict + F6
        if has_report is None:
            has_report = bool(prepared is not None and prepared.report_pdfs) or any(
                isinstance(g, Mapping) and g.get("sinif") == "ekspertiz"
                for g in rl.extra.get("gorsel_siniflari") or []
            )
        listing_id, norm = await self._ingest(rl, user_sent=user_sent, has_report=has_report)
        note_facts: list[Fact] = []
        if note and note.strip():
            clean = scrub_pii(note)  # KVKK: no phone numbers in the fact table / prompts / backups
            note_facts = facts_from_note(clean, source=note_source(clean), engine=self.keyword_engine())
            await repo.add_facts(self.db, listing_id, note_facts)
        if prepared is not None:
            await self._attach_input(listing_id, prepared)
        async with self._lock(listing_id):
            previous = await repo.latest_evaluation(self.db, listing_id)
            carried, stale = await self._ai_state(listing_id)
            res = await self._evaluate(listing_id, ai=carried, new_facts=note_facts)
        assert res is not None
        listing, evaluation = res
        if row_photo is not None and evaluation.category is not None:
            await self._store_row_photo(listing_id, row_photo)
        wants_photos = photos and evaluation.category is not None and self._has_photo_urls(listing)
        if baseline:
            # Current stock (first crawl): quiet quick verdict for the panel, no alert; U24: its AI decision
            # is queued quietly in lane A after the new listings of its group (no job message per row).
            if deep:
                await self._maybe_deep(listing, evaluation, user_sent=False, stale=stale)
            if wants_photos:
                self.schedule_photos(listing_id)
            return Outcome(listing_id=listing_id, listing=listing, evaluation=evaluation, baseline=True,
                           warnings=norm.warnings)
        job_id, created = (await self._maybe_deep(listing, evaluation, user_sent=user_sent, stale=stale)
                           if deep else (None, False))
        if notify:
            if wants_photos and self._will_publish(listing, evaluation, previous):
                await self._main_photo_now(listing_id)  # the Telegram verdict carries the car's photo
            await self._publish(listing, evaluation, previous=previous, deep_pending=job_id is not None)
        if wants_photos:
            self.schedule_photos(listing_id)
        return Outcome(listing_id=listing_id, listing=listing, evaluation=evaluation, job_id=job_id,
                       job_created=created, warnings=norm.warnings)

    async def _ingest(self, rl: RawListing, *, user_sent: bool, has_report: bool) -> tuple[int, NormalizedListing]:
        cfg = self.ctx.config
        norm = normalize_listing(rl, catalog=cfg.models, engine=self.keyword_engine(), settings=cfg.settings,
                                 availability=await self.availability(), current_year=now().year)
        extra = dict(norm.listing.extra)
        if user_sent:
            extra["user_sent"] = True
        # Always written so the JSON merge clears a stale True from the first (baseline) crawl (M3).
        extra["baseline"] = bool(rl.extra.get("baseline")) and not user_sent
        if not rl.row_level:
            extra["detail_known"] = True
        if has_report:
            extra["has_report"] = True
        extra["price_notes"] = [r.model_dump(mode="json") for r in norm.flags]
        if norm.warnings:
            extra["warnings"] = list(norm.warnings)
        # Seen online again: a 'removed' mark (sitemap removal, 404, favourite-removed mail) no
        # longer holds; JSON null deletes the key in the stored extra (json_patch).
        extra["removed_at"] = None
        # An observation without any price text must not hide the known cash price (M6).
        price = norm.listing.price
        if price is not None and price.raw is None and price.cash is None:
            price = None
        stored = await repo.find_listing(self.db, norm.listing.source.value, norm.listing.source_listing_id)
        # U33: a make the source no longer watches / a source whose every listing is shown
        extra.update(scope_flags(cfg.settings, norm.listing.source, norm.listing.make or (
            stored.make if stored is not None else None),
            user_sent=user_sent or bool(stored is not None and stored.extra.get("user_sent"))))
        if stored is not None and keeps_stored_price(price, extra.get("price_source"), stored.price,
                                                     stored.extra.get("price_source")):
            # Round 5: a weaker reading (a free-text amount, an unclear price) never replaces the
            # confident cash price read before (Gözcü row column, 'Fiyat' label, the page's price box);
            # only a confident new read does. The stored provenance and price notes stay with it.
            assert stored.price is not None
            weak_amount = price.amount if price is not None else None
            if weak_amount is not None and weak_amount != stored.price.cash:
                log.info("listing %s: weak price reading %s TL ignored (confident %s TL kept)",
                         stored.id, weak_amount, stored.price.cash)
                price = None  # an amount we cannot trust: a km-only observation
            else:
                price = stored.price  # the same amount (or none): the confident price still holds
            extra["price_source"] = stored.extra.get("price_source")
            extra["price_notes"] = list(stored.extra.get("price_notes") or [])
        update: dict[str, Any] = {"extra": extra}
        if norm.listing.listing_date is None:
            # 'Bugün', '3 gün önce', '28 Kasım' on result rows / list captures ('son 15 gün' filter).
            shown = resolve_listing_date(rl.fields.get("listing_date"), rl.observed_at)
            if shown is not None:
                update["listing_date"] = shown
        listing = norm.listing.model_copy(update=update)
        listing_id = await repo.upsert_listing(self.db, listing, seen_at=rl.observed_at)
        await repo.add_observation(self.db, listing_id, price=price, km=listing.km, channel=rl.channel,
                                   observed_at=rl.observed_at)
        await repo.add_facts(self.db, listing_id, norm.facts)
        source_url = rl.extra.get("source_url")
        if isinstance(source_url, str) and rl.source.is_corporate:
            await link_source_url(self.db, rl.source, source_url, listing_id)
        return listing_id, norm

    async def _attach_input(self, listing_id: int, prepared: PreparedInput) -> PreparedInput:
        """Write the PII-scrubbed text bundle, move the derived material under the listing (the
        originals under data/raw), register the files."""
        bundle = prepared.text_bundle().strip()
        if bundle:
            await asyncio.to_thread(_write_text_sync, Path(prepared.workdir) / TEXT_FILE, scrub_pii(bundle))
        name = Path(prepared.workdir).name.removeprefix(INTAKE_PREFIX)
        moved = await asyncio.to_thread(_relocate_sync, prepared, self.listing_dir(listing_id) / name,
                                        self.raw_listing_dir(listing_id, name))
        await self._register_material(listing_id, moved)
        try:
            await self._store_capture_photos(listing_id, moved)
        except Exception:  # noqa: BLE001 - photos are for display; never lose the listing over one
            log.warning("capture photos of listing %s could not be stored", listing_id, exc_info=True)
        return moved

    async def _register_material(self, listing_id: int, prepared: PreparedInput) -> None:
        """Attachments = derived material (images prepared for claude, the scrubbed ``metin.txt``)
        plus ekspertiz PDFs. Page PDFs, saved pages and other originals are not registered: they
        stay under data/raw until the 14-day retention removes them (KVKK, spec 1.6/9). Paths are
        stored relative to the data folder (portable to the server). The photos of an extension
        capture are analysis material too (round 5: the AI looks at them - visible damage, paint tone,
        LPG cues): a Gözcü detail capture's page screenshots first (foto-92 damage section, extension
        1.6 foto-93 ekspertiz part and foto-94...96 the listing's own ekspertiz report pictures, then
        foto-91 page top with the price box: :func:`page_shot_order`), then the page screenshots of a
        manual capture, then up
        to :data:`MAX_ANALYZE_PHOTOS` gallery photos; ANALYZE takes them in this order up to the CLI's
        image limit (``claude.max_images_per_call``)."""
        photos = capture_photo_paths(prepared)
        shots = sorted((Path(p) for p in photos if is_page_screenshot(p)), key=page_shot_order)
        gallery = [Path(p) for p in photos if not is_page_screenshot(p)][:MAX_ANALYZE_PHOTOS]
        images = [*shots, *(Path(p) for p in prepared.images), *gallery]
        entries: list[tuple[str, Path]] = [(ATT_IMAGE, p) for p in dict.fromkeys(images)]
        entries.extend((ATT_REPORT_PDF, Path(pdf.path)) for pdf in prepared.pdfs
                       if pdf.path is not None and pdf.role == "ekspertiz")
        text_path = Path(prepared.workdir) / TEXT_FILE
        if not text_path.is_file():
            bundle = prepared.text_bundle().strip()
            if bundle:
                await asyncio.to_thread(_write_text_sync, text_path, scrub_pii(bundle))
        if text_path.is_file():
            entries.append((ATT_TEXT, text_path))
        for kind, path in entries:
            if not path.is_file():
                continue
            digest = await asyncio.to_thread(sha256_file, path)
            await repo.add_attachment(self.db, listing_id, kind=kind, path=self._stored(path), sha256=digest)

    async def _set_extra(self, listing: Listing, values: Mapping[str, Any]) -> None:
        updated = listing.model_copy(update={"extra": {**listing.extra, **values}})
        await repo.upsert_listing(self.db, updated)

    async def _mark_removed(self, refs: Sequence[ListingRef]) -> list[int]:
        marked: list[int] = []
        for ref in refs:
            listing = await repo.find_listing(self.db, ref.source.value, ref.listing_id)
            if listing is None or listing.id is None:
                continue
            await self._set_extra(listing, {"removed_at": to_db(now())})
            marked.append(listing.id)
        return marked

    # ------------------------------------------------------------------ internals: evaluation

    async def _ai_state(self, listing_id: int) -> tuple[AiVerdict | None, AiVerdict | None]:
        """``(carried, stale)`` AI verdict of the newest deep evaluation.

        The AI category stays in force (final = stricter of rules and AI) while the cash price
        and the non-AI facts it judged are unchanged. After a material change (price drop, new
        facts) it is returned as ``stale`` and no longer applied, so a cheaper listing can come
        back (rules-spec M4). Deep evaluations without a recorded basis stay in force.
        """
        deep = await repo.latest_evaluation(self.db, listing_id, stage=Stage.DEEP)
        if deep is None or deep.ai_category is None:
            return None, None
        decision = rv.ai_decision(deep)  # U24: the AI decision of that deep run (None before U24)
        verdict = AiVerdict(deep.ai_category, [r for r in deep.reasons if r.step is FilterStep.F6], None, decision)
        basis = deep.scores.extra.get("ai_basis")
        listing = await repo.get_listing(self.db, listing_id) if isinstance(basis, Mapping) else None
        if listing is None:
            return verdict, None
        current = _ai_basis_of(listing, await repo.get_facts(self.db, listing_id))
        if ai_basis_changed(basis, current):
            return None, verdict
        return verdict, None

    async def _profiled_request(self, request: claude_cli.ClaudeRequest) -> claude_cli.ClaudeRequest:
        """Release 1.1: with a profile the ANALYZE system prompt follows it (price band, budget,
        gearbox, km, paint switches, favourites; kelepir.ai.prompt_profile); without one the owner's
        ``uzman.md`` stays as it is."""
        cfg = self.ctx.config
        profile = profile_of(cfg)
        if profile is None or request.system_prompt_file is not None:
            return request
        try:
            path = await asyncio.to_thread(
                profiled_prompt_file, claude_cli.default_prompt_file(JobKind.ANALYZE), profile, cfg.settings,
                cfg.models,
                out_dir=cfg.paths.analiz_dir / PROMPT_DIR_NAME)
        except OSError:
            log.warning("profiled AI prompt could not be written; the default prompt is used", exc_info=True)
            return request
        return request.model_copy(update={"system_prompt_file": path})

    def ai_enabled(self) -> bool:
        """False when the profile switched the AI off (``ai.provider: none``): no ANALYZE job is
        queued, no EXTRACT call is made (screenshots cannot be read) and the verdicts are the rules'
        own ('yapay zekâ kapalı'). No profile = claude_cli."""
        return provider_ai_enabled(self.ctx)

    def _ai_provider(self) -> AnalyzeProvider:
        """The selected provider (profile ``ai.provider``, read per call); an unreadable choice falls
        back to ``claude_cli`` (today's path)."""
        try:
            return get_provider(self.ctx, binary=self.claude_binary, settings=self.settings)
        except Exception:  # noqa: BLE001 - a broken profile must not stop the pipeline
            log.warning("AI provider unreadable; claude_cli used", exc_info=True)
            return make_provider(PROVIDER_CLAUDE_CLI, self.settings, binary=self.claude_binary)

    async def ai_outage(self, listing_id: int) -> bool:
        """U24: the AI cannot decide this listing now - every lane paused (login, binary), the
        automatic lane parked (usage limit) or the listing's newest ANALYZE job failed. Meanwhile no
        car is ❌ for its price and a rule-clear ✅ is shown as ✅ (rules.decision)."""
        if await paused_state(self.db) is not None or await lane_a_parked(self.db) is not None:
            return True
        state = await self.db.fetchval(
            "SELECT state FROM job WHERE listing_id = ? AND kind = ? ORDER BY id DESC LIMIT 1",
            (listing_id, JobKind.ANALYZE.value),
        )
        return state == "failed"

    @staticmethod
    def _admissible_ai_fact(fact: Fact) -> Fact | None:
        """The AI can never upgrade (spec 1.3): an AI fact that would clear a hard-rule item is
        kept only from a real ekspertiz report or the user's own notes (``facts_from_analyze``
        admits those sources only when such material exists); otherwise it is neutralised."""
        if fact.source in _CLEARING_TRUSTED_SOURCES:
            return fact
        return neutralize_clearing(fact)

    async def _tsb(self, listing: Listing, match: Any) -> TsbMatch | None:
        catalog = self.ctx.config.models
        family = catalog.family(match.family_key) if match is not None and match.family_key else None
        variant = family.variant(match.variant_key) if family is not None and match.variant_key else None
        try:
            return await lookup_k(
                self.db,
                listing,
                brand_codes=family.tsb_brand_codes if family is not None else None,
                match=match,
                patterns=variant.tsb_type_patterns if variant is not None else None,
            )
        except Exception:  # noqa: BLE001 - no K is a normal (low-confidence) case
            log.exception("TSB lookup failed for listing %s", listing.id)
            return None

    async def _k_history(self, tsb_key: str | None, model_year: int | None) -> dict[int, int] | None:
        if not tsb_key or model_year is None:
            return None
        try:
            brand, type_code = (int(p) for p in tsb_key.split("-", 1))
            return await tsb_mod.k_history(self.db, brand, type_code, model_year) or None
        except (ValueError, TypeError):
            return None

    async def _evaluate(
        self,
        listing_id: int,
        *,
        stage: Stage = Stage.QUICK,
        ai: AiVerdict | None = None,
        new_facts: Sequence[Fact] = (),
        ai_basis: Mapping[str, Any] | None = None,
        quiet: bool | None = None,
        silent: bool = False,
        skip_unchanged: bool = False,
    ) -> tuple[Listing, Evaluation] | None:
        """Deterministic F1-F5 from the stored state; saves and returns the evaluation.

        ``ai_basis`` (deep stage) records what the AI verdict was based on, see :meth:`_ai_state`.
        ``quiet`` marks a 'Mevcut stok' evaluation (``scores.extra['current_stock']``, delivery
        silent); None = derived from the listing (baseline crawl and not sent by the user).
        ``silent``: a re-evaluation that never becomes a card (``stok-degerlendir --hepsi``): its card
        marker says 'none'. ``skip_unchanged``: nothing is saved when the newest evaluation of the
        listing already says the same (:func:`evaluation_fingerprint`); that one is returned.
        """
        cfg = self.ctx.config
        settings = cfg.settings
        listing = await repo.get_listing(self.db, listing_id)
        if listing is None:
            return None
        if quiet is None:
            quiet = bool(listing.extra.get("baseline")) and not listing.extra.get("user_sent")
        as_of = now()
        sheet = merge_facts(await repo.get_facts(self.db, listing_id))
        hits = self.keyword_engine().scan(listing.title, listing.description)
        match = match_model(listing, cfg.models, availability=await self.availability(), current_year=as_of.year)
        row_level = not bool(listing.extra.get("detail_known"))
        flags: list[Reason] = []
        for item in listing.extra.get("price_notes") or []:
            try:
                flags.append(Reason.model_validate(item))
            except ValueError:
                continue
        basis_extra: dict[str, Any] = {"ai_basis": dict(ai_basis)} if ai_basis is not None else {}
        if quiet:
            basis_extra[CURRENT_STOCK_KEY] = True
        # U34: a listing of the focus families is shown and announced like a show-all one (flag kept
        # in listing.extra for the panel / the watcher); outside the focus ``focus.only`` rejects it at F1
        in_focus = focus_member(listing, match, settings, cfg.models, sheet)
        focus_flag = True if in_focus and settings.focus.notify_active else None
        if (listing.extra.get(vv.FOCUS_KEY) or None) != focus_flag:
            await self._set_extra(listing, {vv.FOCUS_KEY: focus_flag})
            listing = listing.model_copy(update={"extra": {**listing.extra, vv.FOCUS_KEY: focus_flag}})
        # U33: F1/F2 are notes, a hard-rule reject is a visible ❌ (never for a listing outside the focus)
        show_all = vv.shown_all(listing) and (in_focus or not settings.focus.only_active)
        user_sent = bool(listing.extra.get("user_sent"))
        fr = run_filters(listing, sheet, match, hits, settings=settings, rules=cfg.rules, catalog=cfg.models,
                         current_year=as_of.year, show_all=show_all)
        if not fr.passed:
            # F1-F4 reject: hidden (U15, Elenenler with its reason), like rules.decision.evaluate
            hidden_reason = fr.reasons[0].message if fr.reasons else "filtre"
            hidden = {EXTRA_HIDDEN: True, EXTRA_HIDDEN_REASON: hidden_reason}
            evaluation = Evaluation(
                listing_id=listing_id,
                stage=stage,
                category=None,
                tier=fr.tier,
                filter_result=fr,
                reasons=list(fr.reasons),
                questions=list(fr.questions),
                ai_category=ai.category if ai else None,
                report=ai.report if ai else None,
                facts=list(new_facts),
                scores=Scores(extra={**hidden, **basis_extra}),
                created_at=as_of,
            )
            if show_all:
                # U33: the F3/F4 reject of a show-all listing is a visible ❌ ALINMAZ with its reason
                # (still hidden for the AI and every other rule: hard_rule_reject, decision row 1). A
                # categorised evaluation cannot carry a failed filter result (core.models), so the
                # reject reasons stay as the filter's flags, the step in ``filter_failed_step``.
                extra = {**hidden, **basis_extra, "hard_rule_reject": True, "decision_row": 1,
                         "rule_category": Category.ALINMAZ.value,
                         "filter_failed_step": fr.failed_step.value if fr.failed_step is not None else None}
                first = await self._show_all_card_extra(listing, quiet=quiet or silent, user_sent=user_sent)
                extra.update(first or {CARD_KEY: "none"})
                kept = FilterResult.ok(tier=fr.tier, flags=[*fr.reasons, *fr.flags], questions=list(fr.questions))
                evaluation = Evaluation(
                    listing_id=listing_id, stage=stage, category=Category.ALINMAZ, tier=fr.tier, rule_row=1,
                    filter_result=kept, reasons=list(fr.reasons), questions=list(fr.questions),
                    ai_category=ai.category if ai else None, report=ai.report if ai else None,
                    facts=list(new_facts), scores=Scores(extra=extra), created_at=as_of,
                    delivery=Delivery.LOUD if first else Delivery.SILENT)
            return listing, await self._save_evaluation(listing_id, evaluation, skip_unchanged=skip_unchanged)

        badge_flags, questions = availability_notes(listing)
        flags.extend(badge_flags)
        tsb = await self._tsb(listing, match)
        k = tsb.k if tsb is not None else None
        if tsb is not None:
            if tsb.question is not None:
                questions.append(tsb.question)
            if listing.tsb_key != tsb.tsb_key:
                listing = listing.model_copy(update={"tsb_key": tsb.tsb_key})
                await repo.upsert_listing(self.db, listing)
        fair_value = await fair_value_for_listing(
            self.db, listing, sheet, k=k, prior=cfg.kasko_prior, settings=settings, row_level=row_level,
            variant_key=match.variant_key, as_of=as_of, catalog=cfg.models,
        )
        history = await repo.get_observations(self.db, listing_id)
        negotiation = estimate_negotiation(listing, fair_value, sheet, keyword_hits=hits, history=history,
                                           settings=settings, as_of=as_of)
        context = EvaluationContext(
            listing=listing,
            facts=sheet,
            keyword_hits=hits,
            model_match=match,
            filter_result=fr,
            fair_value=fair_value,
            negotiation=negotiation,
            distance_km=distance_km(listing.city, cfg.cities),
            row_level=row_level,
            user_sent=bool(listing.extra.get("user_sent")),
            tracked=await repo.is_tracked(self.db, listing_id),
            stage=stage,
            ai_category=ai.category if ai else None,
            ai_reasons=list(ai.reasons) if ai else [],
            ai_decision=ai.decision if ai else None,
            ai_outage=await self.ai_outage(listing_id),
            ai_disabled=not self.ai_enabled(),
            history=history,
            flags=flags,
            questions=questions,
            as_of=as_of,
        )
        evaluation = evaluate(context, settings=settings, rules=cfg.rules, materials=cfg.panel_material,
                              k_history=await self._k_history(listing.tsb_key, listing.model_year),
                              catalog=cfg.models)
        extra = {**evaluation.scores.extra, **basis_extra}
        # Telegram card (U13, minimal mode U14 with the policy of U15-U21); a quiet 'Mevcut stok'
        # verdict and a silent re-evaluation have none. U33: the first verdict of a show-all listing
        # is a loud card whatever it says.
        # (U34: not while the listing page is awaited - the announcement comes with its page)
        first = await self._show_all_card_extra(listing, quiet=quiet or silent, user_sent=user_sent) \
            if show_all and not vv.is_pending(evaluation) else {}
        card = None if quiet or silent else card_policy(evaluation, user_sent=user_sent, settings=settings)
        if first:
            card = Delivery.LOUD
        extra = {**extra, **first, CARD_KEY: card.value if card is not None else "none"}
        if silent and not quiet:
            extra[CARD_SKIP_KEY] = [SILENT_REEVALUATION_TR]
        elif card is None and not quiet and not user_sent and evaluation.category is not None \
                and (settings.telegram.minimal or evaluation.scores.extra.get("authority") is not None):
            extra[CARD_SKIP_KEY] = card_issues(evaluation, settings)  # why no card (panel / logs)
        if tsb is not None:
            extra["tsb"] = {"key": tsb.tsb_key, "type_name": tsb.type_name, "k": tsb.k, "k_raw": tsb.k_raw,
                            "notes": tsb.notes}
        if match.family_key:
            extra["model"] = {"family": match.family_key, "variant": match.variant_key, "tier": match.tier.value,
                              "generation": match.generation}
        update: dict[str, Any] = {
            "scores": evaluation.scores.model_copy(update={"extra": extra}),
            "report": ai.report if ai else None,
            "facts": list(new_facts),
            # 'Mevcut stok' and ❌ without a card: silent (never a Telegram card by themselves)
            "delivery": card or Delivery.SILENT,
        }
        evaluation = evaluation.model_copy(update=update)
        return listing, await self._save_evaluation(listing_id, evaluation, skip_unchanged=skip_unchanged)

    async def _show_all_card_extra(self, listing: Listing, *, quiet: bool, user_sent: bool) -> dict[str, Any]:
        """U33: ``{show_all_card: True, card: 'loud'}`` for the first verdict of a show-all listing
        that is not quiet stock and was never a card (the user wants every new one announced, ❌ too);
        else ``{}``. A listing the user sent follows its own card rule."""
        if quiet or user_sent or listing.id is None or listing.extra.get("baseline"):
            return {}
        if await queries.last_verdict_card(self.db, listing.id) is not None:
            return {}
        previous = await repo.latest_evaluation(self.db, listing.id)
        if previous is not None and (previous.scores.extra.get(SHOW_ALL_CARD_KEY) or had_card(previous)):
            return {}  # its first verdict was the announcement already (Telegram may have been off)
        if vv.focused(listing) and listing.extra.get(vv.SHOW_ALL_KEY) is not True \
                and await self._read_before(listing.id):
            return {}  # U34: a focus listing known before the focus was set is not new (no flood)
        return {SHOW_ALL_CARD_KEY: True, CARD_KEY: Delivery.LOUD.value}

    async def _read_before(self, listing_id: int) -> bool:
        """U34: the listing already has an evaluation made from more than a result row (its page or a
        corporate detail; not a ⏳ row waiting for its page): it is not a new listing any more."""
        value = await self.db.fetchval(
            "SELECT 1 FROM evaluation WHERE listing_id = ? "
            "AND lower(COALESCE(json_extract(scores_json, '$.row_level'), '')) NOT IN ('1', 'true') "
            "AND lower(COALESCE(json_extract(scores_json, '$.extra.pending_detail'), '')) NOT IN ('1', 'true') "
            "LIMIT 1", (listing_id,))
        return value is not None

    async def _save_evaluation(self, listing_id: int, evaluation: Evaluation, *, skip_unchanged: bool) -> Evaluation:
        """Store an evaluation (with its id); with ``skip_unchanged`` the newest stored one is returned
        instead when it says the same (idempotent re-evaluation runs)."""
        if skip_unchanged:
            latest = await repo.latest_evaluation(self.db, listing_id)
            if latest is not None and latest.stage is evaluation.stage \
                    and evaluation_fingerprint(latest) == evaluation_fingerprint(evaluation):
                return latest
        evaluation_id = await repo.save_evaluation(self.db, listing_id, evaluation)
        return evaluation.model_copy(update={"id": evaluation_id})

    # ------------------------------------------------------------------ internals: deep / notify

    async def _maybe_deep(
        self, listing: Listing, evaluation: Evaluation, *, user_sent: bool, stale: AiVerdict | None = None
    ) -> tuple[int | None, bool]:
        """U24 (decisions.md, 2026-11-30 evening): the AI decides every shown listing whose detail is
        known (Gözcü detail capture, corporate detail - the current stock too -, user-sent); hidden
        listings (hard rules, scam, F1-F4, a P3/P4 model that is not very cheap) never reach it, not
        even the user's own; a row-level listing waits for its page. User-sent listings run in lane U
        (one job per content), the rest in lane A with the U24 priority (favourites > P1 > P2 > the
        rest, the current stock after new listings, newest first; daily cap, persistent queue). Never a
        second ANALYZE while one is pending, parked or running; an AI decision in force is re-asked only
        when the material changed (stale, rules-spec M4). A listing the user marked ❌ gets no automatic
        AI (his decision wins). Returns ``(job_id, created)``."""
        if evaluation.category is None or listing.id is None or not listing.extra.get("detail_known"):
            return None, False
        if evaluation.scores.extra.get("hard_rule_reject") or vv.is_hidden(evaluation):
            return None, False  # U24: hidden cars never reach the AI
        if rv.authority(evaluation) == rv.AUTHORITY_RULES and not user_sent:
            return None, False  # the rules' final verdict (a favourite's km ceiling, row level)
        if user_sent:
            return await self._enqueue_deep_job(listing.id, lane=JobLane.U, requeue=False,
                                                category=evaluation.category)
        if vv.user_verdict(listing) == "alinmaz":
            return None, False
        if await actions.is_paused(self.db) or await self._active_deep_job(listing.id) is not None:
            return None, False
        if rv.ai_decision(evaluation) is not None and stale is None:
            return None, False  # the AI's decision is in force
        if rv.authority(evaluation) is None and await repo.latest_evaluation(
                self.db, listing.id, stage=Stage.DEEP) is not None and not _ai_would_bind(stale, evaluation):
            return None, False  # an evaluation made before U24 (legacy callers)
        extra = evaluation.scores.extra
        tier = evaluation.tier.value if evaluation.tier is not None else extra.get("tier")
        priority = ai_priority(tier, favourite=bool(extra.get("favourite")),
                               stock=bool(listing.extra.get("baseline") or extra.get(CURRENT_STOCK_KEY)))
        return await self._enqueue_deep_job(listing.id, lane=JobLane.A, requeue=False, category=evaluation.category,
                                            priority=priority)

    async def _active_deep_job(self, listing_id: int) -> int | None:
        """Id of an ANALYZE job of the listing that is pending, parked or running."""
        value = await self.db.fetchval(
            "SELECT id FROM job WHERE listing_id = ? AND kind = ? AND state IN (?, ?, ?) ORDER BY id DESC LIMIT 1",
            (listing_id, JobKind.ANALYZE.value, *ACTIVE_JOB_STATES),
        )
        return int(value) if value is not None else None

    async def _enqueue_deep(
        self, listing_id: int, *, lane: JobLane, requeue: bool, category: Category | None = None
    ) -> int | None:
        return (await self._enqueue_deep_job(listing_id, lane=lane, requeue=requeue, category=category))[0]

    async def _enqueue_deep_job(
        self, listing_id: int, *, lane: JobLane, requeue: bool, category: Category | None = None,
        priority: int | None = None,
    ) -> tuple[int | None, bool]:
        """Queue an ANALYZE job keyed by the listing's content (non-AI facts, attachments, cash
        price). Returns ``(job_id, created)``; an existing job with the same content is returned
        while it is pending, parked or running (``created`` False) and ignored once finished.
        Release 1.1: with ``ai.provider: none`` nothing is ever queued (rules-only verdicts)."""
        if not self.ai_enabled():
            return None, False
        listing = await repo.get_listing(self.db, listing_id)
        if listing is None:
            return None, False
        facts = [f for f in await repo.get_facts(self.db, listing_id) if not _is_ai_fact(f)]
        attachments = await repo.list_attachments(self.db, listing_id)
        cash = listing.price.cash if listing.price is not None else None
        content = short_hash(*sorted(str(f.id) for f in facts), "|", *sorted(str(a["sha256"]) for a in attachments),
                             "|", str(cash) if cash is not None else "-", length=24)
        job_id, created = await enqueue(
            self.db,
            kind=JobKind.ANALYZE,
            lane=lane,
            listing_id=listing_id,
            content_hash=content,
            priority=priority if priority is not None else default_priority(lane, category),
            payload={"user_sent": bool(listing.extra.get("user_sent")), "requested_at": to_db(now())},
            requeue=requeue,
        )
        if created:
            return job_id, True
        if requeue:
            return job_id, False
        job = await repo.get_job(self.db, job_id)
        if job is not None and job.state.value in ACTIVE_JOB_STATES:
            if JobLane(lane) is JobLane.U and job.lane is JobLane.A and job.state.value != "running":
                # U24: the user sent a listing whose automatic AI job still waits in lane A: it runs now
                await repo.promote_job(self.db, job_id, lane=JobLane.U, priority=default_priority(JobLane.U))
                wake_runners(JobLane.U)
            return job_id, False
        return None, False

    async def _material(self, listing: Listing) -> Material:
        """Images and texts of the listing inside its analysis folder (+ corporate ekspertiz PDF).

        ``has_report`` only for real ekspertiz material: a stored ekspertiz attachment (PDF with
        the ekspertiz role, or a corporate report with text) or the listing's ``has_report`` flag
        (set from such PDFs and EXTRACT images classified as ekspertiz) - rules-spec M1.
        """
        assert listing.id is not None
        cwd = self.listing_dir(listing.id)
        await asyncio.to_thread(cwd.mkdir, parents=True, exist_ok=True)
        material = Material(cwd=cwd, has_report=bool(listing.extra.get("has_report")))
        attachments = await repo.list_attachments(self.db, listing.id)
        for att in attachments:
            if att["kind"] == ATT_REPORT_PDF:
                material.has_report = True  # the raw PDF may be pruned; its derived text/pages stay
                continue
            path = self._resolved(att["path"])
            if not path.is_file() or not _inside(path, cwd):
                continue
            added = _is_added_material(path, cwd)
            if att["kind"] == ATT_IMAGE:
                material.files.append(path)
                if added:
                    material.added_files.append(path)
            elif att["kind"] == ATT_TEXT:
                text = await asyncio.to_thread(path.read_text, "utf-8", "replace")
                (material.added_texts if added else material.texts).append(text)
        if material.added_files:  # the user's later documents first: the image cap must not drop them
            later = set(material.added_files)
            material.files = [*material.added_files, *(p for p in material.files if p not in later)]
        if listing.source is ListingSource.RENEW and not any(a["kind"] in (ATT_REPORT_PDF, ATT_PDF)
                                                             for a in attachments):
            await self._corporate_report(listing, material)
        return material

    async def _corporate_report(self, listing: Listing, material: Material) -> None:
        """Download a Renew listing's ekspertiz PDF once, for F6 (only Renew: its PDF host was
        checked; the Toyota report host's robots.txt was not, so only its URL is kept).

        The PDF is an original document: it is kept under data/raw (14-day retention); its
        PII-scrubbed text is kept in the analysis folder for later ANALYZE runs.
        """
        url = listing.extra.get("ekspertiz_url")
        if not isinstance(url, str) or not url.startswith("http"):
            return
        assert listing.id is not None
        raw_dir = self.ctx.config.paths.raw_dir / RAW_REPORT_SUBDIR / str(listing.id)
        try:
            source = build_source(listing.source, self.settings)
            path = await source.download_document(self.ctx.http, url, raw_dir)
        except Exception:  # noqa: BLE001
            log.warning("corporate ekspertiz download failed", exc_info=True)
            return
        if path is None or not Path(path).is_file() or Path(path).suffix.lower() != ".pdf":
            return
        pdf = await asyncio.to_thread(read_pdf_text, Path(path))
        digest = await asyncio.to_thread(sha256_file, Path(path))
        readable = bool(pdf.has_text_layer and pdf.text.strip())
        # Without a text layer the AI never reads it: kept for the user, but no report evidence.
        await repo.add_attachment(self.db, listing.id, kind=ATT_REPORT_PDF if readable else ATT_PDF,
                                  path=self._stored(Path(path)), sha256=digest)
        if readable:
            # Layout text (X-mark tables kept as 'Parça: Durum' lines) with names, plates and VIN
            # serials scrubbed, not only phones (KVKK; ingest.intake.report_extract_text).
            text = await asyncio.to_thread(report_extract_text, pdf)
            text_path = material.cwd / "ekspertiz" / REPORT_TEXT_FILE
            await asyncio.to_thread(_write_text_sync, text_path, text)
            text_digest = await asyncio.to_thread(sha256_file, text_path)
            await repo.add_attachment(self.db, listing.id, kind=ATT_TEXT, path=self._stored(text_path),
                                      sha256=text_digest)
            material.texts.append(text)
            material.has_report = True

    async def _store_research(self, key: str, research: Any) -> None:
        if not isinstance(research, Mapping):
            return
        if not (research.get("ozet") or research.get("kaynaklar") or research.get("kronik_sorunlar")):
            return
        try:
            await put_research(self.db, key, {**dict(research), "fetched_at": to_db(now()), "from": "analyze"})
        except Exception:  # noqa: BLE001
            log.exception("research cache write failed")

    async def _publish(
        self,
        listing: Listing,
        evaluation: Evaluation,
        *,
        previous: Evaluation | None = None,
        deep_pending: bool = False,
    ) -> bool:
        """Queue the verdict for Telegram (the panel reads the DB). Filtered listings are not shown;
        baseline listings and 'Mevcut stok' evaluations are silent unless the user sent them (M3);
        the card policy of decisions.md U13 / U14 decides the rest (:func:`card_policy`; the outbox
        keeps one automatic card per listing in minimal mode). The first verdict of a listing
        carries its main photo (spec 8: photo + caption). U33/U34: the announcement of a new show-all /
        focus listing also leaves its panel notice (even with Telegram off)."""
        announce = bool(evaluation.scores.extra.get(SHOW_ALL_CARD_KEY))
        if announce:
            await self._announce_show_all(listing, evaluation)
        if not self._will_publish(listing, evaluation, previous):
            return False
        try:
            verdict = build_verdict(listing, evaluation, settings=self.settings, deep_pending=deep_pending,
                                    previous=previous if previous is not None and previous.id != evaluation.id else None)
            photo = await self._verdict_photo(listing, evaluation, previous)
            await enqueue_verdict(self.db, verdict, chat_id=telegram_chat_id(self.ctx), settings=self.settings,
                                  photo=photo, listing=listing, evaluation=evaluation, show_all=announce,
                                  focus=announce and vv.focused(listing) and self.settings.focus.notify_active)
        except Exception:  # noqa: BLE001 - a notification problem must not lose the evaluation
            log.exception("verdict could not be queued for listing %s", listing.id)
            return False
        self._spawn(flush_outbox(self.ctx))
        return True

    async def _announce_show_all(self, listing: Listing, evaluation: Evaluation) -> bool:
        """U33: the panel notice of a new show-all listing (the Telegram card is :meth:`_publish`);
        once per listing. Returns whether a notice was created."""
        if listing.id is None:
            return False
        label = self.settings.focus.label if vv.focused(listing) else None
        try:
            _id, created = await notice.add_notice(
                self.db, kind=notice.KIND_NEW, text=show_all_notice_text(listing, evaluation, focus_label=label),
                listing_id=listing.id, key=f"{SHOW_ALL_NOTICE_PREFIX}:{listing.id}:yeni")
        except Exception:  # noqa: BLE001 - a notice problem must not lose the evaluation
            log.exception("notice of new listing %s could not be stored", listing.id)
            return False
        return created

    def _will_publish(self, listing: Listing, evaluation: Evaluation, previous: Evaluation | None = None) -> bool:
        """Whether :meth:`_publish` would queue this evaluation for Telegram: a shown verdict with a
        card (:func:`card_policy`: decisions.md U13, minimal mode U14; ❌ only for the user's own
        listings), never a quiet stock verdict of a listing the user did not send."""
        if evaluation.category is None or not telegram_enabled(self.ctx):
            return False
        user_sent = bool(listing.extra.get("user_sent"))
        if not user_sent and (listing.extra.get("baseline") or is_current_stock(evaluation)):
            return False
        if not user_sent and vv.user_verdict(listing) is not None:
            return False  # U25: the user already decided this car ('Benim kararım'); his decision wins
        if evaluation.scores.extra.get(SHOW_ALL_CARD_KEY):
            return True  # U33: a new show-all listing is announced whatever its verdict
        shown_before = had_card(previous) and (previous is None or previous.id != evaluation.id)
        return card_policy(evaluation, user_sent=user_sent, settings=self.settings,
                           shown_before=shown_before) is not None

    async def _verdict_photo(self, listing: Listing, evaluation: Evaluation, previous: Evaluation | None) -> Path | None:
        """Main photo for the first verdict that reaches Telegram (None afterwards; a ⏳ İnceleniyor row
        verdict before it never was a card, U16). U24: the first automatic card usually comes with the
        AI's decision (a deep evaluation), so the stage does not matter - only whether a card went out."""
        if listing.id is None:
            return None
        if had_card(previous) and previous is not None and previous.id != evaluation.id:
            return None
        if await queries.last_verdict_card(self.db, listing.id) is not None:
            return None
        return await self.main_photo(listing.id)

    async def main_photo(self, listing_id: int) -> Path | None:
        """The listing's main photo (lowest number) when its file exists."""
        photos = [a for a in await repo.list_attachments(self.db, listing_id) if a["kind"] == ATT_PHOTO]
        ranked = sorted(photos, key=lambda a: (photo_index(str(a["path"])) or 999, int(a["id"])))
        for att in ranked:
            path = self._resolved(att["path"])
            if path.is_file():
                return path
        return None

    def _collect(self, result: ProcessResult, outcome: Outcome, *, channel: Channel) -> None:
        result.listing_ids.append(outcome.listing_id)
        if outcome.evaluation is not None:
            result.evaluations.append(outcome.evaluation)
        if outcome.job_id is not None:
            result.job_ids.append(outcome.job_id)
            result.messages.append(f"🔎 Derin analiz (Claude) kuyruğa alındı (iş #{outcome.job_id})."
                                   if outcome.job_created else f"🔎 Derin analiz zaten kuyrukta (iş #{outcome.job_id}).")
        listing, evaluation = outcome.listing, outcome.evaluation
        if listing is None or evaluation is None:
            return
        if evaluation.category is None and channel in (Channel.TELEGRAM, Channel.WATCH_FOLDER):
            result.messages.append(filtered_text(listing, evaluation))
        elif evaluation.category is not None and channel is Channel.WATCH_FOLDER:
            result.messages.append(build_verdict(listing, evaluation, settings=self.settings).headline)
