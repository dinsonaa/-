#!/usr/bin/env python3
"""排程守門員：讓每天兩次更新準時、而且一定會跑到。

GitHub 的排程（cron）常常延遲好幾個小時（12/18 盤後那次到晚上都還沒跑）。
所以我們提早排好幾個時段，每次被叫醒就：
  1. 判斷這次是盤前（中午前）還是盤後
  2. 這個時段今天已經更新過 → 直接結束
  3. 還沒到目標時間（盤前 08:23、盤後 15:37）→ 先等到那個時間
  4. 執行 fetch_data.py，存回 GitHub
  5. 盤後：證交所三大法人有時 15:30 後才公布，抓不到就每 10 分鐘重試，最晚到 17:30

環境變數 RUN_NOW=1（手動按 Run workflow）：不等、不檢查，直接跑一次。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

TZ = dt.timezone(dt.timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
STATUS = ROOT / "docs" / "data" / "status.json"
TARGET = {"pre": dt.time(8, 23), "post": dt.time(15, 37)}
POST_DEADLINE = dt.time(17, 30)


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


def log(msg: str) -> None:
    print(f"[{now():%H:%M:%S}] {msg}", flush=True)


def sh(*cmd: str, check: bool = True) -> int:
    return subprocess.run(cmd, cwd=ROOT, check=check).returncode


def read_status() -> dict:
    try:
        return json.loads(STATUS.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def sync() -> None:
    """拿 GitHub 上最新的 main（其他自動程式也會存檔）。"""
    sh("git", "pull", "--rebase", "--autostash", "-q", "origin", "main", check=False)


def save(msg: str) -> None:
    sh("git", "add", "docs/data")
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
        log("資料沒有變化")
        return
    sh("git", "commit", "-q", "-m", msg)
    for i in range(6):
        if sh("git", "push", "-q", "origin", "HEAD:main", check=False) == 0:
            log("已存回 GitHub")
            return
        time.sleep(5 * (i + 1))
        sh("git", "pull", "--rebase", "-q", "origin", "main", check=False)
    raise SystemExit("存回 GitHub 失敗")


def mark_done(session: str, sessions: dict) -> None:
    st = read_status()
    st["sessions"] = {**sessions, session: now().date().isoformat()}
    STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def fetch() -> dict:
    rc = sh(sys.executable, "scripts/fetch_data.py", check=False)
    st = read_status()
    log(f"fetch_data 結束碼 {rc}，交易日 {st.get('trade_date')}，錯誤 {len(st.get('errors', []))} 個")
    return st


def main() -> int:
    run_now = bool(os.environ.get("RUN_NOW"))
    t = now()
    session = "pre" if t.hour < 12 else "post"
    sync()
    sessions = read_status().get("sessions", {})
    today = t.date().isoformat()
    if not run_now and sessions.get(session) == today:
        log(f"今天的{'盤前' if session == 'pre' else '盤後'}更新已完成，這次略過")
        return 0

    if not run_now:
        target = dt.datetime.combine(t.date(), TARGET[session], TZ)
        wait = (target - now()).total_seconds()
        if wait > 0:
            log(f"等到 {target:%H:%M} 再更新（約 {wait / 60:.0f} 分鐘）")
            time.sleep(wait)

    while True:
        sync()
        sessions = read_status().get("sessions", {})
        st = fetch()
        missing_inst = any(e.startswith("三大法人") for e in st.get("errors", []))
        retry = (not run_now and session == "post" and st.get("trade_date") == today
                 and missing_inst and now().time() < POST_DEADLINE)
        if not retry and not run_now:
            mark_done(session, sessions)
        else:
            st["sessions"] = sessions
            STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        save(f"資料更新 {now():%Y-%m-%d %H:%M}")
        if not retry:
            return 0
        log("三大法人還沒公布，10 分鐘後重試")
        time.sleep(600)


if __name__ == "__main__":
    sys.exit(main())
