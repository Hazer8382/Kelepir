# Model bilgi bankası: dizin

29.11.2026 · Aralık 2026-Ocak 2027 alımı · Tutarlar Kasım 2026 TL, kaba (±%30) · sahibinden/arabam kullanılmadı.

## Dosyalar

| Grup | Kısa not | Ayrıntı | Varyant |
|---|---|---|---|
| Toyota 1.8 Hibrit (Corolla, C-HR, Auris, Prius) | [toyota-hibrit.md](toyota-hibrit.md) | [toyota-hibrit.json](toyota-hibrit.json) | 7 |
| Toyota hibrit dışı + Yaris Hybrid + robotize tuzakları | [toyota-diger.md](toyota-diger.md) | [toyota-diger.json](toyota-diger.json) | 12 |
| Renault / Dacia | [renault.md](renault.md) | [renault.json](renault.json) | 15 |
| Fiat Egea | [fiat-egea.md](fiat-egea.md) | [fiat-egea.json](fiat-egea.json) | 6 |
| Honda Civic / Hyundai / Kia | [honda-hyundai-kia.md](honda-hyundai-kia.md) | [honda-hyundai-kia.json](honda-hyundai-kia.json) | 16 |
| VW grubu DSG / Suzuki Vitara / Nissan Qashqai | [vw-suzuki-nissan.md](vw-suzuki-nissan.md) | [vw-suzuki-nissan.json](vw-suzuki-nissan.json) | 24 |
| Türkiye'de alım: masraf, sorgu, güvenli ödeme (model bağımsız) | [turkiye-satin-alma.md](turkiye-satin-alma.md) | [turkiye-satin-alma.json](turkiye-satin-alma.json) | model bağımsız |
| Hepsi birleşik (makine için) | bu dosya | [models_kb.json](models_kb.json) | 80 |
| config/models.yaml önerileri | | [models_yaml_proposals.md](models_yaml_proposals.md) | |

**Okuma:** *Plan* = onaylı plandaki grup. *Öneri* = grup notunun ve bu incelemenin önerisi. **karar** = plan değişikliği, senin onayın gerekir. *Dikkat (vars.)* = planda adı geçmeyen otomatik.

## Varyantlar ve kararlar

### Toyota 1.8 Hibrit (Corolla, C-HR, Auris, Prius)

| Varyant | Plan | Öneri | Not |
|---|---|---|---|
| Corolla E210 1.8 Hybrid sedan (2019-22) | P1 | P1 | En kolay satılan; bütçeye 2019-21 ve ~150 bin km üstüyle girer. Kurumsal ilan kaskonun %9-26 altı. |
| Corolla E210 1.8 Hybrid HB (2020-22) | P1 | P1 (pratikte bütçe dışı) | Kasko 1,38 M'den başlar. TSB'de 2019 HB hibrit yok. |
| Corolla E210 1.8 Hybrid Touring Sports (yalnız 2019) | P1 | P1 (çok nadir) | Tek TSB satırı (144-1395, 1,565 M). 2020+ TS hibrit = veri hatası. |
| C-HR 1.8 Hybrid (2016-20) | P1 | P1 (fiyat uyarısı) | Mekanik iyi ama ilanlar kaskoya eşit; 1,30 M altı ilan = hasar/km/taksi şüphesi. |
| Auris E180 1.8 Hybrid (2017-18) | P1 | P1 (2017-18); 2013-16 Dikkat | TSB'de yalnız MY2017-18; 2013-16 'Auris Hybrid' yurt dışı ithal ya da yıl hatası (Toyota TR güvenceleri yok). |
| Prius 3 1.8 Hybrid (2011-15) | P1 | **karar:** Dikkat | 11-15 yaş, 10 yıllık batarya güvencesi bitti; EGR, invertör pompası ve fren pompası riskleri; satışı zor. |
| Prius 4 1.8 Hybrid (2016-18) | P1 | P1 (satışı zor) | Corolla/C-HR ile aynı sistem; egzoz ısı eşanjörü kaçağı (Toyota bülteni). |

### Toyota hibrit dışı + Yaris Hybrid + robotize tuzakları

| Varyant | Plan | Öneri | Not |
|---|---|---|---|
| Corolla E210 1.6 Multidrive S (2019-20) | P1 | P1 | Mekanik olarak en iyisi ama ilanlar 1,40-1,75 M; bütçeye ~170 bin km üstüyle girer. |
| Corolla E170 1.6 Multidrive S (2013-18) | P2 | P2 (2016-18 seç) | Bütçeye en çok giren Corolla; 2016 ve öncesi Garanti ON dışında kalır. |
| Corolla E210 1.5 Multidrive S (2021-22) | P2 | P2 (uyarıyla) | Bütçeye 170 bin km üstüyle (Garanti ON dışı) girer; M15A yatak şikâyeti tek kaynaklı. |
| Auris E180 1.6 Multidrive S (2013-18) | P2 | P2 | Corolla E170 ile aynı mekanik; az ilan, satışı biraz yavaş. |
| Yaris XP130 1.33 Multidrive S (2012-17) | P2 | P2 | Küçük ama sağlam; 99 PS. 'Sol/Terra' 1.33 M/M eski XP90'dır (Asla). |
| Yaris XP130 1.5 Multidrive S (2017-20) | P2 | P2 | XP130'un en iyi benzinli otomatiği; az ilan. |
| Yaris XP130 1.5 Hybrid (2012-20) | P2 | P2 (2017+ seç) | e-CVT sağlam; batarya güvencesi 10. yaşa kadar uzar -> 2017+ ve kontrol raporlu araç. |
| Yaris XP210 1.5 / 1.5 Hybrid (2020-22) | P2 | P2 (bütçe dışı) | TSB 1,32-1,94 M; pratikte bant dışı. |
| Corolla E170 1.4 D-4D M/M (2013-18) | Asla | Asla | Robotize; TSB 0,93-1,29 M ile bant içinde görünür, 'Otomatik' yazar. |
| Auris 1.4 D-4D M/M (2010-15) | Asla | Asla | Robotize; TSB 2014-15 0,86-1,05 M ile bant içinde görünür. |
| Yaris 1.33 Sol/Terra M/M ve 1.4 D-4D M/M | Asla | Asla | Robotize; bant altı. |
| Corolla/Auris E150 1.6 MMT (2007-14) | Asla | Asla | Robotize ('OV' = MMT varsayımı, orta-yüksek güven); bant altı. |

### Renault / Dacia

| Varyant | Plan | Öneri | Not |
|---|---|---|---|
| Megane 4 1.3 TCe 140 EDC7 (2019+) | P1 | P1 | Grubun en dengeli otomatiği; termostat gövdesi kaçağı ve EDC7 yazılımına bak. |
| Megane 4 1.5 Blue dCi 115 EDC7 (2019+) | P1 | P1 | Islak 7 ileri (broşür teyitli); triger, DPF, AdBlue = yakın masraf. |
| Megane 4 1.5 dCi 110 EDC6 kuru (2016-19) | P1 | **karar:** P2 | Kuru DC4 (Clio 4/Fluence ile aynı aile); kavrama 90-190 bin TL; bantta çoğu 150-270 bin km. |
| Megane 4 1.2 TCe 130 EDC (2016-19) | Dikkat | **karar:** Dikkat (2016 üretim Asla gibi) | H5Ft yağ yakma riski motor üretimine bağlı (10/2012-07/2016); 7 ileri ıslak (orta güven). |
| Megane 4 1.6 X-Tronic | Yok | Yok (veri hatası) | Türkiye'de satılmadı; 'Megane CVT' ilanı Megane 3 ya da Fluence'tır. |
| Clio 5 1.3 TCe 130 EDC7 (2019-20) | P1 | P1 (2019 dahil) | TSB'de MY2019 Icon satırı var (122-1218, 1,169 M): reddetme, model yılını teyit et. |
| Clio 5 1.0 TCe X-Tronic (2020+) | P1 | **karar:** P1 (tutarlılık kararı) | Jatco JF015E CVT (yağ 40-60 bin km, ömür ~160 bin km); Taliant/Sandero ile aynı aktarma. |
| Captur 2 1.3 TCe EDC7 (2020-22) | P2 | P2 | Bant kenarı; bantta yalnız 2020-21 Joy/Touch yüksek km. |
| Taliant 1.0 TCe 90 X-Tronic (2021-24) | Dikkat | Dikkat | Mekanik Clio X-Tronic ile aynı; Dikkat gerekçesi gövde/boya kalitesi ve değer kaybı. |
| Sandero 3 / Stepway 1.0 TCe 90 CVT (2020-25) | Dikkat | Dikkat | Taliant ile aynı gerekçe; Eco-G (LPG) ve Easy-R ilanlarını ayır. |
| Captur 1 / Kadjar / Duster kuru EDC (2013-22) | Dikkat | **karar:** Dikkat (dCi); 1.2 TCe EDC Asla | dCi'li olanlar Dikkat; 1.2 TCe EDC (H5Ft + kuru) Asla gibi. |
| Clio 4 kuru EDC (2013-19) | Asla | Asla | Kuru DC4; 1.2 TCe'de ayrıca H5Ft yağ yakma. |
| Fluence 1.5 dCi 110 EDC (2012-16) | Asla | Asla | Kuru DC4; 1.6 CVT bant altı (listede olmayan otomatik). |
| Megane 3 EDC / 1.6 CVT (-2016) | Dikkat (vars.) | **karar:** Asla | EDC'liler models.yaml'da zaten X; 2016 'Touch Plus 1.5 dCi EDC' (E5 yazmaz) açığı var. 1.6 CVT için Asla önerisi kullanıcıya. |
| Renault/Dacia Easy-R ve Quickshift | Asla | Asla | Tek kavramalı robotize; Renew'de bile 'Otomatik' diye listelenebiliyor. |

### Fiat Egea

| Varyant | Plan | Öneri | Not |
|---|---|---|---|
| Egea 1.6 E-torQ 110 AT6 (2015-19) | P1 | P1 | En basit otomatik Egea (Aisin AT6); LPG'ye çevrilmişi çok (elenir); 2016-17 çoğu 950 bin altı. |
| Egea 1.6 Multijet 120 DCT (2016-20) | P2 | P2 | Kuru C635 + dizel; kavrama 55-105 bin, hidrolik ünite 25-120 bin, triger faturası şart. |
| Egea 1.6 Multijet 130 DCT (2022+) | P1 | **karar:** P1 (DCT taraması şart) | 120 ile aynı kuru C635 + AdBlue; 48 bin km'de kavrama değişimi şikâyetleri var. |
| Egea 1.5 T4 Hibrit 7DCT (2022-24) | Dikkat | Dikkat | Islak Magna 7HDT300; 48V batarya geri çağırması (üretim 18.11.2022-12.05.2023); aktüatör bülteni. |
| Egea 1.3 Multijet 'otomatik' | Yok | Yok (veri hatası, manuel say) | Hiç üretilmedi; 1.4 Fire, 1.4 T-Jet, 1.0 FireFly de yalnız manuel. |
| Fiat Dualogic (Linea, Punto, 500, Fiorino...) | Asla | Asla | Tek kavramalı robotize; Egea'da yok ('Egea Dualogic' ilanı hatalı). |

### Honda Civic / Hyundai / Kia

| Varyant | Plan | Öneri | Not |
|---|---|---|---|
| Civic FB7 1.6 i-VTEC 5AT (2012-16) | P2 | P2 | Sağlam tork konvertör; kaput taş izi rötuşu sık (kural: kaput boyalı = ALINMAZ). |
| Civic FC5 1.6 i-VTEC CVT (2016-21) | P2 | P2 | LPG'siz otomatik yalnız Elegance/Executive; 2019+ bant dışı. |
| Civic 'Eco' (FB7/FC5, fabrika LPG) | Asla | Asla | Fabrika LPG'li -> F4'te elenir. |
| Elantra AD 1.6 MPI 6AT (2016-20) | P2 | P2 | 2016-18 benzinli otomatik yalnız 'Style'; sonradan LPG'li çok. |
| Cerato YD 1.6 MPI 6AT (2016-17) | P2 | P2 | TSB'de benzinli otomatik yalnız 2016-17; 2013-15 = veri hatası. |
| i20 GB 1.4 MPI 4AT (2014-20) | P2 | P2 | Basit 4 ileri; arka kaliper sıkışması, filo/kiralık çok. |
| i20 BC3 1.4 MPI 6AT (2020-24) | P2 | P2 (en iyi aday) | Grubun en iyi fiyat/risk adayı (Jump 0,97-1,17 M); yakıt pompası geri çağırması 04/2021-12/2022 üretim. |
| Bayon 1.4 MPI 6AT (2021-24) | P2 | P2 | İlanlar 1,2-1,4 M (pazarlık %4-15); 2021 Jump AT yok; yakıt pompası kampanyası. |
| Stonic 1.4 MPI AT (2018-24) | P2 | P2 | Sağlam tork konvertör; 1.0 T-GDI DCT ayrı varyanttır (Dikkat). |
| Sportage SL 1.6 GDI 6AT (2013-15) | P2 | **karar:** Dikkat (yağ testi temizse P2) | 11-13 yaş GDI: yağ tüketimi, karbon, yüksek basınç pompası; bantta 126-231 bin km. |
| Sportage QL 1.6 GDI 6AT (2016-18) | P2 | P2 (bant kenarı) | HECU (ABS) ve ek ısıtıcı geri çağırmaları; GDI yağ tüketimi. |
| Sportage QL 1.6 T-GDI 7DCT (2015-18) | P2 | **karar:** Dikkat | Kuru 7DCT (dizelde Dikkat olan kutu); çoğu bant dışı. |
| Hyundai/Kia 1.6 CRDi 7DCT kuru (2015-21) | Dikkat | Dikkat | Kuru DCT + dizel; kavrama 45-140 bin, DPF/EGR/VGT turbo. |
| ix35 1.6 GDI 6AT (2013-15) | Dikkat | Dikkat | Yaşlı GDI, alt takım pası; ABS modülü yangın geri çağırması (ABD). |
| Tucson TL 1.6 GDI 6AT (2015-18) | Dikkat | Dikkat | Çoğu bant dışı (TSB 1,21 M+); GDI yağ tüketimi, HECU. |
| Tucson TL 1.6 T-GDI 7DCT (2015-18) | Dikkat | Dikkat | Bant dışı (1,59 M+); kuru DCT + T-GDI. |

### VW grubu DSG / Suzuki Vitara / Nissan Qashqai

| Varyant | Plan | Öneri | Not |
|---|---|---|---|
| Golf 7 1.2/1.4 TSI BMT/ACT DSG (2013-18) | P2 | P2 | Motor sağlam; risk kuru DQ200 (debriyaj 25-45 bin özel servis). |
| Golf 7.5 1.0/1.5 TSI DSG (2017-20) | P2 | P2 | 2019-20 ancak yüksek km'yle bütçeye girer. |
| Golf 7 1.6 TDI DSG (2013-20) | P2 | P2 | DPF/EGR ve triger = yakın masraf. |
| Jetta A6 1.2/1.4 TSI BMT DSG (2014-17) | P2 | P2 | EA211 kayışlı motor; risk DQ200. |
| Jetta A6 1.2 TSI 105 / 1.4 TSI 122 BMT'siz EA111 (2011-15) | P2 | **karar:** Dikkat | Zincirli EA111; zincir faturası yoksa riskli. 2015-16 TSB adları BMT yazmasa da EA211 olabilir -> motor kodu sor. |
| Jetta 1.4 TSI 160 twincharger DSG | Asla | Asla | Kasko 1,12-1,17 M -> bant içinde görünür; F1'de adıyla elenir. |
| Jetta A6 1.6 TDI EA189 DSG (2011-15) | P2 | P2 (güncelleme kanıtıyla; yoksa Dikkat) | Emisyon (dizel skandalı) güncellemesi kaydı iste. |
| Polo 6C 1.2 TSI BMT / 1.4 TDI DSG (2014-17) | P2 | P2 | Çok likit; TSB'de 'TIPTRONIC' = DSG. |
| Polo AW 1.0 TSI 95 DSG (2017-22) | P2 | P2 | Çok likit; arka kemer tokası geri çağırması (2018). |
| Polo AW 1.6 TDI SCR DSG (2018-20) | P2 | P2 | AdBlue/DPF yakın masraf. |
| Octavia A7 1.6 TDI DSG (2013-19) | P2 | P2 | Filo çıkışı çok, km yüksek. |
| Octavia A7 1.0-1.5 TSI DSG (2014-19) | P2 | P2 | Filo çıkışı çok; Optimal/Ambition genelde filo. |
| VW grubu ıslak DSG (Octavia RS, Golf GTI, Leon Cupra) | Dikkat (vars.) | Dikkat | Şanzıman sağlam ama araç sert kullanılmış olabilir; bantta yalnız Octavia RS 2016 gibi örnekler. |
| Leon Mk3 1.0-1.5 TSI DSG (2013-20) | Dikkat | **karar:** P2 (FR: Dikkat) | Golf 7 ile aynı motor ve şanzıman; tek fark satış hızı (orta). |
| Leon Mk3 1.6 TDI DSG (2013-20) | Dikkat | **karar:** P2 | Golf 7 1.6 TDI ile aynı; DPF/EGR yakın masraf. |
| Scala 1.0 TSI DSG (2020-22) | Dikkat | **karar:** P2 | Polo AW ile aynı mekanik; bu paranın alabildiği en yeni araç. |
| Vitara LY 1.6 VVT 6AT (2015-18) | P2 | P2 | Grubun en sağlamı (zincir + tork konvertör); ilanlar kaskonun %25-40 üstü. |
| Vitara LY 1.4 Boosterjet 6AT (2016-20) | P2 | P2 | Zincirli turbo; kısa yolda yağa yakıt karışması. |
| Vitara LY 1.6 DDiS 'AT' (2016-18) | P2 | **karar:** Dikkat | TSB 'DIZEL 4x4 AT' yazar ama kutu kuru çift kavrama (TCSS). |
| Vitara 1.5 Hybrid AGS (2022+) | Asla | Asla | Tek kavramalı robotize (AGS). |
| Qashqai J11 1.2 DIG-T X-Tronic (2014-18) | Dikkat (vars.) | **karar:** Asla (<=2016); Dikkat (2017-18) | H5Ft yağ yakma ve motor arızası (motor üretimi 10/2012-06/2016; Fransa'da dava). |
| Qashqai J11 1.6 dCi X-Tronic (2014-18) | Dikkat | Dikkat | CVT 120-160 bin km sonrası riskli; CVTF sayaç değeri ve NS-3 yağ faturası iste. |
| Qashqai J11 1.3 DIG-T 7DCT ıslak (2019-21) | Dikkat (vars.) | P2 seviyesi (bütçe dışı) | Megane 4 1.3 TCe EDC7 ile aynı motor/şanzıman; kasko 1,50 M üstü. |
| Qashqai J11 1.5 dCi 7DCT (2019-21) | Dikkat (vars.) | P2 seviyesi (bütçe dışı) | Islak DCT varsayımı (Megane Blue dCi EDC7 ailesi); kasko 1,50 M üstü. |

### Türkiye'de alım (model bağımsız)

Masraf satırı (noter, trafik sigortası Konya tavanı, MTV, ekspertiz, sorgular, muayene, yol), TRAMER/PTT sorguları, ağır hasar tanımı, Güvenli Ödeme Sistemi, kapora dolandırıcılığı, EİDS ve kurumsal garantiler: [turkiye-satin-alma.md](turkiye-satin-alma.md). Örnek: 1,15 M TL, 1.6 motor MY2019, Aralık, ilk poliçe, kaskosuz ≈ 38-43 bin TL + yol.

## Senin kararın gerekenler

1. **Prius 3 (2011-15):** P1 -> Dikkat. 11-15 yaş, batarya güvencesi bitti, EGR/invertör/fren pompası riskleri. Öneri: evet.
2. **Kuru çift kavramalı P1'ler** (Megane 1.5 dCi 110 EDC, Egea 1.6 Multijet 130 DCT): aynı kutular başka modellerde Dikkat ya da Asla. Öneri: P1 kalsın ama kavrama aşınma çıktısı yoksa ALINIR verilmesin. Alternatif: Megane dCi 110 -> P2.
3. **Clio 5 X-Tronic (P1) ile Taliant/Sandero X-Tronic (Dikkat)** aynı motor ve şanzıman. Öneri: plan kalsın; Taliant/Sandero gerekçesi gövde, boya ve değer kaybı.
4. **1.2 turbo H5Ft motor:** Megane 1.2 TCe 2016 üretim ve Qashqai 1.2 DIG-T (2016 ve öncesi) -> Asla. Öneri: evet. Captur 1/Kadjar 1.2 TCe EDC models.yaml'da zaten Asla (planda Dikkat): onaylar mısın?
5. **Sportage:** 1.6 T-GDI DCT -> Dikkat (kuru 7DCT); SL 1.6 GDI (2013-15) -> Dikkat ya da yağ testi şartıyla P2.
6. **Jetta BMT'siz 1.2/1.4 TSI (2014 ve öncesi, zincirli):** P2 -> Dikkat.
7. **Seat Leon Mk3 ve Skoda Scala:** Dikkat -> P2 (Golf 7 / Polo ile aynı mekanik).
8. **Vitara 1.6 dizel 'AT':** aslında kuru çift kavrama -> Dikkat.
9. İsteğe bağlı: Megane 3 1.6 CVT (2016'ya kadar) -> Asla.

Hazır YAML parçaları: [models_yaml_proposals.md](models_yaml_proposals.md) B bölümü (P-B01...P-B13).

## İncelemede bulunanlar (özet)

| Kod | Konu | Ne yapılmalı |
|---|---|---|
| C03 | Clio 5 1.3 TCe EDC 'yalnız 2020' değil | clio5_13tce yılları 2019-2020; 2019 için 'yıl teyit' sorusu. |
| C04 | Auris Hybrid yalnız MY2017-18 | Aile yılları 2017-2018; 2013-2016 için veri hatası bayrağı (yurt dışı ithal: Toyota TR güvenceleri geçmez). |
| C05 | Corolla HB hibrit 2020-22, TS yalnız 2019 | impossible: Corolla HB <=2019, Corolla TS >=2020. |
| C06 | Cerato YD benzinli otomatik yalnız 2016-17 | cerato_yd_16_mpi 2016-2017, cerato_yd_16_crdi_dct 2016-2018; 2013-2015 otomatik Cerato = veri hatası. |
| C07 | models.yaml MY2020 Sandero 3 X-Tronic'i eliyor | Sandero/Stepway için X sınırı <=2019; MY2020'de yalnız Sandero 2 motorları (0.9 TCe, 1.5 dCi) X. |
| C08 | 2016 Megane 3 'Touch Plus' EDC P1 olarak eşleşebilir | X kuralına 'touch plus' (2016) ekle; Megane 4 dCi varyantına exclude 'touch plus'. |
| C09 | Egea Hibrit şanzımanı: kuru mu ıslak mı | dct_wet (orta-yüksek güven). F3 sonucu değişmez; risk ağırlığı ve yakın masraf değişir. |
| C10 | Prius 4 TSB kanıtı var | Not ve TSB desenleri düzeltilsin. |
| C15 | Civic Eco: araştırma dosyası planla çelişiyor | Değişiklik gerekmez; models_shortlist.json'a dayanan kodlar Eco'yu LPG saymalı. |
| C16 | Yetkili işçilik çıpası farklı | Ortak çıpa 3.600 TL+KDV (4.320 TL KDV dahil). Renault yetkili tutarlarını 'alt sınır' oku (~%15 düşük). |
| C17 | Kuru çift kavrama masrafı gruplar arasında 2-4 kat farklı | Hepsi düşük güven. Uygulama aralığı ve 'teklif alın' notunu göstersin; tek bir sabit rakam kullanmasın. |
| C18 | Zayıf kaynaklı kalemler | confidence alanı düşük olan kalemler raporda 'tahmin' diye gösterilsin. |
| C19 | 'TSB Aralık 2026' etiketi = 202611R3 | models_kb.json'da hepsi tsb_kasko_202611_tl. İki .md satırı düzeltildi. |
| C20 | otonomi.com Claude ajanlarını engelliyor | Uygulama otonomi'yi taramasın (kurumsal kaynaklar: Renew, Toyota Xchange, Otokoç; otosor robots.txt Claude'a izin veriyor). Mevcut otonomi rakamları yalnız referans. |
| C21 | Planın Dikkat listesinde notu olmayan aileler | DQ200 notları (vw-suzuki-nissan.json) Ibiza/Arona/Rapid/Fabia'ya uygulanabilir. PSA/Opel/Ford için ek araştırma görevi ya da F6 genel model araştırması. |
| C22 | Plan dışı ama bant içinde görünenler | Varsayılan P4 (Dikkat) yeterli; ayrı not gerekmez. |
| C23 | E150 MMT yıl aralığı | İsteğe bağlı: X'i E150 paket adlarıyla (Comfort/Elegant) 2014'e uzat. |
| C24 | models.yaml yıl aralıkları TSB'den dar | Yılları genişlet; bant üstü yıllar extension_years. |
| C25 | Hibrit Sistem Kontrolü ücreti | 3-5 bin TL kullan. |
| C26 | Egea C635 kavrama aralığı | Birleşik 55-105 bin (+volan 20-35 bin) oku. |

Ayrıntı ve etkilenen varyantlar: `models_kb.json` -> `consistency`. Plan itirazları (C01, C02, C11-C14) yukarıdaki karar listesinde.

**Planda olup notu olmayanlar:** Peugeot/Citroën/Opel dizel otomatik (EAT6/8), Opel Astra/Mokka otomatik, Ford Focus 4 otomatik (hepsi Dikkat); Seat Ibiza/Arona ve Skoda Rapid/Fabia için ayrı not yok, DQ200 notları uygulanıyor. Asla maddeleri (THP, PureTech, PowerShift, EcoBoost, multitronic, robotizeler, markalar) models.yaml'da elendiği için not gerekmiyor.

**Grup dosyalarında düzeltilenler:** fiat-egea.md ve toyota-diger.md'de TSB etiketi 'Aralık 2026' -> '202611R3' (değerler aynı); vw-suzuki-nissan.json'da zincirli EA111 Jetta'nın satıcı sorularından 'triger kayışı' sorusu çıkarıldı (zincir sorusu zaten vardı).

## Ortak kurallar

- **Geri çağırma:** her araçta şasi no ile sorgula. Toyota: turkiye.toyota.com.tr/Servis/CampaignCheck.aspx · Renault/Dacia: gdfsorgurenault.mais.com.tr / gdfsorgudacia.mais.com.tr · Hyundai: hyundai.com/tr geri çağırma sayfası · Kia: aksiyonsorgulama.kia.com.tr · Honda: honda.com.tr (hesap gerekir) · Fiat, VW grubu, Nissan, Suzuki: yetkili servis. e-Devlet 'Otomotiv Gönüllü Geri Çağırma' giriş ister; satıcıya sorgulat, ekran görüntüsü iste.
- **Toyota Garanti ON:** 10 yıl ve 160 bin km altı, her Toyota bakımında 1 yıl (benzinli 10 bin, hibrit 15 bin km); ikinci sahip de yararlanır. Hibrit batarya güvencesi: yıllık kontrolle 10 yaşa kadar (taksi ve yurt dışı ithal hariç).
- **Kuru kavrama aşınması** kurumsal ve üretici garantilerinde genelde kapsam dışı: 'yakın masraf' olarak fiyata yazılır (ret sebebi değil).
- **LPG:** sonradan LPG'li (Toyota 1.6/1.33, Egea E-torQ, Hyundai/Kia MPI'da çok yaygın) ve fabrika LPG'li (Honda Eco, Renault ECO 100, Dacia Eco-G) elenir.
- **Masraflar** kaba tahmindir; 'düşük güven' ya da 'tahmin' yazanlar için servisten teklif al. Yetkili işçilik ölçüsü: 3.600 TL+KDV/saat (Hyundai TR, Eylül 2026).

