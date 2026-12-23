"""我的持股（scripts/holdings.py）的計算，用假資料，不連網。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import holdings as H  # noqa: E402


class HoldingsTest(unittest.TestCase):
    def test_reach_odds_history(self):
        closes = [10, 11, 12, 10, 10, 10] * 50       # 每 6 天就有一次漲 20%
        o = H.reach_odds(closes, 20.0, 0.05)
        self.assertGreater(o[0]["history_pct"], 0)
        self.assertEqual(H.reach_odds([10.0] * 300, 20.0, 0.0)[0]["history_pct"], 0.0)

    def test_random_walk_bigger_with_time(self):
        o = H.reach_odds([10.0 + (i % 3) * 0.1 for i in range(400)], 30.0, 0.02)
        rw = [x["random_walk_pct"] for x in o]
        self.assertEqual(rw, sorted(rw))
        self.assertLess(rw[0], 5)

    def test_kd_range(self):
        rows = [{"high": 10 + i % 5, "low": 8 + i % 5, "close": 9 + i % 5} for i in range(40)]
        for k, d in H.kd(rows):
            self.assertTrue(0 <= k <= 100 and 0 <= d <= 100)

    def test_alerts_use_cost_and_ma(self):
        x = {"tech": {"close": 28.7, "ma": {60: 29.75}, "support": [28.55], "resistance": [29.4], "kd_cross": ""},
             "vs_cost": {"cost": 54}, "flows": {"外資_streak": -3}}
        a = {r["name"]: r["triggered"] for r in H.alerts(x)}
        self.assertFalse(a["回到買價"])
        self.assertTrue(a["季線"])
        self.assertTrue(a["外資連賣"])
        self.assertFalse(a["跌破支撐"])

    def test_tick(self):
        self.assertEqual(H.tick(28.7), 0.05)
        self.assertEqual(H.tick(155), 0.5)


if __name__ == "__main__":
    unittest.main()
