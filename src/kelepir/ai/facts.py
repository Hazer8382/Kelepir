"""Facts: merge and conversion of AI outputs (spec 7). Owner: E (ai).

Merge policy (``merge_facts``, deterministic, also used at Stage 1 without AI):

- Maximum severity wins (``PartStatus.rank``; flags ``True`` beats ``False``; LPG
  present > removed > none; km rollback documented > inferred; tramer: the larger known total).
- ``unknown``/'görünmüyor' never overrides a known value; it is simply not a claim.
- Low-confidence facts (confidence < ``low_confidence``, typically image reads) on hard-rule
  parts and hard-rule flags count as unknown: they can neither clear nor trigger a rule; the rule
  engine then asks the question instead.
- A finding is never cleared by another source, whatever its trust ("listing vs report conflict
  -> maximum severity wins", spec 6.1; so a lower-trust source can never clear a higher-severity
  finding). ``FactSource.trust`` only breaks ties (which fact's source/evidence is shown) and
  picks plain values (km, fuel, ...). This matches rules.damage, which re-evaluates every
  confident provenance fact per part with the per-part severity table.
- Conflicts are listed in ``FactSheet.conflicts`` (Turkish); every fact is kept in
  ``FactSheet.provenance``. The category is recomputed by the caller after every merge.

Converters: ``raw_listing_from_extract`` (EXTRACT -> RawListing), ``raw_listings_from_result_rows``
(result-list screenshots), ``facts_from_analyze``, ``ai_verdict_from_analyze``,
``report_from_analyze`` and the deterministic note parser ``facts_from_note``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from typing import Any

from kelepir.config.loader import load_keywords
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    Category,
    Channel,
    FactField,
    FactSource,
    FilterStep,
    KmRollback,
    ListingSource,
    LpgState,
    Part,
    PartStatus,
    RawField,
    Visibility,
)
from kelepir.core.models import (
    DamagePart,
    EkspertizInfo,
    Fact,
    FactSheet,
    RawListing,
    Reason,
    TramerInfo,
    TramerRecord,
    canonical_json,
    damage_field,
)
from kelepir.core.timeutil import now
from kelepir.normalize.damage_text import STOP_TOKENS, TOKEN_RE, find_parts, negated_after, parse_damage_text
from kelepir.normalize.keywords import KeywordEngine, compile_keywords
from kelepir.normalize.text import scrub_pii

LOW_CONFIDENCE = 0.6
WEAK_TRUST = 2  # effective trust of a low-confidence fact (tie-breaks and plain values only)

# Parts with an R or X outcome in the user's rules (spec 0, 6.1): hood, roof, pillars, podye,
# chassis, sills, bulkhead, roof rails, floor, trunk floor and the welded rear fenders.
HARD_RULE_PARTS: frozenset[Part] = frozenset(
    {
        Part.HOOD,
        Part.ROOF,
        Part.GLASS_ROOF,
        Part.REAR_LEFT_FENDER,
        Part.REAR_RIGHT_FENDER,
        Part.A_PILLAR_LEFT,
        Part.A_PILLAR_RIGHT,
        Part.B_PILLAR_LEFT,
        Part.B_PILLAR_RIGHT,
        Part.C_PILLAR_LEFT,
        Part.C_PILLAR_RIGHT,
        Part.D_PILLAR_LEFT,
        Part.D_PILLAR_RIGHT,
        Part.PODYE_LEFT,
        Part.PODYE_RIGHT,
        Part.CHASSIS_FRONT_LEFT,
        Part.CHASSIS_FRONT_RIGHT,
        Part.CHASSIS_REAR_LEFT,
        Part.CHASSIS_REAR_RIGHT,
        Part.SILL_LEFT,
        Part.SILL_RIGHT,
        Part.FRONT_BULKHEAD,
        Part.ROOF_RAIL_LEFT,
        Part.ROOF_RAIL_RIGHT,
        Part.FLOOR,
        Part.TRUNK_FLOOR,
    }
)

BOOL_FLAGS: tuple[str, ...] = (
    FactField.HEAVY_DAMAGE.value,
    FactField.FLOOD_FIRE.value,
    FactField.AIRBAG_DEPLOYED.value,
    FactField.TAXI_COMMERCIAL.value,
    FactField.FLEET_RENTAL.value,
    FactField.MA_PLATE.value,
    FactField.OTV_EXEMPT_RECENT.value,
    FactField.PROXY_SALE.value,
    FactField.FULL_REPAINT.value,
    FactField.FILM_PPF.value,
)
# Flags that decide F4 or an R; low-confidence readings of these count as unknown.
HARD_FLAGS: frozenset[str] = frozenset(
    {
        FactField.HEAVY_DAMAGE.value,
        FactField.FLOOD_FIRE.value,
        FactField.AIRBAG_DEPLOYED.value,
        FactField.TAXI_COMMERCIAL.value,
        FactField.MA_PLATE.value,
        FactField.OTV_EXEMPT_RECENT.value,
        FactField.PROXY_SALE.value,
        FactField.FULL_REPAINT.value,
        FactField.LPG.value,
        FactField.KM_ROLLBACK.value,
        FactField.TRAMER.value,
    }
)
_LIST_TARGETS: dict[str, str] = {
    FactField.MECHANICAL.value: "mechanical",
    FactField.LEGAL.value: "legal",
    FactField.SCAM_SIGNAL.value: "scam_signals",
    FactField.MOTIVATED_SIGNAL.value: "motivated_signals",
    FactField.NOTE.value: "notes",
}
_LPG_SEVERITY = {LpgState.NONE: 0, LpgState.REMOVED: 1, LpgState.PRESENT: 2}
_KM_SEVERITY = {KmRollback.INFERRED: 1, KmRollback.DOCUMENTED: 2}

SOURCE_LABELS: dict[FactSource, str] = {
    FactSource.LISTING: "ilan",
    FactSource.REPORT: "ekspertiz raporu",
    FactSource.SELLER_PHONE: "satıcı (telefon)",
    FactSource.PHOTO: "fotoğraf",
    FactSource.USER: "kullanıcı",
    FactSource.CORPORATE_JSON: "kurumsal kaynak",
    FactSource.ALERT_MAIL: "e-posta",
}
_FIELD_LABELS: dict[str, str] = {
    "heavy_damage": "Ağır hasar kaydı",
    "flood_fire": "Sel/yangın",
    "airbag_deployed": "Airbag",
    "taxi_commercial": "Taksi/ticari geçmiş",
    "fleet_rental": "Filo/kiralık geçmişi",
    "ma_plate": "MA plaka",
    "otv_exempt_recent": "ÖTV muafiyeti (<5 yıl)",
    "proxy_sale": "Vekaletle satış",
    "full_repaint": "Komple boya",
    "film_ppf": "Film/PPF",
    "lpg": "LPG",
    "km_rollback": "Km düşürme",
    "tramer": "Tramer",
    "km": "Km",
    "model_year": "Model yılı",
    "fuel": "Yakıt",
    "gearbox": "Vites",
}


# =========================================================================== merge machinery


@dataclass(frozen=True)
class _Claim:
    fact: Fact
    severity: float
    trust: int
    order: int
    value: Any


def _source(fact: Fact) -> FactSource:
    return FactSource(fact.source)


def _effective_trust(fact: Fact, low_confidence: float) -> int:
    trust = _source(fact).trust
    if fact.confidence < low_confidence:
        trust = min(trust, WEAK_TRUST)
    return trust


def _resolve(claims: Sequence[_Claim]) -> _Claim | None:
    """Maximum severity wins; ties go to the higher trust, then the later fact."""
    if not claims:
        return None
    return max(claims, key=lambda c: (c.severity, c.trust, c.order))


def _src_label(fact: Fact) -> str:
    return SOURCE_LABELS.get(_source(fact), str(fact.source))


def _describe_conflicts(label: str, claims: Sequence[_Claim], winner: _Claim, render: Any) -> list[str]:
    distinct = {canonical_json(render(c.value)) for c in claims}
    if len(distinct) <= 1:
        return []
    parts = ", ".join(f"{_src_label(c.fact)} '{render(c.value)}'" for c in claims)
    return [f"{label}: {parts} — en ağır durum esas alındı ('{render(winner.value)}')."]


# =========================================================================== value coercion


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        folded = fold_tr(value).strip()
        if folded in {"true", "evet", "var", "1", "yes"}:
            return True
        if folded in {"false", "hayir", "yok", "0", "no"}:
            return False
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        digits = re.sub(r"[^\d]", "", value)
        return int(digits) if digits and len(digits) <= 12 else None
    return None


def _clamp_conf(value: Any, default: float = 0.5) -> float:
    try:
        conf = float(value)
    except (TypeError, ValueError):
        return default
    if conf != conf:  # NaN
        return default
    if conf > 1.0 and conf <= 100.0:
        conf /= 100.0
    return min(1.0, max(0.0, conf))


def _part_status(value: Any) -> tuple[PartStatus | None, int | None]:
    status_raw: Any = value
    microns: Any = None
    if isinstance(value, Mapping):
        status_raw = value.get("status")
        microns = value.get("microns")
    status: PartStatus | None = None
    if isinstance(status_raw, str):
        try:
            status = PartStatus(status_raw)
        except ValueError:
            status = None
    mic = _as_int(microns)
    return status, mic if mic is not None and mic >= 0 else None


def _as_lpg(value: Any) -> LpgState | None:
    if isinstance(value, LpgState):
        return value
    if isinstance(value, str):
        try:
            return LpgState(value)
        except ValueError:
            return None
    return None


def _as_km_rollback(value: Any) -> tuple[bool, KmRollback | None]:
    """(known, value): ``False``/'none' = known absence; documented/inferred = present."""
    if value is False or value is None or value in ("none", "no", "false"):
        return (value is not None), None
    if isinstance(value, str):
        try:
            return True, KmRollback(value)
        except ValueError:
            return False, None
    if value is True:
        return True, KmRollback.INFERRED
    return False, None


def _as_tramer(value: Any) -> TramerInfo | None:
    if isinstance(value, TramerInfo):
        return value
    if isinstance(value, Mapping):
        try:
            return TramerInfo.model_validate(value)
        except ValueError:
            return None
    return None


def _as_ekspertiz(value: Any) -> EkspertizInfo | None:
    if isinstance(value, EkspertizInfo):
        return value
    if isinstance(value, Mapping):
        try:
            return EkspertizInfo.model_validate(value)
        except ValueError:
            return None
    if value is True:
        return EkspertizInfo(present=True)
    return None


def _fmt_tl(amount: int | None) -> str:
    if amount is None:
        return "?"
    return f"{amount:,}".replace(",", ".") + " TL"


# =========================================================================== merge


def merge_facts(
    facts: Sequence[Fact],
    *,
    low_confidence: float = LOW_CONFIDENCE,
    hard_rule_parts: Collection[Part] | None = None,
) -> FactSheet:
    """Merge all facts of a listing into a FactSheet (see the module docstring for the policy)."""
    hard_parts = frozenset(hard_rule_parts) if hard_rule_parts is not None else HARD_RULE_PARTS
    provenance: dict[str, list[Fact]] = {}
    damage_facts: dict[Part, list[tuple[int, Fact]]] = {}
    by_field: dict[str, list[tuple[int, Fact]]] = {}
    for order, fact in enumerate(facts):
        provenance.setdefault(fact.field, []).append(fact)
        part = fact.part
        if part is not None:
            damage_facts.setdefault(part, []).append((order, fact))
        else:
            by_field.setdefault(fact.field, []).append((order, fact))

    conflicts: list[str] = []
    damage = _merge_damage(damage_facts, hard_parts, low_confidence, conflicts)

    flags: dict[str, bool | None] = {}
    for field in BOOL_FLAGS:
        flags[field] = _merge_bool(field, by_field.pop(field, []), low_confidence, conflicts)
    lpg = _merge_lpg(by_field.pop(FactField.LPG.value, []), low_confidence, conflicts)
    km_rollback = _merge_km_rollback(by_field.pop(FactField.KM_ROLLBACK.value, []), low_confidence, conflicts)
    tramer = _merge_tramer(by_field.pop(FactField.TRAMER.value, []), low_confidence, conflicts)
    ekspertiz = _merge_ekspertiz(by_field.pop(FactField.EKSPERTIZ.value, []))

    lists: dict[str, list[str]] = {target: [] for target in _LIST_TARGETS.values()}
    for field, target in _LIST_TARGETS.items():
        items = by_field.pop(field, [])
        for _order, fact in items:
            if field == FactField.SCAM_SIGNAL.value and fact.confidence < low_confidence:
                continue
            text = _list_value(fact.value)
            if text and all(text.casefold() != t.casefold() for t in lists[target]):
                lists[target].append(text)

    values: dict[str, Any] = {}
    for field, items in by_field.items():
        merged = _merge_value(field, items, low_confidence, conflicts)
        if merged is not None:
            values[field] = merged

    return FactSheet(
        damage=damage,
        heavy_damage=flags[FactField.HEAVY_DAMAGE.value],
        flood_fire=flags[FactField.FLOOD_FIRE.value],
        airbag_deployed=flags[FactField.AIRBAG_DEPLOYED.value],
        lpg=lpg,
        taxi_commercial=flags[FactField.TAXI_COMMERCIAL.value],
        fleet_rental=flags[FactField.FLEET_RENTAL.value],
        ma_plate=flags[FactField.MA_PLATE.value],
        otv_exempt_recent=flags[FactField.OTV_EXEMPT_RECENT.value],
        proxy_sale=flags[FactField.PROXY_SALE.value],
        km_rollback=km_rollback,
        full_repaint=flags[FactField.FULL_REPAINT.value],
        film_ppf=flags[FactField.FILM_PPF.value],
        tramer=tramer,
        ekspertiz=ekspertiz,
        mechanical=lists["mechanical"],
        legal=lists["legal"],
        scam_signals=lists["scam_signals"],
        motivated_signals=lists["motivated_signals"],
        notes=lists["notes"],
        values=values,
        provenance=provenance,
        conflicts=conflicts,
    )


def _merge_damage(
    grouped: Mapping[Part, list[tuple[int, Fact]]],
    hard_parts: frozenset[Part],
    low_confidence: float,
    conflicts: list[str],
) -> dict[Part, DamagePart]:
    out: dict[Part, DamagePart] = {}
    for part in sorted(grouped, key=lambda p: list(Part).index(p)):
        claims: list[_Claim] = []
        readings: list[int] = []
        for order, fact in grouped[part]:
            status, microns = _part_status(fact.value)
            if part in hard_parts and fact.confidence < low_confidence:
                continue  # low-confidence read on a hard-rule part counts as unknown
            if microns is not None:
                readings.append(microns)
            if status is None or status is PartStatus.UNKNOWN:
                continue
            rank = status.rank
            claims.append(
                _Claim(fact=fact, severity=float(rank if rank is not None else -1),
                       trust=_effective_trust(fact, low_confidence), order=order, value=status)
            )
        winner = _resolve(claims)
        microns_out = max(readings) if readings else None
        if winner is None:
            last = grouped[part][-1][1]
            out[part] = DamagePart(part=part, status=PartStatus.UNKNOWN, microns=microns_out, source=last.source,
                                   confidence=last.confidence, evidence=last.evidence)
            continue
        conflicts.extend(_describe_conflicts(part.label_tr, claims, winner, lambda s: PartStatus(s).label_tr))
        out[part] = DamagePart(
            part=part,
            status=winner.value,
            microns=microns_out,
            source=winner.fact.source,
            confidence=winner.fact.confidence,
            evidence=winner.fact.evidence,
        )
    return out


def _merge_bool(field: str, items: Iterable[tuple[int, Fact]], low_confidence: float,
                conflicts: list[str]) -> bool | None:
    claims: list[_Claim] = []
    for order, fact in items:
        value = _as_bool(fact.value)
        if value is None:
            continue
        if field in HARD_FLAGS and fact.confidence < low_confidence:
            continue
        claims.append(_Claim(fact, 1.0 if value else 0.0, _effective_trust(fact, low_confidence), order, value))
    winner = _resolve(claims)
    if winner is None:
        return None
    conflicts.extend(
        _describe_conflicts(_FIELD_LABELS.get(field, field), claims, winner,
                            lambda v: "evet" if v else "hayır")
    )
    return bool(winner.value)


# Sources whose explicit 'LPG yok' settles a weak (low-confidence) LPG cue: the user himself and
# an inspection report. A seller/listing/photo 'yok' does not (spec 5.4: no LPG cue for ALINIR).
_LPG_SETTLING_SOURCES = frozenset({FactSource.USER, FactSource.REPORT})


def _merge_lpg(items: Iterable[tuple[int, Fact]], low_confidence: float, conflicts: list[str]) -> LpgState:
    claims: list[_Claim] = []
    weak_cues: list[Fact] = []
    for order, fact in items:
        state = _as_lpg(fact.value)
        if state is None or state is LpgState.UNKNOWN:
            continue
        if fact.confidence < low_confidence:
            if state in (LpgState.PRESENT, LpgState.REMOVED):
                weak_cues.append(fact)  # cannot reject, but must reopen the question (review M2)
            continue
        claims.append(_Claim(fact, float(_LPG_SEVERITY[state]), _effective_trust(fact, low_confidence), order, state))
    winner = _resolve(claims)
    if winner is None:
        return LpgState.UNKNOWN
    labels = {LpgState.NONE: "yok", LpgState.REMOVED: "sökülmüş", LpgState.PRESENT: "var"}
    conflicts.extend(_describe_conflicts("LPG", claims, winner, lambda s: labels[LpgState(s)]))
    if winner.value is LpgState.NONE and weak_cues and not any(
        c.value is LpgState.NONE and _source(c.fact) in _LPG_SETTLING_SOURCES for c in claims
    ):
        cue = weak_cues[-1]
        conflicts.append(
            f"LPG: {_src_label(cue)} düşük güvenle '{labels[LpgState(cue.value)]}' diyor "
            f"({cue.evidence or 'ipucu'}); 'yok' beyanına rağmen soru açık."
        )
        return LpgState.UNKNOWN
    return LpgState(winner.value)


def _merge_km_rollback(items: Iterable[tuple[int, Fact]], low_confidence: float,
                       conflicts: list[str]) -> KmRollback | None:
    claims: list[_Claim] = []
    for order, fact in items:
        known, value = _as_km_rollback(fact.value)
        if not known or fact.confidence < low_confidence:
            continue
        severity = float(_KM_SEVERITY[value]) if value is not None else 0.0
        claims.append(_Claim(fact, severity, _effective_trust(fact, low_confidence), order, value))
    winner = _resolve(claims)
    if winner is None:
        return None
    labels = {None: "yok", KmRollback.INFERRED: "şüpheli", KmRollback.DOCUMENTED: "belgeli"}
    conflicts.extend(_describe_conflicts("Km düşürme", claims, winner, lambda v: labels.get(v, str(v))))
    return winner.value


# Two tramer records from different sources are the same claim when the amounts agree within 1 %
# (rounded figures, at least 100 TL) and the years agree when both are known.
_TRAMER_SAME_REL = 0.01
_TRAMER_SAME_ABS = 100


def _same_claim(a: TramerRecord, b: TramerRecord) -> bool:
    if a.year is not None and b.year is not None and a.year != b.year:
        return False
    return abs(a.amount_tl - b.amount_tl) <= max(_TRAMER_SAME_ABS, _TRAMER_SAME_REL * max(a.amount_tl, b.amount_tl))


def _merge_tramer(items: Iterable[tuple[int, Fact]], low_confidence: float,
                  conflicts: list[str]) -> TramerInfo | None:
    """Union of the distinct claims of all confident sources (spec 6.3: ratio = Σ tramer_i).

    The listing, the report and a note usually state the *same* claim: a record matching one of
    another source (amount within 1 %, same year when both are known) is counted once and takes
    the year it lacks (golden 034/035). A stated total larger than the distinct records adds a
    'toplamdan kalan' record (unknown year). 'Tramer yok' only stands when nobody reports a claim.
    """
    infos: list[tuple[Fact, TramerInfo]] = []
    for _order, fact in items:
        info = _as_tramer(fact.value)
        if info is None or fact.confidence < low_confidence:
            continue
        infos.append((fact, info))
    if not infos:
        return None
    bolt = _merge_bolt_on(i for _f, i in infos)
    ordered = sorted(infos, key=lambda fi: -_source(fi[0]).trust)  # trusted sources give year/note
    union: list[TramerRecord] = []
    owners: list[set[int]] = []
    for idx, (_fact, info) in enumerate(ordered):
        used: set[int] = set()
        for rec in info.records:
            target = next(
                (k for k, u in enumerate(union) if k not in used and idx not in owners[k] and _same_claim(u, rec)),
                None,
            )
            if target is None:
                union.append(rec.model_copy())
                owners.append({idx})
                used.add(len(union) - 1)
                continue
            used.add(target)
            owners[target].add(idx)
            current = union[target]
            if current.year is None and rec.year is not None:
                union[target] = current.model_copy(update={"year": rec.year, "month": rec.month})
            elif current.month is None and rec.month is not None and current.year == rec.year:
                union[target] = current.model_copy(update={"month": rec.month})
    union_total = sum(r.amount_tl for r in union)
    stated = max((i.total_tl for _f, i in infos if i.total_tl is not None), default=None)
    if union and stated is not None and stated > union_total:
        union.append(TramerRecord(amount_tl=stated - union_total, note="toplamdan kalan"))
    if union:
        merged = TramerInfo(records=union, total_tl=sum(r.amount_tl for r in union), bolt_on_only=bolt)
    elif stated is not None:
        merged = TramerInfo(declared_none=stated == 0, total_tl=stated, bolt_on_only=bolt)
    elif any(i.declared_none for _f, i in infos):
        merged = TramerInfo(declared_none=True, bolt_on_only=bolt)
    else:
        return TramerInfo(bolt_on_only=bolt) if bolt is not None else None
    totals = {i.known_total for _f, i in infos if i.known_total is not None}
    if len(totals) > 1:
        parts = ", ".join(f"{_src_label(f)} '{_fmt_tl(i.known_total)}'" for f, i in infos if i.known_total is not None)
        conflicts.append(
            f"Tramer: {parts} — aynı kayıt bir kez sayıldı, farklı kayıtlar toplandı "
            f"('{_fmt_tl(merged.known_total)}')."
        )
    return merged


def _merge_bolt_on(infos: Iterable[TramerInfo]) -> bool | None:
    values = [i.bolt_on_only for i in infos if i.bolt_on_only is not None]
    if not values:
        return None
    return all(values)  # any 'not only bolt-on' (False, more severe) wins


def _merge_ekspertiz(items: Sequence[tuple[int, Fact]]) -> EkspertizInfo | None:
    infos = [(fact, _as_ekspertiz(fact.value)) for _order, fact in items]
    valid = [(f, i) for f, i in infos if i is not None]
    if not valid:
        return None
    valid.sort(key=lambda fi: (_source(fi[0]).trust, fi[0].confidence))
    best = valid[-1][1]
    data = best.model_dump()
    for _fact, info in reversed(valid):
        for key in ("firm", "report_no", "report_date", "verified"):
            if data.get(key) is None and getattr(info, key) is not None:
                data[key] = getattr(info, key)
    counts = [i.not_checked_count for _f, i in valid if i.not_checked_count is not None]
    data["not_checked_count"] = max(counts) if counts else None
    data["present"] = any(i.present for _f, i in valid)
    return EkspertizInfo.model_validate(data)


def _list_value(value: Any) -> str | None:
    if isinstance(value, str):
        text = " ".join(value.split())
        return text or None
    if value is None or isinstance(value, (dict, list)):
        return None
    return str(value)


def _merge_value(field: str, items: Sequence[tuple[int, Fact]], low_confidence: float,
                 conflicts: list[str]) -> Any:
    usable = [(order, fact) for order, fact in items if fact.value is not None and fact.value != ""]
    if not usable:
        return None
    best_order, best = max(usable, key=lambda of: (_effective_trust(of[1], low_confidence), of[0]))
    distinct: dict[str, list[Fact]] = {}
    for _order, fact in usable:
        distinct.setdefault(canonical_json(_norm_value(fact.value)), []).append(fact)
    if len(distinct) > 1:
        label = _FIELD_LABELS.get(field, field)
        shown = ", ".join(f"{_src_label(fs[0])} '{fs[0].value}'" for fs in distinct.values())
        conflicts.append(f"{label}: farklı değerler ({shown}) — {_src_label(best)} değeri kullanıldı.")
    return best.value


def _norm_value(value: Any) -> Any:
    if isinstance(value, str):
        return fold_tr(value).strip()
    return value


# =========================================================================== Turkish folding


_FOLD_TABLE = str.maketrans(
    {
        "İ": "i",
        "I": "i",
        "ı": "i",
        "Ş": "s",
        "ş": "s",
        "Ğ": "g",
        "ğ": "g",
        "Ç": "c",
        "ç": "c",
        "Ö": "o",
        "ö": "o",
        "Ü": "u",
        "ü": "u",
        "Â": "a",
        "â": "a",
        "Î": "i",
        "î": "i",
        "Û": "u",
        "û": "u",
    }
)


def fold_tr(text: str) -> str:
    """ASCII-folded lowercase for matching only ('AĞIR HASAR' -> 'agir hasar')."""
    return text.translate(_FOLD_TABLE).lower()


# =========================================================================== EXTRACT conversion

_EXTRACT_SOURCES: dict[str, FactSource] = {
    "ilan": FactSource.LISTING,
    "ekspertiz": FactSource.REPORT,
    "fotograf": FactSource.PHOTO,
}
_PLATFORM_SOURCES: dict[str, ListingSource] = {
    "sahibinden": ListingSource.SAHIBINDEN,
    "arabam": ListingSource.ARABAM,
    "renew": ListingSource.RENEW,
    "toyota": ListingSource.TOYOTA,
    "otokoc": ListingSource.OTOKOC,
}
# EXTRACT 'alanlar' keys -> RawField (sahibinden trap: 'Seri' -> model, 'Model' -> version).
EXTRACT_FIELD_MAP: dict[str, RawField] = {
    "marka": RawField.MAKE,
    "seri": RawField.MODEL,
    "model": RawField.VERSION,
    "motor": RawField.ENGINE,
    "paket": RawField.PACKAGE,
    "yil": RawField.YEAR,
    "ilk_tescil_yili": RawField.FIRST_REG_YEAR,
    "km": RawField.KM,
    "vites": RawField.GEARBOX,
    "yakit": RawField.FUEL,
    "kasa_tipi": RawField.BODY,
    "renk": RawField.COLOR,
    "kimden": RawField.SELLER,
    "sehir": RawField.CITY,
    "ilce": RawField.DISTRICT,
    "agir_hasar_kayitli": RawField.HEAVY_DAMAGE,
    "tramer_metni": RawField.TRAMER,
    "ilan_tarihi": RawField.LISTING_DATE,
    "plaka_uyruk": RawField.PLATE,
    "motor_gucu": RawField.ENGINE_POWER,
    "motor_hacmi": RawField.ENGINE_VOLUME,
    "cekis": RawField.DRIVE,
    "garanti": RawField.WARRANTY,
    "takas": RawField.SWAP,
    "arac_durumu": RawField.CONDITION,
}
_EK_BOOL_FIELDS = frozenset(BOOL_FLAGS)
_EK_TEXT_FIELDS = frozenset(_LIST_TARGETS)
# Low-confidence EXTRACT text kept in extra['dusuk_guvenli_alanlar']: free text is dropped,
# short fields are PII-scrubbed and cut (KVKK, spec 1.6).
_LOW_TEXT_DROPPED = frozenset({"aciklama"})
_LOW_FIELD_MAX = 160


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text_field(value: Any) -> tuple[str | None, float]:
    """``{deger, guven}`` -> (text or None, confidence)."""
    data = _mapping(value)
    raw = data.get("deger")
    conf = _clamp_conf(data.get("guven"), default=0.0)
    if raw is None:
        return None, conf
    text = str(raw).strip()
    if not text or fold_tr(text) in {"gorunmuyor", "belirtilmemis", "-", "yok bilgi"}:
        return None, conf
    return text, conf


def _clean_listing_id(text: str | None) -> str | None:
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    return digits if 5 <= len(digits) <= 15 else None


def _evidence(data: Mapping[str, Any], fallback: str) -> str:
    kanit = data.get("kanit")
    return str(kanit).strip() if isinstance(kanit, str) and kanit.strip() else fallback


def _parse_report_date(text: Any) -> date | None:
    if not isinstance(text, str):
        return None
    text = text.strip()
    for pattern, order in ((r"^(\d{4})-(\d{1,2})-(\d{1,2})", "ymd"), (r"^(\d{1,2})[./](\d{1,2})[./](\d{4})", "dmy")):
        match = re.match(pattern, text)
        if match:
            a, b, c = (int(g) for g in match.groups())
            year, month, day = (a, b, c) if order == "ymd" else (c, b, a)
            try:
                return date(year, month, day)
            except ValueError:
                return None
    return None


def raw_listing_from_extract(
    extract: Mapping[str, Any],
    *,
    source: ListingSource,
    channel: Channel,
    observed_at: datetime | None = None,
    min_field_confidence: float = LOW_CONFIDENCE,
) -> RawListing:
    """Convert an EXTRACT structured_output (ai/schema/extract.json) into a RawListing.

    Damage parts use ``Part``/``PartStatus`` values and keep their source (ilan -> listing,
    ekspertiz -> report, fotograf -> photo), confidence and evidence in ``RawListing.damage``;
    'görünmüyor' -> no entry (unknown). Tramer, heavy damage, LPG, ekspertiz and other findings go
    to ``RawListing.facts`` with the model's confidence (the merge treats low confidence on hard
    rules as unknown). Table fields below ``min_field_confidence`` are not put into ``fields``
    (they go to ``extra['dusuk_guvenli_alanlar']``) so the normaliser never treats a shaky read
    as certain. A visible platform + listing number sets ``source``/``source_listing_id``;
    otherwise ``source_listing_id`` stays None (the normaliser derives a stable ID).
    """
    ex = _mapping(extract)
    src = ListingSource(source)
    chan = Channel(channel)
    extra: dict[str, Any] = {"extract": True}

    platform_data = _mapping(ex.get("platform"))
    platform = platform_data.get("deger") if isinstance(platform_data.get("deger"), str) else None
    platform_conf = _clamp_conf(platform_data.get("guven"), default=0.0)
    ilan_no_text, ilan_no_conf = _text_field(ex.get("ilan_no"))
    ilan_no = _clean_listing_id(ilan_no_text) if ilan_no_conf >= min_field_confidence else None
    listing_id: str | None = None
    if ilan_no:
        extra["ilan_no"] = ilan_no
        mapped = _PLATFORM_SOURCES.get(platform or "")
        if src in (ListingSource.USER, ListingSource.OTHER) and mapped and platform_conf >= min_field_confidence:
            src = mapped
        if src not in (ListingSource.USER, ListingSource.OTHER):
            listing_id = ilan_no

    fields: dict[str, str] = {}
    low_fields: dict[str, str] = {}
    confidences: dict[str, float] = {}
    for key, raw_field in EXTRACT_FIELD_MAP.items():
        text, conf = _text_field(_mapping(ex.get("alanlar")).get(key))
        if text is None:
            continue
        confidences[raw_field.value] = round(conf, 3)
        if conf >= min_field_confidence:
            fields[raw_field.value] = text
        else:
            low_fields[raw_field.value] = scrub_pii(text)[:_LOW_FIELD_MAX]

    def confident_text(key: str) -> str | None:
        text, conf = _text_field(ex.get(key))
        if text is None:
            return None
        if conf < min_field_confidence:
            # KVKK (spec 1.6; safety review minor 4): a shaky read is kept only for transparency
            # and never verbatim - free text (seller names, phones) is dropped, short fields are
            # scrubbed. The normaliser does not scrub ``extra``.
            low_fields[key] = (
                f"[düşük güvenli metin saklanmadı: {len(text)} karakter]" if key in _LOW_TEXT_DROPPED
                else scrub_pii(text)[:_LOW_FIELD_MAX]
            )
            return None
        return text

    title = confident_text("baslik")
    description = confident_text("aciklama")
    price_text = confident_text("fiyat_metni")
    summary, _conf = _text_field(ex.get("hasar_ozeti"))
    if summary:
        extra["hasar_ozeti"] = summary
    if low_fields:
        extra["dusuk_guvenli_alanlar"] = low_fields
    if confidences:
        extra["extract_confidence"] = confidences
    classes = [g for g in ex.get("gorseller") or [] if isinstance(g, Mapping)]
    if classes:
        extra["gorsel_siniflari"] = [{"dosya": str(g.get("dosya")), "sinif": str(g.get("sinif"))} for g in classes]
    warnings = [str(w) for w in ex.get("uyarilar") or [] if isinstance(w, str) and w.strip()]
    if warnings:
        extra["uyarilar"] = warnings

    damage = _damage_from_extract(ex.get("hasar"))
    facts = _facts_from_extract(ex)

    return RawListing(
        source=src,
        source_listing_id=listing_id,
        visibility=Visibility.USER_SUBMITTED if chan.is_user_channel else Visibility.ALERT_ONLY,
        channel=chan,
        observed_at=observed_at or now(),
        title=title,
        description=description,
        price_text=price_text,
        fields=fields,
        damage=damage,
        facts=facts,
        extra=extra,
    )


# A note next to an unreadable part that the rules must see (samples/eval/REPORT.md: 'ARKA HAVUZ
# SACI - ORİJİNAL - HAVUZ İÇİNDE HASAR MEVCUTTUR', plastic sill cover, 'kontrol edilemedi').
_KEPT_UNKNOWN_NOTE = re.compile(r"hasar|catla|kirik|kirilm|deform|yirtik|plastik|kontrol\s+edileme")


def _extract_note(data: Mapping[str, Any]) -> str | None:
    note = data.get("not")
    return " ".join(note.split())[:200] if isinstance(note, str) and note.strip() else None


def _damage_from_extract(items: Any) -> list[DamagePart]:
    """EXTRACT ``hasar`` entries -> DamagePart. 'görünmüyor' is no claim (dropped) unless its note
    or evidence reports damage, a plastic cover or 'kontrol edilemedi': then it is kept as
    ``UNKNOWN`` with the note as evidence, so the rules ask instead of treating the part as
    clean. Notes of known statuses are appended to the evidence."""
    out: list[DamagePart] = []
    for item in items or []:
        data = _mapping(item)
        try:
            part = Part(str(data.get("parca")))
        except ValueError:
            continue
        status_raw = data.get("durum")
        note = _extract_note(data)
        evidence = _evidence(data, "görsel")
        source = _EXTRACT_SOURCES.get(str(data.get("kaynak")), FactSource.LISTING)
        confidence = _clamp_conf(data.get("guven"), default=0.5)
        if status_raw is None or status_raw in ("gorunmuyor", PartStatus.UNKNOWN.value):
            text = " ".join(t for t in (note, evidence if evidence != "görsel" else None) if t)
            if text and _KEPT_UNKNOWN_NOTE.search(fold_tr(text)):
                out.append(DamagePart(part=part, status=PartStatus.UNKNOWN, source=source, confidence=confidence,
                                      evidence=note if note else evidence))
            continue
        if not isinstance(status_raw, str):
            continue
        try:
            status = PartStatus(status_raw)
        except ValueError:
            continue
        microns = _as_int(data.get("mikron"))
        out.append(
            DamagePart(
                part=part,
                status=status,
                microns=microns if microns is not None and 0 <= microns <= 5000 else None,
                source=source,
                confidence=confidence,
                evidence=f"{evidence}; not: {note}" if note else evidence,
            )
        )
    return out


def _facts_from_extract(ex: Mapping[str, Any]) -> list[Fact]:
    facts: list[Fact] = []

    def src_of(data: Mapping[str, Any], default: FactSource = FactSource.LISTING) -> FactSource:
        return _EXTRACT_SOURCES.get(str(data.get("kaynak")), default)

    heavy = _mapping(ex.get("agir_hasar"))
    if heavy.get("durum") in ("evet", "hayir"):
        facts.append(Fact(field=FactField.HEAVY_DAMAGE.value, value=heavy.get("durum") == "evet",
                          source=src_of(heavy), confidence=_clamp_conf(heavy.get("guven")),
                          evidence=_evidence(heavy, "Ağır Hasar Kayıtlı")))

    tramer = _mapping(ex.get("tramer"))
    info = _tramer_from_extract(tramer)
    if info is not None:
        facts.append(Fact(field=FactField.TRAMER.value, value=info.to_jsonable(), source=src_of(tramer),
                          confidence=_clamp_conf(tramer.get("guven")), evidence=_evidence(tramer, "tramer")))

    lpg = _mapping(ex.get("lpg"))
    lpg_state = {"var": LpgState.PRESENT, "yok": LpgState.NONE, "sokulmus": LpgState.REMOVED}.get(str(lpg.get("durum")))
    if lpg_state is not None:
        cues = [str(c) for c in lpg.get("ipuclari") or [] if isinstance(c, str) and c.strip()]
        evidence = _evidence(lpg, "LPG")
        if cues:
            evidence = f"{evidence} ({'; '.join(cues)})"
        facts.append(Fact(field=FactField.LPG.value, value=lpg_state.value, source=src_of(lpg),
                          confidence=_clamp_conf(lpg.get("guven")), evidence=evidence))

    eks = _mapping(ex.get("ekspertiz"))
    if eks.get("var_mi") == "evet":
        conf = _clamp_conf(eks.get("guven"))
        not_checked = _as_int(eks.get("kontrol_edilemeyen"))
        info_e = EkspertizInfo(
            present=True,
            firm=str(eks["firma"]).strip() if isinstance(eks.get("firma"), str) and eks["firma"].strip() else None,
            report_no=str(eks["rapor_no"]).strip() if isinstance(eks.get("rapor_no"), str) and eks["rapor_no"].strip()
            else None,
            report_date=_parse_report_date(eks.get("tarih")),
            not_checked_count=not_checked if not_checked is not None and not_checked >= 0 else None,
        )
        facts.append(Fact(field=FactField.EKSPERTIZ.value, value=info_e.to_jsonable(), source=FactSource.REPORT,
                          confidence=conf, evidence="ekspertiz raporu"))
        report_km = _as_int(eks.get("km"))
        if report_km:
            facts.append(Fact(field=FactField.KM.value, value=report_km, source=FactSource.REPORT, confidence=conf,
                              evidence="ekspertiz raporundaki km"))
        for note in eks.get("notlar") or []:
            if isinstance(note, str) and note.strip():
                facts.append(Fact(field=FactField.MECHANICAL.value, value=note.strip(), source=FactSource.REPORT,
                                  confidence=conf, evidence="ekspertiz raporu"))

    for item in ex.get("ek_bulgular") or []:
        data = _mapping(item)
        field = str(data.get("alan"))
        conf = _clamp_conf(data.get("guven"))
        src = src_of(data)
        evidence = _evidence(data, "görsel")
        if field in _EK_BOOL_FIELDS:
            flag = data.get("evet_hayir")
            if isinstance(flag, bool):
                facts.append(Fact(field=field, value=flag, source=src, confidence=conf, evidence=evidence))
        elif field == FactField.KM_ROLLBACK.value:
            flag = data.get("evet_hayir")
            if flag is True:
                value = KmRollback.DOCUMENTED if src is FactSource.REPORT else KmRollback.INFERRED
                facts.append(Fact(field=field, value=value.value, source=src, confidence=conf, evidence=evidence))
            elif flag is False:
                facts.append(Fact(field=field, value=False, source=src, confidence=conf, evidence=evidence))
        elif field in _EK_TEXT_FIELDS:
            text = data.get("metin")
            if isinstance(text, str) and text.strip():
                value = _snake_code(text) if field == FactField.SCAM_SIGNAL.value else text.strip()
                facts.append(Fact(field=field, value=value, source=src, confidence=conf, evidence=evidence))
    return facts


def _tramer_from_extract(data: Mapping[str, Any]) -> TramerInfo | None:
    status = data.get("durum")
    bolt = {"sadece_sokulur_takilir": True, "yapisal_var": False}.get(str(data.get("parca_bazli")))
    if status == "yok":
        return TramerInfo(declared_none=True, bolt_on_only=bolt)
    if status != "var":
        return None
    records: list[TramerRecord] = []
    for item in data.get("kayitlar") or []:
        rec = _mapping(item)
        amount = _as_int(rec.get("tutar_tl"))
        if amount is None or amount < 0:
            continue
        year = _as_int(rec.get("yil"))
        month = _as_int(rec.get("ay"))
        records.append(
            TramerRecord(
                amount_tl=amount,
                year=year if year and 1990 <= year <= 2100 else None,
                month=month if month and 1 <= month <= 12 else None,
            )
        )
    total = _as_int(data.get("toplam_tl"))
    total = total if total is not None and total >= 0 else None
    if not records and total is None:
        return TramerInfo(bolt_on_only=bolt) if bolt is not None else None
    if records and total is not None and total > sum(r.amount_tl for r in records):
        records.append(TramerRecord(amount_tl=total - sum(r.amount_tl for r in records), note="toplamdan kalan"))
    return TramerInfo(records=records, total_tl=total, bolt_on_only=bolt)


def raw_listings_from_result_rows(
    extract: Mapping[str, Any],
    *,
    channel: Channel = Channel.USER_SCREEN,
    observed_at: datetime | None = None,
    min_confidence: float = LOW_CONFIDENCE,
) -> list[RawListing]:
    """Rows of a result-list screenshot (``sonuc_satirlari``) as row-level RawListings.

    Visibility ``alert_only``, ``row_level=True`` (contracts §3: result-list screenshots).
    """
    ex = _mapping(extract)
    platform = _mapping(ex.get("platform")).get("deger")
    mapped = _PLATFORM_SOURCES.get(str(platform)) if isinstance(platform, str) else None
    seen = observed_at or now()
    out: list[RawListing] = []
    for item in ex.get("sonuc_satirlari") or []:
        row = _mapping(item)
        if _clamp_conf(row.get("guven"), default=0.0) < min_confidence:
            continue

        def text(key: str, data: Mapping[str, Any] = row) -> str | None:
            value = data.get(key)
            return str(value).strip() if isinstance(value, str) and value.strip() else None

        price = text("fiyat_metni")
        title = text("baslik")
        if not price and not title:
            continue
        row_id = _clean_listing_id(text("ilan_no"))
        fields = {
            k.value: v
            for k, v in (
                (RawField.VERSION, text("seri_model")),
                (RawField.YEAR, text("yil")),
                (RawField.KM, text("km")),
                (RawField.COLOR, text("renk")),
                (RawField.CITY, text("sehir")),
                (RawField.DISTRICT, text("ilce")),
                (RawField.LISTING_DATE, text("tarih")),
            )
            if v
        }
        source = mapped if (mapped and row_id) else ListingSource.USER
        out.append(
            RawListing(
                source=source,
                source_listing_id=row_id if source is not ListingSource.USER else None,
                visibility=Visibility.ALERT_ONLY,
                channel=Channel(channel),
                observed_at=seen,
                title=title,
                price_text=price,
                fields=fields,
                row_level=True,
                extra={"extract": True, "ilan_no": row_id} if row_id else {"extract": True},
            )
        )
    return out


# =========================================================================== ANALYZE conversion

_ANALYZE_SOURCES: dict[str, FactSource] = {
    "ilan": FactSource.LISTING,
    "ekspertiz": FactSource.REPORT,
    "fotograf": FactSource.PHOTO,
    "kullanici": FactSource.USER,
    "satici_telefon": FactSource.SELLER_PHONE,
}
_NUMBER_FIELDS = frozenset({"km", "model_year", "first_reg_year", "owner_count"})
_TEXT_VALUE_FIELDS = frozenset({"fuel", "gearbox", "package", "engine", "body", "color", "listing_date"})


def _snake_code(text: str) -> str:
    code = re.sub(r"[^a-z0-9]+", "_", fold_tr(text)).strip("_")
    return code[:60]


def facts_from_analyze(
    analyze: Mapping[str, Any],
    *,
    allowed_sources: Collection[FactSource] | None = None,
) -> list[Fact]:
    """Facts with provenance from an ANALYZE structured_output (ai/schema/analyze.json).

    Invalid entries are skipped. Tramer entries of the same source are combined into one
    TramerInfo fact (one record per claim). ``allowed_sources`` lets the caller drop sources the
    input could not contain (e.g. ``report`` when no ekspertiz was provided).
    """
    allowed = frozenset(allowed_sources) if allowed_sources is not None else None
    facts: list[Fact] = []
    tramer: dict[FactSource, dict[str, Any]] = {}
    for item in _mapping(analyze).get("olgular") or []:
        data = _mapping(item)
        field = data.get("alan")
        source = _ANALYZE_SOURCES.get(str(data.get("kaynak")))
        if not isinstance(field, str) or source is None or (allowed is not None and source not in allowed):
            continue
        conf = _clamp_conf(data.get("guven"))
        evidence = _evidence(data, "AI analizi")
        fact = _fact_from_analyze_item(field, data, source, conf, evidence, tramer)
        if fact is not None:
            facts.append(fact)
    for source, acc in tramer.items():
        info = TramerInfo(
            declared_none=acc["none"] and not acc["records"],
            records=acc["records"],
            bolt_on_only=acc["bolt"],
        )
        facts.append(Fact(field=FactField.TRAMER.value, value=info.to_jsonable(), source=source,
                          confidence=min(acc["conf"]) if acc["conf"] else 0.5,
                          evidence="; ".join(acc["evidence"])[:500] or "AI analizi"))
    return facts


def _fact_from_analyze_item(
    field: str,
    data: Mapping[str, Any],
    source: FactSource,
    conf: float,
    evidence: str,
    tramer: dict[FactSource, dict[str, Any]],
) -> Fact | None:
    if field == "damage":
        try:
            part = Part(str(data.get("parca")))
        except ValueError:
            return None
        status_raw = data.get("durum")
        if status_raw is None or status_raw == PartStatus.UNKNOWN.value:
            # 'durum=null' with a finding in words (Konya Taliant: 'havuz içinde hasar mevcut'):
            # an UNKNOWN damage fact, so the rules ask about the part instead of dropping it.
            text = data.get("metin")
            words = " ".join(text.split()) if isinstance(text, str) and text.strip() else None
            if words is None and evidence == "AI analizi":
                return None
            note = f"{words} ({evidence})" if words and evidence != "AI analizi" else (words or evidence)
            return Fact.damage(part, PartStatus.UNKNOWN, source=source, evidence=note[:500], confidence=conf)
        try:
            status = PartStatus(str(status_raw))
        except ValueError:
            return None
        microns = _as_int(data.get("mikron"))
        return Fact.damage(part, status, source=source, microns=microns if microns and microns > 0 else None,
                           evidence=evidence, confidence=conf)
    if field in BOOL_FLAGS:
        flag = data.get("evet_hayir")
        return Fact(field=field, value=flag, source=source, confidence=conf, evidence=evidence) \
            if isinstance(flag, bool) else None
    if field == FactField.LPG.value:
        state = _as_lpg(data.get("lpg"))
        if state is None or state is LpgState.UNKNOWN:
            return None
        return Fact(field=field, value=state.value, source=source, confidence=conf, evidence=evidence)
    if field == FactField.KM_ROLLBACK.value:
        value = data.get("km_geri")
        if value in (KmRollback.DOCUMENTED.value, KmRollback.INFERRED.value):
            return Fact(field=field, value=value, source=source, confidence=conf, evidence=evidence)
        if data.get("evet_hayir") is False:
            return Fact(field=field, value=False, source=source, confidence=conf, evidence=evidence)
        return None
    if field == FactField.TRAMER.value:
        acc = tramer.setdefault(source, {"records": [], "none": False, "bolt": None, "conf": [], "evidence": []})
        amount = _as_int(data.get("tramer_tl"))
        year = _as_int(data.get("tramer_yil"))
        if amount is not None and amount > 0:
            acc["records"].append(TramerRecord(amount_tl=amount, year=year if year and 1990 <= year <= 2100 else None))
        elif data.get("evet_hayir") is False:
            acc["none"] = True
        bolt = data.get("sadece_sokulur_takilir")
        if isinstance(bolt, bool):
            acc["bolt"] = bolt if acc["bolt"] is None else (acc["bolt"] and bolt)
        acc["conf"].append(conf)
        acc["evidence"].append(evidence)
        return None
    if field == FactField.EKSPERTIZ.value:
        firm = data.get("metin")
        info = EkspertizInfo(present=True, firm=firm.strip() if isinstance(firm, str) and firm.strip() else None)
        return Fact(field=field, value=info.to_jsonable(), source=source, confidence=conf, evidence=evidence)
    if field in _LIST_TARGETS:
        text = data.get("metin")
        if not isinstance(text, str) or not text.strip():
            return None
        value = _snake_code(text) if field == FactField.SCAM_SIGNAL.value else " ".join(text.split())
        return Fact(field=field, value=value, source=source, confidence=conf, evidence=evidence) if value else None
    if field in _NUMBER_FIELDS:
        number = _as_int(data.get("sayi"))
        return Fact(field=field, value=number, source=source, confidence=conf, evidence=evidence) \
            if number is not None and number >= 0 else None
    if field in _TEXT_VALUE_FIELDS:
        text = data.get("metin")
        return Fact(field=field, value=text.strip(), source=source, confidence=conf, evidence=evidence) \
            if isinstance(text, str) and text.strip() else None
    return None


def ai_verdict_from_analyze(analyze: Mapping[str, Any]) -> tuple[Category | None, list[Reason]]:
    """The AI's own category and reasons (U24: the category of every car the hard rules do not
    decide; 'INCELE' is stored as ARA, the İnceleme state comes from :func:`ai_decision_from_analyze`)."""
    data = _mapping(analyze)
    verdict = str(data.get("karar"))
    try:
        category: Category | None = Category.ARA if verdict == AI_INCELE else Category(verdict)
    except ValueError:
        category = None
    reasons: list[Reason] = []
    for item in data.get("karar_gerekceleri") or []:
        entry = _mapping(item)
        message = entry.get("mesaj")
        if not isinstance(message, str) or not message.strip():
            continue
        code = _snake_code(str(entry.get("kod") or "")) or "ai_gerekce"
        try:
            part = Part(str(entry.get("parca"))) if entry.get("parca") else None
        except ValueError:
            part = None
        reasons.append(Reason(code=f"ai_{code}" if not code.startswith("ai_") else code, message=message.strip(),
                              step=FilterStep.F6, part=part))
    return category, reasons


def _str_list(value: Any) -> list[str]:
    return [" ".join(v.split()) for v in value or [] if isinstance(v, str) and v.strip()]


def _opt_str(value: Any) -> str | None:
    return " ".join(value.split()) if isinstance(value, str) and value.strip() else None


def _opt_int(value: Any) -> int | None:
    number = _as_int(value)
    return number if number is not None and number >= 0 else None


# U17 (2026-11-30): "pazarlığa gerek yok" must never appear - every verdict negotiates.
_NO_NEGOTIATION_RE = re.compile(
    r"pazarl[ıi]ğ?a\s+(?:hiç\s+)?gerek\s+(?:yok|kalmaz|kalmadan|olmayabilir|bulunmuyor)"
    r"|pazarl[ıi]k\s+(?:yapmaya\s+|etmeye\s+)?gerek(?:mez|\s+yok)"
    r"|pazarl[ıi]ks[ıi]z\s+al[ıi]n",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")


def strip_no_negotiation(text: str | None) -> str | None:
    """Drop the sentences that say negotiation is not needed (U17: always negotiate)."""
    if not text or not _NO_NEGOTIATION_RE.search(text):
        return text
    kept = [s for s in _SENTENCE_SPLIT_RE.split(text) if not _NO_NEGOTIATION_RE.search(s)]
    return " ".join(kept).strip()


def _keep_negotiating(items: list[str]) -> list[str]:
    return [t for t in (strip_no_negotiation(i) for i in items) if t]


# U24 (decisions.md, 2026-11-30 evening): the AI's verdict, its short reason and - for ALINIR/ARA -
# the details. 'INCELE' = the AI is unsure: the user decides (U25 İnceleme).
AI_INCELE = "INCELE"
AI_VERDICT_VALUES: tuple[str, ...] = ("ALINIR", "ARA", "RISKLI_UCUZ", "ALINMAZ", "DOLANDIRICILIK", AI_INCELE)
SHORT_REASON_SENTENCES = 2
SHORT_REASON_MAX_CHARS = 320
DETAIL_MAX_ITEMS = 4


def short_reason_text(value: Any, *, sentences: int = SHORT_REASON_SENTENCES) -> str | None:
    """At most ``sentences`` sentences (U24: 'alınmaması için 2 cümlelik sebep'), one line, never
    'pazarlığa gerek yok', at most :data:`SHORT_REASON_MAX_CHARS` characters."""
    text = strip_no_negotiation(_opt_str(value))
    if not text:
        return None
    parts = [p for p in _SENTENCE_SPLIT_RE.split(text) if p.strip()]
    text = " ".join(parts[:sentences]).strip()
    if len(text) > SHORT_REASON_MAX_CHARS:
        text = text[: SHORT_REASON_MAX_CHARS - 1].rstrip() + "…"
    return text or None


def _capped(value: Any, budget: int | None) -> int | None:
    amount = _opt_int(value)
    if amount is None or amount <= 0:
        return None
    return min(amount, budget) if budget else amount


def ai_decision_from_analyze(analyze: Mapping[str, Any], *, budget: int | None = None) -> dict[str, Any] | None:
    """The AI decision of an ANALYZE answer (U24): ``{verdict, short_reason, strong, details}``.

    ``details`` only for ALINIR/ARA: ``why`` and ``checks`` (compact bullets), ``opening`` /
    ``target`` / ``ceiling`` (açılış / hedef / son sınır, TL, capped at ``budget`` = the listing's
    after-negotiation budget or favourite ceiling) and 2-4 seller ``questions``; the report's
    negotiation figures and seller questions fill gaps. None for an answer without a valid verdict."""
    data = _mapping(analyze)
    verdict = str(data.get("karar") or "")
    if verdict not in AI_VERDICT_VALUES:
        return None
    rapor = _mapping(data.get("rapor"))
    _category, reasons = ai_verdict_from_analyze(data)
    short = (short_reason_text(data.get("kisa_gerekce")) or short_reason_text(rapor.get("ozet"))
             or (short_reason_text(reasons[0].message) if reasons else None))
    details: dict[str, Any] | None = None
    if verdict in ("ALINIR", "ARA"):
        detay = _mapping(data.get("detay"))
        pazarlik = _mapping(rapor.get("pazarlik"))
        questions = _keep_negotiating(_str_list(detay.get("saticiya_sorular"))) or _str_list(
            rapor.get("saticiya_sorular"))
        details = {
            "why": _keep_negotiating(_str_list(detay.get("neden_deger")))[:DETAIL_MAX_ITEMS],
            "checks": _str_list(detay.get("ekspertizde_bak"))[: DETAIL_MAX_ITEMS + 1],
            "opening": _capped(detay.get("acilis_tl"), budget) or _capped(pazarlik.get("acilis"), budget),
            "target": _capped(detay.get("hedef_tl"), budget) or _capped(pazarlik.get("hedef"), budget),
            "ceiling": _capped(detay.get("son_sinir_tl"), budget) or _capped(pazarlik.get("tavan"), budget),
            "questions": questions[:DETAIL_MAX_ITEMS],
        }
    return {"verdict": verdict, "short_reason": short, "strong": data.get("guclu") is True and verdict == "ARA",
            "details": details}


def report_from_analyze(analyze: Mapping[str, Any], *, budget: int | None = None) -> dict[str, Any]:
    """Turkish report sections for Evaluation.report (özet, hasar yorumu, ..., kaynaklar).

    Keys: ozet, hasar_yorumu, ekspertiz_ozeti, kirmizi_bayraklar, eksik_bilgiler,
    saticiya_sorular, pazarlik{acilis, hedef, tavan, kozlar, satici_derse[{satici, cevap}]},
    senaryolar[{baslik, aciklama}], yakin_masraflar[{kalem, tutar_alt_tl, tutar_ust_tl, not}],
    satis_kolayligi{seviye, engeller}, model_arastirmasi{ozet, kronik_sorunlar, geri_cagirmalar,
    fiyat_gozlemleri, kaynaklar[{baslik, url}]}, ai_karar, ai_gerekceler, fiyat_itirazi.
    ``budget`` caps the negotiation figures (the user's 1.15M rule can never be exceeded).
    """
    data = _mapping(analyze)
    rapor = _mapping(data.get("rapor"))
    pazarlik = _mapping(rapor.get("pazarlik"))
    numbers = {key: _opt_int(pazarlik.get(key)) for key in ("acilis", "hedef", "tavan")}
    notes: list[str] = []
    if budget is not None:
        labels = {"acilis": "Açılış teklifi", "hedef": "Hedef fiyat", "tavan": "Tavan fiyat"}
        for key, value in numbers.items():
            if value is not None and value > budget:
                numbers[key] = budget
                notes.append(f"{labels.get(key, key)} bütçe sınırına ({_fmt_tl(budget)}) çekildi")
    satici = [
        {"satici": s, "cevap": c}
        for s, c in ((_opt_str(_mapping(i).get("satici")), _opt_str(_mapping(i).get("cevap")))
                     for i in pazarlik.get("satici_derse") or [])
        if s and c
    ]
    satis = _mapping(rapor.get("satis_kolayligi"))
    level = satis.get("seviye") if satis.get("seviye") in ("kolay", "orta", "zor") else "bilinmiyor"
    category, reasons = ai_verdict_from_analyze(data)
    return {
        "ozet": strip_no_negotiation(_opt_str(rapor.get("ozet"))) or "",
        "hasar_yorumu": _opt_str(rapor.get("hasar_yorumu")) or "",
        "ekspertiz_ozeti": _opt_str(rapor.get("ekspertiz_ozeti")),
        "kirmizi_bayraklar": _str_list(rapor.get("kirmizi_bayraklar")),
        "eksik_bilgiler": _str_list(rapor.get("eksik_bilgiler")),
        "saticiya_sorular": _str_list(rapor.get("saticiya_sorular")),
        "pazarlik": {
            **numbers,
            "kozlar": _keep_negotiating(_str_list(pazarlik.get("kozlar"))),
            "satici_derse": [i for i in satici if not _NO_NEGOTIATION_RE.search(i["cevap"])],
            "notlar": notes,
        },
        "senaryolar": [
            {"baslik": b, "aciklama": a}
            for b, a in ((_opt_str(_mapping(i).get("baslik")), strip_no_negotiation(_opt_str(_mapping(i).get("aciklama"))))
                         for i in rapor.get("senaryolar") or [])
            if b and a
        ],
        "yakin_masraflar": [
            {
                "kalem": _opt_str(_mapping(i).get("kalem")),
                "tutar_alt_tl": _opt_int(_mapping(i).get("tutar_alt_tl")),
                "tutar_ust_tl": _opt_int(_mapping(i).get("tutar_ust_tl")),
                "not": _opt_str(_mapping(i).get("not")),
            }
            for i in rapor.get("yakin_masraflar") or []
            if _opt_str(_mapping(i).get("kalem"))
        ],
        "satis_kolayligi": {"seviye": level, "engeller": _str_list(satis.get("engeller"))},
        "model_arastirmasi": normalize_research(rapor.get("model_arastirmasi")),
        "ai_karar": category.value if category else None,
        "ai_gerekceler": [r.message for r in reasons],
        "fiyat_itirazi": _opt_str(data.get("fiyat_itirazi")),
    }


def normalize_research(value: Any) -> dict[str, Any]:
    """Sanitised model research block (ai/schema/research.json shape, analyze.model_arastirmasi)."""
    data = _mapping(value)
    sources = []
    for item in data.get("kaynaklar") or []:
        entry = _mapping(item)
        url = _opt_str(entry.get("url"))
        if url and url.startswith(("http://", "https://")):
            sources.append({"baslik": _opt_str(entry.get("baslik")) or url, "url": url})
    out = {
        "ozet": _opt_str(data.get("ozet")) or "",
        "kronik_sorunlar": _str_list(data.get("kronik_sorunlar")),
        "geri_cagirmalar": _str_list(data.get("geri_cagirmalar")),
        "fiyat_gozlemleri": _str_list(data.get("fiyat_gozlemleri")),
        "kaynaklar": sources,
    }
    if "kontrol_listesi" in data:
        out["kontrol_listesi"] = _str_list(data.get("kontrol_listesi"))
    return out


# =========================================================================== note parser
# Deterministic parser for short user/seller notes, e.g. "kaput orijinal, tramer 2023 12k, LPG yok".
# - Record flags (heavy damage, LPG, taxi, proxy sale, flood, airbag, km rollback ...) come from
#   the keyword engine (keywords.yaml, the same negation rules and labelled set as listing text;
#   review B1): 'Ağır hasar kaydı: Hayır', "LPG'siz", 'vekaletle satılmaz' never set a flag.
# - Part statuses come from kelepir.normalize.damage_text (scoped negation, lists, headers).
# - Tramer, km and fuel are parsed here (amount/year grammar of short notes).

_GLOBAL_CLEAN = re.compile(r"\bhatasiz\b|\bboyasiz\b.*\bdegisensiz\b|\bdegisensiz\b.*\bboyasiz\b")
_CLAUSE_SPLIT = re.compile(r"[,;\n]+|\.(?!\d)|\bama\b|\bfakat\b|\bancak\b")
_AMOUNT = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)\s*(k\b|bin\b|b\b|tl\b|lira\b)?")
_YEAR = re.compile(r"\b(20[0-3]\d|19[89]\d)\b")


def _parse_amount(token: str, unit: str | None) -> int | None:
    text = token.strip()
    try:
        if unit in ("k", "bin", "b"):
            if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", text):
                base = float(text.replace(".", ""))
            else:
                base = float(text.replace(",", "."))
            return int(round(base * 1000))
        if re.fullmatch(r"\d+[.,]\d{1,2}", text):
            return int(float(text.replace(",", ".")))
    except ValueError:
        return None
    digits = re.sub(r"[.,]", "", text)
    return int(digits) if digits.isdigit() else None


def _tramer_segment(clause: str) -> str | None:
    """Text from the 'tramer' keyword to the next other keyword (or the clause end)."""
    match = re.search(r"\btramer\w*", clause)
    if not match:
        return None
    tail = clause[match.start() :]
    cut = len(tail)
    for token_match in TOKEN_RE.finditer(tail):
        if token_match.start() > 0 and token_match.group(0) in STOP_TOKENS - {"tramer", "tramersiz"}:
            cut = token_match.start()
            break
    return tail[:cut]


def _tramer_from_text(segment: str) -> TramerInfo | None:
    if re.search(r"\btramersiz\b", segment):
        return TramerInfo(declared_none=True)
    bolt = True if re.search(r"sadece\s+(?:sokul\w*|tampon\w*|kapi\w*|camurluk\w*)", segment) else None
    year_match = _YEAR.search(segment)
    year = int(year_match.group(1)) if year_match else None
    without_year = _YEAR.sub(" ", segment)
    records: list[TramerRecord] = []
    for match in _AMOUNT.finditer(without_year):
        amount = _parse_amount(match.group(1), match.group(2))
        if amount is None or amount < 100:
            continue
        records.append(TramerRecord(amount_tl=amount, year=year if not records else None))
    if not records:
        keyword = re.search(r"\btramer\w*", segment)
        if keyword is not None and negated_after(segment, keyword.end(), window=3):
            return TramerInfo(declared_none=True)  # 'tramer yok', 'tramer kaydı yoktur/temiz'
        return TramerInfo(bolt_on_only=bolt) if bolt is not None else None
    if re.search(r"\btoplam\w*", segment) and len(records) == 1:
        return TramerInfo(total_tl=records[0].amount_tl, bolt_on_only=bolt)
    return TramerInfo(records=records, bolt_on_only=bolt)


def _km_from_note(clause: str) -> int | None:
    if re.search(r"\bkm\w*\s+(?:dusur|oynan|geri)", clause):
        return None
    match = re.search(r"(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)\s*(bin)?\s*km\b", clause) or re.search(
        r"\bkm\w*\s*:?\s*(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)\s*(bin)?", clause
    )
    if not match:
        return None
    text = match.group(1)
    if match.group(2):
        try:
            return int(round(float(text.replace(".", "").replace(",", ".")) * 1000))
        except ValueError:
            return None
    digits = re.sub(r"[.,]", "", text)
    return int(digits) if digits.isdigit() else None


def _is_tramer_continuation(clause: str) -> bool:
    """'12 bin 2023' right after a tramer clause belongs to the same tramer list."""
    without_year = _YEAR.sub(" ", clause)
    has_amount = any(m.group(2) for m in _AMOUNT.finditer(without_year))
    other_keywords = any(t in STOP_TOKENS for t in TOKEN_RE.findall(clause))
    return has_amount and not other_keywords and not find_parts(clause)[0]


# (pattern, canonical fuel, needs a fuel context): 'benzin tüketimi', 'elektrikli koltuk' and
# 'elektrik motoru' are not fuel claims, 'yakıt benzin', 'benzinli', 'dizel' are (review M5).
_FUEL_PATTERNS: tuple[tuple[re.Pattern[str], str, bool], ...] = (
    (re.compile(r"\bbenzinli\w*"), "Benzin", False),
    (re.compile(r"\bbenzin\w*"), "Benzin", True),
    (re.compile(r"\b(?:dizel|diesel|mazotlu|motorin)\w*"), "Dizel", False),
    (re.compile(r"\b(?:hibrit|hybrid)\w*"), "Hibrit", False),
    (re.compile(r"\belektrik\w*"), "Elektrik", True),
)
_FUEL_CONTEXT = re.compile(r"\byakit\w*")
_QUESTION_TOKENS = frozenset({"mi", "mu", "midir", "mudur", "misin", "musun", "miydi", "muydu"})


def _fuel_from_note(clauses: Sequence[tuple[str, str]]) -> tuple[str, str] | None:
    """(canonical fuel, evidence) when the note states exactly one fuel ('Yakıt benzin')."""
    found: dict[str, str] = {}
    for clause_raw, clause in clauses:
        tokens = TOKEN_RE.findall(clause)
        if "?" in clause_raw or any(t in _QUESTION_TOKENS for t in tokens):
            continue  # 'dizel mi benzinli mi?' is a question, not a claim
        for pattern, fuel, needs_context in _FUEL_PATTERNS:
            for match in pattern.finditer(clause):
                if negated_after(clause, match.end(), window=2):
                    continue  # 'elektrikli değil'
                if needs_context and not _FUEL_CONTEXT.search(clause) and len(tokens) > 2:
                    continue
                found.setdefault(fuel, clause_raw)
    if "Hibrit" in found:  # 'benzinli hibrit' is a hybrid
        found.pop("Benzin", None)
        found.pop("Elektrik", None)
    if len(found) != 1:
        return None
    fuel, evidence = next(iter(found.items()))
    return fuel, evidence


@lru_cache(maxsize=1)
def default_keyword_engine() -> KeywordEngine:
    """The keyword engine of the repo's config/keywords.yaml (compiled on first use, cached)."""
    return compile_keywords(load_keywords())


def facts_from_note(
    text: str,
    *,
    source: FactSource = FactSource.USER,
    engine: KeywordEngine | None = None,
) -> list[Fact]:
    """Parse a user/seller note ('kaput orijinal, tramer 2023 12k, LPG yok') into facts.

    Deterministic; ``source`` is user or seller_phone; ``engine`` defaults to the repo keyword
    engine. Record flags come from the keyword engine (negation-aware, spec 1.4: 'Ağır hasar
    kaydı: Hayır', "LPG'siz", 'vekaletle satılmaz' give heavy_damage/lpg/proxy_sale *false or
    none*, never true). Part statuses come from :func:`kelepir.normalize.damage_text.parse_damage_text`
    ("kaput boyalı değil" -> original, "orijinal değil" -> painted, "kaput, tavan orijinal",
    "sol kapılar değişen"). "hatasız" / "boyasız değişensiz" (no part named) marks the 13 diagram
    parts original (confidence 0.8). A stated fuel ('yakıt benzin', 'dizel') becomes a ``fuel``
    fact. Always adds one ``note`` fact with the full text. Ambiguous phrases produce no fact.
    """
    raw_text = (text or "").strip()
    if not raw_text:
        return []
    src = FactSource(source)
    kw = engine or default_keyword_engine()
    facts: list[Fact] = []
    tramer_infos: list[TramerInfo] = []
    clauses: list[tuple[str, str]] = []
    last_tramer = False
    for raw_clause in _CLAUSE_SPLIT.split(raw_text):
        clause_raw = raw_clause.strip()
        if not clause_raw:
            continue
        clause = fold_tr(clause_raw)
        clauses.append((clause_raw, clause))
        segment = _tramer_segment(clause)
        if segment is None and last_tramer and _is_tramer_continuation(clause):
            segment = "tramer " + clause
        info = _tramer_from_text(segment) if segment is not None else None
        if info is not None:
            tramer_infos.append(info)
        last_tramer = info is not None and bool(info.records)
        km_text = clause.replace(segment, " ", 1) if segment is not None and segment in clause else clause
        km = _km_from_note(km_text)
        if km is not None and 0 < km < 2_000_000:
            facts.append(Fact(field=FactField.KM.value, value=km, source=src, evidence=clause_raw))
        if not find_parts(clause)[0]:
            match = _GLOBAL_CLEAN.search(clause)
            if match and not negated_after(clause, match.end(), window=2):
                for part in sorted(DIAGRAM_PARTS, key=lambda p: list(Part).index(p)):
                    facts.append(Fact.damage(part, PartStatus.ORIGINAL, source=src, confidence=0.8,
                                             evidence=f"{clause_raw} (genel ifade)"))
    facts.extend(kw.note_facts(raw_text, source=src))
    for mention in parse_damage_text(raw_text, extras=kw.extensions.context):
        facts.append(Fact.damage(mention.part, mention.status, source=src, evidence=mention.evidence))
    fuel = _fuel_from_note(clauses)
    if fuel is not None:
        facts.append(Fact(field=FactField.FUEL.value, value=fuel[0], source=src, evidence=fuel[1]))
    if tramer_infos:
        merged = tramer_infos[0]
        for extra_info in tramer_infos[1:]:
            merged = TramerInfo(
                declared_none=merged.declared_none and extra_info.declared_none,
                records=[*merged.records, *extra_info.records],
                total_tl=merged.total_tl or extra_info.total_tl,
                bolt_on_only=merged.bolt_on_only if merged.bolt_on_only is not None else extra_info.bolt_on_only,
            )
        if merged.records or merged.total_tl is not None or merged.declared_none or merged.bolt_on_only is not None:
            facts.append(Fact(field=FactField.TRAMER.value, value=merged.to_jsonable(), source=src,
                              evidence=raw_text[:300]))
    facts.append(Fact(field=FactField.NOTE.value, value=raw_text, source=src, evidence="not"))
    return facts


__all__ = [
    "BOOL_FLAGS",
    "HARD_RULE_PARTS",
    "LOW_CONFIDENCE",
    "ai_verdict_from_analyze",
    "damage_field",
    "default_keyword_engine",
    "facts_from_analyze",
    "facts_from_note",
    "fold_tr",
    "merge_facts",
    "normalize_research",
    "raw_listing_from_extract",
    "raw_listings_from_result_rows",
    "report_from_analyze",
]
