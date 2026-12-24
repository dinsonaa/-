"""Kronos 區間校準（scripts/kronos_forecast.py calibrate／summarize），不載入模型、不連網。"""
import sys
import types
import unittest
from pathlib import Path

import numpy as np

sys.modules.setdefault("torch", types.ModuleType("torch"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import kronos_forecast as K  # noqa: E402


class BandTest(unittest.TestCase):
    def recs(self, days=6, per=20, spread=2.0, seed=0):
        rng = np.random.default_rng(seed)
        out = []
        for d in range(days):
            for _ in range(per):
                act = 100 + rng.normal(0, spread)   # 實際波動是區間假設的 2 倍
                out.append((f"2026-12-{10 + d:02d}", 1, 100.0, 100 - 1.2816, 100 + 1.2816, act))
        return out

    def test_too_narrow_band_gets_wider(self):
        scale, oos = K.calibrate(self.recs())
        self.assertGreater(scale[1]["k"], 1.5)
        self.assertLess(oos["before"], 0.6)
        self.assertGreater(oos["after"], 0.7)

    def test_never_narrower_than_model(self):
        scale, _ = K.calibrate(self.recs(spread=0.2))
        self.assertEqual(scale[1]["k"], 1.0)

    def test_needs_20_samples(self):
        scale, oos = K.calibrate(self.recs(days=1, per=10))
        self.assertEqual(scale, {})

    def test_summarize_keeps_raw(self):
        paths = np.random.default_rng(1).normal(100, 1, (16, 3))
        s = K.summarize(paths, 100.0, {1: 2.0})
        self.assertEqual(s["band_scale"], [2.0, 1.0, 1.0])
        self.assertAlmostEqual(s["p50"][0] - s["p10"][0], 2 * (s["p50"][0] - s["p10_raw"][0]), places=2)
        self.assertEqual(s["p10"][1], s["p10_raw"][1])
        self.assertNotIn("p10_raw", K.summarize(paths, 100.0))


if __name__ == "__main__":
    unittest.main()
