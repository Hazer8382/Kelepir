"""``python -m kelepir kurulum``: the first-run wizard in the terminal (release 1.1). Owner: D.

The same twelve questions as ``/kurulum`` (:mod:`kelepir.ui.wizard`), answered with the keyboard:
each answer goes through the same parser/validator, a wrong answer is asked again. Secrets are typed
hidden (``getpass``) and written to ``secrets.yaml`` atomically; at the end ``profile.yaml`` is written
(:func:`kelepir.ui.profile_page.save_profile_change`). Useful on a server without a browser
(``docker compose exec kelepir python -m kelepir kurulum``).
"""

from __future__ import annotations

import getpass
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from kelepir.ai import providers
from kelepir.config.profile import WEEKDAY_LABELS_TR, Profile
from kelepir.core.context import AppContext
from kelepir.core.errors import KelepirError
from kelepir.ui import api_gozcu, profile_page
from kelepir.ui import wizard as wz

Ask = Callable[[str], str]
Out = Callable[[str], None]


class AnswerForm(dict[str, Any]):
    """A dict that looks like a posted form (``get`` / ``getlist``) for the wizard parsers."""

    def getlist(self, name: str) -> list[str]:
        value = self.get(name)
        if value is None:
            return []
        return list(value) if isinstance(value, list | tuple) else [str(value)]


class CliWizard:
    def __init__(self, ctx: AppContext, *, ask: Ask = input, secret: Ask = getpass.getpass, out: Out = print,
                 services: wz.WizardServices | None = None) -> None:
        self.ctx = ctx
        self.ask = ask
        self.secret = secret
        self.out = out
        self.svc = services or wz.WizardServices()

    # ------------------------------------------------------------------ prompts

    def _ask(self, question: str, default: str | None = None) -> str:
        suffix = f" [{default}]" if default not in (None, "") else ""
        answer = self.ask(f"{question}{suffix}: ").strip()
        return answer if answer else (default or "")

    def _yes(self, question: str, default: bool = True) -> bool:
        while True:
            answer = self.ask(f"{question} ({'E/h' if default else 'e/H'}): ").strip().lower()
            if not answer:
                return default
            if answer in ("e", "evet", "y", "yes"):
                return True
            if answer in ("h", "hayir", "hayır", "n", "no"):
                return False
            self.out("Lütfen 'e' ya da 'h' yazın.")

    def _choose(self, question: str, options: Sequence[tuple[str, str]], default: str) -> str:
        for number, (_key, label) in enumerate(options, start=1):
            self.out(f"  {number}) {label}")
        keys = [k for k, _l in options]
        default_no = str(keys.index(default) + 1) if default in keys else "1"
        while True:
            answer = self._ask(question, default_no)
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return keys[int(answer) - 1]
            self.out(f"1 ile {len(options)} arasında bir numara yazın.")

    def _numbers(self, question: str, count: int) -> list[int]:
        while True:
            answer = self._ask(question)
            if not answer:
                return []
            parts = [p.strip() for p in answer.replace(";", ",").split(",") if p.strip()]
            if all(p.isdigit() and 1 <= int(p) <= count for p in parts):
                return [int(p) - 1 for p in parts]
            self.out(f"Virgülle ayrılmış numaralar yazın (1–{count}).")

    def _title(self, index: int) -> None:
        step = wz.STEPS[index]
        self.out("")
        self.out(f"== {index + 1}/{len(wz.STEPS)} · {step.title} ==")
        self.out(step.lead)

    def _retry(self, build: Callable[[], Any]) -> Any:
        while True:
            try:
                return build()
            except wz.WizardInputError as exc:
                self.out(f"! {exc}")

    # ------------------------------------------------------------------ steps

    def _write_secrets(self, **kwargs: Any) -> None:
        wz.apply_secrets(self.ctx, wz.write_secrets(self.ctx.config.paths, **kwargs))

    def step_mode(self, p: Profile) -> Profile:
        self._title(0)
        for _key, label, help_text in wz.MODE_CHOICES:
            self.out(f"  - {label}: {help_text}")

        def build() -> Profile:
            mode = self._choose("Kurulum türü", [(k, label) for k, label, _h in wz.MODE_CHOICES], p.mode)
            form = AnswerForm(mode=mode)
            if mode == "server" or self._yes("Panel parolası belirlemek ister misiniz?", default=False):
                if mode == "server" and wz.secret_flags(self.ctx.config.secrets)["panel_password"] and \
                        not self._yes("Kayıtlı panel parolası değiştirilsin mi?", default=False):
                    pass
                else:
                    form["panel_password"] = self.secret("Panel parolası (en az 16 karakter, görünmez): ")
                    form["panel_password2"] = self.secret("Parola (tekrar): ")
            profile, password = wz.parse_mode(form, p, self.ctx.config.secrets)
            if password is not None:
                self._write_secrets(top={"panel_password": password})
                self.out("Panel parolası kaydedildi.")
            return profile

        return self._retry(build)

    async def step_ai(self, p: Profile) -> Profile:
        self._title(1)
        for _key, label, help_text in wz.AI_CHOICES:
            self.out(f"  - {label}: {help_text}")
        while True:
            provider = self._choose("Yapay zekâ", [(k, label) for k, label, _h in wz.AI_CHOICES], p.ai.provider)
            form = AnswerForm(ai_provider=provider, ai_daily_limit=str(p.ai.daily_limit),
                              ai_hourly_limit=str(p.ai.hourly_user_limit))
            if provider in providers.API_PROVIDERS:
                stored = wz.secret_flags(self.ctx.config.secrets)[provider]
                prompt = "API anahtarı (görünmez" + ("; boş = kayıtlı olan" if stored else "") + "): "
                form["ai_key"] = self.secret(prompt).strip()
            models = wz.model_choices(provider)
            if models:
                options = [(m, f"{m} — {note}") for m, note in models]
                form["ai_model"] = self._choose("Model", options, p.ai.model or models[0][0])
            if provider != providers.PROVIDER_NONE:
                form["ai_daily_limit"] = self._ask("Günlük otomatik analiz sınırı", str(p.ai.daily_limit))
                form["ai_hourly_limit"] = self._ask("Saatlik elle analiz sınırı", str(p.ai.hourly_user_limit))
            try:
                profile, key = wz.parse_ai(form, p)
            except wz.WizardInputError as exc:
                self.out(f"! {exc}")
                continue
            cli_problem = wz.ai_cli_problem(provider, self.svc.cli_available(self.ctx.config.settings))
            if cli_problem:
                self.out(f"! {cli_problem}")
                continue
            if key is not None:
                self._write_secrets(sections={"ai_keys": {provider: key}})
            problem = wz.ai_key_problem(profile, self.ctx.config.secrets)
            if problem:
                self.out(f"! {problem}")
                continue
            if provider != providers.PROVIDER_NONE and self._yes("Bağlantıyı şimdi deneyelim mi?"):
                stored_key = providers.ai_key(self.ctx, provider) if provider in providers.API_PROVIDERS else None
                ok, text = await self.svc.key_checker(provider, stored_key, profile.ai.model,
                                                      settings=self.ctx.config.settings)
                self.out(("✓ " if ok else "! ") + text)
                if not ok and not self._yes("Yine de devam edilsin mi?", default=False):
                    continue
            return profile

    def step_storage(self, p: Profile) -> Profile:
        self._title(2)
        self.out("En az 2 GB boş yer gerekir, 5 GB önerilir.")

        def build() -> Profile:
            folder = self._ask("Veri klasörü", p.storage.data_dir or str(self.ctx.config.paths.data_dir))
            profile, check = wz.parse_storage(AnswerForm(data_dir=folder), p, disk_usage=self.svc.disk_usage)
            self.out(check.message + (f" {check.warning}" if check.warning else ""))
            return profile

        return self._retry(build)

    def step_platforms(self, p: Profile) -> Profile:
        self._title(3)

        def build() -> Profile:
            chosen = [key for key, label in wz.PLATFORM_LABELS.items()
                      if self._yes(f"{label} izlensin mi?", default=key in p.platforms)]
            return wz.parse_platforms(AnswerForm(platform=chosen), p)

        return self._retry(build)

    def step_filters(self, p: Profile) -> Profile:
        self._title(4)
        f = p.filters

        def opt(value: int | None) -> str:
            return "" if value is None else str(value)

        def build() -> Profile:
            form = AnswerForm(
                price_min=self._ask("En düşük fiyat (TL)", str(f.price_min)),
                price_max=self._ask("En yüksek fiyat (TL)", str(f.price_max)),
                budget=self._ask("Pazarlık sonrası bütçe (TL; boş = en yüksek fiyat)", opt(f.budget)),
                year_min=self._ask("En eski model yılı (boş = sınır yok)", opt(f.year_min)),
                year_max=self._ask("En yeni model yılı (boş = sınır yok)", opt(f.year_max)),
                km_max=self._ask("En yüksek km (boş = sınır yok)", opt(f.km_max)),
                km_exempt=list(f.km_max_exempt),
            )
            if self._yes("Yalnız otomatik vites?", default=f.automatic_only):
                form["automatic_only"] = "1"
            return wz.parse_filters(form, p)

        return self._retry(build)

    def step_makes(self, p: Profile) -> Profile:
        self._title(5)
        view = wz.catalog_view(self.ctx)
        self.out("Markalar: " + ", ".join(view.makes))
        makes_text = self._ask("Bakacağınız markalar (virgülle; boş = hepsi)", ", ".join(p.filters.makes))
        known = {m.lower(): m for m in view.makes}
        makes = [known.get(m.strip().lower(), m.strip()) for m in makes_text.split(",") if m.strip()]
        unknown = [m for m in makes if m.lower() not in known]
        if unknown:
            self.out("! Katalogda olmayan markalar yok sayıldı: " + ", ".join(unknown))
            makes = [m for m in makes if m.lower() in known]
        favourites = list(p.filters.favourites)
        while True:
            labels = wz.family_labels(self.ctx, favourites)
            self.out("Favoriler: " + (", ".join(labels) if labels else "—"))
            query = self._ask("Favori model ara (ör. corolla hybrid; boş = bitti)")
            if not query:
                break
            matches = wz.catalog_view(self.ctx, query).shown_families[:30]
            if not matches:
                self.out("Uyan model yok.")
                continue
            for number, fam in enumerate(matches, start=1):
                mark = " ✓" if fam.key in favourites else ""
                self.out(f"  {number}) {fam.label}{' · ' + fam.years if fam.years else ''}{mark}")
            for index in self._numbers("Eklenecek/çıkarılacak numaralar (virgülle)", len(matches)):
                key = matches[index].key
                if key in favourites:
                    favourites.remove(key)
                else:
                    favourites.append(key)
        return wz.parse_makes(AnswerForm(make=makes, favourite=favourites, make_shown=view.makes,
                                         favourite_shown=[f.key for f in view.shown_families] + favourites), p)

    def step_risky(self, p: Profile) -> Profile:
        self._title(6)
        risky = wz.catalog_view(self.ctx).risky
        if not risky:
            return p
        self.out(wz.RISKY_INTRO)
        for number, entry in enumerate(risky, start=1):
            mark = " [gösteriliyor]" if entry.id in p.filters.show_risky else ""
            self.out(f"  {number}) {entry.label}{mark}\n       sebep: {entry.reason}")
        current = [i + 1 for i, e in enumerate(risky) if e.id in p.filters.show_risky]
        default = ",".join(str(n) for n in current)
        picked = self._numbers("Göstermemi istediklerinin numaraları (boş = hiçbiri)" +
                               (f" [{default}]" if default else ""), len(risky))
        ids = [risky[i].id for i in picked]
        return wz.parse_risky(AnswerForm(risky=ids), p)

    def step_paint(self, p: Profile) -> Profile:
        self._title(7)
        paint = p.filters.paint
        form = AnswerForm()
        if self._yes("Kaput veya tavanı boyalı/değişen araçları gizle?", default=paint.hide_hood_roof):
            form["hide_hood_roof"] = "1"
        if self._yes("Çok parçası boyalı/değişen ya da komple boyalı araçları gizle?", default=paint.hide_heavy_paint):
            form["hide_heavy_paint"] = "1"
        self.out("Direk/şasi/podye/taban ve kesme-kaynak işlemli araçlar her zaman gizlenir (kapatılamaz).")
        return wz.parse_paint(form, p)

    def step_gozcu(self, p: Profile) -> Profile:
        self._title(8)
        paths = self.ctx.config.paths
        token = api_gozcu.gozcu_token(self.ctx.config.secrets)
        if token is None or self._yes("Yeni eşleşme kodu üretilsin mi?", default=False):
            try:
                token = api_gozcu.write_gozcu_token(paths.secrets_path)
                wz.apply_secrets(self.ctx, wz.load_secrets(paths.secrets_path))
            except KelepirError as exc:
                self.out(f"! {exc}")
        port = int(self.ctx.config.settings.ui.port)
        lan = self.svc.lan_addresses() if p.mode == "server" else []
        self.out("Chrome: chrome://extensions → Geliştirici modu → Paketlenmemiş öğe yükle → şu klasör:")
        self.out(f"  {Path(paths.repo_root) / 'extension'}")
        self.out("Eklenti → Uygulama bağlantısı:")
        for address in wz.app_addresses(p, port, lan):
            self.out(f"  Uygulama adresi: {address}")
        self.out(f"  Eşleşme kodu:    {token or '(üretilemedi)'}")
        self.ask("Hazır olunca Enter'a basın (eklentiyi sonra da bağlayabilirsiniz)… ")
        return p

    def step_schedule(self, p: Profile) -> Profile:
        self._title(9)
        hours = p.schedule.active_hours
        short = {key: label.lower() for key, label in WEEKDAY_LABELS_TR.items()}  # pzt, sal, çar, per, cum, cmt, paz
        names = {label: key for key, label in short.items()}
        names.update({key: key for key in short})

        def build() -> Profile:
            start = self._ask("Başlangıç saati", hours.start)
            end = self._ask("Bitiş saati (24:00 = gece yarısı)", hours.end)
            default_days = ",".join(short[key] for key in short if key in p.schedule.days)
            days_text = self._ask("Günler (pzt,sal,çar,per,cum,cmt,paz; virgülle)", default_days)
            days = [names.get(d.strip().lower(), d.strip()) for d in days_text.split(",") if d.strip()]
            return wz.parse_schedule(AnswerForm(active_start=start, active_end=end, day=days), p)

        return self._retry(build)

    async def step_telegram(self, p: Profile) -> Profile:
        self._title(10)
        while True:
            form = AnswerForm()
            if self._yes("Telegram bildirimleri açılsın mı?", default=p.notify.telegram):
                form["telegram"] = "1"
                flags = wz.secret_flags(self.ctx.config.secrets)
                form["telegram_token"] = self.secret(
                    "Bot token (görünmez" + ("; boş = kayıtlı olan" if flags["telegram_token"] else "") + "): ").strip()
                form["telegram_chat_id"] = self._ask("chat_id" + (" (boş = kayıtlı olan)" if flags["telegram_chat"] else ""))
            try:
                profile, values = wz.parse_telegram(form, p, self.ctx.config.secrets)
            except wz.WizardInputError as exc:
                self.out(f"! {exc}")
                continue
            if values:
                self._write_secrets(sections={"telegram": values})
            if profile.notify.telegram and self._yes("Test mesajı gönderilsin mi?"):
                ok, text = await self.svc.telegram_tester(self.ctx)
                self.out(("✓ " if ok else "! ") + text)
            return profile

    def summary(self, p: Profile) -> None:
        f = p.filters
        self._title(11)
        lines = [
            f"Kurulum türü: {'Sunucu' if p.mode == 'server' else 'Yerel'}",
            f"Yapay zekâ: {wz.ai_label(p.ai.provider)}" + (f" · {p.ai.model}" if p.ai.model else ""),
            f"Veri klasörü: {p.storage.data_dir or 'varsayılan'}",
            f"Platformlar: {', '.join(p.platforms)}",
            f"Fiyat: {f.price_min:,} – {f.price_max:,} TL · bütçe {f.effective_budget:,} TL".replace(",", "."),
            f"Yıl: {f.year_min or '…'} – {f.year_max or '…'} · km: {f.km_max or 'sınırsız'} · "
            f"{'yalnız otomatik' if f.automatic_only else 'manuel de olur'}",
            f"Markalar: {', '.join(f.makes) or 'hepsi'}",
            f"Favoriler: {', '.join(wz.family_labels(self.ctx, f.favourites)) or '—'}",
            f"Gösterilecek riskli: {', '.join(wz.risky_labels(self.ctx, f.show_risky)) or '—'}",
            f"Boya: kaput/tavan {'gizle' if f.paint.hide_hood_roof else 'uyar'} · çok boyalı "
            f"{'gizle' if f.paint.hide_heavy_paint else 'uyar'} · yapısal her zaman gizle",
            f"Saatler: {p.schedule.active_hours.start}–{p.schedule.active_hours.end} · günler: {', '.join(p.schedule.days)}",
            f"Telegram: {'açık' if p.notify.telegram else 'kapalı'}",
        ]
        for line in lines:
            self.out("  " + line)

    # ------------------------------------------------------------------ run

    async def run(self) -> int:
        self.out("Kelepir Radar kurulumu — her soruda köşeli parantezdeki değer için Enter'a basın.")
        p = wz.load_draft(self.ctx).profile
        p = self.step_mode(p)
        p = await self.step_ai(p)
        p = self.step_storage(p)
        p = self.step_platforms(p)
        p = self.step_filters(p)
        p = self.step_makes(p)
        p = self.step_risky(p)
        p = self.step_paint(p)
        p = self.step_gozcu(p)
        p = self.step_schedule(p)
        p = await self.step_telegram(p)
        self.summary(p)
        problems = wz.finish_problems(p, self.ctx.config.secrets)
        if problems:
            for item in problems:
                self.out(f"! {item}")
            self.out("Kurulum kaydedilmedi.")
            return 1
        if not self._yes("Kaydedilsin mi?"):
            self.out("Kurulum kaydedilmedi (gizli bilgiler kaydedildiyse secrets.yaml'da duruyor).")
            return 1
        old_dir = Path(self.ctx.config.paths.data_dir)
        message = await profile_page.save_profile_change(self.ctx, p)
        await _wait_reevaluation(self.ctx)
        chosen = p.storage.data_dir
        if chosen and Path(chosen).resolve() != old_dir.resolve():
            for note in wz.copy_to_data_dir(self.ctx, Path(chosen)):
                self.out(note)
            _written, note = wz.remember_data_dir(Path(self.ctx.config.paths.repo_root), chosen)
            self.out(note)
        wz.drop_draft(self.ctx)
        self.out("✓ Kurulum tamamlandı. " + message)
        self.out("Başlatmak için: python -m kelepir  (ya da masaüstündeki Kelepir Radar kısayolu)")
        return 0


async def _wait_reevaluation(ctx: AppContext) -> None:
    state = ctx.extras.get(profile_page.REEVAL_KEY)
    task = state.get("task") if isinstance(state, dict) else None
    if task is not None:
        try:
            await task
        except Exception:  # noqa: BLE001 - the profile is saved; the app re-evaluates on its next start too
            pass


async def run_cli_wizard(ctx: AppContext, *, ask: Ask = input, secret: Ask = getpass.getpass, out: Out = print,
                         services: wz.WizardServices | None = None) -> int:
    """Run the terminal wizard on ``ctx``; returns the process exit code."""
    return await CliWizard(ctx, ask=ask, secret=secret, out=out, services=services).run()


__all__ = ["AnswerForm", "CliWizard", "run_cli_wizard"]
