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
