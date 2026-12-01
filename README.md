# Kelepir

Açık kaynak ikinci el araç değerlendirme sistemi. İkinci el piyasasındaki fırsatları öne çıkarır,
riskli araçları gerekçesiyle ayıklar.

## İndirme

| Platform | Kurulum |
|---|---|
| **Windows** | **[Kelepir-Kurulum-Windows.exe](https://github.com/Hazer8382/Kelepir/releases/latest/download/Kelepir-Kurulum-Windows.exe)** dosyasını indirip çalıştırın ve kurulum adımlarını izleyin. İlk açılışta kurulum sihirbazı tarayıcıda açılır. |
| **Linux (Docker, sunucu)** | `curl -fsSLO https://github.com/Hazer8382/Kelepir/releases/latest/download/kelepir-kur.sh && sudo bash kelepir-kur.sh` |
| **Tüm sürümler** | [Releases](https://github.com/Hazer8382/Kelepir/releases) |

> Windows "Windows kişisel bilgisayarınızı korudu" uyarısı gösterirse **Ek bilgi → Yine de çalıştır**
> seçeneğini kullanın. Bu uyarı, kurulum dosyası dijital olarak imzalanmadığı için gösterilir.

## Önemli bilgiler

- **Sistem hata yapabilir.** Verilen kararlar öneri niteliğindedir ve hiçbir garanti içermez. Bir ilan
  yanlış okunabilir, uygun bir araç gözden kaçabilir ya da sorunlu bir araç "ALINIR" olarak
  değerlendirilebilir. Satın almadan önce aracı mutlaka yerinde görmeniz ve bağımsız bir ekspertize
  götürmeniz gerekir.
- **Ayrıntılı analiz için bir yapay zekâ sağlayıcısı bağlanmalıdır.** Yapay zekâ kapalıyken uygulama
  yalnızca ilan metnindeki kuralları uygular (model listesi, fiyat, vites, ağır hasar kaydı, LPG vb.).
  Kurulum sihirbazında Claude, OpenAI (ChatGPT) ya da Google Gemini için API anahtarınızı girip test
  edebilirsiniz. Yapay zekâ bağlandığında sistem:
  - ekspertiz raporlarını ve ekran görüntülerini okur; boyalı ve değişen parçaları ve boya kalınlığı
    değerlerini değerlendirir. Yaklaşık 250 µm üzeri boya, 400 µm üzeri macun ihtimali, 800 µm civarı
    yoğun macun olarak yorumlanır. Böylece ilanda "lokal boya" olarak belirtilen macunlu parçaların
    tespit edilmesi amaçlanır;
  - tramer tutarını, kaput, tavan ve direk işlemlerini, ilan metnindeki çelişkileri ve dolandırıcılık
    belirtilerini (kapora talebi, "yurt dışındayım" gibi ifadeler) birlikte değerlendirir;
  - ilgili model, motor ve şanzımanın bilinen kronik sorunlarını ve geri çağırmalarını araştırır, fiyatı
    piyasaya göre yorumlar, pazarlık hedefi ve satıcıya sorulacak soruları hazırlar.
- Yapay zekâ da hata yapabilir (yanlış okunan bir değer, net olmayan bir fotoğraf gibi). Kesin eleme
  kurallarını hiçbir koşulda aşamaz; son karar her zaman kullanıcıya ve ekspertize aittir.
- API sağlayıcıları her analizi ücretlendirir. Günlük otomatik analiz sınırı bulunur (varsayılan 20).
  Sağlayıcının sitesinde aylık harcama sınırı tanımlamanız önerilir.

## Genel bakış

Kelepir, kullanıcının bilgisayarında (ya da kendi sunucusunda) çalışan ve ikinci el araç ilanlarını
kullanıcının belirlediği ölçütlere göre değerlendiren bir uygulamadır. sahibinden.com ve arabam.com'da
**kullanıcının kendi tarayıcısında görüntülediği** ilanları alır, kesin kurallara uymayanları
gerekçesiyle gizler, diğerleri için hızlı bir karar ve isteğe bağlı olarak yapay zekâ destekli ayrıntılı
bir analiz üretir.

> Uygulama sahibinden.com ve arabam.com'a **hiçbir zaman kendisi istek göndermez**. İlanlar yalnızca
> kullanıcının Chrome tarayıcısındaki **Gözcü** eklentisinden, yüklenen dosyalardan (ekran görüntüsü,
> PDF, metin) ve isteğe bağlı e-posta bildirimlerinden gelir. Ayrıntılar: [DISCLAIMER.md](DISCLAIMER.md).

Uygulama Türkiye ikinci el otomobil piyasası için geliştirilmiştir; arayüzü Türkçedir.

## Nasıl çalışır

Her ilan sırasıyla şu adımlardan geçer:

1. **Model listesi** (`config/models.yaml`): listede bulunmayan marka, model, motor ve şanzıman
   kombinasyonları gizlenir. Kronik sorunları bilinen kombinasyonlar ("riskli") varsayılan olarak
   gizlenir; sihirbazda ya da Ayarlar sayfasında tek tek açılabilir (uyarıyla gösterilir).
2. **Fiyat aralığı:** yalnızca kullanıcının belirlediği aralıktaki ilanlar değerlendirilir.
3. **Gerçek otomatik vites** (isteğe bağlı): tek kavramalı robotize şanzımanlar manuel sayılır.
4. **Kesin eleme kuralları:** ağır hasar kaydı, LPG, taksi veya ticari kullanım geçmişi, sel veya yangın
   kaydı, dolandırıcılık şüphesi; boya ve değişen kuralları (kaput, tavan, direk, podye, şasi,
   kesme-kaynak). Direk ve şasi işlemi her zaman gizlenir; kaput, tavan ve çok sayıda boyalı parça için
   "gizle" ya da "yalnızca uyar" seçilebilir.
5. **Değerlendirme:** kilometre, boya kalınlığı, tramer, piyasaya göre fiyat (benzer ilanların istenen
   fiyatı) ve pazarlık sonrasında bütçeye uyma olasılığı. Kesin kurallardan geçen ilanların kararını,
   etkinse, **yapay zekâ** verir; yapay zekâ kesin bir kuralı aşamaz ve gizlenen bir aracı gösteremez.

**Fiyat tek başına bir ilanı gizlemez.** Fiyat aralığı içindeki pahalı bir ilan gizlenmez, gerekçesiyle
birlikte ALINMAZ olarak gösterilir. Düşük fiyat hiçbir zaman eleme nedeni değildir.

Karar türleri: **FIRSAT**, **ALINIR**, **ARA** (satıcıyla görüşülmesi ve teklif verilmesi önerilir),
**RİSKLİ AMA UCUZ**, **ALINMAZ** ve **İnceleniyor** (yalnızca arama sonucundan bilinen ilan; ilan sayfası
okunana kadar karar verilmez). Gizlenen ilanlar gerekçeleriyle birlikte **Elenenler** sayfasında listelenir.

## Özellikler

- **Yerel web paneli** (<http://127.0.0.1:8765>): son kararlar, ilan ayrıntısı (rapor, fotoğraflar, ilan
  bağlantısı), yeni analiz (ekran görüntüsü, PDF, metin, bağlantı), Aranacaklar, Takip, Elenenler, Durum
  ve Ayarlar sayfaları. Mobil ekranlarda da kullanılabilir.
- **İlk kurulum sihirbazı** (`/kurulum` ya da terminalde `python -m kelepir kurulum`): çalışma modu,
  yapay zekâ sağlayıcısı, veri klasörü, platformlar, fiyat, bütçe, yıl ve kilometre sınırları, markalar
  ve favoriler, riskli kombinasyonlar, boya kuralları, Gözcü eşleştirmesi, zamanlama ve Telegram. Tüm
  ayarlar daha sonra Ayarlar sayfasından değiştirilebilir.
- **Gözcü Chrome eklentisi:** açık ilanı ya da arama sonuçları sayfasını tek tıklamayla uygulamaya gönderir;
  Gözcü modunda kullanıcının seçtiği arama sekmelerini belirli aralıklarla ve yalnızca etkin saatlerde
  yeniler.
- **Pazarlık desteği:** FIRSAT, ALINIR ve ARA kararlarında açılış teklifi ve hedef fiyat önerisi.
- **Seçilebilir yapay zekâ:** kapalı, Claude Code (`claude` programı), Anthropic, OpenAI, Google Gemini.
- **Telegram bildirimleri** (isteğe bağlı): yalnızca öne çıkan ilanlar kart olarak gönderilir.
- Gece yedeklemesi, tek veri klasörü, SQLite veritabanı.

Varsayılan ayarlar geneldir: **referans şehir yok**, fiyat aralığı **500.000–2.000.000 TL**, **bütçe
yok**, **favori yok**. Kurulum sihirbazı ve Ayarlar sayfası bu değerleri kullanıcı profiline
(`profile.yaml`) kaydeder.

## Kurulum

Ayrıntılı kurulum rehberi: [docs/kurulum/README-kurulum.md](docs/kurulum/README-kurulum.md).

### Windows: kurulum dosyası

[Releases](https://github.com/Hazer8382/Kelepir/releases/latest) sayfasından
`Kelepir-Kurulum-Windows.exe` dosyasını indirin. Kurulum dosyası Python 3.12'yi kendi içinde barındırır
ve yönetici yetkisi gerektirmez. Uygulama `%LOCALAPPDATA%\KelepirRadar` klasörüne kurulur; veri klasörü
kurulum sırasında seçilir (varsayılan `Belgeler\KelepirRadar`, en az 2 GB boş alan). İlk açılışta
kurulum sihirbazı tarayıcıda açılır.

Kurulum dosyasını kaynak koddan derlemek için ([Inno Setup 6](https://jrsoftware.org/isinfo.php)
gereklidir):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\installer\build-installer.ps1
# çıktı: dist\KelepirRadar-Setup-<sürüm>.exe
```

### Windows: betik ile (kaynak koddan)

```powershell
git clone https://github.com/Hazer8382/Kelepir.git C:\Kelepir\kelepir-radar
```

Ardından `deploy\install\windows\kur.cmd` dosyasını çalıştırın (ya da
`powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\kur.ps1`). Betik Python
3.12'yi bulur (bulunamazsa winget ile kurulmasını önerir), `.venv` ortamını oluşturur, paketleri kurar,
masaüstü kısayolu ekler, istenirse oturum açılışında otomatik başlatmayı ayarlar ve sihirbazı açar.
Seçenekler: `-Autostart`, `-NoAutostart`, `-NoShortcut`, `-NoStart`, `-Yes`, `-Port 8766`.

### Linux: Docker (sunucu modu)

En kolay yol, yukarıdaki İndirme bölümünde yer alan tek satırlık komuttur. Elle kurulum için:

```bash
sudo git clone https://github.com/Hazer8382/Kelepir.git /opt/kelepir-radar
cd /opt/kelepir-radar
sudo bash deploy/install/linux/kur.sh          # --yes --data /opt/kelepir-veri --port 8765
```

`kur.sh` veri klasörünü ve **panel parolasını** (en az 16 karakter; boş bırakılırsa otomatik üretilir)
sorar, `deploy/install/linux/docker-compose.yml` ile imajı derleyip başlatır ve sihirbaz adresini
gösterir (örneğin `http://192.168.1.20:8765/kurulum`). Sunucu modunda panel yerel ağa açıktır ve parola
zorunludur. Paneli internete açmayın; uzaktan erişim için bir VPN (örneğin Tailscale) kullanın. Docker
imajında `claude` programı bulunmaz; yapay zekâ için bir API sağlayıcısı seçilmelidir. Docker
kullanmadan systemd ile kurulum: kurulum rehberi, bölüm 4.

## Gözcü eklentisi

1. Chrome'da `chrome://extensions` adresini açın, sağ üstten **Geliştirici modu**nu etkinleştirin,
   **Paketlenmemiş öğe yükle** ile uygulama klasöründeki `extension` klasörünü seçin (kurulum dosyasıyla
   kurulduysa Başlat menüsündeki "Gözcü eklentisi klasörü" kısayolu).
2. Eklentiyi araç çubuğuna sabitleyin.
3. Eklenti penceresinde **Uygulama bağlantısı** bölümüne **Uygulama adresi**ni
   (`http://127.0.0.1:8765`, sunucu modunda örneğin `http://192.168.1.20:8765`) ve sihirbazın ya da
   Ayarlar sayfasının gösterdiği **Eşleşme kodu**nu girin, **Bağlantıyı test et** düğmesine tıklayın.
   Chrome yalnızca bu adres için izin ister; **İzin ver** seçeneğini onaylayın.

Bağlantı kurulmamışsa eklenti gönderimleri `İndirilenler\Kelepir\gelen\` klasörüne kaydeder; uygulama bu
klasörü izler.

- **Tek tıklamayla gönderme** (Alt+Shift+K): sayfa metni, ekran görüntüleri, ilan fotoğrafları ve ekspertiz
  PDF'i. Arama sonuçları sayfasında her ilan bir satır olarak alınır.
- **Gözcü modu** (isteğe bağlı): yalnızca sahibinden ve arabam'da, kullanıcının "Bu sekmeyi izle" ile
  seçtiği arama sekmelerini belirli aralıklarla (varsayılan 20 dakika) ve etkin saatlerde yeniler.
  Model listesine uyan yeni ilanlardan sınırlı sayıda olanı aynı sekmede açıp okur (yenileme başına en
  fazla 3, site başına saatte en fazla 8, iki sayfa arasında en az 20 saniye). Hiçbir düğmeye tıklamaz,
  metin girmez; doğrulama, robot kontrolü ya da giriş sayfası çıkarsa durur ve kullanıcıyı bekler. Ayrı
  bir bilgisayardaki ya da sanal makinedeki Chrome tarayıcısının kullanılması önerilir.

Ayrıntılar: [extension/README.md](extension/README.md), [docs/kurulum/06-eklenti.md](docs/kurulum/06-eklenti.md),
[docs/kurulum/07-gozcu.md](docs/kurulum/07-gozcu.md).

## Yapay zekâ sağlayıcıları

| Seçenek | Açıklama |
|---|---|
| Kapalı (`none`) | Yalnızca kurallar uygulanır. Ekran görüntüleri okunamaz; ilan metni ya da eklenti kullanılmalıdır. |
| Claude Code (`claude_cli`) | Bilgisayarda kurulu `claude` programının oturumu kullanılır. Program bulunamazsa seçilemez. |
| Anthropic / OpenAI / Gemini | Resmi SDK'lar ve kullanıcının kendi API anahtarı ile. Sihirbazda **Anahtarı test et** ile doğrulanır. |

- API anahtarları, Telegram bilgileri, panel parolası ve eşleşme kodu **yalnızca** veri klasöründeki
  `secrets.yaml` dosyasında saklanır (varsayılan `data/secrets.yaml`; örnek: `config/secrets.example.yaml`).
  Bu dosya Git'e eklenmez ve kayıtlara yazılmaz.
- Web araştırması yalnızca sağlayıcının kendi arama aracıyla yapılır; ilan sitelerini açabilecek bir
  sayfa açma aracı etkinleştirilmez (Anthropic ve OpenAI'de ilan siteleri engelli alan adı listesindedir).
- **Maliyet:** API sağlayıcıları her analizi ücretlendirir. Günlük otomatik analiz sınırı (varsayılan 20)
  bulunur; sağlayıcının sitesinde aylık harcama sınırı tanımlanması önerilir.

## Gizlilik

- Tüm veriler **yerel olarak**, veri klasöründe saklanır (varsayılan `data/`): veritabanı (`kelepir.db`),
  analizler, araç fotoğrafları, yedekler, kayıtlar, `profile.yaml`, `secrets.yaml`.
- İlan verileri yalnızca **seçilen yapay zekâ sağlayıcısına** (analiz için) ve isteğe bağlı olarak
  kullanıcının **Telegram** botuna gönderilir. Başka hiçbir yere gönderilmez; telemetri yoktur.
- Satıcı adı, telefon numarası gibi kişisel bilgiler ilan alınırken silinir; şasi numarası maskelenir.
  Yalnızca araç fotoğrafları saklanır. Ham sayfa kopyaları 14 gün sonra silinir.
- Uygulamanın kendi kurduğu bağlantılar yalnızca okuma amaçlıdır: izin veren birkaç kurumsal ikinci el
  sitesi (`config/settings.yaml` → `sources`, tek tek kapatılabilir), TSB kasko değer listesi, isteğe
  bağlı e-posta (IMAP) ve Telegram. `secrets.yaml` dosyasına bir healthchecks adresi eklenirse uygulama
  bu adrese yalnızca çalışma sinyali gönderir (ilan verisi içermez).

## Sınırlamalar

- Yalnızca **Türkiye** ikinci el otomobil piyasası; Türkçe ilan metinleri ve Türkiye'deki ekspertiz
  rapor biçimleri desteklenir.
- **Model kataloğu değerlendirmeye dayalıdır:** `config/models.yaml` hangi marka, model, motor ve
  şanzıman kombinasyonlarının listede yer aldığını ve hangilerinin "riskli" sayıldığını belirler;
  ihtiyaca göre düzenlenebilir.
- **Değerleme tahmine dayalıdır:** piyasa fiyatı, benzer ilanların istenen fiyatlarından tahmin edilir;
  resmi bir ekspertiz ya da fiyat garantisi değildir.
- Yapay zekâ çıktısı hatalı olabilir. Hiçbir karar garanti niteliği taşımaz; aracı mutlaka yerinde görün
  ve ekspertize götürün.
- Sitelerin sayfa yapısı değişirse eklentinin okuma kodunun güncellenmesi gerekebilir.

## Komut satırı

`python -m kelepir <komut>` (Windows: `.\.venv\Scripts\python.exe -m kelepir <komut>`):

| Komut | Açıklama |
|---|---|
| `panel` | Web panelini, zamanlayıcıyı ve izleyicileri başlatır (varsayılan `http://127.0.0.1:8765`) |
| `kurulum` | Kurulum sihirbazının terminal sürümü (tarayıcıdaki `/kurulum` ile aynı sorular) |
| `durum` | Sistem durumunu gösterir |
| `analiz` | Bir ilanı dosya, metin ya da bağlantı ile analiz eder |
| `kaynak-tara` | Bir kurumsal kaynağı hemen tarar |
| `stok-degerlendir` | Kayıtlı kurumsal ilanları bildirim göndermeden ve yapay zekâ kullanmadan değerlendirir |
| `tsb-import` | TSB kasko değer listesini içe aktarır |
| `test-claude` | Claude bağlantısını test eder |

## Testler

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

Linux/macOS: `python3.12 -m venv .venv`, `.venv/bin/python -m pip install -r requirements.txt`,
`.venv/bin/python -m pytest -q`. Testler gerçek `data/` klasörüne dokunmaz ve ağa bağlanmaz
(`@pytest.mark.network` testleri yalnızca `KELEPIR_NETWORK_TESTS=1` ile çalışır).

Eklenti testleri (Chrome ya da Chromium gerekir, node gerekmez; başsız Chrome, 127.0.0.1 dışındaki tüm
adresler engellidir):

```powershell
.\.venv\Scripts\python.exe -B extension\tools\run_browser_tests.py [--chrome YOL]
```

## Belgeler ve lisans

- [DISCLAIMER.md](DISCLAIMER.md): sorumluluk reddi, sitelerin kullanım koşulları, KVKK
- [CONTRIBUTING.md](CONTRIBUTING.md): geliştirme kuralları
- [LICENSE](LICENSE): MIT
- Kurulum rehberleri: [docs/kurulum/](docs/kurulum/)

Bu proje sahibinden.com, arabam.com, TSB ya da herhangi bir otomobil markasıyla bağlantılı değildir.
