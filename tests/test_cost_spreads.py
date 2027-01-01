"""買賣價差紀錄（scripts/record_spreads.py）：取樣、各時段統計、附加存檔（假資料，不連網）。"""
import csv
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import record_spreads as RS  # noqa: E402


def quote(bid, ask, last=100.0, day="2027-01-04"):
    return {"bids": [{"price": bid}], "asks": [{"price": ask}], "lastPrice": last, "name": "測試", "date": day}


class SamplingTest(unittest.TestCase):
    def test_half_spread(self):
        self.assertAlmostEqual(RS.half_spread(quote(99.9, 100.1)), 0.1)
        self.assertIsNone(RS.half_spread({"bids": [], "asks": [{"price": 1}]}))
        self.assertIsNone(RS.half_spread(quote(10, 10)))
        self.assertIsNone(RS.half_spread(None))

    def test_cost_rows(self):
        c = RS.CostSampler([("0050", "元大台灣50")])
        c.samples = {("0050", "零股"): [("09:10", 0.2), ("13:20", 0.4), ("13:25", 0.6)]}
        rows = {r["window"]: r for r in c.rows("2026-12-29")}
        self.assertEqual(rows["全天"]["median_half_spread_pct"], 0.4)
        self.assertEqual(rows["13:00-13:30"]["samples"], 2)
        self.assertEqual(rows["全天"]["lot"], "零股")

    def test_pick_rows(self):
        p = RS.Pick("2330", "台積電")
        p.price = 2000
        p.spreads = [("09:01", 0.1), ("09:04", 0.3), ("09:20", 0.5), ("11:00", 0.1)]
        rows = {r["window"]: r for r in RS.pick_rows([p, RS.Pick("9999", "沒報價")], "2027-01-04")}
        self.assertEqual({k: v["samples"] for k, v in rows.items()}, {"09:00-09:05": 2, "09:00-09:30": 3, "全天": 4})
        self.assertEqual(rows["09:00-09:05"]["median_half_spread_pct"], 0.2)
        self.assertEqual(rows["全天"]["tick_half_pct"], 0.125)      # 2000 元一跳 5 元，半跳 0.125%
        self.assertEqual(rows["全天"]["assumed_slip_pct"], 0.125)   # 比 0.1% 大就用半跳

    def test_same_columns_as_old_files(self):
        """欄位和以前存的檔一樣，新舊紀錄才接得起來。"""
        for p, fields in ((RS.SPREADS, RS.SPREAD_FIELDS), (RS.COST_SPREADS, RS.COST_FIELDS)):
            with p.open(encoding="utf-8") as f:
                self.assertEqual(next(csv.reader(f)), fields, p.name)


class DayTest(unittest.TestCase):
    """用假時鐘跑一整天：13:25 停、兩個檔各附加一次、中間一次壞資料不會讓整天白費。"""

    def run_day(self, start, env=None, day="2027-01-04"):
        clock = [start]

        def sleep(s):
            clock[0] += dt.timedelta(seconds=max(s, 1))
        n = [0]

        def get(path):
            n[0] += 1
            clock[0] += dt.timedelta(seconds=30)   # 每次報價假裝花 30 秒，整天跑得快一點
            if n[0] == 50:
                raise ValueError("壞資料")
            return quote(99.9, 100.1, day=day)
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "spreads.csv", Path(d) / "cost_spreads.csv"
            a.write_text(",".join(RS.SPREAD_FIELDS) + "\n", encoding="utf-8")
            with mock.patch.object(RS, "now", lambda: clock[0]), mock.patch.object(RS.time, "sleep", sleep), \
                    mock.patch.object(RS.time, "time", lambda: clock[0].timestamp()), mock.patch.object(RS, "get", get), \
                    mock.patch.object(RS, "log", lambda m: None), mock.patch.object(RS, "SPREADS", a), \
                    mock.patch.object(RS, "COST_SPREADS", b), mock.patch.object(RS.cal, "is_trading_day", lambda x: True), \
                    mock.patch.object(RS, "load_symbols", lambda: [("2330", "台積電"), ("2454", "")]), \
                    mock.patch.object(RS, "cost_symbols", lambda: [("0050", "元大台灣50")]), \
                    mock.patch.dict(RS.os.environ, env or {}, clear=False):
                RS.main()
            read = lambda p: list(csv.DictReader(p.open(encoding="utf-8"))) if p.exists() else []
            return clock[0], read(a), read(b)

    def test_full_day(self):
        end, a, b = self.run_day(dt.datetime(2027, 1, 4, 8, 59, tzinfo=RS.TPE))
        self.assertLess(end, dt.datetime(2027, 1, 4, 13, 30, tzinfo=RS.TPE))
        self.assertEqual({r["symbol"] for r in a}, {"2330", "2454"})
        self.assertEqual({r["name"] for r in a if r["symbol"] == "2454"}, {"測試"})
        self.assertEqual({r["lot"] for r in b}, {"整股", "零股"})
        self.assertEqual({r["date"] for r in a + b}, {"2027-01-04"})

    def test_not_open_or_too_late_or_test_run(self):
        t = dt.datetime(2027, 1, 4, 9, 30, tzinfo=RS.TPE)
        self.assertEqual(self.run_day(t, day="2026-12-31")[1:], ([], []))            # 報價不是今天
        self.assertEqual(self.run_day(t.replace(hour=14))[1:], ([], []))              # 已收盤
        self.assertEqual(self.run_day(t, env={"FORCE_MINUTES": "3"})[1:], ([], []))   # 測試不存檔


if __name__ == "__main__":
    unittest.main()
