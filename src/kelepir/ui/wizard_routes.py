"""Routes of the first-run wizard ``/kurulum`` and the redirect gate (release 1.1). Owner: D.

Registered by :func:`kelepir.ui.app.create_app` with its shared helpers (render, CSRF form parsing,
flash redirect). Every POST carries the panel's CSRF token; the page works without a profile.
:class:`WizardGate` sends page requests to ``/kurulum`` while :func:`kelepir.ui.wizard.setup_needed`
says so (only when the gate is switched on: the real app does, tests choose).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from kelepir.ai import providers
from kelepir.core.context import AppContext
from kelepir.core.errors import KelepirError
from kelepir.core.timeutil import from_db
from kelepir.db import repo
from kelepir.ui import api_gozcu, profile_page
from kelepir.ui import wizard as wz

log = logging.getLogger(__name__)

EXEMPT_PREFIXES = (wz.WIZARD_PATH, "/static", "/api", "/saglik", "/giris", "/cikis", "/ek/", "/favicon")
GOZCU_REFRESH_S = 15
ECHO_PARAM = "v"  # query parameter: the typed values of a step that failed validation
ECHO_KEEP = 20


class WizardGate:
    """Pure ASGI middleware: page GETs go to ``/kurulum`` while the first-run setup is needed."""

    def __init__(self, app: ASGIApp, *, ctx: AppContext, enabled: bool | None = None) -> None:
        self.app = app
        self.ctx = ctx
        self.enabled = enabled

    def _on(self) -> bool:
        return bool(self.enabled) if self.enabled is not None else bool(self.ctx.extras.get(wz.GATE_KEY))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self._on():
            method = str(scope.get("method", "GET")).upper()
            path = str(scope.get("path", ""))
            if method in ("GET", "HEAD") and not path.startswith(EXEMPT_PREFIXES):
                try:
                    needed = await wz.setup_needed(self.ctx)
                except Exception:  # noqa: BLE001 - the panel must open anyway
                    log.warning("setup check failed", exc_info=True)
                    needed = False
                if needed:
                    await RedirectResponse(wz.WIZARD_PATH, status_code=303)(scope, receive, send)
                    return
        await self.app(scope, receive, send)


Render = Callable[..., Awaitable[HTMLResponse]]
FormOf = Callable[..., Awaitable[Any]]
Redirect = Callable[..., RedirectResponse]


def register(app: FastAPI, ctx: AppContext, *, render: Render, form_of: FormOf, redirect: Redirect) -> None:
    """Add the ``/kurulum`` routes to ``app``."""

    def services(request: Request) -> wz.WizardServices:
        found = getattr(request.app.state, "wizard", None)
        if not isinstance(found, wz.WizardServices):
            found = wz.WizardServices()
            request.app.state.wizard = found
        return found

    def url(step: str) -> str:
        return f"{wz.WIZARD_PATH}/{step}"

    def echo_store(request: Request) -> OrderedDict[str, tuple[str, dict[str, list[str]]]]:
        store = getattr(request.app.state, "wizard_echo", None)
        if not isinstance(store, OrderedDict):
            store = OrderedDict()
            request.app.state.wizard_echo = store
        return store

    def error_url(request: Request, step: str, form: Any) -> str:
        """The step's address with the just-typed values kept (secrets left out), so the page shows
        them again next to the error message instead of the stored draft."""
        store = echo_store(request)
        echo_id = secrets.token_hex(6)
        store[echo_id] = (step, wz.echo_values(form))
        while len(store) > ECHO_KEEP:
            store.popitem(last=False)
        return f"{url(step)}?{urlencode({ECHO_PARAM: echo_id})}"

    def echo_of(request: Request, step: str) -> wz.FormEcho:
        echo_id = request.query_params.get(ECHO_PARAM)
        entry = echo_store(request).get(echo_id) if echo_id else None
        return wz.FormEcho.of(entry[1]) if entry is not None and entry[0] == step else wz.FormEcho()

    async def gozcu_view() -> dict[str, Any]:
        state = await repo.get_state(ctx.db, api_gozcu.STATE_LAST_SEEN) or {}
        seen = from_db(state.get("at")) if isinstance(state, dict) and state.get("at") else None
        return {"token": api_gozcu.gozcu_token(ctx.config.secrets), "seen": seen,
                "seen_kind": state.get("kind") if isinstance(state, dict) else None}

    @app.get(wz.WIZARD_PATH, response_class=HTMLResponse)
    async def wizard_start(request: Request) -> RedirectResponse:
        draft = await asyncio.to_thread(wz.load_draft, ctx)
        first = next((s for s in wz.STEP_KEYS if s not in draft.done), wz.STEP_KEYS[-1])
        return RedirectResponse(url(first), status_code=303)

    @app.get(wz.WIZARD_PATH + "/{step}", response_class=HTMLResponse)
    async def wizard_page(request: Request, step: str, ara: str = "") -> HTMLResponse:
        if step not in wz.STEP_KEYS:
            raise HTTPException(status_code=404, detail="Kurulum adımı bulunamadı.")
        svc = services(request)
        draft = await asyncio.to_thread(wz.load_draft, ctx)
        profile = draft.profile
        index = wz.step_index(step)
        steps = [{"key": s.key, "title": s.title, "number": i + 1,
                  "state": "current" if s.key == step else ("done" if s.key in draft.done else "todo")}
                 for i, s in enumerate(wz.STEPS)]
        extra: dict[str, Any] = {}
        settings = ctx.config.settings
        port = int(settings.ui.port)
        if step == "yz":
            extra["cli_available"] = await asyncio.to_thread(svc.cli_available, settings)
            extra["cli_missing_text"] = providers.CLAUDE_CLI_MISSING_TEXT
            extra["models"] = {key: wz.model_choices(key) for key, _l, _h in wz.AI_CHOICES}
            listed = {m for options in extra["models"].values() for m, _n in options}
            extra["custom_model"] = profile.ai.model if profile.ai.model and profile.ai.model not in listed else None
        elif step == "depolama":
            folder = profile.storage.data_dir or str(ctx.config.paths.data_dir)
            extra["folder"] = folder
            extra["check"] = await asyncio.to_thread(wz.check_storage, folder, disk_usage=svc.disk_usage)
            extra["current_dir"] = str(ctx.config.paths.data_dir)
        elif step in ("marka", "filtre"):
            extra["catalog"] = await asyncio.to_thread(wz.catalog_view, ctx, ara if step == "marka" else "")
            extra["query"] = ara
        elif step == "riskli":
            extra["catalog"] = await asyncio.to_thread(wz.catalog_view, ctx, "")
        elif step == "gozcu":
            lan = await asyncio.to_thread(svc.lan_addresses) if profile.mode == "server" else []
            extra.update(await gozcu_view())
            extra["addresses"] = wz.app_addresses(profile, port, lan)
            extra["extension_dir"] = str(Path(ctx.config.paths.repo_root) / "extension")
            extra["refresh"] = GOZCU_REFRESH_S if extra["seen"] is None else None
        elif step == "ozet":
            extra["favourites"] = wz.family_labels(ctx, profile.filters.favourites)
            extra["risky_shown"] = wz.risky_labels(ctx, profile.filters.show_risky)
            extra["exempt"] = wz.family_labels(ctx, profile.filters.km_max_exempt)
            extra["problems"] = wz.finish_problems(profile, ctx.config.secrets)
            extra["ai_label"] = wz.ai_label(profile.ai.provider)
        return await render(
            request, "kurulum.html", "kurulum", wstep=wz.STEPS[index], index=index, total=len(wz.STEPS), steps=steps,
            p=profile, f=profile.filters, flags=wz.secret_flags(ctx.config.secrets), W=wz,
            ai_choices=wz.AI_CHOICES, mode_choices=wz.MODE_CHOICES, platform_labels=wz.PLATFORM_LABELS,
            weekdays=wz.WEEKDAY_LABELS, has_profile=ctx.config.profile is not None, prev=wz.prev_step(step),
            echo=echo_of(request, step), **extra,
        )

    @app.post(wz.WIZARD_PATH + "/{step}")
    async def wizard_post(request: Request, step: str) -> RedirectResponse:
        if step not in wz.STEP_KEYS:
            raise HTTPException(status_code=404, detail="Kurulum adımı bulunamadı.")
        form = await form_of(request, max_fields=wz.FORM_FIELDS)
        raw_action = form.get("eylem")
        action = raw_action.strip() if isinstance(raw_action, str) and raw_action.strip() else "ileri"
        if action == "geri":
            return redirect(request, url(wz.prev_step(step)))
        svc = services(request)
        draft = await asyncio.to_thread(wz.load_draft, ctx)
        try:
            outcome = await _handle(request, step, action, form, draft, svc)
        except wz.WizardInputError as exc:
            return redirect(request, error_url(request, step, form), str(exc), "error")
        except KelepirError as exc:
            return redirect(request, error_url(request, step, form), str(getattr(exc, "message", None) or exc),
                            "error")
        except Exception:  # noqa: BLE001
            log.exception("wizard step %s failed", step)
            return redirect(request, url(step), "Beklenmeyen bir hata oluştu; ayrıntılar log dosyasında.", "error")
        target, message, kind = outcome
        return redirect(request, target, message, kind)

    async def _handle(request: Request, step: str, action: str, form: Any, draft: wz.Draft,
                      svc: wz.WizardServices) -> tuple[str, str | None, str]:
        profile = draft.profile
        message: str | None = None
        kind = "ok"
        stay = False
        if step == "mod":
            profile, password = wz.parse_mode(form, profile, ctx.config.secrets)
            if password is not None:
                wz.apply_secrets(ctx, await asyncio.to_thread(wz.write_secrets, ctx.config.paths,
                                                              top={"panel_password": password}))
                message = "Panel parolası kaydedildi."
        elif step == "yz":
            profile, key = wz.parse_ai(form, profile)
            provider = profile.ai.provider
            cli_problem = wz.ai_cli_problem(provider, await asyncio.to_thread(svc.cli_available, ctx.config.settings))
            if cli_problem:
                raise wz.WizardInputError(cli_problem)
            if key is not None:
                wz.apply_secrets(ctx, await asyncio.to_thread(wz.write_secrets, ctx.config.paths,
                                                              sections={"ai_keys": {provider: key}}))
            if action == "dene":
                stored = providers.ai_key(ctx, provider) if provider in providers.API_PROVIDERS else None
                ok, text = await svc.key_checker(provider, key or stored, profile.ai.model,
                                                 settings=ctx.config.settings)
                message, kind, stay = text, ("ok" if ok else "error"), True
            else:
                problem = wz.ai_key_problem(profile, ctx.config.secrets)
                if problem:
                    raise wz.WizardInputError(problem)
        elif step == "depolama":
            profile, check = wz.parse_storage(form, profile, disk_usage=svc.disk_usage)
            message = check.message + (f" {check.warning}" if check.warning else "")
            kind = "info" if check.warning else "ok"
            if Path(check.path).resolve() != Path(ctx.config.paths.data_dir).resolve():
                message += " Kurulum bitince uygulamayı yeniden başlatmanız gerekecek (yeni klasör o zaman kullanılır)."
        elif step == "platform":
            profile = wz.parse_platforms(form, profile)
        elif step == "filtre":
            profile = wz.parse_filters(form, profile)
        elif step == "marka":
            profile = wz.parse_makes(form, profile)
            query = str(form.get("ara") or "").strip()
            if action == "ara":
                draft.profile = profile
                await asyncio.to_thread(wz.save_draft, ctx, draft)
                return (url(step) + (f"?{urlencode({'ara': query})}" if query else ""), None, "ok")
        elif step == "riskli":
            profile = wz.parse_risky(form, profile)
        elif step == "boya":
            profile = wz.parse_paint(form, profile)
        elif step == "gozcu":
            if action == "kod":
                await api_gozcu.rotate_gozcu_token(ctx)
                message, stay = "Yeni eşleşme kodu üretildi; eklentideki kodu da değiştirin.", True
        elif step == "takvim":
            profile = wz.parse_schedule(form, profile)
        elif step == "telegram":
            profile, values = wz.parse_telegram(form, profile, ctx.config.secrets)
            if values:
                wz.apply_secrets(ctx, await asyncio.to_thread(wz.write_secrets, ctx.config.paths,
                                                              sections={"telegram": values}))
            if action == "test":
                ok, text = await svc.telegram_tester(ctx)
                message, kind, stay = text, ("ok" if ok else "error"), True
        elif step == "ozet":
            if action == "bitir":
                return await _finish(request, draft)
            stay = True
        draft.profile = profile
        if not stay:
            draft.mark(step)
        target = step if stay else wz.next_step(step)
        if target == "gozcu" and api_gozcu.gozcu_token(ctx.config.secrets) is None:
            try:  # the pairing code the extension needs (the user is in the wizard: generate it now)
                await api_gozcu.rotate_gozcu_token(ctx)
            except KelepirError as exc:
                message, kind = str(getattr(exc, "message", None) or exc), "error"
        await asyncio.to_thread(wz.save_draft, ctx, draft)
        return url(target), message, kind

    async def _finish(request: Request, draft: wz.Draft) -> tuple[str, str | None, str]:
        profile = draft.profile
        problems = wz.finish_problems(profile, ctx.config.secrets)
        if problems:
            raise wz.WizardInputError("Kurulum bitirilemedi: " + " ".join(problems))
        old_dir = Path(ctx.config.paths.data_dir)
        message = await profile_page.save_profile_change(ctx, profile)
        notes: list[str] = []
        chosen = profile.storage.data_dir
        if chosen and Path(chosen).resolve() != old_dir.resolve():
            notes += await asyncio.to_thread(wz.copy_to_data_dir, ctx, Path(chosen))
            _written, note = await asyncio.to_thread(wz.remember_data_dir, Path(ctx.config.paths.repo_root), chosen)
            notes.append(note)
        if profile.mode == "server":
            notes.append("Sunucu modu: uygulama yeniden başlatılınca panel ağdaki cihazlardan açılır; girişte panel "
                         "parolası sorulur.")
        backend = getattr(request.app.state, "backend", None)
        restart = getattr(backend, "restart_telegram", None)
        if profile.notify.telegram and callable(restart):
            try:
                await restart()
            except Exception:  # noqa: BLE001 - the bot reports on Durum
                log.warning("telegram restart after setup failed", exc_info=True)
        await asyncio.to_thread(wz.drop_draft, ctx)
        log.info("first-run wizard finished (mode %s, ai %s)", profile.mode, profile.ai.provider)
        return "/", " ".join(["Kurulum tamamlandı.", message, *notes]), "ok"


__all__ = ["WizardGate", "register"]
