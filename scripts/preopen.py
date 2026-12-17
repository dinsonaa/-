"""開盤前檢查表：美股收盤、VIX、試撮漲跌家數、台指期夜盤 → docs/data/preopen.json

- 美股：鉅亨網報價（道瓊、那斯達克、S&P 500、費半、台積電 ADR）
- VIX：FinMind 日資料（^VIX）
- 試撮漲跌家數：前一交易日成交金額前 50 檔上市股（證交所 OpenAPI），用富果報價的試撮價（lastTrial）和昨收比
  —— 富果全市場快照要付費方案，所以用 50 檔權值股當樣本
- 台指期夜盤：鉅亨網台指期近月報價（失敗時讀 docs/data/market.csv）

用法：python scripts/preopen.py [--no-trial]
環境變數：FUGLE_API_KEY（試撮用）、FINMIND_TOKEN（選用）
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
TPE = dt.timezone(dt.timedelta(hours=8))
S = requests.Session()
S.headers["User-Agent"] = "tw-dashboard-bot"


def now() -> dt.datetime:
    return dt.datetime.now(TPE)


def fmt_pct(x: float) -> str:
    return f"{x:+.2f}%"


# ---------- 1. 美股收盤 ----------
US = [("道瓊", "GI:DJI:INDEX"), ("那斯達克", "GI:IXIC:INDEX"), ("S&P 500", "GI:INX:INDEX"),
      ("費城半導體", "GI:SOX:INDEX"), ("台積電 ADR", "USS:TSM:STOCK")]


def us_close() -> dict:
    r = S.get("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/" + ",".join(c for _, c in US), timeout=20)
    r.raise_for_status()
    got = {x["0"]: x for x in r.json().get("data", [])}
    rows = []
    for name, code in US:
        x = got.get(code)
        if not x or x.get("56") is None:
            continue
        t = dt.datetime.fromtimestamp(x["200007"], TPE) if x.get("200007") else None
        rows.append({"name": name, "price": x.get("6"), "pct": round(float(x["56"]), 2),
                     "time": t.strftime("%m/%d %H:%M") if t else ""})
    key = [r["pct"] for r in rows if r["name"] in ("那斯達克", "S&P 500", "費城半導體")]
    avg = sum(key) / len(key) if key else 0
    if avg >= 1:
        verdict, level = f"美股大漲（主要指數平均 {fmt_pct(avg)}），台股容易開高", "up"
    elif avg <= -1:
        verdict, level = f"美股大跌（主要指數平均 {fmt_pct(avg)}），台股容易開低", "down"
    else:
        verdict, level = f"美股漲跌不大（平均 {fmt_pct(avg)}），對開盤影響有限", "flat"
    return {"title": "美股收盤", "level": level, "verdict": verdict, "rows": rows}


# ---------- 2. VIX ----------
def vix() -> dict:
    params = {"dataset": "USStockPrice", "data_id": "^VIX", "start_date": str(now().date() - dt.timedelta(days=14))}
    if os.environ.get("FINMIND_TOKEN"):
        params["token"] = os.environ["FINMIND_TOKEN"]
    r = S.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=30)
    r.raise_for_status()
    d = r.json().get("data", [])
    if not d:
        raise RuntimeError("FinMind 沒有 VIX 資料")
    last, prev = d[-1], d[-2] if len(d) > 1 else None
    v = float(last["Close"])
    chg = v - float(prev["Close"]) if prev else 0
    if v >= 30:
        verdict, level = f"VIX {v:.1f}，市場恐慌，盤中容易劇烈震盪，當沖部位減半或觀望", "down"
    elif v >= 20:
        verdict, level = f"VIX {v:.1f} 超過 20，市場緊張，盤中容易大震盪，當沖要縮小部位", "warn"
    else:
        verdict, level = f"VIX {v:.1f}，市場情緒平穩", "flat"
    return {"title": "VIX 恐慌指數", "level": level, "verdict": verdict,
            "rows": [{"name": "VIX", "price": v, "pct": None, "change": round(chg, 2), "time": last["date"]}]}


# ---------- 3. 試撮漲跌家數 ----------
def basket(n: int = 50) -> list[tuple[str, str]]:
    r = S.get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=30)
    r.raise_for_status()
    rows = [x for x in r.json() if len(x["Code"]) == 4 and not x["Code"].startswith("0") and x.get("TradeValue")]
    rows.sort(key=lambda x: -float(x["TradeValue"] or 0))
    return [(x["Code"], x["Name"]) for x in rows[:n]]


def trial() -> dict:
    key = os.environ.get("FUGLE_API_KEY") or "dummy"
    today = f"{now():%Y-%m-%d}"
    up = down = flat = 0
    movers = []
    names = basket()
    for code, name in names:
        t0 = time.time()
        try:
            r = S.get(f"https://api.fugle.tw/marketdata/v1.0/stock/intraday/quote/{code}",
                      headers={"X-API-KEY": key}, timeout=10)
            q = r.json() if r.ok else {}
        except requests.RequestException:
            q = {}
        lt, ref = (q.get("lastTrial") or {}), q.get("previousClose") or q.get("referencePrice")
        ts = dt.datetime.fromtimestamp(lt["time"] / 1e6, TPE) if lt.get("time") else None
        if q.get("date") == today and ts and ts.date() == now().date() and ts.hour == 8 and lt.get("price") and ref:
            pct = (lt["price"] / ref - 1) * 100
            up += pct > 0; down += pct < 0; flat += pct == 0
            movers.append({"name": f"{code} {name}", "price": lt["price"], "pct": round(pct, 2)})
        time.sleep(max(0.0, 1.05 - (time.time() - t0)))   # 富果每分鐘 60 次上限
    n = up + down + flat
    if not n:
        return {"title": "試撮漲跌家數", "level": "na", "verdict": "還沒有今天的試撮資料（08:30 才開始試撮）", "rows": []}
    share = up / n
    if share >= 0.65:
        verdict, level = f"權值 {n} 檔試撮：{up} 漲 {down} 跌 {flat} 平，普漲開盤", "up"
    elif down / n >= 0.65:
        verdict, level = f"權值 {n} 檔試撮：{up} 漲 {down} 跌 {flat} 平，普跌開盤", "down"
    else:
        verdict, level = f"權值 {n} 檔試撮：{up} 漲 {down} 跌 {flat} 平，漲跌分歧", "flat"
    movers.sort(key=lambda x: -abs(x["pct"]))
    return {"title": "試撮漲跌家數", "level": level, "verdict": verdict, "up": up, "down": down, "flat": flat,
            "rows": movers[:6]}


# ---------- 4. 台指期夜盤 ----------
def night() -> dict:
    """先用鉅亨網台指期近月報價（夜盤收盤後就是夜盤結果，漲跌相對前一日盤結算）；失敗才讀 market.csv。"""
    try:
        r = S.get("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/TWF:TXF:FUTURES", timeout=20)
        r.raise_for_status()
        x = r.json()["data"][0]
        price, chg, pct, ref = float(x["6"]), float(x["11"]), float(x["56"]), x.get("21")
        t = dt.datetime.fromtimestamp(x["200007"], TPE)
        pts = abs(chg)
        if pct >= 0.5:
            verdict, level = f"夜盤比日盤收盤漲 {pts:.0f} 點（{fmt_pct(pct)}），開盤偏多", "up"
        elif pct <= -0.5:
            verdict, level = f"夜盤比日盤收盤跌 {pts:.0f} 點（{fmt_pct(pct)}），開盤偏空", "down"
        else:
            verdict, level = f"夜盤和日盤收盤差不多（{fmt_pct(pct)}），開盤方向不明", "flat"
        return {"title": "台指期夜盤", "level": level, "verdict": verdict,
                "rows": [{"name": "台指期近月", "price": price, "pct": round(pct, 2),
                          "time": f"鉅亨 {t:%m/%d %H:%M}，日盤收盤 {ref}"}]}
    except Exception as e:
        print(f"鉅亨台指期失敗（{e}），改讀 market.csv")
    m = {r["metric"]: r for r in csv.DictReader(open(DATA / "market.csv", encoding="utf-8"))}
    ns, live = m.get("台指期夜盤收盤"), m.get("台指期即時價")
    if not ns:
        raise RuntimeError("market.csv 沒有夜盤資料")
    rows = [{"name": "夜盤收盤", "price": float(ns["value"]), "pct": None, "time": ns["note"]}]
    if live:
        rows.append({"name": "最新報價", "price": float(live["value"]), "pct": None, "time": live["note"]})
    mt = re.search(r"較日盤收盤\s*([\d.]+)\s*(漲|跌)\s*([\d.]+)", ns["note"])
    if mt:
        day_close, sign, pts = float(mt.group(1)), mt.group(2), float(mt.group(3))
        diff = pts if sign == "漲" else -pts
        pct = diff / day_close * 100
        rows[0]["pct"] = round(pct, 2)
        if pct >= 0.5:
            verdict, level = f"夜盤比日盤收盤漲 {pts:.0f} 點（{fmt_pct(pct)}），開盤偏多", "up"
        elif pct <= -0.5:
            verdict, level = f"夜盤比日盤收盤跌 {pts:.0f} 點（{fmt_pct(pct)}），開盤偏空", "down"
        else:
            verdict, level = f"夜盤和日盤收盤差不多（{fmt_pct(pct)}），開盤方向不明", "flat"
    else:
        verdict, level = f"夜盤收盤 {ns['value']} 點", "flat"
    return {"title": "台指期夜盤", "level": level, "verdict": verdict, "rows": rows}


def main() -> None:
    no_trial = "--no-trial" in sys.argv
    old, old_time = {}, ""
    p = DATA / "preopen.json"
    if p.exists():
        try:
            pj = json.loads(p.read_text(encoding="utf-8"))
            old, old_time = {c["title"]: c for c in pj.get("checks", [])}, pj.get("generated_at", "")
        except Exception:
            pass
    checks, errors = [], []
    steps = [("美股收盤", us_close), ("VIX 恐慌指數", vix), ("台指期夜盤", night)]
    if not no_trial:
        steps.insert(2, ("試撮漲跌家數", trial))
    for title, fn in steps:
        try:
            checks.append(fn())
        except Exception as e:
            errors.append(f"{title}：{type(e).__name__} {e}"[:200])
            if title in old:
                checks.append({**old[title], "stale": True})
    if no_trial and "試撮漲跌家數" not in [c["title"] for c in checks]:
        # 今天已經有試撮結果就保留，不要被沒有試撮的更新蓋掉
        prev = old.get("試撮漲跌家數")
        same_day = old_time[:10] == f"{now():%Y-%m-%d}"
        if prev and same_day and prev.get("level") != "na":
            checks.insert(2, prev)
        else:
            checks.insert(2, {"title": "試撮漲跌家數", "level": "na", "verdict": "08:30 開始試撮，約 08:58 更新", "rows": []})
    order = ["美股收盤", "VIX 恐慌指數", "試撮漲跌家數", "台指期夜盤"]
    checks.sort(key=lambda c: order.index(c["title"]) if c["title"] in order else 9)
    score = sum({"up": 1, "down": -1}.get(c["level"], 0) for c in checks)
    warn = any(c["level"] == "warn" or (c["title"].startswith("VIX") and c["level"] == "down") for c in checks)
    summary = ("偏多開盤" if score >= 2 else "偏空開盤" if score <= -2 else "方向不明") + \
              ("；VIX 偏高，當沖縮小部位" if warn else "")
    out = {"generated_at": now().isoformat(timespec="seconds"), "summary": summary, "score": score,
           "checks": checks, "errors": errors}
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(summary)
    for c in checks:
        print(f"- {c['title']}：{c['verdict']}")
    for e in errors:
        print(f"! {e}")


if __name__ == "__main__":
    main()
