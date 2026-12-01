# EXTRACT canlı değerlendirmesi (R2a-2), 29–30.11.2026

(The harness blocks subagents from writing report .md files, so `samples/eval/REPORT.md` was not written. This text is its content. The exact diffs are in `samples/eval/proposed/*.diff`.)

## Kısa özet
- **Yapılan çağrılar:** 20 EXTRACT + 1 ANALYZE (sınır 20 + 2).
- **Belgeler:** 3 gerçek rapor (D-Expert 12 s., arabam oto ekspertiz 6 s., Garanti Oto Check-Up 5 s.), golden çiftlerin 5'i, eklentinin 2 test sayfası ve Konya Taliant için uçtan uca bir uygulama koşusu.
- **Nasıl:** Hepsi uygulamanın kendi yolundan geçti (`build_extract_request` + `run_claude` + `extract.json` + `extract.md`). Veri klasörü geçiciydi; `data/`'ya ve sahibinden/arabam'a hiç dokunulmadı.
- **Claude belgeyi görünce çok iyi okuyor:**
  - 13 gövde parçası: 267/271 doğru. 4 hatanın 2'si istem kuralından, 2'si sütunu kaybolmuş PDF metninden.
  - Mikron 120/120 (±%5). Tramer 17/17, rapor km 14/14, ilan alanları 119/119, görsel sınıfı 37/37.
  - KVKK sızıntısı 0.
  - Dönük D-Expert şemasındaki "B/2" bile doğru parçaya bağlandı (güven 0,7).
- **Asıl sorun EXTRACT'a ne gittiği ve çıktının nasıl dönüştürüldüğü:**
  1. **Metin katmanlı rapor 1. aşamada hiç okunmuyor.** D-Expert ve arabam'da EXTRACT çağrılmıyor; Garanti'de yalnız resimli 5. sayfa gidiyor.
  2. **Konya Taliant'ın raporunda "ARKA HAVUZ SACI – ORİJİNAL – HAVUZ İÇİNDE HASAR MEVCUTTUR" yazıyor.**
     - 1. aşama bunu görmedi.
     - Derin analiz yakaladı ama olguyu `durum=null` ile yazdı. `facts_from_analyze` bunu attı, bulgu yalnız gerekçe metninde kaldı.
     - Karar fiyat yüzünden zaten ALINMAZ. Fiyat uygun olsaydı 1. aşama sesli ✅ ALINIR gönderebilirdi.
  3. **Raporu tam okuyan çağrılar da havuz satırını yanlış yazdı:** `original`, güven 0,6–0,8. Kurallar havuzu temiz sanıyor.
  4. **"İşlemli" kuralı yanlış ret üretiyor.**
     - `extract.md`'deki "işlemli → welded" yüzünden arabam'daki "BOYALI, İşlemli" kapı kaynaklı okundu.
     - Plastik marşpiyel kaplamasının boyası da sac boyası sayıldı.
     - Kural kodunun 23:59 sürümünde sonuç yanlış R (ALINMAZ) oldu. 00:08'de eşzamanlı yapılan kural değişikliğinden sonra R yok ama yanlış bir "kapı değişmiş" sorusu çıkıyor.
  5. **X işaretli tablolarda bugünkü PDF metni sütunu kaybediyor.** 030'da "Değişen" iki parça "Boyalı" okundu. Derin analiz bugün raporu tam bu metinden okuyor.
- **Öneriler:**
  - `ingest/pdf.py` düzen okuyucu: X tablosu "Parça: Durum" satırına çevriliyor, resimli şema sayfaları tespit ediliyor. Mevcut 33/33 PDF testi geçti; belge başına 30–1150 ms.
  - Ekspertiz PDF'i EXTRACT'a düzen metni + yalnız resim gereken sayfalarla gitsin. Bütün sayfaları resim olarak göndermekle aynı doğruluk (68/69'a 68/69), tur 9,7'den 3,0'a iniyor.
  - `extract.md` ve `extract.json` v2: yeni `not`, `obd_kodlari`, `lastikler` alanları.
- **B-testi sonuçları:**
  - arabam: kapı `painted`, marşpiyel `gorunmuyor` + "Plastik" oldu (33/33).
  - Garanti: havuz ve panel `gorunmuyor` 0,5 + not olarak çıktı.
  - Bunun kurala ulaşması için `facts.py` notlu `gorunmuyor`'u UNKNOWN olarak tutmalı. O zaman kural soruyor: "Bagaj havuzu (stepne yuvası) orijinal mi?" (çevrimdışı doğrulandı).
- **Ayrıca bulundu:** Yapıştırılan metinde "Vites Tipi⏎Yarı Otomatik" satırları vites ve yakıt alanına "Tipi" olarak giriyor (`normalize.listing.raw_from_text`, A ekibi).

## 1. Yöntem
- **Varyantlar:**
  - `app` / `pipeline`: bugünkü `prepare_sync` girdisi.
  - `img`: bütün sayfalar 150 dpi resim.
  - `hybrid`: düzen metni (VERİ) + `visual_pages` resimleri (önerilen yol).
  - `combo`: golden ilan PNG + rapor sayfası resimleri.
  - `text_current`: `read_pdf_text` metni (= derin analizin bugün gördüğü metin).
  - `text_layout`: önerilen düzen metni.
  - `text`: eklentinin `sayfa.txt`'si (+ not).
- **Doğru cevaplar:**
  - Gerçek raporlar: metin ve 110 dpi sayfa görüntüleri elle incelendi → `ground_truth/{dexpert,arabam,garanti}.json`.
  - Golden: vaka YAML'ından, PNG/PDF'i üreten içerik modeliyle (`artifact_content.py`).
  - Eklenti: elle.
- **Puanlama:**
  - Parça durumu, kaynak bazında (ilan / ekspertiz).
  - Uydurma parça ve "işaretli" parça (ORİJİNAL yazıp yanına hasar notu düşülen).
  - Mikron ±%5, tramer, km, ağır hasar, firma/rapor no/tarih, OBD/lastik, görsel sınıfı, ilan alanları, KVKK.
  - Güven kalibrasyonu.
  - Kural etkisi: `merge_facts` + `rules.damage.assess_damage`; tahmin ve doğru cevap aynı kurallardan geçiyor.
- **Uyarı:** Değerlendirme sırasında çekirdek bağlam `src/`'yi değiştiriyordu (`rules/damage.py` 00:08, `intake.py`/`capture.py` 00:04–00:06). Kural etkisi puanlama anındaki koda göredir.

## 2. Sonuçlar (taban; gövde = 13 şema parçası, golden'da ilan + rapor = 26)

| Çağrı | Gövde | Yapısal | Mikron | Tramer/km | Kural etkisi | İşaretli | sn/tur |
|---|---|---|---|---|---|---|---|
| dexpert.img | 13/13 | raporda yok, uydurma 0 | – | ✓/✓ | ✓ | – | 62/14 |
| dexpert.hybrid (s.3 resim) | 13/13 | uydurma 0 | – | ✓/✓ | ✓ | – | 43/3 |
| arabam.img | 12/13 (kapı welded) | 20/20 | 11/11 | ✓/✓ | yanlış R (23:59), soru (00:08) | – | 67/8 |
| arabam.hybrid | 12/13 (aynı hata) | 20/20 | 11/11 | ✓/✓ | aynı | – | 60/2 |
| garanti.img | 11/11 | 11/11 | – | ✓/✓ | havuz notu kayıp | havuz, panel gizlendi (0,8) | 54/7 |
| garanti.hybrid | 11/11 | 11/11 | – | ✓/✓ | havuz notu kayıp | gizlendi (0,6) | 78/4 |
| garanti.pipeline (bugünkü yol) | 12/12 görünen | 0/11 (s.5'te yok) | – | ✓ (ilandan 15.531) | havuz hiç görülmedi | kayıp | 33/3 |
| g027 taranmış | 26/26 | 9/19 (A/B direk doğru) | 13/13 | ✓/✓ | ✓ | – | 42/4 |
| g030 X tablosu | 26/26 | 14/19 | 12/12 | ✓/✓ | ✓ | – | 38/4 |
| g032 ızgara | 26/26 | 7/19 | 11/11 (kaput 175) | ✓/✓ | ✓ (kaput R mikrondan) | – | 68/5 |
| g034 X tablosu | 26/26 (ilan lokal ≠ rapor boyalı, iki ayrı kayıt) | 7/19 | 13/13 | ✓/✓ | ✓ | – | 44/5 |
| g035 iki sütun | 26/26 | 19/19 | 11/11 (520/820) | ✓/✓ | ✓ | – | 43/4 |
| g030.text_current | 11/13 (2 "Değişen" → "Boyalı", güven 0,6/0,55) | 14/19 | 12/12 | ✓/✓ | F1 sorusu kayıp | – | 38/2 |
| g034.text_current | 13/13 | 2/19 | 13/13 | ✓/✓ | ✓ | – | 29/2 |
| g034.text_layout | 13/13 | 9/19 | 13/13 | ✓/✓ | ✓ | – | 39/2 |
| ext_sahibinden.text | 13/13, alanlar 13/13 | – | – | ✓ | ✓ | – | 28/2 |
| ext_arabam.text | 3/3, alanlar 6/6 | – | – | ✓ | ✓ | – | 21/2 |
| B-testi arabam.hybrid__v2 | 13/13 | 20/20 (marşpiyel görünmüyor + Plastik) | 11/11 | ✓/✓ | ✓ | – | 58/2 |
| B-testi garanti.hybrid__v2 | 11/11 | 11/11 | – | ✓/✓ | önerilen dönüştürücüyle havuz F2 + soru | uyarıldı (görünmüyor 0,5 + not) | 73/4 |
| B-testi dexpert.hybrid__v2 | 11/13 (iki kapı ezik/vuruk → görünmüyor) | – | – | ✓/✓ | ✓ | ön cam uyarıldı | 92/4 |

**Yapısal parçalar:** Eksiklerin hepsi açılmamış grup satırları ("Direkler: Orijinal"). Hatalı değer yok. Rapordan hiç anılmayan parça kapıyı (gate) etkilemiyor.

**Süre ve maliyet:**
- Ortalamalar: combo 46,9 sn / 4,4 tur · img 61,0 / 9,7 · hybrid 59,9 / 3,0 · metin 24–39 / 2 · ANALYZE 117,8 / 6.
- En uzun EXTRACT 91,5 sn (sınır 180). Çıktı 2,5–12 bin token. Şema sapması 0, hata 0.
- İstemci tahmini: 20 EXTRACT ≈ 4,45 $, ANALYZE 0,75 $ (abonelik).
- `--max-turns 8` ile 12 sayfalık çağrı `num_turns 14` raporladı ve başarılı bitti. CLI'nin `num_turns` sayısı max-turns ile aynı birimde değil.

**Kalibrasyon (539 nokta):**

| Güven bandı | n | Doğruluk |
|---|---|---|
| < 0,6 | 9 | 0,89 |
| 0,6–0,8 | 63 | 0,92 |
| 0,8–0,9 | 94 | 0,98 |
| 0,9–1,0 | 373 | 1,00 |

- ECE 0,10 (model biraz çekingen), Brier 0,028.
- Güveni ≥ 0,8 olup yanlış çıkan 2 nokta var; ikisi de Garanti havuz/panel.
- Eşik çelişkisi: model "emin değilim"i 0,6 ile anlatıyor (havuz 0,6; uçtan uca koşuda kaput/tavan 0,6). `merge_facts` ise yalnız < 0,6'yı bilinmiyor sayıyor.

**Belge belge:**
- **D-Expert:** Bütün tuzaklar doğru geçildi.
  - "Taban, Paspaslar > Hasarlı" iç döşeme sayıldı.
  - "Kaput > Taş izi" boya sayılmadı.
  - Yapısal bölüm uydurulmadı.
  - OBD "motor yağına su karışması" (253F29) okundu.
  - Tramer 13.500 + 11.250 (2025/09) ve ağır hasar "Hayır" doğru.
- **arabam:**
  - Mikron aralığının üst değeri doğru alındı ([90-240] → 240).
  - "Üst direk" tavan rayına, "Tüfek sacı" podyeye eşlendi.
  - Fotoğraftaki şasi etiketi çıktıya girmedi.
- **Garanti:**
  - Rapor tramer ve ağır hasarı sorgulamıyor; ikisi de `gorunmuyor` kaldı (doğru).
  - "İÇ/ÜST DİREK" eşleme belirsizliği güven 0,5'e düştü ve gereksiz ARA soruları üretti.
- **Claude'suz eklenti yolu (00:2x itibarıyla `prepare_sync` + `capture.py`):**

  | Sayfa | Alan | Şema |
  |---|---|---|
  | sahibinden benzeri | 12/13 | 13/13 |
  | arabam benzeri | 5/6 | 0/3 |
  | Renew benzeri | 0/3 | – |

## 3. Uçtan uca: Konya Taliant
1. **Aşama 1 (35 sn):**
   - EXTRACT yalnız ilan metnini ve 5. sayfanın resmini gördü.
   - Sonuç: ❌ ALINMAZ, satır 10 (piyasanın %1 altında, eşik %15). Havuz notu yok.
2. **Aşama 2 (118 sn):**
   - ANALYZE `metin.txt`'den havuz ve panel notunu buldu (gerekçeler: ai_bagaj_havuzu_hasar, ai_arka_panel_hasar).
   - Olgu `durum=null` olduğu için düştü; kural motorunda havuz bulgusu yok.
3. **Öneri zinciriyle** (rapor PDF'i EXTRACT'a + `not` + dönüştürücü) 1. aşama 📞 ARA olur ve "Bagaj havuzu orijinal mi?" diye sorar.

## 4. Sistematik hatalar
1. **Rapor 1. aşamaya ulaşmıyor.** Çözüm: `pdf.py` `layout_pages`/`visual_pages` + rapor PDF'ini EXTRACT'a göndermek.
2. **ORİJİNAL + "HASAR MEVCUTTUR" güvenle `original` yazılıyor.** Çözüm: istemde `gorunmuyor` + güven ≤ 0,5 + `not`; `facts.py`'de UNKNOWN; `unknown_to_ara`'ya ekleme.
3. **"İşlemli" → welded ve plastik kaplama sac sayılıyor.** Çözüm: istem değişikliği (B-testinde düzeldi).
4. **X tablosu metinde sütununu kaybediyor.** Çözüm: `pdf.py` X tablosu okuyucu.
5. **0,6 güven anlam çelişkisi.** Çözüm: istemde "0,5 ve altı emin değilim".
6. **Parça adı eşleme belirsizliği güveni düşürüyor.** Çözüm: istem.
7. **Grup satırları açılmıyor.** Düşük öncelik.
8. **ANALYZE'ın `durum=null` olgusu atılıyor.** Çözüm: `facts.py`.
9. **OBD/lastik için şemada alan yok.** Çözüm: şema.
10. **B-testinde aşırı genelleme:** ezik/vuruk → `gorunmuyor`. Son istemde düzeltildi, denenmedi.

## 5. Öneriler (`src/`'ye uygulanmadı)
- `samples/eval/proposed/extract.md` (son öneri) ve `extract_md.diff` (80 satır). B-testinde kullanılan sürüm `extract_v2_btest.md`. B-testinden sonra eklenen 3 cümle denenmedi:
  - eşleme belirsizliğinde güveni düşürmeme,
  - kozmetik ezik/vuruk ayrımı,
  - OBD'de en fazla 10 kod.
- `samples/eval/proposed/extract.json` ve `extract_json.diff` (97 satır).
  - Yeni alanlar: `hasar[].not`, `ekspertiz.obd_kodlari`, `ekspertiz.lastikler`.
  - Strict kurallarına uygun; argv 12,2 KB'tan 13,1 KB'a çıkıyor; geriye uyumlu.
- `samples/eval/proposed/pdf.py` ve `pdf_py.diff` (347 satır).
  - `PdfText`'e varsayılanlı yeni alanlar: `layout_pages`, `visual_pages`, `layout_text` özelliği.
  - Yeni fonksiyonlar: `mark_table_lines`, `layout_page_text` (find_tables varsayılan kapalı; sayfa başına ~1 sn sürüyordu), `drop_repeated_lines`, `visual_page_indexes`.
  - `visual_pages` sonuçları: D-Expert [3], arabam [], Garanti [5], 027 [1].

## 6. Çalıştırma
- `scripts/eval/extract_eval.py`: `--list`, `--dry-run`, `--limit`, `--only`, `--force`, `--rescore`, `--tag`/`--prompt-file`/`--schema-file`, `--no-tables`, `--analyze`, `--data-dir`, `--write-gt`.
- Yardımcılar: `scripts/eval/pdf_layout.py`, `scripts/eval/sayfa_txt.py`.
- Çağrı hakkı bitince çalıştırılamayanlar:
  - `g025.combo`,
  - `ext_renew.text` (personel adı tuzağı),
  - `garanti.app`.

## 5. Önerilen değişiklikler (diffs)

### extract_md.diff

```diff
--- a/src/kelepir/ai/prompts/extract.md
+++ b/src/kelepir/ai/prompts/extract.md
@@ -10,4 +10,5 @@
 - Yalnızca görevde listelenen dosyaları Read ile aç; başka dosya açma, web'e çıkma.
-- Satıcı adı, telefon numarası, e-posta, IBAN, şasi (VIN) ve motor numarası YAZMA; açıklamayı
-  aktarırken bunları çıkar (KVKK).
+- Satıcı / alıcı / eksper / personel adı, telefon numarası, e-posta, IBAN, plaka, şasi (VIN) ve
+  motor numarası hiçbir alana YAZMA (kanıt, not, açıklama dahil); açıklamayı aktarırken bunları
+  çıkar (KVKK). Fotoğrafta okunan şasi etiketi de yazılmaz.
 
@@ -17,5 +18,8 @@
 - Tahmin etme, tamamlama yapma. Kısmen okunuyorsa okunanı yaz ve `guven`i düşür.
-- `guven` (0–1): 0,9+ net okunuyor; 0,6–0,9 okunuyor ama küçük/bulanık/kesik; 0,6 altı emin
+- `guven` (0–1): 0,9+ net okunuyor; 0,6–0,9 okunuyor ama küçük/bulanık/kesik; 0,5 ve altı emin
   değilim. Hasar, tramer, ağır hasar ve yakıt için emin değilsen düşük güven ver ya da
   `gorunmuyor` de: yanlış okunan bir "orijinal" kullanıcıyı yanıltır.
+- Çelişki varsa (durum "Orijinal" ama yanında hasar notu) `guven` en fazla 0,5 olur (0,6 "emin"
+  sayılır). Yalnız parça adının eşlemesi belirsizse ("iç direk", "üst direk") ama durum netse
+  güveni düşürme: en yakın parçayı seç, belirsizliği `not`a yaz.
 - Her dosya için `gorseller` listesine bir kayıt ekle (dosya adı + sınıf).
@@ -36,3 +40,4 @@
   DİKKAT: sahibinden'de "Seri" model adıdır, "Model" ise motor + paket satırıdır.
-- Yıl → `yil`; KM / Kilometre → `km` (yazıldığı gibi, ör. "148.000"); Vites / Vites Tipi → `vites`;
+- Yıl → `yil`; ilk tescil tarihi → `ilk_tescil_yili` (yalnız yıl, YYYY);
+  KM / Kilometre → `km` (yazıldığı gibi, ör. "148.000"); Vites / Vites Tipi → `vites`;
   Yakıt / Yakıt Tipi / Yakıt / Motor Tipi → `yakit`; Kasa Tipi → `kasa_tipi`; Renk → `renk`;
@@ -67,2 +72,4 @@
   tut).
+- Aynı parçayı hem ilan hem rapor söylüyorsa İKİ ayrı kayıt yaz (biri `ilan`, biri `ekspertiz`);
+  özellikle farklıysa (ilan "Lokal Boyalı", rapor "Boyalı") ikisini de olduğu gibi yaz, birleştirme.
 
@@ -79,10 +86,41 @@
 - Durum kelimeleri → `durum`: Orijinal → `original`; Boyasız göçük düzeltme / PDR → `pdr`;
-  Sökülüp takılmış → `removed_refitted`; Lokal boyalı / rötuş → `local_painted`; Boyalı →
+  Sökülüp takılmış → `removed_refitted`; Lokal boyalı / rötuş / B/2 → `local_painted`; Boyalı →
   `painted`; Macunlu → `putty`; Düzeltme → `straightened`; Değişen / Değişmiş → `replaced`;
-  Kaynaklı / işlemli / kesme / çekme yapılmış → `welded`; Belirtilmemiş / kontrol edilemedi →
-  `gorunmuyor`.
-- Mikron: parçanın yanında yazan boya kalınlığını `mikron`a yaz (birden çok ölçüm varsa en
-  yükseği).
-- `ekspertiz` nesnesi: firma, rapor no, tarih (YYYY-MM-DD), raporda yazan km, "kontrol edilemedi"
-  sayısı, motor / şanzıman / alt takım bulguları (`notlar`).
+  Kaynaklı / kesme / kesilerek değişim / çekme yapılmış → `welded`; Belirtilmemiş / kontrol
+  edilemedi → `gorunmuyor`.
+- "İşlemli" tek başına kaynak demek değildir: durum sütununda ne yazıyorsa onu kullan (BOYALI +
+  "İşlemli" → `painted`) ve "işlemli" ibaresini `not`a yaz. Yalnız kaynak/kesme açıkça yazıyorsa
+  `welded`.
+- Parçanın yanındaki açıklama/not sütununu `not` alanına aynen yaz ("HASAR MEVCUTTUR", "Plastik",
+  "İşlemli", "Çizik", "Taş izi"). Durum "Orijinal" iken notta "hasar mevcut / hasar var /
+  hasarlı", çatlak, kırık, yırtık ya da deformasyon yazıyorsa `durum = gorunmuyor`, `guven` ≤ 0,5
+  yaz (asla güvenli `original`); bu kural özellikle bagaj havuzu, arka/ön panel, şasi, podye,
+  direk ve taban için geçerlidir.
+- Plastik kaplamalı / "kontrol edilemedi" denen parça (ör. marşpiyel plastik kaplama, "Karbon
+  ölçüm yapılamadı") için kaplamanın boyası saca ait değildir: `durum = gorunmuyor`, notu yaz.
+- Boya/işlem OLMAYAN kozmetik bulgular durum değildir: çizik, taş izi, noktasal / küçük ezik,
+  vuruk, sürtme, kir, ıslak/nemli far, "onaysız" cam. Parçanın durumunu değiştirme (şema
+  işaretsizse `original` kalır); bunları `not`a ve `ekspertiz.notlar`a yaz.
+- İç döşeme / paspas / halı ("Taban, Paspaslar > Hasarlı", "Taban halısı") yapısal taban
+  (`floor`) DEĞİLDİR; `floor` yalnız taban sacıdır.
+- Grup satırları ("Şasi: Orijinal", "Direkler: Orijinal", "Podye: Orijinal", "Bagaj havuzu /
+  taban: Orijinal") grubun bütün parçalarını kapsar: Direkler → A, B, C direkleri sol ve sağ;
+  Şasi → dört şasi kolu; Podye → sol ve sağ. Her parçayı ayrı kayıt olarak `guven` 0,8 ile yaz;
+  grupta işlemli diye adı geçen parça kendi durumunu alır.
+- Raporda hiç yer almayan parçayı (ör. raporda tampon satırı yoksa tamponlar, yapısal bölümü
+  olmayan raporda direkler) ekleme: yokluk "orijinal" demek değildir.
+- Gövde şemasında (resim) harfleri göstergeden oku (B = boyalı, B/2 veya L = lokal boyalı,
+  D = değişen). Yan görünüşler çoğu raporda 180° döndürülmüştür (tekerler üstte): ön/arka ve
+  sol/sağ tarafı farlardan, stoplardan ve teker konumundan çıkar; emin değilsen `guven` ≤ 0,7.
+  Gösterge varken işaretsiz parçalar `original` (`guven` 0,75).
+- Mikron: parçanın yanında yazan boya kalınlığını `mikron`a yaz (birden çok ölçüm ya da aralık
+  varsa en yükseği: "[90 - 240]" → 240).
+- `ekspertiz` nesnesi: firma, rapor no, tarih (YYYY-MM-DD; rapor/ekspertiz tarihi, muayene
+  tarihi değil), raporda yazan km, "kontrol edilemedi" sayısı, motor / şanzıman / alt takım
+  bulguları (`notlar`). OBD arıza kodlarını `obd_kodlari`na (kod + kısa açıklama; en fazla 10,
+  önce motor, şanzıman, fren, hava yastığı; "göz ardı edin" denen kodları yazma), lastik diş
+  derinliklerini `lastikler`e yaz; önemli bulguları (ör. "motor yağına su karışması",
+  "enjektör kontrolü önerilir") ayrıca `notlar`a ekle.
+- Rapor bazı sorguları yapmadığını yazıyorsa ("tramer / ağır hasar sorgulamaz", "km ve airbag
+  kontrolü yapmaz") o alanlar `gorunmuyor` kalır; sessizlik "yok" ya da "hayır" demek değildir.
 - Raporda ağır hasar, airbag, sel/yangın veya km tutarsızlığı yazıyorsa `ek_bulgular`a yaz
```

### extract_json.diff

```diff
--- a/src/kelepir/ai/schema/extract.json
+++ b/src/kelepir/ai/schema/extract.json
@@ -695,5 +695,6 @@
           "kaynak",
           "guven",
-          "kanit"
+          "kanit",
+          "not"
         ],
         "properties": {
@@ -782,4 +783,11 @@
             ],
             "description": "Nerede goruldu (or. boya semasi 'B', rapor s.2)"
+          },
+          "not": {
+            "type": [
+              "string",
+              "null"
+            ],
+            "description": "Parcanin yanindaki aciklama/not aynen (or. 'HASAR MEVCUTTUR', 'Plastik', 'Islemli', 'Cizik'); yoksa null"
           }
         }
@@ -988,5 +996,7 @@
         "kontrol_edilemeyen",
         "notlar",
-        "guven"
+        "guven",
+        "obd_kodlari",
+        "lastikler"
       ],
       "properties": {
@@ -1041,4 +1051,65 @@
         "guven": {
           "type": "number"
+        },
+        "obd_kodlari": {
+          "type": "array",
+          "description": "OBD ariza kodlari (kod + kisa aciklama), en fazla 10, once motor/sanziman/fren/hava yastigi; yoksa bos",
+          "items": {
+            "type": "object",
+            "additionalProperties": false,
+            "required": [
+              "kod",
+              "aciklama"
+            ],
+            "properties": {
+              "kod": {
+                "type": "string"
+              },
+              "aciklama": {
+                "type": [
+                  "string",
+                  "null"
+                ]
+              }
+            }
+          }
+        },
+        "lastikler": {
+          "type": "array",
+          "description": "Lastik dis derinlikleri (konum: sol_on/sag_on/sol_arka/sag_arka)",
+          "items": {
+            "type": "object",
+            "additionalProperties": false,
+            "required": [
+              "konum",
+              "dis_mm",
+              "not"
+            ],
+            "properties": {
+              "konum": {
+                "type": "string",
+                "enum": [
+                  "sol_on",
+                  "sag_on",
+                  "sol_arka",
+                  "sag_arka",
+                  "yedek",
+                  "diger"
+                ]
+              },
+              "dis_mm": {
+                "type": [
+                  "number",
+                  "null"
+                ]
+              },
+              "not": {
+                "type": [
+                  "string",
+                  "null"
+                ]
+              }
+            }
+          }
         }
       }
```

### pdf_py.diff

```diff
--- a/src/kelepir/ingest/pdf.py
+++ b/src/kelepir/ingest/pdf.py
@@ -8,4 +8,9 @@
 ('Mü ş teri') and words run together ('SağÖn'). Scanned PDFs (e.g. the Ziraat sample pages,
 SEDDK circular) have no text layer and must go through EXTRACT as images.
+
+Layout reading (samples/eval/REPORT.md, 2026-11-30): ``layout_pages`` keeps tables usable for
+EXTRACT - X-mark tables become "Parça: Durum" lines and two-column pages keep their reading order
+(creation order); ``visual_pages`` lists pages whose damage information is a picture (body
+diagram) and must be rendered for EXTRACT even though they have a text layer.
 """
 
@@ -15,6 +20,9 @@
 import re
 import unicodedata
+from collections import Counter
+from collections.abc import Sequence
+from dataclasses import dataclass
 from pathlib import Path
-from typing import Literal
+from typing import Any, Literal
 
 from pydantic import Field
@@ -41,4 +49,6 @@
     path: Path | None = None
     role: PdfRole | None = None  # 'ilan' (printed listing page) / 'ekspertiz' report / unknown
+    layout_pages: list[str] = Field(default_factory=list)  # layout-aware text per page (tables kept)
+    visual_pages: list[int] = Field(default_factory=list)  # 0-based pages EXTRACT must see as images
 
     @property
@@ -46,4 +56,12 @@
         """All pages joined (form feed between pages)."""
         return "\n\f\n".join(p for p in self.pages if p.strip())
+
+    @property
+    def layout_text(self) -> str:
+        """Layout-aware text with page markers (falls back to ``text``); input for EXTRACT."""
+        if not any(p.strip() for p in self.layout_pages):
+            return self.text
+        return "\n".join(f"--- sayfa {i} ---\n{p if p.strip() else '(metin yok: sayfa görsel olarak eklendi)'}"
+                         for i, p in enumerate(self.layout_pages, start=1))
 
 
@@ -147,4 +165,284 @@
 def _letter_count(text: str) -> int:
     return sum(1 for ch in text if ch.isalpha())
+
+
+# --------------------------------------------------------------------------- layout reading (ekspertiz tables)
+#
+# Evaluation 2026-11-29 (samples/eval/REPORT.md): sort=True text loses the column of X-mark tables
+# ("Bagaj kapağı      X"), interleaves two-column pages and keeps only the legend of picture
+# diagrams. The layout reader below keeps creation order (logical order for Chrome/HTML/reportlab
+# PDFs), rebuilds ruled-table rows from word coordinates and turns X-mark tables into
+# "Parça: Durum" lines. ``visual_pages`` names the pages whose damage information is a picture.
+
+_MARK_LABELS: tuple[tuple[tuple[str, ...], str], ...] = (
+    (("lokal", "boyali"), "Lokal Boyalı"),
+    (("sokulup", "takilmis"), "Sökülüp Takılmış"),
+    (("boyasiz", "gocuk"), "Boyasız Göçük Düzeltme"),
+    (("orijinal",), "Orijinal"),
+    (("orjinal",), "Orijinal"),
+    (("lokal",), "Lokal Boyalı"),
+    (("boyali",), "Boyalı"),
+    (("boyanmis",), "Boyalı"),
+    (("degisen",), "Değişen"),
+    (("degismis",), "Değişen"),
+    (("macunlu",), "Macunlu"),
+    (("duzeltme",), "Düzeltme"),
+    (("kaynakli",), "Kaynaklı"),
+    (("hasarli",), "Hasarlı"),
+    (("diger",), "Diğer"),
+    (("not",), "Not"),
+)
+_MARK_STATUS = {"Orijinal", "Lokal Boyalı", "Boyalı", "Değişen", "Sökülüp Takılmış", "Macunlu", "Düzeltme",
+                "Kaynaklı", "Hasarlı", "Boyasız Göçük Düzeltme"}
+_MARKS = {"x", "✓", "✔", "√", "●", "■", "☒", "☑", "✗", "✘"}
+_PRIVATE_USE = re.compile("[-]")  # icon fonts (legend squares, check boxes)
+_DAMAGE_WORDS = re.compile(r"boya|degis|lokal|kaporta|hasar|orijinal|sema|parca")
+_LEGEND = re.compile(r"(?:^|\s)(?:b/2|l|b|d)\s*[:=]\s*(?:lokal|boya|degis)")
+_STATUS_WORDS = re.compile(r"orijinal|boyali|degisen|degismis")
+
+
+@dataclass
+class _Word:
+    x0: float
+    y0: float
+    x1: float
+    y1: float
+    text: str
+
+    @property
+    def xc(self) -> float:
+        return (self.x0 + self.x1) / 2
+
+    @property
+    def yc(self) -> float:
+        return (self.y0 + self.y1) / 2
+
+
+def _clean_word(text: str) -> str:
+    return " ".join(_PRIVATE_USE.sub(" ", text).split())
+
+
+def _words(page: Any) -> list[_Word]:
+    out = []
+    for w in page.get_text("words"):
+        text = _clean_word(str(w[4]))
+        if text:
+            out.append(_Word(w[0], w[1], w[2], w[3], text))
+    return out
+
+
+def _rows(words: list[_Word]) -> list[list[_Word]]:
+    """Visual rows: words whose vertical centres lie within half the median word height."""
+    if not words:
+        return []
+    heights = sorted(w.y1 - w.y0 for w in words)
+    tol = max(1.5, heights[len(heights) // 2] * 0.5)
+    rows: list[list[_Word]] = []
+    for word in sorted(words, key=lambda w: (w.yc, w.x0)):
+        if rows and abs(sum(x.yc for x in rows[-1]) / len(rows[-1]) - word.yc) <= tol:
+            rows[-1].append(word)
+        else:
+            rows.append([word])
+    return rows
+
+
+def _header_labels(row: list[_Word]) -> list[tuple[str, float, float]]:
+    words = sorted(row, key=lambda w: w.x0)
+    folded = [re.sub(r"[^a-z/]", "", fold(w.text)) for w in words]
+    labels: list[tuple[str, float, float]] = []
+    i = 0
+    while i < len(words):
+        for tokens, name in _MARK_LABELS:
+            n = len(tokens)
+            if folded[i : i + n] == list(tokens):
+                labels.append((name, words[i].x0, words[i + n - 1].x1))
+                i += n
+                break
+        else:
+            i += 1
+    return labels
+
+
+def _is_mark(word: _Word) -> bool:
+    return fold(word.text).strip() in _MARKS
+
+
+def mark_table_lines(page: Any) -> list[tuple[tuple[float, float, float, float], list[str]]]:
+    """X-mark tables read by word coordinates -> [(bbox, ["Parça: Durum", ...])].
+
+    Header row = >= 3 status labels; a mark (X, ✓ ...) belongs to the label with the nearest
+    centre; words left of the first label are the part name; other words in the status area are
+    kept as a note. The table ends at the first unmarked row after a marked one (unless it has a
+    note) or at a vertical gap above 2.5 row heights.
+    """
+    rows = _rows(_words(page))
+    out: list[tuple[tuple[float, float, float, float], list[str]]] = []
+    i = 0
+    while i < len(rows):
+        labels = _header_labels(rows[i])
+        if sum(1 for name, _a, _b in labels if name in _MARK_STATUS) < 3:
+            i += 1
+            continue
+        header = rows[i]
+        left_edge = min(x0 for _n, x0, _x1 in labels) - 4
+        row_h = max(6.0, max(w.y1 for w in header) - min(w.y0 for w in header))
+        last_y = max(w.y1 for w in header)
+        xs = [v for w in header for v in (w.x0, w.x1)]
+        y1 = last_y
+        lines: list[str] = []
+        seen_mark = False
+        j = i + 1
+        while j < len(rows):
+            row = rows[j]
+            if min(w.y0 for w in row) - last_y > 2.5 * row_h + 6:
+                break
+            name_words = [w for w in row if w.x1 <= left_edge and not _is_mark(w)]
+            marks = [w for w in row if _is_mark(w) and w.xc > left_edge]
+            other = [w for w in row if w.xc > left_edge and not _is_mark(w)]
+            if not marks and ((seen_mark and not other) or not name_words):
+                break
+            name = " ".join(w.text for w in sorted(name_words, key=lambda w: w.x0)).strip() or "(parça adı okunamadı)"
+            statuses = [min(labels, key=lambda lb: abs((lb[1] + lb[2]) / 2 - m.xc))[0]
+                        for m in sorted(marks, key=lambda w: w.x0)]
+            line = f"{name}: {', '.join(dict.fromkeys(statuses)) if statuses else 'işaret yok'}"
+            note = " ".join(w.text for w in sorted(other, key=lambda w: w.x0)).strip()
+            lines.append(f"{line} (not: {note})" if note else line)
+            seen_mark = seen_mark or bool(marks)
+            xs += [v for w in row for v in (w.x0, w.x1)]
+            y1 = last_y = max(w.y1 for w in row)
+            j += 1
+        if lines and seen_mark:
+            columns = " / ".join(name for name, _a, _b in labels)
+            head = f"[İşaretli tablo — sütunlar: {columns}; her satırda işaretli sütun yazıldı]"
+            out.append(((min(xs), min(w.y0 for w in header), max(xs), y1), [head, *lines]))
+            i = j
+        else:
+            i += 1
+    return out
+
+
+def _inside(inner: Sequence[float], outer: Sequence[float], tol: float = 2.0) -> bool:
+    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
+    return outer[0] - tol <= cx <= outer[2] + tol and outer[1] - tol <= cy <= outer[3] + tol
+
+
+def _table_rows(words: list[_Word], bbox: Sequence[float]) -> list[str]:
+    """Rows of a ruled table region rebuilt from word coordinates: 'cell | cell | cell'."""
+    inside = [w for w in words if _inside((w.x0, w.y0, w.x1, w.y1), bbox)]
+    if not inside:
+        return []
+    heights = sorted(w.y1 - w.y0 for w in inside)
+    gap = max(5.0, heights[len(heights) // 2] * 0.6)
+    lines = []
+    for row in _rows(inside):
+        cells: list[list[_Word]] = []
+        for word in sorted(row, key=lambda w: w.x0):
+            if cells and word.x0 - cells[-1][-1].x1 <= gap:
+                cells[-1].append(word)
+            else:
+                cells.append([word])
+        lines.append(" | ".join(" ".join(w.text for w in cell) for cell in cells))
+    return lines
+
+
+def layout_page_text(page: Any, *, tables: bool = False) -> str:
+    """Creation-order blocks; X-mark tables as 'Parça: Durum' lines (word coordinates, ~10 ms/page).
+
+    ``tables=True`` also rebuilds ruled tables row by row ('a | b | c') from the regions that
+    ``find_tables`` reports; it costs about 1 s per page on real reports, so it is off by default
+    (creation order already keeps a table's cells together and in reading order).
+    """
+    words = _words(page)
+    regions = mark_table_lines(page)
+    ruled: list[tuple[float, ...]] = []
+    if tables:
+        try:
+            ruled = [tuple(t.bbox) for t in page.find_tables().tables]  # region only: cell text is unreliable
+        except Exception:  # noqa: BLE001 - PyMuPDF without find_tables or an odd page
+            ruled = []
+    for bbox in ruled:
+        if not any(_inside(bbox, r, 6) or _inside(r, bbox, 6) for r, _l in regions):
+            rows = _table_rows(words, bbox)
+            if rows:
+                regions.append((bbox, rows))
+    out: list[str] = []
+    emitted: set[int] = set()
+    for block in page.get_text("blocks", sort=False):
+        if len(block) < 7 or block[6] != 0 or not _clean_word(str(block[4])):
+            continue
+        hit = next((k for k, (bbox, _l) in enumerate(regions) if _inside(block[:4], bbox)), None)
+        if hit is None:
+            out.extend(_clean_word(line) for line in str(block[4]).splitlines() if _clean_word(line))
+        elif hit not in emitted:
+            emitted.add(hit)
+            out.extend(regions[hit][1])
+    for k, (_bbox, lines) in enumerate(regions):
+        if k not in emitted:
+            out.extend(lines)
+    return fix_split_glyphs("\n".join(out))
+
+
+def drop_repeated_lines(pages: list[str], *, min_pages: int = 3, share: float = 0.6) -> list[str]:
+    """Page headers/footers repeated on most pages are kept only where they first occur."""
+    if len(pages) < min_pages:
+        return pages
+    counts: Counter[str] = Counter()
+    for text in pages:
+        counts.update({line.strip() for line in text.splitlines() if line.strip()})
+    repeated = {line for line, n in counts.items() if n >= max(min_pages, share * len(pages)) and len(line) <= 140}
+    seen: set[str] = set()
+    out = []
+    for text in pages:
+        kept = []
+        for line in text.splitlines():
+            key = line.strip()
+            if key in repeated:
+                if key in seen:
+                    continue
+                seen.add(key)
+            kept.append(line)
+        out.append("\n".join(kept))
+    return out
+
+
+def _picture_ratio(page: Any, ignore: set[int]) -> float:
+    """Largest picture / page area, ignoring backgrounds (>= 90 %) and pictures on most pages."""
+    area = abs(page.rect.width * page.rect.height) or 1.0
+    best = 0.0
+    try:
+        infos = page.get_image_info(xrefs=True)
+    except Exception:  # noqa: BLE001
+        return 0.0
+    for info in infos:
+        if info.get("xref") in ignore:
+            continue
+        x0, y0, x1, y1 = info.get("bbox", (0, 0, 0, 0))
+        ratio = abs((x1 - x0) * (y1 - y0)) / area
+        if ratio < 0.9:
+            best = max(best, ratio)
+    return best
+
+
+def visual_page_indexes(doc: Any, *, min_picture: float = 0.12, max_status_words: int = 6) -> list[int]:
+    """0-based pages that EXTRACT must also see as images: no text layer, a damage legend whose
+    marks live in a picture ('B: Boyalı', 'B/2: Lokal Boyalı'), or a large picture on a damage
+    page without a per-part status table in the text layer."""
+    seen: Counter[int] = Counter()
+    for page in doc:
+        try:
+            seen.update({int(i["xref"]) for i in page.get_image_info(xrefs=True) if i.get("xref")})
+        except Exception:  # noqa: BLE001
+            continue
+    repeated = {x for x, n in seen.items() if doc.page_count >= 3 and n >= 0.6 * doc.page_count}
+    picked: list[int] = []
+    for index, page in enumerate(doc):
+        raw = page.get_text("text")
+        folded = fold(raw)
+        if _letter_count(raw) < MIN_LETTERS_PER_PAGE or _LEGEND.search(folded):
+            picked.append(index)
+        elif (_picture_ratio(page, repeated) >= min_picture and _DAMAGE_WORDS.search(folded)
+              and len(_STATUS_WORDS.findall(folded)) < max_status_words):
+            picked.append(index)
+    return picked
 
 
@@ -186,6 +484,17 @@
                 image_pages.append(index)
         has_text = len(image_pages) < doc.page_count
+        layout: list[str] = []
+        visual: list[int] = list(image_pages)
+        if has_text:
+            try:
+                layout = drop_repeated_lines([
+                    "" if index in image_pages else layout_page_text(doc[index]) for index in range(doc.page_count)
+                ])
+                visual = sorted(set(visual) | set(visual_page_indexes(doc)))
+            except Exception as exc:  # noqa: BLE001 - layout is an extra; the plain text stays usable
+                log.info("pdf layout reading failed for %s: %s", path.name, exc)
+                layout = []
         result = PdfText(pages=pages, has_text_layer=has_text, page_count=doc.page_count, image_pages=image_pages,
-                         path=path)
+                         path=path, layout_pages=layout, visual_pages=visual)
     if result.has_text_layer:
         result = result.model_copy(update={"role": classify_pdf_text(result.text)})
```

