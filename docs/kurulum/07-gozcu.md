# Gözcü: aramaların sanal makinedeki Chrome ile izlenmesi

Eklentinin izleme modudur. Ayrı bir Windows sanal makinede (VM) açık duran Chrome, filtreli aramalarınızı
sabit aralıkla yeniler, yeni ilanları ve fiyatı değişen ilanları uygulamaya gönderir (fiyatı düşen ilan
yeniden değerlendirilir). Siteler: **sahibinden, arabam, Borusan Next, Spoticar**. Sunucu bu sitelere hiçbir zaman
bağlanmaz.

- **Yenileme aralığı (varsayılan):** sahibinden ve arabam **20 dk**, Borusan Next ve Spoticar **45 dk**. Her
  sekme için ayrıca değiştirilebilir.
- **İlanı açıp okuma:** yeni satırlardan başlığı model listenize uyanları (P1/P2 modeller ve favoriler:
  Corolla 1.8 Hybrid, Clio 5, Megane 4) Gözcü aynı sekmede bir kullanıcının yapacağı gibi açar; açıklamayı, gizli
  boya/değişen bölümlerini, hasar şemasını, bilgi tablosunu, en çok 6 fotoğrafı ve rapor bağlantılarını alır
  (ekran görüntüsü alınmaz), ardından aramaya geri döner. İlan okunana kadar panelde **⏳ İnceleniyor** görünür;
  açılmamış ilan için "alınmaz" kararı verilmez. Fiyatı profildeki bandın dışında görünen satır açılmaz. İlk
  taramadaki ilanlar ve sınırlar nedeniyle o anda açılamayan ilanlar sırada bekler (24 saat; önce yeni ilanlar, önce
  favoriler) ve sonraki yenilemelerde okunur.
- **Sınırlar:** bir yenilemede sahibinden ve arabam'da en çok 3, diğer sitelerde en çok 2 ilan açılır; site
  başına saatte en çok 8; iki ilan arasında en az 20 sn; zamanlama sabittir (rastgele bekleme yoktur).
- **Sayfalar:** 1. sayfadaki satırların tümü yeniyse 2. sayfaya (en çok 3. sayfaya kadar) bakar, daha önce gördüğü
  ilk satırda durur, ardından 1. sayfaya döner.
- Hiçbir düğmeye tıklamaz ("telefonu göster" dahil), metin yazmaz. Her sayfada doğrulama kontrolü yapar:
  doğrulama, robot sorusu, giriş ya da "erişim engellendi" sayfası çıkarsa o sekme **durur**; doğrulamayı siz tamamlarsınız.
- Sitelere giriş yapmayın; aramalar üye girişi olmadan açılır.

## 1. VM hazırlığı (bir kez)
- [ ] Windows 10 LTSC ya da Server 2022, 2 vCPU, 4–6 GB RAM, Chrome kurulu.
- [ ] **Otomatik oturum açma:** `netplwiz` → "Kullanıcıların … parola girmesi gerekir" kutusunun işaretini kaldırın.
- [ ] **Uyku ve kilit kapalı:** Ayarlar → Sistem → Güç: ekran ve uyku "Hiçbir zaman"; kilit ekranı olmamalıdır.
- [ ] **Windows Update:** etkin saatler 07:00–24:00 (ya da güncellemeleri duraklatın).
- [ ] **Chrome:** Ayarlar → Başlangıçta → **Kaldığım yerden devam et**; Chrome kısayolunu
      `shell:startup` klasörüne kopyalayın (Win+R → `shell:startup`).
- [ ] `chrome://settings/performance` → "Bu siteleri her zaman etkin tut": dört siteyi ekleyin.
- [ ] `chrome://settings/downloads`: konum "İndirilenler", "nereye kaydedileceğini sor" **kapalı**.
- [ ] Eklentiyi yükleyin: `06-eklenti.md` adım 1–6. Eklenti zaten yüklüyse `chrome://extensions` → Kelepir
      kartındaki **yenile** (↻).
- [ ] OpenSSH Server'ı etkinleştirin (Ayarlar → Uygulamalar → İsteğe bağlı özellikler); `İndirilenler\Kelepir\gelen`
      klasörünün sunucuya senkronizasyonu bu bağlantı üzerinden kurulur.

## 2. Dört aramanın açılması
Her site ayrı bir sekmede açılır: model/fiyat (profildeki fiyat bandı)/otomatik vites filtreleri, sıralama **en yeni
ilan önce**, giriş yapılmaz. Adres çubuğundaki bağlantı filtreyi ve sıralamayı içerir; Gözcü her zaman bu bağlantıyı
yeniler ve bir ilanı okuduktan sonra her zaman bu bağlantıya döner.

## 3. Başlatma / durdurma
1. Arama sekmesinde Kelepir simgesi → **Gözcü** → **Bu sekmeyi izle**.
2. Chrome o site için izin ister → **İzin ver**. Açılır pencere kapanırsa sorun olmaz; izleme yine başlar.
3. "İzleniyor: ilk taramada N ilan satırı … sessizce gönderildi": bu ilk satırlar Telegram'a kart
   olarak gönderilmez, panelde görünür. Sonraki gönderimler yalnızca yeni ilanları ve fiyatı değişen ilanları içerir.
4. Aynı işlemi dört sekme için tekrarlayın.

- **Aralık:** her sekmenin satırında **Aralık (dk)** → 5–60 → **Kaydet** (boş bırakılırsa sitenin
  varsayılan değeri kullanılır). **Gözcü ayarları:** etkin saatler (07:00–24:00). Bu saatlerin dışında durum
  "duraklatıldı" olur ve yenileme yapılmaz.
- Liste düğmeleri: **Sekmeye git**, **Şimdi yenile**, **Yeniden başlat**, **Durdur**.
- İzlenen sekmede siz başka bir sayfa açarsanız o sekme yenilenmez ("hata: Sekmede başka bir sayfa açık"):
  aramaya dönün ve **Yeniden başlat** düğmesine basın. Gözcü'nün kendi açtığı ilanlar için bir işlem yapmanız
  gerekmez; Gözcü aramaya kendisi geri döner.
- Bir sitede sürekli "ilan satırı bulunamadı" uyarısı görüyorsanız sayfayı Ctrl+S ile kaydedin ve geliştiriciye iletin.

## 4. Telegram uyarıları
- **Gözcü: doğrulama bekliyor (site):** sekme durmuştur (arama sayfasında ya da açılan ilanda). VM'ye bağlanın →
  Kelepir → **Sekmeye git** → doğrulamayı kendiniz tamamlayın → sonuçlar görününce **Yeniden başlat**. Bu süre içinde
  yayımlanan ilanlar yeni ilan olarak gelir.
- **Gözcü sessiz:** etkin saatlerde 45 dakikadır bilgi gelmemiştir: VM, Chrome ya da senkronizasyon durmuş olabilir.
- Sekme hataları (sekme kapandı, başka bir sayfaya geçti, izin kaldırıldı) panelde **Durum** sayfasında görünür.
- İlan kartları: ⭐ FIRSAT ve ✅ ALINIR sesli; ⚠️ RİSKLİ AMA UCUZ ve gerçek fırsat olan 📞 ARA sessiz gönderilir.
  ⏳ İnceleniyor için kart gönderilmez (Gözcü ilanı okuduğunda karar gelir). ❌ ALINMAZ ve gizlenen ilanlar (kaput boyalı,
  ağır hasarlı, LPG'li …) için kart gönderilmez; bu ilanlar panelde **Elenenler** bölümünde gerekçesiyle birlikte görünür.
