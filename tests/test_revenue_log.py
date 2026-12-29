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

    def test_bad_rows_skipped(self):
        st = {}
        R.update(st, "1101", [{"revenue_year": 2026}, row(2026, 10, "x")], "2026-12-29")
        self.assertEqual(st.get("seen"), {})


if __name__ == "__main__":
    unittest.main()
