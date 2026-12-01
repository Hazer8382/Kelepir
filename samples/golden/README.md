# Golden test seti (sentetik)

132 sentetik ilan ve beklenen sonuçları. Bitmiş akışı uçtan uca ölçmek için: F1–F4 elemeleri, F5 hızlı karar,
U15–U19 karar bayrakları (gizli, ⏳ İnceleniyor, fiyat bandı, ⭐, 🤝 teklif, favori, olur, bakım rezervi) ve otomatik
Telegram kartı. Hiçbir ilan gerçek değil. URL'ler sahte, hiçbir zaman açılmıyor.

## İçerik

| Yol | Ne |
|---|---|
| `cases/NNN-*.yaml` | 132 vaka (girdi + beklenti); 079–098 2026-11-29 triyajında, 099–102 2026-11-30 (R2c: U4, K12, rezerve, rapor hasar notu), 103–132 2026-11-30 (U15–U19 kabul testleri ve kullanıcı kalibrasyonu, `docs/kullanici-kalibrasyon.md`) eklendi |
| `artifacts/<id>/ekspertiz.pdf`, `ilan.png` | 6 vaka için sentetik rapor ve ilan görüntüsü (025, 027, 030, 032, 034, 035). Ayrıntı: "Belgeler" |
| `tools/check_cases.py` | Vaka dosyalarını doğrular, özet basar (r, r_temiz, r_bayi) |
| `tools/make_artifacts.py` | PDF ve PNG'leri yeniden üretir ve kontrol eder |
| `tools/clear_patch_marks.py` | Yaması gelen vakalardan `awaits_patch` işaretini siler (`clear_patch_marks.py 073 079 …`) |
| `run_golden.py` | Koşucu (entegre boru hattının çağrılarıyla hizalı) |
| `results/run.json`, `results/run.txt` | Son koşu (`--strict-soft --strict-gaps`), makine ve insan okunur |
| `results/triage.md` | Uymayan her vakanın sınıfı, kök nedeni, önerilen düzeltme ve öncelikli düzeltme listesi |
| `results/2026-11-30-integrator-patches.diff` | `awaits_patch` vakalarının beklediği kod yamaları (P1–P4, P6, P8: rules/normalize ve testleri); `git apply` ile uygulanır, ayrıntı `results/triage.md` |

Spec boşlukları için karar önerileri: `docs/decisions-proposed.md` (K1–K12).

## Çalıştırma

1. Vakaları doğrula: `.\.venv\Scripts\python.exe samples\golden\tools\check_cases.py --summary`
2. Belgeleri üret: `.\.venv\Scripts\python.exe samples\golden\tools\make_artifacts.py`
3. Karşılaştır: `.\.venv\Scripts\python.exe samples\golden\run_golden.py -v`
   - tek vaka: `--case 025`
   - sonuç tablosu: id | beklenen | gerçek | sonuç
   - çıkış kodu 1: en az bir FARK ya da HATA var (YAMA yalnız `--strict-patches` ile)
   - sıkı koşu: `--strict-soft --strict-gaps --json samples\golden\results\run.json`
   - `--fair-value model`: vakadaki piyasa yerine `estimate_fair_value` (yalnız TSB, emsal yok → güven düşük).
     Satır 6–8 bu modda çıkamaz; yalnız duman testi.
   - Koşucu boru hattının verdiği isteğe bağlı argümanları verir (`current_year`, `as_of`, `catalog`, tek
     gözlemli geçmiş) ve TSB yıl/varyant uygunluğunu `samples/market/tsb/tsb_202611.jsonl` anlık
     görüntüsünden kurar (`--no-tsb` kapatır). Gerçek `data\` klasörüne dokunmaz; yine de
     `KELEPIR_DATA_DIR` geçici bir klasöre ayarlanarak çalıştırılması önerilir.

Sonuç sözlüğü:
- **OK**: beklenti tuttu
- **UYARI**: yalnız metin/kod eşleşmesi tutmadı (Türkçe metinler ve kodlar sözleşmede sabit değil)
- **FARK**: adım, kategori, karar satırı, bildirim ya da sabit alan (enum) farklı
- **FARK\***: `spec_gap` yazılı vakada yalnız adım/kategori/satır/bildirim farkı var. Varsayılan olarak başarısız
  sayılmaz (`--strict-gaps` ile sayılır). Şu an hiçbir vakada `spec_gap` yok: açık noktalar `*_also_ok` ile yazıldı.
- **YAMA**: `awaits_patch` yazılı vakada fark. Beklenti kullanıcının kararını yazar; kodu ona getirecek yama
  `results/2026-11-30-integrator-patches.diff`'te (rules/valuation sahibine) bekliyor. Varsayılan olarak başarısız
  sayılmaz (`--strict-patches` ile sayılır). Yama gelip vaka geçince koşucu "işareti kaldırın" UYARI'sı verir.
- `--strict-soft`: yalnız metin/kod tutmayan eşleşmeler ve `soft: true` eşleştiriciler de FARK sayılır.
- **HATA**: istisna oluştu ("henüz hazır değil" = fonksiyon yazılmamış)
- Yasak metinler (beklentiden bağımsız, değerlendirilen her vakada): gerekçe, soru, gizleme nedeni, ilk iş ve teklif
  satırında uzaklık ("uzaklık +2", "120 km uzak"; U21) ya da "pazarlığa gerek yok" (U17) geçerse FARK.

## Vaka formatı

- `id`, `title`, `why`: kısa ad ve neyi test ettiği
- `input`: ilan bilgisi, site nasıl gösteriyorsa öyle
  - `channel`: `user_text` (panel) · `email_alert` (uyarı satırı, yalnız başlık/fiyat/yıl/km/il) · `corporate` · `extension`
  - `listing_title`, `make`, `model`, `version` (paket), `model_year`, `first_reg_year`, `km`, `price_tl` (tam sayı)
    ya da `price_text`, `fuel`, `gearbox_text`, `body`, `seller_type`, `city`, `description` …
  - `damage`: `default` (listede olmayan şema parçaları), `parts: [{part, status}]`, `tramer_text`, `heavy_damage_text`
  - `ekspertiz` (isteğe bağlı): `parts`, `microns: {parça: µm}`, `structural_ok`, `tramer_records: [{amount_tl, year}]`,
    `tramer_none`, `bolt_on_only`, `obd`, `tyres_mm`, `comment`
    - `parts` öğesinde isteğe bağlı `note`: parçanın yanındaki rapor notu ('HAVUZ İÇİNDE HASAR MEVCUTTUR'); koşucu
      bunu EXTRACT'ın `not` alanı gibi kanıta yazar (`kanit; not: ...`)
  - `badges` (yalnız `corporate`): `{reserved: true}` / `{sold: true}`; kaynakların `RawListing.extra`'ya yazdığı
    Otokoç 'Rezerve Edildi' / Toyota 'Rezerve'/'Satıldı' rozeti
    - `structural_ok: true` = **listelenmeyen** direk/podye/şasi/marşpiyel/taban/göğüs/tavan rayı parçaları orijinal.
      `parts` içinde işlemli yazılan yapısal parça (ör. 027 A/B direk, 028 podye) kendi durumunu korur.
  - `part` değerleri: `kelepir.core.enums.Part` (ör. `hood`, `b_pillar_left`, `trunk_floor`)
  - `status`: `orijinal | lokal_boyali | boyali | degisen | sokulup_takilmis | belirtilmemis`; raporda ayrıca
    `macunlu | duzeltme | kaynakli | boyasiz_gocuk` (PDR)
- `market`: bu ilanın değerleme sonucu. Koşucu bunu doğrudan `FairValue` olarak verir (ayrıntı: "Piyasa değeri")
  - `p50_tl`, `p25_tl`, `p75_tl`, `n`, `confidence`, `k_tl` (TSB kasko, 202611R3 tam tip adı)
  - `p50_clean_tl`: hasar düşülmemiş p50 → `FairValue.p50_clean` (satır 4 "temiz p50")
  - `dealer_p50_tl`: temiz bayi düzeyi (bilgi; koşucu kullanmaz), `source`: kanıt, `calc`: hesap
  - `app_prior_tl`: uygulamanın kendi önseli (TSB K × kasko önseli, emsalsiz), `calibration`: kullanıcının değeriyle
    farkı. Bilgi amaçlı, koşucu kullanmaz (fark FARK değildir). Ayrıntı: "Kullanıcı kalibrasyonu".
- `artifacts`: `ekspertiz_pdf` (`table | two_column | grid | scanned`), `ilan_png`
- `expect`:
  - `stops_at`: `F1–F4` ya da `null`. `stops_at_also_ok` ile ikinci bir adım da kabul edilebilir.
  - `category`: `ALINIR | ARA | RISKLI_UCUZ | ALINMAZ | DOLANDIRICILIK`. `category_also_ok` ile başka kategori de kabul.
  - `rule_row`: spec 6.6'daki karar satırı (1–10); `rule_row_also_ok` ile ikinci satır da kabul
  - `delivery`: `loud | bundle | silent` (spec 6.6 bildirim sütunu; koşucu saati 10:00, sessiz saat yok)
  - `reject_reasons`, `must_include_reasons`, `must_not_trigger`: eşleştiriciler (aşağıda)
  - `call_questions_expected: true`: en az bir satıcı sorusu beklenir. `false` ise kontrol edilmez.
  - `must_ask`: beklenen soru (kod/metin)
  - `rule_row`, `delivery`, `call_questions_expected` ve `must_ask` yalnız **birincil** kategori çıkınca kontrol
    edilir (kabul edilen ikinci kategori, ör. ALINMAZ, soru sormayabilir).
  - `normalized`: `price_status`, `price_cash`, `gearbox_class`, `lpg`, `tier`, `seller_type`, `row_level`
  - `notes`: hesap ve açık noktalar (README boşluk numarasıyla)
  - U15–U19 bayrakları (`scores.extra`, kaynak `rules/verdict.py`):
    - her zaman: `hidden` (U15 Elenenler; F1–F4'te durmak da gizli sayılır), `hidden_reason_any` (gizleme nedeninde
      geçen metin)
    - değerlendirilen her vakada: `pending_detail` (U16 ⏳ İnceleniyor), `auto_card: none | silent | loud | bundle`
      (`notify.outbox.automatic_card`, minimal mod; `none` = kart yok)
    - yalnız birincil kategori çıkınca: `price_band` (`firsat | alinir | ara | ara_dusuk | alinmaz`, liste de olur),
      `firsat` (⭐), `favourite` (U19), `olur` (`yuksek | orta | dusuk` = 🟢🟡🔴), `offer_tl: [alt, üst]` (🤝 açılış
      teklifi aralığı; `null` = satır yok), `first_action_any`, `budget_tl` (favori tavanı ya da genel bütçe),
      `maintenance_cost_tl: [alt, üst]` (bakım rezervi)
  - U24/U25 bayrakları (round 5, 30.11.2026 akşam; `scores.extra`): kesin kurala takılmayan aracın kategorisini AI
    verir. Koşucu AI çağırmadığı için böyle bir vaka `category: ARA` + `ai_pending: true` ('📞 ARA · 🤖 AI
    değerlendiriyor') beklenir; kuralların kendi sonucu `rule_category` ile kilitlenir (karar satırı `rule_row` aynı
    kalır, fiyat yüzünden ❌ yok, otomatik kart AI karar verince: `auto_card: none`). U25 İnceleme: `inceleme: true` +
    `inceleme_reason_any` (gerekçe metninde geçen parça, ör. 'sol C direği lokal boyalı'); kategori ARA, kart yok.
    Round 5 P3/P4 kuralı: sıkı 'çok ucuz' bandına girmeyen P3/P4 aracı gizli (076), girense AI'a gider (133); açılıp
    okunmayacak satır gizli (134), okunacak satır yalnız sayılır (110/111/208, `pending_detail: true`).
  - `awaits_patch`: beklenti bir kod yamasını bekliyor (sonuç YAMA; yukarıda)
- `followup` (029, 037): sonradan gelen satıcı notu (`note`) ya da rapor (`ekspertiz`). Kararın yeniden hesaplanmış
  hâli `followup.expect` ile karşılaştırılır.

Eşleştiriciler:
- Gerekçe (`Reason`) için anahtarlar:
  - sabit enum'lar: `step` (F1–F6), `severity` (A/F1/F2/X/R), `part` (liste de olur)
  - sabit olmayanlar: `code_any` (glob kalıbı), `text_any` (Türkçe katlanmış alt metin), `soft`
  - Sabit anahtar tutmazsa sonuç FARK olur. Yalnız metin ya da kod tutmazsa UYARI olur. `soft: true` sabit anahtarlı
    eşleştiriciyi de UYARI'ya indirir (ör. 035'teki kapı, boşluk 6).
- `must_not_trigger` için ayrıca: `{category: X}`, `{stops_at: F4}`, `{keyword_group: lpg}` (olumsuzlanmamış eşleşme
  olmamalı), `{fact: heavy_damage, value: true}`, `{lpg_state: present}`.
- Kod kalıpları (`x_*`, `f2_bant_ustu`, `f3_manuel`, `f4_lpg*`, `hasar_hood_*`, `desen_*`) rules ekibinin testlerinden
  ve `rules/damage.py`'den alındı. Sözleşmede sabit değiller. Entegre koddaki gerçek kodlar 2026-11-29'da 001
  (`x_psa_16_thp`) ve 002 (`x_brand`) için güncellendi.

## Piyasa değeri (market.p50)

`market.p50_tl` = **bu ilanın** piyasası: U17'den (2026-11-30) beri benzer ilanların tipik **istek** fiyatı, km ve
hasar dahil. `r = nakit fiyat / p50 − 1` bununla hesaplanır. Hesap:

1. Temiz bayi düzeyi (`dealer_p50_tl`): araştırmadaki bayi/kurumsal ilanlar (otonomi, Otokoç, Toyota Xchange) ve
   `config/kasko_ratio_prior.yaml` önseli.
2. Satıcı farkı: U17'den beri yok. Sahibinden −%5 kaldırıldı; eski vakaların `calc`'ı bunu "÷0,95" notuyla yazar.
   Satır düzeyi (e-posta satırı): koşulsuz medyan, hasar terimi yok.
3. Hasar önseli (spec 6.5 orta değerleri, `valuation/fair_value.py` ile aynı): boyalı civatalı −%2,25, lokal yarısı,
   değişen civatalı −%7,5, boyalı arka çamurluk −%5, değişen arka çamurluk/panel −%10, tavan −%20, PDR/sök-tak −%0,45;
   tampon/far sayılmaz; toplam en fazla −%30. Hasar düşülmeden önceki değer `p50_clean_tl`.
4. Tramer etkisi spec'te sayısal değil: fixture'a katılmadı.
5. Kullanıcının değeri bilinen ailelerde piyasa onun cevaplarıyla uyumlu seçildi (aşağıda "Kullanıcı kalibrasyonu").

## Kullanıcı kalibrasyonu (2026-11-30)

Kaynak: `docs/kullanici-kalibrasyon.md` (#1–#12, A, B, azami fiyatlar). Vakalar kullanıcının kararını bekler. Piyasa
(p50) tipik istek fiyatıdır (U17); uygulamanın önseli `market.app_prior_tl` alanında. Entegrasyonda (30.11.2026)
kullanıcının aile değerlendirmesi koda alındı: aile çarpanı (models.yaml `extensions.appeal`, r = fiyat / (piyasa ×
çarpan) − 1), bütçe üstü istek en fazla 📞 (karar P7), iki önsel düzeltmesi (kasko_ratio_prior.yaml) ve U23 (1.0 motor
F1). Çarpanlı ailelerde fixture yeniden piyasa (önsel); çarpan ikinci kez uygulanmaz.

| Aile | Kalibrasyon (koddaki karşılığı) | Vakalar |
|---|---|---|
| Clio 5 1.0 TCe X-Tronic | U23: 1.0 motor F1'de elenir (kalibrasyon #3 ve azami fiyat geçersiz; çarpan 0,80 silindi) | 010, 037, 041, 075, 100, 117, 130, 215 |
| Egea 1.6 Multijet DCT | çarpan 0,91 (models.yaml `extensions.appeal`); fixture = önsel | 046, 119, 131, 217 |
| C-HR 1.8 Hybrid 2018 | çarpan 0,97 + P7 (1,18 M > 1,15 M bütçe → 📞); fixture = önsel 1.356.000 | 122, 220 |
| Corolla 1.6 Vision MDS 2019 | −%9 (fixture; önsel ⭐ verir, ikisi de ✅) | 127 |
| Civic 1.6 i-VTEC 2017 | −%7 … −%9 (fixture); tramer nominal (karar) | 124, 132 |
| Megane 4 1.3 TCe EDC 2020 | −%6 … −%10 (fixture) | 118, 129 |
| Corolla 1.8 Hybrid 2020 | −%6 … −%8 (fixture); favori tavanı 1,2 M + P7 | 115, 128 |
| Clio 5 1.3 TCe EDC 2020 | önsel −%3,4 düzeltildi (kasko_ratio_prior.yaml `clio5_hb.tce13_edc`): önsel = kullanıcı piyasası 1.120.000 | 103–105, 125, 201–203, 223 |
| Corolla 1.8 Hybrid 2019 (180–210 bin km), Megane 4 1.5 dCi 2018 | %0 (önsel uyumlu) | 106, 107, 116, 120, 121, 123 |
| Egea 1.6 E-torQ AT 2018 | önsel ×1,175 (`egea.etorq16_at6`): 844.000 → 997.000, r −%3,7 → ✅ (#11'i ✅ yapan en küçük değişiklik) | 126, 224 (043 not) |

Paylar (sınır testleri hariç):
- Eşiği geçmesi beklenen vakada r, eşikten en az 5 puan aşağıda (satıcı farkı −%10 olsa da tutar). İstisnalar:
  040 (satır 9'u ayırt eden vaka, spec eşiğine 1,5 puan; boşluk 19) ve 047 (3,3 puan; üç sonuç da kabul).
- Geçmemesi beklenen vakada bayi okumasıyla (satıcı farkı ve hasar düşülmeden) bile eşiğe en az 1,5 puan pay var ya
  da P < 0,2.
- models.yaml `extension_years` (2022 Corolla Hybrid, 2019–2020 C-HR, 2017 Golf, 2023 Megane): karar D1 ile normal kademe
  eşiği uygulanır (gerekçe uzatma yılını adıyla yazar); vakalar en sıkı eşik okumasında da 1,5 puan pay taşır (boşluk 20).
- Veri hatalı ilan P4 sayılabilir (boşluk 21): 048, 049, 050 o okumada da geçer; 047'de o okuma ALINMAZ (kabul).

## Beklentiler nasıl çıkarıldı

1. Tek kaynak `docs/spec.md`. Planla çeliştiğinde spec'e uyuldu; plan okuması `*_also_ok` ile kabul edildi.
   Açık boşluklar için karar önerileri (2026-11-29 triyajı) planın sözü > spec > makul varsayılan sırasıyla
   verildi: `docs/decisions-proposed.md`. Kabul edilenler vakalara işlenince `*_also_ok` kaldırılır.
2. F1–F4: spec §0 ve §5, ayrıca planın model listesi.
3. F5: spec §6.6 karar listesi, ilk eşleşen kazanır. Her vakada şunlar hesaplandı:
   - `r = fiyat / p50 − 1` (p50 yukarıdaki gibi)
   - bantlar (U17, `rules.yaml decision.bands`): ⭐ r ≤ −%8 · ✅ −%8 < r ≤ −%3 · 📞 "ara, teklif ver" −%3 < r ≤ +%5 ·
     📞 düşük öncelik +%5 < r ≤ +%10 (yalnız P1/P2) · üstü ❌. P3/P4'te tüm sınırlar 12 puan sıkı (karar P10). Fiyat güveni
     düşükse ✅/⭐ yok, sınırlar +2,5 puan. Her şey temizse sınırın 1 puan üstü iyi banda sayılır. Uzaklık en fazla
     +2 puan ve hiç yazılmaz (U21). 2026-11-30 öncesi kademe eşikleri (P1 −8, P2 −10, P3/P4 −15; uzaklık +2/+4/+6)
     eski vakaların `notes`'unda duruyor.
   - satır 5 (yalnız satır bilgisi): her fiyatta ⏳ İnceleniyor (U16), kart yok; ❌ yalnız detay okununca.
   - P(son fiyat ≤ bütçe): genel 1.150.000; favoride tavan (U19: Corolla 1.8 Hybrid 1.200.000, Clio 5 ve Megane 4
     1.170.000). Pazarlık payı: sahibinden %5–8, galeri %3–5, kurumsal %0–2 (düzgün dağılım).
   - 🤝 açılış teklifi = fiyat − max(25.000, %3), 5.000'e aşağı yuvarlanır (U17; her kartta).
   - tramer oranı = tutar × TÜFE çarpanı / K. İlandaki ve rapordaki aynı kayıt bir kez sayılır (boşluk 14).
4. K değerleri TSB Kasım 2026 dosyasındaki tam tip adından (`samples/market/tsb`, 202611R3). Fiyatlar
   `docs/research/priority_models.json`, `models_shortlist.json`, `verify_valuation_market.json`'dan (Kasım 2026).
5. F1–F3 sıra testlerinde (001, 014, 016, 017, 018) fiyat bandda kalsın diye şişirildi; `why` alanında yazıyor.
6. Koşucu yapay zekâ çağırmaz. Rapor bilgisini (`ekspertiz`) `source=report` olguları olarak kendisi ekler.

**Plan örneği "temiz Corolla Hybrid 1,2 M → ✅" (025/026):**
- 2022 Dream, 60 bin km, bayi ≈ 1,52 M → sahibinden p50 1.444.000 → r −%16,9 → ✅ (025)
- aynı araç galeride (p50 1,52 M, pay %3–5): P ≈ 0,42 → 📞 'pazarlıkla bütçeye girebilir' (026)
- 2020 Dream 124 bin km (önsel bayi ≈ 1,26 M, sahibinden ≈ 1,20 M) 1,2 M'de eşiği geçmez → satır 10.
- Yani plan örneği ancak piyasanın belirgin altındaki bir araçla tutar (boşluk 17).

## Belgeler (artifacts)

- Spec §7: metin katmanlı PDF EXTRACT'a gitmez. 025, 030, 032, 034, 035 `ingest.pdf` ile okunur; yalnız 027
  (taranmış, metin yok) EXTRACT ile okunur.
- Tablo düzeni (030, 034): durum sütunları X işaretiyle. `get_text("text")` X'i parça adının arkasına yazar, sütun
  kaybolur. Metin yolu kelime koordinatlarıyla okumalı (`get_text("words")`, X'in x'i → sütun başlığı) ya da sayfa
  görüntüye çevrilip EXTRACT'a verilmeli. Kontrol: 030 bagaj kapağı ve arka tampon → Değişen; 034 sol arka kapı → Boyalı.
- PNG'lerde "Tramer" satırı var (`input.damage.tramer_text`); 034'te ilan tutarı yılsız, yıl yalnız raporda.

## Spec boşlukları (karar gerekli)

Karar önerileri `docs/decisions-proposed.md`'de (öncelik: planın sözü > spec > makul varsayılan). Önerisi yazılanlar
aşağıda "→ Kn" ile işaretli. 2026-11-30 (R2c): K3, K5, K6, K7, K9 (D4) ve K12 kabul edildi ve uygulandı; ilgili
vakalarda `*_also_ok` kabulleri kaldırıldı (010, 037+, 066, 094), 069'a rapor eklendi, 088'in çelişkisi F1 lehine
çözüldü. D2 güncellendi: satır 9 P1/P2'de spec eşiği (−%12 + uzaklık), P3/P4'te kademe eşiğinin sıkısı (K2).

1. **Ekspertiz yoksa:** plan "📞 ARA", spec 6.6 satır 6 ve §10'daki not örneği "✅". → K12 kabul (planın sözü): rapor
   kanıtı (ekspertiz belgesi ya da kaput+tavan+A/B direklerini kapsayan kurumsal döküm) olmadan ✅ yok, 📞 ARA
   "Ekspertiz raporu var mı?" (010, 037+, 100). ✅ beklenen vakalarda rapor var (025, 029+, 034, 038, 055, 082, 091).
   2026-11-30 U18: kaput, tavan ve direkler ilana göre temizse rapor yokluğu ✅'yi durdurmaz, ilk iş "📄 Ekspertiz
   raporu iste" (104, 116, 124…). İstisna: Megane 4 1.5 dCi 110 EDC'de rapor şart (kalibrasyon #6, P4; vaka 121).
2. **Fiyat yok / "Fiyat sorunuz":** `belirsiz` karar listesinde yok (012: ARA satır 2, ALINMAZ da kabul).
3. **999.999 TL** yer tutucu listesinde; "1 milyonun altı" gerçek fiyat da olabilir. → K8 (spec: yer tutucu; vaka 092).
4. **Satır 7 "price qualifies":** yalnız r mi, P ≥ 0,5 de mi? decision.py ikincisi; 077 satır 7 ve 8'i kabul eder.
   → K11 (kodun okuması: önce bütçe olasılığı).
5. **Satır 5 (yalnız satır bilgisi):** bütçe/P koşulu yok (048'de sonucu değiştirmez).
6. **≥ 800 µm kapıda:** şiddet tabloda yok, `damage.py` F2 sayıyor (035'te yumuşak). Ön çamurlukta macun da tanımsız.
7. **"Fiyat piyasanın yarısı":** plan dolandırıcılık işareti sayıyor, spec yalnız uyarı bandı (vaka yok; 033 −%30).
8. **Taksi, Civic Eco, robotize vites:** plan F1, spec F3/F4. İki adım da kabul (013–018, 022, 023).
9. **Hiç üretilmemiş otomatik (Egea 1.3 MJT):** ARA, ALINMAZ ya da F3 (047 üçünü de kabul eder).
10. **2021 otomatik Egea:** TSB'de yok, spec doğru (050). Karar gerekmiyor.
11. **Kiralık/filo:** spec ve `rules.yaml` ret değil F1 not sayıyor (046).
12. **Mekanik anahtar kelimeler (DPF/EGR/debriyaj):** F1 not mu, F2 soru mu? (038: ✅ ve 📞 kabul).
13. **LPG kapısı:** yakıt alanı yokken satıcının "LPG yok" demesi yeterli mi? (037+: ✅ ve 📞 kabul).
14. **Tramer tekrarı:** ilan ve rapor aynı hasarı yazar; bir kez sayılmalı (spec 6.3 Σ farklı kayıtlar). Toplanırsa:
    034 (ilan yılsız, rapor 2023) %14 → F2 → 📞; 035 %32,6 → R → ❌; 026 %2,8 (değişmez). Vakalar tekrarı yakalar.
15. **RİSKLİ AMA UCUZ "temiz p50":** `FairValue.p50_clean` alanı eklendi; fixture `p50_clean_tl` ile verir (030, 062).
16. **Listede olmayan model:** Juke'u araştırma hariç tutuyor, plan tutmuyor (040: F1 de kabul).
17. **Plan örneği "temiz Corolla Hybrid 1,2 M → ✅":** sonuç piyasa düzeyine bağlı (yukarı bakın).
18. **Clio 5 1.3 TCe EDC:** TSB'deki MY2019 satırı "CLIO HB" adıyla (models.yaml: Clio 4). 2021+ kesin imkânsız (048).
19. **Satır 9 eşiği:** spec "r ≤ −%12" (+uzaklık). → D2 güncellendi (2026-11-30): P1/P2 spec eşiği, P3/P4 kademe
    eşiğinin sıkısı (K2; planın ⚠️ Dikkat grubu "yalnız çok ucuzsa"). 040 (P4) iki okumada da satır 9.
20. **`extension_years`:** spec'te yok; decision.py en sıkı eşiği (−%15) uyguluyor. Vakalar iki okumada da tutar.
21. **Veri hatalı ilanda kademe:** varyant yılı tutmayınca models.yaml "listede yok" (P4) diyor; plan ailenin
    kademesini (P1) ima ediyor. 048–050 iki okumada da tutar, 047'de P4 okuması ALINMAZ (kabul).
22. **Sahibinden satıcı farkı (−%5):** `kasko_ratio_prior.yaml` "doğrulanmadı" diyor. Vakalar paylarla iki okumaya dayanıklı.
23. **"Yalnız X" + F2 birlikte:** satır 4 mü, 📞 ARA mı? (vaka yok; decision.py F2'yi yok sayıp satır 4'e gidiyor).
24. **Sel/yangın:** spec F4 listesinde yok (F5 satır 1). → K9/D4 uygulandı: F5 R, satır 1 (066, 094 artık yalnız bunu
    kabul eder).
25. **Satır 7 parantezi** yalnız kapı kalemlerini sayıyor; kapı dışı F2 (arka çamurluk macun, tramer F2, yan darbe,
    tramer yılı) için spec 6.1 "F2 → ARA" esas alındı (035, 064, 065, 073).
26. **Bildirim:** sessiz saatler (23–08), saatte 3'ten fazla ❌ gruplama ve günlük sesli bütçe koşucuda yok.
27. **Nesil–fiyat uyumu** (069): model yılı + km iki sinyal sayılıyor, ama fiyat nesille çelişiyor. → K3 uygulandı
    (r ≤ −%20 ve ±1 yılda başka nesil/X kaydı → F2 "nesil/model yılı teyit"; eşik rules.yaml `extensions.generation`).
28. **Donanım adı nesil sinyali mi?** (088, 089): → K4 uygulandı (models.yaml `extensions.generation_hints`; başka
    neslin donanımı ilk tescil/km ile çürütülmez). 088 ayrıca models.yaml X kaydıyla F1'de elenir.
29. **Serbest metindeki parça beyanları** (095–097, 086): → K5 (sayı > bilinen boyalı parça, metin kaput+tavanı orijinal
    demiyorsa F2) ve K6 (tavan rayı işlemi R) uygulandı.
30. **Mikron tabanına alüminyum/macun okuması girer mi?** (087) → K7 uygulandı (tabana yalnız çelik ve < 250 µm okuma).
31. **`tsb_type_patterns` biçimi:** models.yaml regex yazıyor, valuation kelime dizisi okuyor. → K10 (vaka etkisi yok).

## Kapsanmayanlar (sonraki tur)

- Desenler: ön darbe kümesi tek başına F1.
- Kayıtlar: marşpiyel kesme/kaynak; ön/arka panel tek başına F2; listing metninde "km düşürülmüş" (F2 + soru).
- Mikron: marka öncülünün tek başına kararı değiştirdiği vaka, PPF/kaplama, 145/170/180 sınırları (160, 250, 400, 430 var).
- Tramer: TSB arşivi K (`market.k_history`) hiç kullanılmadı; %10–25 bandında belgeli civatalı.
- Karar: satır 4 uzaklıkla, P tam 0,2/0,5, detay ilanda ağır hasar alanı eksik, bilinmeyen şehir (+4), kopya foto ≠
  dolandırıcılık, "son fiyat"/motivasyonun P'ye etkisi.
- Nesil: Clio 4 EDC / Clio 5; model_year−1 değerlemesinin eşiği geçmemesi (koşucu tek FairValue verir). Vites:
  LAUREATE tuzağı, belirsiz → unknown + soru.
- Belgeler: bozuk Türkçe glif eşlemeli PDF, 1568 px'ten uzun ekran görüntüsü (döşeme), çok fotoğraflı albüm, LPG
  foto ipucu, sonuç listesi ekranı.
- Kapsam dışı: yapay zekâ düşürmesi (spec 10 "AI ✅ ama kaput boyalı → ❌") ve F6.

## Vaka listesi

2026-11-30'dan beri ❌ satır 1 (kesin kural) ve 🚨 vakaları gizli (U15 Elenenler, `hidden: true`, kart yok); F1–F4'te
duranlar da Elenenler'de. "YAMA Pn" = `awaits_patch` (bugünkü kod başka sonuç veriyor, yama `results/` altında).

| id | beklenen | konu |
|---|---|---|
| 001–006 | F1 | Peugeot 1.6 THP (plan), BMW (e-posta, F1 F2'den önce), Chery, Togg (EV), Doblo, Fiorino manuel (F1 F3'ten önce) |
| 007–009 | F2 | 1,4 M (plan), 949.999, 1.300.001 |
| 010 | F1 (gizli) | U23: 1.0 motor elenir (önceden 📞 satır 8: tam 950.000, ekspertizsiz, olumsuzluk tuzakları) |
| 011 | ❌ satır 10 | tam 1.300.000, Renew, kurumsal fiyat bütçeye inmez |
| 012 | 📞 satır 2 (❌ da kabul) | "Fiyat sorunuz" |
| 013–018 | F3 (F1 da kabul) | Dualogic, Easy R, Corolla MM, Easytronic, i-Shift, ETG6 |
| 019 | F3 | Egea manuel (plan) |
| 020–023 | F4 | ağır hasar (plan), LPG (plan), Civic Eco, taksi + "LPG yoktur" |
| 024 | ❌ satır 1 | kaput boyalı (plan) |
| 025 / 026 | ✅ / ✅ ⭐ | 2022 Corolla Hybrid 1,2 M, sahibinden / galeri (026: favori tavanı 1,2 M, U19) |
| 027 / 028 | ❌ satır 1 | tavan + A/B direk + kapı / podye + şasi |
| 029 | 📞 → ✅ | C-HR, iki kapı değişen, B direği bilinmiyor → rapor gelir |
| 030 / 031 | ⚠️ satır 4 / ⚠️ satır 4 | küçük C direği lokal boya (+ civatalı yüksek tramer) çok ucuz / temiz piyasanın %18 altı (U15 sınırı −%15; eskiden ❌) |
| 032 / 033 | ❌ / 📞 | kaput 175 µm: Toyota tabanında boyalı, VW tabanında teyit (+ çok ucuz, dolandırıcılık değil) |
| 034–036 | ✅ / 📞 / ❌ | tramer %3–10 (yılsız ilan + yıllı rapor), %10–25 (+520/820 µm), %25 üstü yapısal |
| 037 | F1 (gizli) | U23: Clio 1.0 X-Tronic elenir (önceden kaput belirtilmemiş + satıcı notu takibi; takip 029 ile kapsanıyor) |
| 038 | ✅ (📞 da kabul) | dizel debriyaj/DPF/EGR = yakın masraf, kuru EDC "Yarı Otomatik" |
| 039 | 🚨 satır 3 | kapora + noter kaporası + yurt dışı + çekici + yabancı numara |
| 040 | F1 (gizli) | U23: Juke 1.0 DIG-T DCT (önceden 📞 satır 9: listede yok, az emsal) |
| 041–046 | ❌ / 📞 8 / 📞 8 / ❌ / ❌ / 📞 8 | piyasa fiyatında: Clio X-Tronic, Megane 1.3 TCe galeri (+ alt dize tuzakları), Egea E-torQ, Corolla 1.6 MDS, C-HR (Toyota Xchange), Otokoç filo Egea (U17: +%5'e kadar "teklif ver") |
| 047–050 | 📞 | veri hatası: Egea 1.3 MJT otomatik (❌/F3 da kabul), Clio 1.3 TCe 2022 (e-posta: ⏳ satır 5), Corolla 1.6 2021, 2021 otomatik Egea |
| 051 | ❌ satır 10 | "+KDV 1.050.000" → nakit 1.260.000 (spec 10) |
| 052 / 053 / 054 | 📞 satır 2 / ⏳ satır 5 / 📞 satır 2 | peşinat fiyatı, yer tutucu 1.111.111 (e-posta satırı: U16 ⏳ İnceleniyor, eskiden ❌), "fiyat takasla geçerlidir" |
| 055 | ✅ satır 6 | kaput PDR + değişen ön çamurluk, rapor podye orijinal (iki F1) |
| 056 / 057 / 058 | 📞 / ❌ / ❌ | kaput sökülüp takılmış (rapor > ilan), kaput lokal boya, kaput tam 250 µm |
| 059 / 060 | 📞 satır 7 / ✅ ⭐ | tavan belirtilmemiş + çamurluk değişen raporsuz; tavanda boyasız dolu düzeltmesi (U15: yalnız not) |
| 061 | 📞 satır 7 | değişen kapı + aynı taraf marşpiyel boyası (kullanıcı kararı U4, docs/decisions.md; eskiden ❌) |
| 062 | ✅ ⭐ satır 6 | arka çamurluk değişen, rapor C direği/tavan rayı orijinal, çok ucuz (U25: değişen arka çamurluk tek başına not; eskiden ⚠️, sonra U15 ile gizliydi) |
| 063 | ❌ satır 1 | C direği boyalı (lokal değil) |
| 064 / 065 | 📞 satır 7 | arka çamurluk 400 µm + marşpiyel 430 µm sınırları; aynı taraf yan darbe |
| 066 | ❌ satır 1 | "sel hasarlı" + "ağır hasar kaydı yoktur" (K9/D4: F5 R) |
| 067 / 068 | F4 | vekaletle satış; LPG söküldü |
| 069 | 📞 satır 7 | "CLIO 1.2 TCE EDC 2025" 950.000 (spec 10 nesil tuzağı; K3, rapor var) |
| 070 / 071 | F3 (F1 da kabul, U23) / ✅ satır 6 | Fiat 500 1.0 Hybrid manuel; Yaris 1.5 Hybrid Cool e-CVT (spec 10), U17 ile r −%5,3 → ✅ |
| 072 | 🚨 satır 3 | iki zayıf sinyal (yalnız WhatsApp + IBAN) |
| 073 | ✅ ⭐ (YAMA P2) | yılı bilinmeyen tramer, kaskonun %1,9'u → favoride normal (bugün 📞 satır 7) |
| 074 | ❌ satır 1 | ilan boyasız, rapor kaput boyalı (132 µm) |
| 075 / 076 | F1 (gizli) / 📞 satır 8 | Trabzon Clio X-Tronic: U23 ile F1; Megane 1.2 TCe P3 r −%11,7 → 📞 (P10: P3/P4'te ✅ ancak −%15) |
| 077 | 📞 satır 7/8 | kaput belirtilmemiş + P ≈ 0,42 (boşluk 4) |
| 078 | F4 | ÖTV muaf, ilk tescilden 5 yıl dolmadı |
| 079 / 080 | ❌ satır 1 (YAMA P1) | desen: 5 boyalı parça; 3 değişen parça (rapor podye/B direği temiz). U15 ek kuralı: gizli (bugün 📞 satır 7) |
| 081 | ❌ satır 1 | hava yastıkları açıldı (F4 değil) |
| 082 | ✅ → ❌ satır 1 | temiz raporlu Egea; kullanıcı notu: TÜVTÜRK'e göre km düşürülmüş (belgeli) |
| 083 | F4 | MA plaka |
| 084 / 085 / 086 | ❌ satır 1 | komple boya raporsuz; raporda ön göğüs + taban; ilan metninde tavan rayı kaynak (K6) |
| 087 | 📞 satır 7 | Prius alüminyum kaput/bagaj 'ölçüm dışı', arka çamurluk 430 µm, taban öncülden (K7) |
| 088 / 089 | F1 / 📞 satır 7 | nesil tuzakları: Megane 'Touch Plus' 2016 (models.yaml X kaydı), Corolla '1.6 Advance' 2019 (K4) |
| 090 | F3 | Egea Station Wagon manuel: 'STATION' ≠ AT |
| 091 | ✅ satır 6 | '950.000 TL + KDV' galeri → nakit 1.140.000 |
| 092 | 📞 satır 2 | 999.999 TL, kullanıcı gönderdi (K8) |
| 093 | F4 | e-posta satırı "LPG'si sökülmüştür" |
| 094 | ❌ satır 1 | "selden çıkmadır" + Bireysel/Selçuklu tuzakları (K9) |
| 095 / 096 / 097 | 📞 / ❌ / 📞 | serbest metin: kapı boyalı + kapı değişen; arka çamurluk değişen; "2 parça lokal boya" şemayla çelişiyor (K5) |
| 098 | 📞 satır 7 | raporda 'orijinal' kaput tam 160 µm (alt sınır) |
| 099 | ❌ satır 1 | U4'ün öbür yarısı: değişen kapı + aynı taraf marşpiyel KAYNAKLI (boyası 061'de 📞) |
| 100 | F1 (gizli) | U23: Clio 1.0 X-Tronic elenir (önceden Otokoç temiz özet + rapor takibi) |
| 101 | 📞 satır 7 | Toyota Xchange 'Rezerve' rozeti, kurumsal döküm direkleri kapsıyor (K12 kurumsal kanıt) |
| 102 | F1 (gizli) | U23: Taliant yalnız 1.0 (önceden 📞 satır 7: rapor havuzu ORİJİNAL yazıp hasar notu düşüyor) |
| 103 / 104 / 105 | 📞 satır 8 / ✅ / ✅ ⭐ | U17 kabul: Clio 5 1.3 TCe Touch 2020 (piyasa 1,12 M) 1,10 / 1,08 / 1,03 M; teklif satırı, raporsuz ✅ (U18) |
| 106 / 107 | 📞 satır 8 / ✅ | U19 kabul: Corolla Hybrid 2019 180 bin km 1,22 M (olur 🟢, bakım rezervi) / 1,19 M + rapor (tavan PDR not) |
| 108 / 109 | ❌ satır 1 / F1 (gizli) | U15 kabul: Megane 1.5 dCi kaput değişen + arka direk lokal boya; 208 1.2 PureTech temiz |
| 110 / 111 | ⏳ satır 5 | U16 kabul: arama satırı Corolla Hybrid; %17 ucuz görünen 2023 Egea (kart yok) |
| 112 / 113 / 114 | ❌ satır 1 (YAMA P1) | U15 ek kuralı: 5 işlemli parça (favori Clio); 3 değişen kapı (favori Corolla); "komple boyandı" + rapor kaput orijinal |
| 115–127 | kalibrasyon #1–#12 | 115 📞 8, 116 ✅ (P2), 117 ❌ pahalı, 118 ✅, 119 📞 8, 120 ❌ km (P3), 121 📞 7 rapor şart (P4), 122 📞 8, 123 ✅ (P2), 124 ✅ + bagaj sorusu (P2, P6), 125 ✅ (tavan PDR), 126 ✅ (P2), 127 ✅ (P8) |
| 128–131 | ✅ | azami fiyatlar: Corolla Hybrid 2020 1,15 M, Megane 1.3 TCe 2020 1,15 M, Egea DCT 2023 1,05 M; 130 Clio X-Tronic 2022 900.000 U23 ile F1 (P9 geri alındı, band_min 950.000) |
| 132 | 📞 satır 7 | P2 sınırı: yılı bilinmeyen tramer kaskonun %12,8'i → "tramer yılı / PARCA" sorusu kalır |
