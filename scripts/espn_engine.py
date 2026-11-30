#!/usr/bin/env python3
"""
TotoRadar v3.6 — ESPN Canlı Takvim (Dinlenme / 14G Yük) & Doğrulanmış Takım Logoları Motoru (0 TL)
- Kaynak: site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard & /teams
- 8 ana lig + 4 alt lig + 3 Avrupa kupası + 5 ulusal kupa -> toplam 20 organizasyon taranır.
- Dinlenme günü: (yaklaşan maç başlama saati - ESPN'de tamamlanmış son resmi maç saati) olarak hesaplanır.
- Takım logoları: Tahmini ID yok; doğrudan ESPN API'nin döndürdüğü resmî logo URL'si kullanılır.
"""

import json
import ssl
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from urllib.request import urlopen, Request

from tactical_engine import CHROME_HEADERS, match_team_key

ESPN_TEAM_LEAGUES = [
    "eng.1", "esp.1", "ita.1", "ger.1", "fra.1", "tur.1", "ned.1", "por.1",
    "eng.2", "ger.2", "ita.2", "esp.2",
]

ESPN_SCOREBOARD_COMPS = [
    "eng.1", "esp.1", "ita.1", "ger.1", "fra.1", "tur.1", "ned.1", "por.1",
    "eng.2", "ger.2", "ita.2", "esp.2",
    "uefa.champions", "uefa.europa", "uefa.europa.conf",
    "ger.dfb_pokal", "ita.coppa_italia", "eng.fa", "eng.league_cup", "esp.copa_del_rey",
]

def _get_json(url, timeout=12):
    req = Request(url, headers=CHROME_HEADERS)
    ctx = ssl._create_unverified_context()
    with urlopen(req, timeout=timeout, context=ctx) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore"))

def _parse_espn_teams(data):
    logos = {}
    for sp in data.get("sports", []):
        for lg in sp.get("leagues", []):
            for item in lg.get("teams", []):
                t = item.get("team", {})
                name = (t.get("displayName") or t.get("name") or "").strip()
                logo_list = t.get("logos") or []
                href = logo_list[0].get("href") if logo_list else t.get("logo")
                if name and href:
                    logos[name] = href
    return logos

def _parse_espn_scoreboard(data):
    logos = {}
    dates = {}
    n_events = 0
    for ev in data.get("events", []):
        ev_date_str = ev.get("date")
        if not ev_date_str:
            continue
        try:
            ev_dt = datetime.fromisoformat(ev_date_str.replace("Z", "+00:00"))
        except Exception:
            continue
        comps = ev.get("competitions") or []
        if not comps:
            continue
        comp = comps[0]
        st_type = (comp.get("status") or ev.get("status") or {}).get("type") or {}
        is_completed = bool(st_type.get("completed")) or st_type.get("state") == "post" or "FINAL" in str(st_type.get("name", "")).upper()
        for c in comp.get("competitors", []):
            t = c.get("team") or {}
            name = (t.get("displayName") or t.get("name") or "").strip()
            href = t.get("logo")
            if not href and t.get("logos"):
                href = t["logos"][0].get("href")
            if name and href:
                logos[name] = href
            if name and is_completed:
                dates.setdefault(name, []).append(ev_dt)
        if is_completed:
            n_events += 1
    return logos, dates, n_events

def build_espn_data(now_utc):
    """Son 21 günde tamamlanan tüm resmi maç tarihlerini ve resmî takım logolarını ESPN'den çeker."""
    start_str = (now_utc - timedelta(days=21)).strftime("%Y%m%d")
    end_str = now_utc.strftime("%Y%m%d")

    all_logos = {}
    all_dates = {}
    total_events = 0

    def fetch_teams_slug(slug):
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/teams?limit=100"
        try:
            return _parse_espn_teams(_get_json(url))
        except Exception:
            return {}

    def fetch_sb_slug(slug):
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={start_str}-{end_str}&limit=500"
        try:
            return _parse_espn_scoreboard(_get_json(url))
        except Exception:
            return {}, {}, 0

    with ThreadPoolExecutor(max_workers=6) as ex:
        f_teams = [ex.submit(fetch_teams_slug, s) for s in ESPN_TEAM_LEAGUES]
        f_sbs = [ex.submit(fetch_sb_slug, s) for s in ESPN_SCOREBOARD_COMPS]
        for f in as_completed(f_teams):
            all_logos.update(f.result())
        for f in as_completed(f_sbs):
            lgs, dts, cnt = f.result()
            all_logos.update(lgs)
            total_events += cnt
            for k, v in dts.items():
                all_dates.setdefault(k, []).extend(v)

    # Her takımın tarihlerini tekilleştirip sırala
    for k in list(all_dates.keys()):
        all_dates[k] = sorted(set(all_dates[k]))

    return {
        "logos": all_logos,
        "dates": all_dates,
        "n_teams": len(all_logos),
        "n_events": total_events,
    }

def lookup_espn_logo(team_name, espn_data):
    logos = (espn_data or {}).get("logos") or {}
    if not logos:
        return None
    k = match_team_key(team_name, logos.keys())
    return logos[k] if k else None

def compute_espn_rest(team_name, match_commence_utc, espn_data):
    """
    Yaklaşan maçın başlama saatine göre (lig + Avrupa + kupa dahil) gerçek dinlenme gününü
    ve son 14 gündeki resmi maç sayısını döndürür. Veri yoksa (None, None) döner.
    """
    dates_map = (espn_data or {}).get("dates") or {}
    if not dates_map or match_commence_utc is None:
        return None, None
    k = match_team_key(team_name, dates_map.keys())
    if not k:
        return None, None
    # Sadece bu maçtan önce oynanmış maçları al
    past = [d for d in dates_map[k] if d < match_commence_utc - timedelta(hours=3)]
    if not past:
        return None, None
    last_dt = past[-1]
    rest_days = max(0, int((match_commence_utc - last_dt).total_seconds() // 86400))
    matches_14d = sum(1 for d in past if 0 < (match_commence_utc - d).total_seconds() <= 14.5 * 86400)
    return rest_days, matches_14d
