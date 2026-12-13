#!/usr/bin/env python3
"""
TotoRadar v5.0 — Sapma Hesaplı & Beraberlik Odaklı Yapay Zeka Rehber Motoru (0 TL)
- Yalnızca 5 sağlam veri sütununa dayanır:
  1. Son 10 maç karnesi (ve iç/dış saha ayrımı)
  2. Sakatlıklar & cezalılar (maç sayısına göre ilk 11 ağırlıklı)
  3. Doğrulanmış ESPN dinlenme aralığı (sahte uzun dinlenme korumalı)
  4. 6 boyutlu oyun stilleri ve eşleşme arketipi
  5. Üretilen & verilen xG'nin atılan ve yenilen golle kıyası (regresyon)
- Her maç için olasılık merkezinin yanında açık ± sapma bandı (belirsizlik) hesaplar.
- Beraberlik (X) okumasını güçlendirir; 80 TL (8 kolon), 160 TL (16 kolon) ve 320 TL (32 kolon)
  kuponlarında gerçekçi 5+ maç X kapsaması (akıllı Tek X + 1X/X2 çifteleri) kurar.
- Tohumlu Monte Carlo simülasyonu ile 15/15, 14+ ve 13+ olasılıklarını tek kesin sayı yerine
  gerçekçi güven aralığı (P10 – Medyan – P90) olarak sunar.
"""

from itertools import combinations
import hashlib
import math
import random


def _dixon_coles_probs(lam_h, lam_a, rho=-0.095):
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
                tau = max(0.45, 1.0 - lam_h * lam_a * rho)
            elif gh == 1 and ga == 0:
                tau = max(0.45, 1.0 + lam_a * rho)
            elif gh == 0 and ga == 1:
                tau = max(0.45, 1.0 + lam_h * rho)
            elif gh == 1 and ga == 1:
                tau = max(0.45, 1.0 - rho)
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


def _last10_summary(side):
    if not side:
        return None
    l10 = side.get("last10")
    if l10 and l10.get("n", 0) >= 3:
        return l10
    form = side.get("form_all") or ""
    if form:
        w = form.count("G")
        d = form.count("B")
        l = form.count("M")
        n = len(form)
        pts = w * 3 + d
        return {"form": form, "n": n, "w": w, "d": d, "l": l, "pts": pts, "ppg": round(pts / max(n, 1), 2), "gf": None, "ga": None}
    return None


def _injury_impact(side):
    """İlk 11 ağırlıklı (apps >= 5 daha yüksek etkili) sakat/cezalı yükü ve şüpheli belirsizliği."""
    injs = (side or {}).get("injuries") or []
    definite = [x for x in injs if x.get("status") in ("Kesin Yok", "Cezalı")]
    doubtful = [x for x in injs if x.get("status") == "Şüpheli"]

    # Maç sayısı bilgisi varsa düzenli oynayan (apps >= 5) oyuncuları daha ağır say
    def _w(p):
        apps = int(p.get("apps") or 0)
        if apps >= 10:
            return 1.35
        if apps >= 5:
            return 1.0
        if apps >= 1:
            return 0.55
        return 0.65  # apps bilgisi yoksa nötr ağırlık

    def_score = sum(_w(p) for p in definite)
    doubt_score = sum(_w(p) for p in doubtful) * 0.45
    key_names = [p["name"] for p in definite[:3]]
    return def_score, doubt_score, len(definite), len(doubtful), key_names


def _dp_exact_dist(probs):
    """Exact Poisson-binomial distribution over hit counts 0..N."""
    dp = [1.0]
    for p in probs:
        p = max(0.0, min(1.0, float(p)))
        ndp = [0.0] * (len(dp) + 1)
        q = 1.0 - p
        for i, v in enumerate(dp):
            ndp[i] += v * q
            ndp[i + 1] += v * p
        dp = ndp
    return dp


def _dp_15_14_13(probs):
    dp = _dp_exact_dist(probs)
    n = len(probs)
    p15 = dp[n]
    p14 = dp[n] + (dp[n - 1] if n >= 1 else 0.0)
    p13 = p14 + (dp[n - 2] if n >= 2 else 0.0)
    return p15, p14, p13


def compute_match_posterior(m, weights):
    """
    Her maç için 5 sağlam veri sütununa dayalı posterior olasılık dağılımı,
    beraberlik (X) yatkınlık puanı ve açık ± sapma (belirsizlik) bandı hesaplar.
    """
    raw_p = m.get("prob_sharp") or {"1": 34.0, "X": 33.0, "2": 33.0}
    s_raw = sum(float(raw_p.get(k) or 33.0) for k in ("1", "X", "2")) or 100.0
    p_mkt = {k: max(0.03, float(raw_p.get(k) or 33.0) / s_raw) for k in ("1", "X", "2")}

    tac = m.get("tactical") or {}
    h = tac.get("home")
    a = tac.get("away")
    xg_src = str(tac.get("xg_source") or "")
    sharp_book = str(m.get("sharp_book") or "")
    has_real_odds = bool((m.get("odds") or {}).get("1", 0) > 1.0)

    w_att = weights.get("attack_luck", 1.0)
    w_def = weights.get("defense_luck", 1.0)
    w_ven = weights.get("venue_form_5", 1.0)
    w_sty = weights.get("style_matchup", 1.0)
    w_low = weights.get("low_goal_draw", 1.0)

    rho = -0.095
    draw_affinity = 35.0
    draw_reasons = []
    deviations = []
    evidence = []
    uncertainty_reasons = []
    vol_sigma = 0.0
    lam_total_est = None

    mkt_parity = abs(p_mkt["1"] - p_mkt["2"])
    if mkt_parity <= 0.12:
        draw_affinity += 18.0
        draw_reasons.append("Güç dengesi çok yakın")
    elif mkt_parity <= 0.22:
        draw_affinity += 9.0
    elif mkt_parity >= 0.45:
        draw_affinity -= 18.0

    if h and a:
        # 1. Üretilen & Verilen xG temeli
        h_xg = float(h.get("npxg_pg") or 1.25)
        h_xga = float(h.get("npxga_pg") or 1.25)
        a_xg = float(a.get("npxg_pg") or 1.15)
        a_xga = float(a.get("npxga_pg") or 1.25)

        base_h = max(0.38, min(3.15, (h_xg + a_xga) / 2.0 * 1.09))
        base_a = max(0.35, min(2.95, (a_xg + h_xga) / 2.0 * 0.92))
        lam_total_est = base_h + base_a

        evidence.append(
            f"{m['home']} {h_xg:.2f} xG / {h_xga:.2f} xGA, "
            f"{m['away']} {a_xg:.2f} xG / {a_xga:.2f} xGA üretiyor"
        )

        # 2. Üretilen xG vs Atılan Gol & Verilen xGA vs Yenilen Gol sapması (regresyon)
        hl_att = float(h.get("luck_goals") or 0.0)
        al_att = float(a.get("luck_goals") or 0.0)
        hl_def = float(h.get("concede_luck") or 0.0)
        al_def = float(a.get("concede_luck") or 0.0)

        if abs(hl_att) >= 1.4:
            adj = max(-0.14, min(0.14, -hl_att * 0.025 * w_att))
            base_h *= (1.0 + adj)
            vol_sigma += min(1.8, abs(hl_att) * 0.35)
            if hl_att >= 1.8:
                deviations.append(("bitiricilik", f"{m['home']} ürettiğinden +{hl_att:.1f} gol fazla atmış; bitiricilik soğuması skoru kilitleyebilir"))
                uncertainty_reasons.append(f"{m['home']} hücum xG sapması (+{hl_att:.1f})")
            elif hl_att <= -1.4:
                deviations.append(("bitiricilik", f"{m['home']} xG'sinin {hl_att:.1f} gol altında kalmış; gerçek hücum tehdidi tabeladan yüksek"))
        if abs(al_att) >= 1.4:
            adj = max(-0.14, min(0.14, -al_att * 0.025 * w_att))
            base_a *= (1.0 + adj)
            vol_sigma += min(1.8, abs(al_att) * 0.35)
            if al_att >= 1.8:
                deviations.append(("bitiricilik", f"{m['away']} xG beklentisinin +{al_att:.1f} gol üzerinde skor bulmuş; regresyon riski taşıyor"))
                uncertainty_reasons.append(f"{m['away']} hücum xG sapması (+{al_att:.1f})")
            elif al_att <= -1.4:
                deviations.append(("bitiricilik", f"{m['away']} oyun gücüne göre {al_att:.1f} gol eksik üretmiş; sürpriz gol potansiyeli var"))

        if abs(hl_def) >= 1.4:
            adj = max(-0.15, min(0.15, hl_def * 0.026 * w_def))
            base_a *= (1.0 + adj)
            vol_sigma += min(1.7, abs(hl_def) * 0.34)
            if hl_def >= 1.6:
                deviations.append(("kaleci_regresyon", f"{m['home']} verdiği xGA'ya göre +{hl_def:.1f} gol az yemiş (kaleci şansı); kalesi beklenenden kırılgan"))
                uncertainty_reasons.append(f"{m['home']} savunma şansı (+{hl_def:.1f})")
            elif hl_def <= -1.5:
                deviations.append(("savunma_toparlanma", f"{m['home']} verdiği pozisyondan {-hl_def:.1f} gol fazla yemiş; savunması tabeladan sağlam"))
        if abs(al_def) >= 1.4:
            adj = max(-0.15, min(0.15, al_def * 0.026 * w_def))
            base_h *= (1.0 + adj)
            vol_sigma += min(1.7, abs(al_def) * 0.34)
            if al_def >= 1.6:
                deviations.append(("kaleci_regresyon", f"{m['away']} kalesinde xGA'sından +{al_def:.1f} gol az görmüş; savunma regresyonu riski var"))
                uncertainty_reasons.append(f"{m['away']} savunma şansı (+{al_def:.1f})")
            elif al_def <= -1.5:
                deviations.append(("savunma_toparlanma", f"{m['away']} kalesinde xGA'sından {-al_def:.1f} gol fazla yemiş; direnci sanılandan yüksek"))

        # Favori xG şansıyla şişmişse beraberlik olasılığı artar
        if p_mkt["1"] >= 0.48 and (hl_att + hl_def) >= 3.0:
            draw_affinity += 9.0
            draw_reasons.append(f"{m['home']} xG üstü şanslı dönemden geliyor")
        elif p_mkt["2"] >= 0.44 and (al_att + al_def) >= 3.0:
            draw_affinity += 9.0
            draw_reasons.append(f"{m['away']} xG üstü şanslı dönemden geliyor")

        # 3. Son 10 Maç Karnesi & İç/Dış Saha Formu
        h10 = _last10_summary(h)
        a10 = _last10_summary(a)
        if h10 and a10:
            evidence.append(
                f"Son {h10['n']} maç: {m['home']} {h10['w']}G-{h10['d']}B-{h10['l']}M ({h10['ppg']:.2f}p), "
                f"{m['away']} {a10['w']}G-{a10['d']}B-{a10['l']}M ({a10['ppg']:.2f}p)"
            )
            ppg_diff10 = h10["ppg"] - a10["ppg"]
            f10_adj = max(-0.10, min(0.10, ppg_diff10 * 0.045))
            base_h *= (1.0 + f10_adj)
            base_a *= (1.0 - f10_adj * 0.85)
            # Son 10 maçtaki beraberlik alışkanlığı
            tot_n10 = max(h10["n"] + a10["n"], 1)
            comb_draw_rate = (h10["d"] + a10["d"]) / tot_n10
            if comb_draw_rate >= 0.32 and tot_n10 >= 12:
                draw_affinity += 14.0
                rho -= 0.032
                draw_reasons.append(f"Son 10 maçta yüksek beraberlik alışkanlığı ({h10['d']}B + {a10['d']}B)")
            elif comb_draw_rate >= 0.25 and tot_n10 >= 12:
                draw_affinity += 6.0
            elif comb_draw_rate <= 0.12 and tot_n10 >= 12:
                draw_affinity -= 6.0

        h_ppg5, h_gd5, h5_obj = _venue_ppg(h, "last5_home")
        a_ppg5, a_gd5, a5_obj = _venue_ppg(a, "last5_away")
        if h_ppg5 is not None and a_ppg5 is not None:
            ven_diff = (h_ppg5 - a_ppg5 - 0.30) + (h_gd5 - a_gd5) * 0.20
            v_adj = max(-0.10, min(0.10, ven_diff * 0.04 * w_ven))
            base_h *= (1.0 + v_adj)
            base_a *= (1.0 - v_adj * 0.85)
            if a_ppg5 >= 1.9 and p_mkt["1"] >= 0.46:
                deviations.append(("deplasman_direnci", f"{m['away']} son 5 deplasmanda {a_ppg5:.1f} puan/maç ortalamasıyla kolay kırılmıyor"))
                draw_affinity += 7.0
                draw_reasons.append(f"{m['away']} deplasmanda dirençli ({a_ppg5:.1f}p)")
            elif h_ppg5 <= 1.2 and p_mkt["1"] >= 0.45:
                deviations.append(("ev_formu", f"{m['home']} evindeki son 5 maçta yalnızca {h_ppg5:.1f} puan ortalamasında kaldı"))
                draw_affinity += 7.0

        # 4. Oyun Stilleri & Tempo Kilitlenmesi
        ha_arch = h.get("archetype") or "Dengeli Hibrit"
        aa_arch = a.get("archetype") or "Dengeli Hibrit"
        hs_st = h.get("styles") or {}
        as_st = a.get("styles") or {}

        if ha_arch == "Yüksek Pres & Set" and aa_arch == "Alçak Blok & Geçiş":
            base_h *= (1.0 - 0.05 * w_sty)
            base_a *= (1.0 + 0.045 * w_sty)
            rho -= 0.042 * w_sty
            draw_affinity += 14.0
            draw_reasons.append(f"Stil kilitlenmesi ({ha_arch} vs {aa_arch})")
            deviations.append(("stil_catismasi", f"{m['home']} ({ha_arch}) set oynarken {m['away']} ({aa_arch}) kapanıp geçiş kovalıyor; maç kilitlenmeye yatkın"))
        elif ha_arch == "Alçak Blok & Geçiş" and aa_arch == "Alçak Blok & Geçiş":
            base_h *= 0.94
            base_a *= 0.94
            rho -= 0.05 * w_sty
            draw_affinity += 18.0
            draw_reasons.append("İki alçak blok takım: düşük tempolu kilitlenme")
            deviations.append(("stil_catismasi", "İki alçak bloklu takımın temkinli eşleşmesi 0-0 / 1-1 beraberlik riskini büyütüyor"))
        elif ha_arch == "Direkt & Fiziksel" and aa_arch == "Direkt & Fiziksel":
            rho -= 0.03 * w_sty
            draw_affinity += 10.0
            draw_reasons.append("İki fiziksel/direkt takım: sert ve dengeli maç")
        elif ha_arch == "Yüksek Pres & Set" and aa_arch == "Yüksek Pres & Set":
            base_h *= (1.0 + 0.05 * w_sty)
            base_a *= (1.0 + 0.05 * w_sty)
            rho += 0.035
            draw_affinity -= 11.0
            evidence.append("İki yüksek presli takımın tempolu eşleşmesi açık skora yatkın")
        elif aa_arch == "Direkt & Fiziksel" and float(as_st.get("durantop", 50)) >= 64:
            base_a *= (1.0 + 0.04 * w_sty)
            deviations.append(("durantop", f"{m['away']} direkt oyun ve duran top ({int(as_st.get('durantop', 50))}/100) ile beklenmedik skor üretebilir"))

        # Düşük beklenen gol -> güçlü beraberlik kilitlenmesi
        lam_total_est = base_h + base_a
        if lam_total_est <= 2.30:
            rho -= 0.055 * w_low
            draw_affinity += 17.0
            draw_reasons.append(f"Düşük gol beklentisi (~{lam_total_est:.2f} xG)")
            deviations.append(("dusuk_tempo", f"Toplam gol beklentisi ~{lam_total_est:.2f} xG ile oldukça düşük; 0-0 / 1-1 kilitlenme ihtimali güçlü"))
        elif lam_total_est <= 2.55:
            rho -= 0.025 * w_low
            draw_affinity += 8.0
        elif lam_total_est >= 3.15:
            rho += 0.03
            draw_affinity -= 10.0

        # 5. Sakatlıklar & Cezalılar (İlk 11 ağırlıklı)
        h_def_s, h_dbt_s, h_def_n, h_dbt_n, h_names = _injury_impact(h)
        a_def_s, a_dbt_s, a_def_n, a_dbt_n, a_names = _injury_impact(a)
        if h_def_s >= 1.5:
            pen = min(0.15, h_def_s * 0.032)
            base_h *= (1.0 - pen)
            base_a *= (1.0 + pen * 0.35)
            vol_sigma += min(2.0, h_def_s * 0.40 + h_dbt_s * 0.5)
            deviations.append(("eksikler", f"{m['home']} kadrosunda {h_def_n} sakat/cezalı ({', '.join(h_names)}) hücum/denge gücünü törpülüyor"))
            if p_mkt["1"] >= 0.45:
                draw_affinity += 6.0
                draw_reasons.append(f"Favori {m['home']} eksiklerle çıkıyor")
        if a_def_s >= 1.5:
            pen = min(0.15, a_def_s * 0.032)
            base_a *= (1.0 - pen)
            base_h *= (1.0 + pen * 0.35)
            vol_sigma += min(2.0, a_def_s * 0.40 + a_dbt_s * 0.5)
            deviations.append(("eksikler", f"{m['away']} cephesinde {a_def_n} sakat/cezalı ({', '.join(a_names)}) var"))
            if p_mkt["2"] >= 0.42:
                draw_affinity += 6.0
                draw_reasons.append(f"Favori {m['away']} eksiklerle çıkıyor")
        if h_dbt_n + a_dbt_n >= 2:
            vol_sigma += min(1.8, (h_dbt_n + a_dbt_n) * 0.45)
            uncertainty_reasons.append(f"{h_dbt_n + a_dbt_n} şüpheli oyuncu durumu net değil")

        # 6. Dinlenme Aralığı (ESPN — Yalnızca gerçek yorgunluk: 7 günde tavanlı!)
        hrd, ard = h.get("rest_days"), a.get("rest_days")
        if hrd is not None and ard is not None:
            # 7+ gün dinlenme sonrası ek avantaj olmaz (sahte uzun dinlenme engeli)
            eff_h = min(float(hrd), 7.0)
            eff_a = min(float(ard), 7.0)
            eff_diff = eff_h - eff_a
            if abs(eff_diff) >= 1.5 and min(eff_h, eff_a) <= 4.5:
                r_adj = max(-0.085, min(0.085, eff_diff * 0.024))
                base_h *= (1.0 + r_adj)
                base_a *= (1.0 - r_adj)
                fresh = m["home"] if eff_diff > 0 else m["away"]
                tired = m["away"] if eff_diff > 0 else m["home"]
                vol_sigma += 1.0
                deviations.append(("yorgunluk", f"Dinlenme farkı: {fresh} daha taze ({hrd:.1f}g vs {ard:.1f}g); {tired} son bölümde düşebilir"))
                # Favori yorgunsa beraberlik şansı artar
                if (eff_diff < -1.5 and p_mkt["1"] >= 0.45) or (eff_diff > 1.5 and p_mkt["2"] >= 0.42):
                    draw_affinity += 8.0
                    draw_reasons.append(f"Favori {tired} kısa dinlenmeyle çıkıyor ({min(hrd, ard):.1f}g)")
        else:
            vol_sigma += 0.9

        p_fund = _dixon_coles_probs(max(0.30, base_h), max(0.30, base_a), rho=max(-0.19, min(0.04, rho)))
        alpha = 0.36 if has_real_odds else 0.72
    else:
        p_fund = dict(p_mkt)
        alpha = 0.0
        vol_sigma += 2.6
        uncertainty_reasons.append("Takım xG/stil profili eksik")

    # Piyasa + Temel Model harmanı
    p_ai = {k: (1.0 - alpha) * p_mkt[k] + alpha * p_fund[k] for k in ("1", "X", "2")}

    # Kapanış oran hareketi (küçük ince ayar)
    dp = m.get("delta_pp") or {}
    for k in ("1", "X", "2"):
        p_ai[k] = max(0.03, p_ai[k] + max(-0.018, min(0.018, float(dp.get(k) or 0.0) * 0.0035)))

    # Beraberlik (X) kalibrasyonu: Yüksek draw_affinity ve dar güç makasında X'i gerçekçi seviyeye çek
    draw_affinity = max(5.0, min(98.0, draw_affinity))
    if draw_affinity >= 58.0 and mkt_parity <= 0.26:
        x_lift = min(0.042, (draw_affinity - 54.0) * 0.0011)
        p_ai["X"] += x_lift
        p_ai["1"] = max(0.04, p_ai["1"] - x_lift * 0.5)
        p_ai["2"] = max(0.04, p_ai["2"] - x_lift * 0.5)

    tot = sum(p_ai.values()) or 1.0
    p_ai = {k: p_ai[k] / tot for k in ("1", "X", "2")}

    # --- AÇIK SAPMA / BELİRSİZLİK BANDI (± puan) ---
    if not has_real_odds:
        base_src_sigma = 6.4
        uncertainty_reasons.append("Keskin oran henüz açılmadı (xG ön tahmini)")
    elif "Pinnacle" in sharp_book:
        base_src_sigma = 2.6
    elif "ESPN" in sharp_book:
        base_src_sigma = 4.2
        uncertainty_reasons.append("ESPN kapanış/açılış oranı kullanılıyor")
    else:
        base_src_sigma = 3.4

    if not h or not a:
        base_src_sigma += 2.4
    elif "Skor Profili" in xg_src:
        base_src_sigma += 1.4

    if mkt_parity <= 0.14:
        vol_sigma += 1.1

    sigma_pp = {}
    bands = {}
    for k in ("1", "X", "2"):
        disagree_pp = abs(p_ai[k] - p_mkt[k]) * 100.0
        sig = math.sqrt(base_src_sigma ** 2 + (0.60 * disagree_pp) ** 2 + (0.75 * vol_sigma) ** 2)
        # Beraberlik dağılımı genelde biraz daha dar aralıklı, galibiyetler biraz daha oynak
        if k == "X":
            sig *= 0.88
        sig = round(max(2.5, min(11.5, sig)), 1)
        sigma_pp[k] = sig
        pct = round(p_ai[k] * 100.0, 1)
        bands[k] = [round(max(2.0, pct - sig), 1), round(min(95.0, pct + sig), 1)]

    avg_sigma = sum(sigma_pp.values()) / 3.0
    uncertainty_score = int(round(max(12, min(96, (avg_sigma - 2.0) / 8.5 * 100))))
    if avg_sigma >= 6.0:
        uncertainty_level = "Yüksek Sapma"
    elif avg_sigma >= 4.2:
        uncertainty_level = "Orta Sapma"
    else:
        uncertainty_level = "Düşük Sapma"

    sorted_k = sorted(["1", "X", "2"], key=lambda k: p_ai[k], reverse=True)
    fav, sec, thr = sorted_k[0], sorted_k[1], sorted_k[2]
    gap = (p_ai[fav] - p_ai[sec]) * 100.0

    pub = m.get("public_pct")
    edge = m.get("edge")

    # Standart tek tercih
    single_pick = fav
    contrarian = False
    if gap <= 3.8 and pub and edge and float(edge.get(sec) or 1.0) >= 1.22 and float(edge.get(sec) or 1.0) > float(edge.get(fav) or 1.0) + 0.22:
        single_pick = sec
        contrarian = True

    overbet_fav = round(float(pub[fav]) - p_mkt[fav] * 100.0, 1) if pub else 0.0
    if pub and overbet_fav >= 8.0:
        deviations.append(("halk_tuzagi", f"Halk {fav} tarafına %{pub[fav]:.0f} yığılmış (piyasa %{p_mkt[fav]*100:.1f}); olası sapmada kuponların çoğu kırılır"))

    max_div_k = max(("1", "X", "2"), key=lambda k: abs(p_ai[k] - p_mkt[k]))
    max_div_pp = (p_ai[max_div_k] - p_mkt[max_div_k]) * 100.0
    if abs(max_div_pp) >= 3.5:
        lbl_div = m["home"] if max_div_k == "1" else (m["away"] if max_div_k == "2" else "Beraberlik")
        dir_txt = "yukarı" if max_div_pp > 0 else "aşağı"
        deviations.append(("model_sapmasi", f"5-sütunlu temel model {lbl_div} ({max_div_k}) ihtimalini piyasaya göre {max_div_pp:+.1f}p {dir_txt} çekiyor (piyasa %{p_mkt[max_div_k]*100:.1f} → model %{p_ai[max_div_k]*100:.1f} ±{sigma_pp[max_div_k]:.1f})"))
        uncertainty_reasons.append(f"Piyasa-model ayrışması ({max_div_pp:+.1f}p)")

    # Tek X (bağımsız beraberlik) uygunluk puanı
    x_gap_to_fav = (p_ai[fav] - p_ai["X"]) * 100.0
    x_edge = float((edge or {}).get("X") or 1.0)
    x_single_eligible = bool(p_ai["X"] >= 0.255 and x_gap_to_fav <= 15.5)
    x_single_score = (
        p_ai["X"] * 1.45
        - (x_gap_to_fav / 100.0) * 0.85
        + (draw_affinity / 100.0) * 0.28
        + (min(0.10, (x_edge - 1.0) * 0.16) if x_edge > 1.0 else 0.0)
    )

    # Çifte adaylarını (1X, X2, 12) puanla — X içeren çiftelere gerçekçi koruma önceliği
    pair_scores = {}
    for pair in ("1X", "X2", "12"):
        a_k, b_k = pair[0], pair[1]
        cov = p_ai[a_k] + p_ai[b_k]
        if cov <= 0.45:
            continue
        util = math.log(cov) - math.log(max(p_ai[single_pick], 0.05))
        if "X" in pair:
            non_x = b_k if a_k == "X" else a_k
            other_non_x = "2" if non_x == "1" else "1"
            x_vs_other_pp = (p_ai[other_non_x] - p_ai["X"]) * 100.0
            # X makası <= 10 puan veya beraberlik yatkınlığı yüksekse 1X/X2'yi 12'ye tercih et
            if x_vs_other_pp <= 10.0 and draw_affinity >= 46.0:
                util += 0.085 + min(0.08, (draw_affinity - 45.0) * 0.002)
            elif x_vs_other_pp <= 7.0:
                util += 0.065
            if lam_total_est is not None and lam_total_est <= 2.55 and p_ai["X"] >= 0.22:
                util += 0.055
        else:
            # 12 sadece gerçekten gollü ve X ihtimali zayıf (<%22) maçlarda öne çıksın
            if p_ai["X"] >= 0.23 or draw_affinity >= 52.0:
                util -= 0.075

        if pub and overbet_fav >= 9.0 and fav in pair:
            alt_k = b_k if a_k == fav else a_k
            if float((edge or {}).get(alt_k) or 1.0) >= 1.20:
                util += min(0.045, overbet_fav * 0.0022)
        pair_scores[pair] = (util, cov)

    best_pair = max(pair_scores.items(), key=lambda kv: kv[1][0])[0] if pair_scores else "1X"
    # Beraberlik dahil en iyi çifte (1X veya X2)
    x_pairs = {k: v for k, v in pair_scores.items() if "X" in k}
    best_x_pair = max(x_pairs.items(), key=lambda kv: kv[1][0])[0] if x_pairs else "1X"

    return {
        "m": m,
        "p_mkt": p_mkt,
        "p_fund": p_fund,
        "p_ai": p_ai,
        "sigma_pp": sigma_pp,
        "bands": bands,
        "avg_sigma": round(avg_sigma, 1),
        "uncertainty_score": uncertainty_score,
        "uncertainty_level": uncertainty_level,
        "uncertainty_reasons": list(dict.fromkeys(uncertainty_reasons))[:3],
        "draw_affinity": round(draw_affinity, 1),
        "draw_reasons": list(dict.fromkeys(draw_reasons))[:3],
        "fav": fav,
        "sec": sec,
        "gap": round(gap, 1),
        "lam_total": round(lam_total_est, 2) if lam_total_est is not None else None,
        "single_pick": single_pick,
        "contrarian": contrarian,
        "x_single_eligible": x_single_eligible,
        "x_single_score": round(x_single_score, 4),
        "best_pair": best_pair,
        "best_x_pair": best_x_pair,
        "pair_cov": pair_scores[best_pair][1] if best_pair in pair_scores else (p_ai[fav] + p_ai[sec]),
        "pair_util": pair_scores[best_pair][0] if best_pair in pair_scores else 0.3,
        "overbet_fav": overbet_fav,
        "deviations": deviations,
        "evidence": evidence,
    }


def simulate_coupon_uncertainty(posts, signs_per_match, n_trials=1200):
    """
    Tohumlu Monte Carlo simülasyonu: her maçın ± sapma bandı içinde rastgele olasılık sapmaları
    ve hafif haftalık beraberlik/tempo şoku uygulayarak 15/15, 14+, 13+ olasılık aralıklarını
    (P10 - Medyan - P90) ve beklenen doğru sayısını hesaplar.
    """
    if not posts:
        return {
            "p15_range": [0.0, 0.0, 0.0],
            "p14_range": [0.0, 0.0, 0.0],
            "p13_range": [0.0, 0.0, 0.0],
            "expected_hits": {"mean": 0.0, "std": 0.0},
        }
    seed_str = "|".join(f"{p['m'].get('id','')}:{''.join(s)}" for p, s in zip(posts, signs_per_match))
    seed_int = int(hashlib.md5(seed_str.encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed_int)

    p15_arr, p14_arr, p13_arr, exp_arr = [], [], [], []
    for _ in range(n_trials):
        # Ortak hafta içi/hafta sonu tempo şoku (maçların tamamı tamamen bağımsız değildir)
        week_draw_shock = rng.gauss(0.0, 0.016)
        trial_hits = []
        for post, signs in zip(posts, signs_per_match):
            pa = post["p_ai"]
            sg = post["sigma_pp"]
            d1 = rng.gauss(0.0, sg["1"] / 100.0)
            dx = rng.gauss(week_draw_shock, sg["X"] / 100.0)
            d2 = rng.gauss(0.0, sg["2"] / 100.0)
            q1 = max(0.02, pa["1"] + d1)
            qx = max(0.04, pa["X"] + dx)
            q2 = max(0.02, pa["2"] + d2)
            qt = q1 + qx + q2
            qmap = {"1": q1 / qt, "X": qx / qt, "2": q2 / qt}
            ph = min(0.995, sum(qmap[k] for k in signs))
            trial_hits.append(ph)
        p15, p14, p13 = _dp_15_14_13(trial_hits)
        p15_arr.append(p15 * 100.0)
        p14_arr.append(p14 * 100.0)
        p13_arr.append(p13 * 100.0)
        exp_arr.append(sum(trial_hits))

    def _quantiles(arr, dec=3):
        arr_s = sorted(arr)
        m = len(arr_s)
        return [
            round(arr_s[int(0.10 * (m - 1))], dec),
            round(arr_s[int(0.50 * (m - 1))], dec),
            round(arr_s[int(0.90 * (m - 1))], dec),
        ]

    mean_h = sum(exp_arr) / len(exp_arr)
    # Tek bir hafta gerçekleşmesinin doğal binom varyansı + model sapması
    base_hit_probs = [min(0.995, sum(p["p_ai"][k] for k in s)) for p, s in zip(posts, signs_per_match)]
    binom_var = sum(ph * (1.0 - ph) for ph in base_hit_probs)
    model_var = sum((x - mean_h) ** 2 for x in exp_arr) / max(len(exp_arr) - 1, 1)
    total_std = math.sqrt(binom_var + model_var)

    return {
        "p15_range": _quantiles(p15_arr, 3),
        "p14_range": _quantiles(p14_arr, 2),
        "p13_range": _quantiles(p13_arr, 1),
        "expected_hits": {"mean": round(mean_h, 1), "std": round(total_std, 1)},
    }


def _format_match_analysis(post, signs, role, tier, gain_15x):
    m = post["m"]
    tac = m.get("tactical") or {}
    h = tac.get("home") or {}
    a = tac.get("away") or {}
    code = "".join(signs)
    p_ai = post["p_ai"]
    p_mkt = post["p_mkt"]
    sig = post["sigma_pp"]
    bands = post["bands"]

    parts = []
    if len(signs) == 1:
        k = signs[0]
        side_lbl = m["home"] if k == "1" else (m["away"] if k == "2" else "Beraberlik")
        b_lo, b_hi = bands[k]
        if k == "X":
            dr_txt = ("; ".join(post["draw_reasons"][:2])) if post["draw_reasons"] else "yakın güç dengesi ve düşük tempo"
            parts.append(
                f"Beraberlik okuma puanı {post['draw_affinity']:.0f}/100 ({dr_txt}). "
                f"Model beraberliği %{p_ai['X']*100:.1f} (±{sig['X']:.1f}, bant %{b_lo:.0f}–%{b_hi:.0f}) görüyor; "
                f"15 maçlık bültende 4–6 beraberlik dağılımını yakalamak ve kitleden ayrışmak için {tier} TL kuponda akıllı Tek X seçildi."
            )
        elif post["contrarian"] and m.get("public_pct"):
            parts.append(
                f"Güç dengesi bıçak sırtı, ancak halk %{m['public_pct'][post['fav']]:.0f} ile karşı tarafa yığılmış. "
                f"{tier} TL bütçede {side_lbl} ({code}) %{b_lo:.0f}–%{b_hi:.0f} bandı ve {(m.get('edge') or {}).get(k, 1.0):.2f}× havuz değeriyle öne çıkıyor."
            )
        else:
            parts.append(
                f"Model {side_lbl} ihtimalini %{p_ai[k]*100:.1f} (±{sig[k]:.1f} sapma · bant %{b_lo:.0f}–%{b_hi:.0f}, piyasa %{p_mkt[k]*100:.1f}) hesaplıyor. "
                f"{tier} TL bütçede çifte haklarını sapması daha yüksek kırılgan maçlara ayırmak için kontrollü {code} seçildi."
            )
    else:
        cov_pct = sum(p_ai[k] for k in signs) * 100.0
        cov_sig = round(math.sqrt(sum((sig[k] ** 2) for k in signs)) * 0.65, 1)
        cov_lo = max(40.0, cov_pct - cov_sig)
        cov_hi = min(97.0, cov_pct + cov_sig)
        parts.append(
            f"Bu maçı {code} ile çiftlemek 15/15 ihtimalini tek başına {gain_15x:.2f}× güçlendiriyor "
            f"(kapsama %{cov_pct:.1f} ±{cov_sig:.1f} · bant %{cov_lo:.0f}–%{cov_hi:.0f} · {post['uncertainty_level']})."
        )
        if "X" in code:
            dr_txt = ("; ".join(post["draw_reasons"][:2])) if post["draw_reasons"] else "yakın güç dengesi"
            parts.append(
                f"Beraberlik koruması ({code}): {dr_txt} nedeniyle beraberlik (%{p_ai['X']*100:.1f} ±{sig['X']:.1f}) kilit sigorta görevi görüyor."
            )

    if post["evidence"]:
        parts.append(". ".join(post["evidence"][:2]) + ".")

    # Olası Sapma & Varyant (tamamen None-safe, 5 veri sütunundan!)
    if post["deviations"]:
        top_devs = [txt for _, txt in post["deviations"][:2]]
        variant_txt = ". ".join(top_devs) + "."
        if post["uncertainty_reasons"]:
            variant_txt += f" Sapma kaynakları: {', '.join(post['uncertainty_reasons'])}."
    else:
        lam_s = f"~{post['lam_total']:.2f} xG" if post.get("lam_total") else "dengeli"
        variant_txt = (
            f"Tahmin mutlak değildir (±{post['avg_sigma']:.1f}p model sapması · {lam_s} tempo): "
            f"Erken kırmızı kart, penaltı veya duran top golü olasılık bandının üst/alt ucuna kayma yaratabilir."
        )

    # 4 kompakt telemetri kutusu (yalnızca 5 sağlam veri sütunundan)
    h10 = _last10_summary(h)
    a10 = _last10_summary(a)
    last10_txt = f"{h10['w']}G-{h10['d']}B-{h10['l']}M · {a10['w']}G-{a10['d']}B-{a10['l']}M" if (h10 and a10) else "Veri sınırlı"

    xg_luck = (
        f"Hüc {float(h.get('luck_goals') or 0):+.1f}/{float(a.get('luck_goals') or 0):+.1f} · "
        f"Sav {float(h.get('concede_luck') or 0):+.1f}/{float(a.get('concede_luck') or 0):+.1f}"
        if (h and a) else "Veri sınırlı"
    )
    style_txt = (
        f"{(h.get('archetype') or 'Hibrit').split('&')[0].strip()} / {(a.get('archetype') or 'Hibrit').split('&')[0].strip()}"
        if (h and a) else "Veri sınırlı"
    )
    h_inj_list = h.get("injuries") or []
    a_inj_list = a.get("injuries") or []
    h_def_list = [x for x in h_inj_list if x.get("status") in ("Kesin Yok", "Cezalı")]
    a_def_list = [x for x in a_inj_list if x.get("status") in ("Kesin Yok", "Cezalı")]
    hrd, ard = h.get("rest_days"), a.get("rest_days")
    rest_s = f"{f'{hrd:.1f}g' if hrd is not None else '—'} / {f'{ard:.1f}g' if ard is not None else '—'}"
    inj_rest = f"Eksik {len(h_def_list)}/{len(a_def_list)} · Dinl {rest_s}"

    def _fmt_inj_names(lst):
        if not lst:
            return "Kayıtlı eksik yok"
        return ", ".join(f"{x['name']} ({x['status']})" for x in lst[:5])

    return {
        "summary": " ".join(parts),
        "variant": variant_txt,
        "budget_role": (
            f"15/15 katkısı {gain_15x:.2f}×" if len(signs) > 1
            else ("Akıllı Tek X" if signs == ["X"] else f"Tek omurga (%{p_ai[signs[0]]*100:.1f} ±{sig[signs[0]]:.1f})")
        ),
        "gain_15x": round(gain_15x, 2),
        "injuries_home": _fmt_inj_names(h_inj_list),
        "injuries_away": _fmt_inj_names(a_inj_list),
        "metrics": {
            "last10": last10_txt,
            "xg_luck": xg_luck,
            "styles": style_txt,
            "inj_rest": inj_rest,
        },
    }


def optimize_tier(posts, n_doubles, tier_cost):
    """
    80 TL (3 çifte = 8 kolon), 160 TL (4 çifte = 16 kolon), 320 TL (5 çifte = 32 kolon)
    için hem çifte yerlerini hem de akıllı Tek X maçlarını birlikte optimize eder.
    """
    n = len(posts)
    if not n:
        return None
    k_target = min(n, n_doubles)

    # Bültendeki beklenen beraberlik sayısı (15 maçta genelde ~4.2 - 4.8)
    expected_x = sum(p["p_ai"]["X"] for p in posts)
    expected_x_std = math.sqrt(sum(p["p_ai"]["X"] * (1.0 - p["p_ai"]["X"]) for p in posts))
    # Hedef toplam X kapsaması: 15 maçlık bültende en az 5 maçta X (80 TL'de ~5, 160 TL'de ~5-6, 320 TL'de ~6)
    scale = n / 15.0
    target_x_total = min(n, max(round(expected_x + 0.6), int(round((4.8 + 0.35 * (n_doubles - 3)) * scale))))
    min_x_singles = 2 if (n >= 12 and n_doubles <= 4) else (1 if n >= 10 else 0)

    # Her maçın çifte tercihi: 1X/X2 veya 12
    best_pairs = [p["best_pair"] for p in posts]
    pair_covs = [min(0.985, sum(p["p_ai"][k] for k in best_pairs[i])) for i, p in enumerate(posts)]
    single_probs = [p["p_ai"][p["single_pick"]] for p in posts]

    # Tek X adayı olabilecek maçların sırası
    x_cand_order = sorted(
        [i for i, p in enumerate(posts) if p["x_single_eligible"]],
        key=lambda i: posts[i]["x_single_score"],
        reverse=True,
    )

    best_score = -1e18
    best_plan = None

    for combo in combinations(range(n), k_target):
        cset = set(combo)
        # Çifte seçilen maçlarda kaç tanesi X içeriyor?
        x_in_doubles = sum(1 for i in cset if "X" in best_pairs[i])
        avail_x_cands = [i for i in x_cand_order if i not in cset]

        # 0..min(3, len(avail)) adet Tek X seçimi dene; gerçekçi beraberlik dağılımını yakala
        max_xs = min(3, len(avail_x_cands))
        for n_xs in range(0, max_xs + 1):
            x_single_set = set(avail_x_cands[:n_xs])
            x_total = x_in_doubles + n_xs

            probs = []
            util_sum = 0.0
            uncert_pen = 0.0
            for idx in range(n):
                p = posts[idx]
                if idx in cset:
                    probs.append(pair_covs[idx])
                    util_sum += p["pair_util"]
                elif idx in x_single_set:
                    probs.append(p["p_ai"]["X"])
                    # Tek X havuz/ayrışma değeri (halk X'i genelde az oynar)
                    x_ed = float((p["m"].get("edge") or {}).get("X") or 1.0)
                    if x_ed >= 1.10:
                        util_sum += min(0.14, (x_ed - 1.0) * 0.25)
                    util_sum += (p["draw_affinity"] - 45.0) * 0.0025
                    uncert_pen += p["avg_sigma"] * 0.014
                else:
                    probs.append(single_probs[idx])
                    # Yüksek sapmalı maçı tek bırakmak ekstra risk taşır -> çifteleri oynak maçlara yönlendirir
                    uncert_pen += p["avg_sigma"] * 0.018

            p15, p14, _ = _dp_15_14_13(probs)
            score = math.log(max(p15, 1e-14)) + 0.72 * math.log(max(p14, 1e-14)) + 0.09 * util_sum - uncert_pen

            # Gerçekçi beraberlik (X) kapsaması: 15 maçta 2-3 X ile kalan kuponları ciddi cezalandır!
            if x_total < target_x_total:
                score -= (target_x_total - x_total) * 0.48
            elif x_total <= target_x_total + 1:
                score += 0.14
            else:
                score -= (x_total - target_x_total - 1) * 0.12

            # Tek X teşviki (uygun bıçak sırtı beraberlik adayları varsa)
            if len(avail_x_cands) >= min_x_singles and n_xs < min_x_singles:
                score -= (min_x_singles - n_xs) * 0.26

            if score > best_score:
                best_score = score
                best_plan = (cset, x_single_set)

    full_set, x_single_set = best_plan if best_plan else (set(range(k_target)), set())

    ord_map = {"1": 0, "X": 1, "2": 2}
    final_probs = []
    signs_list = []
    rows = []

    for idx, p in enumerate(posts):
        m = p["m"]
        if idx in full_set:
            signs = sorted(list(best_pairs[idx]), key=lambda s: ord_map[s])
            role = "double"
            cov = pair_covs[idx]
            gain_x = cov / max(single_probs[idx], 0.05)
            final_probs.append(cov)
        elif idx in x_single_set:
            signs = ["X"]
            role = "single-x"
            gain_x = 1.0
            final_probs.append(p["p_ai"]["X"])
        else:
            signs = [p["single_pick"]]
            role = "single"
            gain_x = 1.0
            final_probs.append(single_probs[idx])

        signs_list.append(signs)
        rows.append({
            "match_id": m["id"],
            "toto_no": m.get("toto_no"),
            "signs": signs,
            "alt_sign": None,
            "role": role,
            "ai_probs": {k: round(p["p_ai"][k] * 100.0, 1) for k in ("1", "X", "2")},
            "sigma_pp": p["sigma_pp"],
            "bands": p["bands"],
            "uncertainty_level": p["uncertainty_level"],
            "uncertainty_score": p["uncertainty_score"],
            "draw_affinity": p["draw_affinity"],
            "analysis": _format_match_analysis(p, signs, role, tier_cost, gain_x),
        })

    p15_fin, p14_fin, p13_fin = _dp_15_14_13(final_probs)
    mc = simulate_coupon_uncertainty(posts, signs_list, n_trials=1200)
    cols = 2 ** k_target
    cost = cols * 10

    x_singles_cnt = sum(1 for r in rows if r["signs"] == ["X"])
    x_doubles_cnt = sum(1 for r in rows if len(r["signs"]) > 1 and "X" in r["signs"])
    x_total_cnt = x_singles_cnt + x_doubles_cnt

    return {
        "tier": tier_cost,
        "cols": cols,
        "cost": cost,
        "label": f"{cols} Kolon · {cost} TL",
        "sub": f"{k_target} Tam Çifte · {n - k_target} Tek",
        "p15_pct": round(p15_fin * 100.0, 4),
        "p14_plus_pct": round(p14_fin * 100.0, 3),
        "p13_plus_pct": round(p13_fin * 100.0, 2),
        "p15_range": mc["p15_range"],
        "p14_range": mc["p14_range"],
        "p13_range": mc["p13_range"],
        "expected_hits": mc["expected_hits"],
        "draw_stats": {
            "x_singles": x_singles_cnt,
            "x_doubles": x_doubles_cnt,
            "x_total": x_total_cnt,
            "bulletin_expected_x": round(expected_x, 1),
            "bulletin_x_std": round(expected_x_std, 1),
        },
        "rows": rows,
    }


def export_match_eval(post):
    """Her maçın front-end Spor Toto Değerlendirici & Detay ekranı için özet posterior + sapma paketi."""
    return {
        "ai_probs": {k: round(post["p_ai"][k] * 100.0, 1) for k in ("1", "X", "2")},
        "sigma_pp": post["sigma_pp"],
        "bands": post["bands"],
        "avg_sigma": post["avg_sigma"],
        "uncertainty_score": post["uncertainty_score"],
        "uncertainty_level": post["uncertainty_level"],
        "uncertainty_reasons": post["uncertainty_reasons"],
        "draw_affinity": post["draw_affinity"],
        "draw_reasons": post["draw_reasons"],
        "best_pair": post["best_pair"],
        "best_x_pair": post["best_x_pair"],
        "single_pick": post["single_pick"],
        "x_single_eligible": post["x_single_eligible"],
        "deviations": [txt for _, txt in post["deviations"][:3]],
    }


def build_ai_coupons_payload(toto_matches, rps_signals=None):
    """80 TL (8 kolon), 160 TL (16 kolon) ve 320 TL (32 kolon) sapma-hesaplı AI rehber kuponlarını üretir."""
    if not toto_matches:
        return None
    toto = sorted(toto_matches, key=lambda m: (m.get("toto_no") or 99, m.get("commence_time") or ""))
    weights = _extract_signal_weights(rps_signals)
    posts = [compute_match_posterior(m, weights) for m in toto]
    match_evals = {p["m"]["id"]: export_match_eval(p) for p in posts}
    exp_x = round(sum(p["p_ai"]["X"] for p in posts), 1)
    exp_x_std = round(math.sqrt(sum(p["p_ai"]["X"] * (1.0 - p["p_ai"]["X"]) for p in posts)), 1)
    return {
        "weights_used": weights,
        "bulletin_expected_x": exp_x,
        "bulletin_x_std": exp_x_std,
        "match_evals": match_evals,
        "80": optimize_tier(posts, n_doubles=3, tier_cost=80),
        "160": optimize_tier(posts, n_doubles=4, tier_cost=160),
        "320": optimize_tier(posts, n_doubles=5, tier_cost=320),
    }
