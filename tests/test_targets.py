"""Comprehensive unit & integration tests for 539, MLB, NBA, NHL, and run_target.py."""

from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import render_report  # noqa: E402
import run_target  # noqa: E402
from targets.common import (  # noqa: E402
    DATA_STATUS_INSUFFICIENT,
    DATA_STATUS_OK,
    DATA_STATUS_PARTIAL,
    DATA_STATUS_STALE,
    assess_confidence,
    format_stars,
    save_json_file,
)
from targets.lottery_539 import Lottery539Evaluator, SUM_MAX, SUM_MIN, _random_539_baseline, classify_539_prize  # noqa: E402
from targets.mlb import MLBEvaluator, is_mlb_offseason  # noqa: E402
from targets.nba import NBAEvaluator  # noqa: E402
from targets.nhl import NHLEvaluator  # noqa: E402
from targets.odds_feed import attach_odds_to_games, fetch_consensus_moneylines  # noqa: E402
from targets.common import fetch_json_url  # noqa: E402
from targets.odds_utils import compute_no_vig_probs, small_sample_note, wilson_score_interval  # noqa: E402
from targets.team_names_zh import translate_team_name  # noqa: E402


REQUIRED_CONFIDENCE_KEYS = {
    "data_status",
    "confidence_stars",
    "stars_label",
    "confidence_reason",
    "missing_fields",
}


def _make_deterministic_539_draws(count: int, seed: int = 2026) -> list[dict]:
    rng = random.Random(seed)
    draws = []
    for i in range(count):
        nums = sorted(rng.sample(range(1, 40), 5))
        draws.append(
            {
                "period": f"115{i + 1:06d}",
                "draw_date": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                "numbers": nums,
            }
        )
    return draws


class TestConfidenceRules(unittest.TestCase):
    def test_insufficient_data_forces_one_star(self) -> None:
        res = assess_confidence(
            base_score=0.99,
            required_fields=["a", "b", "c"],
            present_fields=["a", "b"],
            critical_fields=["c"],
        )
        self.assertEqual(res.data_status, DATA_STATUS_INSUFFICIENT)
        self.assertEqual(res.confidence_stars, 1)
        self.assertEqual(res.stars_label, "★☆☆☆☆")
        self.assertIn("c", res.missing_fields)
        self.assertIn("資料不足", res.confidence_reason)
        self.assertIn("建議跳過", res.confidence_reason)

    def test_partial_data_caps_stars(self) -> None:
        minor = assess_confidence(
            base_score=0.95,
            required_fields=["a", "b", "c"],
            present_fields=["a", "b"],
            critical_fields=["a"],
        )
        self.assertEqual(minor.data_status, DATA_STATUS_PARTIAL)
        self.assertLessEqual(minor.confidence_stars, 3)
        self.assertEqual(minor.missing_fields, ["c"])

        severe = assess_confidence(
            base_score=0.95,
            required_fields=["a", "b", "c", "d"],
            present_fields=["a", "b"],
            critical_fields=["a"],
        )
        self.assertEqual(severe.data_status, DATA_STATUS_PARTIAL)
        self.assertLessEqual(severe.confidence_stars, 2)
        self.assertEqual(severe.missing_fields, ["c", "d"])

    def test_ok_data_allows_high_stars(self) -> None:
        res = assess_confidence(
            base_score=0.88,
            required_fields=["a", "b"],
            present_fields=["a", "b"],
            critical_fields=["a"],
        )
        self.assertEqual(res.data_status, DATA_STATUS_OK)
        self.assertEqual(res.confidence_stars, 5)
        self.assertEqual(res.stars_label, "★★★★★")
        self.assertEqual(res.missing_fields, [])


class TestOddsUtils(unittest.TestCase):
    def test_no_vig_american_and_decimal(self) -> None:
        res_am = compute_no_vig_probs(-110, -110)
        self.assertIsNotNone(res_am)
        assert res_am is not None
        self.assertAlmostEqual(res_am["fair_home_prob"], 0.5, places=3)
        self.assertAlmostEqual(res_am["fair_away_prob"], 0.5, places=3)
        self.assertGreater(res_am["overround"], 0.04)

        res_dec = compute_no_vig_probs(1.80, 2.10)
        self.assertIsNotNone(res_dec)
        assert res_dec is not None
        self.assertAlmostEqual(
            res_dec["fair_home_prob"] + res_dec["fair_away_prob"], 1.0, places=3
        )

    def test_odds_feed_disabled_without_key_and_attach_matching(self) -> None:
        events, meta = fetch_consensus_moneylines("nba", api_key="")
        self.assertEqual(events, [])
        self.assertFalse(meta["enabled"])

        games = [{"home_team": "Los Angeles Clippers", "away_team": "Boston Celtics"}]
        odds_events = [
            {"home_team": "LA Clippers", "away_team": "Boston Celtics", "home_odds": 2.40, "away_odds": 1.62, "bookmaker_count": 5}
        ]
        matched = attach_odds_to_games(games, odds_events)
        self.assertEqual(matched, 1)
        self.assertEqual(games[0]["home_odds"], 2.40)
        self.assertEqual(games[0]["away_odds"], 1.62)


class TestLottery539(unittest.TestCase):
    def test_zero_history_downgrades_to_insufficient_and_one_star(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ev = Lottery539Evaluator(Path(tmp) / "539.json")
            out = ev.run(
                target_date="2026-12-08",
                input_payload={"historical_draws": []},
                save=True,
            )
            self.assertTrue(REQUIRED_CONFIDENCE_KEYS.issubset(out.keys()))
            self.assertEqual(out["data_status"], DATA_STATUS_INSUFFICIENT)
            self.assertEqual(out["confidence_stars"], 1)
            self.assertEqual(out["stars_label"], "★☆☆☆☆")
            self.assertIn("historical_draws", out["missing_fields"])
            self.assertIn("建議跳過", out["confidence_reason"])
            self.assertEqual(out["predictions"], [])

    def test_partial_history_caps_confidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ev = Lottery539Evaluator(Path(tmp) / "539.json")
            draws = _make_deterministic_539_draws(35)
            out = ev.run(
                target_date="2026-12-08",
                input_payload={"historical_draws": draws},
                save=True,
            )
            self.assertEqual(out["data_status"], DATA_STATUS_PARTIAL)
            self.assertLessEqual(out["confidence_stars"], 2)
            self.assertIn("window_50_draws", out["missing_fields"])
            self.assertIn("window_100_draws", out["missing_fields"])

    def test_full_history_five_dimensions_filter_wheeling_and_hit_dist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ev = Lottery539Evaluator(Path(tmp) / "539.json")
            draws = _make_deterministic_539_draws(115)
            out = ev.run(
                target_date="2026-12-08",
                input_payload={"historical_draws": draws},
                save=True,
            )
            self.assertEqual(out["data_status"], DATA_STATUS_OK)
            self.assertIn(out["confidence_stars"], (1, 2, 3))
            self.assertEqual(out["stars_label"], format_stars(out["confidence_stars"]))
            self.assertEqual(out["missing_fields"], [])

            dims = out["dimensions_summary"]
            self.assertEqual(dims["window_counts"], {"last_20": 20, "last_50": 50, "last_100": 100})
            self.assertIn("top_overdue_10", dims["omission_analysis"])
            self.assertEqual(dims["odd_even_distribution"]["target_ratios"], ["3:2", "2:3"])
            self.assertEqual(dims["big_small_distribution"]["target_ratios"], ["3:2", "2:3"])
            self.assertEqual(dims["sum_distribution"]["target_range"], [SUM_MIN, SUM_MAX])

            # Validate every wheeled ticket obeys normal filter + confidence schema
            self.assertGreater(len(out["predictions"]), 0)
            for ticket in out["predictions"]:
                self.assertTrue(REQUIRED_CONFIDENCE_KEYS.issubset(ticket.keys()))
                nums = ticket["numbers"]
                self.assertEqual(len(nums), 5)
                odd_c = sum(1 for x in nums if x % 2 == 1)
                big_c = sum(1 for x in nums if x >= 20)
                self.assertIn(odd_c, (2, 3))
                self.assertIn(big_c, (2, 3))
                self.assertTrue(SUM_MIN <= sum(nums) <= SUM_MAX)

            # Validate hit distribution metrics
            eval_sum = out["evaluation_summary"]
            self.assertGreater(eval_sum["evaluated_draws"], 0)
            self.assertEqual(set(eval_sum["hit_distribution"].keys()), {"0", "1", "2", "3", "4", "5"})
            self.assertIsNotNone(eval_sum["ge_2_rate"])
            self.assertIsNotNone(eval_sum["ge_3_rate"])
            self.assertEqual(len(eval_sum["recent_backtest_checks"]), 5)

    def test_539_live_prediction_history_and_prize_reconciliation(self) -> None:
        self.assertEqual(classify_539_prize(5), "頭獎 (5碼)")
        self.assertEqual(classify_539_prize(2), "肆獎 (2碼)")
        self.assertEqual(classify_539_prize(1), "未中獎")

        with tempfile.TemporaryDirectory() as tmp:
            ev = Lottery539Evaluator(Path(tmp) / "539.json")
            draws_day1 = _make_deterministic_539_draws(105)
            out1 = ev.run(
                target_date="2026-12-08",
                input_payload={"historical_draws": draws_day1},
                save=True,
            )
            self.assertEqual(len(out1["prediction_history"]), 1)
            self.assertFalse(out1["prediction_history"][0]["settled"])
            issued_ticket_1 = out1["predictions"][0]["numbers"]

            # Day 2: official draw arrives matching 3 numbers of ticket 1
            next_draw = {
                "period": "115000999",
                "draw_date": "2026-12-09",
                "numbers": sorted(issued_ticket_1[:3] + [x for x in range(1, 40) if x not in issued_ticket_1][:2]),
            }
            out2 = ev.run(
                target_date="2026-12-09",
                input_payload={"historical_draws": draws_day1 + [next_draw]},
                save=True,
            )
            settled = [e for e in out2["prediction_history"] if e.get("settled")]
            self.assertEqual(len(settled), 1)
            self.assertEqual(settled[0]["actual_period"], "115000999")
            self.assertGreaterEqual(settled[0]["best_hit_count"], 3)
            self.assertEqual(settled[0]["ticket_checks"][0]["hit_count"], 3)
            self.assertEqual(settled[0]["ticket_checks"][0]["prize_tier"], "參獎 (3碼)")
            self.assertEqual(out2["live_reconciliation_summary"]["total_settled_draws"], 1)

            md = render_report.build_markdown_summary({"539": out2, "mlb": None, "nba": None, "nhl": None})
            html_out = render_report.build_html_page({"539": out2, "mlb": None, "nba": None, "nhl": None})
            today_json = render_report.build_today_payload({"539": out2, "mlb": None, "nba": None, "nhl": None})
            history_json = render_report.build_history_payload({"539": out2, "mlb": None, "nba": None, "nhl": None})
            today_html = render_report.build_today_html({"539": out2, "mlb": None, "nba": None, "nhl": None})
            history_html = render_report.build_history_html({"539": out2, "mlb": None, "nba": None, "nhl": None})
            self.assertIn("115000999", md)
            self.assertIn("參獎 (3碼)", md)
            self.assertIn("實際預測開獎對獎表", html_out)
            self.assertEqual(today_json["file_role"], "today_predictions")
            self.assertEqual(history_json["file_role"], "reconciliation_history")
            self.assertNotIn("historical_draws", today_json["targets"]["539"])
            self.assertEqual(len(history_json["targets"]["539"]["settled_predictions"]), 1)
            self.assertIn("當天預測資料", today_html)
            self.assertIn("歷史開獎與賽果對獎紀錄檔", history_html)


class TestSportsBaselineEvaluators(unittest.TestCase):
    def test_mlb_complete_partial_and_insufficient(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ev = MLBEvaluator(Path(tmp) / "mlb.json")
            payload = {
                "games": [
                    {
                        "game_id": "mlb-ok",
                        "game_date": "2026-07-10",
                        "home_team": "Dodgers",
                        "away_team": "Rockies",
                        "home_starter_name": "Ace Home",
                        "away_starter_name": "Back-End Away",
                        "home_starter_era": 2.65,
                        "away_starter_era": 5.20,
                        "home_starter_whip": 0.98,
                        "away_starter_whip": 1.48,
                        "home_lineup_ops": 0.795,
                        "away_lineup_ops": 0.690,
                        "home_bullpen_era": 3.20,
                        "away_bullpen_era": 4.85,
                        "home_win_pct": 0.630,
                        "away_win_pct": 0.410,
                        "home_odds": -175,
                        "away_odds": 155,
                        "actual_winner": "home",
                    },
                    {
                        "game_id": "mlb-partial",
                        "game_date": "2026-07-10",
                        "home_team": "Yankees",
                        "away_team": "Red Sox",
                        "home_starter_era": 3.20,
                        "away_starter_era": 4.40,
                        "home_starter_whip": 1.12,
                        "away_starter_whip": 1.35,
                        "home_lineup_ops": 0.765,
                        "away_lineup_ops": 0.720,
                        "home_win_pct": 0.580,
                        "away_win_pct": 0.500,
                        # Missing bullpen & market_odds -> partial capped <= 2
                    },
                    {
                        "game_id": "mlb-missing-pitcher",
                        "game_date": "2026-07-10",
                        "home_team": "Mets",
                        "away_team": "Braves",
                        "home_lineup_ops": 0.740,
                        "away_lineup_ops": 0.760,
                        "home_win_pct": 0.520,
                        "away_win_pct": 0.560,
                        # Missing critical starting_pitchers -> insufficient_data, 1 star
                    },
                ]
            }
            out = ev.run(target_date="2026-07-10", input_payload=payload, save=True)
            preds = {p["game_id"]: p for p in out["predictions"]}

            self.assertEqual(preds["mlb-ok"]["data_status"], DATA_STATUS_OK)
            self.assertEqual(preds["mlb-ok"]["predicted_winner"], "home")
            self.assertGreaterEqual(preds["mlb-ok"]["confidence_stars"], 4)
            self.assertFalse(preds["mlb-ok"]["expected_score_ref"]["is_primary_kpi"])

            self.assertEqual(preds["mlb-partial"]["data_status"], DATA_STATUS_PARTIAL)
            self.assertLessEqual(preds["mlb-partial"]["confidence_stars"], 2)
            self.assertIn("bullpen", preds["mlb-partial"]["missing_fields"])

            self.assertEqual(preds["mlb-missing-pitcher"]["data_status"], DATA_STATUS_INSUFFICIENT)
            self.assertEqual(preds["mlb-missing-pitcher"]["confidence_stars"], 1)
            self.assertEqual(preds["mlb-missing-pitcher"]["stars_label"], "★☆☆☆☆")
            self.assertIsNone(preds["mlb-missing-pitcher"]["predicted_winner"])
            self.assertIn("starting_pitchers", preds["mlb-missing-pitcher"]["missing_fields"])

            # Winner KPI settled check
            self.assertEqual(out["evaluation_summary"]["primary_kpi"], "winner_accuracy")
            self.assertEqual(out["evaluation_summary"]["total_evaluated"], 1)
            self.assertEqual(out["evaluation_summary"]["winner_accuracy"], 1.0)

            # Chinese team names & daily/cumulative right/wrong tallies
            self.assertEqual(translate_team_name("mlb", "Los Angeles Dodgers"), "洛杉磯道奇")
            self.assertEqual(translate_team_name("nba", "Boston Celtics"), "波士頓塞爾提克")
            self.assertEqual(translate_team_name("nhl", "Golden Knights"), "維加斯黃金騎士")
            hist_payload = render_report.build_history_payload({"539": None, "mlb": out, "nba": None, "nhl": None})
            mlb_tallies = hist_payload["targets"]["mlb"]["tallies"]
            self.assertIn("當日對錯（2026-07-10）：對 1 場／錯 0 場", mlb_tallies["daily_text"])
            self.assertIn("累計對錯：對 1 場／錯 0 場", mlb_tallies["cumulative_text"])
            self.assertEqual(hist_payload["targets"]["mlb"]["settled_games"][0]["home_team"], "洛杉磯道奇")

    def test_nba_b2b_injury_and_downgrade(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ev = NBAEvaluator(Path(tmp) / "nba.json")
            payload = {
                "games": [
                    {
                        "game_id": "nba-ok",
                        "game_date": "2026-12-08",
                        "home_team": "Boston Celtics",
                        "away_team": "Washington Wizards",
                        "home_off_rtg": 121.0,
                        "home_def_rtg": 110.5,
                        "away_off_rtg": 109.0,
                        "away_def_rtg": 118.5,
                        "home_pace": 98.5,
                        "away_pace": 101.5,
                        "home_rest_days": 2,
                        "away_rest_days": 0,
                        "home_is_b2b": False,
                        "away_is_b2b": True,
                        "home_injury_impact": -0.5,
                        "away_injury_impact": -3.5,
                        "home_win_pct": 0.72,
                        "away_win_pct": 0.25,
                        "home_odds": 1.25,
                        "away_odds": 4.10,
                    },
                    {
                        "game_id": "nba-no-injury",
                        "game_date": "2026-12-08",
                        "home_team": "Knicks",
                        "away_team": "Bulls",
                        "home_off_rtg": 118.0,
                        "home_def_rtg": 111.0,
                        "away_off_rtg": 112.0,
                        "away_def_rtg": 116.0,
                        "home_pace": 97.5,
                        "away_pace": 100.0,
                        "home_rest_days": 1,
                        "away_rest_days": 1,
                        "home_is_b2b": False,
                        "away_is_b2b": False,
                        # Missing critical injury_status -> insufficient_data, 1 star
                    },
                    {
                        "game_id": "nba-no-b2b",
                        "game_date": "2026-12-08",
                        "home_team": "Lakers",
                        "away_team": "Heat",
                        "home_off_rtg": 115.0,
                        "home_def_rtg": 113.0,
                        "away_off_rtg": 113.0,
                        "away_def_rtg": 112.0,
                        "home_pace": 99.0,
                        "away_pace": 96.5,
                        "home_injury_impact": 0.0,
                        "away_injury_impact": 0.0,
                        # Missing critical rest_and_b2b -> insufficient_data, 1 star
                    },
                ]
            }
            out = ev.run(target_date="2026-12-08", input_payload=payload, save=True)
            preds = {p["game_id"]: p for p in out["predictions"]}

            self.assertEqual(preds["nba-ok"]["data_status"], DATA_STATUS_OK)
            self.assertEqual(preds["nba-ok"]["predicted_winner"], "home")
            self.assertGreaterEqual(preds["nba-ok"]["confidence_stars"], 4)
            self.assertIn("home_points_ref", preds["nba-ok"]["expected_score_ref"])

            self.assertEqual(preds["nba-no-injury"]["data_status"], DATA_STATUS_INSUFFICIENT)
            self.assertEqual(preds["nba-no-injury"]["confidence_stars"], 1)
            self.assertIn("injury_status", preds["nba-no-injury"]["missing_fields"])

            self.assertEqual(preds["nba-no-b2b"]["data_status"], DATA_STATUS_INSUFFICIENT)
            self.assertEqual(preds["nba-no-b2b"]["confidence_stars"], 1)
            self.assertIn("rest_and_b2b", preds["nba-no-b2b"]["missing_fields"])

    def test_nhl_goalie_confirmation_and_downgrade(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ev = NHLEvaluator(Path(tmp) / "nhl.json")
            payload = {
                "games": [
                    {
                        "game_id": "nhl-ok",
                        "game_date": "2026-12-08",
                        "home_team": "Winnipeg Jets",
                        "away_team": "San Jose Sharks",
                        "goalie_confirmed": True,
                        "home_goalie_name": "Connor Hellebuyck",
                        "away_goalie_name": "Backup Goalie",
                        "home_goalie_sv_pct": 0.928,
                        "away_goalie_sv_pct": 0.892,
                        "home_goalie_gaa": 2.10,
                        "away_goalie_gaa": 3.55,
                        "home_gf_per_game": 3.55,
                        "home_ga_per_game": 2.35,
                        "away_gf_per_game": 2.45,
                        "away_ga_per_game": 3.60,
                        "home_win_pct": 0.71,
                        "away_win_pct": 0.32,
                        "home_recent_10_pts_pct": 0.75,
                        "away_recent_10_pts_pct": 0.30,
                        "home_rest_days": 2,
                        "away_rest_days": 0,
                        "home_is_b2b": False,
                        "away_is_b2b": True,
                        "home_odds": -210,
                        "away_odds": 180,
                    },
                    {
                        "game_id": "nhl-unconfirmed-goalie",
                        "game_date": "2026-12-08",
                        "home_team": "Rangers",
                        "away_team": "Devils",
                        "goalie_confirmed": False,
                        "home_goalie_sv_pct": 0.915,
                        "away_goalie_sv_pct": 0.910,
                        "home_goalie_gaa": 2.50,
                        "away_goalie_gaa": 2.65,
                        "home_gf_per_game": 3.20,
                        "home_ga_per_game": 2.75,
                        "away_gf_per_game": 3.10,
                        "away_ga_per_game": 2.80,
                        "home_win_pct": 0.60,
                        "away_win_pct": 0.58,
                    },
                ]
            }
            out = ev.run(target_date="2026-12-08", input_payload=payload, save=True)
            preds = {p["game_id"]: p for p in out["predictions"]}

            self.assertEqual(preds["nhl-ok"]["data_status"], DATA_STATUS_OK)
            self.assertEqual(preds["nhl-ok"]["predicted_winner"], "home")
            self.assertGreaterEqual(preds["nhl-ok"]["confidence_stars"], 4)

            # Unconfirmed starter with fallback goalie stats: the feature counts
            # as present (most-started goalie estimate), but stars cap at 2.
            self.assertEqual(preds["nhl-unconfirmed-goalie"]["data_status"], DATA_STATUS_PARTIAL)
            self.assertLessEqual(preds["nhl-unconfirmed-goalie"]["confidence_stars"], 2)
            self.assertNotIn("starting_goalies", preds["nhl-unconfirmed-goalie"]["missing_fields"])
            self.assertEqual(
                preds["nhl-unconfirmed-goalie"]["features"]["starting_goalies"]["goalie_source"],
                "most_started_fallback",
            )
            self.assertIn("先發門將未確認", preds["nhl-unconfirmed-goalie"]["confidence_reason"])


class TestTargetIsolationAndCLI(unittest.TestCase):
    def test_selected_target_only_executes_and_saves_own_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            with (
                patch.object(MLBEvaluator, "run", side_effect=AssertionError("MLB must not run")),
                patch.object(NBAEvaluator, "run", side_effect=AssertionError("NBA must not run")),
                patch.object(NHLEvaluator, "run", side_effect=AssertionError("NHL must not run")),
            ):
                report = run_target.run_targets(
                    target="539",
                    data_dir=data_dir,
                    target_date="2026-12-08",
                    offline=True,
                    save=True,
                )

            self.assertEqual(report["executed_targets"], ["539"])
            self.assertEqual(report["skipped_targets"], ["mlb", "nba", "nhl"])
            self.assertTrue((data_dir / "539.json").exists())
            self.assertFalse((data_dir / "mlb.json").exists())
            self.assertFalse((data_dir / "nba.json").exists())
            self.assertFalse((data_dir / "nhl.json").exists())

    def test_cli_json_output_for_all_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for target_opt in ("539", "mlb", "nba", "nhl", "all"):
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "run_target.py"),
                        "--target",
                        target_opt,
                        "--offline",
                        "--json",
                        "--data-dir",
                        tmp,
                        "--date",
                        "2026-12-08",
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                parsed = json.loads(proc.stdout)
                self.assertEqual(parsed["requested_target"], target_opt)
                expected = ["539", "mlb", "nba", "nhl"] if target_opt == "all" else [target_opt]
                self.assertEqual(parsed["executed_targets"], expected)
                for name in expected:
                    res = parsed["results"][name]
                    self.assertTrue(REQUIRED_CONFIDENCE_KEYS.issubset(res.keys()))
                    # Offline with empty cache MUST degrade cleanly to 1 star
                    self.assertEqual(res["data_status"], DATA_STATUS_INSUFFICIENT)
                    self.assertEqual(res["confidence_stars"], 1)
                    self.assertEqual(res["stars_label"], "★☆☆☆☆")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestRandomBaselineAndWilson(unittest.TestCase):
    def test_random_539_baseline_matches_hypergeometric(self) -> None:
        rb = _random_539_baseline()
        self.assertAlmostEqual(rb["single_ticket_ge_2_rate"], 0.114, places=3)
        self.assertAlmostEqual(rb["single_ticket_ge_3_rate"], 0.010, places=3)
        self.assertAlmostEqual(rb["best_of_5_ge_2_rate"], 0.4539, places=3)
        self.assertAlmostEqual(rb["expected_payout_per_ticket_twd"], 27.92, places=1)
        self.assertEqual(rb["ticket_cost_twd"], 50)
        self.assertAlmostEqual(rb["expected_return_rate"], 0.5584, places=3)

    def test_wilson_interval_and_small_sample_note(self) -> None:
        self.assertIsNone(wilson_score_interval(0, 0))
        ci = wilson_score_interval(2, 2)
        assert ci is not None
        self.assertAlmostEqual(ci["upper"], 1.0, places=3)
        self.assertGreater(ci["lower"], 0.3)
        self.assertLess(ci["lower"], 0.4)
        ci2 = wilson_score_interval(6, 8)
        assert ci2 is not None
        self.assertLess(ci2["lower"], 0.75)
        self.assertLess(0.75, ci2["upper"])
        self.assertIn("樣本過小", small_sample_note(2))
        self.assertEqual(small_sample_note(30), "")
        self.assertEqual(small_sample_note(0), "")


class TestStale539AndOffseason(unittest.TestCase):
    def test_live_fetch_failed_with_old_cache_marks_stale_capped_at_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_path = Path(tmp) / "539.json"
            old_draws = _make_deterministic_539_draws(30)
            save_json_file(
                data_path,
                {"historical_draws": old_draws, "prediction_history": []},
            )
            ev = Lottery539Evaluator(data_path=data_path)
            with patch(
                "targets.lottery_539.fetch_taiwan_539_draws",
                return_value=(
                    [],
                    {
                        "source": "https://api.taiwanlottery.com/TLCAPIWeB/Lottery/Daily539Result",
                        "fetched_count": 0,
                        "error": "2026-12: HTTP 403: Forbidden",
                        "live_fetch_failed": True,
                    },
                ),
            ):
                out = ev.run(target_date="2026-12-11", save=False)
            self.assertEqual(out["data_status"], DATA_STATUS_STALE)
            self.assertLessEqual(out["confidence_stars"], 2)
            self.assertTrue(out["fetch_status"]["live_fetch_failed"])
            self.assertTrue(out["fetch_status"]["is_stale"])
            self.assertIn("stale", out["confidence_reason"])

    def test_mlb_offseason_detection(self) -> None:
        self.assertTrue(is_mlb_offseason("2026-12-10"))
        self.assertTrue(is_mlb_offseason("2027-01-15"))
        self.assertTrue(is_mlb_offseason("2026-02-01"))
        self.assertFalse(is_mlb_offseason("2026-07-10"))
        self.assertFalse(is_mlb_offseason("2026-04-01"))

    def test_mlb_offseason_fetch_reports_season_status(self) -> None:
        ev = MLBEvaluator(data_path=Path("/tmp/nope-mlb.json"))
        with patch(
            "targets.mlb.fetch_json_url",
            return_value=({"dates": []}, None),
        ):
            games, meta = ev.fetch_live_games("2026-12-10")
        self.assertEqual(games, [])
        self.assertEqual(meta.get("season_status"), "休季")
        self.assertIn("休季", meta.get("error", ""))

    def test_nhl_unconfirmed_goalie_counts_as_present_with_fallback_source(self) -> None:
        ev = NHLEvaluator(data_path=Path("/tmp/nope-nhl.json"))
        game = {
            "goalie_confirmed": False,
            "home_goalie_sv_pct": 0.915,
            "away_goalie_sv_pct": 0.910,
            "home_goalie_gaa": 2.50,
            "away_goalie_gaa": 2.65,
            "home_gf_per_game": 3.20,
            "home_ga_per_game": 2.75,
            "away_gf_per_game": 3.10,
            "away_ga_per_game": 2.80,
            "home_win_pct": 0.60,
            "away_win_pct": 0.58,
            "home_recent_10_pts_pct": 0.55,
            "away_recent_10_pts_pct": 0.50,
            "home_rest_days": 2,
            "away_rest_days": 1,
            "home_is_b2b": False,
            "away_is_b2b": False,
        }
        _, features, present, _, notes = ev.score_game_features(game)
        self.assertIn("starting_goalies", present)
        self.assertEqual(features["starting_goalies"]["goalie_source"], "most_started_fallback")
        self.assertTrue(any("未確認" in n for n in notes))

    def test_render_skips_insufficient_games_and_labels_offseason(self) -> None:
        datasets = {
            "539": None,
            "mlb": {
                "target_date": "2026-12-10",
                "updated_at_taipei": "2026-12-10T23:00:00+08:00",
                "data_status": "insufficient_data",
                "confidence_stars": 1,
                "stars_label": "★☆☆☆☆",
                "confidence_reason": "MLB 休季中（11–2 月無例行賽）",
                "missing_fields": ["schedule_games"],
                "recommendation": "建議跳過",
                "season_status": "休季",
                "predictions": [],
            },
            "nba": {
                "target_date": "2026-12-10",
                "updated_at_taipei": "2026-12-10T23:00:00+08:00",
                "data_status": "ok",
                "confidence_stars": 2,
                "stars_label": "★★☆☆☆",
                "confidence_reason": "ok",
                "missing_fields": [],
                "recommendation": "謹慎參考",
                "evaluation_summary": {"winner_accuracy": 1.0, "correct_picks": 2, "total_evaluated": 2, "brier_score": 0.1998},
                "predictions": [
                    {
                        "game_id": "nba-ok",
                        "game_date": "2026-12-10",
                        "away_team": "A",
                        "home_team": "B",
                        "predicted_winner": "home",
                        "predicted_team": "B",
                        "predicted_win_probability": 0.6,
                        "market_reference": {"model_edge": 0.01},
                        "expected_score_ref": {"home_points_ref": 110.0, "away_points_ref": 105.0},
                        "data_status": "ok",
                        "confidence_stars": 2,
                        "stars_label": "★★☆☆☆",
                        "confidence_reason": "ok",
                        "missing_fields": [],
                        "recommendation": "謹慎參考",
                    },
                    {
                        "game_id": "nba-skipped",
                        "game_date": "2026-12-10",
                        "away_team": "C",
                        "home_team": "D",
                        "predicted_winner": None,
                        "predicted_team": None,
                        "predicted_win_probability": 0.6,
                        "market_reference": {},
                        "expected_score_ref": {},
                        "data_status": "insufficient_data",
                        "confidence_stars": 1,
                        "stars_label": "★☆☆☆☆",
                        "confidence_reason": "資料不足",
                        "missing_fields": ["starting_pitchers"],
                        "recommendation": "建議跳過",
                    },
                ],
                "history": [],
            },
            "nhl": None,
        }
        payload = render_report.build_today_payload(datasets)
        self.assertEqual(len(payload["targets"]["nba"]["predictions"]), 1)
        self.assertEqual(payload["targets"]["nba"]["skipped_count"], 1)
        md = render_report.build_markdown_summary(datasets)
        self.assertIn("MLB 休季中", md)
        self.assertIn("未推送", md)
        self.assertIn("樣本過小，僅供參考", md)
        self.assertNotIn("nba-skipped", md)


class TestFetchJsonUrlGzip(unittest.TestCase):
    def test_gzip_response_is_decompressed(self) -> None:
        import gzip as _gzip
        import io

        body = _gzip.compress(b'{"games": [{"id": 1}]}')

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return body

            def info(self):
                return {"Content-Encoding": "gzip"}

        with patch("targets.common.urllib.request.urlopen", return_value=_FakeResp()):
            data, err = fetch_json_url("https://example.invalid/x", timeout=5.0)
        self.assertIsNone(err)
        self.assertEqual(data, {"games": [{"id": 1}]})

    def test_partial_incomplete_read_body_is_accepted_when_valid_json(self) -> None:
        import http.client

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                raise http.client.IncompleteRead(b'{"games": []}', 0)

            def info(self):
                return {}

        with patch("targets.common.urllib.request.urlopen", return_value=_FakeResp()):
            data, err = fetch_json_url("https://example.invalid/x", timeout=5.0)
        self.assertIsNone(err)
        self.assertEqual(data, {"games": []})
