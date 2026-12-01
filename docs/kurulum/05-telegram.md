# Telegram botu (isteğe bağlı)

Panel her zaman çalışır. Telegram kurulursa kararlar telefona da gelir. Token ve chat_id yalnızca
paneldeki **Ayarlar** sayfasına girilir; bu bilgileri hiçbir sohbete (Claude, Telegram, e-posta) yapıştırmayın.

## Bot oluşturma (5 dk)
1. Telegram'da **@BotFather** → `/newbot`.
2. Ad: `Kelepir Radar`. Kullanıcı adı **bot** ile bitmelidir (ör. `kelepir_radar_1234_bot`).
3. BotFather bir **token** verir (`123456789:AA…` gibi). Bu token'ı kimseyle paylaşmayın, hiçbir sohbete yapıştırmayın.

## Uygulamaya bağlama (5 dk)
1. Panel > **Ayarlar** > **Telegram**: token'ı girin → **Kaydet** ("Telegram etkin" kutusu şimdilik boş kalabilir).
2. Telegram'da botunuzu açın → **Başlat** (`/start`). Yanıt gelmemesi normaldir.
3. Panel > **Ayarlar** > Telegram > **🔎 chat_id bul** → listeden kendi sohbetinizi seçin (son 24 saatte bota
   `/start` yazan sohbetler görünür).
   - Bu yöntem çalışmazsa panel kapalıyken tarayıcıda şu adresi açın: `https://api.telegram.org/bot<TOKEN>/getUpdates` →
     `"chat":{"id":123456789` → bu sayı chat_id değeridir; Ayarlar'daki chat_id kutusuna girin. Sonuç boşsa bota yeniden
     `/start` yazıp sayfayı yenileyin. Ardından bu adresi tarayıcı geçmişinden silin.
4. **Telegram etkin** ✓ → **Kaydet**. Bot hemen dinlemeye başlar (uygulamayı yeniden başlatmak gerekmez).
5. **📨 Test mesajı gönder** → Telegram'a "✅ Kelepir Radar test mesajı…" mesajı gelmelidir. Bota `/start` yazın →
   "Kelepir Radar — kullanım" mesajı gelmelidir. Bot yalnızca sizin sohbetinize yanıt verir.

## Sade mod (varsayılan): Telegram'a yalnızca gerçek fırsatlar gelir

Telegram'a kendiliğinden yalnızca şunlar gönderilir (kararlar U14 ve U15–U21, `telegram.minimal: true`):

- **⭐ FIRSAT** (piyasanın en az %8 altı) ve **✅ ALINIR** (piyasanın %3–8 altı) — **sesli**.
- **⚠️ RİSKLİ AMA UCUZ** — **sessiz** (arka direkte küçük lokal boya, araç piyasanın en az %15 altında).
- **📞 ARA** — **sessiz** ve yalnızca gerçek fırsatsa: model önceliği **P1 veya P2** ve fiyat piyasanın **en az %3
  altında** ya da araç **favori** (Corolla 1.8 Hybrid, Clio 5, Megane 4) ve olur ihtimali **🟢**. Örneğin "fiyat
  güveni düşük, piyasanın %20-40 altında görünüyor" denen P4 araçlar (2014 Passat 254 bin km, Fiat Freemont …)
  kart olarak gönderilmez; panelde görünür.
- **⏳ İnceleniyor** (yalnızca arama satırından bilinen, ilan sayfası henüz okunmamış) ilanlar için kart gönderilmez:
  Gözcü ilanı okuduğunda ya da ilanı siz gönderdiğinizde karar gelir.
- Bir ilan için **tek kart** gönderilir. Karar yükselirse (📞 → ✅/⭐) ya da fiyat son karttakinden **en az %3 düşerse** (ve
  ilan hâlâ fırsatsa) bir kez daha gönderilir.
- **❌ ALINMAZ**, **🚨** ve gizlenen ilanlar (kaput boyalı/değişen, tavan işlemli, direk/podye/şasi işlemli, ağır
  hasarlı, LPG'li, sel/yangın kayıtlı, listede olmayan model/motor/şanzıman) kendiliğinden hiçbir zaman gönderilmez;
  gizlenen ilanlar panelde **Elenenler** bölümünde gerekçesiyle birlikte durur. Daha önce kartı gönderilmiş bir ilan
  sonradan ❌ olursa ayrıca mesaj gönderilmez (karar D17; Detay ve panel güncel kararı gösterir).
- **Kendi gönderdiğiniz** ilanın (Telegram'dan, eklentiyle, panelden) kartı, karar ne olursa olsun her zaman gönderilir.
- **Kritik uyarılar** (her olayda bir kez; hatırlatma en sık 6 saatte bir): Gözcü doğrulama bekliyor, Gözcü sessiz,
  Claude oturumu geçersiz / süresi dolmuş.
- **Gönderilmeyenler:** 07:45 sabah ve 21:30 akşam özeti, saatlik paketler, gece yedeği dosyası, "yeniden çalışıyor /
  yeniden izleniyor" notları, Gözcü sekme hataları, durum / test / TSB / e-posta / kaynak bildirimleri. Bunların tümü
  panelde (Durum) görünür; listeler ve rapor istendiğinde gönderilir: `/bugun`, `/aranacaklar`, `/stok`, `/rapor`, `/durum`.

📞 kartının eşiklerini panelde **Ayarlar → Telegram bildirimleri** bölümünden değiştirebilirsiniz (model öncelikleri,
indirim yüzdesi; isteğe bağlı ek koşullar: fiyat güveni ve bütçe olasılığı, ikisi de varsayılan olarak kapalı).
"Sade mod" kutusunun işareti kaldırılırsa eski davranışa dönülür (her ⭐/✅/📞/⚠️ kararı kart olarak gönderilir, sabah/akşam
özeti ve diğer bildirimler de gelir; ⏳ İnceleniyor ve gizlenen ilanlar yine gönderilmez).

## Günlük kullanım senaryoları

**Bir fırsat geldiğinde.** Her ilan için tek ve kısa bir kart gönderilir: üstte aracın fotoğrafı (varsa), altında her
bilgi ayrı bir satırda, en altta iki düğme:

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

- **🤝 Teklif** satırı açılış teklifidir: fiyattan en az 25.000 TL ya da %3 (hangisi büyükse) düşülür ve sonuç 5.000'e
  aşağı yuvarlanır. Hedef fiyat Detay bölümündedir. Bu satır her ✅/⭐/📞 kartında bulunur; "pazarlığa gerek yok" denmez.
- **⭐ Favori · Olur** satırı yalnızca favorilerde (Corolla 1.8 Hybrid, Clio 5, Megane 4) çıkar: olur ihtimali 🟢 yüksek,
  🟡 orta, 🔴 düşük. ⭐ FIRSAT kartının ilk satırı `⭐ FIRSAT` olur.
- Yalnızca arama sonucu satırından bilinen ilanlarda boya/değişen/tramer bilgisi bilinmez; böyle bir ilan ancak siz
  gönderirseniz kart olur ve üç satır yerine tek satır gelir: `🎨 Boya / değişen / tramer: ilanda bak`. Bilinmeyen tek
  bir bilgi için "bilinmiyor" yazılır.
- Kartta şehir, uzaklık, gerekçe ya da soru yer almaz. **🔗 İlana git** ilanı tarayıcıda açar; **📋 Detay** tüm analizi
  karta yanıt olarak getirir: kilit ekranı satırı (ör.
  `✅ ALINIR · Corolla Hybrid 2020 · 1.199.000 TL · Konya · piyasanın %10 altı → HEMEN ARA`), bütçe senaryoları,
  hasar özeti, fiyat, teklif ve hedef fiyat, sorular, satıcıya gönderilmek üzere kopyalanabilir mesaj ve favorilerde
  yakın bakım masrafları. Referans ile olan uzaklık hiçbir yerde gösterilmez; il/ilçe gösterilir. Düğmeler bu Detay mesajının altındadır:
- **⭐ Takibe al** — fiyat değiştiğinde bildirim gönderir (`/takip`).
- **💬 Not ekle** — ardından yazdığınız mesaj o ilana not olarak eklenir (ör. "tavan boyalı, tramer 2023 12 bin, LPG yok");
  karar yeniden hesaplanır ve değişiklik ayrıca bildirilir (ör. "ARA → ❌ ALINMAZ: + tavan boyalı").
  Ekspertiz raporu olmasa da ✅ ALINIR kararı verilebilir: kaput, tavan ve direkler ilanda (hasar şeması / açıklama) temiz
  görünüyorsa. Bu durumda ilk adım "📄 Ekspertiz raporu iste" olur. Kaput, tavan ya da direk bilinmiyorsa karar 📞 ARA olur.
- **❌ Elendi** / **🙈 Geç ▾** (pahalı/uzak/km/renk) — ilanı listeden çıkarır.
- **📞 Sonuç ▾** — satılmış / cevap yok / X'e iner / ekspertiz gönderecek.
- **🔁 Yeniden** — derin analizi (Claude) yeniden çalıştırır.
- **📄 Ekspertiz** — rapor PDF'ini göndermenizi sağlar; rapor ilk aşamada okunur ve karar güncellenir.

Bir karta ya da Detay mesajına **yanıt** (reply) olarak yazdığınız her şey de o ilana not olarak eklenir.

**Satıcıyla görüştükten sonra.** Detay bölümündeki soruları satıcıya sorun ve aldığınız cevabı karta ya da Detay
mesajına yanıt olarak yazın. Örnek: "kaput tavan orijinal, ekspertiz var, pazarlık 30 bin". Kural motoru notu okur;
olumsuz cümleler ("ağır hasar kaydı yoktur", "LPG'siz") olumsuz olarak değerlendirilir.

**Kendi bulduğunuz bir ilanın değerlendirilmesi.** Bota ilanın ekran görüntülerini (tercihen **dosya olarak**; Telegram
fotoğrafları sıkıştırır), metnini ya da kurumsal ilan bağlantısını gönderin; birkaç parçayı art arda gönderebilirsiniz.
90 sn beklendiğinde ya da `/bitti` yazıldığında analiz başlar: önce hızlı karar (saniyeler içinde), ardından derin analiz
(dakikalar içinde) aynı mesaja yanıt olarak gelir. sahibinden/arabam bağlantıları açılmaz; bot hangi bilgilerin
gönderilmesi gerektiğini yazar (bilgi tablosu, boya şeması, açıklama, ekspertiz) ya da ilanın eklentiyle gönderilmesini önerir.

**Akşam raporu.** `/rapor` yazıldığında gönderilir: yarın aranacak ilanlar, en iyi 5 yeni aday, takip edilen ilanlardaki
fiyat değişimleri, tek satırlık sağlık ve Gözcü durumu, "bugün N ilan filtre 1–4'te elendi" sayıları ve günün ❌ ALINMAZ
ilanları (model · yıl · fiyat · ana neden). Sade mod kapalıyken 07:45'te "Gece gelenler" özeti ve 21:30'da bu rapor
kendiliğinden de gönderilir.

**Gözcü uyarıları** (sanal makinedeki Chrome, `07-gozcu.md`):
- `🧩 Gözcü: sahibinden.com doğrulama bekliyor` — sekme durmuştur. Sanal makinede ilgili sekmeye gidin, doğrulamayı
  kendiniz tamamlayın ve eklentide **Yeniden başlat** düğmesine basın. Sade modda en sık 6 saatte bir hatırlatılır (en çok
  3 kez); sorun giderildiğinde mesaj gönderilmez (sade mod kapalıyken 2 saatte bir hatırlatılır ve sessiz
  `✅ Gözcü: … yeniden izleniyor.` mesajı gönderilir).
- `🔕 Gözcü sessiz` — etkin saatlerde (07:00–24:00) 45 dakikadır ne durum bilgisi ne de ilan gelmiştir: sanal makine,
  Chrome ya da senkronizasyon durmuş olabilir. Sade modda en sık 6 saatte bir tekrarlanır; Gözcü yeniden bilgi
  gönderdiğinde mesaj gönderilmez.
- Yalnızca sade mod kapalıyken: `⚠️ Gözcü: … sekmesinde hata` (sekme kapandı, başka bir sayfaya geçti ya da açılmadı;
  bağlantı hatasında Gözcü kendisi yeniden dener, hata 30 dakika sürerse bildirim gönderilir) ve `✅ Gözcü yeniden haber veriyor`.
  Sade modda sekme hataları Durum sayfasında ve `/durum` komutunda görünür.

## Komutlar
- `/bugun` — bugünün ⭐ / ✅ / 📞 / ⚠️ kararları ve kaç ilanın ⏳ incelendiği.
- `/aranacaklar` (kısa yol `/ara`) — aranacaklar listesi ve durumları.
- `/stok` — kurumsal sitelerin mevcut stoğundaki en iyi adaylar (bunlar için bildirim gönderilmez).
- `/takip` — takip ettiğiniz ilanlar. `/karsilastir` — adayları karşılaştırır. `/piyasa` — piyasa özeti.
- `/rapor` — akşam raporunu hemen gönderir. `/durum` — sistem durumu. `/ekspertizler` — ekspertiz dosyaları.
- `/kaynak` — kurumsal kaynakları düğmelerle açar/kapatır.
- `/eklenti` — Chrome eklentisinin kullanımı. `/aldim` — aracın satın alındığını bildirir (bildirimler durur). `/yardim` — yardım.

## Sessize alma / açma
- `/sessiz` → 2 saat boyunca tüm bildirimler sessiz gelir (✅ ALINIR dahil). `/sessiz 5` → 5 saat. `/sessiz kapat` → normal.
- `/duraklat` → otomatik tarama durur; gönderdiğiniz ilanlar yine analiz edilir. `/devam` → tarama devam eder.
- `/ayar az` · `/ayar normal` · `/ayar cok` → günde en çok 4 · 8 · 15 sesli bildirim (şu anda yalnızca ✅ ALINIR
  sesli geldiği ve ✅ bu sınıra takılmadığı için pratikte etkisi yoktur).
- 23:00–08:00: yalnızca ✅ ALINIR sesli gelir (sade mod kapalıyken ayrıca 07:45 özeti). 📞 / ⚠️ kartları her saatte
  sessiz ve hemen gönderilir (saatlik paket yoktur).

## Token'ın başkalarının eline geçmesi durumunda
@BotFather → `/token` → yeni token → panel > **Ayarlar** > Telegram bölümüne girin → **Kaydet** (bot yeni token ile
hemen yeniden bağlanır).
