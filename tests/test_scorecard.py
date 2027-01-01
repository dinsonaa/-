"""實盤成績單（scripts/scorecard.py）的統計和記錄規則，用假資料，不連網。"""
import datetime as dt
import json
import math
import random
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
        self.assertIn("還不能判斷", S.mean_ci([1.0, 1.2, 0.9] * 6)["verdict"])   # 再漂亮也要滿 20 天

    def test_clear_positive_and_negative(self):
        xs = [1.0, 1.2, 0.9, 1.1] * 10
        r = S.mean_ci(xs)
        self.assertEqual(r["verdict"], "看得出是正的")
        self.assertGreater(r["lo"], 0)
        self.assertEqual(S.mean_ci([-x for x in xs])["verdict"], "看得出是負的")

    def test_unclear_gives_days_needed(self):
        xs = [1.0, -0.6] * 20
        r = S.mean_ci(xs)
        self.assertIn("還看不出來", r["verdict"])
        self.assertLess(r["lo"], 0)
        k = len(xs) + r["days_needed"]                   # 真的到那一天、平均和起伏都一樣，就剛好看得出來
        m, sd = 0.2, 0.8
        self.assertGreater(m, S.radius(k, S.alpha()) * sd)
        self.assertLess(m, S.radius(k - 1, S.alpha()) * sd)
        self.assertIsNone(S.mean_ci([1.0, -0.99] * 20)["days_needed"])   # 幾乎是 0：超過 10 年就不寫

    def test_radius_matches_paper(self):
        """Wang、Ramdas 2023 定理 4.9：範圍的邊上，證據剛好等於 1/alpha。"""
        n, a = 200, 0.05
        t2 = S.radius(n, a) ** 2 * (n - 1)               # 平均剛好在邊上時的 t²（變異數除以 n）
        g = math.sqrt(S.C2 / (n + S.C2)) * (1 + n / ((n + S.C2) * (n - 1) / t2 + S.C2)) ** (n / 2)
        self.assertAlmostEqual(g, 1 / a, places=6)

    def test_hits(self):
        self.assertIn("還不能判斷", S.hit_ci([1.0] * 5)["verdict"])
        self.assertIn("還看不出來", S.hit_ci([1, 0, 1, 1, 0] * 6)["verdict"])
        r = S.hit_ci([1.0] * 29 + [0.0])
        self.assertEqual(r["verdict"], "看得出比一半好")
        self.assertGreater(r["lo"], 50)
        self.assertEqual(S.hit_ci([0.0] * 30)["verdict"], "看得出比一半差")

    def test_same_day_counts_once(self):
        self.assertEqual(S.by_day([("d2", 4), ("d1", 1), ("d1", 3)]), [2, 4])

    def test_overlapping_forecasts_count_once(self):
        rs = [{"base_date": b, "actual_date": a} for b, a in
              (("2027-01-04", "2027-01-11"), ("2027-01-04", "2027-01-11"), ("2027-01-05", "2027-01-12"),
               ("2027-01-11", "2027-01-18"), ("2027-01-12", "2027-01-19"))]
        self.assertEqual([r["base_date"] for r in S.no_overlap(rs)], ["2027-01-04", "2027-01-04", "2027-01-11"])

    def test_family_size_matches_page(self):
        """整頁有幾個判斷要跟 family_size() 一樣，多加一條策略時標準才會跟著調。"""
        n = len(S.SPREAD_WINDOWS)
        for sec in (S.paper_section(), S.preopen_section([]), S.picks_section([]), S.track_section()):
            for r in sec["rows"]:
                n += 1 + ("vs_hold" in r) + ("per_trade" in r)
        self.assertEqual(n, S.family_size())


class FalseAlarmTest(unittest.TestCase):
    """全部都沒本事的假策略，天天看一年：單一判斷幾乎不會說「看得出」；真的有本事的看得出來。"""

    def first_call(self, xs):
        n = s = q = 0
        for x in xs:
            n, s, q = n + 1, s + x, q + x * x
            sd = math.sqrt(max(q / n - (s / n) ** 2, 0))
            if n >= S.MIN_N and abs(s / n) > S.radius(n, S.alpha()) * sd:
                return n
        return None

    def test_noise_rarely_called(self):
        rnd = random.Random(7)
        called = sum(self.first_call([rnd.gauss(0, 1) for _ in range(245)]) is not None for _ in range(400))
        self.assertLessEqual(called, 3)

    def test_real_edge_is_called(self):
        rnd = random.Random(7)
        called = sum(self.first_call([rnd.gauss(0.5, 1) for _ in range(245)]) is not None for _ in range(50))
        self.assertGreaterEqual(called, 48)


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
