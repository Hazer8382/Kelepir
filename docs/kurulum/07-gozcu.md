# Gözcü: aramaları sanal makinedeki Chrome izlesin

Eklentinin izleme modu. Ayrı bir Windows sanal makinede (VM) açık duran Chrome, filtreli aramalarını
sabit aralıkla yeniler, yeni ilanları ve fiyatı değişen ilanları uygulamaya gönderir (fiyatı düşen ilan
yeniden değerlendirilir). Siteler: **sahibinden, arabam, Borusan Next, Spoticar**. Sunucu bu sitelere hiç
bağlanmaz.

- **Yenileme aralığı (varsayılan):** sahibinden ve arabam **20 dk**, Borusan Next ve Spoticar **45 dk**. Her
  sekme için ayrıca değiştirilebilir.
- **İlanı açıp okur:** yeni satırlardan başlığı model listene uyanları (P1/P2 modeller ve favoriler:
  Corolla 1.8 Hybrid, Clio 5, Megane 4) Gözcü aynı sekmede bir insan gibi açar; açıklamayı, gizli
  boya/değişen bölümlerini, hasar şemasını, bilgi tablosunu, en çok 6 fotoğrafı ve rapor bağlantılarını alır
  (ekran görüntüsü yok), sonra aramaya geri döner. İlan okunana kadar panelde **⏳ İnceleniyor** görünür;
  açılmamış ilana "alınmaz" denmez. Fiyatı profildeki bandın dışında görünen satır açılmaz. İlk
  taramadaki ilanlar ve sınır yüzünden o an açılamayanlar sırada bekler (24 saat; önce yeni ilanlar, önce
  favoriler) ve sonraki yenilemelerde okunur.
- **Sınırlar:** bir yenilemede sahibinden ve arabam'da en çok 3, diğer sitelerde en çok 2 ilan açılır; site
  başına saatte en çok 8; iki ilan arasında en az 20 sn; zamanlama sabittir (rastgele bekleme yok).
- **Sayfalar:** 1. sayfadaki satırların hepsi yeniyse 2. sayfaya (en çok 3.'ye) bakar, daha önce gördüğü
  ilk satırda durur, sonra 1. sayfaya döner.
- Hiçbir düğmeye tıklamaz ("telefonu göster" dahil), yazı yazmaz. Her sayfada doğrulama kontrolü yapar:
  doğrulama, robot sorusu, giriş ya da "erişim engellendi" sayfası çıkarsa o sekme **durur**; sen çözersin.
- Sitelere giriş yapma; aramalar üye olmadan açılır.

## 1. VM hazırlığı (bir kez)
- [ ] Windows 10 LTSC ya da Server 2022, 2 vCPU, 4–6 GB RAM, Chrome kurulu.
- [ ] **Otomatik oturum açma:** `netplwiz` → "Kullanıcıların … parola girmesi gerekir" kutusunu kaldır.
- [ ] **Uyku ve kilit kapalı:** Ayarlar → Sistem → Güç: ekran ve uyku "Hiçbir zaman"; kilit ekranı yok.
- [ ] **Windows Update:** etkin saatler 07:00–24:00 (ya da güncellemeleri duraklat).
- [ ] **Chrome:** Ayarlar → Başlangıçta → **Kaldığım yerden devam et**; Chrome kısayolunu
      `shell:startup` klasörüne koy (Win+R → `shell:startup`).
- [ ] `chrome://settings/performance` → "Bu siteleri her zaman etkin tut": dört siteyi ekle.
- [ ] `chrome://settings/downloads`: konum "İndirilenler", "nereye kaydedileceğini sor" **kapalı**.
- [ ] Eklentiyi yükle: `06-eklenti.md` adım 1–6. Eklenti zaten yüklüyse `chrome://extensions` → Kelepir
      kartındaki **yenile** (↻).
- [ ] OpenSSH Server'ı aç (Ayarlar → Uygulamalar → İsteğe bağlı özellikler); `İndirilenler\Kelepir\gelen`
      klasörünün sunucuya senkronu bu bağlantıyla kurulur.

## 2. Dört aramayı aç
Her site ayrı sekmede: model/fiyat (profildeki band)/otomatik vites filtreleri, sıralama **en yeni
ilan önce**, giriş yok. Adres çubuğundaki bağlantı filtreyi ve sıralamayı tutar; Gözcü hep onu yeniler ve
ilan okuduktan sonra hep ona döner.

## 3. Başlat / durdur
1. Arama sekmesinde Kelepir simgesi → **Gözcü** → **Bu sekmeyi izle**.
2. Chrome o site için izin sorar → **İzin ver**. Pencere kapanırsa sorun yok, izleme yine başlar.
3. "İzleniyor: ilk taramada N ilan satırı … sessizce gönderildi": bu ilk satırlar Telegram'a kart
   olarak gelmez, panelde görünür. Sonrakiler yalnız yeni ilanlar ve fiyatı değişen ilanlardır.
4. Dört sekme için tekrarla.

- **Aralık:** her sekmenin satırında **Aralık (dk)** → 5–60 → **Kaydet** (boş bırakırsan sitenin
  varsayılanı). **Gözcü ayarları:** etkin saatler (07:00–24:00). Saat dışında "duraklatıldı", yenileme yok.
- Liste düğmeleri: **Sekmeye git**, **Şimdi yenile**, **Yeniden başlat**, **Durdur**.
- İzlenen sekmede kendin başka bir sayfa açarsan o sekme yenilenmez ("hata: Sekmede başka bir sayfa açık"):
  aramaya dön, **Yeniden başlat**. Gözcü'nün kendi açtığı ilanlar için bir şey yapma; o geri döner.
- Bir sitede hep "ilan satırı bulunamadı" görürsen sayfayı Ctrl+S ile kaydet, geliştiriciye ver.

## 4. Telegram uyarıları
- **Gözcü: doğrulama bekliyor (site):** sekme durdu (arama sayfasında ya da açtığı ilanda). VM'ye bağlan →
  Kelepir → **Sekmeye git** → doğrulamayı kendin yap → sonuçlar görününce **Yeniden başlat**. Aradaki
  ilanlar yeni ilan olarak gelir.
- **Gözcü sessiz:** etkin saatlerde 45 dakikadır haber yok: VM, Chrome ya da senkron durmuş olabilir.
- Sekme hataları (sekme kapandı, başka sayfaya geçti, izin kalktı) panelde **Durum**'da görünür.
- İlan kartları: ⭐ FIRSAT ve ✅ ALINIR sesli; ⚠️ RİSKLİ AMA UCUZ ve gerçek fırsat olan 📞 ARA sessiz.
  ⏳ İnceleniyor kart olmaz (Gözcü ilanı okuyunca karar gelir). ❌ ALINMAZ ve gizlenen ilanlar (kaput boyalı,
  ağır hasarlı, LPG'li …) kart olmaz; panelde **Elenenler**'de nedeniyle görünür.
