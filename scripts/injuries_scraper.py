#!/usr/bin/env python3
"""
TotoRadar v5.0 — Otomatik Sakat & Cezalı Oyuncu Çekici (0 TL)
Kaynak: sportsgambler.com/injuries/football/ (13 lig ücretsiz açık tablolar)
- Kesin Yok (Sakat), Cezalı (Kırmızı/Sarı kart), Şüpheli ayrımı
- Sezon maç sayısı, pozisyon ve tahmini dönüş bilgisiyle önem sırasına göre tekilleştirme
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import html as html_lib
import re
import ssl
from urllib.request import urlopen, Request
from tactical_engine import match_team_key, CHROME_HEADERS

SG_SLUGS = {
    "soccer_epl": "england-premier-league",
    "soccer_spain_la_liga": "spain-la-liga",
    "soccer_italy_serie_a": "italy-serie-a",
    "soccer_germany_bundesliga": "germany-bundesliga",
    "soccer_france_ligue_one": "france-ligue-1",
    "soccer_turkey_super_league": "turkey-super-lig",
    "soccer_netherlands_eredivisie": "netherlands-eredivisie",
    "soccer_portugal_primeira_liga": "portugal-primeira-liga",
    "soccer_belgium_first_div": "belgium-first-division-a",
    "soccer_scotland_premiership": "scotland-premiership",
    "soccer_austria_bundesliga": "austria-bundesliga",
    "soccer_norway_eliteserien": "norway-eliteserien",
    "soccer_greece_super_league": "greece-super-league",
}

_HEADER_NOISE = {"name", "player", "oyuncu", "pos", "position", "status", "injury", "reason", "info", "type"}

_POS_MAP = {"G": "KL", "D": "DF", "M": "OS", "F": "FV"}

_REASON_TR = [
    ("2nd yellow", "Çift sarı (Kırmızı)"),
    ("second yellow", "Çift sarı (Kırmızı)"),
    ("red card (direct)", "Direkt kırmızı kart"),
    ("yellow cards", "Sarı kart cezası"),
    ("yellow card", "Sarı kart cezası"),
    ("red card", "Kırmızı kart cezası"),
    ("suspended", "Cezalı"),
    ("suspension", "Cezalı"),
    ("not registered", "Listede yok"),
    ("ineligible", "Oynayamaz"),
    ("hamstring", "Arka adale"),
    ("acl", "Çapraz bağ"),
    ("cruciate", "Çapraz bağ"),
    ("knee", "Diz"),
    ("ankle", "Ayak bileği"),
    ("thigh", "Uyluk"),
    ("calf", "Baldır"),
    ("groin", "Kasık"),
    ("muscle", "Kas"),
    ("knock", "Darbe"),
    ("illness", "Hastalık"),
    ("shoulder", "Omuz"),
    ("back", "Bel/Sırt"),
    ("foot", "Ayak"),
    ("achilles", "Aşil"),
    ("hip", "Kalça"),
    ("concussion", "Beyin sarsıntısı"),
    ("fitness", "Kondisyon"),
    ("international", "Milli takım"),
    ("personal", "Kişisel neden"),
    ("surgery", "Ameliyat"),
    ("other", "Kadro dışı / Belirsiz"),
]


def _translate_reason(info):
    raw = re.sub(r"\s+", " ", html_lib.unescape(info or "")).strip()
    low = raw.lower()
    for en, tr in _REASON_TR:
        if en in low:
            return tr
    return raw[:36] if raw else "Belirtilmedi"


def _parse_int(val):
    s = re.sub(r"[^0-9]", "", val or "")
    return int(s) if s else 0


def parse_sportsgambler_html(html):
    """SportsGambler HTML'inden takım bazlı tekilleştirilmiş sakat & cezalı listesini çıkarır."""
    injuries_by_team = {}
    blocks = re.split(r'class="injuries-title[^"]*"[^>]*>', html)
    for blk in blocks[1:]:
        m_team = re.match(r"\s*(?:<[^>]+>)*([^<]{2,50})", blk)
        if not m_team:
            continue
        team = html_lib.unescape(m_team.group(1)).strip()
        chunk = blk[:22000]
        seen_players = {}

        # Zengin yapısal satırları (inj-container) ayrıştır
        containers = re.findall(r'<div class="inj-container"[^>]*>(.*?)</div>', chunk, flags=re.S)
        for c in containers:
            if "inj-titles" in c:
                continue
            mp = re.search(r'class="inj-player"[^>]*>([^<]+)<', c)
            if not mp:
                continue
            pname = html_lib.unescape(mp.group(1)).strip()
            if not pname or pname.lower() in _HEADER_NOISE:
                continue
            mt = re.search(r'class="inj-type([^"]*)"', c)
            tcls = (mt.group(1) if mt else "").lower()
            mi = re.search(r'class="inj-info"[^>]*>([^<]*)<', c)
            pinfo_raw = mi.group(1).strip() if mi else ""
            low_info = pinfo_raw.lower()

            if "redcard" in tcls or any(w in low_info for w in ("yellow card", "red card", "suspend", "ban")):
                status = "Cezalı"
            elif "question" in tcls or "doubt" in low_info:
                status = "Şüpheli"
            else:
                status = "Kesin Yok"

            mpos = re.search(r'class="inj-position[^"]*"[^>]*>([^<]*)<', c)
            mgm = re.search(r'class="inj-game[^"]*"[^>]*>([^<]*)<', c)
            mgl = re.search(r'class="inj-goals[^"]*"[^>]*>([^<]*)<', c)
            mret = re.search(r'class="inj-return[^"]*"[^>]*>([^<]*)<', c)

            pos_raw = (mpos.group(1).strip().upper()[:1] if mpos else "")
            pos = _POS_MAP.get(pos_raw, pos_raw or "")
            apps = _parse_int(mgm.group(1) if mgm else "")
            goals = _parse_int(mgl.group(1) if mgl else "")
            ret_s = (mret.group(1).strip() if mret else "")
            if ret_s in ("-", "?", "Expected Return"):
                ret_s = ""

            key = re.sub(r"[^a-z0-9]", "", pname.lower())
            item = {
                "name": pname,
                "status": status,
                "detail": _translate_reason(pinfo_raw),
                "pos": pos,
                "apps": apps,
                "goals": goals,
                "return": ret_s[:16],
            }
            # Tekilleştir: aynı oyuncu varsa daha yüksek şiddet/maç sayısına sahip kaydı tut
            sev = {"Cezalı": 3, "Kesin Yok": 2, "Şüpheli": 1}
            prev = seen_players.get(key)
            if not prev or (sev.get(status, 0), apps) > (sev.get(prev["status"], 0), prev["apps"]):
                seen_players[key] = item

        # Eski/minimal HTML yedek ayrıştırıcı
        if not seen_players:
            for pm in re.finditer(r'class="inj-player"[^>]*>([^<]+)<.*?class="inj-info"[^>]*>([^<]*)<', chunk[:8000], re.S):
                pname = html_lib.unescape(pm.group(1)).strip()
                if not pname or pname.lower() in _HEADER_NOISE:
                    continue
                pinfo_raw = re.sub(r"\s+", " ", pm.group(2)).strip()
                low = pinfo_raw.lower()
                if any(w in low for w in ("yellow card", "red card", "suspend", "ban")):
                    status = "Cezalı"
                elif "doubt" in low or "question" in low:
                    status = "Şüpheli"
                else:
                    status = "Kesin Yok"
                key = re.sub(r"[^a-z0-9]", "", pname.lower())
                if key not in seen_players:
                    seen_players[key] = {
                        "name": pname,
                        "status": status,
                        "detail": _translate_reason(pinfo_raw),
                        "pos": "",
                        "apps": 0,
                        "goals": 0,
                        "return": "",
                    }

        if seen_players:
            sev_ord = {"Cezalı": 0, "Kesin Yok": 0, "Şüpheli": 1}
            players = sorted(
                seen_players.values(),
                key=lambda x: (sev_ord.get(x["status"], 1), -x["apps"], -x["goals"], x["name"]),
            )[:12]
            injuries_by_team[team] = players
    return injuries_by_team


def fetch_league_injuries(sport_key):
    """SportsGambler lig sayfasından takım bazlı sakat/cezalı oyuncuların listesini çeker."""
    slug = SG_SLUGS.get(sport_key)
    if not slug:
        return {}
    url = f"https://www.sportsgambler.com/injuries/football/{slug}/"
    try:
        req = Request(url, headers=CHROME_HEADERS)
        ctx = ssl._create_unverified_context()
        with urlopen(req, timeout=14, context=ctx) as r:
            html = r.read().decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"[INJURY ATLA] {sport_key}: {e}")
        return {}
    return parse_sportsgambler_html(html)


def fetch_all_injuries_parallel(keys=None):
    """Tüm tanımlı liglerin sakatlık listelerini paralel olarak çeker."""
    target_keys = list(keys) if keys else list(SG_SLUGS.keys())
    out = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_league_injuries, k): k for k in target_keys if k in SG_SLUGS}
        for f in as_completed(futs):
            k = futs[f]
            try:
                out[k] = f.result() or {}
            except Exception:
                out[k] = {}
    return out


def lookup_team_injuries(team_name, league_injuries, manual_map):
    if manual_map and team_name in manual_map:
        return manual_map[team_name]
    if not league_injuries:
        return []
    k = match_team_key(team_name, league_injuries.keys())
    return league_injuries[k] if k else []
