# Elle test listesi (eklenti)

Önce: eklenti yüklü (README), Chrome'da "her dosyanın nereye kaydedileceğini sor" kapalı.
Her testten sonra `İndirilenler\Kelepir\gelen\` klasörüne bak. Uygulama açıksa klasörü hemen
taşıyabilir; dosyalara bakmak için uygulamayı kapatabilirsin.

## 1. sahibinden ilanı
- [ ] İlanı aç, boya/değişen sekmesine **tıklamadan** gönder.
- [ ] Klasör adı `yyyyMMdd-HHmmss_sahibinden_<ilanNo>` (URL'de `/detay` öncesindeki sayı).
- [ ] `sayfa.txt` başında URL, Başlık, Yakalama zamanı (`+03:00`), Kullanıcı notu satırları var.
- [ ] `--- GİZLİ BÖLÜMLER ---` altında boya/değişen bilgisi var (sekme açılmadan da).
- [ ] `--- HASAR ŞEMASI ---` listesi ilandaki renkli şemayla aynı.
- [ ] Telefonlar `[telefon silindi]` olmuş; fiyat, km, yıl ve ilan no duruyor.
- [ ] Ekran görüntüleri sayfa başından aşağı doğru (en çok 10); sayfa sonra eski yerine dönüyor.
- [ ] `sayfa.txt` başında `Sayfa türü: ilan`; `URL:` satırı ilanın kendi bağlantısı (`?` ekleri yok).
- [ ] `foto-01` … `foto-08`: ilanın kendi fotoğrafları, sırası galeriyle aynı; logo, simge, profil
      resmi, reklam, "benzer ilanlar" resmi yok. `meta.json` → `files` içinde `"kind": "photo"`.
- [ ] `meta.json` var ve klasördeki en yeni dosya.

## 2. arabam ilanı
- [ ] Klasör adı `..._arabam_<8+ haneli ilan no>`.
- [ ] "Tam sayfa" kapalı: tek ekran görüntüsü (`ekran-01.jpg`), sayfa kaymıyor.
- [ ] Nota bir telefon numarası da yaz: `sayfa.txt` ve `meta.json`'da not var, numara silinmiş.
- [ ] Ayarlar → "En çok kaç fotoğraf" 3: üç `foto-` dosyası. "İlan fotoğraflarını al" kapalı: hiç yok.
      Sonra 8'e ve açığa geri al.

## 2b. "Son 15 gün" liste sayfası (sahibinden ve arabam)
- [ ] Aramayı "son 15 gün" filtresiyle aç, en alta kaydır, gönder: "Gönderildi: liste sayfası, N ilan satırı".
- [ ] Klasör adı `yyyyMMdd-HHmmss_<site>` (ilan no yok); `sayfa.txt` başında `Sayfa türü: liste`, `İlan no: -`.
- [ ] `--- LİSTE SATIRLARI ---` altında sayfadaki her ilan bir satır: bağlantı | başlık | fiyat | yıl |
      km | renk | il / ilçe | ilan tarihi | kimden. Sayı sayfadakiyle aynı; reklam satırı yok.
- [ ] Satırları birkaç ilanla karşılaştır (fiyat, km, tarih, şehir doğru); başlıktaki telefon silinmiş.
- [ ] "Tam sayfa" kapalı olsa da ekran görüntüleri tam sayfa; `foto-` ve `ekspertiz-` dosyası yok.
- [ ] 2. sayfaya geç, tekrar gönder: yeni klasör, `URL:` satırında sayfa numarası/filtreler duruyor.
- [ ] Bir ilan sayfasındaki "benzer ilanlar" listesi sayfayı liste yapmıyor (`Sayfa türü: ilan`).

## 3. Renew ilanı (renewturkiye.com)
- [ ] Klasör adı `..._renew_<ilan no>`.
- [ ] Ekspertiz PDF'i varsa `ekspertiz-1.pdf` iniyor ve açılıyor.

## 4. PDF bağlantılı sayfa
- [ ] "Ekspertiz PDF'lerini indir" açık: en çok 3 PDF iniyor.
- [ ] Kapalı: PDF inmiyor; bağlantılar `meta.json` → `report_links` içinde.
- [ ] PDF yerine giriş sayfası gelirse: dosya silinir, bağlantı `report_links`'e, uyarı `errors`'a yazılır.

## 5. Kısıtlı sayfalar (hiçbir şey kaydedilmemeli)
- [ ] `chrome://extensions`: pencerede "Bu sayfada çalışmaz…", düğme pasif.
- [ ] Chrome Web Mağazası sayfası: aynı mesaj.
- [ ] Chrome'da açık bir PDF: "PDF görüntüleyicide çalışmaz…".
- [ ] `file:///` ile açılmış dosya: "Bilgisayardaki dosyalarda çalışmaz…".

## 6. Gönderim sırasında pencereyi kapat
- [ ] Uzun bir ilanı "Tam sayfa" açıkken gönder; "Ekran görüntüsü 2/…" görünürken sayfanın **boş** bir yerine tıkla (pencere kapanır).
- [ ] Simgede önce "…" sonra "✓" çıkar; klasör eksiksiz, `meta.json` en son.
- [ ] Pencereyi yeniden aç: "Son gönderilenler"de var; tıklayınca klasör açılır.
- [ ] Notu yazıp gönder, pencereyi hemen kapat; bitince aynı sayfada pencereyi aç: not kutusu boş (not gönderildi).

## 7. Diğer
- [ ] Gönderim sürerken başka pencereden tekrar gönder: "Önceki gönderim sürüyor".
- [ ] Ayarlar → klasör `Kelepir/deneme`: dosyalar oraya iner. Sonra `Kelepir/gelen`'e geri al.
- [ ] Gönderirken sekme değiştir: ekran görüntüleri yarıda kalır, metin yine kaydedilir, uyarı `errors`'ta ("sekme değişti").
- [ ] Gönderirken aynı sitede başka ilana tıkla: ekran görüntüleri durur ("sayfa değişti"), yeni sayfa kaydırılmaz, klasörde yalnız ilk ilanın görüntüleri var.

## 8. Gözcü modu (1.2 / 1.3 / 1.3.2, sanal makinedeki Chrome'da)
- [ ] sahibinden ya da arabam'da filtreli aramayı aç (en yeni önce, giriş yok) → **Bu sekmeyi izle** → Chrome
      izin sorar → **İzin ver**. Açılır pencere kapanırsa simgeye yeniden tıkla: sekme listede "izleniyor" ve
      "her 20 dk" görünmeli. Başka bir sitede **Bu sekmeyi izle**: "Gözcü yalnız sahibinden ve arabam arama
      sayfalarında çalışır."
- [ ] İlk tarama: `gelen` içinde `<tarih>_<site>` klasörü: `sayfa.txt` başında `Gözcü: evet` ve
      `Gözcü ilk tarama: evet`, sayfadaki satırlar; en çok 10 `foto-<ilanNo>.*`; `rows.json`; en son `meta.json`.
      İlk taramada hiçbir ilan sayfası açılmaz.
- [ ] Aynı anda `<tarih>_gozcu-durum` klasörü: `gozcu-durum.json` içinde sekmen `"state": "izleniyor"`,
      `"interval_min": 20`, `"next_refresh"` dolu.
- [ ] Sekme satırında **Aralık** → 5 → **Kaydet**: birkaç dakika sonra sekme kendiliğinden yenilenir; yeni
      ilan yoksa liste klasörü oluşmaz. Yeni ilan gelince yalnız o satır(lar) gelir, `Gözcü ilk tarama`
      satırı yok. Fiyatı değişen bir ilan da bir kez yeniden gelir (yeni fiyatıyla).
- [ ] Yenilemeden sonra Gözcü, modellerinden yeni (ya da ilk taramadan sırada bekleyen) ilanları aynı sekmede
      tek tek açar: yenilemede en çok 3; aralarında en az 20 sn; sonra aramaya döner. Her biri için
      `<tarih>_<site>_<ilanNo>` klasörü: `sayfa.txt` başında `Sayfa türü: ilan` ve
      `Gözcü detay: evet`, gizli boya/değişen bölümü, hasar şeması, alanlar; en çok 6 `foto-NN`; 1.3.2:
      `foto-91.jpg` (sayfanın üstü: başlık, fiyat, ana fotoğraf, bilgiler) ve sayfada boya/değişen
      bölümü görünüyorsa `foto-92.jpg` (o bölüm); `ekran-` dosyası yok; en son `meta.json`.
      "Telefonu göster"e hiç basılmamış, kapalı boya/değişen sekmesi açılmamış olmalı.
- [ ] 1.3.3 ekran görüntüsü izni: Gözcü bölümünde "Ekran görüntüsü izni: yok" ve **Ekran görüntüsü iznini ver**
      düğmesi, altında "Gözcü, açtığı ilanın ekran görüntüsünü alabilsin diye; yalnız Gözcü bilgisayarında ver."
      İzin yokken (Chrome'u kapatıp aç, simgeye tıklama) okunan ilanda `foto-91`/`foto-92` yok, `meta.json` →
      `errors`'ta "Ekran görüntüsü alınamadı: Chrome izni yok (Kelepir → Gözcü → …)", durum dosyasında
      `"screenshot_permission": false`. Düğmeye bas → Chrome tüm siteler iznini sorar → **İzin ver**: hemen bir
      `<tarih>_gozcu-durum` klasörü (`"screenshot_permission": true`), bölümde "verildi", düğme yok; sonraki
      ilanlarda simgeye tıklamadan `foto-91` (ve hasar bölümü görünüyorsa `foto-92`). Chrome'u kapatıp aç: izin
      duruyor. (İzin verilmeden simgeye tıklanmış sekmede de ekran görüntüsü alınır.)
- [ ] İki izlenen arama aynı pencerede (izin verilmiş): Gözcü ilan okurken o sekmeyi (ve pencereyi) öne getirir;
      iki aramanın ilanlarında da ekran görüntüsü var; sekme sonra önde kalır.
- [ ] Chrome penceresini küçült ya da ekranı kilitle, bir ilan okunmasını bekle: küçültülmüş pencere öne gelir ve
      görüntü alınır; kilitli ekranda görüntü tek renkse kaydedilmez, `errors`'ta "Ekran görüntüsü alınamadı:
      görüntü boş" yazar (ilan yine kaydedilir).
- [ ] 1.3.2 kendini güncelleme: VM'deki eklenti klasöründe `manifest.json` → `"version"`'ı artır (ör. 1.3.4).
      İlk yenilemeden sonra `chrome://extensions`'ta sürüm değişmez; en az 1 dk sonraki yenilemenin sonunda
      (tıklamadan) 1.3.4 olur. İzlenen sekmeler listede "izleniyor", ilk tarama tekrarlanmaz (`Gözcü ilk
      tarama` satırı gelmez); `<tarih>_gozcu-durum` klasöründe `"reason": "installed"`,
      `"updated_from": "1.3.3"`, `"extension_version": "1.3.4"`; ekran görüntüsü izni duruyor
      (`"screenshot_permission": true`). Sonra sürümü geri al (aynı şekilde yüklenir).
- [ ] 1.4 bağlantı isteği: Telegram'a bir sahibinden ilan bağlantısı gönder. Birkaç dakika içinde
      Gözcü VM'inde `C:\Kelepir\extension\istek\istekler.json` gelir (`senkron.log`: "REQUESTS:
      istekler.json updated"), izlenen sahibinden sekmesi ilanı açar (etkin saat dışında da), sonra
      aramaya döner; `<tarih>_sahibinden_<ilanNo>` klasöründe `sayfa.txt` başında `Kelepir isteği: r…`,
      ardından `<tarih>_gozcu-durum` klasöründe `"request_results": [{"result": "ok", …}]`. Aynı istek
      ikinci kez açılmaz. arabam sekmesi izlenmiyorken bir arabam bağlantısı: `"result": "no_tab"`.
- [ ] Bir saatte aynı sitede 8'den çok ilan sayfası açılmaz (popup: "İlan sayfası: son 1 saatte 8 okundu, N sırada").
- [ ] 1. sayfadaki ilanların hepsi yeniyse (örn. bir gece duraklamadan sonra) adres çubuğunda 2. sayfa
      açılır (`pagingOffset=20` / `page=2`), daha önce görülen ilk ilanda durur, sekme 1. sayfaya döner.
- [ ] Etkin saatleri şu anı dışarıda bırakacak şekilde değiştir: sekme yenilenmez, durum "duraklatıldı".
      Geri al: bir sonraki turda "izleniyor".
- [ ] İzlenen sekmede bir ilana tıkla, sonraki turu bekle: "hata: Sekmede başka bir sayfa açık"; ilan
      sayfası yenilenmez. Aramaya dön → **Yeniden başlat**.
- [ ] Sekmeyi kapat: "hata: Sekme kapatıldı". **Durdur** ile listeden kaldır.
- [ ] Chrome'u kapatıp aç (sekmeleri geri yüklesin): birkaç dakika içinde izleme kendiliğinden sürer.
- [ ] 1.3.0'dan 1.3.1'e güncelleme (`chrome://extensions` → yeniden yükle): önceki sürümde sahibinden ve
      arabam dışında izlenen sekmeler listeden kalkar (alarmları ve listeleriyle); sahibinden/arabam sekmeleri
      izlenmeye devam eder; `<tarih>_gozcu-durum` klasöründe `"reason": "installed"` ve yalnız bu iki site.
- [ ] Doğrulama sayfası çıkarsa (kendiliğinden olursa): sekme durur, "doğrulama bekliyor"; çözdükten
      sonra **Yeniden başlat** → aradaki yeni ilanlar normal (yeni) satır olarak gelir. Doğrulama bir
      ilan sayfasında çıktıysa hata metninin sonunda "(ilan sayfasında)" yazar ve **Yeniden başlat**
      sekmeyi aramaya kendisi döndürür.

## 9. Uygulama bağlantısı (1.5)
Uygulama açık, Ayarlar / kurulum sihirbazında eşleşme kodu üretilmiş (`data/secrets.yaml` → `gozcu_token`).
- [ ] Bağlantısız: Uygulama bağlantısı bölümünde "Bağlı değil: gönderimler İndirilenler klasörüne
      kaydediliyor."; "Kaydedilecek yer: İndirilenler/Kelepir/gelen". Gönderim 1.4'teki gibi `gelen`'e iner.
- [ ] Adres `http://127.0.0.1:8765`, kodu yapıştır → **Bağlantıyı test et** → Chrome yalnız bu adres için izin
      sorar → **İzin ver** → "Bağlantı tamam: Kelepir Radar 1.x (yerel), Gözcü saatleri …". Bölüm "Bağlı:
      http://127.0.0.1:8765 …", üstte "Gönderilecek yer: uygulama (…)"; Gözcü ayarlarındaki saat alanları kilitli,
      "Uygulama bağlıyken etkin saatler uygulamadan gelir" notu görünür, saatler uygulamanınkiyle aynı.
- [ ] Yanlış kod → test: "Bağlantı kurulamadı: Eşleşme kodu yanlış…". Uygulamada kod yokken: "…Gözcü
      bağlantısı kapalı: uygulamada eşleşme kodu yok…". Uygulama kapalıyken: "…uygulamaya ulaşılamadı (…)".
- [ ] Bağlıyken bir ilan gönder: "Uygulamaya gönderildi: N dosya."; İndirilenler'e hiçbir şey inmez; uygulamanın
      izlediği klasörde `<tarih>_<site>_<ilanNo>` klasörü bir anda (yarım değil) belirir, `meta.json` dahil;
      fotoğraf adları `foto-01.jpg`/`.png`/`.webp` (yanıt türüne göre). Uygulama ilanı her zamanki gibi değerlendirir.
- [ ] Uygulamayı kapat, gönder: "İndirilenler klasörüne kaydedildi: N dosya. Uygulamaya gönderilemedi: uygulamaya
      ulaşılamadı …"; klasör `İndirilenler\Kelepir\gelen` içinde eksiksiz, `meta.json` → `errors` ilk satırı bu.
      Bölümde "Son gönderim …: olmadı (…)".
- [ ] Sunucu kipinde (başka bilgisayardaki uygulama, `http://192.168.x.y:8765`): aynı adımlar; Gözcü VM'inde
      eşitleme betiği olmadan ilk tarama, ilan sayfaları ve `gozcu-durum` uygulamaya gelir; Telegram'dan gönderilen
      bağlantı 2 dakika içinde açılır (istekler uygulamadan okunur).
- [ ] Uygulamada etkin saatleri değiştir: en geç 2 dakika sonra (izlenen sekme varken) eklentinin saatleri değişir,
      `gozcu-durum.json` → `"reason": "settings"`, yeni `active_hours`.
- [ ] **Bağlantıyı kaldır**: "Bağlı değil…"; sonraki gönderim yine İndirilenler'e iner, saat alanları açılır.

## Otomatik testler
- `.\.venv\Scripts\python.exe -B extension\tools\run_browser_tests.py` → izin kümesi denetimi (`PASS
  manifest: ...`: 5 API izni; site erişimi yalnız isteğe bağlı: iki Gözcü sitesi ve 1.3.3'ten beri ekran
  görüntüsü için `<all_urls>`), model listesinin güncelliği (`PASS whitelist: ...`, `make_whitelist.py --check`) ve
  `113 passed, 0 failed` (headless Chrome, sahte chrome.* API: alarms, sekme yenileme ve sekmede sayfa açma
  (`tabs.update`), olayları, isteğe bağlı izinler dahil). Örnek sayfalar `tests/fixtures/`: ilan sayfaları,
  12 resimli galeri, 20 satırlı sahibinden benzeri sonuç tablosu, arabam benzeri kart listesi; Gözcü için
  Cloudflare (EN/TR), Turnstile, reCAPTCHA, hCaptcha, giriş, erişim engeli ve HTTP hata sayfaları, boş
  sonuç sayfası, resimleri tembel yüklenen genel kart listesi (reCAPTCHA v3 rozeti, gizli giriş kutusu:
  duvar sayılmamalı); 1.3 için Gözcü'nün açtığı ilan sayfası (`listing-gozcu-detail.html`: gizli boya
  sekmesi, hasar şeması, alanlar, ekspertiz bağlantısı, galeri, basılmaması gereken "Telefonu göster").
  1.3 testleri: model listesi ve okuma sırası, sınırlar (yenilemede 3, saatte 8, sayfalar arası bekleme),
  ilan sayfasında duvar ve yeniden başlatınca aramaya dönüş, kaldırılmış ilan (404 / yönlendirme),
  2.–3. sayfa (görülen ilk satırda durma, en çok 3. sayfa, dönüş), yarıda kalan işten sonra aramaya dönüş,
  güncellemeden sonra kaldırılan sitelerin sekmelerinin ve listelerinin silinmesi; 1.3.1 (U22): yalnız
  sahibinden ve arabam, önceki sürümün sakladığı diğer site sekmeleri, alarmları ve listeleri hem
  güncellemede hem tarayıcı açılışında silinir. 1.3.2: hasar bölümünü bulma (`focusSection`: şema,
  başlık, gömülü rapor; kapalı sekme, sekme düğmesi ve bağlantı asla), ilan başına ekran görüntüleri
  `foto-91.jpg` / `foto-92.jpg` (kind `photo`, `screenshot` top / damage, JPEG kalite 70; tıklama ve ek
  sayfa yükleme yok; görünür hasar bölümü yoksa ya da ilk ekrandaysa yalnız üst), 1.3.3 izin yolları
  (sahte `captureVisibleTab` Chrome'un kuralıyla: isteğe bağlı `<all_urls>` verilince simgeye tıklamadan
  görüntü ve hemen `"screenshot_permission": true` durum dosyası; verilmeden yalnız simgeye tıklanmış
  sekmede; ikisi de yoksa uyarı; arkadaki sekme ve odakta olmayan pencere bir kez öne getirilir ve öyle
  kalır; öne gelemeyen sekmede ve tek renk (boş) görüntüde uyarı, kaydırma yok; boş görüntü denetimi:
  tek renk ve birkaç piksel boş, birkaç satır yazı boş değil; `<all_urls>` geri alınınca yalnız onunla
  erişilen site durur), kendini güncelleme (karar
  tablosu; ilk görüşte bekler, kuyrukta iş varken yüklemez, yenilemenin ortasında asla; yeniden
  yüklemeden sonra izlenenler, listeler ve sıra korunur, alarmlar yeniden kurulur, sonraki yenileme
  normal, durumda `updated_from` bir kez). 1.4 bağlantı istekleri: istek dosyasının sıkı okunması
  (biçim, token, site, o sitenin https bağlantısı, ilan no, tür; bozuk girdi `failed`), her token bir
  kez (dosyadan çıkan unutulur), sıranın önüne ekleme (`ilk` önce, `takip` sonra, aynı ilanın satırının
  yerine), saatte en çok 6 `ilk`, ortak iş sırasında öne geçme (çalışan işin içine asla); sahte
  `istek/istekler.json` ile: etkin saat dışında `ilk` hemen açılır, başlıkta `Kelepir isteği: r12-0`,
  izlenmeyen site `no_tab`, durum dosyasında `request_results` (bir kez), bozuk/eksik dosya bir şey
  değiştirmez; 8 istekten 6'sı, bir saat sonra kalan 2'si; `takip` sonraki yenilemede satırlardan önce,
  kısa bağlantı vardığı ilanı okur (`landed_listing_id`), 404 `gone`. 1.5 uygulama bağlantısı (sahte
  uygulama `tests/fake-app.js`: `fetch` yerine geçer, `X-Kelepir-Token`'ı denetler, çok parçalı formu gerçek
  kodlamasından okur): adres/kod doğrulama ve tam o adresin izin deseni; bağlantı yalnız izin (ya da
  `<all_urls>`) varken geçerli; ping (Türkçe yanıtlar: tamam, kod yanlış, ulaşılamadı, Kelepir değil),
  `istekler` (404 = istek yok), POST (409 = zaten var, 30 dosya / 60 MB sınırı göndermeden); elle gönderim tek
  POST (`meta.json` en sonda, dosya listesi ve boyutları gönderilenlerle aynı, fotoğraf adı yanıt türünden,
  resim olmayan yanıt atılır, 404 uyarı), İndirilenler'e hiçbir şey inmez; uygulama kapalı / kod yanlış /
  HTTP 500 → aynı dosyalar İndirilenler'e, `meta.json` en son ve `errors`'ta neden; izinsiz kayıtlı bağlantı
  hiçbir şeyi değiştirmez; Gözcü ilk taraması, durum dosyası ve ilan sayfası uygulamaya gider, istekler
  uygulamadan okunur (eklenti klasöründeki dosya okunmaz), ping saatleri Gözcü'ye geçer (durum `settings`),
  uygulama kapalıyken hiçbir şey unutulmaz ve durum dosyası İndirilenler'e düşer. 1.6 (örnek sayfa
  `listing-arabam-detail.html`: tıklanınca dolan Açıklama ve "Boya, Değişen ve Tramer" sekmeleri, parça durumu
  yalnız renkle gösterilen SVG şema + renk açıklaması, akordeon, ekspertiz resmi ve PDF'i, ekspertiz reklamı,
  başlığı "EKSPERTİZLİ" olan galeri; basılmaması gereken telefon/mesaj düğmeleri ve başka sayfaya giden
  bağlantılar): `readDamage` renk eşleştirmesi (13 parça) ve metin satırı, öznitelik, gruplu liste, durum
  sütunlu tablo okumaları, bölüm adı sınıfı ("boya-degisen-item") durum sayılmaz, 3 parçadan azı yok;
  `openSections` listesi (açık sekmeye basılmaz, hasar sekmesi en son, başka sayfa bağlantısı yalnız
  listelenir, telefon/paylaş/sorgula/yaptır asla), tıklama sonrası yeni metin; rapor resmi ve PDF'in bulunması,
  `focusSection` `report`; Gözcü ilan sayfası: tıklanan sekmeler, `AÇILAN SEKMELER`, `HASAR ŞEMASI`,
  `foto-92` / `foto-93` / `foto-94` (`report_image`) / `ekspertiz-1.pdf`, başka sayfa açılmaz; sahibinden
  benzeri sayfada hasar sekmesi tıklanıp `foto-92` alınır; elle gönderimde kullanıcının açtığı hasar sekmesi
  renkten okunur (tıklama yok).
- `.\.venv\Scripts\python.exe -B extension\tools\run_real_browser_check.py` → `OK` (34 kontrol; izlenen sekmenin
  önüne başka bir sekme açılır, Gözcü onu ekran görüntüsü için öne getirir ve öyle bırakır)
  (eklenti gerçek Edge'e yüklenir: açılır pencere, fotoğraf ve Gözcü ayarları, tıklamadan erişemediği,
  PDF'li ilan, galerili ilan, 20 satırlı liste sayfası; Gözcü: gerçek `chrome.alarms`, `chrome.tabs.reload`,
  `chrome.tabs.update` ve indirmelerle ilk tarama (10 PNG küçük resim, rows.json), hepsi yeni 1. sayfa →
  2. sayfa (`pagingOffset=20`) görülen ilk satıra kadar, 3. sayfa hiç; aynı sekmede 3 ilan sayfası
  (`Gözcü detay: evet`, 6 PNG fotoğraf, gerçek JPEG ekran görüntüleri: her birinde `foto-91.jpg`, hasar
  bölümünü ilk ekranın altında gösterende `foto-92.jpg` de) ve aramaya dönüş; ardından doğrulama
  sayfasında sekmenin durması; her klasörde `meta.json` en son; 1.3.2 kendini güncelleme: klasördeki
  sürüm değişince ilk yenileme yalnız not eder, sonraki eklentiyi yeniden yükler, yeni sürüm izlemeyi
  ve alarmları korur, durum `updated_from` yazar). Gerçek tarayıcı denemesi (2026-11-30, Edge 158):
  yalnız site izniyle `captureVisibleTab` "Either the '<all_urls>' or 'activeTab' permission is
  required." der; bu yüzden 1.3.3 isteğe bağlı `<all_urls>`'u açılır penceredeki düğmeyle ister. Test
  kopyası `<all_urls>`'u zorunlu izin olarak verir (Chrome'un izin penceresi burada yanıtlanamaz):
  açılır pencere üretim kopyasında düğmeyi ve notunu, test kopyasında "Ekran görüntüsü izni: verildi"
  gösterir; durum dosyasında `"screenshot_permission": true`.
- İkisi de 127.0.0.1 dışındaki tüm adresleri engeller; gerçek sitelere gitmez.
