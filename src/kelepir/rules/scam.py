"""Scam score (spec 6.4). Owner: C (rules).

Weighted: one decisive signal (deposit request, foreign number, external payment link,
'yurt dışında / askerde' + shipping/çekici delivery, 'güvenli kapora', 'noter onayı için
kapora') or >= 2 soft signals -> high. Low price alone -> only a 'çok ucuz — doğrula' banner.
Same photo + same plate/attributes = duplicate, not scam.

Signal sources: ``FactSheet.scam_signals`` (codes from config/rules.yaml ``scam``, or free text
from the AI, which counts as a soft signal) and active keyword hits of the ``scam_decisive`` /
``scam_soft`` groups (the keyword id is the signal). Each distinct signal counts once. The
price never enters the score (docs/research/review_evaluation_correctness.json: single-signal
triggers such as "price alone" or "any WhatsApp mention" caused false alarms).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import Field

from kelepir.config.schemas import ScamRules
from kelepir.core.enums import FactField, KeywordGroup
from kelepir.core.models import FactSheet, KeywordHit, KModel, Listing
from kelepir.rules._text import fold

VERY_CHEAP_BANNER = "çok ucuz — doğrula"

# Turkish texts for the default signal codes (contracts §4.1 and config/rules.yaml).
SIGNAL_TR: dict[str, str] = {
    "deposit_request": "kapora / ön ödeme isteniyor",
    "foreign_number": "yabancı telefon numarası",
    "external_payment_link": "site dışı ödeme bağlantısı",
    "abroad_shipping": "satıcı yurt dışında/askerde, araç kargo/çekiciyle teslim",
    "safe_deposit": "'güvenli kapora' talebi",
    "notary_deposit": "'noter onayı için kapora' talebi",
    "whatsapp_only": "yalnız WhatsApp ile iletişim",
    "seller_abroad": "satıcı yurt dışında / ulaşılamıyor",
    "refuses_plate_vin": "plaka/şasi vermiyor",
    "refuses_ekspertiz": "bağımsız ekspertize izin vermiyor",
    "new_account_single_listing": "yeni hesap, tek ilan",
    "iban_not_owner": "ruhsat sahibi dışında IBAN",
    "rushed_notary": "aceleyle mesai bitiminde noter",
    "dont_negotiate": "'fiyat konuşmayın' talimatı",
    "duplicate_photos": "fotoğraflar başka ilanda da kullanılmış",
    "remote_access": "uzaktan erişim / onay kodu isteği",
    "city_plate_mismatch": "şehir ile plaka/ilan konumu uyuşmuyor",
    "shipping_delivery": "kargo/çekici ile teslim teklifi",
    # fact values of config/keywords.yaml scam rules
    "deposit_mention": "ilanda kapora sözü geçiyor",
    "abroad": "satıcı yurt dışında / askerde",
    "shipping": "kargo/çekici ile teslim teklifi",
    "dont_discuss_price": "'fiyat konuşmayın' talimatı",
    "iban_shared": "ilanda IBAN / havale bilgisi",
}
# config/keywords.yaml scam rule id -> signal code (a hit without a fact still counts once and is
# shown in Turkish, never by its internal id).
KEYWORD_SIGNALS: dict[str, str] = {
    "kapora_iste": "deposit_request",
    "guvenli_kapora": "safe_deposit",
    "noter_kapora": "notary_deposit",
    "odeme_linki": "external_payment_link",
    "yabanci_numara": "foreign_number",
    "kapora_mention": "deposit_mention",
    "sadece_whatsapp": "whatsapp_only",
    "yurt_disi": "abroad",
    "kargo_teslim": "shipping",
    "fiyat_konusmayin": "dont_discuss_price",
    "iban_paylasim": "iban_shared",
}


class ScamAssessment(KModel):
    score: float = 0.0
    level: Literal["low", "medium", "high"] = "low"
    decisive: list[str] = Field(default_factory=list)
    soft: list[str] = Field(default_factory=list)
    banner: str | None = None

    def signals_tr(self) -> list[str]:
        """Turkish texts of all signals (free-text AI signals are shown as written; an unknown
        snake_case code is never shown by its id)."""
        return [_signal_text(s) for s in (*self.decisive, *self.soft)]


def _signal_text(code: str) -> str:
    text = SIGNAL_TR.get(code) or SIGNAL_TR.get(KEYWORD_SIGNALS.get(code, ""))
    if text:
        return text
    if "_" in code and " " not in code:
        return "şüpheli ifade (dolandırıcılık işareti)"
    return code


def _code(text: str) -> str:
    """Normalise a signal code or free text for comparison (folded, single spaces)."""
    return " ".join(fold(text).replace("-", "_").split())


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def assess_scam(
    listing: Listing,
    facts: FactSheet,
    keyword_hits: Sequence[KeywordHit],
    *,
    r: float | None,
    very_cheap_r: float,
    rules: ScamRules,
) -> ScamAssessment:
    """Scam level from decisive/soft signals (facts + keyword hits); r only drives the banner."""
    decisive_codes = {_code(s) for s in rules.decisive_signals}
    decisive: list[str] = []
    soft: list[str] = []
    for signal in facts.scam_signals:
        code = _code(signal)
        (decisive if code in decisive_codes else soft).append(code)
    # A hit that already produced a scam_signal fact (evidence = matched text) counts once.
    counted = {_code(f.evidence) for f in facts.provenance.get(FactField.SCAM_SIGNAL, ()) if f.evidence}
    for hit in keyword_hits:
        if not hit.active or _code(hit.matched_text) in counted:
            continue
        signal = _code(KEYWORD_SIGNALS.get(hit.keyword_id, hit.keyword_id))
        if hit.group == KeywordGroup.SCAM_DECISIVE:
            decisive.append(signal)
        elif hit.group == KeywordGroup.SCAM_SOFT:
            soft.append(signal)
    decisive = _unique(decisive)
    soft = [s for s in _unique(soft) if s not in decisive]
    score = rules.decisive_weight * len(decisive) + rules.soft_weight * len(soft)
    if score >= rules.high_threshold:
        level: Literal["low", "medium", "high"] = "high"
    elif score >= rules.medium_threshold and score > 0:
        level = "medium"
    else:
        level = "low"
    banner = VERY_CHEAP_BANNER if r is not None and r <= very_cheap_r else None
    return ScamAssessment(score=score, level=level, decisive=decisive, soft=soft, banner=banner)
