"""Test helpers for workstream E (ai). Not a test module."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

FAKES_DIR = Path(__file__).resolve().parent / "fakes"
FAKE_CLAUDE = FAKES_DIR / "fake_claude.py"


def fake_binary(
    mode: str = "success",
    *,
    record: Path | None = None,
    output: Path | None = None,
    pidfile: Path | None = None,
    sleep_s: float | None = None,
    delay_s: float | None = None,
) -> list[str]:
    """argv prefix that runs the fake claude with the venv python (binary override list)."""
    argv = [sys.executable, str(FAKE_CLAUDE), "--fake-mode", mode]
    if delay_s is not None:
        argv += ["--fake-delay", str(delay_s)]
    if record is not None:
        argv += ["--fake-record", str(record)]
    if output is not None:
        argv += ["--fake-output", str(output)]
    if pidfile is not None:
        argv += ["--fake-pidfile", str(pidfile)]
    if sleep_s is not None:
        argv += ["--fake-sleep", str(sleep_s)]
    return argv


def write_json(path: Path, data: Any) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def pid_alive(pid: int) -> bool:
    """Whether a process is still running (never sends a signal on Windows)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    status = Path(f"/proc/{pid}/status")
    if status.exists():
        for line in status.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("State:"):
                return "Z" not in line.split(":", 1)[1]
    return True


def sample_extract_output() -> dict[str, Any]:
    """A realistic EXTRACT structured_output (valid against ai/schema/extract.json)."""

    def tf(value: str | None, conf: float = 0.95) -> dict[str, Any]:
        return {"deger": value, "guven": conf}

    alanlar = {
        key: tf(None, 0.0)
        for key in (
            "marka", "seri", "model", "motor", "paket", "yil", "ilk_tescil_yili", "km", "vites", "yakit",
            "kasa_tipi", "renk", "kimden", "sehir", "ilce", "agir_hasar_kayitli", "tramer_metni",
            "ilan_tarihi", "plaka_uyruk", "motor_gucu", "motor_hacmi", "cekis", "garanti", "takas",
            "arac_durumu",
        )
    }
    alanlar.update(
        {
            "marka": tf("Toyota"),
            "seri": tf("Corolla"),
            "model": tf("1.8 Hybrid Dream"),
            "motor": tf("1.8 Hybrid"),
            "paket": tf("Dream"),
            "yil": tf("2020"),
            "km": tf("148.000"),
            "vites": tf("Otomatik"),
            "yakit": tf("Hibrit"),
            "kasa_tipi": tf("Sedan"),
            "renk": tf("Beyaz"),
            "kimden": tf("Sahibinden"),
            "sehir": tf("Konya"),
            "ilce": tf("Selçuklu"),
            "agir_hasar_kayitli": tf("Hayır"),
            "tramer_metni": tf("12.500 TL"),
            "ilan_tarihi": tf("28 Kasım 2026"),
            "plaka_uyruk": tf("Türkiye (TR) Plakalı"),
            "takas": tf("Hayır", 0.4),
        }
    )
    return {
        "gorseller": [
            {"dosya": "01.png", "sinif": "ilan_bilgi", "guven": 0.97},
            {"dosya": "02.png", "sinif": "boya_semasi", "guven": 0.93},
        ],
        "platform": {"deger": "sahibinden", "guven": 0.95},
        "ilan_no": tf("1312345678"),
        "baslik": tf("SAHİBİNDEN 2020 COROLLA HYBRID DREAM"),
        "fiyat_metni": tf("1.199.000 TL"),
        "aciklama": tf("Aracım hatasızdır, LPG yoktur. Bakımları yetkili serviste yapıldı."),
        "alanlar": alanlar,
        "hasar": [
            {"parca": "hood", "durum": "original", "mikron": 110, "kaynak": "ilan", "guven": 0.9,
             "kanit": "boya şeması", "not": None},
            {"parca": "roof", "durum": "original", "mikron": None, "kaynak": "ilan", "guven": 0.45,
             "kanit": "şema bulanık", "not": None},
            {"parca": "front_left_door", "durum": "painted", "mikron": None, "kaynak": "ilan", "guven": 0.9,
             "kanit": "boya şeması 'B'", "not": None},
            {"parca": "rear_right_fender", "durum": "gorunmuyor", "mikron": None, "kaynak": "ilan", "guven": 0.2,
             "kanit": None, "not": None},
        ],
        "hasar_ozeti": tf("1 boyalı"),
        "tramer": {
            "durum": "var",
            "toplam_tl": 12500,
            "kayitlar": [{"tutar_tl": 12500, "yil": 2023, "ay": None}],
            "parca_bazli": "gorunmuyor",
            "kaynak": "ilan",
            "guven": 0.9,
            "kanit": "Tramer: 12.500 TL",
        },
        "agir_hasar": {"durum": "hayir", "kaynak": "ilan", "guven": 0.95, "kanit": "Ağır Hasar Kayıtlı: Hayır"},
        "lpg": {"durum": "yok", "ipuclari": [], "kaynak": "ilan", "guven": 0.85, "kanit": "LPG yoktur"},
        "ekspertiz": {
            "var_mi": "gorunmuyor",
            "firma": None,
            "rapor_no": None,
            "tarih": None,
            "km": None,
            "kontrol_edilemeyen": None,
            "notlar": [],
            "guven": 0.0,
            "obd_kodlari": [],
            "lastikler": [],
        },
        "ek_bulgular": [
            {"alan": "fleet_rental", "evet_hayir": False, "metin": None, "kaynak": "ilan", "guven": 0.8,
             "kanit": "kiralık değildir"},
        ],
        "sonuc_satirlari": [],
        "uyarilar": ["Tavan bölgesi bulanık"],
    }


def sample_report_extract_output() -> dict[str, Any]:
    """An EXTRACT output of one ekspertiz report (report-only call, schema v3): report parts with
    notes, a noted 'gorunmuyor' trunk floor, tramer, heavy damage, report info, OBD and tyres."""
    out = sample_extract_output()
    for value in out["alanlar"].values():
        value.update({"deger": None, "guven": 0.0})
    out["alanlar"]["marka"] = {"deger": "Toyota", "guven": 0.95}
    out["alanlar"]["km"] = {"deger": "148.500", "guven": 0.95}
    out.update({
        "gorseller": [{"dosya": "02_ekspertiz-1_s03.png", "sinif": "ekspertiz", "guven": 0.95}],
        "platform": {"deger": "gorunmuyor", "guven": 0.0},
        "ilan_no": {"deger": None, "guven": 0.0},
        "baslik": {"deger": None, "guven": 0.0},
        "fiyat_metni": {"deger": None, "guven": 0.0},
        "aciklama": {"deger": None, "guven": 0.0},
        "hasar": [
            {"parca": "trunk_lid", "durum": "replaced", "mikron": 142, "kaynak": "ekspertiz", "guven": 0.95,
             "kanit": "rapor s.1: Bagaj kapağı: Değişen", "not": None},
            {"parca": "hood", "durum": "original", "mikron": 97, "kaynak": "ekspertiz", "guven": 0.95,
             "kanit": "rapor s.1: Motor kaputu: Orijinal", "not": None},
            {"parca": "trunk_floor", "durum": "gorunmuyor", "mikron": None, "kaynak": "ekspertiz", "guven": 0.5,
             "kanit": "rapor s.2: ARKA HAVUZ SACI ORİJİNAL", "not": "HAVUZ İÇİNDE HASAR MEVCUTTUR"},
        ],
        "hasar_ozeti": {"deger": "1 değişen", "guven": 0.9},
        "tramer": {"durum": "var", "toplam_tl": 205000, "kayitlar": [{"tutar_tl": 205000, "yil": 2023, "ay": None}],
                   "parca_bazli": "sadece_sokulur_takilir", "kaynak": "ekspertiz", "guven": 0.9,
                   "kanit": "rapor: hasar kaydı 2023 205.000 TL"},
        "agir_hasar": {"durum": "hayir", "kaynak": "ekspertiz", "guven": 0.9, "kanit": "rapor: ağır hasar yok"},
        "lpg": {"durum": "gorunmuyor", "ipuclari": [], "kaynak": "ekspertiz", "guven": 0.0, "kanit": None},
        "ekspertiz": {"var_mi": "evet", "firma": "Örnek Oto Ekspertiz", "rapor_no": "SNT-2611-030",
                      "tarih": "2026-11-25", "km": 110000, "kontrol_edilemeyen": 0,
                      "notlar": ["Motor yağına su karışması şüphesi"], "guven": 0.9,
                      "obd_kodlari": [{"kod": "P0300", "aciklama": "Ateşleme hatası"}],
                      "lastikler": [{"konum": "sol_on", "dis_mm": 6.0, "not": None}]},
        "ek_bulgular": [],
        "sonuc_satirlari": [],
        "uyarilar": [],
    })
    return out


def sample_analyze_output(*, include_invalid: bool = False) -> dict[str, Any]:
    """A realistic ANALYZE structured_output (valid against ai/schema/analyze.json unless
    ``include_invalid`` adds an entry with an unknown part, for converter robustness tests)."""

    def fact(**kw: Any) -> dict[str, Any]:
        base = {
            "alan": "note", "parca": None, "durum": None, "mikron": None, "evet_hayir": None, "lpg": None,
            "km_geri": None, "tramer_tl": None, "tramer_yil": None, "sadece_sokulur_takilir": None,
            "sayi": None, "metin": None, "kaynak": "ilan", "kanit": "ilan", "guven": 0.9,
        }
        base.update(kw)
        return base

    facts = [
        fact(alan="damage", parca="hood", durum="original", mikron=105, kaynak="ekspertiz",
             kanit="rapor s.1: motor kaputu orijinal 105 µm", guven=0.9),
        fact(alan="damage", parca="front_left_door", durum="replaced", kaynak="ekspertiz",
             kanit="rapor s.1: sol ön kapı değişen", guven=0.85),
        fact(alan="heavy_damage", evet_hayir=False, kaynak="ilan", kanit="Ağır Hasar Kayıtlı: Hayır"),
        fact(alan="lpg", lpg="none", kaynak="ilan", kanit="açıklama: LPG yoktur", guven=0.8),
        fact(alan="tramer", tramer_tl=8000, tramer_yil=2022, kaynak="ekspertiz", kanit="rapor s.2"),
        fact(alan="tramer", tramer_tl=4500, tramer_yil=2024, kaynak="ekspertiz", kanit="rapor s.2"),
        fact(alan="mechanical", metin="Ön balatalar %20", kaynak="ekspertiz", kanit="rapor s.3"),
        fact(alan="scam_signal", metin="deposit_request", kaynak="ilan", kanit="'kapora gönderin'", guven=0.7),
        fact(alan="km", sayi=148500, kaynak="ekspertiz", kanit="rapor km"),
        fact(alan="km_rollback", km_geri="inferred", kaynak="fotograf", kanit="gösterge", guven=0.4),
        fact(alan="damage", parca="podye_left", durum=None, kaynak="ekspertiz", kanit="okunamadı"),
    ]
    if include_invalid:
        facts.append(fact(alan="damage", parca="not_a_part", durum="painted", kaynak="ekspertiz", kanit="x"))
        facts.append({"alan": "heavy_damage"})
        facts.append("not a dict")
    return {
        "karar": "ARA",
        # U24 (2026-11-30 evening): the AI's short reason, 'strong' flag and details (ALINIR/ARA)
        "kisa_gerekce": "Tavan şemada bulanık; teyit edilirse fiyatı iyi. Satıcıyı ara, teklif ver.",
        "guclu": True,
        "detay": {
            "neden_deger": ["Kaput raporda orijinal", "Tramer düşük (12.500 TL)"],
            "ekspertizde_bak": ["Tavan ve sol ön kapı çevresi", "Balatalar"],
            "acilis_tl": 1_090_000,
            "hedef_tl": 1_120_000,
            "son_sinir_tl": 1_150_000,
            "saticiya_sorular": ["Tavanda işlem var mı?", "Sol ön kapı neden değişti?"],
        },
        "karar_gerekceleri": [
            {"kod": "tavan_teyit", "mesaj": "Tavan şemada bulanık; teyit edilmeli.", "parca": "roof"},
            {"kod": "Kaput Orijinal!", "mesaj": "Kaput raporda orijinal görünüyor.", "parca": None},
        ],
        "fiyat_itirazi": None,
        "olgular": facts,
        "rapor": {
            "ozet": "Fiyatı uygun, tavan teyit edilmeli.",
            "hasar_yorumu": "Sol ön kapı değişen; kaput orijinal.",
            "ekspertiz_ozeti": "Rapor 2026-11-20, kontrol edilemeyen yok.",
            "kirmizi_bayraklar": ["Kapora istendi", ""],
            "eksik_bilgiler": ["Tavan durumu"],
            "saticiya_sorular": ["Tavanda boya veya değişim var mı?"],
            "pazarlik": {
                "acilis": 1100000,
                "hedef": 1130000,
                "tavan": 1180000,
                "kozlar": ["Değişen kapı", "Aralık MTV"],
                "satici_derse": [{"satici": "Son fiyat", "cevap": "Değişen kapıyı hatırlat."}],
            },
            "senaryolar": [{"baslik": "İyi", "aciklama": "1.120.000 TL'ye anlaşma"}],
            "yakin_masraflar": [{"kalem": "Balata", "tutar_alt_tl": 3000, "tutar_ust_tl": 5000, "not": None}],
            "satis_kolayligi": {"seviye": "orta", "engeller": ["Değişen kapı"]},
            "model_arastirmasi": {
                "ozet": "Güvenilir hibrit.",
                "kronik_sorunlar": ["12V akü zayıflığı [1]"],
                "geri_cagirmalar": [],
                "fiyat_gozlemleri": ["otonomi 2020 150 bin km 1.245.000 TL [2]"],
                "kaynaklar": [
                    {"baslik": "Toyota", "url": "https://www.toyota.com.tr"},
                    {"baslik": "otonomi", "url": "https://www.otonomi.com"},
                ],
            },
        },
    }
