"""Load and validate configuration (settings, secrets, content YAML files, runtime overrides).

Nothing happens at import time. Reading files and the environment happens only when a function
is called; directories/files are created only by the explicit ``ensure_*`` helpers.

Typical startup (integration)::

    overrides = await repo.get_settings_overrides(db)       # DB settings_override table
    bundle = load_all(overrides=overrides)                   # validated, last-known-good
    ensure_dirs(bundle.paths); ensure_secrets_file(bundle.paths)

Environment variables:

- ``KELEPIR_DATA_DIR``: data folder (wins over ``paths.data_dir``).
- ``KELEPIR_CONFIG_DIR``: config folder (default ``<repo>/config``).
- ``KELEPIR_SECRETS_FILE``: secrets file (default ``<data>/secrets.yaml``), e.g.
  ``/run/secrets/kelepir_secrets.yaml`` on the server (Docker/systemd secret, may be read-only).
  The app never creates or rewrites that file: when it is missing, the secrets are empty (all
  secret-based features off) and a warning is logged; the panel's Telegram form cannot save into
  a read-only mount. Use an absolute path (a relative one is resolved against the repo root).
- ``KELEPIR_MODE``: ``server`` makes a start without ``profile.yaml`` listen on 0.0.0.0 with remote
  access on (installers' server mode; the panel password is then required).

Secrets are never echoed: a broken secrets file is reported with line/column only (PyYAML would
copy the failing line, e.g. half a bot token, into its message) and validation errors never
contain input values or unknown key names.
"""

from __future__ import annotations

import codecs
import copy
import logging
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from kelepir.config.schemas import (
    CitiesFile,
    KaskoRatioPriorFile,
    KeywordsFile,
    ModelsFile,
    PanelMaterialFile,
    RulesFile,
)
from kelepir.config.settings import ResolvedPaths, Secrets, Settings
from kelepir.core.errors import ConfigError

if TYPE_CHECKING:
    from kelepir.config.profile import Profile

log = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)

ENV_DATA_DIR = "KELEPIR_DATA_DIR"
ENV_CONFIG_DIR = "KELEPIR_CONFIG_DIR"
ENV_SECRETS_FILE = "KELEPIR_SECRETS_FILE"
ENV_MODE = "KELEPIR_MODE"  # 'server': bind 0.0.0.0 + remote access when no profile exists yet (installers)

SETTINGS_FILE = "settings.yaml"
SECRETS_EXAMPLE_FILE = "secrets.example.yaml"
SECRETS_FILE = "secrets.yaml"
MODELS_FILE = "models.yaml"
RULES_FILE = "rules.yaml"
KEYWORDS_FILE = "keywords.yaml"
CITIES_FILE = "cities.yaml"
KASKO_PRIOR_FILE = "kasko_ratio_prior.yaml"
PANEL_MATERIAL_FILE = "panel_material.yaml"

DB_FILENAME = "kelepir.db"

_VAR_PATTERN = re.compile(r"%([^%]+)%|\$\{([^}]+)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


# --------------------------------------------------------------------------- locations


def repo_root() -> Path:
    """Repository root (``src/kelepir/config/loader.py`` -> three levels up)."""
    return Path(__file__).resolve().parents[3]


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    """``$KELEPIR_CONFIG_DIR`` or ``<repo>/config``."""
    env = os.environ if env is None else env
    override = env.get(ENV_CONFIG_DIR)
    if override:
        return Path(override).expanduser().resolve()
    return repo_root() / "config"


def _env_lookup(env: Mapping[str, str], name: str) -> str | None:
    if name in env:
        return env[name]
    upper = name.upper()
    for key, value in env.items():
        if key.upper() == upper:
            return value
    # Cross-platform home: %USERPROFILE% on Linux -> $HOME and vice versa.
    if upper == "USERPROFILE":
        return env.get("HOME") or str(Path.home())
    if upper == "HOME":
        return env.get("USERPROFILE") or str(Path.home())
    return None


def expand_path(value: str, *, base: Path, env: Mapping[str, str] | None = None) -> Path:
    """Expand ``%VAR%``, ``${VAR}``, ``$VAR`` and ``~``; relative results are joined to ``base``."""
    env = os.environ if env is None else env

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2) or match.group(3)
        resolved = _env_lookup(env, name)
        if resolved is None:
            raise ConfigError(f"environment variable {name} needed by path {value!r} is not set")
        return resolved

    path = Path(_VAR_PATTERN.sub(_replace, value)).expanduser()
    if not path.is_absolute():
        path = base / path
    return path


# --------------------------------------------------------------------------- generic loading


def _decode_config_bytes(raw: bytes) -> str | None:
    """UTF-8 (BOM allowed; PyYAML skips it), or UTF-16 with a BOM (PowerShell 5.1 ``Out-File``
    default). ``None`` when the bytes are neither (e.g. an ANSI/cp1254 save)."""
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _yaml_error_position(exc: Exception, text: str) -> tuple[int, int] | None:
    """1-based (line, column) of a PyYAML error, without any of the file's content."""
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    if mark is not None:
        return mark.line + 1, mark.column + 1
    position = getattr(exc, "position", None)  # ReaderError: offset into the text
    if isinstance(position, int):
        line_start = text.rfind("\n", 0, position) + 1
        return text.count("\n", 0, position) + 1, position - line_start + 1
    return None


def _redacted_yaml_message(path: Path, exc: Exception, text: str) -> str:
    """Turkish parse-error text with line/column only: no snippet, no problem text (which can
    quote content, e.g. an undefined alias or tag taken from a value)."""
    position = _yaml_error_position(exc, text)
    where = f"satır {position[0]}, sütun {position[1]}" if position else "konum bilinmiyor"
    context_mark = getattr(exc, "context_mark", None)
    problem_mark = getattr(exc, "problem_mark", None)
    if context_mark is not None and problem_mark is not None and (
        (context_mark.line, context_mark.column) != (problem_mark.line, problem_mark.column)
    ):
        where += f"; ilgili yer: satır {context_mark.line + 1}, sütun {context_mark.column + 1}"
    return (
        f"{path}: YAML okunamadı ({where}). Güvenlik için satırın içeriği gösterilmiyor; tırnakları, "
        "':' sonrasındaki boşluğu ve girintiyi (sekme değil boşluk) kontrol edin."
    )


def load_yaml(path: Path, *, redact: bool = False) -> dict[str, Any]:
    """Read a YAML mapping (an empty file gives ``{}``). Raises :class:`ConfigError`.

    ``redact=True`` (secrets): a parse error names only the line and column, never the line
    text, and the PyYAML exception is not chained (its marks hold the whole file).
    """
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    text = _decode_config_bytes(raw)
    if text is None:
        raise ConfigError(f"{path}: dosya UTF-8 değil; düzenleyicide UTF-8 olarak kaydedin.")
    redacted: str | None = None
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: e.g. an impossible date 2026-02-30
        if not redact:
            raise ConfigError(f"{path}: YAML parse error: {exc}") from exc
        redacted = _redacted_yaml_message(path, exc, text)
    if redacted is not None:
        # Raised outside the except block so neither __cause__ nor __context__ keeps the
        # PyYAML error (its message and marks contain the file's content).
        raise ConfigError(redacted)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping, got {type(data).__name__}")
    return data


def format_validation_error(exc: ValidationError) -> str:
    """One line per error (location + message). Input values are omitted (may be secrets)."""
    lines = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ())) or "<root>"
        lines.append(f"  - {loc}: {err.get('msg', 'invalid')}")
    return "\n".join(lines)


def validate_model(model_cls: type[M], data: Mapping[str, Any], *, source: str) -> M:
    """Validate ``data`` against ``model_cls``; errors become :class:`ConfigError`."""
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        # ``from None``: the pydantic error text contains input values (possibly secrets).
        raise ConfigError(f"{source}: invalid configuration\n{format_validation_error(exc)}") from None


def _load_file(model_cls: type[M], filename: str, path: Path | None, cfg_dir: Path | None) -> M:
    target = Path(path) if path is not None else (cfg_dir or config_dir()) / filename
    return validate_model(model_cls, load_yaml(target), source=str(target))


# --------------------------------------------------------------------------- settings


def load_settings(
    path: Path | None = None,
    *,
    overrides: Mapping[str, Any] | None = None,
    cfg_dir: Path | None = None,
) -> Settings:
    """Load ``settings.yaml`` and apply runtime overrides (invalid overrides are logged, skipped)."""
    settings = _load_file(Settings, SETTINGS_FILE, path, cfg_dir)
    if overrides:
        settings, errors = apply_overrides(settings, overrides)
        for error in errors:
            log.warning("settings override ignored: %s", error)
    return settings


def _set_dotted(data: dict[str, Any], key: str, value: Any) -> None:
    parts = key.split(".")
    if not key or any(p == "" for p in parts):
        raise KeyError(key)
    node: Any = data
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            raise KeyError(key)
        node = node[part]
    if not isinstance(node, dict):
        raise KeyError(key)
    node[parts[-1]] = value


def apply_overrides(settings: Settings, overrides: Mapping[str, Any]) -> tuple[Settings, list[str]]:
    """Apply dotted-key overrides (e.g. ``notifications.loud_budget_preset``) one by one.

    Each override is validated against the whole Settings model; an invalid or unknown one is
    skipped and reported (last-known-good, spec 9). Returns ``(settings, errors)``.
    """
    current = settings.model_dump(mode="json")
    result = settings
    errors: list[str] = []
    for key in sorted(overrides):
        candidate = copy.deepcopy(current)
        try:
            _set_dotted(candidate, key, overrides[key])
        except KeyError:
            errors.append(f"{key}: bilinmeyen ayar anahtarı")
            continue
        try:
            validated = Settings.model_validate(candidate)
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {"msg": "geçersiz değer"}
            errors.append(f"{key}: geçersiz değer ({first.get('msg', 'geçersiz')})")
            continue
        current = candidate
        result = validated
    return result, errors


def resolve_paths(
    settings: Settings,
    *,
    env: Mapping[str, str] | None = None,
    root: Path | None = None,
    cfg_dir: Path | None = None,
) -> ResolvedPaths:
    """Absolute paths: data dir (``$KELEPIR_DATA_DIR`` wins), DB, sub-folders, watched folders.

    The secrets file is ``<data>/secrets.yaml`` unless ``$KELEPIR_SECRETS_FILE`` names another
    file (e.g. a server secret under ``/run/secrets``).
    """
    env = os.environ if env is None else env
    base = root or repo_root()
    data_dir = expand_path(env.get(ENV_DATA_DIR) or settings.paths.data_dir, base=base, env=env)
    secrets_override = env.get(ENV_SECRETS_FILE)
    secrets_path = (
        expand_path(secrets_override, base=base, env=env) if secrets_override else data_dir / SECRETS_FILE
    )
    return ResolvedPaths(
        repo_root=base,
        config_dir=cfg_dir or config_dir(env),
        data_dir=data_dir,
        db_path=data_dir / DB_FILENAME,
        analiz_dir=data_dir / "analiz",
        raw_dir=data_dir / "raw",
        backups_dir=data_dir / "backups",
        logs_dir=data_dir / "logs",
        secrets_path=secrets_path,
        watch_dir=expand_path(settings.paths.watch_dir, base=base, env=env),
        processed_dir=expand_path(settings.paths.processed_dir, base=base, env=env),
    )


def ensure_dirs(paths: ResolvedPaths) -> list[Path]:
    """Create the data and watched folders if missing (first run). Returns created paths."""
    created = []
    for directory in paths.data_dirs():
        if not directory.exists():
            directory.mkdir(parents=True, exist_ok=True)
            created.append(directory)
    return created


# --------------------------------------------------------------------------- secrets


def secrets_file_is_external(paths: ResolvedPaths) -> bool:
    """True when ``$KELEPIR_SECRETS_FILE`` moved the secrets out of ``<data>/secrets.yaml``."""
    return paths.secrets_path != paths.data_dir / SECRETS_FILE


def ensure_secrets_file(paths: ResolvedPaths) -> Path:
    """Create ``data/secrets.yaml`` from ``config/secrets.example.yaml`` if it does not exist.

    An external secrets file (``$KELEPIR_SECRETS_FILE``) is managed outside the app and may sit
    on a read-only mount: it is never created; a missing one only logs a warning.
    """
    target = paths.secrets_path
    if target.exists():
        return target
    if secrets_file_is_external(paths):
        log.warning("%s points to a missing file (%s); secrets are empty", ENV_SECRETS_FILE, target)
        return target
    example = paths.config_dir / SECRETS_EXAMPLE_FILE
    if not example.exists():
        raise ConfigError(f"secrets example not found: {example}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(example, target)
    return target


def _nested_model(model: type[BaseModel], path: Sequence[str]) -> type[BaseModel] | None:
    current = model
    for part in path:
        info = current.model_fields.get(part)
        annotation = info.annotation if info is not None else None
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            return None
        current = annotation
    return current


def format_secrets_validation_error(exc: ValidationError) -> str:
    """Like :func:`format_validation_error`, but an unknown key is not echoed either (a value
    pasted on the wrong line can end up as a key); the valid keys of its section are listed."""
    lines = []
    for err in exc.errors():
        loc = [str(p) for p in err.get("loc", ())]
        if err.get("type") == "extra_forbidden" and loc:
            parent = loc[:-1]
            section = _nested_model(Secrets, parent)
            allowed = ", ".join(section.model_fields) if section is not None else "?"
            where = ".".join(parent) or "<kök>"
            lines.append(f"  - {where}: bilinmeyen anahtar (geçerli anahtarlar: {allowed})")
        else:
            lines.append(f"  - {'.'.join(loc) or '<kök>'}: {err.get('msg', 'geçersiz')}")
    return "\n".join(lines)


def load_secrets(path: Path) -> Secrets:
    """Load the secrets file; a missing file gives empty secrets (all features off).

    Errors never contain secret material: YAML errors give line/column only, validation errors
    give locations and messages without input values or unknown key names.
    """
    if not Path(path).exists():
        return Secrets()
    data = load_yaml(path, redact=True)
    try:
        return Secrets.model_validate(data)
    except ValidationError as exc:
        message = format_secrets_validation_error(exc)
    raise ConfigError(f"{path}: gizli bilgi dosyası geçersiz\n{message}")


# --------------------------------------------------------------------------- content files


def load_models(path: Path | None = None, *, cfg_dir: Path | None = None) -> ModelsFile:
    return _load_file(ModelsFile, MODELS_FILE, path, cfg_dir)


def load_rules(path: Path | None = None, *, cfg_dir: Path | None = None) -> RulesFile:
    return _load_file(RulesFile, RULES_FILE, path, cfg_dir)


def load_keywords(path: Path | None = None, *, cfg_dir: Path | None = None) -> KeywordsFile:
    return _load_file(KeywordsFile, KEYWORDS_FILE, path, cfg_dir)


def load_cities(path: Path | None = None, *, cfg_dir: Path | None = None) -> CitiesFile:
    return _load_file(CitiesFile, CITIES_FILE, path, cfg_dir)


def load_kasko_prior(path: Path | None = None, *, cfg_dir: Path | None = None) -> KaskoRatioPriorFile:
    return _load_file(KaskoRatioPriorFile, KASKO_PRIOR_FILE, path, cfg_dir)


def load_panel_material(path: Path | None = None, *, cfg_dir: Path | None = None) -> PanelMaterialFile:
    return _load_file(PanelMaterialFile, PANEL_MATERIAL_FILE, path, cfg_dir)


@dataclass(frozen=True)
class ConfigBundle:
    """All validated configuration of one app instance."""

    settings: Settings
    paths: ResolvedPaths
    secrets: Secrets
    models: ModelsFile
    rules: RulesFile
    keywords: KeywordsFile
    cities: CitiesFile
    kasko_prior: KaskoRatioPriorFile
    panel_material: PanelMaterialFile
    warnings: tuple[str, ...] = field(default=())
    # Release 1.1 user profile (<data_dir>/profile.yaml, kelepir.config.profile); None = no profile
    # file = today's behaviour. Already applied to settings/models/rules/keywords/cities above.
    profile: Profile | None = None


def _auto_profile(paths: ResolvedPaths, warnings: list[str]) -> Profile | None:
    """``<data_dir>/profile.yaml`` if present; an invalid file is ignored with a warning (the app
    then runs on settings.yaml, i.e. today's behaviour)."""
    from kelepir.config.profile import load_profile, profile_path

    try:
        return load_profile(profile_path(paths))
    except ConfigError as exc:
        warnings.append(f"profil dosyası yok sayıldı: {exc}")
        return None


def load_all(
    cfg_dir: Path | None = None,
    *,
    overrides: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    root: Path | None = None,
    profile: Profile | None | Literal["auto"] = "auto",
) -> ConfigBundle:
    """Load every config file. Override errors are returned in ``warnings`` (not raised).

    Settings precedence: settings.yaml < profile < ``overrides`` (DB settings_override).
    ``profile="auto"`` reads ``<data_dir>/profile.yaml`` (missing = no profile = today's
    behaviour); pass a :class:`~kelepir.config.profile.Profile` or ``None`` to choose explicitly."""
    from kelepir.config.profile import apply_profile_content, apply_profile_settings, profile_path

    cfg = cfg_dir or config_dir(env)
    settings = _load_file(Settings, SETTINGS_FILE, None, cfg)
    warnings: list[str] = []
    active = _auto_profile(resolve_paths(settings, env=env, root=root, cfg_dir=cfg), warnings) \
        if isinstance(profile, str) else profile
    if active is not None:
        settings, profile_errors = apply_profile_settings(settings, active)
        warnings.extend(profile_errors)
    elif str((os.environ if env is None else env).get(ENV_MODE, "")).strip().lower() == "server":
        # Release 1.1 first start of a server install (docker/systemd, no profile yet): listen on every
        # interface with remote access on, so the wizard can be opened from the LAN (the panel
        # password in secrets.yaml is required; check_bind_host refuses to start without it).
        settings, mode_errors = apply_overrides(settings, {"ui.host": "0.0.0.0", "ui.allow_remote": True})
        warnings.extend(mode_errors)
    if overrides:
        settings, override_errors = apply_overrides(settings, overrides)
        warnings.extend(override_errors)
    paths = resolve_paths(settings, env=env, root=root, cfg_dir=cfg)
    models, rules = load_models(cfg_dir=cfg), load_rules(cfg_dir=cfg)
    keywords, cities = load_keywords(cfg_dir=cfg), load_cities(cfg_dir=cfg)
    if active is not None:
        content = apply_profile_content(active, models=models, rules=rules, keywords=keywords, cities=cities)
        models, rules, keywords, cities = content.models, content.rules, content.keywords, content.cities
        warnings.extend(content.warnings)
        log.info("profil uygulandı: %s", profile_path(paths))
    return ConfigBundle(
        settings=settings,
        paths=paths,
        secrets=load_secrets(paths.secrets_path),
        models=models,
        rules=rules,
        keywords=keywords,
        cities=cities,
        kasko_prior=load_kasko_prior(cfg_dir=cfg),
        panel_material=load_panel_material(cfg_dir=cfg),
        warnings=tuple(warnings),
        profile=active,
    )
