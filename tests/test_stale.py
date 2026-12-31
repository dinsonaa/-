"""過期資料：台幣匯率訊號、美股提早收盤、各份資料自己寫的日期（假資料，不連網）。"""
import csv
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_data as F  # noqa: E402
import health as H  # noqa: E402
import us_calendar as usc  # noqa: E402

TZ = dt.timezone(dt.timedelta(hours=8))


def fx(days):
    return [(d, v) for d, v in days]


class FxSignalTest(unittest.TestCase):
    def run_sig(self, last_day, trade):
        out = Path(tempfile.mkdtemp())
        old = F.DATA
        F.DATA = out
        try:
            hist = [(f"2026-12-{d:02d}", 33.1) for d in (17, 18, 21, 22, 23)] + [(last_day, 33.0)]
            F.build_signals([], [{"date": trade, "close": 37000.0}] * 25, hist)
            rows = list(csv.DictReader(open(out / "signals.csv", encoding="utf-8")))
        finally:
            F.DATA = old
        return {r["signal"]: r for r in rows}["新台幣止貶"]

    def test_old_rate_not_reached(self):
        r = self.run_sig("2026-12-24", dt.date(2026, 12, 28))
        self.assertNotIn(r["status"], ("已達成", "未達成"))
        self.assertIn("12/28", r["status"])

    def test_same_day_rate(self):
        self.assertEqual(self.run_sig("2026-12-28", dt.date(2026, 12, 28))["status"], "已達成")


class UsCalendarTest(unittest.TestCase):
    def test_early_close_and_holiday(self):
        self.assertEqual(F.us_quote_label(dt.datetime(2026, 12, 25, 3, 15, tzinfo=TZ)), "12/24 美股收盤")   # 12/24 13:00 收
        self.assertEqual(usc.last_closed_session(dt.datetime(2026, 12, 28, 15, 0, tzinfo=TZ)), dt.date(2026, 12, 24))  # 12/25 休市
        self.assertEqual(usc.last_closed_session(dt.datetime(2026, 12, 29, 8, 23, tzinfo=TZ)), dt.date(2026, 12, 28))


class DateItemsTest(unittest.TestCase):
    def setUp(self):
        self.old = H.DATA
        d = Path(tempfile.mkdtemp())
        (d / "paper" / "revenue").mkdir(parents=True)
        H.DATA = d
        self.d = d

    def tearDown(self):
        H.DATA = self.old

    def write(self, fx_day="12/28", status="已達成", tpex="2026-12-29", margin="2026-12-28", us="12/28 美股收盤 1.0",
              revlog=True):
        d = self.d
        (d / "taiex.csv").write_text("date,close\n2026-12-29,37000\n", encoding="utf-8")
        (d / "fut_oi.csv").write_text("date,net_oi\n2026-12-29,-1\n", encoding="utf-8")
        (d / "market.csv").write_text("metric,value,unit,note\n外資現貨買賣超,1,億元,12/29 證交所\n"
                                      f"費城半導體指數,1,%,{us}\n", encoding="utf-8")
        (d / "signals.csv").write_text(f"signal,threshold,current,status\n新台幣止貶,x,33.0（{fx_day}；前 5 日平均 33.1）,{status}\n",
                                       encoding="utf-8")
        (d / "extra.json").write_text(json.dumps({"tpex": {"date": tpex, "inst_date": tpex}, "margin": {"date": margin}, "sbl": {"date": margin}}))
        (d / "picks.json").write_text(json.dumps({"based_on": "2026-12-29"}))
        (d / "holdings.json").write_text(json.dumps({"holdings": [{"symbol": "8462", "tech": {"date": "2026-12-29"}}]}))
        (d / "paper/revenue/summary.json").write_text(json.dumps({"last_mark": "2026-12-29"}))
        rc = d / "paper/revenue/revenue_check.json"
        if revlog:
            rc.write_text(json.dumps({"generated_at": "2026-12-29T18:01+08:00"}))
        elif rc.exists():
            rc.unlink()

    def bad(self, t):
        return {n.split("（")[0]: note for n, ok, need, note in H.date_items(t, H.expected_trade_date(t)) if not ok}

    def test_evening_all_ok(self):
        self.write(status="等 12/29 匯率（明早更新）")
        self.assertEqual(self.bad(dt.datetime(2026, 12, 29, 18, 50, tzinfo=TZ)), {})

    def test_missing_revenue_log_flagged(self):
        self.write(status="等 12/29 匯率", revlog=False)
        self.assertIn("月營收修正紀錄", self.bad(dt.datetime(2026, 12, 29, 18, 50, tzinfo=TZ)))

    def test_actual_date_in_note_and_after_refresh(self):
        self.write(status="等 12/29 匯率")
        t = dt.datetime(2026, 12, 29, 15, 47, tzinfo=TZ)        # 16:00 前，但盤後更新已經跑完
        items = {n.split("（")[0]: (ok, need, note) for n, ok, need, note in
                 H.date_items(t, H.expected_trade_date(t), True, dt.date(2026, 12, 29))}
        ok, need, note = items["收盤、三大法人、期貨未平倉的日期"]
        self.assertTrue(ok)
        self.assertIn("12/29", need)
        self.assertEqual(note, "都到 12/29")

    def test_institutional_pending_not_flagged(self):
        self.write(status="等 12/29 匯率")
        (self.d / "market.csv").write_text("metric,value,unit,note\n外資現貨買賣超,1,億元,12/28 證交所\n", encoding="utf-8")
        t = dt.datetime(2026, 12, 29, 15, 47, tzinfo=TZ)
        bad = {n.split("（")[0] for n, ok, need, note in
               H.date_items(t, H.expected_trade_date(t), True, dt.date(2026, 12, 29), inst_pending=True) if not ok}
        self.assertNotIn("三大法人的日期", bad)
        self.assertNotIn("收盤、期貨未平倉的日期", bad)

    def test_old_rate_with_reached(self):
        self.write(fx_day="12/24", status="已達成")
        self.assertIn("台幣匯率訊號", self.bad(dt.datetime(2026, 12, 29, 18, 50, tzinfo=TZ)))

    def test_stale_tpex_and_us(self):
        self.write(tpex="2026-12-28", us="12/24 美股收盤 1.0", status="等 12/29 匯率")
        b = self.bad(dt.datetime(2026, 12, 29, 18, 50, tzinfo=TZ))
        self.assertIn("期貨法人、選擇權、櫃買法人的日期", b)
        self.assertIn("美股報價的日期", b)

    def test_margin_not_flagged_same_evening(self):
        self.write(margin="2026-12-28", status="等 12/29 匯率")
        self.assertNotIn("融資融券、借券的日期", self.bad(dt.datetime(2026, 12, 29, 22, 0, tzinfo=TZ)))
        self.write(margin="2026-12-28")
        self.assertIn("融資融券、借券的日期", self.bad(dt.datetime(2026, 12, 30, 8, 45, tzinfo=TZ)))


if __name__ == "__main__":
    unittest.main()
