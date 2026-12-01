# Sorumluluk reddi

**Kullanım koşullarına uyma sorumluluğu kullanıcıya aittir.** Kelepir'i kullanan kişi; sahibinden.com,
arabam.com ve ilanlarını okuduğu diğer tüm sitelerin kullanım koşullarına, üyelik sözleşmelerine ve
ilgili mevzuata uymaktan **tek başına sorumludur**. Bir sitenin koşulları bu tür bir kullanıma izin
vermiyorsa uygulama o sitede kullanılmamalıdır.

**Sunucu bu sitelere istek göndermez.** Uygulamanın (sunucu tarafının) tüm HTTP bağlantıları tek bir
istemci üzerinden yapılır (`kelepir.net.http`). Bu istemci sahibinden.com, arabam.com ve alt alan
adlarına (paylaşım amaçlı kısa adresler dahil) yönelik her isteği, yönlendirme adımları da dahil olmak
üzere `ForbiddenDomainError` ile engeller. Bu sitelere ait bağlantılardan yalnızca ilan numarası metin
olarak okunur; bağlantılar açılmaz. Yapay zekâ sağlayıcılarının web araştırmasında da bu siteler engelli
listededir ve sayfa açma aracı etkinleştirilmez.

**Eklenti yalnızca kullanıcının tarayıcısında, kullanıcının açtığı sayfaları okur.** Gözcü eklentisi
kullanıcının Chrome tarayıcısında çalışır ve yalnızca kullanıcının açtığı ya da "Bu sekmeyi izle" ile
seçtiği arama sekmelerini okur. Gözcü modu bu sekmeleri belirli aralıklarla ve yalnızca etkin saatlerde
yeniler; sınırlı sayıda ilanı insan hızında açar (yenileme başına en fazla 3, site başına saatte en fazla
8, iki sayfa arasında en az 20 saniye).

**Yapılmayanlar:**
- Doğrulama sayfası, CAPTCHA ya da bot korumasını aşma veya atlatma girişimi yapılmaz; böyle bir sayfa
  çıktığında eklenti durur ve kullanıcıyı bekler.
- Gizli tarayıcı, proxy, parmak izi değiştirme, rastgele bekleme ya da sahte kullanıcı girdisi
  kullanılmaz.
- Toplu veri çekme (scraping) yapılmaz; site API'leri ya da imzalı mobil API'ler kullanılmaz.
- Hesap otomasyonu yapılmaz: giriş yapılmaz, düğmelere tıklanmaz ("telefonu göster" dahil), form
  doldurulmaz, mesaj gönderilmez.

**Bağlantı yoktur.** Bu proje sahibinden.com, arabam.com, Türkiye Sigorta Birliği (TSB), Toyota, Renault
ya da başka herhangi bir site, kurum veya otomobil markasıyla bağlantılı değildir; bu kuruluşlar
tarafından desteklenmez veya onaylanmaz. Marka ve site adları yalnızca tanımlama amacıyla kullanılır ve
sahiplerine aittir.

**Tavsiye niteliği taşımaz.** Uygulamanın kararları (FIRSAT, ALINIR, ARA, ALINMAZ vb.), fiyat tahminleri,
teklif önerileri ve analizleri finansal tavsiye ya da satın alma tavsiyesi **değildir**. Değerleme
tahmine dayalıdır ve hatalı olabilir. **Yapay zekâ çıktısı hatalı olabilir**; ekspertiz raporlarını,
ekran görüntülerini ya da ilan metnini yanlış yorumlayabilir. Bir aracı satın almadan önce aracı yerinde
görmeniz, bağımsız bir ekspertize götürmeniz ve belgelerini kontrol etmeniz gerekir. Yazılım MIT
lisansıyla "OLDUĞU GİBİ", hiçbir garanti verilmeksizin sunulur ([LICENSE](LICENSE)).

**KVKK ve kişisel veriler.** Satıcı adları, telefon numaraları ve benzeri kişisel bilgiler ilan
alınırken silinir; şasi numaraları maskelenir; yalnızca araç fotoğrafları saklanır. Tüm veriler
kullanıcının bilgisayarında (ya da kendi sunucusunda), veri klasöründe kalır. İlan verileri yalnızca
kullanıcının seçtiği yapay zekâ sağlayıcısına (analiz için) ve isteğe bağlı olarak kullanıcının kendi
Telegram botuna gönderilir. Ekran görüntülerinde ve fotoğraflarda yer alan bilgiler (örneğin bir telefon
numarası) otomatik olarak silinmez; bu dosyaları paylaşırken dikkatli olunmalıdır. Uygulamayla toplanan
verilerin hukuka uygun şekilde işlenmesinden kullanıcı sorumludur.
