"""櫃買指數、櫃買法人逾時：記下原因、盤後和 18:50 只重抓補充資料、健康檢查看法人日期（假資料，不連網）。"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_extra as X  # noqa: E402
import scheduler as S  # noqa: E402


class TpexMissingTest(unittest.TestCase):
    def tearDown(self):
        X.fd.BLOCKED.clear()

    def test_timeout_and_refused(self):
        e = RuntimeError("https://www.tpex.org.tw/www/zh-tw/indexInfo/inx 讀取失敗：HTTPSConnectionPool(host='www.tpex.org.tw', "
                         "port=443): Read timed out. (read timeout=20)")
        self.assertEqual(X.tpex_missing(e)["reason"], "timeout")
        X.fd.BLOCKED.add("www.tpex.org.tw")
        self.assertEqual(X.tpex_missing(RuntimeError("HTTP 429（www.tpex.org.tw 拒絕或限流）"))["reason"], "refused")

    def test_inst_failure_recorded(self):
        X.TPEX_ERR.clear()
        calls = []

        def fake(url, params=None, **kw):
            calls.append(url)
            if "inx" in url:
                return {"tables": [{"data": [["2026/12/31", "", "", "", "300.5", "0.54"]]}]}
            raise requests.exceptions.ReadTimeout("Read timed out.")
        old = X.fd.get_json
        X.fd.get_json = fake
        try:
            out = X.tpex(dt.date(2026, 12, 31))
        finally:
            X.fd.get_json = old
        self.assertEqual(out["date"], "2026-12-31")
        self.assertNotIn("inst_date", out)
        self.assertEqual(X.tpex_missing(X.TPEX_ERR[-1])["reason"], "timeout")
        X.TPEX_ERR.clear()


class SchedulerTpexTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.saved = (S.STATUS, S.EXTRA, S.now, S.sync, S.save, S.health, S.fetch, S.fetch_extra_only, S.time.sleep, S.sleep_until)
        S.STATUS, S.EXTRA = self.d / "status.json", self.d / "extra.json"
        self.calls = []
        S.sync = lambda: None
        S.save = lambda m: self.calls.append("save")
        S.health = lambda: self.calls.append("health")
        S.sleep_until = lambda at: None

    def tearDown(self):
        (S.STATUS, S.EXTRA, S.now, S.sync, S.save, S.health, S.fetch, S.fetch_extra_only, S.time.sleep, S.sleep_until) = self.saved

    def extra(self, reason):
        self.d.joinpath("extra.json").write_text(json.dumps(
            {"trade_date": "2026-12-31", **({"tpex_missing": {"reason": reason}} if reason else {})}))

    def test_post_retries_extra_only(self):
        T = [dt.datetime(2026, 12, 31, 15, 37, tzinfo=S.TZ)]
        S.now = lambda: T[0]
        S.time.sleep = lambda s: T.__setitem__(0, T[0] + dt.timedelta(seconds=s))
        self.extra("timeout")

        def fetch():
            self.calls.append("fetch")
            st = {"trade_date": "2026-12-31", "errors": []}
            S.STATUS.write_text(json.dumps(st))
            return st
        n = [0]

        def extra_only():
            n[0] += 1
            self.calls.append("extra")
            self.extra("timeout" if n[0] < 2 else None)   # 第 2 次抓到
        S.fetch, S.fetch_extra_only = fetch, extra_only
        S.main()
        self.assertEqual(self.calls.count("fetch"), 1)      # 收盤資料只抓一次，不重選今日 5 檔
        self.assertEqual(self.calls.count("extra"), 2)

    def test_refused_not_retried(self):
        S.now = lambda: dt.datetime(2026, 12, 31, 15, 37, tzinfo=S.TZ)
        S.time.sleep = lambda s: None
        self.extra("refused")
        S.fetch = lambda: (self.calls.append("fetch"), {"trade_date": "2026-12-31", "errors": []})[1]
        S.fetch_extra_only = lambda: self.calls.append("extra")
        S.main()
        self.assertNotIn("extra", self.calls)

    def test_evening_run(self):
        S.now = lambda: dt.datetime(2026, 12, 31, 18, 50, tzinfo=S.TZ)
        S.STATUS.write_text(json.dumps({"trade_date": "2026-12-31", "sessions": {"pre": "2026-12-31", "post": "2026-12-31"}}))
        self.extra("timeout")
        S.fetch = lambda: self.calls.append("fetch")
        S.fetch_extra_only = lambda: self.calls.append("extra")
        S.main()
        self.assertEqual(self.calls, ["extra", "save", "health"])

    def test_extra_only_mode_on_holiday(self):
        import os
        S.now = lambda: dt.datetime(2027, 1, 1, 1, 0, tzinfo=S.TZ)
        S.fetch = lambda: self.calls.append("fetch")
        S.fetch_extra_only = lambda: self.calls.append("extra")
        os.environ["EXTRA_ONLY"] = "1"
        os.environ["SAVED_FLAG"] = "/tmp/x"
        try:
            S.main()
        finally:
            os.environ.pop("EXTRA_ONLY", None)
        self.assertEqual(self.calls, ["extra", "save", "health"])
        self.assertNotIn("SAVED_FLAG", os.environ)        # 不叫醒下游


if __name__ == "__main__":
    unittest.main()
