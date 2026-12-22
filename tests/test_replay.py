"""模擬交易對回測（scripts/paper_replay.py）的比對檢查，用假資料，不連網。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import paper_lib as P  # noqa: E402
import paper_replay as R  # noqa: E402
import paper_trade as T  # noqa: E402
from test_paper import D1, D2, ETF, FUT_DAY, row  # noqa: E402


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self._saved = (P.etf_bars, P.tx_sessions, P.foreign_oi, P.us_closes)
        P.etf_bars = lambda code, start: ETF[code]
        P.tx_sessions = lambda start: (FUT_DAY, {})
        P.foreign_oi = lambda start: {}
        P.us_closes = lambda sym, start: {}
        self.log = [row(D1, "hold", "1"), row(D2, "hold", "1"), row(D1, "ma20", "0"), row(D2, "ma20", "0"),
                    row(D1, "overnight", "1"), row(D2, "sox_follow", "0")]
        T.fill(self.log)
        T.finalize(self.log)

    def tearDown(self):
        P.etf_bars, P.tx_sessions, P.foreign_oi, P.us_closes = self._saved

    def test_paper_matches_backtest(self):
        etf = R.replay_etf([r for r in self.log if r["strategy"] in T.ETF_KEYS], "2026-01-01")
        fut = R.replay_fut([r for r in self.log if r["strategy"] in T.FUT_KEYS], "2026-01-01")
        for x in etf + fut:
            self.assertTrue(x["ok"], x)
        d2 = next(x for x in etf if x["date"] == D2 and x["strategy"] == "hold")
        self.assertIn("diff_pct", d2)          # 第二天起連損益一起比
        d1 = next(x for x in etf if x["date"] == D1 and x["strategy"] == "hold")
        self.assertNotIn("diff_pct", d1)       # 第一天只比部位

    def test_wrong_position_is_flagged(self):
        bad = dict(self.log[3], position="1")  # 12/22 ma20 記成拿著，但規則是空手
        x = R.replay_etf([self.log[2], bad], "2026-01-01")[1]
        self.assertIs(x["ok"], False)
        self.assertEqual(x["note"], "部位不一樣")

    def test_wrong_pnl_is_flagged(self):
        r = {"date": D2, "strategy": "hold", "position": "1", "net_pct": "0.5"}
        self.assertIs(R.compare(r, 1, 0.45, False)["ok"], False)
        self.assertIs(R.compare(r, 1, 0.49, False)["ok"], True)
        self.assertIsNone(R.compare(r, None, None, False)["ok"])   # 回測資料還沒出來：等，不算錯


if __name__ == "__main__":
    unittest.main()
