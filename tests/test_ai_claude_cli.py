"""Tests for kelepir.ai.claude_cli (fake claude only; the real binary is never called here)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from helpers_ai import fake_binary, pid_alive, read_json, write_json
from kelepir.ai import claude_cli
from kelepir.ai.claude_cli import (
    ClaudeAuthError,
    ClaudeError,
    ClaudeMaxTurnsError,
    ClaudeNotFoundError,
    ClaudeRequest,
    ClaudeResult,
    ClaudeSchemaError,
    ClaudeTimeoutError,
    ClaudeTransientError,
    ClaudeUsageLimitError,
    build_command,
    child_env,
    classify_error,
    discover_binary,
    parse_result,
)
from kelepir.ai.schemas import load_schema, prompt_file
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind, JobLane
from kelepir.core.timeutil import now, tr_tz
from kelepir.db import repo

SIMPLE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ok"],
    "properties": {"ok": {"type": "boolean"}},
}


def _request(tmp_path: Path, kind: JobKind = JobKind.EXTRACT, **kw: object) -> ClaudeRequest:
    cwd = tmp_path / "analiz" / "1"
    cwd.mkdir(parents=True, exist_ok=True)
    data: dict[str, object] = {"kind": kind, "prompt": "Görev: test. Şçğüöı", "output_schema": SIMPLE_SCHEMA, "cwd": cwd}
    data.update(kw)
    return ClaudeRequest(**data)  # type: ignore[arg-type]


def _settings_with(settings: Settings, **claude: object) -> Settings:
    return settings.model_copy(update={"claude": settings.claude.model_copy(update=claude)})


def _flag_values(cmd: list[str], flag: str) -> list[str]:
    """The variadic values after ``flag`` (up to the next ``--`` option)."""
    values: list[str] = []
    for item in cmd[cmd.index(flag) + 1 :]:
        if item.startswith("--"):
            break
        values.append(item)
    return values


# =========================================================================== discovery


def _make_ext(home: Path, version: str, *, exe: str = "claude.exe", editor: str = ".vscode") -> Path:
    path = home / editor / "extensions" / f"anthropic.claude-code-{version}-win32-x64" / "resources" / "native-binary"
    path.mkdir(parents=True)
    binary = path / exe
    binary.write_bytes(b"MZ")
    return binary


def test_discover_newest_vscode_extension_on_windows(tmp_path: Path, settings: Settings) -> None:
    home = tmp_path / "profile"
    _make_ext(home, "2.1.9")
    newest = _make_ext(home, "2.1.332")
    _make_ext(home, "2.0.400")
    (home / ".vscode" / "extensions" / "anthropic.claude-code-9.9.9-broken").mkdir(parents=True)
    env = {"USERPROFILE": str(home), "PATH": ""}
    assert discover_binary(settings, env=env, platform="win32") == newest


def test_discover_falls_back_to_path_and_local_bin(tmp_path: Path, settings: Settings) -> None:
    home = tmp_path / "home"
    local = home / ".local" / "bin"
    local.mkdir(parents=True)
    exe_name = "claude.exe" if sys.platform == "win32" else "claude"
    local_bin = local / exe_name
    local_bin.write_bytes(b"x")
    if sys.platform != "win32":
        local_bin.chmod(0o755)
    env = {"USERPROFILE": str(home), "HOME": str(home), "PATH": str(tmp_path / "nothing-here")}
    found = discover_binary(settings, env=env, platform=sys.platform)
    assert found == local_bin
    path_dir = tmp_path / "bin"
    path_dir.mkdir()
    on_path = path_dir / exe_name
    on_path.write_bytes(b"x")
    if sys.platform != "win32":
        on_path.chmod(0o755)
    env["PATH"] = str(path_dir)
    assert discover_binary(settings, env=env, platform=sys.platform) == on_path


def test_discover_settings_override(tmp_path: Path, settings: Settings) -> None:
    custom = tmp_path / "tools" / "claude-custom.exe"
    custom.parent.mkdir()
    custom.write_bytes(b"x")
    env = {"USERPROFILE": str(tmp_path), "HOME": str(tmp_path), "PATH": ""}
    configured = _settings_with(settings, binary=str(custom))
    assert discover_binary(configured, env=env) == custom
    via_var = _settings_with(settings, binary="%USERPROFILE%/tools/claude-custom.exe")
    assert discover_binary(via_var, env=env) == custom
    missing = _settings_with(settings, binary=str(tmp_path / "nope.exe"))
    assert discover_binary(missing, env=env) is None


def test_discover_returns_none_when_nothing_found(tmp_path: Path, settings: Settings) -> None:
    env = {"USERPROFILE": str(tmp_path), "HOME": str(tmp_path), "PATH": str(tmp_path / "empty")}
    assert discover_binary(settings, env=env, platform="win32") is None


# =========================================================================== environment


def test_child_env_strips_credentials_and_secrets() -> None:
    base = {
        "PATH": "/usr/bin",
        "HOME": "/home/u",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "ANTHROPIC_AUTH_TOKEN": "t",
        "ANTHROPIC_BASE_URL": "https://evil.example",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "TELEGRAM_TOKEN": "123:abc",
        "KELEPIR_DATA_DIR": "/data",
        "HTTPS_PROXY": "http://proxy:8080",
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth-token",
    }
    env = child_env(base, windows=False)
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert "ANTHROPIC_BASE_URL" not in env and "CLAUDE_CODE_USE_BEDROCK" not in env
    assert "TELEGRAM_TOKEN" not in env and "KELEPIR_DATA_DIR" not in env
    assert env["PATH"] == "/usr/bin" and env["HOME"] == "/home/u"
    assert env["HTTPS_PROXY"] == "http://proxy:8080"
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-token"
    assert env["DISABLE_AUTOUPDATER"] == "1"
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


def test_child_env_windows_is_case_insensitive_and_keeps_system_vars() -> None:
    base = {
        "Path": r"C:\Windows;C:\bin",
        "SystemRoot": r"C:\Windows",
        "USERPROFILE": r"C:\Users\u",
        "APPDATA": r"C:\Users\u\AppData\Roaming",
        "LOCALAPPDATA": r"C:\Users\u\AppData\Local",
        "TEMP": r"C:\Temp",
        "anthropic_api_key": "sk-lower",
    }
    env = child_env(base, windows=True)
    assert env["PATH"] == r"C:\Windows;C:\bin"
    assert env["SYSTEMROOT"] == r"C:\Windows"
    assert env["USERPROFILE"] == r"C:\Users\u"
    assert env["APPDATA"].endswith("Roaming") and env["LOCALAPPDATA"].endswith("Local")
    assert env["TEMP"] == r"C:\Temp"
    assert not any(k.upper().startswith("ANTHROPIC_") for k in env)


def test_child_env_proxy_ca_and_extra() -> None:
    env = child_env(
        {"PATH": "x"},
        proxy="http://corp:3128",
        ca_bundle="/etc/ca.pem",
        extra={"ANTHROPIC_API_KEY": "no", "FOO": "bar"},
        windows=False,
    )
    assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == "http://corp:3128"
    assert env["NODE_EXTRA_CA_CERTS"] == env["SSL_CERT_FILE"] == "/etc/ca.pem"
    assert env["FOO"] == "bar"
    assert "ANTHROPIC_API_KEY" not in env


# =========================================================================== command line


def test_build_command_extract(tmp_path: Path, settings: Settings) -> None:
    req = _request(tmp_path, JobKind.EXTRACT, output_schema=load_schema("extract"))
    cmd = build_command(req, binary=Path("claude.exe"), settings=settings, prompt_file=prompt_file("extract"))
    assert cmd[0] == "claude.exe" and cmd[1] == "-p"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    schema_arg = cmd[cmd.index("--json-schema") + 1]
    parsed = json.loads(schema_arg)
    assert parsed["type"] == "object" and "$schema" not in parsed and "title" not in parsed
    assert schema_arg.isascii()
    assert cmd[cmd.index("--model") + 1] == "opus"
    assert cmd[cmd.index("--tools") + 1] == "Read"
    allowed = _flag_values(cmd, "--allowedTools")
    assert allowed[0] == "Read(./**)" and "Read" not in allowed  # never a bare, path-less Read
    assert all(rule.startswith("Read(") and rule.endswith("/**)") for rule in allowed)
    assert not any(rule.startswith("WebFetch") for rule in allowed)  # EXTRACT has no web tools
    rules = _flag_values(cmd, "--disallowedTools")
    assert "WebFetch(domain:sahibinden.com)" in rules and "WebFetch(domain:arabam.com)" in rules
    assert "WebFetch(domain:www.sahibinden.com)" in rules and "WebFetch(domain:shbdn.com)" in rules
    # the browser-only Gözcü sites (decisions.md U12) are denied too
    assert "WebFetch(domain:dod.com.tr)" in rules and "WebFetch(domain:www.carvak.com)" in rules
    for needed in ("Read(//**/secrets.yaml)", "Read(~/.claude/**)", "Read(~/.ssh/**)", "Read(//proc/**)",
                   "Read(//run/secrets/**)"):
        assert needed in rules
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert cmd[cmd.index("--permission-prompts") + 1] == "none"
    assert Path(cmd[cmd.index("--append-system-prompt-file") + 1]).name == "extract.md"
    for flag in ("--no-session-persistence", "--strict-mcp-config", "--safe-mode", "--restricted",
                 "--disable-slash-commands"):
        assert flag in cmd
    assert cmd[cmd.index("--max-turns") + 1] == str(settings.claude.max_turns_extract)
    assert "--bare" not in cmd and "--dangerously-skip-permissions" not in cmd
    assert not any("Görev" in part for part in cmd)  # the prompt goes to stdin


def test_build_command_analyze_defaults_and_overrides(tmp_path: Path, settings: Settings) -> None:
    req = _request(tmp_path, JobKind.ANALYZE)
    cmd = build_command(req, binary=["py", "fake.py", "--fake-mode", "x"], settings=settings,
                        prompt_file=prompt_file("uzman"))
    assert cmd[:4] == ["py", "fake.py", "--fake-mode", "x"]
    assert cmd[cmd.index("--tools") + 1] == "Read,WebSearch,WebFetch"
    allowed = _flag_values(cmd, "--allowedTools")
    assert allowed[0] == "Read(./**)" and "WebSearch" in allowed
    assert "WebFetch" not in allowed and "Read" not in allowed  # default-deny: no bare WebFetch / Read
    assert "WebFetch(domain:toyota.com.tr)" in allowed and "WebFetch(domain:www.toyota.com.tr)" in allowed
    assert "WebFetch(domain:tr.wikipedia.org)" in allowed
    assert "WebFetch(domain:www.tr.wikipedia.org)" not in allowed  # a host, not a registrable domain
    assert not any("sahibinden" in rule or "arabam" in rule or "shbdn" in rule for rule in allowed)
    assert cmd[cmd.index("--max-turns") + 1] == "12"
    custom = _request(tmp_path, JobKind.ANALYZE, model="sonnet", max_turns=5, tools=["WebSearch", "Bash"],
                      effort="high")
    cmd2 = build_command(custom, binary="claude", settings=settings, prompt_file=prompt_file("uzman"))
    assert cmd2[cmd2.index("--model") + 1] == "sonnet"
    assert cmd2[cmd2.index("--max-turns") + 1] == "5"
    assert cmd2[cmd2.index("--tools") + 1] == "WebSearch"  # Bash is never offered
    assert cmd2[cmd2.index("--effort") + 1] == "high"


def test_build_command_model_override_per_kind(tmp_path: Path, settings: Settings) -> None:
    tuned = _settings_with(settings, model_overrides={JobKind.EXTRACT: "sonnet"})
    cmd = build_command(_request(tmp_path), binary="claude", settings=tuned, prompt_file=prompt_file("extract"))
    assert cmd[cmd.index("--model") + 1] == "sonnet"


def test_extra_denylist_is_added(tmp_path: Path, settings: Settings) -> None:
    tuned = settings.model_copy(update={"http": settings.http.model_copy(update={"extra_denylist": ["letgo.com"]})})
    cmd = build_command(_request(tmp_path), binary="claude", settings=tuned, prompt_file=prompt_file("extract"))
    assert "WebFetch(domain:letgo.com)" in cmd


def test_command_length_fits_windows_limit(tmp_path: Path, settings: Settings) -> None:
    for name, kind in (("extract", JobKind.EXTRACT), ("analyze", JobKind.ANALYZE), ("research", JobKind.MODEL_RESEARCH)):
        req = _request(tmp_path, kind, output_schema=load_schema(name))
        cmd = build_command(req, binary=r"C:\Users\someone\.vscode\extensions\x\claude.exe", settings=settings,
                            prompt_file=prompt_file("uzman"))
        assert not claude_cli.command_too_long(cmd, windows=True)
        assert len(subprocess.list2cmdline(cmd)) < 20_000


# =========================================================================== parsing


def test_parse_result_success() -> None:
    stdout = json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "num_turns": 3,
            "duration_ms": 6100,
            "usage": {"input_tokens": 10, "output_tokens": 5, "server_tool_use": {"web_search_requests": 2}},
            "total_cost_usd": 0.05,
            "permission_denials": [{"tool_name": "WebFetch", "tool_input": {"url": "https://www.sahibinden.com/x"}}],
            "structured_output": {"ok": True},
            "credential_expires_at": "2027-01-15T09:30:00Z",
            "session_id": "abc",
        }
    )
    result = parse_result(stdout)
    assert result.ok and result.structured_output == {"ok": True}
    assert result.num_turns == 3 and result.total_cost_usd == 0.05 and result.session_id == "abc"
    assert len(result.permission_denials) == 1
    assert result.usage_summary() == {"input": 10, "output": 5, "web_search": 2}
    expires = result.credential_expires_at
    assert expires is not None and expires.tzinfo is not None
    assert expires.astimezone(tr_tz()).hour == 12  # 09:30 UTC = 12:30 Istanbul


def test_parse_result_tolerates_noise_and_formats() -> None:
    noisy = 'Warning: login ends soon\n{"type":"result","subtype":"success","is_error":false,"structured_output":{"a":1}}\n'
    assert parse_result(noisy).structured_output == {"a": 1}
    listed = json.dumps([{"type": "system"}, {"type": "result", "subtype": "success", "structured_output": {"b": 2}}])
    assert parse_result(listed).structured_output == {"b": 2}
    as_string = json.dumps({"type": "result", "structured_output": json.dumps({"c": 3}),
                            "credential_expires_at": 1798761600000})
    parsed = parse_result(as_string)
    assert parsed.structured_output == {"c": 3}
    assert parsed.credential_expires_at is not None and parsed.credential_expires_at.year == 2027
    with pytest.raises(ClaudeSchemaError):
        parse_result("")
    with pytest.raises(ClaudeSchemaError):
        parse_result("not json at all")


# =========================================================================== classification


def _result(**raw: object) -> ClaudeResult:
    return parse_result(json.dumps({"type": "result", **raw}))


@pytest.mark.parametrize(
    ("raw", "stderr", "expected"),
    [
        ({"subtype": "success", "is_error": True, "result": "Invalid API key · Please run /login"}, "", ClaudeAuthError),
        ({"subtype": "success", "is_error": True, "result": "OAuth token has expired. Please obtain a new token."},
         "", ClaudeAuthError),
        ({"subtype": "success", "is_error": True, "result": "Claude AI usage limit reached|1764417600"}, "",
         ClaudeUsageLimitError),
        ({"subtype": "success", "is_error": True, "result": "You've hit your weekly limit · resets Mon 9am"}, "",
         ClaudeUsageLimitError),
        ({"subtype": "error_max_turns", "is_error": True}, "", ClaudeMaxTurnsError),
        ({"subtype": "error_max_structured_output_retries", "is_error": True}, "", ClaudeSchemaError),
        ({"subtype": "success", "is_error": False, "result": "done"}, "", ClaudeSchemaError),
        ({"subtype": "success", "is_error": True, "result": 'API Error: 529 {"type":"overloaded_error"}'}, "",
         ClaudeTransientError),
        ({"subtype": "error_during_execution", "is_error": True, "result": "fetch failed: ECONNRESET"}, "",
         ClaudeTransientError),
        ({"subtype": "error_during_execution", "is_error": True, "result": "something odd"}, "", ClaudeError),
    ],
)
def test_classify_error_table(raw: dict, stderr: str, expected: type[ClaudeError]) -> None:
    err = classify_error(_result(**raw), stderr=stderr, returncode=1)
    assert type(err) is expected
    assert err is not None and err.message  # Turkish user-facing message


def test_classify_error_without_result() -> None:
    assert type(classify_error(None, stderr="", returncode=0)) is ClaudeSchemaError
    assert type(classify_error(None, stderr="Error: Not logged in · Please run /login", returncode=1)) is ClaudeAuthError
    err = classify_error(None, stderr="error: unknown option '--max-turns'", returncode=1)
    assert type(err) is ClaudeError and "bayrak" in err.message
    assert type(classify_error(None, stderr="getaddrinfo ENOTFOUND api.anthropic.com", returncode=1)) is ClaudeTransientError


def test_classify_success_is_none() -> None:
    ok = _result(subtype="success", is_error=False, structured_output={"ok": True})
    assert classify_error(ok, stderr="warning", returncode=0) is None
    assert classify_error(ok, stderr="", returncode=1) is None


def test_credential_warning() -> None:
    at = datetime(2026, 12, 1, 12, 0, tzinfo=tr_tz())
    assert claude_cli.credential_warning(None) is None
    assert claude_cli.credential_warning(at + timedelta(days=30), at=at) is None
    soon = claude_cli.credential_warning(at + timedelta(days=4, hours=2), at=at)
    assert soon is not None and "4 gün" in soon
    assert "dolmuş" in (claude_cli.credential_warning(at - timedelta(hours=1), at=at) or "")


# =========================================================================== run_claude with the fake


async def test_run_success_records_contract(tmp_path: Path, settings: Settings) -> None:
    record = tmp_path / "record.json"
    output = write_json(tmp_path / "out.json", {"ok": True})
    req = _request(tmp_path)
    env = {**os.environ, "ANTHROPIC_API_KEY": "sk-should-not-leak", "TELEGRAM_TOKEN": "x"}
    result = await claude_cli.run_claude(req, settings, binary=fake_binary("success", record=record, output=output),
                                         env=env)
    assert result.ok and result.structured_output == {"ok": True}
    assert result.subtype == "success" and result.num_turns == 2
    assert result.credential_expires_at is not None
    rec = read_json(record)
    assert rec["stdin"] == "Görev: test. Şçğüöı"
    assert Path(rec["cwd"]).resolve() == req.cwd.resolve()
    assert "ANTHROPIC_API_KEY" not in rec["env"] and "TELEGRAM_TOKEN" not in rec["env"]
    assert rec["env"]["DISABLE_AUTOUPDATER"] == "1"
    assert rec["env"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    args = rec["args"]
    assert json.loads(args[args.index("--json-schema") + 1]) == SIMPLE_SCHEMA


async def test_run_reports_schema_deviation_leniently(tmp_path: Path, settings: Settings) -> None:
    off = write_json(tmp_path / "off.json", {"ok": "evet", "extra": 1})
    result = await claude_cli.run_claude(_request(tmp_path), settings, binary=fake_binary("success", output=off))
    assert result.structured_output == {"ok": "evet", "extra": 1}
    assert any("ok" in e for e in result.schema_errors) and any("extra" in e for e in result.schema_errors)
    clean = await claude_cli.run_claude(_request(tmp_path), settings, binary=fake_binary("success"))
    assert clean.schema_errors == []


async def test_run_noisy_stdout_still_parses(tmp_path: Path, settings: Settings) -> None:
    result = await claude_cli.run_claude(_request(tmp_path), settings, binary=fake_binary("noisy_success"))
    assert result.structured_output == {"ok": True}


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("no_structured", ClaudeSchemaError),
        ("schema_retries", ClaudeSchemaError),
        ("usage_limit", ClaudeUsageLimitError),
        ("usage_limit_text", ClaudeUsageLimitError),
        ("auth", ClaudeAuthError),
        ("auth_401", ClaudeAuthError),
        ("max_turns", ClaudeMaxTurnsError),
        ("overloaded", ClaudeTransientError),
        ("garbage", ClaudeSchemaError),
        ("crash", ClaudeError),
    ],
)
async def test_run_error_modes(tmp_path: Path, settings: Settings, mode: str, expected: type[ClaudeError]) -> None:
    with pytest.raises(ClaudeError) as info:
        await claude_cli.run_claude(_request(tmp_path), settings, binary=fake_binary(mode))
    assert type(info.value) is expected


async def test_run_records_claude_run_rows(tmp_path: Path, settings: Settings, db) -> None:  # type: ignore[no-untyped-def]
    await claude_cli.run_claude(_request(tmp_path), settings, binary=fake_binary("success"), db=db)
    with pytest.raises(ClaudeUsageLimitError):
        await claude_cli.run_claude(_request(tmp_path), settings, binary=fake_binary("usage_limit"), db=db,
                                    lane=JobLane.A)
    rows = await db.fetchall("SELECT * FROM claude_run ORDER BY id")
    assert len(rows) == 2
    ok, failed = rows
    assert ok["kind"] == "extract" and ok["model"] == "opus" and ok["error_class"] is None
    assert ok["subtype"] == "success" and ok["num_turns"] == 2 and ok["cost_usd"] == pytest.approx(0.0123)
    assert json.loads(ok["usage_json"])["input_tokens"] == 1200
    assert ok["credential_expires_at"] is not None
    assert failed["error_class"] == "usage_limit" and failed["lane"] == "A"
    last = await repo.get_state(db, claude_cli.STATE_LAST_RUN)
    assert last["ok"] is False and last["error_class"] == "usage_limit"
    assert await repo.get_state(db, claude_cli.STATE_CREDENTIAL_EXPIRES) is not None


async def test_run_context_supplies_job_and_lane(tmp_path: Path, settings: Settings, db) -> None:  # type: ignore[no-untyped-def]
    job_id, _ = await repo.enqueue_job(db, kind=JobKind.EXTRACT, lane=JobLane.U, idem_key="ctx-1")
    with claude_cli.run_context(db, job_id=job_id, lane=JobLane.U):
        await claude_cli.run_claude(_request(tmp_path), settings, binary=fake_binary("success"))
    row = await db.fetchone("SELECT job_id, lane FROM claude_run")
    assert row == {"job_id": job_id, "lane": "U"}


async def test_run_timeout_kills_process_tree(tmp_path: Path, settings: Settings) -> None:
    pidfile = tmp_path / "pids.json"
    req = _request(tmp_path, timeout_s=4)
    started = time.monotonic()
    with pytest.raises(ClaudeTimeoutError):
        await claude_cli.run_claude(req, settings, binary=fake_binary("sleep", pidfile=pidfile, sleep_s=60))
    assert time.monotonic() - started < 30
    pids = read_json(pidfile)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (pid_alive(pids["parent"]) or pid_alive(pids["child"])):
        await asyncio.sleep(0.2)
    assert not pid_alive(pids["parent"]), "fake claude survived the timeout"
    assert not pid_alive(pids["child"]), "grandchild survived: the process tree was not killed"


async def test_cancellation_kills_process_tree(tmp_path: Path, settings: Settings) -> None:
    pidfile = tmp_path / "pids.json"
    req = _request(tmp_path, timeout_s=120)
    task = asyncio.create_task(
        claude_cli.run_claude(req, settings, binary=fake_binary("sleep", pidfile=pidfile, sleep_s=60))
    )
    deadline = time.monotonic() + 20
    while not pidfile.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    assert pidfile.exists()
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    pids = read_json(pidfile)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (pid_alive(pids["parent"]) or pid_alive(pids["child"])):
        await asyncio.sleep(0.2)
    assert not pid_alive(pids["parent"]) and not pid_alive(pids["child"])


async def test_missing_binary_raises_not_found(tmp_path: Path, settings: Settings, db) -> None:  # type: ignore[no-untyped-def]
    tuned = _settings_with(settings, binary=str(tmp_path / "no-claude.exe"))
    with pytest.raises(ClaudeNotFoundError):
        await claude_cli.run_claude(_request(tmp_path), tuned, db=db)
    with pytest.raises(ClaudeNotFoundError):
        await claude_cli.run_claude(_request(tmp_path), settings, binary=[str(tmp_path / "nope.exe")])
    row = await db.fetchone("SELECT error_class FROM claude_run")
    assert row == {"error_class": "not_found"}


async def test_files_must_be_inside_cwd(tmp_path: Path, settings: Settings) -> None:
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"png")
    with pytest.raises(ClaudeError, match="dışında"):
        await claude_cli.run_claude(_request(tmp_path, files=[outside]), settings, binary=fake_binary("success"))
    req = _request(tmp_path)
    inside = req.cwd / "01.png"
    inside.write_bytes(b"png")
    ok = await claude_cli.run_claude(_request(tmp_path, files=[inside, Path("01.png")]), settings,
                                     binary=fake_binary("success"))
    assert ok.ok


async def test_concurrency_limit_serialises_processes(tmp_path: Path, settings: Settings) -> None:
    """max_concurrent=1: two lane runs (ANALYZE) never overlap (the process slot is per event loop).

    Inline EXTRACT has its own extra slot (decision 2026-11-30) and is covered in
    test_ai_extract_slot.py."""
    tuned = _settings_with(settings, max_concurrent=1)
    record_a, record_b = tmp_path / "a.json", tmp_path / "b.json"
    await asyncio.gather(
        claude_cli.run_claude(_request(tmp_path, JobKind.ANALYZE), tuned,
                              binary=fake_binary("success", record=record_a, delay_s=0.6)),
        claude_cli.run_claude(_request(tmp_path, JobKind.ANALYZE), tuned,
                              binary=fake_binary("success", record=record_b, delay_s=0.6)),
    )
    a, b = read_json(record_a), read_json(record_b)
    first, second = sorted((a, b), key=lambda r: r["t_start"])
    assert first["t_end"] <= second["t_start"], "two claude processes ran at the same time"


async def test_test_call_with_fake(tmp_path: Path, settings: Settings) -> None:
    record = tmp_path / "rec.json"
    result = await claude_cli.test_call(settings, workdir=tmp_path / "probe", binary=fake_binary("success", record=record))
    assert result.structured_output == {"ok": True}
    args = read_json(record)["args"]
    assert args[args.index("--max-turns") + 1] == "3"
    assert Path(args[args.index("--append-system-prompt-file") + 1]).name == "test.md"
    bad = write_json(tmp_path / "bad.json", {"ok": False})
    with pytest.raises(ClaudeSchemaError):
        await claude_cli.test_call(settings, workdir=tmp_path / "probe", binary=fake_binary("success", output=bad))


def test_test_call_is_not_collected_by_pytest() -> None:
    assert getattr(claude_cli.test_call, "__test__", True) is False


def test_now_is_timezone_aware() -> None:
    assert now().tzinfo is not None
