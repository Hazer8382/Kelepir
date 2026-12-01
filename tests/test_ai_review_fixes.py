"""Regression tests for the 2026-11-29 review fixes in kelepir.ai (fake claude only; the real
binary is never called and nothing is fetched).

- safety MAJOR 1: WebFetch default-deny (allowlist only), denials recorded per run and per job.
- safety MINOR 7: Read scoped to the working folder plus secret deny rules; CLI version check.
- safety MINOR 9: Windows discovery accepts only claude.exe.
- server compatibility: --restricted / --permission-prompts gated by the CLI version.
- robustness MAJOR 3: lane-aware process slots (lane A <= max_concurrent-1, EXTRACT first).
- robustness MINOR 5: kill-on-close Windows Job Object.
- robustness MINOR 13: jobs interrupted 3 times are failed at runner start.
- ANALYZE prompt: models.yaml model knowledge block.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from helpers_ai import fake_binary, pid_alive, read_json
from kelepir.ai import claude_cli, queue
from kelepir.ai.claude_cli import (
    SLOT_RANK_AUTO,
    SLOT_RANK_EXTRACT,
    SLOT_RANK_USER,
    ClaudeNotFoundError,
    ClaudeRequest,
    ClaudeTransientError,
    CliInfo,
    build_command,
    discover_binary,
    flag_supported,
    parse_cli_version,
    rule_path,
)
from kelepir.ai.facts import merge_facts
from kelepir.ai.queue import JobRunner, enqueue
from kelepir.ai.schemas import load_schema, prompt_file
from kelepir.ai.tasks import build_analyze_request, build_research_request, model_knowledge
from kelepir.config.loader import load_settings
from kelepir.config.schemas import ModelsFile
from kelepir.config.settings import ClaudeSection, ResolvedPaths, Settings
from kelepir.core.enums import JobKind, JobLane, JobState, ListingSource, Visibility
from kelepir.core.models import Job, Listing
from kelepir.db import repo
from kelepir.db.connection import Database

CONFIG = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref" / "settings.yaml"
WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only behaviour")

SIMPLE_SCHEMA = claude_cli.TEST_SCHEMA

# A fake claude whose result lists two permission denials (it prints JSON, it fetches nothing).
DENIAL_FAKE = r'''
import json, sys
sys.stdin.buffer.read()
out = {
    "type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
    "usage": {"input_tokens": 5, "output_tokens": 2}, "total_cost_usd": 0.01,
    "structured_output": {"ok": True},
    "permission_denials": [
        {"tool_name": "WebFetch", "tool_use_id": "t1", "tool_input": {"url": "https://i0.shbdn.com/a.jpg", "prompt": "x"}},
        {"tool_name": "Read", "tool_use_id": "t2", "tool_input": {"file_path": "C:/data/secrets.yaml"}},
    ],
}
sys.stdout.buffer.write(json.dumps(out).encode("utf-8"))
'''

# ``python version_fake.py <text> --version`` prints <text> like ``claude --version`` does.
VERSION_FAKE = r'''
import sys
if sys.argv[-1] == "--version":
    sys.stdout.write(sys.argv[1] + "\n")
    sys.exit(int(sys.argv[2]) if len(sys.argv) > 3 else 0)
sys.exit(3)
'''


def _request(tmp_path: Path, kind: JobKind = JobKind.EXTRACT, **kw: object) -> ClaudeRequest:
    cwd = tmp_path / "analiz" / "1"
    cwd.mkdir(parents=True, exist_ok=True)
    data: dict[str, object] = {"kind": kind, "prompt": "Görev: test", "output_schema": SIMPLE_SCHEMA, "cwd": cwd}
    data.update(kw)
    return ClaudeRequest(**data)  # type: ignore[arg-type]


def _claude(settings: Settings, **update: object) -> Settings:
    return settings.model_copy(update={"claude": settings.claude.model_copy(update=update)})


def _values(cmd: list[str], flag: str) -> list[str]:
    out: list[str] = []
    for item in cmd[cmd.index(flag) + 1 :]:
        if item.startswith("--"):
            break
        out.append(item)
    return out


def _script(tmp_path: Path, name: str, code: str) -> Path:
    path = tmp_path / name
    path.write_text(code, encoding="utf-8")
    return path


# =========================================================================== WebFetch default-deny


def test_webfetch_only_preapproved_for_allowlisted_hosts(tmp_path: Path, settings: Settings) -> None:
    cmd = build_command(_request(tmp_path, JobKind.ANALYZE), binary="claude", settings=settings,
                        prompt_file=prompt_file("uzman"))
    allowed = _values(cmd, "--allowedTools")
    webfetch = [rule for rule in allowed if rule.startswith("WebFetch")]
    assert "WebFetch" not in allowed  # no bare WebFetch: dontAsk denies every other host
    assert webfetch and all(rule.startswith("WebFetch(domain:") for rule in webfetch)
    hosts = {rule[len("WebFetch(domain:"):-1] for rule in webfetch}
    assert {"toyota.com.tr", "www.toyota.com.tr", "sikayetvar.com", "tr.wikipedia.org"} <= hosts
    assert not any(h.endswith(("sahibinden.com", "arabam.com", "shbdn.com")) for h in hosts)
    denied = _values(cmd, "--disallowedTools")
    for host in ("sahibinden.com", "www.sahibinden.com", "m.arabam.com", "shbdn.com"):
        assert f"WebFetch(domain:{host})" in denied  # deny rules kept as a second line


def test_allowlist_entries_overlapping_blocked_domains_are_dropped(settings: Settings) -> None:
    tuned = _claude(settings, webfetch_allow=["shbdn.com", "i0.shbdn.com", "Sahibinden.com", "x.arabam.com",
                                              "com", "com.tr", "letgo.com", "toyota.com.tr"])
    tuned = tuned.model_copy(update={"http": tuned.http.model_copy(update={"extra_denylist": ["letgo.com"]})})
    assert claude_cli.webfetch_allow_domains(tuned) == ["toyota.com.tr"]
    assert claude_cli.webfetch_allow_hosts(tuned) == ["toyota.com.tr", "www.toyota.com.tr"]


def test_empty_allowlist_removes_webfetch_from_tools(tmp_path: Path, settings: Settings) -> None:
    tuned = _claude(settings, webfetch_allow=[])
    cmd = build_command(_request(tmp_path, JobKind.ANALYZE), binary="claude", settings=tuned,
                        prompt_file=prompt_file("uzman"))
    assert cmd[cmd.index("--tools") + 1] == "Read,WebSearch"
    assert not any(rule.startswith("WebFetch") for rule in _values(cmd, "--allowedTools"))
    research = build_research_request(cwd=tmp_path, settings=tuned, make="Fiat", model="Egea", family_key="egea",
                                      engine="1.6", gearbox="dct_wet", generation="egea")
    assert "WebFetch kullanılamaz" in research.prompt


def test_webfetch_allow_setting_is_validated_and_matches_yaml(tmp_env: dict[str, str]) -> None:
    claude = ClaudeSection(webfetch_allow=[" Toyota.COM.tr. ", "toyota.com.tr", "tr.wikipedia.org"])
    assert claude.webfetch_allow == ["toyota.com.tr", "tr.wikipedia.org"]
    for bad in ("https://toyota.com.tr", "*.shbdn.com", "toyota", "toyota.com.tr/ikinci-el", "a b.com", "-x.com"):
        with pytest.raises(ValidationError):
            ClaudeSection(webfetch_allow=[bad])
    loaded = load_settings(CONFIG)
    assert loaded.claude.webfetch_allow == ClaudeSection().webfetch_allow  # YAML default == schema default


def test_prompts_name_the_webfetch_allowlist(tmp_path: Path, settings: Settings) -> None:
    listing = Listing(source=ListingSource.USER, source_listing_id="1", visibility=Visibility.USER_SUBMITTED,
                      title="Corolla", make="Toyota")
    req = build_analyze_request(cwd=tmp_path, settings=settings, listing=listing, facts=merge_facts([]))
    assert "WebFetch yalnız şu sitelerde açılır" in req.prompt and "toyota.com.tr" in req.prompt
    research = build_research_request(cwd=tmp_path, settings=settings, make="Toyota", model="Corolla",
                                      family_key=None, engine="1.8 Hybrid", gearbox="e_cvt", generation="e210")
    assert "WebFetch yalnız şu sitelerde açılır" in research.prompt and "sikayetvar.com" in research.prompt
    assert "sahibinden.com ve arabam.com'a ASLA" in research.prompt


# =========================================================================== Read scope and deny rules


def test_read_is_scoped_to_the_working_folder(tmp_path: Path, settings: Settings, paths: ResolvedPaths) -> None:
    req = _request(tmp_path)
    cmd = build_command(req, binary="claude", settings=settings, prompt_file=prompt_file("extract"))
    allowed = _values(cmd, "--allowedTools")
    absolute = rule_path(req.cwd.resolve())
    assert absolute is not None
    assert allowed == ["Read(./**)", f"Read({absolute}/**)"]
    denied = _values(cmd, "--disallowedTools")
    for rule in claude_cli.READ_DENY_RULES:
        assert rule in denied
    exact = rule_path(paths.secrets_path)
    assert exact is not None and f"Read({exact})" in denied


def test_secrets_file_override_is_denied(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    other = tmp_path / "gizli" / "kelepir_sirlar.yaml"
    monkeypatch.setenv("KELEPIR_SECRETS_FILE", str(other))
    rules = claude_cli.read_deny_rules(settings)
    assert f"Read({rule_path(other)})" in rules
    assert "Read(//**/secrets.yaml)" in rules


def test_rule_path_forms() -> None:
    assert rule_path(r"C:\Users\Ali Veli\data\secrets.yaml", windows=True) == "//c/Users/Ali Veli/data/secrets.yaml"
    assert rule_path(r"D:\kelepir\data\analiz\12", windows=True) == "//d/kelepir/data/analiz/12"
    assert rule_path(r"\\server\share\secrets.yaml", windows=True) is None
    assert rule_path(r"data\secrets.yaml", windows=True) is None
    assert rule_path(r"C:\a[1]\b", windows=True) is None  # glob characters would change the rule
    assert rule_path("/data/secrets.yaml", windows=False) == "//data/secrets.yaml"
    assert rule_path("/opt/kelepir/data/analiz/7/", windows=False) == "//opt/kelepir/data/analiz/7"
    assert rule_path("data/secrets.yaml", windows=False) is None


# =========================================================================== CLI version gating


def test_parse_cli_version() -> None:
    assert parse_cli_version("2.1.332 (Claude Code)\n") == (2, 1, 332)
    assert parse_cli_version("\n  v2.0.60\n") == (2, 0, 60)
    assert parse_cli_version("Claude Code 2.1.228") == (2, 1, 228)
    assert parse_cli_version("10.0.0.1 unreachable") is None
    assert parse_cli_version("error: unknown option") is None
    assert parse_cli_version("") is None


def test_flag_table() -> None:
    assert not flag_supported("--restricted", (2, 1, 228)) and flag_supported("--restricted", (2, 1, 248))
    assert not flag_supported("--permission-prompts", (2, 1, 258)) and flag_supported("--permission-prompts", (2, 1, 259))
    assert flag_supported("--safe-mode", (2, 1, 228)) and not flag_supported("--safe-mode", (2, 1, 168))
    assert all(flag_supported(f, None) for f in claude_cli.FLAG_MIN_VERSION)  # unknown -> full set (fails closed)
    assert flag_supported("--max-turns", (1, 0, 0))  # flags outside the table are always sent


@pytest.mark.parametrize(
    ("version", "restricted", "prompts", "safe_mode"),
    [
        ((2, 1, 228), False, False, True),  # server pin (deploy/NOTLAR.md)
        ((2, 1, 250), True, False, True),
        ((2, 1, 332), True, True, True),
        ((2, 1, 100), False, False, False),
        (None, True, True, True),
    ],
)
def test_build_command_follows_the_cli_version(
    tmp_path: Path, settings: Settings, version: tuple[int, int, int] | None, restricted: bool, prompts: bool,
    safe_mode: bool,
) -> None:
    cmd = build_command(_request(tmp_path, JobKind.ANALYZE), binary="claude", settings=settings,
                        prompt_file=prompt_file("uzman"), cli_version=version)
    assert ("--restricted" in cmd) is restricted
    assert ("--permission-prompts" in cmd) is prompts
    assert ("--safe-mode" in cmd) is safe_mode
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"  # always: denies what is not pre-approved
    denied = _values(cmd, "--disallowedTools")
    assert "Read(//**/secrets.yaml)" in denied and "Read(//proc/**)" in denied  # mandatory without --restricted
    assert "--bare" not in cmd


async def test_probe_cli_version_with_fake(tmp_path: Path) -> None:
    script = _script(tmp_path, "version_fake.py", VERSION_FAKE)
    env = dict(os.environ)
    ok = await claude_cli.probe_cli_version([sys.executable, str(script), "2.1.228 (Claude Code)"], env=env,
                                            cwd=tmp_path)
    assert ok.version == (2, 1, 228) and ok.source == "version_flag" and ok.tested is True
    assert ok.omitted_flags() == ["--restricted", "--permission-prompts"]
    garbage = await claude_cli.probe_cli_version([sys.executable, str(script), "bilinmeyen çıktı"], env=env,
                                                 cwd=tmp_path)
    assert garbage.version is None and garbage.source == "unknown" and garbage.tested is None
    failing = await claude_cli.probe_cli_version([sys.executable, str(script), "2.1.300", "1"], env=env,
                                                 cwd=tmp_path)
    assert failing.version is None  # a non-zero exit is never trusted


async def test_probe_falls_back_to_the_extension_folder_name(tmp_path: Path) -> None:
    folder = tmp_path / "anthropic.claude-code-2.1.300-win32-x64" / "resources" / "native-binary"
    folder.mkdir(parents=True)
    broken = folder / ("claude.exe" if sys.platform == "win32" else "claude")
    broken.write_bytes(b"not a program")
    info = await claude_cli.probe_cli_version(broken, env=dict(os.environ), cwd=tmp_path)
    assert info.version == (2, 1, 300) and info.source == "extension_dir" and info.tested is False


async def test_cli_info_probes_once_per_binary_and_warns_on_untested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(claude_cli, "_CLI_INFO", {})
    calls: list[str] = []
    answers = iter([(2, 1, 300), (2, 1, 228)])

    async def fake_probe(binary: Any, **_: Any) -> CliInfo:
        calls.append(str(binary))
        return CliInfo(version=next(answers), source="version_flag")

    monkeypatch.setattr(claude_cli, "probe_cli_version", fake_probe)
    binary = tmp_path / "claude.exe"
    binary.write_bytes(b"MZ")
    with caplog.at_level(logging.INFO, logger=claude_cli.__name__):
        first = await claude_cli.cli_info(binary, env={}, cwd=tmp_path)
        again = await claude_cli.cli_info(binary, env={}, cwd=tmp_path)
    assert first is again and first.version == (2, 1, 300) and len(calls) == 1
    assert "not a tested version" in caplog.text
    caplog.clear()
    stat = binary.stat()
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))  # binary updated in place
    with caplog.at_level(logging.INFO, logger=claude_cli.__name__):
        updated = await claude_cli.cli_info(binary, env={}, cwd=tmp_path)
    assert updated.version == (2, 1, 228) and len(calls) == 2
    assert "--restricted" in caplog.text and "not a tested version" not in caplog.text
    override = await claude_cli.cli_info(["python", "fake.py"], env={}, cwd=tmp_path)
    assert override.version is None and override.source == "override" and len(calls) == 2


async def test_run_claude_uses_the_detected_version(
    tmp_path: Path, settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def old_cli(binary: Any, **_: Any) -> CliInfo:
        return CliInfo(version=(2, 1, 228), source="version_flag")

    monkeypatch.setattr(claude_cli, "cli_info", old_cli)
    record = tmp_path / "rec.json"
    await claude_cli.run_claude(_request(tmp_path), settings, binary=fake_binary("success", record=record), db=db)
    args = read_json(record)["args"]
    assert "--restricted" not in args and "--permission-prompts" not in args
    assert "--safe-mode" in args and "--disable-slash-commands" in args
    assert "Read(~/.claude/**)" in args and "Read(./**)" in args
    last = await repo.get_state(db, claude_cli.STATE_LAST_RUN)
    assert last["cli_version"] == "2.1.228" and last["cli_tested"] is True


# =========================================================================== Windows: claude.exe only


@WINDOWS_ONLY
def test_windows_discovery_never_returns_an_npm_cmd_shim(tmp_path: Path, settings: Settings,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "profile"
    home.mkdir()
    shim_dir = tmp_path / "npm"
    shim_dir.mkdir()
    (shim_dir / "claude.cmd").write_text("@echo off\r\n", encoding="ascii")
    (shim_dir / "claude.bat").write_text("@echo off\r\n", encoding="ascii")
    env = {"USERPROFILE": str(home), "PATH": str(shim_dir), "PATHEXT": ".COM;.EXE;.BAT;.CMD"}
    assert discover_binary(settings, env=env, platform="win32") is None
    assert discover_binary(_claude(settings, binary="claude"), env=env, platform="win32") is None
    assert discover_binary(_claude(settings, binary=str(shim_dir / "claude.cmd")), env=env, platform="win32") is None
    real = shim_dir / "claude.exe"
    real.write_bytes(b"MZ")
    assert discover_binary(settings, env=env, platform="win32") == real
    assert discover_binary(_claude(settings, binary="claude"), env=env, platform="win32") == real


@WINDOWS_ONLY
def test_windows_discovery_ignores_current_and_relative_path_entries(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "claude.exe").write_bytes(b"MZ")
    (tmp_path / "rel").mkdir()
    (tmp_path / "rel" / "claude.exe").write_bytes(b"MZ")
    monkeypatch.chdir(tmp_path)
    env = {"USERPROFILE": str(tmp_path / "nohome"), "PATH": ".;rel;"}
    assert discover_binary(settings, env=env, platform="win32") is None


@WINDOWS_ONLY
async def test_run_claude_refuses_a_cmd_binary(tmp_path: Path, settings: Settings) -> None:
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off\r\n", encoding="ascii")
    with pytest.raises(ClaudeNotFoundError, match=r"\.cmd"):
        await claude_cli.run_claude(_request(tmp_path), settings, binary=shim)


# =========================================================================== lane-aware slots


async def test_slots_keep_one_slot_free_of_lane_a_and_serve_extract_first() -> None:
    slots = claude_cli._ProcessSlots(2)
    await slots.acquire(SLOT_RANK_AUTO)  # an automatic ANALYZE runs
    second_auto = asyncio.create_task(slots.acquire(SLOT_RANK_AUTO))
    await asyncio.sleep(0)
    assert not second_auto.done()  # lane A is capped at max_concurrent - 1 although a slot is free
    await slots.acquire(SLOT_RANK_USER)  # the user's queue job gets the free slot at once
    # Decision 2026-11-30: the inline EXTRACT has its own slot - it never waits for the two
    # running deep analyses (lanes U+A stay at 2).
    await asyncio.wait_for(slots.acquire(SLOT_RANK_EXTRACT), 1)
    assert slots.active == 2 and slots.extract_in_extra == 1 and slots.total == 3
    extract = asyncio.create_task(slots.acquire(SLOT_RANK_EXTRACT))  # a second EXTRACT: all full
    await asyncio.sleep(0)
    assert not extract.done()
    slots.release(SLOT_RANK_AUTO)  # automatic run finished: the waiting EXTRACT goes first
    await asyncio.sleep(0)
    assert extract.done() and not second_auto.done() and slots.extract_in_lane == 1
    slots.release(SLOT_RANK_USER)
    await asyncio.sleep(0)
    assert second_auto.done() and slots.active == 2 and slots.active_auto == 1
    slots.release(SLOT_RANK_EXTRACT)  # an EXTRACT ends: the borrowed lane slot goes back first
    assert slots.extract_in_lane == 0 and slots.extract_in_extra == 1 and slots.active == 1


async def test_slots_rank_order_with_one_slot() -> None:
    slots = claude_cli._ProcessSlots(1, extract_extra=0)  # rank order of the lane slots alone
    await slots.acquire(SLOT_RANK_AUTO)  # with a single slot lane A may still use it when idle
    order: list[str] = []

    async def wait(rank: int, name: str) -> None:
        await slots.acquire(rank)
        order.append(name)

    tasks = [asyncio.create_task(wait(SLOT_RANK_AUTO, "auto")), asyncio.create_task(wait(SLOT_RANK_USER, "user"))]
    await asyncio.sleep(0)
    tasks.append(asyncio.create_task(wait(SLOT_RANK_EXTRACT, "extract")))
    await asyncio.sleep(0)
    for rank in (SLOT_RANK_AUTO, SLOT_RANK_EXTRACT, SLOT_RANK_USER):
        slots.release(rank)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    await asyncio.gather(*tasks)
    assert order == ["extract", "user", "auto"]


async def test_slots_cancellation_never_leaks_a_slot() -> None:
    slots = claude_cli._ProcessSlots(1, extract_extra=0)  # the lane slot hand-over itself
    await slots.acquire(SLOT_RANK_USER)
    waiting = asyncio.create_task(slots.acquire(SLOT_RANK_USER))
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    granted = asyncio.create_task(slots.acquire(SLOT_RANK_EXTRACT))
    await asyncio.sleep(0)
    slots.release(SLOT_RANK_USER)  # hands the slot to 'granted' ...
    granted.cancel()  # ... which is cancelled before it resumes
    with pytest.raises(asyncio.CancelledError):
        await granted
    assert slots.active == 0 and not slots._waiters
    await asyncio.wait_for(slots.acquire(SLOT_RANK_USER), 1)  # still usable


async def test_lane_a_never_takes_the_last_slot_and_extract_does_not_wait(tmp_path: Path, settings: Settings) -> None:
    """Two automatic runs and one inline EXTRACT with max_concurrent=2: lane A runs one at a time,
    the EXTRACT runs while the first automatic run is still going (it used to wait for one).

    The automatic run lasts 8 s so a slow process start on a busy machine (seconds when several
    test suites run at once) cannot make the timing comparison flaky; the second automatic run,
    still waiting for lane A's only slot, is cancelled afterwards."""
    records = {name: tmp_path / f"{name}.json" for name in ("a1", "a2", "ex")}

    def auto(name: str) -> asyncio.Task[Any]:
        return asyncio.create_task(claude_cli.run_claude(
            _request(tmp_path, JobKind.ANALYZE), settings, lane=JobLane.A,
            binary=fake_binary("success", record=records[name], delay_s=8.0)))

    first = auto("a1")
    await asyncio.sleep(0.2)
    second = auto("a2")
    await asyncio.sleep(0.2)
    await claude_cli.run_claude(_request(tmp_path, JobKind.EXTRACT), settings, lane=JobLane.U,
                                binary=fake_binary("success", record=records["ex"]))
    assert not first.done(), "the EXTRACT waited for the automatic run"
    assert not records["a2"].exists(), "two lane A processes ran at once"
    second.cancel()  # still waiting for lane A's slot: nothing to kill
    with pytest.raises(asyncio.CancelledError):
        await second
    await first
    a1, ex = read_json(records["a1"]), read_json(records["ex"])
    assert ex["t_end"] < a1["t_end"], "the EXTRACT waited for an automatic run"


# =========================================================================== Windows job object


PARENT_SCRIPT = r'''
import asyncio, os, sys, threading, time
from pathlib import Path
from kelepir.ai import claude_cli

pidfile = sys.argv[1]
child = (
    "import json, os, subprocess, sys, time\n"
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "open(sys.argv[1] + '.tmp', 'w').write(json.dumps({'child': os.getpid(), 'grandchild': g.pid}))\n"
    "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
    "time.sleep(60)\n"
)

def hard_exit():
    while not Path(pidfile).exists():
        time.sleep(0.05)
    time.sleep(0.5)
    os._exit(1)  # like the watchdog / a closed console window

threading.Thread(target=hard_exit, daemon=True).start()
asyncio.run(claude_cli._execute([sys.executable, "-c", child, pidfile], b"", cwd=Path.cwd(),
                                env=dict(os.environ), timeout_s=120, windows=True))
'''


@WINDOWS_ONLY
def test_claude_children_die_with_the_app_process(tmp_path: Path) -> None:
    script = _script(tmp_path, "parent.py", PARENT_SCRIPT)
    pidfile = tmp_path / "pids.json"
    proc = subprocess.run([sys.executable, str(script), str(pidfile)], cwd=tmp_path, timeout=90,
                          capture_output=True, text=True, check=False)
    assert proc.returncode == 1, proc.stderr[-2000:]
    pids = read_json(pidfile)
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and (pid_alive(pids["child"]) or pid_alive(pids["grandchild"])):
            time.sleep(0.2)
        assert not pid_alive(pids["child"]), "claude child survived the app's os._exit"
        assert not pid_alive(pids["grandchild"]), "claude grandchild survived the app's os._exit"
    finally:
        for pid in (pids["child"], pids["grandchild"]):
            if pid_alive(pid):
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False)


@WINDOWS_ONLY
def test_windows_job_object_is_created_once() -> None:
    first = claude_cli._WindowsJob.get()
    assert first is not None and first.handle
    assert claude_cli._WindowsJob.get() is first


# =========================================================================== permission denials


async def test_permission_denials_recorded_in_run_and_context(tmp_path: Path, settings: Settings, db: Database) -> None:
    fake = [sys.executable, str(_script(tmp_path, "denial_fake.py", DENIAL_FAKE))]
    collected: list[dict[str, Any]] = []
    with claude_cli.run_context(db, denials=collected):
        result = await claude_cli.run_claude(_request(tmp_path), settings, binary=fake)
    assert len(result.permission_denials) == 2
    row = await db.fetchone("SELECT usage_json FROM claude_run")
    assert row is not None
    usage = json.loads(row["usage_json"])
    assert usage["input_tokens"] == 5  # quota accounting keeps working
    assert usage["permission_denials"] == [
        {"tool": "WebFetch", "target": "https://i0.shbdn.com/a.jpg"},
        {"tool": "Read", "target": "C:/data/secrets.yaml"},
    ]
    assert [(d["kind"], d["tool"]) for d in collected] == [("extract", "WebFetch"), ("extract", "Read")]
    last = await repo.get_state(db, claude_cli.STATE_LAST_RUN)
    assert last["denials"] == 2


def test_compact_denials_shapes() -> None:
    compact = claude_cli.compact_denials([
        {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/" + "x" * 400}},
        {"tool_name": "Grep", "tool_input": {"pattern": "token", "path": "/"}},
        {"tool_name": "Odd", "tool_input": {"foo": 1}},
        "not a dict",
    ] + [{"tool_name": "Read", "tool_input": {"file_path": f"/x/{i}"}} for i in range(30)])
    assert len(compact) == claude_cli.MAX_DENIALS_RECORDED
    assert compact[0]["tool"] == "WebFetch" and len(compact[0]["target"]) <= 200
    assert compact[1] == {"tool": "Grep", "target": "/"}
    assert compact[2] == {"tool": "Odd", "target": '{"foo": 1}'}
    assert compact[3] == {"tool": "?", "target": "not a dict"}


async def test_job_result_keeps_permission_denials(tmp_path: Path, settings: Settings, db: Database) -> None:
    fake = [sys.executable, str(_script(tmp_path, "denial_fake.py", DENIAL_FAKE))]
    calls: list[int] = []

    async def handler(job: Job) -> dict[str, Any]:
        calls.append(job.id)
        req = ClaudeRequest(kind=JobKind.ANALYZE, prompt="x", output_schema=SIMPLE_SCHEMA, cwd=tmp_path / "w")
        await claude_cli.run_claude(req, settings, binary=fake)
        if len(calls) == 1:
            raise ClaudeTransientError(detail="529 overloaded")  # error path keeps them too
        return {"ok": 1}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler})
    job_id, _ = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="den")
    parked = await runner.run_once(JobLane.U)
    assert parked is not None and parked.state is JobState.PARKED
    assert [d["tool"] for d in parked.result["permission_denials"]] == ["WebFetch", "Read"]
    await db.execute("UPDATE job SET park_until = NULL, state = 'pending' WHERE id = ?", (job_id,))
    done = await runner.run_once(JobLane.U)
    assert done is not None and done.state is JobState.DONE and done.result["ok"] == 1
    assert done.result["permission_denials"][0]["target"] == "https://i0.shbdn.com/a.jpg"
    rows = await db.fetchall("SELECT job_id FROM claude_run")
    assert [r["job_id"] for r in rows] == [job_id, job_id]


# =========================================================================== queue: attempts cap


async def test_start_fails_jobs_interrupted_three_times(db: Database, settings: Settings) -> None:
    alerts: list[tuple[str, str]] = []

    async def on_alert(kind: str, text: str) -> None:
        alerts.append((kind, text))

    crash_id, _ = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="crash")
    for attempt in range(3):  # claimed three times, the app died every time
        claimed = await repo.claim_job(db, JobLane.U)
        assert claimed is not None and claimed.id == crash_id and claimed.attempts == attempt + 1
        if attempt < 2:
            await repo.reset_running_jobs(db)
    once_id, _ = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="once")
    claimed = await repo.claim_job(db, JobLane.U)
    assert claimed is not None and claimed.id == once_id  # interrupted once: must be retried

    processed: list[int] = []
    done = asyncio.Event()

    async def handler(job: Job) -> dict[str, Any]:
        processed.append(job.id)
        done.set()
        return {}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, on_alert=on_alert, poll_interval_s=0.05)
    await runner.start()
    try:
        await asyncio.wait_for(done.wait(), 10)
        await asyncio.sleep(0.2)
    finally:
        await runner.stop()
    crashed = await repo.get_job(db, crash_id)
    assert crashed is not None and crashed.state is JobState.FAILED and "yarıda kaldı" in (crashed.error or "")
    assert processed == [once_id]
    assert alerts and alerts[0][0] == "exhausted" and alerts[0][1].startswith("1 Claude işi")
    assert queue.MAX_JOB_ATTEMPTS == 3


# =========================================================================== model knowledge


def _catalog(knowledge: Any = None) -> ModelsFile:
    data: dict[str, Any] = {
        "families": [
            {
                "key": "corolla_e210_sedan_hybrid",
                "tier": "P1",
                "make": "Toyota",
                "model": "Corolla",
                "generation": "e210",
                "generation_label": "E210",
                "years": {"min": 2019, "max": 2022},
                "variants": [
                    {
                        "key": "hybrid_18",
                        "engine": "1.8 Hybrid",
                        "gearbox_options": [{"gearbox": "e_cvt"}],
                        "chronic_issues": ["12V akü zayıflığı"],
                        "checklist": ["Hibrit Sistem Kontrolü raporu"],
                    }
                ],
                "chronic_issues": ["e-CVT sağlam", "12V akü zayıflığı"],
                "checklist": ["Toyota servis dökümü"],
            },
            {
                "key": "plain_family",
                "tier": "P2",
                "make": "Fiat",
                "model": "Egea",
                "generation": "egea",
                "years": {"min": 2016},
                "variants": [{"key": "etorq", "engine": "1.6 E-torQ", "gearbox_options": [{"gearbox": "torque_converter"}]}],
            },
        ],
    }
    if knowledge is not None:
        data["extensions"] = {"knowledge": knowledge}
    return ModelsFile.model_validate(data)


KNOWLEDGE = {
    "corolla_e210_sedan_hybrid": {
        "kb_keys": ["toyota/corolla/e210/1.8-hybrid/2019-2022"],
        "seller_questions": ["Bakımlar Toyota'da mı yapıldı?", "Bakımlar Toyota'da mı yapıldı?"],
        "near_term_costs": [
            {"item": "12V akü", "cost_tl": [5000, 9000], "when": "5 yaş üstü"},
            {"item": "Hibrit batarya", "cost_tl": [35000, 170000], "confidence": "low"},
        ],
        "variants": {"hybrid_18": {"checks": ["OBD blok voltaj farkı"]}},
    }
}


def test_model_knowledge_is_compact_and_merges_sources() -> None:
    info = model_knowledge(_catalog(KNOWLEDGE), "corolla_e210_sedan_hybrid", "hybrid_18")
    assert info is not None
    assert info["aile"] == "corolla_e210_sedan_hybrid" and info["varyant"] == "hybrid_18" and info["nesil"] == "E210"
    assert info["kronik_sorunlar"] == ["12V akü zayıflığı", "e-CVT sağlam"]
    assert info["kontrol_listesi"] == ["OBD blok voltaj farkı", "Hibrit Sistem Kontrolü raporu", "Toyota servis dökümü"]
    assert info["yakin_masraflar"] == ["12V akü: 5.000–9.000 TL (5 yaş üstü)", "Hibrit batarya: 35.000–170.000 TL [tahmin]"]
    assert info["saticiya_sorular"] == ["Bakımlar Toyota'da mı yapıldı?"]
    assert "toyota/corolla" not in json.dumps(info, ensure_ascii=False)  # kb_keys are not for the model


def test_model_knowledge_skips_gracefully() -> None:
    assert model_knowledge(None, "corolla_e210_sedan_hybrid") is None
    assert model_knowledge(_catalog(KNOWLEDGE), None) is None
    assert model_knowledge(_catalog(KNOWLEDGE), "unknown_family") is None
    assert model_knowledge(_catalog(), "plain_family", "etorq") is None  # no notes at all
    for broken in ("metin", ["liste"], {"corolla_e210_sedan_hybrid": "metin"},
                   {"corolla_e210_sedan_hybrid": {"seller_questions": 5, "near_term_costs": [None, 3]}}):
        info = model_knowledge(_catalog(broken), "corolla_e210_sedan_hybrid", "hybrid_18")
        assert info is not None and "saticiya_sorular" not in info  # schema lists still there
        assert info["kronik_sorunlar"][0] == "12V akü zayıflığı"


def test_model_knowledge_caps_items_and_length() -> None:
    many = {"corolla_e210_sedan_hybrid": {"seller_questions": [f"Soru {i} " + "uzun " * 80 for i in range(12)]}}
    info = model_knowledge(_catalog(many), "corolla_e210_sedan_hybrid")
    assert info is not None
    questions = info["saticiya_sorular"]
    assert len(questions) == 6 and all(len(q) <= 240 for q in questions) and questions[0].endswith("…")
    assert "varyant" not in info  # no variant given


def test_analyze_prompt_includes_model_knowledge_only_when_present(tmp_path: Path, settings: Settings) -> None:
    listing = Listing(source=ListingSource.USER, source_listing_id="2", visibility=Visibility.USER_SUBMITTED,
                      title="Corolla Hybrid", make="Toyota", model="Corolla", family_key="corolla_e210_sedan_hybrid")
    knowledge = model_knowledge(_catalog(KNOWLEDGE), "corolla_e210_sedan_hybrid", "hybrid_18")
    with_k = build_analyze_request(cwd=tmp_path, settings=settings, listing=listing, facts=merge_facts([]),
                                   knowledge=knowledge)
    assert "## Model bilgisi" in with_k.prompt and "5.000–9.000 TL" in with_k.prompt
    assert "Bakımlar Toyota'da mı yapıldı?" in with_k.prompt and "'Model bilgisi' bölümü" in with_k.prompt
    without = build_analyze_request(cwd=tmp_path, settings=settings, listing=listing, facts=merge_facts([]))
    assert "Model bilgisi" not in without.prompt
    empty = build_analyze_request(cwd=tmp_path, settings=settings, listing=listing, facts=merge_facts([]),
                                  knowledge={})
    assert "Model bilgisi" not in empty.prompt


def test_uzman_prompt_mentions_allowlist_and_knowledge() -> None:
    uzman = prompt_file("uzman").read_text(encoding="utf-8")
    assert "izin listesindeki" in uzman and "Model bilgisi" in uzman
    assert "otonomi.com" not in uzman  # it blocks Claude agents (docs/knowledge README, C20)
    assert "MY2019 Icon" in uzman  # Clio 5 1.3 TCe EDC 2019 exists (docs/knowledge/renault.md)


def test_schema_argument_still_fits_with_allow_rules(tmp_path: Path, settings: Settings) -> None:
    for name, kind in (("extract", JobKind.EXTRACT), ("analyze", JobKind.ANALYZE), ("research", JobKind.MODEL_RESEARCH)):
        req = _request(tmp_path, kind, output_schema=load_schema(name))
        cmd = build_command(req, binary=r"C:\Users\someone\.vscode\extensions\x\claude.exe", settings=settings,
                            prompt_file=prompt_file("uzman"))
        assert not claude_cli.command_too_long(cmd, windows=True)
        assert len(subprocess.list2cmdline(cmd)) < 24_000
