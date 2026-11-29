#!/usr/bin/env python3
"""
TotoRadar Faz 2 — Oyun Okuması Motoru (0 TL, Sıfır Ekstra API Anahtarı)
Kaynaklar:
  - 5 Büyük Lig: Understat (gerçek npxG, npxGA, PPDA, deep completions, xPTS) + Football-Data.co.uk CSV
  - Türkiye, Hollanda, Portekiz: Football-Data.co.uk güncel sezon CSV (T1, N1, P1) -> form, şut/korner/faul tabanlı xG vekili ve 6 oyun stili metriği
Hesaplananlar:
  1. Genel / Ev / Deplasman Formu (son 5 maç)
  2. Penaltısız xG / xGA & Şans Sapması (Gol - xG)
  3. 6 Somut Oyun Stili Metriği (0-100): Pres (PPDA), Kontrol/Top, Direkt Oyun, Geçiş, Blok Yüksekliği, Duran Top/Kanat
  4. Stil Eşleşmesi Artık (Residual) Analizi: Benzer stildeki rakiplere karşı temel güç dengesi üstü/altı performans
  5. Takvim Yorgunluğu (son maçtan bu yana dinlenme günü & son 14 günde maç sayısı)
  6. Motivasyon / Hedef Asimetrisi (lig sırası, şampiyonluk/Avrupa/düşme hattı baskısı)
"""

import csv
import io
import json
import math
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
import ssl
from urllib.request import urlopen, Request

CHROME_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7',
}

# Football-Data.co.uk güncel sezon kodu (2026-2027 -> "2627", fallback "2526")
FD_LEAGUES = {
    "soccer_turkey_super_league": "T1",
    "soccer_epl": "E0",
    "soccer_spain_la_liga": "SP1",
    "soccer_italy_serie_a": "I1",
    "soccer_germany_bundesliga": "D1",
    "soccer_france_ligue_one": "F1",
    "soccer_netherlands_eredivisie": "N1",
    "soccer_portugal_primeira_liga": "P1",
}

UNDERSTAT_LEAGUES = {
    "soccer_epl": "EPL",
    "soccer_spain_la_liga": "La_liga",
    "soccer_italy_serie_a": "Serie_A",
    "soccer_germany_bundesliga": "Bundesliga",
    "soccer_france_ligue_one": "Ligue_1",
}

def _get_text(url, timeout=15):
    req = Request(url, headers=CHROME_HEADERS)
    ctx = ssl._create_unverified_context()
    with urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read().decode("utf-8", errors="ignore")

TEAM_ALIASES = {
    "man city": "manchestercity", "manchester city": "manchestercity", "manc city": "manchestercity",
    "man united": "manchesterunited", "man utd": "manchesterunited", "manchester united": "manchesterunited", "manc utd": "manchesterunited",
    "nottm forest": "nottinghamforest", "nott m forest": "nottinghamforest", "nottingham forest": "nottinghamforest",
    "ath madrid": "atleticomadrid", "atletico madrid": "atleticomadrid", "atletico de madrid": "atleticomadrid", "a madrid": "atleticomadrid",
    "ath bilbao": "athleticbilbao", "athletic club": "athleticbilbao", "athletic bilbao": "athleticbilbao",
    "real sociedad": "realsociedad", "sociedad": "realsociedad", "r sociedad": "realsociedad",
    "real madrid": "realmadrid", "r madrid": "realmadrid",
    "ein frankfurt": "eintrachtfrankfurt", "eintracht frankfurt": "eintrachtfrankfurt",
    "bayern munich": "bayernmunich", "bayern munih": "bayernmunich",
    "hertha": "herthaberlin", "hertha bsc": "herthaberlin", "hertha bsc berlin": "herthaberlin", "hertha berlin": "herthaberlin",
    "bayer leverkusen": "bayerleverkusen", "leverkusen": "bayerleverkusen", "b leverkusen": "bayerleverkusen",
    "dortmund": "borussiadortmund", "borussia dortmund": "borussiadortmund", "b dortmund": "borussiadortmund",
    "rb leipzig": "rbleipzig", "leipzig": "rbleipzig",
    "brighton": "brighton", "brighton hove albion": "brighton", "brighton and hove albion": "brighton",
    "bournemouth": "bournemouth", "afc bournemouth": "bournemouth",
    "spurs": "tottenham", "tottenham hotspur": "tottenham", "tottenham": "tottenham",
    "wolves": "wolverhampton", "wolverhampton wanderers": "wolverhampton",
    "newcastle": "newcastleunited", "newcastle united": "newcastleunited",
    "leeds": "leedsunited", "leeds united": "leedsunited",
    "hull": "hullcity", "hull city": "hullcity",
    "inter": "intermilan", "inter milan": "intermilan", "internazionale": "intermilan",
    "paris sg": "parissaintgermain", "psg": "parissaintgermain", "paris saint germain": "parissaintgermain",
    "mgladbach": "borussiamonchengladbach", "m gladbach": "borussiamonchengladbach",
}

def _norm(name):
    s = name.lower().strip()
    for a, b in [("ş","s"),("ğ","g"),("ü","u"),("ö","o"),("ç","c"),("ı","i"),("İ","i"),("é","e"),("á","a"),("ñ","n"),("'"," "),("’"," "),("."," "),("&"," "),("-"," ")]:
        s = s.replace(a, b)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TEAM_ALIASES:
        return TEAM_ALIASES[s]
    s = re.sub(r"\b(fc|fk|sk|ac|as|cf|sc|sv|rb|afc|bsc|a s|sportif|faaliyetler|spor|de|and)\b", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TEAM_ALIASES:
        return TEAM_ALIASES[s]
    return re.sub(r"[^a-z0-9]", "", s)

def match_team_key(target, pool_keys):
    nt = _norm(target)
    best_k, best_s = None, 0.0
    for k in pool_keys:
        nk = _norm(k)
        if nt == nk or nt in nk or nk in nt:
            return k
        sc = SequenceMatcher(None, nt, nk).ratio()
        if sc > best_s:
            best_s, best_k = sc, k
    return best_k if best_s >= 0.62 else None

def fetch_understat_league(league_slug, season="2026"):
    """Understat'tan 5 büyük lig için gerçek npxG, npxGA, PPDA, deep completions çeker."""
    for yr in (season, str(int(season) - 1)):
        url = f"https://understat.com/league/{league_slug}/{yr}"
        try:
            html = _get_text(url)
            m = re.search(r"var\s+teamsData\s*=\s*JSON\.parse\('([^']+)'\)", html)
            if not m:
                continue
            raw = m.group(1).encode("utf-8").decode("unicode_escape")
            tdata = json.loads(raw)
            out = {}
            for _, obj in tdata.items():
                title = obj["title"]
                hist = obj.get("history", [])
                if not hist:
                    continue
                n = len(hist)
                npxg = sum(float(h.get("npxG", 0)) for h in hist)
                npxga = sum(float(h.get("npxGA", 0)) for h in hist)
                scored = sum(int(h.get("scored", 0)) for h in hist)
                missed = sum(int(h.get("missed", 0)) for h in hist)
                xpts = sum(float(h.get("xpts", 0)) for h in hist)
                pts = sum(int(h.get("pts", 0)) for h in hist)
                ppda_vals = [
                    h["ppda"]["att"] / max(h["ppda"]["def"], 1)
                    for h in hist if isinstance(h.get("ppda"), dict)
                ]
                ppda = sum(ppda_vals) / max(len(ppda_vals), 1)
                deep = sum(int(h.get("deep", 0)) for h in hist) / n
                deep_a = sum(int(h.get("deep_allowed", 0)) for h in hist) / n
                out[title] = {
                    "matches": n,
                    "npxg_pg": round(npxg / n, 2),
                    "npxga_pg": round(npxga / n, 2),
                    "luck_goals": round(scored - npxg, 2),
                    "luck_pts": round(pts - xpts, 1),
                    "ppda": round(ppda, 2),
                    "deep_pg": round(deep, 1),
                    "field_tilt": round(deep / max(deep + deep_a, 1) * 100, 1),
                    "source": f"Understat {yr}"
                }
            if out:
                return out
        except Exception:
            continue
    return {}

def fetch_fd_csv(code):
    """Football-Data.co.uk güncel sezon CSV'sini çeker (tüm 8 lig)."""
    for season_code in ("2627", "2526"):
        url = f"https://www.football-data.co.uk/mmz4281/{season_code}/{code}.csv"
        try:
            txt = _get_text(url)
            if "HomeTeam" not in txt[:300]:
                continue
            rows = list(csv.DictReader(io.StringIO(txt)))
            if len(rows) >= 10:
                return rows
        except Exception:
            continue
    return []

def parse_fd_date(s):
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s.strip(), fmt).replace(tzinfo=timezone.utc)
        except Exception:
            continue
    return None

def build_league_profiles(sport_key, now_utc):
    """
    Verilen lig için takım profillerini çıkarır:
    form (genel/ev/dep), xG & şans sapması, 6 stil metriği, stil residual, dinlenme & motivasyon.
    """
    fd_code = FD_LEAGUES.get(sport_key)
    rows = fetch_fd_csv(fd_code) if fd_code else []
    ustat = fetch_understat_league(UNDERSTAT_LEAGUES[sport_key]) if sport_key in UNDERSTAT_LEAGUES else {}

    teams = {}
    def ensure(t):
        if t not in teams:
            teams[t] = {
                "pts": 0, "gf": 0, "ga": 0, "mp": 0,
                "form_all": [], "form_h": [], "form_a": [],
                "dates": [], "shots": 0, "sot": 0, "shots_a": 0, "sot_a": 0,
                "corners": 0, "corners_a": 0, "fouls": 0, "fouls_a": 0,
                "results_vs": []  # (opp, pts_earned, is_home)
            }
        return teams[t]

    for r in rows:
        ht, at = r.get("HomeTeam", "").strip(), r.get("AwayTeam", "").strip()
        if not ht or not at or not r.get("FTHG") or not r.get("FTAG"):
            continue
        try:
            hg, ag = int(r["FTHG"]), int(r["FTAG"])
        except Exception:
            continue
        dt = parse_fd_date(r.get("Date", ""))
        h, a = ensure(ht), ensure(at)
        h["mp"] += 1; a["mp"] += 1
        h["gf"] += hg; h["ga"] += ag
        a["gf"] += ag; a["ga"] += hg
        if hg > ag:
            hp, ap, hr, ar = 3, 0, "G", "M"
        elif hg < ag:
            hp, ap, hr, ar = 0, 3, "M", "G"
        else:
            hp, ap, hr, ar = 1, 1, "B", "B"
        h["pts"] += hp; a["pts"] += ap
        h["form_all"].append(hr); h["form_h"].append(hr)
        a["form_all"].append(ar); a["form_a"].append(ar)
        h["results_vs"].append((at, hp, True))
        a["results_vs"].append((ht, ap, False))
        if dt:
            h["dates"].append(dt); a["dates"].append(dt)
        # Shot / corner / foul stats (for style & xG proxy)
        for col, tgt, key in [
            ("HS", h, "shots"), ("AS", a, "shots"), ("AS", h, "shots_a"), ("HS", a, "shots_a"),
            ("HST", h, "sot"), ("AST", a, "sot"), ("AST", h, "sot_a"), ("HST", a, "sot_a"),
            ("HC", h, "corners"), ("AC", a, "corners"), ("AC", h, "corners_a"), ("HC", a, "corners_a"),
            ("HF", h, "fouls"), ("AF", a, "fouls"), ("AF", h, "fouls_a"), ("HF", a, "fouls_a"),
        ]:
            try:
                tgt[key] += int(r.get(col) or 0)
            except Exception:
                pass

    if not teams:
        return {}

    # Standings for motivation / stakes index
    standings = sorted(teams.items(), key=lambda kv: (kv[1]["pts"], kv[1]["gf"] - kv[1]["ga"]), reverse=True)
    n_teams = len(standings)
    rank_map = {t: i + 1 for i, (t, _) in enumerate(standings)}
    leader_pts = standings[0][1]["pts"]
    releg_pts = standings[max(0, n_teams - 3)][1]["pts"]

    def clamp(v, lo=10, hi=95):
        return round(max(lo, min(hi, v)), 1)

    profiles = {}
    for t, st in teams.items():
        mp = max(st["mp"], 1)
        u_key = match_team_key(t, ustat.keys()) if ustat else None
        u = ustat[u_key] if u_key else None

        # xG & luck (Understat real or shot-quality proxy)
        if u:
            npxg_pg, npxga_pg = u["npxg_pg"], u["npxga_pg"]
            luck_goals = u["luck_goals"]
            xg_src = u["source"]
        else:
            # Shot-quality proxy: ~0.07 per off-target shot + 0.30 per shot on target
            xg_tot = (st["shots"] - st["sot"]) * 0.065 + st["sot"] * 0.30
            xga_tot = (st["shots_a"] - st["sot_a"]) * 0.065 + st["sot_a"] * 0.30
            npxg_pg = round(xg_tot / mp, 2)
            npxga_pg = round(xga_tot / mp, 2)
            luck_goals = round(st["gf"] - xg_tot, 2)
            xg_src = "Şut-Kalite xG Vekili"

        # 6 Concrete Style Metrics (0-100 scale)
        shot_share = st["shots"] / max(st["shots"] + st["shots_a"], 1)
        corner_share = st["corners"] / max(st["corners"] + st["corners_a"], 1)
        sot_eff = st["sot"] / max(st["shots"], 1)
        fouls_pg = st["fouls"] / mp

        # 1. Pres Şiddeti (PPDA inverse or foul/shot-suppression proxy)
        pres = clamp((16.0 - u["ppda"]) / 10.0 * 100) if u else clamp(50 + (fouls_pg - 11.5) * 4 + (0.5 - st["shots_a"] / max(st["shots"] + st["shots_a"], 1)) * 45)
        # 2. Topa Sahip Olma / Kontrol
        kontrol = clamp(shot_share * 105)
        # 3. Direkt Oyun / Dikinelik
        direkt = clamp(100 - kontrol * 0.55 + (sot_eff - 0.33) * 80)
        # 4. Geçiş (Kontra) Sıklığı
        gecis = clamp((1.0 - shot_share) * 85 + sot_eff * 65)
        # 5. Savunma Bloğu Yüksekliği (Field Tilt)
        blok = clamp(u["field_tilt"]) if u else clamp((shot_share * 0.6 + corner_share * 0.4) * 100)
        # 6. Kanat / Duran Top Eğilimi
        durantop = clamp((st["corners"] / mp) / 7.5 * 100)

        # Style archetype label
        if pres >= 62 and blok >= 55:
            archetype = "Yüksek Pres & Set"
        elif gecis >= 60 and blok < 50:
            archetype = "Alçak Blok & Geçiş"
        elif direkt >= 60:
            archetype = "Direkt & Fiziksel"
        else:
            archetype = "Dengeli Hibrit"

        # Rest days & 14-day load
        dates = sorted(st["dates"])
        rest_days = int((now_utc - dates[-1]).days) if dates else None
        matches_14d = sum(1 for d in dates if 0 <= (now_utc - d).days <= 14)

        # Motivation / stakes
        rk = rank_map[t]
        if rk <= 2 or (leader_pts - st["pts"]) <= 4:
            stakes = ("Şampiyonluk Yarışı", 90)
        elif rk <= 5:
            stakes = ("Avrupa Potası", 75)
        elif rk >= n_teams - 3 or (st["pts"] - releg_pts) <= 3:
            stakes = ("Küme Düşme Hattı", 88)
        else:
            stakes = ("Orta Sıra", 52)

        profiles[t] = {
            "rank": rk,
            "pts": st["pts"],
            "ppg": round(st["pts"] / mp, 2),
            "form_all": "".join(st["form_all"][-5:]),
            "form_h": "".join(st["form_h"][-5:]),
            "form_a": "".join(st["form_a"][-5:]),
            "npxg_pg": npxg_pg,
            "npxga_pg": npxga_pg,
            "luck_goals": luck_goals,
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
            "rest_days": rest_days,
            "matches_14d": matches_14d,
            "stakes_label": stakes[0],
            "stakes_score": stakes[1],
            "results_vs": st["results_vs"],
        }

    # Style Matchup Residual: How does team A perform against opp's archetype vs baseline PPG?
    for t, p in profiles.items():
        by_arch = {}
        for opp, pts_e, _ in p["results_vs"]:
            if opp not in profiles:
                continue
            oa = profiles[opp]["archetype"]
            # Expected points from base strength difference
            exp_p = max(0.3, min(2.7, 1.35 + (p["ppg"] - profiles[opp]["ppg"]) * 0.75))
            by_arch.setdefault(oa, []).append(pts_e - exp_p)
        p["arch_residuals"] = {
            oa: round(sum(vals) / len(vals), 2) for oa, vals in by_arch.items() if len(vals) >= 2
        }
        del p["results_vs"]

    return profiles


SECONDARY_FD_LEAGUES = {
    "soccer_germany_bundesliga2": "D2",
    "soccer_italy_serie_b": "I2",
    "soccer_efl_champ": "E1",
    "soccer_spain_segunda_division": "SP2",
}

def build_secondary_profiles(now_utc):
    """Kupa ve yeni çıkan takımlar (Hertha, Cremonese, Hull vb.) için 2. lig profillerini çeker (0 kredi)."""
    merged = {}
    for sk, code in SECONDARY_FD_LEAGUES.items():
        FD_LEAGUES[sk] = code
        try:
            profs = build_league_profiles(sk, now_utc)
            merged.update(profs)
        except Exception as e:
            print(f"[FAZ2-ALT ATLA] {sk}: {e}")
        finally:
            FD_LEAGUES.pop(sk, None)
    return merged
