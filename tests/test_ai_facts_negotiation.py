"""U17: 'pazarlığa gerek yok' never reaches the report. Owner: E (ai.facts)."""

from __future__ import annotations

from kelepir.ai.facts import report_from_analyze, strip_no_negotiation


def test_strip_no_negotiation_sentences() -> None:
    text = "Fiyat iyi. Pazarlığa gerek yok, hemen alın. Ekspertiz yaptırın."
    assert strip_no_negotiation(text) == "Fiyat iyi. Ekspertiz yaptırın."
    assert strip_no_negotiation("Pazarlık yapmaya gerek yok.") == ""
    assert strip_no_negotiation("Pazarlık payı var.") == "Pazarlık payı var."
    assert strip_no_negotiation(None) is None


def test_report_never_says_no_need_to_negotiate() -> None:
    analyze = {"rapor": {
        "ozet": "Temiz araç. Pazarlığa gerek yok.",
        "pazarlik": {"kozlar": ["pazarlık gerekmez", "iki kapı boyalı"],
                     "satici_derse": [{"satici": "Son fiyat", "cevap": "Pazarlığa gerek yok, alın"},
                                      {"satici": "Takas?", "cevap": "Nakit teklif verin"}]},
        "senaryolar": [{"baslik": "İyi", "aciklama": "Pazarlığa hiç gerek yok."}],
    }}
    report = report_from_analyze(analyze)
    assert report["ozet"] == "Temiz araç."
    assert report["pazarlik"]["kozlar"] == ["iki kapı boyalı"]
    assert [i["satici"] for i in report["pazarlik"]["satici_derse"]] == ["Takas?"]
    assert report["senaryolar"] == []
