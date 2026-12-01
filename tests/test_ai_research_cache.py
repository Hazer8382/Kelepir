"""Tests for kelepir.ai.research_cache (cache key, TTL, enqueue, handler with the fake claude)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from helpers_ai import fake_binary, read_json, write_json
from kelepir.ai.research_cache import (
    enqueue_research,
    get_research,
    make_research_handler,
    put_research,
    research_key,
)
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind, JobLane
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database


def test_research_key_is_stable_and_folded() -> None:
    key = research_key("corolla_e210_sedan", "1.8 Hybrid", "e_cvt", "E210")
    assert key == "corolla_e210_sedan|1.8 hybrid|e_cvt|e210"
    assert research_key("corolla_e210_sedan", " 1.8  HYBRID ", "e_cvt", "e210") == key
    assert research_key(None, "1.5 dCi", None, None) == "-|1.5 dci|-|-"
    assert research_key("egea", "1.6 Multijet", "dct_wet", "Faz|2") == "egea|1.6 multijet|dct_wet|faz/2"
    assert research_key("x", "Şanzıman ÇİFT", None, None) == "x|sanziman cift|-|-"


async def test_get_put_and_ttl(db: Database) -> None:
    key = research_key("clio_5", "1.0 TCe", "cvt", "clio5")
    assert await get_research(db, key) is None
    await put_research(db, key, {"ozet": "ok", "kaynaklar": []})
    assert (await get_research(db, key)) == {"ozet": "ok", "kaynaklar": []}
    await repo.research_cache_put(db, "old", {"ozet": "eski"}, created_at=now() - timedelta(days=8))
    assert await get_research(db, "old") is None
    assert await get_research(db, "old", ttl_days=10) == {"ozet": "eski"}


async def test_enqueue_research_skips_fresh_cache(db: Database, settings: Settings) -> None:
    args = {"family_key": "megane_4", "engine": "1.3 TCe", "gearbox": "dct_wet", "generation": "megane4"}
    first = await enqueue_research(db, settings, make="Renault", model="Megane", years=[2020, 2021], **args)
    assert first is not None and first[1] is True
    again = await enqueue_research(db, settings, **args)
    assert again == (first[0], False)  # same key, same day
    job = await repo.get_job(db, first[0])
    assert job is not None and job.kind is JobKind.MODEL_RESEARCH and job.lane is JobLane.A
    assert job.payload["key"] == research_key(**args) and job.payload["years"] == [2020, 2021]
    await put_research(db, research_key(**args), {"ozet": "x"})
    assert await enqueue_research(db, settings, **args) is None


async def test_research_handler_runs_claude_and_caches(tmp_path: Path, db: Database, settings: Settings) -> None:
    output = write_json(
        tmp_path / "research.json",
        {
            "ozet": "Güvenilir.",
            "kronik_sorunlar": ["EDC kavrama aşınması [1]"],
            "geri_cagirmalar": [],
            "fiyat_gozlemleri": ["otonomi 2020 1.0 TCe 120 bin km 1.010.000 TL [2]"],
            "kaynaklar": [
                {"baslik": "Renault", "url": "https://www.renault.com.tr"},
                {"baslik": "bozuk", "url": "javascript:alert(1)"},
            ],
            "kontrol_listesi": ["Şanzıman yağı değişimi"],
        },
    )
    record = tmp_path / "rec.json"
    job_id, _ = (await enqueue_research(db, settings, family_key="clio_5", engine="1.0 TCe", gearbox="cvt",
                                        generation="clio5", make="Renault", model="Clio")) or (0, False)
    job = await repo.get_job(db, job_id)
    assert job is not None
    handler = make_research_handler(db, settings, workdir_root=tmp_path / "analiz",
                                    binary=fake_binary("success", record=record, output=output))
    result = await handler(job)
    assert result["cached"] is False and result["sources"] == 1
    cached = await get_research(db, job.payload["key"])
    assert cached is not None and cached["kronik_sorunlar"] == ["EDC kavrama aşınması [1]"]
    assert cached["kontrol_listesi"] == ["Şanzıman yağı değişimi"] and "fetched_at" in cached
    args = read_json(record)["args"]
    assert args[args.index("--tools") + 1] == "WebSearch,WebFetch"
    assert "WebFetch(domain:sahibinden.com)" in args
    row = await db.fetchone("SELECT job_id, kind, lane FROM claude_run")
    assert row == {"job_id": job_id, "kind": "model_research", "lane": "A"}
    second = await handler(job)
    assert second == {"key": job.payload["key"], "cached": True}
