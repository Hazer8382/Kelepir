"""Regression tests for the 2026-11-29 review findings owned by config.loader.

- safety MINOR 8: a broken secrets.yaml must never echo the failing line (half a bot token).
- robustness: a secrets/config file saved as UTF-16 or ANSI gives a clear ConfigError.
- deploy: KELEPIR_SECRETS_FILE moves the secrets file (e.g. /run/secrets on the server).
"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path

import pytest

from kelepir.config import loader
from kelepir.config.settings import ResolvedPaths, Secrets, Settings
from kelepir.core.errors import ConfigError

TOKEN = "123456789:AAFakeTokenForProbeOnly_xyz"


@pytest.fixture(autouse=True)
def _no_external_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's own KELEPIR_SECRETS_FILE must not leak into these tests (autouse fixtures
    run before ``paths``)."""
    monkeypatch.delenv("KELEPIR_SECRETS_FILE", raising=False)


def _write(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.write_bytes(text.encode(encoding))
    return path


def _secret_error(path: Path) -> ConfigError:
    with pytest.raises(ConfigError) as excinfo:
        loader.load_secrets(path)
    return excinfo.value


def _full_text(exc: BaseException) -> str:
    """Everything a log handler or a crash report would print (message + chained exceptions)."""
    return "".join(traceback.format_exception(exc))


# =========================================================================== MINOR 8


@pytest.mark.parametrize(
    ("content", "secret", "line"),
    [
        # the reviewer's probe: a token pasted with a stray quote
        (f'telegram:\n  token: "{TOKEN}\n  chat_id: 42\n', "AAFakeTokenForProbeOn", 2),
        # a tab used for indentation
        (f"telegram:\n\ttoken: {TOKEN}\n", "AAFakeTokenForProbeOn", 2),
        # a password starting with '*' is an alias in YAML: the composer error quotes its name
        ("imap:\n  user: a@b.c\n  app_password: *Sifre123gizli\n", "Sifre123gizli", 3),
        # a value starting with '!' is a tag: the constructor error quotes it
        ("telegram:\n  token: !Gizli987tag x\n", "Gizli987tag", 2),
        # a missing space after ':' inside a flow mapping
        (f"telegram: {{token: {TOKEN}, chat_id 42\n", "AAFakeTokenForProbeOn", 1),
    ],
)
def test_broken_secrets_yaml_never_echoes_the_line(
    tmp_path: Path, content: str, secret: str, line: int
) -> None:
    exc = _secret_error(_write(tmp_path / "secrets.yaml", content))
    message = str(exc)
    assert secret not in message
    assert secret not in _full_text(exc)
    assert exc.__cause__ is None and exc.__context__ is None  # the PyYAML error holds the whole file
    assert "YAML okunamadı" in message and "satır" in message and "sütun" in message
    assert f"satır {line}" in message


def test_secrets_yaml_error_reports_line_and_column(tmp_path: Path) -> None:
    exc = _secret_error(_write(tmp_path / "secrets.yaml", f'telegram:\n  token: "{TOKEN}\n  chat_id: 42\n'))
    # unclosed quote: noticed at the end of the file, the quote itself is at line 2, column 10
    assert "satır 4, sütun 1" in str(exc) and "ilgili yer: satır 2, sütun 10" in str(exc)


def test_secrets_impossible_date_value_is_a_config_error(tmp_path: Path) -> None:
    exc = _secret_error(_write(tmp_path / "secrets.yaml", "telegram:\n  token: 2026-02-30\n"))
    assert "YAML okunamadı" in str(exc) and "2026-02-30" not in str(exc)
    assert exc.__cause__ is None and exc.__context__ is None


def test_secrets_reader_error_position_without_content(tmp_path: Path) -> None:
    exc = _secret_error(_write(tmp_path / "secrets.yaml", "telegram:\n  token: abc\x00def\n"))
    assert "satır 2, sütun 13" in str(exc) and "abc" not in str(exc)


def test_secrets_unknown_key_is_not_echoed(tmp_path: Path) -> None:
    path = _write(tmp_path / "secrets.yaml", "telegram:\n  AAFakeKeyPasted987: x\nimap:\n  usr: a\nfoo: 1\n")
    exc = _secret_error(path)
    message = str(exc)
    assert "AAFakeKeyPasted987" not in message and "usr" not in message.replace("user", "")
    assert "foo" not in message
    unknown = "bilinmeyen anahtar (geçerli anahtarlar:"
    assert f"telegram: {unknown} token, chat_id, test_token, test_chat_id)" in message
    assert f"imap: {unknown} user, app_password)" in message
    # every top-level key of the model (release 1.1 added gozcu_token / panel_password, more may follow)
    assert f"<kök>: {unknown} {', '.join(Secrets.model_fields)})" in message
    assert ", ".join(Secrets.model_fields).startswith("telegram, imap, healthchecks, extension, panel")
    assert exc.__cause__ is None and exc.__context__ is None


def test_secrets_invalid_value_is_not_echoed(tmp_path: Path) -> None:
    exc = _secret_error(_write(tmp_path / "secrets.yaml", "telegram:\n  chat_id: 'TOPSECRETVALUE'\n"))
    assert "TOPSECRETVALUE" not in _full_text(exc)
    assert "telegram.chat_id" in str(exc)


def test_other_config_files_keep_the_detailed_parse_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="YAML parse error") as excinfo:
        loader.load_yaml(_write(tmp_path / "settings.yaml", "price: [1, 2\n"))
    assert excinfo.value.__cause__ is not None  # non-secret files keep PyYAML's snippet for debugging


def test_valid_secrets_still_load(tmp_path: Path) -> None:
    path = _write(tmp_path / "secrets.yaml", f"telegram:\n  token: '{TOKEN}'\n  chat_id: 42\n")
    secrets = loader.load_secrets(path)
    assert secrets.telegram_configured and secrets.telegram.token is not None
    assert secrets.telegram.token.get_secret_value() == TOKEN


# =========================================================================== encodings


def test_utf16_and_bom_files_load(tmp_path: Path) -> None:
    text = "# Türkçe açıklama: gizli bilgiler\ntelegram:\n  token: 'abc'\n  chat_id: 42\n"
    for name, encoding in (("le.yaml", "utf-16"), ("be.yaml", "utf-16-be"), ("bom.yaml", "utf-8-sig")):
        raw = text.encode(encoding)
        if encoding == "utf-16-be":
            raw = b"\xfe\xff" + raw
        path = tmp_path / name
        path.write_bytes(raw)
        assert loader.load_yaml(path) == {"telegram": {"token": "abc", "chat_id": 42}}
        assert loader.load_secrets(path).telegram.chat_id == 42


def test_ansi_file_gives_a_clear_config_error(tmp_path: Path) -> None:
    path = _write(tmp_path / "secrets.yaml", "# gizli bilgiler ÖRNEĞİ\ntelegram:\n  token: 'abc'\n", "cp1254")
    with pytest.raises(ConfigError, match="UTF-8 değil"):
        loader.load_secrets(path)
    with pytest.raises(ConfigError, match="UTF-8 değil"):
        loader.load_yaml(path)


# =========================================================================== KELEPIR_SECRETS_FILE


def test_secrets_file_env_moves_the_secrets(tmp_path: Path) -> None:
    data = tmp_path / "data"
    external = tmp_path / "run" / "secrets" / "kelepir.yaml"
    env = {"KELEPIR_DATA_DIR": str(data), "USERPROFILE": str(tmp_path),
           "KELEPIR_SECRETS_FILE": str(external)}
    paths = loader.resolve_paths(Settings(), env=env, root=tmp_path)
    assert paths.secrets_path == external
    assert loader.secrets_file_is_external(paths)
    assert paths.db_path == data / "kelepir.db"  # nothing else moves

    default = loader.resolve_paths(Settings(), env={**env, "KELEPIR_SECRETS_FILE": ""}, root=tmp_path)
    assert default.secrets_path == data / "secrets.yaml" and not loader.secrets_file_is_external(default)

    relative_env = {**env, "KELEPIR_SECRETS_FILE": "gizli/s.yaml"}
    relative = loader.resolve_paths(Settings(), env=relative_env, root=tmp_path)
    assert relative.secrets_path == tmp_path / "gizli" / "s.yaml"


def test_external_secrets_file_is_never_created(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    external = tmp_path / "ro" / "secrets.yaml"
    env = {"KELEPIR_DATA_DIR": str(tmp_path / "data"), "USERPROFILE": str(tmp_path),
           "KELEPIR_SECRETS_FILE": str(external)}
    paths = loader.resolve_paths(Settings(), env=env, root=tmp_path)
    with caplog.at_level(logging.WARNING, logger="kelepir.config.loader"):
        assert loader.ensure_secrets_file(paths) == external
    assert not external.exists() and not external.parent.exists()
    assert "KELEPIR_SECRETS_FILE" in caplog.text
    assert loader.load_secrets(external) == Secrets()  # missing -> features off

    external.parent.mkdir(parents=True)
    _write(external, f"telegram:\n  token: '{TOKEN}'\n  chat_id: 7\n")
    before = external.read_bytes()
    assert loader.ensure_secrets_file(paths) == external
    assert external.read_bytes() == before  # an existing external file is left untouched


def test_load_all_reads_the_external_secrets_file(tmp_path: Path) -> None:
    external = tmp_path / "secret.yaml"
    _write(external, f"telegram:\n  token: '{TOKEN}'\n  chat_id: 7\n")
    env = {"KELEPIR_DATA_DIR": str(tmp_path / "data"), "USERPROFILE": str(tmp_path), "HOME": str(tmp_path),
           "KELEPIR_SECRETS_FILE": str(external)}
    bundle = loader.load_all(env=env)
    assert bundle.paths.secrets_path == external
    assert bundle.secrets.telegram_configured and bundle.secrets.telegram.chat_id == 7
    assert not (tmp_path / "data").exists()  # load_all creates nothing


def test_default_secrets_file_is_still_created_from_the_example(
    paths: ResolvedPaths, tmp_env: dict[str, str]
) -> None:
    assert not loader.secrets_file_is_external(paths)
    created = loader.ensure_secrets_file(paths)
    assert created == paths.secrets_path == Path(tmp_env["KELEPIR_DATA_DIR"]) / "secrets.yaml"
    assert created.is_file()
