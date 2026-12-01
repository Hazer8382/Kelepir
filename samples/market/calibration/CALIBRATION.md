# Değerleme kalibrasyonu — 29.11.2026 kurumsal anlık görüntü

> Üreten: `samples/market/calibration/` betikleri (`fit_priors.py` → `backtest.py` → `make_report.py`).
> Önerilen dosya: `kasko_ratio_prior.proposed.yaml` (şema `config/kasko_ratio_prior.yaml` ile birebir; uygulamanın `load_kasko_prior` + `prior_extensions` doğrulamasından geçti). `config/` değiştirilmedi.

## Özet

- **Sorun:** demo Corolla (2020 1.8 Hybrid Dream, 148 bin km, 1.199.000 TL, bireysel) “pahalı” çıktı: adil değer 1.171.000 TL. Web ilanları 1,25–1,36 M.
- **Neden:** (1) Önsel oranlar düşüktü: Corolla Hybrid 2020 için 100 bin km'de 0,86 × K; veriye göre 0,94. (2) Bireysel satıcıya %5 indirim uygulanıyordu; veri bunu desteklemiyor. (3) Hasar indirimleri piyasanın ~1,5–2 katıydı. (4) Km eğrisi 100 bin km'den sonra fazla yassıydı (yüksek km'li araca fazla değer biçiyordu).
- **Yeni önselle demo Corolla:** aşama 1 adil değer 1.279.000 TL → r -6,2 % (**uygun**, önce +2,4 % pahalı); aşama 2 (2 boyalı kapı) 1.247.000 TL → r -3,9 % (uygun). Temiz araç 148 bin km: 1.285.000 TL (web bandının içinde). Eşik -8,0 % olduğu için “ucuz” değil, “piyasa fiyatında”.
- **Geri test (uygulamanın kendi kodu, 1295 kurumsal ilan):** önsel-yalnız hata (MAPE) 8,6 % → 5,4 %; örneklem dışı (5 katlı) 8,7 % → 6,0 %; ±%10 içinde 66 % → 84 %.
- **Bant içi (950 bin–1,3 M) 363 ilan:** 132 tanesinin sınıfı değişiyor; pahalı/uygun/ucuz 210/150/3 → 87/274/2. Değişimin 107 tanesi yalnız hasar önseli değişikliğinden.
- **Riskler:** kurumsal ilanlar bayi fiyatıdır (pazarlık payı küçük); bireysel ilan farkı tek platformdan (Otokoç, 36 ilan) ölçüldü; hasar bilgisi olmayan ilanlar ~%4 ucuz; Ocak'ta TSB ve sezon kayması; az verili ailelerde (E170, Auris, Yaris, Clio 1.3, Egea 120/E-torQ) değer eğriden gelir.
- **Entegratör:** bölümün sonundaki tek dosya değişimi + güncellenecek test beklentileri.

## Ne değişti, neden

### 1. Aile × model yılı oranları (`by_model_year`)

Her ilan için y = log(ilan fiyatı / K). K, uygulamanın kendi TSB eşleşmesi ve yıl yumuşatmasıyla (`tsb_match` + `smooth_k`, 202611R3) bulundu; 222 ilanda tip anlık görüntü betiğinden farklı çıktı, 85 ilanın K'si komşu yıllara göre yumuşatıldı. Her ilan aynı referansa çekildi: 100 bin km, temiz (boya/değişen yok), hasar bilgisi var, ortalama kurumsal satıcı (Renew / Toyota Plaza / Otokoç farkları: Toyota +2,9 %, Otokoç -1,3 % Renew'e göre). Filo partileri (kaynak + bayi + TSB tipi + yıl) tek gözlem sayıldı (1331 ilan, 959 parti).

Hücre değeri aile → marka grubu (Toyota hibrit, Toyota benzinli, Renault/Dacia, Fiat, diğer) → genel eğriye büzüldü (az veri = gruba daha yakın). Eğri **fiyat uzayında**: ailenin TSB K'sinin yıllara göre seyri (aynı tiplerin zincir endeksi; makyaj/kasa değişiminde seviye farkı) geri eklenip “yaş arttıkça fiyat düşer” doğrusu kuruldu. Böylece verisiz yıllar ilan/K'nin doğrusal uzatılmasıyla değil, fiyatın yaşla düşmesiyle doldu (ör. Megane TCe 2019–20 önceki kasa tipleri, 2024 liste fiyatı sıçraması). Aynı ailede daha yeni model yılı eşit km'de en çok %3/yıl daha ucuz olabilir (ağırlıklı izotonik düzeltme: 3 ilanlık hücrelerdeki 2019/2020 terslenmesi gibi gürültüyü siler; yeni yıllarda filo çıkışlı stok etkisini korur). Eski araştırma önseli her aileye zayıf bir gözlem (sd 0,08) olarak katıldı.

### 2. Km eğrisi

`km_segment_factors` 5 katlı parti bazlı çapraz doğrulamayla seçildi: mevcut (1.0, 1.0, 0.6, 0.4, 0.25): MAE 6,01 %, ≥120 bin km 7,69 % (yanlılık +1,8 %) · orta (1.0, 1.0, 0.85, 0.7, 0.5): MAE 5,97 %, ≥120 bin km 7,48 % (yanlılık +1,0 %) · hafif (1.0, 1.0, 1.0, 0.8, 0.6): MAE 5,95 %, ≥120 bin km 7,47 % (yanlılık +0,5 %) · dogrusal (1.0, 1.0, 1.0, 1.0, 1.0): MAE 5,95 %, ≥120 bin km 7,42 % (yanlılık +0,7 %). Seçim: **hafif (1.0, 1.0, 1.0, 0.8, 0.6)** (doğruluk eşitse yüksek km yanlılığı en küçük olan). Havuzlanmış eğim -1,5 % / 10 bin km (log, 90 % GA -1,6 %…-1,3 %); aile eğimleri hücre içi km farkından tahmin edilip havuza büzüldü ve K birimine çevrildi.

Corolla Hybrid 2020, bireysel satıcı, ilan/K (K = 1.499.955 TL):

| km | eski önsel | yeni önsel | eski TL | yeni TL |
|---|---|---|---|---|
| 60.000 | 0,863 | 1,006 | 1.293.861 | 1.508.355 |
| 100.000 | 0,817 | 0,938 | 1.225.463 | 1.406.958 |
| 148.000 | 0,784 | 0,857 | 1.176.217 | 1.285.281 |
| 200.000 | 0,760 | 0,786 | 1.139.966 | 1.178.815 |
| 250.000 | 0,746 | 0,735 | 1.118.591 | 1.102.767 |

### 3. Satıcı farkı (`seller_offsets`)

- Veri: Otokoç platformundaki 36 bireysel ilan, aynı aile/yıl/km/hasar/kaynaktaki kurumsal ilanlara göre +3,3 % (90 % GA +0,1 %…+7,4 %); Renew konsinye (5 ilan) +5,6 %.
- Araştırma: “bireysel ilanlar %5–10 düşük” varsayımı **doğrulanmamış** (`docs/research/models_shortlist.json`, `priority_models.json`: sahibinden/arabam 403); Apify %5–15 (kaynaksız); NTV 20.11.2026: bireyselde pazarlık %15'e kadar, bayide daha az (`valuation_market.json` bulgu 14, öneri 5).
- Birleşik tahmin +1,5 % (± 2,0 %). Öneri: **bireysel 0.0, bilinmiyor 0.0, galeri 0.0, kurumsal 0.0** (0 ile −0,03 arasına sınırlandı: tek platform, az ilan). Yorum: bireysel ilan fiyatı kurumsalla aynı düzeyde ama içinde pazarlık payı var; bu fark `settings.valuation.negotiation` (bireysel %5–8) ile modelleniyor, ilan düzeyinde ikinci kez düşülmemeli.
- Kurumsal indirim: Renew gizli alt fiyatı (`satisfiyatimin`, 534 ilan) ilan fiyatının medyan 0,2 % altında (ortalama 0,8 %, %75'lik 1,3 %, %90'lık 1,8 %; 37 % ilanda fark yok). Ayardaki kurumsal %0–2 pazarlık bununla uyumlu; değişiklik önerilmiyor. Kurumsal ilan ≈ işlem fiyatı + ~%1.

### 4. Hasar önselleri (`damage_priors`)

Aynı regresyonda parça başına etki (kurumsal ilanlar, 90 % GA):

| kalem | gözlem | tahmin | 90 % GA | eski önsel (orta) | yeni önsel (orta) |
|---|---|---|---|---|---|
| boyalı parça (kaput/kapı/ön çamurluk/bagaj) | 520 | -1,6 % | -2,0 %…-1,1 % | -2,2 % | -1,5 % |
| değişen parça | 195 | -3,7 % | -4,3 %…-3,1 % | -7,5 % | -3,5 % |
| arka çamurluk boyalı | 178 | -1,2 % | -1,7 %…-0,5 % | -5,0 % | -1,0 % |
| lokal boyalı | 73 | -0,6 % | -1,9 %…+0,7 % | -1,1 % | -0,8 % |
| tavan | 3 | veri yok | – | -20,0 % | -20,0 % (değişmedi) |

Tramer: uygulamanın “parça bilgisi yokken tramerin yarısı (en çok %5)” düşümü veride doğrulandı (katsayı -0,98, beklenen −1). Hasar bilgisi **hiç olmayan** kurumsal ilanlar -3,9 % daha ucuz (90 % GA -5,7 %…-2,1 %); uygulama bunları temiz sayar (bkz. Riskler).

### 5. Yeni aileler ve kural değişiklikleri

- Yeni önsel anahtarları (models.yaml aile anahtarları, testteki eşleme kuralına uyar): `taliant_10tce_xtronic`, `sandero3_10tce_cvt`, `i20_bc3_14_mpi`, `focus_4_at` (+ `extensions.match` kuralları). Daha önce `default` önselini kullanıyorlardı; veriye uydurulan yeni `default` ile kalsalardı Focus 2018 ve 2019'a %9–16 fazla değer biçilirdi (Focus'un ilan/K'si yaşla neredeyse artmıyor).
- Kural yılları: Corolla Hybrid sedan 2019–2022 ve HB/TS 2019–2023 → **2019–2026** (makyajlı sedan yılları verili; eskiden `default`a düşüyordu), Captur 2 2020–2024 → 2020–2026, Egea 1.5 Hybrid 2022–2024 → 2022–2026. Diğer kurallar aynı.
- Karışım anahtarları (`corolla_e210_sedan`, `megane4_sedan`, `clio5_hb`, `egea`) varyantların ağırlıklı ortalaması olarak güncellendi (yalnız varyant bilinmezse, models.yaml alias yedeğiyle kullanılır).

## Kanıt tablosu (öncelikli aileler)

Hata = adil değer (p50) / ilan − 1; MAPE = ortalama mutlak hata. “Örneklem dışı” = önsel, ilanın partisi dışarıda bırakılarak kuruldu (5 kat). Sınıflar bant içi ilanlar için pahalı/uygun/ucuz.

| Aile | İlan (parti) | Veri yılları | İlan/K medyan | MAPE mevcut → öneri | Örneklem dışı öneri | Medyan hata mevcut → öneri | Bant içi sınıf önce → sonra |
|---|---|---|---|---|---|---|---|
| Corolla 1.8 Hybrid sedan | 51 (41) | 2019–2026 | 0,89 | 6,1 % → 4,0 % | 4,6 % | -1,6 % → +1,8 % | 0/1/0 → 0/1/0 |
| Corolla 1.6 Multidrive S (E210) | 5 (5) | 2019–2020 | 1,28 | 11,7 % → 4,8 % | 8,4 % | -14,6 % → -2,5 % | – |
| Corolla 1.5 Multidrive S | 46 (38) | 2021–2026 | 0,96 | 7,9 % → 3,4 % | 3,9 % | -0,1 % → +1,4 % | 2/1/0 → 0/3/0 |
| C-HR 1.8 Hybrid | 8 (8) | 2016–2023 | 0,93 | 11,1 % → 2,9 % | 5,1 % | +10,6 % → -0,1 % | – |
| Corolla E170 1.6 MDS | 4 (4) | 2013–2015 | 1,36 | 22,5 % → 7,4 % | 10,7 % | -23,0 % → -6,2 % | 4/0/0 → 4/0/0 |
| Yaris (XP130) | 6 (6) | 2013–2018 | 1,44 | 22,2 % → 4,3 % | 8,2 % | -23,6 % → -3,8 % | 5/0/0 → 3/2/0 |
| Megane 4 1.3 TCe EDC | 125 (77) | 2021–2026 | 0,91 | 11,1 % → 3,7 % | 3,7 % | +7,2 % → +1,8 % | 8/5/1 → 2/12/0 |
| Megane 4 1.5 Blue dCi EDC | 29 (21) | 2020–2025 | 0,89 | 13,9 % → 4,5 % | 5,7 % | +7,6 % → +1,6 % | 2/0/0 → 0/2/0 |
| Clio 5 1.0 TCe X-Tronic | 203 (101) | 2020–2026 | 0,91 | 8,5 % → 3,3 % | 3,4 % | +3,4 % → +1,9 % | 38/56/0 → 8/86/0 |
| Clio 5 1.3 TCe EDC | 4 (3) | 2020–2020 | 0,98 | 16,1 % → 3,4 % | 9,5 % | -16,5 % → -1,8 % | 3/0/0 → 2/1/0 |
| Captur 2 1.3 TCe EDC | 11 (11) | 2023–2026 | 0,99 | 4,8 % → 2,1 % | 2,5 % | +4,6 % → +0,7 % | – |
| Egea 1.6 Multijet 130 DCT | 77 (54) | 2022–2025 | 0,88 | 5,5 % → 2,1 % | 2,2 % | -2,7 % → +1,5 % | 40/32/0 → 4/68/0 |
| Egea 1.6 Multijet 120 DCT | 5 (5) | 2017–2020 | 0,93 | 13,0 % → 7,4 % | 7,3 % | -8,8 % → -2,3 % | 2/0/0 → 2/0/0 |
| Egea Cross | 44 (36) | 2022–2025 | 0,92 | 7,6 % → 4,4 % | 4,8 % | +5,4 % → +1,6 % | 7/16/2 → 5/19/1 |
| Bayon | 24 (22) | 2022–2026 | 0,96 | 10,4 % → 4,1 % | 5,2 % | +1,6 % → +2,0 % | 6/0/0 → 2/4/0 |
| i20 1.4 MPI AT (yeni) | 24 (23) | 2020–2025 | 0,98 | 9,4 % → 2,8 % | 3,9 % | -8,8 % → +1,7 % | 10/1/0 → 1/10/0 |
| Taliant 1.0 X-Tronic (yeni) | 25 (20) | 2021–2024 | 0,96 | 7,5 % → 4,6 % | 6,0 % | -6,3 % → +1,2 % | 13/9/0 → 5/17/0 |
| Sandero 3 1.0 CVT (yeni) | 34 (25) | 2021–2025 | 0,97 | 5,4 % → 4,1 % | 5,2 % | +1,8 % → -0,4 % | 7/10/0 → 4/13/0 |
| Focus 4 otomatik (yeni) | 69 (30) | 2018–2025 | 0,88 | 4,7 % → 4,7 % | 5,2 % | +1,7 % → +4,3 % | 3/2/0 → 1/4/0 |
| Diğer / listede yok (default) | 494 (390) | 2012–2026 | 0,94 | 8,9 % → 8,3 % | 8,7 % | -0,1 % → +3,7 % | 56/17/0 → 41/31/1 |

Oran değişimi (100 bin km, kurumsal/galeri düzeyi; `*` = o yılda anlık görüntüde ilan var):

| Aile | yıl: eski → yeni | km eğimi (K / 10 bin km) eski → yeni |
|---|---|---|
| Corolla 1.8 Hybrid sedan | 2019*: 0,86 → 0,98 · 2020*: 0,86 → 0,94 · 2021*: 0,86 → 0,95 · 2022*: 0,86 → 0,92 | -0,0120 → -0,0169 |
| Corolla 1.6 Multidrive S (E210) | 2019*: 1,10 → 1,26 · 2020*: 1,10 → 1,19 | -0,0120 → -0,0184 |
| Corolla 1.5 Multidrive S | 2021*: 0,91 → 1,09 · 2022*: 0,91 → 1,00 | -0,0150 → -0,0154 |
| C-HR 1.8 Hybrid | 2017: 1,02 → 1,02 · 2018: 1,02 → 1,03 · 2019*: 1,02 → 0,99 | -0,0150 → -0,0144 |
| Corolla E170 1.6 MDS | 2015*: 1,30 → 1,39 · 2016: 1,25 → 1,24 · 2017: 1,25 → 1,16 · 2018: 1,25 → 1,08 | -0,0150 → -0,0202 |
| Yaris (XP130) | 2016*: 1,15 → 1,30 · 2017: 1,15 → 1,24 · 2018*: 1,15 → 1,29 · 2019: 1,15 → 1,20 | -0,0150 → -0,0190 |
| Megane 4 1.3 TCe EDC | 2019: 0,95 → 1,06 · 2020: 0,95 → 1,05 · 2021*: 0,95 → 1,07 · 2022*: 0,95 → 1,01 | -0,0170 → -0,0165 |
| Megane 4 1.5 Blue dCi EDC | 2019: 0,95 → 1,11 · 2020*: 0,95 → 1,12 · 2021: 0,95 → 0,96 | -0,0170 → -0,0163 |
| Clio 5 1.0 TCe X-Tronic | 2020*: 0,95 → 1,02 · 2021*: 0,95 → 1,03 · 2022*: 0,95 → 1,00 · 2023*: 0,95 → 0,97 · 2024*: 0,95 → 0,92 | -0,0160 → -0,0109 |
| Clio 5 1.3 TCe EDC | 2020*: 0,90 → 1,04 | -0,0160 → -0,0148 |
| Captur 2 1.3 TCe EDC | 2020: 0,93 → 1,00 · 2021: 0,93 → 0,97 | -0,0160 → -0,0213 |
| Egea 1.6 Multijet 130 DCT | 2022*: 0,89 → 0,97 · 2023*: 0,89 → 0,92 · 2024*: 0,89 → 0,88 | -0,0150 → -0,0123 |
| Egea 1.6 Multijet 120 DCT | 2017*: 0,93 → 1,02 · 2018: 0,93 → 1,04 · 2019*: 0,93 → 1,01 · 2020*: 0,93 → 1,00 | -0,0150 → -0,0149 |
| Egea Cross | 2022*: 1,00 → 1,01 · 2023*: 1,00 → 0,97 | -0,0150 → -0,0112 |
| Bayon | 2022*: 0,92 → 1,00 · 2023*: 0,92 → 1,01 | -0,0160 → -0,0084 |
| i20 1.4 MPI AT (yeni) | 2021*: 0,90 → 1,14 · 2022*: 0,88 → 1,08 · 2023*: 0,89 → 0,97 | -0,0200 → -0,0083 |
| Taliant 1.0 X-Tronic (yeni) | 2022*: 0,88 → 0,97 · 2023*: 0,89 → 0,94 · 2024*: 0,87 → 0,86 | -0,0200 → -0,0230 |
| Sandero 3 1.0 CVT (yeni) | 2022*: 0,88 → 0,92 · 2023*: 0,89 → 0,91 · 2024*: 0,87 → 0,86 | -0,0200 → -0,0193 |

Not: eski km eğrisi 100–150 bin km'de 0,6, 150–200'de 0,4, 200+'da 0,25 katsayılıydı; yenisi (1.0, 1.0, 1.0, 0.8, 0.6). Aynı eğim değeri yüksek km'de artık daha çok düşürür.

## Geri test ayrıntısı

Uygulamanın `estimate_fair_value` fonksiyonu her ilan için ilanın kendi TSB K'si ve hasar bilgileriyle (detay değerlendirme) çağrıldı; önsel dosyaları bellekte kuruldu (`config/` değişmedi). “emsal” senaryosu: aynı models.yaml ailesi ve model yılı ±1'deki diğer kurumsal ilanlar emsal (kurumsal kaynaklar taranınca uygulamanın yapacağı).

| Senaryo | Önsel | n | MAPE | Medyan hata | ±%10 içinde |
|---|---|---|---|---|---|
| emsalsiz (bugünkü durum) | mevcut | 1295 | 8,6 % | +0,8 % | 66 % |
| emsalsiz (bugünkü durum) | öneri + eski hasar önseli | 1295 | 6,1 % | +0,8 % | 81 % |
| emsalsiz (bugünkü durum) | öneri | 1295 | 5,4 % | +1,9 % | 84 % |
| kurumsal emsalli | mevcut | 1295 | 8,1 % | -0,5 % | 69 % |
| kurumsal emsalli | öneri + eski hasar önseli | 1295 | 6,3 % | -0,1 % | 80 % |
| kurumsal emsalli | öneri | 1295 | 5,4 % | +1,0 % | 84 % |

Bireysel/konsinye ilanlar (36): MAPE 12,6 % → 9,0 %, medyan hata -8,7 % → -1,5 % (eski önsel bireysel ilanı ~%9 düşük biçiyordu).
Öneride kalan +%1–2'lik medyan hata kurumsal kaynak karışımından gelir (önsel üç kaynağın ortalamasına ayarlı; Otokoç ortalamanın ~%2 altında) ve hasar bilgisi olmayan ilanlardan (hata +4,5 %, hasar bilgisi olanlarda +1,5 %).

Bant içi sınıf geçişleri (satır = mevcut, sütun = öneri):

*emsalsiz* (n=363, değişen 132):

| mevcut \ öneri | ucuz | uygun | pahalı |
|---|---|---|---|
| ucuz | 1 | 2 | 0 |
| uygun | 1 | 146 | 3 |
| pahalı | 0 | 126 | 84 |

*kurumsal emsalli* (n=363, değişen 129):

| mevcut \ öneri | ucuz | uygun | pahalı |
|---|---|---|---|
| ucuz | 0 | 1 | 0 |
| uygun | 0 | 104 | 8 |
| pahalı | 0 | 120 | 130 |

Yalnız oranlar (eski hasar önseliyle) değişseydi: 75 geçiş (210/150/3 → 192/171/0); hasar önseli tek başına 107 geçiş yapar (hepsi pahalı → uygun yönünde ya da uygun → ucuz). “Ucuz” sayısının az olması beklenen: önsel bu ilanlardan kuruldu, kurumsal ilanlar zaten piyasa fiyatında.

### Demo Corolla yeniden kontrol

| Önsel | Aşama 1 (yalnız tramer 14.500 TL) | Aşama 2 (2 boyalı kapı) | Temiz, 148 bin km |
|---|---|---|---|
| mevcut | 1.171.000 TL · r +2,4 % · pahalı | 1.123.000 TL · r +6,8 % · pahalı | 1.176.000 TL |
| öneri + eski hasar önseli | 1.279.000 TL · r -6,2 % · uygun | 1.227.000 TL · r -2,3 % · uygun | 1.285.000 TL |
| öneri | 1.279.000 TL · r -6,2 % · uygun | 1.247.000 TL · r -3,9 % · uygun | 1.285.000 TL |

Mevcut satır `docs/demo.md` çıktısını birebir üretir (1.171.000 / 1.123.000 TL). Claude'un web araması 148 bin km civarı 2020 Dream ilanlarını 1,25–1,36 M buldu; yeni temiz değer bu bandın alt yarısında (bireysel ilanda pazarlık payı ayrıca var).

## Riskler ve sınırlar

- **Kurumsal ilan = bayi fiyatı.** Önsel Renew/Toyota Plaza/Otokoç ilanlarından; sahibinden/arabam'a hiç istek atılmadı. Bireysel ilan farkı yalnız Otokoç'taki 36 bireysel ilandan ölçüldü (GA geniş). Bireysel işlem fiyatı genelde daha düşüktür: bu fark pazarlık modelinde (bireysel %5–8, taban %2–4).
- **Hasar bilgisi olmayan ilanlar** (Toyota/Otokoç diyagramsız) kurumsal piyasada ~%4 ucuz; uygulama hasar bilinmeyince düşüm yapmaz, bu ilanlar olduğundan ucuz görünebilir (kaput/tavan bilinmediği için zaten 📞 ARA).
- **Hasar etkileri bayi ilanlarından**: bireysel piyasada boya/değişen daha sert indirim görebilir. Eski, daha sert değerlere dönmek için yalnız `damage_priors` bloğu eski dosyadan geri alınabilir (etkisi yukarıda “öneri + eski hasar önseli” satırı).
- **Verisiz yıllar ve az verili aileler** fiyat uzayı eğrisinden gelir: Megane TCe 2019–20, Blue dCi 2019/2021, E170 2014/2016–18, Auris, Yaris, Egea E-torQ (hiç ilan yok), Egea 120 DCT, Clio 1.3 TCe, C-HR, Vitara. Emsal biriktikçe (45 gün, ±1 yıl) veri önselin önüne geçer.
- **Zaman kayması:** TSB her ay revize ediliyor (Aralık 2025 → Ekim 2026 +%3,8; Ocak'ta eski yıllar düşürülmüyor) ve Ocak'ta ilan fiyatları tipik olarak %3–4 artıyor (`valuation_market.json`). Ocak ortasında yeni anlık görüntüyle betikler yeniden çalıştırılmalı.
- **Yaş 0 (2026 model):** yeni araç K'si yumuşatma ile kırpılıyor; 2026 değerleri bütçe dışı ve kaba.
- **Kaynak karışımı:** önsel üç kurumsal kaynağın eşit ağırlıklı ortalamasına ayarlı (Toyota Plaza ~%2 üstünde, Otokoç ~%2 altında).

## Entegratör: dosya değişimi

Uygulama kapalıyken, depo kökünden:

```powershell
Copy-Item config\kasko_ratio_prior.yaml samples\market\calibration\kasko_ratio_prior.before.yaml -ErrorAction SilentlyContinue   # yedek zaten var; yoksa alır
Copy-Item samples\market\calibration\kasko_ratio_prior.proposed.yaml config\kasko_ratio_prior.yaml -Force
.\.venv\Scripts\python.exe -m pytest -q tests\test_valuation_fair_value.py tests\test_models_yaml.py tests\test_config_schemas.py
```

Geri almak: `Copy-Item samples\market\calibration\kasko_ratio_prior.before.yaml config\kasko_ratio_prior.yaml -Force`.
Kod değişikliği gerekmez; şema, anahtarlar ve `extensions` yapısı aynı. Panel açıksa yeniden başlatın (yapılandırma açılışta okunuyor).

Değişimden sonra beklentisi güncellenmesi gereken testler. Tüm test paketi deponun geçici bir kopyasında (yalnız `config/kasko_ratio_prior.yaml` farklı) önce ve sonra koşturuldu; yeni kırılan yalnız bu 7 test (hepsi eski dosyanın sayılarını sabit yazıyor, kod hatası değil). Diğer 3 kırık test (`test_app_pipeline.py::test_deep_ara_downgrades_a_rule_verdict_and_stays_in_force`, `test_sources_intercity.py` ×2) dosya değişiminden bağımsız, öncesinde de kırıktı:

- `tests/test_valuation_fair_value.py::test_prior_ratio_km_and_seller`: `0.86` → `0.938` (Corolla Hybrid 2020, 100 bin km); 150 bin km `0.86 - 0.012 * 3.0` → `0.938 - 0.0169 * 5.0` = `0.8535`; bireysel `0.86 * 0.95` → `0.938` (bireysel farkı 0); Clio 2026 `0.78` → `0.726`. Öneri: değerleri `prior.families[key].by_model_year[...]` ve `km_slope_per_10k` üzerinden yazmak.
- `tests/test_valuation_fair_value.py::test_repo_prior_file_is_consistent`: spec 6.5 tohum bantları veriyle çelişiyor — Egea 130 DCT 2022, 120 bin km `0.9414` (bant 0,85–0,88); Corolla Hybrid 2020, 150 bin km `0.8535` (bant ≤ 0,85, sınırda); Clio 2022 `0.9990` (bant ≤ 1,00, sınırda). Öneri: veriye göre 0,80–0,90 / 0,95–1,05 / 0,90–0,98 (spec 6.5 metni de güncellenmeli).
- `tests/test_valuation_fair_value.py::test_km_slope_is_learned_from_many_comps`: `> prior_only_low * 1.02` eski eğime göre ayarlı; öneriyle artış yaklaşık +%1,5 → `* 1.01` yapılmalı (isteğe bağlı: sentetik piyasayı da dosyanın `km_segment_factors` değeriyle üretmek).
- `tests/test_valuation_fair_value.py::test_without_k`: bir yaş büyük emsal artık yalnız %5 değil, önselin 2019/2020 oran farkıyla da taşınıyor → `1_050_000` yerine `1_007_000`; beklentiyi önselden hesaplamak ya da `by_model_year` olmayan bir anahtar kullanmak.
- `tests/test_valuation_fair_value.py::test_unknown_km_and_private_seller_notes`: bireysel farkı 0 olduğu için “Satıcı tipi (Sahibinden)” notu yazılmıyor → bu not beklentisi kaldırılmalı (p50 beklentisi aynen geçerli).
- `tests/test_valuation_fair_value.py::test_damage_adjustment_values`: iki boyalı kapı `-0.045` → `-0.0300`; boyalı arka çamurluk `-0.05` → `-0.0100`; değişen kapı `-0.075` → `-0.0350`; lokal boyalı bagaj `-0.01125` → `-0.0075`; çok parçalı değişen yine `-0.30` (üst sınır); yalnız tramer `-0.025` (aynı).
- `tests/test_valuation_fair_value.py::test_detail_value_is_damage_adjusted_and_row_level_is_not`: `(1 - 0.045)` → `(1 - 0.030)`.

## Yeniden üretme

```powershell
.\.venv\Scripts\python.exe -I -X utf8 samples\market\calibration\fit_priors.py     # ~2 dk: CV + bootstrap
.\.venv\Scripts\python.exe -I -X utf8 samples\market\calibration\backtest.py      # ~1 dk
.\.venv\Scripts\python.exe -I -X utf8 samples\market\calibration\make_report.py
```

Ağ yok, `data/` kullanılmaz; yalnız `samples/market/2026-11-29/`, `samples/market/tsb/tsb_202611.jsonl`, `config/` (okuma) ve uygulamanın kendi fonksiyonları (`match_model`, `match_listing_to_tsb`, `smooth_k`, `resolve_prior`, `estimate_fair_value`). Karşılaştırma tabanı `kasko_ratio_prior.before.yaml` (bugünkü config'in kopyası).

Dosyalar: `kasko_ratio_prior.proposed.yaml` (öneri) · `kasko_ratio_prior.before.yaml` (bugünkü dosya) · `fit_details.json` (tüm ara sayılar, GA'lar, hücreler) · `backtest_summary.json` / `backtest_rows.csv` (ilan bazında p50, r, sınıf) · `calib_common.py`, `fit_priors.py`, `backtest.py`, `make_report.py`.
