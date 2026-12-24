"""開盤接近漲跌停：回測（paper_port.run）和每天的模擬交易（switch_blocked）用同一個規則。不連網。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import paper_lib as P  # noqa: E402
import paper_port as PP  # noqa: E402


def bar(d, o, c, er=1.0):
    return {"date": d, "raw_open": o, "raw_close": c, "adj_open": o, "adj_close": c, "event_ratio": er}


class ParityTest(unittest.TestCase):
    def test_gap_and_rule(self):
        self.assertAlmostEqual(P.gap_pct(bar("d2", 109.6, 110), bar("d1", 100, 100)), 0.096)
        self.assertTrue(P.open_blocked(0.096, "buy"))
        self.assertFalse(P.open_blocked(0.096, "sell"))
        self.assertTrue(P.open_blocked(-0.096, "sell"))
        self.assertFalse(P.open_blocked(0.05, "buy"))
        # 除息那天參考價較低，不能算成跳空
        self.assertAlmostEqual(P.gap_pct(bar("d2", 95, 95, er=0.95), bar("d1", 100, 100)), 0.0)

    def test_switch_blocked(self):
        data = {"A": {"d1": bar("d1", 100, 100), "d2": bar("d2", 110, 110)},
                "B": {"d1": bar("d1", 50, 50), "d2": bar("d2", 45, 45)}}
        self.assertTrue(PP.switch_blocked(data, "cash", "A", "d2"))   # 要買的開盤漲停
        self.assertTrue(PP.switch_blocked(data, "B", "cash", "d2"))   # 要賣的開盤跌停
        self.assertFalse(PP.switch_blocked(data, "A", "cash", "d2"))  # 賣在漲停可以
        self.assertFalse(PP.switch_blocked(data, "cash", "B", "d2"))  # 買在跌停可以


if __name__ == "__main__":
    unittest.main()
