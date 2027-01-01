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

    def test_position_lots_and_dividends(self):
        h = {"lots": [{"date": "2025-03-14", "shares": 20, "price": 121.25}, {"date": "2025-05-13", "shares": 30, "price": 129.5},
                      {"date": "2025-10-07", "shares": 50, "price": 159.5}]}
        divs = [{"ex_date": "2025-06-30", "cash": 4.2047}, {"ex_date": "2026-06-18", "cash": 7.2778},
                {"ex_date": "2027-06-18", "cash": 9.0}]
        x = H.position(h, 155.0, "2026-12-24", divs, False)
        self.assertEqual(x["shares"], 100)
        self.assertEqual([d["shares"] for d in x["dividends_detail"]], [50, 100])   # 6/30 只有 10/07 以前買的領到；還沒到的不算
        self.assertEqual(x["dividends_ntd"], round(50 * 4.2047) + round(100 * 7.2778))
        self.assertEqual(x["value_ntd"], 15500)
        self.assertEqual(x["pnl_ntd"], x["value_ntd"] - x["sell_cost_ntd"] + x["dividends_ntd"] - x["cost_ntd"])
        self.assertIsNone(H.position({}, 10.0, "2026-12-24", [], False))

    def test_totals_skip_missing_shares(self):
        a = {"symbol": "8462", "name": "柏文", "position": {"cost_ntd": 100, "value_ntd": 120, "sell_cost_ntd": 1, "dividends_ntd": 5, "pnl_ntd": 24}}
        b = {"symbol": "2353", "name": "宏碁", "position": None}
        t = H.totals([a, b])
        self.assertEqual(t["pnl_ntd"], 24)
        self.assertEqual(t["missing"], ["宏碁 2353"])
        self.assertIn("沒算進去", t["note"])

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

    def test_price_follows_tick(self):
        self.assertEqual(H.rp(28.73, 28.7), 28.75)
        self.assertEqual(H.rp(155.2, 155), 155.0)
        self.assertEqual(H.rp(90.93, 90.9, etf=True), 90.95)


if __name__ == "__main__":
    unittest.main()


class VerifyTest(unittest.TestCase):
    def bars(self, closes):
        return [{"date": f"2020-01-{i:04d}", "adj_open": c, "adj_close": c, "raw_open": c, "raw_close": c,
                 "high": c * 1.01, "low": c * 0.99, "close": c} for i, c in enumerate(closes)]

    def test_verify_shapes_and_no_overlap(self):
        import math
        closes = [100 + 10 * math.sin(i / 7) for i in range(600)]
        v = H.verify(self.bars(closes))
        keys = {x["key"] for x in v}
        self.assertEqual(keys, set(H.VERIFY_LABELS))
        g = next(x for x in v if x["key"] == "kd_golden")
        h20 = next(r for r in g["horizons"] if r["days"] == 20)
        self.assertLessEqual(h20["n"], g["signals"])
        self.assertIn("verdict", h20)

    def test_few_signals_say_too_few(self):
        v = H.verify(self.bars([100.0 + (i % 2) * 0.01 for i in range(120)]))
        for x in v:
            for r in x["horizons"]:
                if r["n"] < H.MIN_SIGNALS:
                    self.assertIn("太少", r["verdict"])


class BreakevenTest(unittest.TestCase):
    def test_acer_breakeven(self):
        # 54 元買、領過 1.6＋1.7＋1.3＝4.6 元現金股利、股票證交稅 0.3%
        self.assertAlmostEqual(H.breakeven(54, 4.6, False), 49.70, places=2)

    def test_etf_tax_lower(self):
        self.assertLess(H.breakeven(88.7, 0, True), H.breakeven(88.7, 0, False))
        self.assertAlmostEqual(H.breakeven(88.7, 0, True), 89.04, places=2)

    def test_vs_cost_uses_dividends_after_buy_only(self):
        rows = [{"date": f"2026-01-{i:02d}", "close": 30.0} for i in range(1, 30)]
        divs = [{"cash": 1.6, "ex_date": "2024-06-20"}, {"cash": 1.0, "ex_date": "2024-01-10"}]
        v = H.vs_cost({"cost": 54, "since": "2024-05-30"}, rows, [30.0] * 29, 0.02, divs, False)
        self.assertEqual(v["cash_dividends_since_buy"], 1.6)
        self.assertEqual(v["need_pct"], round((54 / 30 - 1) * 100, 2))   # 舊欄位意思不變
        self.assertLess(v["need_pct_breakeven"], v["need_pct"])


class ProfitTest(unittest.TestCase):
    def test_multi_lot_profit(self):
        rows = [{"date": f"2026-12-{i:02d}", "close": 155.0} for i in range(1, 24)]
        divs = [{"cash": 4.2047, "ex_date": "2025-06-30"}, {"cash": 7.2778, "ex_date": "2026-06-18"},
                {"cash": 5.0, "ex_date": "2027-06-20"}]
        h = {"cost": 142.85, "since": "2025-03-14", "dividends_received": 9.3802, "dividends_as_of": "2026-12-24"}
        v = H.vs_cost(h, rows, [155.0] * 23, 0.016, divs[:2], False)
        self.assertAlmostEqual(v["breakeven"], 134.27, places=2)
        self.assertTrue(v["above_breakeven"])
        self.assertEqual(v["odds"], [])
        self.assertGreater(v["cushion_pct"], 0)
        self.assertLess(v["need_pct_breakeven"], 0)
        self.assertAlmostEqual(v["pnl_pct_with_dividends"], 14.43, places=1)
        later = H.vs_cost(h, rows, [155.0] * 23, 0.016, divs, False)   # 之後再除息：自動加上去，回本價再降
        self.assertAlmostEqual(later["cash_dividends_since_buy"], 14.3802, places=4)
        self.assertLess(later["breakeven"], v["breakeven"])
        a = {x["name"]: x["triggered"] for x in H.alerts({"tech": {"close": 155.0, "ma": {}}, "vs_cost": v})}
        self.assertIn("跌回回本價", a)
        self.assertFalse(a["跌回回本價"])
