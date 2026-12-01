"""Remote-access login of the web panel (phone over Tailscale, later). Owner: G (interface).

Used only when ``ui.allow_remote`` is true AND data/secrets.yaml holds ``panel.token`` (at least
16 characters); the default stays 'this PC only' (127.0.0.1, no login). The Turkish login page
takes the token once and sets a session cookie:

- value ``<expiry-epoch>.<hex HMAC-SHA256(key=token, msg=SESSION_CONTEXT + expiry)>``: the raw
  token never sits in the browser, a session survives app restarts, and changing the token ends
  every session at once;
- ``HttpOnly; SameSite=Strict; Path=/; Max-Age=<ui.session_days>`` (+ ``Secure`` over https).

Failed logins are limited per client address (:class:`LoginLimiter`). Nothing here logs or
returns the token.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import time
from collections.abc import Callable, Mapping

COOKIE_NAME = "kelepir_oturum"
SESSION_CONTEXT = b"kelepir-panel-oturum/1:"
DEFAULT_SESSION_DAYS = 30
MAX_FAILURES = 8
FAILURE_WINDOW_S = 600.0
LOGIN_PATH = "/giris"
LOGOUT_PATH = "/cikis"
MIN_TOKEN_LEN = 16  # = kelepir.config.settings.PanelSecrets.MIN_LENGTH
MAX_TOKEN_LEN = 128


def configured_token(secrets_obj: object) -> str | None:
    """``panel.token`` from data/secrets.yaml when it has at least 16 characters, else None.

    A missing/empty ``panel.token`` falls back to the top-level ``panel_password`` (release 1.1
    server mode, same rules). Read duck-typed (``secrets.panel.token``, SecretStr or str), so test doubles work too.
    """
    for raw in (getattr(getattr(secrets_obj, "panel", None), "token", None),
                # release 1.1: top-level ``panel_password`` (server mode) is the same password
                getattr(secrets_obj, "panel_password", None)):
        if raw is None:
            continue
        getter = getattr(raw, "get_secret_value", None)
        value = (getter() if callable(getter) else str(raw)).strip()
        if value:
            return value if len(value) >= MIN_TOKEN_LEN else None
    return None


def token_problem(token: str) -> str | None:
    """Turkish reason why ``token`` cannot be the panel password (None = usable)."""
    if len(token) < MIN_TOKEN_LEN:
        return f"Panel parolası en az {MIN_TOKEN_LEN} karakter olmalı."
    if len(token) > MAX_TOKEN_LEN:
        return f"Panel parolası en fazla {MAX_TOKEN_LEN} karakter olabilir."
    if any(ch.isspace() for ch in token) or not token.isprintable():
        return "Panel parolasında boşluk veya görünmeyen karakter olamaz."
    return None


def _signature(token: str, expires: int) -> str:
    return hmac.new(token.encode("utf-8"), SESSION_CONTEXT + str(int(expires)).encode("ascii"),
                    hashlib.sha256).hexdigest()


def make_session(token: str, *, now_ts: float | None = None, days: int = DEFAULT_SESSION_DAYS) -> tuple[str, int]:
    """(cookie value, max-age seconds) for a new session."""
    max_age = max(1, int(days)) * 86400
    expires = int(math.floor((time.time() if now_ts is None else now_ts) + max_age))
    return f"{expires}.{_signature(token, expires)}", max_age


def session_valid(value: str | None, token: str, *, now_ts: float | None = None) -> bool:
    """True for an unexpired cookie value signed with ``token``."""
    if not value or not token:
        return False
    expires_text, dot, signature = value.strip().partition(".")
    if not dot or not expires_text.isdigit() or len(signature) != 64:
        return False
    expires = int(expires_text)
    if expires <= (time.time() if now_ts is None else now_ts):
        return False
    return hmac.compare_digest(signature.encode("ascii", "replace"), _signature(token, expires).encode("ascii"))


def read_cookie(headers: Mapping[str, str], name: str = COOKIE_NAME) -> str | None:
    """Value of cookie ``name`` from a ``Cookie`` header (tolerant parser; first match wins)."""
    raw = headers.get("cookie") or ""
    for part in raw.split(";"):
        key, eq, value = part.strip().partition("=")
        if eq and key.strip() == name:
            return value.strip().strip('"') or None
    return None


def cookie_header(value: str, *, max_age: int, secure: bool) -> str:
    """``Set-Cookie`` value for a new session."""
    flags = f"{COOKIE_NAME}={value}; Max-Age={int(max_age)}; Path=/; HttpOnly; SameSite=Strict"
    return flags + ("; Secure" if secure else "")


def clear_cookie_header(*, secure: bool) -> str:
    """``Set-Cookie`` value that ends the session (logout)."""
    flags = f"{COOKIE_NAME}=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"
    return flags + ("; Secure" if secure else "")


def token_matches(given: str | None, token: str) -> bool:
    """Constant-time comparison of a typed token with the configured one."""
    if not given or not token:
        return False
    return secrets.compare_digest(given.strip().encode("utf-8"), token.encode("utf-8"))


def safe_next(value: str | None, default: str = "/") -> str:
    """Only local panel paths are accepted as the page to return to after login (no open redirect)."""
    text = (value or "").strip()
    if (not text.startswith("/") or text.startswith("//") or "\\" in text or "\r" in text or "\n" in text
            or text.startswith((LOGIN_PATH, LOGOUT_PATH))):
        return default
    return text


class LoginLimiter:
    """At most ``max_failures`` wrong tokens per client within ``window_s`` seconds."""

    def __init__(self, *, max_failures: int = MAX_FAILURES, window_s: float = FAILURE_WINDOW_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self.clock = clock
        self._failures: dict[str, list[float]] = {}

    def _recent(self, key: str) -> list[float]:
        cutoff = self.clock() - self.window_s
        recent = [t for t in self._failures.get(key, []) if t > cutoff]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return recent

    def blocked(self, key: str) -> bool:
        return len(self._recent(key)) >= self.max_failures

    def failed(self, key: str) -> None:
        self._failures.setdefault(key, []).append(self.clock())
        if len(self._failures) > 1000:  # many addresses: forget the oldest
            self._failures.pop(next(iter(self._failures)))

    def succeeded(self, key: str) -> None:
        self._failures.pop(key, None)
