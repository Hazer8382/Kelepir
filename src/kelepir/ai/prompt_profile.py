"""The ANALYZE system prompt adjusted to the user's profile (release 1.1, CONTRACT-1.1). Owner: D.

``ai/prompts/uzman.md`` carries generic user preferences (no city, the budget given in the task, no
favourites). Without a profile it is used unchanged. With a profile
(``<data_dir>/profile.yaml``) the user-specific parts are rebuilt from the running configuration:

- the intro names the user's base city (or none);
- section 2 (the user's hard rules): price band and budget from ``settings.price``, the gearbox rule
  from ``filters.automatic_only`` (manual is no reject when it is off), the km limit and its exempt
  models, the model-year range and the paint switches (pillars/chassis/structural always reject);
- section 2b (the owner's calibration) becomes the user's budget + favourites + general buying advice
  (no owner examples, no owner values);
- section 4 gets the paint switches as a note above the damage table's hood/roof R cells;
- section 11's budget figure is the user's.

Everything else (safety rules, damage table, microns, tramer, LPG, gearbox lists, scam, output
schema) is the same text. Pure functions apart from :func:`profiled_prompt_file` (writes the text
once per content hash). No side effects at import time.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from kelepir.config.profile import Profile, catalog_families
from kelepir.config.schemas import ModelsFile
from kelepir.config.settings import Settings

PROMPT_DIR_NAME = "_talimat"  # <analiz_dir>/_talimat/uzman-profil-<hash>.md
_HEADING_RE = re.compile(r"^## ", re.MULTILINE)
_OWNER_INTRO_RE = re.compile(r"\(Aralık 2026\)")
_OWNER_BUDGET_RE = re.compile(r"\(genel bütçe; favoride tavanı\)")


def _tl(value: int | None) -> str:
    return "—" if value is None else f"{int(value):,}".replace(",", ".") + " TL"


def _num(value: int | None) -> str:
    return "—" if value is None else f"{int(value):,}".replace(",", ".")


def _sections(text: str) -> list[str]:
    """The prompt split before every '## ' heading (the first item is the intro)."""
    starts = [m.start() for m in _HEADING_RE.finditer(text)]
    if not starts:
        return [text]
    bounds = [0, *starts, len(text)]
    return [text[a:b] for a, b in zip(bounds, bounds[1:], strict=False) if text[a:b]]


def _family_labels(keys: Sequence[str], models: ModelsFile | None) -> list[str]:
    if not keys:
        return []
    labels: dict[str, str] = {}
    if models is not None:
        try:
            labels = {f.key: f"{f.make} {f.model} {f.engine}".strip() for f in catalog_families(models)}
        except Exception:  # noqa: BLE001 - labels are cosmetic; the key is shown then
            labels = {}
    groups = {}
    if models is not None:
        for group in (models.extensions or {}).get("favourites") or []:
            if isinstance(group, dict) and group.get("key"):
                groups[str(group["key"])] = str(group.get("label") or group["key"])
    out: list[str] = []
    for key in keys:
        label = labels.get(key) or groups.get(key) or key
        if label not in out:
            out.append(label)
    return out


def _join(items: Iterable[str], limit: int = 12) -> str:
    values = list(items)
    if len(values) > limit:
        return ", ".join(values[:limit]) + f" (+{len(values) - limit})"
    return ", ".join(values)


def _rules_section(profile: Profile, settings: Settings, models: ModelsFile | None) -> str:
    f = profile.filters
    price = settings.price
    lines = ["## 2. Kullanıcının kesin kuralları (sistem uygular; sen yalnız tutarlı kal)", ""]
    lines.append(f"- İlan nakit fiyatı {_num(price.band_min)} – {_num(price.band_max)} TL bandında olmalı "
                 "(yalnız güvenilir okunan fiyat eler).")
    if f.automatic_only:
        lines.append("- Gerçek otomatik şanzıman: tork konvertörlü, CVT, e-CVT (hibrit) veya çift kavramalı. Tek "
                     "kavramalı robotize (AMT) manuel sayılır. 1.0 litre motorlu araç alınmaz (U23).")
    else:
        lines.append("- Kullanıcı **manuel vitese de açık**: manuel veya tek kavramalı robotize (AMT) şanzıman ret "
                     "sebebi DEĞİLDİR; vites türünü yalnız bilgi olarak yaz (AMT'nin bilinen sorunlarını "
                     "yakın masraf/kontrol olarak ekleyebilirsin). 1.0 litre motorlu araç alınmaz (U23).")
    lines.append("- Hiçbir LPG'li araç (söküldü/iptal dahil). Ağır hasar kaydı, pert/çekme/hurda, taksi/ticari "
                 "geçmiş, MA plaka, 5 yılı dolmamış ÖTV muafiyetli (engelli) satış, vekaletle satış: hayır.")
    if f.paint.hide_hood_roof:
        lines.append("- **Motor kaputu** ve **tavan**: boya, lokal boya, macun, değişim yok (boyasız göçük/dolu "
                     "düzeltmesi olur).")
    else:
        lines.append("- Kullanıcı tercihi: **motor kaputu** ve **tavanda** boya, lokal boya, macun (kaputta değişim de) "
                     "ret sebebi DEĞİLDİR; uyarı olarak yaz, sebebini sordur ve fiyata yansıt. Böyle bir araç "
                     "ALINIR olamaz (en iyi ARA). Tavan değişimi, kaynak ve kesme yine kesin ret.")
    lines.append("- Direk, podye, şasi, marşpiyel, bagaj havuzu işlemi; parçanın çevresine kesme/kaynak/saç değişimi "
                 "yok (her zaman kesin ret, kapatılamaz). Değişen parça tek başına sorun değil; ön çamurluk "
                 "değişeni ve direkte/podyede lokal boyayı kullanıcı kendisi inceler (INCELE).")
    if f.paint.hide_heavy_paint:
        lines.append("- ≥ 5 işlemli gövde parçası, ≥ 3 değişen ya da \"her yeri boyalı\": gösterilmez.")
    else:
        lines.append("- Kullanıcı tercihi: çok sayıda boyalı/değişen parça ya da komple boya tek başına ret sebebi "
                     "DEĞİLDİR; uyarı olarak yaz, ekspertiz şartı koy ve fiyata yansıt (yapısal işlem yine ret).")
    if f.km_max is not None:
        exempt = _family_labels(f.km_max_exempt, models)
        text = f"- {_num(f.km_max)} km üstü gösterilmez"
        lines.append(text + (f" (bu sınırdan muaf: {_join(exempt)})." if exempt else "."))
    else:
        lines.append("- Kullanıcı km sınırı koymadı: yüksek km'yi fiyat ve yakın masraflarla değerlendir.")
    if f.year_min is not None or f.year_max is not None:
        lo = str(f.year_min) if f.year_min is not None else "…"
        hi = str(f.year_max) if f.year_max is not None else "…"
        lines.append(f"- Model yılı aralığı: {lo} – {hi}.")
    lines.append("- Dizel debriyaj, DPF, EGR masrafları **ret sebebi değildir**; \"yakın masraf\" olarak yaz ve "
                 "pazarlıkta düş.")
    return "\n".join(lines) + "\n\n"


def _calibration_section(profile: Profile, settings: Settings, models: ModelsFile | None) -> str:
    f = profile.filters
    budget = settings.price.budget_after_negotiation
    favourites = _family_labels(f.favourites, models)
    lines = ["## 2b. Kullanıcının tercihleri (profil; kararlarını buna göre ver)", ""]
    lines.append(f"- **Bütçe pazarlık sonrası {_tl(budget)}.** Bu değerin altında temiz ya da hafif hasarlı, "
                 "piyasasına göre makul fiyatlı bir araç **alınır** olabilir.")
    if favourites:
        lines.append(f"- Favoriler: {_join(favourites)}. Onlara \"alma yanlısı\" ol.")
    else:
        lines.append("- Kullanıcı favori model seçmedi: listedeki modelleri eşit değerlendir.")
    if f.makes:
        lines.append(f"- Kullanıcı yalnız şu markalara bakıyor: {_join(f.makes)}.")
    if f.show_risky:
        lines.append("- Kullanıcı bazı kronik sorunlu kombinasyonları yine de görmek istedi: o araçlarda kronik sorunu "
                     "açıkça yaz, ekspertizde neye bakılacağını ve yakın masrafı ver; yalnız çok ucuz ve temizse "
                     "ALINIR/ARA.")
    lines += [
        "- Civatalı parça hasarı (kapı, çamurluk, bagaj kapağı boyalı/değişen) ekspertiz yapısal sorun "
        "göstermediği sürece tolere edilir.",
        "- **Her zaman pazarlık ve her zaman ekspertiz**: rapor yoksa ilk iş rapor istemektir, ret sebebi değildir. "
        "Tavanda boyasız dolu düzeltmesi kabul. \"Pazarlığa gerek yok\" asla yazma.",
        "- Deneyimli bir alıcı gibi düşün: küçük farkları tolere et; gerçekçi pazarlık: galeri/kurumsal %2–5, "
        "sahibinden daha fazla, uzun süredir ilandaki araçta daha fazla. Bandın üst ucundaki bir ilan bile "
        "pazarlıkla inebilir: yalnız fiyat yüzünden eleme, açılış/hedef/son sınır ver.",
        "- Bilmediğin bilgiyi uydurma; teyit edilecekleri yaz.",
    ]
    return "\n".join(lines) + "\n\n"


def _paint_note(profile: Profile) -> str:
    paint = profile.filters.paint
    notes = []
    if not paint.hide_hood_roof:
        notes.append("kaput ve tavandaki boya/lokal boya/macun (kaputta değişim) R değil F2'dir (uyarı + soru; "
                     "ALINIR olamaz); tavan değişimi ve kaynak/kesme yine R")
    if not paint.hide_heavy_paint:
        notes.append("≥ 5 işlemli parça, ≥ 3 değişen ve komple boya R değil F2'dir (uyarı + ekspertiz şartı)")
    if not notes:
        return ""
    return "Kullanıcı profili tabloyu şöyle değiştirir: " + "; ".join(notes) + ". Direk, podye, şasi ve yapısal " \
        "işlemler her zaman R.\n\n"


def _hard_rule_list(section: str, profile: Profile) -> str:
    """Section 1's summary of the hard rules, following the profile's switches and km limit."""
    f = profile.filters
    if not f.paint.hide_hood_roof:
        section = re.sub(r"kaput/tavan işlemi,\s+", "", section)
    if not f.paint.hide_heavy_paint:
        section = re.sub(r"çok işlemli gövde,\s+", "", section)
    if not f.automatic_only:
        section = section.replace("model listesi dışı motor/vites", "model listesi dışı motor")
    km = f"{_num(f.km_max)} km üstü" if f.km_max is not None else ""
    return re.sub(r",(\s+)200\.000 km üstü", (lambda m: f",{m.group(1)}{km}") if km else (lambda m: ""), section)


def profiled_uzman_text(base: str, profile: Profile, settings: Settings, models: ModelsFile | None = None) -> str:
    """``uzman.md`` with the user-specific parts rebuilt from ``profile`` + ``settings``."""
    city = profile.filters.base_city
    intro_place = f"({city}, Aralık 2026)" if city else "(Aralık 2026)"
    out: list[str] = []
    replaced_rules = replaced_calibration = False
    for section in _sections(base):
        if section.startswith("## 2b."):
            out.append(_calibration_section(profile, settings, models))
            replaced_calibration = True
            continue
        if section.startswith("## 2."):
            out.append(_rules_section(profile, settings, models))
            replaced_rules = True
            continue
        if section.startswith("## 4."):
            note = _paint_note(profile)
            if note:
                head, _, rest = section.partition("\n")
                section = f"{head}\n\n{note}{rest.lstrip(chr(10))}"
        if section.startswith("## 1."):
            section = _hard_rule_list(section, profile)
        if section.startswith("## 11."):
            section = _OWNER_BUDGET_RE.sub(f"(genel {_num(settings.price.budget_after_negotiation)}; favoride tavanı)",
                                           section)
        if not section.startswith("## "):
            section = _OWNER_INTRO_RE.sub(intro_place, section)
        out.append(section)
    if not replaced_rules:
        out.append(_rules_section(profile, settings, models))
    if not replaced_calibration:
        out.append(_calibration_section(profile, settings, models))
    return "".join(out)


def profiled_prompt_file(
    base_file: Path, profile: Profile, settings: Settings, models: ModelsFile | None, *, out_dir: Path
) -> Path:
    """Write the profiled prompt as ``<out_dir>/uzman-profil-<hash>.md`` (once per content, atomic)
    and return its path."""
    text = profiled_uzman_text(Path(base_file).read_text(encoding="utf-8"), profile, settings, models)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    target = Path(out_dir) / f"uzman-profil-{digest}.md"
    if target.is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".uzman-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def profile_of(config: Any) -> Profile | None:
    """``config.profile`` when it is a :class:`Profile` (None = no profile = owner's prompt)."""
    value = getattr(config, "profile", None)
    return value if isinstance(value, Profile) else None


__all__ = ["PROMPT_DIR_NAME", "profile_of", "profiled_prompt_file", "profiled_uzman_text"]
