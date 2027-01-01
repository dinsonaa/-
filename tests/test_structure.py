"""看板的結構：沒有斷掉的連結、頁面讀的資料檔都在、共用算法只有一份。"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS, SCRIPTS = ROOT / "docs", ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import ta  # noqa: E402

MOVED = {"report.html"}   # 只剩轉址，讓舊書籤打得開
PAGES = sorted(p for p in DOCS.glob("*.html") if p.name not in MOVED)


class PagesTest(unittest.TestCase):
    def test_links_and_data_files_exist(self):
        for p in PAGES:
            s = p.read_text(encoding="utf-8")
            refs = set(re.findall(r'(?:href|src)="([\w./-]+\.(?:html|js|css|csv|json))"', s))
            refs |= set(re.findall(r'[`"\'](data/[\w./-]+\.(?:json|csv))', s))
            self.assertTrue(refs, p.name)
            for r in refs:
                self.assertTrue((DOCS / r).exists(), f"{p.name} 用到 {r}，但檔案不在")

    def test_front_page_csv_files_exist(self):
        s = (DOCS / "index.html").read_text(encoding="utf-8")
        names = re.findall(r'load\("(\w+)"\)', s)
        names += re.findall(r'"(\w+)"', re.search(r"\[([^\]]+)\]\.map\(load\)", s).group(1))
        self.assertGreater(len(names), 8)
        for n in names:
            self.assertTrue((DOCS / "data" / f"{n}.csv").exists(), n)


class ScorecardTest(unittest.TestCase):
    def test_main_lines_still_exist(self):
        """模擬成績首先列的那幾條要對得上真的有在記錄的策略，改名時不會悄悄少一條。"""
        import paper_trade as PT
        s = (DOCS / "scorecard.html").read_text(encoding="utf-8")
        keys = re.findall(r'"([\w-]+)"', re.search(r"const MAIN = \[([^\]]+)\]", s).group(1))
        self.assertEqual(len(keys), 5)
        for k in keys:
            self.assertIn(k, PT.ALL_KEYS + ["mine_equal"])


class MenuTest(unittest.TestCase):
    """每一頁都用同一份選單和樣式；新增頁面忘了放進選單，這裡會提醒。"""

    def test_every_page_in_menu(self):
        nav = (DOCS / "nav.js").read_text(encoding="utf-8")
        listed = re.findall(r'\["(\w+\.html)"', nav)
        self.assertEqual(sorted(listed), sorted(p.name for p in PAGES))

    def test_every_page_uses_shared_menu_and_style(self):
        for p in PAGES:
            s = p.read_text(encoding="utf-8")
            self.assertRegex(s, r'<body>\n<script src="nav\.js"></script>', p.name)
            self.assertIn('<link rel="stylesheet" href="site.css">', s, p.name)
            self.assertNotIn(":root {", s, f"{p.name} 又抄了一份共用樣式")


class OutsideReadersTest(unittest.TestCase):
    """早報、晚報、18:30 檢查會讀的檔案（它們不在這個 repo 裡，刪檔前只有這裡會提醒）。"""

    FILES = ("holidays.json status.json health.json preopen.json picks.json holdings.json market.csv fut_oi.csv signals.csv "
             "events.csv stocks.csv taiex.csv extra.json predict/spreads.csv predict/cost_spreads.csv track/latest.json "
             "scorecard/scorecard.json paper/log.csv paper/revenue/summary.json paper/revenue/summary_keep40.json "
             "report/latest.json research.json validation.json").split()

    def test_exist(self):
        for f in self.FILES:
            self.assertTrue((DOCS / "data" / f).exists(), f"{f} 不見了，早晚報或 18:30 檢查會讀不到")

    def test_backstop_workflows(self):
        for w in ("update-data.yml", "predict-live.yml"):   # 08:13 的備援會用檔名叫醒這兩個
            self.assertIn("workflow_dispatch", (ROOT / ".github" / "workflows" / w).read_text(encoding="utf-8"))


class OneCopyTest(unittest.TestCase):
    def test_shared_indicators(self):
        for name in ("research.py", "holdings.py"):
            s = (SCRIPTS / name).read_text(encoding="utf-8")
            self.assertNotRegex(s, r"(?m)^def (sma|rsi|ema_list)\(", f"{name} 又抄了一份指標算法，請用 ta.py")

    def test_rsi(self):
        self.assertIsNone(ta.rsi([1.0] * 14))
        self.assertEqual(ta.rsi([float(i) for i in range(20)]), 100.0)
        self.assertAlmostEqual(ta.rsi([10.0, 11.0] * 20), 50, delta=5)

    def test_levels(self):
        rows = [{"high": 10 + (i % 10 == 5), "low": 9 - (i % 10 == 0)} for i in range(60)]
        sup, res = ta.levels(rows, 9.5)
        self.assertEqual(([x[0] for x in sup], [x[0] for x in res]), ([9.0, 8.0], [10.0, 11.0]))


if __name__ == "__main__":
    unittest.main()
