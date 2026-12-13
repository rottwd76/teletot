#!/usr/bin/env python3
"""
TotoRadar v5.0 — ESPN Canlı Takvim (Dinlenme / 14G Yük), Son 10 Maç Karnesi & Logolar Motoru (0 TL)
- Kaynak: site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard & /teams & /schedule
- 29 organizasyon: ana ligler + 2. ligler + 3 Avrupa kupası + 8 ulusal kupa.
- Dinlenme günü: Tamamlanmış + devam eden + hedef maçtan önce planlı (ertelenmemiş) TÜM resmi maçları sayar;
  böylece aynı gün/hafta içi maçı olan takımlara sahte uzun dinlenme avantajı vermez!
- Son 10 maç karnesi: Tüm resmi maçlardan kronolojik skor ve G-B-M dökümü.
"""

import json
import ssl
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from urllib.request import urlopen, Request

from tactical_engine import CHROME_HEADERS, match_team_key

TSI = timezone(timedelta(hours=3))

ESPN_TEAM_LEAGUES = [
    "eng.1", "esp.1", "ita.1", "ger.1", "fra.1", "tur.1", "ned.1", "por.1",
    "bel.1", "gre.1", "aut.1", "nor.1", "sco.1",
    "eng.2", "ger.2", "ita.2", "esp.2", "fra.2",
    "uefa.champions", "uefa.europa", "uefa.europa.conf",
]

ESPN_SCOREBOARD_COMPS = [
    "eng.1", "esp.1", "ita.1", "ger.1", "fra.1", "tur.1", "ned.1", "por.1",
    "bel.1", "gre.1", "aut.1", "nor.1", "sco.1",
    "eng.2", "ger.2", "ita.2", "esp.2", "fra.2",
    "uefa.champions", "uefa.europa", "uefa.europa.conf",
    "ger.dfb_pokal", "ita.coppa_italia", "eng.fa", "eng.league_cup", "esp.copa_del_rey",
    "fra.coupe_de_france", "ned.cup", "por.taca.portugal",
]

ESPN_STANDINGS_LEAGUES = [
    "uefa.champions", "uefa.europa", "uefa.europa.conf",
    "eng.1", "esp.1", "ita.1", "ger.1", "fra.1", "tur.1", "ned.1", "por.1",
    "bel.1", "gre.1", "aut.1", "nor.1", "sco.1",
]

_COMP_SHORT = {
    "eng.1": "EPL", "esp.1": "LaLiga", "ita.1": "SerieA", "ger.1": "Bund",
    "fra.1": "L1", "tur.1": "SL", "ned.1": "Ered", "por.1": "LP",
    "bel.1": "BEL", "gre.1": "GRE", "aut.1": "AUT", "nor.1": "NOR", "sco.1": "SCO",
    "eng.2": "Champ", "ger.2": "2.BL", "ita.2": "SerB", "esp.2": "Seg", "fra.2": "L2",
    "uefa.champions": "UCL", "uefa.europa": "UEL", "uefa.europa.conf": "UECL",
    "ger.dfb_pokal": "Pokal", "ita.coppa_italia": "Coppa", "eng.fa": "FACup",
    "eng.league_cup": "EFL", "esp.copa_del_rey": "Copa",
    "fra.coupe_de_france": "CdF", "ned.cup": "KNVB", "por.taca.portugal": "Taça",
}

_EXCLUDED_STATUS_KW = ("POSTPONED", "CANCELED", "CANCELLED", "ABANDONED", "SUSPENDED")


def _get_json(url, timeout=12):
    req = Request(url, headers=CHROME_HEADERS)
    ctx = ssl._create_unverified_context()
    with urlopen(req, timeout=timeout, context=ctx) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore"))


def _is_excluded_status(st_type):
    name = str((st_type or {}).get("name") or "").upper()
    desc = str((st_type or {}).get("description") or "").upper()
    return any(kw in name or kw in desc for kw in _EXCLUDED_STATUS_KW)


def _parse_espn_teams(data, slug=""):
    logos = {}
    ids = {}
    for sp in data.get("sports", []):
        for lg in sp.get("leagues", []):
            for item in lg.get("teams", []):
                t = item.get("team", {})
                name = (t.get("displayName") or t.get("name") or "").strip()
                tid = str(t.get("id") or "").strip()
                logo_list = t.get("logos") or []
                href = logo_list[0].get("href") if logo_list else t.get("logo")
                if name and href:
                    logos[name] = href
                if name and tid and slug:
                    ids.setdefault(name, []).append((slug, tid))
    return logos, ids


def _parse_espn_standings(data):
    out = {}
    for ch in data.get("children", []):
        for e in (ch.get("standings") or {}).get("entries", []):
            name = ((e.get("team") or {}).get("displayName") or "").strip()
            if not name:
                continue
            smap = {s.get("name"): s.get("value") for s in (e.get("stats") or []) if s.get("name")}
            try:
                out[name] = {
                    "rank": int(float(smap.get("rank") or 0)),
                    "pts": int(float(smap.get("points") or 0)),
                    "gp": int(float(smap.get("gamesPlayed") or 0)),
                    "gf": int(float(smap.get("pointsFor") or 0)),
                    "ga": int(float(smap.get("pointsAgainst") or 0)),
                }
            except Exception:
                pass
    return out


def _parse_espn_scoreboard(data, comp_slug=""):
    """
    Scoreboard yanıtından logoları, tamamlanmış + devam eden + planlı (ertelenmemiş) maç tarihlerini
    ve yaklaşan fikstürleri ayrıştırır.
    """
    logos = {}
    dates = {}
    fixtures = {}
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
        if _is_excluded_status(st_type):
            continue

        state = str(st_type.get("state") or "").lower()
        is_completed = bool(st_type.get("completed")) or state == "post" or "FINAL" in str(st_type.get("name", "")).upper()
        if is_completed:
            state = "post"
        elif not state:
            state = "pre"

        home_name = away_name = None
        for c in comp.get("competitors", []):
            t = c.get("team") or {}
            name = (t.get("displayName") or t.get("name") or "").strip()
            href = t.get("logo")
            if not href and t.get("logos"):
                href = t["logos"][0].get("href")
            if name and href:
                logos[name] = href
            ha = (c.get("homeAway") or "").lower()
            if ha == "home":
                home_name = name
            elif ha == "away":
                away_name = name

        # Ertelenmemiş TÜM maçları (tamamlanmış, canlı/bugün oynanan ve planlı) dinlenme takvimine ekle!
        if home_name and away_name:
            dates.setdefault(home_name, []).append(ev_dt)
            dates.setdefault(away_name, []).append(ev_dt)
            fixtures.setdefault(home_name, []).append({
                "eid": ev_id, "dt": ev_dt, "opp": away_name,
                "comp": _COMP_SHORT.get(comp_slug, comp_slug), "state": state,
            })
            fixtures.setdefault(away_name, []).append({
                "eid": ev_id, "dt": ev_dt, "opp": home_name,
                "comp": _COMP_SHORT.get(comp_slug, comp_slug), "state": state,
            })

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
    return logos, dates, completed_ids, upcoming, fixtures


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
    """Son 25 günde oynanan + önümüzdeki 14 günde planlı tüm resmi maçları ve resmî logoları ESPN'den çeker."""
    months = _month_keys(now_utc - timedelta(days=25), now_utc + timedelta(days=14))

    all_logos = {}
    all_dates = {}
    all_fixtures = {}
    team_ids = {}
    standings = {}
    completed_ids = set()
    seen_upcoming = set()
    upcoming = []

    def fetch_teams_slug(slug):
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/teams?limit=100"
        try:
            return _parse_espn_teams(_get_json(url), slug=slug)
        except Exception:
            return {}, {}

    def fetch_standings_slug(slug):
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/standings"
        try:
            return slug, _parse_espn_standings(_get_json(url, timeout=10))
        except Exception:
            return slug, {}

    def fetch_sb_slug_month(slug, ym):
        # Not: ESPN soccer scoreboard YYYYMMDD-YYYYMMDD aralığında HTTP 400 döndürür; YYYYMM aylık sorgu tam ay verisini verir.
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={ym}"
        try:
            return _parse_espn_scoreboard(_get_json(url), comp_slug=slug)
        except Exception:
            return {}, {}, set(), [], {}

    with ThreadPoolExecutor(max_workers=8) as ex:
        f_teams = [ex.submit(fetch_teams_slug, s) for s in ESPN_TEAM_LEAGUES]
        f_st = [ex.submit(fetch_standings_slug, s) for s in ESPN_STANDINGS_LEAGUES]
        f_sbs = [ex.submit(fetch_sb_slug_month, s, ym) for s in ESPN_SCOREBOARD_COMPS for ym in months]
        for f in as_completed(f_teams):
            lgs, tids = f.result()
            all_logos.update(lgs)
            for k, v in tids.items():
                team_ids.setdefault(k, []).extend(v)
        for f in as_completed(f_st):
            sl, st_map = f.result()
            if st_map:
                standings[sl] = st_map
        for f in as_completed(f_sbs):
            lgs, dts, c_ids, up_list, fix_map = f.result()
            all_logos.update(lgs)
            completed_ids.update(c_ids)
            for k, v in dts.items():
                all_dates.setdefault(k, []).extend(v)
            for k, flist in fix_map.items():
                all_fixtures.setdefault(k, []).extend(flist)
            for u in up_list:
                uk = (u["comp"], u["event_id"])
                if uk not in seen_upcoming:
                    seen_upcoming.add(uk)
                    upcoming.append(u)

    # Her takımın maçlarını event_id + tarih bazlı tekilleştirip sırala
    for k in list(all_dates.keys()):
        all_dates[k] = sorted(set(all_dates[k]))
    for k, flist in list(all_fixtures.items()):
        dedup = {}
        for fx in flist:
            key = fx["eid"] or fx["dt"].isoformat()
            prev = dedup.get(key)
            # Tamamlanmış/canlı kaydı ön-planlı kayda tercih et
            rank = {"post": 2, "in": 1, "pre": 0}
            if not prev or rank.get(fx["state"], 0) >= rank.get(prev["state"], 0):
                dedup[key] = fx
        all_fixtures[k] = sorted(dedup.values(), key=lambda x: x["dt"])
    for k, lst in team_ids.items():
        lst.sort(key=lambda x: (1 if x[0].startswith("uefa.") else 0, x[0]))

    return {
        "logos": all_logos,
        "dates": all_dates,
        "fixtures": all_fixtures,
        "team_ids": team_ids,
        "standings": standings,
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
    The Odds API'de yer almayan kupa/yeni bülten maçları için (0 kredi harcayarak) ESPN summary/pickcenter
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


def compute_espn_rest(team_name, match_commence_utc, espn_data, opponent_name=None, extra_fixtures=None, return_detail=False):
    """
    Yaklaşan maçın başlama saatine göre (lig + Avrupa + kupa; oynanmış + canlı/aynı gün + arada planlı maçlar dahil)
    gerçek dinlenme gününü ve son 14 gündeki resmi maç sayısını döndürür.
    - Hedef maçın kendisini (±18 saat veya aynı rakiple ±48 saat) asla önceki maç saymaz.
    - Aynı gün / hafta içi oynanacak (pre/in) maçları da mutlaka hesaba katar; sahte uzun dinlenme üretmez!
    """
    if match_commence_utc is None or not espn_data:
        return (None, None, None) if return_detail else (None, None)

    fix_map = espn_data.get("fixtures") or {}
    dates_map = espn_data.get("dates") or {}

    pool = []
    if fix_map:
        k = match_team_key(team_name, fix_map.keys())
        if k:
            pool.extend(fix_map[k])
    if not pool and dates_map:
        k = match_team_key(team_name, dates_map.keys())
        if k:
            pool.extend({"eid": "", "dt": d, "opp": "", "comp": "", "state": "post"} for d in dates_map[k])
    if extra_fixtures:
        pool.extend(extra_fixtures)

    if not pool:
        return (None, None, None) if return_detail else (None, None)

    # Aynı tarihteki (≤6 saat fark) mükerrer kayıtları tekilleştir
    dedup = []
    for fx in sorted(pool, key=lambda x: x["dt"]):
        if dedup and abs((fx["dt"] - dedup[-1]["dt"]).total_seconds()) <= 6 * 3600:
            # Daha detaylı / tamamlanmış kaydı tut
            if fx.get("opp") and not dedup[-1].get("opp"):
                dedup[-1] = fx
            continue
        dedup.append(fx)

    prior = []
    for fx in dedup:
        dt = fx["dt"]
        diff_sec = (match_commence_utc - dt).total_seconds()
        # Hedef maçın kendisi veya sonrası: 18 saat içindeki (veya aynı rakiple 48 saat içindeki) kaydı atla
        if diff_sec <= 18 * 3600:
            continue
        if opponent_name and fx.get("opp") and abs(diff_sec) <= 48 * 3600:
            if match_team_key(opponent_name, [fx["opp"]]):
                continue
        prior.append(fx)

    if not prior:
        return (None, None, None) if return_detail else (None, None)

    last_ev = prior[-1]
    delta_h = (match_commence_utc - last_ev["dt"]).total_seconds() / 3600.0
    rest_days = max(0.0, round(delta_h / 24.0, 1))
    matches_14d = sum(1 for fx in prior if 18 * 3600 < (match_commence_utc - fx["dt"]).total_seconds() <= 14.5 * 86400)

    detail = {
        "days": rest_days,
        "hours": round(delta_h, 1),
        "matches_14d": matches_14d,
        "prev_date": last_ev["dt"].astimezone(TSI).strftime("%d.%m %H:%M"),
        "prev_opp": last_ev.get("opp") or "",
        "prev_comp": last_ev.get("comp") or "",
        "prev_pending": last_ev.get("state") in ("pre", "in"),
        "long_break": rest_days >= 20.0,
    }
    if return_detail:
        return rest_days, matches_14d, detail
    return rest_days, matches_14d


def _stats_dict(stat_list):
    out = {}
    for item in stat_list or []:
        nm = item.get("name")
        if nm:
            try:
                out[nm] = float(item.get("displayValue") or 0)
            except Exception:
                pass
    return out


def _uefa_context_for_team(team_name, espn_data):
    standings = (espn_data or {}).get("standings") or {}
    comp_labels = {
        "uefa.champions": "UCL",
        "uefa.europa": "UEL",
        "uefa.europa.conf": "UECL",
    }
    for sl, lbl in comp_labels.items():
        st_map = standings.get(sl) or {}
        k = match_team_key(team_name, st_map.keys()) if st_map else None
        if k:
            row = st_map[k]
            rk = row["rank"]
            if rk <= 8:
                zone = "İlk 8 (Doğrudan Son 16)"
            elif rk <= 24:
                zone = "Play-off Hattı (9–24)"
            else:
                zone = "Eleme Altı (25+)"
            return {
                "comp": lbl,
                "rank": rk,
                "pts": row["pts"],
                "gp": row["gp"],
                "gf": row["gf"],
                "ga": row["ga"],
                "zone": zone,
            }
    return None


def _domestic_standing(team_name, slug_pairs, espn_data):
    standings = (espn_data or {}).get("standings") or {}
    for sl, _ in slug_pairs:
        if sl.startswith("uefa."):
            continue
        st_map = standings.get(sl) or {}
        k = match_team_key(team_name, st_map.keys()) if st_map else None
        if k:
            return st_map[k]
    return None


def build_espn_deep_profile(team_name, espn_data, now_utc, max_boxscores=8):
    """
    ESPN /teams/{id}/schedule ve son maçların 28-metrikli /summary boxscore verilerinden
    tam bir takım profili çıkarır:
    - Son 10 resmi maç karnesi (skorlar, rakipler, G-B-M)
    - Son 5 iç/dış saha karnesi
    - Üretilen xG vs Atılan Gol & Verilen xGA vs Yenilen Gol kıyası
    - 6 oyun stili metriği + arketip
    - Takımın tüm takvim maçları (tamamlanmış + canlı + planlı -> kesin dinlenme aralığı için)
    """
    team_ids = (espn_data or {}).get("team_ids") or {}
    if not team_ids:
        return None
    tk = match_team_key(team_name, team_ids.keys())
    if not tk:
        return None
    slug_pairs = []
    seen_sl = set()
    for sl, tid in team_ids[tk]:
        if sl not in seen_sl:
            seen_sl.add(sl)
            slug_pairs.append((sl, tid))

    all_events = {}     # completed events: ev_id -> dict
    sched_fixtures = [] # ALL non-postponed (completed + live + scheduled) events for rest accuracy

    def fetch_sched(sl, tid):
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{sl}/teams/{tid}/schedule"
        try:
            return sl, tid, _get_json(url, timeout=10)
        except Exception:
            return sl, tid, {}

    with ThreadPoolExecutor(max_workers=4) as ex:
        for sl, tid, sc in ex.map(lambda p: fetch_sched(p[0], p[1]), slug_pairs[:3]):
            for ev in sc.get("events", []):
                eid = str(ev.get("id") or "").strip()
                comps = ev.get("competitions") or []
                if not eid or not comps:
                    continue
                comp = comps[0]
                st_type = (comp.get("status") or {}).get("type") or {}
                if _is_excluded_status(st_type):
                    continue
                try:
                    dt = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
                except Exception:
                    continue
                me = opp = None
                for cp in comp.get("competitors", []):
                    cid = str((cp.get("team") or {}).get("id") or "")
                    if cid == tid:
                        me = cp
                    else:
                        opp = cp
                if not me or not opp:
                    continue
                opp_name = ((opp.get("team") or {}).get("displayName") or (opp.get("team") or {}).get("shortDisplayName") or "").strip()
                state = str(st_type.get("state") or "").lower()
                is_completed = bool(st_type.get("completed")) or state == "post"
                sched_fixtures.append({
                    "eid": eid,
                    "dt": dt,
                    "opp": opp_name,
                    "comp": _COMP_SHORT.get(sl, sl),
                    "state": "post" if is_completed else (state or "pre"),
                })
                if not is_completed:
                    continue
                try:
                    gf = int(float((me.get("score") or {}).get("value")))
                    ga = int(float((opp.get("score") or {}).get("value")))
                except Exception:
                    continue
                is_home = (me.get("homeAway") or "").lower() == "home"
                pts = 3 if gf > ga else (1 if gf == ga else 0)
                res = "G" if gf > ga else ("B" if gf == ga else "M")
                if eid not in all_events:
                    all_events[eid] = {
                        "eid": eid, "dt": dt, "comp": sl, "comp_short": _COMP_SHORT.get(sl, sl),
                        "tid": tid, "opp": opp_name, "is_home": is_home,
                        "gf": gf, "ga": ga, "pts": pts, "res": res,
                    }

    if not all_events:
        return None

    ordered = sorted(all_events.values(), key=lambda x: x["dt"])
    home_list = [e for e in ordered if e["is_home"]]
    away_list = [e for e in ordered if not e["is_home"]]
    dom_list = [e for e in ordered if not e["comp"].startswith("uefa.")]
    base_list = dom_list if len(dom_list) >= 5 else ordered

    mp = len(base_list)
    tot_gf = sum(e["gf"] for e in base_list)
    tot_ga = sum(e["ga"] for e in base_list)
    tot_pts = sum(e["pts"] for e in base_list)
    goals_all = [e["gf"] + e["ga"] for e in base_list]
    goals_h = [e["gf"] + e["ga"] for e in base_list if e["is_home"]]
    goals_a = [e["gf"] + e["ga"] for e in base_list if not e["is_home"]]
    btts_cnt = sum(1 for e in base_list if e["gf"] > 0 and e["ga"] > 0)

    # Son 10 resmi maç karnesi (tüm kulvarlar: lig + Avrupa, en güncel kronolojik sıra)
    m10 = ordered[-10:]
    n10 = len(m10)
    last10 = {
        "form": "".join(x["res"] for x in m10),
        "n": n10,
        "w": sum(1 for x in m10 if x["res"] == "G"),
        "d": sum(1 for x in m10 if x["res"] == "B"),
        "l": sum(1 for x in m10 if x["res"] == "M"),
        "pts": sum(x["pts"] for x in m10),
        "ppg": round(sum(x["pts"] for x in m10) / max(n10, 1), 2),
        "gf": sum(x["gf"] for x in m10),
        "ga": sum(x["ga"] for x in m10),
        "clean_sheets": sum(1 for x in m10 if x["ga"] == 0),
        "btts": sum(1 for x in m10 if x["gf"] > 0 and x["ga"] > 0),
        "matches": [
            {
                "dt": x["dt"].astimezone(TSI).strftime("%d.%m"),
                "opp": x["opp"][:18],
                "ha": "E" if x["is_home"] else "D",
                "gf": x["gf"],
                "ga": x["ga"],
                "res": x["res"],
                "comp": x["comp_short"],
            }
            for x in m10
        ],
    }

    h5 = home_list[-5:]
    a5 = away_list[-5:]
    last5_home = {
        "form": "".join(x["res"] for x in h5),
        "pts": sum(x["pts"] for x in h5),
        "gf": sum(x["gf"] for x in h5),
        "ga": sum(x["ga"] for x in h5),
        "n": len(h5),
    }
    last5_away = {
        "form": "".join(x["res"] for x in a5),
        "pts": sum(x["pts"] for x in a5),
        "gf": sum(x["gf"] for x in a5),
        "ga": sum(x["ga"] for x in a5),
        "n": len(a5),
    }

    # Son maçların 28-metrikli ESPN boxscore verisini çek
    recent_pool = sorted(ordered[-20:], key=lambda x: x["dt"], reverse=True)

    def fetch_box(ev):
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{ev['comp']}/summary?event={ev['eid']}"
        try:
            sm = _get_json(url, timeout=8)
            bs = (sm.get("boxscore") or {}).get("teams") or []
            if len(bs) >= 2 and bs[0].get("statistics") and bs[1].get("statistics"):
                d0 = _stats_dict(bs[0].get("statistics"))
                d1 = _stats_dict(bs[1].get("statistics"))
                if (d0.get("totalShots", 0.0) + d1.get("totalShots", 0.0)) >= 4.0 and (d0.get("possessionPct", 0.0) + d1.get("possessionPct", 0.0)) > 50.0:
                    return ev, bs
        except Exception:
            pass
        return ev, None

    box_rows = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for ev, bs in ex.map(fetch_box, recent_pool[:18]):
            if bs:
                box_rows.append((ev, bs))
                if len(box_rows) >= max_boxscores:
                    break

    def clamp(v, lo=10, hi=95):
        return round(max(lo, min(hi, v)), 1)

    used_n = 0
    npxg_sum = npxga_sum = gf_np = ga_np = 0.0
    poss_vals, long_ratios, opp_pass_pcts, pres_acts, corner_cross, transition_vals, clr_vals = [], [], [], [], [], [], []
    for ev, bs in box_rows:
        me_bs = opp_bs = None
        for bt in bs:
            if str((bt.get("team") or {}).get("id") or "") == ev["tid"]:
                me_bs = _stats_dict(bt.get("statistics"))
            else:
                opp_bs = _stats_dict(bt.get("statistics"))
        if not me_bs or not opp_bs:
            continue
        sh = me_bs.get("totalShots", 0.0)
        osh = opp_bs.get("totalShots", 0.0)
        if (sh + osh) < 4.0:
            continue
        used_n += 1
        sot = me_bs.get("shotsOnTarget", 0.0)
        pen_sh = me_bs.get("penaltyKickShots", 0.0)
        pen_g = me_bs.get("penaltyKickGoals", 0.0)
        off_sh = max(0.0, sh - sot)
        np_sot = max(0.0, sot - pen_sh)
        npxg_sum += off_sh * 0.050 + np_sot * 0.235
        gf_np += max(0.0, ev["gf"] - pen_g)

        osot = opp_bs.get("shotsOnTarget", 0.0)
        open_sh = max(0.0, osh - osot)
        onp_sot = max(0.0, osot - opp_bs.get("penaltyKickShots", 0.0))
        npxga_sum += open_sh * 0.050 + onp_sot * 0.235
        ga_np += max(0.0, ev["ga"] - opp_bs.get("penaltyKickGoals", 0.0))

        poss = me_bs.get("possessionPct", 50.0)
        if poss > 0:
            poss_vals.append(poss)
        tpass = max(me_bs.get("totalPasses", 0.0), 1.0)
        long_ratios.append(me_bs.get("totalLongBalls", 0.0) / tpass)
        op_pct = opp_bs.get("passPct", 0.80)
        if op_pct > 1:
            op_pct /= 100.0
        opp_pass_pcts.append(op_pct)
        pres_acts.append(me_bs.get("interceptions", 0.0) + me_bs.get("effectiveTackles", 0.0))
        corner_cross.append(me_bs.get("wonCorners", 0.0) * 1.4 + me_bs.get("totalCrosses", 0.0) * 0.35)
        transition_vals.append((100.0 - poss) * 0.55 + (sot / max(sh, 1.0)) * 75.0)
        clr_vals.append(me_bs.get("effectiveClearance", 14.0))

    if used_n > 0:
        npxg_pg = round(npxg_sum / used_n, 2)
        npxga_pg = round(npxga_sum / used_n, 2)
        gf_pg = round(gf_np / used_n, 2)
        ga_pg = round(ga_np / used_n, 2)
        luck_goals = round(gf_np - npxg_sum, 2)
        concede_luck = round(npxga_sum - ga_np, 2)
        avg_poss = sum(poss_vals) / max(len(poss_vals), 1) if poss_vals else 50.0
        avg_long = sum(long_ratios) / max(len(long_ratios), 1)
        avg_opass = sum(opp_pass_pcts) / max(len(opp_pass_pcts), 1)
        avg_pres = sum(pres_acts) / max(len(pres_acts), 1)
        avg_cc = sum(corner_cross) / max(len(corner_cross), 1)
        avg_tr = sum(transition_vals) / max(len(transition_vals), 1)
        avg_clr = sum(clr_vals) / max(len(clr_vals), 1)

        kontrol = clamp(avg_poss * 1.15 - 6)
        pres = clamp(42 + (avg_pres - 18) * 1.6 + (0.82 - avg_opass) * 140)
        direkt = clamp(32 + avg_long * 260)
        gecis = clamp(avg_tr)
        blok = clamp(avg_poss * 0.85 + max(0.0, 26 - avg_clr) * 1.3)
        durantop = clamp(avg_cc / 16.0 * 80)
        xg_src = f"ESPN 28-Metrik ({used_n}m)"
        xg_compare = {
            "n": used_n,
            "source": xg_src,
            "xg_pg": npxg_pg,
            "npxg_pg": npxg_pg,
            "gf_pg": gf_pg,
            "att_diff_total": luck_goals,
            "att_diff_pg": round(luck_goals / used_n, 2),
            "xga_pg": npxga_pg,
            "npxga_pg": npxga_pg,
            "ga_pg": ga_pg,
            "def_diff_total": concede_luck,
            "def_diff_pg": round(concede_luck / used_n, 2),
        }
    else:
        npxg_pg = round((tot_gf / max(mp, 1)) * 0.92, 2)
        npxga_pg = round((tot_ga / max(mp, 1)) * 0.92, 2)
        gf_pg = round(tot_gf / max(mp, 1), 2)
        ga_pg = round(tot_ga / max(mp, 1), 2)
        luck_goals = 0.0
        concede_luck = 0.0
        kontrol = pres = direkt = gecis = blok = durantop = 50.0
        xg_src = f"ESPN Skor Profili ({mp}m)"
        xg_compare = {
            "n": mp,
            "source": xg_src,
            "xg_pg": npxg_pg,
            "npxg_pg": npxg_pg,
            "gf_pg": gf_pg,
            "att_diff_total": 0.0,
            "att_diff_pg": 0.0,
            "xga_pg": npxga_pg,
            "npxga_pg": npxga_pg,
            "ga_pg": ga_pg,
            "def_diff_total": 0.0,
            "def_diff_pg": 0.0,
        }

    if pres >= 62 and blok >= 55:
        archetype = "Yüksek Pres & Set"
    elif gecis >= 60 and blok < 50:
        archetype = "Alçak Blok & Geçiş"
    elif direkt >= 60:
        archetype = "Direkt & Fiziksel"
    else:
        archetype = "Dengeli Hibrit"

    dom_st = _domestic_standing(team_name, slug_pairs, espn_data)
    rk = dom_st["rank"] if dom_st and dom_st["rank"] > 0 else 5
    pts = dom_st["pts"] if dom_st else tot_pts
    if rk <= 2:
        stakes = ("Şampiyonluk Yarışı", 90)
    elif rk <= 5:
        stakes = ("Avrupa Potası", 75)
    elif rk >= 14:
        stakes = ("Küme Düşme Hattı", 85)
    else:
        stakes = ("Orta Sıra", 52)

    uefa_ctx = _uefa_context_for_team(team_name, espn_data)
    if uefa_ctx:
        if uefa_ctx["rank"] <= 8:
            stakes = (f"{uefa_ctx['comp']} İlk 8 ({uefa_ctx['rank']}.)", 88)
        elif uefa_ctx["rank"] <= 24:
            stakes = (f"{uefa_ctx['comp']} Play-off ({uefa_ctx['rank']}.)", 82)
        else:
            stakes = (f"{uefa_ctx['comp']} Son Şans ({uefa_ctx['rank']}.)", 86)

    return {
        "rank": rk,
        "pts": pts,
        "ppg": round(tot_pts / max(mp, 1), 2),
        "form_all": last10["form"],
        "form_h": last5_home["form"],
        "form_a": last5_away["form"],
        "last10": last10,
        "last5_home": last5_home,
        "last5_away": last5_away,
        "npxg_pg": npxg_pg,
        "npxga_pg": npxga_pg,
        "luck_goals": luck_goals,
        "concede_luck": concede_luck,
        "xg_compare": xg_compare,
        "xg_source": xg_src,
        "archetype": archetype,
        "styles": {
            "pres": pres,
            "kontrol": kontrol,
            "direkt": direkt,
            "gecis": gecis,
            "blok": blok,
            "durantop": durantop,
        },
        "stakes_label": stakes[0],
        "stakes_score": stakes[1],
        "uefa_context": uefa_ctx,
        "goals_ou": {
            "mp": mp,
            "avg_total": round(sum(goals_all) / max(mp, 1), 2),
            "avg_gf": round(tot_gf / max(mp, 1), 2),
            "avg_ga": round(tot_ga / max(mp, 1), 2),
            "o15_pct": round(sum(1 for g in goals_all if g >= 2) / max(mp, 1) * 100, 1),
            "o25_pct": round(sum(1 for g in goals_all if g >= 3) / max(mp, 1) * 100, 1),
            "o25_h_pct": round(sum(1 for g in goals_h if g >= 3) / max(len(goals_h), 1) * 100, 1) if goals_h else None,
            "o25_a_pct": round(sum(1 for g in goals_a if g >= 3) / max(len(goals_a), 1) * 100, 1) if goals_a else None,
            "o35_pct": round(sum(1 for g in goals_all if g >= 4) / max(mp, 1) * 100, 1),
            "btts_pct": round(btts_cnt / max(mp, 1) * 100, 1),
        },
        "arch_residuals": {},
        "arch_goal_rel": {},
        "_sched_fixtures": sched_fixtures,
    }


def enrich_side_with_espn(team_name, existing_side, espn_data, now_utc, venue_key, match_commence_utc=None, opponent_name=None, force_deep=False):
    """
    Mevcut taktik profilini canlı ESPN takvimi (dinlenme + son 10 maç + xG kıyası) ile tazeler;
    profil hiç yoksa sıfırdan ESPN 28-metrik profili kurar.
    """
    if existing_side is None:
        deep = build_espn_deep_profile(team_name, espn_data, now_utc)
        if not deep:
            return None, None
        rd, m14, rdet = compute_espn_rest(
            team_name, match_commence_utc, espn_data,
            opponent_name=opponent_name, extra_fixtures=deep.get("_sched_fixtures"), return_detail=True,
        )
        return {
            "rank": deep["rank"], "pts": deep["pts"],
            "form_all": deep["form_all"], "form_venue": deep[venue_key],
            "last10": deep["last10"],
            "last5_home": deep["last5_home"], "last5_away": deep["last5_away"],
            "npxg_pg": deep["npxg_pg"], "npxga_pg": deep["npxga_pg"],
            "luck_goals": deep["luck_goals"], "concede_luck": deep["concede_luck"],
            "xg_compare": deep["xg_compare"],
            "archetype": deep["archetype"], "styles": deep["styles"],
            "rest_days": rd, "matches_14d": m14, "rest_detail": rdet,
            "stakes_label": deep["stakes_label"], "stakes_score": deep["stakes_score"],
            "uefa_context": deep["uefa_context"],
            "residual_vs_opp_style": None,
            "goals_ou": {
                **deep["goals_ou"],
                "o25_venue_pct": deep["goals_ou"]["o25_h_pct"] if venue_key == "form_h" else deep["goals_ou"]["o25_a_pct"],
            },
            "goal_rel_vs_opp_style": None,
            "injuries": [],
        }, deep["xg_source"]

    side = dict(existing_side)
    if side.get("uefa_context") is None:
        side["uefa_context"] = _uefa_context_for_team(team_name, espn_data)

    needs_deep = (
        force_deep
        or not side.get("last10")
        or not side.get("last5_home")
        or not side.get("last5_away")
        or not side.get("xg_compare")
        or side.get("concede_luck") is None
    )
    extra_fix = None
    if needs_deep:
        deep = build_espn_deep_profile(team_name, espn_data, now_utc, max_boxscores=6)
        if deep:
            extra_fix = deep.get("_sched_fixtures")
            # ESPN canlı son 10 maçı (lig + Avrupa dahil) her zaman en günceldir
            if deep.get("last10") and deep["last10"].get("n", 0) >= (side.get("last10") or {}).get("n", 0):
                side["last10"] = deep["last10"]
                side["form_all"] = deep["last10"]["form"]
            if deep.get("last5_home") and (force_deep or not side.get("last5_home")):
                side["last5_home"] = deep["last5_home"]
            if deep.get("last5_away") and (force_deep or not side.get("last5_away")):
                side["last5_away"] = deep["last5_away"]
            if not side.get("xg_compare"):
                side["xg_compare"] = deep["xg_compare"]
            if side.get("concede_luck") is None:
                side["concede_luck"] = deep["concede_luck"]
            if side.get("luck_goals") is None:
                side["luck_goals"] = deep["luck_goals"]

    # Dinlenme aralığını HER ZAMAN güncel ESPN takvimiyle (planlı + canlı + oynanmış) tazele!
    if match_commence_utc is not None:
        rd, m14, rdet = compute_espn_rest(
            team_name, match_commence_utc, espn_data,
            opponent_name=opponent_name, extra_fixtures=extra_fix, return_detail=True,
        )
        if rd is not None:
            side["rest_days"] = rd
            side["matches_14d"] = m14
            side["rest_detail"] = rdet

    return side, None
