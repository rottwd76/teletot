# TotoRadar v1 — Kişisel Futbol & Spor Toto PWA Uygulaması (0 TL)

Samsung Galaxy S25 (ve tüm Android cihazlar) için koyu temalı, minimalist, sıfır maliyetli kişisel analiz uygulaması.

## 5 Dakikada Kurulum (Hiç Şifre Paylaşmadan)

1. **GitHub'da yeni depo (repository) aç:**
   - [github.com/new](https://github.com/new) adresine gir, depo adına `totoradar` yaz.
   - Görünürlük: GitHub Pages ücretsiz katmanında kullanmak için **Public** seç (API anahtarın kodda değil, yalnızca gizli *Secrets* alanında duracağı için kimse göremez).
2. **Bu klasördeki tüm dosyaları yükle:**
   - Açtığın depoda **uploading an existing file** bağlantısına tıkla.
   - `toto-radar-v1` içindeki `.github`, `docs`, `scripts` klasörlerini ve `README.md` dosyasını sürükleyip bırak, **Commit changes** de.
3. **The Odds API anahtarını gizli olarak ekle:**
   - Depoda **Settings → Secrets and variables → Actions → New repository secret** yolunu izle.
   - Name: `ODDS_API_KEY`
   - Secret: Kendi The Odds API anahtarını yapıştır ve kaydet.
4. **İlk canlı veri çekimini başlat:**
   - **Actions** sekmesine gir → sol menüden **TotoRadar Veri Güncelleme** → **Run workflow** butonuna bas.
   - 20–30 saniye içinde 8 lig + 3 Avrupa kupasının keskin marjsız oranları ve hava durumu otomatik güncellenir.
5. **Uygulamayı S25'e kur (GitHub Pages + PWA):**
   - **Settings → Pages** → Source: **Deploy from a branch** → Branch: `main`, klasör: `/docs` → **Save**.
   - 1 dakika sonra üstte çıkan `https://<kullanici-adin>.github.io/totoradar/` linkini S25'te **Chrome** ile aç.
   - Sağ üst menüden **Ana ekrana ekle / Uygulamayı yükle** de — TotoRadar ikonlu, tam ekran native uygulama gibi telefonuna kurulur.

## Aylık Kredi Güvenliği
- Otomasyon her gün TSİ 12:00'de ve Cuma–Pazar TSİ 19:00'da çalışır.
- Her lig `regions=eu&markets=h2h` ile yalnızca **1 kredi** harcar (aylık ~320–380 kredi, 500 kredi limitinin altında).
- Uygulamanın **Sistem** sekmesinden kalan aylık kredini her zaman görebilirsin.
