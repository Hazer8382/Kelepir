# MacroDroid: telefon bildirimi → e-posta

sahibinden / arabam uygulamasından bildirim geldiğinde MacroDroid bu bildirimi yeni Gmail adresine e-posta olarak gönderir. Panel açıksa uygulama e-postayı 1–5 dk içinde görür; bilgisayar kapalıysa posta kutuda bekler.

## Makro (15 dk)
Menü adları İngilizce olarak yazılmıştır; telefonunuz Türkçe ise karşılıklarını seçin.
1. Play Store'dan **MacroDroid** uygulamasını kurun (ücretsiz sürüm yeterlidir).
2. **Add Macro** → **Trigger** → `Notification` araması → **Notification** → **Notification Received**.
   - **Select Application(s):** yalnızca **sahibinden** ve **arabam.com**.
   - İçerik: **Any** (varsayılan). **Ignore ongoing notifications** ✓.
   - Uygulama bildirim erişimi isterse **izin verin**.
3. **Action** → `Send Email` araması → **Send Email**.
   - Gönderim: **Gmail Account** → telefondaki **kendi** Google hesabınız; izin isterse onaylayın.
   - **To:** yeni Gmail adresiniz.
   - **Subject:** `[PUSH] {not_app_name}`
   - **Message:** iki satır:
     ```
     {not_title}
     {notification}
     ```
4. Makroya bir ad verin (`Kelepir push`) → kaydedin.

- `{…}` kodlarını elle yazabilir ya da kutunun yanındaki **…** menüsünden seçebilirsiniz: *Notification app name / title / text*.
- Konu `[PUSH]` ile başlamalıdır; uygulama postayı bu etiketten tanır.
- Kendi hesabınızın kullanılmasının nedeni: Gmail, bir hesabın kendisine gönderdiği postayı çoğu zaman yalnızca "Gönderilmiş" klasörüne koyar; uygulama ise Gelen Kutusu'nu okur.
- Google izni ilk gönderimde bildirim olarak da gelebilir → onaylayın.
- Gmail Account çalışmazsa: **SMTP Server** → `smtp.gmail.com`, port 587 + StartTLS; kullanıcı: kendi Gmail adresiniz; şifre: o hesabın uygulama şifresi (`03-eposta.md`'deki gibi oluşturun) (kontrol edin: alan adları).

## Telefon ayarları (yapılmazsa makro birkaç saat sonra durur)
- **Pil:** Ayarlar > Uygulamalar > MacroDroid > Pil > **Kısıtlanmamış** (bazı telefonlarda **Sınırsız**).
- **Samsung:** Pil > **Arka plan kullanım sınırları** → MacroDroid'i "uyumayan uygulamalar" listesine ekleyin.
- **Xiaomi:** MacroDroid > **Otomatik başlatma** açık; **Pil tasarrufu > Kısıtlama yok**; son uygulamalar ekranında uygulamayı kilitleyin.
- MacroDroid'in kendi bildirimlerini kapatmayın.

## Test (5 dk)
1. Makrodaki **Send Email** eylemine uzun basın → **Test actions** (kontrol edin) → yeni Gmail hesabına `[PUSH]` konulu bir posta gelmelidir; içeriği boş olabilir.
2. Gerçek bir bildirim geldiğinde yeni Gmail hesabında `[PUSH] sahibinden` gibi bir posta görünmelidir.

## Bilinmesi gerekenler
- Bildirim metni kısa olabilir (ör. "3 yeni ilan"); hasar ve ekspertiz bilgisi içermez. Tam analiz için ilanın ekran görüntüsünü / PDF'sini gönderin.
- Telefon kapalıysa ya da internet bağlantısı yoksa e-posta gecikir.
