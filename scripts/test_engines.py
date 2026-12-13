#!/usr/bin/env python3
"""
TotoRadar v5.0 Çevrimdışı Regresyon & Motor Test Paketi (unittest, sıfır dış bağımlılık)
GitHub Actions her veri güncellemesinden ÖNCE (kredi harcamadan) bu testleri çalıştırır.
"""

import os
import re
import sys
import unittest
from datetime import datetime, timezone, timedelta

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPT_DIR)

from tactical_engine import match_team_key, _norm
from sportoto_scraper import parse_masteranaliz_html, match_sportoto_entry, _clean_team, _is_playable_bulletin
from espn_engine import (
    _month_keys,
    _parse_espn_scoreboard,
    compute_espn_rest,
    american_to_decimal,
    _extract_pickcenter_1x2,
)
from faz3_engine import rps_single, brier_single, compute_h2h_for_match, evaluate_signal_feedback
from ai_coupon_engine import build_ai_coupons_payload, _dixon_coles_probs, compute_match_posterior
from fetch_and_analyze import (
    devig_1x2,
    extract_sharp_odds,
    detect_league_for_unmatched,
    estimate_probs_from_tactical,
)
from injuries_scraper import _HEADER_NOISE, parse_sportsgambler_html


class TestTeamMatchingRegressions(unittest.TestCase):
    def test_inter_milan_never_cross_match(self):
        self.assertIsNone(match_team_key("Inter", ["AC Milan"]))
        self.assertIsNone(match_team_key("AC Milan", ["Inter"]))
        self.assertEqual(match_team_key("Inter", ["Inter", "AC Milan"]), "Inter")
        self.assertEqual(match_team_key("Milan", ["Inter", "AC Milan"]), "AC Milan")

    def test_derby_and_city_forbidden_pairs(self):
        pairs = [
            ("Manchester City", "Manchester United"),
            ("Real Madrid", "Atletico Madrid"),
            ("Borussia Dortmund", "Borussia Monchengladbach"),
            ("PSG", "Paris FC"),
            ("Sporting CP", "Sporting Gijon"),
            ("Sheffield United", "Sheffield Wednesday"),
            ("Lyon", "Marseille"),
            ("Istanbul Basaksehir", "Istanbulspor"),
        ]
        for a, b in pairs:
            self.assertIsNone(match_team_key(a, [b]), f"{a} yanlışlıkla {b} ile eşleşti")
            self.assertIsNone(match_team_key(b, [a]), f"{b} yanlışlıkla {a} ile eşleşti")

    def test_turkish_super_lig_sponsors_and_aliases(self):
        self.assertEqual(match_team_key("Rams Başakşehir", ["Istanbul Basaksehir"]), "Istanbul Basaksehir")
        self.assertEqual(match_team_key("Basaksehir", ["Buyuksehyr"]), "Buyuksehyr")
        self.assertEqual(match_team_key("Tümosan Konyaspor", ["Konyaspor"]), "Konyaspor")
        self.assertEqual(match_team_key("ikas Eyüpspor", ["Eyupspor"]), "Eyupspor")
        self.assertEqual(match_team_key("Corendon Alanyaspor", ["Alanyaspor"]), "Alanyaspor")
        self.assertEqual(match_team_key("Natura Dünyası Gençlerbirliği", ["Genclerbirligi"]), "Genclerbirligi")
        self.assertEqual(match_team_key("Arca Çorum FK", ["Çorum FK"]), "Çorum FK")
        self.assertEqual(match_team_key("Amed Sportif Faaliyetler", ["Amed SFK"]), "Amed SFK")
        self.assertEqual(match_team_key("Amed Sportif Faaliyetler", ["Amedspor"]), "Amedspor")
        self.assertEqual(match_team_key("Erzurumspor FK", ["Erzurum BB"]), "Erzurum BB")


class TestSportotoScraperRegressions(unittest.TestCase):
    def test_masteranaliz_season_header_does_not_shift_year_and_parses_week(self):
        sample_html = """
        <div>Spor Toto 23. Hafta Programı · 2026/2027 · 18–21 Aralık 2026</div>
        <div>Süper Lig</div>
        <div>1</div><div>20:00</div><div>Cum 18 Aralık</div><div>Galatasaray</div><div>Corendon Alanyaspor</div>
        <div>La Liga</div>
        <div>2</div><div>23:00</div><div>Paz 3 Ocak</div><div>Real Madrid</div><div>Valencia</div>
        """
        now_dec = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
        res = parse_masteranaliz_html(sample_html, now_utc=now_dec)
        self.assertEqual(len(res), 2)
        self.assertTrue(res[0]["commence_time"].startswith("2026-12-18T20:00:00"))
        self.assertEqual(res[0]["league_hint"], "Süper Lig")
        self.assertIn("23. Hafta", res[0]["week_title"])
        self.assertTrue(res[1]["commence_time"].startswith("2027-01-03T23:00:00"))
        self.assertEqual(res[1]["league_hint"], "La Liga")

    def test_match_sportoto_entry_72h_guard_and_sponsor_aliases(self):
        bulletin = [
            {
                "no": 6,
                "home": "Natura Dünyası Gençlerbirliği",
                "away": "Arca Çorum FK",
                "commence_time": "2026-12-20T13:30:00+03:00",
                "1": 45.0, "X": 28.0, "2": 27.0,
            }
        ]
        near_dt = datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc)
        far_dt = datetime(2026, 12, 27, 10, 30, tzinfo=timezone.utc)
        self.assertEqual(_clean_team("Amed Sportif Faaliyetler"), "amed")
        self.assertIsNotNone(match_sportoto_entry("Genclerbirligi", "Corum FK", bulletin, commence_utc=near_dt))
        self.assertIsNone(match_sportoto_entry("Genclerbirligi", "Corum FK", bulletin, commence_utc=far_dt))

    def test_is_playable_bulletin_closes_on_first_kickoff(self):
        now_u = datetime(2026, 12, 8, 19, 59, tzinfo=timezone.utc)
        items = [
            {"no": i, "home": f"T{i}A", "away": f"T{i}B", "commence_time": "2026-12-08T23:00:00+03:00" if i == 1 else "2026-12-09T23:00:00+03:00"}
            for i in range(1, 16)
        ]
        self.assertTrue(_is_playable_bulletin(items, now_u))
        self.assertFalse(_is_playable_bulletin(items, datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)))


class TestEspnEngineAndRestBugFix(unittest.TestCase):
    def test_month_keys_across_year_boundary(self):
        s = datetime(2026, 11, 20, tzinfo=timezone.utc)
        e = datetime(2027, 1, 5, tzinfo=timezone.utc)
        self.assertEqual(_month_keys(s, e), ["202611", "202612", "202701"])

    def test_rest_counts_same_day_live_and_intervening_scheduled_matches(self):
        """
        KRİTİK REGRESYON: Takımın hafta içi / aynı gün planlı veya canlı (completed=False) maçı varsa
        onu mutlaka saymalı, 10 gün önceki maça gidip sahte uzun dinlenme avantajı göstermemelidir!
        """
        sample = {
            "events": [
                {
                    "id": "101",
                    "date": "2026-12-08T20:00Z",
                    "competitions": [{
                        "status": {"type": {"completed": True, "state": "post", "name": "STATUS_FULL_TIME"}},
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": "Arsenal", "logo": "https://img/ars.png"}},
                            {"homeAway": "away", "team": {"displayName": "Chelsea", "logo": "https://img/che.png"}},
                        ],
                    }],
                },
                {
                    # Aynı gün / hafta içi planlı maç (henüz tamamlanmadı -> completed: False, state: pre/in!)
                    "id": "102",
                    "date": "2026-12-16T20:00Z",
                    "competitions": [{
                        "status": {"type": {"completed": False, "state": "pre", "name": "STATUS_SCHEDULED"}},
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": "Arsenal", "logo": "https://img/ars.png"}},
                            {"homeAway": "away", "team": {"displayName": "Crystal Palace", "logo": "https://img/cp.png"}},
                        ],
                    }],
                },
                {
                    # Ertelenmiş maç -> DİNLENMEYE SAYILMAMALI!
                    "id": "103",
                    "date": "2026-12-18T19:00Z",
                    "competitions": [{
                        "status": {"type": {"completed": False, "state": "pre", "name": "STATUS_POSTPONED"}},
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": "Arsenal"}},
                            {"homeAway": "away", "team": {"displayName": "Fulham"}},
                        ],
                    }],
                },
                {
                    # Hedef maçın kendisi (19 Ara 17:00Z) -> KENDİSİNİ ÖNCEKİ MAÇ SAYMAMALI!
                    "id": "104",
                    "date": "2026-12-19T17:00Z",
                    "competitions": [{
                        "status": {"type": {"completed": False, "state": "pre", "name": "STATUS_SCHEDULED"}},
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": "Arsenal"}},
                            {"homeAway": "away", "team": {"displayName": "Manchester United"}},
                        ],
                    }],
                },
            ]
        }
        logos, dates, c_ids, upcoming, fixtures = _parse_espn_scoreboard(sample, comp_slug="eng.1")
        self.assertEqual(len(c_ids), 1)
        self.assertEqual(len(upcoming), 2)  # 102 ve 104 (ertelenen 103 hariç)
        espn_data = {"logos": logos, "dates": dates, "fixtures": fixtures, "upcoming": upcoming}

        # 19 Ara 17:00Z maçı için önceki maç 16 Ara 20:00Z (planlı) olmalı -> ~2.9 gün (asla 10.9 gün değil!)
        rd, m14, det = compute_espn_rest(
            "Arsenal", datetime(2026, 12, 19, 17, 0, tzinfo=timezone.utc),
            espn_data, opponent_name="Manchester United", return_detail=True,
        )
        self.assertAlmostEqual(rd, 2.9, delta=0.1)
        self.assertEqual(m14, 2)
        self.assertTrue(det["prev_pending"])
        self.assertEqual(det["prev_opp"], "Crystal Palace")

    def test_american_to_decimal_and_pickcenter_1x2(self):
        self.assertAlmostEqual(american_to_decimal("+225"), 3.25)
        self.assertAlmostEqual(american_to_decimal("-125"), 1.80)
        self.assertAlmostEqual(american_to_decimal("EVEN"), 2.00)
        pc = [{
            "provider": {"name": "DraftKings"},
            "moneyline": {
                "home": {"close": {"odds": "+225"}, "open": {"odds": "+245"}},
                "draw": {"close": {"odds": "+280"}, "open": {"odds": "+295"}},
                "away": {"close": {"odds": "+110"}, "open": {"odds": "-105"}},
            },
        }]
        parsed = _extract_pickcenter_1x2(pc)
        self.assertIsNotNone(parsed)
        self.assertIn("DraftKings", parsed["book"])
        self.assertEqual(parsed["odds"], (3.25, 3.8, 2.1))


class TestInjuriesParserV5(unittest.TestCase):
    def test_deduplicates_classifies_suspensions_and_sorts_by_apps(self):
        self.assertIn("name", _HEADER_NOISE)
        sample = """
        <h3 class="injuries-title"><a href="/x">Alanyaspor</a></h3>
        <div class="inj-container inj-titles"><span class="inj-player">Name</span><span class="inj-info">Info</span></div>
        <div class="inj-container">
          <span class="inj-type injury-questionmark"></span>
          <span class="inj-player">Backup Player</span>
          <span class="inj-position h-sm">M</span><span class="inj-game h-sm">2</span><span class="inj-goals h-sm">0</span>
          <span class="inj-info">Knock</span><span class="inj-return h-sm">-</span>
        </div>
        <div class="inj-container">
          <span class="inj-type redcard"></span>
          <span class="inj-player">Nuno Lima</span>
          <span class="inj-position h-sm">D</span><span class="inj-game h-sm">14</span><span class="inj-goals h-sm">1</span>
          <span class="inj-info">Yellow cards</span><span class="inj-return h-sm">2026-12-19</span>
        </div>
        <div class="inj-container">
          <span class="inj-type redcard"></span>
          <span class="inj-player">Nuno Lima</span>
          <span class="inj-position h-sm">D</span><span class="inj-game h-sm">14</span><span class="inj-goals h-sm">1</span>
          <span class="inj-info">Yellow cards</span><span class="inj-return h-sm">2026-12-19</span>
        </div>
        """
        res = parse_sportsgambler_html(sample)
        self.assertIn("Alanyaspor", res)
        self.assertEqual(len(res["Alanyaspor"]), 2)  # Nuno Lima tekilleştirildi
        self.assertEqual(res["Alanyaspor"][0]["name"], "Nuno Lima")
        self.assertEqual(res["Alanyaspor"][0]["status"], "Cezalı")
        self.assertEqual(res["Alanyaspor"][0]["detail"], "Sarı kart cezası")
        self.assertEqual(res["Alanyaspor"][0]["apps"], 14)
        self.assertEqual(res["Alanyaspor"][1]["status"], "Şüpheli")


class TestOddsAndLeagueLogic(unittest.TestCase):
    def test_devig_and_pinnacle_priority(self):
        probs, over = devig_1x2(2.0, 3.5, 3.8)
        self.assertAlmostEqual(probs["1"] + probs["X"] + probs["2"], 100.0, delta=0.2)
        self.assertGreater(over, 0.0)

        ev = {
            "home_team": "Arsenal",
            "away_team": "Chelsea",
            "bookmakers": [
                {"key": "unibet", "title": "Unibet", "markets": [{"key": "h2h", "outcomes": [
                    {"name": "Arsenal", "price": 1.85}, {"name": "Draw", "price": 3.60}, {"name": "Chelsea", "price": 4.10}
                ]}]},
                {"key": "pinnacle", "title": "Pinnacle", "markets": [{"key": "h2h", "outcomes": [
                    {"name": "Arsenal", "price": 1.92}, {"name": "Draw", "price": 3.75}, {"name": "Chelsea", "price": 4.25}
                ]}]},
            ],
        }
        book, triple = extract_sharp_odds(ev)
        self.assertEqual(book, "Pinnacle")
        self.assertEqual(triple, (1.92, 3.75, 4.25))

    def test_unmatched_la_liga_not_labeled_cup(self):
        all_profiles = {"soccer_spain_la_liga": {"Real Madrid": {}, "Real Betis": {}}}
        lk, lname, grp = detect_league_for_unmatched("Real Madrid", "Betis", None, all_profiles)
        self.assertEqual(lk, "soccer_spain_la_liga")
        self.assertEqual(lname, "La Liga")
        self.assertEqual(grp, "top5")

    def test_poisson_fallback_valid_distribution(self):
        p = estimate_probs_from_tactical({"npxg_pg": 1.8, "npxga_pg": 0.9}, {"npxg_pg": 1.1, "npxga_pg": 1.5})
        self.assertAlmostEqual(p["1"] + p["X"] + p["2"], 100.0, delta=0.2)
        self.assertGreater(p["1"], p["2"])


class TestVersionAndUiSync(unittest.TestCase):
    def test_all_version_strings_match_and_v5_ui_rules(self):
        with open(os.path.join(ROOT_DIR, "docs", "index.html"), encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(ROOT_DIR, "docs", "sw.js"), encoding="utf-8") as f:
            sw = f.read()
        with open(os.path.join(SCRIPT_DIR, "fetch_and_analyze.py"), encoding="utf-8") as f:
            py = f.read()

        m_app = re.search(r'const\s+APP_VERSION\s*=\s*"v(\d+\.\d+)"', html)
        m_title = re.search(r"<title>TotoRadar v(\d+\.\d+)</title>", html)
        m_sw = re.search(r'const\s+CACHE\s*=\s*"totoradar-v(\d+-\d+)"', sw)
        m_py = re.search(r'"version":\s*"(\d+\.\d+)"', py)

        self.assertIsNotNone(m_app)
        self.assertIsNotNone(m_title)
        self.assertIsNotNone(m_sw)
        self.assertIsNotNone(m_py)

        ver = m_app.group(1)
        self.assertEqual(m_title.group(1), ver)
        self.assertEqual(m_py.group(1), ver)
        self.assertEqual(m_sw.group(1), ver.replace(".", "-"))

        # v5.0 arayüz kuralları: Kupon sekmesi kaldırıldı, Spor Toto Değerlendirici ve 80-160-320 Rehber var
        self.assertNotIn('id="view-coupon"', html)
        self.assertNotIn('data-nav="coupon"', html)
        self.assertIn('id="view-toto"', html)
        self.assertIn("evaluateTotoSelections", html)
        self.assertIn("80 TL", html)
        self.assertIn("160 TL", html)
        self.assertIn("320 TL", html)


class TestV5RehberDrawsAndDeviations(unittest.TestCase):
    def test_null_h2h_and_missing_tactical_never_crash(self):
        """12-13 Aralık GH Actions crash regresyon testi: h2h=None veya tactical=None asla çökmemeli!"""
        m_bare = {
            "id": "m_bare_1",
            "toto_no": 1,
            "home": "Team A",
            "away": "Team B",
            "league_name": "Süper Lig",
            "commence_time": "2026-12-19T16:00:00+03:00",
            "prob_sharp": {"1": 36.0, "X": 30.0, "2": 34.0},
            "h2h": None,
            "tactical": None,
            "public_pct": None,
        }
        payload = build_ai_coupons_payload([m_bare])
        self.assertIsNotNone(payload)
        self.assertEqual(payload["80"]["rows"][0]["match_id"], "m_bare_1")
        self.assertTrue(payload["80"]["rows"][0]["analysis"]["variant"])

    def test_80_160_320_tiers_realistic_draws_and_uncertainty_bands(self):
        dc = _dixon_coles_probs(1.2, 1.1)
        self.assertAlmostEqual(sum(dc.values()), 1.0, places=4)

        toto15 = []
        for idx in range(1, 16):
            # Gerçekçi 15 maçlık bülten: bazı net favoriler + çok sayıda dengeli/kısır maç
            if idx <= 3:
                p1, px, p2 = 65.0, 20.0, 15.0
            elif idx <= 8:
                p1, px, p2 = 38.0, 30.0, 32.0
            elif idx <= 12:
                p1, px, p2 = 34.0, 31.0, 35.0
            else:
                p1, px, p2 = 44.0, 28.0, 28.0
            toto15.append({
                "id": f"m_{idx}",
                "toto_no": idx,
                "home": f"Home{idx}",
                "away": f"Away{idx}",
                "league_name": "Süper Lig",
                "commence_time": "2026-12-19T19:00:00+03:00",
                "sharp_book": "Pinnacle",
                "odds": {"1": round(100 / p1, 2), "X": round(100 / px, 2), "2": round(100 / p2, 2)},
                "prob_sharp": {"1": p1, "X": px, "2": p2},
                "h2h": None,
                "tactical": {
                    "xg_source": "ESPN 28-Metrik (6m)",
                    "home": {
                        "npxg_pg": 1.15 if idx > 3 else 1.95,
                        "npxga_pg": 1.05,
                        "luck_goals": 2.2 if idx % 3 == 0 else -0.4,
                        "concede_luck": 1.9 if idx % 4 == 0 else -0.5,
                        "archetype": "Yüksek Pres & Set" if idx % 2 == 0 else "Alçak Blok & Geçiş",
                        "styles": {"pres": 65, "kontrol": 58, "direkt": 50, "gecis": 56, "blok": 55, "durantop": 58},
                        "last10": {"form": "GBBGBBGBMG", "n": 10, "w": 4, "d": 4, "l": 2, "pts": 16, "ppg": 1.6, "gf": 11, "ga": 8},
                        "last5_home": {"form": "GBGBG", "pts": 11, "gf": 7, "ga": 4, "n": 5},
                        "injuries": [],
                        "rest_days": 5.0,
                    },
                    "away": {
                        "npxg_pg": 1.05,
                        "npxga_pg": 1.10,
                        "luck_goals": -1.5 if idx % 5 == 0 else 0.3,
                        "concede_luck": -0.6,
                        "archetype": "Alçak Blok & Geçiş",
                        "styles": {"pres": 46, "kontrol": 43, "direkt": 58, "gecis": 66, "blok": 44, "durantop": 60},
                        "last10": {"form": "BMBGBGBMBG", "n": 10, "w": 3, "d": 4, "l": 3, "pts": 13, "ppg": 1.3, "gf": 9, "ga": 10},
                        "last5_away": {"form": "BMBGB", "pts": 6, "gf": 4, "ga": 5, "n": 5},
                        "injuries": [],
                        "rest_days": 5.0,
                    },
                },
            })

        coupons = build_ai_coupons_payload(toto15)
        self.assertEqual(coupons["80"]["cols"], 8)
        self.assertEqual(coupons["80"]["cost"], 80)
        self.assertEqual(coupons["160"]["cols"], 16)
        self.assertEqual(coupons["160"]["cost"], 160)
        self.assertEqual(coupons["320"]["cols"], 32)
        self.assertEqual(coupons["320"]["cost"], 320)

        for tk in ("80", "160", "320"):
            t = coupons[tk]
            self.assertEqual(len(t["rows"]), 15)
            # Beraberlik kapsamı artık gerçekçi (en az 5 maçta X!)
            self.assertGreaterEqual(t["draw_stats"]["x_total"], 5, f"{tk} TL kuponda X sayısı çok az: {t['draw_stats']}")
            # Monte Carlo sapma aralıkları tutarlı (P10 <= Medyan <= P90)
            self.assertLessEqual(t["p14_range"][0], t["p14_range"][1])
            self.assertLessEqual(t["p14_range"][1], t["p14_range"][2])
            self.assertGreater(t["expected_hits"]["std"], 0.0)
            for r in t["rows"]:
                self.assertIn("sigma_pp", r)
                self.assertIn("bands", r)
                self.assertTrue(r["analysis"]["summary"])
                self.assertTrue(r["analysis"]["variant"])

        # match_evals her 15 maç için mevcut olmalı
        self.assertEqual(len(coupons["match_evals"]), 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
