# Katkı rehberi

Katkılar memnuniyetle karşılanır. Kullanıcıya görünen metinler Türkçedir; kod içi adlar, yorumlar ve
docstring'ler İngilizce kalır (Python dünyasının alışkanlığı). Issue ve pull request'ler Türkçe yazılır.

## Geliştirme ortamı

Python 3.12 gerekir.

```powershell
# Windows (PowerShell)
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-deps
.\.venv\Scripts\python.exe -m pytest -q
```

```bash
# Linux / macOS
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -e . --no-deps
.venv/bin/python -m pytest -q
```

Uygulamayı çalıştır: `python -m kelepir panel` (panel: <http://127.0.0.1:8765>). Tasarım notları:
`docs/spec.md` (önce bölüm 0, 0.5 ve 1) ve `docs/contracts.md`.

## Kesin kurallar

- **sahibinden.com, arabam.com ya da alt alan adlarına (kısa bağlantı ve CDN adresleri dahil) hiçbir
  istek gönderilmez:** uygulama kodundan, testlerden, örnek veri hazırlarken, curl ile bile. Bütün HTTP
  `kelepir.net.http` (`make_client` / `make_async_client`) üzerinden geçer; bu istemci o adresler için
  `ForbiddenDomainError` fırlatır. İlan bağlantıları yalnız metin olarak çözülür.
- **Tespit atlatma yok:** CAPTCHA çözme, gizli tarayıcı, proxy, parmak izi değiştirme, rastgele bekleme ya
  da sahte kullanıcı girdisi yok. Eklenti hiçbir yere tıklamaz, yazı yazmaz, giriş yapmaz; doğrulama
  sayfası çıkınca durur.
- Yapay zekâ kesin bir kuralın kararını değiştiremez, gizlenen bir aracı gösteremez.
- **Anahtar kelime eşleştirmesi ifade tabanlıdır:** kelime sınırlarına, Türkçe eklere ve olumsuzluğa
  bakar ("ağır hasar kaydı yoktur", "LPG yok" eleme yaptırmaz). Asla ham alt dize aranmaz ("pert"
  "ekspertiz"in, "sel" "bireysel"in içinde geçer).
- **Gizli bilgiler yalnız `secrets.yaml`'da durur** (veri klasöründe; varsayılan `data/secrets.yaml`,
  git'e girmez). Kayıtlara yazılmaz, alt süreçlerin ortam değişkenlerine konmaz, commit'lenmez.
- **KVKK:** satıcı adı, telefon numarası ve benzeri kişisel bilgiler ilan alınırken atılır.

## Kod düzeni

- Python 3.12, her yerde tip ipuçları, küçük saf fonksiyonlar, pydantic v2 modelleri.
- İçe aktarmada yan etki yok: import sırasında dosya/ağ işlemi, thread ya da görev başlatma yok.
- Para `int` TL; tarih-saatler saat dilimli (Europe/Istanbul, `kelepir.core.timeutil`).
- `pathlib` kullan; Windows'a özel importlar modülün en üstünde olmaz (`sys.platform` ile koru). Her şey
  Windows'ta ve Linux'ta çalışmalı.
- Yeni bağımlılıktan kaçın; şartsa `requirements.txt`'ye sabit sürümle ekle.

## Testler

- `python -m pytest -q` geçmeli. Her davranış değişikliğine test ekle.
- Testler gerçek `data/` klasörüne ve kullanıcının İndirilenler klasörüne dokunmaz: `tmp_env`
  fixture'ını (`tests/conftest.py`) ya da geçici bir klasöre işaret eden `KELEPIR_DATA_DIR`'i kullan.
- `@pytest.mark.network` testleri yalnız `KELEPIR_NETWORK_TESTS=1` ile, `@pytest.mark.live_claude`
  testleri yalnız `KELEPIR_LIVE_CLAUDE=1` ile çalışır. Başka hiçbir durumda gerçek bir yapay zekâ API'si
  ya da gerçek `claude` programı çağrılmaz.
- **Örnek veriler uydurma olmalı.** Gerçek kişisel veri yok: gerçek satıcı adı, telefon, plaka, şasi
  numarası, adres, e-posta ya da gerçek ilan ekran görüntüsü yok. Örnekleri elle hazırla.
- Eklenti testleri (Chrome/Chromium gerekir, node gerekmez; başsız Chrome, 127.0.0.1 dışındaki her adres
  engelli):

  ```powershell
  .\.venv\Scripts\python.exe -B extension\tools\run_browser_tests.py [--chrome YOL]
  ```

  `config/models.yaml` ya da `config/settings.yaml`'daki fiyat aralığı değişince eklentinin yerleşik
  model listesini yeniden üret: `python -B extension/tools/make_whitelist.py` (`--check` denetler).
  `extension/` içinde `_` ile başlayan dosya/klasör olmamalı (Chrome yüklemez); `-B` bu yüzden.

## Pull request'ler

- Değişiklikleri odaklı tut; neyi değiştirdiğini ve nasıl test ettiğini yaz.
- Issue, pull request ya da commit'lere kişisel veri, token ya da gerçek ilan ekran görüntüsü koyma.
