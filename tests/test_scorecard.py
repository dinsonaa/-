"""實盤成績單（scripts/scorecard.py）的統計和記錄規則，用假資料，不連網。"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import scorecard as S  # noqa: E402

TZ = S.P.TZ


class StatsTest(unittest.TestCase):
    def test_few_days_no_verdict(self):
        r = S.mean_ci([1.0, -0.5, 0.8])
        self.assertIn("還不能判斷", r["verdict"])
        self.assertIsNone(r["days_needed"])

    def test_clear_positive(self):
        r = S.mean_ci([1.0, 1.2, 0.9, 1.1, 1.0, 0.95, 1.05, 1.1, 0.9, 1.0])
        self.assertEqual(r["verdict"], "看得出是正的")
        self.assertGreater(r["lo"], 0)

    def test_unclear_gives_days_needed(self):
        xs = [1.0, -0.9] * 10
        r = S.mean_ci(xs)
        self.assertIn("還看不出來", r["verdict"])
        self.assertGreater(r["days_needed"], 100)

    def test_wilson(self):
        self.assertIn("還看不出來", S.wilson(6, 10)["verdict"])
        self.assertEqual(S.wilson(95, 100)["verdict"], "看得出比一半好")
        self.assertIn("還不能判斷", S.wilson(5, 5)["verdict"])


class RecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._data = S.DATA
        S.DATA = Path(self.tmp.name)

    def tearDown(self):
        S.DATA = self._data
        self.tmp.cleanup()

    def write(self, name, obj):
        (S.DATA / name).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def test_preopen_after_nine_not_recorded(self):
        self.write("preopen.json", {"generated_at": "2026-12-22T09:03:00+08:00", "summary": "開盤可能略高", "score": 2})
        log = []
        self.assertFalse(S.record_preopen(dt.datetime(2026, 12, 22, 15, 40, tzinfo=TZ), log))
        self.write("preopen.json", {"generated_at": "2026-12-22T08:57:56+08:00", "summary": "開盤可能略高", "score": 2})
        self.assertTrue(S.record_preopen(dt.datetime(2026, 12, 22, 15, 40, tzinfo=TZ), log))
        self.assertEqual(log[0]["direction"], 1)
        self.assertFalse(S.record_preopen(dt.datetime(2026, 12, 22, 19, 5, tzinfo=TZ), log))   # 同一天只記一次

    def test_picks_last_version_before_open(self):
        p = {"based_on": "2026-12-22", "generated_at": "2026-12-22T15:37+08:00",
             "picks": [{"symbol": s, "name": s, "close": 1, "rank": i + 1} for i, s in enumerate("ABCDE")]}
        self.write("picks.json", p)
        log = []
        self.assertTrue(S.record_picks(dt.datetime(2026, 12, 22, 15, 45, tzinfo=TZ), log))
        self.assertEqual(log[0]["trade_date"], "2026-12-23")
        p["picks"][0]["symbol"] = "Z"
        self.write("picks.json", p)
        self.assertTrue(S.record_picks(dt.datetime(2026, 12, 22, 19, 5, tzinfo=TZ), log))   # 晚上改了：用新的
        self.assertEqual(sorted(r["symbol"] for r in log), list("BCDEZ"))
        p["picks"][0]["symbol"] = "Y"
        self.write("picks.json", p)
        self.assertFalse(S.record_picks(dt.datetime(2026, 12, 23, 9, 1, tzinfo=TZ), log))    # 開盤後就不改
        self.assertEqual(len(log), 5)


if __name__ == "__main__":
    unittest.main()


class MineTest(unittest.TestCase):
    def test_equal_weight_row(self):
        import tempfile
        from pathlib import Path as _P
        rows = []
        for d, nets in (("2026-12-28", (1.0, -2.0, 0.5, 0.2)), ("2026-12-29", (0.0, 1.0, -0.5, 0.1))):
            for k, x in zip(("bh_2353", "bh_00830", "bh_8462", "hold"), nets):
                rows.append({"date": d, "strategy": k, "status": "done", "net_pct": str(x)})
        with tempfile.TemporaryDirectory() as tmp:
            saved = S.DATA
            S.DATA = _P(tmp)
            (S.DATA / "paper").mkdir()
            S.write_csv(S.DATA / "paper" / "log.csv", rows, ["date", "strategy", "status", "net_pct"])
            try:
                sec = S.paper_section()
            finally:
                S.DATA = saved
        r = next(x for x in sec["rows"] if x["key"] == "mine_equal")
        self.assertEqual(r["n"], 2)
        self.assertAlmostEqual(r["mean"], ((1 - 2 + 0.5) / 3 + (0 + 1 - 0.5) / 3) / 2, places=3)
        self.assertEqual(r["vs_hold"]["n"], 2)
