#!/usr/bin/env python3
"""排程接力（keeper）：GitHub 的 cron 對這個 repo 很不準（12/17、12/18 盤前資料 10 點多才更新、盤後到晚上 8～10 點），
所以改成「一直有一班在等」：這支程式在 GitHub 上待命，到了下面表裡的時間，就用 workflow_dispatch 叫醒對應的工作；
快到 GitHub 單次 6 小時上限前，再叫醒下一班自己（GITHUB_TOKEN 觸發的 workflow_dispatch 是 GitHub 允許的例外）。

被叫醒的工作原本就會自己判斷「今天做過沒、時間到了沒」，所以重複叫醒也不會重複更新。
原本的 cron 全部保留當備援；這班斷掉時，下一個 cron 會把接力重新接起來。

要停掉：GitHub → Actions → 「排程接力」→ 右上角 … → Disable workflow。

環境變數：GH_TOKEN（workflow 自動給）、GITHUB_REPOSITORY、KEEPER_REF（預設 main）、
          DRY_RUN=1（只印出排程與會叫醒的工作，不真的叫醒；分支測試用）
"""
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import time

import tw_calendar as cal   # 同一個資料夾；只用標準函式庫

TZ = dt.timezone(dt.timedelta(hours=8))
REF = os.environ.get("KEEPER_REF") or "main"
DRY = bool(os.environ.get("DRY_RUN"))
BUDGET = float(os.environ.get("KEEPER_BUDGET_MIN") or 340) * 60   # workflow timeout 是 355 分鐘
HANDOFF_MARGIN = 6 * 60                                          # 結束前 6 分鐘交棒

# (台北時間, workflow 檔名, 傳給它的參數)；只在交易日（docs/data/holidays.json 的休市日不叫醒）
PLAN: list[tuple[dt.time, str, dict]] = [
    (dt.time(7, 40), "update-data.yml", {"mode": "scheduled"}),   # 盤前：它自己等到 08:23，再做 08:40 試撮檢查表
    (dt.time(8, 10), "update-data.yml", {"mode": "scheduled"}),   # 備援（前一班還在跑會排隊，之後看到做過就結束）
    (dt.time(8, 14), "track.yml", {}),                            # 固定五檔：加進前一晚美股，09:00 前鎖定
    (dt.time(8, 26), "paper-trade.yml", {}),                      # 模擬交易：開盤前寫下各策略部位（台指期 08:45、ETF 09:00 截止）
    (dt.time(8, 44), "predict-live.yml", {}),                     # 盤中預測（等到 09:00 開盤）
    (dt.time(8, 45), "kronos.yml", {}),                           # Kronos 日 K＋盤中
    (dt.time(15, 20), "update-data.yml", {"mode": "scheduled"}),  # 盤後：它自己等到 15:37，三大法人沒出來就重試到 17:30
    (dt.time(15, 52), "track.yml", {}),                           # 固定五檔對答案＋預測下一天
    (dt.time(17, 35), "track.yml", {}),                           # 備援
    (dt.time(17, 50), "paper-revenue.yml", {}),                   # 月營收 5 檔模擬：市值、換股日成交、訊號日寫決定
    (dt.time(18, 50), "update-data.yml", {"mode": "scheduled"}),  # 晚報 19:47 前最後一次檢查（做過就直接結束）
    (dt.time(21, 30), "paper-revenue.yml", {}),                   # 備援（做過就不會重做）
]


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


def log(msg: str) -> None:
    print(f"[{now():%m-%d %H:%M:%S}] {msg}", flush=True)


def dispatch(wf: str, inputs: dict) -> bool:
    cmd = ["gh", "workflow", "run", wf, "--ref", REF]
    for k, v in inputs.items():
        cmd += ["-f", f"{k}={v}"]
    if DRY:
        log("（測試，不執行）" + " ".join(cmd))
        return True
    for i in range(3):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0:
            log(f"已叫醒 {wf} {inputs or ''}")
            return True
        log(f"叫醒 {wf} 失敗（第 {i + 1} 次）：{(r.stderr or r.stdout).strip()[:200]}")
        time.sleep(20)
    return False


def upcoming(start: dt.datetime, end: dt.datetime) -> list[tuple[dt.datetime, str, dict]]:
    out = []
    d = start.date()
    while d <= end.date():
        if cal.is_trading_day(d):   # 週末和證交所公布的休市日不叫醒任何工作
            for t, wf, inp in PLAN:
                at = dt.datetime.combine(d, t, TZ)
                if start <= at < end:
                    out.append((at, wf, inp))
        d += dt.timedelta(days=1)
    return sorted(out, key=lambda x: x[0])


def main() -> int:
    t0 = now()
    # 剛好在某個時間點前幾秒被叫醒時，往前看 2 分鐘，免得漏掉
    stop = t0 + dt.timedelta(seconds=BUDGET - HANDOFF_MARGIN)
    jobs = upcoming(t0 - dt.timedelta(minutes=2), stop)
    log(f"這班待命到 {stop:%m-%d %H:%M}，期間要叫醒 {len(jobs)} 個工作")
    for at, wf, inp in jobs:
        log(f"  {at:%m-%d %a %H:%M} → {wf} {inp or ''}")
    failed = 0
    for at, wf, inp in jobs:
        wait = (at - now()).total_seconds()
        if wait > 0 and not DRY:
            time.sleep(wait)
        failed += not dispatch(wf, inp)
    rest = (stop - now()).total_seconds()
    if rest > 0 and not DRY:
        log(f"沒有其他工作，等 {rest / 60:.0f} 分鐘後交棒")
        time.sleep(rest)
    # 交棒：叫醒下一班自己
    ok = dispatch("keeper.yml", {})
    if not ok:
        log("交棒失敗；之後的 cron 會重新接起來")
    return 1 if (failed or not ok) else 0


if __name__ == "__main__":
    sys.exit(main())
