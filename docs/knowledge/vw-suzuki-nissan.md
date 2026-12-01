# VW grubu DSG · Suzuki Vitara · Nissan Qashqai: model notu

_29.11.2026._
- **Fiyat kaynakları:** TSB Kasım 2026 kasko listesi (dosya 202611R3) ve kurumsal bayi stokları (otosor, otonomi; 29.11). sahibinden ve arabam kullanılmadı.
- **TL maliyetler** Kasım 2026 için tahmindir; yöntemi §6'da.
- **Ayrıntılar** (24 varyant, kontroller, kaynak adresleri, sınıflandırıcı notları): `vw-suzuki-nissan.json`.

## 1. Karar özeti

| Varyant | Plan | Öneri | Neden |
|---|---|---|---|
| Golf 7 / Jetta: 1.2–1.4 TSI **BMT/ACT**, DSG, 2014–18 | P2 | P2 ✔ | Motor sağlam; risk şanzımanda (DQ200) |
| Golf 7.5: 1.0 / 1.5 TSI, DSG, 2017–20 | P2 | P2 ✔ | 2019–20 ancak yüksek km'yle bütçeye girer |
| Golf, Octavia, Leon: 1.6 TDI, DSG | P2 / Dikkat | P2 | DPF/EGR yakın masraf yazılır |
| Jetta: **BMT'siz** 1.2 TSI 105 / 1.4 TSI 122, 2011–15 | P2 | **Dikkat** ✖ | Zincirli motor (EA111); zincir faturası şart |
| Jetta: 1.4 TSI **160**, twincharger | Asla | Asla ✔ | Kasko değeri 1,12–1,17 M, bütçe içinde görünür; F1'de elenmeli |
| Jetta: 1.6 TDI EA189, 2011–15 | P2 | P2 | Emisyon güncellemesi kanıtı yoksa Dikkat |
| Polo 6C / AW, DSG, 2014–22 | P2 | P2 ✔ | Çok likit |
| Octavia A7, DSG, 2014–19 | P2 | P2 ✔ | Filo çıkışı çok |
| Octavia RS / Golf GTI / Leon Cupra (ıslak şanzıman) | yok | Dikkat | Şanzıman sağlam, araç sert kullanılmış olabilir |
| Leon Mk3, DSG (FR hariç) | Dikkat | **P2** ✖ | Golf 7 ile aynı mekanik; tek fark likidite (orta) |
| Scala 1.0 TSI, DSG, 2020–22 | Dikkat | **P2** ✖ | Polo AW ile aynı mekanik; bütçenin en yeni aracı |
| Vitara: 1.6 VVT 6AT / 1.4 Boosterjet 6AT, 2015–20 | P2 | P2 ✔ | Tork konvertör + zincir; grubun en sağlamı |
| Vitara: 1.6 dizel "DİZEL 4x4 AT" | P2 | **Dikkat** ✖ | Aslında kuru çift kavrama (TCSS) |
| Vitara: 1.5 Hybrid, 2022+ | yok | **Asla** | Robotize tek kavrama (AGS) |
| Qashqai J11: 1.6 dCi X-Tronic | Dikkat | Dikkat ✔ | CVT + dizel |
| Qashqai J11: 1.2 DIG-T X-Tronic | (Dikkat) | **Asla ≤2016**, sonra Dikkat ✖ | Motor yağ yakıyor, motor arızası (dava var) |
| Qashqai J11: 1.3 DIG-T / 1.5 dCi DCT, 2019–21 | (Dikkat) | P2 seviyesi | Şanzıman ve motor Megane 4 (P1) ile aynı, ama kasko 1,50–2,02 M, bütçe dışı |

✔ plana katılıyorum · ✖ katılmıyorum · (Dikkat) = planda adı geçmiyor, varsayılan grup

## 2. Golf, Jetta, Polo, Octavia, Leon ve Scala'nın ortak riski: kuru DSG (DQ200)

| Sorun | Kimde | Belirti / kontrol | TL (özel / yetkili) | Ciddiyet |
|---|---|---|---|---|
| Debriyaj aşınması, kalkışta titreme | Hepsi. 150 hp TSI ve 1.6 TDI'da, dur-kalk trafikte daha hızlı aşınır | Soğukta 1→2 ve geri viteste titreme | 25–45 bin / 70–100 bin | orta |
| Mekatronik akümülatör çatlağı | Ekim 2008 – Kasım 2014 üretimi mekatronik (2013–14 araçlar) | Sert vites geçişi, ani çekiş kaybı; arıza kodu P17BF/P189C. **Kampanya 35E5 ücretsiz** | Kampanyada 0, özel serviste 8–15 bin | yüksek |
| Mekatronik kart / solenoid / pompa | Tüm yıllar | Vites göstergesi yanıp söner, araç 3. viteste kalır | Kart 14–30 bin; ünite 50–65 bin / 110–150 bin | orta |
| 6. vites / geri vites çatalı · çift kütleli volan | Yüksek km; volan sorunu dizelde sık | Vites girmez · marşta tıkırtı | 15–30 bin · +15–25 bin | orta / düşük |

- **Normal olan:** düşük hızda hafif "kuru" his, dururken hafif tık. **Normal olmayan:** tekrarlayan titreme, vuruntu, devrin fırlaması.
- **Teşhis cihazıyla (VCDS/OBDeleven, adres 02):**
  - Kayıtlı kod olmamalı (P17BF, P189C, P189A/B, P072C/D).
  - Debriyaj aşınması için forum kuralı: yeni debriyajda pay 5–6,5 mm, 2 mm'nin altı bitmiş sayılır (doğrulanmadı).
- **Fiyat kuralı:** 150 bin km'nin üstündeyse ve debriyaj faturası yoksa 25–45 bin TL'yi yakın masraf yaz.
- **Islak DSG (DQ250/DQ381):** yalnız 2.0 motorlu RS, GTI ve Cupra'da var; 60 bin km'de yağ ve filtre değişimi şart. Bütçeye girebilen tek örnek Octavia RS 2016 (kasko 1,26–1,34 M).

## 3. VW motor aileleri ve piyasa

| Motor ailesi | İlanda nasıl tanınır | Not |
|---|---|---|
| EA211, kayışlı (iyi) | "BMT"/"ACT" yazar; tüm 1.0 ve 1.5 TSI'lar. Motor kodu CJZ, CYV, CZC, CZD, CZE, CHP, CMB, CHZ, DKR, DKL | Devirdaim/termostat gövdesi sızdırabilir (12–25 bin). **Triger ve devirdaim kayışı 120 bin km'de değişir** (VW Türkiye planı; özel 15–25 bin, yetkili 30–45 bin) |
| EA111, zincirli (riskli) | BMT'siz 1.2 TSI 105 / 1.4 TSI 122, 2015'e kadar. Motor kodu CBZ, CAX | Soğuk çalıştırmada 2–5 sn şıkırtı = zincir sorunu. Zincir seti 25–45 bin |
| Twincharger (asla) | "1.4 TSI 160" yazar. Motor kodu CAV, CTH | Yağ yakar, segman sorunu |
| 1.6 TDI EA189 | 2015'e kadar 105 hp (Jetta). Motor kodu CAY | Türkiye'de 323.977 araç geri çağrıldı (Ocak 2016'dan): yazılım güncellemesi + hava akış düzenleyici takıldı |
| 1.6 TDI EA288 / Polo dizelleri | 105–115 hp. Polo'da 1.4 TDI 90 ve 1.6 TDI 95 SCR | DPF/EGR sorunu; Polo AW'de AdBlue. Triger 120 bin km'de (15–28 bin) |

| Model | Kasko (TSB) | Bayi ilanı (otosor, 29.11) | Likidite ve tuzaklar |
|---|---|---|---|
| Golf 7 DSG 2016–18 | 1,17–1,66 M | 2016: 1,04–1,28 M (100–200 bin km); 2017–18: 1,22–1,59 M | Çok yüksek. Comfortline ve Highline değer tutar |
| Jetta A6 DSG 2015–17 | 1,03–1,30 M | 2016–17: 0,99–1,31 M (104–230 bin km) | Yüksek. Aynı yıllarda BMT'siz ve 160 hp'lik versiyonlar da var |
| Polo 6C/AW DSG 2016–22 | 0,98–1,45 M | 6C: 0,80–1,20 M; AW 2019–22: 1,07–1,47 M | Çok yüksek. 6C'de "TIPTRONIC" yazısı DSG demek |
| Octavia A7 DSG 2016–19 | 0,89–1,45 M | 0,83–1,45 M (çoğu filo, 150–230 bin km) | Yüksek. Optimal ve Ambition paketleri genelde filo |
| Leon Mk3 DSG 2016–19 | 0,92–1,49 M | 2016: 1,10–1,29 M; 2018–19: 1,24–1,59 M | Orta. FR'lerde yazılım (chip) olabilir |
| Scala DSG 2020–22 | 1,30–1,45 M | 1,15–1,40 M (54–175 bin km) | Orta. Premium paket daha kolay satılır |

- İlan fiyatı genelde kasko değerinin %85–115'i. "Yarı Otomatik" yazan ilan DSG'dir, robotize değil.
- **Geri çağırmalar:**
  - Mekatronik akümülatörü (kampanya 35E5).
  - EA189 emisyon güncellemesi.
  - 2018 Polo AW / Ibiza / Arona: arka sol kemer tokası; yeni toka ücretsiz.
- **Nasıl sorgulanır:** e-Devlet'te "Otomotiv Gönüllü Geri Çağırma" hizmetine şasi no ile; ayrıca Doğuş Oto servisine sorulabilir.

## 4. Suzuki Vitara (LY)

- **Otomatik versiyonlar:**
  - 1.6 VVT 6AT (2015–18; GL+/GLX, 2WD veya 4x4) ve 1.4 Boosterjet 6AT (2016–20).
  - Şanzıman tork konvertörlü (tedarikçi doğrulanmadı). Tüm motorlar zincirli, triger masrafı yok.
  - 2021 sonrası 1.4 Mild Hybrid bütçe üstü.
- **Kronik sorunlar** (hepsi düşük ciddiyette):
  - 1.6'da yüksek km'de yağ eksiltme.
  - 1.4'te kısa yol kullanımında yağa yakıt karışması.
  - 1→2 vites geçişinde sarsıntı (yazılım güncellemesiyle düzelir).
  - Radar fren desteğinin yanlış uyarı vermesi.
- **Geri çağırmalar** (İngiltere kaydı):
  - Ocak–Mayıs 2015 üretimi: hız sabitleyici yazılımı.
  - Ekim–Aralık 2015 üretimi: arka aks cıvataları.
- **Test sürüşü:**
  - Soğukken P-R-D geçişleri vuruntusuz olmalı.
  - AllGrip modlarını dene.
  - Lifte arka diferansiyelde sızıntı olmamalı.
  - Ön radarın olduğu bölge onarım görmemiş olmalı.
- **Bakım:**
  - Yetkili serviste yılda 10–15 bin TL.
  - Şanzıman yağı 60–80 bin km'de: özel 6–10 bin, yetkili 10–16 bin.
- **Piyasa:**
  - İlan az. Otonomi'de 2016 1.6 AT 1,345–1,365 M, 2017 1,25–1,28 M.
  - Bu fiyatlar kasko değerinin %25–40 üstünde (kasko 2016: 0,95–1,01 M; 2018: 1,04–1,15 M).
  - **1,15 M'ye inen temiz Vitara nadir; çıkarsa hemen ara.**

## 5. Nissan Qashqai (J11)

- **Otomatik versiyonlar:**
  - 1.2 DIG-T X-Tronic, 2014–18 (TSB'de "1.2 TURBO" yazar).
  - 1.6 dCi X-Tronic, 2014–18.
  - 2019–21: 1.3 DIG-T ve 1.5 dCi, 7 ileri ıslak çift kavramalı DCT.
- **1.2 DIG-T motoru (ciddiyet yüksek):**
  - Aşırı yağ yakıyor; bu zinciri ve motoru bozuyor.
  - Ekim 2012 – Haziran 2016 arasında üretilen yaklaşık 400 bin motor etkilendi; arızalar 40–60 bin km'de başladı. Fransa'da 2023'te dava açıldı.
  - Motor masrafı 120–250 bin TL.
- **X-Tronic CVT şanzıman (ciddiyet yüksek):**
  - 120–160 bin km'den sonra kayma, titreme ve uğultu; ısınınca güç kesme görülüyor.
  - Revizyonlu şanzıman €1.500–3.000 (85–170 bin TL), üstüne işçilik.
- **Diğer sorunlar:**
  - 1.6 dCi'de DPF/EGR (yakın masraf olarak yazılır).
  - DCT'de düşük hızda sarsıntı (yazılım güncellemesiyle düzelir).
  - Tüm versiyonlarda: zayıf akü (start-stop ve elektronik el freni etkilenir), kabine ve park sensörlerine su girmesi. 4x4'lerde geri vitesten atma.
- **Test ve teşhis:**
  - 20–60 km/s'de hafif gazla titreme olmamalı; uzun yokuşta güç kesmemeli.
  - Nissan teşhis cihazında "CVTF DETERIORATION DATE" sayacına bak. Bu sayaç km değil, şanzıman yağının yıpranmasını sayar; 210.000'e yakınsa yağ değişimi çok gecikmiş demektir.
  - 1.2'de yağ ekleme kayıtlarına ve soğukta zincir sesine bak.
  - Akü testi yap; halı altında nem olup olmadığına bak.
- **Bakım ve geri çağırma:**
  - CVT yağı (yalnız NS-3) 60 bin km'de: özel 8–14 bin, yetkili 14–22 bin.
  - Kasım 2026 kampanyası: 5 yaşından büyük Qashqai'lere bakım 9.900 TL.
  - Geri çağırmalar (İngiltere kaydı): 2014 çeki demiri, 2016 egzoz sensörü, 2019 radyatör fanı, 2020 çocuk kilidi.
- **Piyasa** (otonomi):
  - 2014–16 1.6 dCi: 1,05–1,40 M (135–315 bin km); kasko değerinin %85–95'i.
  - 2015 1.2 DIG-T: 1,07 M.
  - 2019 1.5 dCi DCT: 1,47 M.

## 6. Büyük masraflar (Kasım 2026 tahmini, TL)

| Kalem | Ne zaman | Özel servis | Yetkili servis |
|---|---|---|---|
| Kuru DSG debriyajı (+ volan) | Belirti varsa, ya da 150 bin km+ ve fatura yoksa | 25–45 bin (+15–25) | 70–100 bin (+35–55) |
| Kuru DSG mekatroniği | Arızada | 14–30 bin (kart) · 50–65 bin (ünite) | 110–150 bin |
| Benzinli VW triger + devirdaim kayışı / 1.6 TDI triger seti | 120 bin km | 15–25 bin / 15–28 bin | 30–45 bin / 35–55 bin |
| DPF temizliği · DPF değişimi · EGR valfi | Dizel | 6–12 bin · 30–50 bin · 12–25 bin | — · 90–140 bin · 30–50 bin |
| Vitara şanzıman yağı / Qashqai CVT yağı | 60–80 bin km / 60 bin km | 6–10 bin / 8–14 bin | 10–16 bin / 14–22 bin |
| Qashqai CVT şanzıman / 1.2 DIG-T motor | Arızada | 100–180 bin / 120–250 bin | 250 bin+ / — |

**Nasıl hesaplandı:**
- Özel servis: araclo'nun Mayıs 2026 fiyatları, 6 aylık enflasyon için 1,12 ile çarpıldı.
- Yetkili servis: Avrupa'daki orijinal parça fiyatı × 55,61 TL (TCMB euro kuru, 27.11.2026), üstüne saatte 3.600–4.500 TL+KDV işçilik. İşçilik için Hyundai Türkiye'nin Eylül 2026 tavsiye ücreti esas alındı.
- Bunlar tahmin; almadan önce teklif istenmeli.

## 7. Satıcıya sorulacaklar

- **VW (DSG):**
  - DSG debriyajı veya mekatroniği değişti mi? Kaçıncı km'de, faturası var mı?
  - 2013–14 araçsa 35E5 kampanyası yapıldı mı?
  - Triger 120 bin km'de değişti mi?
  - Motor kodu ne?
  - Filo ya da kiralık çıkışı mı?
  - Yazılım (chip) var mı?
  - Dizelse DPF/EGR iptal edildi mi? EA189'sa güncelleme yapıldı mı?
- **Vitara:**
  - 1.6 mı 1.4 mü, 4x4 mü, benzinli mi?
  - Şanzıman yağı değişti mi?
  - Yağ kaç km'de bir değişiyor? Araç hep kısa yolda mı kullanıldı?
  - 2015 üretimiyse geri çağırma kampanyaları yapıldı mı?
- **Qashqai:**
  - Hangi motor, hangi ay üretildi?
  - CVT yağı en son ne zaman değişti? Faturası var mı?
  - 1.000 km'de ne kadar yağ eksiltiyor? Zincir değişti mi?
  - Şanzıman titreme ya da güç kesme yüzünden servise gitti mi?
  - Akü değişti mi? Araç hiç su aldı mı?
