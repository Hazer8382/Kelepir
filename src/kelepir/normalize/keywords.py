"""Keyword engine (spec 1.4, 5.5). Owner: A (normalize).

Phrase-based matching on token boundaries with per-keyword Turkish suffix lists and negation
detection in a window after the hit ('ağır hasar kaydı yoktur', 'LPG yok', '-sız/-siz',
'değildir', 'bulunmamaktadır' must NOT trigger). Never raw substrings: 'pert' must not match
'ekspertiz', 'sel' not 'bireysel'/'Selçuklu', 'direk' not 'direksiyon'/'direkt', 'şasi' not
'şasi no'. Scan only title + description (and user notes). A keyword alone -> F2 flag +
Claude verification; R only for unambiguous positive phrases ('pert kayıtlı', 'çekme belgeli',
'ağır hasar kayıtlıdır', 'sel hasarlı').

Mechanics live in :mod:`kelepir.normalize.phrases`; data in ``config/keywords.yaml``
(rules, negation words/suffixes/phrases) and its validated ``extensions``
(:mod:`kelepir.normalize.kwconfig`). Every hit carries its evidence (matched text + offsets);
negated hits are kept with ``negated=True`` for transparency and never trigger. An R rule whose
context is ambiguous (negation after other content, hedge words) is reported as an active F2
hit with a question instead of an R.
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from typing import Any

from kelepir.config.schemas import FactMapping, KeywordRule, KeywordsFile
from kelepir.core.enums import (
    DAMAGE_FIELD_PREFIX,
    FactField,
    FactSource,
    KeywordGroup,
    KmRollback,
    LpgState,
    Part,
    PartStatus,
    Severity,
)
from kelepir.core.errors import ConfigError
from kelepir.core.models import Fact, KeywordHit, canonical_json
from kelepir.normalize.kwconfig import KeywordExtensions, RuleOptions, WordSet, parse_extensions
from kelepir.normalize.phrases import Context, Hit, RuleSpec, Scanner

KEYWORD_FACT_CONFIDENCE = 0.9
"""Confidence of facts derived from listing text (deterministic match, natural-language input)."""

# A *direct, real* negation of a record keyword in a user/seller note answers the question
# ('pert değil' -> heavy_damage false, 'LPG bulunmuyor' -> lpg none, 'taksi olarak kullanılmaz'
# -> taxi false). Neutral contexts (questions, conditions, trade-in boilerplate, generic
# statements) never produce a fact. 'LPG söküldü mü?'-style removal phrases are not mapped:
# 'sökülmedi' does not say whether LPG was ever fitted.
NEGATED_GROUP_FACTS: dict[str, tuple[str, Any]] = {
    KeywordGroup.HEAVY_DAMAGE.value: (FactField.HEAVY_DAMAGE.value, False),
    KeywordGroup.FLOOD_FIRE.value: (FactField.FLOOD_FIRE.value, False),
    KeywordGroup.AIRBAG.value: (FactField.AIRBAG_DEPLOYED.value, False),
    KeywordGroup.LPG.value: (FactField.LPG.value, LpgState.NONE.value),
    KeywordGroup.TAXI_COMMERCIAL.value: (FactField.TAXI_COMMERCIAL.value, False),
    KeywordGroup.FLEET_RENTAL.value: (FactField.FLEET_RENTAL.value, False),
    KeywordGroup.MA_PLATE.value: (FactField.MA_PLATE.value, False),
    KeywordGroup.PROXY_SALE.value: (FactField.PROXY_SALE.value, False),
    KeywordGroup.FULL_REPAINT.value: (FactField.FULL_REPAINT.value, False),
    KeywordGroup.KM_ROLLBACK.value: (FactField.KM_ROLLBACK.value, False),
}
# Sources whose text may set 'LPG yok' (spec 5.4: listing text alone never does; it needs the
# fuel field 'Benzin'). Same set as keywords.yaml rule_options.lpg_yok.fact_sources.
NOTE_LIKE_SOURCES = frozenset({FactSource.USER, FactSource.SELLER_PHONE, FactSource.REPORT})

_BOOL_FIELDS = frozenset(
    {
        FactField.HEAVY_DAMAGE,
        FactField.FLOOD_FIRE,
        FactField.AIRBAG_DEPLOYED,
        FactField.TAXI_COMMERCIAL,
        FactField.FLEET_RENTAL,
        FactField.MA_PLATE,
        FactField.OTV_EXEMPT_RECENT,
        FactField.PROXY_SALE,
        FactField.FULL_REPAINT,
        FactField.FILM_PPF,
    }
)
_STR_FIELDS = frozenset(
    {FactField.MECHANICAL, FactField.LEGAL, FactField.SCAM_SIGNAL, FactField.MOTIVATED_SIGNAL, FactField.NOTE}
)


def _validate_fact(rule: KeywordRule, mapping: FactMapping | None = None) -> None:
    """Fact mappings must use the shared field registry (docs/contracts.md 4.1)."""
    mapping = mapping if mapping is not None else rule.fact
    if mapping is None:
        return
    field, value = mapping.field, mapping.value
    if field.startswith(DAMAGE_FIELD_PREFIX):
        try:
            Part(field[len(DAMAGE_FIELD_PREFIX) :])
        except ValueError:
            raise ConfigError(f"keywords.yaml {rule.id}: bilinmeyen parça {field!r}") from None
        if not isinstance(value, dict) or "status" not in value:
            raise ConfigError(f"keywords.yaml {rule.id}: hasar değeri {{status: ...}} olmalı")
        try:
            PartStatus(value["status"])
        except ValueError:
            raise ConfigError(f"keywords.yaml {rule.id}: bilinmeyen parça durumu {value['status']!r}") from None
        return
    try:
        known = FactField(field)
    except ValueError:
        raise ConfigError(f"keywords.yaml {rule.id}: bilinmeyen fact alanı {field!r}") from None
    if known in _BOOL_FIELDS and not isinstance(value, bool):
        raise ConfigError(f"keywords.yaml {rule.id}: {field} değeri true/false olmalı")
    if known is FactField.LPG:
        try:
            LpgState(value)
        except ValueError:
            raise ConfigError(f"keywords.yaml {rule.id}: lpg değeri none/present/removed olmalı") from None
    if known is FactField.KM_ROLLBACK and value is not False:  # false = known absence ('km orijinal')
        try:
            KmRollback(value)
        except ValueError:
            raise ConfigError(f"keywords.yaml {rule.id}: km_rollback değeri geçersiz") from None
    if known in _STR_FIELDS and not isinstance(value, str):
        raise ConfigError(f"keywords.yaml {rule.id}: {field} değeri metin olmalı")


def _damage_value(value: Any) -> dict[str, Any]:
    out = dict(value)
    out.setdefault("microns", None)
    out["status"] = PartStatus(out["status"]).value
    return out


class KeywordEngine:
    """Compiled keywords.yaml. Build once (``compile_keywords``) and reuse."""

    def __init__(self, cfg: KeywordsFile) -> None:
        self.cfg = cfg
        self.extensions: KeywordExtensions = parse_extensions(cfg)
        self.context = Context(cfg.negation, self.extensions.context)
        self._rules: dict[str, KeywordRule] = {}
        specs: list[RuleSpec] = []
        phrases: list[tuple[int, str, list[str]]] = []
        for group, group_rules in cfg.groups.items():
            for rule in group_rules:
                _validate_fact(rule)
                options = self.extensions.rule_options.get(rule.id, RuleOptions())
                for extra in options.extra_facts:
                    _validate_fact(rule, extra)
                index = len(specs)
                specs.append(
                    RuleSpec(
                        id=rule.id,
                        group=group,
                        severity=rule.severity,
                        negatable=rule.negatable,
                        question=rule.question,
                        order=index,
                        not_followed_by=WordSet.of(options.not_followed_by),
                        not_preceded_by=WordSet.of(options.not_preceded_by),
                        neutral_words=WordSet.of(options.neutral_words),
                        fields=frozenset(options.fields) if options.fields else None,
                    )
                )
                self._rules[rule.id] = rule
                suffixes = self._expand_suffixes(rule)
                phrases.extend((index, phrase, suffixes) for phrase in rule.phrases)
        unknown = sorted(set(self.extensions.rule_options) - set(self._rules))
        if unknown:
            raise ConfigError(f"keywords.yaml extensions.rule_options bilinmeyen kural: {unknown}")
        self.scanner = Scanner(specs, phrases, context=self.context, fixes=cfg.fixes)

    def _expand_suffixes(self, rule: KeywordRule) -> list[str]:
        out: list[str] = []
        for suffix in rule.suffixes:
            if suffix.startswith("@"):
                name = suffix[1:]
                if name not in self.extensions.suffix_sets:
                    raise ConfigError(f"keywords.yaml {rule.id}: tanımsız ek kümesi {suffix!r}")
                out.extend(self.extensions.suffix_sets[name])
            else:
                out.append(suffix)
        return out

    # ------------------------------------------------------------------ queries

    def rule(self, keyword_id: str) -> KeywordRule | None:
        """The configured rule of a hit (``None`` for ids not in keywords.yaml)."""
        return self._rules.get(keyword_id)

    def scan_detailed(self, text: str | None, field: str = "description") -> list[Hit]:
        """Resolved hits of one text with negation reasons (debugging, panel 'neden?' view)."""
        return self.scanner.scan(text, field)

    def scan(
        self,
        title: str | None,
        description: str | None,
        *,
        note: str | None = None,
    ) -> list[KeywordHit]:
        """All hits (negated ones included with ``negated=True``) in title/description/note."""
        hits: list[KeywordHit] = []
        for field, text in (("title", title), ("description", description), ("note", note)):
            for hit in self.scanner.scan(text, field):
                hits.append(self._keyword_hit(hit))
        return hits

    def _keyword_hit(self, hit: Hit) -> KeywordHit:
        question = None
        if hit.active:
            question = hit.rule.question
            if question is None and hit.downgraded:
                question = (
                    f"Açıklamada “{hit.text}” geçiyor ama bağlamı belirsiz; durumu satıcıya teyit ettirin."
                )
        return KeywordHit(
            keyword_id=hit.rule.id,
            group=hit.rule.group,
            severity=hit.severity,
            matched_text=hit.text,
            field=hit.field,  # type: ignore[arg-type]
            start=hit.start,
            end=hit.end,
            negated=hit.negated,
            question=question,
        )

    def facts_from_hits(self, hits: Sequence[KeywordHit], *, source: FactSource) -> list[Fact]:
        """Facts for active hits whose rule has a ``fact`` mapping (evidence = matched text).

        A hit downgraded from R to F2 (ambiguous context) emits no fact; per-rule
        ``fact_sources`` (extensions) limit some facts to notes/reports.
        """
        facts: list[Fact] = []
        seen: set[tuple[str, str, str]] = set()
        for hit in hits:
            if hit.negated:
                continue
            rule = self._rules.get(hit.keyword_id)
            if rule is None or rule.fact is None:
                continue
            if rule.severity is Severity.R and hit.severity is not Severity.R:
                continue
            options = self.extensions.rule_options.get(rule.id)
            if options is not None and options.fact_sources is not None and source not in options.fact_sources:
                continue
            mappings = [rule.fact, *(options.extra_facts if options is not None else [])]
            for mapping in mappings:
                field = mapping.field
                value = copy.deepcopy(mapping.value)
                if field.startswith(DAMAGE_FIELD_PREFIX):
                    value = _damage_value(value)
                key = (field, canonical_json(value), hit.matched_text)
                if key in seen:
                    continue
                seen.add(key)
                facts.append(
                    Fact(
                        field=field,
                        value=value,
                        source=source,
                        evidence=hit.matched_text,
                        confidence=KEYWORD_FACT_CONFIDENCE,
                    )
                )
        return facts

    def note_facts(self, text: str | None, *, source: FactSource, include_damage: bool = False) -> list[Fact]:
        """Record/flag facts of a user or seller note (spec 1.4 negation rules, B1 review fix).

        Active hits give their configured facts (``facts_from_hits``); a *direct real* negation
        of a record keyword gives the opposite answer (:data:`NEGATED_GROUP_FACTS`). Questions,
        conditions and trade-in boilerplate give nothing. ``damage.*`` facts are left out unless
        ``include_damage`` (the note parser reads part statuses itself).
        """
        src = FactSource(source)
        hits = self.scanner.scan(text, "note")
        if not hits:
            return []
        facts = [
            f
            for f in self.facts_from_hits([self._keyword_hit(h) for h in hits], source=src)
            if include_damage or not f.field.startswith(DAMAGE_FIELD_PREFIX)
        ]
        seen = {(f.field, canonical_json(f.value), f.evidence) for f in facts}
        for hit in hits:
            if not hit.truly_negated:
                continue
            mapped = NEGATED_GROUP_FACTS.get(hit.rule.group)
            if mapped is None:
                continue
            field, value = mapped
            if field == FactField.LPG.value and src not in NOTE_LIKE_SOURCES:
                continue
            evidence = f"{hit.text} ({hit.reason})" if hit.reason else hit.text
            key = (field, canonical_json(value), evidence)
            if key in seen:
                continue
            seen.add(key)
            facts.append(
                Fact(field=field, value=value, source=src, evidence=evidence, confidence=KEYWORD_FACT_CONFIDENCE)
            )
        return facts


def compile_keywords(cfg: KeywordsFile) -> KeywordEngine:
    """Validate and compile the keyword rules into an engine."""
    return KeywordEngine(cfg)
