#!/usr/bin/env python3
"""
TotoRadar v3.1 — Otomatik Spor Toto Bülteni & Kamuoyu Oynanma Yüzdesi Çekici (0 TL)
Kaynak: sportotohedef15.com (Nesine / Bilyoner / Misli ortalaması)
"""

import re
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
}

def _clean_team(name):
    s = name.lower().strip()
    for a, b in [("ş","s"),("ğ","g"),("ü","u"),("ö","o"),("ç","c"),("ı","i"),("é","e"),("á","a"),("ñ","n"),("."," ")]:
        s = s.replace(a, b)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TR_ALIASES:
        return TR_ALIASES[s]
    s = re.sub(r"\b(fc|fk|sk|ac|as|cf|sc|sv|rb|a s|sportif|faaliyetler|spor|united|city|olympique)\b", "", s)
    return re.sub(r"[^a-z0-9]", "", s)

def fetch_sportoto_bulletin():
    """
    sportotohedef15.com ana sayfasından aktif 15 maçın isimlerini ve ortalama %1/%X/%2 yüzdelerini çeker.
    Dönüş: [{"no": 1, "home": "...", "away": "...", "1": 58.0, "X": 23.0, "2": 19.0}, ...]
    """
    url = "https://www.sportotohedef15.com/"
    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 (TotoRadar/3.1)"})
        with urlopen(req, timeout=14) as r:
            html = r.read().decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"[SPORTOTO ATLA] Erişim hatası: {e}")
        return []

    # HTML'den metni sadeleştir ve 1..15. maç bloklarını ayrıştır
    txt = re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.S | re.I)
    txt = re.sub(r"<style[^>]*>.*?</style>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", "\n", txt)
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]

    results = []
    # Pattern: "1.Maç" veya "1. Maç" ardından ev sahibi + yüzdeler + "beraber" + yüzdeler + deplasman + yüzdeler
    i = 0
    while i < len(lines):
        m_no = re.match(r"^(\d{1,2})\.\s*Ma[çc]", lines[i], re.I)
        if m_no:
            no = int(m_no.group(1))
            if 1 <= no <= 15:
                block = lines[i + 1 : i + 30]
                # Find "beraber" pivot inside block
                b_idx = next((idx for idx, v in enumerate(block) if v.lower().startswith("beraber")), None)
                if b_idx is not None:
                    # Extract percentages around home / beraber / away
                    def extract_pcts(seg):
                        vals = [float(x) for x in re.findall(r"(\d{1,2}(?:\.\d+)?)\s*%", " ".join(seg))]
                        return round(sum(vals[:3]) / len(vals[:3]), 1) if vals else None

                    def extract_name(seg):
                        for s in seg:
                            if re.search(r"[a-zA-ZçğıöşüÇĞİÖŞÜ]{3,}", s) and "%" not in s and not re.match(r"^\d{2}\.\d{2}\.\d{4}", s):
                                return s
                        return ""

                    home_seg = block[:b_idx]
                    # After beraber: pcts then away name then pcts
                    after_b = block[b_idx + 1:]
                    # Find first team name after beraber's percentages
                    away_idx = next(
                        (idx for idx, v in enumerate(after_b)
                         if re.search(r"[a-zA-ZçğıöşüÇĞİÖŞÜ]{3,}", v) and "%" not in v),
                        None
                    )
                    if away_idx is not None:
                        draw_seg = after_b[:away_idx]
                        away_seg = after_b[away_idx:away_idx + 6]
                        h_name = extract_name(home_seg)
                        a_name = after_b[away_idx]
                        p1 = extract_pcts(home_seg)
                        px = extract_pcts(draw_seg)
                        p2 = extract_pcts(away_seg)
                        if h_name and a_name and p1 is not None and px is not None and p2 is not None:
                            tot = p1 + px + p2
                            if tot > 0:
                                p1, px, p2 = round(p1/tot*100, 1), round(px/tot*100, 1), round(p2/tot*100, 1)
                            results.append({"no": no, "home": h_name, "away": a_name, "1": p1, "X": px, "2": p2})
        i += 1

    # Deduplicate by match number
    dedup = {}
    for item in results:
        if item["no"] not in dedup:
            dedup[item["no"]] = item
    return list(dedup.values())

def match_sportoto_entry(home_api, away_api, bulletin_list):
    """Odds API maçını Spor Toto 15 maçlık bültenle eşleştirir."""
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
