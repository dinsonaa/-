"""月營收第一次看到的數字、之後的修正（假資料，不連網）。"""
import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import revenue_log as R  # noqa: E402


def row(y, m, v):
    return {"revenue_year": y, "revenue_month": m, "revenue": v}


class RevenueLogTest(unittest.TestCase):
    def test_first_seen_then_revision(self):
        st = {}
        self.assertEqual(R.update(st, "2330", [row(2026, 11, 100.0)], "2026-12-29"), [])
        self.assertEqual(R.update(st, "2330", [row(2026, 11, 100.0)], "2026-12-30"), [])
        f = R.update(st, "2330", [row(2026, 11, 103.0), row(2026, 12, 50.0)], "2027-01-12")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["change_pct"], 3.0)
        self.assertEqual(st["seen"]["2330:2026-11"]["first"], 100.0)
        self.assertEqual(st["seen"]["2330:2026-11"]["first_seen"], "2026-12-29")
        s = R.summary(st, dt.datetime(2027, 1, 12, 18, 0, tzinfo=R.TZ))
        self.assertEqual((s["records"], s["revisions"], s["rechecked"]), (2, 1, 1))
        self.assertNotIn("100.0", str(s["recent"]))   # 看板不放原始營收數字

    def test_create_time_vs_decision_day(self):
        st = {}
        r1 = {**row(2026, 3, 1.0), "create_time": "2026-04-21"}   # 4/13 是決定日，4/21 才建 → 晚了
        r2 = {**row(2026, 5, 1.0), "create_time": "2026-06-06"}
        R.update(st, "4919", [r1, r2], "2026-12-29")
        c = R.ct_check(st["seen"])
        self.assertEqual((c["with_create_time"], c["created_after_decision_day"]), (1, 0))   # 3 月是補建的，不算
        r3 = {**row(2026, 4, 1.0), "create_time": "2026-05-12"}   # 5/10 是週日，期限順延到 5/11＝決定日，5/12 才建
        R.update(st, "3045", [r3], "2026-12-29")
        c = R.ct_check(st["seen"])
        self.assertEqual((c["created_after_decision_day"], c["holiday_month_late"]), (1, 1))

    def test_lost_cache_recovers_from_fingerprints(self):
        import json
        import os
        import tempfile
        d = Path(tempfile.mkdtemp())
        old = (R.STORE, R.FP, R.OUT, R.P.fm, R.GAP, R.now, os.environ.get("FINMIND_TOKEN"), sys.argv)
        try:
            R.STORE, R.FP, R.OUT, R.GAP = d / "cache" / "s.json", d / "fp.json", d, 0
            (d / "candidates.json").write_text(json.dumps({"ids": ["2330", "2317"]}))
            os.environ.pop("FINMIND_TOKEN", None)   # 這個 repo 沒設 FinMind 金鑰，沒有金鑰也要能存指紋
            sys.argv = ["revenue_log.py", "--batch", "5"]
            vals = {"2330": 100.0, "2317": 50.0}
            R.P.fm = lambda ds, sid, start, end=None: [row(2026, 11, vals[sid])]
            R.now = lambda: dt.datetime(2026, 12, 29, 17, 50, tzinfo=R.TZ)
            R.main()
            fp_text = (d / "fp.json").read_text()
            self.assertNotIn("100.0", fp_text)          # repo 裡沒有原始數字
            R.STORE.unlink()                             # 快取不見
            vals["2330"] = 103.0                         # 之後營收被改
            R.now = lambda: dt.datetime(2027, 2, 11, 17, 50, tzinfo=R.TZ)
            R.main()
            c = json.loads((d / "revenue_check.json").read_text())
            self.assertEqual(c["started"], "2026-12-29")  # 開始日期沒有歸零
            self.assertEqual(c["records"], 2)
            self.assertEqual(c["revised_records"], 1)     # 用指紋認出 2330 被改
            self.assertIsNone(c["recent"][0]["change_pct"])
            self.assertIn("2027-02-11", c["cache_lost"])
            vals["2330"] = 104.0                          # 接回來之後又有原始數字，可以算幾 %
            R.now = lambda: dt.datetime(2027, 2, 12, 17, 50, tzinfo=R.TZ)
            R.main()
            c = json.loads((d / "revenue_check.json").read_text())
            self.assertEqual(c["revisions"], 2)
            self.assertAlmostEqual(c["recent"][-1]["change_pct"], 0.971, places=3)
        finally:
            R.STORE, R.FP, R.OUT, R.P.fm, R.GAP, R.now = old[:6]
            if old[6] is None:
                os.environ.pop("FINMIND_TOKEN", None)
            else:
                os.environ["FINMIND_TOKEN"] = old[6]
            sys.argv = old[7]

    def test_old_fingerprint_format_not_a_revision(self):
        st = {}
        R.update(st, "2330", [row(2026, 11, 100.0)], "2026-12-29")
        doc = R.to_fp(st)
        doc["fp_kind"] = "old"
        st2 = R.from_fp(doc, "2027-02-11")
        self.assertEqual(R.update(st2, "2330", [row(2026, 11, 100.0)], "2027-02-11"), [])
        self.assertTrue(any("格式不同" in x for x in st2["cache_lost"]))

    def test_fp_written_without_token(self):
        st = {}
        R.update(st, "2330", [row(2026, 11, 100.0)], "2026-12-29")
        doc = R.to_fp(st)
        self.assertEqual(len(doc["seen"]["2330:2026-11"][3]), 3)

    def test_bad_rows_skipped(self):
        st = {}
        R.update(st, "1101", [{"revenue_year": 2026}, row(2026, 10, "x")], "2026-12-29")
        self.assertEqual(st.get("seen"), {})


if __name__ == "__main__":
    unittest.main()
