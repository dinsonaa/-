#!/usr/bin/env python3
"""我的持股：特別盯使用者自己有買的股票 → docs/data/holdings.json（看板「我的持股」區）。

持股和買價放在 docs/data/holdings_config.json（使用者自己說的才填，沒說的留空）。
每檔算：
  現價和買價差多少、要漲幾 % 才回到買價、上一次收盤在買價以上是哪一天
  技術面：5／20／60／120／240 日均線、KD（9,3,3）、RSI14、近 120 天轉折的支撐壓力、一年高低
  籌碼：外資、投信、自營商近 5／20 個交易日買賣超（張）、融資餘額 20 日變化
  基本面：最新月營收年增／月增、本益比和淨值比（和自己過去一年比）、最近的現金股利
  回到買價的機會（只是統計，不是預測）：
    a. 用這檔過去 5 年的走勢：任何一天起算，接下來 20／60／120 個交易日內收盤有漲到「同樣幅度」的比例
    b. 用最近一年的波動、假設不漲不跌（隨機漫步）算出碰到買價的機率
  提醒條件：回到買價、跌破支撐、跌破季線、KD 交叉、外資連賣

價格一律用「沒還原權息」的實際成交價，因為買價是實際價格。除息會讓股價變低，但領到的股利不算在價差裡，
所以另外列「含已領股利」的回本價（只算買進日之後除息的，買進日沒填就不算）。
資料：FinMind（日線、法人、融資、月營收、本益比、股利）、Yahoo 股市新聞 RSS 標題。

  python scripts/holdings.py            # 重算並寫檔
  python scripts/holdings.py --dry-run  # 只印出結果（分支測試用）
"""
from __future__ import annotations

import datetime as dt
import json
import math
import statistics as stx
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "docs" / "data"
CONFIG = DATA / "holdings_config.json"
OUT = DATA / "holdings.json"
HORIZONS = (20, 60, 120)


def now() -> dt.datetime:
    return dt.datetime.now(P.TZ)


def tick(p: float) -> float:
    for lim, t in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if p < lim:
            return t
    return 5.0


def rp(x: float | None, p: float) -> float | None:
    if x is None:
        return None
    t = tick(p)
    return round(round(x / t) * t, 2)


def sma(xs: list[float], n: int) -> float | None:
    return sum(xs[-n:]) / n if len(xs) >= n else None


def kd(rows: list[dict], n: int = 9) -> list[tuple[float, float]]:
    k = d = 50.0
    out = []
    for i in range(len(rows)):
        w = rows[max(0, i - n + 1):i + 1]
        hi, lo = max(r["high"] for r in w), min(r["low"] for r in w)
        rsv = 50.0 if hi == lo else (rows[i]["close"] - lo) / (hi - lo) * 100
        k = k * 2 / 3 + rsv / 3
        d = d * 2 / 3 + k / 3
        out.append((k, d))
    return out


def rsi(c: list[float], n: int = 14) -> float | None:
    if len(c) <= n:
        return None
    g = [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    l_ = [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(l_[:n]) / n
    for i in range(n, len(g)):
        ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + l_[i]) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def levels(rows: list[dict], price: float) -> tuple[list[float], list[float]]:
    """近 120 天的轉折高低點，相近的（1.5% 內）合併，取現價上下最近各 2 個（和研究報告同一個做法）。"""
    w = rows[-120:]
    piv = []
    for i in range(3, len(w) - 3):
        if w[i]["high"] == max(x["high"] for x in w[i - 3:i + 4]):
            piv.append(w[i]["high"])
        if w[i]["low"] == min(x["low"] for x in w[i - 3:i + 4]):
            piv.append(w[i]["low"])
    piv.sort()
    groups: list[list[float]] = []
    for p in piv:
        if groups and p <= groups[-1][0] * 1.015:
            groups[-1].append(p)
        else:
            groups.append([p])
    lv = [sum(g) / len(g) for g in groups]
    sup = sorted([x for x in lv if x < price * 0.995], reverse=True)[:2]
    res = sorted([x for x in lv if x > price * 1.005])[:2]
    return [rp(x, price) for x in sup], [rp(x, price) for x in res]


def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def reach_odds(closes: list[float], need_pct: float, vol_daily: float) -> list[dict]:
    """回到買價的機會：a. 自己過去的走勢裡，漲到同樣幅度的比例；b. 不漲不跌的隨機漫步碰到的機率。"""
    out = []
    up = 1 + need_pct / 100
    for h in HORIZONS:
        hits = tot = 0
        for i in range(len(closes) - h):
            tot += 1
            if max(closes[i + 1:i + h + 1]) >= closes[i] * up:
                hits += 1
        hist = round(hits / tot * 100, 1) if tot else None
        rw = None
        if vol_daily > 0:
            rw = 100.0 if need_pct <= 0 else round(2 * (1 - norm_cdf(math.log(up) / (vol_daily * math.sqrt(h)))) * 100, 1)
        out.append({"days": h, "history_pct": hist, "history_samples": tot, "random_walk_pct": rw})
    return out


def lots(x) -> float:
    try:
        return float(x or 0) / 1000
    except (TypeError, ValueError):
        return 0.0


def flows(sym: str, start: str) -> dict:
    rows = P.fm("TaiwanStockInstitutionalInvestorsBuySell", sym, start)
    by: dict[str, dict[str, float]] = {}
    for r in rows:
        n = r.get("name", "")
        who = "外資" if n.startswith("Foreign") else "投信" if n == "Investment_Trust" else "自營商" if n.startswith("Dealer") else None
        if who:
            d = by.setdefault(r["date"], {"外資": 0.0, "投信": 0.0, "自營商": 0.0})
            d[who] += lots(r.get("buy")) - lots(r.get("sell"))
    days = sorted(by)
    out = {"date": days[-1] if days else None}
    for who in ("外資", "投信", "自營商"):
        for n in (5, 20):
            out[f"{who}_{n}d"] = round(sum(by[d][who] for d in days[-n:]))
        streak = 0
        for d in reversed(days):
            v = by[d][who]
            if streak == 0:
                streak = 1 if v > 0 else -1 if v < 0 else 0
                if streak == 0:
                    break
            elif (v > 0) == (streak > 0) and v != 0:
                streak += 1 if streak > 0 else -1
            else:
                break
        out[f"{who}_streak"] = streak
    return out


def margin(sym: str, start: str) -> dict:
    rows = sorted(P.fm("TaiwanStockMarginPurchaseShortSale", sym, start), key=lambda r: r["date"])
    if not rows:
        return {}
    bal = [float(r.get("MarginPurchaseTodayBalance") or 0) for r in rows]
    short = [float(r.get("ShortSaleTodayBalance") or 0) for r in rows]
    return {"date": rows[-1]["date"], "margin_balance": round(bal[-1]), "margin_chg_20d": round(bal[-1] - bal[max(0, len(bal) - 21)]),
            "short_balance": round(short[-1]), "short_chg_20d": round(short[-1] - short[max(0, len(short) - 21)])}


def revenue(sym: str, start: str) -> dict:
    rows = sorted(P.fm("TaiwanStockMonthRevenue", sym, start), key=lambda r: (r.get("revenue_year"), r.get("revenue_month")))
    if not rows:
        return {}
    last = rows[-1]
    y, m, v = int(last["revenue_year"]), int(last["revenue_month"]), float(last["revenue"])
    prev = {(int(r["revenue_year"]), int(r["revenue_month"])): float(r["revenue"]) for r in rows}
    pm = (y, m - 1) if m > 1 else (y - 1, 12)
    yoy = (v / prev[(y - 1, m)] - 1) * 100 if prev.get((y - 1, m)) else None
    mom = (v / prev[pm] - 1) * 100 if prev.get(pm) else None
    return {"ym": f"{y}-{m:02d}", "revenue_100m": round(v / 1e8, 2), "yoy_pct": None if yoy is None else round(yoy, 1),
            "mom_pct": None if mom is None else round(mom, 1)}


def valuation(sym: str, start: str) -> dict:
    rows = sorted(P.fm("TaiwanStockPER", sym, start), key=lambda r: r["date"])
    if not rows:
        return {}
    last = rows[-1]

    def pctile(key):
        xs = [float(r[key]) for r in rows if r.get(key) not in (None, "", 0)]
        x = float(last.get(key) or 0)
        return None if not xs or not x else round(sum(v <= x for v in xs) / len(xs) * 100)
    return {"date": last["date"], "per": last.get("PER"), "pbr": last.get("PBR"), "yield_pct": last.get("dividend_yield"),
            "per_pctile_1y": pctile("PER"), "pbr_pctile_1y": pctile("PBR")}


def dividends(sym: str, start: str) -> list[dict]:
    out = []
    for r in P.fm("TaiwanStockDividend", sym, start):
        cash = sum(float(r.get(k) or 0) for k in ("CashEarningsDistribution", "CashStatutorySurplus"))
        stock = sum(float(r.get(k) or 0) for k in ("StockEarningsDistribution", "StockStatutorySurplus"))
        ex = r.get("CashExDividendTradingDate") or r.get("StockExDividendTradingDate") or ""
        if cash or stock:
            out.append({"year": r.get("year"), "cash": round(cash, 4), "stock": round(stock, 4), "ex_date": ex or None})
    return sorted(out, key=lambda x: x["ex_date"] or "")[-4:]


def news(sym: str, market: str) -> list[dict]:
    try:
        import xml.etree.ElementTree as ET
        r = P.requests.get(f"https://tw.stock.yahoo.com/rss?s={sym}{'.TWO' if market == '上櫃' else '.TW'}", timeout=20,
                           headers={"User-Agent": "Mozilla/5.0 (tw-stock-dashboard holdings)"})
        r.raise_for_status()
        out = []
        for it in ET.fromstring(r.content).iter("item"):
            out.append({"title": (it.findtext("title") or "").strip(), "time": (it.findtext("pubDate") or "").strip()})
            if len(out) >= 5:
                break
        return out
    except Exception as e:  # noqa: BLE001
        return [{"title": f"新聞讀取失敗：{e}", "time": ""}]


def info(sym: str) -> dict:
    for r in P.fm("TaiwanStockInfo", sym, "2000-01-01"):
        if r.get("stock_id") == sym:
            return {"name": r.get("stock_name"), "industry": r.get("industry_category"),
                    "market": "上櫃" if r.get("type") == "tpex" else "上市" if r.get("type") == "twse" else r.get("type")}
    return {}


def analyze(h: dict, t: dt.datetime) -> dict:
    sym = h["symbol"]
    today = t.date()
    out: dict = {"symbol": sym, "cost": h.get("cost"), "shares": h.get("shares"), "since": h.get("since"),
                 "source": h.get("source", ""), "errors": []}
    try:
        out.update(info(sym))
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"基本資料：{e}")
    raw = sorted((r for r in P.fm("TaiwanStockPrice", sym, (today - dt.timedelta(days=365 * 5 + 30)).isoformat())
                  if r.get("close") and float(r["close"]) > 0), key=lambda r: r["date"])
    rows = [{"date": r["date"], "open": float(r["open"]), "high": float(r["max"]), "low": float(r["min"]),
             "close": float(r["close"]), "vol": float(r.get("Trading_Volume") or 0) / 1000} for r in raw]
    if len(rows) < 60:
        out["errors"].append(f"日線只有 {len(rows)} 天，算不出來")
        return out
    c = [r["close"] for r in rows]
    p, prev = c[-1], c[-2]
    year = rows[-250:]
    rets = [math.log(year[i]["close"] / year[i - 1]["close"]) for i in range(1, len(year))]
    vol = stx.stdev(rets) if len(rets) > 20 else 0.0
    ma = {n: rp(sma(c, n), p) for n in (5, 20, 60, 120, 240)}
    kds = kd(rows)
    (k, d), (pk, pd) = kds[-1], kds[-2]
    sup, res = levels(rows, p)
    hi52, lo52 = max(r["high"] for r in year), min(r["low"] for r in year)
    v5, v20 = sma([r["vol"] for r in rows], 5), sma([r["vol"] for r in rows], 20)
    tech = {"date": rows[-1]["date"], "close": p, "chg_pct": round((p / prev - 1) * 100, 2), "ma": ma,
            "trend": ("多頭排列" if ma[20] and ma[60] and p > ma[20] > ma[60] else "空頭排列" if ma[20] and ma[60] and p < ma[20] < ma[60]
                      else "整理"),
            "k": round(k, 1), "d": round(d, 1),
            "kd_cross": "黃金交叉（K 往上穿過 D）" if pk <= pd and k > d else "死亡交叉（K 往下穿過 D）" if pk >= pd and k < d else "",
            "kd_zone": "超買區（80 以上）" if k >= 80 else "超賣區（20 以下）" if k <= 20 else "",
            "rsi14": round(rsi(c) or 0, 1), "support": sup, "resistance": res,
            "hi52": hi52, "lo52": lo52, "vol_ratio_5_20": round(v5 / v20, 2) if v20 else None,
            "vol_daily_pct": round(vol * 100, 2), "vol_year_pct": round(vol * math.sqrt(250) * 100, 1)}
    out["tech"] = tech
    cost = h.get("cost")
    if cost:
        need = (cost / p - 1) * 100
        above = [r["date"] for r in rows if r["close"] >= cost]
        out["vs_cost"] = {"cost": cost, "close": p, "pnl_pct": round((p / cost - 1) * 100, 2), "need_pct": round(need, 2),
                          "need_ticks": round((cost - p) / tick(p)) if p < cost else 0,
                          "last_close_at_or_above": above[-1] if above else None,
                          "days_in_5y_at_or_above": len(above), "days_in_5y": len(rows),
                          "odds": reach_odds(c, need, vol) if need > 0 else [],
                          "odds_note": ("「過去走勢」是這檔過去 5 年任何一天起算、之後 N 個交易日內收盤漲到同樣幅度的比例；"
                                        "「隨機漫步」是用最近一年的波動、假設不漲不跌算的碰到機率。兩個都只是統計，"
                                        "不代表這次會發生，也不知道哪一天。")}
    start60 = (today - dt.timedelta(days=60)).isoformat()
    for key, fn, start in (("flows", flows, start60), ("margin", margin, start60),
                           ("revenue", revenue, (today - dt.timedelta(days=430)).isoformat()),
                           ("valuation", valuation, (today - dt.timedelta(days=370)).isoformat()),
                           ("dividends", dividends, (today - dt.timedelta(days=365 * 3)).isoformat())):
        try:
            out[key] = fn(sym, start)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{key}：{e}")
    if cost and h.get("since") and out.get("dividends"):
        got = sum(x["cash"] for x in out["dividends"] if x["ex_date"] and x["ex_date"] > h["since"])
        out["vs_cost"]["cash_dividends_since_buy"] = round(got, 4)
        out["vs_cost"]["breakeven_with_dividends"] = round(cost - got, 2)
    out["news"] = news(sym, out.get("market") or "上市")
    out["alerts"] = alerts(out)
    return out


def alerts(x: dict) -> list[dict]:
    """提醒條件：triggered＝現在已經成立。條件寫死在這裡，看板和早晚報都照這份。"""
    tch, vc, fl = x.get("tech") or {}, x.get("vs_cost") or {}, x.get("flows") or {}
    p = tch.get("close")
    if p is None:
        return []
    out = []
    if vc:
        out.append({"name": "回到買價", "rule": f"收盤 ≥ 買價 {vc['cost']}", "triggered": p >= vc["cost"]})
    if tch.get("support"):
        s = tch["support"][0]
        out.append({"name": "跌破支撐", "rule": f"收盤 < 近期支撐 {s}", "triggered": p < s})
    if tch["ma"].get(60):
        out.append({"name": "季線", "rule": f"收盤 < 60 日線 {tch['ma'][60]}", "triggered": p < tch["ma"][60]})
    if tch.get("resistance"):
        r = tch["resistance"][0]
        out.append({"name": "突破壓力", "rule": f"收盤 > 近期壓力 {r}", "triggered": p > r})
    out.append({"name": "KD 交叉", "rule": "K 和 D 今天交叉", "triggered": bool(tch.get("kd_cross")), "note": tch.get("kd_cross", "")})
    if "外資_streak" in fl:
        out.append({"name": "外資連賣", "rule": "外資連續 3 天以上賣超", "triggered": fl["外資_streak"] <= -3,
                    "note": f"目前連續 {abs(fl['外資_streak'])} 天{'買' if fl['外資_streak'] > 0 else '賣' if fl['外資_streak'] < 0 else '持平'}"})
    return out


def run() -> dict:
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    t = now()
    items = []
    for h in cfg.get("holdings") or []:
        try:
            items.append(analyze(h, t))
        except Exception as e:  # noqa: BLE001
            items.append({"symbol": h.get("symbol"), "cost": h.get("cost"), "errors": [str(e)]})
    return {"generated_at": t.isoformat(timespec="minutes"),
            "note": ("買價是你自己說的。價格用實際成交價（沒還原權息）。回到買價的機會只是統計，不知道哪一天，也不是投資建議。"),
            "holdings": items}


def main() -> int:
    out = run()
    for x in out["holdings"]:
        print(json.dumps(x, ensure_ascii=False, indent=1))
    if "--dry-run" not in sys.argv:
        OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
