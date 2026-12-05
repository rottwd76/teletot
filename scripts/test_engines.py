#!/usr/bin/env python3
"""
TotoRadar Çevrimdışı Regresyon & Motor Test Paketi (unittest, sıfır dış bağımlılık)
GitHub Actions her veri güncellemesinden önce bu testleri çalıştırır.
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
from faz3_engine import rps_single, brier_single, compute_h2h_for_match
from fetch_and_analyze import (
    devig_1x2,
    extract_sharp_odds,
    detect_league_for_unmatched,
    estimate_probs_from_tactical,
)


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

    def test_turkish_super_lig_aliases(self):
        self.assertEqual(match_team_key("Basaksehir", ["Istanbul Basaksehir"]), "Istanbul Basaksehir")
        self.assertEqual(match_team_key("Basaksehir", ["Buyuksehyr"]), "Buyuksehyr")
        self.assertEqual(match_team_key("Torku Konyaspor", ["Konyaspor"]), "Konyaspor")
        self.assertEqual(match_team_key("Gazişehir Gaziantep", ["Gaziantep FK"]), "Gaziantep FK")
        self.assertEqual(match_team_key("Amed SK", ["Amed SFK"]), "Amed SFK")


class TestSportotoScraperRegressions(unittest.TestCase):
    def test_masteranaliz_season_header_does_not_shift_year(self):
        sample_html = """
        <div>Spor Toto 2026/2027 Sezonu 20. Hafta Programı</div>
        <div>Süper Lig</div>
        <div>1</div><div>20:00</div><div>Cum 4 Aralık</div><div>Galatasaray</div><div>Çaykur Rizespor</div>
        <div>La Liga</div>
        <div>2</div><div>23:00</div><div>Paz 3 Ocak</div><div>Real Madrid</div><div>Valencia</div>
        """
        now_dec = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
        res = parse_masteranaliz_html(sample_html, now_utc=now_dec)
        self.assertEqual(len(res), 2)
        self.assertTrue(res[0]["commence_time"].startswith("2026-12-04T20:00:00"))
        self.assertEqual(res[0]["league_hint"], "Süper Lig")
        # Aralık -> Ocak yıl geçişi 2027 olmalı
        self.assertTrue(res[1]["commence_time"].startswith("2027-01-03T23:00:00"))
        self.assertEqual(res[1]["league_hint"], "La Liga")

    def test_match_sportoto_entry_72h_guard_and_amed_alias(self):
        bulletin = [
            {
                "no": 3,
                "home": "amed s.f",
                "away": "alanya",
                "commence_time": "2026-12-05T16:00:00+03:00",
                "1": 74.8, "X": 16.3, "2": 9.0,
            }
        ]
        near_dt = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)
        far_dt = datetime(2026, 12, 12, 13, 0, tzinfo=timezone.utc)
        self.assertEqual(_clean_team("amed s.f"), "amed")
        self.assertIsNotNone(match_sportoto_entry("Amed SK", "Alanyaspor", bulletin, commence_utc=near_dt))
        self.assertIsNone(match_sportoto_entry("Amed SK", "Alanyaspor", bulletin, commence_utc=far_dt))

    def test_is_playable_bulletin_closes_on_first_kickoff(self):
        now_u = datetime(2026, 12, 8, 19, 59, tzinfo=timezone.utc)
        items = [
            {"no": i, "home": f"T{i}A", "away": f"T{i}B", "commence_time": "2026-12-08T23:00:00+03:00" if i == 1 else "2026-12-09T23:00:00+03:00"}
            for i in range(1, 16)
        ]
        # 22:59 TSİ (19:59 UTC): ilk maç 23:00 TSİ -> henüz başlamadı (oynanabilir)
        self.assertTrue(_is_playable_bulletin(items, now_u))
        # 23:00 TSİ (20:00 UTC): ilk maç başladı -> bülten anında kapanır!
        self.assertFalse(_is_playable_bulletin(items, datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)))


class TestEspnEngine(unittest.TestCase):
    def test_month_keys_across_year_boundary(self):
        s = datetime(2026, 11, 20, tzinfo=timezone.utc)
        e = datetime(2027, 1, 5, tzinfo=timezone.utc)
        self.assertEqual(_month_keys(s, e), ["202611", "202612", "202701"])

    def test_scoreboard_parses_completed_and_upcoming_and_rest(self):
        sample = {
            "events": [
                {
                    "id": "101",
                    "date": "2026-12-01T20:00Z",
                    "competitions": [{
                        "status": {"type": {"completed": True, "state": "post"}},
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": "Como 1907", "logo": "https://img/como.png"}},
                            {"homeAway": "away", "team": {"displayName": "US Cremonese", "logo": "https://img/crem.png"}},
                        ],
                    }],
                },
                {
                    "id": "102",
                    "date": "2026-12-06T17:00Z",
                    "competitions": [{
                        "status": {"type": {"completed": False, "state": "pre"}},
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": "Como 1907", "logo": "https://img/como.png"}},
                            {"homeAway": "away", "team": {"displayName": "AS Roma", "logo": "https://img/roma.png"}},
                        ],
                    }],
                },
            ]
        }
        logos, dates, c_ids, upcoming = _parse_espn_scoreboard(sample, comp_slug="ita.1")
        self.assertEqual(len(c_ids), 1)
        self.assertEqual(len(upcoming), 1)
        self.assertEqual(upcoming[0]["event_id"], "102")
        espn_data = {"logos": logos, "dates": dates, "upcoming": upcoming}
        rd, m14 = compute_espn_rest("Como", datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc), espn_data)
        self.assertEqual(rd, 4)
        self.assertEqual(m14, 1)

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
        self.assertEqual(parsed["open_odds"], (3.45, 3.95, 1.9524))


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
        all_profiles = {
            "soccer_spain_la_liga": {"Real Madrid": {}, "Real Betis": {}},
        }
        lk, lname, grp = detect_league_for_unmatched("Real Madrid", "Betis", None, all_profiles)
        self.assertEqual(lk, "soccer_spain_la_liga")
        self.assertEqual(lname, "La Liga")
        self.assertEqual(grp, "top5")

    def test_h2h_perspective_and_rps(self):
        f3 = {
            "team_names": {"Arsenal", "Chelsea"},
            "h2h_rows": [
                ("Arsenal", "Chelsea", 3, 1, 0, 0.4, "2627"),
                ("Chelsea", "Arsenal", 0, 2, 2, 0.9, "2526"),
            ],
            "ref_anomalies": {},
        }
        h2h = compute_h2h_for_match("Arsenal", "Chelsea", f3)
        self.assertEqual(h2h["n_matches"], 2)
        self.assertEqual(h2h["raw_record"], "2G - 0B - 0M")
        self.assertEqual(h2h["weighted_pct"]["1"], 100.0)
        self.assertAlmostEqual(rps_single([1.0, 0.0, 0.0], 0), 0.0)
        self.assertAlmostEqual(brier_single([1.0, 0.0, 0.0], 0), 0.0)

    def test_poisson_fallback_valid_distribution(self):
        p = estimate_probs_from_tactical({"npxg_pg": 1.8, "npxga_pg": 0.9}, {"npxg_pg": 1.1, "npxga_pg": 1.5})
        self.assertAlmostEqual(p["1"] + p["X"] + p["2"], 100.0, delta=0.2)
        self.assertGreater(p["1"], p["2"])


class TestVersionSync(unittest.TestCase):
    def test_all_version_strings_match(self):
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
