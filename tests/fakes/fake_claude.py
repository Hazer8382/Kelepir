"""Fake ``claude`` executable for tests (run as ``python fake_claude.py --fake-mode MODE ... <claude args>``).

It never contacts the network. Besides playing a scenario it checks the invocation contract the
real runner must honour (valid single-argv JSON schema, prompt file exists, no --bare, no
ANTHROPIC_API_KEY in the environment) and can record argv/stdin/cwd/env to a JSON file.

Modes: success, no_structured, schema_retries, usage_limit, usage_limit_text, auth, auth_401,
max_turns, overloaded, crash, garbage, noisy_success, sleep (spawns a grandchild and sleeps).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_OUTPUT = {"ok": True}


def _result(**fields: object) -> dict:
    base = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "duration_ms": 1234,
        "duration_api_ms": 1000,
        "num_turns": 2,
        "result": "",
        "session_id": "fake-session",
        "total_cost_usd": 0.0123,
        "usage": {
            "input_tokens": 1200,
            "output_tokens": 80,
            "cache_read_input_tokens": 5000,
            "cache_creation_input_tokens": 0,
            "server_tool_use": {"web_search_requests": 0},
        },
        "permission_denials": [],
        "credential_expires_at": "2027-05-01T10:00:00Z",
    }
    base.update(fields)
    return base


def _write(text: str) -> None:
    """UTF-8 bytes like the real CLI (a text stdout would use the ANSI code page on Windows)."""
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def _emit(data: dict, code: int = 0) -> None:
    _write(json.dumps(data, ensure_ascii=False))
    sys.exit(code)


def _value_after(args: list[str], flag: str) -> str | None:
    if flag in args:
        idx = args.index(flag)
        if idx + 1 < len(args):
            return args[idx + 1]
    return None


def _contract_errors(args: list[str]) -> list[str]:
    errors = []
    if "--bare" in args:
        errors.append("--bare must never be used")
    if "-p" not in args:
        errors.append("-p missing")
    if any(key.upper().startswith("ANTHROPIC_") for key in os.environ):
        errors.append("ANTHROPIC_* variable leaked into the child env")
    schema = _value_after(args, "--json-schema")
    if schema is None:
        errors.append("--json-schema missing")
    else:
        try:
            parsed = json.loads(schema)
            if not isinstance(parsed, dict) or parsed.get("type") != "object":
                errors.append("--json-schema is not an object schema")
        except ValueError:
            errors.append("--json-schema is not a valid JSON Schema")
    prompt_file = _value_after(args, "--append-system-prompt-file")
    if prompt_file is None or not Path(prompt_file).is_file():
        errors.append("--append-system-prompt-file missing or not a file")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--fake-mode", default="success")
    parser.add_argument("--fake-record", default=None)
    parser.add_argument("--fake-output", default=None, help="JSON file with the structured_output")
    parser.add_argument("--fake-pidfile", default=None)
    parser.add_argument("--fake-sleep", type=float, default=60.0)
    parser.add_argument("--fake-delay", type=float, default=0.0, help="seconds to wait before answering")
    opts, claude_args = parser.parse_known_args()
    t_start = time.time()

    if opts.fake_pidfile and opts.fake_mode == "sleep":
        # Write the pid file first so the test can find the processes quickly.
        child = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({opts.fake_sleep})"])
        Path(opts.fake_pidfile).write_text(json.dumps({"parent": os.getpid(), "child": child.pid}), encoding="utf-8")
        time.sleep(opts.fake_sleep)
        sys.exit(0)

    stdin_text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    if opts.fake_delay:
        time.sleep(opts.fake_delay)
    if opts.fake_record:
        Path(opts.fake_record).write_text(
            json.dumps(
                {"args": claude_args, "stdin": stdin_text, "cwd": os.getcwd(), "env": dict(os.environ),
                 "t_start": t_start, "t_end": time.time()},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    problems = _contract_errors(claude_args)
    if problems:
        sys.stderr.write("Error: " + "; ".join(problems) + "\n")
        sys.exit(64)

    mode = opts.fake_mode
    if mode == "success":
        output = DEFAULT_OUTPUT
        if opts.fake_output:
            output = json.loads(Path(opts.fake_output).read_text(encoding="utf-8"))
        _emit(_result(structured_output=output))
    if mode == "noisy_success":
        _write("Warning: something harmless\n")
        _write(json.dumps(_result(structured_output=DEFAULT_OUTPUT)) + "\n")
        sys.exit(0)
    if mode == "no_structured":
        _emit(_result(result="Bitti ama yapilandirilmis cikti yok."))
    if mode == "schema_retries":
        _emit(_result(subtype="error_max_structured_output_retries", is_error=True), 1)
    if mode == "usage_limit":
        _emit(_result(is_error=True, result="Claude AI usage limit reached|1764417600"), 1)
    if mode == "usage_limit_text":
        _emit(_result(is_error=True, result="You've hit your session limit · resets 3pm (Europe/Istanbul)"), 1)
    if mode == "auth":
        _emit(_result(is_error=True, result="Invalid API key · Please run /login"), 1)
    if mode == "auth_401":
        message = (
            'API Error: 401 {"type":"error","error":{"type":"authentication_error",'
            '"message":"OAuth token has expired."}}'
        )
        _emit(_result(is_error=True, result=message), 1)
    if mode == "max_turns":
        _emit(_result(subtype="error_max_turns", is_error=True, num_turns=8), 1)
    if mode == "overloaded":
        message = 'API Error: 529 {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}'
        _emit(_result(is_error=True, result=message), 1)
    if mode == "crash":
        sys.stderr.write("Error: unexpected internal failure\n")
        sys.exit(3)
    if mode == "garbage":
        _write("this is not json")
        sys.exit(0)
    sys.stderr.write(f"unknown fake mode {mode}\n")
    sys.exit(2)


if __name__ == "__main__":
    main()
