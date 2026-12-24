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
HORIZONS = (20, 60, 120, 250)


def now() -> dt.datetime:
    return dt.datetime.now(P.TZ)


def tick(p: float, etf: bool = False) -> float:
    if etf:
        return P.etf_tick(p)
    for lim, t in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if p < lim:
            return t
    return 5.0


def rp(x: float | None, p: float, etf: bool = False) -> float | None:
    if x is None:
        return None
    t = tick(p, etf)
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


def levels(rows: list[dict], price: float, etf: bool = False) -> tuple[list[float], list[float]]:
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
    return [rp(x, price, etf) for x in sup], [rp(x, price, etf) for x in res]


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
    etf = sym.startswith("00")
    out: dict = {"symbol": sym, "cost": h.get("cost"), "shares": h.get("shares"), "since": h.get("since"),
                 "source": h.get("source", ""), "is_etf": etf, "errors": []}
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
    ma = {n: rp(sma(c, n), p, etf) for n in (5, 20, 60, 120, 240)}
    kds = kd(rows)
    (k, d), (pk, pd) = kds[-1], kds[-2]
    sup, res = levels(rows, p, etf)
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
    try:
        adj = P.etf_bars(sym, (today - dt.timedelta(days=365 * 5 + 30)).isoformat())
        for b in adj:
            b.update(high=b["raw_high"], low=b["raw_low"], close=b["raw_close"])
        out["verify"] = verify(adj, round_trip(etf))
        out["verify_note"] = (f"用這檔自己過去 5 年（{adj[0]['date']} 起）：訊號那天收盤後才知道，所以隔天開盤買，"
                              f"看 5、20 個交易日後收盤的漲跌（還原權息），跟「任何一天隔天開盤買」比。重疊的訊號只算一次。"
                              f"差距要大到 2 個標準誤以上、而且至少 {MIN_SIGNALS} 次，才算看得出來。"
                              f"現股買賣一次的成本約 {round_trip(etf):.3f}%（扣成本平均另外列）。")
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"訊號驗證：{e}")
    start60 = (today - dt.timedelta(days=60)).isoformat()
    div_start = min((today - dt.timedelta(days=365 * 3)).isoformat(), h.get("since") or "9999")
    jobs = [("flows", flows, start60), ("margin", margin, start60), ("dividends", dividends, div_start)]
    if not etf:   # ETF 沒有月營收、本益比
        jobs += [("revenue", revenue, (today - dt.timedelta(days=430)).isoformat()),
                 ("valuation", valuation, (today - dt.timedelta(days=370)).isoformat())]
    for key, fn, start in jobs:
        try:
            out[key] = fn(sym, start)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{key}：{e}")
    if etf:
        try:
            out["driver"] = sox_driver(rows, today)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"費半：{e}")
    cost = h.get("cost")
    if cost:
        out["vs_cost"] = vs_cost(h, rows, c, vol, out.get("dividends") or [], etf)
    out["position"] = position(h, p, rows[-1]["date"], out.get("dividends") or [], etf)
    out["news"] = news(sym, out.get("market") or "上市")
    out["alerts"] = alerts(out)
    return out


# ---------------------------------------------------------------- 訊號驗證：用這檔自己過去 5 年
FEE = 0.1425                    # 券商手續費（%，未打折）
TAX_STOCK, TAX_ETF = 0.3, 0.1   # 證交稅（%，賣出時收）
ROUND_TRIP = FEE * 2 + TAX_STOCK   # 現股買賣一次（%，沒算滑價）


def round_trip(etf: bool) -> float:
    return FEE * 2 + (TAX_ETF if etf else TAX_STOCK)


def breakeven(cost: float, dividends: float, etf: bool) -> float:
    """賣掉剛好不賠的價格：買進付了手續費，領過的現金股利扣回來，賣出還要付手續費和證交稅。
    賣價 ×（1 − 手續費 − 證交稅）＝ 買價 ×（1 ＋ 手續費）− 已領現金股利"""
    tax = TAX_ETF if etf else TAX_STOCK
    return (cost * (1 + FEE / 100) - dividends) / (1 - FEE / 100 - tax / 100)


def vs_cost(h: dict, rows: list[dict], c: list[float], vol: float, divs: list[dict], etf: bool) -> dict:
    """對買價（舊欄位，意思不變）和對含息回本價（新欄位）。回本機會用回本價算。"""
    cost, p = h["cost"], c[-1]
    since = h.get("since")
    if h.get("dividends_received") is not None:
        # 分好幾次買的：已經領過的每股股利（照股數加權）直接寫在設定檔，之後再除息的自動加上去
        asof = h.get("dividends_as_of") or since or ""
        got = round(float(h["dividends_received"]) + sum(x["cash"] for x in divs if x["ex_date"] and x["ex_date"] > asof), 4)
    else:
        got = round(sum(x["cash"] for x in divs if x["ex_date"] and since and x["ex_date"] > since), 4) if since else None
    be = round(breakeven(cost, got or 0.0, etf), 2)
    need_be = (be / p - 1) * 100
    above = [r["date"] for r in rows if r["close"] >= cost]
    above_be = [r["date"] for r in rows if r["close"] >= be]
    out = {"cost": cost, "close": p, "pnl_pct": round((p / cost - 1) * 100, 2), "need_pct": round((cost / p - 1) * 100, 2),
           "need_ntd": round(max(cost - p, 0), 2),
           "since": since, "cash_dividends_since_buy": got,
           "breakeven": be, "breakeven_note": (f"已算進買進後領的現金股利 {got} 元、買賣手續費 {FEE}%、證交稅 {TAX_ETF if etf else TAX_STOCK}%"
                                                if got is not None else "沒有買進日，股利沒算進去；只算手續費和證交稅"),
           "pnl_pct_with_dividends": round(((p * (1 - FEE / 100 - (TAX_ETF if etf else TAX_STOCK) / 100) + (got or 0))
                                            / (cost * (1 + FEE / 100)) - 1) * 100, 2),
           "need_pct_breakeven": round(need_be, 2), "need_ntd_breakeven": round(max(be - p, 0), 2),
           "above_breakeven": p >= be,
           "cushion_pct": round((1 - be / p) * 100, 2) if p >= be else None,   # 賺錢時：再跌幾 % 會跌回回本價
           "cushion_ntd": round(p - be, 2) if p >= be else None,
           "last_close_at_or_above": above[-1] if above else None,
           "days_in_5y_at_or_above": len(above), "days_in_5y": len(rows),
           "last_close_at_or_above_breakeven": above_be[-1] if above_be else None,
           "odds_basis": "含息回本價", "odds": reach_odds(c, need_be, vol) if need_be > 0 else [],
           "odds_note": ("回到含息回本價的機會。「過去走勢」是這檔過去 5 年任何一天起算、之後 N 個交易日內收盤漲到同樣幅度的比例；"
                         "「隨機漫步」是用最近一年的波動、假設不漲不跌算的碰到機率。兩個都只是統計，"
                         "不代表這次會發生，也不知道哪一天。")}
    if got:
        out["breakeven_with_dividends"] = round(cost - got, 2)   # 舊欄位：只扣股利、不含手續費稅
    return out


def position(h: dict, close: float, close_date: str, divs: list[dict], etf: bool) -> dict | None:
    """股數和金額（使用者 12/24 選擇公開）：每一批的成本、已領現金股利、現在市值，扣估計的賣出手續費和證交稅後的損益（元）。
    手續費用牌告 0.1425%，沒打券商折扣，所以和券商畫面會差幾元。除息日前一天以前買的那一批才算有領到。"""
    lots = h.get("lots") or []
    if not lots:
        return None
    tax = TAX_ETF if etf else TAX_STOCK
    shares = sum(int(x["shares"]) for x in lots)
    gross_cost = sum(x["shares"] * x["price"] for x in lots)
    buy_fee = sum(round(x["shares"] * x["price"] * FEE / 100) for x in lots)
    divs_got = []
    for d in divs:
        ex = d.get("ex_date")
        if not ex or ex > close_date or not d.get("cash"):
            continue
        n = sum(int(x["shares"]) for x in lots if x["date"] < ex)
        if n:
            divs_got.append({"ex_date": ex, "cash": d["cash"], "shares": n, "ntd": round(n * d["cash"])})
    if h.get("dividends_as_of"):     # 設定檔記的已領股利（照股數加權）比抓到的除息紀錄更早的部分
        seen = sum(x["ntd"] for x in divs_got)
        cfg_total = round(float(h.get("dividends_received") or 0) * shares)
        if cfg_total > seen:
            divs_got.insert(0, {"ex_date": None, "cash": None, "shares": shares, "ntd": cfg_total - seen,
                                "note": "設定檔記的、抓不到除息紀錄的部分"})
    div_ntd = sum(x["ntd"] for x in divs_got)
    value = round(shares * close)
    sell_cost = round(value * FEE / 100) + round(value * tax / 100)
    cost_ntd = round(gross_cost) + buy_fee
    pnl = value - sell_cost + div_ntd - cost_ntd
    return {"shares": shares, "lots": [{"date": x["date"], "shares": x["shares"], "price": x["price"]} for x in lots],
            "cost_ntd": cost_ntd, "buy_fee_ntd": buy_fee, "close": close, "close_date": close_date,
            "value_ntd": value, "sell_cost_ntd": sell_cost, "dividends_ntd": div_ntd, "dividends_detail": divs_got,
            "pnl_ntd": pnl, "pnl_pct": round(pnl / cost_ntd * 100, 2) if cost_ntd else None,
            "pnl_ntd_price_only": value - round(gross_cost),
            "note": (f"成本＝股數×買價＋買進手續費；損益＝現在市值－賣出手續費和證交稅（{FEE}%＋{tax}%）＋已領現金股利－成本。"
                     "手續費用牌告 0.1425%，沒打券商折扣，所以和券商畫面會差幾元。")}


def totals(items: list[dict]) -> dict:
    have = [x for x in items if x.get("position")]
    miss = [f"{x.get('name') or ''} {x.get('symbol')}".strip() for x in items if not x.get("position")]
    if not have:
        return {}
    k = ("cost_ntd", "value_ntd", "sell_cost_ntd", "dividends_ntd", "pnl_ntd")
    out = {key: sum(x["position"][key] for x in have) for key in k}
    out["pnl_pct"] = round(out["pnl_ntd"] / out["cost_ntd"] * 100, 2) if out["cost_ntd"] else None
    out["count"] = len(have)
    out["missing"] = miss
    out["note"] = ("只加有股數的持股" + (f"；{'、'.join(miss)} 還沒有股數，沒算進去" if miss else "") + "。")
    return out


def sox_driver(rows: list[dict], today: dt.date) -> dict:
    """費半 ETF 的主要驅動：前一晚美股費城半導體指數。過去一年這檔每天漲跌和前一晚費半漲跌的關係。"""
    sox = P.us_closes("^SOX", (today - dt.timedelta(days=400)).isoformat())
    ks = sorted(sox)
    last = {"date": ks[-1], "close": round(sox[ks[-1]], 2), "pct": round((sox[ks[-1]] / sox[ks[-2]] - 1) * 100, 2)} if len(ks) > 1 else {}
    xs, ys = [], []
    for i in range(max(1, len(rows) - 250), len(rows)):
        s = P.us_last_pct_before(sox, rows[i]["date"])
        if s is not None:
            xs.append(s)
            ys.append((rows[i]["close"] / rows[i - 1]["close"] - 1) * 100)
    out = {"name": "費城半導體指數（前一晚美股收盤）", "last": last, "days": len(xs)}
    if len(xs) > 30:
        mx, my = stx.fmean(xs), stx.fmean(ys)
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        vx = sum((x - mx) ** 2 for x in xs)
        vy = sum((y - my) ** 2 for y in ys)
        out["corr"] = round(cov / math.sqrt(vx * vy), 2) if vx and vy else None
        out["beta"] = round(cov / vx, 2) if vx else None
        out["note"] = (f"過去一年這檔每天的漲跌和前一晚費半的相關 {out['corr']}，費半漲 1% 這檔平均約漲 {out['beta']}%"
                       "（差的部分主要是台股交易時間和匯率）。")
    return out
VERIFY_H = (5, 20)
MIN_SIGNALS = 20


def signal_days(bars: list[dict]) -> dict[str, list[int]]:
    """每一種訊號出現的日子（收盤後才知道）。"""
    kds = kd(bars)
    c = [b["adj_close"] for b in bars]
    out = {k: [] for k in ("kd_golden", "kd_golden_low", "kd_death", "kd_death_high", "ma60_up", "ma60_down")}
    for i in range(60, len(bars)):
        (k, d), (pk, pd) = kds[i], kds[i - 1]
        if pk <= pd and k > d:
            out["kd_golden"].append(i)
            if k < 20 or pk < 20:
                out["kd_golden_low"].append(i)
        if pk >= pd and k < d:
            out["kd_death"].append(i)
            if k > 80 or pk > 80:
                out["kd_death_high"].append(i)
        m, pm = sum(c[i - 59:i + 1]) / 60, sum(c[i - 60:i]) / 60
        if c[i - 1] <= pm and c[i] > m:
            out["ma60_up"].append(i)
        if c[i - 1] >= pm and c[i] < m:
            out["ma60_down"].append(i)
    return out


VERIFY_LABELS = {"kd_golden": "KD 黃金交叉（全部）", "kd_golden_low": "KD 黃金交叉在 20 以下",
                 "kd_death": "KD 死亡交叉（全部）", "kd_death_high": "KD 死亡交叉在 80 以上",
                 "ma60_up": "收盤站上 60 日線", "ma60_down": "收盤跌破 60 日線"}


def fwd(bars: list[dict], i: int, h: int) -> float | None:
    """訊號那天收盤後才知道，所以隔天開盤買、h 個交易日後收盤看漲跌（%，還原權息）。"""
    if i + h >= len(bars):
        return None
    return (bars[i + h]["adj_close"] / bars[i + 1]["adj_open"] - 1) * 100


def verify(bars: list[dict], cost_rt: float = ROUND_TRIP) -> list[dict]:
    """每種訊號：之後 5、20 個交易日的平均漲跌和上漲比例，跟「任何一天隔天開盤買」比。
    同一個 h 裡重疊的訊號只算第一個，避免同一段走勢算好幾次。差距除以標準誤 ≥ 2 才算看得出來。"""
    days = signal_days(bars)
    base = {h: [x for i in range(60, len(bars)) if (x := fwd(bars, i, h)) is not None] for h in VERIFY_H}
    out = []
    for key, idx in days.items():
        row = {"key": key, "label": VERIFY_LABELS[key], "signals": len(idx), "last": bars[idx[-1]]["date"] if idx else None,
               "horizons": []}
        for h in VERIFY_H:
            xs, last = [], -10 ** 9
            for i in idx:
                if i - last >= h and (x := fwd(bars, i, h)) is not None:
                    xs.append(x)
                    last = i
            b = base[h]
            r = {"days": h, "n": len(xs), "mean_pct": None, "up_pct": None, "base_mean_pct": round(stx.fmean(b), 3) if b else None,
                 "base_up_pct": round(sum(x > 0 for x in b) / len(b) * 100, 1) if b else None, "diff_pct": None, "t": None}
            if xs:
                r["mean_pct"] = round(stx.fmean(xs), 3)
                r["up_pct"] = round(sum(x > 0 for x in xs) / len(xs) * 100, 1)
                r["net_mean_pct"] = round(stx.fmean(xs) - cost_rt, 3)
            if len(xs) >= 2 and b:
                diff = stx.fmean(xs) - stx.fmean(b)
                se = stx.stdev(xs) / math.sqrt(len(xs))
                r["diff_pct"] = round(diff, 3)
                r["t"] = round(diff / se, 2) if se else None
            bull = key in ("kd_golden", "kd_golden_low", "ma60_up")
            if len(xs) < MIN_SIGNALS:
                r["verdict"] = f"只有 {len(xs)} 次，太少，看不出來"
            elif r["t"] is not None and r["t"] >= 2:
                r["verdict"] = "之後比平常漲得多" + ("（跟訊號意思一樣）" if bull else "（跟訊號意思相反）")
            elif r["t"] is not None and r["t"] <= -2:
                r["verdict"] = "之後比平常差" + ("（跟訊號意思相反）" if bull else "（跟訊號意思一樣）")
            else:
                r["verdict"] = "跟平常差不多，沒有用"
            row["horizons"].append(r)
        out.append(row)
    return out


def alerts(x: dict) -> list[dict]:
    """提醒條件：triggered＝現在已經成立。條件寫死在這裡，看板和早晚報都照這份。"""
    tch, vc, fl = x.get("tech") or {}, x.get("vs_cost") or {}, x.get("flows") or {}
    p = tch.get("close")
    if p is None:
        return []
    out = []
    if vc:
        # 還沒回本：提醒回到回本價／買價；已經賺錢：提醒跌回回本價／買價
        if vc.get("breakeven"):
            if vc.get("above_breakeven"):
                out.append({"name": "跌回回本價", "rule": f"收盤 < 含息回本價 {vc['breakeven']}", "triggered": p < vc["breakeven"]})
            else:
                out.append({"name": "回到回本價", "rule": f"收盤 ≥ 含息回本價 {vc['breakeven']}", "triggered": p >= vc["breakeven"]})
        if p > vc["cost"]:
            out.append({"name": "跌回買價", "rule": f"收盤 < 買價 {vc['cost']}", "triggered": False})
        else:
            out.append({"name": "回到買價", "rule": f"收盤 ≥ 買價 {vc['cost']}", "triggered": p >= vc["cost"]})
    if tch.get("support"):
        s = tch["support"][0]
        out.append({"name": "跌破支撐", "rule": f"收盤 < 近期支撐 {s}", "triggered": p < s})
    if tch["ma"].get(60):
        out.append({"name": "季線", "rule": f"收盤 < 60 日線 {tch['ma'][60]}", "triggered": p < tch["ma"][60]})
    if tch.get("resistance"):
        r = tch["resistance"][0]
        out.append({"name": "突破壓力", "rule": f"收盤 > 近期壓力 {r}", "triggered": p > r})
    vmap = {v["key"]: v for v in x.get("verify") or []}

    def vnote(key: str) -> str:
        v = vmap.get(key)
        if not v:
            return ""
        h = next((r for r in v["horizons"] if r["days"] == 20), None)
        return f"驗證：{h['verdict']}（過去 5 年 {h['n']} 次，20 天後平均 {h['mean_pct']}%，平常 {h['base_mean_pct']}%）" if h and h["n"] else ""
    cross = tch.get("kd_cross", "")
    key = ("kd_golden_low" if tch.get("k", 50) < 20 else "kd_golden") if cross.startswith("黃金") else \
          ("kd_death_high" if tch.get("k", 50) > 80 else "kd_death") if cross.startswith("死亡") else "kd_golden"
    out.append({"name": "KD 交叉", "rule": "K 和 D 今天交叉", "triggered": bool(cross),
                "note": "；".join(x for x in (cross, vnote(key)) if x)})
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
            "holdings": items, "total": totals(items)}


def main() -> int:
    out = run()
    for x in out["holdings"]:
        print(json.dumps(x, ensure_ascii=False, indent=1))
    if "--dry-run" not in sys.argv:
        OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
