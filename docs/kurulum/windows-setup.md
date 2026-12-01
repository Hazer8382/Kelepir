# Windows kurulum dosyası (Setup.exe)

Python bilmeyenler için en kolay yol: tek dosyalık kurulum programı. İçinde Python 3.12 ve gereken
her şey vardır; bilgisayara ayrıca bir şey kurmaz, yönetici yetkisi istemez.

Gerekenler: Windows 10/11 (64 bit), Google Chrome (veya Edge), en az 2 GB boş yer (5 GB önerilir).

## Kurulum

1. `KelepirRadar-Setup-<sürüm>.exe` dosyasını indirip çift tıklayın.
2. **Windows SmartScreen** uyarısı çıkarsa ("Windows bilgisayarınızı korudu"): dosya imzalı
   olmadığı için normaldir. **Ek bilgi** → **Yine de çalıştır** deyin.
   (Tarayıcı indirmeyi engellerse indirilenler listesinde **Koru / Sakla** seçin.)
3. Sihirbazın adımları:
   - **Kurulum klasörü:** varsayılan `%LOCALAPPDATA%\KelepirRadar` (değiştirmeyin, yönetici gerekmez).
   - **Veri klasörü:** varsayılan `Belgeler\KelepirRadar`. Veritabanı, ekran görüntüleri, yedekler,
     ayarlar (`profile.yaml`) ve gizli anahtarlar (`secrets.yaml`) burada durur. 2 GB'tan az boş yer
     varsa kurulum devam etmez; 5 GB'tan az ise uyarır.
   - **Kısayollar:** masaüstü, Başlat menüsü, isterseniz **Windows açılınca başlat** (arka planda,
     tarayıcı açmadan).
4. Son sayfada **Kelepir Radar'ı başlat ve kurulum sihirbazını aç** işaretli bırakın. Tarayıcıda
   http://127.0.0.1:8765/kurulum açılır; soruları yanıtlayın.

Uygulama penceresiz çalışır. Başlat menüsünde:
- **Kelepir Radar** — başlatır (çalışıyorsa yalnızca paneli açar),
- **Kelepir Radar'ı durdur**,
- **Kelepir Radar (pencereli, sorun giderme)** — çıktıyı siyah pencerede gösterir,
- **Gözcü eklentisi klasörü** ve **Gözcü eklentisi nasıl yüklenir**.

## Gözcü eklentisi

Başlat menüsü → **Gözcü eklentisi klasörü**. Chrome'da `chrome://extensions` → sağ üstte
**Geliştirici modu** → **Paketlenmemiş öğe yükle** → bu klasörü seçin. Ayrıntı: `06-eklenti.md`,
`07-gozcu.md`.

## Güncelleme

Yeni sürümün Setup dosyasını aynı şekilde çalıştırın. Çalışan uygulama kendiliğinden durdurulur;
veri klasörü ve `kelepir-launcher.json` (veri klasörü, port, otomatik başlatma) korunur. Güncelleme
sonrası eklenti için `chrome://extensions` sayfasında yenile düğmesine basın.

## Kaldırma

Ayarlar → Uygulamalar → **Kelepir Radar** → Kaldır (ya da Başlat menüsündeki kaldırma kısayolu).
Program silinir; **veri klasörünün silinip silinmeyeceği sorulur** (varsayılan: kalsın). Yeniden
kurarsanız aynı verilerle devam edersiniz.

## Sessiz kurulum (yöneticiler / betikler)

```
KelepirRadar-Setup-<sürüm>.exe /VERYSILENT /SUPPRESSMSGBOXES /DIR="C:\Kelepir" /DATADIR="D:\KelepirVeri" /PORT=8765 /TASKS="desktopicon,startmenu,autostart"
"%LOCALAPPDATA%\KelepirRadar\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES      (veri klasörü kalır)
```

`/DATADIR` ve `/PORT` verilmezse önceki kurulumun değerleri (yoksa varsayılanlar) kullanılır.

## Sorun giderme

- Kayıtlar: `<veri klasörü>\logs\baslat.log`, `uygulama.log`, `uygulama-hata.log`.
- "Kelepir Radar başlar başlamaz durdu": 8765 portunu başka bir program kullanıyor olabilir.
  Kurulum klasöründeki `kelepir-launcher.json` içinde `"port"` değerini değiştirip yeniden başlatın.
- Panel açılmıyorsa tarayıcıya http://127.0.0.1:8765/ yazın.

## Geliştiriciler: kurulum dosyasını üretmek

Inno Setup 6 gerekir (`winget install --id JRSoftware.InnoSetup -e`). Depo kökünde:

```
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\installer\build-installer.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\installer\test-installer.ps1
```

Çıktı: `dist\KelepirRadar-Setup-<sürüm>.exe` (sürüm `src/kelepir/__init__.py`'den). Betik python.org'un
resmî Python 3.12 gömülü paketini indirip doğrular (boyut, MD5, SHA-256), bağımlılıkları yalnızca hazır
paketlerden (wheel) kurar; `data/`, `secrets.yaml`, `profile.yaml` ve veritabanları pakete asla girmez
(girerse derleme durur). Test betiği geçici klasöre sessiz kurar, boş bir portta başlatır, durdurur,
günceller, kaldırır ve veri klasörünün kaldığını doğrular.
