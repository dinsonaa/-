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
