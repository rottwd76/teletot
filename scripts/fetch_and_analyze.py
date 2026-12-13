#!/usr/bin/env python3
"""
TotoRadar v5.0 — Odaklı 5-Sütunlu Veri & Analiz Motoru (0 TL · 500 Kredi Korumalı)
- Kesin kural: commence_time <= now_utc olan hiçbir maç tutulmaz (strict kickoff purge).
- 5 Sağlam Veri Sütunu:
  1. Son 10 maç karnesi (ESPN + Football-Data)
  2. Sakatlıklar & cezalılar (SportsGambler, ilk 11 ağırlıklı, tekilleştirilmiş)
  3. Dinlenme aralığı (ESPN — oynanmış + canlı/aynı gün + planlı maçlar dahil)
  4. 6 boyutlu oyun stilleri & eşleşme arketipi
  5. Üretilen & concede edilen xG'nin atılan ve yenilen golle kıyası
- --refresh-free: 0 Odds API kredisi harcayarak yeni açılan Spor Toto bültenlerini,
  ESPN 0-kredili oranları, dinlenme/son-10/sakatlık/xG verilerini ve 80-160-320 Rehber'i anında günceller!
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import sys
from datetime import datetime, timezone, timedelta
from urllib.request import urlopen, Request
from urllib.error import HTTPError, URLError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tactical_engine import build_league_profiles, build_secondary_profiles, match_team_key, _norm
from faz3_engine import build_faz3_league_data, build_rps_signal_feedback
from sportoto_scraper import fetch_sportoto_bulletin, match_sportoto_entry
from injuries_scraper import fetch_all_injuries_parallel, lookup_team_injuries
from espn_engine import build_espn_data, lookup_espn_logo, compute_espn_rest, fetch_espn_event_odds, enrich_side_with_espn
from ai_coupon_engine import (
    build_ai_coupons_payload,
    compute_match_posterior,
    export_match_eval,
    _extract_signal_weights,
    _dixon_coles_probs,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "docs", "data")
LATEST_PATH = os.path.join(DATA_DIR, "latest.json")
HISTORY_PATH = os.path.join(DATA_DIR, "history_odds.json")
PUBLIC_PATH = os.path.join(DATA_DIR, "sportoto_public.json")
INJURIES_PATH = os.path.join(DATA_DIR, "injuries.json")
BULLETIN_PATH = os.path.join(DATA_DIR, "sportoto_bulletin.json")

ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()
TSI = timezone(timedelta(hours=3))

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

LEAGUE_NAME_TO_META = {
    "Süper Lig": ("soccer_turkey_super_league", "tr"),
    "Premier Lig": ("soccer_epl", "top5"),
    "La Liga": ("soccer_spain_la_liga", "top5"),
    "Serie A": ("soccer_italy_serie_a", "top5"),
    "Bundesliga": ("soccer_germany_bundesliga", "top5"),
    "Ligue 1": ("soccer_france_ligue_one", "top5"),
    "Eredivisie": ("soccer_netherlands_eredivisie", "other"),
    "Primeira Liga": ("soccer_portugal_primeira_liga", "other"),
    "UCL": ("soccer_uefa_champs_league", "euro"),
    "UEL": ("soccer_uefa_europa_league", "euro"),
    "UECL": ("soccer_uefa_europa_conference_league", "euro"),
    "DFB-Pokal": ("sportoto_cup", "euro"),
    "Coppa Italia": ("sportoto_cup", "euro"),
    "FA Cup": ("sportoto_cup", "euro"),
    "Carabao Cup": ("sportoto_cup", "euro"),
    "Copa del Rey": ("sportoto_cup", "euro"),
    "Coupe de France": ("sportoto_cup", "euro"),
    "Türkiye Kupası": ("sportoto_cup", "tr"),
}


def http_get_json(url, timeout=15):
    req = Request(url, headers={"User-Agent": "TotoRadar/5.0"})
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


def detect_league_for_unmatched(home, away, league_hint, all_profiles):
    """Eşleşmeyen Spor Toto maçının gerçek ligini (La Liga, EPL, Süper Lig vb.) tespit eder; lig maçını asla Kupa yapmaz."""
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

    def pack_side(p, opp_p, team_name, opp_name, venue_key):
        if not p:
            return None
        rd, m14, rdet = compute_espn_rest(
            team_name, match_commence_utc, espn_data, opponent_name=opp_name, return_detail=True
        )
        return {
            "rank": p["rank"],
            "pts": p["pts"],
            "form_all": p["form_all"],
            "form_venue": p[venue_key],
            "last10": p.get("last10"),
            "last5_home": p.get("last5_home"),
            "last5_away": p.get("last5_away"),
            "npxg_pg": p["npxg_pg"],
            "npxga_pg": p["npxga_pg"],
            "luck_goals": p["luck_goals"],
            "concede_luck": p.get("concede_luck"),
            "xg_compare": p.get("xg_compare"),
            "archetype": p["archetype"],
            "styles": p["styles"],
            "rest_days": rd,
            "matches_14d": m14,
            "rest_detail": rdet,
            "stakes_label": p["stakes_label"],
            "stakes_score": p["stakes_score"],
            "uefa_context": p.get("uefa_context"),
            "residual_vs_opp_style": p.get("arch_residuals", {}).get(opp_p["archetype"]) if opp_p else None,
            "injuries": lookup_team_injuries(team_name, opp_inj_pool, injuries_map),
        }

    xg_src = (hp or ap)["xg_source"]
    return {
        "xg_source": xg_src,
        "home": pack_side(hp, ap, home_name, away_name, "form_h"),
        "away": pack_side(ap, hp, away_name, home_name, "form_a"),
    }


def fallback_tactical_block(home_name, away_name, prev_sides, opp_inj_pool, injuries_map, espn_data=None, match_commence_utc=None):
    """Yerel ağda Football-Data/Understat erişilemezse önceki latest.json taktik profilini koruyup canlı ESPN/sakatlık ile tazeler."""
    if not prev_sides:
        return None
    hk = match_team_key(home_name, prev_sides.keys())
    ak = match_team_key(away_name, prev_sides.keys())
    if not hk and not ak:
        return None

    def refresh_side(k, team_name, opp_name):
        if not k:
            return None
        raw_side, _ = prev_sides[k]
        s = dict(raw_side)
        rd, m14, rdet = compute_espn_rest(
            team_name, match_commence_utc, espn_data, opponent_name=opp_name, return_detail=True
        )
        s["rest_days"] = rd
        s["matches_14d"] = m14
        s["rest_detail"] = rdet
        live_inj = lookup_team_injuries(team_name, opp_inj_pool, injuries_map)
        if live_inj:
            s["injuries"] = live_inj
        return s

    xg_src = prev_sides[hk or ak][1]
    return {
        "xg_source": xg_src,
        "home": refresh_side(hk, home_name, away_name),
        "away": refresh_side(ak, away_name, home_name),
    }


def enrich_matches_deep(matches_out, espn_data, flat_injuries, injuries_map, now_utc):
    """
    Tüm Spor Toto maçları ve eksik profili olan maçlar için canlı ESPN son 10 maç karnesi,
    doğrulanmış dinlenme aralığı, 28-metrik xG/stil ve güncel sakatlıkları tamamlar.
    Ayrıca tüm diğer maçların dinlenme günlerini de canlı ESPN takvimiyle tazeler.
    """
    # 1. Önce tüm maçlarda dinlenme gününü ve logoları hızlıca (ek HTTP olmadan) canlı ESPN'den tazele
    for m in matches_out:
        try:
            ct_utc = datetime.fromisoformat(m["commence_time"]).astimezone(timezone.utc)
        except Exception:
            ct_utc = now_utc
        tac = m.get("tactical")
        if tac:
            if tac.get("home"):
                rd, m14, rdet = compute_espn_rest(m["home"], ct_utc, espn_data, opponent_name=m["away"], return_detail=True)
                if rd is not None:
                    tac["home"]["rest_days"] = rd
                    tac["home"]["matches_14d"] = m14
                    tac["home"]["rest_detail"] = rdet
                injs = lookup_team_injuries(m["home"], flat_injuries, injuries_map)
                if injs or "injuries" not in tac["home"]:
                    tac["home"]["injuries"] = injs
            if tac.get("away"):
                rd, m14, rdet = compute_espn_rest(m["away"], ct_utc, espn_data, opponent_name=m["home"], return_detail=True)
                if rd is not None:
                    tac["away"]["rest_days"] = rd
                    tac["away"]["matches_14d"] = m14
                    tac["away"]["rest_detail"] = rdet
                injs = lookup_team_injuries(m["away"], flat_injuries, injuries_map)
                if injs or "injuries" not in tac["away"]:
                    tac["away"]["injuries"] = injs
        if not m.get("home_logo"):
            m["home_logo"] = lookup_espn_logo(m["home"], espn_data)
        if not m.get("away_logo"):
            m["away_logo"] = lookup_espn_logo(m["away"], espn_data)

    # 2. Spor Toto maçları (tümü) + eksik profilli maçlar için derin ESPN schedule + boxscore zenginleştirmesi
    toto_targets = [m for m in matches_out if m.get("in_sportoto")]
    other_targets = [
        m for m in matches_out
        if not m.get("in_sportoto") and (
            not (m.get("tactical") and m["tactical"].get("home") and m["tactical"].get("away"))
            or not (m["tactical"]["home"].get("last10") and m["tactical"]["away"].get("last10"))
        )
    ][:20]

    def process_match(m):
        try:
            ct_utc = datetime.fromisoformat(m["commence_time"]).astimezone(timezone.utc)
        except Exception:
            ct_utc = now_utc
        tac = dict(m.get("tactical") or {"xg_source": None, "home": None, "away": None})
        cur_src = tac.get("xg_source") or ""
        is_toto = bool(m.get("in_sportoto"))
        if is_toto and ("Vekil" in cur_src or "ESPN" in cur_src or "Skor Profili" in cur_src):
            tac["home"] = None
            tac["away"] = None
            tac["xg_source"] = None
        h_side, h_src = enrich_side_with_espn(
            m["home"], tac.get("home"), espn_data, now_utc, "form_h",
            match_commence_utc=ct_utc, opponent_name=m["away"], force_deep=is_toto,
        )
        a_side, a_src = enrich_side_with_espn(
            m["away"], tac.get("away"), espn_data, now_utc, "form_a",
            match_commence_utc=ct_utc, opponent_name=m["home"], force_deep=is_toto,
        )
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

    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(process_match, toto_targets + other_targets))


def estimate_probs_from_tactical(hp, ap):
    """Oranlar henüz açılmadıysa iki takımın npxG/npxGA farkından Dixon-Coles tabanlı 1/X/2 tahmini üretir."""
    if not hp or not ap:
        return {"1": 38.0, "X": 29.0, "2": 33.0}
    lam_h = max(0.35, min(3.4, (float(hp["npxg_pg"]) + float(ap["npxga_pg"])) / 2.0 * 1.10))
    lam_a = max(0.30, min(3.2, (float(ap["npxg_pg"]) + float(hp["npxga_pg"])) / 2.0 * 0.91))
    dc = _dixon_coles_probs(lam_h, lam_a, rho=-0.095)
    return {k: round(dc[k] * 100.0, 1) for k in ("1", "X", "2")}


def _build_unmatched_toto_match(bm, now_utc, all_profiles, flat_profiles, prev_sides, all_injuries, flat_injuries, injuries_map, espn_data, history, active_ids):
    """Odds API'de henüz bulunmayan (veya 0-kredili tazelemede yeni açılan) Spor Toto maçını eksiksiz kurar."""
    no = bm.get("no")
    ct_iso = bm.get("commence_time")
    ct_utc_bm = None
    if ct_iso:
        try:
            ct_utc_bm = datetime.fromisoformat(ct_iso).astimezone(timezone.utc)
            if ct_utc_bm <= now_utc:
                return None
        except Exception:
            pass

    lk, lname, grp = detect_league_for_unmatched(bm["home"], bm["away"], bm.get("league_hint"), all_profiles)
    lpool = all_profiles.get(lk) or flat_profiles
    hk = match_team_key(bm["home"], lpool.keys()) if lpool else None
    ak = match_team_key(bm["away"], lpool.keys()) if lpool else None
    hp = lpool[hk] if hk else (flat_profiles.get(match_team_key(bm["home"], flat_profiles.keys())) if flat_profiles else None)
    ap = lpool[ak] if ak else (flat_profiles.get(match_team_key(bm["away"], flat_profiles.keys())) if flat_profiles else None)

    tactical_bm = build_tactical_block(
        bm["home"], bm["away"], hp, ap,
        all_injuries.get(lk) or flat_injuries, injuries_map,
        espn_data=espn_data, match_commence_utc=ct_utc_bm,
    )
    if not tactical_bm:
        tactical_bm = fallback_tactical_block(
            bm["home"], bm["away"], prev_sides,
            all_injuries.get(lk) or flat_injuries, injuries_map,
            espn_data=espn_data, match_commence_utc=ct_utc_bm,
        )

    has_p = all(bm.get(k) is not None for k in ("1", "X", "2"))
    st_id = f"st_official_{no}_{_norm(bm['home'])[:8]}_{_norm(bm['away'])[:8]}"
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
        prob_bm = estimate_probs_from_tactical(src_hp, src_ap) if (src_hp and src_ap) else ({k: bm[k] for k in ("1", "X", "2")} if has_p else {"1": 38.0, "X": 29.0, "2": 33.0})
        open_bm = prob_bm
        delta_bm = {"1": 0.0, "X": 0.0, "2": 0.0}
        odds_bm = {"1": 0.0, "X": 0.0, "2": 0.0}
        overround_bm = 0.0
        book_bm = "xG Model Tahmini (Oran Bekleniyor)" if (src_hp and src_ap) else "Resmî Bülten (Oran Bekleniyor)"
        edge_bm = {k: round(prob_bm[k] / max(float(bm[k]), 0.5), 2) for k in ("1", "X", "2")} if (has_p and src_hp and src_ap) else None

    return {
        "id": st_id,
        "league_key": lk,
        "league_name": lname,
        "group": grp,
        "in_sportoto": True,
        "toto_no": no,
        "commence_time": ct_iso or (datetime.now(TSI) + timedelta(days=2)).isoformat(),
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
        "tactical": tactical_bm,
        "notes": "",
    }


def _attach_ai_evals(matches_out, rps_signals):
    """Her maça kendi posterior + sapma bandı (ai_eval) özetini ekler."""
    weights = _extract_signal_weights(rps_signals)
    for m in matches_out:
        # Oran yoksa ama enrich_matches_deep taktik profil eklediyse ön tahmini tazele
        if not ((m.get("odds") or {}).get("1", 0) > 1.0):
            tac = m.get("tactical") or {}
            th, ta = tac.get("home"), tac.get("away")
            if th and ta and "npxg_pg" in th and "npxg_pg" in ta:
                m["prob_sharp"] = estimate_probs_from_tactical(th, ta)
                m["opening_prob"] = m["prob_sharp"]
                if m.get("public_pct"):
                    m["edge"] = {k: round(m["prob_sharp"][k] / max(float(m["public_pct"][k]), 0.5), 2) for k in ("1", "X", "2")}
        post = compute_match_posterior(m, weights)
        m["ai_eval"] = export_match_eval(post)


def _extract_bulletin_meta(st_bulletin):
    st_first_kickoff = None
    st_week = None
    if st_bulletin:
        st_dts = [bm["commence_time"] for bm in st_bulletin if bm.get("commence_time")]
        if st_dts:
            st_first_kickoff = min(st_dts, key=lambda s: datetime.fromisoformat(s).timestamp())
        for bm in st_bulletin:
            if bm.get("week_title"):
                st_week = bm["week_title"]
                break
    return st_first_kickoff, st_week


def _load_prev_cache():
    prev_payload = {}
    prev_sides = {}
    if os.path.exists(LATEST_PATH):
        try:
            prev_payload = json.load(open(LATEST_PATH, encoding="utf-8"))
            for pm in prev_payload.get("matches") or []:
                pt = pm.get("tactical")
                if pt:
                    xsrc = pt.get("xg_source") or "Önbellek"
                    if pt.get("home") and pm.get("home"):
                        prev_sides[pm["home"]] = (pt["home"], xsrc)
                    if pt.get("away") and pm.get("away"):
                        prev_sides[pm["away"]] = (pt["away"], xsrc)
        except Exception:
            prev_payload = {}
    return prev_payload, prev_sides


def run_refresh_free():
    """
    0 Odds API kredisi harcayarak:
    - Yeni açılan Spor Toto bültenini anında yakalayıp 15 maçı ekler (ESPN 0-kredili oran + xG ön tahmin),
    - Başlayan maçları temizler,
    - Son 10 maç karnesi, ESPN dinlenme aralığı, sakat/cezalı, oyun stilleri ve xG-gol kıyasını tazeler,
    - 80 / 160 / 320 TL sapma-hesaplı AI Rehberini yeniden hesaplar.
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    now_utc = datetime.now(timezone.utc)
    history = json.load(open(HISTORY_PATH, encoding="utf-8")) if os.path.exists(HISTORY_PATH) else {}
    public_map = json.load(open(PUBLIC_PATH, encoding="utf-8")) if os.path.exists(PUBLIC_PATH) else {}
    injuries_map = json.load(open(INJURIES_PATH, encoding="utf-8")) if os.path.exists(INJURIES_PATH) else {}
    prev_payload, prev_sides = _load_prev_cache()
    prev_meta = prev_payload.get("meta") or {}

    st_bulletin, st_status = fetch_sportoto_bulletin(BULLETIN_PATH)
    print(f"Spor Toto bülteninden {len(st_bulletin)} maç çekildi. Kaynak: {st_status}")

    # 0-kredili taktik profiller + sakatlıklar + ESPN canlı takvim
    all_profiles = {}
    for sk, _, _ in LEAGUES[:8]:
        try:
            all_profiles[sk] = build_league_profiles(sk, now_utc)
        except Exception as e:
            print(f"[FAZ2 ATLA] {sk}: {e}")
            all_profiles[sk] = {}
    secondary_profiles = build_secondary_profiles(now_utc)
    flat_profiles = dict(secondary_profiles)
    for profs in all_profiles.values():
        flat_profiles.update(profs)

    all_injuries = fetch_all_injuries_parallel()
    flat_injuries = {}
    for injs in all_injuries.values():
        flat_injuries.update(injs)

    espn_data = build_espn_data(now_utc)

    matches_out = []
    active_ids = set()
    matched_toto_nos = set()

    for m in prev_payload.get("matches") or []:
        try:
            ct_utc = datetime.fromisoformat(m["commence_time"]).astimezone(timezone.utc)
            if ct_utc <= now_utc:
                continue
        except Exception:
            continue

        # Eski bültenden kalma st_official_* kaydı artık yeni bültende değilse bırak
        is_old_st_placeholder = str(m.get("id", "")).startswith("st_official_")
        pub = (
            public_map.get(m["id"])
            or public_map.get(f"{m['home']} - {m['away']}")
            or (match_sportoto_entry(m["home"], m["away"], st_bulletin, commence_utc=ct_utc) if st_bulletin else None)
        )
        if is_old_st_placeholder and not pub:
            continue

        m = dict(m)
        m.pop("weather", None)
        m.pop("h2h", None)

        if pub:
            m["in_sportoto"] = True
            m["toto_no"] = pub.get("no")
            if m["toto_no"] is not None:
                matched_toto_nos.add(m["toto_no"])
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

        # Oran yoksa ESPN 0-kredili oran dene
        if not ((m.get("odds") or {}).get("1", 0) > 1.0):
            espn_odds = fetch_espn_event_odds(m["home"], m["away"], ct_utc, espn_data)
            if espn_odds:
                o1, ox, o2 = espn_odds["odds"]
                prob_new, over_new = devig_1x2(o1, ox, o2)
                m["sharp_book"] = espn_odds["book"]
                m["odds"] = {"1": round(o1, 2), "X": round(ox, 2), "2": round(o2, 2)}
                m["overround_pct"] = over_new
                m["prob_sharp"] = prob_new
                if m.get("public_pct"):
                    m["edge"] = {k: round(prob_new[k] / max(float(m["public_pct"][k]), 0.5), 2) for k in ("1", "X", "2")}

        # Mevcut maçın taktik profilini güncel CSV/Understat ile tazele
        lpool = all_profiles.get(m.get("league_key")) or flat_profiles
        if lpool:
            hk = match_team_key(m["home"], lpool.keys())
            ak = match_team_key(m["away"], lpool.keys())
            hp = lpool[hk] if hk else flat_profiles.get(match_team_key(m["home"], flat_profiles.keys()))
            ap = lpool[ak] if ak else flat_profiles.get(match_team_key(m["away"], flat_profiles.keys()))
            if hp or ap:
                m["tactical"] = build_tactical_block(
                    m["home"], m["away"], hp, ap,
                    all_injuries.get(m.get("league_key")) or flat_injuries, injuries_map,
                    espn_data=espn_data, match_commence_utc=ct_utc,
                )

        active_ids.add(m["id"])
        matches_out.append(m)

    # Yeni açılan Spor Toto bülteninde olup prev_payload'da olmayan TÜM maçları 0 krediyle anında ekle!
    for bm in st_bulletin:
        if bm.get("no") in matched_toto_nos:
            continue
        built = _build_unmatched_toto_match(
            bm, now_utc, all_profiles, flat_profiles, prev_sides,
            all_injuries, flat_injuries, injuries_map, espn_data, history, active_ids,
        )
        if built:
            matches_out.append(built)

    matches_out.sort(key=lambda m: (0 if m["in_sportoto"] else 1, m["toto_no"] or 99, m["commence_time"]))
    enrich_matches_deep(matches_out, espn_data, flat_injuries, injuries_map, now_utc)

    rps_signals = prev_meta.get("rps_signals")
    if not rps_signals or not rps_signals.get("signals"):
        rps_signals = build_rps_signal_feedback(all_faz3=None, now_utc=now_utc)

    _attach_ai_evals(matches_out, rps_signals)
    toto_matches = [m for m in matches_out if m.get("in_sportoto")]
    ai_coupons = build_ai_coupons_payload(toto_matches, rps_signals)

    history = {k: v for k, v in history.items() if k in active_ids}
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

    st_first_kickoff, st_week = _extract_bulletin_meta(st_bulletin)
    toto_full = sum(1 for m in toto_matches if m.get("tactical") and m["tactical"].get("home") and m["tactical"].get("away"))
    engine_status = f"ESPN: {espn_data['n_teams']} logo / {espn_data['n_events']} maç · Spor Toto profil: {toto_full}/{len(toto_matches)} · Sakatlık: {len(flat_injuries)} takım"
    print(f"Motor durumu: {engine_status}")

    payload = {
        "meta": {
            "version": "5.1",
            "updated_at": datetime.now(TSI).isoformat(timespec="seconds"),
            "source": "The Odds API (500 Kredi) + Understat + Football-Data + ESPN + SportsGambler + SporToto",
            "odds_credits_remaining": prev_meta.get("odds_credits_remaining"),
            "odds_credits_used": prev_meta.get("odds_credits_used"),
            "week_label": f"{len(matches_out)} Aktif Maç",
            "sportoto_week": st_week,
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
    print(f"OK v5.1 (--refresh-free): {len(matches_out)} aktif maç ({len(toto_matches)} Spor Toto), 0 kredi harcandı.")
    return 0


def _run_preflight_tests():
    """Odds API kredisi harcamadan önce tüm çevrimdışı regresyon testlerini çalıştırır."""
    import unittest
    import test_engines
    suite = unittest.defaultTestLoader.loadTestsFromModule(test_engines)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    return res.wasSuccessful()


def main():
    parser = argparse.ArgumentParser(description="TotoRadar v5.0 Veri ve Analiz Motoru")
    parser.add_argument("--refresh-free", action="store_true", help="Odds API kotası harcamadan ücretsiz kaynakları, yeni bülteni ve AI rehberi yeniler")
    parser.add_argument("--force-odds", action="store_true", help="Düşük kredi korumasını atlayıp Odds API çağrısı yap")
    parser.add_argument("--skip-tests", action="store_true", help="Ön regresyon testlerini atla")
    args, _ = parser.parse_known_args()
    if not args.skip_tests:
        if not _run_preflight_tests():
            print("HATA: Regresyon testleri başarısız — Odds API kredisi harcanmadan durduruldu!")
            return 1
    if args.refresh_free:
        return run_refresh_free()

    os.makedirs(DATA_DIR, exist_ok=True)
    if not ODDS_API_KEY:
        print("UYARI: ODDS_API_KEY yok; 0-kredili tazelemeye geçiliyor.")
        return run_refresh_free()

    prev_payload, prev_sides = _load_prev_cache()
    prev_meta = prev_payload.get("meta") or {}
    prev_rps = prev_meta.get("rps_backtest") or []

    # 500 kredi güvenlik tamponu: 22 ve altı kredi kaldıysa kotayı koruyup 0-kredili tazelemeye geç
    rem_cached = prev_meta.get("odds_credits_remaining")
    if not args.force_odds and isinstance(rem_cached, int) and rem_cached <= 22:
        print(f"KREDİ KORUMASI: Yalnızca {rem_cached} kredi kaldı; 0-kredili --refresh-free çalıştırılıyor.")
        return run_refresh_free()

    history = json.load(open(HISTORY_PATH, encoding="utf-8")) if os.path.exists(HISTORY_PATH) else {}
    public_map = json.load(open(PUBLIC_PATH, encoding="utf-8")) if os.path.exists(PUBLIC_PATH) else {}
    injuries_map = json.load(open(INJURIES_PATH, encoding="utf-8")) if os.path.exists(INJURIES_PATH) else {}

    now_utc = datetime.now(timezone.utc)
    horizon = now_utc + timedelta(days=10)

    matches_out = []
    active_ids = set()
    matched_toto_nos = set()
    credits_rem = credits_used = None
    all_profiles = {}
    all_faz3 = {}
    rps_by_league = []

    st_bulletin, st_status = fetch_sportoto_bulletin(BULLETIN_PATH)
    print(f"Spor Toto bülteninden {len(st_bulletin)} maç çekildi. Kaynak: {st_status}")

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
    if not rps_by_league and prev_rps:
        rps_by_league = prev_rps

    for sport_key, league_name, grp in LEAGUES:
        # KESİN KURAL: Daima regions=eu&markets=h2h&oddsFormat=decimal (lig başı 1 kredi!)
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

        league_pool = all_profiles.get(sport_key) or flat_profiles

        for ev in events:
            try:
                ct_utc = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            except Exception:
                continue
            # KESİN KURAL: Başlayan maçı anında sil!
            if ct_utc <= now_utc:
                continue

            pub = (
                public_map.get(ev["id"])
                or public_map.get(f"{ev['home_team']} - {ev['away_team']}")
                or match_sportoto_entry(ev["home_team"], ev["away_team"], st_bulletin, commence_utc=ct_utc)
            )
            # Normal lig maçları 10 gün ufuklu; yeni açılan Spor Toto maçları >10 gün uzakta olsa bile alınır!
            if ct_utc > horizon and not pub:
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

            hk = match_team_key(ev["home_team"], league_pool.keys()) if league_pool else None
            ak = match_team_key(ev["away_team"], league_pool.keys()) if league_pool else None
            hp = league_pool[hk] if hk else (flat_profiles.get(match_team_key(ev["home_team"], flat_profiles.keys())) if flat_profiles else None)
            ap = league_pool[ak] if ak else (flat_profiles.get(match_team_key(ev["away_team"], flat_profiles.keys())) if flat_profiles else None)
            tactical = build_tactical_block(
                ev["home_team"], ev["away_team"], hp, ap,
                all_injuries.get(sport_key) or flat_injuries, injuries_map,
                espn_data=espn_data, match_commence_utc=ct_utc,
            )
            if not tactical:
                tactical = fallback_tactical_block(
                    ev["home_team"], ev["away_team"], prev_sides,
                    all_injuries.get(sport_key) or flat_injuries, injuries_map,
                    espn_data=espn_data, match_commence_utc=ct_utc,
                )

            matches_out.append({
                "id": eid,
                "league_key": sport_key,
                "league_name": league_name,
                "group": grp,
                "in_sportoto": in_toto,
                "toto_no": toto_no,
                "commence_time": ct_utc.astimezone(TSI).isoformat(),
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
                "tactical": tactical,
                "notes": "",
            })

    # Odds API'de henüz olmayan resmî Spor Toto maçlarını ekle
    for bm in st_bulletin:
        if bm.get("no") in matched_toto_nos:
            continue
        built = _build_unmatched_toto_match(
            bm, now_utc, all_profiles, flat_profiles, prev_sides,
            all_injuries, flat_injuries, injuries_map, espn_data, history, active_ids,
        )
        if built:
            matches_out.append(built)

    matches_out.sort(key=lambda m: (0 if m["in_sportoto"] else 1, m["toto_no"] or 99, m["commence_time"]))
    enrich_matches_deep(matches_out, espn_data, flat_injuries, injuries_map, now_utc)
    rps_signals = build_rps_signal_feedback(all_faz3=all_faz3, now_utc=now_utc)
    _attach_ai_evals(matches_out, rps_signals)
    toto_matches = [m for m in matches_out if m.get("in_sportoto")]
    ai_coupons = build_ai_coupons_payload(toto_matches, rps_signals)

    history = {k: v for k, v in history.items() if k in active_ids}
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

    st_first_kickoff, st_week = _extract_bulletin_meta(st_bulletin)
    toto_full = sum(1 for m in toto_matches if m.get("tactical") and m["tactical"].get("home") and m["tactical"].get("away"))
    xg_lbl = f"{n_profs} takım" if n_profs else f"{len(prev_sides)} takım (önbellek)"
    engine_status = f"ESPN: {espn_data['n_teams']} logo / {espn_data['n_events']} maç · xG/Stil: {xg_lbl} · Spor Toto: {toto_full}/{len(toto_matches)} · Sakatlık: {len(flat_injuries)} takım"
    print(f"Motor durumu: {engine_status}")

    payload = {
        "meta": {
            "version": "5.1",
            "updated_at": datetime.now(TSI).isoformat(timespec="seconds"),
            "source": "The Odds API (500 Kredi) + Understat + Football-Data + ESPN + SportsGambler + SporToto",
            "odds_credits_remaining": int(credits_rem) if credits_rem is not None else prev_meta.get("odds_credits_remaining"),
            "odds_credits_used": int(credits_used) if credits_used is not None else prev_meta.get("odds_credits_used"),
            "week_label": f"{len(matches_out)} Aktif Maç",
            "sportoto_week": st_week,
            "sportoto_status": st_status,
            "sportoto_first_kickoff": st_first_kickoff,
            "engine_status": engine_status,
            "rps_signals": rps_signals,
            "rps_backtest": rps_by_league,
        },
        "ai_coupons": ai_coupons,
        "matches": matches_out,
    }
    with open(LATEST_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"OK v5.1: {len(matches_out)} aktif maç ({len(toto_matches)} Spor Toto) kaydedildi. Kalan kredi: {credits_rem}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
