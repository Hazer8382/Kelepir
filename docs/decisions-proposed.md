# Karar önerileri (golden triyajı, 2026-11-29)

Golden setteki uyuşmazlıklardan çıkan spec boşlukları için **önerilen** kararlar. Öncelik sırası: kullanıcının
onaylı plandaki sözü > `docs/spec.md` > makul varsayılan. Kabul edilenler `docs/decisions.md`'ye taşınır; o
zaman ilgili vakalardaki `*_also_ok` kabulleri kaldırılır. Ayrıntılı kök neden ve kod adresleri:
`samples/golden/results/triage.md`. `docs/decisions.md`'deki kayıtlı kararlarla ilişki her maddede yazılı.

**K1 — Pazarlık olasılığı satıcı tipi önseliyle hesaplanır; ucuz fiyat pazarlık payını sıfırlamaz.**
Plan "pazarlıkla 1.150.000'e inme ihtimali hesaplanır" ve "temiz Corolla Hybrid 1,2 M → alınır" diyor; F2 bandının
1,3 M'ye açık olması da pazarlığa güvenildiğini gösteriyor. Spec 6.5 önseli satıcı tipine bağlar (sahibinden
%5–8, galeri %3–5, kurumsal %0–2) ve yalnız yeniden ilan/indirim/'acil' (+) ile 'son fiyat' (−) ayarını tanır.
Koddaki iki kesme (r ≤ −%10 ise %0–3; "p25 altına inmez") eşiği geçen her aracın payını ~%0'a indiriyor; fiyatı
uygun olan araç tam bu yüzden "bütçe dışı" çıkıyor (025: P %8). `decisions.md` D3 yalnız ilk kesmeyi anıyor;
tek başına uygulanırsa p25 kesmesi devreye girip P %0'a düşüyor (simülasyonla doğrulandı). Öneri: P(son fiyat ≤
1,15 M) yalnız önsel + spec ayarlarıyla; iki kesme yalnız not/koz olarak yazılsın ("piyasanın altında, satıcı az
pazarlık yapabilir — hemen arayın"). Durum: düzeltme turunda bu şekilde uygulandı (`valuation/negotiation.py`,
2026-11-30 00:06, iki kesme de kaldırıldı); D3 kaydına "p25 kesmesi de yok" eklenmeli. Açtığı vakalar: 025, 026,
077 (artık geçiyor).

**K2 — Satır 9 (düşük fiyat güveni) eşiği P3/P4'te kademe eşiğinden gevşek olamaz.**
Plan ⚠️ Dikkat grubunu (P3 ve listede olmayan P4) "yalnız çok ucuzsa" gösteriyor. Spec'in tek −%12'si P1/P2'de
kademe eşiğinden zaten sıkı; P3/P4'te ise −%15'ten gevşek kalıyor ve fiyatı belirsiz P4 aracı, fiyatı kesin
olandan daha kolay 📞 oluyor. Öneri: eşik = kademe eşiği ile −%12'nin sıkısı (+ uzaklık), bugünkü kod gibi;
`decisions.md` D2 (spec metni) P1/P2 için aynen kalır, P3/P4 için bu öneriyle daralır. Acil değil: 040'ın fiyatı
955.000'e indirildi ve iki okumada da satır 9 verir. Açtığı vaka: 040.

**K3 — Fiyat, nesil kararında çürütücü bir sinyaldir.**
Spec 10 örneği "CLIO 1.2 TCE EDC 2025 @ 950k → teyit, ✅ değil" ve models.yaml clio6 notu bunu istiyor; ama kod
model yılı + km uyumunu iki uyumlu sinyal sayıp nesli teyitli buluyor. 950 bin TL bir 2025 Clio 6 için kaskonun
%64'ü (r −%20); en olası açıklamalar yanlış yıl/nesil (Clio 4 kuru EDC = X olabilir) ya da yem ilan. Öneri: r ≤
−%20 ve aynı modelin başka bir nesli ya da X kaydı model yılına ±1 yıl uzaklıktaysa F2 bayrak "nesil/model yılı
teyit" + soru → ✅ yok, 📞 ARA (yakın ve sahibinden ise sesli). Eşik rules.yaml `extensions` altında ayarlanabilir
olsun. Açtığı vaka: 069.

**K4 — Donanım (paket) adı nesil sinyalidir; başka neslin donanımı çelişen sinyaldir.**
Spec 5.6 sinyal listesinde "TSB type/package names" var; models.yaml `extensions.generation_hints` her neslin
donanım adlarını tutuyor ama kod kullanmıyor. 'Touch Plus' yalnız Megane 3'te (TSB 122-1146, 2014–2016),
'Advance' yalnız Corolla E170'te (TSB 2013–2018). Öneri: başlık/versiyonda yalnız başka bir nesle ait donanım
adı geçiyorsa nesil teyitsiz sayılır; ilk tescil ve km sinyalleri bunu ezmez; kademe ya da X durumu değişiyorsa
F2 → ✅ yok (spec 5.6 "teyide kadar ✅ yok"). Açtığı vakalar: 088, 089.

**K5 — İlan açıklamasındaki parça beyanları hasar olgusudur; parçası yazılmayan boya kaput/tavan teyidi ister.**
Spec 6.1 kararını kapı/çamurluk/bagaj durumlarına göre verir, "belirtilmemiş = bilinmiyor" der. Demo 2a'da
"sol ön ve sol arka kapı boyalı" hızlı kararda "boya/değişen yok (beyan)" görünüyordu; 096'da "sağ arka çamurluk
değişen" okunmadığı için yanlış ✅ çıkıyordu. Gövde panelleri için çözüm düzeltme turunda geldi
(`normalize/damage_text.py`, 095 ve 096 artık geçiyor). Kalan kısım: sayı verilip parçası yazılmayan boya ("2 parça
lokal boya") şemadaki boyalı parça sayısını aşıyorsa ve metin kaputu ve tavanı açıkça orijinal demiyorsa F2 +
soru "hangi parçalar, kaput/tavan dahil mi?". Açtığı vakalar: 095, 096 (çözüldü), 097.

**K6 — İlan metnindeki tavan rayı / ön göğüs / taban işlemi R'dir.**
Spec 0 ve 6.1: bu parçalarda her işlem R. keywords.yaml şasi, podye, A/B direk, taban ve marşpiyel için açık
olumlu ifadeleri zaten R sayıyor; "sol tavan rayında kaynak işlemi var" ise hiçbir kurala takılmıyor ve araç ✅
çıkıyor. `damage_text` bilerek yalnız gövde panellerini okuyor (yapısal parçalar anahtar kelime motorunda). Öneri:
yapısal gruba tavan rayı ifadeleri (tavan rayı / rayında / rayları + kaynak, kaynaklı, işlemli, değişen,
düzeltme) R olarak eklensin; belirsiz söz F2 + soru. Açtığı vaka: 086.

**K7 — Mikron tabanı yalnız fabrika boyası olabilecek çelik okumalardan hesaplanır.**
Spec 6.2: taban = orijinal panellerin medyanı; alüminyumda ölçüm dışı = bilinmiyor. Bilinmeyen bir okuma tabana
giremez. Bugün 950 µm (alüminyum) ve 430 µm (macun) okumaları raporda 'orijinal' yazdığı için medyana giriyor:
taban 690–950 µm çıkıyor, 430 µm "fabrika / düşük: değişen şüphesi" görünüyor, sahte "komple boya" deseni oluşuyor.
Öneri: tabana yalnız panel_material = çelik ve local_max (250 µm) altındaki okumalar girsin; yeterli okuma yoksa
marka öncülü. Açtığı vaka: 087.

**K8 — 999.999 TL yer tutucudur.**
Spec 5.1 açıkça listeliyor (settings.price.placeholder_prices'ta da var); plan sessiz. Gerçek fiyat olma ihtimaline
karşı kullanıcının gönderdiği ilanda satır 2 zaten 📞 "nakit fiyatı nedir?" diye sorar; otomatik kaynakta sessiz
❌ olarak panelde gerekçesiyle görünür. README boşluk 3 kapanır. Açtığı vaka: 092.

**K9 — Sel/yangın kaydı F5 satır 1'dir, F4 değil.**
Planın F4'ü "ağır hasar + LPG"; spec F4 listesi sel/yangını saymaz, spec 6.1 kayıtlar satırı R der (satır 1:
sessiz ❌, gerekçesiyle gösterilir). Kod sel/yangını F4'te eliyor (hiç gösterilmiyor). `decisions.md` D4 ile
aynı; kod henüz uygulamıyor. Uygulanınca 066 ve 094'teki "F4 de kabul" kaldırılır. Açtığı vakalar: 066, 094
(sıkılaştırma).

**K10 — models.yaml `tsb_type_patterns` düzenli ifadedir.**
models.yaml başlığı ("Python regular expressions, case-insensitive, searched in the folded TSB 'Tip Adi'") ve
test_models_yaml bunu söylüyor; valuation tarafı aynı alanı `*` jokerli kelime dizisi sanıyor. Sonuç: 38 kalıbın
hiçbiri eşleşmiyor, spec 5.6'daki TSB yıl/varyant uygunluğu boru hattında fiilen kapalı ve K ön süzgeci hiç
çalışmıyor (eşleşme yalnız bulanık seçimle). Öneri: belgelenen biçim (regex) esas; `tsb_match` regex kalıbı
tanısın. Bazı kalıplar çok geniş (E170/E210 ve iki Prius nesli aynı kalıbı paylaşıyor; Megane 4 HB kalıbı Megane 3
adlarını da yakalıyor): models.yaml sahibi daraltmalı. Golden sonuçlarını bugün değiştirmiyor (simüle edildi).

**K11 — Satır 7 ile 8 arasında önce bütçe olasılığına bakılır (kodun okuması).**
Spec 0'daki kesin kural "pazarlıktan sonra ≤ 1.150.000". Kapı kalemi açık ve P < 0,5 olan araç satır 8'e (P
0,2–0,5) ya da satır 10'a düşer; satır 7 P ≥ 0,5 ister. Satır 8'in soruları kapı kalemlerini de içerdiği için
kullanıcı aynı soruları görür. README boşluk 4 kapanır; 077 K1 ile satır 8 verir. Açtığı vaka: 077.

**K12 — Ekspertiz yoksa ✅ verilmez, 📞 ARA (planın sözü).**
Plan: "Bilgi eksikse: kaput/tavan durumu belirsizse ya da ekspertiz yoksa '📞 ARA' etiketi ve sorulacak sorular
eklenir. Bu, senin istediğin 'eksperi eksik ama aranmaya değer' listesidir." Spec 6.6 satır 6 raporsuz ✅'e izin
veriyor; öncelik planın. Öneri: ekspertiz (PDF/fotoğraf ya da kurumsal kaynağın hasar dökümü) yoksa kapı açık
sayılır → satır 7, soru "Ekspertiz raporu var mı / bağımsız ekspertize izin verir misiniz?"; yakın ve sahibinden
ise bildirim yine sesli. Etki: 010, 037+ ve 038'de zaten kabul edilen 📞 okuması birincil olur; yeni vakalarda ✅
beklenenlere rapor eklendi (082, 091). Uygulanınca 069 başka gerekçeyle 📞 verir; ona da rapor eklenmeli.
README boşluk 1 kapanır.
