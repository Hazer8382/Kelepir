# E-posta: uygulama için ayrı Gmail hesabı

Uygulama ilan e-postalarını bu posta kutusundan okur (IMAP). Kişisel posta kutunuza erişmez.

## 1. Gmail hesabı ve uygulama şifresi (15 dk)
1. Yalnızca bu iş için yeni bir Google hesabı açın (`<yeni-adres>@gmail.com`).
2. myaccount.google.com/security → **2 Adımlı Doğrulama**'yı açın (telefonla).
3. myaccount.google.com/apppasswords → ad: `kelepir-pc` → **Oluştur** → 16 harfli şifreyi kopyalayın (bir daha gösterilmez).
4. IMAP ayarını değiştirmeyin: Gmail'de Ocak 2025'ten beri her zaman açıktır.

- Seçenek görünmüyorsa 2 Adımlı Doğrulama yalnızca güvenlik anahtarıyla kurulmuş, Gelişmiş Koruma açık ya da hesap bir iş/okul hesabı olabilir → **B planı**.
- Google şifrenizi değiştirirseniz uygulama şifresi iptal olur; yeni bir uygulama şifresi oluşturun.

## 2. Bilgilerin uygulamaya girilmesi (5 dk)
1. Paneli bir kez başlatın (`data\secrets.yaml` oluşur).
2. `data\secrets.yaml` → `imap:` altına `user:` (yeni adres) ve `app_password:` (boşluksuz şifre) değerlerini yazın.
3. Panel > **Ayarlar** > Kaynaklar > **imap** > **Aç** → paneli yeniden başlatın.
- Bu bilgileri panel > **Ayarlar** > **E-posta** bölümünden de girebilirsiniz. Şifreyi hiçbir zaman bir sohbete (Claude, Telegram) yazmayın.

## 3. İlan e-postalarının buraya yönlendirilmesi
**Kişisel posta kutunuz Gmail ise:**
1. ⚙ > **Tüm ayarları görüntüleyin** > **Yönlendirme ve POP/IMAP** > **Yönlendirme adresi ekle** → yeni adres. Yeni Gmail hesabına gelen doğrulama bağlantısına tıklayın.
2. "Gelen postanın bir kopyasını şu adrese yönlendir" seçeneğini **seçmeyin** (aksi hâlde tüm postalar yönlendirilir).
3. Arama kutusuna `from:(sahibinden.com OR arabam.com)` yazın → kutudaki **Arama seçeneklerini göster** simgesi → **Filtre oluştur** → **Yönlendir** ✓ → yeni adres → **Filtre oluştur**.

**iCloud kullanıyorsanız:** icloud.com/mail > ⚙ > **Ayarlar** > **Kurallar** > **Ekle** → İleti: gönderen `sahibinden.com` içerir; Eylem: yeni adrese yönlendir → **Ekle** (kontrol edin: seçenek adları). Aynı işlemi `arabam.com` için de yapın. Kural 15 dk içinde devreye girer.

**Yönlendirme yapılamıyorsa:** sahibinden/arabam hesabınızın e-posta adresini yeni Gmail adresi olarak değiştirin (giriş e-postanız da değişebilir; kontrol edin).

## 4. Postaların spam klasörüne düşmesinin önlenmesi (yeni Gmail hesabında)
Arama kutusuna `from:(sahibinden.com OR arabam.com) OR subject:PUSH` yazın → **Arama seçeneklerini göster** → **Filtre oluştur** → **"… Spam'e gönderme"** (Never send it to Spam) ✓ → **Filtre oluştur**.

## B planı (uygulama şifresi alınamıyorsa)
iCloud Mail (iki faktörlü doğrulama gerekir): account.apple.com > **Sign-In and Security** > **App-Specific Passwords**. `config\settings.yaml` > `sources:` > `imap:` > `host: imap.mail.me.com` (port 993). Kullanıcı adı: önce @ işaretinden önceki kısmı deneyin, olmazsa tam adresi kullanın.
