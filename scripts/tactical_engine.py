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

_FD_CONSEC_FAILS = 0
_USTAT_CONSEC_FAILS = 0


def _get_text(url, timeout=8):
    req = Request(url, headers=CHROME_HEADERS)
    ctx = ssl._create_unverified_context()
    with urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read().decode("utf-8", errors="ignore")

TEAM_ALIASES = {
    "inter": "inter", "inter milan": "inter", "internazionale": "inter", "fc inter": "inter", "fc internazionale": "inter",
    "ac milan": "acmilan", "milan": "acmilan",
    "man city": "manchestercity", "manchester city": "manchestercity", "manc city": "manchestercity",
    "man united": "manchesterunited", "man utd": "manchesterunited", "manchester united": "manchesterunited", "manc utd": "manchesterunited",
    "nottm forest": "nottinghamforest", "nott m forest": "nottinghamforest", "nottingham forest": "nottinghamforest",
    "ath madrid": "atleticomadrid", "atletico madrid": "atleticomadrid", "atletico de madrid": "atleticomadrid", "a madrid": "atleticomadrid",
    "ath bilbao": "athleticbilbao", "athletic club": "athleticbilbao", "athletic bilbao": "athleticbilbao",
    "real sociedad": "realsociedad", "sociedad": "realsociedad", "r sociedad": "realsociedad",
    "real madrid": "realmadrid", "r madrid": "realmadrid",
    "real betis": "realbetis", "betis": "realbetis",
    "as roma": "asroma", "roma": "asroma",
    "ss lazio": "lazio", "lazio": "lazio",
    "ein frankfurt": "eintrachtfrankfurt", "eintracht frankfurt": "eintrachtfrankfurt", "frankfurt": "eintrachtfrankfurt",
    "bayern munich": "bayernmunich", "bayern munih": "bayernmunich", "fc bayern": "bayernmunich", "fc bayern munich": "bayernmunich",
    "hertha": "herthaberlin", "hertha bsc": "herthaberlin", "hertha bsc berlin": "herthaberlin", "hertha berlin": "herthaberlin",
    "bayer leverkusen": "bayerleverkusen", "leverkusen": "bayerleverkusen", "b leverkusen": "bayerleverkusen",
    "dortmund": "borussiadortmund", "borussia dortmund": "borussiadortmund", "b dortmund": "borussiadortmund",
    "mgladbach": "borussiamonchengladbach", "m gladbach": "borussiamonchengladbach", "gladbach": "borussiamonchengladbach", "borussia monchengladbach": "borussiamonchengladbach",
    "rb leipzig": "rbleipzig", "leipzig": "rbleipzig",
    "brighton": "brighton", "brighton hove albion": "brighton", "brighton and hove albion": "brighton",
    "bournemouth": "bournemouth", "afc bournemouth": "bournemouth",
    "spurs": "tottenham", "tottenham hotspur": "tottenham", "tottenham": "tottenham",
    "wolves": "wolverhampton", "wolverhampton wanderers": "wolverhampton", "wolverhampton": "wolverhampton",
    "newcastle": "newcastleunited", "newcastle united": "newcastleunited",
    "leeds": "leedsunited", "leeds united": "leedsunited",
    "hull": "hullcity", "hull city": "hullcity",
    "paris sg": "parissaintgermain", "psg": "parissaintgermain", "paris saint germain": "parissaintgermain",
    "paris fc": "parisfc",
    "olympique lyon": "lyon", "olympique lyonnais": "lyon", "lyon": "lyon",
    "olympique marseille": "marseille", "marseille": "marseille", "marsilya": "marseille",
    "stade rennais": "rennes", "rennes": "rennes",
    "stade brestois": "brest", "brest": "brest",
    "stade de reims": "reims", "reims": "reims",
    "sporting": "sportingcp", "sporting cp": "sportingcp", "sporting lisbon": "sportingcp", "sporting lizbon": "sportingcp", "s lizbon": "sportingcp",
    "sporting gijon": "sportinggijon",
    "sheffield united": "sheffieldunited", "sheffield utd": "sheffieldunited",
    "sheffield wednesday": "sheffieldwednesday", "sheffield wed": "sheffieldwednesday",
    "bristol city": "bristolcity", "bristol rovers": "bristolrovers",
    "hellas verona": "verona", "verona": "verona",
    "como 1907": "como", "como": "como",
    "us cremonese": "cremonese", "cremonese": "cremonese",
    "genoa cfc": "genoa", "genoa": "genoa",
    "basaksehir": "basaksehir", "istanbul basaksehir": "basaksehir", "rams basaksehir": "basaksehir", "medipol basaksehir": "basaksehir", "buyuksehyr": "basaksehir",
    "torku konyaspor": "konyaspor", "tumosan konyaspor": "konyaspor", "konyaspor": "konyaspor", "konya": "konyaspor",
    "gazisehir gaziantep": "gaziantep", "gaziantep": "gaziantep", "gaziantep fk": "gaziantep",
    "caykur rizespor": "rizespor", "rizespor": "rizespor", "caykur rize": "rizespor",
    "amed sfk": "amed", "amed sk": "amed", "amedspor": "amed", "amed sportif faaliyetler": "amed", "amed s f": "amed", "amed": "amed",
    "erzurum bb": "erzurumspor", "erzurumspor fk": "erzurumspor", "erzurum": "erzurumspor", "erzurumspor": "erzurumspor",
    "corum": "corum", "corum fk": "corum", "arca corum fk": "corum", "arca corum": "corum", "ahl corum fk": "corum",
    "genclerbirligi": "genclerbirligi", "natura dunyasi genclerbirligi": "genclerbirligi",
    "eyupspor": "eyupspor", "ikas eyupspor": "eyupspor", "eyup": "eyupspor",
    "alanyaspor": "alanyaspor", "corendon alanyaspor": "alanyaspor", "alanya": "alanyaspor",
    "kocaelispor": "kocaelispor", "kocaeli": "kocaelispor",
    "samsunspor": "samsunspor", "reeder samsunspor": "samsunspor", "samsun": "samsunspor",
    "goztepe": "goztepe", "kasimpasa": "kasimpasa",
    "galatasaray": "galatasaray", "fenerbahce": "fenerbahce", "besiktas": "besiktas", "trabzonspor": "trabzonspor", "trabzon": "trabzonspor",
    "antalyaspor": "antalyaspor", "onvo antalyaspor": "antalyaspor",
    "kayserispor": "kayserispor", "bellona kayserispor": "kayserispor",
    "sivasspor": "sivasspor", "net global sivasspor": "sivasspor",
    "hatayspor": "hatayspor", "atakas hatayspor": "hatayspor",
    "bodrum": "bodrumspor", "bodrumspor": "bodrumspor", "sipay bodrum fk": "bodrumspor",
    "psv": "psveindhoven", "psv eindhoven": "psveindhoven",
    "club brugge": "clubbrugge", "club brugge kv": "clubbrugge",
    "cercle brugge": "cerclebrugge", "cercle brugge ksv": "cerclebrugge",
    "bodo glimt": "bodoglimt", "bodo/glimt": "bodoglimt", "fk bodo glimt": "bodoglimt",
    "aek athens": "aekathens", "aek": "aekathens",
    "lask": "lasklinz", "lask linz": "lasklinz",
    "jablonec": "jablonec", "fk jablonec": "jablonec",
    "rc lens": "lens", "lens": "lens",
    "vfb stuttgart": "stuttgart", "stuttgart": "stuttgart",
    "lille": "lille", "losc lille": "lille",
    "fc twente": "twente", "fc twente enschede": "twente", "twente": "twente",
    "fsv mainz 05": "mainz", "mainz 05": "mainz", "mainz": "mainz",
    "1 fc koln": "koln", "fc koln": "koln", "koln": "koln", "cologne": "koln",
}

TR_SPONSOR_RE = re.compile(
    r"^(?:tumosan|ikas|rams|corendon|natura dunyasi|arca|caykur|atakas|net global|sipay|bellona|reeder|onvo|torku|medipol|gazisehir|mke|emre gokdemir insaat|solwie energy|trendyol|zecorner|ozbelsan|ahl|yukatel|vavacars|bitexen|mondihome|ems yapi|siltaş yapi|siltas yapi)\s+"
)

FORBIDDEN_PAIRS = {
    frozenset({"inter", "acmilan"}),
    frozenset({"manchestercity", "manchesterunited"}),
    frozenset({"realmadrid", "atleticomadrid"}),
    frozenset({"atleticomadrid", "athleticbilbao"}),
    frozenset({"borussiadortmund", "borussiamonchengladbach"}),
    frozenset({"lyon", "marseille"}),
    frozenset({"parissaintgermain", "parisfc"}),
    frozenset({"sheffieldunited", "sheffieldwednesday"}),
    frozenset({"bristolcity", "bristolrovers"}),
    frozenset({"sportingcp", "sportinggijon"}),
    frozenset({"basaksehir", "istanbulspor"}),
    frozenset({"clubbrugge", "cerclebrugge"}),
}

def _norm(name):
    s = name.lower().strip()
    for a, b in [("ş","s"),("ğ","g"),("ü","u"),("ö","o"),("ø","o"),("ç","c"),("ı","i"),("İ","i"),("é","e"),("á","a"),("ñ","n"),("'"," "),("’"," "),("."," "),("&"," "),("-"," ")]:
        s = s.replace(a, b)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TEAM_ALIASES:
        return TEAM_ALIASES[s]
    s = TR_SPONSOR_RE.sub("", s).strip()
    if s in TEAM_ALIASES:
        return TEAM_ALIASES[s]
    s = re.sub(r"\b(fc|fk|sk|sfk|ac|as|cf|sc|sv|rb|afc|bsc|us|ss|cfc|rcd|a s|s f|sportif|faaliyetler|spor|de|and)\b", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TEAM_ALIASES:
        return TEAM_ALIASES[s]
    return re.sub(r"[^a-z0-9]", "", s)

def match_team_key(target, pool_keys):
    nt = _norm(target)
    if not nt:
        return None
    norm_pool = [(k, _norm(k)) for k in pool_keys]
    # 1. Önce kesin eşleşme ara (asla alt-metin yüzünden başka takıma kayma!)
    for k, nk in norm_pool:
        if nt == nk:
            return k
    # 2. Kesin eşleşme yoksa yüksek benzerlik (>= 0.80), yasaklı derbi/şehir çiftlerini dışla
    best_k, best_s = None, 0.0
    for k, nk in norm_pool:
        if not nk or frozenset({nt, nk}) in FORBIDDEN_PAIRS:
            continue
        sc = SequenceMatcher(None, nt, nk).ratio()
        # Alt-metin bonusu sadece uzunluk oranı >= 0.72 ise (ör. "milan" -> "intermilan" engellenir)
        if (nt in nk or nk in nt) and min(len(nt), len(nk)) / max(len(nt), len(nk)) >= 0.72:
            sc = max(sc, 0.88)
        if sc > best_s:
            best_s, best_k = sc, k
    return best_k if best_s >= 0.80 else None

def fetch_understat_league(league_slug, season="2026"):
    """Understat'tan 5 büyük lig için gerçek npxG, npxGA, PPDA, deep completions çeker."""
    global _USTAT_CONSEC_FAILS
    if _USTAT_CONSEC_FAILS >= 2:
        return {}
    got_valid_page = False
    for yr in (season, str(int(season) - 1)):
        url = f"https://understat.com/league/{league_slug}/{yr}"
        try:
            html = _get_text(url)
            m = re.search(r"var\s+teamsData\s*=\s*JSON\.parse\('([^']+)'\)", html)
            if not m:
                continue
            got_valid_page = True
            _USTAT_CONSEC_FAILS = 0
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
                xg_tot = sum(float(h.get("xG", h.get("npxG", 0))) for h in hist)
                xga_tot = sum(float(h.get("xGA", h.get("npxGA", 0))) for h in hist)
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
                att_diff = round(scored - xg_tot, 2)
                def_diff = round(xga_tot - missed, 2)
                out[title] = {
                    "matches": n,
                    "npxg_pg": round(npxg / n, 2),
                    "npxga_pg": round(npxga / n, 2),
                    "xg_pg": round(xg_tot / n, 2),
                    "xga_pg": round(xga_tot / n, 2),
                    "gf_pg": round(scored / n, 2),
                    "ga_pg": round(missed / n, 2),
                    "luck_goals": att_diff,
                    "concede_luck": def_diff,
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
    if not got_valid_page:
        _USTAT_CONSEC_FAILS += 1
    return {}

def fetch_fd_csv(code):
    """Football-Data.co.uk güncel sezon CSV'sini çeker (tüm 8 lig)."""
    global _FD_CONSEC_FAILS
    if _FD_CONSEC_FAILS >= 2:
        return []
    for season_code in ("2627", "2526"):
        url = f"https://www.football-data.co.uk/mmz4281/{season_code}/{code}.csv"
        try:
            txt = _get_text(url)
            if "HomeTeam" not in txt[:300]:
                continue
            rows = list(csv.DictReader(io.StringIO(txt)))
            if len(rows) >= 10:
                _FD_CONSEC_FAILS = 0
                return rows
        except Exception:
            continue
    _FD_CONSEC_FAILS += 1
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
                "results_vs": [],  # (opp, pts_earned, is_home, tot_goals, btts)
                "goals_all": [], "goals_h": [], "goals_a": [], "btts_cnt": 0,
                "home_matches": [], "away_matches": [],
                "all_matches": [],  # {dt, opp, ha, gf, ga, pts, res}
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
        tot_g = hg + ag
        btts = 1 if (hg > 0 and ag > 0) else 0
        h["goals_all"].append(tot_g); h["goals_h"].append(tot_g); h["btts_cnt"] += btts
        a["goals_all"].append(tot_g); a["goals_a"].append(tot_g); a["btts_cnt"] += btts
        h["results_vs"].append((at, hp, True, tot_g, btts))
        a["results_vs"].append((ht, ap, False, tot_g, btts))
        h["home_matches"].append((hg, ag, hp, hr))
        a["away_matches"].append((ag, hg, ap, ar))
        dt_str = dt.strftime("%Y-%m-%d") if dt else ""
        h["all_matches"].append({"dt": dt_str, "opp": at, "ha": "E", "gf": hg, "ga": ag, "pts": hp, "res": hr})
        a["all_matches"].append({"dt": dt_str, "opp": ht, "ha": "D", "gf": ag, "ga": hg, "pts": ap, "res": ar})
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

        # xG & luck (Understat real or shot-quality proxy — elma-elma kıyas)
        if u:
            npxg_pg, npxga_pg = u["npxg_pg"], u["npxga_pg"]
            luck_goals = u["luck_goals"]
            concede_luck = u["concede_luck"]
            xg_src = u["source"]
            u_n = max(u["matches"], 1)
            xg_compare = {
                "n": u_n,
                "source": xg_src,
                "xg_pg": u["xg_pg"],
                "npxg_pg": npxg_pg,
                "gf_pg": u["gf_pg"],
                "att_diff_total": luck_goals,
                "att_diff_pg": round(luck_goals / u_n, 2),
                "xga_pg": u["xga_pg"],
                "npxga_pg": npxga_pg,
                "ga_pg": u["ga_pg"],
                "def_diff_total": concede_luck,
                "def_diff_pg": round(concede_luck / u_n, 2),
            }
        else:
            # Lig ortalamasına kalibreli şut-kalite xG vekili (0.050 isabetsiz + 0.235 isabetli şut)
            xg_tot = (st["shots"] - st["sot"]) * 0.050 + st["sot"] * 0.235
            xga_tot = (st["shots_a"] - st["sot_a"]) * 0.050 + st["sot_a"] * 0.235
            npxg_pg = round(xg_tot / mp, 2)
            npxga_pg = round(xga_tot / mp, 2)
            luck_goals = round(st["gf"] - xg_tot, 2)
            concede_luck = round(xga_tot - st["ga"], 2)
            xg_src = f"Şut-Kalite xG ({mp}m)"
            xg_compare = {
                "n": mp,
                "source": xg_src,
                "xg_pg": npxg_pg,
                "npxg_pg": npxg_pg,
                "gf_pg": round(st["gf"] / mp, 2),
                "att_diff_total": luck_goals,
                "att_diff_pg": round(luck_goals / mp, 2),
                "xga_pg": npxga_pg,
                "npxga_pg": npxga_pg,
                "ga_pg": round(st["ga"] / mp, 2),
                "def_diff_total": concede_luck,
                "def_diff_pg": round(concede_luck / mp, 2),
            }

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

        # Rest days & 14-day load: ESPN canlı takviminden (lig+Avrupa+kupa) doldurulur; gecikmeli CSV kullanılmaz
        rest_days = None
        matches_14d = None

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

        m10 = st["all_matches"][-10:]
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
            "matches": [{"dt": x["dt"], "opp": x["opp"], "ha": x["ha"], "gf": x["gf"], "ga": x["ga"], "res": x["res"]} for x in m10],
        }

        h5 = st["home_matches"][-5:]
        a5 = st["away_matches"][-5:]
        last5_home = {
            "form": "".join(x[3] for x in h5),
            "pts": sum(x[2] for x in h5),
            "gf": sum(x[0] for x in h5),
            "ga": sum(x[1] for x in h5),
            "n": len(h5),
        }
        last5_away = {
            "form": "".join(x[3] for x in a5),
            "pts": sum(x[2] for x in a5),
            "gf": sum(x[0] for x in a5),
            "ga": sum(x[1] for x in a5),
            "n": len(a5),
        }

        profiles[t] = {
            "rank": rk,
            "pts": st["pts"],
            "ppg": round(st["pts"] / mp, 2),
            "form_all": last10["form"],
            "form_h": "".join(st["form_h"][-5:]),
            "form_a": "".join(st["form_a"][-5:]),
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
            "rest_days": rest_days,
            "matches_14d": matches_14d,
            "stakes_label": stakes[0],
            "stakes_score": stakes[1],
            "goals_ou": {
                "mp": mp,
                "avg_total": round(sum(st["goals_all"]) / mp, 2),
                "avg_gf": round(st["gf"] / mp, 2),
                "avg_ga": round(st["ga"] / mp, 2),
                "o15_pct": round(sum(1 for g in st["goals_all"] if g >= 2) / mp * 100, 1),
                "o25_pct": round(sum(1 for g in st["goals_all"] if g >= 3) / mp * 100, 1),
                "o25_h_pct": round(sum(1 for g in st["goals_h"] if g >= 3) / max(len(st["goals_h"]), 1) * 100, 1) if st["goals_h"] else None,
                "o25_a_pct": round(sum(1 for g in st["goals_a"] if g >= 3) / max(len(st["goals_a"]), 1) * 100, 1) if st["goals_a"] else None,
                "o35_pct": round(sum(1 for g in st["goals_all"] if g >= 4) / mp * 100, 1),
                "btts_pct": round(st["btts_cnt"] / mp * 100, 1),
            },
            "_goals_all": st["goals_all"],
            "results_vs": st["results_vs"],
        }

    # Style Matchup Residual + Similar-Opponent Goal Correlation (Anlamlı Gol İlişkisi)
    for t, p in profiles.items():
        by_arch = {}
        goals_by_arch = {}
        for opp, pts_e, _, tot_g, btts in p["results_vs"]:
            if opp not in profiles:
                continue
            oa = profiles[opp]["archetype"]
            exp_p = max(0.3, min(2.7, 1.35 + (p["ppg"] - profiles[opp]["ppg"]) * 0.75))
            by_arch.setdefault(oa, []).append(pts_e - exp_p)
            goals_by_arch.setdefault(oa, []).append(tot_g)
        p["arch_residuals"] = {
            oa: round(sum(vals) / len(vals), 2) for oa, vals in by_arch.items() if len(vals) >= 2
        }
        # Sezon içi toplam gol standart sapması (z-score testi için)
        g_all = p["_goals_all"]
        g_mean = p["goals_ou"]["avg_total"]
        g_var = sum((x - g_mean) ** 2 for x in g_all) / max(len(g_all), 1)
        g_std = max(math.sqrt(g_var), 0.85)
        arch_goal_rel = {}
        for oa, gvals in goals_by_arch.items():
            n = len(gvals)
            avg_g = round(sum(gvals) / n, 2)
            delta_g = round(avg_g - g_mean, 2)
            o25_a = round(sum(1 for g in gvals if g >= 3) / n * 100, 1)
            z = round(delta_g / (g_std / math.sqrt(n)), 2) if n >= 2 else 0.0
            sig = bool(n >= 3 and abs(delta_g) >= 0.45 and abs(z) >= 1.35)
            if n < 3:
                lbl = "Yetersiz örneklem"
            elif sig and delta_g > 0:
                lbl = "Anlamlı Üst eğilimi"
            elif sig and delta_g < 0:
                lbl = "Anlamlı Alt eğilimi"
            else:
                lbl = "Anlamlı sapma yok"
            arch_goal_rel[oa] = {
                "n": n, "avg_g": avg_g, "delta_g": delta_g,
                "o25_pct": o25_a, "z": z, "significant": sig, "label": lbl
            }
        p["arch_goal_rel"] = arch_goal_rel
        del p["_goals_all"]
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
