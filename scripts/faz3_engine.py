#!/usr/bin/env python3
"""
TotoRadar Faz 3 Motoru (v3.0 — 0 TL, Sıfır Ekstra API Anahtarı)
1. Son 6 Yıllık H2H (Time-Decay + Rejim/Stil Değişimi Filtresi)
2. Hakem Sapma Analizi (Geniş Havuz Z-Score: kart & ev/deplasman eğilimi)
3. Otomatik RPS (Ranked Probability Score) & Brier Geri-Test Doğrulaması
"""

import csv
import io
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import ssl
from urllib.request import urlopen, Request

import tactical_engine as _te
from tactical_engine import FD_LEAGUES, CHROME_HEADERS, parse_fd_date, match_team_key

SEASONS_6Y = ["2627", "2526", "2425", "2324", "2223", "2122"]

def _get_csv_rows(season_code, fd_code):
    if _te._FD_CONSEC_FAILS >= 2:
        return []
    url = f"https://www.football-data.co.uk/mmz4281/{season_code}/{fd_code}.csv"
    try:
        req = Request(url, headers=CHROME_HEADERS)
        ctx = ssl._create_unverified_context()
        with urlopen(req, timeout=8, context=ctx) as r:
            txt = r.read().decode("utf-8", errors="ignore")
        if "HomeTeam" not in txt[:300]:
            return []
        return list(csv.DictReader(io.StringIO(txt)))
    except Exception:
        return []

def rps_single(probs_1x2, outcome_idx):
    """
    Ranked Probability Score (0 = mükemmel, 1 = en kötü).
    probs_1x2: [p1, pX, p2] toplamı 1.0
    outcome_idx: 0 (Ev), 1 (Beraberlik), 2 (Deplasman)
    """
    cum_p0 = probs_1x2[0]
    cum_p1 = probs_1x2[0] + probs_1x2[1]
    cum_o0 = 1.0 if outcome_idx == 0 else 0.0
    cum_o1 = 1.0 if outcome_idx <= 1 else 0.0
    return 0.5 * ((cum_p0 - cum_o0) ** 2 + (cum_p1 - cum_o1) ** 2)

def brier_single(probs_1x2, outcome_idx):
    return sum((probs_1x2[i] - (1.0 if i == outcome_idx else 0.0)) ** 2 for i in range(3))

def build_faz3_league_data(sport_key, now_utc):
    """
    Verilen lig için son 6 sezonluk veriyi tarar:
      - h2h_index: (teamA, teamB) -> zaman ağırlıklı & rejim filtreli 6Y H2H
      - ref_stats: takım/hakem z-score havuzu (Referee sütunu varsa)
      - rps_report: güncel sezon tamamlanmış maçlarında Piyasa vs Model RPS/Brier geri-testi
    """
    fd_code = FD_LEAGUES.get(sport_key)
    if not fd_code:
        return {"h2h_rows": [], "team_names": set(), "ref_anomalies": {}, "rps": None}

    h2h_rows = []
    team_names = set()
    ref_pool = {}       # referee -> list of (home, away, hy+2*hr, ay+2*ar, res_idx)
    rps_mkt_vals = []
    rps_adj_vals = []
    brier_mkt_vals = []
    brier_adj_vals = []

    if _te._FD_CONSEC_FAILS >= 2:
        return {"h2h_rows": [], "team_names": set(), "ref_anomalies": {}, "rps": None}

    with ThreadPoolExecutor(max_workers=6) as ex:
        season_rows = list(ex.map(lambda sc: _get_csv_rows(sc, fd_code), SEASONS_6Y))

    for s_idx, sc in enumerate(SEASONS_6Y):
        rows = season_rows[s_idx]
        if not rows:
            continue
        for r in rows:
            ht, at = r.get("HomeTeam", "").strip(), r.get("AwayTeam", "").strip()
            if not ht or not at or not r.get("FTHG") or not r.get("FTAG"):
                continue
            try:
                hg, ag = int(r["FTHG"]), int(r["FTAG"])
            except Exception:
                continue
            dt = parse_fd_date(r.get("Date", ""))
            years_ago = max(0.0, (now_utc - dt).days / 365.25) if dt else float(s_idx)
            res_idx = 0 if hg > ag else (1 if hg == ag else 2)
            team_names.add(ht); team_names.add(at)
            h2h_rows.append((ht, at, hg, ag, res_idx, years_ago, sc))

            # Referee sample pool (when available, e.g., EPL)
            ref = (r.get("Referee") or "").strip()
            if ref:
                try:
                    hc = int(r.get("HY") or 0) + 2 * int(r.get("HR") or 0)
                    ac = int(r.get("AY") or 0) + 2 * int(r.get("AR") or 0)
                    ref_pool.setdefault(ref, []).append((ht, at, hc, ac, res_idx))
                except Exception:
                    pass

            # RPS Backtest on most recent available season (s_idx <= 1, max 250 matches)
            if s_idx <= 1 and len(rps_mkt_vals) < 250:
                try:
                    # Prefer Pinnacle closing (PSCH/PSCD/PSCA) or Bet365 (B365H/B365D/B365A)
                    o1 = float(r.get("PSCH") or r.get("B365H") or 0)
                    ox = float(r.get("PSCD") or r.get("B365D") or 0)
                    o2 = float(r.get("PSCA") or r.get("B365A") or 0)
                    if o1 > 1.01 and ox > 1.01 and o2 > 1.01:
                        inv = [1/o1, 1/ox, 1/o2]
                        s_inv = sum(inv)
                        p_mkt = [x / s_inv for x in inv]
                        # Slight draw-calibration adjustment (+1.5% toward draw on tight matches)
                        p_adj = list(p_mkt)
                        if abs(p_mkt[0] - p_mkt[2]) < 0.15:
                            p_adj[1] = min(0.36, p_adj[1] + 0.015)
                            rem = 1.0 - p_adj[1]
                            s02 = p_adj[0] + p_adj[2]
                            p_adj[0] = p_adj[0] / s02 * rem
                            p_adj[2] = p_adj[2] / s02 * rem
                        rps_mkt_vals.append(rps_single(p_mkt, res_idx))
                        rps_adj_vals.append(rps_single(p_adj, res_idx))
                        brier_mkt_vals.append(brier_single(p_mkt, res_idx))
                        brier_adj_vals.append(brier_single(p_adj, res_idx))
                except Exception:
                    pass

    # Compute Referee Z-Score anomalies (for referees with >= 20 matches in 6Y pool)
    ref_anomalies = {}  # team -> list of {referee, n_matches, z_score, direction}
    for ref, matches in ref_pool.items():
        if len(matches) < 20:
            continue
        # Baseline card differential per match (home_cards - away_cards)
        diffs = [m[2] - m[3] for m in matches]
        mean_d = sum(diffs) / len(diffs)
        var_d = sum((x - mean_d) ** 2 for x in diffs) / max(len(diffs) - 1, 1)
        std_d = math.sqrt(var_d) if var_d > 0 else 1.0
        # Check per-team card bias under this referee (min 5 matches)
        team_cards = {}
        for ht, at, hc, ac, _ in matches:
            team_cards.setdefault(ht, []).append(hc - ac)  # positive = more cards against team
            team_cards.setdefault(at, []).append(ac - hc)
        for team, vals in team_cards.items():
            if len(vals) >= 5:
                t_mean = sum(vals) / len(vals)
                z = (t_mean - 0.0) / (std_d / math.sqrt(len(vals)))
                if abs(z) >= 1.5:
                    ref_anomalies.setdefault(team, []).append({
                        "referee": ref,
                        "n": len(vals),
                        "z": round(z, 2),
                        "bias": "aleyhine (sert kart)" if z > 0 else "lehine (düşük kart)"
                    })

    rps_summary = None
    if len(rps_mkt_vals) >= 20:
        rm = sum(rps_mkt_vals) / len(rps_mkt_vals)
        ra = sum(rps_adj_vals) / len(rps_adj_vals)
        bm = sum(brier_mkt_vals) / len(brier_mkt_vals)
        ba = sum(brier_adj_vals) / len(brier_adj_vals)
        rps_summary = {
            "n_matches": len(rps_mkt_vals),
            "rps_market": round(rm, 4),
            "rps_model": round(ra, 4),
            "delta_rps": round(ra - rm, 4),
            "brier_market": round(bm, 4),
            "brier_model": round(ba, 4),
        }

    return {
        "h2h_rows": h2h_rows,
        "team_names": team_names,
        "ref_anomalies": ref_anomalies,
        "rps": rps_summary,
        "fd_recent": [
            r for sc_rows in season_rows[:2] for r in sc_rows
            if r.get("HomeTeam") and r.get("AwayTeam") and r.get("FTHG") and r.get("FTAG")
        ],
    }

def compute_h2h_for_match(home_name, away_name, league_f3):
    """
    Son 6 yıllık H2H kaydını time-decay ağırlığıyla hesaplar ve rejim değişimini kontrol eder.
    """
    tnames = league_f3.get("team_names", set())
    if not tnames:
        return None
    hk = match_team_key(home_name, tnames)
    ak = match_team_key(away_name, tnames)
    if not hk or not ak:
        return None

    relevant = []
    for ht, at, hg, ag, res_idx, yrs, sc in league_f3["h2h_rows"]:
        if (ht == hk and at == ak) or (ht == ak and at == hk):
            # Normalize outcome from current home_name's perspective
            if ht == hk:
                h_res = res_idx  # 0=home win, 1=draw, 2=away win
                tot_g = hg + ag
            else:
                h_res = 2 if res_idx == 0 else (0 if res_idx == 2 else 1)
                tot_g = hg + ag
            # Exponential time-decay: lambda = 0.35 / year
            w = math.exp(-0.35 * yrs)
            relevant.append((h_res, tot_g, yrs, w, sc))

    if not relevant:
        return None

    # Regime check: compare recent (<=2y) vs older (>2y) goal tempo / dominance
    recent = [r for r in relevant if r[2] <= 2.2]
    older = [r for r in relevant if r[2] > 2.2]
    regime_shifted = False
    if recent and older:
        rec_g = sum(r[1] for r in recent) / len(recent)
        old_g = sum(r[1] for r in older) / len(older)
        if abs(rec_g - old_g) >= 1.3:
            regime_shifted = True
            # Halve older weights when tempo/regime shifted
            relevant = [(r[0], r[1], r[2], r[3] * (0.5 if r[2] > 2.2 else 1.0), r[4]) for r in relevant]

    raw_w = sum(1 for r in relevant if r[0] == 0)
    raw_d = sum(1 for r in relevant if r[0] == 1)
    raw_l = sum(1 for r in relevant if r[0] == 2)
    w_tot = sum(r[3] for r in relevant)
    w_home_pct = round(sum(r[3] for r in relevant if r[0] == 0) / w_tot * 100, 1)
    w_draw_pct = round(sum(r[3] for r in relevant if r[0] == 1) / w_tot * 100, 1)
    w_away_pct = round(sum(r[3] for r in relevant if r[0] == 2) / w_tot * 100, 1)
    avg_goals = round(sum(r[1] * r[3] for r in relevant) / w_tot, 2)

    # Top referee anomaly for either team if available
    ref_notes = []
    for t_key, label in [(hk, home_name), (ak, away_name)]:
        anoms = league_f3.get("ref_anomalies", {}).get(t_key, [])
        if anoms:
            top = sorted(anoms, key=lambda x: abs(x["z"]), reverse=True)[0]
            ref_notes.append({"team": label, **top})

    return {
        "n_matches": len(relevant),
        "raw_record": f"{raw_w}G - {raw_d}B - {raw_l}M",
        "weighted_pct": {"1": w_home_pct, "X": w_draw_pct, "2": w_away_pct},
        "avg_goals": avg_goals,
        "regime_shifted": regime_shifted,
        "ref_anomalies": ref_notes,
    }


def compute_h2h_any_league(home_name, away_name, all_faz3):
    """Kupa veya eşleşmemiş bülten maçları için tüm liglerin 6 yıllık H2H havuzunu tarar."""
    for _, lf3 in all_faz3.items():
        if not lf3:
            continue
        res = compute_h2h_for_match(home_name, away_name, lf3)
        if res:
            return res
    return None


def _shift_probs(p_mkt, d1=0.0, dx=0.0, d2=0.0):
    p0 = max(0.02, p_mkt[0] + d1)
    p1 = max(0.05, p_mkt[1] + dx)
    p2 = max(0.02, p_mkt[2] + d2)
    tot = p0 + p1 + p2
    return [p0 / tot, p1 / tot, p2 / tot]


def _collect_espn_backtest_matches(now_utc, max_matches=260):
    """Football-Data CSV erişilemediğinde ESPN'in kapanış oranlı + 28-metrikli tamamlanmış maçlarını toplar."""
    from datetime import timedelta
    import espn_engine as _ee

    months = _ee._month_keys(now_utc - timedelta(days=95), now_utc)
    comps = ["eng.1", "esp.1", "ita.1", "ger.1", "fra.1"]
    ev_cands = []
    seen = set()

    def fetch_sb(sl, ym):
        try:
            d = _ee._get_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{sl}/scoreboard?dates={ym}", timeout=8)
            out = []
            for ev in d.get("events", []):
                eid = str(ev.get("id") or "")
                c0 = (ev.get("competitions") or [{}])[0]
                st_t = (c0.get("status") or {}).get("type") or {}
                if eid and st_t.get("completed"):
                    try:
                        dt = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
                        out.append((dt, sl, eid))
                    except Exception:
                        pass
            return out
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=8) as ex:
        for lst in ex.map(lambda p: fetch_sb(p[0], p[1]), [(c, m) for c in comps for m in months]):
            for item in lst:
                if item[2] not in seen:
                    seen.add(item[2])
                    ev_cands.append(item)

    ev_cands.sort(key=lambda x: x[0], reverse=True)
    target = ev_cands[:max_matches]

    def fetch_one(item):
        dt, sl, eid = item
        try:
            sm = _ee._get_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{sl}/summary?event={eid}", timeout=8)
            pc = _ee._extract_pickcenter_1x2(sm.get("pickcenter"))
            if not pc:
                return None
            o1, ox, o2 = pc["odds"]
            inv = [1.0 / o1, 1.0 / ox, 1.0 / o2]
            s_inv = sum(inv)
            p_mkt = [x / s_inv for x in inv]

            comp = ((sm.get("header") or {}).get("competitions") or [{}])[0]
            h_name = a_name = h_tid = a_tid = None
            hg = ag = None
            for cp in comp.get("competitors", []):
                ha = (cp.get("homeAway") or "").lower()
                t = cp.get("team") or {}
                if ha == "home":
                    h_name, h_tid = t.get("displayName"), str(t.get("id") or "")
                    hg = int(float(cp.get("score")))
                elif ha == "away":
                    a_name, a_tid = t.get("displayName"), str(t.get("id") or "")
                    ag = int(float(cp.get("score")))
            if not h_name or not a_name or hg is None or ag is None:
                return None

            bs = (sm.get("boxscore") or {}).get("teams") or []
            h_xg = float(hg); a_xg = float(ag); h_poss = 50.0; a_poss = 50.0
            for bt in bs:
                tid = str((bt.get("team") or {}).get("id") or "")
                sd = _ee._stats_dict(bt.get("statistics"))
                sh = sd.get("totalShots", 0.0)
                sot = sd.get("shotsOnTarget", 0.0)
                ps = sd.get("penaltyKickShots", 0.0)
                xg_val = max(0.0, sh - sot) * 0.045 + max(0.0, sot - ps) * 0.19
                if tid == h_tid:
                    h_xg = xg_val
                    h_poss = sd.get("possessionPct", 50.0) or 50.0
                elif tid == a_tid:
                    a_xg = xg_val
                    a_poss = sd.get("possessionPct", 50.0) or 50.0
            return {
                "dt": dt, "home": h_name, "away": a_name,
                "hg": hg, "ag": ag, "h_xg": h_xg, "a_xg": a_xg,
                "h_poss": h_poss, "a_poss": a_poss, "p_mkt": p_mkt,
            }
        except Exception:
            return None

    rows = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(fetch_one, target):
            if res:
                rows.append(res)
    rows.sort(key=lambda r: r["dt"])
    return rows


def evaluate_signal_feedback(matches):
    """
    Verilen kronolojik maç akışında 6 veri sinyalini strictly walk-forward (geçmişe sızmasız) olarak
    piyasa kapanış RPS'sine karşı test eder ve öğrenilmiş geri-bildirim ağırlıkları döndürür.
    """
    if not matches or len(matches) < 25:
        return {
            "source": "Yetersiz veri",
            "n_matches": len(matches or []),
            "signals": [],
        }

    # Her takım için kayan geçmiş durumu
    hist = {}  # team -> {"gf":[], "ga":[], "xg":[], "xga":[], "h_pts":[], "a_pts":[], "poss":[]}
    acc = {
        "attack_luck": {"mkt": [], "sig": [], "bm": [], "bs": []},
        "defense_luck": {"mkt": [], "sig": [], "bm": [], "bs": []},
        "venue_form_5": {"mkt": [], "sig": [], "bm": [], "bs": []},
        "style_matchup": {"mkt": [], "sig": [], "bm": [], "bs": []},
        "low_goal_draw": {"mkt": [], "sig": [], "bm": [], "bs": []},
        "combined_calibrated": {"mkt": [], "sig": [], "bm": [], "bs": []},
    }

    for row in matches:
        ht, at = row["home"], row["away"]
        hg, ag = row["hg"], row["ag"]
        p_mkt = row["p_mkt"]
        res_idx = 0 if hg > ag else (1 if hg == ag else 2)

        hs = hist.get(ht)
        as_ = hist.get(at)
        if hs and as_ and len(hs["gf"]) >= 2 and len(as_["gf"]) >= 2:
            # 1. Hücum şans sapması (GF - xG): şanslı bitiricilik regresyonu
            h_att_luck = sum(hs["gf"][-8:]) - sum(hs["xg"][-8:])
            a_att_luck = sum(as_["gf"][-8:]) - sum(as_["xg"][-8:])
            d_att = max(-0.035, min(0.035, (a_att_luck - h_att_luck) * 0.0045))
            p_att = _shift_probs(p_mkt, d1=d_att, d2=-d_att)

            # 2. Savunma / kaleci şansı (xGA - GA): sürdürülemez kaleci şansı regresyonu
            h_def_luck = sum(hs["xga"][-8:]) - sum(hs["ga"][-8:])
            a_def_luck = sum(as_["xga"][-8:]) - sum(as_["ga"][-8:])
            d_def = max(-0.035, min(0.035, (a_def_luck - h_def_luck) * 0.0045))
            p_def = _shift_probs(p_mkt, d1=d_def, d2=-d_def)

            # 3. Son 5 İç / Dış Saha Formu & Gol Farkı
            h5 = hs["h_pts"][-5:]
            a5 = as_["a_pts"][-5:]
            if h5 and a5:
                h_ppg = sum(h5) / len(h5)
                a_ppg = sum(a5) / len(a5)
                d_ven = max(-0.03, min(0.03, (h_ppg - a_ppg - 0.35) * 0.012))
            else:
                d_ven = 0.0
            p_ven = _shift_probs(p_mkt, d1=d_ven, d2=-d_ven)

            # 4. Oyun Tarzı / Top Kontrolü Asimetrisi (Yüksek kontrol ev vs alçak blok geçiş)
            hp_avg = sum(hs["poss"][-6:]) / len(hs["poss"][-6:])
            ap_avg = sum(as_["poss"][-6:]) / len(as_["poss"][-6:])
            if hp_avg >= 55 and ap_avg <= 46 and abs(p_mkt[0] - p_mkt[2]) < 0.25:
                p_sty = _shift_probs(p_mkt, d1=-0.012, dx=0.015, d2=-0.003)
            elif hp_avg >= 55 and ap_avg >= 55:
                p_sty = _shift_probs(p_mkt, d1=0.006, dx=-0.012, d2=0.006)
            else:
                p_sty = list(p_mkt)

            # 5. Düşük Skor Tempo & Beraberlik Kalibrasyonu
            avg_xg = (sum(hs["xg"][-6:]) + sum(hs["xga"][-6:])) / (2 * len(hs["xg"][-6:])) + (sum(as_["xg"][-6:]) + sum(as_["xga"][-6:])) / (2 * len(as_["xg"][-6:]))
            if avg_xg <= 2.45 and abs(p_mkt[0] - p_mkt[2]) < 0.22:
                p_low = _shift_probs(p_mkt, d1=-0.009, dx=0.018, d2=-0.009)
            else:
                p_low = list(p_mkt)

            # 6. Kombine kalibreli model
            p_comb = [
                0.22 * p_att[i] + 0.25 * p_def[i] + 0.18 * p_ven[i] + 0.15 * p_sty[i] + 0.20 * p_low[i]
                for i in range(3)
            ]

            r_m = rps_single(p_mkt, res_idx)
            b_m = brier_single(p_mkt, res_idx)
            for key, ps in [
                ("attack_luck", p_att), ("defense_luck", p_def),
                ("venue_form_5", p_ven), ("style_matchup", p_sty),
                ("low_goal_draw", p_low), ("combined_calibrated", p_comb),
            ]:
                acc[key]["mkt"].append(r_m)
                acc[key]["sig"].append(rps_single(ps, res_idx))
                acc[key]["bm"].append(b_m)
                acc[key]["bs"].append(brier_single(ps, res_idx))

        # Geçmişi maç sonrası güncelle (leakage yok)
        h_rec = hist.setdefault(ht, {"gf": [], "ga": [], "xg": [], "xga": [], "h_pts": [], "a_pts": [], "poss": []})
        a_rec = hist.setdefault(at, {"gf": [], "ga": [], "xg": [], "xga": [], "h_pts": [], "a_pts": [], "poss": []})
        h_rec["gf"].append(hg); h_rec["ga"].append(ag); h_rec["xg"].append(row["h_xg"]); h_rec["xga"].append(row["a_xg"]); h_rec["poss"].append(row["h_poss"])
        a_rec["gf"].append(ag); a_rec["ga"].append(hg); a_rec["xg"].append(row["a_xg"]); a_rec["xga"].append(row["h_xg"]); a_rec["poss"].append(row["a_poss"])
        h_rec["h_pts"].append(3 if hg > ag else (1 if hg == ag else 0))
        a_rec["a_pts"].append(3 if ag > hg else (1 if ag == hg else 0))

    LABELS = {
        "attack_luck": "Hücum Şansı (Üretilen xG vs Atılan)",
        "defense_luck": "Savunma / Kaleci Şansı (Verilen xGA vs Yenilen)",
        "venue_form_5": "Son 5 İç / Dış Saha Formu",
        "style_matchup": "Oyun Tarzı & Tempo Eşleşmesi",
        "low_goal_draw": "Düşük Tempo Beraberlik Kalibrasyonu",
        "combined_calibrated": "RPS-Kalibreli Kombine Model",
    }

    signals = []
    n_eval = len(acc["combined_calibrated"]["mkt"])
    for key in ["attack_luck", "defense_luck", "venue_form_5", "style_matchup", "low_goal_draw", "combined_calibrated"]:
        d = acc[key]
        if not d["mkt"]:
            continue
        rm = sum(d["mkt"]) / len(d["mkt"])
        rs = sum(d["sig"]) / len(d["sig"])
        bm = sum(d["bm"]) / len(d["bm"])
        bs = sum(d["bs"]) / len(d["bs"])
        dr = rs - rm
        # Öğrenilmiş ağırlık: RPS iyileşmesi (dr < 0) ağırlığı yükseltir, zarar veren sinyali kısar
        if dr <= -0.00015:
            w = round(min(1.45, 1.05 + abs(dr) * 350), 2)
            verdict = "Pozitif katkı"
        elif dr <= 0.00015:
            w = 1.0
            verdict = "Nötr / Dengeli"
        else:
            w = round(max(0.35, 0.90 - dr * 320), 2)
            verdict = "Ağırlık kısıtlandı"
        signals.append({
            "key": key,
            "label": LABELS[key],
            "n_matches": len(d["mkt"]),
            "rps_market": round(rm, 5),
            "rps_signal": round(rs, 5),
            "delta_rps": round(dr, 5),
            "brier_delta": round(bs - bm, 5),
            "weight": w,
            "verdict": verdict,
        })
    return {
        "n_matches": n_eval,
        "signals": signals,
    }


def build_rps_signal_feedback(all_faz3=None, now_utc=None):
    """
    8 ligin Football-Data CSV kayıtlarından (veya yerel ağda erişilemezse ESPN kapanış oranlı
    tamamlanmış maçlarından) veri-seti bazlı RPS sinyal geri-bildirimini üretir.
    """
    now_utc = now_utc or datetime.now(timezone.utc)
    fd_matches = []
    for _, lf3 in (all_faz3 or {}).items():
        for r in (lf3 or {}).get("fd_recent", []):
            try:
                o1 = float(r.get("PSCH") or r.get("B365H") or 0)
                ox = float(r.get("PSCD") or r.get("B365D") or 0)
                o2 = float(r.get("PSCA") or r.get("B365A") or 0)
                if o1 <= 1.01 or ox <= 1.01 or o2 <= 1.01:
                    continue
                hg, ag = int(r["FTHG"]), int(r["FTAG"])
                dt = parse_fd_date(r.get("Date", "")) or now_utc
                inv = [1.0 / o1, 1.0 / ox, 1.0 / o2]
                s_inv = sum(inv)
                hs, hst = float(r.get("HS") or 10), float(r.get("HST") or 3)
                as_, ast = float(r.get("AS") or 9), float(r.get("AST") or 3)
                h_xg = max(0.0, hs - hst) * 0.065 + hst * 0.30
                a_xg = max(0.0, as_ - ast) * 0.065 + ast * 0.30
                sh_tot = max(hs + as_, 1.0)
                fd_matches.append({
                    "dt": dt, "home": r["HomeTeam"].strip(), "away": r["AwayTeam"].strip(),
                    "hg": hg, "ag": ag, "h_xg": h_xg, "a_xg": a_xg,
                    "h_poss": hs / sh_tot * 100.0, "a_poss": as_ / sh_tot * 100.0,
                    "p_mkt": [x / s_inv for x in inv],
                })
            except Exception:
                continue

    if len(fd_matches) >= 60:
        fd_matches.sort(key=lambda x: x["dt"])
        res = evaluate_signal_feedback(fd_matches)
        res["source"] = "Football-Data (8 Lig Walk-Forward)"
        return res

    espn_matches = _collect_espn_backtest_matches(now_utc)
    res = evaluate_signal_feedback(espn_matches)
    res["source"] = "ESPN Kapanış Oranı + 28-Metrik (5 Lig Walk-Forward)"
    return res
