# Telefondan erişim (Tailscale + panel parolası, isteğe bağlı)

Varsayılan: panel yalnız bu bilgisayardan (127.0.0.1) açılır ve parola sormaz. Telefondan açmak
istediğinde bir kez şunları yap (~15 dk). Parolayı asla sohbete (Claude, Telegram) yazma.

## 1. Tailscale
- Bilgisayara ve telefona Tailscale kur, ikisinde de **aynı hesapla** giriş yap.
- Tailscale yönetim sayfasında bilgisayarın adını not et (ör. `kelepir-pc.<tailnet>.ts.net`).

## 2. Panel parolası
- Panel > **Ayarlar** > **Uzaktan erişim**: en az 16 karakterlik bir parola kaydet (sayfa rastgele bir
  parola önerir). Telefonun parola yöneticisine kaydet.
- Parola `data\secrets.yaml` → `panel.token` olarak saklanır. Yeni parola bütün oturumları kapatır.

## 3. Ayar dosyası (`config\settings.yaml` → `ui:`)
**A seçeneği (önerilen, HTTPS):** panel 127.0.0.1'de kalır, Tailscale yayınlar.
```yaml
ui:
  host: 127.0.0.1
  allow_remote: true
  allowed_hosts: [kelepir-pc.<tailnet>.ts.net]
```
Bilgisayarda bir kez: `tailscale serve --bg 8765`.

**B seçeneği:** panel Tailscale adresinde dinler.
```yaml
ui:
  host: 100.x.y.z        # bilgisayarın Tailscale IP'si
  allow_remote: true
```
Windows güvenlik duvarı sorarsa Python'a yalnız **özel ağlarda** izin ver.

## 4. Yeniden başlat ve giriş yap
- Uygulamayı kapatıp `Kelepir-Baslat.cmd` ile yeniden başlat.
- Telefonda aç: A → `https://kelepir-pc.<tailnet>.ts.net`, B → `http://100.x.y.z:8765`.
- Giriş sayfası (`/giris`) parolayı bir kez sorar; oturum 30 gün hatırlanır (`ui.session_days`). Üstteki
  **Çıkış** oturumu kapatır. Uzaktan erişim açıkken bu bilgisayar da bir kez sorar.
- Panel telefonda tek sütun görünür: listeler kart olur, düğmeler büyük.

## Sorun olursa
- `allow_remote: true` ama parola yoksa uygulama 127.0.0.1 dışında hiç başlamaz; hata penceresi ne
  yapılacağını yazar. Parolayı unuttuysan: `data\secrets.yaml` → `panel.token` satırına yenisini yaz
  (en az 16 karakter) ve uygulamayı yeniden başlat.
- Sayfa "Panel yalnız bu bilgisayardan açılabilir" diyorsa `allow_remote` kapalıdır.
- A seçeneğinde adres açılmıyorsa `tailscale serve status` ile yayının açık olduğunu kontrol et ve
  `allowed_hosts` içindeki adın tarayıcıdaki adla aynı olduğuna bak. (Bu adım Tailscale kurulunca bir kez
  canlı denenmeli; henüz denenmedi.)
- `ui.host: 0.0.0.0` da çalışır (parolayla) ama panel bulunduğun ağdaki her cihaza açılır; iş yeri
  ağında önerilmez.
