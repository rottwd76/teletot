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

def _parse_espn_scoreboard(data, comp_slug=""):
    logos = {}
    dates = {}
    upcoming = []
    completed_ids = set()
    for ev in data.get("events", []):
        ev_id = str(ev.get("id") or "").strip()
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
        home_name = away_name = None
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
            ha = (c.get("homeAway") or "").lower()
            if ha == "home":
                home_name = name
            elif ha == "away":
                away_name = name
        if is_completed and ev_id:
            completed_ids.add(ev_id)
        elif not is_completed and ev_id and home_name and away_name:
            upcoming.append({
                "comp": comp_slug,
                "event_id": ev_id,
                "dt": ev_dt,
                "home": home_name,
                "away": away_name,
            })
    return logos, dates, completed_ids, upcoming


def _month_keys(start_dt, end_dt):
    """[start_dt, end_dt] aralığını kapsayan benzersiz YYYYMM ay dizgelerini döndürür."""
    keys = []
    cur = datetime(start_dt.year, start_dt.month, 1, tzinfo=timezone.utc)
    last = datetime(end_dt.year, end_dt.month, 1, tzinfo=timezone.utc)
    while cur <= last:
        keys.append(cur.strftime("%Y%m"))
        if cur.month == 12:
            cur = datetime(cur.year + 1, 1, 1, tzinfo=timezone.utc)
        else:
            cur = datetime(cur.year, cur.month + 1, 1, tzinfo=timezone.utc)
    return keys


def build_espn_data(now_utc):
    """Son 21 günde tamamlanan tüm resmi maç tarihlerini, yaklaşan kupa/lig fikstürlerini ve resmî logoları ESPN'den çeker."""
    months = _month_keys(now_utc - timedelta(days=21), now_utc + timedelta(days=10))

    all_logos = {}
    all_dates = {}
    completed_ids = set()
    seen_upcoming = set()
    upcoming = []

    def fetch_teams_slug(slug):
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/teams?limit=100"
        try:
            return _parse_espn_teams(_get_json(url))
        except Exception:
            return {}

    def fetch_sb_slug_month(slug, ym):
        # Not: ESPN soccer scoreboard YYYYMMDD-YYYYMMDD aralığında HTTP 400 döndürür; YYYYMM aylık sorgu tam ay verisini verir.
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={ym}"
        try:
            return _parse_espn_scoreboard(_get_json(url), comp_slug=slug)
        except Exception:
            return {}, {}, set(), []

    with ThreadPoolExecutor(max_workers=8) as ex:
        f_teams = [ex.submit(fetch_teams_slug, s) for s in ESPN_TEAM_LEAGUES]
        f_sbs = [ex.submit(fetch_sb_slug_month, s, ym) for s in ESPN_SCOREBOARD_COMPS for ym in months]
        for f in as_completed(f_teams):
            all_logos.update(f.result())
        for f in as_completed(f_sbs):
            lgs, dts, c_ids, up_list = f.result()
            all_logos.update(lgs)
            completed_ids.update(c_ids)
            for k, v in dts.items():
                all_dates.setdefault(k, []).extend(v)
            for u in up_list:
                uk = (u["comp"], u["event_id"])
                if uk not in seen_upcoming:
                    seen_upcoming.add(uk)
                    upcoming.append(u)

    # Her takımın tarihlerini tekilleştirip sırala
    for k in list(all_dates.keys()):
        all_dates[k] = sorted(set(all_dates[k]))

    return {
        "logos": all_logos,
        "dates": all_dates,
        "upcoming": upcoming,
        "n_teams": len(all_logos),
        "n_events": len(completed_ids),
    }


def american_to_decimal(val):
    """Amerikan oranını (+225, -125, 'EVEN') ondalık (Avrupa) orana çevirir."""
    if val is None:
        return None
    s = str(val).strip().upper()
    if not s:
        return None
    if s in ("EVEN", "EV", "PK"):
        return 2.0
    try:
        v = float(s)
    except ValueError:
        return None
    if v == 0:
        return None
    if v > 0:
        return round(1.0 + v / 100.0, 4)
    return round(1.0 + 100.0 / abs(v), 4)


def _extract_pickcenter_1x2(pickcenter):
    """ESPN summary pickcenter listesinden 1-X-2 kapanış ve (varsa) açılış ondalık oranlarını çıkarır."""
    for pc in pickcenter or []:
        prov = ((pc.get("provider") or {}).get("name") or "ESPN Bet").strip()
        ml = pc.get("moneyline") or {}
        o1 = american_to_decimal(((ml.get("home") or {}).get("close") or {}).get("odds")) or american_to_decimal((pc.get("homeTeamOdds") or {}).get("moneyLine"))
        ox = american_to_decimal(((ml.get("draw") or {}).get("close") or {}).get("odds")) or american_to_decimal((pc.get("drawOdds") or {}).get("moneyLine"))
        o2 = american_to_decimal(((ml.get("away") or {}).get("close") or {}).get("odds")) or american_to_decimal((pc.get("awayTeamOdds") or {}).get("moneyLine"))
        if o1 and ox and o2 and min(o1, ox, o2) > 1.01:
            oo1 = american_to_decimal(((ml.get("home") or {}).get("open") or {}).get("odds"))
            oox = american_to_decimal(((ml.get("draw") or {}).get("open") or {}).get("odds"))
            oo2 = american_to_decimal(((ml.get("away") or {}).get("open") or {}).get("odds"))
            open_triple = (oo1, oox, oo2) if (oo1 and oox and oo2 and min(oo1, oox, oo2) > 1.01) else None
            return {
                "book": f"{prov} (ESPN · 0 Kredi)",
                "odds": (o1, ox, o2),
                "open_odds": open_triple,
            }
    return None


def fetch_espn_event_odds(home_name, away_name, commence_utc, espn_data):
    """
    The Odds API'de yer almayan kupa/bülten maçları için (0 kredi harcayarak) ESPN summary/pickcenter
    üzerinden gerçek 1X2 bahis oranlarını çeker. Bulunamazsa None döner.
    """
    upcoming = (espn_data or {}).get("upcoming") or []
    if not upcoming:
        return None
    cand = None
    for u in upcoming:
        if commence_utc is not None and abs((u["dt"] - commence_utc).total_seconds()) > 72 * 3600:
            continue
        mh = match_team_key(home_name, [u["home"]])
        ma = match_team_key(away_name, [u["away"]])
        if mh and ma:
            cand = u
            break
    if not cand:
        return None
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{cand['comp']}/summary?event={cand['event_id']}"
    try:
        summary = _get_json(url, timeout=10)
    except Exception:
        return None
    return _extract_pickcenter_1x2(summary.get("pickcenter"))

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
