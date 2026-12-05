#!/usr/bin/env python3
"""
TotoRadar v3.1 — Otomatik Sakat & Cezalı Oyuncu Çekici (0 TL)
Kaynak: sportsgambler.com/injuries/football/ (8 lig ücretsiz açık tablolar)
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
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

_HEADER_NOISE = {"name", "player", "oyuncu", "pos", "position", "status", "injury", "reason"}

def fetch_league_injuries(sport_key):
    """
    SportsGambler lig sayfasından takım bazlı sakat/cezalı oyuncuların listesini çeker.
    Dönüş: { "Team Name": [{"name": "...", "status": "Kesin Yok"|"Şüpheli", "detail": "..."}], ... }
    """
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

    injuries_by_team = {}
    # Split by injury-block / team headers
    blocks = re.split(r'class="injuries-title[^"]*"[^>]*>', html)
    for blk in blocks[1:]:
        # Team name before closing tag
        m_team = re.match(r"\s*(?:<[^>]+>)*([^<]{2,50})", blk)
        if not m_team:
            continue
        team = m_team.group(1).strip()
        # Extract player rows inside block (limit to next 8000 chars)
        chunk = blk[:8000]
        players = []
        # Match player name + status/info
        for pm in re.finditer(r'class="inj-player"[^>]*>([^<]+)<.*?class="inj-info"[^>]*>([^<]*)<', chunk, re.S):
            pname = pm.group(1).strip()
            if not pname or pname.lower() in _HEADER_NOISE:
                continue
            pinfo = re.sub(r"\s+", " ", pm.group(2)).strip()
            low = pinfo.lower()
            status = "Şüpheli" if ("doubt" in low or "question" in low) else "Kesin Yok"
            if len(players) < 10:
                players.append({"name": pname, "status": status, "detail": pinfo[:40]})
        if players:
            injuries_by_team[team] = players
    return injuries_by_team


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
