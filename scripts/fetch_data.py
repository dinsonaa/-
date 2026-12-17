#!/usr/bin/env python3
"""台股儀表板資料自動更新程式。

直接向公開 API 抓資料（不用瀏覽器、不用 Claude），輸出成儀表板用的 CSV：
  docs/data/taiex.csv     加權指數日收盤（近 6 個月）       ← 證交所 MI_5MINS_HIST
  docs/data/market.csv    今日大盤、籌碼、美股、匯率、夜盤   ← 證交所 / FinMind / 鉅亨 / Yahoo
  docs/data/fut_oi.csv    外資台指期淨部位                   ← FinMind
  docs/data/stocks.csv    重點個股與 ETF 行情                ← Yahoo 日線（缺當日時以證交所補上）
  docs/data/daytrade.csv  當沖候選股（成交金額前 22 檔）     ← 證交所 / 櫃買 OpenAPI + Yahoo
  docs/data/intraday_1m.csv  當沖模擬用 1 分 K（盤後才更新） ← Yahoo
  docs/data/signals.csv   加碼與停損訊號（依規則自動判斷）
  docs/data/status.json   這次更新的時間與錯誤紀錄

recs.csv（推薦清單）與 events.csv（重要事件）屬於人工判斷，程式不會改動。

任何一個來源失敗時，該部分保留上一次的資料，其他部分照常更新。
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

TZ = dt.timezone(dt.timedelta(hours=8))
DATA = Path(__file__).resolve().parent.parent / "docs" / "data"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
FINMIND_TOKEN = os.environ.get("FINMIND_TOKEN", "").strip()

ERRORS: list[str] = []
NOW = dt.datetime.now(TZ)


# ---------------------------------------------------------------- 小工具
def log(msg: str) -> None:
    print(f"[{dt.datetime.now(TZ):%H:%M:%S}] {msg}", flush=True)


def fail(section: str, exc: Exception) -> None:
    msg = f"{section}: {type(exc).__name__}: {exc}"
    ERRORS.append(msg)
    log("⚠ " + msg)


def get_json(url: str, params: dict | None = None, tries: int = 3, pause: float = 0.0):
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=25)
            if r.status_code == 429:
                raise RuntimeError("HTTP 429 太頻繁")
            r.raise_for_status()
            if pause:
                time.sleep(pause)
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url} 讀取失敗：{last}")


def num(x) -> float | None:
    if x is None:
        return None
    s = str(x).replace(",", "").replace("+", "").replace("X", "").strip()
    if s in ("", "--", "---", "-", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def roc_date(s: str) -> dt.date:
    """'115/12/16' 或 '1151216' → 2026-12-16"""
    s = s.strip()
    if "/" in s:
        y, m, d = s.split("/")
    else:
        y, m, d = s[:-4], s[-4:-2], s[-2:]
    return dt.date(int(y) + 1911, int(m), int(d))


def r2(x: float | None, n: int = 2):
    return None if x is None else round(x, n)


def fmt(x) -> str:
    if x is None:
        return ""
    if isinstance(x, float):
        if x.is_integer() and abs(x) >= 1000:
            return str(int(x))
        return f"{x:.2f}".rstrip("0").rstrip(".") if abs(x) < 1e6 else f"{x:.0f}"
    return str(x)


def md(d: dt.date) -> str:
    return f"{d.month}/{d.day}"


def read_csv(name: str) -> list[dict]:
    p = DATA / name
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(name: str, fields: list[str], rows: list[dict]) -> None:
    p = DATA / name
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: fmt(r.get(k)) for k in fields})
    log(f"寫入 {name}（{len(rows)} 列）")


def months_back(n: int) -> list[dt.date]:
    out, y, m = [], NOW.year, NOW.month
    for _ in range(n):
        out.append(dt.date(y, m, 1))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


# ---------------------------------------------------------------- 證交所
def twse_taiex_ohlc(n_months: int = 13) -> list[dict]:
    """每日加權指數開高低收（證交所 MI_5MINS_HIST），由舊到新。"""
    rows = []
    for m in months_back(n_months):
        j = get_json("https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST",
                     {"date": m.strftime("%Y%m%d"), "response": "json"}, pause=2.5)
        if j.get("stat") != "OK":
            continue
        for d in j.get("data", []):
            rows.append({"date": roc_date(d[0]), "open": num(d[1]), "high": num(d[2]),
                         "low": num(d[3]), "close": num(d[4])})
    rows.sort(key=lambda r: r["date"])
    if not rows:
        raise RuntimeError("證交所沒有回傳指數資料")
    return rows


def twse_turnover(day: dt.date) -> float | None:
    """當日成交金額（元），證交所 FMTQIK。"""
    j = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK",
                 {"date": day.strftime("%Y%m01"), "response": "json"}, pause=2.5)
    for d in j.get("data", []):
        if roc_date(d[0]) == day:
            return num(d[2])
    return None


def twse_institutional(day: dt.date) -> dict:
    """三大法人買賣超（元），證交所 BFI82U。"""
    j = get_json("https://www.twse.com.tw/rwd/zh/fund/BFI82U",
                 {"type": "day", "dayDate": day.strftime("%Y%m%d"), "response": "json"}, pause=2.5)
    if j.get("stat") != "OK":
        raise RuntimeError(f"BFI82U {day} 沒有資料：{j.get('stat')}")
    out = {}
    for name, _buy, _sell, diff in j["data"]:
        out[name.strip()] = num(diff)
    return out


def official_quotes() -> dict[str, dict]:
    """上市（證交所 OpenAPI）+ 上櫃（櫃買 OpenAPI）當日全部個股行情。"""
    quotes: dict[str, dict] = {}
    try:
        for r in get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"):
            close = num(r.get("ClosingPrice"))
            if close is None:
                continue
            chg = num(r.get("Change")) or 0.0
            quotes[r["Code"].strip()] = {
                "name": r.get("Name", "").strip(), "market": "上市",
                "date": roc_date(r["Date"]) if r.get("Date") else None,
                "open": num(r.get("OpeningPrice")), "high": num(r.get("HighestPrice")),
                "low": num(r.get("LowestPrice")), "close": close, "prev_close": r2(close - chg),
                "volume": (num(r.get("TradeVolume")) or 0) / 1000, "value": num(r.get("TradeValue")) or 0,
            }
    except Exception as e:  # noqa: BLE001
        fail("上市行情 OpenAPI", e)
    try:
        for r in get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"):
            code = (r.get("SecuritiesCompanyCode") or r.get("Code") or "").strip()
            close = num(r.get("Close"))
            if not code or close is None:
                continue
            chg = num(r.get("Change")) or 0.0
            quotes[code] = {
                "name": (r.get("CompanyName") or r.get("Name") or "").strip(), "market": "上櫃",
                "date": roc_date(r["Date"]) if r.get("Date") else None,
                "open": num(r.get("Open")), "high": num(r.get("High")), "low": num(r.get("Low")),
                "close": close, "prev_close": r2(close - chg),
                "volume": (num(r.get("TradingShares")) or 0) / 1000,
                "value": num(r.get("TransactionAmount")) or 0,
            }
    except Exception as e:  # noqa: BLE001
        fail("上櫃行情 OpenAPI", e)
    return quotes


# ---------------------------------------------------------------- FinMind
def finmind(dataset: str, data_id: str, start: dt.date) -> list[dict]:
    params = {"dataset": dataset, "data_id": data_id, "start_date": start.isoformat()}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    j = get_json("https://api.finmindtrade.com/api/v4/data", params)
    if j.get("status") not in (200, "200", None):
        raise RuntimeError(f"FinMind {dataset}: {j.get('msg')}")
    return j.get("data", [])


def foreign_futures_oi(start: dt.date) -> list[tuple[dt.date, int]]:
    out = []
    for r in finmind("TaiwanFuturesInstitutionalInvestors", "TX", start):
        if "外資" not in r.get("institutional_investors", ""):
            continue
        net = int(r["long_open_interest_balance_volume"]) - int(r["short_open_interest_balance_volume"])
        out.append((dt.date.fromisoformat(r["date"]), net))
    return sorted(out)


def night_session(start: dt.date) -> dict | None:
    rows = [r for r in finmind("TaiwanFuturesDaily", "TX", start)
            if re.fullmatch(r"\d{6}", str(r.get("contract_date", "")).strip()) and num(r.get("close"))]
    night = [r for r in rows if r.get("trading_session") == "after_market"]
    if not night:
        return None
    last_day = max(r["date"] for r in night)
    cands = [r for r in night if r["date"] == last_day]
    n = min(cands, key=lambda r: r["contract_date"])
    day_rows = [r for r in rows if r.get("trading_session") == "position"
                and r["contract_date"] == n["contract_date"] and r["date"] <= last_day]
    day = max(day_rows, key=lambda r: r["date"]) if day_rows else None
    return {"date": dt.date.fromisoformat(last_day), "contract": n["contract_date"],
            "close": num(n["close"]), "day_close": num(day["close"]) if day else None}


# ---------------------------------------------------------------- 鉅亨網
def cnyes_txf() -> dict | None:
    j = get_json("https://ws.api.cnyes.com/ws/api/v1/charting/history",
                 {"resolution": "1", "symbol": "TWF:TXF:FUTURES", "quote": "1"})
    d = j.get("data") or {}
    closes, times = d.get("c") or [], d.get("t") or []
    if not closes or not times:
        return None
    i = max(range(len(times)), key=lambda k: times[k])
    return {"price": float(closes[i]), "time": dt.datetime.fromtimestamp(times[i], TZ)}


# ---------------------------------------------------------------- Yahoo
def yahoo(sym: str, rng: str = "1y", interval: str = "1d") -> dict:
    last = None
    for host in ("query1", "query2"):
        try:
            j = get_json(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}",
                         {"range": rng, "interval": interval}, tries=2, pause=0.4)
            res = (j.get("chart") or {}).get("result")
            if not res:
                raise RuntimeError(f"Yahoo {sym} 無資料")
            res = res[0]
            q = res["indicators"]["quote"][0]
            bars = []
            for k, t in enumerate(res.get("timestamp") or []):
                c = q["close"][k]
                if c is None:
                    continue
                bars.append({"time": dt.datetime.fromtimestamp(t, TZ), "open": q["open"][k],
                             "high": q["high"][k], "low": q["low"][k], "close": c,
                             "volume": q["volume"][k] or 0})
            if not bars:
                raise RuntimeError(f"Yahoo {sym} 無有效 K 棒")
            return {"meta": res.get("meta", {}), "bars": bars}
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(str(last))


def tw_daily(code: str, quotes: dict, rng: str = "1y") -> tuple[list[dict], str]:
    """台股日線。Yahoo 缺當日 K 棒時，用證交所／櫃買官方收盤補上。"""
    q = quotes.get(code)
    suffixes = [".TWO", ".TW"] if q and q["market"] == "上櫃" else [".TW", ".TWO"]
    data, err = None, None
    for s in suffixes:
        try:
            data = yahoo(code + s, rng)
            break
        except Exception as e:  # noqa: BLE001
            err = e
    if data is None:
        raise RuntimeError(f"{code}: {err}")
    bars = [{**b, "date": b["time"].date()} for b in data["bars"]]
    # 合併同日（Yahoo 偶爾會多一根盤中 K）
    dedup: dict[dt.date, dict] = {}
    for b in bars:
        dedup[b["date"]] = b
    bars = [dedup[k] for k in sorted(dedup)]
    if q and q.get("date") and bars and q["date"] > bars[-1]["date"]:
        bars.append({"date": q["date"], "open": q["open"], "high": q["high"], "low": q["low"],
                     "close": q["close"], "volume": q["volume"] * 1000})
    elif q and q.get("date") and bars and q["date"] == bars[-1]["date"]:
        bars[-1]["close"] = q["close"]  # 以官方收盤為準
    market = q["market"] if q else ("上櫃" if data["meta"].get("exchangeName") == "TWO" else "上市")
    return bars, market


def pct(a, b):
    return None if a is None or not b else (a / b - 1) * 100


def ma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


# ---------------------------------------------------------------- 各區塊
def build_taiex(ohlc: list[dict]) -> None:
    keep = ohlc[-126:]
    write_csv("taiex.csv", ["date", "close"], [{"date": r["date"].isoformat(), "close": r["close"]} for r in keep])


def build_market(ohlc, extra: dict) -> list[dict]:
    old = {r["metric"]: r for r in read_csv("market.csv")}
    order = list(old) or []
    new: dict[str, dict] = {}

    def put(metric, value, unit, note=""):
        if value is None:
            return
        new[metric] = {"metric": metric, "value": value, "unit": unit, "note": note}
        if metric not in order:
            order.append(metric)

    if ohlc:
        t, y = ohlc[-1], ohlc[-2]
        d = t["date"]
        chg = r2(t["close"] - y["close"])
        rng = r2(t["high"] - t["low"])
        put("加權指數收盤", t["close"], "點", f"{md(d)} 收盤")
        put("今日漲跌", chg, "點", f"盤中高 {t['high']:.0f}、低 {t['low']:.0f}，振幅 {rng:.0f} 點")
        put("今日漲跌幅", r2(pct(t["close"], y["close"])), "%", "")
        prior = ohlc[-61:-1]
        pl = min(prior, key=lambda r: r["low"])
        note = (f"跌破 {md(pl['date'])} 前低 {pl['low']:.0f}，為近 3 個月新低" if t["low"] < pl["low"]
                else f"近 3 個月低點 {pl['low']:.0f}（{md(pl['date'])}）")
        put("盤中低點", t["low"], "點", note)
        peak = max(ohlc, key=lambda r: r["high"])
        put("波段高點", peak["high"], "點", f"{peak['date'].isoformat()} 盤中（近 1 年最高）")
    for k, v in extra.items():
        put(*v)
    rows = [new.get(m) or old.get(m) for m in order]
    rows = [r for r in rows if r]
    write_csv("market.csv", ["metric", "value", "unit", "note"], rows)
    return rows


def build_fut_oi(points: list[tuple[dt.date, int]]) -> None:
    old = {r["date"]: int(float(r["net_oi"])) for r in read_csv("fut_oi.csv")}
    for d, v in points:
        old[d.isoformat()] = v
    keep = sorted(old.items())[-120:]
    write_csv("fut_oi.csv", ["date", "net_oi"], [{"date": d, "net_oi": v} for d, v in keep])


def build_stocks(quotes: dict) -> None:
    cfg = read_csv("stocks.csv")
    out = []
    for r in cfg:
        try:
            bars, _ = tw_daily(r["symbol"], quotes)
            c = [b["close"] for b in bars]
            out.append({
                "symbol": r["symbol"], "name": r["name"], "theme": r["theme"],
                "price": r2(c[-1]), "chg1d": r2(pct(c[-1], c[-2])),
                "ret5d": r2(pct(c[-1], c[-6])) if len(c) > 5 else None,
                "ret1m": r2(pct(c[-1], c[-22])) if len(c) > 21 else None,
                "ret3m": r2(pct(c[-1], c[-64])) if len(c) > 63 else None,
                "ma20": r2(ma(c, 20)), "ma60": r2(ma(c, 60)),
                "hi52": r2(max(b["high"] for b in bars[-250:] if b["high"])),
                "lo52": r2(min(b["low"] for b in bars[-250:] if b["low"])),
            })
        except Exception as e:  # noqa: BLE001
            fail(f"個股 {r['symbol']}", e)
            out.append(r)  # 保留舊資料
    write_csv("stocks.csv", ["symbol", "name", "theme", "price", "chg1d", "ret5d", "ret1m", "ret3m",
                             "ma20", "ma60", "hi52", "lo52"], out)


def build_daytrade(quotes: dict) -> list[dict]:
    pool = [(k, v) for k, v in quotes.items() if re.fullmatch(r"[1-9]\d{3}", k)]
    if not pool:
        raise RuntimeError("沒有官方個股行情")
    top = sorted(pool, key=lambda kv: kv[1]["value"], reverse=True)[:22]
    out = []
    for code, q in top:
        try:
            bars, market = tw_daily(code, quotes, rng="3mo")
            c = [b["close"] for b in bars]
            trs = []
            for i in range(max(1, len(bars) - 10), len(bars)):
                h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
                trs.append(max(h - l, abs(h - pc), abs(l - pc)))
            vols = [b["volume"] / 1000 for b in bars]
            out.append({
                "symbol": code, "name": q["name"], "market": market,
                "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
                "prev_close": q["prev_close"],
                "atr10_pct": r2(sum(trs) / len(trs) / c[-1] * 100) if trs else None,
                "ma5": r2(ma(c, 5)), "ma20": r2(ma(c, 20)),
                "volume": round(q["volume"]), "vol5_avg": round(sum(vols[-6:-1]) / 5) if len(vols) > 5 else None,
            })
        except Exception as e:  # noqa: BLE001
            fail(f"當沖 {code}", e)
    if len(out) < 5:
        raise RuntimeError("當沖候選股資料太少，保留舊檔")
    write_csv("daytrade.csv", ["symbol", "name", "market", "open", "high", "low", "close", "prev_close",
                               "atr10_pct", "ma5", "ma20", "volume", "vol5_avg"], out)
    return out


def build_intraday(daytrade: list[dict], trade_day: dt.date) -> None:
    pick = sorted(daytrade, key=lambda r: r["atr10_pct"] or 0, reverse=True)[:3]
    rows = []
    for r in pick:
        suffix = ".TWO" if r["market"] == "上櫃" else ".TW"
        data = yahoo(r["symbol"] + suffix, "1d", "1m")
        for b in data["bars"]:
            if b["time"].date() != trade_day or not (9 <= b["time"].hour < 14):
                continue
            rows.append({"symbol": r["symbol"], "name": r["name"], "time": b["time"].strftime("%H:%M"),
                         "open": r2(b["open"]), "high": r2(b["high"]), "low": r2(b["low"]),
                         "close": r2(b["close"]), "volume": round((b["volume"] or 0) / 1000)})
    if len(rows) < 100:
        raise RuntimeError(f"{trade_day} 1 分 K 筆數太少（{len(rows)}），保留舊檔")
    write_csv("intraday_1m.csv", ["symbol", "name", "time", "open", "high", "low", "close", "volume"], rows)


def build_signals(market_rows: list[dict], ohlc: list[dict], fx_hist: list[float]) -> None:
    m = {r["metric"]: r for r in market_rows}

    def v(k):
        return num(m.get(k, {}).get("value"))

    rows = []
    fs = v("外資現貨買賣超")
    if fs is not None:
        rows.append({"signal": "外資現貨轉為買超", "threshold": "買超 > 0",
                     "current": f"{m['外資現貨買賣超']['note'].split(' ')[0]} {'買超' if fs >= 0 else '賣超'} {abs(fs):.2f} 億元",
                     "status": "已達成" if fs > 0 else "未達成"})
    oi = v("外資台指期淨空單")
    if oi is not None:
        rows.append({"signal": "外資台指期淨空單下降", "threshold": "低於 8.5 萬口",
                     "current": f"{oi / 10000:.2f} 萬口（{m['外資台指期淨空單']['note'].split(' ')[0]}）",
                     "status": "已達成" if oi < 85000 else "未達成"})
    if len(fx_hist) >= 6:
        last, avg5 = fx_hist[-1], sum(fx_hist[-6:-1]) / 5
        rows.append({"signal": "新台幣止貶", "threshold": "美元兌台幣低於前 5 日平均",
                     "current": f"{last:.3f}（前 5 日平均 {avg5:.3f}）",
                     "status": "已達成" if last < avg5 else "未達成"})
    if ohlc:
        closes = [r["close"] for r in ohlc]
        m20 = ma(closes, 20)
        rows.append({"signal": "加權指數站回月線", "threshold": f"高於月線（約 {m20:.0f} 點）",
                     "current": f"{closes[-1]:.2f} 點", "status": "已達成" if closes[-1] > m20 else "未達成"})
        stop = 34848  # 12/16 盤中新低；如要調整停損線，改這裡
        rows.append({"signal": "停損線：收盤跌破新低", "threshold": f"低於 {stop} 點",
                     "current": f"{closes[-1]:.2f} 點", "status": "已觸發" if closes[-1] < stop else "未觸發"})
    if rows:
        write_csv("signals.csv", ["signal", "threshold", "current", "status"], rows)


# ---------------------------------------------------------------- 主程式
def main() -> int:
    log(f"開始更新，台北時間 {NOW:%Y-%m-%d %H:%M}")
    extra: dict[str, tuple] = {}
    ohlc: list[dict] = []
    fx_hist: list[float] = []

    # 1. 加權指數（證交所）
    try:
        ohlc = twse_taiex_ohlc()
        build_taiex(ohlc)
    except Exception as e:  # noqa: BLE001
        fail("加權指數", e)
    day = ohlc[-1]["date"] if ohlc else None

    # 2. 成交金額 + 三大法人（證交所）
    if day:
        try:
            tv = twse_turnover(day)
            if tv:
                extra["成交金額"] = ("成交金額", round(tv / 1e8), "億元", f"{md(day)} 證交所")
        except Exception as e:  # noqa: BLE001
            fail("成交金額", e)
        try:
            inst = twse_institutional(day)
            g = lambda key: sum(v or 0 for k, v in inst.items() if k.startswith(key))  # noqa: E731
            foreign = g("外資")
            trust = g("投信")
            dealer_self = sum(v or 0 for k, v in inst.items() if k.startswith("自營商") and "自行" in k)
            dealer_hedge = sum(v or 0 for k, v in inst.items() if k.startswith("自營商") and "避險" in k)
            side = "買超" if foreign >= 0 else "賣超"
            extra["外資現貨買賣超"] = ("外資現貨買賣超", r2(foreign / 1e8), "億元", f"{md(day)} 證交所，{side}")
            extra["投信買賣超"] = ("投信買賣超", r2(trust / 1e8), "億元", f"{md(day)} 證交所")
            extra["自營商買賣超"] = ("自營商買賣超", r2((dealer_self + dealer_hedge) / 1e8), "億元",
                                f"{md(day)} 證交所（自行買賣 {dealer_self / 1e8:+.2f}、避險 {dealer_hedge / 1e8:+.2f}）")
        except Exception as e:  # noqa: BLE001
            fail("三大法人", e)

    # 3. 外資台指期未平倉 + 夜盤（FinMind）
    try:
        pts = foreign_futures_oi(NOW.date() - dt.timedelta(days=20))
        if pts:
            build_fut_oi(pts)
            d, net = pts[-1]
            extra["外資台指期淨空單"] = ("外資台指期淨空單", -net, "口", f"{md(d)} FinMind（期交所資料）")
    except Exception as e:  # noqa: BLE001
        fail("外資期貨未平倉", e)
    try:
        ns = night_session(NOW.date() - dt.timedelta(days=10))
        if ns:
            note = f"{md(ns['date'])} 夜盤（{int(ns['contract'][4:])} 月合約）"
            if ns["day_close"]:
                diff = ns["close"] - ns["day_close"]
                note += f"，較日盤收盤 {ns['day_close']:.0f} {'漲' if diff >= 0 else '跌'} {abs(diff):.0f} 點"
            extra["台指期夜盤收盤"] = ("台指期夜盤收盤", ns["close"], "點", note)
    except Exception as e:  # noqa: BLE001
        fail("台指期夜盤", e)

    # 4. 台指期即時（鉅亨網，含夜盤）
    try:
        tx = cnyes_txf()
        if tx:
            extra["台指期即時價"] = ("台指期即時價", tx["price"], "點", f"鉅亨網 {tx['time']:%m/%d %H:%M}（近月，含夜盤）")
    except Exception as e:  # noqa: BLE001
        fail("鉅亨台指期", e)

    # 5. 匯率與美股（Yahoo）
    try:
        fx = yahoo("TWD=X", "1mo")
        fx_hist = [b["close"] for b in fx["bars"]]
        price = fx["meta"].get("regularMarketPrice") or fx_hist[-1]
        extra["美元兌新台幣"] = ("美元兌新台幣", round(price, 3), "元", f"{NOW:%m/%d %H:%M} 報價")
        fx_hist[-1] = price
    except Exception as e:  # noqa: BLE001
        fail("匯率", e)
    for metric, sym, unit_note in [("費城半導體指數", "^SOX", ""), ("輝達 NVDA", "NVDA", " 美元"),
                                   ("台積電 ADR", "TSM", " 美元"), ("美光 MU", "MU", " 美元")]:
        try:
            b = yahoo(sym, "1mo")["bars"]
            last, prev = b[-1], b[-2]
            extra[metric] = (metric, r2(pct(last["close"], prev["close"])), "%",
                             f"{md(last['time'].date())} 美股收盤 {last['close']:.2f}{unit_note}")
        except Exception as e:  # noqa: BLE001
            fail(metric, e)

    market_rows = build_market(ohlc, extra)

    # 6. 個股、當沖、1 分 K
    quotes = official_quotes()
    try:
        build_stocks(quotes)
    except Exception as e:  # noqa: BLE001
        fail("重點個股", e)
    dtrows: list[dict] = []
    try:
        dtrows = build_daytrade(quotes)
    except Exception as e:  # noqa: BLE001
        fail("當沖候選股", e)
    if dtrows and day and NOW.hour >= 14 and NOW.date() == day:
        try:
            build_intraday(dtrows, day)
        except Exception as e:  # noqa: BLE001
            fail("1 分 K", e)

    # 7. 訊號
    try:
        build_signals(market_rows, ohlc, fx_hist)
    except Exception as e:  # noqa: BLE001
        fail("訊號", e)

    status = {"updated_at": NOW.isoformat(timespec="minutes"),
              "trade_date": day.isoformat() if day else None,
              "errors": ERRORS}
    (DATA / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"完成，{len(ERRORS)} 個錯誤")
    # 證交所指數也抓不到才算整體失敗（通常代表網路或來源出問題）
    return 1 if not ohlc else 0


if __name__ == "__main__":
    sys.exit(main())
