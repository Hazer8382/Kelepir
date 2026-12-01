"""U25 '🔍 İnceleme' triggers (decisions.md U25, user decision 2026-11-30 evening). Owner: C (rules).

"kafanın karıştığı yerde İnceleme diye bir kısım oluştur, ben etiketlerim, tek tıkla eleyelim veya
alalım." A car that passes the hard rules (nothing hidden) but has one of these findings gets no
automatic verdict: the panel lists it under '🔍 İnceleme' with the reason in one line and the user
decides with one click (no Telegram card):

- a front fender (left/right) REPLACED: conflicts with calibration #4 (the user bought such a
  Megane), so the user decides case by case;
- local paint on any pillar (A/B/C/D), on a podye or on a sill (config/rules.yaml gives these
  statuses severity X instead of R), a paintless dent repair on a C/D pillar, and the listing text
  'arka direkte lokal boya' (keywords.yaml ``arka_direk_lokal``);
- damage information missing or contradictory on the hood, the roof, a front fender or a pillar:
  the part is named but its state is 'belirtilmemiş' / unreadable / carries a damage note, two
  sources disagree (original vs worked, paint vs replaced), or the listing says 'hatasız' /
  'boyasız' while a front fender or a pillar shows work;
- round 5: two sources disagreeing on any other part in a way that changes its severity
  (:attr:`kelepir.rules.damage.DamageAssessment.conflicts`, e.g. a trunk lid 'orijinal' on the
  diagram but listed under 'Boyalı Parçalar'): never a silent pick.

A hood or roof with any work is R (hidden) before this module is asked, and so is every other hard
rule; the AI's own 'INCELE' verdict is handled in :mod:`kelepir.rules.decision`.
"""

from __future__ import annotations

from collections.abc import Sequence

from kelepir.core.enums import Part, PartStatus
from kelepir.core.models import FactSheet, KeywordHit, damage_field
from kelepir.rules._text import fold
from kelepir.rules.damage import DamageAssessment
from kelepir.rules.labels import STATUS_TR, part_text

FRONT_FENDERS: tuple[Part, ...] = (Part.FRONT_LEFT_FENDER, Part.FRONT_RIGHT_FENDER)
PILLARS: tuple[Part, ...] = (
    Part.A_PILLAR_LEFT, Part.A_PILLAR_RIGHT, Part.B_PILLAR_LEFT, Part.B_PILLAR_RIGHT,
    Part.C_PILLAR_LEFT, Part.C_PILLAR_RIGHT, Part.D_PILLAR_LEFT, Part.D_PILLAR_RIGHT,
)
REAR_PILLARS: frozenset[Part] = frozenset(
    {Part.C_PILLAR_LEFT, Part.C_PILLAR_RIGHT, Part.D_PILLAR_LEFT, Part.D_PILLAR_RIGHT}
)
PODYE_SILL: tuple[Part, ...] = (Part.PODYE_LEFT, Part.PODYE_RIGHT, Part.SILL_LEFT, Part.SILL_RIGHT)
# Parts whose missing or contradictory information is the user's call (U25).
WATCHED_PARTS: tuple[Part, ...] = (Part.HOOD, Part.ROOF, *FRONT_FENDERS, *PILLARS)
_REPLACED = frozenset({PartStatus.REPLACED, PartStatus.WELDED})
_PAINT = frozenset({PartStatus.LOCAL_PAINTED, PartStatus.PAINTED, PartStatus.PUTTY, PartStatus.STRAIGHTENED})
_WORKED = frozenset(
    {
        PartStatus.LOCAL_PAINTED, PartStatus.PAINTED, PartStatus.PUTTY, PartStatus.STRAIGHTENED,
        PartStatus.REPLACED, PartStatus.WELDED,
    }
)
# keywords.yaml seller_claim 'hatasiz_boyasiz' words that claim a clean body ('tramersiz' and
# 'kazasız' say nothing about paint).
_CLEAN_CLAIM_WORDS = ("hatasiz", "boyasiz", "degisensiz", "hasarsiz")
REAR_PILLAR_LOCAL_KEYWORD = "arka_direk_lokal"
CLEAN_CLAIM_KEYWORD = "hatasiz_boyasiz"


def _status(damage: DamageAssessment, part: Part) -> PartStatus | None:
    return damage.statuses.get(part)


def _known_statuses(facts: FactSheet, part: Part, low_confidence: float) -> set[PartStatus]:
    """Every known status the sources state for a part (low-confidence reads do not count)."""
    found: set[PartStatus] = set()
    for fact in facts.provenance.get(damage_field(part), ()):
        if fact.confidence < low_confidence:
            continue
        try:
            dp = fact.as_damage_part()
        except ValueError:
            dp = None
        if dp is not None and dp.status is not PartStatus.UNKNOWN:
            found.add(dp.status)
    merged = facts.damage.get(part)
    if merged is not None and merged.status is not PartStatus.UNKNOWN and merged.confidence >= low_confidence:
        found.add(merged.status)
    return found


def _clean_claim(hits: Sequence[KeywordHit]) -> str | None:
    """The listing's 'hatasız' / 'boyasız' / 'değişensiz' claim (an active, not negated hit)."""
    for hit in hits:
        if hit.keyword_id != CLEAN_CLAIM_KEYWORD or not hit.active:
            continue
        folded = fold(hit.matched_text)
        if any(word in folded for word in _CLEAN_CLAIM_WORDS):
            return hit.matched_text.strip()
    return None


def inceleme_reasons(
    damage: DamageAssessment,
    facts: FactSheet,
    hits: Sequence[KeywordHit] = (),
    *,
    low_confidence: float = 0.6,
) -> list[str]:
    """Turkish one-liners of every U25 İnceleme trigger of a car (empty = none)."""
    reasons: list[str] = []
    for part in FRONT_FENDERS:
        if _status(damage, part) in _REPLACED:
            reasons.append(f"{part_text(part)} değişen: kararı sen ver (kalibrasyon #4'te böyle bir Megane alındı)")
    for part in (*PILLARS, *PODYE_SILL):
        status = _status(damage, part)
        if status is PartStatus.LOCAL_PAINTED:
            reasons.append(f"{part_text(part)} lokal boyalı")
        elif status is PartStatus.PDR and part in REAR_PILLARS:
            reasons.append(f"{part_text(part)} boyasız göçük düzeltmeli")
    if any(h.active and h.keyword_id == REAR_PILLAR_LOCAL_KEYWORD for h in hits):
        reasons.append("ilan metninde arka direkte lokal boya var")
    for part in WATCHED_PARTS:
        if _status(damage, part) is PartStatus.UNKNOWN:
            reasons.append(f"{part_text(part)}: durum belirtilmemiş / okunamadı")
            continue
        known = _known_statuses(facts, part, low_confidence)
        if PartStatus.ORIGINAL in known and known & _WORKED:
            worked = sorted(STATUS_TR[s] for s in known & _WORKED)
            reasons.append(f"{part_text(part)}: kaynaklar çelişiyor (orijinal ve {', '.join(worked)})")
        elif known & _PAINT and known & _REPLACED:
            names = [STATUS_TR[s] for s in sorted(known & (_PAINT | _REPLACED), key=lambda s: s.rank or 0)]
            reasons.append(f"{part_text(part)}: kaynaklar çelişiyor ({' ve '.join(names)})")
    # Round 5: any other part whose sources disagree in a way that changes its severity (never a
    # silent pick of the worst reading).
    for part, statuses in damage.conflicts.items():
        if part not in WATCHED_PARTS:
            names = [STATUS_TR[s] for s in statuses]
            reasons.append(f"{part_text(part)}: kaynaklar çelişiyor ({' ve '.join(names)})")
    claim = _clean_claim(hits)
    if claim:
        worked_parts = [p for p in (*FRONT_FENDERS, *PILLARS) if _status(damage, p) in _WORKED]
        if worked_parts:
            names = ", ".join(part_text(p) for p in worked_parts)
            reasons.append(f"ilanda '{claim}' yazıyor ama {names} işlemli görünüyor")
    return list(dict.fromkeys(reasons))


__all__ = [
    "CLEAN_CLAIM_KEYWORD",
    "FRONT_FENDERS",
    "PILLARS",
    "PODYE_SILL",
    "REAR_PILLAR_LOCAL_KEYWORD",
    "WATCHED_PARTS",
    "inceleme_reasons",
]
