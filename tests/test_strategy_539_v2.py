"""策略 v2 單元測試：分類/遺漏/過濾放寬/旋轉確定性/損益/週日。"""
import random
import unittest

from targets.strategy_539_v2 import (
    backtest_v2, ball_stats, classify_ball, conformity_score, generate_v2_tickets,
    is_sunday, select_core_pool, settle_tickets, ticket_structure, update_v2_ledger,
)


def make_draws(count=200, seed=7):
    rng = random.Random(seed)
    return [{"period": str(115000100 + i), "draw_date": "2026-01-01",
             "numbers": sorted(rng.sample(range(1, 40), 5))} for i in range(count)]


class TestClassify(unittest.TestCase):
    def test_hot_warm_cold_thresholds(self):
        self.assertEqual(classify_ball(6, 12, 20)[0], "hot")
        self.assertEqual(classify_ball(3, 6, 13)[0], "warm")  # 接近理論均值
        self.assertEqual(classify_ball(0, 2, 6)[0], "cold")

    def test_omission_and_rebound(self):
        draws = make_draws(120)
        # 人工讓 39 號連續 30 期未開
        for d in draws[-30:]:
            if 39 in d["numbers"]:
                d["numbers"] = sorted(set(d["numbers"]) - {39} | {1})
        stats = ball_stats(draws)
        self.assertGreaterEqual(stats[39]["current_omission"], 30)
        self.assertEqual(stats[39]["class"], "cold")
        self.assertTrue(stats[39]["is_rebound_cold"])


class TestPoolAndTickets(unittest.TestCase):
    def test_pool_quota_and_determinism(self):
        draws = make_draws()
        stats = ball_stats(draws)
        pool1, pool2 = select_core_pool(stats), select_core_pool(stats)
        self.assertEqual(pool1, pool2)
        self.assertEqual(len(pool1), 8)
        gen1, gen2 = generate_v2_tickets(draws), generate_v2_tickets(draws)
        self.assertEqual(gen1["tickets"], gen2["tickets"])  # deterministic
        self.assertEqual(len(gen1["tickets"]), 5)
        for t in gen1["tickets"]:
            self.assertEqual(len(set(t["numbers"])), 5)
            self.assertTrue(set(t["numbers"]) <= set(gen1["core_pool"]))

    def test_conformity_full_marks_and_not_probability(self):
        meta = {"hot": 2, "warm": 2, "cold": 1, "odd_even": "3:2",
                "big_small": "3:2", "sum": 100}
        self.assertEqual(conformity_score(meta), 100.0)
        bad = {"hot": 5, "warm": 0, "cold": 0, "odd_even": "5:0",
               "big_small": "0:5", "sum": 160}
        self.assertLess(conformity_score(bad), 30.0)

    def test_structure_counts(self):
        draws = make_draws()
        stats = ball_stats(draws)
        meta = ticket_structure(tuple(generate_v2_tickets(draws)["core_pool"][:5]), stats)
        self.assertEqual(meta["hot"] + meta["warm"] + meta["cold"], 5)


class TestLedgerAndBacktest(unittest.TestCase):
    def test_settle_payout_math(self):
        tickets = [{"ticket_index": 1, "numbers": [1, 2, 3, 4, 5]},
                   {"ticket_index": 2, "numbers": [1, 2, 6, 7, 8]}]
        actual = {"period": "115000300", "draw_date": "2026-12-12",
                  "numbers": [1, 2, 3, 9, 10]}
        r = settle_tickets(tickets, actual)
        self.assertEqual(r["payout_twd"], 300 + 50)  # 參獎 + 肆獎
        self.assertEqual(r["stake_twd"], 250)
        self.assertEqual(r["net_twd"], 100)

    def test_ledger_cumulative_and_sunday(self):
        self.assertTrue(is_sunday("2026-12-13"))   # 2026-12-13 週日
        self.assertFalse(is_sunday("2026-12-12"))  # 週六
        draws = make_draws(110)
        tickets = generate_v2_tickets(draws)["tickets"]
        hist, summary = update_v2_ledger([], draws, tickets, run_date="2026-12-13")
        self.assertEqual(hist, [])  # 週日不新增、不計投入
        hist, summary = update_v2_ledger([], draws, tickets, run_date="2026-12-12")
        self.assertEqual(summary["pending_draws"], 1)
        nxt = {"period": str(int(draws[-1]["period"]) + 1),
               "draw_date": "2026-12-14", "numbers": tickets[0]["numbers"]}
        hist, summary = update_v2_ledger(hist, draws + [nxt], [], run_date="2026-12-14")
        self.assertEqual(summary["settled_draws"], 1)
        self.assertEqual(summary["cumulative_stake_twd"], 250)
        self.assertGreaterEqual(summary["cumulative_payout_twd"], 8000000)

    def test_backtest_no_lookahead_shape(self):
        draws = make_draws(150)
        bt = backtest_v2(draws, min_history=100)
        self.assertEqual(bt["evaluated_draws"], 50)
        self.assertEqual(bt["total_stake_twd"], 50 * 250)
        self.assertIsNotNone(bt["return_rate"])


if __name__ == "__main__":
    unittest.main()


class TestVariantsAndAudit(unittest.TestCase):
    def test_variants_produce_five_tickets(self):
        from targets.strategy_539_variants import VARIANTS, backtest_variant
        draws = make_draws()
        for name, fn in VARIANTS.items():
            gen = fn(draws)
            self.assertEqual(len(gen["tickets"]), 5, name)
            bt = backtest_variant(draws, fn)
            self.assertEqual(bt["evaluated_draws"], 100, name)
            self.assertIsNotNone(bt["best_of_5_ge_2_wilson95"], name)

    def test_randomness_audit(self):
        from targets.strategy_539_variants import randomness_audit, _gammaincc
        audit = randomness_audit(make_draws())
        self.assertEqual(audit["df"], 38)
        self.assertTrue(0.0 <= audit["chi_square_p_value"] <= 1.0)
        self.assertLessEqual(audit["shannon_entropy_bits"], audit["max_entropy_bits"])
        # 卡方 df=38 臨界值 53.38 (p=0.05) 驗證不完全伽瑪實作
        self.assertAlmostEqual(_gammaincc(19, 53.38 / 2), 0.05, places=2)
