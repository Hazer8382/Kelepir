# Kelepir'e gönder (Chrome eklentisi)

Açık ilanı ya da arama sonuçları sayfasını tek tıklamayla Kelepir Radar'a gönderir. Gönderim yalnızca kullanıcı
tıkladığında çalışır. **Gözcü modu** kullanıcının seçtiği arama sekmelerini sabit aralıkla yeniler, yalnızca
yeni ilanları ve fiyatı değişen ilanları gönderir. 1.3 sürümüyle, listedeki modellerden yeni bir ilan çıktığında
ilanı aynı sekmede açıp okur; 1.3.2 sürümüyle okuduğu sayfanın ekran görüntüsünü de alır ve klasöre gelen yeni
sürümü kendisi yükler; 1.3.3 sürümüyle ekran görüntüsü izni, Gözcü bölümündeki bir düğmeyle bir kez verilir
(kurulum: `docs/kurulum/07-gozcu.md`). 1.4 sürümüyle Telegram'dan ya da panelden gönderilen ilan
bağlantısını Gözcü açıp okur (aşağıda "Bağlantı istekleri"). 1.5 sürümüyle isteğe bağlı **uygulama
bağlantısı** eklenmiştir: adres ve eşleşme kodu girildiğinde gönderimler doğrudan uygulamaya gider (aşağıda
"Uygulama bağlantısı"); girilmezse her şey önceki gibi İndirilenler klasörü üzerinden çalışır.

## Kurulum
1. Chrome'da `chrome://extensions` adresini açın.
2. Sağ üstteki **Geliştirici modu** seçeneğini açın.
3. **Paketlenmemiş öğe yükle** → `kelepir-radar` içindeki `extension` klasörünü seçin.
4. Yapboz simgesine tıklayın ve **Kelepir'e gönder** eklentisini araç çubuğuna sabitleyin.
5. `chrome://settings/downloads`: "İndirmeden önce her dosyanın nereye kaydedileceğini sor" seçeneği **kapalı** kalmalıdır.

## Kullanım
1. İlanı açın (sahibinden, arabam, letgo, Renew, Otokoç, Toyota…).
2. Boya/değişen sekmesi varsa açın; bu bölüm ekran görüntüsüne de dahil edilir.
3. Kelepir simgesine tıklayın (ya da Alt+Shift+K).
4. İsterseniz bir not yazın (satıcının verdiği bilgiler).
5. **Kelepir'e gönder**. "Gönderildi" mesajı göründüğünde işlem tamamlanmıştır. Açılır pencere kapansa da işlem arka planda tamamlanır.
6. İşlem bitene kadar aynı sekmede kalın: başka bir sekmeye ya da ilana geçerseniz ekran görüntüleri o sayfada durur.

### "Son 15 gün" liste sayfası
1. sahibinden ya da arabam'da aramanızı yapın; ilan tarihi için "son 15 gün" filtresini (ayrıca fiyat ve vites filtrelerini) seçin.
2. Sonuç sayfasını açın. Seçenek varsa sayfa başına 50 ilan seçin.
3. Sayfayı en alta kadar kaydırın (satırlar ve resimler yüklenmelidir).
4. Kelepir simgesi → **Kelepir'e gönder**. "Gönderildi: liste sayfası, 20 ilan satırı…" mesajı görünür.
5. Sonraki sayfaya geçin ve 3-4. adımları tekrarlayın: her sonuç sayfası için bir tıklama yeterlidir.

Eklenti sayfaları kendiliğinden açmaz ve gezinmez: yalnızca açık olan sayfayı kaydeder.

### Gözcü modu (1.2 / 1.3 / 1.3.2 / 1.3.3 / 1.6)
Ayrı bir Windows sanal makinedeki Chrome'da kullanılır (adımlar: `docs/kurulum/07-gozcu.md`).
1. sahibinden ya da arabam'da filtreli aramanızı açın: en yeni ilanlar önce, giriş yapmadan. (Gözcü
   yalnızca bu iki sitede çalışır.) İzlenen aramalar aynı pencerede olabilir.
2. Kelepir simgesi → Gözcü bölümü → **Bu sekmeyi izle**. Chrome o site için izin ister: **İzin ver**.
   (İzin penceresi açılır pencereyi kapatırsa sorun olmaz: izleme yine başlar.)
   Gözcü bilgisayarında bir kez: Gözcü bölümünde **Ekran görüntüsü iznini ver** → Chrome "tüm sitelerdeki
   verileri okuma" iznini ister → **İzin ver**. (Bu izin, Gözcü'nün açtığı ilanın ekran görüntüsünü alabilmesi
   içindir; kendi bilgisayarınızda bu izni vermeyin.) Bölümde "Ekran görüntüsü izni: verildi" yazar; izin, tarayıcı
   yeniden başladığında ve güncellemelerde korunur.
3. İlk taramadaki ilanlar uygulamaya sessizce gönderilir. Ardından sekme kendi aralığıyla (varsayılan
   20 dk; sekme satırındaki **Aralık** alanıyla 5–60) ve yalnızca etkin saatlerde (varsayılan 07:00–24:00)
   yenilenir; yalnızca yeni ilanlar ve fiyatı değişen ilanlar gönderilir.
4. 1. sayfadaki ilanların tümü yeniyse 2. sayfaya (gerekirse 3. sayfaya) da bakar, daha önce gördüğü
   ilk ilanda durur, ardından 1. sayfaya döner. Arama bağlantınızdaki filtreler aynen korunur.
5. Listedeki modellerden (Corolla, Clio, Megane… öncelik listesi ve favoriler; 1.0 motorlar hariç, km'si
   modelin sınırını aşan ilan açılmaz) yeni bir ilan çıktığında ilanı aynı
   sekmede açıp okur: açıklama, boya/değişen bölümü, hasar şeması, bilgiler, en çok 6 fotoğraf,
   ekspertiz bağlantısı. Bir yenilemede en çok 3 ilan; site başına saatte en çok 8; iki sayfa arasında en
   az 20 sn. "Telefonu göster" gibi düğmelere hiç basmaz (1.6: yalnızca sayfanın kendi bölüm sekmelerini açar,
   aşağıya bakın). Kalan ilanlar sırada bekler ve sonraki
   yenilemelerde okunur. Ardından aramaya döner.
   1.3.2: her ilan sayfasının ekran görüntüsünü alır: sayfanın üst kısmı (başlık, fiyat, ana fotoğraf,
   bilgiler) ve sayfada görünüyorsa boya/değişen (hasar) bölümü. Sayfayı yalnızca bu bölüme kaydırır,
   tıklamaz, kapalı sekmeyi açmaz. Chrome yalnızca pencerenin **önündeki** sekmenin görüntüsünü alabilir: Gözcü
   (1.3.3) her görüntüden önce izlenen sekmeyi ve penceresini öne getirir ve öyle bırakır (Gözcü
   bilgisayarındaki Chrome yalnızca Gözcü tarafından kullanılır). Ekran görüntüsü yalnızca **izin** varken alınır:
   2. adımdaki ekran görüntüsü izni; bu izin yoksa yalnızca Kelepir simgesine tıklanmış sekmede (bu izin de tarayıcı
   ya da eklenti yeniden başladığında düşer). Tek renkli (boş) görüntüler — küçültülmüş pencere, kilitli ekran —
   kaydedilmez. Görüntü alınamazsa ilan yine okunur, yalnızca ekran görüntüsü olmaz (`meta.json` dosyasında "Ekran
   görüntüsü alınamadı" ve nedeni yazar).
   1.6: ilan sayfasındaki **sayfanın kendi sekmelerini** bir okuyucu gibi tek tek tıklayarak açar (Açıklama,
   "Boya, Değişen ve Tramer", Ekspertiz, Araç/İlan bilgileri, Donanım; kısaltılmış açıklamada "Devamını oku"),
   en çok 8 sekme, hasar sekmesi en son. Her tıklamadan sonra içerik yerleşene kadar bekler (en az 0,8 sn, en çok
   4 sn). Açılan sekmelerdeki metin `sayfa.txt` dosyasında `AÇILAN SEKMELER` bölümüne yazılır (açıklama metin olarak
   alınır). Telefon, mesaj, WhatsApp, favori, paylaş, teklif, kredi/sigorta, hasar sorgulama, "ekspertiz yaptır",
   satıcı/galeri, benzer ilanlar gibi düğmelere ve başka sayfaya giden bağlantılara **asla** basmaz. Hasar
   şemasında parçaların durumu yalnızca renkle gösteriliyorsa (arabam) renk açıklamasıyla eşleştirip
   `HASAR ŞEMASI` bölümüne yazar. Hasar bölümünün ve (görünüyorsa) ekspertiz bölümünün ekran görüntüsünü alır
   (`foto-92`, `foto-93`); ilanın kendi ekspertiz raporu PDF ise (en çok 2) `ekspertiz-N.pdf`, resim ise (en çok 3)
   `foto-94` … `foto-96` olarak kaydedilir. İlan fotoğrafları değişmedi (en çok 6).
6. Birden çok sekme izlenebilir; ilk yenilemeler zamana yayılır. (1.3.1: daha önce izlenen başka
   sitelerin sekmeleri ve listeleri, güncellemeden sonra ve tarayıcı açılışında kendiliğinden silinir.)
7. Doğrulama, robot sorusu, giriş ya da "erişim engellendi" sayfası (ilan sayfasında da) çıkarsa o
   sekme **durur** ("doğrulama bekliyor"). **Sekmeye git** → doğrulamayı sayfada kendiniz tamamlayın → **Yeniden başlat**
   (sekme aramaya kendisi döner).
8. Listede her sekmenin durumu gösterilir: izleniyor / doğrulama bekliyor / hata / duraklatıldı, son yenileme,
   aralık, son 24 saatteki yeni ilan sayısı, son 1 saatte okunan ve sırada bekleyen ilan sayfaları.
   **Durdur** izlemeyi sonlandırır.
9. Güncelleme (1.3.2): eklenti klasörüne yeni bir sürüm geldiğinde (`manifest.json` sürümü değiştiğinde) Gözcü
   bunu bir yenilemenin sonunda fark eder ve en az 1 dakika sonraki yenilemenin sonunda (başka iş yokken)
   kendini yeniden yükler: `chrome://extensions` sayfasında işlem yapmak gerekmez. İzlenen sekmeler, görülen
   ilanlar ve sıra korunur, ilk tarama tekrarlanmaz; durum dosyasındaki `"updated_from"` alanı eski sürümü gösterir.

### Bağlantı istekleri (1.4)
Telegram'a ya da panele yapıştırılan sahibinden/arabam ilan bağlantısı Gözcü'ye iletilir:
1. Uygulama isteği sunucuda `gozcu/istekler.json` dosyasına yazar; Gözcü bilgisayarındaki
   `deploy/windows/sync-captures.ps1` bu dosyayı her turda eklenti klasörüne (`istek\istekler.json`) indirir.
2. Gözcü bu dosyayı 2 dakikada bir kontrol eder. Yeni bir **ilk** istek (bağlantı az önce gönderilmiştir) o
   sitenin izlenen sekmesinde hemen açılır: etkin saatlerin dışında da açılır, ancak saatte en çok 6 istek ve
   yenilemelerle aynı sırada (hiçbir zaman aynı anda değil) işlenir; ardından sekme aramaya döner. **takip**
   istekleri (takip edilen ilanın belirli aralıklarla yeniden açılması) sıradaki ilanların önüne geçer ve sonraki
   yenilemede, normal sınırlar içinde ve etkin saatlerde okunur.
3. İlan sayfası her zamanki gibi okunur ve ekran görüntüleri alınır; `sayfa.txt` dosyasının başında
   `Kelepir isteği: <istek no>` yazar. Kısa/paylaşım bağlantısı açıldığında hangi ilana yönlendirirse o ilan okunur.
4. Sonuç (okundu / ilan kaldırılmış / açılamadı / o sitede izlenen sekme yok) birkaç dakika içinde
   durum dosyasıyla uygulamaya iletilir; uygulama kullanıcıya Telegram üzerinden yanıt verir.
Her istek bir kez açılır. İzlenen sekme doğrulama bekliyorsa istek de bekler (Yeniden başlat işleminden sonra
okunur). Bot korumasını atlatmaya yönelik hiçbir işlem yapılmaz: aynı bekleme süreleri, aynı sekme kullanılır.
(1.5: uygulama bağlantısı varsa istekler eşitleme betiği yerine doğrudan uygulamadan okunur.)

### Uygulama bağlantısı (1.5)
Eklenti uygulamaya HTTP ile de bağlanabilir; bu durumda eşitleme betiği ya da ortak klasör gerekmez.
1. Uygulamada (kurulum sihirbazı ya da Ayarlar) **adresi** ve **eşleşme kodunu** görüntüleyin: aynı bilgisayarda
   `http://127.0.0.1:8765`, sunucu kipinde örneğin `http://192.168.1.20:8765`.
2. Kelepir simgesi → **Uygulama bağlantısı** → adresi ve kodu yapıştırın → **Bağlantıyı test et**. Chrome
   yalnızca **o adres** için izin ister: **İzin ver**. "Bağlantı tamam: Kelepir Radar … Gözcü saatleri …"
   mesajı görünür. (İzin penceresi açılır pencereyi kapatırsa sorun olmaz: adres ve kod kaydedilmiştir; pencereyi
   yeniden açıp bağlantıyı tekrar test edin.)
3. Bağlantı varken her gönderim (elle yapılan ve Gözcü'nün yaptığı) tek bir istekle uygulamaya gider; uygulama
   gönderimi izlediği klasöre tek seferde yazar. Uygulamaya ulaşılamazsa (kapalı, kod yanlış, ağ yok) aynı dosyalar
   İndirilenler klasörüne kaydedilir ve `meta.json` dosyasında "Uygulamaya gönderilemedi: …" yazar; hiçbir veri
   kaybolmaz. Gözcü istekleri ve etkin saatleri uygulamadan alır (2 dakikada bir sorgular;
   bu durumda açılır penceredeki saat alanları kilitlidir).
4. **Bağlantıyı kaldır**: eklenti İndirilenler klasörünü kullanmaya döner. Adres/kod boşken (ya da izin
   verilmemişken) davranış 1.4 sürümüyle aynıdır.
Eklenti bu adrese yalnızca `X-Kelepir-Token: <kod>` başlığıyla `ping`, `capture`, `istekler` çağrıları yapar;
fotoğrafları ve PDF'leri sayfadaki bağlantılardan tarayıcıda okur (indirme işleminde olduğu gibi) ve uygulamaya
iletir. Kod uygulamada yenilenirse yeni kodu eklentiye girip bağlantıyı yeniden test edin.

## Kaydedilen dosyalar
`İndirilenler\Kelepir\gelen\<tarih-saat>_<site>_<ilanNo>\` klasörüne:
- `sayfa.txt`: sayfadaki metinler (gizli boya/değişen bölümü dahil) ve kullanıcının notu. Liste sayfasında her
  ilan bir satırdır: bağlantı | başlık | fiyat | yıl | km | renk | il/ilçe | ilan tarihi | kimden
- `ekran-01.jpg` …: ekran görüntüleri (en çok 10; liste sayfasında her zaman tam sayfa)
- `foto-01.jpg` …: ilanın sayfada görünen kendi fotoğrafları (en çok 8; Ayarlar'dan 0–15). Logo,
  simge ve reklam görselleri alınmaz. Liste sayfasında fotoğraf alınmaz.
- `ekspertiz-1.pdf` …: sayfadaki ekspertiz PDF'leri (en çok 3; liste sayfasında aranmaz)
- `meta.json`: en son yazılır ve "gönderim tamam" işaretidir

Gözcü yeni (ya da fiyatı değişen) bir ilan bulduğunda aynı klasöre şunları yazar: `sayfa.txt` (yalnızca bu satırlar, başında `Gözcü: evet`),
en çok 10 satırın küçük resmi (`foto-<ilanNo>.jpg`), `rows.json` ve en son `meta.json`. Gözcü'nün açıp okuduğu
ilan sayfası, elle gönderilen ilan gibi bir klasördür (`<tarih-saat>_<site>_<ilanNo>`): `sayfa.txt`
(başında `Gözcü detay: evet`), en çok 6 fotoğraf (`foto-01` …), 1.3.2 sürümüyle sayfanın ekran görüntüleri
`foto-91.jpg` (üst kısım) ve `foto-92.jpg` (hasar bölümü; uygulama ikisini de fotoğraf olarak alır),
1.6 sürümüyle `foto-93.jpg` (ekspertiz bölümü), ilanın kendi ekspertiz raporu (`ekspertiz-1.pdf` …, rapor resmi
`foto-94` … `foto-96`) ve en son `meta.json`. Durum bilgisi `<tarih-saat>_gozcu-durum` klasörüne yazılır (her durum
değişikliğinde ve izleme sırasında 30 dakikada bir).

Uygulama bu klasörü izler ve ilanı kendisi alır. Uygulama bağlantısıyla (1.5) aynı dosyalar aynı adlarla
uygulamaya gönderilir; uygulama bunları kendi izlediği klasöre aynı biçimde yazar.

## Gizlilik
- Gönderim yalnızca kullanıcı tıkladığında ve yalnızca o sekmede çalışır.
- Gözcü yalnızca kullanıcının "Bu sekmeyi izle" ile seçtiği sekmeleri, yalnızca sahibinden ve arabam'da, sabit
  aralıkla yeniler. Aynı sekmede yalnızca arama sonucunun 2.–3. sayfasını ve listedeki modellerden yeni ilanların
  sayfasını açar (yukarıdaki sınırlarla, sabit bekleme süreleriyle); tıklamaz, metin yazmaz; sayfayı yalnızca
  hasar bölümünün ekran görüntüsü için kaydırır, ekran görüntüsü için izlenen sekmeyi ve penceresini öne
  getirir; doğrulama sayfasını çözmeye ya da atlatmaya çalışmaz,
  durur ve kullanıcıyı bekler. Siteler için izin yalnızca kullanıcı tıkladığında istenir. 1.3.3: "Ekran görüntüsü
  iznini ver" seçeneği isteğe bağlı tüm siteler iznini (`<all_urls>`) ister; bu izni yalnızca Gözcü bilgisayarında verin.
  Eklenti bu izni yalnızca Gözcü'nün açtığı ilan sayfasının ekran görüntüsü için kullanır; izin
  `chrome://extensions` → Kelepir → Ayrıntılar → Site erişimi bölümünden geri alınabilir.
- Uygulama bağlantısı yoksa eklenti hiçbir sunucuya veri göndermez; dosyalar bu bilgisayarda kalır. Bağlantı varsa
  (1.5) yalnızca kullanıcının girdiği adrese, yani kullanıcının kendi Kelepir Radar uygulamasına gönderir; o adres
  için izin yalnızca "Bağlantıyı test et" tıklamasıyla istenir.
- İndirilen dosyalar: sayfadaki ekspertiz PDF'leri (en çok 3, yalnızca gerçek PDF bağlantıları), ilanın
  sayfada zaten görünen fotoğrafları (en çok 15; seçenek kapatılırsa hiç indirilmez), Gözcü'de yeni
  satırların sayfada görünen küçük resimleri (her yenilemede en çok 10) ve Gözcü'nün açtığı ilan
  sayfasının fotoğrafları (en çok 6; PDF indirilmez, yalnızca bağlantısı yazılır).
- Metindeki telefon numaraları silinir (liste satırları dahil). Ekran görüntülerindeki ve fotoğraflardaki numaralar silinmez.

## Sorun giderme
- "Bu sayfada çalışmaz": Chrome sayfaları, Web Mağazası, PDF görüntüleyici, bilgisayardaki dosyalar.
- Her dosya için "Farklı kaydet" penceresi açılıyor: Kurulum bölümü, 5. adım.
- "Erişemedim": sayfayı yenileyin ve simgeye yeniden tıklayın.
- "sekme değişti" / "sayfa değişti" uyarısı: gönderim sürerken sekmeden ayrılmayın ve yeniden gönderin.
- Fotoğraflar gelmedi: sayfayı aşağı kaydırıp galeriyi bir kez açtıktan sonra yeniden gönderin; "İlan fotoğraflarını al" seçeneğinin açık olduğunu kontrol edin.
- Liste sayfası "ilan" olarak kaydedildi (satır yok): sonuç sayfasını yenileyin ve satırlar göründükten sonra yeniden gönderin.
- Açılır pencere kapalıyken gönderim başarısız olursa simgede "!" işareti çıkar; pencere açıldığında nedeni gösterilir.
- Ayarlar'dan klasörü değiştirdiyseniz aynı değişikliği uygulamada da yapın.
- Gözcü "doğrulama bekliyor": **Sekmeye git**, sayfadaki doğrulamayı kendiniz tamamlayın, ardından **Yeniden
  başlat** (doğrulama bir ilan sayfasında çıktıysa sekme aramaya kendisi döner). "hata: Sekmede
  başka bir sayfa açık": arama sayfasına dönün ve **Yeniden başlat** düğmesine basın.
- Gözcü "0 satır" / "ilan satırı bulunamadı": arama gerçekten boş olabilir; değilse sayfayı Ctrl+S ile
  kaydedip geliştiriciye iletin (bu, o sitenin satırlarının okunamadığı anlamına gelir).
- "Gözcü bir sekmeyi yeniliyor; bitince başlıyor…": gönderim birkaç saniye sırada bekler, ardından başlar.
- "İndirilenler klasörüne kaydedildi: … Uygulamaya gönderilemedi: …" (1.5): uygulama kapalıdır ya da adres veya
  eşleşme kodu yanlıştır; dosyalar İndirilenler klasöründedir. Uygulama bağlantısı → **Bağlantıyı test et** nedenini
  gösterir ("Eşleşme kodu yanlış", "uygulamaya ulaşılamadı", "Gözcü bağlantısı kapalı: uygulamada eşleşme
  kodu yok").
- Gözcü ilanlarında `foto-91`/`foto-92` yok ve `meta.json` dosyasında "Ekran görüntüsü alınamadı: Chrome izni yok" yazıyorsa:
  Gözcü bölümünde **Ekran görüntüsü iznini ver** seçeneğini kullanın (durum dosyasında `"screenshot_permission": false`
  yazıyorsa izin yoktur). "…görüntü boş": VM ekranı kilitli ya da Chrome penceresi küçültülmüş olabilir
  (kilit ekranını ve uyku modunu kapatın: `docs/kurulum/07-gozcu.md` 1. adım). "…penceresinin önünde değil":
  Gözcü sekmeyi öne getirememiştir (önde başka bir uygulama olabilir).

## Geliştiriciler için
- Testler (node gerekmez): `.\.venv\Scripts\python.exe -B extension\tools\run_browser_tests.py`
- Gerçek tarayıcı kontrolü (Edge ile): `.\.venv\Scripts\python.exe -B extension\tools\run_real_browser_check.py`
- Simgeler: `.\.venv\Scripts\python.exe -B extension\tools\make_icons.py`
- Gözcü'nün model listesi (`lib/models-whitelist.js`; `config/models.yaml` değiştiğinde yeniden üretilir):
  `.\.venv\Scripts\python.exe -B extension\tools\make_whitelist.py` (`--check`: listenin güncel olup olmadığını denetler)
- Dosya biçimi: `FORMAT.md` (1.5 HTTP aktarımı: "App link (1.5)"). Elle test listesi: `TESTING.md`.
- İzinler (1.5): değişmedi. Uygulama adresinin izni (`http://<adres>:<port>/*`) manifestteki isteğe bağlı
  `<all_urls>` içinde kaldığı için manifeste yeni bir giriş gerekmedi; bu tek adres için izin yalnızca tıklamayla istenir.
- Sürüm: `manifest.json` `version`. Gözcü'nün çalıştığı tarayıcı klasördeki yeni sürümü kendisi yükler
  (FORMAT.md "Self-update"); dosyalar kopyalanırken `manifest.json` dosyasının en son yazılması en güvenli yoldur. Gözcü'nün
  çalışmadığı bilgisayarda: `chrome://extensions` → yenile (↻).
- `istek\` klasörü (1.4), Gözcü bilgisayarında senkronizasyon betiğinin yazdığı istek dosyasını içerir; eklenti
  klasörü güncellenirken silinmemelidir (robocopy `/MIR` ile kopyalama yapılıyorsa `/XD istek` ekleyin).
- Bu klasörde `_` ile başlayan dosya/klasör bulunmamalıdır (Chrome bu durumda eklentiyi yüklemez; `-B` bayrağı bu yüzden kullanılır: `__pycache__` oluşmaz).
