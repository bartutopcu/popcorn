# popcorn 🍿

Arkadaşlarla takılmalık sesli salon: sesli sohbet, kamera, ekran yayını (sesli) ve yazılı sohbet.
Sunucu senin bilgisayarında çalışır, Cloudflare tüneliyle arkadaşlarına link verilir.

## Çalıştırma

1. Python 3.9+ kur (Windows'ta python.org'dan kurarsan `tkinter` zaten gelir).
2. Bağımlılıkları yükle:
   ```
   pip install -r requirements.txt
   ```
3. Başlat:
   ```
   python main.py
   ```

Bir **popcorn penceresi** açılır (siyah cmd penceresi gerekmez):

- Durum: tünel hazırlanıyor / **Salon açık** / hata, ve salondaki kişi sayısı
- **Linki kopyala**: arkadaşlarına gönderilecek davet linki (hazır olunca kendiliğinden de kopyalanır)
- **Salona gir**: tarayıcında salonu açar
- **Salonu kapat**: sunucuyu ve cloudflared'i tamamen kapatır. Pencerenin X'i de aynı işi yapar.

Konsol modunda çalıştırmak istersen: `python main.py --nogui` (Ctrl+C ile kapanır).

İlk açılışta `cloudflared` yoksa program onu [GitHub'dan](https://github.com/cloudflare/cloudflared/releases/latest) otomatik indirir ve programın yanına kaydeder (~40 MB, bir kez). Klasöre yazılamazsa `~/.popcorn` içine kaydeder.

> Salon sahibi (👑) programı çalıştıran kişidir: kendi bilgisayarında açılan `localhost:3000` üzerinden girmelisin.

## Exe yapma (Windows)

```
pip install pyinstaller
pyinstaller --onefile --noconsole --name popcorn --add-data "public;public" main.py
```
`--noconsole` siyah pencereyi gizler, sadece popcorn penceresi görünür.

## cloudflared arkada çalışmaya devam ediyorsa

Eski sürümlerde cmd penceresini kapatınca cloudflared arkada kalabiliyordu. Bu sürümde popcorn kapanınca cloudflared da kapanır; çökme olsa bile bir sonraki açılışta temizlenir.
Eski sürümden kalan varsa bir kez kapat: cmd'ye `taskkill /F /IM cloudflared.exe` yaz (ya da Görev Yöneticisi'nden `cloudflared.exe`'yi sonlandır).

## Bilmen gerekenler

- Şifre yok: linke sahip olan herkes salona girebilir. Linki sadece güvendiğin kişilere gönder. Program her açıldığında yeni bir link oluşur.
- Ses ve görüntü kişiler arasında doğrudan (P2P) gider, yayın yapan kişi izleyici sayısı kadar yükleme yapar. 720p30 çoğu bağlantıda rahattır.
- Ekran paylaşımı telefondan yapılamaz (tarayıcı kısıtı), ama izlenebilir.
- Yayın sesi için Chrome/Edge kullan ve paylaşım penceresinde "sistem sesini / sekme sesini paylaş" kutusunu işaretle.
- Bağlanamayan kişiler için kodda herkese açık ücretsiz bir TURN sunucusu tanımlı (`rtcConfig`), kendi TURN bilgilerini yazabilirsin.
- Salon ve mesajlar bellekte tutulur, program kapanınca silinir.
