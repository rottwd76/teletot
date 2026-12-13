# AGENTS.md — TotoRadar v5.2 Devir & Mimari Dokümanı

---

## 1. Proje Özeti ve Hedef

- **Uygulama Adı:** TotoRadar
- **Güncel Sürüm:** `v5.2` (Aralık 2026)
- **Canlı URL:** `https://rottwd76.github.io/teletot/`
- **GitHub Deposu:** `rottwd76/teletot` (Public repo, GitHub Pages `/docs` klasöründen yayın yapıyor)
- **Hedef Cihaz:** Samsung Galaxy S25 (Android, Chrome PWA — *Quiet Porcelain* düşük parlaklıklı açık palet)
- **Bütçe Kısıtı:** **0 TL** (sunucu yok, ücretli API yok; GitHub Pages + GitHub Actions + 500 kredi/ay The Odds API ücretsiz katmanı)

---

## 2. Kesin Kullanıcı Kuralları (Asla Bozma)

1. **Sürüm Numarası Zorunluluğu:** Her yeni güncellemede `APP_VERSION`, `<title>`, `.hdr-meta`, `docs/sw.js` `CACHE` adı ve `fetch_and_analyze.py` `meta.version` değerini senkron artır (`test_engines.py` otomatik doğrular).
2. **Başlayan Maçları Anında Silme (Strict Kickoff Purge):** `commence_time <= now` olan hiçbir maç gösterilmez; Spor Toto bülteni ilk maçın başlamasıyla kapanır.
3. **The Odds API 500 Kredi Koruması:**
   - Daima `regions=eu&markets=h2h&oddsFormat=decimal` (lig başı 1 kredi).
   - `update_data.yml` günde 1 kez (12:00 TSİ) + Cuma/Cumartesi 19:00 TSİ çalışır (~440 kredi/ay, `<= 22` kredi otomatik tampon korumalı).
   - `bulletin_sync.yml` her 2 saatte bir `--refresh-free` ile **0 API kredisi** harcayarak yeni açılan Spor Toto bültenini, Hedef15 yüzdelerini, ESPN dinlenme/son-10/0-kredili oranları, sakatlıkları ve 80-160-320 Rehberi anında günceller.
4. **Sadece 5 Hatasız & Sağlam Veri Sütunu:**
   - Son 10 maç karnesi (`last10` + iç/dış 5 ayrımı)
   - Sakatlıklar & cezalılar (`Cezalı` / `Kesin Yok` / `Şüpheli`, ilk 11 maç sayısına göre sıralı ve tekilleştirilmiş)
   - Dinlenme aralığı (ESPN — oynanmış + canlı/aynı gün + arada planlı ertelenmemiş TÜM maçlar dahil, sahte uzun dinlenme korumalı)
   - Oyun stilleri (6 metrik + arketip)
   - Üretilen & concede edilen xG'nin atılan ve yenilen golle kıyası (`xg_compare`)
5. **Arayüz Kuralları:**
   - Alt menü 4 sekme: `Maçlar` · `Spor Toto` · `Rehber` · `Sistem` (**Kupon sekmesi kaldırıldı**).
   - Maç listelerinde oran/olasılık gösterilmez; **maça tıklandığında** detay ekranında gösterilir.
   - `Spor Toto` sekmesinde seçilen tercihleri değerlendiren **Seçim Değerlendirme Motoru** (Monte Carlo sapma bandı, beraberlik dengesi radarı, kırılgan tekler ve 1-tıkla uygulanabilen akıllı takas önerileri) çalışır.
   - `Rehber` sekmesi **80 TL (8 kolon) · 160 TL (16 kolon) · 320 TL (32 kolon)** olarak çalışır, gerçekçi 5+ maç X kapsaması (akıllı Tek X + 1X/X2) kurar ve tüm olasılıkları ± sapma bandıyla (P10–Medyan–P90) sunar.
6. **Dil & Saat Dilimi:** Türkçe ve `Europe/Istanbul` (TSİ, UTC+3). 11 lig ayrı filtrelenir.
