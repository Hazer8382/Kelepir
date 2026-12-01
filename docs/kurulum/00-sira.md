# Kurulum sırası (~2 saat)

0. **Paneli başlatın:** proje klasöründeki `Kelepir-Baslat.cmd` dosyasına çift tıklayın (ya da `.\.venv\Scripts\python.exe -m kelepir panel` komutunu çalıştırın) → http://127.0.0.1:8765. İlk açılışta `data\secrets.yaml` ve `Downloads\Kelepir\gelen` kendiliğinden oluşur. Uygulamanın oturum açılınca kendiliğinden başlaması için: `deploy\windows\README.md`.
1. **Ayrı Gmail hesabı + uygulama şifresi** → `03-eposta.md` (15 dk)
2. **Şifrenin uygulamaya girilmesi** → `03-eposta.md` (5 dk)
3. **İlan e-postalarının yeni Gmail hesabına yönlendirilmesi** → `03-eposta.md` (10 dk)
4. **sahibinden kayıtlı aramaları** → `01-sahibinden-kayitli-arama.md` (25 dk)
5. **arabam kayıtlı aramaları** → `02-arabam-kayitli-arama.md` (20 dk)
6. **MacroDroid: telefon bildirimi → e-posta** → `04-macrodroid.md` (20 dk)
7. **Telegram botu (isteğe bağlı)** → `05-telegram.md` (10 dk). Token ve chat_id, panel > **Ayarlar** bölümüne girilir.
8. **Chrome eklentisi (hazır)** → `06-eklenti.md` (3 dk)
9. **"Son 15 gün" listesi** (sahibinden ve arabam; ilk kez hemen, sonra istediğiniz sıklıkta) → `06-eklenti.md` "Son 15 gün" (10 dk)
   - Kayıtlı aramayı açın → ilan tarihi **son 15 gün** + fiyat ve vites süzgeçleri → varsa sayfa başına 50 ilan.
   - Sayfanın sonuna kadar kaydırın → **Kelepir'e gönder** → sonraki sayfa → tekrar (her sayfa için bir tıklama).
   - Panelde ⏳ İnceleniyor olarak görünen satırları açın ve ilanı ayrıca **Kelepir'e gönder** ile gönderin: tam karar
     gelir (açılmamış ilana ❌ verilmez).
10. **Ertesi gün:** panel > **Durum** > Kaynaklar: **imap** satırında hata olmamalı ve "Son başarılı" zamanı güncel olmalıdır. Kurumsal kaynaklardan birinde "bot engeli — 24 saat istek yok" yazıyorsa herhangi bir işlem yapmanız gerekmez: uygulama o siteye 24 saat boyunca istek göndermez, ardından kendisi yeniden dener. (5 dk)

11. **Telefondan erişim (isteğe bağlı, Tailscale + panel parolası)** → `08-uzaktan-erisim.md` (15 dk)
12. **Gözcü (sanal makinedeki Chrome, 4 site: sahibinden, arabam, Borusan Next, Spoticar)** →
    `07-gozcu.md` (30 dk). Sekmeler varsayılan olarak sahibinden ve arabam'da 20, Borusan Next ve Spoticar'da 45
    dakikada bir yenilenir; model listenize uyan yeni ilanları Gözcü açıp okur. Doğrulama çıkarsa ya da Gözcü
    45 dakika boyunca sessiz kalırsa Telegram'a bildirim gelir.

- Ekran görüntüsünü / PDF'yi `Downloads\Kelepir\gelen` klasörüne bırakın; uygulama dosyayı kendisi alır.
- Şifreyi ve token'ı hiçbir zaman bir sohbete (Claude, Telegram) yazmayın.
