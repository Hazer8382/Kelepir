# Sorumluluk reddi

**Kullanım koşullarına uymak senin sorumluluğundur.** Kelepir Radar'ı kullanan kişi, sahibinden.com,
arabam.com ve ilanlarını okuduğu diğer her sitenin kullanım koşullarına, üyelik sözleşmelerine ve
ilgili mevzuata uymaktan **tek başına sorumludur**. Bir sitenin koşulları bu tür bir kullanıma izin
vermiyorsa o sitede kullanma.

**Sunucu bu sitelere istek göndermez.** Uygulamanın (sunucu tarafının) bütün HTTP bağlantıları tek bir
istemciden geçer (`kelepir.net.http`); bu istemci sahibinden.com, arabam.com ve alt alan adlarına (ve
paylaşım kısa adreslerine) giden her isteği, yönlendirme adımları dahil, `ForbiddenDomainError` ile
engeller. Bu siteler için bağlantılardan yalnız ilan numarası metin olarak okunur; bağlantı açılmaz.
Yapay zekâ sağlayıcılarının web araştırmasında da bu siteler engelli listededir ve sayfa açma aracı
etkinleştirilmez.

**Eklenti yalnız senin tarayıcında, senin açtığın sayfaları okur.** Gözcü eklentisi senin Chrome'unda
çalışır ve yalnız senin açtığın ya da "Bu sekmeyi izle" diyerek seçtiğin arama sekmelerini okur. Gözcü
modu bu sekmeleri sabit aralıkla, yalnız etkin saatlerde yeniler ve sınırlı sayıda ilanı insan hızında
açar (yenilemede en çok 3, site başına saatte en çok 8, iki sayfa arasında en az 20 saniye).

**Yapılmayanlar:**
- Doğrulama sayfası, CAPTCHA ya da bot korumasını aşma/atlatma girişimi yok; böyle bir sayfa çıkınca
  eklenti durur ve kullanıcıyı bekler.
- Gizli tarayıcı, proxy, parmak izi değiştirme, rastgele bekleme ya da sahte kullanıcı girdisi yok.
- Toplu veri çekme (scraping) yok; site API'leri ya da imzalı mobil API'ler kullanılmaz.
- Hesap otomasyonu yok: giriş yapılmaz, düğmelere tıklanmaz ("telefonu göster" dahil), form
  doldurulmaz, mesaj gönderilmez.

**Bağlantı yok.** Bu proje sahibinden.com, arabam.com, Türkiye Sigorta Birliği (TSB), Toyota, Renault ya
da başka herhangi bir site, kurum veya otomobil markasıyla bağlantılı değildir; onlar tarafından
desteklenmez ya da onaylanmaz. Marka ve site adları yalnız tanımlama amacıyla geçer ve sahiplerine
aittir.

**Tavsiye değildir.** Uygulamanın kararları (FIRSAT, ALINIR, ARA, ALINMAZ …), fiyat tahminleri, teklif
önerileri ve analizleri finansal tavsiye ya da satın alma tavsiyesi **değildir**. Değerleme sezgiseldir
ve hatalı olabilir. **Yapay zekâ çıktısı yanlış olabilir**; ekspertiz raporlarını, ekran görüntülerini
ya da ilan metnini yanlış okuyabilir. Bir aracı almadan önce kendin gör, bağımsız ekspertize götür ve
belgelerini kontrol et. Yazılım MIT lisansıyla "OLDUĞU GİBİ", hiçbir garanti olmadan sunulur
([LICENSE](LICENSE)).

**KVKK ve kişisel veriler.** Satıcı adları, telefon numaraları ve benzeri kişisel bilgiler ilan
alınırken atılır; şasi numaraları maskelenir; yalnız aracın fotoğrafları saklanır. Bütün veriler senin
bilgisayarında (ya da kendi sunucunda), veri klasöründe kalır. İlan verisi yalnız senin seçtiğin yapay
zekâ sağlayıcısına (analiz için) ve isteğe bağlı olarak kendi Telegram botuna gönderilir. Ekran
görüntülerinde ve fotoğraflarda görünen bilgiler (ör. bir telefon numarası) otomatik silinmez; bunları
paylaşırken dikkat et. Uygulamayla topladığın verilerin hukuka uygun işlenmesinden sen sorumlusun.

