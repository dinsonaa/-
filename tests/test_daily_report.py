"""每日量化報告（daily_report.py）：成本、模擬進出場、不偷看未來、鎖定與對答案、報告欄位（假日 K，不連網）。"""
import contextlib
import datetime as dt
import io
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import daily_report as D  # noqa: E402


def bars(n=260, seed=1, end=dt.date(2026, 12, 31), drift=0.0005):
    rng, p, out, d = random.Random(seed), 100.0, [], end
    days = []
    while len(days) < n:
        if D.cal.is_trading_day(d):
            days.append(d)
        d -= dt.timedelta(days=1)
    for d in reversed(days):
        o = p * (1 + rng.gauss(0, .005))
        c = o * (1 + rng.gauss(drift, .015))
        out.append({"date": d.isoformat(), "open": round(o, 1), "close": round(c, 1), "high": round(max(o, c) * 1.006, 1),
                    "low": round(min(o, c) * .994, 1), "volume": int(1e6 * (1 + rng.random()))})
        p = c
    return out


def day(o, h, lo, c, d="2027-01-04"):
    return {"date": d, "open": o, "high": h, "low": lo, "close": c, "volume": 1}


class CostTest(unittest.TestCase):
    def test_flat_trade_loses_the_round_trip(self):
        self.assertAlmostEqual(D.net_return(100, 100), -D.round_trip_cost(), places=4)
        self.assertLess(D.net_return(100, 100.5), 0)     # 漲 0.5% 不夠付來回成本
        self.assertGreater(D.net_return(100, 101), 0)


class SimulateTest(unittest.TestCase):
    PLAN = {"max_entry": 103, "stop": 95, "take": 110}

    def test_not_filled(self):
        self.assertEqual(D.simulate(self.PLAN, [day(104, 120, 104, 118)])["status"], "未成交")
        self.assertEqual(D.simulate(self.PLAN, [day(95, 96, 90, 92)])["status"], "未成交")
        self.assertIsNone(D.simulate(self.PLAN, []))

    def test_both_touched_counts_as_stop(self):
        r = D.simulate(self.PLAN, [day(100, 111, 94, 105)])
        self.assertEqual((r["status"], r["exit"]), ("停損", 95))

    def test_gap_through_stop_exits_at_open(self):
        """隔夜跳空跌破停損：用開盤價出場（比停損價更差），不能假裝賣在停損價。"""
        r = D.simulate(self.PLAN, [day(100, 101, 99, 100), day(90, 92, 88, 91, "2027-01-05")])
        self.assertEqual((r["exit"], r["days"]), (90, 2))

    def test_take_and_timeout(self):
        self.assertEqual(D.simulate(self.PLAN, [day(100, 110, 99, 108)])["status"], "停利")
        flat = [day(100, 101, 99, 100.5, f"2027-01-{i:02d}") for i in range(4, 4 + D.HOLD)]
        self.assertIsNone(D.simulate(self.PLAN, flat[:-1]))      # 還沒到期：不下結論
        self.assertEqual(D.simulate(self.PLAN, flat)["status"], "到期出場")


class IndicatorTest(unittest.TestCase):
    def test_no_look_ahead(self):
        """每一天的指標只用當天以前的資料：把後面的日子拿掉，前面算出來要一模一樣。"""
        rows = bars(120)
        full, cut = D.series_indicators(rows), D.series_indicators(rows[:90])
        self.assertEqual(full[:90], cut)

    def test_signal_range(self):
        for x in D.series_indicators(bars(200, seed=3)):
            s, why = D.signal(x)
            self.assertLessEqual(abs(s), 7)
            self.assertLessEqual(abs(s), len(why))
        self.assertEqual([D.direction(s) for s in (3, 2, 0, -2, -3)], ["偏多", "中性", "中性", "中性", "偏空"])

    def test_backtest_window_and_enough_rule(self):
        """「看得出有賺」要同時滿足：至少 20 筆、平均扣掉 2 個標準誤還是正的。"""
        self.assertEqual((D.MIN_TRADES, D.SE_K), (20, 2))
        seen = 0
        for seed in range(8):
            rows = bars(300, seed=seed)
            b = D.backtest(rows, D.series_indicators(rows), .5)
            self.assertEqual(b["days"], D.BT_DAYS - 1)
            if b["trades"] > 1:
                seen += 1
                self.assertEqual(b["enough"], b["trades"] >= 20 and b["avg_low_pct"] > 0)
        self.assertGreater(seen, 0)

    def test_trim_today(self):
        rows = [day(1, 1, 1, 1, "2026-12-31"), day(1, 1, 1, 1, "2027-01-04")]
        for hh, n in ((10, 1), (14, 2), (7, 2)):
            with mock.patch.object(D, "now", lambda h=hh: dt.datetime(2027, 1, 4, h, 0, tzinfo=D.R.TPE)):
                self.assertEqual(len(D.trim_today(rows)), n, hh)


class ReportTest(unittest.TestCase):
    """整份報告跑一次：寫到暫存資料夾。"""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.rows = {str(1000 + i): bars(seed=i) for i in range(12)}
        self.clock = dt.datetime(2026, 12, 31, 15, 45, tzinfo=D.R.TPE)
        self.put("picks.json", {"picks": [{"symbol": str(1000 + i), "name": f"股{i}"} for i in range(5)],
                                "candidates": [{"symbol": str(1003 + i), "name": f"股{3 + i}"} for i in range(9)]})
        tx = self.rows["1000"]
        self.put("taiex.csv", "date,close\n" + "\n".join(f"{r['date']},{r['close'] * 300:.2f}" for r in tx[-120:]))
        for p in (mock.patch.object(D, "DATA", self.d), mock.patch.object(D, "OUT", self.d / "report"),
                  mock.patch.object(D, "now", lambda: self.clock), mock.patch.object(D, "cnyes_world_news", lambda: []),
                  mock.patch.object(D.R, "candles", lambda s: self.rows[s]), mock.patch.object(D, "errors", []),
                  mock.patch.object(D.R, "errors", []), mock.patch.object(D.cal, "closed_days", lambda: {"2027-01-01": "元旦"})):
            p.start()
            self.addCleanup(p.stop)

    def put(self, name, obj):
        (self.d / name).write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def run_main(self):
        with contextlib.redirect_stdout(io.StringIO()):
            D.main()
        rd = lambda n: json.loads((self.d / "report" / n).read_text(encoding="utf-8"))  # noqa: E731
        return rd("latest.json"), rd("log.json")

    def test_shape_and_targets(self):
        out, log = self.run_main()
        self.assertLessEqual({"generated_at", "overall", "A", "B", "stocks", "H", "I", "costs", "rules", "errors"}, set(out))
        self.assertEqual(out["errors"], [])
        self.assertIn(out["overall"]["level"], ("go", "wait"))
        self.assertEqual([s["symbol"] for s in out["stocks"]], [str(1000 + i) for i in range(10)])   # 10 檔、不重複
        self.assertEqual({e["target_date"] for e in log}, {"2027-01-04"})                          # 跳過元旦和週末
        self.assertTrue(out["B"]["ok"])

    def test_locked_after_open_then_answered(self):
        """目標日 09:00 開盤後不能再改預測；收盤後才對答案。"""
        _, log0 = self.run_main()
        made = {e["symbol"]: (e["made_at"], e["score"]) for e in log0}
        self.clock = dt.datetime(2027, 1, 4, 9, 30, tzinfo=D.R.TPE)
        _, log1 = self.run_main()
        self.assertEqual({e["symbol"]: (e["made_at"], e["score"]) for e in log1}, made)
        self.assertFalse(any("actual_close" in e for e in log1))
        for s, r in self.rows.items():
            self.rows[s] = r + [day(r[-1]["close"], r[-1]["close"] * 1.02, r[-1]["close"] * .99, r[-1]["close"] * 1.01)]
        self.clock = dt.datetime(2027, 1, 4, 15, 45, tzinfo=D.R.TPE)
        out, log2 = self.run_main()
        old = [e for e in log2 if e["data_date"] == "2026-12-31"]
        self.assertEqual(len(old), 10)
        for e in old:
            self.assertAlmostEqual(e["actual_pct"], 1.0, places=1)
            self.assertEqual(e["hit"], None if e["direction"] == "中性" else e["direction"] == "偏多")
        self.assertEqual(out["I"]["live"]["predictions"], 10)
        self.assertEqual(out["H"]["date"], "2027-01-04")

    def test_missing_index_is_said_not_guessed(self):
        self.put("taiex.csv", "date,close\n2026-12-31,38000")
        out, _ = self.run_main()
        self.assertEqual((out["B"]["ok"], out["B"]["verdict"]), (False, "資料不足"))

    def test_short_history_means_wait(self):
        self.rows["1000"] = self.rows["1000"][-50:]
        out, _ = self.run_main()
        s = out["stocks"][0]
        self.assertEqual((s["ok"], s["decision"]), (False, "觀望"))


if __name__ == "__main__":
    unittest.main()
