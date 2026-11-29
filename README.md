# popcorn

Arkadaşlarla takılmalık küçük sesli oda: sesli sohbet, kamera, ekran yayını (sesli) ve yazılı sohbet.
Sunucu senin bilgisayarında çalışır, Cloudflare tüneliyle arkadaşlarına link verilir.

## Çalıştırma

1. Python 3.9+ kur.
2. Bağımlılıkları yükle:
   ```
   pip install -r requirements.txt
   ```
3. Başlat:
   ```
   python main.py
   ```
   Tarayıcın `http://localhost:3000` adresini açar. Davet linki panoya kopyalanır ve sağ üstteki **Davet linki** butonuyla tekrar kopyalanabilir.

İlk açılışta `cloudflared` yoksa program onu otomatik olarak [GitHub'dan](https://github.com/cloudflare/cloudflared/releases/latest) indirir ve programın yanına `cloudflared` (Windows'ta `cloudflared.exe`) adıyla kaydeder. Bu sadece bir kez olur (~40 MB), sonraki açılışlarda indirme yapılmaz. Klasöre yazılamazsa `~/.party` içine kaydeder. İndirme başarısız olursa dosyayı elle indirip programın yanına koyabilirsin.

> Oda sahibi programı çalıştıran kişidir: kendi bilgisayarında `localhost:3000` üzerinden girmelidir.


## Bilmen gerekenler

- Şifre yok: linke sahip olan herkes odaya girebilir. Linki sadece güvendiğin kişilere gönder. Program her açıldığında yeni bir link oluşur.
- Ses ve görüntü kişiler arasında doğrudan (P2P) gider, yayın yapan kişi izleyici sayısı kadar yükleme yapar. 720p30 çoğu bağlantıda rahattır.
- Ekran paylaşımı telefondan yapılamaz (tarayıcı kısıtı), ama izlenebilir.
- Yayın sesi için Chrome/Edge kullan ve paylaşım penceresinde "sistem sesini / sekme sesini paylaş" kutusunu işaretle.
- Bağlanamayan kişiler için kodda herkese açık ücretsiz bir TURN sunucusu tanımlı (`rtcConfig`), kendi TURN bilgilerini yazabilirsin.
- Oda ve mesajlar bellekte tutulur, program kapanınca silinir.