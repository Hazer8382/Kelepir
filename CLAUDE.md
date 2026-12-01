# Kelepir Radar — developer rules

## Read first
- `docs/spec.md` is the single source of truth (especially sections 0, 0.5 LOCAL-FIRST MODE and
  1 Non-negotiables).
- `docs/contracts.md` defines module ownership, public interfaces and the data flow. Edit only
  files your workstream owns; request contract changes in your report instead of editing
  someone else's file.
- Research evidence with numbers and sources: `docs/research/*.json`. Cite the file in a code
  comment where a number comes from it.
- `docs/decisions.md`: user decisions (U*), technical decisions (D*) and the status of the golden
  proposals (K*); they win over the spec where they differ.
- Extension capture format: `extension/FORMAT.md`. Installers: `deploy/install/`.

## Hard rules
- **Never send any request to sahibinden.com, arabam.com or their subdomains**, nor to the
  browser-only Gözcü sites borusannext.com and spoticar.com.tr (decisions.md U12, U20) — not even
  to build fixtures, not with curl/WebFetch either. Their listings
  reach the app only through the user's own browser (extension / Gözcü), mails and uploads. All HTTP goes through `kelepir.net.http`
  (`make_client` / `make_async_client`), which raises `ForbiddenDomainError` for those hosts.
  Marketplace links are parsed from the URL string only.
- The AI can never override a hard-rule (R) verdict or show a hidden car; for every other car the AI decides (decisions.md U24).
- Keyword matching is phrase-based on token boundaries with negation detection — never raw
  substrings.
- Secrets live only in `data/secrets.yaml` (gitignored). Never log them, never pass them to
  `claude`, never put `ANTHROPIC_API_KEY` in the claude child environment, never use `--bare`.
- KVKK: drop seller names/phones/staff GSM/engine numbers at ingestion.

## Code style
- Python 3.12, type hints everywhere, small pure functions, pydantic v2 models (`kelepir.core.models`).
- User-facing strings in Turkish; code, comments and docstrings in English.
- No side effects at import time (no I/O, no network, no thread/task start on import).
- Money = int TL; ratios are fractions unless the name ends in `_pct` (percent) or `_pp`
  (percentage points); datetimes are timezone-aware Europe/Istanbul (`kelepir.core.timeutil`).
- Blocking/CPU work (PyMuPDF, openpyxl, Pillow) via `asyncio.to_thread`.
- DB writes only through `Database.write/execute*` (single writer); shared tables via `kelepir.db.repo`.
- Avoid new dependencies; if essential, install with the venv pip and add it to `requirements.txt`.

## Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -q                      # all
.\.venv\Scripts\python.exe -m pytest tests/test_net_http.py -q  # one file
```
- Each workstream owns `tests/test_<prefix>_*.py` (see docs/contracts.md); fixtures under
  `tests/fixtures/<prefix>/`. `tests/conftest.py` (shared fixtures) belongs to CONTRACTS.
- `@pytest.mark.network` tests run only with `KELEPIR_NETWORK_TESTS=1`; `@pytest.mark.live_claude`
  only with `KELEPIR_LIVE_CLAUDE=1`. Never call the real claude binary otherwise.
- Use the `tmp_env` fixture (or `KELEPIR_DATA_DIR`) so tests never touch the real `data/` or
  Downloads folders.
- Tests run against the reference configuration `tests/fixtures/config_ref/` (an example profile);
  `config/` holds the generic shipped defaults (`tests/test_public_defaults.py`).
- Fixtures are synthetic: never commit real listings, plates, phone numbers, names or ekspertiz reports.

## Windows notes (Windows 10/11, PowerShell 5.1)
- Chain commands with `;` (no `&&`/`||`). Use the venv python: `.\.venv\Scripts\python.exe`.
- `Set-Content`/`Add-Content` default to ANSI: pass `-Encoding utf8` or use the editor tools.
- Use `pathlib`; no Windows-only imports at module top level (guard with `sys.platform`).
- claude subprocess on Windows: `CREATE_NEW_PROCESS_GROUP` + `taskkill /T /F /PID` on timeout;
  on Linux `start_new_session=True` + `os.killpg`.
- Keep everything Linux-compatible: the same code runs on Linux/Docker (`deploy/install/linux/`).
