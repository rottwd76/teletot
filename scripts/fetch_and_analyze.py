#!/usr/bin/env python3
"""
TotoRadar v1 — Sıfır Maliyetli Futbol & Spor Toto Veri Motoru
- The Odds API (regions=eu, markets=h2h -> 1 kredi/lig) ile keskin marjsız (de-vigged) olasılıklar
- Açılış -> Kapanış oran hareketi (delta_pp) takibi
- Open-Meteo (ücretsiz, anahtarsız) maç saati hava durumu çekimi
- İsteğe bağlı Spor Toto oynanma yüzdeleri eşleştirmesi ve Edge (p_sharp / p_public) hesabı
"""

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from urllib.request import urlopen, Request
from urllib.error import HTTPError, URLError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "docs", "data")
LATEST_PATH = os.path.join(DATA_DIR, "latest.json")
HISTORY_PATH = os.path.join(DATA_DIR, "history_odds.json")
PUBLIC_PATH = os.path.join(DATA_DIR, "sportoto_public.json")

ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()

# Kapsam: 5 Büyük Lig + Türkiye + Hollanda + Portekiz + UCL / UEL / UECL
LEAGUES = [
    ("soccer_turkey_super_league", "Süper Lig", "tr"),
    ("soccer_epl", "Premier Lig", "top5"),
    ("soccer_spain_la_liga", "La Liga", "top5"),
    ("soccer_italy_serie_a", "Serie A", "top5"),
    ("soccer_germany_bundesliga", "Bundesliga", "top5"),
    ("soccer_france_ligue_one", "Ligue 1", "top5"),
    ("soccer_netherlands_eredivisie", "Eredivisie", "other"),
    ("soccer_portugal_primeira_liga", "Primeira Liga", "other"),
    ("soccer_uefa_champs_league", "UCL", "euro"),
    ("soccer_uefa_europa_league", "UEL", "euro"),
    ("soccer_uefa_europa_conference_league", "UECL", "euro"),
]

# Şehir / lig bazlı varsayılan koordinatlar (Open-Meteo hava durumu için)
LEAGUE_COORDS = {
    "soccer_turkey_super_league": (41.01, 28.97),
    "soccer_epl": (51.51, -0.13),
    "soccer_spain_la_liga": (40.42, -3.70),
    "soccer_italy_serie_a": (45.46, 9.19),
    "soccer_germany_bundesliga": (51.51, 7.46),
    "soccer_france_ligue_one": (48.86, 2.35),
    "soccer_netherlands_eredivisie": (52.37, 4.90),
    "soccer_portugal_primeira_liga": (38.72, -9.14),
    "soccer_uefa_champs_league": (48.20, 16.37),
    "soccer_uefa_europa_league": (48.20, 16.37),
    "soccer_uefa_europa_conference_league": (48.20, 16.37),
}

def http_get_json(url, timeout=15):
    req = Request(url, headers={"User-Agent": "TotoRadar/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        headers = dict(resp.info())
        body = json.loads(resp.read().decode("utf-8"))
        return body, headers

def devig_1x2(o1, ox, o2):
    """Bahisçi marjını (overround) temizleyip saf %100 olasılık üretir."""
    inv1, invx, inv2 = 1.0 / o1, 1.0 / ox, 1.0 / o2
    total = inv1 + invx + inv2
    overround = (total - 1.0) * 100.0
    return (
        {
            "1": round(inv1 / total * 100.0, 1),
            "X": round(invx / total * 100.0, 1),
            "2": round(inv2 / total * 100.0, 1),
        },
        round(overround, 2),
    )

def extract_sharp_odds(event):
    """Önce Pinnacle, yoksa EU keskin büroların medyanını çeker."""
    books = event.get("bookmakers", [])
    home, away = event["home_team"], event["away_team"]
    candidates = []
    pinnacle = None
    for b in books:
        for m in b.get("markets", []):
            if m.get("key") != "h2h":
                continue
            omap = {o["name"]: float(o["price"]) for o in m.get("outcomes", [])}
            if home in omap and away in omap and "Draw" in omap:
                triple = (omap[home], omap["Draw"], omap[away])
                if b.get("key") == "pinnacle":
                    pinnacle = (b.get("title", "Pinnacle"), triple)
                candidates.append(triple)
    if pinnacle:
        return pinnacle[0], pinnacle[1]
    if not candidates:
        return None, None
    # Medyan oran
    candidates_t = list(zip(*candidates))
    med = tuple(sorted(col)[len(col) // 2] for col in candidates_t)
    return f"EU Medyan ({len(candidates)} büro)", med

def fetch_weather_for_coords(lat, lon):
    """Open-Meteo'dan 7 günlük saatlik hava durumu çeker (0 TL, anahtarsız)."""
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        f"&hourly=temperature_2m,precipitation_probability,wind_speed_10m&timezone=UTC"
    )
    try:
        data, _ = http_get_json(url, timeout=10)
        h = data.get("hourly", {})
        times = h.get("time", [])
        return {
            t: {
                "temp_c": round(h["temperature_2m"][i]),
                "rain_prob": round(h["precipitation_probability"][i]),
                "wind_kmh": round(h["wind_speed_10m"][i]),
            }
            for i, t in enumerate(times)
        }
    except Exception:
        return {}

def weather_flag(w):
    if not w:
        return "Bilinmiyor"
    flags = []
    if w.get("rain_prob", 0) >= 55:
        flags.append("Yağmur")
    if w.get("wind_kmh", 0) >= 25:
        flags.append("Rüzgar")
    return " + ".join(flags) if flags else "Normal"

def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not ODDS_API_KEY:
        print("UYARI: ODDS_API_KEY tanımlı değil; mevcut latest.json korunuyor.")
        return 0

    history = {}
    if os.path.exists(HISTORY_PATH):
        try:
            history = json.load(open(HISTORY_PATH, encoding="utf-8"))
        except Exception:
            history = {}

    public_map = {}
    if os.path.exists(PUBLIC_PATH):
        try:
            public_map = json.load(open(PUBLIC_PATH, encoding="utf-8"))
        except Exception:
            public_map = {}

    now_utc = datetime.now(timezone.utc)
    horizon_utc = now_utc + timedelta(days=7)
    tsi = timezone(timedelta(hours=3))

    matches_out = []
    credits_rem = None
    credits_used = None
    weather_cache = {}

    for sport_key, league_name, grp in LEAGUES:
        url = (
            f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds/"
            f"?apiKey={ODDS_API_KEY}&regions=eu&markets=h2h&oddsFormat=decimal"
        )
        try:
            events, headers = http_get_json(url)
            credits_rem = headers.get("x-requests-remaining", credits_rem)
            credits_used = headers.get("x-requests-used", credits_used)
        except HTTPError as e:
            print(f"[ATLA] {sport_key}: HTTP {e.code}")
            continue
        except URLError as e:
            print(f"[ATLA] {sport_key}: Ağ hatası ({e.reason})")
            continue

        lat, lon = LEAGUE_COORDS.get(sport_key, (41.01, 28.97))
        if sport_key not in weather_cache and events:
            weather_cache[sport_key] = fetch_weather_for_coords(lat, lon)
        wmap = weather_cache.get(sport_key, {})

        for ev in events:
            ct_str = ev.get("commence_time", "")
            try:
                ct_utc = datetime.fromisoformat(ct_str.replace("Z", "+00:00"))
            except Exception:
                continue
            if ct_utc < now_utc - timedelta(hours=2) or ct_utc > horizon_utc:
                continue

            book_name, triple = extract_sharp_odds(ev)
            if not triple:
                continue

            prob_sharp, overround = devig_1x2(*triple)
            eid = ev["id"]
            if eid not in history:
                history[eid] = {"opening_prob": prob_sharp, "first_seen": now_utc.isoformat()}
            open_prob = history[eid]["opening_prob"]
            delta_pp = {
                k: round(prob_sharp[k] - open_prob[k], 1) for k in ("1", "X", "2")
            }

            hour_key = ct_utc.strftime("%Y-%m-%dT%H:00")
            w_raw = wmap.get(hour_key, {"temp_c": None, "rain_prob": 0, "wind_kmh": 0})
            w_obj = {**w_raw, "flag": weather_flag(w_raw)}

            # Spor Toto kamuoyu yüzdesi eşleştirmesi (varsa)
            pub = public_map.get(eid) or public_map.get(f"{ev['home_team']} - {ev['away_team']}")
            edge = None
            in_toto = False
            toto_no = None
            if pub and all(k in pub for k in ("1", "X", "2")):
                in_toto = True
                toto_no = pub.get("no")
                edge = {
                    k: round(prob_sharp[k] / max(float(pub[k]), 0.5), 2)
                    for k in ("1", "X", "2")
                }

            matches_out.append({
                "id": eid,
                "league_key": sport_key,
                "league_name": league_name,
                "group": grp,
                "in_sportoto": in_toto,
                "toto_no": toto_no,
                "commence_time": ct_utc.astimezone(tsi).isoformat(),
                "home": ev["home_team"],
                "away": ev["away_team"],
                "sharp_book": book_name,
                "odds": {"1": round(triple[0], 2), "X": round(triple[1], 2), "2": round(triple[2], 2)},
                "overround_pct": overround,
                "prob_sharp": prob_sharp,
                "opening_prob": open_prob,
                "delta_pp": delta_pp,
                "public_pct": {k: pub[k] for k in ("1", "X", "2")} if pub else None,
                "edge": edge,
                "weather": w_obj,
                "notes": ""
            })

    matches_out.sort(key=lambda m: (0 if m["in_sportoto"] else 1, m["commence_time"]))

    # Eski geçmiş kayıtlarını temizle (14 günden eski)
    cutoff = (now_utc - timedelta(days=14)).isoformat()
    history = {k: v for k, v in history.items() if v.get("first_seen", "") >= cutoff}
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

    payload = {
        "meta": {
            "version": "1.0.0",
            "updated_at": datetime.now(tsi).isoformat(timespec="seconds"),
            "source": "The Odds API (eu/h2h) + Open-Meteo",
            "odds_credits_remaining": int(credits_rem) if credits_rem is not None else None,
            "odds_credits_used": int(credits_used) if credits_used is not None else None,
            "week_label": f"Güncel Program ({len(matches_out)} maç)"
        },
        "matches": matches_out
    }
    with open(LATEST_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"OK: {len(matches_out)} maç güncellendi. Kalan kredi: {credits_rem}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
