# Chrome eklentisi: "Kelepir'e gönder" (3 dk)

Açık ilanı tek tıklamayla uygulamaya gönderir: sayfa metni, ekran görüntüleri, ilanın fotoğrafları, ekspertiz PDF'i.
Arama sonuçları sayfasında her ilanı bir satır olarak kaydeder.

1. Chrome'da adres çubuğuna `chrome://extensions` yazın ve Enter tuşuna basın.
2. Sağ üstteki **Geliştirici modu** düğmesini açın.
3. **Paketlenmemiş öğe yükle** düğmesine tıklayın.
4. `kelepir-radar` klasörünün içindeki `extension` klasörünü seçin ve **Klasör seç** düğmesine basın.
5. Araç çubuğundaki yapboz simgesine tıklayın ve **Kelepir'e gönder** eklentisini raptiye simgesiyle sabitleyin.
6. Adres çubuğuna `chrome://settings/downloads` yazın: konum "İndirilenler" olarak kalmalı, "İndirmeden önce her dosyanın nereye kaydedileceğini sor" seçeneği **kapalı** olmalıdır.
7. Deneme: bir ilan açın → Kelepir simgesi → **Kelepir'e gönder**.
8. "Gönderildi" mesajı görünmelidir. `İndirilenler\Kelepir\gelen\` içinde yeni bir klasör oluşur. Uygulama açıksa gönderimi birkaç saniye içinde alır.
9. Kod güncellendiğinde: `chrome://extensions` → Kelepir kartındaki **yenile** (↻) simgesi.

Kullanım:
- Kısayol: **Alt+Shift+K**.
- Boya/değişen sekmesi varsa önce bu sekmeyi açın, ardından gönderin.
- Gönderim tamamlanana kadar aynı sekmede kalın. Açılır pencere kapanırsa sorun olmaz; işlem arka planda tamamlanır (simgede ✓).
- "İlan fotoğraflarını al" seçeneği açıksa ilanın fotoğraflarından en çok 8 tanesi de kaydedilir (Ayarlar'dan 0–15).

"Son 15 gün" listesi (sahibinden / arabam):
1. Aramayı açın ve ilan tarihi filtresinde "son 15 gün" seçeneğini (ayrıca fiyat ve vites filtrelerini) seçin.
2. Sonuç sayfasını en alta kadar kaydırın.
3. Kelepir simgesi → **Kelepir'e gönder**: "Gönderildi: liste sayfası, 20 ilan satırı…".
4. Sonraki sayfaya geçin ve yeniden gönderin. Her sayfa için bir tıklama yeterlidir.

Gözcü modu: sahibinden, arabam, Borusan Next ve Spoticar aramalarını ayrı bir Windows sanal makinedeki Chrome'da kendiliğinden yeniler (varsayılan: sahibinden/arabam 20 dk, Borusan Next/Spoticar 45 dk), yeni ilanları ve fiyatı değişen ilanları gönderir; model listenize uyan yeni ilanları aynı sekmede açıp okur ve ardından aramaya geri döner. Kurulum ve kullanım: `07-gozcu.md`.

Gönderim yalnızca siz tıkladığınızda çalışır; eklenti sayfaları kendiliğinden açmaz ve gezinmez. Tek istisna Gözcü'dür: yalnızca sizin izlemeye aldığınız arama sekmelerini sizin belirlediğiniz aralıkla yeniler, en çok 3. sayfaya kadar bakar ve sınırlı sayıda yeni ilanı açıp okur (hiçbir düğmeye tıklamaz). Hiçbir sunucuya veri göndermez; yalnızca sayfadaki ekspertiz PDF'ini, ilanın sayfada görünen fotoğraflarını ve Gözcü'de yeni satırların küçük resimlerini indirir.
