#!/usr/bin/env python3
"""月營收「第一次看到的數字」紀錄：查 FinMind 的月營收之後有沒有被改過。

研究和模擬都用 FinMind 的月營收，但不知道它存的是公司第一次公布的數字，還是之後更正過的。
這支程式每次跑（17:50、21:30 模擬交易後）輪流抓一批候選股票最近 13 個月的月營收：
  - 第一次看到某檔某月的營收 → 記下數字和看到的日期
  - 之後再看到同一筆、數字不一樣 → 記一筆修正（新舊差幾 %、哪天發現的）
只做紀錄，不改任何選股規則或預測。

FinMind 條款不准轉發原始資料，所以原始數字只放在 GitHub Actions 的快取（.cache/revlog/），
看板上只放統計（docs/data/paper/revenue/revenue_check.json：查了幾筆、改過幾筆、改了幾 %）。
每次最多 60 次請求、每次間隔 10 秒，加上兩條模擬線目前持有的股票每次都查。

用法：python scripts/revenue_log.py [--batch 60]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402
import tw_calendar as cal  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data" / "paper" / "revenue"
STORE = ROOT / ".cache" / "revlog" / "revenue_seen.json"
TZ = dt.timezone(dt.timedelta(hours=8))
GAP = 10.0


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


def load(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def update(store: dict, sid: str, rows: list[dict], today: str) -> list[dict]:
    """把一檔的月營收併進紀錄。回傳這次發現的修正。"""
    seen = store.setdefault("seen", {})
    found = []
    for r in rows:
        try:
            ym = f"{int(r['revenue_year'])}-{int(r['revenue_month']):02d}"
            v = float(r["revenue"])
        except (KeyError, TypeError, ValueError):
            continue
        key = f"{sid}:{ym}"
        ct = str(r.get("create_time") or "")[:10] or None   # FinMind 建這筆資料的日期（接近公布日）
        old = seen.get(key)
        if old is None:
            seen[key] = {"first": v, "first_seen": today, "last": v, "last_seen": today, "ct": ct}
            continue
        if v != old["last"]:
            rev = {"key": key, "old": old["last"], "new": v, "found": today, "first_seen": old["first_seen"],
                   "change_pct": round((v / old["last"] - 1) * 100, 3) if old["last"] else None,
                   "ct_old": old.get("ct"), "ct_new": ct}
            store.setdefault("revisions", []).append(rev)
            found.append(rev)
            old["last"] = v
        old["ct"] = ct or old.get("ct")
        old["last_seen"] = today
    return found


def formation_day(ym: str) -> dt.date:
    """這個營收月份會被哪一天的決定用到：次月 10 日後第一個交易日（收盤後決定）。"""
    y, m = int(ym[:4]), int(ym[5:7])
    y2, m2 = (y + 1, 1) if m == 12 else (y, m + 1)
    return cal.next_trading_day(dt.date(y2, m2, 10))


def ct_check(seen: dict) -> dict:
    """FinMind create_time（2026 年 4 月才有這個欄位）和決定日比：晚於決定日＝那天可能還看不到這筆。"""
    n = late = 0
    days = []
    for k, x in seen.items():
        ct = x.get("ct")
        if not ct:
            continue
        n += 1
        f = formation_day(k.split(":")[1])
        d = (dt.date.fromisoformat(ct) - f).days
        if d > 0:
            late += 1
            days.append(d)
    days.sort()
    return {"with_create_time": n, "created_after_decision_day": late,
            "median_days_late": days[len(days) // 2] if days else None}


def summary(store: dict, t: dt.datetime) -> dict:
    """只放統計，不放原始營收數字。"""
    seen = store.get("seen", {})
    revs = store.get("revisions", [])
    rechecked = sum(1 for x in seen.values() if x["last_seen"] > x["first_seen"])
    return {
        "generated_at": t.isoformat(timespec="minutes"),
        "started": store.get("started"),
        "stocks": len({k.split(":")[0] for k in seen}),
        "records": len(seen),
        "rechecked": rechecked,
        "revisions": len(revs),
        "revised_records": len({r["key"] for r in revs}),
        "recent": [{"stock": r["key"].split(":")[0], "month": r["key"].split(":")[1], "found": r["found"],
                    "first_seen": r["first_seen"], "change_pct": r["change_pct"],
                    "create_time_changed": r.get("ct_old") != r.get("ct_new")} for r in revs[-20:]],
        "create_time": ct_check(seen),
        "note": "第一次看到的數字從 " + str(store.get("started")) + " 開始記，之前的月份只能看到之後有沒有再被改；"
                "沒辦法知道 FinMind 在開始記之前是不是已經換成更正後的數字。",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=60)
    a = ap.parse_args()
    t = now()
    today = t.date().isoformat()
    store = load(STORE, {})
    store.setdefault("started", today)
    cands = [str(x) for x in load(OUT / "candidates.json", {}).get("ids") or []]
    held = []
    for f in ("summary.json", "summary_keep40.json"):
        held += [str(h["stock"]) for h in load(OUT / f, {}).get("holdings") or []]
    held = list(dict.fromkeys(held))
    rest = [c for c in cands if c not in held]
    i = int(store.get("cursor", 0)) % max(1, len(rest)) if rest else 0
    batch = held + (rest[i:] + rest[:i])[:max(0, a.batch - len(held))]
    store["cursor"] = i + max(0, a.batch - len(held))
    start = (t.date().replace(day=1) - dt.timedelta(days=400)).isoformat()
    found, done, last = [], 0, 0.0
    for sid in batch:
        wait = GAP - (time.time() - last)
        if wait > 0:
            time.sleep(wait)
        last = time.time()
        try:
            rows = P.fm("TaiwanStockMonthRevenue", sid, start)
        except Exception as e:  # noqa: BLE001
            if "限流" in str(e):
                print("FinMind 每小時上限，這次先停，下次接著抓", flush=True)
                break
            print(f"{sid} 讀取失敗：{type(e).__name__}", flush=True)
            continue
        found += update(store, sid, rows, today)
        done += 1
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    (OUT / "revenue_check.json").write_text(json.dumps(summary(store, t), ensure_ascii=False, indent=1) + "\n",
                                            encoding="utf-8")
    print(f"查了 {done} 檔，這次發現 {len(found)} 筆修正；累計 {len(store.get('seen', {}))} 筆", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
