"""Installers and the Turkish install guide (release 1.1, workstream D, CONTRACT-1.1 section 5).

Static checks only: no installer runs, no Docker, no network, no Task Scheduler. The PowerShell
parse check calls the language parser (``ParseFile``), which executes nothing.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
WIN = REPO / "deploy" / "install" / "windows"
LINUX = REPO / "deploy" / "install" / "linux"
GUIDE = REPO / "docs" / "kurulum" / "README-kurulum.md"
PS_SCRIPTS = ["kur.ps1", "baslat.ps1", "kaldir.ps1"]
UTF8_BOM = b"\xef\xbb\xbf"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _ps_code(path: Path) -> str:
    """PowerShell source without comment lines and without quoted strings."""
    lines = [line for line in _text(path).splitlines() if not line.lstrip().startswith("#")]
    code = "\n".join(lines)
    code = re.sub(r"'[^'\n]*'", "''", code)
    return re.sub(r'"(?:[^"`\n]|`.)*"', '""', code)


def _sh_code(path: Path) -> list[str]:
    return [line for line in _text(path).splitlines() if not line.lstrip().startswith("#")]


# --- Windows ------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", PS_SCRIPTS + ["kur.cmd", "baslat.cmd"])
def test_windows_scripts_are_ascii_or_have_a_bom(name: str) -> None:
    """PowerShell 5.1 / cmd read BOM-less files with the ANSI code page: Turkish letters would break."""
    raw = (WIN / name).read_bytes()
    if raw.startswith(UTF8_BOM):
        return
    assert raw.isascii(), f"{name} has non-ASCII bytes and no UTF-8 BOM"


@pytest.mark.parametrize("name", PS_SCRIPTS)
def test_powershell_scripts_avoid_ps7_only_operators(name: str) -> None:
    code = _ps_code(WIN / name)
    assert " && " not in code and " || " not in code, name
    assert "??" not in code, name
    assert not re.search(r"\?\.\w", code), name  # null-conditional member access


def test_kur_ps1_covers_the_contract_steps() -> None:
    text = _text(WIN / "kur.ps1")
    for needle in ("Python.Python.3.12", "winget", "python.org", ".venv", "requirements.txt",
                   "pip', 'install', '--upgrade', 'pip'", "/kurulum", "WScript.Shell", "Kelepir Radar.lnk",
                   "kelepir-launcher.json", "ConvertFrom-Json", "ConvertTo-Json", "KELEPIR_DATA_DIR",
                   "'autostart'", "Read-Host", "--no-browser"):
        assert needle in text, needle
    assert "Register-ScheduledTask" in text or "schtasks" in text
    assert "'KelepirRadar'" in text
    for param in ("$AppDir", "[switch]$Yes", "[switch]$Autostart", "[switch]$NoAutostart", "[switch]$NoStart"):
        assert param in text, param
    # Re-running replaces the task instead of failing on an existing one.
    assert "-Force" in text.split("Register-ScheduledTask -TaskName", 1)[1].split("\n\n", 1)[0]


def test_kur_ps1_installs_the_app_itself() -> None:
    """requirements.txt has no '-e .': without it 'python -m kelepir' would not import."""
    assert "'-e', $AppDir" in _text(WIN / "kur.ps1")
    assert "-e ." not in _text(REPO / "requirements.txt")


def test_baslat_reads_launcher_env_and_restarts_like_the_old_launcher() -> None:
    text = _text(WIN / "baslat.ps1")
    for needle in ("kelepir-launcher.json", "ConvertFrom-Json", "data_dir", "port", "KELEPIR_DATA_DIR", "/saglik", "-m kelepir panel", "--no-browser",
                   "$code -eq 0 -or $code -eq 130", "$DelaySeconds = 30"):
        assert needle in text, needle
    assert "baslat.ps1" in _text(WIN / "baslat.cmd")


def test_kur_cmd_wraps_kur_ps1() -> None:
    text = _text(WIN / "kur.cmd")
    assert 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0kur.ps1" %*' in text


def test_kaldir_keeps_the_data() -> None:
    code = _ps_code(WIN / "kaldir.ps1")
    assert "Unregister-ScheduledTask" in code and "Remove-Item" in code
    remove_lines = [line for line in code.splitlines() if "Remove-Item" in line]
    assert all("$lnk" in line for line in remove_lines), remove_lines


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None,
                    reason="Windows PowerShell parser only on Windows")
@pytest.mark.parametrize("name", PS_SCRIPTS)
def test_powershell_scripts_parse(name: str) -> None:
    command = (
        "$errs = $null; $tok = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{WIN / name}', [ref]$tok, [ref]$errs); "
        "if ($errs.Count -gt 0) { $errs | ForEach-Object { $_.Message }; exit 1 }"
    )
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


LEGACY_FALLBACK_SCRIPTS = ("baslat.ps1", "kur.ps1")


def test_launcher_config_is_the_json_file() -> None:
    """Contract change: kelepir-launcher.json replaced launcher.env. Only the script-install launcher and
    kur.ps1 still read an older install's launcher.env, as a fallback after the JSON file."""
    for name in PS_SCRIPTS + ["kur.cmd", "baslat.cmd"]:
        text = _text(WIN / name)
        if name not in LEGACY_FALLBACK_SCRIPTS:
            assert "launcher.env" not in text, name
            continue
        code = _ps_code(WIN / name)
        assert "Read-LegacyLauncherEnv" in code, name
        # the JSON file is read first; launcher.env only when it is missing (kur.ps1) / unreadable (baslat.ps1)
        assert text.index("Read-LauncherConfig (Join-Path $AppDir 'kelepir-launcher.json')" if name == "baslat.ps1"
                          else "$launcherCfg = Read-LauncherConfig $LauncherJson") \
            < text.index("Read-LegacyLauncherEnv (Join-Path $AppDir 'launcher.env')"), name
        assert "Set-Content" not in code.split("function Read-LegacyLauncherEnv", 1)[1].split("\n}\n", 1)[0]
    assert "launcher.env" not in _text(GUIDE)
    assert "kelepir-launcher.json" in _text(GUIDE)
    kaldir = _ps_code(WIN / "kaldir.ps1")
    assert "Remove-Item" in kaldir and all("launcher" not in line.lower()
                                             for line in kaldir.splitlines() if "Remove-Item" in line)


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None,
                    reason="Windows PowerShell only on Windows")
def test_kur_ps1_merges_the_launcher_json(tmp_path: Path) -> None:
    """Runs only the two config functions of kur.ps1 (taken from its AST) on a temp file."""
    cfg = tmp_path / "kelepir-launcher.json"
    cfg.write_bytes(UTF8_BOM + json.dumps({"data_dir": "D:\\Kelepir Veri", "host": "0.0.0.0", "port": 8766}).encode())
    command = (
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{WIN / 'kur.ps1'}', [ref]$null, [ref]$null); "
        "$fns = $ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true); "
        "foreach ($f in $fns) { if ($f.Name -in 'Read-LauncherConfig', 'Save-LauncherConfig', 'Write-Warn') "
        "{ . ([scriptblock]::Create($f.Extent.Text)) } }; "
        f"$c = Read-LauncherConfig '{cfg}'; $c['autostart'] = $true; Save-LauncherConfig '{cfg}' $c"
    )
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    raw = cfg.read_bytes()
    assert not raw.startswith(UTF8_BOM)
    assert json.loads(raw) == {"data_dir": "D:\\Kelepir Veri", "host": "0.0.0.0", "port": 8766, "autostart": True}


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None,
                    reason="Windows PowerShell only on Windows")
@pytest.mark.parametrize("name", LEGACY_FALLBACK_SCRIPTS)
def test_legacy_launcher_env_is_read_as_a_fallback(name: str, tmp_path: Path) -> None:
    """Runs only Read-LegacyLauncherEnv of the script (taken from its AST) on an older install's file."""
    env_file = tmp_path / "launcher.env"
    env_file.write_bytes(UTF8_BOM + b"# eski kurulum\r\nKELEPIR_DATA_DIR=\"D:\\Kelepir Veri\"\r\n"
                         b"set KELEPIR_PORT=8766\r\nBASKA=deger\r\n")
    bad_port = tmp_path / "bad.env"
    bad_port.write_text("KELEPIR_PORT=yuksek\n", encoding="utf-8")
    command = (
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{WIN / name}', [ref]$null, [ref]$null); "
        "$fns = $ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true); "
        "foreach ($f in $fns) { if ($f.Name -in 'Read-LegacyLauncherEnv', 'Write-Warn') "
        "{ . ([scriptblock]::Create($f.Extent.Text)) } }; "
        f"$c = Read-LegacyLauncherEnv '{env_file}'; $b = Read-LegacyLauncherEnv '{bad_port}'; "
        f"$m = Read-LegacyLauncherEnv '{tmp_path / 'yok.env'}'; "
        "[pscustomobject]@{cfg = $c; bad = $b; missing = ($null -eq $m)} | ConvertTo-Json -Compress"
    )
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["cfg"] == {"data_dir": "D:\\Kelepir Veri", "port": 8766}
    assert data["bad"] == {} and data["missing"] is True  # an unusable port is dropped, not guessed


# --- Linux --------------------------------------------------------------------------------------

def test_kur_sh_is_strict_bash() -> None:
    lines = _text(LINUX / "kur.sh").splitlines()
    assert lines[0] in ("#!/usr/bin/env bash", "#!/bin/bash")
    assert "set -euo pipefail" in _sh_code(LINUX / "kur.sh")
    assert b"\r" not in (LINUX / "kur.sh").read_bytes()  # bash fails on CRLF ("$'\r': command not found")
    assert "*.sh        text eol=lf" in _text(REPO / "deploy" / "install" / ".gitattributes")


def test_kur_sh_writes_the_password_only_to_secrets_yaml() -> None:
    code = _sh_code(LINUX / "kur.sh")
    password_ref = re.compile(r"\$\{?PW(_YAML)?\b")
    redirect = re.compile(r"(?<![0-9&])>>?\s*(\S+)")
    for line in code:
        if not password_ref.search(line):
            continue
        for target in redirect.findall(line):
            assert "SECRETS_" in target, line.strip()
    env_block = "\n".join(code).split('cat > "$ENV_FILE"', 1)[1].split("\nEOF", 1)[0]
    assert "PW" not in env_block and "password" not in env_block.lower()
    text = "\n".join(code)
    for needle in ("panel_password", "read -r -s", "chmod 600", "MIN_PW_LEN=16", "up -d --build",
                   "docker compose version", "/kurulum", "KELEPIR_DATA_HOST", "KELEPIR_PORT"):
        assert needle in text, needle
    # Existing keys are kept: the file is rebuilt from every line except panel_password.
    assert "grep -v '^panel_password:'" in text


def test_compose_runs_server_mode_on_the_data_volume() -> None:
    data = yaml.safe_load(_text(LINUX / "docker-compose.yml"))
    service = data["services"]["kelepir"]
    env = service["environment"]
    assert env["KELEPIR_MODE"] == "server"
    assert env["KELEPIR_DATA_DIR"] == "/data"
    assert any(str(v).startswith("${KELEPIR_DATA_HOST") and str(v).endswith(":/data") for v in service["volumes"])
    assert service["ports"] == ["${KELEPIR_PORT:-8765}:8765"]
    assert service["restart"] == "unless-stopped"
    assert "/saglik" in " ".join(service["healthcheck"]["test"])
    assert service["command"] == ["python", "-m", "kelepir", "panel", "--no-browser"]
    assert service["build"]["dockerfile"] == "deploy/install/linux/Dockerfile"
    assert (REPO / service["build"]["dockerfile"]).is_file()
    assert data["name"] != "kelepir"  # never collides with the owner's compose project
    assert "panel_password" in _text(LINUX / "docker-compose.yml")


def test_generic_dockerfile_has_no_secrets_and_runs_the_panel() -> None:
    code = _sh_code(LINUX / "Dockerfile")
    assert 'CMD ["python", "-m", "kelepir", "panel", "--no-browser"]' in code
    joined = "\n".join(code)
    assert "secrets.yaml" not in joined and "ANTHROPIC_API_KEY" not in joined
    ignore = _text(LINUX / "Dockerfile.dockerignore")
    assert "*" in ignore.splitlines()  # deny by default, then allow only what the image copies
    assert "**/secrets.yaml" in ignore


def test_systemd_unit_runs_server_mode_from_the_venv() -> None:
    text = _text(LINUX / "kelepir.service")
    for needle in ("User=kelepir", "Environment=KELEPIR_MODE=server", "Environment=KELEPIR_DATA_DIR=",
                   "/.venv/bin/python -m kelepir panel --no-browser", "Restart=on-failure"):
        assert needle in text, needle


def test_owner_deploy_files_are_untouched_by_the_generic_installer() -> None:
    """The generic installer must not build the owner's image (claude pin, host networking)."""
    assert "deploy/Dockerfile\n" not in _text(LINUX / "docker-compose.yml")
    assert "network_mode" not in yaml.safe_load(_text(LINUX / "docker-compose.yml"))["services"]["kelepir"]


# --- Guide and repo hygiene ---------------------------------------------------------------------

def test_guide_covers_the_user_steps() -> None:
    text = _text(GUIDE)
    for needle in ("chrome://extensions", "Geliştirici modu", "Paketlenmemiş", "Eşleşme kodu", "Uygulama adresi",
                   "Bağlantıyı test et", "2 GB", "5 GB", "kur.cmd", "kur.sh", "panel_password", "16 karakter",
                   "python -m kelepir kurulum", "Kurulum sihirbazını yeniden çalıştır", "kelepir.service",
                   "kaldir.ps1", "secrets.yaml", "http://127.0.0.1:8765/kurulum"):
        assert needle in text, needle
    assert "kendisi hiçbir istek göndermez" in text


def test_guide_links_point_to_existing_docs() -> None:
    text = _text(GUIDE)
    for target in re.findall(r"\]\(([^)#:]+\.md)\)", text):
        assert (GUIDE.parent / target).is_file(), target


def test_installer_outputs_are_gitignored() -> None:
    lines = _text(REPO / ".gitignore").splitlines()
    for entry in ("kelepir-launcher.json", "/baslat.ps1", "/baslat.cmd", ".env"):
        assert entry in lines, entry
