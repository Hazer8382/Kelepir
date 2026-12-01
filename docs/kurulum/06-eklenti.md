# Chrome eklentisi: "Kelepir'e gönder" (3 dk)

Açık ilanı tek tıkla uygulamaya gönderir: sayfa yazısı, ekran görüntüleri, ilanın fotoğrafları, ekspertiz PDF'i.
Arama sonuçları sayfasında her ilanı bir satır olarak kaydeder.

1. Chrome'da adres çubuğuna `chrome://extensions` yaz, Enter.
2. Sağ üstteki **Geliştirici modu** düğmesini aç.
3. **Paketlenmemiş öğe yükle**'ye tıkla.
4. `kelepir-radar` klasörünün içindeki `extension` klasörünü seç, **Klasör seç**.
5. Araç çubuğundaki yapboz simgesine tıkla, **Kelepir'e gönder**'i iğneyle sabitle.
6. Adres çubuğuna `chrome://settings/downloads` yaz: konum "İndirilenler" kalsın, "İndirmeden önce her dosyanın nereye kaydedileceğini sor" **kapalı** olsun.
7. Dene: bir ilan aç → Kelepir simgesi → **Kelepir'e gönder**.
8. "Gönderildi" yazmalı. `İndirilenler\Kelepir\gelen\` içinde yeni klasör oluşur. Uygulama açıksa birkaç saniyede alır.
9. Kod güncellenirse: `chrome://extensions` → Kelepir kartındaki **yenile** (↻) simgesi.

Kullanırken:
- Kısayol: **Alt+Shift+K**.
- Boya/değişen sekmesi varsa önce onu aç, sonra gönder.
- Gönderim bitene kadar o sekmede kal. Pencere kapanırsa sorun değil, iş arkada biter (simgede ✓).
- "İlan fotoğraflarını al" açıksa ilanın fotoğraflarından en çok 8'i de kaydedilir (Ayarlar'dan 0–15).

"Son 15 gün" listesi (sahibinden / arabam):
1. Aramayı aç, ilan tarihi filtresinde "son 15 gün"ü seç (fiyat, vites filtrelerini de).
2. Sonuç sayfasını en alta kadar kaydır.
3. Kelepir simgesi → **Kelepir'e gönder**: "Gönderildi: liste sayfası, 20 ilan satırı…".
4. Sonraki sayfaya geç, tekrar gönder. Her sayfa için bir tıklama yeter.

Gözcü modu: sahibinden, arabam, Borusan Next ve Spoticar aramalarını ayrı bir Windows sanal makinedeki Chrome'da kendiliğinden yeniler (varsayılan sahibinden/arabam 20 dk, Borusan Next/Spoticar 45 dk), yeni ilanları ve fiyatı değişen ilanları gönderir; model listene uyan yeni ilanları aynı sekmede açıp okur ve aramaya geri döner. Kurulum ve kullanım: `07-gozcu.md`.

Gönderme yalnız sen tıklayınca çalışır; eklenti sayfaları kendisi açmaz ve gezmez. Tek istisna Gözcü: yalnız senin izlemeye aldığın arama sekmelerini senin seçtiğin aralıkla yeniler, en çok 3. sayfaya kadar bakar ve sınırlı sayıda yeni ilanı açıp okur (düğmeye hiç tıklamaz). Hiçbir sunucuya veri göndermez; yalnız sayfadaki ekspertiz PDF'ini, ilanın sayfada görünen fotoğraflarını ve Gözcü'de yeni satırların küçük resimlerini indirir.
