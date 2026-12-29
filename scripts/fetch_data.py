#!/usr/bin/env python3
"""台股儀表板資料自動更新程式。

直接向公開 API 抓資料（不用瀏覽器、不用 Claude），輸出成儀表板用的 CSV：
  docs/data/taiex.csv     加權指數日收盤（近 6 個月）       ← 證交所 MI_5MINS_HIST
  docs/data/market.csv    今日大盤、籌碼、美股、匯率、夜盤   ← 證交所 / FinMind / 鉅亨網
  docs/data/fut_oi.csv    外資台指期淨部位                   ← FinMind（期交所資料）
  docs/data/stocks.csv    重點個股與 ETF 行情                ← FinMind 日線（缺當日時以證交所／櫃買補上）
  docs/data/daytrade.csv  當沖候選股（成交金額前 22 檔）     ← 證交所 OpenAPI / 櫃買中心 + FinMind
  docs/data/intraday_1m.csv  當沖模擬用 1 分 K（盤後才更新） ← 鉅亨網

Yahoo 的 API 會擋 GitHub 的主機（HTTP 429），所以不使用。
  docs/data/signals.csv   加碼與停損訊號（依規則自動判斷）
  docs/data/picks.json    今日當沖觀察 5 檔（即時當沖頁開啟時自動載入）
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
BLOCKED: set[str] = set()  # 這次執行中已經拒絕我們的主機，不再重試
OTC_MISSING: dict = {}     # 上櫃行情沒抓到時記原因（timeout＝逾時或連線中斷，可以晚點再試；refused＝被拒絕或限流，不再試）


def transient(exc: Exception) -> bool:
    """逾時、連線中斷這類暫時性的錯誤（不是被拒絕、不是格式錯）。"""
    t = f"{type(exc).__name__} {exc}"
    return any(k in t for k in ("timed out", "Timeout", "ConnectionError", "Connection aborted", "Connection reset",
                                "RemoteDisconnected", "Max retries exceeded")) and "HTTP 403" not in t and "HTTP 429" not in t
NOW = dt.datetime.now(TZ)


# ---------------------------------------------------------------- 小工具
def log(msg: str) -> None:
    print(f"[{dt.datetime.now(TZ):%H:%M:%S}] {msg}", flush=True)


def fail(section: str, exc: Exception) -> None:
    msg = f"{section}: {type(exc).__name__}: {exc}"
    ERRORS.append(msg)
    log("⚠ " + msg)


def get_json(url: str, params: dict | None = None, tries: int = 3, pause: float = 0.0):
    host = url.split("/")[2]
    if host in BLOCKED:
        raise RuntimeError(f"{host} 這次執行已拒絕連線，略過")
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=20)
            if r.status_code in (403, 429):
                BLOCKED.add(host)
                raise RuntimeError(f"HTTP {r.status_code}（{host} 拒絕或限流）")
            r.raise_for_status()
            if pause:
                time.sleep(pause)
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
            if host in BLOCKED:
                break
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


def _flow_cols(fields: list[str]) -> tuple[int, int, int]:
    """找出代號、外資（不含外資自營商）買賣超、投信買賣超三個欄位的位置。"""
    f = [re.sub(r"<[^>]+>|\s", "", str(x)) for x in fields]
    try:
        code = next(i for i, x in enumerate(f) if "代號" in x)
        foreign = next(i for i, x in enumerate(f) if "外" in x and "買賣超" in x)
        trust = next(i for i, x in enumerate(f) if "投信" in x and "買賣超" in x)
    except StopIteration:
        raise RuntimeError(f"找不到欄位：{f}") from None
    return code, foreign, trust


def stock_flows(day: dt.date) -> dict[str, tuple[float, float]]:
    """指定交易日每檔股票的外資、投信買賣超（股），上市 T86 + 上櫃 dailyTrade。"""
    out: dict[str, tuple[float, float]] = {}
    try:
        j = get_json("https://www.twse.com.tw/rwd/zh/fund/T86",
                     {"date": day.strftime("%Y%m%d"), "selectType": "ALLBUT0999", "response": "json"}, pause=2.5)
        if j.get("stat") != "OK":
            raise RuntimeError(j.get("stat"))
        c, fo, tr = _flow_cols(j["fields"])
        for d in j.get("data", []):
            out[str(d[c]).strip()] = (num(d[fo]) or 0.0, num(d[tr]) or 0.0)
    except Exception as e:  # noqa: BLE001
        log(f"上市法人個股 {day}：{type(e).__name__} {e}")
    try:
        j = get_json("https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade",
                     {"type": "Daily", "sect": "EW", "date": f"{day.year}/{day.month:02d}/{day.day:02d}", "response": "json"})
        t = (j.get("tables") or [{}])[0]
        if not t.get("data"):
            raise RuntimeError(f"沒有資料：{list(j)} {str(j)[:300]}")
        if t.get("data"):
            fields = [str(x).strip() for x in t["fields"]]
            if len(fields) == 24 and fields[0] == "代號" and fields.count("買賣超股數") == 7:
                # 櫃買的欄位名稱沒有寫法人別，依固定順序：外資及陸資(不含外資自營商)、外資自營商、外資及陸資合計、
                # 投信、自營商(自行買賣)、自營商(避險)、自營商合計，各 3 欄（買進、賣出、買賣超），最後是三大法人合計
                c, fo, tr = 0, 4, 13
                d0 = next((d for d in t["data"] if num(d[10])), None)
                if d0 and abs((num(d0[4]) or 0) + (num(d0[7]) or 0) - (num(d0[10]) or 0)) > 1:
                    raise RuntimeError(f"欄位順序和預期不同：{d0}")
            else:
                c, fo, tr = _flow_cols(fields)
            for d in t["data"]:
                out[str(d[c]).strip()] = (num(d[fo]) or 0.0, num(d[tr]) or 0.0)
    except Exception as e:  # noqa: BLE001
        log(f"上櫃法人個股 {day}：{type(e).__name__} {e}")
    return out


def recent_flows(days: list[dt.date]) -> tuple[dict[str, dict], int]:
    """最近幾個交易日外資、投信買賣超（張）：5 日合計與最後一天。回傳 (資料, 有資料的天數)。"""
    agg: dict[str, dict] = {}
    n_ok = 0
    for i, d in enumerate(days):
        f = stock_flows(d)
        if not f:
            continue
        n_ok += 1
        last = i == len(days) - 1
        for code, (fo, tr) in f.items():
            a = agg.setdefault(code, {"foreign_5d": 0.0, "trust_5d": 0.0, "foreign_1d": None, "trust_1d": None})
            a["foreign_5d"] += fo / 1000; a["trust_5d"] += tr / 1000
            if last:
                a["foreign_1d"], a["trust_1d"] = fo / 1000, tr / 1000
    log(f"法人個股買賣超：{n_ok}/{len(days)} 天有資料，{len(agg)} 檔")
    return agg, n_ok


def twse_day_quotes(day: dt.date) -> dict[str, dict]:
    """證交所指定日期的全部上市股票行情（MI_INDEX）。"""
    j = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
                 {"date": day.strftime("%Y%m%d"), "type": "ALLBUT0999", "response": "json"}, pause=2.5)
    if j.get("stat") != "OK":
        raise RuntimeError(f"MI_INDEX {day}：{j.get('stat')}")
    for t in j.get("tables") or []:
        f = [x.strip() for x in t.get("fields") or []]
        if "證券代號" in f and "收盤價" in f:
            break
    else:
        raise RuntimeError("MI_INDEX 找不到個股行情表")
    ix = {k: f.index(k) for k in f}
    out = {}
    for d in t.get("data", []):
        close = num(d[ix["收盤價"]])
        if close is None:
            continue
        sign = -1 if "-" in re.sub(r"<[^>]+>", "", str(d[ix["漲跌(+/-)"]])) else 1
        chg = sign * (num(d[ix["漲跌價差"]]) or 0.0)
        out[d[ix["證券代號"]].strip()] = {
            "name": d[ix["證券名稱"]].strip().rstrip("*"), "market": "上市", "date": day,
            "open": num(d[ix["開盤價"]]), "high": num(d[ix["最高價"]]), "low": num(d[ix["最低價"]]),
            "close": close, "prev_close": r2(close - chg),
            "volume": (num(d[ix["成交股數"]]) or 0) / 1000, "value": num(d[ix["成交金額"]]) or 0,
        }
    return out


def official_quotes(day: dt.date | None) -> dict[str, dict]:
    """上市（證交所）+ 上櫃（櫃買中心）指定交易日的全部個股行情。
    證交所 OpenAPI 常常到隔天才更新，所以先用可指定日期的 MI_INDEX。"""
    quotes: dict[str, dict] = {}
    if day:
        try:
            quotes = twse_day_quotes(day)
        except Exception as e:  # noqa: BLE001
            fail("上市行情 MI_INDEX", e)
    if not quotes:
        try:
            for r in get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"):
                close = num(r.get("ClosingPrice"))
                rd = roc_date(r["Date"]) if r.get("Date") else None
                if close is None or (day and rd and rd != day):
                    continue
                chg = num(r.get("Change")) or 0.0
                quotes[r["Code"].strip()] = {
                    "name": r.get("Name", "").strip().rstrip("*"), "market": "上市", "date": rd,
                    "open": num(r.get("OpeningPrice")), "high": num(r.get("HighestPrice")),
                    "low": num(r.get("LowestPrice")), "close": close, "prev_close": r2(close - chg),
                    "volume": (num(r.get("TradeVolume")) or 0) / 1000, "value": num(r.get("TradeValue")) or 0,
                }
            if not quotes:
                raise RuntimeError(f"OpenAPI 還沒有 {day} 的資料")
        except Exception as e:  # noqa: BLE001
            fail("上市行情 OpenAPI", e)
    try:
        last_day = day or NOW.date()
        j = get_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/otc",
                     {"date": f"{last_day.year}/{last_day.month:02d}/{last_day.day:02d}", "type": "EW", "response": "json"})
        tables = j.get("tables") or []
        if tables:
            tday = roc_date(tables[0]["date"]) if tables[0].get("date") else last_day
            for d in tables[0].get("data", []):
                code, close = d[0].strip(), num(d[2])
                if close is None:
                    continue
                chg = num(d[3]) or 0.0
                quotes[code] = {
                    "name": d[1].strip(), "market": "上櫃", "date": tday,
                    "open": num(d[4]), "high": num(d[5]), "low": num(d[6]),
                    "close": close, "prev_close": r2(close - chg),
                    "volume": (num(d[7]) or 0) / 1000, "value": num(d[8]) or 0,
                }
        if not any(q.get("market") == "上櫃" for q in quotes.values()):
            raise RuntimeError("櫃買中心回傳的上櫃行情是空的")
    except Exception as e:  # noqa: BLE001
        fail("上櫃行情（櫃買中心）", e)
        host = "www.tpex.org.tw"
        OTC_MISSING.update({"reason": "refused" if host in BLOCKED else ("timeout" if transient(e) else "other"),
                            "error": f"{type(e).__name__}: {e}"[:300], "at": NOW.isoformat(timespec="minutes")})
    return quotes


# ---------------------------------------------------------------- FinMind
def finmind(dataset: str, data_id: str, start: dt.date) -> list[dict]:
    params = {"dataset": dataset, "start_date": start.isoformat()}
    if data_id:
        params["data_id"] = data_id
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
    # FinMind 把夜盤記在「它接著的那個交易日」：記為 12/18 的夜盤是 12/17 15:00～12/18 05:00。
    # 所以要跟「前一個」日盤比（日期 < last_day）；以前用 <=，晚上更新時會拿到夜盤之後才收的當天日盤，方向顛倒。
    same = [r for r in rows if r.get("trading_session") == "position" and r["contract_date"] == n["contract_date"]]
    before = [r for r in same if r["date"] < last_day]
    after = [r for r in same if r["date"] == last_day]
    day = max(before, key=lambda r: r["date"]) if before else None
    nxt = after[0] if after else None
    return {"date": dt.date.fromisoformat(last_day), "contract": n["contract_date"],
            "close": num(n["close"]), "day_close": num(day["close"]) if day else None,
            "day_date": dt.date.fromisoformat(day["date"]) if day else None,
            # 期交所的漲跌是跟「結算價」比，不是最後一筆成交價（12/18：成交 38757、結算 38729）；鉅亨也用結算價
            "day_settle": (num(day.get("settlement_price")) or None) if day else None,
            "next_day_close": num(nxt["close"]) if nxt else None}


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


CNYES_KEYS = {"price": "6", "change": "11", "pct": "56", "time": "200007"}


def us_quote_label(t: dt.datetime) -> str:
    """鉅亨美股報價的時間 → 「M/D 美股收盤」或「美股盤中（台北 M/D HH:MM，還沒收盤）」。
    盤後更新跑太晚（台北深夜）時，抓到的是美股盤中價，不能標成收盤（12/19 00:42 那次就標錯了）。
    休市日、提早收盤照 us_calendar（12/24 是 13:00 收盤，以前把 14:15 的價格標成「盤中」）。"""
    import us_calendar as usc
    if usc.is_open(t):
        tp = t.astimezone(TZ)
        return f"美股盤中（台北 {md(tp.date())} {tp:%H:%M}，還沒收盤）"
    return f"{md(usc.last_closed_session(t))} 美股收盤"


def cnyes_quotes(symbols: list[str]) -> dict[str, dict]:
    """鉅亨網報價：美股、費半、匯率。欄位 6=價格、11=漲跌、56=漲跌幅%、200007=時間。"""
    j = get_json("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/" + ",".join(symbols))
    out = {}
    for d in j.get("data") or []:
        sym = d.get("0")
        if sym and d.get(CNYES_KEYS["price"]) is not None:
            out[sym] = {"price": float(d[CNYES_KEYS["price"]]), "change": d.get(CNYES_KEYS["change"]),
                        "pct": d.get(CNYES_KEYS["pct"]),
                        "time": dt.datetime.fromtimestamp(int(d.get(CNYES_KEYS["time"]) or 0), TZ)}
    return out


def cnyes_1m(code: str, day: dt.date) -> list[dict]:
    """鉅亨網台股 1 分 K（當日）。"""
    j = get_json("https://ws.api.cnyes.com/ws/api/v1/charting/history",
                 {"resolution": "1", "symbol": f"TWS:{code}:STOCK", "quote": "0"})
    d = j.get("data") or {}
    bars = []
    for k, t in enumerate(d.get("t") or []):
        tm = dt.datetime.fromtimestamp(t, TZ)
        if tm.date() != day:
            continue
        bars.append({"time": tm, "open": d["o"][k], "high": d["h"][k], "low": d["l"][k],
                     "close": d["c"][k], "volume": (d.get("v") or [0] * len(d["t"]))[k]})
    return sorted(bars, key=lambda b: b["time"])


# ---------------------------------------------------------------- 台股日線
def tw_daily(code: str, quotes: dict, days: int = 400) -> tuple[list[dict], str]:
    """台股日線（FinMind，資料來自證交所／櫃買），已做除權息／分割還原，
    52 週高低與報酬率才不會被除息跳空影響。缺當日時用官方當日行情補上。"""
    rows = finmind("TaiwanStockPrice", code, NOW.date() - dt.timedelta(days=days))
    bars = [{"date": dt.date.fromisoformat(r["date"]), "open": r["open"], "high": r["max"], "low": r["min"],
             "close": r["close"], "volume": r["Trading_Volume"]}
            for r in rows if r.get("close")]
    if not bars:
        raise RuntimeError(f"{code}: FinMind 無日線資料")
    bars.sort(key=lambda b: b["date"])
    spreads = {dt.date.fromisoformat(r["date"]): num(r.get("spread")) for r in rows}
    # 官方「漲跌」是相對於除權息後的參考價：參考價 = 收盤 − 漲跌。
    # 參考價明顯低於前一天收盤 → 那天有除權息或分割，把之前的價格等比例調整。
    factor = 1.0
    for i in range(len(bars) - 1, 0, -1):
        b, prev = bars[i], bars[i - 1]
        for k in ("open", "high", "low", "close"):
            b[k] = b[k] * factor if b[k] else b[k]
        sp = spreads.get(b["date"])
        if sp is not None and prev["close"]:
            ref = bars[i]["close"] / factor - sp          # 官方參考價（原始價格）
            ratio = ref / prev["close"]
            # 參考價比前一天收盤低超過半個最小跳動（0.005 元）就是除權息或分割。
            # 以前只看「低 0.5% 以上」，台積電這種每季配 0.3～0.4% 的小額除息會漏掉。
            if 0.05 < ratio < 1 and prev["close"] - ref > 0.005:
                factor *= ratio
    for k in ("open", "high", "low", "close"):
        bars[0][k] = bars[0][k] * factor if bars[0][k] else bars[0][k]
    q = quotes.get(code)
    if q and q.get("date") and q["date"] > bars[-1]["date"]:
        bars.append({"date": q["date"], "open": q["open"], "high": q["high"], "low": q["low"],
                     "close": q["close"], "volume": q["volume"] * 1000})
    market = q["market"] if q else "上市"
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
        peak = max(ohlc[-250:], key=lambda r: r["high"])   # 約 250 個交易日＝近 1 年（抓回來的是 13 個月）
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
            bars, market = tw_daily(code, quotes, days=150)   # 約 100 個交易日，也拿來算和美股的連動
            DT_BARS[code] = bars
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


DT_BARS: dict[str, list[dict]] = {}
US_LINK = [("費城半導體", "GI:SOX:INDEX", "^SOX"), ("那斯達克", "GI:IXIC:INDEX", "^IXIC")]


def us_overnight(trade_day: dt.date) -> dict:
    """美股前一晚漲跌與一年歷史（算連動用）。
    fresh＝美股這次收盤在台股 trade_day 收盤之後，也就是「下一個台股交易日開盤前的那一晚」。
    早上 08:23 那次會是 True；下午收盤後那次美股還沒開，會是 False（明早再更新）。"""
    out = {"fresh": False, "idx": {}}
    try:
        q = cnyes_quotes([c for _, c, _ in US_LINK])
    except Exception as e:  # noqa: BLE001
        fail("美股隔夜", e); q = {}
    tw_close = dt.datetime.combine(trade_day, dt.time(13, 30), TZ)
    for name, code, fm in US_LINK:
        try:
            hist = {r["date"]: float(r["Close"]) for r in finmind("USStockPrice", fm, NOW.date() - dt.timedelta(days=200)) if r.get("Close")}
        except Exception as e:  # noqa: BLE001
            fail(f"美股歷史 {fm}", e); hist = {}
        x = q.get(code) or {}
        out["idx"][name] = {"pct": num(x.get("pct")), "time": x.get("time"), "hist": hist}
        if x.get("time") and x["time"] > tw_close:
            out["fresh"] = True
    return out


def us_link(bars: list[dict], hist: dict[str, float]) -> tuple[float, float, int] | None:
    """前一晚美股漲跌（%）對台股隔天開盤跳空（%）的迴歸斜率與相關係數。"""
    ud = sorted(hist)
    if len(ud) < 40 or len(bars) < 40:
        return None
    ur = {ud[i]: hist[ud[i]] / hist[ud[i - 1]] - 1 for i in range(1, len(ud))}
    xs, ys, j = [], [], 0
    for i in range(1, len(bars)):
        t, pt = bars[i]["date"].isoformat(), bars[i - 1]["date"].isoformat()
        while j + 1 < len(ud) and ud[j + 1] < t:
            j += 1
        u = ud[j]
        if not (pt <= u < t) or u not in ur or not bars[i - 1]["close"] or not bars[i]["open"]:
            continue
        xs.append(ur[u] * 100); ys.append((bars[i]["open"] / bars[i - 1]["close"] - 1) * 100)
    n = len(xs)
    if n < 30:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((a - mx) ** 2 for a in xs); syy = sum((b - my) ** 2 for b in ys)
    sxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    if not sxx or not syy:
        return None
    return sxy / sxx, sxy / (sxx * syy) ** 0.5, n


PICK_COLS = ["rank", "symbol", "name", "close", "score", "foreign_5d", "trust_5d", "bt_ev", "bt_flag", "reason"]
BT_CACHE = DATA / "backtest_cache.json"
BT_MAX_AGE = 7      # 停利停損回測結果幾天內有效（60 天的回測，幾天內變化不大）


def bt_cache(trade_day: dt.date) -> dict[str, dict]:
    """backtest_picks.py 存下的各檔回測期望值（只取 BT_MAX_AGE 天內的）。"""
    try:
        c = json.loads(BT_CACHE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return {k: v for k, v in c.items()
            if v.get("date") and (trade_day - dt.date.fromisoformat(v["date"])).days <= BT_MAX_AGE}


def select_by_backtest(ranked: list[dict], cache: dict[str, dict], n: int = 5) -> tuple[list[dict], list[dict]]:
    """依分數排好的名單，排除停利停損回測期望值為負的股票。
    沒有回測過的先保留（開盤前回測會再篩一次）；不足 n 檔時，用期望值最不差的負值股補上並標示警告。
    回傳 (入選, 被剔除)。backtest_picks.py 也用同一套規則。"""
    def ev(x):
        return (cache.get(x["symbol"]) or {}).get("best_ev")
    ok = [x for x in ranked if ev(x) is None or ev(x) > 0]
    bad = [x for x in ranked if ev(x) is not None and ev(x) <= 0]
    top = ok[:n]
    if len(top) < n:
        top += sorted(bad, key=lambda x: -ev(x))[:n - len(top)]
    chosen = {x["symbol"] for x in top}
    for x in ranked:
        e = ev(x)
        x["bt_ev"] = e
        x["bt_flag"] = "" if e is None else ("回測期望值為正" if e > 0 else "⚠ 回測期望值為負")
    top.sort(key=lambda x: (ev(x) is not None and ev(x) <= 0, -x["score"]))   # 負值的排後面
    floor = min((t["score"] for t in top), default=0)
    excluded = [x for x in bad if x["symbol"] not in chosen and x["score"] >= floor]   # 分數夠高、因回測被換掉的
    return top, excluded


def picks_note(picks: list[dict]) -> str:
    """picks.json 的說明要跟實際一致：回測期望值全部為負時，清單只能當觀察名單。"""
    evs = [x.get("bt_ev") for x in picks if x.get("bt_ev") is not None]
    base = "依振幅、量能、趨勢、法人買賣超與美股隔夜連動自動打分，再剔除停利停損回測期望值為負的股票；不是投資建議。"
    neg = sum(e <= 0 for e in evs)
    if evs and neg == len(picks):
        return ("候選股的停利停損回測期望值全部為負，找不到可以剔除後遞補的正值股，這 5 檔是「最不差」的：只當觀察名單，"
                "不建議照著當沖。不是投資建議。")
    if neg:
        return base + f"其中 {neg} 檔回測期望值仍為負（候選股不夠，用最不差的補滿），這幾檔不建議當沖。"
    return base


def build_picks(daytrade: list[dict], trade_day: dt.date, flow_days: list[dt.date] | None = None) -> None:
    """從當沖候選股挑 5 檔給即時當沖頁（富果免費版只能即時訂閱 5 檔）。

    分數 = 振幅 ×量能 ×趨勢：
      振幅：10 日平均真實振幅 %（上限 12），振幅大，當沖才有價差可賺
      量能：今日量 ÷ 5 日均量（上限 3），有人氣、進出容易
      趨勢：收盤 > 5 日線、5 日線 > 月線、今日收紅，各加分
      國際：和美股（費半／那指）隔夜連動明顯的股票（相關係數 ≥ 0.3），
            依「前一晚美股漲跌 × 過去連動幅度」推估開盤跳空，每 +1% 分數 ×1.05（最多 ±20%）。
            只在美股已經收盤、台股還沒開盤的早上那次套用。
      法人：外資＋投信近 5 個交易日買賣超（張）÷ 5 日總成交量，
            每 +1% 分數 ×1.02（最多 ±20%）；買超加分、賣超扣分。
    排序後再排除停利停損回測期望值為負的股票（見 select_by_backtest）。
    這是機械式篩選，不是投資建議。"""
    us = us_overnight(trade_day)
    flows, n_flow = ({}, 0)
    if flow_days:
        try:
            flows, n_flow = recent_flows(flow_days)
        except Exception as e:  # noqa: BLE001
            fail("法人個股買賣超", e)
    scored = []
    for r in daytrade:
        atr, vol, v5 = r.get("atr10_pct"), r.get("volume"), r.get("vol5_avg")
        if not atr or not vol or not v5 or not r.get("close"):
            continue
        vr = vol / v5
        trend = (r["close"] > (r["ma5"] or 1e12)) + ((r["ma5"] or 0) > (r["ma20"] or 1e12)) \
            + 0.5 * (r["close"] > (r["prev_close"] or 1e12))
        score = min(atr, 12) * (0.5 + 0.5 * min(vr, 3)) * (1 + 0.15 * trend)
        why = [f"振幅 {atr:.1f}%", f"量是 5 日均量 {vr:.1f} 倍"]
        link = None
        for name, v in us["idx"].items():
            lk = us_link(DT_BARS.get(r["symbol"], []), v["hist"])
            if lk and (link is None or abs(lk[1]) > abs(link[2])):
                link = (name, lk[0], lk[1], v["pct"])
        implied = None
        if link and link[2] >= 0.3 and us["fresh"] and link[3] is not None:
            implied = link[1] * link[3]
            score *= 1 + 0.05 * max(-4.0, min(4.0, implied))
            why.append(f"和{link[0]}連動（相關 {link[2]:.2f}），昨晚 {link[3]:+.1f}% → 推估開盤 {implied:+.1f}%")
        fl = flows.get(r["symbol"]) if n_flow else None
        flow_pct = None
        if fl:
            flow_pct = (fl["foreign_5d"] + fl["trust_5d"]) / (v5 * n_flow) * 100
            score *= 1 + max(-0.2, min(0.2, 0.02 * flow_pct))
            bs = lambda x: f"{'買' if x >= 0 else '賣'}超 {abs(x):,.0f} 張"  # noqa: E731
            why.append(f"近 {n_flow} 日外資{bs(fl['foreign_5d'])}、投信{bs(fl['trust_5d'])}（占成交量 {flow_pct:+.1f}%）")
        if r["close"] > (r["ma5"] or 1e12):
            why.append("站上 5 日線")
        if (r["ma5"] or 0) > (r["ma20"] or 1e12):
            why.append("5 日線在月線上")
        scored.append({"symbol": r["symbol"], "name": r["name"], "close": r["close"],
                       "score": round(score, 2), "reason": "、".join(why),
                       "us_link": link[0] if link else None, "us_corr": round(link[2], 2) if link else None,
                       "us_beta": round(link[1], 2) if link else None,
                       "implied_gap": round(implied, 2) if implied is not None else None,
                       "foreign_5d": round(fl["foreign_5d"]) if fl else None, "trust_5d": round(fl["trust_5d"]) if fl else None,
                       "foreign_1d": round(fl["foreign_1d"]) if fl and fl["foreign_1d"] is not None else None,
                       "trust_1d": round(fl["trust_1d"]) if fl and fl["trust_1d"] is not None else None,
                       "flow_pct": round(flow_pct, 2) if flow_pct is not None else None})
    ranked = sorted(scored, key=lambda x: x["score"], reverse=True)
    top, excluded = select_by_backtest(ranked, bt_cache(trade_day))
    for x in excluded:
        log(f"  回測期望值為負，剔除 {x['symbol']} {x['name']}（{x['bt_ev']:+.3f}%）")
    log(f"美股隔夜：{'已納入' if us['fresh'] else '未納入（美股還沒開）'} " +
        "、".join(f"{k} {v['pct']}%（歷史 {len(v['hist'])} 天）" for k, v in us["idx"].items()))
    for x in scored:
        log(f"  {x['symbol']} {x['name']} 分數 {x['score']} 連動 {x['us_link']} 相關 {x['us_corr']} 斜率 {x['us_beta']} 推估 {x['implied_gap']}")
    if len(top) < 5:
        raise RuntimeError("可挑選的股票不足 5 檔")
    for i, t in enumerate(top, 1):
        t["rank"] = i
    write_csv("picks.csv", PICK_COLS, top)
    (DATA / "picks.json").write_text(json.dumps({
        "based_on": trade_day.isoformat(), "generated_at": NOW.isoformat(timespec="minutes"),
        "symbols": [t["symbol"] for t in top], "picks": top,
        "candidates": ranked[:12],   # 開盤前回測用：入選的期望值為負時，從這裡依序遞補
        "excluded": [{k: x[k] for k in ("symbol", "name", "score", "bt_ev")} for x in excluded],
        "flows_days": n_flow,
        "note": picks_note(top),
        "us_overnight": {"applied": us["fresh"], **{k: v["pct"] for k, v in us["idx"].items()},
                         "note": "已納入昨晚美股" if us["fresh"] else "美股今晚還沒開盤，明早 08:23 更新時會納入"},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_intraday(daytrade: list[dict], trade_day: dt.date) -> None:
    pick = sorted(daytrade, key=lambda r: r["atr10_pct"] or 0, reverse=True)[:3]
    rows = []
    for r in pick:
        bars = cnyes_1m(r["symbol"], trade_day)
        for b in bars:
            if not (9 <= b["time"].hour < 14):
                continue
            rows.append({"symbol": r["symbol"], "name": r["name"], "time": b["time"].strftime("%H:%M"),
                         "open": r2(b["open"]), "high": r2(b["high"]), "low": r2(b["low"]),
                         "close": r2(b["close"]), "volume": round(b["volume"] or 0)})
    log(f"1 分 K：{len(rows)} 筆")
    if len(rows) < 100:
        raise RuntimeError(f"{trade_day} 1 分 K 筆數太少（{len(rows)}），保留舊檔")
    write_csv("intraday_1m.csv", ["symbol", "name", "time", "open", "high", "low", "close", "volume"], rows)


SIGNALS_CFG = DATA / "signals_config.json"


def signals_config() -> dict:
    """門檻放在 docs/data/signals_config.json，不用改程式就能調整；讀不到就用原本的數字。"""
    cfg = {"stop_line": 34848, "stop_line_why": "12/16 盤中新低", "stop_line_set_on": "2026-12-16",
           "foreign_short_max": 85000, "foreign_short_set_on": "2026-12-16"}
    try:
        cfg.update({k: v for k, v in json.loads(SIGNALS_CFG.read_text(encoding="utf-8")).items() if v not in (None, "")})
    except Exception as e:  # noqa: BLE001
        log(f"signals_config.json 讀不到，用預設門檻：{e}")
    return cfg


def build_signals(market_rows: list[dict], ohlc: list[dict], fx_hist: list[tuple[str, float]]) -> None:
    m = {r["metric"]: r for r in market_rows}
    cfg = signals_config()
    oi_max = float(cfg["foreign_short_max"])
    stop = float(cfg["stop_line"])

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
        rows.append({"signal": "外資台指期淨空單下降",
                     "threshold": f"低於 {oi_max / 10000:g} 萬口（{md(dt.date.fromisoformat(cfg['foreign_short_set_on']))} 設定）",
                     "current": f"{oi / 10000:.2f} 萬口（{m['外資台指期淨空單']['note'].split(' ')[0]}）",
                     "status": "已達成" if oi < oi_max else "未達成"})
    if len(fx_hist) >= 6:
        (last_day, last), avg5 = fx_hist[-1], sum(v for _, v in fx_hist[-6:-1]) / 5
        # 台銀匯率 FinMind 要到隔天早上才有當天的（12/17～12/29 盤後 15:37 都還是前一天）：
        # 匯率日期不是這份資料的交易日，就不判斷達成與否，免得拿舊匯率說「已達成」
        trade = ohlc[-1]["date"].isoformat() if ohlc else None
        fresh = trade is None or last_day >= trade
        rows.append({"signal": "新台幣止貶", "threshold": "美元兌台幣低於前 5 日平均（台銀即期中價）",
                     "current": f"{last:.3f}（{md(dt.date.fromisoformat(last_day))}；前 5 日平均 {avg5:.3f}）",
                     "status": ("已達成" if last < avg5 else "未達成") if fresh
                     else f"等 {md(dt.date.fromisoformat(trade))} 匯率（明早更新）"})
    if ohlc:
        closes = [r["close"] for r in ohlc]
        m20 = ma(closes, 20)
        rows.append({"signal": "加權指數站回月線", "threshold": f"高於月線（約 {m20:.0f} 點）",
                     "current": f"{closes[-1]:.2f} 點", "status": "已達成" if closes[-1] > m20 else "未達成"})
        # 停損線在 docs/data/signals_config.json 調整
        rows.append({"signal": "停損線：收盤跌破新低",
                     "threshold": f"低於 {stop:g} 點（{cfg.get('stop_line_why', '')}，{md(dt.date.fromisoformat(cfg['stop_line_set_on']))} 設定）",
                     "current": f"{closes[-1]:.2f} 點", "status": "已觸發" if closes[-1] < stop else "未觸發"})
    if rows:
        write_csv("signals.csv", ["signal", "threshold", "current", "status"], rows)


# ---------------------------------------------------------------- 兩個來源互相核對
def crosscheck(day: dt.date | None, ohlc: list[dict], foreign_twse: float | None) -> list[dict]:
    """同一個數字用第二個來源再抓一次，對不上就記下來（health.json 會標出來，早晚報也看得到）。
    ok：True 對得上、False 對不上、None 其中一邊還沒有資料（不算錯）。"""
    out: list[dict] = []

    def put(name, a_src, a, b_src, b, tol, unit):
        a, b = (None if a is None else round(a, 2)), (None if b is None else round(b, 2))
        ok = None if a is None or b is None else abs(a - b) <= tol
        out.append({"name": name, "a_source": a_src, "a": a, "b_source": b_src, "b": b,
                    "diff": None if ok is None else round(a - b, 4), "tolerance": tol, "unit": unit, "ok": ok})

    if not day:
        return out
    try:
        fm = {r["date"]: r for r in finmind("TaiwanStockPrice", "TAIEX", day - dt.timedelta(days=7))}
        r = fm.get(day.isoformat())
        put(f"加權指數 {md(day)} 收盤", "證交所", ohlc[-1]["close"] if ohlc else None,
            "FinMind", num(r.get("close")) if r else None, 0.05, "點")
    except Exception as e:  # noqa: BLE001
        log(f"核對加權指數：{e}")
    try:
        rows = [r for r in finmind("TaiwanStockTotalInstitutionalInvestors", "", day) if r.get("date") == day.isoformat()]
        fo = [r for r in rows if str(r.get("name", "")).startswith("Foreign")]
        b = sum((num(r.get("buy")) or 0) - (num(r.get("sell")) or 0) for r in fo) if fo else None
        put(f"外資現貨買賣超 {md(day)}", "證交所", None if foreign_twse is None else foreign_twse / 1e8,
            "FinMind", None if b is None else b / 1e8, 0.1, "億元")
    except Exception as e:  # noqa: BLE001
        log(f"核對外資買賣超：{e}")
    try:
        rows = [r for r in finmind("TaiwanFuturesDaily", "TX", day - dt.timedelta(days=7))
                if r.get("trading_session") == "position" and re.fullmatch(r"\d{6}", str(r.get("contract_date", "")).strip())]
        last = max((r["date"] for r in rows), default=None)
        near = min((r for r in rows if r["date"] == last), key=lambda r: r["contract_date"], default=None)
        fm_settle = num(near.get("settlement_price")) if near and last == day.isoformat() else None
        j = get_json("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/TWF:TXF:FUTURES")
        cn = num(((j.get("data") or [{}])[0]).get("21"))
        put(f"台指期 {md(day)} 結算價", "FinMind（期交所）", fm_settle, "鉅亨網", cn, 0.5, "點")
    except Exception as e:  # noqa: BLE001
        log(f"核對台指期結算價：{e}")
    for x in out:
        log(f"核對 {x['name']}：{x['a_source']} {x['a']}、{x['b_source']} {x['b']} → "
            + ("對得上" if x["ok"] else "還沒有資料" if x["ok"] is None else f"差 {x['diff']} {x['unit']}"))
    return out


# ---------------------------------------------------------------- 主程式
def main() -> int:
    log(f"開始更新，台北時間 {NOW:%Y-%m-%d %H:%M}")
    extra: dict[str, tuple] = {}
    foreign_twse: float | None = None
    ohlc: list[dict] = []
    fx_hist: list[tuple[str, float]] = []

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
            foreign = foreign_twse = g("外資")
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
            prev = ns.get("day_date")
            span = f"{md(prev)} 晚上到 {md(ns['date'])} 清晨" if prev else f"歸屬 {md(ns['date'])} 交易日"
            note = f"夜盤（{int(ns['contract'][4:])} 月合約，{span}）"
            ref, ref_name = (ns["day_settle"], "結算價") if ns.get("day_settle") else (ns["day_close"], "收盤")
            if ref:
                diff = ns["close"] - ref
                # 「較日盤結算價／較日盤收盤 數字 漲／跌 數字 點」這段格式不要改：preopen.py 的備援會用正規表達式讀它
                note += f"，較日盤{ref_name} {ref:.0f} {'漲' if diff >= 0 else '跌'} {abs(diff):.0f} 點"
            if ns.get("next_day_close"):
                d2 = ns["next_day_close"] - ns["close"]
                note += (f"；之後 {md(ns['date'])} 日盤已收 {ns['next_day_close']:.0f}（比這個夜盤{'漲' if d2 >= 0 else '跌'} {abs(d2):.0f} 點），"
                         "今晚的夜盤看「台指期即時價」")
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

    # 5. 匯率與美股（鉅亨網；失敗時改用 FinMind）
    us = [("費城半導體指數", "GI:SOX:INDEX", "^SOX", ""), ("輝達 NVDA", "USS:NVDA:STOCK", "NVDA", " 美元"),
          ("台積電 ADR", "USS:TSM:STOCK", "TSM", " 美元"), ("美光 MU", "USS:MU:STOCK", "MU", " 美元")]
    cq: dict[str, dict] = {}
    try:
        cq = cnyes_quotes(["FX:USDTWD:FOREX"] + [u[1] for u in us])
    except Exception as e:  # noqa: BLE001
        fail("鉅亨報價", e)
    try:
        fxr = finmind("TaiwanExchangeRate", "USD", NOW.date() - dt.timedelta(days=20))
        # 訊號只用同一個來源（台銀即期買賣中價）比：以前拿鉅亨的銀行間即時匯率去比台銀前 5 天平均，
        # 兩個來源本來就差幾分錢，會讓「止貶」訊號亂翻
        fx_hist = sorted((r["date"], (float(r["spot_buy"]) + float(r["spot_sell"])) / 2) for r in fxr
                         if (num(r.get("spot_buy")) or 0) > 0 and (num(r.get("spot_sell")) or 0) > 0)
    except Exception as e:  # noqa: BLE001
        fail("匯率歷史", e)
    if "FX:USDTWD:FOREX" in cq:
        q = cq["FX:USDTWD:FOREX"]
        extra["美元兌新台幣"] = ("美元兌新台幣", round(q["price"], 3), "元", f"{q['time']:%m/%d %H:%M} 鉅亨報價")
    elif fx_hist:
        extra["美元兌新台幣"] = ("美元兌新台幣", round(fx_hist[-1][1], 3), "元", f"{md(dt.date.fromisoformat(fx_hist[-1][0]))} 台銀即期中價（FinMind）")
    for metric, csym, fsym, unit in us:
        try:
            if csym in cq and cq[csym]["pct"] is not None:
                q = cq[csym]
                extra[metric] = (metric, r2(float(q["pct"])), "%", f"{us_quote_label(q['time'])} {q['price']:.2f}{unit}")
                continue
            rows = finmind("USStockPrice", fsym, NOW.date() - dt.timedelta(days=10))
            last, prev = rows[-1], rows[-2]
            extra[metric] = (metric, r2(pct(last["Close"], prev["Close"])), "%",
                             f"{md(dt.date.fromisoformat(last['date']))} 美股收盤 {last['Close']:.2f}{unit}")
        except Exception as e:  # noqa: BLE001
            fail(metric, e)

    market_rows = build_market(ohlc, extra)

    # 6. 個股、當沖、1 分 K
    quotes = official_quotes(day)
    try:
        build_stocks(quotes)
    except Exception as e:  # noqa: BLE001
        fail("重點個股", e)
    dtrows: list[dict] = []
    try:
        dtrows = build_daytrade(quotes)
    except Exception as e:  # noqa: BLE001
        fail("當沖候選股", e)
    if dtrows and day:
        try:
            build_picks(dtrows, day, [r["date"] for r in ohlc[-5:]])
        except Exception as e:  # noqa: BLE001
            fail("今日 5 檔", e)
    if dtrows and day and ((NOW.hour >= 14 and NOW.date() == day) or os.environ.get("FORCE_INTRADAY")):
        try:
            build_intraday(dtrows, NOW.date() if os.environ.get("FORCE_INTRADAY") else day)
        except Exception as e:  # noqa: BLE001
            fail("1 分 K", e)

    # 7. 訊號
    try:
        build_signals(market_rows, ohlc, fx_hist)
    except Exception as e:  # noqa: BLE001
        fail("訊號", e)

    checks: list[dict] = []
    try:
        checks = crosscheck(day, ohlc, foreign_twse)
    except Exception as e:  # noqa: BLE001
        log(f"兩個來源核對失敗：{e}")
    status = {"updated_at": NOW.isoformat(timespec="minutes"),
              "trade_date": day.isoformat() if day else None,
              "errors": ERRORS, "crosscheck": checks}
    if OTC_MISSING:
        status["otc_missing"] = OTC_MISSING     # 上櫃行情缺：排程守門員看 reason 決定要不要晚點重抓，健康檢查會標出來
    (DATA / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"完成，{len(ERRORS)} 個錯誤")
    # 證交所指數也抓不到才算整體失敗（通常代表網路或來源出問題）
    return 1 if not ohlc else 0


if __name__ == "__main__":
    sys.exit(main())
