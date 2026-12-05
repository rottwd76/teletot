#!/usr/bin/env python3
"""
TotoRadar v3.0 — Tam Sürüm Veri & Analiz Motoru
- Maç başlar başlamaz (commence_time <= now_utc) veritabanından anında silinir!
- Faz 1: Keskin marjsız oranlar (de-vigged), açılış->kapanış hareketi, Spor Toto Edge, Open-Meteo hava
- Faz 2: Understat/Football-Data xG & şans sapması, 6 stil metriği + residual, yorgunluk, motivasyon
- Faz 3: Time-decay & rejim filtreli 6 yıllık H2H, Hakem Z-Score ve otomatik RPS geri-testi
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
from datetime import datetime, timezone, timedelta
from urllib.request import urlopen, Request
from urllib.error import HTTPError, URLError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import math
from tactical_engine import build_league_profiles, build_secondary_profiles, match_team_key, _norm
from faz3_engine import build_faz3_league_data, compute_h2h_for_match, compute_h2h_any_league, build_rps_signal_feedback
from sportoto_scraper import fetch_sportoto_bulletin, match_sportoto_entry
from injuries_scraper import fetch_all_injuries_parallel, lookup_team_injuries
from espn_engine import build_espn_data, lookup_espn_logo, compute_espn_rest, fetch_espn_event_odds, enrich_side_with_espn
from ai_coupon_engine import build_ai_coupons_payload

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "docs", "data")
LATEST_PATH = os.path.join(DATA_DIR, "latest.json")
HISTORY_PATH = os.path.join(DATA_DIR, "history_odds.json")
PUBLIC_PATH = os.path.join(DATA_DIR, "sportoto_public.json")
INJURIES_PATH = os.path.join(DATA_DIR, "injuries.json")
BULLETIN_PATH = os.path.join(DATA_DIR, "sportoto_bulletin.json")

ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()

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
    req = Request(url, headers={"User-Agent": "TotoRadar/3.0"})
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8")), dict(resp.info())

def devig_1x2(o1, ox, o2):
    i1, ix, i2 = 1.0 / o1, 1.0 / ox, 1.0 / o2
    tot = i1 + ix + i2
    return (
        {"1": round(i1 / tot * 100, 1), "X": round(ix / tot * 100, 1), "2": round(i2 / tot * 100, 1)},
        round((tot - 1.0) * 100, 2),
    )

def extract_sharp_odds(event):
    books = event.get("bookmakers", [])
    home, away = event["home_team"], event["away_team"]
    cands, pin = [], None
    for b in books:
        for m in b.get("markets", []):
            if m.get("key") != "h2h":
                continue
            omap = {o["name"]: float(o["price"]) for o in m.get("outcomes", [])}
            if home in omap and away in omap and "Draw" in omap:
                t = (omap[home], omap["Draw"], omap[away])
                if b.get("key") == "pinnacle":
                    pin = (b.get("title", "Pinnacle"), t)
                cands.append(t)
    if pin:
        return pin
    if not cands:
        return None, None
    cols = list(zip(*cands))
    return f"EU Medyan ({len(cands)} büro)", tuple(sorted(c)[len(c) // 2] for c in cols)

def fetch_weather(lat, lon):
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        f"&hourly=temperature_2m,precipitation_probability,wind_speed_10m&timezone=UTC"
    )
    try:
        d, _ = http_get_json(url, timeout=10)
        h = d.get("hourly", {})
        return {
            t: {
                "temp_c": round(h["temperature_2m"][i]),
                "rain_prob": round(h["precipitation_probability"][i]),
                "wind_kmh": round(h["wind_speed_10m"][i]),
            }
            for i, t in enumerate(h.get("time", []))
        }
    except Exception:
        return {}


LEAGUE_NAME_TO_META = {
    "Süper Lig": ("soccer_turkey_super_league", "tr"),
    "Premier Lig": ("soccer_epl", "top5"),
    "La Liga": ("soccer_spain_la_liga", "top5"),
    "Serie A": ("soccer_italy_serie_a", "top5"),
    "Bundesliga": ("soccer_germany_bundesliga", "top5"),
    "Ligue 1": ("soccer_france_ligue_one", "top5"),
    "Eredivisie": ("soccer_netherlands_eredivisie", "other"),
    "Primeira Liga": ("soccer_portugal_primeira_liga", "other"),
    "DFB-Pokal": ("sportoto_cup", "euro"),
    "Coppa Italia": ("sportoto_cup", "euro"),
}

def detect_league_for_unmatched(home, away, league_hint, all_profiles):
    """Eşleşmeyen Spor Toto maçının gerçek ligini (La Liga, EPL vb.) tespit eder; lig maçını asla Kupa yapmaz."""
    if league_hint in LEAGUE_NAME_TO_META:
        lk, grp = LEAGUE_NAME_TO_META[league_hint]
        return lk, league_hint, grp
    for sk, lname, grp in LEAGUES[:8]:
        profs = all_profiles.get(sk) or {}
        if profs and match_team_key(home, profs.keys()) and match_team_key(away, profs.keys()):
            return sk, lname, grp
    return "sportoto_cup", (league_hint or "Spor Toto (Kupa)"), "euro"

def build_tactical_block(home_name, away_name, hp, ap, opp_inj_pool, injuries_map, espn_data=None, match_commence_utc=None):
    if not hp and not ap:
        return None
    def pack_side(p, opp_p, team_name, venue_key):
        if not p:
            return None
        rd, m14 = compute_espn_rest(team_name, match_commence_utc, espn_data)
        return {
            "rank": p["rank"], "pts": p["pts"],
            "form_all": p["form_all"], "form_venue": p[venue_key],
            "last5_home": p.get("last5_home"), "last5_away": p.get("last5_away"),
            "npxg_pg": p["npxg_pg"], "npxga_pg": p["npxga_pg"],
            "luck_goals": p["luck_goals"], "concede_luck": p.get("concede_luck"),
            "archetype": p["archetype"],
            "styles": p["styles"], "rest_days": rd,
            "matches_14d": m14,
            "stakes_label": p["stakes_label"], "stakes_score": p["stakes_score"],
            "uefa_context": p.get("uefa_context"),
            "residual_vs_opp_style": p.get("arch_residuals", {}).get(opp_p["archetype"]) if opp_p else None,
            "goals_ou": {
                **p["goals_ou"],
                "o25_venue_pct": p["goals_ou"]["o25_h_pct"] if venue_key == "form_h" else p["goals_ou"]["o25_a_pct"],
            } if p.get("goals_ou") else None,
            "goal_rel_vs_opp_style": p.get("arch_goal_rel", {}).get(opp_p["archetype"]) if opp_p else None,
            "injuries": lookup_team_injuries(team_name, opp_inj_pool, injuries_map)
        }
    xg_src = (hp or ap)["xg_source"]
    return {
        "xg_source": xg_src,
        "home": pack_side(hp, ap, home_name, "form_h"),
        "away": pack_side(ap, hp, away_name, "form_a"),
    }

def fallback_tactical_block(home_name, away_name, prev_sides, opp_inj_pool, injuries_map, espn_data=None, match_commence_utc=None):
    """Yerel ağda Football-Data/Understat erişilemezse önceki latest.json taktik profilini koruyup canlı ESPN/sakatlık ile tazeler."""
    if not prev_sides:
        return None
    hk = match_team_key(home_name, prev_sides.keys())
    ak = match_team_key(away_name, prev_sides.keys())
    if not hk and not ak:
        return None
    def refresh_side(k, team_name):
        if not k:
            return None
        raw_side, _ = prev_sides[k]
        s = dict(raw_side)
        rd, m14 = compute_espn_rest(team_name, match_commence_utc, espn_data)
        s["rest_days"] = rd
        s["matches_14d"] = m14
        live_inj = lookup_team_injuries(team_name, opp_inj_pool, injuries_map)
        if live_inj:
            s["injuries"] = live_inj
        return s
    xg_src = prev_sides[hk or ak][1]
    return {
        "xg_source": xg_src,
        "home": refresh_side(hk, home_name),
        "away": refresh_side(ak, away_name),
    }


def enrich_matches_deep(matches_out, espn_data, flat_injuries, injuries_map, now_utc):
    """
    Spor Toto maçları ve eksik taktik profili olan karşılaşmalar için ESPN 28-metrikli
    boxscore verilerini, UEFA sıralamalarını, son 5 iç/dış saha ayrımını ve savunma xGA şansını tamamlar.
    """
    targets = [
        m for m in matches_out
        if m.get("in_sportoto") or not (m.get("tactical") and m["tactical"].get("home") and m["tactical"].get("away"))
    ]

    def process_match(m):
        try:
            ct_utc = datetime.fromisoformat(m["commence_time"]).astimezone(timezone.utc)
        except Exception:
            ct_utc = now_utc
        tac = dict(m.get("tactical") or {"xg_source": None, "home": None, "away": None})
        cur_src = tac.get("xg_source") or ""
        # Eski şişirilmiş xG vekili veya eski ESPN katsayıları varsa Spor Toto maçında taze 28-metrik ESPN profiliyle yenile
        if m.get("in_sportoto") and ("Vekil" in cur_src or "ESPN" in cur_src):
            tac["home"] = None
            tac["away"] = None
            tac["xg_source"] = None
        h_side, h_src = enrich_side_with_espn(m["home"], tac.get("home"), espn_data, now_utc, "form_h", match_commence_utc=ct_utc)
        a_side, a_src = enrich_side_with_espn(m["away"], tac.get("away"), espn_data, now_utc, "form_a", match_commence_utc=ct_utc)
        if h_side is not None:
            injs = lookup_team_injuries(m["home"], flat_injuries, injuries_map)
            if injs or "injuries" not in h_side:
                h_side["injuries"] = injs
        if a_side is not None:
            injs = lookup_team_injuries(m["away"], flat_injuries, injuries_map)
            if injs or "injuries" not in a_side:
                a_side["injuries"] = injs
        if h_side or a_side:
            cur_src = tac.get("xg_source")
            new_src = cur_src or h_src or a_src or "ESPN 28-Metrik"
            if h_src and cur_src and "ESPN" not in cur_src:
                new_src = f"{cur_src} + {h_src}"
            elif a_src and cur_src and "ESPN" not in cur_src:
                new_src = f"{cur_src} + {a_src}"
            m["tactical"] = {"xg_source": new_src, "home": h_side, "away": a_side}
        if not m.get("home_logo"):
            m["home_logo"] = lookup_espn_logo(m["home"], espn_data)
        if not m.get("away_logo"):
            m["away_logo"] = lookup_espn_logo(m["away"], espn_data)

    # Yalnızca Spor Toto maçları + en fazla 25 eksik maç üzerinde paralel çalıştır
    toto_targets = [m for m in targets if m.get("in_sportoto")]
    other_targets = [m for m in targets if not m.get("in_sportoto")][:20]
    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(process_match, toto_targets + other_targets))


def estimate_probs_from_tactical(hp, ap):
    """Oranlar henüz açılmadıysa iki takımın npxG/npxGA farkından Poisson tabanlı 1/X/2 tahmini üretir."""
    if not hp or not ap:
        return {"1": 40.0, "X": 28.0, "2": 32.0}
    lam_h = max(0.35, min(3.4, (hp["npxg_pg"] + ap["npxga_pg"]) / 2.0 * 1.12))
    lam_a = max(0.30, min(3.2, (ap["npxg_pg"] + hp["npxga_pg"]) / 2.0 * 0.90))
    p1 = px = p2 = 0.0
    for gh in range(7):
        ph = math.exp(-lam_h) * (lam_h ** gh) / math.factorial(gh)
        for ga in range(7):
            pa = math.exp(-lam_a) * (lam_a ** ga) / math.factorial(ga)
            if gh > ga: p1 += ph * pa
            elif gh == ga: px += ph * pa
            else: p2 += ph * pa
    tot = p1 + px + p2 or 1.0
    return {"1": round(p1 / tot * 100, 1), "X": round(px / tot * 100, 1), "2": round(p2 / tot * 100, 1)}

def run_refresh_free():
    """0 Odds API kredisi harcayarak mevcut oranları korur; açık kaynakları (ESPN, SG, Spor Toto, RPS, AI Kupon) yeniler."""
    if not os.path.exists(LATEST_PATH):
        print("HATA: latest.json yok.")
        return 1
    now_utc = datetime.now(timezone.utc)
    tsi = timezone(timedelta(hours=3))
    public_map = json.load(open(PUBLIC_PATH, encoding="utf-8")) if os.path.exists(PUBLIC_PATH) else {}
    injuries_map = json.load(open(INJURIES_PATH, encoding="utf-8")) if os.path.exists(INJURIES_PATH) else {}
    prev_payload = json.load(open(LATEST_PATH, encoding="utf-8"))
    prev_meta = prev_payload.get("meta") or {}

    st_bulletin, st_status = fetch_sportoto_bulletin(BULLETIN_PATH)
    print(f"Spor Toto bülteninden {len(st_bulletin)} maç çekildi. Kaynak: {st_status}")

    all_injuries = fetch_all_injuries_parallel()
    flat_injuries = {}
    for injs in all_injuries.values():
        flat_injuries.update(injs)

    espn_data = build_espn_data(now_utc)
    matches_out = []
    for m in prev_payload.get("matches") or []:
        try:
            ct_utc = datetime.fromisoformat(m["commence_time"]).astimezone(timezone.utc)
            if ct_utc <= now_utc:
                continue
        except Exception:
            ct_utc = now_utc

        pub = (
            public_map.get(m["id"])
            or public_map.get(f"{m['home']} - {m['away']}")
            or (match_sportoto_entry(m["home"], m["away"], st_bulletin, commence_utc=ct_utc) if st_bulletin else None)
        )
        if pub:
            m["in_sportoto"] = True
            m["toto_no"] = pub.get("no")
            if all(pub.get(k) is not None for k in ("1", "X", "2")):
                m["public_pct"] = {k: pub[k] for k in ("1", "X", "2")}
                m["edge"] = {k: round(m["prob_sharp"][k] / max(float(pub[k]), 0.5), 2) for k in ("1", "X", "2")}
            else:
                m["public_pct"] = None
                m["edge"] = None
        else:
            m["in_sportoto"] = False
            m["toto_no"] = None
            m["public_pct"] = None
            m["edge"] = None
        matches_out.append(m)

    matches_out.sort(key=lambda m: (0 if m["in_sportoto"] else 1, m["toto_no"] or 99, m["commence_time"]))
    enrich_matches_deep(matches_out, espn_data, flat_injuries, injuries_map, now_utc)
    rps_signals = build_rps_signal_feedback(all_faz3=None, now_utc=now_utc)
    toto_matches = [m for m in matches_out if m.get("in_sportoto")]
    ai_coupons = build_ai_coupons_payload(toto_matches, rps_signals)

    st_first_kickoff = None
    if st_bulletin:
        st_dts = [bm["commence_time"] for bm in st_bulletin if bm.get("commence_time")]
        if st_dts:
            st_first_kickoff = min(st_dts, key=lambda s: datetime.fromisoformat(s).timestamp())

    toto_full = sum(1 for m in toto_matches if m.get("tactical") and m["tactical"].get("home") and m["tactical"].get("away"))
    engine_status = f"ESPN: {espn_data['n_teams']} logo / {espn_data['n_events']} maç · Spor Toto tam profil: {toto_full}/{len(toto_matches)} · Sakatlık: {len(flat_injuries)} takım"
    print(f"Motor durumu: {engine_status}")
    print(f"RPS Sinyal Geri-Bildirimi: {rps_signals.get('source')} ({rps_signals.get('n_matches')} maç)")

    payload = {
        "meta": {
            "version": "4.2",
            "updated_at": datetime.now(tsi).isoformat(timespec="seconds"),
            "source": "The Odds API + Open-Meteo + Understat + Football-Data + ESPN 28-Metrik + SporToto + Injuries",
            "odds_credits_remaining": prev_meta.get("odds_credits_remaining"),
            "odds_credits_used": prev_meta.get("odds_credits_used"),
            "week_label": f"{len(matches_out)} Aktif Maç",
            "sportoto_status": st_status,
            "sportoto_first_kickoff": st_first_kickoff,
            "engine_status": engine_status,
            "rps_signals": rps_signals,
            "rps_backtest": prev_meta.get("rps_backtest") or [],
        },
        "ai_coupons": ai_coupons,
        "matches": matches_out,
    }
    with open(LATEST_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"OK v4.2 (--refresh-free): {len(matches_out)} aktif maç, 0 kredi harcandı.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="TotoRadar Veri ve Analiz Motoru")
    parser.add_argument("--refresh-free", action="store_true", help="Odds API kotası harcamadan ücretsiz kaynakları ve AI kuponları yeniler")
    args, _ = parser.parse_known_args()
    if args.refresh_free:
        return run_refresh_free()

    os.makedirs(DATA_DIR, exist_ok=True)
    if not ODDS_API_KEY:
        print("UYARI: ODDS_API_KEY yok; mevcut latest.json korunuyor.")
        return 0

    history = json.load(open(HISTORY_PATH, encoding="utf-8")) if os.path.exists(HISTORY_PATH) else {}
    public_map = json.load(open(PUBLIC_PATH, encoding="utf-8")) if os.path.exists(PUBLIC_PATH) else {}
    injuries_map = json.load(open(INJURIES_PATH, encoding="utf-8")) if os.path.exists(INJURIES_PATH) else {}

    # Önceki latest.json önbelleği (yerel İSS engeli durumunda xG/H2H/RPS sürekliliği için)
    prev_sides, prev_h2h, prev_rps = {}, {}, []
    if os.path.exists(LATEST_PATH):
        try:
            prev_payload = json.load(open(LATEST_PATH, encoding="utf-8"))
            prev_rps = (prev_payload.get("meta") or {}).get("rps_backtest") or []
            for pm in prev_payload.get("matches") or []:
                pt = pm.get("tactical")
                if pt:
                    xsrc = pt.get("xg_source") or "Önbellek"
                    if pt.get("home") and pm.get("home"):
                        prev_sides[pm["home"]] = (pt["home"], xsrc)
                    if pt.get("away") and pm.get("away"):
                        prev_sides[pm["away"]] = (pt["away"], xsrc)
                if pm.get("h2h") and pm.get("home") and pm.get("away"):
                    prev_h2h[(_norm(pm["home"]), _norm(pm["away"]))] = pm["h2h"]
        except Exception:
            pass

    now_utc = datetime.now(timezone.utc)
    horizon = now_utc + timedelta(days=10)
    tsi = timezone(timedelta(hours=3))

    matches_out = []
    active_ids = set()
    matched_toto_nos = set()
    credits_rem = credits_used = None
    w_cache = {}
    all_profiles = {}
    all_faz3 = {}
    all_injuries = {}
    rps_by_league = []
    st_bulletin, st_status = fetch_sportoto_bulletin(BULLETIN_PATH)
    print(f"Spor Toto bülteninden {len(st_bulletin)} maç çekildi. Kaynak: {st_status}")

    # Yerel liglerin Faz 2 (taktik) + Faz 3 (6Y H2H, Hakem Z, RPS) verilerini hazırla
    for sk, lname, _ in LEAGUES[:8]:
        try:
            all_profiles[sk] = build_league_profiles(sk, now_utc)
        except Exception as e:
            print(f"[FAZ2 ATLA] {sk}: {e}")
            all_profiles[sk] = {}
        try:
            f3 = build_faz3_league_data(sk, now_utc)
            all_faz3[sk] = f3
            if f3.get("rps"):
                rps_by_league.append({"league": lname, **f3["rps"]})
        except Exception as e:
            print(f"[FAZ3 ATLA] {sk}: {e}")
            all_faz3[sk] = {}

    all_injuries = fetch_all_injuries_parallel()

    secondary_profiles = build_secondary_profiles(now_utc)
    flat_profiles = dict(secondary_profiles)
    for profs in all_profiles.values():
        flat_profiles.update(profs)
    flat_injuries = {}
    for injs in all_injuries.values():
        flat_injuries.update(injs)
    espn_data = build_espn_data(now_utc)
    n_profs = sum(len(v) for v in all_profiles.values()) + len(secondary_profiles)
    n_f3 = sum(1 for v in all_faz3.values() if v.get("h2h_rows"))
    n_inj = len(flat_injuries)
    if not rps_by_league and prev_rps:
        rps_by_league = prev_rps
    xg_lbl = f"{n_profs} takım" if n_profs else f"{len(prev_sides)} takım (önbellek)"
    h2h_lbl = f"{n_f3} lig" if n_f3 else (f"{len(prev_h2h)} eşleşme (önbellek)" if prev_h2h else "0 lig")
    engine_status = f"ESPN: {espn_data['n_teams']} logo / {espn_data['n_events']} maç · xG/Form: {xg_lbl} · H2H: {h2h_lbl} · Sakatlık: {n_inj} takım"
    print(f"Motor durumu: {engine_status}")

    for sport_key, league_name, grp in LEAGUES:
        url = (
            f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds/"
            f"?apiKey={ODDS_API_KEY}&regions=eu&markets=h2h&oddsFormat=decimal"
        )
        try:
            events, headers = http_get_json(url)
            credits_rem = headers.get("x-requests-remaining", credits_rem)
            credits_used = headers.get("x-requests-used", credits_used)
        except (HTTPError, URLError) as e:
            print(f"[ATLA] {sport_key}: {e}")
            continue

        if sport_key not in w_cache and events:
            w_cache[sport_key] = fetch_weather(*LEAGUE_COORDS.get(sport_key, (41.01, 28.97)))
        wmap = w_cache.get(sport_key, {})
        league_pool = all_profiles.get(sport_key) or flat_profiles
        f3_league = all_faz3.get(sport_key, {})

        for ev in events:
            try:
                ct_utc = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            except Exception:
                continue
            # KESİN KURAL: Maç başlar başlamaz (ct_utc <= now_utc) veritabanından sil!
            if ct_utc <= now_utc or ct_utc > horizon:
                continue

            book_name, triple = extract_sharp_odds(ev)
            if not triple:
                continue

            prob_sharp, overround = devig_1x2(*triple)
            eid = ev["id"]
            active_ids.add(eid)
            if eid not in history:
                history[eid] = {"opening_prob": prob_sharp, "commence_time": ct_utc.isoformat()}
            open_prob = history[eid]["opening_prob"]
            delta_pp = {k: round(prob_sharp[k] - open_prob[k], 1) for k in ("1", "X", "2")}

            hkey = ct_utc.strftime("%Y-%m-%dT%H:00")
            w_raw = wmap.get(hkey, {"temp_c": None, "rain_prob": 0, "wind_kmh": 0})
            flags = []
            if w_raw.get("rain_prob", 0) >= 55: flags.append("Yağmur")
            if w_raw.get("wind_kmh", 0) >= 25: flags.append("Rüzgar")
            w_obj = {**w_raw, "flag": " + ".join(flags) if flags else "Normal"}

            pub = public_map.get(eid) or public_map.get(f"{ev['home_team']} - {ev['away_team']}") or match_sportoto_entry(ev["home_team"], ev["away_team"], st_bulletin, commence_utc=ct_utc)
            edge = None
            in_toto, toto_no = False, None
            has_pct = False
            if pub:
                in_toto = True
                toto_no = pub.get("no")
                if toto_no is not None:
                    matched_toto_nos.add(toto_no)
                if all(pub.get(k) is not None for k in ("1", "X", "2")):
                    has_pct = True
                    edge = {k: round(prob_sharp[k] / max(float(pub[k]), 0.5), 2) for k in ("1", "X", "2")}

            # Faz 2 Tactical (eksik/yeni çıkan takım varsa ikincil havuzdan tamamla)
            hk = match_team_key(ev["home_team"], league_pool.keys()) if league_pool else None
            ak = match_team_key(ev["away_team"], league_pool.keys()) if league_pool else None
            hp = league_pool[hk] if hk else (flat_profiles.get(match_team_key(ev["home_team"], flat_profiles.keys())) if flat_profiles else None)
            ap = league_pool[ak] if ak else (flat_profiles.get(match_team_key(ev["away_team"], flat_profiles.keys())) if flat_profiles else None)
            tactical = build_tactical_block(ev["home_team"], ev["away_team"], hp, ap, all_injuries.get(sport_key) or flat_injuries, injuries_map, espn_data=espn_data, match_commence_utc=ct_utc)
            if not tactical:
                tactical = fallback_tactical_block(ev["home_team"], ev["away_team"], prev_sides, all_injuries.get(sport_key) or flat_injuries, injuries_map, espn_data=espn_data, match_commence_utc=ct_utc)

            # Faz 3 H2H (6Y + Time-Decay + Regime) & Referee Z-Score
            h2h_data = compute_h2h_for_match(ev["home_team"], ev["away_team"], f3_league) if f3_league else None
            if not h2h_data and prev_h2h:
                h2h_data = prev_h2h.get((_norm(ev["home_team"]), _norm(ev["away_team"])))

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
                "home_logo": lookup_espn_logo(ev["home_team"], espn_data),
                "away_logo": lookup_espn_logo(ev["away_team"], espn_data),
                "sharp_book": book_name,
                "odds": {"1": round(triple[0], 2), "X": round(triple[1], 2), "2": round(triple[2], 2)},
                "overround_pct": overround,
                "prob_sharp": prob_sharp,
                "opening_prob": open_prob,
                "delta_pp": delta_pp,
                "public_pct": {k: pub[k] for k in ("1", "X", "2")} if has_pct else None,
                "edge": edge,
                "weather": w_obj,
                "tactical": tactical,
                "h2h": h2h_data,
                "notes": ""
            })

    # Odds API'de henüz olmayan resmî Spor Toto maçlarını (kupa + erken/ek lig maçları) tam taktik/H2H ile ekle
    for bm in st_bulletin:
        no = bm.get("no")
        if no in matched_toto_nos:
            continue
        ct_iso = bm.get("commence_time")
        ct_utc_bm = None
        if ct_iso:
            try:
                ct_utc_bm = datetime.fromisoformat(ct_iso).astimezone(timezone.utc)
                if ct_utc_bm <= now_utc:
                    continue
            except Exception:
                pass
        lk, lname, grp = detect_league_for_unmatched(bm["home"], bm["away"], bm.get("league_hint"), all_profiles)
        lpool = all_profiles.get(lk) or flat_profiles
        hk = match_team_key(bm["home"], lpool.keys()) if lpool else None
        ak = match_team_key(bm["away"], lpool.keys()) if lpool else None
        hp = lpool[hk] if hk else (flat_profiles.get(match_team_key(bm["home"], flat_profiles.keys())) if flat_profiles else None)
        ap = lpool[ak] if ak else (flat_profiles.get(match_team_key(bm["away"], flat_profiles.keys())) if flat_profiles else None)
        tactical_bm = build_tactical_block(bm["home"], bm["away"], hp, ap, all_injuries.get(lk) or flat_injuries, injuries_map, espn_data=espn_data, match_commence_utc=ct_utc_bm)
        if not tactical_bm:
            tactical_bm = fallback_tactical_block(bm["home"], bm["away"], prev_sides, all_injuries.get(lk) or flat_injuries, injuries_map, espn_data=espn_data, match_commence_utc=ct_utc_bm)
        h2h_bm = compute_h2h_for_match(bm["home"], bm["away"], all_faz3.get(lk, {})) or compute_h2h_any_league(bm["home"], bm["away"], all_faz3) or prev_h2h.get((_norm(bm["home"]), _norm(bm["away"])))

        # Hava durumu (lig koordinatından)
        w_key = lk if lk in LEAGUE_COORDS else ("soccer_germany_bundesliga" if "Pokal" in lname else ("soccer_italy_serie_a" if "Coppa" in lname else "soccer_turkey_super_league"))
        if w_key not in w_cache:
            w_cache[w_key] = fetch_weather(*LEAGUE_COORDS.get(w_key, (41.01, 28.97)))
        w_raw = w_cache.get(w_key, {}).get(ct_utc_bm.strftime("%Y-%m-%dT%H:00"), {"temp_c": None, "rain_prob": 0, "wind_kmh": 0}) if ct_utc_bm else {"temp_c": None, "rain_prob": 0, "wind_kmh": 0}
        w_flags = []
        if w_raw.get("rain_prob", 0) >= 55: w_flags.append("Yağmur")
        if w_raw.get("wind_kmh", 0) >= 25: w_flags.append("Rüzgar")
        w_obj_bm = {**w_raw, "flag": " + ".join(w_flags) if w_flags else "Normal"}

        has_p = all(bm.get(k) is not None for k in ("1", "X", "2"))
        st_id = f"st_official_{no}"
        espn_odds = fetch_espn_event_odds(bm["home"], bm["away"], ct_utc_bm, espn_data)
        if espn_odds:
            o1, ox, o2 = espn_odds["odds"]
            prob_bm, overround_bm = devig_1x2(o1, ox, o2)
            active_ids.add(st_id)
            if st_id in history:
                open_bm = history[st_id]["opening_prob"]
            elif espn_odds.get("open_odds"):
                open_bm, _ = devig_1x2(*espn_odds["open_odds"])
                history[st_id] = {"opening_prob": open_bm, "commence_time": (ct_utc_bm or now_utc).isoformat()}
            else:
                open_bm = prob_bm
                history[st_id] = {"opening_prob": open_bm, "commence_time": (ct_utc_bm or now_utc).isoformat()}
            delta_bm = {k: round(prob_bm[k] - open_bm[k], 1) for k in ("1", "X", "2")}
            odds_bm = {"1": round(o1, 2), "X": round(ox, 2), "2": round(o2, 2)}
            book_bm = espn_odds["book"]
            edge_bm = {k: round(prob_bm[k] / max(float(bm[k]), 0.5), 2) for k in ("1", "X", "2")} if has_p else None
        else:
            t_home = (tactical_bm or {}).get("home")
            t_away = (tactical_bm or {}).get("away")
            src_hp = hp or (t_home if t_home and "npxg_pg" in t_home else None)
            src_ap = ap or (t_away if t_away and "npxg_pg" in t_away else None)
            prob_bm = estimate_probs_from_tactical(src_hp, src_ap) if (src_hp and src_ap) else ({k: bm[k] for k in ("1", "X", "2")} if has_p else {"1": 40.0, "X": 28.0, "2": 32.0})
            open_bm = prob_bm
            delta_bm = {"1": 0.0, "X": 0.0, "2": 0.0}
            odds_bm = {"1": 0.0, "X": 0.0, "2": 0.0}
            overround_bm = 0.0
            book_bm = "xG Model Tahmini (Oran Bekleniyor)" if (src_hp and src_ap) else "Resmî Bülten (Oran Bekleniyor)"
            edge_bm = {k: round(prob_bm[k] / max(float(bm[k]), 0.5), 2) for k in ("1", "X", "2")} if (has_p and src_hp and src_ap) else None

        matches_out.append({
            "id": st_id,
            "league_key": lk,
            "league_name": lname,
            "group": grp,
            "in_sportoto": True,
            "toto_no": no,
            "commence_time": ct_iso or (datetime.now(tsi) + timedelta(days=2)).isoformat(),
            "home": bm["home"],
            "away": bm["away"],
            "home_logo": lookup_espn_logo(bm["home"], espn_data),
            "away_logo": lookup_espn_logo(bm["away"], espn_data),
            "sharp_book": book_bm,
            "odds": odds_bm,
            "overround_pct": overround_bm,
            "prob_sharp": prob_bm,
            "opening_prob": open_bm,
            "delta_pp": delta_bm,
            "public_pct": {k: bm[k] for k in ("1", "X", "2")} if has_p else None,
            "edge": edge_bm,
            "weather": w_obj_bm,
            "tactical": tactical_bm,
            "h2h": h2h_bm,
            "notes": ""
        })

    matches_out.sort(key=lambda m: (0 if m["in_sportoto"] else 1, m["toto_no"] or 99, m["commence_time"]))
    enrich_matches_deep(matches_out, espn_data, flat_injuries, injuries_map, now_utc)
    rps_signals = build_rps_signal_feedback(all_faz3=all_faz3, now_utc=now_utc)
    toto_matches = [m for m in matches_out if m.get("in_sportoto")]
    ai_coupons = build_ai_coupons_payload(toto_matches, rps_signals)

    # Başlayan/geçmiş maçları history_odds.json'dan da anında temizle!
    history = {k: v for k, v in history.items() if k in active_ids}
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

    st_first_kickoff = None
    if st_bulletin:
        st_dts = [bm["commence_time"] for bm in st_bulletin if bm.get("commence_time")]
        if st_dts:
            st_first_kickoff = min(st_dts, key=lambda s: datetime.fromisoformat(s).timestamp())

    payload = {
        "meta": {
            "version": "4.2",
            "updated_at": datetime.now(tsi).isoformat(timespec="seconds"),
            "source": "The Odds API + Open-Meteo + Understat + Football-Data + ESPN 28-Metrik + SporToto + Injuries",
            "odds_credits_remaining": int(credits_rem) if credits_rem is not None else None,
            "odds_credits_used": int(credits_used) if credits_used is not None else None,
            "week_label": f"{len(matches_out)} Aktif Maç",
            "sportoto_status": st_status,
            "sportoto_first_kickoff": st_first_kickoff,
            "engine_status": engine_status,
            "rps_signals": rps_signals,
            "rps_backtest": rps_by_league
        },
        "ai_coupons": ai_coupons,
        "matches": matches_out
    }
    with open(LATEST_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"OK v4.2: {len(matches_out)} aktif (henüz başlamamış) maç kaydedildi. Kalan kredi: {credits_rem}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
