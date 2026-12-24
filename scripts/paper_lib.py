#!/usr/bin/env python3
"""模擬交易共用：抓資料、還原權息、策略規則、成本。

回測（paper_backtest.py）和每天的模擬交易紀錄（paper_trade.py）都用這裡的同一套規則，
這樣往後的紀錄驗證的就是回測測過的那套規則，不會偷偷換掉。

只用標準函式庫＋requests。資料來源：FinMind（證交所、期交所、美股收盤）。
"""
from __future__ import annotations

import datetime as dt
import math
import os
import statistics as stx
import time

import requests

TZ = dt.timezone(dt.timedelta(hours=8))
FINMIND = "https://api.finmindtrade.com/api/v4/data"
TOKEN = os.environ.get("FINMIND_TOKEN", "").strip()

# ---------------------------------------------------------------- 成本（每一邊，佔成交金額 %）
STOCK_FEE = 0.1425      # 券商手續費（未打折）
ETF_TAX = 0.10          # ETF 證交稅，賣出時收
FUT_FEE_TAX = 0.01      # 期貨手續費＋期交稅（0.002%），每邊約 0.01%（以微台/小台估，偏保守）
FUT_SLIP_PTS = 1.0      # 期貨每邊滑價 1 點
PAPER_CAPITAL = 1_000_000


LIMIT_GAP = 0.095   # 開盤跳空到 ±9.5% 以上（接近 ±10% 漲跌停）：要買的當作買不到、要賣的當作賣不掉，隔天再試


def gap_pct(bar: dict, prev: dict | None) -> float:
    """開盤相對前一天收盤的跳空（已扣除除權息、分割的參考價調整）。"""
    if not prev or not prev.get("raw_close"):
        return 0.0
    return bar["raw_open"] / (prev["raw_close"] * bar.get("event_ratio", 1.0)) - 1


def open_blocked(gap: float, side: str) -> bool:
    """回測和每天的模擬交易共用同一個規則。"""
    return (side == "buy" and gap >= LIMIT_GAP) or (side == "sell" and gap <= -LIMIT_GAP)


def etf_tick(price: float) -> float:
    return 0.01 if price < 50 else 0.05


# ---------------------------------------------------------------- FinMind
def fm(dataset: str, data_id: str | None, start: str, end: str | None = None, tries: int = 4) -> list[dict]:
    params = {"dataset": dataset, "start_date": start}
    if data_id:
        params["data_id"] = data_id
    if end:
        params["end_date"] = end
    if TOKEN:
        params["token"] = TOKEN
    last = None
    for i in range(tries):
        try:
            r = requests.get(FINMIND, params=params, timeout=60)
            if r.status_code == 402 or r.status_code == 429:
                raise RuntimeError(f"FinMind 限流 {r.status_code}")
            r.raise_for_status()
            j = r.json()
            if j.get("status") not in (200, "200", None):
                raise RuntimeError(f"FinMind {dataset}: {j.get('msg')}")
            return j.get("data", [])
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"FinMind {dataset} {data_id} 讀取失敗：{last}")


def fm_years(dataset: str, data_id: str | None, start: str, end: str | None = None) -> list[dict]:
    """大資料集一年一年抓，避免單次回傳太大。"""
    y0 = int(start[:4])
    y1 = int((end or dt.date.today().isoformat())[:4])
    out = []
    for y in range(y0, y1 + 1):
        s = max(start, f"{y}-01-01")
        e = min(end or "9999-12-31", f"{y}-12-31")
        out += fm(dataset, data_id, s, e)
    return out


# ---------------------------------------------------------------- 0050（還原權息、分割）
def etf_bars(code: str, start: str) -> list[dict]:
    """日線＋還原係數。adj_* 是還原後價格（含息再投入），raw_* 是當天實際價格（算升降單位、漲跌停用）。

    官方「漲跌」(spread) 是相對除權息後的參考價：參考價 = 收盤 − 漲跌。
    參考價明顯低於前一天收盤 → 那天有除息或分割，把之前的價格乘上 參考價／前收。"""
    rows = sorted((r for r in fm("TaiwanStockPrice", code, start) if r.get("close")), key=lambda r: r["date"])
    bars = []
    for r in rows:
        bars.append({"date": r["date"], "raw_open": float(r["open"]), "raw_high": float(r["max"]),
                     "raw_low": float(r["min"]), "raw_close": float(r["close"]),
                     "spread": float(r["spread"]) if r.get("spread") not in (None, "") else None})
    ratios = [1.0] * len(bars)
    for i in range(1, len(bars)):
        sp, pc = bars[i]["spread"], bars[i - 1]["raw_close"]
        if sp is None or not pc:
            continue
        ratio = (bars[i]["raw_close"] - sp) / pc
        if 0.01 < ratio < 0.995:   # 分割最大到 1 拆 22（00631L）
            ratios[i] = ratio
    factor = 1.0
    for i in range(len(bars) - 1, -1, -1):
        b = bars[i]
        for k in ("open", "high", "low", "close"):
            b["adj_" + k] = b["raw_" + k] * factor
        factor *= ratios[i]
        b["event_ratio"] = ratios[i]
    return bars


# ---------------------------------------------------------------- 台指期
def tx_sessions(start: str) -> tuple[dict, dict]:
    """回傳 (日盤, 夜盤)：{(date, contract): bar}。只留月合約（6 碼），不含價差單。"""
    day, night = {}, {}
    for r in fm_years("TaiwanFuturesDaily", "TX", start):
        c = str(r.get("contract_date", "")).strip()
        if not (c.isdigit() and len(c) == 6):
            continue
        try:
            o, cl = float(r["open"]), float(r["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if not o or not cl:
            continue
        bar = {"date": r["date"], "contract": c, "open": o, "close": cl, "high": float(r.get("max") or 0),
               "low": float(r.get("min") or 0), "volume": float(r.get("volume") or 0)}
        (day if r.get("trading_session") == "position" else night if r.get("trading_session") == "after_market" else {})[(r["date"], c)] = bar
    return day, night


def night_convention(day: dict, night: dict) -> dict:
    """FinMind 夜盤的日期是「接著的交易日」還是「開始那天」？
    記在接著的交易日 → 夜盤收盤 ≈ 同一天日盤開盤；記在開始那天 → 夜盤開盤 ≈ 同一天日盤收盤。"""
    before, after = [], []
    for k, n in night.items():
        d = day.get(k)
        if not d:
            continue
        before.append(abs(n["close"] - d["open"]) / d["open"])
        after.append(abs(n["open"] - d["close"]) / d["close"])
    if len(before) < 50:
        return {"checked": len(before), "night_belongs_to": None}
    mb, ma = stx.median(before), stx.median(after)
    return {"checked": len(before), "median_gap_night_close_to_day_open_pct": round(mb * 100, 3),
            "median_gap_night_open_to_day_close_pct": round(ma * 100, 3),
            "night_belongs_to": "next_day" if mb < ma else "same_day"}


def tx_daily(day: dict, night: dict, convention: str) -> list[dict]:
    """每天一筆：成交量最大的合約的日盤開收、同一合約前一天日盤收盤、開盤前那一段夜盤收盤。
    換月那天用新合約前一天的收盤，跳空不會被換月價差污染。"""
    by_date: dict[str, list[dict]] = {}
    for b in day.values():
        by_date.setdefault(b["date"], []).append(b)
    dates = sorted(by_date)
    out = []
    for i in range(1, len(dates)):
        d, p = dates[i], dates[i - 1]
        b = max(by_date[d], key=lambda x: x["volume"])
        prev = day.get((p, b["contract"]))
        if not prev:
            continue
        # 開盤前的夜盤：記在接著的交易日 → night[(d, c)]；記在開始那天 → night[(p, c)]
        nk = (d, b["contract"]) if convention == "next_day" else (p, b["contract"])
        n = night.get(nk)
        out.append({"date": d, "contract": b["contract"], "open": b["open"], "close": b["close"],
                    "prev_close": prev["close"], "night_close": n["close"] if n else None})
    return out


# ---------------------------------------------------------------- 外資台指期未平倉、美股
def foreign_oi(start: str) -> dict[str, int]:
    out = {}
    for r in fm_years("TaiwanFuturesInstitutionalInvestors", "TX", start):
        if "外資" not in r.get("institutional_investors", ""):
            continue
        try:
            out[r["date"]] = int(r["long_open_interest_balance_volume"]) - int(r["short_open_interest_balance_volume"])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def us_closes(sym: str, start: str) -> dict[str, float]:
    return {r["date"]: float(r["Close"]) for r in fm("USStockPrice", sym, start) if r.get("Close")}


def us_last_pct_before(closes: dict[str, float], tw_date: str) -> float | None:
    """台股 tw_date 開盤前最後一個美股收盤日的漲跌 %（美國日期 < 台灣日期 → 在台灣早上 5 點前收盤）。"""
    ks = sorted(k for k in closes if k < tw_date)
    if len(ks) < 2:
        return None
    a, b = closes[ks[-2]], closes[ks[-1]]
    return (b / a - 1) * 100 if a else None


# ---------------------------------------------------------------- 策略規則（只用當時已知的資料）
def sma(vals: list[float], n: int, i: int) -> float | None:
    if i + 1 < n:
        return None
    return sum(vals[i + 1 - n:i + 1]) / n


def etf_signals(bars: list[dict], oi: dict[str, int]) -> dict[str, list[int | None]]:
    """每天收盤後決定「明天開盤要不要拿著 0050」：1＝拿、0＝空手。只用到當天收盤為止的資料。"""
    closes = [b["adj_close"] for b in bars]
    out: dict[str, list[int | None]] = {}
    for n in (20, 60, 120, 200):
        out[f"ma{n}"] = [None if (m := sma(closes, n, i)) is None else int(closes[i] > m) for i in range(len(bars))]
    # 外資台指期淨部位：比自己過去 60 個交易日平均還「沒那麼空」→ 拿
    oi_dates = sorted(oi)
    oi_ma, oi_now = {}, {}
    for j, d in enumerate(oi_dates):
        if j >= 59:
            oi_ma[d] = sum(oi[x] for x in oi_dates[j - 59:j + 1]) / 60
        oi_now[d] = oi[d]
    out["oi_vs_ma60"] = [int(oi_now[b["date"]] > oi_ma[b["date"]]) if b["date"] in oi_ma else None for b in bars]
    out["oi_gt_-85000"] = [int(oi_now[b["date"]] > -85000) if b["date"] in oi_now else None for b in bars]
    out["hold"] = [1] * len(bars)
    return out


def fut_signal(name: str, row: dict, sox_pct: float | None) -> int:
    """台指期日盤（08:45 開盤進、13:45 收盤出）的方向：1 做多、-1 做空、0 不做。開盤前就知道的資料。"""
    if name == "night_follow":
        if row.get("night_close") is None:
            return 0
        x = (row["night_close"] / row["prev_close"] - 1) * 100
        return 1 if x >= 0.5 else -1 if x <= -0.5 else 0
    if name == "sox_follow":
        if sox_pct is None:
            return 0
        return 1 if sox_pct >= 1 else -1 if sox_pct <= -1 else 0
    if name == "gap_fade":
        g = (row["open"] / row["prev_close"] - 1) * 100
        return -1 if g >= 0.5 else 1 if g <= -0.5 else 0
    raise ValueError(name)


def fut_cost_pct(price: float) -> float:
    """一邊的成本（%）：手續費＋稅＋1 點滑價。"""
    return FUT_FEE_TAX + FUT_SLIP_PTS / price * 100


def etf_cost_pct(price_raw: float, side: str) -> float:
    c = STOCK_FEE + etf_tick(price_raw) / price_raw * 100
    if side == "sell":
        c += ETF_TAX
    return c


# ---------------------------------------------------------------- 統計
def stats(rets: list[float], dates: list[str] | None = None) -> dict:
    """rets：每天報酬（小數）。"""
    if not rets:
        return {}
    eq, peak, mdd = 1.0, 1.0, 0.0
    for r in rets:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    n = len(rets)
    yrs = n / 252
    mu = sum(rets) / n
    sd = stx.pstdev(rets) if n > 1 else 0
    return {"days": n, "total_pct": round((eq - 1) * 100, 2),
            "cagr_pct": round((eq ** (1 / yrs) - 1) * 100, 2) if yrs > 0 and eq > 0 else None,
            "vol_pct": round(sd * math.sqrt(252) * 100, 2), "sharpe": round(mu / sd * math.sqrt(252), 2) if sd else None,
            "max_dd_pct": round(mdd * 100, 2), "t_stat": round(mu / (sd / math.sqrt(n)), 2) if sd else None}


def tstat_diff(a: list[float], b: list[float]) -> float | None:
    d = [x - y for x, y in zip(a, b)]
    if len(d) < 3:
        return None
    sd = stx.pstdev(d)
    return round((sum(d) / len(d)) / (sd / math.sqrt(len(d))), 2) if sd else None
