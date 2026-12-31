#!/usr/bin/env python3
"""排程守門員：讓每天兩次更新準時、而且一定會跑到。

GitHub 的排程（cron）常常延遲好幾個小時（12/18 盤後那次到晚上都還沒跑）。
所以我們提早排好幾個時段，每次被叫醒就：
  1. 判斷這次是盤前（中午前）還是盤後
  2. 這個時段今天已經更新過 → 直接結束
  3. 還沒到目標時間（盤前 08:23、盤後 15:37）→ 先等到那個時間
  4. 執行 fetch_data.py，存回 GitHub
  5. 盤前：接著產生開盤前檢查表（preopen.py），08:40 再用試撮資料更新一次，
     趕在 08:47 早報之前完成
  6. 盤後：證交所三大法人有時 15:30 後才公布，抓不到就每 10 分鐘重試，最晚到 17:30
     （19:47 晚報之前一定完成）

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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tw_calendar as cal  # noqa: E402

TZ = dt.timezone(dt.timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
STATUS = ROOT / "docs" / "data" / "status.json"
TARGET = {"pre": dt.time(8, 23), "post": dt.time(15, 37)}
TRIAL_AT = dt.time(8, 40)   # 試撮 08:30 開始；08:40 更新檢查表，08:47 早報前完成
POST_DEADLINE = dt.time(17, 30)
MAX_WAIT = 5.7 * 3600   # GitHub 單次最多跑 6 小時（workflow 設 355 分鐘）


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
    if sh("git", "pull", "--rebase", "--autostash", "-q", "origin", "main", check=False) != 0:
        sh("git", "rebase", "--abort", check=False)


def save(msg: str) -> None:
    sh("git", "add", "docs/data")
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
        log("資料沒有變化")
        return
    sh("git", "commit", "-q", "-m", msg)
    for i in range(6):
        if sh("git", "push", "-q", "origin", "HEAD:main", check=False) == 0:
            log("已存回 GitHub")
            if os.environ.get("SAVED_FLAG"):   # 告訴 workflow 這次真的存了新資料（要叫醒下游）
                Path(os.environ["SAVED_FLAG"]).write_text(msg, encoding="utf-8")
            return
        time.sleep(5 * (i + 1))
        # 同一個檔案被其他工作（例如盤中預測的停利停損回測）先存了：以這次的新資料為準，
        # 合併失敗就放棄這次合併、下一輪重試，不要讓資料夾卡在合併到一半的狀態
        if sh("git", "pull", "--rebase", "-X", "theirs", "-q", "origin", "main", check=False) != 0:
            sh("git", "rebase", "--abort", check=False)
    raise SystemExit("存回 GitHub 失敗")


def mark_done(session: str, sessions: dict) -> None:
    st = read_status()
    st["sessions"] = {**sessions, session: now().date().isoformat()}
    STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def fetch() -> dict:
    rc = sh(sys.executable, "scripts/fetch_data.py", check=False)
    # 補充資料（融資融券、選擇權、櫃買、總經、行事曆、月營收、重大訊息）；失敗不影響主資料
    sh(sys.executable, "scripts/fetch_extra.py", check=False)
    st = read_status()
    log(f"fetch_data 結束碼 {rc}，交易日 {st.get('trade_date')}，錯誤 {len(st.get('errors', []))} 個")
    return st


def sleep_until(at: dt.time) -> None:
    target = dt.datetime.combine(now().date(), at, TZ)
    wait = (target - now()).total_seconds()
    if wait > 0:
        log(f"等到 {target:%H:%M}（約 {wait / 60:.0f} 分鐘）")
        time.sleep(wait)


def preopen(trial: bool) -> None:
    """開盤前檢查表（另一支程式 scripts/preopen.py 產生）。"""
    if not (ROOT / "scripts" / "preopen.py").exists():
        return
    sync()
    args = [sys.executable, "scripts/preopen.py"] + ([] if trial else ["--no-trial"])
    rc = subprocess.run(args, cwd=ROOT).returncode
    log(f"開盤前檢查表（{'含試撮' if trial else '不含試撮'}）結束碼 {rc}")
    save(f"開盤前檢查表 {now():%Y-%m-%d %H:%M}")


def health() -> None:
    """資料健康檢查（scripts/health.py）：每次跑完都更新 health.json，早晚報與看板會讀。失敗不影響其他。"""
    try:
        sync()
        subprocess.run([sys.executable, "scripts/health.py"], cwd=ROOT, check=False)
        save(f"資料健康檢查 {now():%Y-%m-%d %H:%M}")
    except BaseException as e:  # noqa: BLE001
        log(f"資料健康檢查失敗：{e}")


OTC_RETRIES = 3   # 上櫃行情逾時：盤後每 10 分鐘再抓一次，最多 3 次（被拒絕或限流就不再試）


def otc_transient(st: dict) -> bool:
    """這次的上櫃行情是不是因為逾時或連線中斷才缺（看 fetch_data 寫的 otc_missing）。
    舊版沒有這個欄位的 status.json（例如 12/28 那次）不補抓，免得改到已經記下的今日 5 檔。"""
    return (st.get("otc_missing") or {}).get("reason") == "timeout"


EXTRA = ROOT / "docs" / "data" / "extra.json"
TPEX_RETRIES = 3   # 櫃買指數、櫃買法人逾時：盤後每 10 分鐘只重抓補充資料，最多 3 次


def tpex_transient(today: str) -> bool:
    """今天的補充資料裡，櫃買指數或櫃買法人是不是因為逾時或連線中斷才缺。"""
    try:
        x = json.loads(EXTRA.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return x.get("trade_date") == today and (x.get("tpex_missing") or {}).get("reason") == "timeout"


def fetch_extra_only() -> None:
    """只重抓補充資料（fetch_extra.py）：不動收盤資料、今日 5 檔、當沖候選。"""
    rc = sh(sys.executable, "scripts/fetch_extra.py", check=False)
    log(f"補充資料重抓結束碼 {rc}")


def main() -> int:
    run_now = bool(os.environ.get("RUN_NOW"))
    t = now()
    sync()
    if os.environ.get("EXTRA_ONLY"):
        # 手動補抓補充資料（例如休市日補前一個交易日的櫃買法人）：交易日照 taiex.csv 最後一天，不叫醒下游
        os.environ.pop("SAVED_FLAG", None)
        fetch_extra_only()
        save(f"補抓補充資料 {now():%Y-%m-%d %H:%M}")
        health()
        return 0
    sessions = read_status().get("sessions", {})
    today = t.date().isoformat()
    if not run_now and not cal.is_trading_day(t.date()):
        log(f"今天休市（{cal.holiday_name(t.date()) or '週末'}），不更新")
        return 0
    if run_now:
        session = "pre" if t.hour < 12 else "post"
    elif t.hour < 12 and sessions.get("pre") != today:
        session = "pre"
    elif sessions.get("post") != today:
        session = "post"
    else:
        st0 = read_status()
        evening = dt.time(17, 0) <= t.time() < dt.time(20, 0)
        if not run_now and evening and st0.get("trade_date") == today and not otc_transient(st0) and tpex_transient(today):
            log("櫃買指數或櫃買法人之前逾時沒抓到，晚報前只重抓補充資料")
            fetch_extra_only()
            save(f"補抓櫃買法人 {now():%Y-%m-%d %H:%M}")
            health()
            return 0
        if (not run_now and st0.get("trade_date") == today and otc_transient(st0) and evening):
            # 18:50 那班：盤後上櫃行情因為逾時還缺著，再抓一次（當沖候選、今日 5 檔會跟著重算；
            # 成績單只記隔天 09:00 前最後一版的 5 檔，所以不會改到已經記下的紀錄）
            log("上櫃行情之前逾時沒抓到，晚報前再抓一次")
            st = fetch()
            st["sessions"] = sessions
            STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            save(f"補抓上櫃行情 {now():%Y-%m-%d %H:%M}")
        else:
            log("今天的盤前、盤後更新都已完成，這次略過")
        health()   # 18:50 那班：晚報 19:47 前再確認一次各份資料
        return 0

    if not run_now:
        wait = (dt.datetime.combine(t.date(), TARGET[session], TZ) - now()).total_seconds()
        if wait > MAX_WAIT:
            log(f"離{'盤前' if session == 'pre' else '盤後'}更新還有 {wait / 3600:.1f} 小時，超過單次可等的時間，交給之後的排程")
            return 0
        sleep_until(TARGET[session])

    otc_tries = 0
    while True:
        sync()
        sessions = read_status().get("sessions", {})
        st = fetch()
        missing_inst = any(e.startswith("三大法人") for e in st.get("errors", []))
        # 盤後：證交所還沒出今天的收盤（交易日還停在昨天）或三大法人還沒公布 → 先不算完成，10 分鐘後再抓。
        # 以前只有「三大法人缺」才重試，證交所晚出收盤時會把昨天的資料當成今天的盤後更新，直接結束。
        # 休市日交易日不會變，重試到 17:30 就停，不影響其他東西。
        not_out = st.get("trade_date") != today and cal.is_trading_day(t.date())
        otc_retry = otc_transient(st) and otc_tries < OTC_RETRIES
        retry = (not run_now and session == "post" and (missing_inst or not_out or otc_retry)
                 and now().time() < POST_DEADLINE)
        if retry and otc_retry and not (missing_inst or not_out):
            otc_tries += 1
        if not retry and not run_now:
            mark_done(session, sessions)
        else:
            st["sessions"] = sessions
            STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        save(f"資料更新 {now():%Y-%m-%d %H:%M}")
        if not retry:
            break
        log(("今天的收盤資料還沒出來" if not_out else "三大法人還沒公布" if missing_inst else f"上櫃行情逾時（第 {otc_tries} 次重試）")
            + "，10 分鐘後重試")
        time.sleep(600)

    # 盤後：櫃買指數或櫃買法人逾時（收盤資料已經存好了）→ 每 10 分鐘只重抓補充資料，最多 3 次，被拒絕或限流就不再試
    tries = 0
    while (not run_now and session == "post" and tries < TPEX_RETRIES and tpex_transient(today)
           and now().time() < POST_DEADLINE):
        tries += 1
        log(f"櫃買指數或櫃買法人逾時，10 分鐘後只重抓補充資料（第 {tries} 次）")
        time.sleep(600)
        sync()
        fetch_extra_only()
        save(f"補抓櫃買法人 {now():%Y-%m-%d %H:%M}")

    if session == "pre":
        preopen(trial=False)
        if not run_now and now().time() < dt.time(9, 0):
            sleep_until(TRIAL_AT)
            preopen(trial=True)
    health()
    return 0


if __name__ == "__main__":
    sys.exit(main())
