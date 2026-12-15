# Kelime Botu

Discord'da kelime zinciri oyunu botu. Render (free) üzerinde çalışır;
uyku moduna girmemesi için bir ping servisi (örn. UptimeRobot, 5 dk
aralıkla ve en az 60 saniye timeout ile) `https://<servis>/` adresini
döngüde tutar.

## Skorlar kalıcı mı?

Render'ın dosya sistemi geçicidir; bot yeniden başlayınca yerel dosyalar
silinir. Bu yüzden skorlar ve ayarlanan oyun kanalı, sunucudaki
**#kelime-bot-veri** kanalında mesaj olarak saklanır:

- Bot açılışta bu kanaldaki veriyi yükler, skor değiştikçe (debounce ile)
  günceller.
- **Bu kanalı ve mesajlarını silmeyin/düzenlemeyin** — silinirse skorlar
  o sunucu için sıfırlanır.
- Botun `Manage Channels` yetkisi yoksa kanal oluşturulamaz ve bot yerel
  `data/scores.json` dosyasına düşer (yeniden başlatmada sıfırlanır).
  Kanalın oluştuğunu ve "Skor verisi kaydedildi" loglarını kontrol edin.

## Çalıştırma

Render Environment kısmına `DISCORD_TOKEN` (isteğe bağlı `GUILD_ID`)
tanımlanır. Başlangıç komutu: `python main.py`
