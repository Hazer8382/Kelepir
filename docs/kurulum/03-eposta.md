# E-posta: uygulamaya ayrı Gmail

Uygulama ilan e-postalarını bu kutudan okur (IMAP). Kişisel kutuna dokunmaz.

## 1. Gmail ve uygulama şifresi (15 dk)
1. Yeni bir Google hesabı aç (`<yeni-adres>@gmail.com`), yalnız bu iş için.
2. myaccount.google.com/security → **2 Adımlı Doğrulama**'yı aç (telefonla).
3. myaccount.google.com/apppasswords → ad: `kelepir-pc` → **Oluştur** → 16 harfli şifreyi kopyala (bir daha gösterilmez).
4. IMAP'e dokunma: Gmail'de Ocak 2025'ten beri hep açık.

- Seçenek yoksa: 2 Adımlı Doğrulama yalnız güvenlik anahtarıyla kurulu, Gelişmiş Koruma açık ya da iş/okul hesabı olabilir → **B planı**.
- Google şifreni değiştirirsen uygulama şifresi iptal olur; yenisini oluştur.

## 2. Uygulamaya gir (5 dk)
1. Paneli bir kez başlat (`data\secrets.yaml` oluşur).
2. `data\secrets.yaml` → `imap:` altında `user:` (yeni adres) ve `app_password:` (boşluksuz şifre).
3. Panel > **Ayarlar** > Kaynaklar > **imap** > **Aç** → paneli yeniden başlat.
- Panel > **Ayarlar** > **E-posta** bölümünden de girebilirsin. Şifreyi asla sohbete (Claude, Telegram) yazma.

## 3. İlan e-postalarını buraya yönlendir
**Kişisel kutun Gmail ise:**
1. ⚙ > **Tüm ayarları görüntüleyin** > **Yönlendirme ve POP/IMAP** > **Yönlendirme adresi ekle** → yeni adres. Yeni Gmail'e gelen doğrulama bağlantısını tıkla.
2. "Gelen postanın bir kopyasını şu adrese yönlendir"i **seçme** (yoksa her şey gider).
3. Arama kutusuna `from:(sahibinden.com OR arabam.com)` yaz → kutudaki **Arama seçeneklerini göster** simgesi → **Filtre oluştur** → **Yönlendir** ✓ → yeni adres → **Filtre oluştur**.

**iCloud ise:** icloud.com/mail > ⚙ > **Ayarlar** > **Kurallar** > **Ekle** → İleti: gönderen `sahibinden.com` içerir; Eylem: yeni adrese yönlendir → **Ekle** (kontrol et: seçenek adları). `arabam.com` için de yap. Kural 15 dk içinde devreye girer.

**Yönlendiremiyorsan:** sahibinden/arabam hesap e-postasını yeni Gmail yap (giriş e-postan da değişebilir; kontrol et).

## 4. Spam'e düşmesin (yeni Gmail'de)
Arama kutusuna `from:(sahibinden.com OR arabam.com) OR subject:PUSH` → **Arama seçeneklerini göster** → **Filtre oluştur** → **"… Spam'e gönderme"** (Never send it to Spam) ✓ → **Filtre oluştur**.

## B planı (uygulama şifresi yoksa)
iCloud Mail (iki faktörlü doğrulama gerekir): account.apple.com > **Sign-In and Security** > **App-Specific Passwords**. `config\settings.yaml` > `sources:` > `imap:` > `host: imap.mail.me.com` (port 993). Kullanıcı adı: önce @'ten önceki kısım, olmazsa tam adres.
