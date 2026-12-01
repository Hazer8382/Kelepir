# Windows kurulum dosyası (Setup.exe)

Python bilmeyen kullanıcılar için en kolay yol, tek dosyalık kurulum programıdır. Program Python 3.12'yi ve gereken
her şeyi içerir; bilgisayara ayrıca bir şey kurmaz ve yönetici yetkisi istemez.

Gerekenler: Windows 10/11 (64 bit), Google Chrome (veya Edge), en az 2 GB boş alan (5 GB önerilir).

## Kurulum

1. `KelepirRadar-Setup-<sürüm>.exe` dosyasını indirip çift tıklayın.
2. **Windows SmartScreen** uyarısı çıkarsa ("Windows bilgisayarınızı korudu"): dosya imzalı
   olmadığı için bu uyarı normaldir. **Ek bilgi** → **Yine de çalıştır** seçeneğini seçin.
   (Tarayıcı indirmeyi engellerse indirilenler listesinde **Koru / Sakla** seçeneğini seçin.)
3. Sihirbazın adımları:
   - **Kurulum klasörü:** varsayılan `%LOCALAPPDATA%\KelepirRadar` (değiştirmeyin; yönetici yetkisi gerekmez).
   - **Veri klasörü:** varsayılan `Belgeler\KelepirRadar`. Veritabanı, ekran görüntüleri, yedekler,
     ayarlar (`profile.yaml`) ve gizli anahtarlar (`secrets.yaml`) bu klasörde tutulur. 2 GB'tan az boş alan
     varsa kurulum devam etmez; 5 GB'tan az ise uyarı verilir.
   - **Kısayollar:** masaüstü, Başlat menüsü ve isterseniz **Windows açılınca başlat** (arka planda,
     tarayıcı açılmadan).
4. Son sayfada **Kelepir Radar'ı başlat ve kurulum sihirbazını aç** seçeneğini işaretli bırakın. Tarayıcıda
   http://127.0.0.1:8765/kurulum sayfası açılır; soruları yanıtlayın.

Uygulama penceresiz çalışır. Başlat menüsündeki kısayollar:
- **Kelepir Radar** — uygulamayı başlatır (uygulama çalışıyorsa yalnızca paneli açar),
- **Kelepir Radar'ı durdur**,
- **Kelepir Radar (pencereli, sorun giderme)** — çıktıyı siyah bir pencerede gösterir,
- **Gözcü eklentisi klasörü** ve **Gözcü eklentisi nasıl yüklenir**.

## Gözcü eklentisi

Başlat menüsü → **Gözcü eklentisi klasörü**. Chrome'da `chrome://extensions` → sağ üstte
**Geliştirici modu** → **Paketlenmemiş öğe yükle** → bu klasörü seçin. Ayrıntılar: `06-eklenti.md`,
`07-gozcu.md`.

## Güncelleme

Yeni sürümün Setup dosyasını aynı şekilde çalıştırın. Çalışan uygulama kendiliğinden durdurulur;
veri klasörü ve `kelepir-launcher.json` (veri klasörü, port, otomatik başlatma) korunur. Güncellemeden
sonra eklenti için `chrome://extensions` sayfasındaki yenile düğmesine basın.

## Kaldırma

Ayarlar → Uygulamalar → **Kelepir Radar** → Kaldır (ya da Başlat menüsündeki kaldırma kısayolu).
Program silinir; **veri klasörünün silinip silinmeyeceği sorulur** (varsayılan: klasör korunur). Uygulamayı
yeniden kurarsanız aynı verilerle devam edebilirsiniz.

## Sessiz kurulum (yöneticiler / betikler)

```
KelepirRadar-Setup-<sürüm>.exe /VERYSILENT /SUPPRESSMSGBOXES /DIR="C:\Kelepir" /DATADIR="D:\KelepirVeri" /PORT=8765 /TASKS="desktopicon,startmenu,autostart"
"%LOCALAPPDATA%\KelepirRadar\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES      (veri klasörü kalır)
```

`/DATADIR` ve `/PORT` verilmezse önceki kurulumun değerleri (yoksa varsayılan değerler) kullanılır.

## Sorun giderme

- Kayıtlar: `<veri klasörü>\logs\baslat.log`, `uygulama.log`, `uygulama-hata.log`.
- "Kelepir Radar başlar başlamaz durdu": 8765 portunu başka bir program kullanıyor olabilir.
  Kurulum klasöründeki `kelepir-launcher.json` dosyasında `"port"` değerini değiştirip uygulamayı yeniden başlatın.
- Panel açılmıyorsa tarayıcının adres çubuğuna http://127.0.0.1:8765/ yazın.

## Geliştiriciler için: kurulum dosyasının üretilmesi

Inno Setup 6 gerekir (`winget install --id JRSoftware.InnoSetup -e`). Depo kökünde:

```
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\installer\build-installer.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\installer\test-installer.ps1
```

Çıktı: `dist\KelepirRadar-Setup-<sürüm>.exe` (sürüm `src/kelepir/__init__.py` dosyasından alınır). Betik, python.org'un
resmî Python 3.12 gömülü paketini indirip doğrular (boyut, MD5, SHA-256) ve bağımlılıkları yalnızca hazır
paketlerden (wheel) kurar; `data/`, `secrets.yaml`, `profile.yaml` ve veritabanları hiçbir zaman pakete eklenmez
(eklenirse derleme durur). Test betiği geçici bir klasöre sessiz kurulum yapar, uygulamayı boş bir portta başlatır,
durdurur, günceller, kaldırır ve veri klasörünün korunduğunu doğrular.
