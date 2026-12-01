# Windows'ta otomatik çalışma

Kelepir Radar, Claude Code'dan bağımsız ayrı bir programdır. VS Code kapalıyken de çalışır.
Claude analizleri, bilgisayardaki kendi Claude oturumunla yapılır.

## Elle başlatma

- `Kelepir-Baslat.cmd` dosyasına çift tıkla. Panel açılır: http://127.0.0.1:8765
- Program çökerse 30 saniye sonra kendini yeniden başlatır.
- Kapatmak için pencereyi kapat.

## Oturum açılınca otomatik başlasın

PowerShell'de, proje klasöründe şunu çalıştır:

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\windows\install-autostart.ps1
```

- Windows'a giriş yaptıktan 1 dakika sonra küçültülmüş bir pencerede başlar ve çökerse yeniden başlar.
- Hemen başlatmak için: `Start-ScheduledTask -TaskName 'Kelepir Radar'`
- Kaldırmak için: `powershell -ExecutionPolicy Bypass -File .\deploy\windows\uninstall-autostart.ps1`
- Kayıtlar: `data\logs\supervisor.log`

## Sunucu modu: eklenti yakalamalarını VM'e gönderme

Uygulama sunucuda (VM) çalışırken Chrome eklentisi yakaladığı ilanları yine bu PC'deki
`Downloads\Kelepir\gelen` klasörüne kaydeder. Senkron bu klasörü VM'e taşır.

- **Başlat:** `Kelepir-Senkron.cmd` dosyasına çift tıkla. Her dakika bitmiş yakalamaları VM'e gönderir; gönderilenler PC'de `Downloads\Kelepir\gonderildi` klasörüne taşınır.
- **Bitmiş sayılma:** `meta.json` varsa ya da 2 dakikadır değişmiyorsa. Yarım klasör gönderilmez.
- **Kayıtlar:** `Downloads\Kelepir\senkron.log`
- **Oturum açılınca kendiliğinden başlasın istersen:** `Win+R` → `shell:startup` → açılan klasöre `Kelepir-Senkron.cmd` için bir kısayol koy.
- PC kapalıyken sadece eklenti yakalamaları bekler. Telegram'a atılan görseller ve sunucunun kendi taramaları PC'den bağımsızdır.

## Bilmen gerekenler

- PC kapalıyken ya da uyku modundayken yeni ilan toplanmaz. Veriler silinmez (`data\kelepir.db`), program tekrar açılınca kaldığı yerden devam eder.
- 7/24 çalışması için Linux/Docker kurulumu: `deploy/install/linux/` (`docs/kurulum/README-kurulum.md`).
- Telefondan açmak (Tailscale + panel parolası): `docs/kurulum/08-uzaktan-erisim.md`.
