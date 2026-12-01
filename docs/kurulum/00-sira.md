# Kurulum sırası (~2 saat)

0. **Paneli başlat:** proje klasöründe `Kelepir-Baslat.cmd`'ye çift tıkla (ya da `.\.venv\Scripts\python.exe -m kelepir panel`) → http://127.0.0.1:8765. İlk açılışta `data\secrets.yaml` ve `Downloads\Kelepir\gelen` kendiliğinden oluşur. Oturum açılınca kendiliğinden başlasın: `deploy\windows\README.md`.
1. **Ayrı Gmail + uygulama şifresi** → `03-eposta.md` (15 dk)
2. **Şifreyi uygulamaya gir** → `03-eposta.md` (5 dk)
3. **İlan e-postalarını yeni Gmail'e yönlendir** → `03-eposta.md` (10 dk)
4. **sahibinden kayıtlı aramaları** → `01-sahibinden-kayitli-arama.md` (25 dk)
5. **arabam kayıtlı aramaları** → `02-arabam-kayitli-arama.md` (20 dk)
6. **MacroDroid: telefon bildirimi → e-posta** → `04-macrodroid.md` (20 dk)
7. **Telegram botu (isteğe bağlı)** → `05-telegram.md` (10 dk). Token ve chat_id panel > **Ayarlar**'a girilir.
8. **Chrome eklentisi (hazır)** → `06-eklenti.md` (3 dk)
9. **"Son 15 gün" listesi** (sahibinden ve arabam, ilk kez hemen, sonra istediğin sıklıkta) → `06-eklenti.md` "Son 15 gün" (10 dk)
   - Kayıtlı aramayı aç → ilan tarihi **son 15 gün** + fiyat ve vites süzgeçleri → varsa sayfa başına 50 ilan.
   - Sayfanın sonuna kadar kaydır → **Kelepir'e gönder** → sonraki sayfa → tekrar (her sayfa bir tıklama).
   - Panelde ⏳ İnceleniyor çıkan satırları aç, ilanı ayrıca **Kelepir'e gönder**: tam karar gelir (açılmamış
     ilana ❌ verilmez).
10. **Ertesi gün:** panel > **Durum** > Kaynaklar: **imap** satırında hata yok, "Son başarılı" yeni mi? Kurumsal kaynaklardan birinde "bot engeli — 24 saat istek yok" yazıyorsa bir şey yapma: uygulama o siteye 24 saat dokunmaz, sonra kendisi dener. (5 dk)

11. **Telefondan erişim (isteğe bağlı, Tailscale + panel parolası)** → `08-uzaktan-erisim.md` (15 dk)
12. **Gözcü (sanal makinedeki Chrome, 4 site: sahibinden, arabam, Borusan Next, Spoticar)** →
    `07-gozcu.md` (30 dk). Sekmeler varsayılan olarak sahibinden ve arabam'da 20, Borusan Next ve Spoticar'da 45
    dakikada bir yenilenir; model listene uyan yeni ilanları Gözcü açıp okur. Doğrulama çıkarsa ya da Gözcü
    45 dakika sessiz kalırsa Telegram'a haber gelir.

- Ekran görüntüsü / PDF'yi `Downloads\Kelepir\gelen` klasörüne at; uygulama kendisi alır.
- Şifre ve token'ı asla sohbete (Claude, Telegram) yazma.
