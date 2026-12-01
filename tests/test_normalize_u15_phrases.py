"""U15 phrases (2026-11-30): pillar work, cutting/welding, paintless roof hail. Owner: A (normalize)."""

from __future__ import annotations

import pytest

from kelepir.config.loader import load_keywords
from kelepir.normalize.keywords import compile_keywords

ENGINE = compile_keywords(load_keywords())


def _active(text: str) -> dict[str, str]:
    return {h.keyword_id: h.severity.value if h.severity else "info" for h in ENGINE.scan(text, None) if h.active}


@pytest.mark.parametrize(
    ("text", "rule", "level"),
    [
        ("Arka üst direklerde lokal boya var.", "arka_direk_lokal", "X"),
        ("Sol C direğinde küçük lokal boya var.", "arka_direk_lokal", "X"),
        ("Orta direk değişmiş.", "ab_direk_islemli", "R"),
        ("Üst direk değişmiş.", "direk_agir_islem", "R"),
        ("Direkte kaynak var.", "direk_agir_islem", "R"),
        ("Direkler boyalı.", "direk_agir_islem", "R"),
        ("Direkte lokal boya var.", "direk_mention", "F2"),
        ("Arka çamurlukta ekleme yapılmış.", "kesme_ekleme", "R"),
        ("Saç değişimi var.", "kesme_ekleme", "R"),
        ("Tavanda boyasız dolu izleri var.", "tavan_pdr", "F1"),
        ("Kaputta boyasız dolu izi var.", "kaput_pdr", "F1"),
    ],
)
def test_u15_phrases(text: str, rule: str, level: str) -> None:
    assert _active(text).get(rule) == level


@pytest.mark.parametrize(
    "text",
    ["Kesme ekleme işlemi yoktur.", "Ekleme kesme yok, boyasız değişensiz.", "Direklerde işlem yok.",
     "Direksiyon sıfır, direkt satış.", "A direği orijinal, B direği orijinal.", "Saç değişimi yoktur."],
)
def test_u15_phrases_respect_negation_and_traps(text: str) -> None:
    active = _active(text)
    assert not {"kesme_ekleme", "direk_agir_islem", "direk_mention", "arka_direk_lokal"} & set(active)


def test_paintless_roof_hail_is_not_a_hail_question() -> None:
    active = _active("Tavanda boyasız dolu izleri var.")
    assert "dolu_mention" not in active and "tavan_mention" not in active
