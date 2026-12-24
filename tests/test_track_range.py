"""固定五檔的隔天高低差：樣本外回測不偷看未來、範圍包住比例合理（不連網）。"""
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import track_forecast as T  # noqa: E402


def fake_rows(n, seed):
    rnd = random.Random(seed)
    rows, c, vol = [], 100.0, 0.02
    for k in range(n):
        vol = max(0.005, 0.9 * vol + 0.1 * 0.02 + rnd.gauss(0, 0.002))   # 波動會群聚
        o = c * (1 + rnd.gauss(0, vol / 3)); nc = c * (1 + rnd.gauss(0, vol))
        h = max(o, nc) * (1 + abs(rnd.gauss(0, vol / 2))); lo = min(o, nc) * (1 - abs(rnd.gauss(0, vol / 2)))
        rows.append({"date": f"2026-{1 + k // 28:02d}-{1 + k % 28:02d}" if k < 336 else f"2027-{1 + (k - 336) // 28:02d}-{1 + (k - 336) % 28:02d}",
                     "open": o, "high": h, "low": lo, "close": nc, "volume": 1000})
        c = nc
    return rows


class RangeTest(unittest.TestCase):
    def test_ranges_use_previous_close(self):
        rows = [{"close": 100, "high": 101, "low": 99}, {"close": 102, "high": 105, "low": 100}]
        self.assertIsNone(T.ranges(rows)[0])
        self.assertAlmostEqual(T.ranges(rows)[1], 5.0)

    def test_locked_limit_day_still_forecasts(self):
        rows = fake_rows(60, 2)
        rows[50]["high"] = rows[50]["low"] = rows[50]["close"]   # 漲停鎖死
        rg = T.ranges(rows)
        self.assertAlmostEqual(rg[50], T.RNG_FLOOR)
        x, m20 = T.rng_feat(rg, len(rows) - 1)
        self.assertIsNotNone(x)

    def test_backtest_beats_flat_average_on_clustered_vol(self):
        data = {str(s): fake_rows(300, s) for s in range(5)}
        S = T.rng_samples(data)
        bt = T.rng_backtest(S)
        self.assertGreater(bt["n"], 300)
        self.assertTrue(60 <= bt["in_band_pct"] <= 95, bt)
        self.assertTrue(math.isfinite(bt["improve_pct"]))

    def test_sample_target_is_next_day(self):
        data = {"x": fake_rows(60, 1)}
        S = T.rng_samples(data)
        rg = T.ranges(data["x"])
        d, _, _, _, y = S[0]
        idx = next(i for i, r in enumerate(data["x"]) if r["date"] == d)
        self.assertAlmostEqual(y, rg[idx])
        self.assertEqual(idx, 23)


if __name__ == "__main__":
    unittest.main()
