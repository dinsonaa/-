"""固定五檔預測：台指期夜盤要對到「前一個」日盤日期，並且只用近月合約。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import track_forecast as T  # noqa: E402


class NightTest(unittest.TestCase):
    def test_maps_to_previous_day_session(self):
        rows = [
            {"date": "2026-12-23", "contract_date": "202601", "trading_session": "position", "close": 37400, "settlement_price": 37364},
            {"date": "2026-12-23", "contract_date": "202602", "trading_session": "position", "close": 37500, "settlement_price": 37480},
            {"date": "2026-12-23", "contract_date": "202601/202602", "trading_session": "position", "close": 10},
            # 記為 12/24 的夜盤 = 12/23 15:00～12/24 05:00
            {"date": "2026-12-24", "contract_date": "202601", "trading_session": "after_market", "close": 38162},
            {"date": "2026-12-24", "contract_date": "202602", "trading_session": "after_market", "close": 38300},
            {"date": "2026-12-24", "contract_date": "202601", "trading_session": "position", "close": 38000, "settlement_price": 38010},
        ]
        old = T.R.getj
        T.R.getj = lambda *a, **k: {"data": rows}
        try:
            n = T.night_after()
        finally:
            T.R.getj = old
        self.assertEqual(list(n), ["2026-12-23"])
        self.assertAlmostEqual(n["2026-12-23"], (38162 / 37364 - 1) * 100, places=6)

    def test_feature_count(self):
        self.assertEqual(len(T.FEATS), T.N_BASE + 2)


if __name__ == "__main__":
    unittest.main()
