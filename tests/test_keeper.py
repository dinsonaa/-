"""排程接力（keeper.py）：時間表、休市日、叫醒重試、交棒（不連網、不真的等）。"""
import datetime as dt
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import keeper as K  # noqa: E402

WF = ROOT / ".github" / "workflows"
CLOSED = {"2027-01-01": "開國紀念日"}


def at(y, m, d, hh=0, mm=0):
    return dt.datetime(y, m, d, hh, mm, tzinfo=K.TZ)


class PlanTest(unittest.TestCase):
    def test_every_target_can_be_woken(self):
        """時間表裡每個 workflow 檔案都在，而且真的可以被叫醒（有 workflow_dispatch）、收得下傳的參數。"""
        for _, wf, inputs in K.PLAN:
            p = WF / wf
            self.assertTrue(p.exists(), f"{wf} 不見了，排程接力會叫不到")
            text = p.read_text(encoding="utf-8")
            self.assertIn("workflow_dispatch", text, f"{wf} 不能被叫醒")
            for k in inputs:
                self.assertRegex(text, rf"(?m)^\s+{re.escape(k)}:", f"{wf} 沒有參數 {k}")
        self.assertTrue((WF / "keeper.yml").exists())

    def test_reports_deadlines(self):
        """早報 08:47、晚報 19:47 前一定有人去叫醒資料更新；模擬交易要在 08:45 前寫好決定。"""
        ups = [t for t, wf, _ in K.PLAN if wf == "update-data.yml"]
        self.assertTrue(any(t <= dt.time(8, 23) for t in ups))
        self.assertTrue(any(dt.time(13, 30) < t <= dt.time(15, 37) for t in ups))
        self.assertTrue(any(dt.time(18, 0) <= t < dt.time(19, 47) for t in ups))
        self.assertTrue(any(dt.time(8, 23) < t < dt.time(8, 45) for t, wf, _ in K.PLAN if wf == "paper-trade.yml"))

    def test_scheduled_mode(self):
        """資料更新要用 scheduled 模式叫醒：用 now 會不等時間直接抓，抓到還沒收盤的資料。"""
        for _, wf, inputs in K.PLAN:
            if wf == "update-data.yml":
                self.assertEqual(inputs, {"mode": "scheduled"})


class UpcomingTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(K.cal, "closed_days", lambda: CLOSED)
        p.start()
        self.addCleanup(p.stop)

    def test_holiday_and_weekend_are_silent(self):
        self.assertEqual(K.upcoming(at(2027, 1, 1), at(2027, 1, 4)), [])

    def test_full_trading_day(self):
        jobs = K.upcoming(at(2027, 1, 4), at(2027, 1, 5))
        self.assertEqual(len(jobs), len(K.PLAN))
        self.assertEqual([j[0] for j in jobs], sorted(j[0] for j in jobs))
        self.assertEqual((jobs[0][0], jobs[0][1]), (at(2027, 1, 4, 7, 40), "update-data.yml"))

    def test_window_edges(self):
        """頭包含、尾不包含：兩班交接時不會漏掉，也不會兩班都叫。"""
        a = K.upcoming(at(2027, 1, 4, 0, 0), at(2027, 1, 4, 8, 14))
        b = K.upcoming(at(2027, 1, 4, 8, 14), at(2027, 1, 5, 0, 0))
        self.assertEqual(len(a) + len(b), len(K.PLAN))
        self.assertEqual(b[0][1], "track.yml")


class DispatchTest(unittest.TestCase):
    def run_with(self, codes):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            return SimpleNamespace(returncode=codes[len(calls) - 1], stderr="boom", stdout="")
        with mock.patch.object(K.subprocess, "run", fake), mock.patch.object(K.time, "sleep", lambda s: None), \
                mock.patch.object(K, "DRY", False), mock.patch.object(K, "log", lambda m: None):
            ok = K.dispatch("update-data.yml", {"mode": "scheduled"})
        return ok, calls

    def test_retry_then_ok(self):
        ok, calls = self.run_with([1, 0])
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], ["gh", "workflow", "run", "update-data.yml", "--ref", K.REF, "-f", "mode=scheduled"])

    def test_gives_up_after_three(self):
        ok, calls = self.run_with([1, 1, 1])
        self.assertFalse(ok)
        self.assertEqual(len(calls), 3)


class MainTest(unittest.TestCase):
    def go(self, start, fail=()):
        """假時鐘：sleep 只把時間往前推。回傳（結束碼, 叫醒紀錄）。"""
        clock, woke = [start], []

        def sleep(s):
            clock[0] += dt.timedelta(seconds=s)

        def dispatch(wf, inp):
            woke.append((clock[0], wf))
            return wf not in fail
        with mock.patch.object(K, "now", lambda: clock[0]), mock.patch.object(K.time, "sleep", sleep), \
                mock.patch.object(K, "dispatch", dispatch), mock.patch.object(K, "log", lambda m: None), \
                mock.patch.object(K, "DRY", False), mock.patch.object(K, "BUDGET", 340 * 60), \
                mock.patch.object(K.cal, "closed_days", lambda: CLOSED):
            return K.main(), woke

    def test_wakes_on_time_and_hands_off(self):
        rc, woke = self.go(at(2027, 1, 4, 5, 0))
        self.assertEqual(rc, 0)
        self.assertEqual(woke[0], (at(2027, 1, 4, 7, 40), "update-data.yml"))
        self.assertEqual(woke[-1], (at(2027, 1, 4, 10, 34), "keeper.yml"))   # 340 分鐘 − 6 分鐘後交棒

    def test_started_just_late_still_covers(self):
        """07:41 才開始（晚了 1 分鐘）：往前看 2 分鐘，07:40 那個照樣叫醒。"""
        _, woke = self.go(at(2027, 1, 4, 7, 41))
        self.assertEqual(woke[0], (at(2027, 1, 4, 7, 41), "update-data.yml"))

    def test_holiday_only_hands_off(self):
        rc, woke = self.go(at(2027, 1, 1, 6, 0))
        self.assertEqual([w for _, w in woke], ["keeper.yml"])
        self.assertEqual(rc, 0)

    def test_one_failure_does_not_stop_the_rest(self):
        rc, woke = self.go(at(2027, 1, 4, 7, 30), fail=("track.yml",))
        self.assertEqual(rc, 1)
        self.assertIn("predict-live.yml", [w for _, w in woke])
        self.assertEqual(woke[-1][1], "keeper.yml")


if __name__ == "__main__":
    unittest.main()
