"""上櫃行情逾時：記下原因、排程晚點重抓、健康檢查標出來（假資料，不連網）。"""
import datetime as dt
import sys
import unittest
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_data as F  # noqa: E402
import health as HL  # noqa: E402
import scheduler as S  # noqa: E402


class FakeResp:
    def __init__(self, code, data=None):
        self.status_code, self._d = code, data or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self._d


class OtcFetchTest(unittest.TestCase):
    def setUp(self):
        self._get, self._sleep, self._twse = F.requests.get, F.time.sleep, F.twse_day_quotes
        F.time.sleep = lambda s: None
        F.twse_day_quotes = lambda day: {"2330": {"market": "上市", "close": 1000.0}}
        F.ERRORS.clear(); F.BLOCKED.clear(); F.OTC_MISSING.clear()

    def tearDown(self):
        F.requests.get, F.time.sleep, F.twse_day_quotes = self._get, self._sleep, self._twse
        F.ERRORS.clear(); F.BLOCKED.clear(); F.OTC_MISSING.clear()

    def test_timeout_is_transient(self):
        def boom(url, **kw):
            raise requests.exceptions.ReadTimeout("HTTPSConnectionPool(host='www.tpex.org.tw', port=443): Read timed out.")
        F.requests.get = boom
        q = F.official_quotes(dt.date(2026, 12, 28))
        self.assertIn("2330", q)
        self.assertEqual(F.OTC_MISSING["reason"], "timeout")
        self.assertTrue(S.otc_transient({"otc_missing": F.OTC_MISSING}))

    def test_refused_is_not_retried(self):
        F.requests.get = lambda url, **kw: FakeResp(403)
        F.official_quotes(dt.date(2026, 12, 28))
        self.assertEqual(F.OTC_MISSING["reason"], "refused")
        self.assertFalse(S.otc_transient({"otc_missing": F.OTC_MISSING}))

    def test_ok_leaves_no_flag(self):
        data = {"tables": [{"date": "115/12/28", "data": [["8462", "柏文", "120.5", "1.5", "119", "121", "118.5", "100,000", "12,000,000"]]}]}
        F.requests.get = lambda url, **kw: FakeResp(200, data)
        q = F.official_quotes(dt.date(2026, 12, 28))
        self.assertEqual(q["8462"]["market"], "上櫃")
        self.assertEqual(F.OTC_MISSING, {})


class SchedulerTest(unittest.TestCase):
    def test_only_new_flag_counts(self):
        old = {"errors": ["上櫃行情（櫃買中心）: RuntimeError: Read timed out."]}
        self.assertFalse(S.otc_transient(old))          # 舊格式不補抓
        self.assertTrue(S.otc_transient({"otc_missing": {"reason": "timeout"}}))
        self.assertFalse(S.otc_transient({"otc_missing": {"reason": "refused"}}))
        self.assertFalse(S.otc_transient({}))


class HealthTest(unittest.TestCase):
    def test_flags_missing_otc(self):
        saved = HL.read
        st = {"updated_at": "2026-12-28T15:37+08:00", "trade_date": "2026-12-28",
              "errors": ["上櫃行情（櫃買中心）: RuntimeError: Read timed out."], "otc_missing": {"reason": "timeout"}}
        HL.read = lambda name: st if name == "status.json" else {}
        try:
            h = HL.check(dt.datetime(2026, 12, 28, 18, 0, tzinfo=HL.TPE))
        finally:
            HL.read = saved
        item = [x for x in h["items"] if x["name"].startswith("上櫃行情")][0]
        self.assertFalse(item["ok"])
        self.assertIn("上櫃行情", h["summary"])
        self.assertIn("逾時", item["note"])


if __name__ == "__main__":
    unittest.main()
