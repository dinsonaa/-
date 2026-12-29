"""月營收模擬股票的價差取樣（整股、零股；假資料，不連網）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))


class CostSamplerTest(unittest.TestCase):
    def test_half_spread_and_rows(self):
        import predict_live as PL
        self.assertAlmostEqual(PL.half_spread({"bids": [{"price": 99.9}], "asks": [{"price": 100.1}]}), 0.1)
        self.assertIsNone(PL.half_spread({"bids": [], "asks": [{"price": 1}]}))
        self.assertIsNone(PL.half_spread({"bids": [{"price": 10}], "asks": [{"price": 10}]}))
        c = PL.CostSampler([("0050", "元大台灣50")])
        c.samples = {("0050", "零股"): [("09:10", 0.2), ("13:20", 0.4), ("13:25", 0.6)]}
        rows = {r["window"]: r for r in c.rows("2026-12-29")}
        self.assertEqual(rows["全天"]["median_half_spread_pct"], 0.4)
        self.assertEqual(rows["13:00-13:30"]["samples"], 2)
        self.assertEqual(rows["全天"]["lot"], "零股")



if __name__ == "__main__":
    unittest.main()
