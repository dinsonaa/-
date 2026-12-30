"""月營收 5 檔模擬交易（scripts/paper_revenue.py）的算法檢查，用假資料，不連網。"""
import datetime as dt
import math
import random
import statistics as stx
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import paper_revenue as R  # noqa: E402


def rev_rows(vals, y0=2024, m0=1):
    out = []
    for i, v in enumerate(vals):
        m = m0 - 1 + i
        out.append({"revenue_year": y0 + m // 12, "revenue_month": m % 12 + 1, "revenue": v,
                    "date": f"{y0 + (m + 1) // 12}-{(m + 1) % 12 + 1:02d}-01"})
    return out


def ref_sur(vals, ym_index):
    """研究版（pandas）同一個算法的純 Python 寫法：yoy[ym] 減之前 12 個月 yoy 平均，除以標準差。"""
    yoy = {i: vals[i] / vals[i - 12] - 1 for i in range(12, len(vals))}
    hist = [yoy[i] for i in range(ym_index - 12, ym_index) if i in yoy]
    return (yoy[ym_index] - stx.fmean(hist)) / stx.stdev(hist)


class SurTest(unittest.TestCase):
    def test_uses_previous_month_only(self):
        rnd = random.Random(1)
        vals = [100 * (1 + 0.01 * i) * (1 + rnd.uniform(-0.1, 0.1)) for i in range(36)]   # 2024/1～2026/12
        rows = rev_rows(vals)
        fd = dt.date(2026, 12, 11)          # 訊號日：用 11 月營收（第 35 個月，index 34）
        self.assertAlmostEqual(R.sur(rows, fd), ref_sur(vals, 34), places=9)
        # 12 月營收（還沒公布）不能影響結果
        rows2 = [dict(r) for r in rows]
        rows2[-1]["revenue"] = 1e12
        self.assertAlmostEqual(R.sur(rows2, fd), ref_sur(vals, 34), places=9)

    def test_needs_ten_months_of_history(self):
        vals = [100.0 + i for i in range(20)]
        self.assertIsNone(R.sur(rev_rows(vals), dt.date(2025, 9, 11)))   # 2025/8 只有 7 個月年增率歷史

    def test_missing_month_returns_none(self):
        vals = [100.0 + i for i in range(36)]
        rows = [r for r in rev_rows(vals) if not (r["revenue_year"] == 2025 and r["revenue_month"] == 11)]
        self.assertIsNone(R.sur(rows, dt.date(2026, 12, 11)))   # 去年同月缺，算不出年增率


class UniverseTest(unittest.TestCase):
    def setUp(self):
        d0 = dt.date(2025, 9, 1)
        self.days = [(d0 + dt.timedelta(days=i)).isoformat() for i in range(400)]
        self.fd = dt.date.fromisoformat(self.days[300])

    def bars(self, close=50.0, money=2e7, skip=0):
        return [{"date": d, "close": close, "Trading_money": money} for k, d in enumerate(self.days[:301]) if k >= skip]

    def test_rules(self):
        self.assertAlmostEqual(R.eligible(self.bars(), self.fd, self.days), 2e7)
        self.assertIsNone(R.eligible(self.bars(close=9.9), self.fd, self.days))       # 價格不到 10 元
        self.assertIsNone(R.eligible(self.bars(money=5e6), self.fd, self.days))       # 成交金額不到 1 千萬
        self.assertIsNone(R.eligible(self.bars(skip=62), self.fd, self.days))         # 250 天裡不到 240 天
        later = self.bars() + [{"date": self.days[301], "close": 50.0, "Trading_money": 9e12}]
        self.assertAlmostEqual(R.eligible(later, self.fd, self.days), 2e7)            # 訊號日以後的資料不算

    def test_rank_top200_then_signal(self):
        liq = {f"{1000 + i}": float(1000 - i) for i in range(260)}
        surs = {s: float(i) for i, s in enumerate(liq)}       # 成交金額越小的訊號越高
        top = R.rank(liq, surs)
        self.assertEqual(len(top), 200)
        self.assertEqual(top[0][0], "1199")                   # 第 201 名以後再高也進不來
        surs2 = {s: (None if i >= 40 else float(i)) for i, s in enumerate(liq)}
        self.assertEqual(R.rank(liq, surs2), [])              # 有訊號的不到 50 檔就不做


def bar(close, spread):
    return {"raw_close": close, "spread": spread, "adj_close": close, "date": "2027-01-12"}


class ExecuteTest(unittest.TestCase):
    def dec(self, ids):
        return {"top": [[s, 1.0] for s in ids], "top_named": [[s, 1.0, "n" + s] for s in ids], "status": "pending"}

    def test_first_buy_costs_and_whole_shares(self):
        st = R.new_state()
        bars = {s: bar(100.0, 1.0) for s in "ABCDE"}
        R.execute(st, self.dec(list("ABCDE")), bars, bar(50, 0), "2026-12-28")
        self.assertEqual(st["contributed"], 50000)
        for s in "ABCDE":
            h = st["hold"][s]
            self.assertEqual(h["shares"], 99)                  # 1 萬元買 100 元的股：含滑價、手續費只買得到 99 股
            self.assertAlmostEqual(h["cost"], 99 * 100 * 1.001 + max(1, 9900 * R.FEE), places=6)
        self.assertGreater(st["cash"], 0)
        self.assertAlmostEqual(R.equity(st) + sum(h["cost"] - h["value"] for h in st["hold"].values()), 50000, places=6)
        self.assertAlmostEqual(st["etf"]["value"], 50000 - 50000 * R.FEE - 50)

    def test_limit_up_not_bought_limit_down_not_sold(self):
        st = R.new_state()
        R.execute(st, self.dec(list("ABCDE")), {s: bar(100.0, 0) for s in "ABCDE"}, bar(50, 0), "2026-12-28")
        bars = {s: bar(100.0, 0) for s in "ABCDEFG"}
        bars["A"] = bar(90.0, -10.0)      # 跌停：A 掉出前 5 也賣不掉
        bars["F"] = bar(110.0, 10.0)      # 漲停：F 新進也買不到
        R.execute(st, self.dec(list("BCDFG")), bars, bar(50, 0), "2027-01-12")
        self.assertIn("A", st["hold"])
        self.assertNotIn("F", st["hold"])
        self.assertIn("G", st["hold"])
        whys = {b["stock"]: b["why"] for b in st["decisions"]} if "decisions" in st and st["decisions"] else {}
        self.assertEqual(whys, {})
        self.assertEqual(st["contributed"], 53000)

    def test_no_new_pick_adds_to_smallest(self):
        st = R.new_state()
        R.execute(st, self.dec(list("ABCDE")), {s: bar(100.0, 0) for s in "ABCDE"}, bar(50, 0), "2026-12-28")
        st["hold"]["C"]["value"] *= 0.5
        before = st["hold"]["C"]["shares"]
        R.execute(st, self.dec(list("ABCDE")), {s: bar(100.0, 0) for s in "ABCDE"}, bar(50, 0), "2027-01-12")
        self.assertGreater(st["hold"]["C"]["shares"], before)
        self.assertEqual(sum(1 for s in "ABDE" if st["hold"][s]["shares"] != 99), 0)

    def test_sell_proceeds(self):
        st = R.new_state()
        R.execute(st, self.dec(list("ABCDE")), {s: bar(100.0, 0) for s in "ABCDE"}, bar(50, 0), "2026-12-28")
        cash0, v = st["cash"], st["hold"]["A"]["value"]
        d = self.dec(list("BCDEF"))
        R.execute(st, d, {s: bar(100.0, 0) for s in "ABCDEF"}, bar(50, 0), "2027-01-12")
        sold = [t for t in d["trades"] if t["side"] == "賣"][0]
        self.assertEqual(sold["ntd"], round(v * (1 - R.SLIP - R.TAX) - max(1, v * R.FEE)))
        self.assertTrue(math.isfinite(cash0))


class FormationTest(unittest.TestCase):
    def test_first_trading_day_after_10th(self):
        d = R.formation_day(2027, 1)
        self.assertGreater(d.day, 10)
        self.assertTrue(R.cal.is_trading_day(d))


class HolidayShiftTest(unittest.TestCase):
    """2027 年 1 月起：10 日不是交易日的月份，訊號日再往後一個交易日（第 19 輪，使用者 12/30 選的）。"""

    def test_2027_months(self):
        D = dt.date
        self.assertEqual(R.formation_day(2027, 1), D(2027, 1, 12))    # 1/10 週日 → 期限 1/11 → 1/12
        self.assertEqual(R.cal.next_trading_day(R.formation_day(2027, 1)), D(2027, 1, 13))
        self.assertEqual(R.formation_day(2027, 2), D(2027, 2, 12))    # 春節 2/2～2/10 休市 → 期限 2/11 → 2/12
        self.assertEqual(R.cal.next_trading_day(R.formation_day(2027, 2)), D(2027, 2, 15))
        self.assertEqual(R.formation_day(2027, 3), D(2027, 3, 11))    # 3/10 週三交易日 → 不變
        self.assertEqual(R.formation_day(2027, 4), D(2027, 4, 13))    # 4/10 週六 → 期限 4/12 → 4/13

    def test_before_2027_unchanged(self):
        self.assertEqual(R.formation_day(2026, 12), dt.date(2026, 12, 11))
        self.assertEqual(R.formation_day(2026, 5), dt.date(2026, 5, 11))   # 5/10 週日，2026 年照舊

    def test_revenue_log_same_rule(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import revenue_log as RL
        for ym, y, m in (("2026-12", 2027, 1), ("2027-01", 2027, 2), ("2026-04", 2026, 5), ("2027-02", 2027, 3)):
            self.assertEqual(RL.formation_day(ym), R.formation_day(y, m))


if __name__ == "__main__":
    unittest.main()


class KeepLineTest(unittest.TestCase):
    """第二條線：前 40 名內不賣。"""
    def dec(self, ids, month="2027-01"):
        return {"month": month, "rank": [[s, 1.0] for s in ids], "top": [[s, 1.0] for s in ids[:10]],
                "top_named": [[s, 1.0, "n" + s] for s in ids[:10]]}

    def test_keeps_inside_top40_and_refills(self):
        st = R.new_state(); st.pop("decisions"); st.update({"done_months": [], "trades": []})
        ids = [f"{1000 + i}" for i in range(60)]
        bars = {s: bar(100.0, 0) for s in ids}
        R.execute_keep(st, self.dec(ids, "2026-12"), bars.get, "2026-12-28")
        self.assertEqual(sorted(st["hold"]), ids[:5])
        # 下個月：原本前 5 名掉到第 6～45 名，前 40 名內的不賣；掉到第 41 名以後的賣掉，從最前面補
        new_order = ids[10:50] + ids[0:5] + ids[50:]      # 原本 5 檔在第 41～45 名 → 賣
        R.execute_keep(st, self.dec(new_order), bars.get, "2027-01-12")
        self.assertEqual(sorted(st["hold"]), sorted(ids[10:15]))
        self.assertEqual(st["done_months"], ["2026-12", "2027-01"])
        self.assertEqual(st["contributed"], 53000)

    def test_no_sell_inside_top40(self):
        st = R.new_state(); st.pop("decisions"); st.update({"done_months": [], "trades": []})
        ids = [f"{2000 + i}" for i in range(60)]
        bars = {s: bar(100.0, 0) for s in ids}
        R.execute_keep(st, self.dec(ids, "2026-12"), bars.get, "2026-12-28")
        order = ids[5:40] + ids[:5] + ids[40:]          # 原本 5 檔掉到第 36～40 名，還在前 40 名
        R.execute_keep(st, self.dec(order), bars.get, "2027-01-12")
        self.assertEqual(sorted(st["hold"]), ids[:5])
        self.assertFalse([t for t in st["trades"] if t["side"] == "賣"])

    def test_limit_up_skips_to_next(self):
        st = R.new_state(); st.pop("decisions"); st.update({"done_months": [], "trades": []})
        ids = [f"{3000 + i}" for i in range(60)]
        bars = {s: bar(100.0, 0) for s in ids}
        bars[ids[0]] = bar(110.0, 10.0)                  # 第一名漲停：換第 6 名
        R.execute_keep(st, self.dec(ids, "2026-12"), bars.get, "2026-12-28")
        self.assertEqual(sorted(st["hold"]), sorted(ids[1:6]))
        self.assertEqual(st["blocked"][0]["items"][0]["stock"], ids[0])


class DrawdownTest(unittest.TestCase):
    def test_new_money_does_not_hide_a_fall(self):
        daily = [{"equity": 50000, "contributed": 50000}, {"equity": 40000, "contributed": 50000},
                 {"equity": 43000, "contributed": 53000}]          # 跌 20% 後存 3,000，市值看起來回升
        self.assertAlmostEqual(R.twr_drawdown(daily), -0.2, places=9)
