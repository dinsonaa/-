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


# ---------- 1b. 美股科技供應鏈＋台積電 ADR 溢價 ----------
SUPPLY = [("輝達", "USS:NVDA:STOCK"), ("蘋果", "USS:AAPL:STOCK"), ("超微", "USS:AMD:STOCK"), ("博通", "USS:AVGO:STOCK"),
          ("美光", "USS:MU:STOCK"), ("高通", "USS:QCOM:STOCK"), ("艾司摩爾", "USS:ASML:STOCK")]


def quotes(codes: list[str]) -> dict:
    r = S.get("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/" + ",".join(codes), timeout=20)
    r.raise_for_status()
    return {x["0"]: x for x in r.json().get("data", []) if isinstance(x, dict)}


def supply_chain() -> dict:
    got = quotes([c for _, c in SUPPLY] + ["USS:TSM:STOCK", "FX:USDTWD:FOREX"])
    rows = []
    for name, code in SUPPLY:
        x = got.get(code)
        if x and x.get("56") is not None:
            rows.append({"name": name, "price": x.get("6"), "pct": round(float(x["56"]), 2)})
    if not rows:
        raise RuntimeError("鉅亨沒有美股個股報價")
    avg = sum(r["pct"] for r in rows) / len(rows)
    ups = sum(r["pct"] > 0 for r in rows)
    # 台積電 ADR 溢價：1 股 ADR = 5 股台股
    prem = None
    adr, fx = got.get("USS:TSM:STOCK"), got.get("FX:USDTWD:FOREX")
    tw = None
    try:
        key = os.environ.get("FUGLE_API_KEY") or "dummy"
        q = S.get("https://api.fugle.tw/marketdata/v1.0/stock/intraday/quote/2330", headers={"X-API-KEY": key}, timeout=10).json()
        tw = q.get("previousClose") if q.get("date") == f"{now():%Y-%m-%d}" else q.get("closePrice") or q.get("lastPrice")
    except Exception:  # noqa: BLE001
        pass
    if adr and fx and tw and adr.get("6") and fx.get("6"):
        prem = (float(adr["6"]) * float(fx["6"]) / 5 / float(tw) - 1) * 100
        rows.append({"name": "台積電 ADR 溢價", "price": f"{prem:+.1f}%", "pct": None})
    note = f"；台積電 ADR 溢價 {prem:+.1f}%" if prem is not None else ""
    if avg >= 1.5 and ups >= 5:
        verdict, level = f"台股相關美國科技股普漲（{ups}/{len(rows) - (prem is not None)} 檔漲，平均 {fmt_pct(avg)}）{note}，電子股容易開高", "up"
    elif avg <= -1.5 and ups <= 2:
        verdict, level = f"台股相關美國科技股普跌（平均 {fmt_pct(avg)}）{note}，電子股容易開低", "down"
    else:
        verdict, level = f"美國科技股漲跌互見（平均 {fmt_pct(avg)}）{note}", "flat"
    return {"title": "美股科技供應鏈", "level": level, "verdict": verdict, "rows": rows}


# ---------- 1c. 亞洲早盤與匯率 ----------
def asia_fx() -> dict:
    got = quotes(["GI:NKY:INDEX", "GI:KOSPI:INDEX", "FX:USDTWD:FOREX", "GI:DXY:INDEX"])
    rows, idx = [], []
    for name, code in (("日經 225", "GI:NKY:INDEX"), ("南韓 KOSPI", "GI:KOSPI:INDEX")):
        x = got.get(code)
        if x and x.get("56") is not None:
            t = dt.datetime.fromtimestamp(x["200007"], TPE) if x.get("200007") else None
            live = bool(t and t.date() == now().date() and t.hour >= 8)
            rows.append({"name": name + ("" if live else "（前一日）"), "price": x.get("6"), "pct": round(float(x["56"]), 2)})
            if live:
                idx.append(float(x["56"]))
    fx = got.get("FX:USDTWD:FOREX"); dxy = got.get("GI:DXY:INDEX")
    twd = None
    if fx and fx.get("6") is not None:
        chg = float(fx.get("11") or 0)
        twd = -chg   # 美元兌台幣下跌＝台幣升值
        rows.append({"name": "美元/台幣", "price": fx["6"], "pct": round(float(fx.get("56") or 0), 2)})
    if dxy and dxy.get("6") is not None:
        rows.append({"name": "美元指數", "price": dxy["6"], "pct": round(float(dxy.get("56") or 0), 2)})
    parts, score = [], 0
    if idx:
        a = sum(idx) / len(idx)
        parts.append(f"日韓開盤平均 {fmt_pct(a)}")
        score += 1 if a >= 0.7 else -1 if a <= -0.7 else 0
    else:
        parts.append("日韓還沒開盤（08:00 開）")
    if twd is not None:
        if twd >= 0.05:
            parts.append(f"台幣升值 {twd:.3f}，外資偏向匯入"); score += 1
        elif twd <= -0.05:
            parts.append(f"台幣貶值 {-twd:.3f}，外資偏向匯出"); score -= 1
        else:
            parts.append("台幣持平")
    level = "up" if score >= 1 else "down" if score <= -1 else "flat"
    return {"title": "亞洲早盤與匯率", "level": level, "verdict": "，".join(parts), "rows": rows}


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
    """先用鉅亨網台指期近月報價（夜盤收盤後就是夜盤結果，漲跌相對前一個日盤的結算價，和 market.csv 用同一個基準）；失敗才讀 market.csv。"""
    try:
        r = S.get("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/TWF:TXF:FUTURES", timeout=20)
        r.raise_for_status()
        x = r.json()["data"][0]
        price, chg, pct, ref = float(x["6"]), float(x["11"]), float(x["56"]), x.get("21")
        t = dt.datetime.fromtimestamp(x["200007"], TPE)
        # 08:45 日盤開盤後，鉅亨的近月報價就是日盤價了，不能再當成夜盤結果（12/21 08:57 就把日盤價標成夜盤）。
        # 這時改用 market.csv 的夜盤收盤（跟前一個日盤結算價比），日盤最新價另外列一行。
        if t.date() == now().date() and t.time() >= dt.time(8, 45):
            day_row = {"name": "日盤最新（開盤後）", "price": price, "pct": round(pct, 2),
                       "time": f"鉅亨 {t:%m/%d %H:%M}，比日盤結算價 {ref}"}
            return night_from_market(extra_rows=[day_row])
        pts = abs(chg)
        if pct >= 0.5:
            verdict, level = f"夜盤比日盤結算價漲 {pts:.0f} 點（{fmt_pct(pct)}），開盤偏多", "up"
        elif pct <= -0.5:
            verdict, level = f"夜盤比日盤結算價跌 {pts:.0f} 點（{fmt_pct(pct)}），開盤偏空", "down"
        else:
            verdict, level = f"夜盤和日盤結算價差不多（{fmt_pct(pct)}），開盤方向不明", "flat"
        return {"title": "台指期夜盤", "level": level, "verdict": verdict,
                "rows": [{"name": "台指期近月", "price": price, "pct": round(pct, 2),
                          "time": f"鉅亨 {t:%m/%d %H:%M}，日盤結算價 {ref}"}]}
    except Exception as e:
        print(f"鉅亨台指期失敗（{e}），改讀 market.csv")
    return night_from_market()


def night_from_market(extra_rows: list[dict] | None = None) -> dict:
    """market.csv 的夜盤收盤（資料更新時從 FinMind 抓，已跟前一個日盤結算價比好）。"""
    m = {r["metric"]: r for r in csv.DictReader(open(DATA / "market.csv", encoding="utf-8"))}
    ns, live = m.get("台指期夜盤收盤"), m.get("台指期即時價")
    if not ns:
        raise RuntimeError("market.csv 沒有夜盤資料")
    rows = [{"name": "夜盤收盤", "price": float(ns["value"]), "pct": None, "time": ns["note"]}]
    if extra_rows:
        rows += extra_rows
    elif live:
        rows.append({"name": "最新報價", "price": float(live["value"]), "pct": None, "time": live["note"]})
    mt = re.search(r"較日盤(結算價|收盤)\s*([\d.]+)\s*(漲|跌)\s*([\d.]+)", ns["note"])
    if mt:
        ref_name, day_close, sign, pts = mt.group(1), float(mt.group(2)), mt.group(3), float(mt.group(4))
        diff = pts if sign == "漲" else -pts
        pct = diff / day_close * 100
        rows[0]["pct"] = round(pct, 2)
        if pct >= 0.5:
            verdict, level = f"夜盤比日盤{ref_name}漲 {pts:.0f} 點（{fmt_pct(pct)}），開盤偏多", "up"
        elif pct <= -0.5:
            verdict, level = f"夜盤比日盤{ref_name}跌 {pts:.0f} 點（{fmt_pct(pct)}），開盤偏空", "down"
        else:
            verdict, level = f"夜盤和日盤{ref_name}差不多（{fmt_pct(pct)}），開盤方向不明", "flat"
    else:
        verdict, level = f"夜盤收盤 {ns['value']} 點", "flat"
    return {"title": "台指期夜盤", "level": level, "verdict": verdict, "rows": rows}


def scope_note() -> str:
    """方向分數只適合看「開盤跳空」：規則驗證（validation.json，每週六更新）顯示開盤後到收盤的方向約五成。"""
    try:
        p = json.loads((DATA / "validation.json").read_text(encoding="utf-8"))["sections"]["preopen"]
        gap, oc = p.get("hit_gap_pct"), p.get("hit_tx_open_close_pct")
        night = ((p.get("baselines") or {}).get("night_sign_gap_same_days") or {}).get("hit")
        if gap is not None and oc is not None:
            return (f"這個分數只看開盤會開高或開低：過去一年有方向的日子猜對 {gap:g}%"
                    + (f"（只看夜盤也有 {night:g}%）" if night is not None else "")
                    + f"；開盤後到收盤只猜對 {oc:g}%，不能拿來決定盤中做多或做空。")
    except Exception:  # noqa: BLE001
        pass
    return "這個分數只看開盤會開高或開低；開盤後到收盤的方向跟擲硬幣差不多，不能拿來決定盤中做多或做空。"


def advice(checks: list[dict], score: int) -> dict:
    """把檢查表濃縮成一句白話建議：正常操作／縮小部位／觀望。
    規則（可調）：
      VIX ≥ 30 → 觀望；VIX 20～30 → 縮小部位
      方向分數 −1～+1（方向不明）→ 縮小部位；VIX 偏高又方向不明 → 觀望
      今日 5 檔停利停損回測期望值全部為負 → 觀望（當沖）；部分為負 → 提醒只做期望值為正的"""
    reasons, level = [], 0          # 0 正常、1 縮小部位、2 觀望
    vix_c = next((c for c in checks if c["title"].startswith("VIX")), None)
    v = None
    if vix_c and vix_c.get("rows"):
        try:
            v = float(vix_c["rows"][0]["price"])
        except (TypeError, ValueError, KeyError):
            v = None
    if v is not None and v >= 30:
        level = 2; reasons.append(f"VIX {v:.1f} ≥ 30，市場恐慌")
    elif v is not None and v >= 20:
        level = 1; reasons.append(f"VIX {v:.1f} 超過 20，波動大")
    if -1 <= score <= 1:
        reasons.append(f"各項指標方向分歧（分數 {score:+d}）")
        level = 2 if level >= 1 else 1
    try:
        bt = json.loads((DATA / "backtest.json").read_text(encoding="utf-8"))
        pk = json.loads((DATA / "picks.json").read_text(encoding="utf-8"))
        evs = [p.get("bt_ev") for p in pk.get("picks", []) if p.get("bt_ev") is not None]
        if bt.get("generated_at", "")[:10] == f"{now():%Y-%m-%d}" and evs:
            neg = sum(e <= 0 for e in evs)
            if neg == len(evs):
                level = 2; reasons.append(f"今日 {len(evs)} 檔停利停損回測期望值全部為負")
            elif neg:
                reasons.append(f"今日 5 檔有 {neg} 檔回測期望值為負（網頁已標 ⚠），只做期望值為正的")
    except Exception:  # noqa: BLE001
        pass
    if level == 2:
        text = "建議今天觀望，或只用平常一半以下的部位"
    elif level == 1:
        text = "建議縮小部位（平常的一半），停損照設好"
    else:
        text = "可以照平常部位操作，停損照設好"
    return {"level": ["go", "reduce", "wait"][level], "text": text, "reasons": reasons}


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
    steps = [("美股收盤", us_close), ("美股科技供應鏈", supply_chain), ("亞洲早盤與匯率", asia_fx),
             ("VIX 恐慌指數", vix), ("台指期夜盤", night)]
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
    order = ["美股收盤", "美股科技供應鏈", "VIX 恐慌指數", "台指期夜盤", "亞洲早盤與匯率", "試撮漲跌家數"]
    checks.sort(key=lambda c: order.index(c["title"]) if c["title"] in order else 9)
    score = sum({"up": 1, "down": -1}.get(c["level"], 0) for c in checks)
    warn = any(c["level"] == "warn" or (c["title"].startswith("VIX") and c["level"] == "down") for c in checks)
    summary = ("開盤可能偏高" if score >= 3 else "開盤可能偏低" if score <= -3 else "開盤可能略高" if score == 2
               else "開盤可能略低" if score == -2 else "開盤方向不明") + ("；VIX 偏高，當沖縮小部位" if warn else "")
    out = {"generated_at": now().isoformat(timespec="seconds"), "summary": summary, "score": score,
           "scope_note": scope_note(), "advice": advice(checks, score), "checks": checks, "errors": errors}
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(summary, "→", out["advice"]["text"], "；".join(out["advice"]["reasons"]))
    for c in checks:
        print(f"- {c['title']}：{c['verdict']}")
    for e in errors:
        print(f"! {e}")


if __name__ == "__main__":
    main()
