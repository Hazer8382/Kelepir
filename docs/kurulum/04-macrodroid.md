# MacroDroid: telefon bildirimi → e-posta

sahibinden / arabam uygulamasından bildirim gelince MacroDroid onu yeni Gmail'e e-posta olarak yollar. Panel açıksa uygulama 1–5 dk içinde görür; PC kapalıysa posta bekler.

## Makro (15 dk)
Menü adları İngilizce yazıldı; telefon Türkçe ise karşılığını seç.
1. Play Store'dan **MacroDroid**'i kur (ücretsiz sürüm yeter).
2. **Add Macro** → **Trigger** → `Notification` ara → **Notification** → **Notification Received**.
   - **Select Application(s):** yalnız **sahibinden** ve **arabam.com**.
   - İçerik: **Any** (varsayılan). **Ignore ongoing notifications** ✓.
   - Bildirim erişimi isterse **izin ver**.
3. **Action** → `Send Email` ara → **Send Email**.
   - Gönderim: **Gmail Account** → telefondaki **kendi** Google hesabın; izin isterse onayla.
   - **To:** yeni Gmail adresin.
   - **Subject:** `[PUSH] {not_app_name}`
   - **Message:** iki satır:
     ```
     {not_title}
     {notification}
     ```
4. Makroya ad ver (`Kelepir push`) → kaydet.

- `{…}` kodlarını yaz ya da kutunun yanındaki **…** menüsünden seç: *Notification app name / title / text*.
- Konu `[PUSH]` ile başlasın; uygulama postayı buradan tanır.
- Neden kendi hesabın: Gmail, bir hesabın kendine yolladığı postayı çoğu zaman yalnız "Gönderilmiş"e koyar; uygulama Gelen Kutusu'nu okur.
- Google izni ilk gönderimde bildirimle de gelebilir → onayla.
- Gmail Account olmazsa: **SMTP Server** → `smtp.gmail.com`, port 587 + StartTLS; kullanıcı: kendi Gmail adresin; şifre: o hesabın uygulama şifresi (`03-eposta.md` gibi oluştur) (kontrol et: alan adları).

## Telefon ayarları (yapmazsan birkaç saat sonra durur)
- **Pil:** Ayarlar > Uygulamalar > MacroDroid > Pil > **Kısıtlanmamış** (bazı telefonlarda **Sınırsız**).
- **Samsung:** Pil > **Arka plan kullanım sınırları** → MacroDroid'i "uyumayan uygulamalar" listesine ekle.
- **Xiaomi:** MacroDroid > **Otomatik başlatma** açık; **Pil tasarrufu > Kısıtlama yok**; son uygulamalar ekranında kilitle.
- MacroDroid'in kendi bildirimlerini kapatma.

## Test (5 dk)
1. Makroda **Send Email** eylemine uzun bas → **Test actions** (kontrol et) → yeni Gmail'e `[PUSH]` konulu posta gelmeli; içi boş olabilir.
2. Gerçek bir bildirim gelince yeni Gmail'de `[PUSH] sahibinden` gibi bir posta görünmeli.

## Bilmen gerekenler
- Push metni kısa olabilir (ör. "3 yeni ilan"); hasar ve ekspertiz yazmaz. Tam analiz için ilanın ekran görüntüsünü / PDF'sini gönder.
- Telefon kapalı ya da internetsizse e-posta gecikir.
