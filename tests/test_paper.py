"""模擬交易每日紀錄（scripts/paper_trade.py）的算法檢查，用假資料，不連網。"""
import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import paper_lib as P  # noqa: E402
import paper_port as PP  # noqa: E402
import paper_trade as T  # noqa: E402


def bar(date, o, c, ratio=1.0):
    return {"date": date, "raw_open": o, "raw_close": c, "raw_high": max(o, c), "raw_low": min(o, c),
            "adj_open": o, "adj_close": c, "event_ratio": ratio, "spread": None}


def row(date, k, pos):
    return {"date": date, "strategy": k, "decided_at": f"{date}T07:40:00+08:00", "position": pos, "inputs": "",
            "status": "pending", "entry": "", "exit": "", "gross_pct": "", "cost_pct": "", "net_pct": ""}


D0, D1, D2 = "2026-12-18", "2026-12-21", "2026-12-22"
ETF = {"0050": [bar(D0, 89.5, 90.0), bar(D1, 91.5, 93.15), bar(D2, 94.0, 93.0)],
       "00878": [bar(D0, 27.5, 27.6), bar(D1, 27.93, 28.27), bar(D2, 28.3, 28.1)],
       "0056": [bar(D0, 45.0, 45.0), bar(D1, 45.47, 45.92), bar(D2, 46.0, 46.2)]}
FUT_DAY = {(D0, "202701"): {"date": D0, "contract": "202701", "open": 38600, "close": 38757, "volume": 9},
           (D1, "202701"): {"date": D1, "contract": "202701", "open": 39575, "close": 39873, "volume": 9},
           (D2, "202701"): {"date": D2, "contract": "202701", "open": 39900, "close": 39700, "volume": 9}}


class FillTest(unittest.TestCase):
    def setUp(self):
        self._saved = (P.etf_bars, P.tx_sessions, PP.load)
        P.etf_bars = lambda code, start: ETF[code]
        P.tx_sessions = lambda start: (FUT_DAY, {})
        PP.load = lambda start: {a: {b["date"]: b for b in bs} for a, bs in ETF.items()}
        self.log = [row(D1, "hold", "1"), row(D2, "hold", "1"), row(D1, "ma20", "0"), row(D2, "ma20", "0"),
                    row(D1, "overnight", "1"), row(D2, "overnight", "1"), row(D1, "sox_follow", "0"),
                    row(D1, "bh_00878", "00878"), row(D2, "bh_00878", "00878"),
                    row(D1, "dual_mom", "0056"), row(D2, "dual_mom", "0056")]
        T.fill(self.log)
        T.finalize(self.log)
        self.by = {(r["date"], r["strategy"]): r for r in self.log}

    def tearDown(self):
        P.etf_bars, P.tx_sessions, PP.load = self._saved

    def test_hold_pays_entry_cost_once(self):
        d1, d2 = self.by[(D1, "hold")], self.by[(D2, "hold")]
        self.assertAlmostEqual(float(d1["cost_pct"]), P.etf_cost_pct(91.5, "buy"), places=3)
        self.assertEqual(float(d2["cost_pct"]), 0.0)
        for k in ("bh_00878", "dual_mom"):
            self.assertGreater(float(self.by[(D1, k)]["cost_pct"]), 0)
            self.assertEqual(float(self.by[(D2, k)]["cost_pct"]), 0.0, k)

    def test_first_day_from_open_then_close_to_close(self):
        # 第一天從開盤價買進：週五收盤到週一開盤的跳空不算
        self.assertAlmostEqual(float(self.by[(D1, "hold")]["gross_pct"]), (93.15 / 91.5 - 1) * 100, places=3)
        # 之後拿著：收盤到收盤（跳空照算）
        self.assertAlmostEqual(float(self.by[(D2, "hold")]["gross_pct"]), (93.0 / 93.15 - 1) * 100, places=3)
        self.assertAlmostEqual(float(self.by[(D2, "bh_00878")]["gross_pct"]), (28.1 / 28.27 - 1) * 100, places=3)

    def test_status_done_after_fill(self):
        self.assertEqual(self.by[(D1, "hold")]["status"], "done")
        self.assertEqual(self.by[(D1, "overnight")]["status"], "done")      # 隔天開盤價有了
        self.assertEqual(self.by[(D2, "overnight")]["status"], "pending")   # 還沒有下一個交易日
        self.assertEqual(self.by[(D2, "overnight")]["net_pct"], "")

    def test_flat_rows_have_no_prices(self):
        for key in ((D1, "ma20"), (D1, "sox_follow")):
            self.assertEqual(self.by[key]["entry"], "", key)
            self.assertEqual(float(self.by[key]["net_pct"]), 0.0)

    def test_refill_does_not_charge_again(self):
        before = [dict(r) for r in self.log]
        T.fill(self.log)
        T.finalize(self.log)
        self.assertEqual(before, self.log)

    def test_summary_counts_done_only(self):
        s = T.summarize(self.log)["strategies"]
        self.assertEqual(s["hold"]["days"], 2)
        self.assertEqual(s["overnight"]["days"], 1)
        exp = (1 + float(self.by[(D1, "hold")]["net_pct"]) / 100) * (1 + float(self.by[(D2, "hold")]["net_pct"]) / 100)
        self.assertAlmostEqual(s["hold"]["total_pct"], round((exp - 1) * 100, 3), places=3)

    def test_old_pending_rows_migrate(self):
        old = row(D1, "hold", "1")
        old.update({"entry": "91.5", "exit": "93.15", "gross_pct": "1.8033", "cost_pct": "0.1971", "net_pct": "1.6026"})
        self.assertEqual(T.finalize([old]), 1)
        self.assertEqual(old["status"], "done")


class DualMomentumTest(unittest.TestCase):
    """每月第一個交易日拿半年（126 交易日、還原）報酬較高的那檔；兩檔都跌就換美債。"""

    def make(self, r50, r56):
        dates = [(dt.date(2026, 5, 1) + dt.timedelta(days=i)).isoformat() for i in range(200)]
        dates = [d for d in dates if dt.date.fromisoformat(d).weekday() < 5][:140]
        n = len(dates)
        data = {}
        for a, r in (("0050", r50), ("0056", r56), ("00679B", 0.0)):
            data[a] = {d: bar(d, 100 * (1 + r) ** (i / n), 100 * (1 + r) ** (i / n)) for i, d in enumerate(dates)}
        i = next(i for i in range(127, n) if dates[i][:7] != dates[i - 1][:7])
        return data, dates, i

    def test_picks_higher_six_month(self):
        data, dates, i = self.make(-0.10, 0.05)
        self.assertEqual(PP.target("dual_mom", data, dates, i), {"0056": 1.0})
        note = T.mom_note("dual_mom", data, dates[:i + 1], dates[i])
        self.assertIn("0050 -", note)
        self.assertIn("0056 +", note)

    def test_bonds_when_both_down(self):
        data, dates, i = self.make(-0.10, -0.05)
        self.assertEqual(PP.target("dual_mom", data, dates, i), {"00679B": 1.0})

    def test_no_switch_mid_month(self):
        data, dates, i = self.make(-0.10, 0.05)
        self.assertIsNone(PP.target("dual_mom", data, dates, i + 1))


if __name__ == "__main__":
    unittest.main()
