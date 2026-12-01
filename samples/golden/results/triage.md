# Golden triyajı

## R3 (2026-11-30 öğleden sonra): U15–U19 ve kullanıcı kalibrasyonu

Koşu (depo kökü, `KELEPIR_DATA_DIR` geçici klasör): `run_golden.py --strict-soft --strict-gaps --json
samples\golden\results\run.json` → `results/run.json`, `results/run.txt`.

| Koşu | Satır (vaka) | OK | UYARI | YAMA | FARK |
|---|---|---|---|---|---|
| Depo (yamasız) | 136 (132) | 122 | 0 | 14 | 0 |
| Yamalı kopya (`2026-11-30-integrator-patches.diff` uygulanmış) | 136 (132) | 122 | 13 ("işareti kaldırın") | 1 (130) | 0 |

### Beklentisi değişen eski vakalar (kullanıcı kararı; kod hatası değil)

| Vaka | Eski → yeni | Neden |
|---|---|---|
| 010, 037/037+, 100/100+ | 📞 7 / ✅ → 📞 8 | Clio X-Tronic piyasası × 0,78 (kalibrasyon #3); U18 (raporsuzluk engel değil) |
| 026 | 📞 8 → ✅ ⭐ | U19: favori Corolla tavanı 1.200.000 |
| 030 / 031 | ⚠️ 4 / ❌ 10 → ⚠️ 4 sessiz / ⚠️ 4 | U15: istisna sınırı temiz piyasanın −%15'i (eski −%22) |
| 034 | ✅ | favori: belgeli tramer %3–10 not (F1 değil), soru kalktı |
| 041, 075 | ❌ 10 | kalibrasyon #3 (075'te uzaklık metni yok, U21) |
| 042, 043, 046 | ❌ 10 → 📞 8 | U17: +%5'e kadar "ara, teklif ver"; 046 Egea DCT × 0,91 (kalibrasyon #5) |
| 048, 053 | 📞 5 / ❌ → ⏳ 5, kart yok | U16 |
| 060 | 📞 7 → ✅ ⭐ | U15: tavanda boyasız dolu düzeltmesi yalnız not (keywords.yaml `tavan_pdr` F1, `tavan_dolu_duzeltme` F2) |
| 062 | ⚠️ 4 → ❌ 1 gizli | U15: arka çamurluk değişimi R |
| 071 | ❌ 10 → ✅ 6 | U17 bantları |
| 076 | ❌ 10 → ✅ 6 | U17 + P3 `tier_shift` −0,07 (karar P10) |
| 024, 027, 028, 032, 036, 057, 058, 063, 066, 074, 081, 082+, 084–086, 094, 096, 099 | + `hidden: true`, kart yok | U15 Elenenler |
| 039, 072 | + gizli, neden "dolandırıcılık" | U15 |
| 073 | 📞 7 → ✅ ⭐ (YAMA P2) | yılı bilinmeyen tramer nominal oranla (koordinatör cevabı (1)) |
| 079, 080 | 📞 7 → ❌ 1 gizli (YAMA P1) | U15 ek kuralı (≥ 5 işlemli / ≥ 3 değişen parça) |

### YAMA bekleyen vakalar

Yamalar `results/2026-11-30-integrator-patches.diff`'te: `git apply --check` depoda temiz. Uygulandıktan sonra
13 vakanın işareti silinir: `tools\clear_patch_marks.py 073 079 080 112 113 114 116 120 121 123 124 126 127`
(yamalı kopyada denendi: 135 OK, 1 YAMA = 130, karar bekliyor).

| Yama | Değişiklik | Vakalar |
|---|---|---|
| P1 | gövdede ≥ 5 boyalı/lokal/değişen parça, ≥ 3 değişen parça (kapılar dahil) ya da komple boya → R, gizli; favori dahil (`rules.yaml`, `_config.py`, `damage.py`, `keywords.yaml cok_parca_boyali`) | 079, 080, 112, 113, 114 |
| P2 | yılı bilinmeyen tramer güncel K'ya oranla: ≤ %10 favoride A, diğerlerinde F1 + soru; > %10 ya da yıllı kayıt değişmez (`decision.nominal_tramer`) | 073, 116, 123, 124, 126 (132 sınır) |
| P3 | favori km sınırı kesin: km > `km_no_penalty_max` → ❌ "km çok yüksek" (görünür) | 120 |
| P4 | Megane 4 1.5 dCi 110 EDC: rapor şart (`models.yaml report_required`), kavrama masrafı pazarlık notu | 121 |
| P6 | bagaj kapağı boyalı/değişen → "bagaj bölgesi orijinal mi?" sorusu (`rules.yaml trunk_lid`) | 124 |
| P8 | nesil: donanım adı yalnız başka nesillere karşı ayırt edici (`normalize/generation.py`; "Vision" E170'i çürütür) | 127 |
| P9 (karar) | `price.band_min` 950.000, kullanıcının Clio X-Tronic azami fiyatının (900.000) üstünde: 850.000'e inmeli mi? | 130 |

Testler (rules/normalize/models seti): yamasız 1137 geçti, yamalı 1145 (+8: `tests/test_rules_calibration.py` 6,
`test_rules_damage.py` 2); iki tarafta da aynı 27 kırık + 6 hata (kod sahibinin bitmemiş test güncellemeleri).
Tam paket (depo, yamasız, 15 dk): 3939 geçti, 32 kırık, 6 hata, 8 atlandı. Hiçbiri golden/models/keywords
değişikliğinden değil: rules testlerinin 27 + 6'sı U15–U18 öncesi davranışı bekliyor; 5'i başka sahiplerde
(`test_ai_extract_path`, `test_config_telegram_minimal`, `test_docs_consistency`, `test_valuation_fair_value` × 2).

### Açık kararlar

- P7 (isteğe bağlı): bütçe tavanının üstündeki istek fiyatı en fazla 📞 (kalibrasyon ilkesi 1: #1, #7, B).
- P10: P3/P4 `tier_shift` −0,07 → 076 (r −%11,7) ✅; plan "yalnız çok ucuzsa" diyorsa −0,12.
- P11 (çözüldü): `notify/verdicts.py` artık `rules/verdict.py`'nin anahtarlarını okuyor (`maintenance_reserve`,
  `favourite.budget_ceiling/km_no_penalty_max`; eski adlar yedek).
- P12 (isteğe bağlı): satır düzeyinde model listesinde olmayan (P4) ilan ⏳ yerine gizlensin mi (U16)?
- Önsel kalibrasyonu: aile farkları README "Kullanıcı kalibrasyonu" tablosunda (en büyükler Clio X-Tronic −%22,
  Egea E-torQ AT +%19,7, C-HR 2018 −%11,5).

## R2a-3 (2026-11-29/30, tarihçe)

Koşular (depo kökü, `KELEPIR_DATA_DIR` geçici klasör, gerçek `data\` kullanılmadı):

```
.\.venv\Scripts\python.exe samples\golden\run_golden.py -v
.\.venv\Scripts\python.exe samples\golden\run_golden.py --strict-soft --strict-gaps --json samples\golden\results\run.json
```

| Koşu | Satır | OK | UYARI | FARK |
|---|---|---|---|---|
| İlk (78 vaka, düzeltmeden önce) | 80 | 73 | 2 | 5 |
| Son (98 vaka, 2026-11-30 00:11; normal ve sıkı aynı) | 101 | 93 | 0 | 8 |

`src` bu sırada eşzamanlı düzeltme turunda değişiyordu: 025/026/077 (pazarlık) ve 095/096 (serbest metin) o turda
çözüldü, 029+ o turda bozuldu. Sonuçlar `results/run.json` (makine) ve `results/run.txt` (insan) dosyalarında.

## 1. Koşucu (run_golden.py) düzeltmeleri

Entegre boru hattından (`app/pipeline.py: _ingest/_evaluate`) kaymıştı; aynı çağrılar yapılacak şekilde düzeltildi:

- `normalize_listing(..., availability=, current_year=)`; TSB uygunluğu `samples/market/tsb/tsb_202611.jsonl`'den,
  `valuation.tsb_match.variant_availability` + `Pipeline.availability` ile aynı mantıkla kuruluyor (`--no-tsb`).
- `estimate_negotiation(..., as_of=)` (önce gerçek saat kullanılıyordu), `evaluate(..., catalog=)`, bağlamda tek
  gözlemli geçmiş (boru hattı her ilanda bir gözlem saklar), model modunda `variant_key`/`as_of`.
- `--strict-soft`: "enum alanlarıyla bulundu, kod/metin tutmadı" uyarısı da FARK sayılıyor (önce hep UYARI kalıyordu).
- `--json`: seçenekler, özet ve her satırın ayrıntısı (durma adımı, kategori, satır, gerekçe kodları, sorular).

## 2. Uymayan satırlar

Sınıf: **kod** = kod hatası/eksiği · **vaka** = vaka hatası · **boşluk** = spec boşluğu (karar: `docs/decisions-proposed.md`).

| Vaka | İlk/son sonuç | Sınıf | Kök neden | Önerilen düzeltme | Durum |
|---|---|---|---|---|---|
| 001 | UYARI | vaka | kod kalıbı `x_thp*`, gerçek kod `x_psa_16_thp` | kalıp `x_*thp*` | düzeltildi, OK |
| 002 | UYARI | vaka | e-posta satırında marka alanı yok; rules tarafının `x_marka`sı çalışmaz, normalize `x_brand` üretir | kalıba `x_brand` eklendi | düzeltildi, OK |
| 025, 026, 077 | FARK | boşluk → kod | `negotiation.estimate_negotiation`: r ≤ −%10 ise %0–3 ve "p25 altına inmez" kesmeleri P'yi ~0'a indiriyordu (025: P %8) | K1: P yalnız spec önseliyle | düzeltme turunda çözüldü (00:06), OK; 077 satır 8 (K11) |
| 040 | FARK | boşluk → vaka | satır 9 eşiği: spec −%12+uzaklık (−%14), kod kademe eşiğinin sıkısı (−%17); r −%15,5 | K2 (kodun kuralı, plan "yalnız çok ucuzsa"); fiyat 990.000 → 955.000 (r −%18,5) | düzeltildi, iki okumada da OK |
| 029+ | OK → FARK | kod (yeni gerileme) | düzeltme turunda eklenen `keywords.yaml` kuralı `panel_degisen_belirsiz` ("gövde panelleri: güvenlik ağı") başlıktaki "KAPI DEĞİŞEN" için F2 açıyor; şema ve rapor iki kapıyı adıyla gösterse de kapanmıyor → ✅ yerine 📞 | parçalar şema/rapor/metinden belli ise (aynı tür parça değişen olarak biliniyorsa ya da rapor gövde panellerini kapsıyorsa) belirsizlik F2'si üretilmesin | açık |
| 061 | OK → FARK | vaka → kod | kullanıcı kararı U4 (decisions.md): değişen kapı + aynı taraf marşpiyel BOYASI → 📞; vaka ❌ bekliyordu. Kod `rules/damage.py:_side_patterns` boyayı da "marşpiyel işlemi" sayıp R veriyor | vaka U4'e göre 📞 satır 7'ye çevrildi (km 62 bin, fiyat eşiği geçer); kodda kapı deseni marşpiyeli yalnız düzeltme/değişim/kaynakta saysın | vaka düzeltildi; kod açık |
| 069 | FARK | boşluk → kod | spec 5.6'ya göre model yılı + km uyumu iki sinyal → nesil teyitli; spec 10 ise "CLIO 1.2 TCE EDC 2025 @ 950k → teyit" diyor; fiyat (K'nın %64'ü) hiç sinyal değil | K3: r ≤ −%20 ve ±1 yılda başka nesil/X varsa F2 "nesil/model yılı teyit" | açık (simülasyonda OK) |
| 086 (yeni) | FARK | kod | "Sol tavan rayında kaynak işlemi var" hiçbir kurala takılmıyor; `damage_text` yapısal parçaları bilerek okumuyor, keywords.yaml'da tavan rayı yok → yanlış ✅ | K6: yapısal gruba tavan rayı R kuralı | açık (simülasyonda OK) |
| 087 (yeni) | FARK | kod | `rules/microns.baseline` 'orijinal' yazan 950 µm (alüminyum, ölçüm dışı) ve 430 µm (macun) okumalarını medyana katıyor: taban 690–950, arka çamurluk "orijinal / düşük: değişen şüphesi", sahte "kalın boya 690 µm" deseni. Kategori yalnız arka çamurlukta mutlak ≥ 400 µm kuralıyla doğru | K7: tabana yalnız çelik ve < 250 µm okumalar | açık (simülasyonda OK) |
| 088, 089 (yeni) | FARK | kod | spec 5.6 "package names" sinyalini kod kullanmıyor; 'Touch Plus' (Megane 3) ve 'Advance' (E170) çelişkisi görülmüyor, ilk tescil sinyali alternatif nesli çürütüyor → ✅ | K4: models.yaml `extensions.generation_hints` donanım adları nesil sinyali | açık (simülasyonda OK) |
| 095, 096 (yeni) | FARK → OK | kod | açıklamadaki kapı/çamurluk beyanları okunmuyordu (demo 2a boşluğu; 096'da yanlış ✅) | K5: serbest metin → hasar olgusu | düzeltme turunda çözüldü (`normalize/damage_text.py`), OK |
| 097 (yeni) | FARK | kod | "2 parça lokal boya" (parça yok) şemanın 'hepsi orijinal' beyanıyla çelişiyor; okunmuyor → ✅ | K5 kalan kısmı: sayı > bilinen boyalı parça ve metin kaput/tavanı orijinal demiyorsa F2 + soru | açık (simülasyonda OK) |

Satır üretmeyen ama triyajda bulunan sorunlar:

- **TSB uygunluğu boru hattında kapalı (K10, kod):** models.yaml `tsb_type_patterns` regex (başlık + test), ama
  `valuation/_text.pattern_matches` bunları `*` jokerli kelime dizisi sayıyor: 38 kalıbın 0'ı eşleşiyor →
  `variant_availability` hep boş, `lookup_k` kalıp süzgeci hep "tüm tipler denendi" notuna düşüyor. Regex ile 29/38
  varyant yıl buluyor; golden sonuçları değişmiyor (simüle edildi). Bazı kalıplar çok geniş (E170/E210, iki Prius
  nesli ortak; Megane 4 HB kalıbı Megane 3 adlarını yakalıyor).
- **decisions.md D1 uygulanmamış:** uzatma yılında kod hâlâ en sıkı eşiği kullanıyor (`f1_uzatma_yili ... (en sıkı
  eşik)`); vakalar iki okumaya dayanıklı, satır üretmiyor.
- **decisions.md D4 / K9 uygulanmamış:** sel/yangın F4'te (066, 094 "F4 de kabul" ile geçiyor).
- **K12 (ürün kararı):** raporsuz ✅ planın sözüne aykırı; uygulanınca 010/037+/038'de kabul edilen 📞 birincil olur,
  069 başka gerekçeyle 📞 verir (ona rapor eklenmeli).
- Küçükler: F1 marka gerekçesi Chery/Togg için de "premium (parça/bakım pahalı)" diyor (models.yaml
  `x.brand_reason` tek metin; `extensions.brand_groups` var); KDV notu iki kez görünüyor (`price_kdv_haric` +
  `f2_kdv_haric`); 080'de rapor podyeyi orijinal gösterdiği hâlde F1 podye sorusu soruluyor; yeni belirsiz panel
  kuralının gerekçesi kullanıcıya İngilizce grup adıyla çıkıyor ("body_panel (ilan metni: “KAPI DEĞİŞEN”)":
  `rules/decision.py:_GROUP_DEFAULTS`'ta Türkçe konu yok).

## 3. Entegratör için öncelikli düzeltme listesi

Tüm öneriler kaynak değiştirilmeden yamalarla simüle edildi (pazarlık kesmeleri yok, nesil–fiyat bayrağı, donanım
adı sinyali, serbest metin + parçasız boya sayısı, malzemeye duyarlı mikron tabanı, regex TSB kalıpları, U4,
çözülmüş belirsiz panel F2'sinin düşürülmesi): 2026-11-30 00:10 kod durumuna karşı 98 vakanın 101 satırı normal ve
`--strict-soft --strict-gaps` koşuda OK, gerileme yok.

| # | Öncelik | Dosya / fonksiyon | Değişiklik | Golden |
|---|---|---|---|---|
| 1 | P0 | `config/keywords.yaml` `panel_degisen_belirsiz` + `rules/decision.py:_keyword_issues` | belirsiz panel F2'sini, aynı tür parça şema/rapor/`damage_text` ile adıyla biliniyorsa ya da rapor gövde panellerini kapsıyorsa üretme | 029+ |
| 2 | P0 | `rules/damage.py:_side_patterns` (`door_with_pillar_or_sill_work`) | U4: marşpiyel yalnız düzeltme/değişen/kaynaklıysa kapı desenine girsin; boyada marşpiyelin kendi F2'si + podye sorusu kalsın | 061 |
| 3 | P0 | `config/keywords.yaml` `structural` | K6: "tavan rayı / rayında / rayları + kaynak, kaynaklı, işlemli, değişen, düzeltme" → R (+ yan biliniyorsa `damage.roof_rail_*` olgusu) | 086 |
| 4 | P0 | `normalize/damage_text.py` + `normalize/listing.py:normalize_listing` | K5 kalanı: "N parça (lokal) boya(lı)" parçasız ve N > şema/metinde bilinen boyalı parça sayısı, metin kaput+tavanı orijinal demiyor → F2 bayrak + soru "hangi parçalar, kaput/tavan dahil mi?" | 097 |
| 5 | P1 | `rules/decision.py:_analyze` (+ `config/rules.yaml extensions`) | K3: r ≤ −%20 (ayar) ve katalogda aynı modelin başka nesli/X kaydı model yılına ±1 → F2 "nesil/model yılı teyit" + soru | 069 |
| 6 | P1 | `normalize/generation.py:decide_generation` / `match_model` | K4: `catalog.extensions.generation_hints` donanım adları; yalnız başka nesle ait donanım geçerse o nesil çürütülemez sayılır (ilk tescil/km ezmez), kademe/X değişiyorsa F2 | 088, 089 |
| 7 | P1 | `rules/microns.py:baseline`, `rules/damage.py:_Ctx.base_for` / `assess_damage` | K7: tabana yalnız `materials.material_for(...) == steel` ve `< local_max` okumalar; yetmezse marka öncülü | 087 |
| 8 | P2 | `valuation/tsb_match.py:filter_by_patterns`, `variant_availability` (`valuation/_text.pattern_matches`) | K10: regex kalıpları tanı (katlanmış TSB adında `re.search`); models.yaml sahibi geniş kalıpları daraltsın | — (TSB uygunluğu açılır) |
| 9 | P2 | `rules/filters.py:check_f4` + `rules/damage.py:_global_patterns` | K9/D4: sel/yangın F4'ten çıkar, F5'te R (hava yastığı gibi); sonra 066/094'teki "F4 de kabul" kaldırılır | 066, 094 |
| 10 | P2 | `rules/decision.py:threshold_fraction` | decisions.md D1 (uzatma yılında normal eşik) — ya da D1 geri alınır; vakalar iki okumaya dayanıklı | — |
| 11 | P2 | `rules/decision.py:low_confidence_threshold` | K2 ile D2 arasında karar; bugünkü kod K2, D2 uygulanırsa 040 yine geçer | 040 |
| 12 | P3 | `rules/decision.py:_analyze` | K12 (ürün kararı): rapor yoksa kapı açık (satır 7 + soru); kabul edilirse 069'a rapor eklenir | 010, 037+, 038 |

Simülasyon betikleri iş alanı dışında (geçici klasör) tutuldu; yalnız doğrulama içindir, kaynak değiştirmez.

## 4. R2c durumu (2026-11-30 gece)

K3, K5, K6, K7, K12 kabul edildi; D2 güncellendi (satır 9: P1/P2 spec −%12 + uzaklık, P3/P4 kademe eşiğinin
sıkısı). Listedeki 1–12 numaralı düzeltmelerin hepsi uygulandı (K10 VAL tarafında; koşucu artık
`pattern_matches(p, tokens, text=tip_adı)` çağırıyor):

| # | Durum | Nerede |
|---|---|---|
| 1 | belirsiz panel F2'si, aynı tür parça o işle biliniyorsa ya da rapor gövde panellerini veriyorsa düşer; şema hepsini orijinal gösterip metin 'kapı değişen' diyorsa çelişki sorusu kalır | `rules/decision.py:panel_net_covered` |
| 2 | U4: marşpiyel işi = düzeltme/değişim/kaynak (kapı deseni ve yan darbe kümesi aynı tanımı kullanır) | `rules/damage.py:_side_patterns` |
| 3 | K6: `tavan_rayi_islemli` R, `tavan_rayi_mention` F2; ön göğüs ifadeleri | `config/keywords.yaml` |
| 4 | K5: `parca_boyali_sayi` (1–4 parça) güvenlik ağı; bilinen boyalı parça sayısı ya da metindeki 'kaput ve tavan orijinal' kapatır | `config/keywords.yaml`, `rules/decision.py` |
| 5 | K3: r ≤ −%20 ve ±1 yılda başka nesil/X kaydı → F2 `nesil_fiyat_teyit` | `rules/decision.py:generation_price_issue` |
| 6 | K4: donanım adları (`extensions.generation_hints`), başka neslin donanımı ilk tescil/km ile çürütülmez | `normalize/generation.py` |
| 7 | K7: mikron tabanına yalnız çelik ve < 250 µm 'orijinal' okumalar | `rules/microns.py:baseline` |
| 9 | K9/D4: sel/yangın F5 R; 066/094'te F4 kabulü kaldırıldı | (kod önceki turda) |
| 10, 11 | D1 / D2 | `rules/decision.py` |
| 12 | K12: rapor kanıtı yoksa F2 `ekspertiz_yok` + "Ekspertiz raporu var mı?" | `rules/decision.py:report_evidence` |

Ek olarak: rapor notu ('ORİJİNAL – HAVUZ İÇİNDE HASAR MEVCUTTUR') parçayı bilinmiyor yapar (102), saklı
'Rezerve'/'Satıldı' rozeti ✅'yi durdurur (101), 088'in vaka çelişkisi F1 lehine çözüldü, 047'nin 'R olmasın'
eşleştiricisi F5'e daraltıldı (models.yaml artık 1.3 Multijet'i yalnız manuel tanıyor → F3).
Son koşu: 102 vaka / 106 satır, normal ve `--strict-soft --strict-gaps` koşuda 106 OK, 0 FARK.
