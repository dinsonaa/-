#!/usr/bin/env python3
"""月營收「第一次看到的數字」紀錄：查 FinMind 的月營收之後有沒有被改過。

研究和模擬都用 FinMind 的月營收，但不知道它存的是公司第一次公布的數字，還是之後更正過的。
這支程式每次跑（17:50、21:30 模擬交易後）輪流抓一批候選股票最近 13 個月的月營收：
  - 第一次看到某檔某月的營收 → 記下數字和看到的日期
  - 之後再看到同一筆、數字不一樣 → 記一筆修正（新舊差幾 %、哪天發現的）
只做紀錄，不改任何選股規則或預測。

FinMind 條款不准轉發原始資料，所以原始數字只放在 GitHub Actions 的快取（.cache/revlog/），
看板上只放統計（docs/data/paper/revenue/revenue_check.json：查了幾筆、改過幾筆、改了幾 %）。
快取 7 天沒用就會被 GitHub 刪掉（例如春節休市），所以另外把每筆的「指紋」存進 repo
（docs/data/paper/revenue/revenue_fp.json）：第一次看到的日期、FinMind 建立日期，和只有 3 個字的指紋
（看不出原始數字）。快取不見時從指紋接回去：開始日期和筆數不會歸零，之後數字變了
還是認得出來（只是算不出改了幾 %），revenue_check.json 會寫出哪天快取不見。
每次最多 60 次請求、每次間隔 10 秒，加上兩條模擬線目前持有的股票每次都查。

用法：python scripts/revenue_log.py [--batch 60]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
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
FP = OUT / "revenue_fp.json"
TZ = dt.timezone(dt.timedelta(hours=8))
GAP = 10.0


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


def load(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


FP_KIND = "sha256-3hex"


def fingerprint(key: str, v: float) -> str:
    """看不出原始數字的指紋：SHA-256 只留 3 個十六進位字（4,096 種）。
    數字變了，指紋有 4,095/4,096 的機會跟著變；反過來從指紋猜不回營收（同一個指紋對應非常多種數字）。
    不用金鑰：這個 repo 的 FinMind 金鑰沒有設定（12/29 發現），用金鑰的話指紋做不出來。"""
    return hashlib.sha256(f"{key}:{float(v)!r}".encode()).hexdigest()[:3]


def to_fp(store: dict) -> dict:
    """要存進 repo 的部分：沒有任何原始營收數字。"""
    return {"note": "月營收第一次看到的日期和指紋（HMAC，看不出原始數字），快取不見時用來接回紀錄。",
            "started": store.get("started"), "cursor": store.get("cursor", 0), "fp_kind": FP_KIND,
            "cache_lost": store.get("cache_lost", []),
            "seen": {k: [x["first_seen"], x["last_seen"], x.get("ct"),
                         fingerprint(k, x["last"]) if x.get("last") is not None else x.get("fp"),
                         fingerprint(k, x["first"]) if x.get("first") is not None else x.get("first_fp")]
                     for k, x in sorted(store.get("seen", {}).items())},
            "revisions": [{k: r.get(k) for k in ("key", "found", "first_seen", "change_pct", "ct_old", "ct_new")}
                          for r in store.get("revisions", [])]}


def from_fp(doc: dict, today: str) -> dict:
    """快取不見：從 repo 裡的指紋接回去。原始數字（last）是空的，之後用指紋比。"""
    same_key = doc.get("fp_kind") == FP_KIND
    seen = {k: {"first": None, "first_seen": v[0], "last": None, "last_seen": v[1], "ct": v[2],
                "fp": v[3] if same_key else None, "first_fp": v[4] if same_key else None}
            for k, v in (doc.get("seen") or {}).items()}
    return {"started": doc.get("started"), "cursor": doc.get("cursor", 0), "seen": seen,
            "revisions": list(doc.get("revisions") or []),
            "cache_lost": list(doc.get("cache_lost") or []) + [today] + ([] if same_key else [f"{today} 指紋格式不同，舊指紋不能比"])}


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
        fp = fingerprint(key, v)
        old = seen.get(key)
        if old is None:
            seen[key] = {"first": v, "first_seen": today, "last": v, "last_seen": today, "ct": ct, "fp": fp, "first_fp": fp}
            continue
        if old.get("last") is None:            # 從指紋接回來的：沒有原始數字，只能比指紋
            changed = bool(old.get("fp") and fp and fp != old["fp"])
        else:
            changed = v != old["last"]
        if changed:
            rev = {"key": key, "old": old.get("last"), "new": v, "found": today, "first_seen": old["first_seen"],
                   "change_pct": round((v / old["last"] - 1) * 100, 3) if old.get("last") else None,
                   "ct_old": old.get("ct"), "ct_new": ct}
            store.setdefault("revisions", []).append(rev)
            found.append(rev)
        if changed or old.get("last") is None:
            old["last"] = v
            old["fp"] = fp or old.get("fp")
        old["ct"] = ct or old.get("ct")
        old["last_seen"] = today
    return found


def formation_day(ym: str) -> dt.date:
    """這個營收月份會被哪一天的決定用到：次月 10 日後第一個交易日（收盤後決定）。"""
    y, m = int(ym[:4]), int(ym[5:7])
    y2, m2 = (y + 1, 1) if m == 12 else (y, m + 1)
    d = cal.next_trading_day(dt.date(y2, m2, 10))
    if dt.date(y2, m2, 1) >= dt.date(2027, 1, 1) and not cal.is_trading_day(dt.date(y2, m2, 10)):
        d = cal.next_trading_day(d)   # 和 paper_revenue.formation_day 同一個規則（2027 年 1 月起）
    return d


CT_FROM = "2026-04"   # FinMind 2026-04-20～21 才加 create_time，2、3 月的是那兩天補建的，不算


def ct_check(seen: dict) -> dict:
    """FinMind create_time 和決定日比：晚於決定日＝那天可能還看不到這筆。
    只算 2026 年 4 月以後的營收（2、3 月是 FinMind 加這個欄位時補建的，日期不代表公布日）。
    另外分開算「10 日遇假日、期限順延到決定日當天」的月份。"""
    n = late = late_hol = n_hol = 0
    days = []
    for k, x in seen.items():
        ct = x.get("ct")
        ym = k.split(":")[1]
        if not ct or ym < CT_FROM:
            continue
        f = formation_day(ym)
        y, m = int(ym[:4]), int(ym[5:7])
        tenth = dt.date(y + 1, 1, 10) if m == 12 else dt.date(y, m + 1, 10)
        hol = not cal.is_trading_day(tenth)
        n += 1
        n_hol += hol
        d = (dt.date.fromisoformat(ct) - f).days
        if d > 0:
            late += 1
            late_hol += hol
            days.append(d)
    days.sort()
    return {"from_month": CT_FROM, "with_create_time": n, "created_after_decision_day": late,
            "holiday_month_records": n_hol, "holiday_month_late": late_hol,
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
        "cache_lost": store.get("cache_lost", []),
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
    doc = load(FP, {})
    if not store.get("seen") and doc.get("seen"):
        print("快取裡沒有月營收紀錄，從 repo 的指紋接回去（原始數字之後重新記）", flush=True)
        store = from_fp(doc, today)
    elif doc.get("started") and store.get("started") and doc["started"] < store["started"]:
        store["started"] = doc["started"]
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
    if store.get("seen"):
        FP.write_text(json.dumps(to_fp(store), ensure_ascii=False, separators=(",", ":")).replace('],"', '],\n"') + "\n",
                      encoding="utf-8")
    (OUT / "revenue_check.json").write_text(json.dumps(summary(store, t), ensure_ascii=False, indent=1) + "\n",
                                            encoding="utf-8")
    print(f"查了 {done} 檔，這次發現 {len(found)} 筆修正；累計 {len(store.get('seen', {}))} 筆", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
