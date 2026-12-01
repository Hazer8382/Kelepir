# Kelepir Radar kurulumu (sürüm 1.1)

**Kelepir Radar ne yapar?**
- sahibinden ve arabam'daki ikinci el araç ilanlarını kullanıcının belirlediği ölçütlere göre değerlendirir: fiyat, km, boya/değişen, kronik sorunlu motorlar.
- Uygun ilanları panelde (ve isteğe bağlı olarak Telegram'da) sıralar, uygun olmayanları gerekçesiyle eler.
- İlanlar kullanıcının kendi tarayıcısından gelir (Gözcü eklentisi). Uygulama bu sitelere **kendisi hiçbir istek göndermez**.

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

1. **Uygulamayı indirin.**
   - ZIP olarak: GitHub sayfasında **Code → Download ZIP** seçeneğini kullanın, ardından ZIP dosyasına sağ tıklayıp **Tümünü ayıkla** seçeneğini seçin. Klasörü kalıcı bir konuma taşıyın (ör. `C:\Kelepir\kelepir-radar`). İndirilenler klasöründe bırakmayın.
   - Ya da git ile: `git clone <depo adresi> C:\Kelepir\kelepir-radar`
2. Klasördeki `deploy\install\windows\kur.cmd` dosyasına **çift tıklayın**.
   - Windows "bilinmeyen yayıncı" uyarısı verirse: **Daha fazla bilgi → Yine de çalıştır**.
3. Soruları yanıtlayın (Enter = köşeli parantez içindeki büyük harfli seçenek):
   - **Python 3.12 bulunamadı, kurulsun mu?** → `e`. Kurulum `winget` ile yapılır. winget yoksa Python'u ekranda gösterilen python.org bağlantısından kurun, ardından `kur.cmd` dosyasını yeniden çalıştırın.
   - **Oturum açılınca kendiliğinden başlasın mı?** → isterseniz `e`. Bilgisayar açıldığında uygulama arka planda (simge durumunda) başlar.
4. Kurucu şu işlemleri kendisi yapar:
   - `.venv` sanal ortamını oluşturur ve paketleri kurar (ilk seferde birkaç dakika sürer).
   - Uygulama klasörüne `baslat.cmd` başlatıcısını ekler.
   - Masaüstüne **Kelepir Radar** kısayolunu ekler.
5. Son olarak uygulama başlar ve tarayıcıda **kurulum sihirbazı** açılır: http://127.0.0.1:8765/kurulum
   - Sayfa açılmazsa bu adresi tarayıcıya kendiniz yazın.

Sonraki açılışlarda masaüstündeki **Kelepir Radar** kısayoluna çift tıklayın. Siyah pencere açık kaldığı sürece uygulama çalışır. Uygulamayı kapatmak için pencereyi kapatın. Uygulama beklenmedik şekilde durursa 30 sn sonra kendiliğinden yeniden başlar.

Kurucunun seçenekleri (isteğe bağlı, `kur.cmd` komutunun sonuna eklenir):

| Seçenek | İşlevi |
|---|---|
| `-Autostart` | Otomatik başlatmayı sormadan kurar |
| `-NoAutostart` | Otomatik başlatmayı sormaz, mevcut ayara dokunmaz |
| `-NoShortcut` | Masaüstü kısayolu oluşturmaz |
| `-NoStart` | Kurulum bittiğinde uygulamayı başlatmaz |
| `-Yes` | Hiç soru sormaz (Python kurulur, otomatik başlatma kurulmaz) |
| `-Port 8766` | Paneli başka bir portta açar (`kelepir-launcher.json` dosyasına yazılır) |

---

## 2. Kurulum sihirbazı

Uygulama ilk kez açıldığında ayar dosyası (`profile.yaml`) bulunmaz ve tarayıcıda `/kurulum` sayfası açılır. Adımlar:

1. **Mod**
   - **Bu bilgisayarda (yerel):** panel yalnızca bu bilgisayardan açılır.
   - **Sunucu:** panel ev ağındaki cihazlardan açılır ve panel parolası gerektirir (bkz. [4](#4-sunucuya-kurulum-linux-docker)).
2. **Yapay zekâ sağlayıcısı**
   - Seçenekler: Anthropic (Claude), OpenAI, Google Gemini ya da **kapalı** (yalnızca kurallar).
   - **Claude aboneliği (claude programı)** yalnızca bilgisayarda `claude` (Claude Code) kuruluysa seçilebilir; genel Docker imajında bulunmaz, orada bir API anahtarı kullanın.
   - API anahtarını yapıştırın → **Anahtarı test et**. Anahtar `secrets.yaml` → `ai_keys.<sağlayıcı>` olarak saklanır.
   - Yapay zekâ ekran görüntülerini ve taranmış raporları da okur. **Yapay zekâ kapalıyken ekran görüntüleri okunamaz**: ilan metnini yapıştırın ya da ilan bağlantısını gönderin.
   - **Maliyet:** her ilan analizi, sağlayıcının API'si üzerinden ücretlendirilir. Günlük analiz sınırı (varsayılan 20) faturayı sınırlar. Sağlayıcının sitesinde ayrıca aylık harcama sınırı belirleyin.
   - Kapalı seçeneği seçilirse ilanlar yalnızca kurallarla (fiyat, km, boya, kronik sorunlar) değerlendirilir.
3. **Depolama klasörü**
   - Veritabanı, fotoğraflar ve yedekler bu klasörde tutulur. **En az 2 GB** boş alan gerekir, **5 GB önerilir**.
   - Varsayılan: uygulama klasöründeki `data`. Başka bir disk seçilirse uygulama bu tercihi uygulama klasöründeki `kelepir-launcher.json` dosyasına yazar.
4. **Platformlar:** sahibinden, arabam (ikisinin birlikte seçilmesi önerilir).
5. **Süzgeçler:** en düşük/en yüksek fiyat, pazarlık sonrası bütçe, model yılı, en yüksek km, yalnızca otomatik vites.
6. **Markalar ve favoriler**
   - Boş bırakılırsa tüm markalar gelir.
   - Favori modeller en üstte ve rozetle gösterilir.
7. **Riskli kombinasyonlar**
   - Kronik sorunu bilinen motor/şanzıman kombinasyonları gizlenir; sihirbaz her birinin gerekçesini gösterir.
   - Görmek istediğiniz kombinasyonları açın. Bunlar uyarıyla birlikte gösterilir.
8. **Boya kuralları**
   - Kaputu/tavanı değişen ya da çok boyalı araçlar gizlenebilir ya da yalnızca uyarıyla gösterilebilir.
   - Direk/şasi işlemi olan araçlar her zaman gizlenir.
9. **Gözcü eşleştirme**
   - Sihirbaz iki bilgi gösterir: **Uygulama adresi** ve **Eşleşme kodu**.
   - Bu bilgiler Chrome eklentisine girilecektir (bkz. [3](#3-gözcü-chrome-eklentisi)).
10. **Zamanlama:** Gözcü'nün aramaları yenileyeceği saatler ve günler (ör. 08:00–22:00).
11. **Telegram (isteğe bağlı):** bot token'ı ve chat_id (`secrets.yaml` → `telegram.token` ve `telegram.chat_id`). Bu bilgilerin nasıl alınacağı: [05-telegram.md](05-telegram.md).
12. **Bitti:** ayarlar kaydedilir ve panel açılır.

Ayarları daha sonra değiştirmek için paneldeki **Ayarlar** sayfasını açın. Sihirbazı baştan çalıştırmak için: **Ayarlar → "Kurulum sihirbazını yeniden çalıştır"**.

---

## 3. Gözcü Chrome eklentisi

İlanları uygulamaya kullanıcının kendi Chrome tarayıcısı gönderir. Eklenti, açık ilanı tek tıklamayla gönderebilir ya da Gözcü modunda kayıtlı aramalarınızı belirlediğiniz saatlerde yenileyebilir.

**Eklentinin yüklenmesi (bir kez):**
1. Chrome'da adres çubuğuna `chrome://extensions` yazın ve Enter tuşuna basın.
2. Sağ üstteki **Geliştirici modu** düğmesini açın.
3. **Paketlenmemiş öğe yükle** düğmesine tıklayın.
4. Uygulama klasörünün içindeki `extension` klasörünü seçin (ör. `C:\Kelepir\kelepir-radar\extension`) → **Klasör seç**.
5. Yapboz simgesinden **Kelepir** eklentisini araç çubuğuna sabitleyin.

**Uygulamaya bağlama:**
1. Eklenti simgesine tıklayın ve açılan pencerede **Uygulama bağlantısı** bölümünü bulun.
2. **Uygulama adresi**:
   - Uygulama bu bilgisayardaysa: `http://127.0.0.1:8765`
   - Sunucu modunda: `http://<sunucunun yerel IP'si>:8765` (ör. `http://192.168.1.20:8765`)
3. **Eşleşme kodu**: sihirbazın 9. adımında (ya da **Ayarlar** sayfasında) gösterilen kodu yapıştırın.
4. **Bağlantıyı test et** düğmesine tıklayın. Chrome o adrese erişim izni isterse **İzin ver** seçeneğini seçin.
5. "Bağlandı" mesajı görünüyorsa kurulum tamamlanmıştır.

Ayrıntılar:
- Tek tıklamayla gönderme, "Son 15 gün" listesi: [06-eklenti.md](06-eklenti.md)
- Gözcü (aramaların kendiliğinden yenilenmesi, sanal makine kurulumu, sınırlar): [07-gozcu.md](07-gozcu.md)

---

## 4. Sunucuya kurulum (Linux, Docker)

Bu kurulum, uygulamanın evdeki bir Linux sunucuda (ör. Debian/Ubuntu) sürekli çalışması ve panele ağdaki her cihazdan erişilebilmesi içindir.

**Gerekenler:** Docker Engine ve `docker compose` eklentisi.
- Kurulum: https://docs.docker.com/engine/install/
- Debian/Ubuntu paketleri: `docker-ce` ve `docker-compose-plugin`.

**Adımlar:**
1. Uygulamayı sunucuya indirin, örneğin:
   ```bash
   sudo git clone <depo adresi> /opt/kelepir-radar
   cd /opt/kelepir-radar
   ```
2. Kurucuyu çalıştırın:
   ```bash
   sudo bash deploy/install/linux/kur.sh
   ```
3. Kurucunun soruları:
   - **Veri klasörü:** varsayılan `/opt/kelepir-veri`. Veritabanı, ayarlar ve `secrets.yaml` bu klasörde tutulur.
   - **Panel parolası:** en az **16 karakter**. Boş bırakılırsa güçlü bir parola üretilir ve **yalnızca bir kez** ekranda gösterilir. Parolayı hemen not edin.
4. Kurucu imajı derler, uygulamayı başlatır ve şu adresi gösterir: `http://<sunucu IP>:8765/kurulum`
5. Bu adresi ağdaki herhangi bir bilgisayarda açın, panel parolasıyla giriş yapın ve sihirbazı tamamlayın (mod: **Sunucu**).
6. Gözcü eklentisindeki **Uygulama adresi**: `http://<sunucu IP>:8765`

Bilinmesi gerekenler:
- **Panel parolası zorunludur.** Sunucu modunda panel ağa açıktır. `secrets.yaml` içinde en az 16 karakterlik bir `panel_password` yoksa uygulama başlamaz ve nedenini Türkçe olarak bildirir.
- Parola yalnızca `<veri klasörü>/secrets.yaml` dosyasında bulunur (izinler 600). Parolayı değiştirmek için dosyadaki satırı düzenleyin ve uygulamayı `sudo bash deploy/install/linux/kur.sh` ile yeniden başlatın.
- Paneli **internete açmayın** (modemde port yönlendirme yapmayın). Dışarıdan erişim için Tailscale gibi bir VPN kullanın: [08-uzaktan-erisim.md](08-uzaktan-erisim.md).
- Bu imajda Claude CLI bulunmaz. Yapay zekâ için sihirbazda bir API sağlayıcısı (Anthropic, OpenAI, Gemini) seçin.
- Kayıtlar: `docker compose --env-file deploy/install/linux/.env -f deploy/install/linux/docker-compose.yml logs -f`
- Soru sormadan kurulum: `sudo bash deploy/install/linux/kur.sh --yes --data /opt/kelepir-veri --port 8765`

**Docker kullanılmayacaksa: systemd ile kurulum**
1. Python 3.12'yi kurun ve `kelepir` adında bir kullanıcı oluşturun.
2. Uygulamayı `/opt/kelepir-radar` klasörüne yerleştirin ve klasörün sahibini `kelepir` olarak ayarlayın.
3. Sanal ortamı kurun:
   ```bash
   cd /opt/kelepir-radar
   python3.12 -m venv .venv
   .venv/bin/pip install -r requirements.txt -e .
   ```
4. Veri klasörünü ve parolayı hazırlayın:
   ```bash
   sudo install -d -o kelepir -g kelepir -m 700 /opt/kelepir-veri
   ```
   `/opt/kelepir-veri/secrets.yaml` dosyasına `panel_password: "en-az-16-karakterlik-parola"` satırını ekleyin, ardından dosyaya `chmod 600` uygulayın.
5. Servisi kurun:
   ```bash
   sudo cp deploy/install/linux/kelepir.service /etc/systemd/system/kelepir-radar.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now kelepir-radar
   ```
6. Kayıtlar: `journalctl -u kelepir-radar -f`. Yollar farklıysa servis dosyasındaki `WorkingDirectory`, `KELEPIR_DATA_DIR` ve `ExecStart` satırlarını düzeltin.

---

## 5. Terminalden kurulum sihirbazı

Tarayıcı kullanılamıyorsa (ör. ekransız sunucu, SSH) aynı sorular terminalde de yanıtlanabilir:

```powershell
.\.venv\Scripts\python.exe -m kelepir kurulum      # Windows
```
```bash
.venv/bin/python -m kelepir kurulum                # Linux
docker compose --env-file deploy/install/linux/.env -f deploy/install/linux/docker-compose.yml exec kelepir python -m kelepir kurulum   # Docker
```

---

## 6. Güncelleme

1. Yeni sürümü edinin:
   - git ile kurduysanız: `git pull`
   - ZIP ile kurduysanız: yeni ZIP dosyasını aynı klasörün üzerine çıkarın.
   - `data` klasörünüz, `kelepir-launcher.json` ve `.venv` korunur.
2. Kurucuyu yeniden çalıştırın:
   - **Windows:** `deploy\install\windows\kur.cmd`. Paketleri günceller, başlatıcıları yeniler, otomatik başlatma görevini yeni yollarla kaydeder.
   - **Linux:** `sudo bash deploy/install/linux/kur.sh`. İmajı yeniden derler (`up -d --build`). Parola ve veriler korunur.
3. Chrome'da `chrome://extensions` → Kelepir kartındaki **yenile** (↻) simgesi.

Ayarlarınız (`profile.yaml`) ve gizli bilgileriniz (`secrets.yaml`) güncelleme sırasında silinmez.

---

## 7. Kaldırma

**Windows:**
1. Kelepir Radar penceresini kapatın.
2. Otomatik başlatmayı ve kısayolu kaldırın:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\kaldir.ps1
   ```
   Veriler silinmez.
3. Tamamen silmek için (geri alınamaz):
   - veri klasörünü silin (varsayılan `data` ya da `kelepir-launcher.json` içindeki `data_dir`)
   - ardından uygulama klasörünü silin
4. Eklentiyi kaldırın: `chrome://extensions` → Kelepir → **Kaldır**.

**Linux (Docker):**
```bash
docker compose --env-file deploy/install/linux/.env -f deploy/install/linux/docker-compose.yml down
```
Veri klasörü (`/opt/kelepir-veri`) yerinde kalır. Tamamen silmek için bu klasörü ve uygulama klasörünü silin.

**Linux (systemd):**
```bash
sudo systemctl disable --now kelepir-radar
sudo rm /etc/systemd/system/kelepir-radar.service
```

---

## 8. Sorun giderme

| Belirti | Çözüm |
|---|---|
| **Port 8765 kullanımda** / "adres zaten kullanılıyor" | Uygulama büyük olasılıkla zaten çalışıyordur: http://127.0.0.1:8765 adresini açın. Başlatıcı çalışan bir kopya bulursa ikincisini başlatmaz, yalnızca tarayıcıyı açar. Portu başka bir program kullanıyorsa o programı kapatın. Portu değiştirmek için: Windows'ta `kur.cmd -Port 8766`, Linux'ta `kur.sh --port 8766`. |
| **Python bulunamadı** | `kur.cmd` dosyasını yeniden çalıştırın ve Python kurulumu sorusuna `e` yanıtını verin. winget yoksa https://www.python.org/downloads/ adresinden **3.12** sürümünü kurun ("Add python.exe to PATH" kutusunu işaretleyin). Pencereyi kapatıp `kur.cmd` dosyasını yeniden çalıştırın. |
| **".venv var ama Python 3.12 değil"** | Uygulama klasöründeki `.venv` klasörünü silin ve `kur.cmd` dosyasını yeniden çalıştırın. |
| **Sunucu modu başlamıyor: panel parolası** | `secrets.yaml` içindeki `panel_password` en az **16 karakter** olmalıdır. Parola kısaysa satırı düzeltin ya da satırı silip `kur.sh` dosyasını yeniden çalıştırın (yeni parola sorulur). |
| **Sihirbaz açılmadı** | Tarayıcıda http://127.0.0.1:8765/kurulum adresini kendiniz açın. Sunucuda: `http://<sunucu IP>:8765/kurulum`. |
| **Gözcü bağlanmıyor** ("Bağlantıyı test et" hata veriyor) | 1) Uygulamanın çalıştığını, adresi tarayıcıda açarak kontrol edin. 2) Adresin doğru olduğunu kontrol edin: yerelde `http://127.0.0.1:8765`, sunucuda `http://<sunucu IP>:8765`; adresin sonunda `/kurulum` olmamalıdır. 3) Eşleşme kodunu sihirbazdan ya da **Ayarlar** sayfasından yeniden kopyalayın. 4) Chrome'un erişim izni isteğine **İzin ver** yanıtını verin. 5) Sunucuda güvenlik duvarı 8765 portunu yerel ağa açmalıdır. |
| **Uygulama sürekli yeniden başlıyor** | Kayıtları inceleyin. Windows: `<veri klasörü>\logs\baslat.log`. Docker: `docker compose ... logs`. |
| **Disk dolu uyarısı** | Sihirbazdaki/Ayarlar'daki depolama klasörünü daha fazla boş alanı olan bir diske taşıyın (en az 2 GB, önerilen 5 GB). |

---

## 9. Kurallar ve gizlilik

- Uygulama sahibinden.com ve arabam.com'a **hiçbir zaman kendisi bağlanmaz**. İlanlar yalnızca şu yollarla gelir:
  - kullanıcının Chrome tarayıcısındaki eklenti (Gözcü)
  - e-postalar
  - kullanıcının yüklediği dosyalar
- Eklenti yalnızca kullanıcının açtığı ya da izlemeye aldığı aramaları okur. Düğmelere tıklamaz; doğrulama çıkarsa durur.
- API anahtarları (`ai_keys`), panel parolası (`panel_password`), eşleşme kodu (`gozcu_token`) ve Telegram bilgileri (`telegram.token`, `telegram.chat_id`) yalnızca veri klasöründeki `secrets.yaml` dosyasında tutulur:
  - git deposuna eklenmez
  - kayıtlara yazılmaz
  - kimseyle paylaşılmamalıdır
- Satıcı adı ve telefonu gibi kişisel bilgiler ilan alınırken silinir.
- Diğer kurulum rehberleri (e-posta, kayıtlı aramalar, Telegram, uzaktan erişim): [00-sira.md](00-sira.md)
