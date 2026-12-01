# Katkı rehberi

Katkılarınız memnuniyetle karşılanır. Kullanıcıya görünen metinler Türkçedir; kod içi adlar, yorumlar ve
docstring'ler İngilizce kalır (Python ekosistemindeki yaygın uygulama). Issue ve pull request'ler Türkçe yazılır.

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

Uygulamayı çalıştırmak için: `python -m kelepir panel` (panel: <http://127.0.0.1:8765>). Tasarım notları:
`docs/spec.md` (önce bölüm 0, 0.5 ve 1) ve `docs/contracts.md`.

## Kesin kurallar

- **sahibinden.com, arabam.com ya da bunların alt alan adlarına (kısa bağlantı ve CDN adresleri dahil) hiçbir
  istek gönderilmez:** ne uygulama kodundan ne testlerden ne de örnek veri hazırlanırken; curl ile bile. Tüm HTTP
  istekleri `kelepir.net.http` (`make_client` / `make_async_client`) üzerinden geçer; bu istemci söz konusu adresler için
  `ForbiddenDomainError` fırlatır. İlan bağlantıları yalnızca metin olarak çözümlenir.
- **Tespit atlatma yoktur:** CAPTCHA çözme, gizli tarayıcı, proxy, parmak izi değiştirme, rastgele bekleme ya
  da sahte kullanıcı girdisi kullanılmaz. Eklenti hiçbir yere tıklamaz, metin yazmaz, giriş yapmaz; doğrulama
  sayfası çıktığında durur.
- Yapay zekâ kesin bir kuralın kararını değiştiremez ve gizlenen bir aracı gösteremez.
- **Anahtar kelime eşleştirmesi ifade tabanlıdır:** kelime sınırlarını, Türkçe ekleri ve olumsuzluğu
  dikkate alır ("ağır hasar kaydı yoktur", "LPG yok" ifadeleri eleme nedeni olmaz). Hiçbir zaman ham alt dize aranmaz ("pert"
  "ekspertiz" kelimesinin, "sel" "bireysel" kelimesinin içinde geçer).
- **Gizli bilgiler yalnızca `secrets.yaml` dosyasında tutulur** (veri klasöründe; varsayılan `data/secrets.yaml`,
  git deposuna eklenmez). Kayıtlara yazılmaz, alt süreçlerin ortam değişkenlerine aktarılmaz, commit'lenmez.
- **KVKK:** satıcı adı, telefon numarası ve benzeri kişisel bilgiler ilan alınırken silinir.

## Kod düzeni

- Python 3.12, her yerde tip ipuçları, küçük ve saf fonksiyonlar, pydantic v2 modelleri.
- İçe aktarmada yan etki olmamalıdır: import sırasında dosya/ağ işlemi yapılmaz, thread ya da görev başlatılmaz.
- Para `int` TL olarak tutulur; tarih-saatler saat dilimi bilgisi içerir (Europe/Istanbul, `kelepir.core.timeutil`).
- `pathlib` kullanın; Windows'a özgü import'lar modülün en üstünde yer almaz (`sys.platform` ile korunur). Her şey
  hem Windows'ta hem Linux'ta çalışmalıdır.
- Yeni bağımlılık eklemekten kaçının; zorunluysa `requirements.txt` dosyasına sabit sürümle ekleyin.

## Testler

- `python -m pytest -q` başarıyla tamamlanmalıdır. Her davranış değişikliği için test ekleyin.
- Testler gerçek `data/` klasörüne ve kullanıcının İndirilenler klasörüne dokunmaz: `tmp_env`
  fixture'ını (`tests/conftest.py`) ya da geçici bir klasörü gösteren `KELEPIR_DATA_DIR` değişkenini kullanın.
- `@pytest.mark.network` testleri yalnızca `KELEPIR_NETWORK_TESTS=1` ile, `@pytest.mark.live_claude`
  testleri yalnızca `KELEPIR_LIVE_CLAUDE=1` ile çalışır. Bunun dışındaki hiçbir durumda gerçek bir yapay zekâ API'si
  ya da gerçek `claude` programı çağrılmaz.
- **Örnek veriler kurgusal olmalıdır.** Gerçek kişisel veri kullanılmaz: gerçek satıcı adı, telefon, plaka, şasi
  numarası, adres, e-posta ya da gerçek ilan ekran görüntüsü bulunmamalıdır. Örnekleri elle hazırlayın.
- Eklenti testleri (Chrome/Chromium gerekir, node gerekmez; başsız Chrome kullanılır, 127.0.0.1 dışındaki tüm adresler
  engellenir):

  ```powershell
  .\.venv\Scripts\python.exe -B extension\tools\run_browser_tests.py [--chrome YOL]
  ```

  `config/models.yaml` ya da `config/settings.yaml` dosyasındaki fiyat aralığı değiştiğinde eklentinin yerleşik
  model listesini yeniden üretin: `python -B extension/tools/make_whitelist.py` (`--check` güncelliği denetler).
  `extension/` içinde `_` ile başlayan dosya/klasör bulunmamalıdır (Chrome bu durumda eklentiyi yüklemez); `-B` bayrağı bu yüzden kullanılır.

## Pull request'ler

- Değişiklikleri odaklı tutun; neyi değiştirdiğinizi ve nasıl test ettiğinizi açıklayın.
- Issue, pull request ya da commit'lere kişisel veri, token ya da gerçek ilan ekran görüntüsü eklemeyin.
