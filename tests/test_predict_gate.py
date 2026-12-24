"""盤中預測的採用門檻（scripts/predict_live.py gate_open），不連網。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import predict_live as PL  # noqa: E402


def day(x, shadow=True):
    return {"horizon_sec": 900, ("shadow_improve_pct" if shadow else "improve_pct"): x}


class GateTest(unittest.TestCase):
    def test_closed_with_real_history(self):
        ok, note = PL.gate_open([day(-0.59, False), day(-2.38, False), day(-0.59, False)])
        self.assertFalse(ok)
        self.assertIn("3 天", note)

    def test_closed_when_average_small_or_mixed(self):
        self.assertFalse(PL.gate_open([day(x) for x in (2, 2, 2, -1, -1)])[0])
        self.assertFalse(PL.gate_open([day(x) for x in (0.5, 0.5, 0.5, 0.5, 0.5)])[0])

    def test_open_when_consistently_better(self):
        self.assertTrue(PL.gate_open([day(-5)] + [day(x) for x in (1.5, 2, 0.8, -0.2, 2.5)])[0])

    def test_ignores_old_60s_days(self):
        self.assertFalse(PL.gate_open([{"horizon_sec": 60, "improve_pct": 5}] * 5 + [day(3)] * 4)[0])


if __name__ == "__main__":
    unittest.main()
