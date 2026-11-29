#!/usr/bin/env python3
"""
TotoRadar v3.3 — Çift Kaynaklı Spor Toto Bülten & Halk Yüzdesi Motoru (0 TL)
1. Birincil Kaynak: https://www.sportoto.gov.tr/spor-toto-listeler (resmî 15 maçlık en güncel program, yayınlandığı anda gelir)
2. İkincil Kaynak:  https://www.sportotohedef15.com/ (Nesine / Bilyoner / Misli oynanma yüzdelerini eşleştirir)
"""

import re
from datetime import datetime, timezone, timedelta
from difflib import SequenceMatcher
from urllib.request import urlopen, Request

TR_ALIASES = {
    "fenerbahce": "fenerbahce", "galatasaray": "galatasaray", "besiktas": "besiktas",
    "trabzon": "trabzonspor", "trabzonspor": "trabzonspor", "basaksehir": "basaksehir",
    "kasimpasa": "kasimpasa", "caykur rize": "rizespor", "rizespor": "rizespor",
    "goztepe": "goztepe", "alanya": "alanyaspor", "konya": "konyaspor",
    "samsun": "samsunspor", "genclerbirligi": "genclerbirligi", "gaziantep": "gaziantep",
    "amed": "amed", "corum": "corum", "kocaeli": "kocaelispor", "eyup": "eyupspor",
    "erzurum": "erzurumspor", "manc city": "manchestercity", "manc utd": "manchesterunited",
    "r madrid": "realmadrid", "a madrid": "atleticomadrid", "b dortmund": "borussiadortmund",
    "b leverkusen": "bayerleverkusen", "r sociedad": "realsociedad", "psg": "parissaintgermain",
    "as roma": "roma", "s lizbon": "sporting", "ca sofya": "cskasofia",
    "bayern munih": "bayernmunich", "bayern munich": "bayernmunich",
    "hertha bsc berlin": "herthaberlin", "afc bournemouth": "bournemouth",
    "brighton hove albion": "brighton", "brighton & hove albion": "brighton",
}

def _clean_team(name):
    s = name.lower().strip()
    for a, b in [("ş","s"),("ğ","g"),("ü","u"),("ö","o"),("ç","c"),("ı","i"),("é","e"),("á","a"),("ñ","n"),("."," "),("&"," ")]:
        s = s.replace(a, b)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TR_ALIASES:
        return TR_ALIASES[s]
    s = re.sub(r"\b(fc|fk|sk|ac|as|cf|sc|sv|rb|afc|bsc|a s|sportif|faaliyetler|spor|olympique)\b", "", s)
    return re.sub(r"[^a-z0-9]", "", s)

def _fetch_html(url, timeout=14):
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 (TotoRadar/3.3)"})
    with urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")

def fetch_official_sportoto():
    """sportoto.gov.tr/spor-toto-listeler tablosundan resmî 15 maçlık programı çeker."""
    url = "https://www.sportoto.gov.tr/spor-toto-listeler"
    try:
        html = _fetch_html(url)
    except Exception as e:
        print(f"[SPORTOTO RESMI ATLA] {e}")
        return []

    # Tablo satırlarını ayrıştır: <tr> içinde sıra (1..15), "Ev - Deplasman", tarih (dd.mm.yyyy), saat (HH:MM)
    tsi = timezone(timedelta(hours=3))
    matches = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S | re.I):
        tds = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", td)).strip() for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
        if len(tds) < 4:
            continue
        if not re.match(r"^\d{1,2}$", tds[0]):
            continue
        no = int(tds[0])
        if not (1 <= no <= 15):
            continue
        match_str = tds[1]
        if " - " not in match_str:
            continue
        home, away = [x.strip() for x in match_str.split(" - ", 1)]
        m_date = re.search(r"(\d{2}\.\d{2}\.\d{4})", " ".join(tds[2:]))
        m_time = re.search(r"(\d{2}:\d{2})", " ".join(tds[2:]))
        commence_iso = None
        if m_date and m_time:
            try:
                dt = datetime.strptime(f"{m_date.group(1)} {m_time.group(1)}", "%d.%m.%Y %H:%M").replace(tzinfo=tsi)
                commence_iso = dt.isoformat()
            except Exception:
                pass
        matches.append({
            "no": no, "home": home, "away": away,
            "commence_time": commence_iso,
            "1": None, "X": None, "2": None
        })
    return matches

def fetch_hedef15_pcts():
    """sportotohedef15.com'dan Nesine/Bilyoner/Misli ortalama yüzdelerini çeker."""
    try:
        html = _fetch_html("https://www.sportotohedef15.com/")
    except Exception as e:
        print(f"[HEDEF15 ATLA] {e}")
        return []

    txt = re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.S | re.I)
    txt = re.sub(r"<style[^>]*>.*?</style>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", "\n", txt)
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]

    results = []
    i = 0
    while i < len(lines):
        m_no = re.match(r"^(\d{1,2})\.\s*Ma[çc]", lines[i], re.I)
        if m_no:
            no = int(m_no.group(1))
            if 1 <= no <= 15:
                block = lines[i + 1 : i + 30]
                b_idx = next((idx for idx, v in enumerate(block) if v.lower().startswith("beraber")), None)
                if b_idx is not None:
                    def extract_pcts(seg):
                        vals = [float(x) for x in re.findall(r"(\d{1,2}(?:\.\d+)?)\s*%", " ".join(seg))]
                        return round(sum(vals[:3]) / len(vals[:3]), 1) if vals else None
                    def extract_name(seg):
                        for s in seg:
                            if re.search(r"[a-zA-ZçğıöşüÇĞİÖŞÜ]{3,}", s) and "%" not in s and not re.match(r"^\d{2}\.\d{2}\.\d{4}", s):
                                return s
                        return ""
                    home_seg = block[:b_idx]
                    after_b = block[b_idx + 1:]
                    away_idx = next((idx for idx, v in enumerate(after_b) if re.search(r"[a-zA-ZçğıöşüÇĞİÖŞÜ]{3,}", v) and "%" not in v), None)
                    if away_idx is not None:
                        h_name = extract_name(home_seg)
                        a_name = after_b[away_idx]
                        p1 = extract_pcts(home_seg)
                        px = extract_pcts(after_b[:away_idx])
                        p2 = extract_pcts(after_b[away_idx:away_idx + 6])
                        if h_name and a_name and p1 is not None and px is not None and p2 is not None:
                            tot = p1 + px + p2
                            if tot > 0:
                                p1, px, p2 = round(p1/tot*100, 1), round(px/tot*100, 1), round(p2/tot*100, 1)
                            results.append({"no": no, "home": h_name, "away": a_name, "1": p1, "X": px, "2": p2})
        i += 1
    dedup = {}
    for item in results:
        if item["no"] not in dedup:
            dedup[item["no"]] = item
    return list(dedup.values())

def fetch_sportoto_bulletin():
    """Resmî 15 maçlık bülteni (sportoto.gov.tr) çeker, Hedef15 yüzdeleri aynı haftaysa birleştirir."""
    official = fetch_official_sportoto()
    h15 = fetch_hedef15_pcts()
    if not official:
        return h15
    for om in official:
        matched = match_sportoto_entry(om["home"], om["away"], h15)
        if matched:
            om["1"], om["X"], om["2"] = matched["1"], matched["X"], matched["2"]
    return official

def match_sportoto_entry(home_api, away_api, bulletin_list):
    if not bulletin_list:
        return None
    nh, na = _clean_team(home_api), _clean_team(away_api)
    best, best_sc = None, 0.0
    for item in bulletin_list:
        ih, ia = _clean_team(item["home"]), _clean_team(item["away"])
        sh = 1.0 if (nh == ih or nh in ih or ih in nh) else SequenceMatcher(None, nh, ih).ratio()
        sa = 1.0 if (na == ia or na in ia or ia in na) else SequenceMatcher(None, na, ia).ratio()
        sc = (sh + sa) / 2.0
        if sc > best_sc and sh >= 0.55 and sa >= 0.55:
            best_sc, best = sc, item
    return best if best_sc >= 0.65 else None
