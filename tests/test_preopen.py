"""開盤前檢查表（preopen.py）：門檻、夜盤基準、建議、抓不到資料時沿用舊的（假資料，不連網）。"""
import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import preopen as PO  # noqa: E402

NOW = dt.datetime(2027, 1, 4, 8, 40, tzinfo=PO.TPE)
NIGHT = "夜盤（1 月合約，12/31 晚上到 1/4 清晨），較日盤{0} 39000 {1} {2} 點"


class Resp:
    def __init__(self, data):
        self.data, self.ok, self.status_code = data, True, 200

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class Base(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        for p in (mock.patch.object(PO, "DATA", self.d), mock.patch.object(PO, "now", lambda: NOW),
                  mock.patch.object(PO.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)

    def put(self, name, obj):
        (self.d / name).write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def get(self, data):
        return mock.patch.object(PO.S, "get", lambda *a, **k: Resp(data))

    def market(self, note, live=""):
        self.put("market.csv", f"metric,value,unit,note\n台指期夜盤收盤,38220,點,\"{note}\"\n{live}")


class ChecksTest(Base):
    def test_vix_thresholds(self):
        for v, level in ((16.8, "flat"), (19.99, "flat"), (20, "warn"), (29.9, "warn"), (30, "down")):
            with self.get({"data": [{"date": "2026-12-30", "Close": 15}, {"date": "2026-12-31", "Close": v}]}):
                out = PO.vix()
            self.assertEqual(out["level"], level, v)
            self.assertEqual(out["rows"][0]["change"], round(v - 15, 2))
        with self.get({"data": []}), self.assertRaises(RuntimeError):
            PO.vix()

    def test_us_close_average_ignores_dow_and_adr(self):
        def q(dow, ixic, spx, sox, tsm):
            vals = dict(zip([c for _, c in PO.US], (dow, ixic, spx, sox, tsm)))
            return {"data": [{"0": c, "6": 100, "56": v, "200007": 1798680000} for c, v in vals.items()]}
        for args, level in (((-9, 1, 1, 1, -9), "up"), ((9, -1, -1, -1, 9), "down"), ((0, 2, 0, 0, 0), "flat")):
            with self.get(q(*args)):
                self.assertEqual(PO.us_close()["level"], level)

    def test_trial_counts_only_today(self):
        """試撮只算今天 08:xx 的；昨天留下來的試撮價不能算。"""
        us = lambda h, d=4: int(dt.datetime(2027, 1, d, h, 50, tzinfo=PO.TPE).timestamp() * 1e6)  # noqa: E731
        quotes = {"1": (110, us(8)), "2": (105, us(8)), "3": (95, us(8)), "4": (120, us(8, 3))}

        def fake(url, **k):
            px, t = quotes[url.rsplit("/", 1)[1]]
            return Resp({"date": "2027-01-04", "previousClose": 100, "lastTrial": {"price": px, "time": t}})
        with mock.patch.object(PO, "basket", lambda: [(k, k) for k in quotes]), mock.patch.object(PO.S, "get", fake):
            out = PO.trial()
        self.assertEqual((out["up"], out["down"], out["flat"], out["level"]), (2, 1, 0, "up"))


class NightTest(Base):
    def test_market_note_both_wordings(self):
        """fetch_data.py 寫的備註格式改了，這裡會先壞。"""
        for name in ("結算價", "收盤"):
            for sign, pts, level, pct in (("跌", 780, "down", -2.0), ("漲", 390, "up", 1.0), ("漲", 39, "flat", 0.1)):
                self.market(NIGHT.format(name, sign, pts))
                out = PO.night_from_market()
                self.assertEqual((out["level"], out["rows"][0]["pct"]), (level, pct))
                self.assertIn(name, out["verdict"])

    def quote(self, hh, mm):
        t = int(dt.datetime(2027, 1, 4, hh, mm, tzinfo=PO.TPE).timestamp())
        return {"data": [{"6": "39390", "11": "390", "56": "1.0", "21": "39000", "200007": t}]}

    def test_before_0845_uses_live_night_price(self):
        with self.get(self.quote(5, 0)):
            out = PO.night()
        self.assertEqual((out["level"], out["rows"][0]["price"]), ("up", 39390.0))

    def test_after_0845_day_session_is_not_night(self):
        """08:45 日盤開盤後的報價是日盤價：方向要看夜盤收盤（跌），不能看日盤最新價（漲）。"""
        self.market(NIGHT.format("結算價", "跌", 780))
        with self.get(self.quote(8, 57)):
            out = PO.night()
        self.assertEqual(out["level"], "down")
        self.assertEqual(out["rows"][1]["name"], "日盤最新（開盤後）")


class AdviceTest(Base):
    def vix(self, v):
        return [{"title": "VIX 恐慌指數", "rows": [{"price": v}]}]

    def picks(self, evs, day="2027-01-04"):
        self.put("backtest.json", {"generated_at": f"{day}T08:41:00+08:00"})
        self.put("picks.json", {"picks": [{"bt_ev": e} for e in evs]})

    def test_matrix(self):
        for v, score, level in ((15, 3, "go"), (15, 0, "reduce"), (15, -1, "reduce"), (22, 3, "reduce"), (22, 0, "wait"), (31, 5, "wait")):
            self.assertEqual(PO.advice(self.vix(v), score)["level"], level, (v, score))

    def test_all_picks_negative_means_wait(self):
        self.picks([-0.1, -0.5])
        self.assertEqual(PO.advice(self.vix(15), 3)["level"], "wait")
        self.picks([-0.1, 0.5])
        self.assertEqual(PO.advice(self.vix(15), 3)["level"], "go")
        self.picks([-0.1, -0.5], day="2026-12-31")     # 昨天的回測不算
        self.assertEqual(PO.advice(self.vix(15), 3)["level"], "go")

    def test_missing_vix(self):
        self.assertEqual(PO.advice([], 3)["level"], "go")


class MainTest(Base):
    def run_main(self, levels, fail=(), argv=("preopen.py",)):
        def mk(title, fname):
            def f():
                if fname in fail:
                    raise RuntimeError("timeout")
                return {"title": title, "level": levels.get(fname, "flat"), "verdict": f"新的 {title}", "rows": []}
            return f
        names = {"us_close": "美股收盤", "supply_chain": "美股科技供應鏈", "asia_fx": "亞洲早盤與匯率", "vix": "VIX 恐慌指數",
                 "night": "台指期夜盤", "trial": "試撮漲跌家數"}
        with contextlib.ExitStack() as st:
            for fn, title in names.items():
                st.enter_context(mock.patch.object(PO, fn, mk(title, fn)))
            st.enter_context(mock.patch.object(sys, "argv", list(argv)))
            st.enter_context(contextlib.redirect_stdout(io.StringIO()))
            PO.main()
        return json.loads((self.d / "preopen.json").read_text(encoding="utf-8"))

    def test_fields_reports_read(self):
        out = self.run_main({})
        self.assertEqual(set(out), {"generated_at", "summary", "score", "scope_note", "advice", "checks", "errors"})
        self.assertEqual(set(out["advice"]), {"level", "text", "reasons"})
        self.assertEqual([c["title"] for c in out["checks"]],
                         ["美股收盤", "美股科技供應鏈", "VIX 恐慌指數", "台指期夜盤", "亞洲早盤與匯率", "試撮漲跌家數"])

    def test_score_words(self):
        up = {"us_close": "up", "night": "up", "trial": "up"}
        self.assertEqual(self.run_main(up)["summary"], "開盤可能偏高")
        self.assertEqual(self.run_main({"us_close": "up", "night": "up"})["summary"], "開盤可能略高")
        self.assertEqual(self.run_main({k: "down" for k in up})["score"], -3)
        out = self.run_main({"vix": "warn"})
        self.assertEqual((out["score"], out["summary"]), (0, "開盤方向不明；VIX 偏高，當沖縮小部位"))

    def test_source_failure_keeps_old_and_marks_stale(self):
        self.put("preopen.json", {"generated_at": "2026-12-31T08:58:00+08:00",
                                  "checks": [{"title": "VIX 恐慌指數", "level": "flat", "verdict": "舊的", "rows": []}]})
        out = self.run_main({}, fail=("vix", "asia_fx"))
        vix = next(c for c in out["checks"] if c["title"].startswith("VIX"))
        self.assertEqual((vix["verdict"], vix["stale"]), ("舊的", True))
        self.assertNotIn("亞洲早盤與匯率", [c["title"] for c in out["checks"]])   # 沒有舊的就不補，不編數字
        self.assertEqual(len(out["errors"]), 2)

    def test_no_trial_keeps_todays_trial_only(self):
        for day, want in (("2027-01-04", "今天的試撮"), ("2026-12-31", "08:30 開始試撮，約 08:58 更新")):
            self.put("preopen.json", {"generated_at": f"{day}T08:35:00+08:00",
                                      "checks": [{"title": "試撮漲跌家數", "level": "up", "verdict": "今天的試撮", "rows": []}]})
            out = self.run_main({}, argv=("preopen.py", "--no-trial"))
            self.assertEqual(out["checks"][-1]["verdict"], want)

    def test_scope_note_without_validation(self):
        self.assertIn("擲硬幣", PO.scope_note())
        self.put("validation.json", {"sections": {"preopen": {"hit_gap_pct": 94.6, "hit_tx_open_close_pct": 49.2}}})
        self.assertIn("94.6%", PO.scope_note())


if __name__ == "__main__":
    unittest.main()
