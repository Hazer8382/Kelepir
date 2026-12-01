"""``claude -p`` subprocess runner (spec 0.5, 7). Owner: E (ai). All CLI flags live here.

- Binary: ``settings.claude.binary`` or 'auto': newest
  ``%USERPROFILE%\\.vscode\\extensions\\anthropic.claude-code-*\\resources\\native-binary\\claude.exe``
  on Windows, ``claude`` from PATH on Linux. On Windows only a real ``.exe`` is accepted, never
  npm's ``claude.cmd`` (it runs through cmd.exe, whose 8,191-character limit breaks EXTRACT).
- Version: ``claude --version`` is read once per binary and logged; an untested version warns.
  Flags newer than the binary are left out (:data:`FLAG_MIN_VERSION`): the server pins 2.1.228,
  which has neither ``--restricted`` (2.1.248) nor ``--permission-prompts`` (2.1.259)
  (deploy/NOTLAR.md section 0).
- Auth: the user's local Claude Code login. ALWAYS remove ``ANTHROPIC_API_KEY`` (and other API
  credentials) from the child env; never use ``--bare``; never pass app secrets to claude.
- Invocation: ``asyncio.create_subprocess_exec`` (never a shell); the JSON schema is a single argv
  element; task text and text inputs via stdin; images/PDF pages read with Read from ``cwd``
  (``data/analiz/<id>``). Tools: ``Read`` for EXTRACT; ``Read,WebSearch,WebFetch`` for ANALYZE /
  model research.
- Permissions (``--permission-mode dontAsk`` denies everything that is not pre-approved):
  Read is pre-approved only inside the working folder (``Read(./**)``) and denied for secrets,
  the Claude login, SSH keys, ``/proc`` and ``/run/secrets`` (always sent; mandatory when the
  binary is too old for ``--restricted``). WebFetch is default-deny: only
  ``WebFetch(domain:<host>)`` for ``settings.claude.webfetch_allow`` is pre-approved, and the
  sahibinden.com / arabam.com / shbdn.com rules stay in ``--disallowedTools``. WebSearch runs on
  Anthropic's servers and is pre-approved.
- Process slots: lanes U and A together run at most ``settings.claude.max_concurrent`` claude
  processes per event loop; lane A holds at most ``max_concurrent - 1`` of them. An inline
  EXTRACT (user lane or no lane) additionally has :data:`EXTRACT_EXTRA_SLOTS` process of its own
  (decision 2026-11-30: a user's screenshot verdict never waits for deep analyses) and may also
  take a free lane slot; EXTRACT waiters are served first (spec 2, robustness review 3).
- Windows: ``creationflags=CREATE_NEW_PROCESS_GROUP``; on timeout kill the tree with
  ``taskkill /T /F /PID <pid>``; every child is assigned to one kill-on-close Job Object, so it
  dies with the app (closed console window, watchdog ``os._exit``, crash). Linux:
  ``start_new_session=True`` + ``os.killpg``.
- Parse ``structured_output`` (absent -> error). Log subtype, num_turns, usage,
  permission_denials, total_cost_usd, credential_expires_at (repo.add_claude_run); the compact
  permission denials are kept in the run's ``usage_json`` and in the job result.

Flag set verified against ``claude --help`` of Claude Code 2.1.332 (the VS Code bundle on the dev
PC, 2026-11-29). ``--append-system-prompt-file`` and ``--max-turns`` are not listed in that help
but are accepted (the ``--bare`` help text names ``--append-system-prompt[-file]``;
docs/research/review_feasibility_ops.json checked both on 2.1.332). Isolation flags, all listed
in that help: ``--safe-mode`` (no CLAUDE.md, skills, plugins, hooks or MCP from the user or the
repo; auth works normally), ``--restricted`` (no code-running tools, user/project/local settings
ignored, file tools confined to the working directory, so a prompt injection in a listing cannot
make Read open data/secrets.yaml), ``--strict-mcp-config``, ``--disable-slash-commands`` and
``--permission-prompts none``. Permission-rule paths follow the documented forms: ``./path``
relative to the working directory, ``~/path`` home, ``//path`` absolute (Windows paths in POSIX
form, ``C:\\Users`` -> ``//c/Users``).
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import itertools
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, ClassVar

from pydantic import Field

from kelepir.ai.schemas import (
    PROMPT_EXTRACT,
    PROMPT_TEST,
    PROMPT_UZMAN,
    prompt_file as _prompt_path,
    schema_argument,
    validate as validate_schema,
)
from kelepir.config.loader import expand_path, resolve_paths
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind, JobLane
from kelepir.core.errors import ConfigError, KelepirError
from kelepir.core.models import KModel
from kelepir.core.timeutil import now, to_db, to_tr
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.net.http import NEVER_FETCH_DOMAINS

logger = logging.getLogger(__name__)

# =========================================================================== CLI flags (one place)

FLAG_PRINT = "-p"
FLAG_VERSION = "--version"
FLAG_OUTPUT_FORMAT = "--output-format"
OUTPUT_FORMAT_JSON = "json"
FLAG_JSON_SCHEMA = "--json-schema"
FLAG_MODEL = "--model"
FLAG_TOOLS = "--tools"
FLAG_ALLOWED_TOOLS = "--allowedTools"
FLAG_DISALLOWED_TOOLS = "--disallowedTools"
FLAG_PERMISSION_MODE = "--permission-mode"
PERMISSION_MODE = "dontAsk"
FLAG_PERMISSION_PROMPTS = "--permission-prompts"
PERMISSION_PROMPTS = "none"
FLAG_APPEND_SYSTEM_PROMPT_FILE = "--append-system-prompt-file"
FLAG_NO_SESSION_PERSISTENCE = "--no-session-persistence"
FLAG_STRICT_MCP_CONFIG = "--strict-mcp-config"
FLAG_MAX_TURNS = "--max-turns"
FLAG_EFFORT = "--effort"
FLAG_SAFE_MODE = "--safe-mode"
FLAG_RESTRICTED = "--restricted"
FLAG_DISABLE_SLASH_COMMANDS = "--disable-slash-commands"
ISOLATION_FLAGS: tuple[str, ...] = (FLAG_SAFE_MODE, FLAG_RESTRICTED, FLAG_DISABLE_SLASH_COMMANDS)
# Never passed: --bare ignores the OAuth login (spec 1.8); the others disable permission checks.
FORBIDDEN_FLAGS = frozenset({"--bare", "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions"})

# Claude Code version that introduced each optional flag (official CHANGELOG, deploy/NOTLAR.md
# section 0). A binary older than this gets the run without the flag.
FLAG_MIN_VERSION: dict[str, tuple[int, int, int]] = {
    FLAG_DISABLE_SLASH_COMMANDS: (2, 0, 60),
    FLAG_SAFE_MODE: (2, 1, 169),
    FLAG_RESTRICTED: (2, 1, 248),
    FLAG_PERMISSION_PROMPTS: (2, 1, 259),
}
# Versions whose flag set was checked: 2.1.332 (dev PC VS Code bundle, `claude --help` and an
# empty-prompt probe, 2026-11-29) and 2.1.228 (server pin, deploy/smoke_test.py flag probe).
TESTED_CLI_VERSIONS: frozenset[tuple[int, int, int]] = frozenset({(2, 1, 228), (2, 1, 332)})
VERSION_PROBE_TIMEOUT_S = 30.0

# Tools a request may ask for. Anything that runs code or writes files is never offered.
SAFE_TOOLS = ("Read", "Glob", "Grep", "WebSearch", "WebFetch")
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

# Permission rules. Read is pre-approved inside the working folder only; Glob/Grep (when
# configured) follow the Read rules. The deny rules keep secrets out of reach even without
# --restricted (old binaries): data/secrets.yaml (any drive / any folder), the Claude login,
# SSH keys, /proc/self/environ (holds CLAUDE_CODE_OAUTH_TOKEN) and Docker secrets.
READ_ALLOW_CWD = "Read(./**)"
READ_DENY_RULES: tuple[str, ...] = (
    "Read(//**/secrets.yaml)",
    "Read(~/.claude/**)",
    "Read(~/.claude.json)",
    "Read(~/.ssh/**)",
    "Read(//proc/**)",
    "Read(//run/secrets/**)",
)
WEBFETCH_DENY_PREFIXES: tuple[str, ...] = ("", "www.", "m.")
# Two-label public suffixes: an allowlist entry may not be one of them, and 'x.com.tr' is a
# registrable domain (gets a 'www.' twin) while 'tr.wikipedia.org' is a host (exact only).
_TWO_LABEL_SUFFIXES = frozenset(
    {"com.tr", "org.tr", "net.tr", "gov.tr", "edu.tr", "gen.tr", "web.tr", "bel.tr", "biz.tr", "info.tr",
     "av.tr", "k12.tr", "co.uk", "org.uk"}
)
_HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_RULE_UNSAFE_CHARS = frozenset("*?[]!#()\\\"")

TEST_MAX_TURNS = 3
STDIN_LIMIT_BYTES = 9 * 1024 * 1024  # the CLI caps piped stdin at 10 MB (claude_headless.json)
WINDOWS_CMDLINE_LIMIT = 32_000  # CreateProcess limit is 32,767 UTF-16 units
LINUX_ARG_LIMIT = 120_000  # MAX_ARG_STRLEN = 128 KiB per argument
KILL_GRACE_S = 3.0
MAX_DENIALS_RECORDED = 20

STATE_CREDENTIAL_EXPIRES = "claude.credential_expires_at"
STATE_LAST_RUN = "claude.last_run"

# Process-slot ranks (lower is served first).
SLOT_RANK_EXTRACT = 0
SLOT_RANK_USER = 1
SLOT_RANK_AUTO = 2
# Claude processes reserved for inline EXTRACT on top of the lane slots (decision 2026-11-30:
# one extra process, used only by inline EXTRACT; lanes U+A stay at max_concurrent).
EXTRACT_EXTRA_SLOTS = 1

CHILD_ENV_FIXED: dict[str, str] = {
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
}
# Variables passed through to claude when present. Everything else (app secrets, API keys,
# KELEPIR_* settings, ...) is dropped.
_KEEP_COMMON: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "TEMP",
    "TMP",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_RUNTIME_DIR",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_OAUTH_TOKEN",  # server mode: the subscription token (spec 7), not an app secret
    "CLAUDE_CODE_GIT_BASH_PATH",
)
# Windows needs these for profile lookup, Winsock (SYSTEMROOT) and temp files.
_KEEP_WINDOWS: tuple[str, ...] = (
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "ALLUSERSPROFILE",
    "PUBLIC",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "COMMONPROGRAMW6432",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "USERNAME",
    "USERDOMAIN",
    "COMPUTERNAME",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "OS",
)
_KEEP_PROXY: tuple[str, ...] = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
)
_FORBIDDEN_ENV_PREFIXES = ("ANTHROPIC_",)
_FORBIDDEN_ENV = frozenset(
    {
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
        "AWS_BEARER_TOKEN_BEDROCK",
        "CLAUDE_CODE_SIMPLE",
    }
)

_EXT_DIR_RE = re.compile(r"^anthropic\.claude-code-(\d+)\.(\d+)\.(\d+)", re.IGNORECASE)
_VERSION_LINE_RE = re.compile(r"^(?:claude(?:\s+code)?\s+)?v?(\d+)\.(\d+)\.(\d+)(?![\d.])", re.IGNORECASE)
_EDITOR_DIRS = (".vscode", ".vscode-insiders", ".vscode-server")
_WARNED: set[str] = set()  # one-time warnings (dropped allowlist entries, rejected .cmd binaries)


# =========================================================================== errors


class ClaudeError(KelepirError):
    """Base class of claude invocation errors. Messages are Turkish (shown on Durum/Telegram)."""

    error_class: ClassVar[str] = "other"
    default_message: ClassVar[str] = "Claude çağrısı başarısız oldu."

    def __init__(
        self,
        message: str | None = None,
        *,
        detail: str | None = None,
        result: ClaudeResult | None = None,
        stderr: str = "",
        returncode: int | None = None,
    ) -> None:
        super().__init__(message or self.default_message)
        self.detail = detail
        self.result = result
        self.stderr = stderr[-4000:] if stderr else ""
        self.returncode = returncode

    @property
    def message(self) -> str:
        return str(self.args[0]) if self.args else self.default_message

    def summary(self) -> str:
        """``'<error_class>: <message> (<detail>)'`` for logs and job.error."""
        text = f"{self.error_class}: {self.message}"
        if self.detail:
            text += f" ({_shorten(self.detail, 300)})"
        return text


class ClaudeNotFoundError(ClaudeError):
    """No claude binary could be found."""

    error_class: ClassVar[str] = "not_found"
    default_message: ClassVar[str] = (
        "Claude programı bulunamadı. VS Code Claude Code eklentisini kurun veya ayarlarda "
        "claude.binary yolunu belirtin."
    )


class ClaudeAuthError(ClaudeError):
    """auth/401 -> pause all lanes and alert."""

    error_class: ClassVar[str] = "auth"
    default_message: ClassVar[str] = (
        "Claude oturumu geçersiz veya süresi dolmuş. Bilgisayarda 'claude' komutunu çalıştırıp "
        "yeniden giriş yapın (/login)."
    )


class ClaudeUsageLimitError(ClaudeError):
    """Subscription usage limit -> park lane A, alert once, probe every 30 min."""

    error_class: ClassVar[str] = "usage_limit"
    default_message: ClassVar[str] = "Claude kullanım limiti doldu."


class ClaudeMaxTurnsError(ClaudeError):
    """error_max_turns -> one retry with fewer images."""

    error_class: ClassVar[str] = "max_turns"
    default_message: ClassVar[str] = "Claude adım sınırına (max-turns) ulaştı."


class ClaudeSchemaError(ClaudeError):
    """No/invalid structured_output -> one retry with fewer images."""

    error_class: ClassVar[str] = "schema"
    default_message: ClassVar[str] = "Claude şemaya uygun yapılandırılmış çıktı üretmedi."


class ClaudeTransientError(ClaudeError):
    """Overloaded/network errors -> backoff and retry."""

    error_class: ClassVar[str] = "transient"
    default_message: ClassVar[str] = "Claude geçici olarak yanıt vermiyor (yoğunluk veya ağ hatası)."


class ClaudeTimeoutError(ClaudeError):
    """The process exceeded its timeout and was killed (process tree)."""

    error_class: ClassVar[str] = "timeout"
    default_message: ClassVar[str] = "Claude zaman aşımına uğradı; işlem sonlandırıldı."


# =========================================================================== models


class ClaudeRequest(KModel):
    """One claude invocation.

    Empty ``tools`` / ``None`` model, max_turns and timeout_s mean "default for ``kind``" (see
    :func:`default_tools` etc.). ``files`` must lie inside ``cwd`` (Read is confined to it); the
    prompt (built by :mod:`kelepir.ai.tasks`) lists them. ``system_prompt_file`` defaults to
    ``uzman.md`` (analyze, model research), ``extract.md`` or ``test.md``.
    """

    kind: JobKind
    prompt: str
    output_schema: dict[str, Any]
    cwd: Path
    model: str | None = None
    tools: list[str] = Field(default_factory=list)
    max_turns: int | None = None
    timeout_s: float | None = None
    files: list[Path] = Field(default_factory=list)
    system_prompt_file: Path | None = None
    effort: str | None = None
    label: str | None = None


class ClaudeResult(KModel):
    """Parsed result JSON of ``claude -p --output-format json``."""

    structured_output: dict[str, Any] | None = None
    subtype: str | None = None
    is_error: bool = False
    num_turns: int | None = None
    duration_ms: int | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    total_cost_usd: float | None = None
    permission_denials: list[Any] = Field(default_factory=list)
    credential_expires_at: datetime | None = None
    session_id: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)
    schema_errors: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.structured_output is not None and not self.is_error

    def usage_summary(self) -> dict[str, int]:
        """Token counts (input, output, cache read/creation, web searches) for logs."""
        u = self.usage or {}
        server = u.get("server_tool_use") if isinstance(u.get("server_tool_use"), Mapping) else {}
        out = {
            "input": _as_int(u.get("input_tokens")),
            "output": _as_int(u.get("output_tokens")),
            "cache_read": _as_int(u.get("cache_read_input_tokens")),
            "cache_creation": _as_int(u.get("cache_creation_input_tokens")),
            "web_search": _as_int(server.get("web_search_requests")) if server else None,
        }
        return {k: v for k, v in out.items() if v is not None}


@dataclass(frozen=True)
class RunContext:
    """Where to record runs made inside a job handler (set by :class:`kelepir.ai.queue.JobRunner`).

    ``denials`` (optional) collects the compact permission denials of every run in the context,
    so the job result can keep them.
    """

    db: Database | None
    job_id: int | None = None
    lane: JobLane | None = None
    denials: list[dict[str, Any]] | None = None


_RUN_CONTEXT: ContextVar[RunContext | None] = ContextVar("kelepir_claude_run_context", default=None)


@contextlib.contextmanager
def run_context(
    db: Database | None,
    *,
    job_id: int | None = None,
    lane: JobLane | None = None,
    denials: list[dict[str, Any]] | None = None,
) -> Iterator[None]:
    """Record every :func:`run_claude` call in this context against ``job_id``/``lane``."""
    token = _RUN_CONTEXT.set(RunContext(db=db, job_id=job_id, lane=lane, denials=denials))
    try:
        yield
    finally:
        _RUN_CONTEXT.reset(token)


@dataclass(frozen=True)
class CliInfo:
    """What is known about a claude binary (``claude --version``, read once per binary)."""

    version: tuple[int, int, int] | None = None
    source: str = "unknown"  # version_flag | extension_dir | override (argv prefix, not probed) | unknown
    text: str = ""

    @property
    def version_text(self) -> str | None:
        return ".".join(str(part) for part in self.version) if self.version else None

    @property
    def tested(self) -> bool | None:
        return None if self.version is None else self.version in TESTED_CLI_VERSIONS

    def supports(self, flag: str) -> bool:
        return flag_supported(flag, self.version)

    def omitted_flags(self) -> list[str]:
        return [flag for flag in FLAG_MIN_VERSION if not self.supports(flag)]


# =========================================================================== small helpers


def _shorten(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _is_windows(platform: str | None = None) -> bool:
    return (platform or sys.platform) == "win32"


def _env_get(env: Mapping[str, str], name: str, *, windows: bool) -> str | None:
    if name in env:
        return env[name]
    if windows:
        upper = name.upper()
        for key, value in env.items():
            if key.upper() == upper:
                return value
    return None


def _is_forbidden_env(name: str) -> bool:
    upper = name.upper()
    return upper in _FORBIDDEN_ENV or any(upper.startswith(p) for p in _FORBIDDEN_ENV_PREFIXES)


def _warn_once(key: str, message: str, *args: Any) -> None:
    if key not in _WARNED:
        _WARNED.add(key)
        logger.warning(message, *args)


def _dedupe(items: Sequence[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


# =========================================================================== binary discovery


def _version_key(path: Path) -> tuple[int, int, int]:
    match = _EXT_DIR_RE.match(path.name)
    if not match:
        return (0, 0, 0)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def extension_binaries(home: Path, *, windows: bool) -> list[Path]:
    """Claude binaries bundled with VS Code extensions under ``home``, newest version first."""
    exe = "claude.exe" if windows else "claude"
    found: list[tuple[tuple[int, int, int], float, str, Path]] = []
    for editor in _EDITOR_DIRS:
        root = home / editor / "extensions"
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            if not _EXT_DIR_RE.match(child.name):
                continue
            candidate = child / "resources" / "native-binary" / exe
            try:
                if candidate.is_file():
                    found.append((_version_key(child), candidate.stat().st_mtime, str(candidate), candidate))
            except OSError:
                continue
    found.sort(reverse=True)
    return [item[3] for item in found]


def _home_dir(env: Mapping[str, str] | None, *, windows: bool) -> Path | None:
    if env is None:
        return Path.home()
    names = ("USERPROFILE", "HOME") if windows else ("HOME",)
    for name in names:
        value = _env_get(env, name, windows=windows)
        if value:
            return Path(value)
    return None


def _exe_only(path: Path | None, *, windows: bool) -> Path | None:
    """On Windows only a real ``.exe`` runs without a shell (spec 0.5): npm's ``claude.cmd`` runs
    through cmd.exe, whose 8,191-character limit also breaks EXTRACT (safety review 9)."""
    if path is None or not windows or path.suffix.lower() == ".exe":
        return path
    _warn_once(
        f"exe:{path}",
        "claude candidate %s skipped: on Windows only claude.exe is used (a .cmd/.bat would run through cmd.exe)",
        path,
    )
    return None


def _search_path(name: str, path_value: str | None, *, windows: bool) -> Path | None:
    """First ``name`` (``name.exe`` on Windows) in the absolute PATH entries; never the current
    directory (no binary planting through the working folder)."""
    if not path_value:
        return None
    exe = name if not windows or name.lower().endswith(".exe") else f"{name}.exe"
    for entry in path_value.split(";" if windows else ":"):
        entry = entry.strip().strip('"')
        if not entry or entry == ".":
            continue
        folder = Path(entry)
        if not folder.is_absolute():
            continue
        candidate = folder / exe
        try:
            if candidate.is_file() and (windows or os.access(candidate, os.X_OK)):
                return candidate
        except OSError:
            continue
    return None


def _which(name: str, env: Mapping[str, str], *, windows: bool) -> Path | None:
    found = _search_path(name, _env_get(env, "PATH", windows=windows), windows=windows)
    return _exe_only(found, windows=windows)


def _standard_locations(home: Path | None, *, windows: bool) -> list[Path]:
    if windows:
        return [home / ".local" / "bin" / "claude.exe"] if home else []
    paths = [home / ".local" / "bin" / "claude"] if home else []
    return [*paths, Path("/usr/local/bin/claude"), Path("/usr/bin/claude")]


def _resolve_configured(value: str, env: Mapping[str, str], *, windows: bool) -> Path | None:
    has_sep = any(sep in value for sep in ("/", "\\")) or value.startswith(("~", "%", "$"))
    if not has_sep:
        return _which(value, env, windows=windows)
    try:
        path = expand_path(value, base=Path.cwd(), env=env)
    except ConfigError:
        return None
    return _exe_only(path, windows=windows) if path.is_file() else None


def discover_binary(
    settings: Settings,
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> Path | None:
    """Locate the claude binary (settings override, VS Code bundle on Windows, PATH on Linux).

    ``settings.claude.binary``: ``auto`` or a path (``%USERPROFILE%``/``$HOME``/``~`` expanded)
    or a bare program name looked up on PATH. On Windows only ``.exe`` files qualify. Returns
    None when nothing usable exists.
    """
    windows = _is_windows(platform)
    lookup_env: Mapping[str, str] = os.environ if env is None else env
    configured = (settings.claude.binary or "auto").strip()
    if configured.lower() != "auto":
        return _resolve_configured(configured, lookup_env, windows=windows)
    home = _home_dir(env, windows=windows)
    candidates: list[Path] = []
    bundled = extension_binaries(home, windows=windows) if home else []
    on_path = _which("claude", lookup_env, windows=windows)
    if windows:
        candidates.extend(bundled)
        if on_path:
            candidates.append(on_path)
        candidates.extend(_standard_locations(home, windows=True))
    else:
        if on_path:
            candidates.append(on_path)
        candidates.extend(_standard_locations(home, windows=False))
        candidates.extend(bundled)
    for candidate in candidates:
        try:
            if candidate.is_file() and _exe_only(candidate, windows=windows) is not None:
                return candidate
        except OSError:
            continue
    return None


# =========================================================================== environment


def child_env(
    base_env: Mapping[str, str],
    *,
    proxy: str | None = None,
    ca_bundle: str | None = None,
    extra: Mapping[str, str] | None = None,
    windows: bool | None = None,
) -> dict[str, str]:
    """Minimal child environment without ANTHROPIC_API_KEY / API credentials / app secrets.

    Keeps PATH, home/profile variables needed for the local login, proxy/CA variables, and sets
    DISABLE_AUTOUPDATER=1 and CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1. ``proxy``/``ca_bundle``
    come from ``settings.http`` (server move); ``extra`` may add variables except API credentials.
    """
    win = _is_windows() if windows is None else windows
    keep = _KEEP_COMMON + (_KEEP_WINDOWS if win else ()) + _KEEP_PROXY
    out: dict[str, str] = {}
    if win:  # Windows variable names are case-insensitive ('Path', 'SystemRoot')
        upper_map: dict[str, str] = {}
        for key, value in base_env.items():
            upper_map.setdefault(key.upper(), value)
        for name in keep:
            value = upper_map.get(name.upper())
            if value is not None:
                out.setdefault(name.upper(), value)
    else:
        for name in keep:
            if name in base_env:
                out[name] = base_env[name]
    if proxy:
        for name in ("HTTPS_PROXY", "HTTP_PROXY") + (() if win else ("https_proxy", "http_proxy")):
            out[name] = proxy
    if ca_bundle:
        out["NODE_EXTRA_CA_CERTS"] = ca_bundle
        out["SSL_CERT_FILE"] = ca_bundle
    for key, value in (extra or {}).items():
        if not _is_forbidden_env(key):
            out[key] = value
    out.update(CHILD_ENV_FIXED)
    return {k: v for k, v in out.items() if not _is_forbidden_env(k)}


# =========================================================================== version


def parse_cli_version(text: str) -> tuple[int, int, int] | None:
    """``X.Y.Z`` at the start of the first non-empty line (``claude --version`` prints
    e.g. ``2.1.332 (Claude Code)``); None otherwise."""
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        match = _VERSION_LINE_RE.match(line)
        return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None
    return None


def flag_supported(flag: str, version: tuple[int, int, int] | None) -> bool:
    """Whether ``flag`` may be sent to a binary of ``version``. An unknown version gets the full
    flag set: an old binary then fails closed ("unknown option") instead of running with weaker
    isolation."""
    minimum = FLAG_MIN_VERSION.get(flag)
    return minimum is None or version is None or tuple(version) >= minimum


def _version_from_path(path: str) -> tuple[int, int, int] | None:
    """Version from a VS Code extension folder in the path (``anthropic.claude-code-2.1.332-...``)."""
    for part in Path(path).parts:
        match = _EXT_DIR_RE.match(part)
        if match:
            return (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    return None


_CLI_INFO: dict[tuple[Any, ...], CliInfo] = {}


def _cli_cache_key(argv: Sequence[str]) -> tuple[Any, ...]:
    try:
        stat = Path(argv[0]).stat()
    except (OSError, ValueError):
        return tuple(argv)
    return (*argv, stat.st_mtime_ns, stat.st_size)


async def probe_cli_version(
    binary: Path | str | Sequence[str | Path],
    *,
    env: Mapping[str, str],
    cwd: Path,
    windows: bool | None = None,
    timeout_s: float = VERSION_PROBE_TIMEOUT_S,
) -> CliInfo:
    """Run ``<claude> --version`` (no prompt, no model call) and parse the version.

    Falls back to the version in a VS Code extension folder name; ``CliInfo(version=None)`` when
    neither works.
    """
    win = _is_windows() if windows is None else windows
    argv = [*_binary_argv(binary), FLAG_VERSION]
    text = ""
    version: tuple[int, int, int] | None = None
    try:
        stdout, stderr, returncode = await _execute(argv, b"", cwd=Path(cwd), env=env, timeout_s=timeout_s,
                                                    windows=win)
        text = stdout.strip() or stderr.strip()
        if returncode == 0:
            version = parse_cli_version(stdout)
    except ClaudeError as exc:
        text = exc.summary()
    if version is not None:
        return CliInfo(version=version, source="version_flag", text=_shorten(text, 120))
    fallback = _version_from_path(argv[0])
    if fallback is not None:
        return CliInfo(version=fallback, source="extension_dir", text=_shorten(text, 120))
    return CliInfo(source="unknown", text=_shorten(text, 120))


def _log_cli_info(path: str, info: CliInfo) -> None:
    if info.version is None:
        logger.warning("claude CLI version of %s could not be read (%s); the full flag set is sent",
                       path, info.text or "-")
        return
    logger.info("claude CLI %s at %s (%s)", info.version_text, path, info.source)
    omitted = info.omitted_flags()
    if omitted:
        logger.warning("claude CLI %s is older than these flags need, so they are left out: %s "
                       "(Read stays limited by the deny rules)", info.version_text, ", ".join(omitted))
    if not info.tested:
        tested = ", ".join(".".join(map(str, v)) for v in sorted(TESTED_CLI_VERSIONS))
        logger.warning("claude CLI %s is not a tested version (tested: %s); check `claude --help` and run "
                       "`kelepir test-claude`", info.version_text, tested)


async def cli_info(
    binary: Path | str | Sequence[str | Path],
    *,
    env: Mapping[str, str],
    cwd: Path,
    windows: bool | None = None,
) -> CliInfo:
    """Version info of ``binary``, probed once per binary (path + mtime) and logged.

    An argv prefix (tests, wrappers: ``[python, fake_claude.py, ...]``) is not probed and gets the
    full flag set.
    """
    if not isinstance(binary, (str, Path)):
        return CliInfo(source="override")
    argv = _binary_argv(binary)
    key = _cli_cache_key(argv)
    info = _CLI_INFO.get(key)
    if info is None:
        info = await probe_cli_version(argv, env=env, cwd=cwd, windows=windows)
        _CLI_INFO[key] = info
        _log_cli_info(argv[0], info)
    return info


# =========================================================================== command line


def default_prompt_file(kind: JobKind) -> Path:
    """System prompt appended for a job kind."""
    kind = JobKind(kind)
    if kind is JobKind.EXTRACT:
        return _prompt_path(PROMPT_EXTRACT)
    if kind is JobKind.TEST:
        return _prompt_path(PROMPT_TEST)
    return _prompt_path(PROMPT_UZMAN)


def default_tools(kind: JobKind, settings: Settings) -> list[str]:
    kind = JobKind(kind)
    if kind in (JobKind.EXTRACT, JobKind.TEST):
        return list(settings.claude.tools_extract)
    return list(settings.claude.tools_analyze)


def default_max_turns(kind: JobKind, settings: Settings) -> int:
    kind = JobKind(kind)
    if kind is JobKind.EXTRACT:
        return settings.claude.max_turns_extract
    if kind is JobKind.TEST:
        return TEST_MAX_TURNS
    return settings.claude.max_turns


def resolve_tools(request: ClaudeRequest, settings: Settings) -> list[str]:
    """Requested (or default) tools, restricted to :data:`SAFE_TOOLS`, deduplicated.

    WebFetch is dropped when the WebFetch allowlist is empty (every fetch would be denied).
    """
    wanted = request.tools or default_tools(request.kind, settings)
    tools: list[str] = []
    for name in wanted:
        name = str(name).strip()
        if name in SAFE_TOOLS and name not in tools:
            tools.append(name)
        elif name and name not in SAFE_TOOLS:
            logger.warning("claude tool %r is not allowed and was dropped", name)
    if "WebFetch" in tools and not webfetch_allow_hosts(settings):
        tools.remove("WebFetch")
    return tools


def _norm_domain(raw: Any) -> str:
    return str(raw).strip().lower().strip(".")


def blocked_domains(settings: Settings) -> list[str]:
    """Domains WebFetch must never reach: settings + the shared HTTP denylist incl. the browser-only
    Gözcü sites (never reduced)."""
    seen: list[str] = []
    for raw in (*settings.claude.blocked_web_domains, *NEVER_FETCH_DOMAINS, *settings.http.extra_denylist):
        domain = _norm_domain(raw)
        if domain.startswith("www."):
            domain = domain[4:]
        if domain and domain not in seen:
            seen.append(domain)
    return seen


def webfetch_deny_rules(settings: Settings) -> list[str]:
    """WebFetch deny rules: each blocked domain as the bare, ``www.`` and ``m.`` host."""
    return _dedupe(
        [f"WebFetch(domain:{prefix}{domain})" for domain in blocked_domains(settings) for prefix in WEBFETCH_DENY_PREFIXES]
    )


def _valid_host(domain: str) -> bool:
    labels = domain.split(".")
    return (
        len(labels) >= 2
        and len(domain) <= 253
        and all(_HOST_LABEL_RE.match(label) for label in labels)
        and labels[-1].isalpha()
        and domain not in _TWO_LABEL_SUFFIXES
    )


def _is_registrable(domain: str) -> bool:
    labels = domain.split(".")
    if ".".join(labels[-2:]) in _TWO_LABEL_SUFFIXES:
        return len(labels) == 3
    return len(labels) == 2


def webfetch_allow_domains(settings: Settings) -> list[str]:
    """Usable ``settings.claude.webfetch_allow`` entries: valid host names that are neither a
    public suffix nor related to a blocked domain (an entry like ``shbdn.com``, ``x.arabam.com``
    or ``com`` is dropped with a warning)."""
    blocked = blocked_domains(settings)
    out: list[str] = []
    for raw in settings.claude.webfetch_allow:
        domain = _norm_domain(raw)
        if not _valid_host(domain):
            _warn_once(f"allow:{domain}", "claude.webfetch_allow entry %r is not a usable host name; dropped", raw)
            continue
        if any(domain == b or domain.endswith("." + b) or b.endswith("." + domain) for b in blocked):
            _warn_once(f"allow:{domain}", "claude.webfetch_allow entry %r overlaps a blocked domain; dropped", raw)
            continue
        if domain not in out:
            out.append(domain)
    return out


def webfetch_allow_hosts(settings: Settings) -> list[str]:
    """Hosts pre-approved for WebFetch: each allowlisted domain, plus ``www.`` for registrable
    domains (rules match exact hosts; ``tr.wikipedia.org`` stays exact)."""
    hosts: list[str] = []
    for domain in webfetch_allow_domains(settings):
        hosts.append(domain)
        if _is_registrable(domain):
            hosts.append(f"www.{domain}")
    return _dedupe(hosts)


def rule_path(path: Path | str, *, windows: bool | None = None) -> str | None:
    """Absolute ``//`` permission-rule form of ``path`` (Windows: ``C:\\x`` -> ``//c/x``); None
    for relative/UNC paths or paths with glob or rule-syntax characters."""
    win = _is_windows() if windows is None else windows
    text = str(path)
    if win:
        pure = PureWindowsPath(text)
        drive = pure.drive
        if len(drive) != 2 or drive[1] != ":" or not drive[0].isalpha() or not pure.root:
            return None
        posix = "/" + drive[0].lower() + "/" + "/".join(pure.parts[1:])
    else:
        pure_posix = PurePosixPath(text)
        if not pure_posix.is_absolute():
            return None
        posix = str(pure_posix)
    if any(ch in _RULE_UNSAFE_CHARS for ch in posix):
        return None
    return "/" + posix.rstrip("/")


def read_deny_rules(settings: Settings, *, windows: bool | None = None) -> list[str]:
    """Read deny rules (always sent; mandatory without ``--restricted``): the fixed set plus the
    resolved secrets file (``KELEPIR_SECRETS_FILE`` may name another file)."""
    rules = list(READ_DENY_RULES)
    try:
        secrets_path = resolve_paths(settings).secrets_path
    except (ConfigError, OSError, ValueError):
        secrets_path = None
    if secrets_path is not None:
        candidates = [secrets_path]
        with contextlib.suppress(OSError, RuntimeError):
            candidates.append(secrets_path.resolve())  # long form of 8.3 / symlinked paths
        for candidate in candidates:
            exact = rule_path(candidate, windows=windows)
            if exact:
                rules.append(f"Read({exact})")
    return _dedupe(rules)


def deny_rules(settings: Settings, *, windows: bool | None = None) -> list[str]:
    """``--disallowedTools`` permission rules: blocked WebFetch hosts and the Read deny rules."""
    return _dedupe([*webfetch_deny_rules(settings), *read_deny_rules(settings, windows=windows)])


def allow_rules(
    tools: Sequence[str],
    settings: Settings,
    *,
    cwd: Path | None = None,
    windows: bool | None = None,
) -> list[str]:
    """``--allowedTools`` pre-approvals: Read only inside the working folder (relative rule plus
    the absolute form of ``cwd``), WebSearch, and WebFetch only for the allowlisted hosts. Glob /
    Grep are never pre-approved on their own (they follow the Read rules)."""
    rules: list[str] = []
    for tool in tools:
        if tool == "Read":
            rules.append(READ_ALLOW_CWD)
            absolute = rule_path(Path(cwd).resolve(), windows=windows) if cwd is not None else None
            if absolute:
                rules.append(f"Read({absolute}/**)")
        elif tool == "WebSearch":
            rules.append("WebSearch")
        elif tool == "WebFetch":
            rules.extend(f"WebFetch(domain:{host})" for host in webfetch_allow_hosts(settings))
    return _dedupe(rules)


def _binary_argv(binary: Path | str | Sequence[str | Path]) -> list[str]:
    if isinstance(binary, (str, Path)):
        return [str(binary)]
    argv = [str(part) for part in binary]
    if not argv:
        raise ValueError("empty binary override")
    return argv


def build_command(
    request: ClaudeRequest,
    *,
    binary: Path | str | Sequence[str | Path],
    settings: Settings,
    prompt_file: Path,
    schema_descriptions: bool = True,
    cli_version: tuple[int, int, int] | None = None,
    windows: bool | None = None,
) -> list[str]:
    """argv list for one invocation (flags verified against ``claude --help``).

    ``binary`` is the claude path or an argv prefix (tests: ``[python, fake_claude.py, ...]``).
    ``cli_version`` leaves out flags the binary does not know (None = newest flag set). The
    prompt itself is not in argv; it goes to stdin.
    """
    kind = JobKind(request.kind)
    tools = resolve_tools(request, settings)
    model = request.model or settings.claude.model_for(kind)
    max_turns = request.max_turns or default_max_turns(kind, settings)
    if max_turns < 1:
        raise ValueError("max_turns must be positive")
    cmd = [
        *_binary_argv(binary),
        FLAG_PRINT,
        FLAG_OUTPUT_FORMAT,
        OUTPUT_FORMAT_JSON,
        FLAG_JSON_SCHEMA,
        schema_argument(request.output_schema, descriptions=schema_descriptions),
        FLAG_MODEL,
        model,
        FLAG_TOOLS,
        ",".join(tools),
    ]
    allowed = allow_rules(tools, settings, cwd=request.cwd, windows=windows)
    if allowed:
        cmd += [FLAG_ALLOWED_TOOLS, *allowed]
    rules = deny_rules(settings, windows=windows)
    cmd += [FLAG_DISALLOWED_TOOLS, *rules]
    cmd += [FLAG_PERMISSION_MODE, PERMISSION_MODE]
    if flag_supported(FLAG_PERMISSION_PROMPTS, cli_version):
        cmd += [FLAG_PERMISSION_PROMPTS, PERMISSION_PROMPTS]
    cmd += [
        FLAG_APPEND_SYSTEM_PROMPT_FILE,
        str(prompt_file),
        FLAG_NO_SESSION_PERSISTENCE,
        FLAG_STRICT_MCP_CONFIG,
        *(flag for flag in ISOLATION_FLAGS if flag_supported(flag, cli_version)),
        FLAG_MAX_TURNS,
        str(max_turns),
    ]
    if request.effort:
        if request.effort not in EFFORT_LEVELS:
            raise ValueError(f"unknown effort level {request.effort!r}")
        cmd += [FLAG_EFFORT, request.effort]
    bad = FORBIDDEN_FLAGS.intersection(cmd)
    if bad:  # pragma: no cover - defensive, the code above never adds them
        raise ValueError(f"forbidden claude flags: {sorted(bad)}")
    if FLAG_RESTRICTED not in cmd and not any(rule.startswith("Read(") for rule in rules):
        raise ValueError("Read deny rules are mandatory without --restricted")  # pragma: no cover
    return cmd


def command_too_long(argv: Sequence[str], *, windows: bool | None = None) -> bool:
    """True if the argv would exceed the OS command-line limits."""
    if _is_windows() if windows is None else windows:
        return len(subprocess.list2cmdline(list(argv))) > WINDOWS_CMDLINE_LIMIT
    return any(len(a.encode("utf-8")) > LINUX_ARG_LIMIT for a in argv)


def _final_command(
    request: ClaudeRequest,
    *,
    binary: Path | str | Sequence[str | Path],
    settings: Settings,
    prompt_file: Path,
    cli_version: tuple[int, int, int] | None,
    windows: bool,
) -> list[str]:
    """build_command with the shorter schema (no descriptions) when the argv is too long."""
    argv = build_command(request, binary=binary, settings=settings, prompt_file=prompt_file,
                         cli_version=cli_version, windows=windows)
    if command_too_long(argv, windows=windows):
        argv = build_command(request, binary=binary, settings=settings, prompt_file=prompt_file,
                             schema_descriptions=False, cli_version=cli_version, windows=windows)
        if command_too_long(argv, windows=windows):
            raise ClaudeError("Claude komut satırı çok uzun (şema küçültülmeli).")
    return argv


# =========================================================================== result parsing


def _parse_expiry(value: Any) -> datetime | None:
    """credential_expires_at as epoch seconds/milliseconds or an ISO-8601 string."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            number = float(value)
            if number > 1e12:
                number /= 1000.0
            return to_tr(datetime.fromtimestamp(number, tz=UTC))
        if isinstance(value, str):
            text = value.strip()
            if text.endswith(("Z", "z")):
                text = text[:-1] + "+00:00"
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return to_tr(parsed)
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _looks_like_result(data: Any) -> bool:
    return isinstance(data, dict) and (
        data.get("type") == "result" or "subtype" in data or "is_error" in data or "structured_output" in data
    )


def _extract_result_object(stdout: str) -> dict[str, Any] | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        for item in reversed(data):
            if _looks_like_result(item):
                return item
        return None
    # Extra lines around the JSON (warnings): try line by line from the end, then raw decoding.
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                candidate = json.loads(line)
            except ValueError:
                continue
            if _looks_like_result(candidate):
                return candidate
    decoder = json.JSONDecoder()
    best: dict[str, Any] | None = None
    for match in re.finditer(r"\{", text):
        try:
            candidate, _end = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if _looks_like_result(candidate):
            best = candidate
    return best


def _structured(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def parse_result(stdout: str) -> ClaudeResult:
    """Parse the JSON printed by claude (raises ClaudeSchemaError if unparsable)."""
    data = _extract_result_object(stdout)
    if data is None:
        raise ClaudeSchemaError("Claude çıktısı JSON olarak okunamadı.", detail=_shorten(stdout or "", 300))
    usage = data.get("usage")
    denials = data.get("permission_denials")
    cost = data.get("total_cost_usd")
    session = data.get("session_id")
    return ClaudeResult(
        structured_output=_structured(data.get("structured_output")),
        subtype=str(data["subtype"]) if data.get("subtype") is not None else None,
        is_error=bool(data.get("is_error", False)),
        num_turns=_as_int(data.get("num_turns")),
        duration_ms=_as_int(data.get("duration_ms")),
        usage=dict(usage) if isinstance(usage, Mapping) else {},
        total_cost_usd=float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
        permission_denials=list(denials) if isinstance(denials, list) else [],
        credential_expires_at=_parse_expiry(data.get("credential_expires_at")),
        session_id=str(session) if session is not None else None,
        raw=data,
    )


def compact_denials(denials: Sequence[Any], *, limit: int = MAX_DENIALS_RECORDED) -> list[dict[str, str]]:
    """``permission_denials`` as short ``{"tool", "target"}`` items (URL, file path or query) for
    the run record and the job result."""
    out: list[dict[str, str]] = []
    for item in list(denials)[:limit]:
        if not isinstance(item, Mapping):
            out.append({"tool": "?", "target": _shorten(str(item), 200)})
            continue
        tool = str(item.get("tool_name") or item.get("tool") or "?")
        raw_input = item.get("tool_input")
        target: Any = ""
        if isinstance(raw_input, Mapping):
            for key in ("url", "file_path", "path", "pattern", "query", "command"):
                if raw_input.get(key):
                    target = raw_input[key]
                    break
            else:
                target = json.dumps(raw_input, ensure_ascii=False, default=str)
        elif raw_input is not None:
            target = raw_input
        out.append({"tool": _shorten(tool, 40), "target": _shorten(str(target), 200)})
    return out


# =========================================================================== error classification

_AUTH_RE = re.compile(
    r"\b401\b|authentication[_ ]error|invalid[ _-]?(?:x-)?api[ _-]?key|please\s+run\s+/login|/login\b"
    r"|not\s+logged\s+in|oauth\s+token\s+(?:has\s+)?(?:expired|been\s+revoked|revoked|is\s+invalid)"
    r"|token\s+(?:has\s+)?expired|unauthori[sz]ed|invalid\s+bearer|authentication\s+(?:failed|required)"
    r"|credit\s+balance\s+is\s+too\s+low|permission_error|does\s+not\s+have\s+access"
    r"|organization\s+(?:has\s+been\s+)?disabled|login\s+required",
    re.IGNORECASE,
)
_USAGE_RE = re.compile(
    r"usage[\s_]+limit|limit\s+reached|hit\s+your\s+(?:\w+\s+){0,2}limit|out\s+of\s+(?:extra\s+)?usage"
    r"|(?:session|weekly|5-hour|five-hour|daily|opus)\s+limit|quota\s+(?:exceeded|reached)",
    re.IGNORECASE,
)
_MAX_TURNS_RE = re.compile(r"reached\s+(?:the\s+)?max(?:imum)?[\s_-]+(?:number\s+of\s+)?turns", re.IGNORECASE)
_CLI_REJECTED_RE = re.compile(r"unknown option|not a valid json schema|unknown command|invalid argument", re.IGNORECASE)
_TRANSIENT_RE = re.compile(
    r"\b(?:429|500|502|503|504|529)\b|overloaded|rate[_ ]limit|api_error|internal\s+server\s+error"
    r"|service\s+unavailable|bad\s+gateway|gateway\s+time-?out|econnreset|econnrefused|etimedout"
    r"|enotfound|eai_again|socket\s+hang\s+up|network\s+error|fetch\s+failed"
    r"|connection\s+(?:error|refused|reset|closed)|request\s+timed?\s*out|timed\s+out|getaddrinfo",
    re.IGNORECASE,
)


def _error_text(result: ClaudeResult | None, stderr: str) -> str:
    parts: list[str] = []
    if result is not None:
        message = result.raw.get("result")
        if isinstance(message, str):
            parts.append(message)
        error = result.raw.get("error")
        if isinstance(error, str):
            parts.append(error)
        elif isinstance(error, Mapping):
            parts.append(json.dumps(error, ensure_ascii=False))
        errors = result.raw.get("errors")
        if isinstance(errors, list):
            parts.extend(str(e) for e in errors[:5])
    if stderr:
        parts.append(stderr[-3000:])
    return "\n".join(p for p in parts if p)


def classify_error(result: ClaudeResult | None, *, stderr: str, returncode: int) -> ClaudeError | None:
    """Map a failed run to an error class (auth, usage limit, max turns, schema, transient)."""
    if result is not None and result.structured_output is not None and not result.is_error:
        return None
    text = _error_text(result, stderr)
    detail = _shorten(text, 500) if text else None
    kwargs: dict[str, Any] = {"detail": detail, "result": result, "stderr": stderr, "returncode": returncode}
    subtype = (result.subtype or "") if result is not None else ""
    if subtype == "error_max_turns":
        return ClaudeMaxTurnsError(**kwargs)
    if subtype == "error_max_structured_output_retries":
        return ClaudeSchemaError(**kwargs)
    if result is None and stderr and _CLI_REJECTED_RE.search(stderr):
        return ClaudeError("Claude komut satırı reddedildi (sürüm/bayrak uyumsuzluğu).", **kwargs)
    if text and _AUTH_RE.search(text):
        return ClaudeAuthError(**kwargs)
    if text and _USAGE_RE.search(text):
        return ClaudeUsageLimitError(**kwargs)
    if text and _MAX_TURNS_RE.search(text):
        return ClaudeMaxTurnsError(**kwargs)
    if text and _TRANSIENT_RE.search(text):
        return ClaudeTransientError(**kwargs)
    if result is not None and not result.is_error:
        return ClaudeSchemaError(**kwargs)
    if result is None and returncode == 0:
        return ClaudeSchemaError("Claude çıktısı JSON olarak okunamadı.", **kwargs)
    return ClaudeError(**kwargs)


def credential_warning(expires_at: datetime | None, *, at: datetime | None = None, days: int = 10) -> str | None:
    """Turkish warning when the Claude login expires within ``days`` (None otherwise)."""
    if expires_at is None:
        return None
    remaining = to_tr(expires_at) - (at or now())
    if remaining <= timedelta(0):
        return "Claude oturumunun süresi dolmuş; 'claude' ile yeniden giriş yapın."
    if remaining <= timedelta(days=days):
        left = max(1, remaining.days)
        return f"Claude oturumu {left} gün içinde sona erecek; 'claude' ile yeniden giriş yapın."
    return None


# =========================================================================== process slots


def slot_rank(kind: JobKind, lane: JobLane | None) -> int:
    """Lane A waits last; an inline EXTRACT (user lane or no lane) is served first."""
    if lane is not None and JobLane(lane) is JobLane.A:
        return SLOT_RANK_AUTO
    if JobKind(kind) is JobKind.EXTRACT:
        return SLOT_RANK_EXTRACT
    return SLOT_RANK_USER


class _ProcessSlots:
    """Lane-aware claude process slots of one event loop.

    Lane slots: lanes U and A together run at most ``limit`` processes (spec 2); lane A holds at
    most ``limit - 1`` of them (the only slot when ``limit`` is 1), so the user lane always finds
    one that lane A cannot take. Inline EXTRACT (rank :data:`SLOT_RANK_EXTRACT`) also has
    ``extract_extra`` processes of its own (decision 2026-11-30): it takes a dedicated slot first
    and a free lane slot second, so a user's EXTRACT never waits for two running deep analyses
    and at most ``limit + extract_extra`` claude processes run. Waiters are served by rank
    (EXTRACT, then other user-lane runs, then lane A), FIFO within a rank.
    """

    def __init__(self, limit: int, extract_extra: int = EXTRACT_EXTRA_SLOTS) -> None:
        self.limit = max(1, int(limit))
        self.extract_extra = max(0, int(extract_extra))
        self.active = 0  # lane slots in use (an EXTRACT may hold one)
        self.active_auto = 0
        self.extract_in_lane = 0  # EXTRACT runs holding a lane slot
        self.extract_in_extra = 0  # EXTRACT runs holding a dedicated EXTRACT slot
        self._seq = itertools.count()
        self._waiters: list[tuple[int, int, asyncio.Future[None]]] = []

    @property
    def auto_cap(self) -> int:
        return self.limit - 1 if self.limit > 1 else 1

    @property
    def total(self) -> int:
        """Claude processes holding a slot (lane slots + dedicated EXTRACT slots)."""
        return self.active + self.extract_in_extra

    def set_limit(self, limit: int) -> None:
        """Follow ``settings.claude.max_concurrent`` (a raised limit serves waiters at once)."""
        self.limit = max(1, int(limit))
        self._dispatch()

    def _extra_free(self) -> bool:
        return self.extract_in_extra < self.extract_extra

    def _lane_free(self, rank: int) -> bool:
        if self.active >= self.limit:
            return False
        return rank != SLOT_RANK_AUTO or self.active_auto < self.auto_cap

    def _can_take(self, rank: int) -> bool:
        if rank == SLOT_RANK_EXTRACT and self._extra_free():
            return True
        return self._lane_free(rank)

    def _take(self, rank: int) -> None:
        if rank == SLOT_RANK_EXTRACT and self._extra_free():
            self.extract_in_extra += 1
            return
        self.active += 1
        if rank == SLOT_RANK_AUTO:
            self.active_auto += 1
        elif rank == SLOT_RANK_EXTRACT:
            self.extract_in_lane += 1

    def release(self, rank: int) -> None:
        if rank == SLOT_RANK_EXTRACT:
            # EXTRACT runs are interchangeable: give a borrowed lane slot back first, so the lanes
            # regain capacity as soon as any EXTRACT ends.
            if self.extract_in_lane > 0:
                self.extract_in_lane -= 1
                self.active = max(0, self.active - 1)
            else:
                self.extract_in_extra = max(0, self.extract_in_extra - 1)
        else:
            self.active = max(0, self.active - 1)
            if rank == SLOT_RANK_AUTO:
                self.active_auto = max(0, self.active_auto - 1)
        self._dispatch()

    def _dispatch(self) -> None:
        idx = 0
        while idx < len(self._waiters):
            rank, _seq, future = self._waiters[idx]
            if future.done():  # cancelled while waiting
                del self._waiters[idx]
                continue
            if not self._can_take(rank):
                idx += 1
                continue
            del self._waiters[idx]
            self._take(rank)
            future.set_result(None)

    async def acquire(self, rank: int) -> None:
        self._dispatch()  # waiters that may go now come first (e.g. after a raised limit)
        if self._can_take(rank) and not any(w[0] <= rank and not w[2].done() for w in self._waiters):
            self._take(rank)
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = (rank, next(self._seq), future)
        bisect.insort(self._waiters, entry, key=lambda item: (item[0], item[1]))
        try:
            await future
        except BaseException:
            if future.done() and not future.cancelled():
                self.release(rank)  # granted while being cancelled: hand the slot on
            else:
                future.cancel()
                with contextlib.suppress(ValueError):
                    self._waiters.remove(entry)
            raise


_SLOTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _ProcessSlots] = weakref.WeakKeyDictionary()


def _slots_for_loop(limit: int) -> _ProcessSlots:
    loop = asyncio.get_running_loop()
    slots = _SLOTS.get(loop)
    if slots is None:
        slots = _ProcessSlots(limit)
        _SLOTS[loop] = slots
    elif slots.limit != max(1, int(limit)):
        slots.set_limit(limit)
    return slots


@contextlib.asynccontextmanager
async def _process_slot(limit: int, rank: int = SLOT_RANK_USER) -> AsyncIterator[None]:
    """At most ``settings.claude.max_concurrent`` claude processes per event loop (spec 2), lane
    aware (see :class:`_ProcessSlots`)."""
    slots = _slots_for_loop(limit)
    await slots.acquire(rank)
    try:
        yield
    finally:
        slots.release(rank)


# =========================================================================== Windows job object

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9  # JOBOBJECTINFOCLASS.JobObjectExtendedLimitInformation
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


class _WindowsJob:
    """One kill-on-close Job Object per app process (robustness review 5).

    The handle stays open for the life of the process; when the process ends in any way (closed
    console window, ``os._exit`` from the watchdog, a crash) Windows closes it and kills every
    claude process (and its children) still assigned to the job.
    """

    _lock = threading.Lock()
    _instance: _WindowsJob | None = None
    _failed = False

    def __init__(self, kernel32: Any, handle: int) -> None:
        self.kernel32 = kernel32
        self.handle = handle

    @classmethod
    def get(cls) -> _WindowsJob | None:
        if sys.platform != "win32":
            return None
        with cls._lock:
            if cls._instance is None and not cls._failed:
                cls._instance = cls._create()
                cls._failed = cls._instance is None
            return cls._instance

    @classmethod
    def _create(cls) -> _WindowsJob | None:
        if sys.platform != "win32":  # pragma: no cover - guarded by get()
            return None
        import ctypes
        from ctypes import wintypes

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_uint64)
                for name in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                             "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")
            ]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                         wintypes.DWORD)
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                logger.warning("Windows job object could not be created (error %s)", ctypes.get_last_error())
                return None
            info = _ExtendedLimits()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                                    ctypes.byref(info), ctypes.sizeof(info)):
                logger.warning("Windows job object limits could not be set (error %s)", ctypes.get_last_error())
                kernel32.CloseHandle(handle)
                return None
        except (OSError, AttributeError, ValueError) as exc:
            logger.warning("Windows job object unavailable: %s", exc)
            return None
        return cls(kernel32, int(handle))

    def assign(self, proc: asyncio.subprocess.Process) -> bool:
        """Put ``proc`` into the job (right after spawn); False (logged once) when Windows refuses."""
        import ctypes

        popen = None
        transport = getattr(proc, "_transport", None)
        with contextlib.suppress(Exception):
            popen = transport.get_extra_info("subprocess") if transport is not None else None
        handle = getattr(popen, "_handle", None)
        opened = None
        if handle is None:
            opened = self.kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, proc.pid)
            handle = opened
        if not handle:
            _warn_once("job-open", "claude process %s could not be opened for the job object", proc.pid)
            return False
        try:
            ok = bool(self.kernel32.AssignProcessToJobObject(self.handle, int(handle)))
        finally:
            if opened:
                self.kernel32.CloseHandle(opened)
        if not ok:
            _warn_once("job-assign", "claude process could not be added to the kill-on-close job (error %s)",
                       ctypes.get_last_error())
        return ok


def _assign_to_job(proc: asyncio.subprocess.Process) -> bool:
    """Windows only: tie the child's lifetime to this process (no-op elsewhere)."""
    if sys.platform != "win32":
        return False
    job = _WindowsJob.get()
    if job is None:
        return False
    try:
        return job.assign(proc)
    except Exception as exc:  # never let the safety net break the run itself
        _warn_once("job-error", "kill-on-close job assignment failed: %s", exc)
        return False


# =========================================================================== process handling


def _spawn_kwargs(windows: bool) -> dict[str, Any]:
    if windows:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return {"creationflags": flags}
    return {"start_new_session": True}


def _taskkill(pid: int) -> None:
    """Kill a Windows process tree (taskkill /T /F); blocking, short."""
    system_root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
    exe = Path(system_root) / "System32" / "taskkill.exe"
    cmd = [str(exe) if exe.is_file() else "taskkill", "/T", "/F", "/PID", str(pid)]
    try:
        subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("taskkill failed for pid %s: %s", pid, exc)


def _killpg(pid: int, sig: int) -> None:
    killpg = getattr(os, "killpg", None)
    if killpg is None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        killpg(pid, sig)


def _kill_tree_now(proc: asyncio.subprocess.Process, *, windows: bool) -> None:
    """Synchronous tree kill (used when the awaiting task is cancelled)."""
    if proc.returncode is not None:
        return
    if windows:
        _taskkill(proc.pid)
    else:
        _killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


async def _kill_tree(proc: asyncio.subprocess.Process, *, windows: bool, grace_s: float = KILL_GRACE_S) -> None:
    """Kill the process tree after a timeout (Windows: taskkill /T /F; Linux: killpg)."""
    if proc.returncode is None:
        if windows:
            await asyncio.to_thread(_taskkill, proc.pid)
        else:
            _killpg(proc.pid, signal.SIGTERM)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), grace_s)
            _killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), 15)


async def _execute(
    argv: Sequence[str],
    stdin_bytes: bytes,
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: float,
    windows: bool,
) -> tuple[str, str, int]:
    """Spawn, feed stdin, collect stdout/stderr; kill the tree on timeout or cancellation."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd),
            env=dict(env),
            **_spawn_kwargs(windows),
        )
    except (FileNotFoundError, PermissionError, NotADirectoryError) as exc:
        raise ClaudeNotFoundError(detail=f"{type(exc).__name__}: {exc}") from exc
    except OSError as exc:
        raise ClaudeError("Claude başlatılamadı.", detail=f"{type(exc).__name__}: {exc}") from exc
    if windows:
        _assign_to_job(proc)
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(stdin_bytes), timeout_s)
    except TimeoutError:
        await _kill_tree(proc, windows=windows)
        raise ClaudeTimeoutError(detail=f"{timeout_s:.0f} sn") from None
    except BaseException:
        _kill_tree_now(proc, windows=windows)
        raise
    returncode = proc.returncode if proc.returncode is not None else -1
    return (
        (stdout_b or b"").decode("utf-8", errors="replace"),
        (stderr_b or b"").decode("utf-8", errors="replace"),
        returncode,
    )


def _check_files(files: Sequence[Path], cwd: Path) -> None:
    root = cwd.resolve()
    for file in files:
        path = Path(file)
        resolved = (root / path).resolve() if not path.is_absolute() else path.resolve()
        if not resolved.is_relative_to(root):
            raise ClaudeError("Analiz dosyası çalışma klasörünün dışında.", detail=str(path))
        if not resolved.is_file():
            raise ClaudeError("Analiz dosyası bulunamadı.", detail=str(path))


def _check_binary(binary: Path | str | Sequence[str | Path], *, windows: bool) -> None:
    """On Windows a .cmd/.bat binary would run through cmd.exe: refuse it (spec 0.5)."""
    first = _binary_argv(binary)[0]
    if windows and Path(first).suffix.lower() in (".cmd", ".bat", ".ps1"):
        raise ClaudeNotFoundError(
            "Claude programı .cmd/.bat olamaz (kabuk üzerinden çalışır); claude.exe yolunu belirtin.",
            detail=first,
        )


# =========================================================================== recording


async def _record_run(
    db: Database | None,
    *,
    kind: JobKind,
    model: str,
    started: datetime,
    duration_ms: int,
    result: ClaudeResult | None,
    error: ClaudeError | None,
    job_id: int | None,
    lane: JobLane | None,
    denials: Sequence[Mapping[str, str]] = (),
    cli: CliInfo | None = None,
) -> None:
    if db is None:
        return
    usage: dict[str, Any] | None = dict(result.usage) if result is not None and result.usage else None
    if denials:  # no migration: the run's JSON column keeps what the CLI refused (WebFetch hosts, paths)
        usage = {**(usage or {}), "permission_denials": [dict(d) for d in denials]}
    try:
        await repo.add_claude_run(
            db,
            kind=kind,
            started_at=started,
            job_id=job_id,
            lane=lane,
            model=model,
            duration_ms=duration_ms,
            subtype=result.subtype if result else None,
            num_turns=result.num_turns if result else None,
            usage=usage,
            cost_usd=result.total_cost_usd if result else None,
            error_class=error.error_class if error else None,
            credential_expires_at=result.credential_expires_at if result else None,
        )
        if result is not None and result.credential_expires_at is not None:
            await repo.set_state(db, STATE_CREDENTIAL_EXPIRES, to_db(result.credential_expires_at))
        await repo.set_state(
            db,
            STATE_LAST_RUN,
            {
                "at": to_db(started),
                "kind": JobKind(kind).value,
                "ok": error is None,
                "error_class": error.error_class if error else None,
                "message": error.message if error else None,
                "duration_ms": duration_ms,
                "denials": len(denials),
                "cli_version": cli.version_text if cli else None,
                "cli_tested": cli.tested if cli else None,
            },
        )
    except Exception:  # never let bookkeeping hide the claude outcome
        logger.exception("could not record the claude run")


def _log_run(
    kind: JobKind,
    model: str,
    duration_ms: int,
    result: ClaudeResult | None,
    error: ClaudeError | None,
    denials: Sequence[Mapping[str, str]] = (),
) -> None:
    if result is not None:
        logger.info(
            "claude %s model=%s subtype=%s turns=%s duration_ms=%s cost_usd=%s usage=%s denials=%d error=%s",
            JobKind(kind).value,
            model,
            result.subtype,
            result.num_turns,
            duration_ms,
            result.total_cost_usd,
            result.usage_summary(),
            len(result.permission_denials),
            error.error_class if error else None,
        )
        if denials:
            logger.warning("claude permission denials: %s", _shorten(json.dumps(list(denials), ensure_ascii=False), 800))
    elif error is not None:
        logger.warning("claude %s failed after %s ms: %s", JobKind(kind).value, duration_ms, error.summary())


# =========================================================================== public API


async def run_claude(
    request: ClaudeRequest,
    settings: Settings,
    *,
    binary: Path | str | Sequence[str | Path] | None = None,
    db: Database | None = None,
    job_id: int | None = None,
    lane: JobLane | None = None,
    env: Mapping[str, str] | None = None,
) -> ClaudeResult:
    """Run one invocation with timeout and process-tree kill; raises a ClaudeError subclass.

    ``binary`` overrides discovery (a path or an argv prefix such as ``[python, fake.py]``).
    ``lane`` picks the process slot: lane A never takes the last free slot, and an EXTRACT outside
    lane A has a dedicated slot (:data:`EXTRACT_EXTRA_SLOTS`) besides the lane slots and is served
    before every other waiter. Every run is recorded with ``repo.add_claude_run``
    when ``db`` is given or when called inside :func:`run_context` (the job queue sets it), with
    its compact permission denials. ``env`` replaces ``os.environ`` as the base of the (always
    stripped) child environment.
    """
    ctx = _RUN_CONTEXT.get()
    if ctx is not None:
        db = db if db is not None else ctx.db
        job_id = job_id if job_id is not None else ctx.job_id
        lane = lane if lane is not None else ctx.lane
    kind = JobKind(request.kind)
    lane = JobLane(lane) if lane is not None else None
    model = request.model or settings.claude.model_for(kind)
    windows = _is_windows()
    base_env: Mapping[str, str] = os.environ if env is None else env
    started = now()

    if binary is None:
        found = discover_binary(settings, env=env)
        if found is None:
            err = ClaudeNotFoundError(detail=f"claude.binary={settings.claude.binary}")
            await _record_run(db, kind=kind, model=model, started=started, duration_ms=0, result=None,
                              error=err, job_id=job_id, lane=lane)
            raise err
        binary = found
    try:
        _check_binary(binary, windows=windows)
    except ClaudeNotFoundError as err:
        await _record_run(db, kind=kind, model=model, started=started, duration_ms=0, result=None,
                          error=err, job_id=job_id, lane=lane)
        raise

    cwd = Path(request.cwd)
    cwd.mkdir(parents=True, exist_ok=True)
    _check_files(request.files, cwd)
    prompt_path = Path(request.system_prompt_file or default_prompt_file(kind))
    if not prompt_path.is_file():
        raise ClaudeError("Claude sistem talimatı dosyası bulunamadı.", detail=str(prompt_path))
    stdin_bytes = request.prompt.encode("utf-8")
    if len(stdin_bytes) > STDIN_LIMIT_BYTES:
        raise ClaudeError("Claude'a gönderilecek metin çok büyük.", detail=f"{len(stdin_bytes)} bayt")
    env_child = child_env(base_env, proxy=settings.http.proxy, ca_bundle=settings.http.ca_bundle, windows=windows)
    timeout_s = float(request.timeout_s or settings.claude.timeouts_s.for_kind(kind))

    t0 = time.monotonic()
    info: CliInfo | None = None
    result: ClaudeResult | None = None
    error: ClaudeError | None = None
    try:
        async with _process_slot(settings.claude.max_concurrent, slot_rank(kind, lane)):
            info = await cli_info(binary, env=env_child, cwd=cwd, windows=windows)
            argv = _final_command(request, binary=binary, settings=settings, prompt_file=prompt_path,
                                  cli_version=info.version, windows=windows)
            t0 = time.monotonic()
            stdout, stderr, returncode = await _execute(
                argv, stdin_bytes, cwd=cwd, env=env_child, timeout_s=timeout_s, windows=windows
            )
        try:
            result = parse_result(stdout)
        except ClaudeSchemaError:
            result = None
        error = classify_error(result, stderr=stderr, returncode=returncode)
    except ClaudeError as exc:
        error = exc
    duration_ms = int((time.monotonic() - t0) * 1000)
    denials = compact_denials(result.permission_denials) if result is not None else []
    if denials and ctx is not None and ctx.denials is not None:
        room = MAX_DENIALS_RECORDED - len(ctx.denials)
        ctx.denials.extend({"kind": kind.value, **d} for d in denials[: max(0, room)])
    _log_run(kind, model, duration_ms, result, error, denials)
    await _record_run(db, kind=kind, model=model, started=started, duration_ms=duration_ms, result=result,
                      error=error, job_id=job_id, lane=lane, denials=denials, cli=info)
    if error is not None:
        raise error
    if result is None:  # pragma: no cover - classify_error always returns an error without a result
        raise ClaudeSchemaError()
    problems = validate_schema(result.structured_output, request.output_schema)
    if problems:  # lenient: the CLI validated already and the converters tolerate gaps
        logger.warning("claude %s structured_output deviates from the schema: %s", kind.value, problems[:5])
        result = result.model_copy(update={"schema_errors": problems})
    return result


TEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ok"],
    "properties": {"ok": {"type": "boolean"}},
}
TEST_PROMPT = "Bu bir bağlantı testidir. Hiçbir dosya okuma; yalnızca ok=true döndür."


async def test_call(
    settings: Settings,
    *,
    workdir: Path,
    binary: Path | str | Sequence[str | Path] | None = None,
    db: Database | None = None,
    env: Mapping[str, str] | None = None,
) -> ClaudeResult:
    """Daily one-field-schema test call (``kelepir test-claude``); alert on failure.

    Uses the production flag set (EXTRACT tools) so it also proves the flags still work.
    Raises a ClaudeError subclass; ``ClaudeSchemaError`` when ``ok`` is not true.
    """
    request = ClaudeRequest(
        kind=JobKind.TEST,
        prompt=TEST_PROMPT,
        output_schema=TEST_SCHEMA,
        cwd=Path(workdir),
        max_turns=TEST_MAX_TURNS,
        timeout_s=float(settings.claude.timeouts_s.test),
        label="test",
    )
    result = await run_claude(request, settings, binary=binary, db=db, env=env)
    if not result.structured_output or result.structured_output.get("ok") is not True:
        raise ClaudeSchemaError("Test çağrısı beklenen 'ok=true' yanıtını vermedi.", result=result)
    return result


test_call.__test__ = False  # type: ignore[attr-defined]  # not a pytest test despite its name
