# Kelepir

**Açık kaynak ikinci el araç radarı:** 2. elde fırsatları yakalar, riskli arabaları gerekçesiyle ayıklar.

## ⬇ İndir

| | |
|---|---|
| **Windows** | **[Kelepir-Kurulum-Windows.exe](https://github.com/Hazer8382/Kelepir/releases/latest/download/Kelepir-Kurulum-Windows.exe)** → çift tıkla → İleri → Kur. İlk açılışta kurulum sihirbazı tarayıcıda açılır. |
| **Linux (Docker, sunucu)** | `curl -fsSLO https://github.com/Hazer8382/Kelepir/releases/latest/download/kelepir-kur.sh && sudo bash kelepir-kur.sh` |
| **Tüm sürümler** | [Releases](https://github.com/Hazer8382/Kelepir/releases) |

> Windows "Kişisel bilgisayarınız korundu" derse: **Ek bilgi → Yine de çalıştır** (kurulum dosyası
> imzasız olduğu için çıkan standart uyarı).

## ⚠️ Başlamadan önce bil

- **Sistem hata yapabilir.** Kararlar bir öneridir, garanti değildir. Bir ilan yanlış okunabilir, iyi
  bir araç kaçabilir ya da sorunlu bir araç "ALINIR" görünebilir. Aracı **mutlaka kendin gör ve
  bağımsız ekspertize götür.**
- **Asıl gücü yapay zekâ bağlayınca çıkar.** Yapay zekâ kapalıyken uygulama yalnız ilan metnindeki
  kurallara bakar (model listesi, fiyat, vites, ağır hasar, LPG...). Bir yapay zekâ sağlayıcısı
  bağlarsan (Claude, ChatGPT/OpenAI ya da Gemini; kurulum sihirbazında anahtarını girip test edersin):
  - **ekspertiz raporunu ve ekran görüntülerini okur:** hangi parça boyalı, hangisi değişen, kaç
    mikron; ~250 µm üstü boya, **400 µm üstü macun ihtimali**, 800 µm civarı ağır macun. Yani satıcının
    "lokal boya" dediği **macunlu kapıyı** yakalamaya çalışır 😄
  - tramer tutarını, kaput/tavan/direk işlemlerini, ilan metnindeki çelişkileri ve dolandırıcılık
    işaretlerini (kapora isteği, "yurt dışındayım" vb.) birlikte değerlendirir;
  - o model/motor/şanzımanın kronik sorunlarını ve geri çağırmalarını araştırır, piyasaya göre fiyatı
    yorumlar, pazarlık hedefi ve satıcıya sorulacak soruları yazar.
- Yapay zekâ da yanılabilir (yanlış okunan bir rakam, bulanık bir fotoğraf). Kesin kuralları hiçbir
  zaman delemez; ama son kararı yine **sen ve ekspertiz** verirsiniz.
- API sağlayıcıları her analizi ücretlendirir. Günlük otomatik analiz sınırı vardır (varsayılan 20);
  sağlayıcının sitesinde aylık harcama sınırı da koy.

Bilgisayarında çalışan, ikinci el araç ilanlarını **senin ölçülerine göre** değerlendiren yerel bir
araç. sahibinden.com ve arabam.com'da **kendi tarayıcında gördüğün** ilanları alır, kesin kurallara
uymayanları gerekçesiyle gizler, geri kalanlar için hızlı bir karar ve (istersen) yapay zekâ ile derin
bir analiz üretir.

> Uygulama sahibinden.com ve arabam.com'a **hiçbir zaman kendisi istek göndermez**. İlanlar yalnız
> senin Chrome'undaki **Gözcü** eklentisinden, yüklediğin dosyalardan (ekran görüntüsü, PDF, metin) ve
> isteğe bağlı e-posta uyarılarından gelir. Ayrıntı: [DISCLAIMER.md](DISCLAIMER.md).

Yalnız Türkiye ikinci el otomobil piyasası için yazılmıştır; arayüz Türkçedir.

<!-- TODO: ekran görüntüleri docs/img/ altına eklenecek (panel, ilan detayı, Elenenler, kurulum sihirbazı). -->
_Ekran görüntüleri yakında (`docs/img/`)._

## Nasıl çalışır

Her ilan sırayla şu adımlardan geçer:

1. **Model listesi** (`config/models.yaml`): listede olmayan marka/model/motor/şanzıman gizlenir.
   Kronik sorunu bilinen kombinasyonlar ("riskli") varsayılan olarak gizlenir; sihirbazda ya da
   Ayarlar'da tek tek açılabilir (uyarıyla gösterilir).
2. **Fiyat aralığı:** yalnız senin seçtiğin aralıktaki ilanlar değerlendirilir.
3. **Gerçek otomatik vites** (isteğe bağlı): tek kavramalı robotize şanzıman manuel sayılır.
4. **Kesin eleme kuralları:** ağır hasar kaydı, LPG, taksi/ticari geçmiş, sel/yangın kaydı, dolandırıcılık
   şüphesi; boya/değişen kuralları (kaput/tavan, direk, podye/şasi, kesme-kaynak). Direk/şasi işlemi her
   zaman gizlenir; kaput/tavan ve çok boyalı araçlar için "gizle" ya da "yalnız uyar" seçilebilir.
5. **Değerlendirme:** km, boya mikronu, tramer, piyasaya göre fiyat (benzer ilanların istenen fiyatı),
   pazarlık sonrası bütçeye sığma olasılığı. Kesin kurallardan geçen her ilanın kararını, açıksa,
   **yapay zekâ** verir; yapay zekâ kesin bir kuralı hiçbir zaman delemez, gizlenen bir aracı gösteremez.

**Fiyat tek başına bir ilanı gizlemez.** Fiyat aralığının içindeki pahalı bir ilan gizlenmez,
gerekçesiyle ❌ ALINMAZ olarak görünür. Düşük fiyat hiçbir zaman eleme nedeni değildir.

Kararlar: ⭐ **FIRSAT** · ✅ **ALINIR** · 📞 **ARA** (ara, teklif ver) · ⚠️ **RİSKLİ AMA UCUZ** ·
❌ **ALINMAZ** · ⏳ **İnceleniyor** (yalnız arama satırından bilinen ilan; ilan sayfası okunana kadar karar
yok). Gizlenen ilanlar **Elenenler** sayfasında nedeniyle durur.

## Özellikler

- **Yerel web paneli** (<http://127.0.0.1:8765>): son kararlar, ilan detayı (rapor, fotoğraflar, ilan
  bağlantısı), Yeni analiz (ekran görüntüsü, PDF, metin, bağlantı), Aranacaklar, Takip, Elenenler, Durum,
  Ayarlar. Telefon ekranında da kullanılabilir.
- **İlk kurulum sihirbazı** (`/kurulum`, ya da terminalde `python -m kelepir kurulum`): mod, yapay zekâ
  sağlayıcısı, veri klasörü, platformlar, fiyat/bütçe/yıl/km, markalar ve favoriler, riskli
  kombinasyonlar, boya kuralları, Gözcü eşleştirme, zamanlama, Telegram. Her şey sonra Ayarlar'dan
  değiştirilebilir.
- **Gözcü Chrome eklentisi:** açık ilanı ya da arama sonuçları sayfasını tek tıkla gönderir; Gözcü
  modunda senin seçtiğin arama sekmelerini sabit aralıkla, yalnız etkin saatlerde yeniler.
- **Pazarlık:** her ⭐/✅/📞 kararında açılış teklifi (🤝 Teklif) ve hedef fiyat.
- **Seçilebilir yapay zekâ:** kapalı, Claude Code (`claude` programı), Anthropic, OpenAI, Google Gemini.
- **Telegram** (isteğe bağlı): yalnız gerçek fırsatlar kart olarak gelir.
- Gece yedeği, tek veri klasörü, SQLite veritabanı.

Varsayılan ayarlar genel tutulmuştur: **referans şehir yok**, fiyat aralığı **500.000–2.000.000 TL**,
**bütçe yok**, **favori yok**. Bunları kurulum sihirbazı ya da Ayarlar senin profiline (`profile.yaml`)
yazar.

## Kurulum

Ayrıntılı rehber: [docs/kurulum/README-kurulum.md](docs/kurulum/README-kurulum.md).

### Windows: kurulum dosyası (Setup.exe)

**İndir:** [Releases](https://github.com/Hazer8382/Kelepir/releases/latest) sayfasından `KelepirRadar-Setup-<sürüm>.exe`. Kurulum dosyası Python 3.12'yi kendi içinde taşır; yönetici yetkisi gerekmez.
Uygulama `%LOCALAPPDATA%\KelepirRadar` klasörüne kurulur, veri klasörünü kurulumda seçersin (varsayılan
`Belgeler\KelepirRadar`, en az 2 GB boş yer). İlk açılışta tarayıcıda kurulum sihirbazı açılır.

Kurulum dosyasını kendin derlemek için ([Inno Setup 6](https://jrsoftware.org/isinfo.php) gerekir):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\installer\build-installer.ps1
# çıktı: dist\KelepirRadar-Setup-<sürüm>.exe
```

### Windows: betikle (kaynak koddan)

```powershell
git clone https://github.com/Hazer8382/Kelepir.git C:\Kelepir\kelepir-radar
```

Sonra `deploy\install\windows\kur.cmd` dosyasına çift tıkla (ya da
`powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\kur.ps1`). Betik Python
3.12'yi bulur (yoksa winget ile kurmayı önerir), `.venv` oluşturur, paketleri kurar, masaüstü kısayolu
ekler, istersen oturum açılınca otomatik başlatmayı kurar ve sihirbazı açar. Seçenekler: `-Autostart`,
`-NoAutostart`, `-NoShortcut`, `-NoStart`, `-Yes`, `-Port 8766`.

### Linux: Docker (sunucu modu)

```bash
sudo git clone https://github.com/Hazer8382/Kelepir.git /opt/kelepir-radar
cd /opt/kelepir-radar
sudo bash deploy/install/linux/kur.sh          # --yes --data /opt/kelepir-veri --port 8765
```

`kur.sh` veri klasörünü ve **panel parolasını** (en az 16 karakter; boş bırakılırsa üretilir) sorar,
`deploy/install/linux/docker-compose.yml` ile imajı derleyip başlatır ve sihirbaz adresini yazar
(ör. `http://192.168.1.20:8765/kurulum`). Sunucu modunda panel yerel ağa açıktır, parola zorunludur.
Paneli internete açma; uzaktan erişim için bir VPN (ör. Tailscale) kullan. Docker imajında `claude`
programı yoktur: yapay zekâ için bir API sağlayıcısı seç. Docker'sız systemd kurulumu: kurulum rehberi,
bölüm 4.

## Gözcü eklentisi

1. Chrome'da `chrome://extensions` → sağ üstte **Geliştirici modu** → **Paketlenmemiş öğe yükle** →
   uygulama klasöründeki `extension` klasörünü seç (Setup.exe kurulumunda Başlat menüsündeki "Gözcü
   eklentisi klasörü").
2. Eklentiyi araç çubuğuna sabitle.
3. Eklenti penceresi → **Uygulama bağlantısı**: **Uygulama adresi** (`http://127.0.0.1:8765`, sunucu
   modunda ör. `http://192.168.1.20:8765`) ve sihirbazın/Ayarlar'ın gösterdiği **Eşleşme kodu** →
   **Bağlantıyı test et** → Chrome yalnız o adres için izin sorar → **İzin ver**.

Bağlantı yoksa eklenti gönderimleri `İndirilenler\Kelepir\gelen\` klasörüne kaydeder; uygulama bu
klasörü izler.

- **Tek tıkla gönderme** (Alt+Shift+K): sayfa yazısı, ekran görüntüleri, ilanın fotoğrafları, ekspertiz
  PDF'i. Arama sonuçları sayfasında her ilan bir satır olur.
- **Gözcü modu** (isteğe bağlı): yalnız sahibinden ve arabam'da, senin "Bu sekmeyi izle" dediğin arama
  sekmelerini sabit aralıkla (varsayılan 20 dk) ve etkin saatlerde yeniler; model listene uyan yeni
  ilanlardan sınırlı sayıda olanı aynı sekmede açıp okur (yenilemede en çok 3, site başına saatte en
  çok 8, aralarında en az 20 sn). Hiçbir düğmeye tıklamaz, yazı yazmaz; doğrulama/robot sorusu/giriş
  sayfası çıkarsa durur ve seni bekler. Ayrı bir bilgisayardaki ya da sanal makinedeki Chrome önerilir.

Ayrıntı: [extension/README.md](extension/README.md), [docs/kurulum/06-eklenti.md](docs/kurulum/06-eklenti.md),
[docs/kurulum/07-gozcu.md](docs/kurulum/07-gozcu.md).

## Yapay zekâ sağlayıcıları

| Seçenek | Açıklama |
|---|---|
| Kapalı (`none`) | Yalnız kurallar. Ekran görüntüleri okunamaz; ilan metnini ya da eklentiyi kullan. |
| Claude Code (`claude_cli`) | Bilgisayarda kurulu `claude` programının kendi oturumu. Program bulunamazsa seçilemez. |
| Anthropic / OpenAI / Gemini | Resmi SDK'larla, kendi API anahtarınla. Sihirbazda **Anahtarı test et**. |

- API anahtarları, Telegram bilgileri, panel parolası ve eşleşme kodu **yalnız** veri klasöründeki
  `secrets.yaml` dosyasında durur (varsayılan `data/secrets.yaml`; örnek: `config/secrets.example.yaml`).
  Git'e girmez, kayıtlara yazılmaz.
- Web araştırması yalnız sağlayıcının kendi arama aracıyla yapılır; ilan sitelerine giden bir sayfa açma
  aracı hiç etkinleştirilmez (Anthropic ve OpenAI'de ilan siteleri engelli alan adı listesindedir).
- **Maliyet:** API sağlayıcıları her analizi ücretlendirir. Günlük otomatik analiz sınırı (varsayılan
  20) vardır; sağlayıcının sitesinde aylık harcama sınırı da koy.

## Gizlilik

- Bütün veriler **yerelde**, veri klasöründe durur (varsayılan `data/`): veritabanı (`kelepir.db`),
  analizler, araç fotoğrafları, yedekler, kayıtlar, `profile.yaml`, `secrets.yaml`.
- İlan verisi yalnız şuralara gider: **seçtiğin yapay zekâ sağlayıcısı** (analiz için) ve isteğe bağlı
  **Telegram** botun. Başka hiçbir yere gönderilmez; telemetri yoktur.
- Satıcı adı, telefon numarası gibi kişisel bilgiler ilan alınırken atılır; şasi numarası maskelenir.
  Yalnız aracın fotoğrafları saklanır. Ham sayfa kopyaları 14 gün sonra silinir.
- Uygulamanın kendi yaptığı bağlantılar yalnız okumak içindir: izin veren birkaç kurumsal ikinci el sitesi
  (`config/settings.yaml` → `sources`, tek tek kapatılabilir), TSB kasko değer listesi, isteğe bağlı
  e-posta (IMAP) ve Telegram. `secrets.yaml`'a bir healthchecks adresi yazarsan uygulama oraya yalnız
  "çalışıyorum" sinyali gönderir (ilan verisi yok).

## Sınırlar

- **Yalnız Türkiye** ikinci el otomobil piyasası; Türkçe ilan metinleri ve Türk ekspertiz biçimleri.
- **Model kataloğu görüşe dayalıdır:** `config/models.yaml` hangi marka/model/motor/şanzımanın
  listede olduğunu ve hangilerinin "riskli" sayıldığını belirler. Kendi bilgine göre düzenle.
- **Değerleme sezgiseldir:** "piyasa" benzer ilanların istenen fiyatından tahmin edilir; resmi bir
  ekspertiz ya da fiyat garantisi değildir.
- Yapay zekâ çıktısı yanlış olabilir. Hiçbir karar garanti değildir; aracı mutlaka kendin gör, ekspertize
  götür.
- Site sayfalarının yapısı değişirse eklentinin okuma kodu güncelleme gerektirebilir.

## Komut satırı

`python -m kelepir <komut>` (Windows: `.\.venv\Scripts\python.exe -m kelepir <komut>`):

| Komut | Ne yapar |
|---|---|
| `panel` | Web paneli, zamanlayıcı ve izleyicileri başlatır (varsayılan `http://127.0.0.1:8765`) |
| `kurulum` | Kurulum sihirbazının terminal sürümü (tarayıcıdaki `/kurulum` ile aynı sorular) |
| `durum` | Sistem durumunu gösterir |
| `analiz` | Bir ilanı dosya / metin / link ile analiz eder |
| `kaynak-tara` | Bir kurumsal kaynağı şimdi tarar |
| `stok-degerlendir` | Kayıtlı kurumsal ilanları sessizce değerlendirir (bildirim ve AI yok) |
| `tsb-import` | TSB kasko değer listesini içe aktarır |
| `test-claude` | Claude bağlantısını test eder |

## Testler

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

Linux/macOS: `python3.12 -m venv .venv`, `.venv/bin/python -m pip install -r requirements.txt`,
`.venv/bin/python -m pytest -q`. Testler gerçek `data/` klasörüne dokunmaz ve ağa çıkmaz
(`@pytest.mark.network` testleri yalnız `KELEPIR_NETWORK_TESTS=1` ile çalışır).

Eklenti testleri (Chrome/Chromium gerekir, node gerekmez; başsız Chrome, 127.0.0.1 dışındaki her adres
engelli):

```powershell
.\.venv\Scripts\python.exe -B extension\tools\run_browser_tests.py [--chrome YOL]
```

## Belgeler ve lisans

- [DISCLAIMER.md](DISCLAIMER.md): sorumluluk reddi, sitelerin kullanım koşulları, KVKK
- [CONTRIBUTING.md](CONTRIBUTING.md): geliştirme kuralları
- [LICENSE](LICENSE): MIT
- Kurulum rehberleri: [docs/kurulum/](docs/kurulum/)

Bu proje sahibinden.com, arabam.com, TSB ya da herhangi bir otomobil markasıyla bağlantılı değildir.

