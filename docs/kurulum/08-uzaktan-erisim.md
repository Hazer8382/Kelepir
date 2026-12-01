# Telefondan erişim (Tailscale + panel parolası, isteğe bağlı)

Varsayılan olarak panel yalnızca bu bilgisayardan (127.0.0.1) açılır ve parola sormaz. Paneli telefondan açmak
istediğinizde aşağıdaki adımları bir kez uygulayın (~15 dk). Parolayı hiçbir zaman bir sohbete (Claude, Telegram) yazmayın.

## 1. Tailscale
- Bilgisayara ve telefona Tailscale kurun ve ikisinde de **aynı hesapla** giriş yapın.
- Tailscale yönetim sayfasında bilgisayarın adını not edin (ör. `kelepir-pc.<tailnet>.ts.net`).

## 2. Panel parolası
- Panel > **Ayarlar** > **Uzaktan erişim**: en az 16 karakterlik bir parola kaydedin (sayfa rastgele bir
  parola önerir). Parolayı telefonunuzun parola yöneticisine de kaydedin.
- Parola `data\secrets.yaml` → `panel.token` olarak saklanır. Yeni bir parola tüm oturumları kapatır.

## 3. Ayar dosyası (`config\settings.yaml` → `ui:`)
**A seçeneği (önerilen, HTTPS):** panel 127.0.0.1 adresinde kalır, Tailscale yayınlar.
```yaml
ui:
  host: 127.0.0.1
  allow_remote: true
  allowed_hosts: [kelepir-pc.<tailnet>.ts.net]
```
Bilgisayarda bir kez şu komutu çalıştırın: `tailscale serve --bg 8765`.

**B seçeneği:** panel Tailscale adresinde dinler.
```yaml
ui:
  host: 100.x.y.z        # bilgisayarın Tailscale IP'si
  allow_remote: true
```
Windows güvenlik duvarı sorarsa Python'a yalnızca **özel ağlarda** izin verin.

## 4. Yeniden başlatma ve giriş
- Uygulamayı kapatıp `Kelepir-Baslat.cmd` ile yeniden başlatın.
- Telefonda şu adresi açın: A → `https://kelepir-pc.<tailnet>.ts.net`, B → `http://100.x.y.z:8765`.
- Giriş sayfası (`/giris`) parolayı bir kez sorar; oturum 30 gün hatırlanır (`ui.session_days`). Üstteki
  **Çıkış** düğmesi oturumu kapatır. Uzaktan erişim açıkken bu bilgisayar da parolayı bir kez sorar.
- Panel telefonda tek sütun olarak görünür: listeler kart biçiminde, düğmeler büyük gösterilir.

## Sorun giderme
- `allow_remote: true` olduğu hâlde parola tanımlı değilse uygulama 127.0.0.1 dışında hiçbir adreste başlamaz; hata
  penceresi yapılması gerekeni açıklar. Parolayı unuttuysanız: `data\secrets.yaml` → `panel.token` satırına yeni bir
  parola yazın (en az 16 karakter) ve uygulamayı yeniden başlatın.
- Sayfada "Panel yalnız bu bilgisayardan açılabilir" uyarısı görünüyorsa `allow_remote` kapalıdır.
- A seçeneğinde adres açılmıyorsa `tailscale serve status` komutuyla yayının açık olduğunu kontrol edin ve
  `allowed_hosts` içindeki adın tarayıcıdaki adla aynı olduğunu doğrulayın. (Bu adım Tailscale kurulduğunda bir kez
  gerçek ortamda denenmelidir; henüz denenmemiştir.)
- `ui.host: 0.0.0.0` ayarı da çalışır (parolayla), ancak panel bulunduğunuz ağdaki her cihaza açılır; iş yeri
  ağlarında önerilmez.
