"""Import smoke test: every module imports cleanly, has no import-time side effects, and the
public names listed in docs/contracts.md exist. Stubs are imported, never called."""

from __future__ import annotations

import importlib
import json
import os
import pkgutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import kelepir

SRC = Path(__file__).resolve().parents[1] / "src"

CONTRACT: dict[str, list[str]] = {
    "kelepir.core.enums": [
        "GearboxClass", "PriceStatus", "SellerType", "Tier", "Category", "FilterStep", "FactSource",
        "Severity", "Visibility", "ListingSource", "Channel", "Stage", "Delivery", "Confidence", "LpgState",
        "KmRollback", "Part", "PartStatus", "PanelMaterial", "JobLane", "JobKind", "JobState", "OutboxState",
        "CallStatus", "OutcomeKind", "FactField", "KeywordGroup", "RawField", "stricter_category",
        "max_severity", "DIAGRAM_PARTS",
    ],
    "kelepir.core.models": [
        "KModel", "RawInput", "RawListing", "Listing", "PriceInfo", "Fact", "DamagePart", "TramerRecord",
        "TramerInfo", "EkspertizInfo", "FactSheet", "KeywordHit", "ModelMatch", "NormalizedListing",
        "Observation", "Reason", "Question", "FilterResult", "FairValue", "Scenario", "Negotiation", "Scores",
        "Evaluation", "EvaluationContext", "Verdict", "ProcessResult", "Job", "OutboxItem", "dumps", "loads",
        "canonical_json", "damage_field", "parse_damage_field",
    ],
    "kelepir.core.context": ["AppContext", "PipelineProtocol"],
    "kelepir.core.errors": ["KelepirError", "ConfigError", "NotReadyError"],
    "kelepir.core.timeutil": ["now", "to_db", "from_db", "to_tr", "start_of_day", "in_window"],
    "kelepir.core.hashing": ["sha256_file", "sha256_bytes", "content_hash", "short_hash"],
    "kelepir.config.settings": ["Settings", "Secrets", "ResolvedPaths"],
    "kelepir.config.schemas": [
        "ModelsFile", "RulesFile", "KeywordsFile", "CitiesFile", "KaskoRatioPriorFile", "PanelMaterialFile",
        "YearRange", "Family", "Variant", "GearboxOption", "XEntry", "ImpossibleCombo", "PartRule",
        "KeywordRule", "City", "RatioPrior",
    ],
    "kelepir.config.loader": [
        "load_settings", "load_secrets", "load_all", "apply_overrides", "resolve_paths", "ensure_dirs",
        "ensure_secrets_file", "load_models", "load_rules", "load_keywords", "load_cities", "load_kasko_prior",
        "load_panel_material", "ConfigBundle", "repo_root", "config_dir", "secrets_file_is_external",
    ],
    "kelepir.db.connection": ["Database", "WriteResult"],
    "kelepir.db.migrate": ["migrate", "MigrationError", "backup_database", "list_migrations"],
    "kelepir.db.repo": [
        "upsert_listing", "get_listing", "find_listing", "add_observation", "get_observations", "add_facts",
        "get_facts", "save_evaluation", "latest_evaluation", "list_evaluations", "enqueue_job", "claim_job",
        "finish_job", "reset_running_jobs", "count_jobs", "get_job", "add_claude_run", "outbox_add",
        "outbox_pending", "outbox_get", "outbox_mark_sent", "outbox_mark_failed", "mark_email_processed",
        "is_email_processed", "last_processed_uid", "get_settings_overrides", "set_settings_override",
        "delete_settings_override", "get_state", "set_state", "research_cache_get", "research_cache_put",
        "add_attachment", "add_user_outcome", "set_tracked", "set_call_status", "update_source_health",
        "touch_job", "fail_exhausted_jobs", "keep_job_lease", "job_lease_cutoff",
    ],
    "kelepir.net.http": [
        "make_client", "make_async_client", "ForbiddenDomainError", "check_url", "is_forbidden_host",
        "DENYLIST_DOMAINS", "USER_AGENT",
    ],
    "kelepir.normalize.text": ["fold", "apply_fixes", "tokenize", "contains_word", "parse_int", "parse_year",
                               "scrub_pii"],
    "kelepir.normalize.price_status": ["classify_price", "parse_tl_amount"],
    "kelepir.normalize.gearbox": ["classify_gearbox", "find_gearbox_tokens", "GearboxDecision"],
    "kelepir.normalize.lpg": ["detect_lpg", "LpgDecision"],
    "kelepir.normalize.keywords": ["KeywordEngine", "compile_keywords"],
    "kelepir.normalize.generation": ["match_model", "find_x_hits", "find_data_errors"],
    "kelepir.normalize.listing": ["normalize_listing", "raw_from_text", "stable_listing_id"],
    "kelepir.valuation.tsb": ["fetch_month_list", "fetch_archive_path", "download_xlsx", "parse_xlsx",
                              "import_xlsx", "get_k", "latest_rev"],
    "kelepir.valuation.tsb_match": ["tsb_key", "candidates_for", "match_listing_to_tsb", "TsbMatch"],
    "kelepir.valuation.fair_value": ["Comp", "load_comps", "estimate_fair_value", "relative_price",
                                     "effective_threshold"],
    "kelepir.valuation.negotiation": ["estimate_negotiation", "probability_final_le_budget"],
    "kelepir.valuation.costs": ["purchase_costs", "format_cost_line", "CostBreakdown"],
    "kelepir.valuation.distance": ["haversine_km", "find_city", "distance_km", "distance_pp"],
    "kelepir.rules.filters": ["check_f1", "check_f2", "check_f3", "check_f4", "run_filters"],
    "kelepir.rules.damage": ["assess_damage", "DamageAssessment", "DamageFinding"],
    "kelepir.rules.microns": ["baseline", "classify_reading", "upgraded_status", "MicronBand"],
    "kelepir.rules.tramer": ["assess_tramer", "TramerAssessment"],
    "kelepir.rules.scam": ["assess_scam", "ScamAssessment"],
    "kelepir.rules.motivated": ["assess_motivated", "MotivatedAssessment"],
    "kelepir.rules.resale": ["assess_resale", "ResaleAssessment"],
    "kelepir.rules.decision": ["decide", "evaluate", "combine_with_ai", "DecisionInputs", "Decision"],
    "kelepir.ai.claude_cli": ["run_claude", "discover_binary", "child_env", "build_command", "parse_result",
                              "classify_error", "test_call", "ClaudeRequest", "ClaudeResult", "ClaudeError",
                              "ClaudeAuthError", "ClaudeUsageLimitError", "ClaudeMaxTurnsError",
                              "ClaudeSchemaError", "ClaudeTransientError", "ClaudeTimeoutError"],
    "kelepir.ai.queue": ["make_idem_key", "enqueue", "auto_lane_allowed", "JobRunner"],
    "kelepir.ai.facts": ["merge_facts", "raw_listing_from_extract", "facts_from_analyze",
                         "ai_verdict_from_analyze", "report_from_analyze", "facts_from_note"],
    "kelepir.ai.research_cache": ["research_key", "get_research", "put_research"],
    "kelepir.ingest.intake": ["prepare_input", "group_by_time", "PreparedInput", "IntakeSessionManager"],
    "kelepir.ingest.tiling": ["tile_image", "needs_tiling"],
    "kelepir.ingest.pdf": ["read_pdf_text", "render_pages", "fix_split_glyphs", "PdfText"],
    "kelepir.ingest.watch_folder": ["FolderWatcher", "ensure_folders", "move_to_processed",
                                    "processed_folder_name"],
    "kelepir.ingest.links": ["parse_link", "extract_links", "checklist_message", "LinkInfo"],
    "kelepir.sources.base": ["CorporateSource", "SitemapEntry", "SourceRunResult", "parse_sitemap", "run_source"],
    "kelepir.sources.renew": ["RenewSource"],
    "kelepir.sources.toyota": ["ToyotaSource"],
    "kelepir.sources.otokoc": ["OtokocSource"],
    "kelepir.inbox.imap_client": ["ImapWatcher"],
    "kelepir.inbox.router": ["route", "original_sender", "MailKind"],
    "kelepir.inbox.passthrough": ["extract_listing_refs", "refs_to_raw_listings", "parse_push_mail",
                                  "declared_new_count", "ListingRef"],
    "kelepir.ui.app": ["create_app"],
    "kelepir.notify.templates": ["build_verdict", "headline", "caption", "full_text", "escape_html", "delta_text"],
    "kelepir.notify.outbox": ["dedupe_key", "enqueue_verdict", "flush", "Sender"],
    "kelepir.notify.telegram_bot": ["TelegramBot"],
    "kelepir.notify.digests": ["morning_digest", "evening_digest", "hourly_bundle"],
    "kelepir.ops.watchdog": ["Watchdog", "heartbeat_loop"],
    "kelepir.ops.backup": ["backup_now", "prune_backups", "prune_retention"],
    "kelepir.ops.health": ["collect_health", "ping_healthchecks", "HealthReport"],
    "kelepir.cli": ["main", "build_parser"],
    "kelepir.app.pipeline": ["Pipeline"],
    "kelepir.app.scheduler": ["build_scheduler", "startup_catch_up"],
    "kelepir.app.main": ["build_context", "run", "main"],
}


def _all_module_names() -> list[str]:
    names = ["kelepir"]
    for info in pkgutil.walk_packages(kelepir.__path__, prefix="kelepir."):
        names.append(info.name)
    return sorted(names)


def _plain_module_names() -> set[str]:
    """Non-package modules (packages' __init__ files hold only docstrings)."""
    return {
        info.name
        for info in pkgutil.walk_packages(kelepir.__path__, prefix="kelepir.")
        if not info.ispkg and info.name != "kelepir.__main__"
    }


@pytest.mark.parametrize("module_name", _all_module_names())
def test_every_module_imports(module_name: str) -> None:
    importlib.import_module(module_name)


@pytest.mark.parametrize("module_name", sorted(CONTRACT))
def test_contract_names_exist(module_name: str) -> None:
    module = importlib.import_module(module_name)
    missing = [name for name in CONTRACT[module_name] if not hasattr(module, name)]
    assert not missing, f"{module_name} lacks contract names: {missing}"


def test_every_package_is_in_contract() -> None:
    """New modules inside an owned package are fine (they are import- and layer-checked);
    a new top-level package needs a contract change."""
    known = {name.split(".")[1] for name in CONTRACT}
    packages = {name.split(".")[1] for name in _plain_module_names()}
    assert packages <= known, f"new top-level packages need a contract change: {sorted(packages - known)}"


def test_no_side_effects_at_import(tmp_path: Path) -> None:
    """Importing every module starts no thread and creates no data/watched folders."""
    data_dir = tmp_path / "data"
    home = tmp_path / "home"
    home.mkdir()
    script = textwrap.dedent(
        f"""
        import importlib, pkgutil, threading, sys
        import kelepir
        names = [i.name for i in pkgutil.walk_packages(kelepir.__path__, prefix="kelepir.")]
        for name in names:
            importlib.import_module(name)
        print(threading.active_count())
        """
    )
    env = {**os.environ, "PYTHONPATH": str(SRC), "KELEPIR_DATA_DIR": str(data_dir),
           "USERPROFILE": str(home), "HOME": str(home)}
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env,
                            timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1"
    assert not data_dir.exists()
    assert list(home.iterdir()) == []


def test_resource_files_exist_and_parse() -> None:
    base = Path(kelepir.__file__).parent
    for name in ("extract.json", "analyze.json"):
        schema = json.loads((base / "ai" / "schema" / name).read_text(encoding="utf-8"))
        assert schema["type"] == "object"
    assert (base / "ai" / "prompts" / "uzman.md").read_text(encoding="utf-8").strip()
    assert (base / "ui" / "templates" / "base.html").exists()
    assert (base / "ui" / "static" / "style.css").exists()
    assert (base / "db" / "migrations" / "001_init.sql").exists()


def test_cli_parser_has_spec_commands() -> None:
    from kelepir.cli import build_parser

    parser = build_parser()
    subactions = [a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction"]
    commands = set(subactions[0].choices)  # type: ignore[attr-defined]
    assert {"panel", "analiz", "tsb-import", "durum", "test-claude", "kaynak-tara"} <= commands
    args = parser.parse_args(["analiz", "a.png", "b.pdf", "--metin", "ilan", "--link", "https://x.example/1"])
    assert [p.name for p in args.files] == ["a.png", "b.pdf"] and args.link == ["https://x.example/1"]
