#!/usr/bin/env python3
"""
TotoRadar v4.2 — Yüksek Eforlu Kombinatoryal Yapay Zeka Kupon Optimizatörü (0 TL)
- Veri seti RPS geri-bildirim ağırlıklarını (attack_luck, defense_luck, venue_form_5, style_matchup, low_goal_draw) okur.
- Her maç için bağımsız Dixon-Coles iki değişkenli Poisson temel dağılımı kurup piyasa ile harmanlar.
- Olası sapmaları & varyantları (kaleci şansı regresyonu, düşük tempo X kilitlenmesi, yorgunluk/eksik çöküşü,
  iç/dış saha ayrışması) hesaplar.
- 100 TL (10 kolon), 160 TL (16 kolon) ve 320 TL (32 kolon) için tam dinamik programlama (DP) ile
  15/15 ve 14+ ihtimalini maksimize eden kombinasyonları seçer.
"""

from itertools import combinations
import math


def _dixon_coles_probs(lam_h, lam_a, rho=-0.075):
    """Dixon-Coles düşük skor düzeltmeli iki değişkenli Poisson 1/X/2 dağılımı."""
    p1 = px = p2 = 0.0
    max_g = 7
    fact = [math.factorial(i) for i in range(max_g + 1)]
    ph_arr = [math.exp(-lam_h) * (lam_h ** i) / fact[i] for i in range(max_g + 1)]
    pa_arr = [math.exp(-lam_a) * (lam_a ** j) / fact[j] for j in range(max_g + 1)]
    for gh in range(max_g + 1):
        for ga in range(max_g + 1):
            tau = 1.0
            if gh == 0 and ga == 0:
                tau = max(0.5, 1.0 - lam_h * lam_a * rho)
            elif gh == 1 and ga == 0:
                tau = max(0.5, 1.0 + lam_a * rho)
            elif gh == 0 and ga == 1:
                tau = max(0.5, 1.0 + lam_h * rho)
            elif gh == 1 and ga == 1:
                tau = max(0.5, 1.0 - rho)
            prob = ph_arr[gh] * pa_arr[ga] * tau
            if gh > ga:
                p1 += prob
            elif gh == ga:
                px += prob
            else:
                p2 += prob
    tot = p1 + px + p2 or 1.0
    return {"1": p1 / tot, "X": px / tot, "2": p2 / tot}


def _extract_signal_weights(rps_signals):
    weights = {
        "attack_luck": 1.0,
        "defense_luck": 1.0,
        "venue_form_5": 1.0,
        "style_matchup": 1.0,
        "low_goal_draw": 1.0,
    }
    for s in (rps_signals or {}).get("signals", []):
        k = s.get("key")
        if k in weights and isinstance(s.get("weight"), (int, float)):
            weights[k] = float(s["weight"])
    return weights


def _venue_ppg(side, key):
    v = side.get(key) if side else None
    if v and v.get("n", 0) >= 2:
        return v["pts"] / v["n"], (v["gf"] - v["ga"]) / v["n"], v
    form = (side or {}).get("form_venue") or ""
    if form:
        pts = sum(3 if c == "G" else (1 if c == "B" else 0) for c in form)
        return pts / len(form), 0.0, {"form": form, "pts": pts, "gf": None, "ga": None, "n": len(form)}
    return None, 0.0, None


def compute_match_posterior(m, weights):
    """Her Spor Toto maçı için derin temel model + piyasa harmanı ve sapma/varyant senaryoları."""
    raw_p = m.get("prob_sharp") or {"1": 34.0, "X": 33.0, "2": 33.0}
    s_raw = sum(float(raw_p[k]) for k in ("1", "X", "2")) or 100.0
    p_mkt = {k: max(0.03, float(raw_p[k]) / s_raw) for k in ("1", "X", "2")}

    tac = m.get("tactical") or {}
    h = tac.get("home")
    a = tac.get("away")

    w_att = weights.get("attack_luck", 1.0)
    w_def = weights.get("defense_luck", 1.0)
    w_ven = weights.get("venue_form_5", 1.0)
    w_sty = weights.get("style_matchup", 1.0)
    w_low = weights.get("low_goal_draw", 1.0)

    rho = -0.075
    draw_variant_score = 0.0
    deviations = []
    evidence = []

    if h and a:
        # 1. Temel beklenen gol (npxG + rakip npxGA)
        base_h = max(0.42, min(3.1, (float(h.get("npxg_pg", 1.25)) + float(a.get("npxga_pg", 1.25))) / 2.0 * 1.10))
        base_a = max(0.38, min(2.9, (float(a.get("npxg_pg", 1.15)) + float(h.get("npxga_pg", 1.25))) / 2.0 * 0.91))
        evidence.append(
            f"{m['home']} {h.get('npxg_pg', 0):.2f} npxG / {h.get('npxga_pg', 0):.2f} npxGA, "
            f"{m['away']} {a.get('npxg_pg', 0):.2f} npxG / {a.get('npxga_pg', 0):.2f} npxGA üretiyor"
        )

        # 2. Hücum şans sapması (Üretilen xG vs Atılan gol — ortalamaya dönüş)
        hl_att = float(h.get("luck_goals") or 0.0)
        al_att = float(a.get("luck_goals") or 0.0)
        if abs(hl_att) >= 1.4:
            adj = max(-0.14, min(0.14, -hl_att * 0.025 * w_att))
            base_h *= (1.0 + adj)
            if hl_att >= 1.8:
                deviations.append(("bitiricilik", f"{m['home']} ürettiğinden +{hl_att:.1f} gol fazla atmış; bitiricilik soğuması skoru aşağı çekebilir"))
            elif hl_att <= -1.4:
                deviations.append(("bitiricilik", f"{m['home']} xG'sinin {hl_att:.1f} gol altında kalarak şanssız dönem geçirmiş; patlama potansiyeli taşıyor"))
        if abs(al_att) >= 1.4:
            adj = max(-0.14, min(0.14, -al_att * 0.025 * w_att))
            base_a *= (1.0 + adj)
            if al_att >= 1.8:
                deviations.append(("bitiricilik", f"{m['away']} xG beklentisinin +{al_att:.1f} gol üzerinde skor bulmuş; regresyon riski taşıyor"))
            elif al_att <= -1.4:
                deviations.append(("bitiricilik", f"{m['away']} oyun gücüne göre {al_att:.1f} gol eksik üretmiş; gerçek tehlikesi tabeladan yüksek"))

        # 3. Savunma / kaleci şansı (Verilen xGA vs Yenilen gol)
        hl_def = float(h.get("concede_luck") or 0.0)
        al_def = float(a.get("concede_luck") or 0.0)
        if abs(hl_def) >= 1.4:
            # hl_def > 0 -> rakibe xGA verip az gol yemiş (kaleci şansı -> rakip golü artabilir)
            adj = max(-0.15, min(0.15, hl_def * 0.026 * w_def))
            base_a *= (1.0 + adj)
            if hl_def >= 1.6:
                deviations.append(("kaleci_regresyon", f"{m['home']} verdiği pozisyonlara göre {hl_def:+.1f} gol az yemiş (sürdürülemez kaleci şansı); savunma kırılma riski var"))
            elif hl_def <= -1.5:
                deviations.append(("savunma_toparlanma", f"{m['home']} kalesinde xGA'sından {-hl_def:.1f} gol fazla görmüş; savunma şanssızlığı normale dönebilir"))
        if abs(al_def) >= 1.4:
            adj = max(-0.15, min(0.15, al_def * 0.026 * w_def))
            base_h *= (1.0 + adj)
            if al_def >= 1.6:
                deviations.append(("kaleci_regresyon", f"{m['away']} savunması xGA'sından {al_def:+.1f} gol daha az yiyerek şanslı kalmış; bu maçta açık verme riski yüksek"))
            elif al_def <= -1.5:
                deviations.append(("savunma_toparlanma", f"{m['away']} verdiği şansa göre {-al_def:.1f} gol fazla yemiş; gerçek savunma direnci daha sağlam"))

        # 4. Son 5 İç Saha vs Son 5 Dış Saha formu
        h_ppg5, h_gd5, h5_obj = _venue_ppg(h, "last5_home")
        a_ppg5, a_gd5, a5_obj = _venue_ppg(a, "last5_away")
        if h_ppg5 is not None and a_ppg5 is not None:
            ven_diff = (h_ppg5 - a_ppg5 - 0.30) + (h_gd5 - a_gd5) * 0.25
            v_adj = max(-0.12, min(0.12, ven_diff * 0.045 * w_ven))
            base_h *= (1.0 + v_adj)
            base_a *= (1.0 - v_adj * 0.85)
            h5_s = f"{h5_obj['form']} ({h5_obj['gf']}:{h5_obj['ga']})" if h5_obj and h5_obj.get("gf") is not None else (h5_obj["form"] if h5_obj else "—")
            a5_s = f"{a5_obj['form']} ({a5_obj['gf']}:{a5_obj['ga']})" if a5_obj and a5_obj.get("gf") is not None else (a5_obj["form"] if a5_obj else "—")
            evidence.append(f"Son 5 iç/dış saha serisinde {m['home']} evde {h5_s}, {m['away']} deplasmanda {a5_s}")
            if a_ppg5 >= 2.0 and p_mkt["1"] >= 0.45:
                deviations.append(("deplasman_formu", f"{m['away']} son 5 deplasmanda maç başı {a_ppg5:.1f} puan toplayarak dış sahada kırılmıyor"))
            elif h_ppg5 <= 1.2 and p_mkt["1"] >= 0.45:
                deviations.append(("ev_formu", f"{m['home']} kendi sahasındaki son 5 maçta yalnızca {h_ppg5:.1f} puan ortalamasında kaldı"))

        # 5. Oyun Tarzı & Tempo Eşleşmesi
        ha_arch = h.get("archetype") or "Dengeli Hibrit"
        aa_arch = a.get("archetype") or "Dengeli Hibrit"
        hs_st = h.get("styles") or {}
        as_st = a.get("styles") or {}
        if ha_arch == "Yüksek Pres & Set" and aa_arch == "Alçak Blok & Geçiş":
            base_h *= (1.0 - 0.045 * w_sty)
            base_a *= (1.0 + 0.055 * w_sty)
            rho -= 0.04 * w_sty
            draw_variant_score += 0.28
            deviations.append(("stil_catismasi", f"{m['home']} ({ha_arch}) topa hakimken {m['away']} ({aa_arch}) kapanıp hızlı geçiş kovalıyor; kilitleme ve kontra sürprizi doğurur"))
        elif ha_arch == "Yüksek Pres & Set" and aa_arch == "Yüksek Pres & Set":
            base_h *= (1.0 + 0.05 * w_sty)
            base_a *= (1.0 + 0.05 * w_sty)
            rho += 0.035
            draw_variant_score -= 0.12
            evidence.append("İki yüksek presli takımın tempolu eşleşmesi gollü ve beraberlikten uzak bir maç vadediyor")
        elif aa_arch == "Direkt & Fiziksel" and float(as_st.get("durantop", 50)) >= 64:
            base_a *= (1.0 + 0.04 * w_sty)
            deviations.append(("durantop", f"{m['away']} direkt oyun ve duran top ({int(as_st.get('durantop', 50))}/100) üzerinden beklenmedik gol bulabilir"))

        h_pres, a_pres = float(hs_st.get("pres", 50)), float(as_st.get("pres", 50))
        h_ctrl, a_ctrl = float(hs_st.get("kontrol", 50)), float(as_st.get("kontrol", 50))
        h_dt, a_dt = float(hs_st.get("durantop", 50)), float(as_st.get("durantop", 50))
        if abs(h_pres - a_pres) >= 16:
            hi_t, lo_t = (m["home"], m["away"]) if h_pres > a_pres else (m["away"], m["home"])
            hi_v, lo_v = max(h_pres, a_pres), min(h_pres, a_pres)
            deviations.append(("pres_farki", f"Pres şiddetinde belirgin makas ({hi_t} {hi_v:.0f} vs {lo_t} {lo_v:.0f}); {hi_t} erken top kazanırsa oyun tek kaleye dönebilir"))
        if abs(h_ctrl - a_ctrl) >= 16:
            hi_t, lo_t = (m["home"], m["away"]) if h_ctrl > a_ctrl else (m["away"], m["home"])
            hi_v, lo_v = max(h_ctrl, a_ctrl), min(h_ctrl, a_ctrl)
            deviations.append(("kontrol_farki", f"Topa sahip olma farkı yüksek ({hi_t} {hi_v:.0f} vs {lo_t} {lo_v:.0f}); {lo_t} topu bırakıp hızlı çıkışla denge bozabilir"))
        if h_dt >= 65 and not any(k == "durantop" for k, _ in deviations):
            deviations.append(("durantop", f"{m['home']} duran top/orta etkinliğiyle ({h_dt:.0f}/100) kapalı savunmayı kilitten çıkarabilir"))
        elif a_dt >= 65 and not any(k == "durantop" for k, _ in deviations):
            deviations.append(("durantop", f"{m['away']} korner ve duran top tehdidiyle ({a_dt:.0f}/100) oyun planının dışında gol bulabilir"))

        # Düşük veya yüksek tempo analizi
        ou_h = (h.get("goals_ou") or {}).get("avg_total")
        ou_a = (a.get("goals_ou") or {}).get("avg_total")
        avg_g = (float(ou_h) + float(ou_a)) / 2.0 if (ou_h is not None and ou_a is not None) else None
        if avg_g is not None and avg_g <= 2.48:
            rho -= 0.055 * w_low
            draw_variant_score += 0.30 * w_low
            deviations.append(("dusuk_tempo", f"İki takımın maçları sezonluk {avg_g:.2f} gol ortalamasıyla kısır geçiyor; 0-0 / 1-1 kilitlenme ihtimali yüksek"))
        elif avg_g is not None and avg_g >= 3.15:
            rho += 0.03
            draw_variant_score -= 0.14
            deviations.append(("yuksek_tempo", f"Sezonluk {avg_g:.2f} gollü açık tempo; karşılıklı geçişler beraberlik kilitlenmesini azaltıp 1-2 yönlü sonuca iter"))

        # 6. Kesin Eksikler (Sakat & Cezalı)
        h_out = [x for x in (h.get("injuries") or []) if x.get("status") == "Kesin Yok"]
        a_out = [x for x in (a.get("injuries") or []) if x.get("status") == "Kesin Yok"]
        if len(h_out) >= 2:
            pen = min(0.14, len(h_out) * 0.03)
            base_h *= (1.0 - pen)
            base_a *= (1.0 + pen * 0.4)
            deviations.append(("eksikler", f"{m['home']} kadrosunda {len(h_out)} kesin eksik ({', '.join(x['name'] for x in h_out[:3])}) rotasyon baskısı yaratıyor"))
        if len(a_out) >= 2:
            pen = min(0.14, len(a_out) * 0.03)
            base_a *= (1.0 - pen)
            base_h *= (1.0 + pen * 0.4)
            deviations.append(("eksikler", f"{m['away']} cephesinde {len(a_out)} kesin eksik ({', '.join(x['name'] for x in a_out[:3])}) var"))

        # 7. Dinlenme & Takvim Yükü (ESPN)
        hrd, ard = h.get("rest_days"), a.get("rest_days")
        if hrd is not None and ard is not None and abs(hrd - ard) >= 2:
            diff = hrd - ard
            r_adj = max(-0.08, min(0.08, diff * 0.02))
            base_h *= (1.0 + r_adj)
            base_a *= (1.0 - r_adj)
            fresh = m["home"] if diff > 0 else m["away"]
            tired = m["away"] if diff > 0 else m["home"]
            deviations.append(("yorgunluk", f"ESPN takviminde {fresh} {abs(diff)} gün daha dinlenmiş ({hrd}g vs {ard}g); {tired} son bölümde düşebilir"))

        # 8. UEFA Sıralama / Eleme Baskısı
        uh, ua = h.get("uefa_context"), a.get("uefa_context")
        if uh and ua:
            evidence.append(f"{uh['comp']} tablosu: {m['home']} {uh['rank']}. ({uh['pts']}p), {m['away']} {ua['rank']}. ({ua['pts']}p)")
            if 9 <= uh["rank"] <= 26 and ua["rank"] <= 6:
                base_h *= 1.04
                deviations.append(("motivasyon", f"{m['home']} ({uh['rank']}.) sıralama için mutlak puana ihtiyaç duyarken {m['away']} ({ua['rank']}.) daha rahat konumda"))

        p_fund = _dixon_coles_probs(max(0.30, base_h), max(0.30, base_a), rho=max(-0.18, min(0.05, rho)))
        alpha = 0.34
    else:
        avg_g = None
        p_fund = dict(p_mkt)
        alpha = 0.0

    # H2H + Kapanış para hareketi + Hava durumu ince ayarı
    p_ai = {k: (1.0 - alpha) * p_mkt[k] + alpha * p_fund[k] for k in ("1", "X", "2")}
    h2h = m.get("h2h")
    if h2h and (h2h.get("n_matches") or 0) >= 3 and h2h.get("weighted_pct"):
        hp = h2h["weighted_pct"]
        for k in ("1", "X", "2"):
            p_ai[k] = 0.94 * p_ai[k] + 0.06 * (float(hp[k]) / 100.0)
    dp = m.get("delta_pp") or {}
    for k in ("1", "X", "2"):
        p_ai[k] = max(0.03, p_ai[k] + max(-0.02, min(0.02, float(dp.get(k) or 0.0) * 0.004)))
    wth = m.get("weather") or {}
    if (wth.get("rain_prob") or 0) >= 60 or (wth.get("wind_kmh") or 0) >= 28:
        p_ai["X"] += 0.015
        draw_variant_score += 0.15

    tot = sum(p_ai.values()) or 1.0
    p_ai = {k: p_ai[k] / tot for k in ("1", "X", "2")}

    sorted_k = sorted(["1", "X", "2"], key=lambda k: p_ai[k], reverse=True)
    fav, sec, thr = sorted_k[0], sorted_k[1], sorted_k[2]
    gap = (p_ai[fav] - p_ai[sec]) * 100.0
    if gap <= 12.0:
        draw_variant_score += max(0.0, (0.28 - abs(p_ai[sec] - p_ai["X"])) * 0.7)

    # Tek tercih: Bıçak sırtı (<=3.8p fark) maçta halk tersinde ciddi Edge varsa değer tercihini al
    pub = m.get("public_pct")
    edge = m.get("edge")
    single_pick = fav
    contrarian = False
    if gap <= 3.8 and pub and edge and float(edge.get(sec) or 1.0) >= 1.22 and float(edge.get(sec) or 1.0) > float(edge.get(fav) or 1.0) + 0.22:
        single_pick = sec
        contrarian = True

    overbet_fav = round(float(pub[fav]) - p_mkt[fav] * 100.0, 1) if pub else 0.0
    if pub and overbet_fav >= 8.0:
        deviations.append(("halk_tuzagi", f"Halk {fav} tarafına %{pub[fav]:.0f} yığılmış (piyasa %{p_mkt[fav]*100:.1f}); favori sendelerse kuponların büyük bölümü kırılır"))
    max_div_k = max(("1", "X", "2"), key=lambda k: abs(p_ai[k] - p_mkt[k]))
    max_div_pp = (p_ai[max_div_k] - p_mkt[max_div_k]) * 100.0
    if abs(max_div_pp) >= 3.5:
        lbl_div = m["home"] if max_div_k == "1" else (m["away"] if max_div_k == "2" else "Beraberlik")
        dir_txt = "yukarı" if max_div_pp > 0 else "aşağı"
        deviations.append(("model_sapmasi", f"Temel veri modeli {lbl_div} ({max_div_k}) ihtimalini piyasaya göre {max_div_pp:+.1f}p {dir_txt} düzeltiyor (piyasa %{p_mkt[max_div_k]*100:.1f} → AI %{p_ai[max_div_k]*100:.1f})"))

    # Çifte için aday ikilileri (1X, X2, 12) puanla
    pair_scores = {}
    for pair in ("1X", "X2", "12"):
        a_k, b_k = pair[0], pair[1]
        cov = p_ai[a_k] + p_ai[b_k]
        if cov <= 0.45:
            continue
        # Temel kazanç: log olasılık artışı
        util = math.log(cov) - math.log(p_ai[single_pick])
        # Eğer X içeriyorsa ve taktiksel kilitlenme / düşük tempo / yakın X farkı varsa sigorta bonusu ver
        if "X" in pair:
            non_x = b_k if a_k == "X" else a_k
            other_non_x = "2" if non_x == "1" else "1"
            x_gap_pp = (p_ai[other_non_x] - p_ai["X"]) * 100.0
            if x_gap_pp <= 8.5 and draw_variant_score >= 0.15:
                util += 0.065 + min(0.06, draw_variant_score * 0.08)
            elif x_gap_pp <= 6.0:
                util += 0.055
            if avg_g is not None and avg_g <= 2.55 and p_ai["X"] >= 0.21:
                util += 0.045
        # Kupa / sürpriz halk yığılmasına karşı ikramiye koruma bonusu
        if pub and overbet_fav >= 10.0 and fav not in pair:
            pass
        elif pub and overbet_fav >= 10.0:
            alt_k = b_k if a_k == fav else a_k
            if float((edge or {}).get(alt_k) or 1.0) >= 1.25:
                util += min(0.045, overbet_fav * 0.0022)
        pair_scores[pair] = (util, cov)

    best_pair = max(pair_scores.items(), key=lambda kv: kv[1][0])[0] if pair_scores else "1X"

    return {
        "m": m,
        "p_mkt": p_mkt,
        "p_fund": p_fund,
        "p_ai": p_ai,
        "fav": fav,
        "sec": sec,
        "gap": gap,
        "avg_g": avg_g,
        "single_pick": single_pick,
        "contrarian": contrarian,
        "best_pair": best_pair,
        "pair_cov": pair_scores[best_pair][1] if best_pair in pair_scores else (p_ai[fav] + p_ai[sec]),
        "pair_util": pair_scores[best_pair][0] if best_pair in pair_scores else 0.3,
        "overbet_fav": overbet_fav,
        "draw_variant_score": draw_variant_score,
        "deviations": deviations,
        "evidence": evidence,
    }


def _dp_15_14(probs):
    """Exact dynamic programming for P(15/15) and P(>= 14/15)."""
    dp = [1.0]
    for p in probs:
        ndp = [0.0] * (len(dp) + 1)
        q = 1.0 - p
        for i, v in enumerate(dp):
            ndp[i] += v * q
            ndp[i + 1] += v * p
        dp = ndp
    n = len(probs)
    p15 = dp[n]
    p14_plus = dp[n] + (dp[n - 1] if n >= 1 else 0.0)
    return p15, p14_plus


def _format_match_analysis(post, signs, role, tier, gain_15x):
    m = post["m"]
    tac = m.get("tactical") or {}
    h = tac.get("home") or {}
    a = tac.get("away") or {}
    code = "".join(signs)
    p_ai = post["p_ai"]
    p_mkt = post["p_mkt"]

    # 1. Ana Karar Özeti
    parts = []
    if len(signs) == 1:
        k = signs[0]
        side_lbl = m["home"] if k == "1" else (m["away"] if k == "2" else "Beraberlik")
        if post["contrarian"] and m.get("public_pct"):
            parts.append(
                f"Güç dengesi neredeyse eşit (%{(p_ai['1']*100):.1f}–%{(p_ai['X']*100):.1f}–%{(p_ai['2']*100):.1f}), "
                f"ancak halk %{m['public_pct'][post['fav']]:.0f} oranıyla karşı tarafa yığılmış. {tier} TL bütçede "
                f"{side_lbl} ({code}) tercihi {(m.get('edge') or {}).get(k, 1.0):.2f}× havuz değeriyle öne çıkıyor."
            )
        else:
            parts.append(
                f"Yapay zeka modeli {side_lbl} ihtimalini %{p_ai[k]*100:.1f} (piyasa %{p_mkt[k]*100:.1f}) hesaplıyor; "
                f"{tier} TL bütçe optimizasyonunda çifte hakkını daha kırılgan maçlara saklamak için net {code} seçildi."
            )
    else:
        if role == "filtered":
            parts.append(
                f"Bültenin 4. kritik kırılma noktası (%{(p_ai['1']*100):.1f}·%{(p_ai['X']*100):.1f}·%{(p_ai['2']*100):.1f}). "
                f"100 TL (10 kolon) bütçeye sığdırmak için bu maç daraltmalı {code} çifte olarak kupona eklendi "
                f"(4 çifteden en az 2 ana tercihin tutmasıyla 16 yerine 10 kolon ödenir)."
            )
        else:
            parts.append(
                f"Kombinatoryal taramada bu maçı {code} ile çiftlemek 15/15 olasılığını tek başına {gain_15x:.2f}× artırıyor "
                f"(kapsanan toplam olasılık %{post['pair_cov']*100:.1f})."
            )
        if "X" in code:
            parts.append(
                f"12 yerine {code} seçilme nedeni: oyun tarzı/tempo kilitlenmesi ve beraberliğin (%{p_ai['X']*100:.1f}) "
                f"maçı dengeleme gücü açık deplasman/ev sürprizinden daha yüksek koruma sağlıyor."
            )

    if post["evidence"]:
        parts.append(". ".join(post["evidence"][:2]) + ".")

    # 2. Olası Sapma & Varyant
    if post["deviations"]:
        top_devs = [txt for _, txt in post["deviations"][:2]]
        variant_txt = ". ".join(top_devs) + "."
        if len(signs) == 1:
            variant_txt += f" Buna rağmen bu sapma riskini karşılamak için gereken kolon maliyeti diğer çifteler kadar verim vermediğinden kontrollü tek ({code}) bırakıldı."
    else:
        variant_txt = (
            f"Olası sapma senaryosu: Erken kırmızı kart veya duran top golü oyunu açarsa "
            f"({m.get('h2h', {}).get('avg_goals', '2.5')} H2H gol ort.), maç piyasa dağılımının dışına taşabilir."
        )

    # 3. Telemetri 4-lüsü
    mkt_vs_ai = f"%{(p_mkt[signs[0]]*100):.0f} → %{(p_ai[signs[0]]*100):.0f}" if len(signs) == 1 else f"Kapsama %{(post['pair_cov']*100):.1f}"
    xg_luck = (
        f"Hüc {h.get('luck_goals', 0):+.1f}/{a.get('luck_goals', 0):+.1f} · Sav {h.get('concede_luck', 0):+.1f}/{a.get('concede_luck', 0):+.1f}"
        if (h and a) else "Veri kısıtlı"
    )
    h5 = (h.get("last5_home") or {}).get("form") or h.get("form_venue") or "—"
    a5 = (a.get("last5_away") or {}).get("form") or a.get("form_venue") or "—"
    venue5 = f"Ev {h5} · Dep {a5}"
    h_inj_n = len([x for x in (h.get("injuries") or []) if x.get("status") == "Kesin Yok"])
    a_inj_n = len([x for x in (a.get("injuries") or []) if x.get("status") == "Kesin Yok"])
    hrd = h.get("rest_days")
    ard = a.get("rest_days")
    rest_s = f"{hrd if hrd is not None else '—'}g / {ard if ard is not None else '—'}g"
    inj_rest = f"Eksik {h_inj_n}/{a_inj_n} · Dinl {rest_s}"

    return {
        "summary": " ".join(parts),
        "variant": variant_txt,
        "budget_role": f"15/15 katkısı {gain_15x:.2f}×" if len(signs) > 1 else f"Tek omurga (%{p_ai[signs[0]]*100:.1f})",
        "gain_15x": round(gain_15x, 2),
        "metrics": {
            "mkt_vs_ai": mkt_vs_ai,
            "xg_luck": xg_luck,
            "venue5": venue5,
            "inj_rest": inj_rest,
        },
    }


def optimize_tier(posts, n_full_doubles, has_filtered_fourth=False, tier_cost=160):
    n = len(posts)
    if not n:
        return None
    k_target = min(n, n_full_doubles + (1 if has_filtered_fourth else 0))

    single_probs = [p["p_ai"][p["single_pick"]] for p in posts]
    # Her maçı çiftlemenin sağladığı olasılık kazanımı + taktiksel fayda
    gains = [p["pair_cov"] / max(p["p_ai"][p["single_pick"]], 0.05) for p in posts]

    best_score = -1e9
    best_combo = tuple(range(k_target))

    # Tüm C(N, k_target) kombinasyonlarını tara (C(15,5) = 3003 -> ~10ms)
    for combo in combinations(range(n), k_target):
        cset = set(combo)
        probs = []
        util_sum = 0.0
        for idx in range(n):
            if idx in cset:
                probs.append(min(0.985, posts[idx]["pair_cov"]))
                util_sum += posts[idx]["pair_util"]
            else:
                probs.append(single_probs[idx])
        p15, p14 = _dp_15_14(probs)
        score = math.log(max(p15, 1e-12)) + 0.65 * math.log(max(p14, 1e-12)) + 0.08 * util_sum
        if score > best_score:
            best_score = score
            best_combo = combo

    # Seçilen çifteleri en yüksek 15/15 katkısına göre sırala (100 TL'de 4. en küçük katkılı olan daraltmalı olur)
    ordered_doubles = sorted(best_combo, key=lambda i: gains[i], reverse=True)
    full_set = set(ordered_doubles[:n_full_doubles])
    filtered_idx = ordered_doubles[n_full_doubles] if (has_filtered_fourth and len(ordered_doubles) > n_full_doubles) else None

    final_probs = []
    rows = []
    ord_map = {"1": 0, "X": 1, "2": 2}
    for idx, p in enumerate(posts):
        m = p["m"]
        if idx in full_set:
            signs = sorted(list(p["best_pair"]), key=lambda s: ord_map[s])
            alt_sign = None
            role = "double"
            final_probs.append(min(0.985, p["pair_cov"]))
            gain_x = gains[idx]
        elif idx == filtered_idx:
            signs = sorted(list(p["best_pair"]), key=lambda s: ord_map[s])
            alt_cands = [s for s in signs if s != p["single_pick"]]
            alt_sign = alt_cands[0] if alt_cands else signs[-1]
            role = "filtered"
            # Daraltmalı çifte 16->10 formülünde ~0.92 efektif kapsama sağlar
            final_probs.append(min(0.96, p["pair_cov"] * 0.92))
            gain_x = gains[idx] * 0.92
        else:
            signs = [p["single_pick"]]
            alt_sign = None
            role = "single"
            final_probs.append(single_probs[idx])
            gain_x = 1.0

        rows.append({
            "match_id": m["id"],
            "toto_no": m.get("toto_no"),
            "signs": signs,
            "alt_sign": alt_sign,
            "role": role,
            "ai_probs": {k: round(p["p_ai"][k] * 100.0, 1) for k in ("1", "X", "2")},
            "analysis": _format_match_analysis(p, signs, role, tier_cost, gain_x),
        })

    p15_fin, p14_fin = _dp_15_14(final_probs)
    cols = (2 ** n_full_doubles) if not has_filtered_fourth else 10
    sub = f"{n_full_doubles} Tam Çifte" if not has_filtered_fourth else f"{n_full_doubles} Tam + 1 Daraltmalı Çifte"
    return {
        "tier": tier_cost,
        "cols": cols,
        "cost": cols * 10,
        "label": f"{cols} Kolon · {cols * 10} TL",
        "sub": sub,
        "p15_pct": round(p15_fin * 100.0, 4),
        "p14_plus_pct": round(p14_fin * 100.0, 3),
        "rows": rows,
    }


def build_ai_coupons_payload(toto_matches, rps_signals=None):
    """100 TL, 160 TL ve 320 TL optimum yapay zeka kuponlarını üretir."""
    if not toto_matches:
        return None
    toto = sorted(toto_matches, key=lambda m: (m.get("toto_no") or 99, m.get("commence_time") or ""))
    weights = _extract_signal_weights(rps_signals)
    posts = [compute_match_posterior(m, weights) for m in toto]
    return {
        "weights_used": weights,
        "100": optimize_tier(posts, n_full_doubles=3, has_filtered_fourth=True, tier_cost=100),
        "160": optimize_tier(posts, n_full_doubles=4, has_filtered_fourth=False, tier_cost=160),
        "320": optimize_tier(posts, n_full_doubles=5, has_filtered_fourth=False, tier_cost=320),
    }
