"""自動測試：跑 python -m unittest discover tests（GitHub 上每次推分支、開 PR 都會跑，見 .github/workflows/tests.yml）。"""
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import tw_rules  # noqa: E402


class TickTest(unittest.TestCase):
    def test_stock_ticks(self):
        cases = {5: 0.01, 9.99: 0.01, 10: 0.05, 49.95: 0.05, 50: 0.1, 99.9: 0.1, 100: 0.5, 499.5: 0.5,
                 500: 1.0, 999: 1.0, 1000: 5.0, 6760: 5.0}
        for p, t in cases.items():
            self.assertEqual(tw_rules.tick(p), t, p)

    def test_etf_ticks(self):
        self.assertEqual(tw_rules.tick(44.97, True), 0.01)
        self.assertEqual(tw_rules.tick(90, True), 0.05)

    def test_limits(self):
        # 華邦電 12/18：前一天 112.5，跌停 101.5
        up, dn = tw_rules.limit_prices(112.5)
        self.assertEqual(dn, 101.5)
        self.assertEqual(up, 123.5)
        self.assertEqual(tw_rules.limit_prices(1000)[1], 900)

    def test_round(self):
        self.assertEqual(tw_rules.round_tick(101.23, 0.5, "down"), 101.0)
        self.assertEqual(tw_rules.round_tick(101.23, 0.5, "up"), 101.5)


class SameTickEverywhere(unittest.TestCase):
    """Python 各處和即時 K 線頁的 JavaScript 用的是同一張升降單位表。"""

    PRICES = [1, 9.99, 10, 25, 49.99, 50, 75, 99.9, 100, 250, 499.5, 500, 750, 999, 1000, 2125, 6760]

    def test_python_modules(self):
        import predict_live
        import research
        for p in self.PRICES:
            for etf in (False, True):
                self.assertEqual(predict_live.tick_size(p, etf), tw_rules.tick(p, etf))
                self.assertEqual(research.tick(p, etf), tw_rules.tick(p, etf))

    @unittest.skipUnless(shutil.which("node"), "沒有 node")
    def test_live_html(self):
        html = (ROOT / "docs" / "live.html").read_text(encoding="utf-8")
        fn = re.search(r"function tickOf\(price, sym\) \{.*?\n  \}", html, re.S).group(0)
        js = fn + f"\nconsole.log(JSON.stringify({json.dumps(self.PRICES)}.map(p => [tickOf(p, '2330'), tickOf(p, '0050')])));"
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        for p, (s, e) in zip(self.PRICES, out):
            self.assertEqual(s, tw_rules.tick(p), p)
            self.assertEqual(e, tw_rules.tick(p, True), p)


class CalendarTest(unittest.TestCase):
    """休市日（docs/data/holidays.json，證交所公布）。"""

    def test_holidays(self):
        import datetime as dt
        import tw_calendar as cal
        D = dt.date
        self.assertFalse(cal.is_trading_day(D(2026, 12, 25)))          # 行憲紀念日
        self.assertFalse(cal.is_trading_day(D(2027, 1, 1)))
        self.assertTrue(cal.is_trading_day(D(2026, 12, 24)))
        self.assertEqual(cal.next_trading_day(D(2026, 12, 24)), D(2026, 12, 28))
        self.assertEqual(cal.next_trading_day(D(2027, 2, 1)), D(2027, 2, 11))   # 春節前後
        self.assertEqual(cal.settlement_day(2027, 1), D(2027, 1, 20))

    def test_parse_schedule(self):
        import tw_calendar as cal
        rows = [["2027-02-01", "農曆春節前最後交易日", "農曆春節前最後交易。\r\n2月2日及2月3日市場無交易，僅辦理結算交割作業。"],
                ["2027-01-04", "國曆新年開始交易日", "國曆新年開始交易。"], ["2027-01-01", "中華民國開國紀念日", "依規定放假1日。"]]
        closed, _ = cal.parse_schedule(rows, 2027)
        self.assertEqual(sorted(closed), ["2027-01-01", "2027-02-02", "2027-02-03"])


class BacktestCostTest(unittest.TestCase):
    def test_cost_uses_tick(self):
        import backtest_picks as B
        self.assertAlmostEqual(B.cost_for(6760), 0.00635, places=5)            # 大型股：0.1% 滑價
        self.assertAlmostEqual(B.cost_for(102.5), 0.00435 + 0.5 / 102.5, places=5)   # 一跳 0.5 元：來回多付 1 跳

    def test_gap_through_stop(self):
        import backtest_picks as B
        bar = lambda hm, o, h, l, c: {"hm": hm, "open": o, "high": h, "low": l, "close": c}  # noqa: E731
        days = {"2026-12-01": [bar("09:05", 100, 100, 99.5, 100), bar("09:06", 97, 97.5, 96.5, 97)]}
        r = B.simulate(days, 0.01, 0.01)
        self.assertEqual(r["sl_rate"], 1.0)
        self.assertAlmostEqual(r["avg_net"], -0.03 - B.cost_for(100), places=6)   # 用開盤 97 出場，不是停損價 99


class HealthTest(unittest.TestCase):
    def test_expected_trade_date(self):
        import datetime as dt
        import health
        tz = dt.timezone(dt.timedelta(hours=8))
        self.assertEqual(health.expected_trade_date(dt.datetime(2026, 12, 24, 17, 0, tzinfo=tz)), dt.date(2026, 12, 24))
        self.assertEqual(health.expected_trade_date(dt.datetime(2026, 12, 25, 20, 0, tzinfo=tz)), dt.date(2026, 12, 24))  # 休市
        self.assertEqual(health.expected_trade_date(dt.datetime(2026, 12, 28, 9, 0, tzinfo=tz)), dt.date(2026, 12, 24))

    def test_check_runs(self):
        import health
        h = health.check()
        self.assertIn("items", h)
        self.assertTrue(all("ok" in x for x in h["items"]))


class ValuationTest(unittest.TestCase):
    def test_scenarios_use_own_band_and_trailing_eps(self):
        import research as R
        v = {"self": {"pe": 20.0}, "own": {"p20": 15.0, "p50": 18.0, "p80": 22.0, "years": 3.0}, "stats": {}}
        sc = R.scenarios(240.0, {"eps_annualized": 99}, v)
        self.assertEqual(sc["cases"][0]["eps"], 12.0)           # 240 ÷ 20，不是年化 EPS
        self.assertEqual([c["value"] for c in sc["cases"]], [180.0, 216.0, 264.0])
        self.assertFalse(sc["too_wide"])


class NightSessionTest(unittest.TestCase):
    def test_compares_with_previous_day_session(self):
        """FinMind 記為 12/18 的夜盤是 12/17 晚上到 12/18 清晨，要跟 12/17 日盤比，不是 12/18 日盤。"""
        import fetch_data as fd
        rows = [{"date": "2026-12-17", "trading_session": "position", "contract_date": "202701", "close": 38529,
                 "settlement_price": 38510},
                {"date": "2026-12-18", "trading_session": "after_market", "contract_date": "202701", "close": 40075},
                {"date": "2026-12-18", "trading_session": "position", "contract_date": "202701", "close": 38757}]
        orig = fd.finmind
        fd.finmind = lambda *a, **k: rows
        try:
            ns = fd.night_session(None)
        finally:
            fd.finmind = orig
        self.assertEqual(ns["day_close"], 38529)
        self.assertEqual(str(ns["day_date"]), "2026-12-17")
        self.assertEqual(ns["next_day_close"], 38757)
        self.assertEqual(ns["day_settle"], 38510)   # 漲跌跟結算價比，和期交所、鉅亨一致


class UsQuoteLabelTest(unittest.TestCase):
    def test_intraday_not_called_close(self):
        import datetime as dt
        import fetch_data as fd
        tz = fd.TZ
        self.assertIn("盤中", fd.us_quote_label(dt.datetime(2026, 12, 19, 0, 42, tzinfo=tz)))
        self.assertEqual(fd.us_quote_label(dt.datetime(2026, 12, 19, 5, 10, tzinfo=tz)), "12/18 美股收盤")
        self.assertEqual(fd.us_quote_label(dt.datetime(2026, 12, 21, 8, 23, tzinfo=tz)), "12/18 美股收盤")   # 週一早上是週五收盤


class DailyAdjustTest(unittest.TestCase):
    def test_small_dividend_is_adjusted(self):
        """0.35% 的小額除息也要還原；沒有除息的日子不能被當成除息。"""
        import fetch_data as fd
        rows = [{"date": "2026-12-15", "open": 1000, "max": 1010, "min": 990, "close": 1000, "Trading_Volume": 1, "spread": 0},
                {"date": "2026-12-16", "open": 1000, "max": 1005, "min": 995, "close": 1000, "Trading_Volume": 1, "spread": 0},
                # 除息 3.5 元：參考價 996.5，收 1000 → 漲 3.5
                {"date": "2026-12-17", "open": 997, "max": 1002, "min": 996, "close": 1000, "Trading_Volume": 1, "spread": 3.5}]
        orig = fd.finmind
        fd.finmind = lambda *a, **k: rows
        try:
            bars, _ = fd.tw_daily("2330", {})
        finally:
            fd.finmind = orig
        self.assertAlmostEqual(bars[-1]["close"], 1000)
        self.assertAlmostEqual(bars[-2]["close"], 996.5, places=3)   # 除息前的價格等比例調低
        self.assertAlmostEqual(bars[0]["close"], 996.5, places=3)

    def test_no_event_no_adjust(self):
        import fetch_data as fd
        rows = [{"date": f"2026-12-1{i}", "open": 50, "max": 51, "min": 49, "close": 50 + i * 0.05, "Trading_Volume": 1,
                 "spread": 0.05 if i else 0} for i in range(5)]
        orig = fd.finmind
        fd.finmind = lambda *a, **k: rows
        try:
            bars, _ = fd.tw_daily("2317", {})
        finally:
            fd.finmind = orig
        self.assertEqual([round(b["close"], 2) for b in bars], [50.0, 50.05, 50.1, 50.15, 50.2])


class PaperDecideWindowTest(unittest.TestCase):
    """模擬交易只在 05:10～09:00 決定；半夜先寫的決定，05:10 後、08:45 前會重新決定一次。"""
    def run_at(self, hm, log):
        import datetime as dt
        import paper_trade as T
        saved = {k: getattr(T, k) for k in ("now", "decide", "read_log", "write_log", "fill", "finalize", "summarize", "SUMMARY")}
        out = {}
        tz = dt.timezone(dt.timedelta(hours=8))
        T.now = lambda: dt.datetime(2026, 12, 22, *hm, tzinfo=tz)
        T.decide = lambda d, lg: [{"date": d.isoformat(), "strategy": "hold", "decided_at": f"2026-12-22T{hm[0]:02d}:{hm[1]:02d}:00+08:00",
                                   "position": "1", "inputs": "", "status": "pending"}]
        T.read_log = lambda: [dict(r) for r in log]
        T.write_log = lambda lg: out.setdefault("log", lg)
        T.fill = lambda lg: 0
        T.finalize = lambda lg: None
        T.summarize = lambda lg: {}
        try:
            T.SUMMARY = type("S", (), {"write_text": lambda self, *a, **k: None})()
            T.main()
        finally:
            for k, v in saved.items():
                setattr(T, k, v)
        return out["log"]

    def test_too_early_no_decision(self):
        self.assertEqual(self.run_at((1, 10), []), [])

    def test_early_decision_redone(self):
        old = [{"date": "2026-12-22", "strategy": "hold", "decided_at": "2026-12-22T01:10:35+08:00", "position": "1", "inputs": "", "status": "pending"}]
        lg = self.run_at((8, 26), old)
        self.assertEqual(len(lg), 1)
        self.assertTrue(lg[0]["decided_at"].startswith("2026-12-22T08:26"))

    def test_normal_decision_kept(self):
        old = [{"date": "2026-12-22", "strategy": "hold", "decided_at": "2026-12-22T07:40:00+08:00", "position": "1", "inputs": "", "status": "pending"}]
        lg = self.run_at((8, 26), old)
        self.assertEqual(lg[0]["decided_at"], "2026-12-22T07:40:00+08:00")


class ParsersTest(unittest.TestCase):
    def test_fetch_data_helpers(self):
        import datetime as dt
        import fetch_data as fd
        self.assertEqual(fd.roc_date("115/12/16"), dt.date(2026, 12, 16))
        self.assertEqual(fd.roc_date("1151216"), dt.date(2026, 12, 16))
        self.assertEqual(fd.num("1,234.5"), 1234.5)
        self.assertIsNone(fd.num("--"))
        self.assertEqual(fd._flow_cols(["證券代號", "證券名稱", "外陸資買賣超股數(不含外資自營商)", "投信買賣超股數"]), (0, 2, 3))


class DataFilesTest(unittest.TestCase):
    """早報、晚報會讀的檔案：欄位不能被改掉。"""

    NEED = {"market.csv": ["metric", "value", "unit", "note"], "fut_oi.csv": ["date", "net_oi"],
            "signals.csv": ["signal", "threshold", "current", "status"],
            "daytrade.csv": ["symbol", "name", "close", "prev_close"], "events.csv": ["date", "event", "why"]}

    def test_columns(self):
        import csv
        for name, cols in self.NEED.items():
            with open(ROOT / "docs" / "data" / name, encoding="utf-8") as f:
                head = next(csv.reader(f))
            for c in cols:
                self.assertIn(c, head, f"{name} 少了欄位 {c}")

    def test_status(self):
        st = json.loads((ROOT / "docs" / "data" / "status.json").read_text(encoding="utf-8"))
        for k in ("updated_at", "trade_date", "errors"):
            self.assertIn(k, st)


if __name__ == "__main__":
    unittest.main()
