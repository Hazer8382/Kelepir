"""`python -m kelepir kurulum` (release 1.1, workstream D): the terminal wizard asks the same questions,
re-asks a wrong answer, stores secrets hidden and writes a loadable profile.yaml."""

from __future__ import annotations

from collections import namedtuple
from pathlib import Path
from typing import Any

from helpers_ui import NoHttp

from kelepir.config import profile as P
from kelepir.config.loader import load_all, load_secrets
from kelepir.core.context import AppContext
from kelepir.db.connection import Database
from kelepir.ui import api_gozcu
from kelepir.ui import wizard as wz
from kelepir.ui.wizard_cli import run_cli_wizard

CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"
Usage = namedtuple("Usage", "total used free")
KEY = "AIza-gemini-test-key-0123456789"


class Script:
    """Feeds answers in order; records every prompt and printed line."""

    def __init__(self, answers: list[str], secrets: list[str]) -> None:
        self.answers = list(answers)
        self.secrets = list(secrets)
        self.prompts: list[str] = []
        self.lines: list[str] = []

    def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        assert self.answers, f"unexpected question: {prompt}"
        return self.answers.pop(0)

    def secret(self, prompt: str) -> str:
        self.prompts.append(prompt)
        assert self.secrets, f"unexpected secret question: {prompt}"
        return self.secrets.pop(0)

    def out(self, line: str) -> None:
        self.lines.append(line)


async def test_terminal_wizard_end_to_end(tmp_env: dict[str, str], db: Database, tmp_path: Path) -> None:
    ctx = AppContext(config=load_all(CONFIG_DIR), db=db, http=NoHttp(), pipeline=None)
    data_dir = Path(tmp_env["KELEPIR_DATA_DIR"])
    checked: list[tuple[str, Any]] = []

    async def checker(provider: str, key: Any, model: Any = None, **kwargs: Any) -> tuple[bool, str]:
        checked.append((provider, key))
        return True, "anahtar çalışıyor"

    async def telegram(ctx_: AppContext) -> tuple[bool, str]:
        return True, "gönderildi"

    services = wz.WizardServices(key_checker=checker, telegram_tester=telegram,
                                 disk_usage=lambda p: Usage(0, 0, 10 * 1024**3), lan_addresses=lambda: [])
    answers = [
        "1", "h",                       # 1 mode: local, no password
        "4", "2", "", "", "e",          # 2 AI: gemini, 2nd model, limits default, test it
        "",                             # 3 storage: Enter = the current data folder
        "e", "h",                       # 4 platforms: sahibinden only
        "900000", "800000", "", "", "", "", "",   # 5 filters: invalid (min > max) ...
        "800000", "1200000", "", "2015", "", "160000", "h",   # ... re-asked: valid, manual allowed
        "", "",                         # 6 makes: all; favourites: none
        "1",                            # 7 risky: show the first one
        "e", "h",                       # 8 paint: hide hood/roof, heavy paint only a warning
        "",                             # 9 Gözcü: Enter
        "08:00", "22:00", "",           # 10 schedule: defaults
        "h",                            # 11 Telegram: off
        "e",                            # save
    ]
    script = Script(answers, secrets=[KEY])
    code = await run_cli_wizard(ctx, ask=script.ask, secret=script.secret, out=script.out, services=services)
    assert code == 0, "\n".join(script.lines)
    profile = P.load_profile(data_dir / "profile.yaml")
    assert profile is not None
    assert profile.mode == "local" and profile.ai.provider == "gemini"
    assert profile.ai.model == wz.model_choices("gemini")[1][0]
    assert profile.platforms == ["sahibinden"]
    assert (profile.filters.price_min, profile.filters.price_max, profile.filters.year_min) == (800_000, 1_200_000, 2015)
    assert profile.filters.km_max == 160_000 and profile.filters.automatic_only is False
    assert profile.filters.show_risky == [wz.catalog_view(ctx).risky[0].id]
    assert profile.filters.paint.hide_hood_roof is True and profile.filters.paint.hide_heavy_paint is False
    assert profile.notify.telegram is False
    assert checked == [("gemini", KEY)]
    assert any("küçük olmalı" in line for line in script.lines)  # the wrong filter answer was explained
    output = "\n".join(script.lines)
    assert KEY not in output  # typed hidden, never printed
    secrets = load_secrets(ctx.config.paths.secrets_path)
    assert secrets.ai_keys.gemini.get_secret_value() == KEY
    token = api_gozcu.gozcu_token(secrets)
    assert token and token in output and "chrome://extensions" in output  # the pairing code is shown to type in
    assert not (data_dir / wz.DRAFT_FILE).exists()


async def test_terminal_wizard_server_mode_requires_password(tmp_env: dict[str, str], db: Database) -> None:
    ctx = AppContext(config=load_all(CONFIG_DIR), db=db, http=NoHttp(), pipeline=None)
    script = Script(["2", "2", "1"], secrets=["kisa", "kisa", "uzun-sunucu-parolasi-1", "uzun-sunucu-parolasi-1"])
    wizard_profile = wz.load_draft(ctx).profile
    from kelepir.ui.wizard_cli import CliWizard

    cli_wizard = CliWizard(ctx, ask=script.ask, secret=script.secret, out=script.out)
    result = cli_wizard.step_mode(wizard_profile)
    assert result.mode == "server"
    assert any("16" in line for line in script.lines)
    assert load_secrets(ctx.config.paths.secrets_path).panel_password.get_secret_value() == "uzun-sunucu-parolasi-1"
