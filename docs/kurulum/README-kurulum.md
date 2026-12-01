# Kelepir Radar kurulumu (sürüm 1.1)

**Kelepir Radar ne yapar?**
- sahibinden ve arabam'daki ikinci el araç ilanlarını senin ölçülerine göre değerlendirir: fiyat, km, boya/değişen, kronik sorunlu motorlar.
- Uygun olanları panelde (ve istersen Telegram'da) sıralar, uygun olmayanları gerekçesiyle eler.
- İlanlar senin kendi tarayıcından gelir (Gözcü eklentisi). Uygulama bu sitelere **kendisi hiçbir istek göndermez**.

İçindekiler:
1. [Windows'a kurulum](#1-windowsa-kurulum-önerilen)
2. [Kurulum sihirbazı](#2-kurulum-sihirbazı)
3. [Gözcü Chrome eklentisi](#3-gözcü-chrome-eklentisi)
4. [Sunucuya kurulum (Linux)](#4-sunucuya-kurulum-linux-docker)
5. [Terminalden kurulum sihirbazı](#5-terminalden-kurulum-sihirbazı)
6. [Güncelleme](#6-güncelleme)
7. [Kaldırma](#7-kaldırma)
8. [Sorun giderme](#8-sorun-giderme)
9. [Kurallar ve gizlilik](#9-kurallar-ve-gizlilik)

---

## 1. Windows'a kurulum (önerilen)

Gerekenler: Windows 10/11, Google Chrome, internet bağlantısı. Yönetici yetkisi gerekmez.

1. **Uygulamayı indir.**
   - ZIP olarak: GitHub sayfasında **Code → Download ZIP**, sonra ZIP'e sağ tık → **Tümünü ayıkla**. Klasörü kalıcı bir yere koy (ör. `C:\Kelepir\kelepir-radar`). İndirilenler klasöründe bırakma.
   - Ya da git ile: `git clone <depo adresi> C:\Kelepir\kelepir-radar`
2. Klasörde `deploy\install\windows\kur.cmd` dosyasına **çift tıkla**.
   - Windows "bilinmeyen yayıncı" uyarısı verirse: **Daha fazla bilgi → Yine de çalıştır**.
3. Soruları yanıtla (Enter = köşeli parantezdeki büyük harfli seçenek):
   - **Python 3.12 bulunamadı, kurulsun mu?** → `e`. Kurulum `winget` ile yapılır. winget yoksa ekrandaki python.org bağlantısından kur, sonra `kur.cmd`'yi yeniden çalıştır.
   - **Oturum açılınca kendiliğinden başlasın mı?** → istersen `e`. Bilgisayar açılınca uygulama arka planda (simge durumunda) başlar.
4. Kurucu şunları kendisi yapar:
   - `.venv` sanal ortamını oluşturur ve paketleri kurar (ilk seferde birkaç dakika).
   - Uygulama klasörüne `baslat.cmd` başlatıcısını koyar.
   - Masaüstüne **Kelepir Radar** kısayolunu ekler.
5. En sonda uygulama başlar ve tarayıcıda **kurulum sihirbazı** açılır: http://127.0.0.1:8765/kurulum
   - Açılmazsa bu adresi kendin yaz.

Sonraki açılışlarda masaüstündeki **Kelepir Radar** kısayoluna çift tıkla. Siyah pencere açık kaldıkça uygulama çalışır. Kapatmak için pencereyi kapat. Uygulama beklenmedik şekilde durursa 30 sn sonra kendisi yeniden başlar.

Kurucunun seçenekleri (isteğe bağlı, `kur.cmd`'nin arkasına yazılır):

| Seçenek | Ne yapar |
|---|---|
| `-Autostart` | Otomatik başlatmayı sormadan kurar |
| `-NoAutostart` | Otomatik başlatmayı sormaz, var olana dokunmaz |
| `-NoShortcut` | Masaüstü kısayolu oluşturmaz |
| `-NoStart` | Kurulum bitince uygulamayı başlatmaz |
| `-Yes` | Hiç soru sormaz (Python kurulur, otomatik başlatma kurulmaz) |
| `-Port 8766` | Paneli başka portta açar (`kelepir-launcher.json` dosyasına yazılır) |

---

## 2. Kurulum sihirbazı

Uygulama ilk kez açıldığında ayar dosyası (`profile.yaml`) yoktur ve tarayıcı `/kurulum` sayfasını açar. Adımlar:

1. **Mod**
   - **Bu bilgisayarda (yerel):** panel yalnız bu bilgisayardan açılır.
   - **Sunucu:** evdeki ağdan açılır, panel parolası ister (bkz. [4](#4-sunucuya-kurulum-linux-docker)).
2. **Yapay zekâ sağlayıcısı**
   - Seçenekler: Anthropic (Claude), OpenAI, Google Gemini ya da **kapalı** (yalnız kurallar).
   - **Claude aboneliği (claude programı)** yalnız bilgisayarda `claude` (Claude Code) kuruluysa seçilebilir; genel Docker imajında yoktur, orada bir API anahtarı kullan.
   - API anahtarını yapıştır → **Anahtarı test et**. Anahtar `secrets.yaml` → `ai_keys.<sağlayıcı>` olarak saklanır.
   - Yapay zekâ ekran görüntülerini/taranmış raporları da okur. **Kapalıyken ekran görüntüsü okunamaz**: ilan metnini yapıştır ya da ilan linkini gönder.
   - **Maliyet:** her ilan analizi sağlayıcının API'sinden ücretlendirilir. Günlük analiz sınırı (varsayılan 20) faturayı sınırlar. Sağlayıcının sitesinde aylık harcama sınırı da koy.
   - Kapalı seçersen ilanlar yalnız kurallarla (fiyat, km, boya, kronik sorunlar) değerlendirilir.
3. **Depolama klasörü**
   - Veritabanı, fotoğraflar ve yedekler burada durur. **En az 2 GB** boş alan gerekir, **5 GB önerilir**.
   - Varsayılan: uygulama klasöründeki `data`. Başka disk seçersen uygulama bunu uygulama klasöründeki `kelepir-launcher.json` dosyasına yazar.
4. **Platformlar:** sahibinden, arabam (ikisi birden önerilir).
5. **Süzgeçler:** en düşük/en yüksek fiyat, pazarlık sonrası bütçe, model yılı, en çok km, yalnız otomatik vites.
6. **Markalar ve favoriler**
   - Boş bırakırsan bütün markalar gelir.
   - Favori modeller en üstte ve rozetle gösterilir.
7. **Riskli kombinasyonlar**
   - Kronik sorunu bilinen motor/şanzıman kombinasyonları gizlenir ("kronik sorunları yüzünden göstermiyorum — göstermemi ister misin?").
   - Görmek istediklerini aç. Bunlar uyarıyla gösterilir.
8. **Boya kuralları**
   - Kaput/tavan değişeni, çok boyalıyı gizle ya da yalnız uyar.
   - Direk/şasi işlemi her zaman gizlenir.
9. **Gözcü eşleştirme**
   - Sihirbaz iki bilgi gösterir: **Uygulama adresi** ve **Eşleşme kodu**.
   - Bunları Chrome eklentisine gireceksin (bkz. [3](#3-gözcü-chrome-eklentisi)).
10. **Zamanlama:** Gözcü'nün aramaları yenileyeceği saatler ve günler (ör. 08:00–22:00).
11. **Telegram (isteğe bağlı):** bot token'ı ve chat_id (`secrets.yaml` → `telegram.token` ve `telegram.chat_id`). Nasıl alınır: [05-telegram.md](05-telegram.md).
12. **Bitti:** ayarlar kaydedilir, panel açılır.

Ayarları sonra değiştirmek için panelde **Ayarlar**'ı aç. Sihirbazı baştan çalıştırmak için: **Ayarlar → "Kurulum sihirbazını yeniden çalıştır"**.

---

## 3. Gözcü Chrome eklentisi

İlanları uygulamaya senin Chrome'un gönderir. Açık ilanı tek tıkla gönderebilir ya da Gözcü modunda kayıtlı aramalarını belirlediğin saatlerde yenileyebilir.

**Eklentiyi yükle (bir kez):**
1. Chrome'da adres çubuğuna `chrome://extensions` yaz, Enter.
2. Sağ üstteki **Geliştirici modu** düğmesini aç.
3. **Paketlenmemiş öğe yükle**'ye tıkla.
4. Uygulama klasörünün içindeki `extension` klasörünü seç (ör. `C:\Kelepir\kelepir-radar\extension`) → **Klasör seç**.
5. Yapboz simgesinden **Kelepir**'i iğneyle araç çubuğuna sabitle.

**Uygulamaya bağla:**
1. Eklenti simgesine tıkla, açılan pencerede **Uygulama bağlantısı** bölümünü bul.
2. **Uygulama adresi**:
   - Uygulama bu bilgisayardaysa: `http://127.0.0.1:8765`
   - Sunucu modunda: `http://<sunucunun yerel IP'si>:8765` (ör. `http://192.168.1.20:8765`)
3. **Eşleşme kodu**: sihirbazın 9. adımında (ya da **Ayarlar**'da) gösterilen kodu yapıştır.
4. **Bağlantıyı test et**'e tıkla. Chrome o adrese erişim izni isterse **İzin ver** de.
5. "Bağlandı" yazıyorsa hazırsın.

Ayrıntılar:
- Tek tıkla gönderme, "Son 15 gün" listesi: [06-eklenti.md](06-eklenti.md)
- Gözcü (aramaları kendiliğinden yenileme, sanal makine kurulumu, sınırlar): [07-gozcu.md](07-gozcu.md)

---

## 4. Sunucuya kurulum (Linux, Docker)

Uygulama evdeki bir Linux sunucuda (ör. Debian/Ubuntu) sürekli çalışsın, panele ağdaki her cihazdan girilsin diye.

**Gerekenler:** Docker Engine ve `docker compose` eklentisi.
- Kurulum: https://docs.docker.com/engine/install/
- Debian/Ubuntu paketleri: `docker-ce` ve `docker-compose-plugin`.

**Adımlar:**
1. Uygulamayı sunucuya indir, ör.:
   ```bash
   sudo git clone <depo adresi> /opt/kelepir-radar
   cd /opt/kelepir-radar
   ```
2. Kurucuyu çalıştır:
   ```bash
   sudo bash deploy/install/linux/kur.sh
   ```
3. Kurucunun soruları:
   - **Veri klasörü:** varsayılan `/opt/kelepir-veri`. Veritabanı, ayarlar ve `secrets.yaml` burada durur.
   - **Panel parolası:** en az **16 karakter**. Boş bırakırsan güçlü bir parola üretilir ve **yalnız bir kez** ekrana yazılır. Hemen not et.
4. Kurucu imajı derler, uygulamayı başlatır ve şu adresi yazar: `http://<sunucu IP>:8765/kurulum`
5. Bu adresi ağdaki herhangi bir bilgisayarda aç, panel parolasıyla gir, sihirbazı tamamla (mod: **Sunucu**).
6. Gözcü eklentisindeki **Uygulama adresi**: `http://<sunucu IP>:8765`

Bilmen gerekenler:
- **Panel parolası zorunlu.** Sunucu modunda panel ağa açıktır. `secrets.yaml` içinde en az 16 karakterlik `panel_password` yoksa uygulama başlamaz ve nedenini Türkçe yazar.
- Parola yalnız `<veri klasörü>/secrets.yaml` dosyasındadır (izinler 600). Değiştirmek için dosyadaki satırı düzenle ve `sudo bash deploy/install/linux/kur.sh` ile yeniden başlat.
- Paneli **internete açma** (modemde port yönlendirme yapma). Dışarıdan erişim için Tailscale gibi bir VPN kullan: [08-uzaktan-erisim.md](08-uzaktan-erisim.md).
- Bu imajda Claude CLI yok. Yapay zekâ için sihirbazda bir API sağlayıcısı (Anthropic, OpenAI, Gemini) seç.
- Kayıtlar: `docker compose --env-file deploy/install/linux/.env -f deploy/install/linux/docker-compose.yml logs -f`
- Soru sormadan kurulum: `sudo bash deploy/install/linux/kur.sh --yes --data /opt/kelepir-veri --port 8765`

**Docker istemiyorsan: systemd ile**
1. Python 3.12 kur, `kelepir` adında bir kullanıcı oluştur.
2. Uygulamayı `/opt/kelepir-radar` klasörüne koy ve sahibini `kelepir` yap.
3. Sanal ortamı kur:
   ```bash
   cd /opt/kelepir-radar
   python3.12 -m venv .venv
   .venv/bin/pip install -r requirements.txt -e .
   ```
4. Veri klasörünü ve parolayı hazırla:
   ```bash
   sudo install -d -o kelepir -g kelepir -m 700 /opt/kelepir-veri
   ```
   `/opt/kelepir-veri/secrets.yaml` dosyasına `panel_password: "en-az-16-karakterlik-parola"` satırını yaz, sonra `chmod 600` yap.
5. Servisi kur:
   ```bash
   sudo cp deploy/install/linux/kelepir.service /etc/systemd/system/kelepir-radar.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now kelepir-radar
   ```
6. Kayıtlar: `journalctl -u kelepir-radar -f`. Yollar farklıysa servis dosyasındaki `WorkingDirectory`, `KELEPIR_DATA_DIR` ve `ExecStart` satırlarını düzelt.

---

## 5. Terminalden kurulum sihirbazı

Tarayıcı kullanamıyorsan (ör. ekransız sunucu, SSH) aynı soruları terminalde sor:

```powershell
.\.venv\Scripts\python.exe -m kelepir kurulum      # Windows
```
```bash
.venv/bin/python -m kelepir kurulum                # Linux
docker compose --env-file deploy/install/linux/.env -f deploy/install/linux/docker-compose.yml exec kelepir python -m kelepir kurulum   # Docker
```

---

## 6. Güncelleme

1. Yeni sürümü al:
   - git ile kurduysan: `git pull`
   - ZIP ile kurduysan: yeni ZIP'i aynı klasörün üstüne aç.
   - `data` klasörün, `kelepir-launcher.json` ve `.venv` korunur.
2. Kurucuyu yeniden çalıştır:
   - **Windows:** `deploy\install\windows\kur.cmd`. Paketleri günceller, başlatıcıları yeniler, otomatik başlatma görevini yeni yollarla kaydeder.
   - **Linux:** `sudo bash deploy/install/linux/kur.sh`. İmajı yeniden derler (`up -d --build`). Parola ve veriler korunur.
3. Chrome'da `chrome://extensions` → Kelepir kartındaki **yenile** (↻) simgesi.

Ayarların (`profile.yaml`) ve gizli bilgilerin (`secrets.yaml`) güncellemede silinmez.

---

## 7. Kaldırma

**Windows:**
1. Kelepir Radar penceresini kapat.
2. Otomatik başlatmayı ve kısayolu kaldır:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\kaldir.ps1
   ```
   Veriler silinmez.
3. Tamamen silmek için (geri alınamaz):
   - veri klasörünü sil (varsayılan `data`, ya da `kelepir-launcher.json` içindeki `data_dir`)
   - sonra uygulama klasörünü sil
4. Eklentiyi kaldır: `chrome://extensions` → Kelepir → **Kaldır**.

**Linux (Docker):**
```bash
docker compose --env-file deploy/install/linux/.env -f deploy/install/linux/docker-compose.yml down
```
Veri klasörü (`/opt/kelepir-veri`) yerinde kalır. Tamamen silmek için o klasörü ve uygulama klasörünü sil.

**Linux (systemd):**
```bash
sudo systemctl disable --now kelepir-radar
sudo rm /etc/systemd/system/kelepir-radar.service
```

---

## 8. Sorun giderme

| Belirti | Çözüm |
|---|---|
| **Port 8765 kullanımda** / "adres zaten kullanılıyor" | Uygulama büyük ihtimalle zaten çalışıyor: http://127.0.0.1:8765 adresini aç. Başlatıcı çalışan bir kopya görürse ikinciyi açmaz, yalnız tarayıcıyı açar. Başka bir program kullanıyorsa onu kapat. Portu değiştir: Windows'ta `kur.cmd -Port 8766`, Linux'ta `kur.sh --port 8766`. |
| **Python bulunamadı** | `kur.cmd`'yi yeniden çalıştır ve Python kurulumuna `e` de. winget yoksa https://www.python.org/downloads/ adresinden **3.12** sürümünü kur ("Add python.exe to PATH" kutusunu işaretle). Pencereyi kapatıp `kur.cmd`'yi yeniden aç. |
| **".venv var ama Python 3.12 değil"** | Uygulama klasöründeki `.venv` klasörünü sil, `kur.cmd`'yi yeniden çalıştır. |
| **Sunucu modu başlamıyor: panel parolası** | `secrets.yaml` içindeki `panel_password` en az **16 karakter** olmalı. Kısaysa satırı düzelt ya da silip `kur.sh`'yi yeniden çalıştır (yeni parola sorar). |
| **Sihirbaz açılmadı** | Tarayıcıda http://127.0.0.1:8765/kurulum adresini kendin aç. Sunucuda: `http://<sunucu IP>:8765/kurulum`. |
| **Gözcü bağlanmıyor** ("Bağlantıyı test et" hata veriyor) | 1) Uygulama çalışıyor mu? Adresi tarayıcıda aç. 2) Adres doğru mu? Yerelde `http://127.0.0.1:8765`, sunucuda `http://<sunucu IP>:8765`; sonda `/kurulum` olmamalı. 3) Eşleşme kodunu sihirbazdan ya da **Ayarlar**'dan yeniden kopyala. 4) Chrome'un erişim izni sorusuna **İzin ver** de. 5) Sunucuda güvenlik duvarı 8765 portunu yerel ağa açmalı. |
| **Uygulama sürekli yeniden başlıyor** | Kayıtlara bak. Windows: `<veri klasörü>\logs\baslat.log`. Docker: `docker compose ... logs`. |
| **Disk dolu uyarısı** | Sihirbazdaki/Ayarlar'daki depolama klasörünü daha boş bir diske taşı (en az 2 GB, önerilen 5 GB). |

---

## 9. Kurallar ve gizlilik

- Uygulama sahibinden.com ve arabam.com'a **hiçbir zaman kendisi bağlanmaz**. İlanlar yalnız şu yollarla gelir:
  - senin Chrome'undaki eklenti (Gözcü)
  - e-postalar
  - yüklediğin dosyalar
- Eklenti yalnız senin açtığın ya da izlemeye aldığın aramaları okur. Düğmelere tıklamaz, doğrulama çıkarsa durur.
- API anahtarları (`ai_keys`), panel parolası (`panel_password`), eşleşme kodu (`gozcu_token`) ve Telegram bilgileri (`telegram.token`, `telegram.chat_id`) yalnız veri klasöründeki `secrets.yaml` dosyasında durur:
  - git'e girmez
  - kayıtlara yazılmaz
  - kimseyle paylaşma
- Satıcı adı ve telefonu gibi kişisel bilgiler ilan alınırken atılır.
- Diğer kurulum rehberleri (e-posta, kayıtlı aramalar, Telegram, uzaktan erişim): [00-sira.md](00-sira.md)
