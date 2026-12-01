# Telegram botu (isteğe bağlı)

Panel her zaman çalışır. Telegram'ı kurarsan kararlar telefona da gelir. Token'ı ve chat_id'yi
yalnız panelde **Ayarlar**'a yazarsın; hiçbir sohbete (Claude, Telegram, e-posta) yapıştırma.

## Bot oluştur (5 dk)
1. Telegram'da **@BotFather** → `/newbot`.
2. Ad: `Kelepir Radar`. Kullanıcı adı **bot** ile bitsin (ör. `kelepir_radar_1234_bot`).
3. BotFather bir **token** verir (`123456789:AA…` gibi). Kimseyle paylaşma, sohbete yapıştırma.

## Uygulamaya bağla (5 dk)
1. Panel > **Ayarlar** > **Telegram**: token'ı yaz → **Kaydet** ("Telegram etkin" kutusu şimdilik boş kalabilir).
2. Telegram'da botunu aç → **Başlat** (`/start`). Cevap gelmez; normal.
3. Panel > **Ayarlar** > Telegram > **🔎 chat_id bul** → listede kendi sohbetini seç (son 24 saatte bota
   `/start` yazanlar görünür).
   - Olmazsa panel kapalıyken tarayıcıda aç: `https://api.telegram.org/bot<TOKEN>/getUpdates` →
     `"chat":{"id":123456789` → bu sayı chat_id'dir; Ayarlar'daki chat_id kutusuna yaz. Boşsa bota yine
     `/start` yaz, yenile. Sonra bu adresi tarayıcı geçmişinden sil.
4. **Telegram etkin** ✓ → **Kaydet**. Bot hemen dinlemeye başlar (uygulamayı yeniden başlatmak gerekmez).
5. **📨 Test mesajı gönder** → Telegram'a "✅ Kelepir Radar test mesajı…" gelmeli. Bota `/start` yaz →
   "Kelepir Radar — kullanım" gelmeli. Bot yalnız senin sohbetine cevap verir.

## Sade mod (varsayılan): Telegram'a yalnız gerçek fırsatlar gelir

Telegram'a kendiliğinden yalnız şunlar gelir (kararlar U14 ve U15–U21, `telegram.minimal: true`):

- **⭐ FIRSAT** (piyasanın en az %8 altı) ve **✅ ALINIR** (piyasanın %3–8 altı) — **sesli**.
- **⚠️ RİSKLİ AMA UCUZ** — **sessiz** (arka direkte küçük lokal boya, araç piyasanın en az %15 altında).
- **📞 ARA** — **sessiz** ve yalnız gerçek fırsatsa: model önceliği **P1 veya P2** ve fiyat piyasanın **en az %3
  altında**, ya da **favori** (Corolla 1.8 Hybrid, Clio 5, Megane 4) ve olur ihtimali **🟢**. Örneğin "fiyat
  güveni düşük, piyasanın %20-40 altında görünüyor" denen P4 araçlar (2014 Passat 254 bin km, Fiat Freemont …)
  kart olarak gelmez; panelde görünür.
- **⏳ İnceleniyor** (yalnız arama satırından bilinen, ilanı henüz okunmamış) kart olmaz: Gözcü ilanı okuyunca ya
  da sen gönderince karar gelir.
- Bir ilana **tek kart** gelir. Karar yükselirse (📞 → ✅/⭐) ya da fiyat son karttakinden **en az %3 düşerse** (ve
  hâlâ fırsatsa) bir kez daha gelir.
- **❌ ALINMAZ**, **🚨** ve gizlenen ilanlar (kaput boyalı/değişen, tavan işlemli, direk/podye/şasi işlemli, ağır
  hasarlı, LPG'li, sel/yangın kayıtlı, listede olmayan model/motor/şanzıman) kendiliğinden hiç gelmez; gizlenenler
  panelde **Elenenler**'de nedeniyle durur. Daha önce kartı gelmiş bir ilan sonradan ❌ olursa ayrıca mesaj gelmez
  (karar D17; Detay ve panel güncel kararı gösterir).
- **Kendi gönderdiğin** ilanın (Telegram'dan, eklentiyle, panelden) kartı her zaman gelir, karar ne olursa olsun.
- **Kritik uyarılar** (her olayda bir kez, hatırlatma en sık 6 saatte bir): Gözcü doğrulama bekliyor, Gözcü sessiz,
  Claude oturumu geçersiz / süresi dolmuş.
- **Gelmeyenler:** 07:45 sabah ve 21:30 akşam özeti, saatlik paketler, gece yedeği dosyası, "yeniden çalışıyor /
  yeniden izleniyor" notları, Gözcü sekme hataları, durum / test / TSB / e-posta / kaynak bildirimleri. Hepsi panelde
  (Durum) görünür; listeler ve rapor istenince gelir: `/bugun`, `/aranacaklar`, `/stok`, `/rapor`, `/durum`.

📞 kartının eşiklerini panelde **Ayarlar → Telegram bildirimleri** bölümünden değiştirebilirsin (model öncelikleri,
indirim yüzdesi; isteğe bağlı ek koşullar: fiyat güveni, bütçe olasılığı, ikisi de varsayılan olarak kapalı);
"Sade mod" kutusunu kaldırırsan eski davranışa döner (her ⭐/✅/📞/⚠️ kararı kart olarak gelir, sabah/akşam özeti ve
diğer bildirimler de gelir; ⏳ İnceleniyor ve gizlenen ilanlar yine gelmez).

## Günlük kullanım senaryoları

**Bir fırsat geldiğinde.** Her ilan için tek, kısa bir kart gelir: üstte aracın fotoğrafı (varsa), altında her
bilgi kendi satırında, en altta iki düğme:

```
✅ ALINIR
Toyota Corolla 1.8 Hybrid Dream
2020 · 148.000 km
💰 1.115.000 TL
🤝 Teklif: 1.080.000 TL
⭐ Favori · Olur: 🟢 yüksek
🎨 Boya: sol ön kapı
🔧 Değişen: yok
🧾 Tramer: 16.865 TL
[ 🔗 İlana git ]  [ 📋 Detay ]
```

- **🤝 Teklif** satırı açılış teklifidir: fiyattan en az 25.000 TL ya da %3 (hangisi büyükse) düşülür, 5.000'e
  aşağı yuvarlanır. Hedef fiyat Detay'dadır. Her ✅/⭐/📞 kartında vardır; "pazarlığa gerek yok" denmez.
- **⭐ Favori · Olur** satırı yalnız favorilerde (Corolla 1.8 Hybrid, Clio 5, Megane 4) çıkar: olur ihtimali 🟢 yüksek,
  🟡 orta, 🔴 düşük. ⭐ FIRSAT kartının ilk satırı `⭐ FIRSAT` olur.
- Yalnız arama sonucu satırından bilinen ilanlarda boya/değişen/tramer bilinmez; böyle bir ilan ancak sen
  gönderirsen kart olur ve üç satır yerine tek satır gelir: `🎨 Boya / değişen / tramer: ilanda bak`. Bilinmeyen tek
  bilgi "bilinmiyor" yazar.
- Kartta şehir, uzaklık, gerekçe ya da soru yoktur. **🔗 İlana git** ilanı tarayıcıda açar; **📋 Detay** tüm analizi
  karta yanıt olarak getirir: kilit ekranı satırı (ör.
  `✅ ALINIR · Corolla Hybrid 2020 · 1.199.000 TL · Konya · piyasanın %10 altı → HEMEN ARA`), bütçe senaryoları,
  hasar özeti, fiyat, teklif ve hedef fiyat, sorular, satıcıya kopyalanabilir mesaj ve favorilerde yakın bakım
  masrafları. Referans ile uzaklık hiçbir yerde gösterilmez; il/ilçe gösterilir. Düğmeler bu Detay mesajının altındadır:
- **⭐ Takibe al** — fiyat değişince haber verir (`/takip`).
- **💬 Not ekle** — sonra yazdığın mesaj o ilana not olur (ör. "tavan boyalı, tramer 2023 12 bin, LPG yok");
  karar yeniden hesaplanır ve değişiklik ayrıca bildirilir (ör. "ARA → ❌ ALINMAZ: + tavan boyalı").
  Ekspertiz raporu yoksa da ✅ ALINIR gelebilir: kaput, tavan ve direkler ilanda (hasar şeması / açıklama) temiz
  görünüyorsa; o zaman ilk iş "📄 Ekspertiz raporu iste". Kaput, tavan ya da direk bilinmiyorsa 📞 ARA olur.
- **❌ Elendi** / **🙈 Geç ▾** (pahalı/uzak/km/renk) — listeden çıkar.
- **📞 Sonuç ▾** — satılmış / cevap yok / X'e iner / ekspertiz gönderecek.
- **🔁 Yeniden** — derin analizi (Claude) yeniden çalıştırır.
- **📄 Ekspertiz** — rapor PDF'ini gönderirsin; rapor ilk aşamada okunur, karar güncellenir.

Bir karta ya da Detay mesajına **yanıt** (reply) olarak yazdığın her şey de o ilana not olur.

**Satıcıyı aradın.** Detay'daki soruları sor, cevabı karta ya da Detay mesajına yanıt olarak yaz. Örnek:
"kaput tavan orijinal, ekspertiz var, pazarlık 30 bin". Kural motoru notu okur; olumsuz cümleler
("ağır hasar kaydı yoktur", "LPG'siz") olumsuz sayılır.

**Kendi bulduğun ilanı sordurmak.** Bota ilanın ekran görüntülerini (tercihen **dosya olarak**, Telegram
fotoğrafı sıkıştırır), metnini ya da kurumsal ilan linkini gönder; birkaç parçayı arka arkaya atabilirsin.
90 sn bekleyince ya da `/bitti` yazınca analiz başlar: önce hızlı karar (saniyeler), sonra derin analiz
(dakikalar) aynı mesaja yanıt olarak gelir. sahibinden/arabam linki açılmaz; bot ne göndermen gerektiğini
yazar (bilgi tablosu, boya şeması, açıklama, ekspertiz) ya da eklentiyle göndermeni önerir.

**Akşam raporu.** `/rapor` yazınca gelir: yarın aranacaklar, en iyi 5 yeni aday, takiptekilerdeki fiyat
değişimleri, tek satır sağlık ve Gözcü satırı, "bugün N ilan filtre 1–4'te elendi" sayıları ve bugünün ❌ ALINMAZ
ilanları (model · yıl · fiyat · ana neden). Sade mod kapalıyken 07:45'te "Gece gelenler" ve 21:30'da bu rapor
kendiliğinden de gelir.

**Gözcü uyarıları** (sanal makinedeki Chrome, `07-gozcu.md`):
- `🧩 Gözcü: sahibinden.com doğrulama bekliyor` — sekme durdu. VM'de sekmeye git, doğrulamayı kendin yap,
  eklentide **Yeniden başlat**. Sade modda en sık 6 saatte bir hatırlatılır (en çok 3 kez); düzelince mesaj gelmez
  (sade mod kapalıyken 2 saatte bir hatırlatılır ve sessiz `✅ Gözcü: … yeniden izleniyor.` gelir).
- `🔕 Gözcü sessiz` — etkin saatlerde (07:00–24:00) 45 dakikadır ne durum ne ilan geldi: VM, Chrome ya da senkron
  durmuş olabilir. Sade modda en sık 6 saatte bir tekrarlanır; yeniden haber gelince mesaj gelmez.
- Yalnız sade mod kapalıyken: `⚠️ Gözcü: … sekmesinde hata` (sekme kapandı, başka sayfaya geçti ya da açılmadı;
  bağlantı hatasında Gözcü kendisi yeniden dener, 30 dakika sürerse haber gelir) ve `✅ Gözcü yeniden haber veriyor`.
  Sade modda sekme hataları Durum sayfasında ve `/durum`'da görünür.

## Komutlar
- `/bugun` — bugünün ⭐ / ✅ / 📞 / ⚠️ kararları ve kaç ilanın ⏳ incelendiği.
- `/aranacaklar` (kısa yol `/ara`) — aranacaklar listesi ve durumları.
- `/stok` — kurumsal sitelerin mevcut stoğundaki en iyi adaylar (bunlar için bildirim gelmez).
- `/takip` — takip ettiğin ilanlar. `/karsilastir` — adayları karşılaştır. `/piyasa` — piyasa özeti.
- `/rapor` — akşam raporunu şimdi gönder. `/durum` — sistem durumu. `/ekspertizler` — ekspertiz dosyaları.
- `/kaynak` — kurumsal kaynakları düğmelerle aç/kapat.
- `/eklenti` — Chrome eklentisinin kullanımı. `/aldim` — aracı aldım (bildirimler durur). `/yardim` — yardım.

## Sessize al / aç
- `/sessiz` → 2 saat her şey sessiz gelir (✅ ALINIR dahil). `/sessiz 5` → 5 saat. `/sessiz kapat` → normal.
- `/duraklat` → otomatik tarama durur; gönderdiğin ilanlar yine analiz edilir. `/devam` → devam.
- `/ayar az` · `/ayar normal` · `/ayar cok` → günde en çok 4 · 8 · 15 sesli bildirim (şu an yalnız ✅ ALINIR
  sesli geldiği ve ✅ bu sınıra takılmadığı için pratikte etkisi yok).
- 23:00–08:00: yalnız ✅ ALINIR sesli gelir (sade mod kapalıyken bir de 07:45 özeti). 📞 / ⚠️ kartları her saatte
  sessiz ve hemen gelir (saatlik paket yok).

## Token sızarsa
@BotFather → `/token` → yeni token → panel > **Ayarlar** > Telegram'a yaz → **Kaydet** (bot yeni token'la
hemen yeniden bağlanır).
