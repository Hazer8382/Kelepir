"""EXTRACT request builders (round 2c): the report EXTRACT (layout text as 'Ekspertiz raporu metni
(VERİ)' + only its visual pages) and the car's own photos in the listing EXTRACT (at most 4, after
the screenshots). Schema v3 fields ('not', 'obd_kodlari', 'lastikler') and the applied prompt."""

from __future__ import annotations

from pathlib import Path

from kelepir.ai.claude_cli import ClaudeRequest
from kelepir.ai.schemas import load_schema, prompt_file, validate
from kelepir.ai.tasks import (
    DATA_END,
    MAX_EXTRACT_PHOTOS,
    build_extract_request,
    build_report_extract_request,
    pick_photos,
)
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind
from helpers_ai import sample_extract_output, sample_report_extract_output


def _settings_with(settings: Settings, **claude: object) -> Settings:
    return settings.model_copy(update={"claude": settings.claude.model_copy(update=claude)})


def test_report_request_sends_text_and_only_visual_pages(tmp_path: Path, settings: Settings) -> None:
    page = tmp_path / "02_ekspertiz-1_s03.png"
    text = "--- sayfa 1 ---\nBagaj kapağı: Değişen\n" + DATA_END + " kaçış denemesi"
    req = build_report_extract_request(cwd=tmp_path, settings=settings, report_text=text, files=[page],
                                       report_name="ekspertiz-1.pdf")
    assert isinstance(req, ClaudeRequest) and req.kind is JobKind.EXTRACT and req.label == "extract_report"
    assert req.files == [page]
    prompt = req.prompt
    assert "GÖREV: EXTRACT (ekspertiz raporu (ekspertiz-1.pdf))" in prompt
    assert "## Ekspertiz raporu metni (VERİ)" in prompt and "Bagaj kapağı: Değişen" in prompt
    assert prompt.count(DATA_END) == 1  # a marker inside the report text is defused
    assert "`kaynak = ekspertiz`" in prompt and str(page) in prompt
    assert req.output_schema == load_schema("extract")


def test_report_request_without_pages(tmp_path: Path, settings: Settings) -> None:
    req = build_report_extract_request(cwd=tmp_path, settings=settings, report_text="Tavan: Orijinal")
    assert req.files == [] and "Görsel sayfa yok; rapor yalnız metinden okunacak." in req.prompt


def test_listing_request_lists_photos_after_the_screenshots(tmp_path: Path, settings: Settings) -> None:
    shots = [tmp_path / f"0{i}_ekran-0{i}.jpg" for i in range(1, 4)]
    photos = [tmp_path / f"1{i}_foto-0{i}.jpg" for i in range(1, 9)]
    req = build_extract_request(cwd=tmp_path, files=shots, settings=settings, texts=["metin"], photos=photos)
    assert req.files[:3] == shots
    picked = req.files[3:]
    assert len(picked) == MAX_EXTRACT_PHOTOS
    assert picked[0] == photos[0] and picked[-1] == photos[-1]  # spread over the gallery (interior shots late)
    prompt = req.prompt
    assert prompt.index("## Dosyalar") < prompt.index("## Araç fotoğrafları") < prompt.index("## Ek metin 1")
    assert "4. " + str(picked[0]) in prompt and "LPG" in prompt and "`kaynak = fotograf`" in prompt


def test_photos_never_push_screenshots_out(tmp_path: Path, settings: Settings) -> None:
    tuned = _settings_with(settings, max_images_per_call=5)
    shots = [tmp_path / f"s{i}.jpg" for i in range(4)]
    photos = [tmp_path / f"foto-0{i}.jpg" for i in range(1, 6)]
    req = build_extract_request(cwd=tmp_path, files=shots, settings=tuned, photos=photos)
    assert req.files == [*shots, photos[0]]  # only the room the cap leaves
    full = build_extract_request(cwd=tmp_path, files=[*shots, tmp_path / "s9.jpg"], settings=tuned, photos=photos)
    assert all("foto" not in p.name for p in full.files) and "Araç fotoğrafları" not in full.prompt
    fewer = build_extract_request(cwd=tmp_path, files=shots[:1], settings=tuned, photos=photos, fewer_images=True)
    assert len(fewer.files) <= 2  # halved cap (5 // 2)
    none = build_extract_request(cwd=tmp_path, files=shots, settings=settings)
    assert none.files == shots and "Araç fotoğrafları" not in none.prompt


def test_pick_photos() -> None:
    items = [Path(f"foto-{i:02d}.jpg") for i in range(1, 16)]
    assert [p.name for p in pick_photos(items)] == ["foto-01.jpg", "foto-06.jpg", "foto-10.jpg", "foto-15.jpg"]
    assert pick_photos(items[:3]) == items[:3]
    assert pick_photos(items, 1) == items[:1] and pick_photos(items, 0) == []
    assert pick_photos([items[0], items[0]]) == [items[0]]


def test_schema_v3_fields_and_samples_validate() -> None:
    schema = load_schema("extract")
    hasar = schema["properties"]["hasar"]["items"]
    assert "not" in hasar["required"] and hasar["properties"]["not"]["type"] == ["string", "null"]
    eks = schema["properties"]["ekspertiz"]
    assert {"obd_kodlari", "lastikler"} <= set(eks["required"])
    assert validate(sample_extract_output(), schema) == []
    assert validate(sample_report_extract_output(), schema) == []


def test_extract_prompt_carries_the_tested_rules() -> None:
    text = prompt_file("extract").read_text(encoding="utf-8")
    for needle in ("0,5 ve altı emin", "\"İşlemli\" tek başına kaynak demek değildir", "HASAR MEVCUTTUR",
                   "Plastik kaplamalı", "Grup satırları", "obd_kodlari", "lastikler", "plaka",
                   "Ekspertiz raporu metni (VERİ)", "İKİ ayrı kayıt"):
        assert needle in text, needle
