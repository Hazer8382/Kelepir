# Kelepir'e gönder (Chrome eklentisi)

Açık ilanı ya da arama sonuçları sayfasını tek tıkla Kelepir Radar'a gönderir. Gönderme yalnız sen
tıklayınca çalışır. **Gözcü modu** senin seçtiğin arama sekmelerini sabit aralıkla yeniler, yalnız
yeni ilanları ve fiyatı değişen ilanları gönderir; 1.3 ile modellerinden yeni bir ilan çıkınca onu
aynı sekmede açıp okur, 1.3.2 ile okuduğu sayfanın ekran görüntüsünü de alır ve klasöre gelen yeni
sürümü kendisi yükler; 1.3.3 ile ekran görüntüsü izni Gözcü bölümündeki bir düğmeyle bir kez verilir
(kurulum: `docs/kurulum/07-gozcu.md`). 1.4 ile Telegram'dan ya da panelden gönderdiğin ilan
bağlantısını Gözcü açıp okur (aşağıda "Bağlantı istekleri"). 1.5 ile isteğe bağlı **uygulama
bağlantısı**: adres ve eşleşme kodu girilince gönderimler doğrudan uygulamaya gider (aşağıda
"Uygulama bağlantısı"); girilmezse her şey bugünkü gibi İndirilenler klasörüyle çalışır.

## Kurulum
1. Chrome'da `chrome://extensions` adresini aç.
2. Sağ üstte **Geliştirici modu**'nu aç.
3. **Paketlenmemiş öğe yükle** → `kelepir-radar` içindeki `extension` klasörünü seç.
4. Yapboz simgesine tıkla, **Kelepir'e gönder**'i iğneyle sabitle.
5. `chrome://settings/downloads`: "İndirmeden önce her dosyanın nereye kaydedileceğini sor" **kapalı** kalsın.

## Kullanım
1. İlanı aç (sahibinden, arabam, letgo, Renew, Otokoç, Toyota…).
2. Boya/değişen sekmesi varsa aç; ekran görüntüsüne de girer.
3. Kelepir simgesine tıkla (ya da Alt+Shift+K).
4. İstersen not yaz (satıcının söyledikleri).
5. **Kelepir'e gönder**. "Gönderildi" yazınca bitti. Pencere kapansa da arkada biter.
6. Bitene kadar o sekmede kal: başka sekmeye ya da ilana geçersen ekran görüntüleri orada durur.

### "Son 15 gün" liste sayfası
1. sahibinden ya da arabam'da aramanı yap; ilan tarihi "son 15 gün" (ve fiyat, vites) filtresini seç.
2. Sonuç sayfasını aç. Varsa sayfa başına 50 ilan seç.
3. Sayfayı en alta kadar kaydır (satırlar ve resimler yüklensin).
4. Kelepir simgesi → **Kelepir'e gönder**. "Gönderildi: liste sayfası, 20 ilan satırı…" yazar.
5. Sonraki sayfaya geç, 3-4'ü tekrarla: her sonuç sayfası için bir tıklama.

Eklenti sayfaları kendisi açmaz, gezmez: yalnız açık olan sayfayı kaydeder.

### Gözcü modu (1.2 / 1.3 / 1.3.2 / 1.3.3)
Ayrı bir Windows sanal makinedeki Chrome'da kullanılır (adımlar: `docs/kurulum/07-gozcu.md`).
1. sahibinden ya da arabam'da filtreli aramanı aç: en yeni ilanlar önce, giriş yapmadan. (Gözcü
   yalnız bu iki sitede çalışır.) İzlenen aramalar aynı pencerede olabilir.
2. Kelepir simgesi → Gözcü bölümü → **Bu sekmeyi izle**. Chrome o site için izin sorar: **İzin ver**.
   (İzin penceresi açılır pencereyi kapatırsa sorun yok: izleme yine başlar.)
   Gözcü bilgisayarında bir kez: Gözcü bölümünde **Ekran görüntüsü iznini ver** → Chrome "tüm sitelerdeki
   verileri okuma" iznini sorar → **İzin ver**. (Gözcü, açtığı ilanın ekran görüntüsünü alabilsin diye;
   kendi bilgisayarında verme.) Bölümde "Ekran görüntüsü izni: verildi" yazar; izin tarayıcı yeniden
   başlayınca ve güncellemelerde kalır.
3. İlk taramadaki ilanlar uygulamaya sessizce gider. Sonra sekme kendi aralığıyla (varsayılan
   20 dk; sekme satırında **Aralık** ile 5–60) ve yalnız etkin saatlerde (varsayılan 07:00–24:00)
   yenilenir; yalnız yeni ilanlar ve fiyatı değişen ilanlar gider.
4. 1. sayfadaki ilanların hepsi yeniyse 2. sayfaya (gerekirse 3.'ye) da bakar, daha önce gördüğü
   ilk ilanda durur, sonra 1. sayfaya döner. Arama bağlantındaki filtreler aynen kalır.
5. Modellerinden (Corolla, Clio, Megane… öncelik listesi ve favoriler; 1.0 motorlar hariç, km'si
   modelin sınırını aşan ilan açılmaz) yeni bir ilan çıkınca onu aynı
   sekmede açıp okur: açıklama, boya/değişen bölümü, hasar şeması, bilgiler, en çok 6 fotoğraf,
   ekspertiz bağlantısı. Yenilemede en çok 3 ilan; sitede saatte en çok 8; iki sayfa arasında en
   az 20 sn. Hiçbir düğmeye basmaz ("telefonu göster" dahil). Kalan ilanlar sırada bekler, sonraki
   yenilemelerde okunur. Sonra aramaya döner.
   1.3.2: her ilan sayfasının ekran görüntüsünü alır: sayfanın üstü (başlık, fiyat, ana fotoğraf,
   bilgiler) ve sayfada görünüyorsa boya/değişen (hasar) bölümü: sayfayı yalnız o bölüme kaydırır,
   tıklamaz, kapalı sekmeyi açmaz. Chrome yalnız pencerenin **önündeki** sekmeyi görüntüler: Gözcü
   (1.3.3) her görüntüden önce izlenen sekmeyi ve penceresini öne getirir, öyle bırakır (Gözcü
   bilgisayarındaki Chrome yalnız Gözcü'nündür). Ekran görüntüsü yalnız **izin** varken alınır: 2.
   adımdaki ekran görüntüsü izni; o yoksa yalnız Kelepir simgesine tıklanmış sekmede (bu da tarayıcı ya
   da eklenti yeniden başlayınca düşer). Tek renk (boş) görüntü — küçültülmüş pencere, kilitli ekran —
   kaydedilmez. Olmazsa ilan yine okunur, yalnız ekran görüntüsü olmaz (`meta.json`'da "Ekran görüntüsü
   alınamadı" ve nedeni yazar).
6. Birden çok sekme izlenebilir; ilk yenilemeleri araya yayılır. (1.3.1: daha önce izlenen başka
   sitelerin sekmeleri ve listeleri güncellemeden sonra ve tarayıcı açılışında kendiliğinden silinir.)
7. Doğrulama, robot sorusu, giriş ya da "erişim engellendi" sayfası (ilan sayfasında da) çıkarsa o
   sekme **durur** ("doğrulama bekliyor"). **Sekmeye git** → sayfada kendin çöz → **Yeniden başlat**
   (sekme aramaya kendisi döner).
8. Listede her sekmenin durumu: izleniyor / doğrulama bekliyor / hata / duraklatıldı, son yenileme,
   aralık, 24 saatteki yeni ilan sayısı, son 1 saatte okunan ve sırada bekleyen ilan sayfası.
   **Durdur** izlemeyi bitirir.
9. Güncelleme (1.3.2): eklenti klasörüne yeni sürüm gelince (`manifest.json` sürümü değişince) Gözcü
   bunu bir yenilemenin sonunda görür, en az 1 dakika sonraki yenilemenin sonunda (başka iş yokken)
   kendini yeniden yükler: `chrome://extensions`'ta tıklamak gerekmez. İzlenen sekmeler, görülen
   ilanlar ve sıra korunur, ilk tarama tekrarlanmaz; durum dosyasında `"updated_from"` eski sürümü yazar.

### Bağlantı istekleri (1.4)
Telegram'a ya da panele yapıştırdığın sahibinden/arabam ilan bağlantısı Gözcü'ye gider:
1. Uygulama isteği sunucuda `gozcu/istekler.json`'a yazar; Gözcü bilgisayarındaki
   `deploy/windows/sync-captures.ps1` onu her turda eklenti klasörüne (`istek\istekler.json`) indirir.
2. Gözcü bu dosyaya 2 dakikada bir bakar. Yeni bir **ilk** istek (bağlantıyı az önce gönderdin) o
   sitenin izlenen sekmesinde hemen açılır: etkin saatlerin dışında da, ama saatte en çok 6 ve
   yenilemelerle aynı sırada (hiçbir zaman aynı anda değil); sonra sekme aramaya döner. **takip**
   istekleri (takipteki ilanı arada bir yeniden açma) sıradaki ilanların önüne geçer ve sonraki
   yenilemede, normal sınırlarla ve etkin saatlerde okunur.
3. İlan sayfası her zamanki gibi okunur, ekran görüntüleri alınır; `sayfa.txt` başında
   `Kelepir isteği: <istek no>` yazar. Kısa/paylaşım bağlantısı açılınca hangi ilana giderse o okunur.
4. Sonuç (okundu / ilan kaldırılmış / açılamadı / o sitede izlenen sekme yok) birkaç dakika içinde
   durum dosyasıyla uygulamaya gider; uygulama sana Telegram'da cevap verir.
Her istek bir kez açılır. İzlenen sekme doğrulama bekliyorsa istek de bekler (Yeniden başlat'tan sonra
okunur). Bot korumasını atlatmaya yönelik hiçbir şey yapılmaz: aynı bekleme süreleri, aynı sekme.
(1.5: uygulama bağlantısı varsa istekler eşitleme betiği yerine doğrudan uygulamadan okunur.)

### Uygulama bağlantısı (1.5)
Eklenti uygulamaya HTTP ile de bağlanabilir; eşitleme betiği ya da ortak klasör gerekmez.
1. Uygulamada (kurulum sihirbazı ya da Ayarlar) **adresi** ve **eşleşme kodunu** gör: aynı bilgisayarda
   `http://127.0.0.1:8765`, sunucu kipinde örn. `http://192.168.1.20:8765`.
2. Kelepir simgesi → **Uygulama bağlantısı** → adresi ve kodu yapıştır → **Bağlantıyı test et**. Chrome
   yalnız **o adres** için izin sorar: **İzin ver**. "Bağlantı tamam: Kelepir Radar … Gözcü saatleri …"
   yazar. (İzin penceresi açılır pencereyi kapatırsa sorun yok: adres ve kod kaydedildi; pencereyi
   yeniden açıp bir daha test et.)
3. Bağlıyken: her gönderim (elle ve Gözcü'nün) tek istekle uygulamaya gider, uygulama onu izlediği
   klasöre bir seferde yazar. Uygulamaya ulaşılamazsa (kapalı, kod yanlış, ağ yok) aynı dosyalar
   İndirilenler klasörüne kaydedilir, `meta.json`'da "Uygulamaya gönderilemedi: …" yazar; hiçbir şey
   kaybolmaz. Gözcü istekleri uygulamadan okur, etkin saatleri uygulamadan alır (2 dakikada bir sorar;
   açılır penceredeki saat alanları o zaman kilitlidir).
4. **Bağlantıyı kaldır**: eklenti İndirilenler klasörüne döner. Adres/kod boşken (ya da izin
   verilmemişken) davranış 1.4 ile aynıdır.
Eklenti bu adrese yalnız `X-Kelepir-Token: <kod>` başlığıyla `ping`, `capture`, `istekler` çağrıları yapar;
fotoğrafları ve PDF'leri sayfadaki bağlantıdan tarayıcıda okur (indirmenin yaptığı gibi) ve uygulamaya
iletir. Kod uygulamada yenilenirse eklentiye yeni kodu girip tekrar test et.

## Ne kaydedilir
`İndirilenler\Kelepir\gelen\<tarih-saat>_<site>_<ilanNo>\` klasörüne:
- `sayfa.txt`: sayfanın yazıları (gizli boya/değişen bölümü dahil) ve notun. Liste sayfasında her
  ilan bir satır: bağlantı | başlık | fiyat | yıl | km | renk | il/ilçe | ilan tarihi | kimden
- `ekran-01.jpg` …: ekran görüntüleri (en çok 10; liste sayfasında her zaman tam sayfa)
- `foto-01.jpg` …: ilanın sayfada görünen kendi fotoğrafları (en çok 8; Ayarlar'dan 0–15). Logo,
  simge, reklam alınmaz. Liste sayfasında alınmaz.
- `ekspertiz-1.pdf` …: sayfadaki ekspertiz PDF'leri (en çok 3; liste sayfasında aranmaz)
- `meta.json`: en son yazılır, "gönderim tamam" işaretidir

Gözcü yeni (ya da fiyatı değişen) ilan bulunca aynı klasöre yazar: `sayfa.txt` (yalnız bu satırlar, başında `Gözcü: evet`),
en çok 10 satırın küçük resmi (`foto-<ilanNo>.jpg`), `rows.json` ve en son `meta.json`. Açıp okuduğu
ilan sayfası elle gönderilen ilan gibi bir klasördür (`<tarih-saat>_<site>_<ilanNo>`): `sayfa.txt`
(başında `Gözcü detay: evet`), en çok 6 fotoğraf (`foto-01` …), 1.3.2 ile sayfanın ekran görüntüleri
`foto-91.jpg` (üst kısım) ve `foto-92.jpg` (hasar bölümü; uygulama ikisini de fotoğraf olarak alır),
en son `meta.json`; PDF yok. Durum bilgisi `<tarih-saat>_gozcu-durum` klasörüne gider (her durum
değişikliğinde ve izlerken 30 dakikada bir).

Uygulama bu klasörü izler, ilanı kendisi alır. Uygulama bağlantısıyla (1.5) aynı dosyalar aynı adlarla
uygulamaya gönderilir; uygulama onları kendi izlediği klasöre aynı biçimde yazar.

## Gizlilik
- Gönderme yalnız sen tıklayınca ve yalnız o sekmede çalışır.
- Gözcü yalnız senin "Bu sekmeyi izle" dediğin sekmeleri, yalnız sahibinden ve arabam'da, sabit
  aralıkla yeniler. Aynı sekmede yalnız arama sonucunun 2.–3. sayfasını ve modellerinden yeni ilanların
  sayfasını açar (yukarıdaki sınırlarla, sabit bekleme süreleriyle); tıklamaz, yazmaz; sayfayı yalnız
  hasar bölümünün ekran görüntüsü için kaydırır, ekran görüntüsü için izlenen sekmeyi ve penceresini öne
  getirir; doğrulama sayfasını çözmeye ya da atlatmaya çalışmaz,
  durur ve seni bekler. Siteler için izin yalnız sen tıklayınca istenir. 1.3.3: "Ekran görüntüsü
  iznini ver" isteğe bağlı tüm siteler iznini (`<all_urls>`) ister; yalnız Gözcü bilgisayarında ver.
  Eklenti bu izni yalnız Gözcü'nün açtığı ilan sayfasının ekran görüntüsü için kullanır;
  `chrome://extensions` → Kelepir → Ayrıntılar → Site erişimi'nden geri alınabilir.
- Uygulama bağlantısı yoksa hiçbir sunucuya veri göndermez; dosyalar bu bilgisayarda kalır. Varsa
  (1.5) yalnız senin girdiğin adrese, yani kendi Kelepir Radar uygulamana gönderir; o adres için izin
  yalnız "Bağlantıyı test et" tıklamasıyla istenir.
- İndirdikleri: sayfadaki ekspertiz PDF'leri (en çok 3, yalnız gerçek PDF bağlantısı), ilanın
  sayfada zaten görünen fotoğrafları (en çok 15; kutuyu kapatırsan o da yok), Gözcü'de yeni
  satırların sayfada görünen küçük resimleri (her yenilemede en çok 10) ve Gözcü'nün açtığı ilan
  sayfasının fotoğrafları (en çok 6; PDF indirmez, bağlantısını yazar).
- Metindeki telefon numaraları silinir (liste satırları dahil). Ekran görüntülerindeki ve fotoğraflardakiler silinmez.

## Sorun olursa
- "Bu sayfada çalışmaz": Chrome sayfaları, Web Mağazası, PDF görüntüleyici, bilgisayardaki dosyalar.
- Her dosya için "Farklı kaydet" açılıyor: Kurulum 5. adım.
- "Erişemedim": sayfayı yenile, simgeye tekrar tıkla.
- "sekme değişti" / "sayfa değişti" uyarısı: gönderim sürerken sekmeden çıkma, tekrar gönder.
- Fotoğraf gelmedi: sayfayı aşağı kaydırıp galeriyi bir kez açtıktan sonra tekrar gönder; "İlan fotoğraflarını al" açık mı bak.
- Liste sayfası "ilan" diye kaydedildi (satır yok): sonuç sayfasını yenile, satırlar görününce tekrar gönder.
- Pencere kapalıyken gönderim olmazsa simgede "!" çıkar; pencereyi açınca nedeni yazar.
- Ayarlar'dan klasörü değiştirdiysen uygulamada da değiştir.
- Gözcü "doğrulama bekliyor": **Sekmeye git**, sayfadaki doğrulamayı kendin yap, sonra **Yeniden
  başlat** (doğrulama bir ilan sayfasında çıktıysa sekme aramaya kendisi döner). "hata: Sekmede
  başka bir sayfa açık": arama sayfasına dön, **Yeniden başlat**.
- Gözcü "0 satır" / "ilan satırı bulunamadı": arama gerçekten boş olabilir; değilse sayfayı Ctrl+S ile
  kaydedip geliştiriciye ver (o sitenin satırları okunamıyor demektir).
- "Gözcü bir sekmeyi yeniliyor; bitince başlıyor…": gönderim birkaç saniye sırada bekler, sonra başlar.
- "İndirilenler klasörüne kaydedildi: … Uygulamaya gönderilemedi: …" (1.5): uygulama kapalı, adres ya da
  eşleşme kodu yanlış; dosyalar İndirilenler'de. Uygulama bağlantısı → **Bağlantıyı test et** nedenini
  söyler ("Eşleşme kodu yanlış", "uygulamaya ulaşılamadı", "Gözcü bağlantısı kapalı: uygulamada eşleşme
  kodu yok").
- Gözcü ilanlarında `foto-91`/`foto-92` yok, `meta.json`'da "Ekran görüntüsü alınamadı: Chrome izni yok":
  Gözcü bölümünde **Ekran görüntüsü iznini ver** (durum dosyasında `"screenshot_permission": false`
  yazıyorsa izin yok). "…görüntü boş": VM ekranı kilitli ya da Chrome penceresi küçültülmüş olabilir
  (kilit ekranını ve uykuyu kapat: `docs/kurulum/07-gozcu.md` 1. adım). "…penceresinin önünde değil":
  Gözcü sekmeyi öne getiremedi (başka bir uygulama önde olabilir).

## Geliştirici
- Testler (node gerekmez): `.\.venv\Scripts\python.exe -B extension\tools\run_browser_tests.py`
- Gerçek tarayıcı kontrolü (Edge ile): `.\.venv\Scripts\python.exe -B extension\tools\run_real_browser_check.py`
- Simgeler: `.\.venv\Scripts\python.exe -B extension\tools\make_icons.py`
- Gözcü'nün model listesi (`lib/models-whitelist.js`, `config/models.yaml` değişince):
  `.\.venv\Scripts\python.exe -B extension\tools\make_whitelist.py` (`--check`: güncel mi)
- Dosya biçimi: `FORMAT.md` (1.5 HTTP aktarımı: "App link (1.5)"). Elle test listesi: `TESTING.md`.
- İzinler (1.5): değişmedi. Uygulama adresinin izni (`http://<adres>:<port>/*`) manifestteki isteğe bağlı
  `<all_urls>` içinde kaldığı için manifeste yeni giriş gerekmedi; o tek adres yalnız tıklamayla istenir.
- Sürüm: `manifest.json` `version`. Gözcü çalışan tarayıcı klasördeki yeni sürümü kendisi yükler
  (FORMAT.md "Self-update"); dosyaları kopyalarken `manifest.json`'u en son yazmak en güvenlisi. Gözcü
  çalışmayan bilgisayarda: `chrome://extensions` → yenile (↻).
- `istek\` klasörü (1.4) Gözcü bilgisayarında senkron betiğinin yazdığı istek dosyasıdır; eklenti
  klasörünü güncellerken silinmemeli (robocopy `/MIR` ile kopyalıyorsan `/XD istek`).
- Bu klasörde `_` ile başlayan dosya/klasör olmasın (Chrome yüklemez; `-B` bu yüzden: `__pycache__` oluşmaz).
