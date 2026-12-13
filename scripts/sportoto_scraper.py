#!/usr/bin/env python3
"""
TotoRadar v3.4 — Çok Kaynaklı Dayanıklı Spor Toto Bülten & Halk Yüzdesi Motoru (0 TL)
1. Birincil: https://www.sportoto.gov.tr/spor-toto-listeler (resmî 15 maçlık program)
2. İkincil:  https://masteranaliz.com/spor-toto-programi (bulut sunuculardan erişilebilen canlı ayna)
3. Yüzdeler: https://www.sportotohedef15.com/ (Nesine/Bilyoner/Misli ortalama oynanma yüzdeleri)
4. Yedek:    docs/data/sportoto_bulletin.json (tüm canlı kaynaklar engellenirse yerel güncel program)
"""

import html as html_lib
import json
import os
import re
import ssl
from datetime import datetime, timezone, timedelta
from difflib import SequenceMatcher
from urllib.request import urlopen, Request

CHROME_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
}

TR_MONTHS = {
    "oca": 1, "sub": 2, "mar": 3, "nis": 4, "may": 5, "haz": 6,
    "tem": 7, "agu": 8, "eyl": 9, "eki": 10, "kas": 11, "ara": 12,
}

TR_ALIASES = {
    "fenerbahce": "fenerbahce", "galatasaray": "galatasaray", "besiktas": "besiktas",
    "trabzon": "trabzonspor", "trabzonspor": "trabzonspor",
    "basaksehir": "basaksehir", "rams basaksehir": "basaksehir", "istanbul basaksehir": "basaksehir",
    "kasimpasa": "kasimpasa",
    "caykur rize": "rizespor", "caykur rizespor": "rizespor", "rizespor": "rizespor",
    "goztepe": "goztepe",
    "alanya": "alanyaspor", "alanyaspor": "alanyaspor", "corendon alanyaspor": "alanyaspor",
    "konya": "konyaspor", "konyaspor": "konyaspor", "tumosan konyaspor": "konyaspor",
    "samsun": "samsunspor", "samsunspor": "samsunspor", "reeder samsunspor": "samsunspor",
    "genclerbirligi": "genclerbirligi", "natura dunyasi genclerbirligi": "genclerbirligi",
    "gaziantep": "gaziantep", "gaziantep fk": "gaziantep",
    "amed": "amed", "amedspor": "amed", "amed sfk": "amed", "amed sk": "amed", "amed s f": "amed", "amed sportif faaliyetler": "amed",
    "corum": "corum", "corum fk": "corum", "arca corum fk": "corum", "arca corum": "corum",
    "kocaeli": "kocaelispor", "kocaelispor": "kocaelispor",
    "eyup": "eyupspor", "eyupspor": "eyupspor", "ikas eyupspor": "eyupspor",
    "erzurum": "erzurumspor", "erzurumspor": "erzurumspor", "erzurumspor fk": "erzurumspor", "erzurum bb": "erzurumspor",
    "manc city": "manchestercity", "manc utd": "manchesterunited",
    "r madrid": "realmadrid", "a madrid": "atleticomadrid", "b dortmund": "borussiadortmund",
    "b leverkusen": "bayerleverkusen", "r sociedad": "realsociedad", "psg": "parissaintgermain",
    "as roma": "roma", "roma": "roma", "s lizbon": "sporting", "ca sofya": "cskasofia",
    "bayern munih": "bayernmunich", "bayern munich": "bayernmunich",
    "psv": "psveindhoven", "psv eindhoven": "psveindhoven",
    "sporting lizbon": "sporting", "sporting lisbon": "sporting", "sporting cp": "sporting",
    "bodo glimt": "bodoglimt", "bodo/glimt": "bodoglimt",
    "vfb stuttgart": "stuttgart",
    "hertha bsc berlin": "herthaberlin", "afc bournemouth": "bournemouth",
    "brighton hove albion": "brighton", "brighton & hove albion": "brighton",
    "brighton and hove albion": "brighton",
    "nottingham forest": "nottinghamforest", "hull city": "hullcity",
    "leeds united": "leedsunited", "crystal palace": "crystalpalace",
    "newcastle united": "newcastleunited", "manchester united": "manchesterunited",
    "manchester city": "manchestercity", "aston villa": "astonvilla",
    "eintracht frankfurt": "eintrachtfrankfurt", "borussia dortmund": "borussiadortmund",
    "bayer leverkusen": "bayerleverkusen", "rb leipzig": "rbleipzig", "leipzig": "rbleipzig",
    "real sociedad": "realsociedad", "real madrid": "realmadrid",
    "atletico madrid": "atleticomadrid", "inter": "inter", "inter milan": "inter", "ac milan": "acmilan", "milan": "acmilan",
    "como 1907": "como", "como": "como",
    "tottenham hotspur": "tottenham", "tottenham": "tottenham",
}

TR_SPONSOR_CLEAN_RE = re.compile(
    r"^(?:tumosan|ikas|rams|corendon|natura dunyasi|arca|caykur|atakas|net global|sipay|bellona|reeder|onvo|torku|medipol|gazisehir|mke|emre gokdemir insaat|solwie energy|trendyol|zecorner|ozbelsan|ahl|yukatel|vavacars|bitexen|mondihome)\s+"
)

def _norm_tr(s):
    s = s.lower().strip()
    for a, b in [("ş","s"),("ğ","g"),("ü","u"),("ö","o"),("ø","o"),("ç","c"),("ı","i"),("İ","i"),("é","e"),("á","a"),("ñ","n")]:
        s = s.replace(a, b)
    return s

def _clean_team(name):
    s = _norm_tr(name)
    s = s.replace(".", " ").replace("&", " ").replace("-", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if s in TR_ALIASES:
        return TR_ALIASES[s]
    s = TR_SPONSOR_CLEAN_RE.sub("", s).strip()
    if s in TR_ALIASES:
        return TR_ALIASES[s]
    s = re.sub(r"\b(fc|fk|sk|sfk|ac|as|cf|sc|sv|rb|afc|bsc|a s|s f|sportif|faaliyetler|spor|olympique|and|de)\b", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TR_ALIASES:
        return TR_ALIASES[s]
    return re.sub(r"[^a-z0-9]", "", s)

def _fetch_html(url, timeout=15):
    req = Request(url, headers=CHROME_HEADERS)
    ctx = ssl._create_unverified_context()
    with urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read().decode("utf-8", errors="ignore")

def parse_official_sportoto_html(html):
    """sportoto.gov.tr/spor-toto-listeler HTML tablosundan resmî 15 maçı ayrıştırır."""
    tsi = timezone(timedelta(hours=3))
    matches = []
    seen = set()
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S | re.I):
        tds = [
            re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", td))).strip()
            for td in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
        ]
        if len(tds) < 3:
            continue
        m_no = re.match(r"^(\d{1,2})\.?$", tds[0])
        if not m_no:
            continue
        no = int(m_no.group(1))
        if not (1 <= no <= 15) or no in seen:
            continue
        # "Ev - Deplasman" veya "Ev – Deplasman" biçimini bul
        match_cell = next((c for c in tds[1:4] if re.search(r"\s[-–—]\s", c) and not re.match(r"^\d{2}\.\d{2}", c)), None)
        if not match_cell:
            continue
        home, away = [x.strip() for x in re.split(r"\s[-–—]\s", match_cell, maxsplit=1)]
        row_rest = " ".join(tds[1:])
        m_date = re.search(r"(\d{2}\.\d{2}\.\d{4})", row_rest)
        m_time = re.search(r"(\d{2}:\d{2})", row_rest)
        commence_iso = None
        if m_date and m_time:
            try:
                dt = datetime.strptime(f"{m_date.group(1)} {m_time.group(1)}", "%d.%m.%Y %H:%M").replace(tzinfo=tsi)
                commence_iso = dt.isoformat()
            except Exception:
                pass
        seen.add(no)
        matches.append({
            "no": no, "home": home, "away": away,
            "commence_time": commence_iso,
            "1": None, "X": None, "2": None
        })
    matches.sort(key=lambda x: x["no"])
    return matches

def fetch_official_sportoto():
    url = "https://www.sportoto.gov.tr/spor-toto-listeler"
    try:
        html = _fetch_html(url)
        res = parse_official_sportoto_html(html)
        return res, (None if res else "tablo ayrıştırılamadı")
    except Exception as e:
        print(f"[SPORTOTO RESMI ATLA] {e}")
        return [], str(e)[:80]

def parse_masteranaliz_html(html, now_utc=None):
    """masteranaliz.com/spor-toto-programi sayfasından 15 maçı ayrıştırır."""
    tsi = timezone(timedelta(hours=3))
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(tsi)
    # Metin satırlarına dönüştür
    txt = re.sub(r"<script[^>]*>.*?</script>", "\n", html, flags=re.S | re.I)
    txt = re.sub(r"<style[^>]*>.*?</style>", "\n", txt, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", "\n", txt)
    txt = html_lib.unescape(txt)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in txt.splitlines() if ln.strip()]

    # Yılı daima güncel tarihten (now_dt.year) al; "2026/2027" sezon başlığından yanlışlıkla 2027 çekme!
    base_year = now_dt.year

    # Format: [no] [HH:MM] [Pzt/Sal/Çar/Per/Cum/Cmt/Paz DD Ay] [Home] [Away]
    day_pat = re.compile(r"^(?:Pzt|Sal|Çar|Car|Per|Cum|Cmt|Paz)\s+(\d{1,2})\s+([A-Za-zçğıöşüÇĞİÖŞÜ]{3,})$", re.I)
    LEAGUE_HEAD_MAP = [
        ("premier league", "Premier Lig"), ("la liga", "La Liga"), ("serie a", "Serie A"),
        ("bundesliga", "Bundesliga"), ("ligue 1", "Ligue 1"), ("super lig", "Süper Lig"),
        ("süper lig", "Süper Lig"), ("eredivisie", "Eredivisie"), ("primeira", "Primeira Liga"),
        ("coppa italia", "Coppa Italia"), ("dfb", "DFB-Pokal"), ("3. tur", "DFB-Pokal"),
        ("tur 1/8", "Coppa Italia"), ("sampiyonlar", "UCL"), ("avrupa ligi", "UEL"),
        ("konferans", "UECL"), ("fa cup", "FA Cup"), ("carabao", "Carabao Cup"),
        ("efl cup", "Carabao Cup"), ("copa del rey", "Copa del Rey"),
        ("coupe de france", "Coupe de France"), ("turkiye kupasi", "Türkiye Kupası"),
        ("championship", "Championship"),
    ]
    week_title = None
    for ln in lines[:40]:
        mw = re.search(r"(\d{1,2})\.\s*(?:Hafta|Oyun\s+Program[ıi])", ln, re.I)
        if mw:
            week_title = f"{mw.group(1)}. Hafta"
            md_span = re.search(r"(\d{1,2}\s*[–-]\s*\d{1,2}\s+[A-Za-zçğıöşüÇĞİÖŞÜ]+(?:\s+\d{4})?)", ln)
            if md_span:
                week_title = f"{week_title} · {md_span.group(1).strip()}"
            break
    current_league = None
    matches = []
    seen = set()
    i = 0
    while i < len(lines) - 4:
        low_ln = _norm_tr(lines[i])
        if len(low_ln) <= 45:
            for kw, lbl in LEAGUE_HEAD_MAP:
                if kw in low_ln:
                    current_league = lbl
                    break
        if re.match(r"^\d{1,2}$", lines[i]) and re.match(r"^\d{2}:\d{2}$", lines[i + 1]):
            no = int(lines[i])
            dm = day_pat.match(lines[i + 2])
            if 1 <= no <= 15 and no not in seen and dm:
                hhmm = lines[i + 1]
                day_num = int(dm.group(1))
                mon_key = _norm_tr(dm.group(2))[:3]
                mon_num = TR_MONTHS.get(mon_key)
                # Takım isimlerini topla (tek harfli ikon/badge satırlarını atla)
                teams = []
                j = i + 3
                while j < min(len(lines), i + 9) and len(teams) < 2:
                    cand = lines[j]
                    if re.match(r"^\d{1,2}$", cand) or re.match(r"^\d{2}:\d{2}$", cand):
                        break
                    if len(cand) >= 3 and "stat bilgisi" not in cand.lower():
                        teams.append(cand)
                    j += 1
                if len(teams) == 2:
                    commence_iso = None
                    if mon_num:
                        yr = base_year
                        # Aralık->Ocak geçişi kontrolü
                        if now_dt.month == 12 and mon_num == 1:
                            yr = now_dt.year + 1
                        elif now_dt.month == 1 and mon_num == 12:
                            yr = now_dt.year - 1
                        try:
                            hh, mm = map(int, hhmm.split(":"))
                            commence_iso = datetime(yr, mon_num, day_num, hh, mm, tzinfo=tsi).isoformat()
                        except Exception:
                            pass
                    seen.add(no)
                    matches.append({
                        "no": no, "home": teams[0], "away": teams[1],
                        "commence_time": commence_iso,
                        "league_hint": current_league,
                        "week_title": week_title,
                        "1": None, "X": None, "2": None
                    })
                    i = j
                    continue
        i += 1
    matches.sort(key=lambda x: x["no"])
    return matches

def fetch_masteranaliz_sportoto():
    url = "https://masteranaliz.com/spor-toto-programi"
    try:
        html = _fetch_html(url)
        res = parse_masteranaliz_html(html)
        return res, (None if res else "program ayrıştırılamadı")
    except Exception as e:
        print(f"[MASTERANALIZ ATLA] {e}")
        return [], str(e)[:80]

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
    txt = html_lib.unescape(txt)
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]

    tsi = timezone(timedelta(hours=3))
    results = []
    i = 0
    while i < len(lines):
        m_no = re.match(r"^(\d{1,2})\.\s*Ma[çc]", lines[i], re.I)
        if m_no:
            no = int(m_no.group(1))
            if 1 <= no <= 15:
                commence_iso = None
                m_dt = re.search(r"(\d{2}\.\d{2}\.\d{4})\s+(\d{2}:\d{2})", lines[i])
                if m_dt:
                    try:
                        commence_iso = datetime.strptime(f"{m_dt.group(1)} {m_dt.group(2)}", "%d.%m.%Y %H:%M").replace(tzinfo=tsi).isoformat()
                    except Exception:
                        pass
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
                            results.append({
                                "no": no, "home": h_name, "away": a_name,
                                "commence_time": commence_iso,
                                "1": p1, "X": px, "2": p2
                            })
        i += 1
    dedup = {}
    for item in results:
        if item["no"] not in dedup:
            dedup[item["no"]] = item
    return list(dedup.values())

def _filter_future(items, now_utc):
    out = []
    for it in items:
        ct = it.get("commence_time")
        if ct:
            try:
                if datetime.fromisoformat(ct).astimezone(timezone.utc) <= now_utc:
                    continue
            except Exception:
                pass
        out.append(it)
    return out

def _is_playable_bulletin(items, now_utc):
    """
    Bir Spor Toto bülteni YALNIZCA ilk maçı henüz başlamamışsa (tüm maçları gelecekteyse) oynanabilirdir.
    İlk maç başladığı anda bülten kapanır ve False döner.
    """
    if not items or len(items) < 10:
        return False
    dts = []
    for it in items:
        ct = it.get("commence_time")
        if not ct:
            return False
        try:
            dts.append(datetime.fromisoformat(ct).astimezone(timezone.utc))
        except Exception:
            return False
    return bool(dts) and min(dts) > now_utc


def fetch_sportoto_bulletin(cache_path=None):
    """
    Yalnızca oynanabilir (ilk maçı henüz başlamamış) Spor Toto bültenini döndürür.
    Bir bültendeki ilk maç başladığı anda bülten boş döner; yeni oynanabilir bülten geldiği an yüklenir.
    """
    now_utc = datetime.now(timezone.utc)
    errs = []
    bulletin = []
    source_used = None
    should_save_cache = False

    # 1. Resmî sportoto.gov.tr (yalnızca ilk maçı başlamamış tam bültense)
    off, err1 = fetch_official_sportoto()
    if _is_playable_bulletin(off, now_utc):
        bulletin = off
        source_used = f"sportoto.gov.tr ({len(off)} maç · açık bülten)"
        should_save_cache = True
    elif err1:
        errs.append(f"gov.tr: {err1}")

    # 2. Canlı ayna: masteranaliz.com (yalnızca ilk maçı başlamamış açık bültense)
    if not bulletin:
        ma, err2 = fetch_masteranaliz_sportoto()
        if _is_playable_bulletin(ma, now_utc):
            bulletin = ma
            source_used = f"masteranaliz.com ({len(ma)} maç · açık bülten)"
            should_save_cache = True
        elif ma:
            errs.append("canlı bülten başladı/kapandı")
        elif err2:
            errs.append(f"masteranaliz: {err2}")

    # 3. Canlı 3. kaynak: Hedef15 (ilk maçı gelecekte olan açık bültense)
    h15_prefetched = None
    if not bulletin:
        h15_prefetched = fetch_hedef15_pcts()
        if _is_playable_bulletin(h15_prefetched, now_utc):
            bulletin = sorted(h15_prefetched, key=lambda x: x["no"])
            source_used = f"sportotohedef15.com ({len(bulletin)} maç · açık bülten)"
            should_save_cache = True

    # 4. Yerel yedek (YALNIZCA ilk maçı henüz başlamamışsa geçerlidir; ilk maç başladıysa boşalt!)
    if not bulletin and cache_path and os.path.exists(cache_path):
        try:
            cached = json.load(open(cache_path, encoding="utf-8"))
            c_matches = cached.get("matches", []) if isinstance(cached, dict) else cached
            if _is_playable_bulletin(c_matches, now_utc):
                bulletin = c_matches
                source_used = f"Açık bülten ({len(c_matches)} maç)"
        except Exception as e:
            errs.append(f"yedek: {e}")

    if should_save_cache and bulletin and cache_path:
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({"source": source_used, "updated_at": now_utc.isoformat(), "matches": bulletin}, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # Hedef15 halk yüzdelerini YALNIZCA açık bültenle örtüşüyorsa (>=5 maç ve tarihler uyumluysa) eşleştir; kapalı bülteni asla geri getirme!
    if bulletin:
        h15 = h15_prefetched if h15_prefetched is not None else fetch_hedef15_pcts()
        if h15:
            matched_pct = 0
            for om in bulletin:
                ct_om = None
                if om.get("commence_time"):
                    try:
                        ct_om = datetime.fromisoformat(om["commence_time"]).astimezone(timezone.utc)
                    except Exception:
                        pass
                m = match_sportoto_entry(om["home"], om["away"], h15, commence_utc=ct_om)
                if m and all(m.get(k) is not None for k in ("1", "X", "2")):
                    om["1"], om["X"], om["2"] = m["1"], m["X"], m["2"]
                    matched_pct += 1
            if matched_pct >= 5:
                if "Hedef15" not in (source_used or ""):
                    source_used += f" + Hedef15 ({matched_pct} maç yüzdesi)"
            else:
                for om in bulletin:
                    om["1"] = om["X"] = om["2"] = None
    else:
        source_used = "Bülten kapandı · Yeni oynanabilir bülten bekleniyor"

    return bulletin, source_used

def match_sportoto_entry(home_api, away_api, bulletin_list, commence_utc=None):
    if not bulletin_list:
        return None
    nh, na = _clean_team(home_api), _clean_team(away_api)
    best, best_sc = None, 0.0
    for item in bulletin_list:
        # Tarih yakınlığı koruması: ±30 saat dışındaki aynı takım eşleşmesini (lig vs kupa) reddet
        if commence_utc is not None and item.get("commence_time"):
            try:
                it_utc = datetime.fromisoformat(item["commence_time"]).astimezone(timezone.utc)
                if abs((commence_utc - it_utc).total_seconds()) > 72 * 3600:
                    continue
            except Exception:
                pass
        ih, ia = _clean_team(item["home"]), _clean_team(item["away"])
        sh = 1.0 if nh == ih else (0.9 if (nh in ih or ih in nh) and min(len(nh), len(ih))/max(len(nh), len(ih), 1) >= 0.72 else SequenceMatcher(None, nh, ih).ratio())
        sa = 1.0 if na == ia else (0.9 if (na in ia or ia in na) and min(len(na), len(ia))/max(len(na), len(ia), 1) >= 0.72 else SequenceMatcher(None, na, ia).ratio())
        sc = (sh + sa) / 2.0
        if sc > best_sc and sh >= 0.55 and sa >= 0.55:
            best_sc, best = sc, item
    return best if best_sc >= 0.65 else None
