# AGENTS.md — TotoRadar (Antigravity / Gemini 4 Carbon Devir Dosyası)

> **Kullanım:** Bu dosyayı doğrudan `rottwd76/teletot` deposunun kök dizinine `AGENTS.md` olarak koyabilir veya Google Antigravity'deki ilk sohbete ekleyerek projeye sıfır bağlam kaybıyla devam edebilirsin.

---

## 1. Proje Özeti ve Hedef

- **Uygulama Adı:** TotoRadar
- **Güncel Sürüm:** `v4.0` (Aralık 2026 itibarıyla)
- **Canlı URL:** `https://rottwd76.github.io/teletot/`
- **GitHub Deposu:** `rottwd76/teletot` (Public repo, GitHub Pages `/docs` klasöründen yayın yapıyor)
- **Hedef Cihaz:** Samsung Galaxy S25 (Android, Chrome PWA — ana ekrana ekli)
- **Bütçe Kısıtı:** **Kesinlikle 0 TL** (sunucu yok, ücretli API yok; tamamen GitHub Pages + GitHub Actions + ücretsiz veri kaynakları)
- **Amaç:** Türkiye **Spor Toto** (15 maçlık bülten) ve 11 büyük lig/Avrupa kupası için keskin bahis olasılıkları, halk yığılması / değer (Edge) analizi, taktiksel xG & oyun stili, sezonluk Alt/Üst + benzer rakip gol ilişkisi, sakat/cezalı, 6 yıllık H2H, ESPN canlı takvim/dinlenme ve düz yazı **Kupon Rehberi** sunan kişisel analiz PWA'sı.

---

## 2. Kesin Kullanıcı Kuralları ve Kısıtları (Asla Bozma)

1. **Sürüm Numarası Zorunluluğu:** Her yeni güncellemede görünür sürüm numarasını (`APP_VERSION`, `<title>`, `.hdr-meta`, `docs/sw.js` `CACHE` adı, `fetch_and_analyze.py` `meta.version`) mutlaka bir artır (`v3.8` → `v3.9` → `v4.0`...), böylece kullanıcı S25'te yeni sürümün yayına geçtiğini anında görebilsin.
2. **Başlayan Maçları Anında Silme (Strict Kickoff Purge):** `commence_time <= now` olan hiçbir maç ne `latest.json`'da ne de arayüzde gösterilmemelidir. Hem backend (`fetch_and_analyze.py`) hem frontend (`purgeStartedMatches()`, her 30 saniyede bir çalışan timer) başlamış maçları anında siler.
3. **The Odds API Kredi Koruması (500 Kredi / Ay):**
   - GitHub Actions secret adı: `ODDS_API_KEY`.
   - API çağrısı **daima** `regions=eu&markets=h2h&oddsFormat=decimal` (lig başı **1 kredi**) kalmalıdır. Ekstra market (`totals`, `spreads`) veya ekstra bölge ekleme — aylık 500 kredi limitini aşar.
   - Kalan kredi bilgisi `x-requests-remaining` başlığından okunup `meta.odds_credits_remaining` içine yazılır ve **Sistem** sekmesinde gösterilir.
4. **Dil ve Saat Dilimi:** Arayüz, açıklamalar ve tüm tarih/saat gösterimleri **Türkçe** ve **`Europe/Istanbul` (TSİ, UTC+3)** olmalıdır.
5. **Lig Filtreleri Ayrı Olmalı:** 11 lig/kupa hiçbir zaman "5 Büyük Lig" veya "Avrupa" diye tek çatı altında toplanmaz; her biri ayrı filtrelenir:
   - Süper Lig (`soccer_turkey_super_league`)
   - Premier Lig (`soccer_epl`)
   - La Liga (`soccer_spain_la_liga`)
   - Serie A (`soccer_italy_serie_a`)
   - Bundesliga (`soccer_germany_bundesliga`)
   - Ligue 1 (`soccer_france_ligue_one`)
   - Hollanda / Eredivisie (`soccer_netherlands_eredivisie`)
   - Portekiz / Primeira Liga (`soccer_portugal_primeira_liga`)
   - UCL (`soccer_uefa_champs_league`), UEL (`soccer_uefa_europa_league`), UECL (`soccer_uefa_europa_conference_league`)
   - Ek: Spor Toto kupa maçları (`sportoto_cup`: DFB-Pokal, Coppa Italia vb.)
6. **Gizlilik / Güvenlik:** Sohbete veya koda asla API anahtarı/şifre yazma; `ODDS_API_KEY` yalnızca GitHub Actions Secrets üzerinden okunur.

---

## 3. Depo Klasör Yapısı ve Dosya Haritası

```text
rottwd76/teletot/
├── .github/workflows/update_data.yml # GitHub Actions zamanlayıcı + manuel Run workflow + regresyon testi
├── scripts/
│   ├── fetch_and_analyze.py       # Ana orkestratör (latest.json, history_odds.json & yerel xG/H2H önbellek koruması)
│   ├── tactical_engine.py         # Understat xG + Football-Data CSV (form, 6 stil, residual, Gol Alt/Üst + benzer rakip gol z-testi, 2. lig havuzu)
│   ├── faz3_engine.py             # 6 yıllık Time-Decay & Rejim filtreli H2H, Hakem Z-Score, RPS & Brier geri-testi
│   ├── sportoto_scraper.py        # Çok kaynaklı Spor Toto bülteni + aktif hafta koruması + Hedef15 halk yüzdeleri
│   ├── espn_engine.py             # ESPN aylık canlı takvim (dinlenme günü & 14G yük) + resmî logolar + 0 kredili kupa oranları
│   ├── injuries_scraper.py        # SportsGambler sakat & cezalı listesi
│   └── test_engines.py            # 13 çevrimdışı birim & regresyon testi (unittest, sıfır bağımlılık)
└── docs/                          # GitHub Pages kök dizini
    ├── index.html                 # Tek dosyalı PWA (Koyu Lacivert UI + Sol Menü + Kupon Rehberi + Detay + Kupon + Sistem)
    ├── sw.js                      # Network-first Service Worker (CACHE = "totoradar-v4-0")
    ├── manifest.json              # PWA manifest
    ├── icon-192.png / icon-512.png
    └── data/
        ├── latest.json            # Backend tarafından üretilen canlı veri
        ├── history_odds.json      # Açılış -> kapanış oran hareketi hafızası
        ├── sportoto_bulletin.json # Güncel bülten yerel yedeği (şu an 20. Hafta, 4–7 Aralık 2026)
        ├── sportoto_public.json   # (Opsiyonel) manuel halk yüzdesi override dosyası
        └── injuries.json          # (Opsiyonel) manuel sakatlık override dosyası
```

---

## 4. Backend Modülleri ve Veri Kaynakları (Detaylı)

### 4.1 `scripts/fetch_and_analyze.py`
- **Lookahead penceresi:** `now_utc` ile `now_utc + 10 gün` arasındaki maçlar.
- **Ana akış (`main()`):**
  1. `fetch_sportoto_bulletin(BULLETIN_PATH)` ile güncel 15 maçlık Spor Toto bültenini ve kaynak durum metnini (`st_status`) çeker.
  2. 8 yerel lig için `build_league_profiles`, `build_faz3_league_data` ve `fetch_league_injuries` çalıştırır.
  3. `build_secondary_profiles(now_utc)` ile 4 alt ligin (`D2`, `I2`, `E1`, `SP2` — 0 kredi) taktik profillerini kupa/yeni çıkan takımlar için havuza ekler.
  4. `build_espn_data(now_utc)` ile 20 organizasyondan resmi takım logolarını ve son 21 günün tamamlanan maç tarihlerini çeker.
  5. 11 lig için The Odds API'den oranları çeker → `extract_sharp_odds()` (öncelik Pinnacle, yoksa EU medyan) → `devig_1x2()` (marj temizleme) → `history_odds.json` ile açılış/kapanış farkı (`delta_pp`) → Open-Meteo hava durumu → `match_sportoto_entry()` (±72 saat korumalı).
  6. The Odds API'de henüz bulunmayan (veya kupa olan) Spor Toto maçları için `detect_league_for_unmatched()` ile gerçek ligi bulur (lig maçını asla "Kupa" diye etiketlemez!), `build_tactical_block()`, `compute_h2h_any_league()`, hava durumu ve `estimate_probs_from_tactical()` (Poisson xG ön tahmini) ile tam veri ekleyip `latest.json`'a yazar.
  7. Başlayan maçları `history_odds.json`'dan da temizler.

### 4.2 `scripts/tactical_engine.py`
- **Kaynaklar:** `understat.com/league/{slug}/{2026|2025}` (5 büyük lig gerçek `npxG`, `npxGA`, `PPDA`, `field_tilt`) + `football-data.co.uk/mmz4281/{2627|2526}/{code}.csv` (8 ana lig + 4 alt lig). Tüm isteklerde `CHROME_HEADERS` + `ssl._create_unverified_context()`.
- **Takım Eşleştirme (`_norm`, `match_team_key`, `TEAM_ALIASES`, `FORBIDDEN_PAIRS`):**
  - Önce kesin eşleşme arar; yoksa `>= 0.80` benzerlik ve `>= 0.72` uzunluk oranı şartıyla alt-metin bonusu verir.
  - `FORBIDDEN_PAIRS` ile derbi/şehir çiftlerinin çapraz eşleşmesini engeller (`inter`↔`acmilan`, `manchestercity`↔`manchesterunited`, `realmadrid`↔`atleticomadrid`, `borussiadortmund`↔`borussiamonchengladbach`, `lyon`↔`marseille`, `parissaintgermain`↔`parisfc`, vb.).
- **Üretilen Metrikler:**
  - `form_all`, `form_h`, `form_a`, `rank`, `pts`, `npxg_pg`, `npxga_pg`, `luck_goals`
  - **6 Somut Oyun Stili (0–100):** `pres`, `kontrol`, `direkt`, `gecis`, `blok`, `durantop` + `archetype` (*Yüksek Pres & Set*, *Alçak Blok & Geçiş*, *Direkt & Fiziksel*, *Dengeli Hibrit*)
  - **Stil Eşleşmesi Artık Analizi (`arch_residuals`):** Rakibin oyun arketipine karşı temel güç farkının üstünde/altında puan performansı.
  - **Sezonluk Gol Alt / Üst (`goals_ou`):** `avg_total`, `avg_gf`, `avg_ga`, `o15_pct`, `o25_pct`, `o25_h_pct`, `o25_a_pct`, `o35_pct`, `btts_pct`.
  - **Benzer Rakiplere Karşı Gol İlişkisi (`arch_goal_rel`):** Rakibin oyun stiline karşı maçlardaki gol ortalaması vs takımın sezon ortalaması; `n >= 3`, `|delta_g| >= 0.45`, `|z| >= 1.35` ise *"Anlamlı Üst/Alt eğilimi"*, değilse *"Anlamlı sapma yok"*.
  - `rest_days` ve `matches_14d` burada bilinçli olarak `None` bırakılır (gecikmeli CSV'den alınmaz, ESPN doldurur).

### 4.3 `scripts/espn_engine.py`
- **Kaynaklar:** `site.api.espn.com/apis/site/v2/sports/soccer/{slug}/teams` (12 lig) ve `/scoreboard?dates={start}-{end}` (20 organizasyon: 8 ana lig + 4 alt lig + UCL/UEL/UECL + DFB-Pokal, Coppa Italia, FA Cup, Carabao Cup, Copa del Rey).
- `ThreadPoolExecutor(max_workers=6)` ile paralel çeker.
- **`lookup_espn_logo()`:** Elle yazılmış tahmini ID yerine ESPN'in resmi logo URL'sini döndürür.
- **`compute_espn_rest()`:** Yaklaşan maçın `commence_time`'ından ESPN'deki son tamamlanmış resmi maç saatini çıkararak gerçek dinlenme günü ve 14 günlük maç sayısını hesaplar.

### 4.4 `scripts/sportoto_scraper.py`
- **Çok kaynaklı öncelik sırası:**
  1. `https://www.sportoto.gov.tr/spor-toto-listeler` (resmî 15 maçlık tablo)
  2. `https://masteranaliz.com/spor-toto-programi` (ABD GitHub Actions runner'larından erişilebilen canlı ayna + lig başlığı ayrıştırıcı)
  3. `docs/data/sportoto_bulletin.json` (tüm canlı kaynaklar başarısız olursa yerel yedek)
  4. `https://www.sportotohedef15.com/` (Nesine/Bilyoner/Misli ortalama oynanma yüzdeleri eşleştirilir; bülten yoksa son çare olarak kullanılır)
- `meta.sportoto_status` alanında hangi kaynağın çalıştığını veya hatasını raporlar.

### 4.5 `scripts/faz3_engine.py` & `scripts/injuries_scraper.py`
- **`faz3_engine.py`:** Son 6 sezon (`2627`..`2122`) Football-Data CSV tarar → üstel zaman ağırlıklı ($\lambda = 0.35$/yıl) ve rejim değişimi filtreli H2H (`compute_h2h_for_match`, `compute_h2h_any_league`), Hakem Z-Score anomalileri, güncel sezon için Piyasa vs Model **RPS & Brier** geri-testi.
- **`injuries_scraper.py`:** `sportsgambler.com/injuries/football/{slug}/` sayfalarından takım bazlı `Kesin Yok` / `Şüpheli` sakatlıkları çeker.

---

## 5. Frontend (`docs/index.html` — v4.0)

- **Tasarım Sistemi:**
  - Koyu Lacivert arka plan (`--bg: #0A1222`, `--card: #13203A`, `--drawer: #0C1528`), parlamayan mat kırık beyaz metin (`--ink: #D8E2F0`, `--ink-2: #A6B6CE`), sakin buz mavisi vurgu (`--accent: #6E9EEB`), yeşil/amber/mercan sinyal renkleri.
  - Yazı tipi: `Inter` + sayısal değerlerde `IBM Plex Mono`.
- **Navigasyon:**
  - **Sol açılır menü (`☰`):** En üstte **Spor Toto Bülteni** ve **Kupon Rehberi (Düz Yazı)**, altında dinamik **Günlere Göre** (TSİ) ve **Liglere Göre** filtreler.
  - **Alt menü (5 sekme):** `Maçlar` · `Spor Toto` · `Rehber` · `Kupon (N)` · `Sistem`.
- **Zaman Kümelemesi:** Aynı gün içinde başlama saatleri ≤ 2,5 saat aralıklı maçlar geniş kutucuklarda (`.cluster-box`) net saat rozetleriyle gruplanır.
- **Kupon Rehberi (`view-guide` / `renderGuide()`):**
  - Sadece bu sekme için rahat okunur düz yazı düzeni (`14.5px`, `line-height: 1.74`, `#0E182B` okuma kartları).
  - 3 bölüm üretir: **Çiftlemen Önerilen Maçlar**, **Kitleden Sıyrılma & Sürpriz Fırsatları** (aşırı uçuk olmayan, xG şişmesi / halk yığılması / yorgunluk / kupa riski olan maçlar) ve **Bütçe Saklayabileceğin Tekler**.

---

## 6. Daha Önce Çözülen Bug'lar (Regresyon Uyarısı!)

1. **`Inter` / `AC Milan` çapraz eşleşmesi:** `_norm("Inter")` eskiden `"intermilan"` döndürüyordu; `"milan" in "intermilan"` yüzünden Inter'e AC Milan sakatlıkları bağlanıyordu. `FORBIDDEN_PAIRS` ve kesin-eşleşme-öncelikli `match_team_key` ile çözüldü — **bozma**.
2. **`2027` yıl kayması (`1 Aralık Çarşamba` hatası):** `parse_masteranaliz_html()` içindeki regex `"2026/2027"` sezon başlığından `2027`'yi yakalayıp gün adlarını 1 gün kaydırıyordu. Artık `base_year = now_dt.year` (Aralık↔Ocak geçiş korumalı) kullanılıyor — **bozma**.
3. **Gecikmeli CSV dinlenme günü (`Como` vs `Cremonese` 4 gün sahte fark):** `football-data.co.uk` geç güncellendiği ve kupa/Avrupa maçlarını içermediği için dinlenme günü artık **sadece** `espn_engine.py`'den hesaplanır.
4. **La Liga maçlarının "Kupa" görünmesi:** `detect_league_for_unmatched()` ile çözüldü.
5. **Tahmini logo ID'leri:** Eski sabit `TEAM_IDS` haritası kaldırıldı; tüm logolar ESPN API'den (`m.home_logo`, `m.away_logo`) gelir, yüklenmezse kulüp rengi monogram SVG kalkanı gösterilir.
6. **Service Worker eski sürüm kilidi:** `docs/sw.js` network-first çalışır; her sürümde `CACHE` string'ini artır.
7. **ESPN Scoreboard `HTTP 400` (`0 maç` dinlenme hatası):** `?dates=YYYYMMDD-YYYYMMDD&limit=500` sorgusu ESPN'de HTTP 400 döndürdüğü için aylık `?dates=YYYYMM` sorgusuna geçildi (`674+` maç ve eksiksiz dinlenme günü — **bozma**).
8. **Hafta sonu erken bülten geçişi:** `masteranaliz.com` Cumartesi günü hafta içi yeni bültene geçse bile `sportoto_scraper.py` mevcut bültende oynanmamış maç kaldığı sürece aktif bülteni ve `Hedef15` eşleşmesini korur; son maç başlar başlamaz yeni bültene geçer.
9. **Süper Lig takım takma adları (`Buyuksehyr` / `Istanbul Basaksehir`):** Football-Data CSV (`Buyuksehyr`) ve ESPN (`Istanbul Basaksehir`, `Amed SFK`, `Erzurum BB`) eşleşmeleri `TEAM_ALIASES` içine eklendi (`basaksehir`↔`istanbulspor` yasaklı çift olarak korundu).

---

## 7. v4.0 Tamamlanan Görevler Özeti

1. **Canlı Uçtan Uca Doğrulama & Yerel İSS Önbellek Koruması:** `fetch_and_analyze.py` canlı çalıştırıldı; Türkiye İSS'lerinde `football-data.co.uk` / `understat.com` engellendiğinde hızlı devre kesici devreye girip önceki `latest.json` içindeki xG/H2H/RPS verilerini korur ve canlı Odds API + ESPN + SportsGambler + Open-Meteo + Hedef15 ile birleştirir (GitHub Actions ABD sunucularında ise tüm CSV/xG kaynakları doğrudan çekilir).
2. **`Rehber` Sekmesi `12` vs `1X / X2` İyileştirmesi:** Beraberlik olasılığı ikinci seçeneğe ≤ 4 puan yakınsa veya iki takımın gol ortalaması ≤ 2.4 ise çifte şans önerisi `1X` / `X2` yönünde kurulur ve düz yazıda nedeni açıklanır.
3. **Kupa Maçlarına 0 Kredili Gerçek Oran (`fetch_espn_event_odds`):** The Odds API'de yer almayan kupa/bülten maçları için ESPN `summary/pickcenter` üzerinden kapanış ve açılış 1X2 oranları 0 krediyle çekilir; henüz açılmamışsa Poisson xG modeline düşer.
4. **Temizlik & Otomatik Regresyon Testleri:** Kök dizindeki eski v3.5 `.py` kopyaları ve `scripts/index.html`, `scripts/sw.js` silindi; `scripts/test_engines.py` (13 test) yazılıp `.github/workflows/update_data.yml` içine bağlandı.
