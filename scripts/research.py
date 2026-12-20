"""每日研究報告：把「今日 5 檔」做成可查核的研究資料（docs/data/research.json）。

對應 12 組研究提示詞中可以自動化、而且不涉及實際下單的部分：
  2 技術分析（日線＋週線、支撐壓力、趨勢、三種情境）
  3 新聞整理（只做關鍵字分類，標出事實或推測）
  7 財報與基本面（最新一季、月營收）
  8 反方審查（自動列出反對理由與要追蹤的指標）
  9 同業估值比較（本益比、股價淨值比、殖利率在同產業的位置）
 10 情境與敏感度（EPS × 本益比，公式公開）
 11 事件日曆（除權息、月營收、財報期限、新聞中的法說會等）
 12 資料查核（每個數字的來源與日期、過期或對不上的地方）
（4 策略回測在 backtest_picks.py；1、5、6 需要你自己的部位或交易紀錄，先不做。）

資料來源：證交所 OpenAPI（上市）、櫃買中心 OpenAPI（上櫃，盡量）、富果日 K、Yahoo 股市新聞 RSS。
環境變數：FUGLE_API_KEY（日 K 用）。
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import statistics as st
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tw_rules  # noqa: E402

TPE = ZoneInfo("Asia/Taipei")
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
FUGLE = "https://api.fugle.tw/marketdata/v1.0/stock"
KEY = os.environ.get("FUGLE_API_KEY", "").strip()
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (tw-stock-dashboard research)"
errors: list[str] = []


def now() -> dt.datetime:
    return dt.datetime.now(TPE)


def num(x):
    try:
        v = float(str(x).replace(",", "").strip())
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def roc(d: str) -> str | None:
    """1151217 → 2026-12-17"""
    d = str(d or "").strip()
    if len(d) == 7 and d.isdigit():
        return f"{int(d[:3]) + 1911}-{d[3:5]}-{d[5:]}"
    return None


def getj(url: str, **kw):
    for i in range(3):
        try:
            r = S.get(url, timeout=30, **kw)
            if r.status_code == 429:
                time.sleep(15); continue
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            if i == 2:
                errors.append(f"{url.split('?')[0]}：{str(e)[:120]}")
            time.sleep(2)
    return None


# ---------- 全市場表（一次抓、各檔共用）----------
def twse(name: str, kind="opendata") -> list:
    return getj(f"https://openapi.twse.com.tw/v1/{kind}/{name}") or []


def tpex(name: str) -> list:
    return getj(f"https://www.tpex.org.tw/openapi/v1/{name}") or []


def by_code(rows: list, *keys) -> dict:
    out = {}
    for r in rows:
        for k in keys:
            c = str(r.get(k, "")).strip()
            if c:
                out[c] = r; break
    return out


def load_market():
    m = {}
    m["val"] = by_code(twse("BWIBBU_ALL", "exchangeReport"), "Code")
    for r in tpex("tpex_mainboard_peratio_analysis"):
        c = str(r.get("SecuritiesCompanyCode", "")).strip()
        if c:
            m["val"][c] = {"Code": c, "Name": r.get("CompanyName"), "PEratio": r.get("PriceEarningRatio"),
                           "DividendYield": r.get("YieldRatio") or r.get("DividendYield"), "PBratio": r.get("PriceBookRatio"),
                           "Date": r.get("Date"), "_mkt": "上櫃"}
    m["eps"] = by_code(twse("t187ap14_L") + tpex("mopsfin_t187ap14_O"), "公司代號", "SecuritiesCompanyCode")
    m["rev"] = by_code(twse("t187ap05_L") + tpex("mopsfin_t187ap05_O"), "公司代號", "SecuritiesCompanyCode")
    m["inc"] = by_code(twse("t187ap06_L_ci") + tpex("mopsfin_t187ap06_O_ci"), "公司代號", "SecuritiesCompanyCode")
    m["bal"] = by_code(twse("t187ap07_L_ci") + tpex("mopsfin_t187ap07_O_ci"), "公司代號", "SecuritiesCompanyCode")
    m["info"] = by_code(twse("t187ap03_L") + tpex("mopsfin_t187ap03_O"), "公司代號", "SecuritiesCompanyCode")
    m["exd"] = twse("TWT48U_ALL", "exchangeReport")
    return m


def field(row: dict, *names):
    for n in names:
        for k, v in row.items():
            if k.strip() == n:
                return v
    return None


# ---------- 日 K ----------
def candles(sym: str) -> list[dict]:
    if not KEY:
        errors.append("缺 FUGLE_API_KEY，無法取得日 K"); return []
    to = now().date()
    frm = to - dt.timedelta(days=364)
    base = {"timeframe": "D", "from": frm.isoformat(), "to": to.isoformat(), "fields": "open,high,low,close,volume"}
    # 還原除權息：不還原的話，除息那天的跳空會被當成大跌，回測的停損、均線、RSI 都會被扭曲
    rows = []
    try:
        r = S.get(f"{FUGLE}/historical/candles/{sym}", headers={"X-API-KEY": KEY}, params={**base, "adjusted": "true"}, timeout=30)
        if r.status_code == 200:
            rows = r.json().get("data") or []
        else:
            print(f"{sym} 還原日 K：HTTP {r.status_code} {r.text[:120]}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"{sym} 還原日 K：{e}", flush=True)
    time.sleep(1.2)
    if not rows:
        CANDLES_UNADJUSTED.add(sym)
        j = getj(f"{FUGLE}/historical/candles/{sym}", headers={"X-API-KEY": KEY}, params=base)
        time.sleep(1.2)
        rows = (j or {}).get("data") or []
    return sorted(rows, key=lambda r: r["date"])


CANDLES_UNADJUSTED: set[str] = set()   # 還原版拿不到、改用未還原日 K 的股票（報告會註明）


def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def ema_list(xs, n):
    k, e, out = 2 / (n + 1), None, []
    for x in xs:
        e = x if e is None else e + k * (x - e); out.append(e)
    return out


def rsi(xs, n=14):
    if len(xs) <= n:
        return None
    g = l = 0.0
    for i in range(1, n + 1):
        d = xs[i] - xs[i - 1]; g += max(d, 0) / n; l += max(-d, 0) / n
    for i in range(n + 1, len(xs)):
        d = xs[i] - xs[i - 1]; g = (g * (n - 1) + max(d, 0)) / n; l = (l * (n - 1) + max(-d, 0)) / n
    return 100.0 if l == 0 else 100 - 100 / (1 + g / l)


def tick(p: float, etf: bool) -> float:
    t = tw_rules.tick(p, etf)
    return int(t) if t >= 1 else t


def rp(x, t):
    if x is None:
        return None
    v = round(round(x / t) * t, 2)
    return int(v) if t >= 1 else v


def levels(rows: list[dict], price: float, t: float):
    """近 120 天的轉折高低點，相近的（1.5% 內）合併，取現價上下最近各 2 個。"""
    w = rows[-120:]
    piv = []
    for i in range(3, len(w) - 3):
        hs = [x["high"] for x in w[i - 3:i + 4]]; ls = [x["low"] for x in w[i - 3:i + 4]]
        if w[i]["high"] == max(hs):
            piv.append(w[i]["high"])
        if w[i]["low"] == min(ls):
            piv.append(w[i]["low"])
    piv.sort()
    groups: list[list[float]] = []
    for p in piv:
        if groups and p <= groups[-1][0] * 1.015:
            groups[-1].append(p)
        else:
            groups.append([p])
    lv = [(sum(g) / len(g), len(g)) for g in groups]
    sup = sorted([x for x in lv if x[0] < price * 0.995], key=lambda x: -x[0])[:2]
    res = sorted([x for x in lv if x[0] > price * 1.005], key=lambda x: x[0])[:2]
    fmt = lambda xs: [{"price": rp(p, t), "touches": n} for p, n in xs]  # noqa: E731
    return fmt(sup), fmt(res)


def technical(sym: str, rows: list[dict]) -> dict:
    if len(rows) < 30:
        return {"ok": False, "note": f"日 K 只有 {len(rows)} 根，不足以計算（需要至少 30 根）"}
    c = [r["close"] for r in rows]; p = c[-1]
    etf = sym.startswith("00"); t = tick(p, etf)
    ma = {n: sma(c, n) for n in (5, 10, 20, 60, 120)}
    ma20_prev = sum(c[-25:-5]) / 20 if len(c) >= 25 else None
    # 週線：依 ISO 週合併
    wk: dict = {}
    for r in rows:
        y, w, _ = dt.date.fromisoformat(r["date"]).isocalendar()
        wk.setdefault((y, w), []).append(r)
    wc = [v[-1]["close"] for _, v in sorted(wk.items())]
    w10, w30 = sma(wc, 10), sma(wc, 30)
    macd_line = [a - b for a, b in zip(ema_list(c, 12), ema_list(c, 26))]
    sig = ema_list(macd_line, 9)
    hist = macd_line[-1] - sig[-1]
    trs = [max(r["high"] - r["low"], abs(r["high"] - pc), abs(r["low"] - pc)) for r, pc in zip(rows[1:], c[:-1])]
    atr = sum(trs[-14:]) / 14
    # 近 60 天收盤線性回歸＝趨勢線
    n = min(60, len(c)); ys = c[-n:]; xm = (n - 1) / 2; ym = sum(ys) / n
    slope = sum((i - xm) * (y - ym) for i, y in enumerate(ys)) / sum((i - xm) ** 2 for i in range(n))
    v5, v20 = sma([r["volume"] for r in rows], 5), sma([r["volume"] for r in rows], 20)
    sup, res = levels(rows, p, t)
    d_trend = ("多頭排列" if ma[20] and ma[60] and p > ma[20] > ma[60] and ma20_prev and ma[20] > ma20_prev
               else "空頭排列" if ma[20] and ma[60] and p < ma[20] < ma[60] else "整理")
    w_trend = ("向上" if w10 and w30 and wc[-1] > w10 > w30 else "向下" if w10 and w30 and wc[-1] < w10 < w30
               else "整理" if w30 else "資料不足（週線少於 30 根）")
    s1 = sup[0]["price"] if sup else rp(min(r["low"] for r in rows[-20:]), t)
    s2 = sup[1]["price"] if len(sup) > 1 else rp(min(r["low"] for r in rows[-60:]), t)
    r1 = res[0]["price"] if res else rp(max(r["high"] for r in rows[-20:]), t)
    r2 = res[1]["price"] if len(res) > 1 else None
    hi52, lo52 = max(r["high"] for r in rows), min(r["low"] for r in rows)
    scen = [
        {"name": "偏多", "when": f"收盤站上壓力 {r1}，且成交量高於 20 日均量",
         "then": f"下一個觀察價位 {r2 or rp(hi52, t)}" + ("（一年高點）" if not r2 else ""),
         "invalid": f"跌回 {r1} 以下或跌破支撐 {s1}", "watch": "突破當天與隔天的量能是否延續"},
        {"name": "盤整", "when": f"在 {s1}～{r1} 之間來回",
         "then": f"區間操作者會看兩端；20 日均線 {rp(ma[20], t)} 是中軸",
         "invalid": f"收盤突破 {r1} 或跌破 {s1}", "watch": "量能是否持續萎縮（等待方向）"},
        {"name": "偏空", "when": f"收盤跌破支撐 {s1}",
         "then": f"下一個觀察價位 {s2}", "invalid": f"重新站回 20 日均線 {rp(ma[20], t)}",
         "watch": "跌破時是否放量、法人是否同步賣超"},
    ]
    return {
        "ok": True, "date": rows[-1]["date"], "close": p, "tick": t,
        "ma": {k: rp(v, t) for k, v in ma.items()}, "daily_trend": d_trend,
        "weekly": {"bars": len(wc), "ma10w": rp(w10, t), "ma30w": rp(w30, t), "trend": w_trend},
        "rsi14": round(rsi(c), 1) if rsi(c) is not None else None,
        "macd_hist": round(hist, 3), "macd_state": "柱狀體為正（動能偏多）" if hist > 0 else "柱狀體為負（動能偏空）",
        "atr14": round(atr, 2), "atr_pct": round(atr / p * 100, 2),
        "trendline": {"days": n, "slope_pct_per_day": round(slope / p * 100, 3)},
        "vol_ratio_5_20": round(v5 / v20, 2) if v20 else None,
        "support": sup, "resistance": res, "s1": s1, "s2": s2, "r1": r1, "r2": r2,
        "hi52": rp(hi52, t), "lo52": rp(lo52, t),
        "from_hi52_pct": round((p / hi52 - 1) * 100, 1),
        "scenarios": scen,
        "note": "情境是條件式的觀察清單，不是預測；支撐壓力取自近 120 天轉折點（1.5% 內合併）。",
    }


# ---------- 國際連動：美股隔夜 → 台股隔天 ----------
US_IDX = [("^SOX", "費城半導體"), ("^IXIC", "那斯達克")]


def us_series(sym: str) -> dict[str, float]:
    params = {"dataset": "USStockPrice", "data_id": sym, "start_date": str(now().date() - dt.timedelta(days=400))}
    if os.environ.get("FINMIND_TOKEN"):
        params["token"] = os.environ["FINMIND_TOKEN"]
    j = getj("https://api.finmindtrade.com/api/v4/data", params=params) or {}
    rows = sorted(j.get("data") or [], key=lambda r: r["date"])
    if not rows:
        errors.append(f"FinMind {sym}：{j.get('msg', '沒有資料')}")
    return {r["date"]: float(r["Close"]) for r in rows if r.get("Close")}


def ols(x: list[float], y: list[float]):
    n = len(x)
    if n < 30:
        return None, None
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x); syy = sum((b - my) ** 2 for b in y)
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    if not sxx or not syy:
        return None, None
    return sxy / sxx, sxy / math.sqrt(sxx * syy)


def intl_link(rows: list[dict], us: dict[str, dict[str, float]]) -> dict:
    out = {"ok": False, "indexes": []}
    if len(rows) < 60:
        out["note"] = "日 K 不足"; return out
    for code, name in US_IDX:
        ser = us.get(code) or {}
        ud = sorted(ser)
        if len(ud) < 60:
            continue
        uret = {ud[i]: ser[ud[i]] / ser[ud[i - 1]] - 1 for i in range(1, len(ud))}
        xs, gap, day = [], [], []
        j = 0
        for i in range(1, len(rows)):
            t = rows[i]["date"][:10]
            while j + 1 < len(ud) and ud[j + 1] < t:
                j += 1
            u = ud[j]
            if u >= t or u not in uret:
                continue
            # 美股那一晚必須在台股前一個交易日之後（避免同一晚重複對到兩天）
            if u < rows[i - 1]["date"][:10]:
                continue
            pc = rows[i - 1]["close"]
            xs.append(uret[u] * 100); gap.append((rows[i]["open"] / pc - 1) * 100); day.append((rows[i]["close"] / pc - 1) * 100)
        bg, cg = ols(xs, gap); bd, cd = ols(xs, day)
        if bg is None:
            continue
        last_u = ud[-1]
        lr = uret.get(last_u)
        out["indexes"].append({
            "code": code, "name": name, "pairs": len(xs),
            "beta_gap": round(bg, 2), "corr_gap": round(cg, 2), "beta_day": round(bd, 2), "corr_day": round(cd, 2),
            "last_date": last_u, "last_pct": round(lr * 100, 2) if lr is not None else None,
            "implied_gap_pct": round(bg * lr * 100, 2) if lr is not None else None,
        })
    if out["indexes"]:
        best = max(out["indexes"], key=lambda r: abs(r["corr_gap"]))
        c = abs(best["corr_gap"])
        out.update(ok=True, best=best["name"],
                   strength="高" if c >= 0.5 else "中" if c >= 0.3 else "低",
                   note=(f"開盤跳空和前一晚「{best['name']}」最相關（相關係數 {best['corr_gap']}）："
                         f"{best['name']}每漲 1%，這檔隔天開盤平均約 {best['beta_gap']:+.2f}%。"
                         + (f"最近一晚（{best['last_date']}）{best['name']} {best['last_pct']:+.2f}%，依過去關係對應開盤約 {best['implied_gap_pct']:+.2f}%。"
                            if best.get("implied_gap_pct") is not None else "")
                         + "這是過去一年的平均關係，不是保證。"))
    return out


# ---------- 新聞 ----------
POS = ["創高", "新高", "大漲", "漲停", "成長", "增加", "上修", "調升", "買超", "受惠", "大單", "獲利增", "轉盈", "強攻", "攻上", "看好", "優於預期"]
NEG = ["大跌", "跌停", "衰退", "減少", "下修", "調降", "賣超", "虧損", "轉虧", "利空", "砍單", "示警", "不如預期", "重挫", "疲弱", "調節"]
SPEC = ["預估", "預期", "可望", "恐", "傳", "分析師", "法人看", "看好", "目標價", "有望", "估", "或將", "？", "?"]
EVENT_WORDS = ["法說", "股東會", "除息", "除權", "董事會", "財報", "營收公布", "自結", "增資", "庫藏股", "合併", "公司債", "減資", "處置", "注意股"]


def news(sym: str, market: str) -> list[dict]:
    suffix = ".TWO" if market == "上櫃" else ".TW"
    try:
        r = S.get(f"https://tw.stock.yahoo.com/rss?s={sym}{suffix}", timeout=20)
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception as e:  # noqa: BLE001
        errors.append(f"{sym} 新聞：{e}"); return []
    out, cutoff = [], now() - dt.timedelta(days=7)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        try:
            pub = dt.datetime.strptime(it.findtext("pubDate") or "", "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=dt.timezone.utc).astimezone(TPE)
        except ValueError:
            pub = None
        if pub and pub < cutoff:
            continue
        pos = [w for w in POS if w in title]; neg = [w for w in NEG if w in title]
        out.append({
            "title": title, "link": (it.findtext("link") or "").strip(),
            "time": pub.isoformat(timespec="minutes") if pub else None,
            "tone": "偏多" if len(pos) > len(neg) else "偏空" if len(neg) > len(pos) else "中性",
            "keywords": pos + neg,
            "kind": "公司公告" if "公告" in title[:6] else "推測／觀點" if any(w in title for w in SPEC) else "事件／事實",
            "event": [w for w in EVENT_WORDS if w in title],
        })
        if len(out) >= 10:
            break
    return out


# ---------- 基本面、估值 ----------
def fundamentals(sym: str, m: dict) -> dict:
    out: dict = {}
    e, inc, bal, rv = m["eps"].get(sym), m["inc"].get(sym), m["bal"].get(sym), m["rev"].get(sym)
    if e:
        q = int(num(field(e, "季別")) or 0)
        eps = num(field(e, "基本每股盈餘(元)", "基本每股盈餘（元）"))
        out.update(year=int(num(field(e, "年度")) or 0) + 1911, quarter=q, eps_ytd=eps,
                   eps_annualized=round(eps / q * 4, 2) if eps is not None and q else None,
                   industry=field(e, "產業別"))
    if inc:
        rev_ = num(field(inc, "營業收入")); gp = num(field(inc, "營業毛利（毛損）淨額", "營業毛利（毛損）"))
        op = num(field(inc, "營業利益（損失）")); ni = num(field(inc, "本期淨利（淨損）", "繼續營業單位本期淨利（淨損）"))
        if rev_:
            out.update(revenue_ytd_k=rev_, gross_margin=round(gp / rev_ * 100, 1) if gp is not None else None,
                       op_margin=round(op / rev_ * 100, 1) if op is not None else None,
                       net_margin=round(ni / rev_ * 100, 1) if ni is not None else None)
    if bal:
        ta, tl = num(field(bal, "資產總計")), num(field(bal, "負債總計"))
        ca, cl = num(field(bal, "流動資產")), num(field(bal, "流動負債"))
        out.update(debt_ratio=round(tl / ta * 100, 1) if ta and tl is not None else None,
                   current_ratio=round(ca / cl * 100, 0) if ca and cl else None)
    if rv:
        ym = str(field(rv, "資料年月") or "")
        out["month_rev"] = {
            "ym": f"{int(ym[:3]) + 1911}-{ym[3:]}" if len(ym) == 5 else ym,
            "revenue_k": num(field(rv, "營業收入-當月營收")),
            "yoy": round(num(field(rv, "營業收入-去年同月增減(%)")) or 0, 1) if num(field(rv, "營業收入-去年同月增減(%)")) is not None else None,
            "mom": round(num(field(rv, "營業收入-上月比較增減(%)")) or 0, 1) if num(field(rv, "營業收入-上月比較增減(%)")) is not None else None,
            "cum_yoy": round(num(field(rv, "累計營業收入-前期比較增減(%)")) or 0, 1) if num(field(rv, "累計營業收入-前期比較增減(%)")) is not None else None,
            "note": (field(rv, "備註") or "").strip() or None,
        }
        out.setdefault("industry", field(rv, "產業別"))
    return out


def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * q; f = math.floor(k); c = math.ceil(k)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def own_pe_history(sym: str, years: int = 3) -> list[float]:
    """這檔自己過去幾年每天的本益比（FinMind TaiwanStockPER，資料來自證交所）。拿不到就回空的。"""
    params = {"dataset": "TaiwanStockPER", "data_id": sym, "start_date": str(now().date() - dt.timedelta(days=365 * years))}
    if os.environ.get("FINMIND_TOKEN"):
        params["token"] = os.environ["FINMIND_TOKEN"]
    j = getj("https://api.finmindtrade.com/api/v4/data", params=params) or {}
    time.sleep(0.5)
    return [float(r["PER"]) for r in (j.get("data") or []) if r.get("PER") and 0 < float(r["PER"]) < 200]


def valuation(sym: str, ind: str | None, m: dict) -> dict:
    v = m["val"].get(sym) or {}
    me = {"pe": num(v.get("PEratio")), "pb": num(v.get("PBratio")), "yield": num(v.get("DividendYield")),
          "date": roc(v.get("Date")) or v.get("Date")}
    hist = own_pe_history(sym)
    own = None
    if len(hist) >= 480:   # 至少約 2 年，太短的區間常常只反映一段獲利特別低（本益比特別高）的時期
        own = {"days": len(hist), "p20": round(pct(hist, .2), 2), "p50": round(pct(hist, .5), 2), "p80": round(pct(hist, .8), 2),
               "years": round(len(hist) / 245, 1)}
    if not ind:
        return {"self": me, "own": own, "peers": [], "note": "找不到產業別，無法比較同業"}
    codes = [c for c, r in m["eps"].items() if (field(r, "產業別") or "").strip() == ind.strip()] or \
            [c for c, r in m["rev"].items() if (field(r, "產業別") or "").strip() == ind.strip()]

    def size(c):   # 規模：近一個月營收（千元）
        return num(field(m["rev"].get(c, {}), "營業收入-當月營收")) or 0

    my_size = size(sym)
    rows = []
    for c in codes:
        x = m["val"].get(c)
        if not x:
            continue
        rows.append({"symbol": c, "name": x.get("Name"), "pe": num(x.get("PEratio")), "pb": num(x.get("PBratio")),
                     "yield": num(x.get("DividendYield")), "size": size(c)})
    # 同業只取「規模最接近」的 12 家（營收差距用倍數算）；整個產業分類常有上百家、性質差很多，本益比區間會寬到沒意義
    close = [r for r in rows if r["symbol"] != sym and r["size"] > 0]
    if my_size > 0:
        close.sort(key=lambda r: abs(math.log(r["size"] / my_size)))
    close = close[:12]
    pes = [r["pe"] for r in close if r["pe"] and 0 < r["pe"] < 100]   # 100 倍以上多半是獲利暫時很低，排除
    pbs = [r["pb"] for r in close if r["pb"] and r["pb"] > 0]
    stats = {"count": len(close), "industry_count": len(rows), "pe_p25": pct(pes, .25), "pe_med": pct(pes, .5), "pe_p75": pct(pes, .75),
             "pb_med": pct(pbs, .5), "yield_med": pct([r["yield"] for r in close if r["yield"] is not None], .5)}
    stats = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in stats.items()}
    rank = None
    if me["pe"] and pes:
        rank = round(sum(1 for x in pes if x < me["pe"]) / len(pes) * 100)
    peers = sorted(close, key=lambda r: -r["size"])[:8]
    for r in peers:
        r.pop("size", None)
    return {"self": me, "own": own, "industry": ind, "stats": stats, "pe_rank_pct": rank, "peers": peers,
            "note": f"本益比用近四季 EPS（證交所／櫃買公布）；同業取同產業（共 {len(rows)} 家）裡近一個月營收規模最接近的 {len(close)} 家，"
                    "排除虧損和 100 倍以上的本益比。"
                    + (f"自己過去 {own['years']} 年本益比 20%～80% 落在 {own['p20']}～{own['p80']} 倍。" if own else "")}


def scenarios(price: float | None, f: dict, v: dict) -> dict:
    """估值試算。EPS 用「股價 ÷ 本益比」反推的近四季 EPS（跟本益比同一套），本益比優先用自己過去 3 年的區間。"""
    me = v.get("self") or {}
    if price and me.get("pe") and me["pe"] > 0:
        eps, eps_src = round(price / me["pe"], 2), "近四季 EPS（股價 ÷ 證交所本益比反推）"
    elif f.get("eps_annualized") and f["eps_annualized"] > 0:
        eps, eps_src = f["eps_annualized"], "今年累計 EPS ÷ 季數 × 4（沒有本益比可反推）"
    else:
        return {"ok": False, "note": "EPS 為負或缺資料，無法計算（不硬湊數字）。"}
    own, st_ = v.get("own"), v.get("stats") or {}
    if own:
        lo, mid, hi, src = own["p20"], own["p50"], own["p80"], f"自己過去 {own['years']} 年本益比的 20%／50%／80% 位置"
    elif st_.get("pe_p25") and st_.get("pe_med") and st_.get("pe_p75") and st_.get("count", 0) >= 5:
        lo, mid, hi, src = st_["pe_p25"], st_["pe_med"], st_["pe_p75"], f"規模相近 {st_['count']} 家同業本益比的 25%／50%／75% 位置"
    else:
        return {"ok": False, "note": "自己的本益比歷史和相近同業都不夠，無法計算（不硬湊數字）。"}
    cases = [{"name": n, "eps": eps, "pe": pe_, "assume": f"本益比取{lbl}；EPS 不變"}
             for n, pe_, lbl in (("偏低", lo, "區間低檔"), ("中間", mid, "中位數"), ("偏高", hi, "區間高檔"))]
    for c in cases:
        c["value"] = round(c["eps"] * c["pe"], 1)
        c["vs_price_pct"] = round((c["value"] / price - 1) * 100, 1) if price else None
    pes = [lo, mid, hi] + ([me["pe"]] if me.get("pe") else [])
    grid = [{"eps_chg": d, "values": [round(eps * (1 + d / 100) * p, 1) for p in pes]} for d in (-20, -10, 0, 10, 20)]
    width = hi / lo if lo else None
    wide = width is not None and width > 2
    most = "本益比" if (hi - lo) / mid > 0.3 else "EPS"
    labels = ["區間低檔", "中位數", "區間高檔"] if own else ["同業 P25", "同業中位", "同業 P75"]
    return {"ok": True, "formula": "試算價 = EPS × 本益比", "eps_source": eps_src, "pe_source": src, "cases": cases,
            "grid": {"pe_cols": [round(x, 2) for x in pes], "pe_labels": labels + (["自己目前"] if len(pes) == 4 else []), "rows": grid},
            "most_sensitive": most, "too_wide": wide,
            "note": (f"EPS：{eps_src}。本益比：{src}。"
                     + (f"高低檔差了 {width:.1f} 倍，區間太寬，參考價值有限。" if wide else "")
                     + "這是估值試算，不是股價預測，也不是機率。")}


def counter(sym: str, tech: dict, f: dict, v: dict, nw: list, pick: dict, events: list) -> dict:
    pts, watch = [], []
    if tech.get("ok"):
        p = tech["close"]
        if tech["rsi14"] and tech["rsi14"] > 70:
            pts.append(f"RSI {tech['rsi14']} 已在 70 以上，短線過熱，追價容易買在相對高點")
        if tech["ma"].get(20) and p > tech["ma"][20] * 1.15:
            pts.append(f"股價高於 20 日均線 {round((p / tech['ma'][20] - 1) * 100)}%，乖離大，常見回測均線")
        if tech["ma"].get(60) and p < tech["ma"][60]:
            pts.append("仍在 60 日均線之下，中期趨勢未轉強，反彈可能只是跌深")
        if tech["weekly"]["trend"] == "向下":
            pts.append("週線趨勢向下，日線的轉強可能只是週線空頭中的反彈")
        if tech.get("vol_ratio_5_20") and tech["vol_ratio_5_20"] > 2.5:
            pts.append(f"近 5 日量是 20 日均量的 {tech['vol_ratio_5_20']} 倍，爆量後常見換手震盪")
        if tech["from_hi52_pct"] > -3:
            pts.append("接近一年高點，上方套牢賣壓雖少，但也沒有過去價格可參考支撐")
        watch.append(f"支撐 {tech['s1']} 是否守住（跌破代表多方論點失效）")
    il = (pick.get("_intl") or {})
    if il.get("ok"):
        best = max(il["indexes"], key=lambda r: abs(r["corr_gap"]))
        if il["strength"] != "低" and best.get("implied_gap_pct") is not None and best["implied_gap_pct"] <= -1:
            pts.append(f"和美股連動{il['strength']}，最近一晚{best['name']} {best['last_pct']:+.2f}%，依過去關係開盤約 {best['implied_gap_pct']:+.2f}%")
        watch.append(f"每晚的{best['name']}（這檔和它連動{il['strength']}）")
    mr = f.get("month_rev") or {}
    if mr.get("yoy") is not None and mr["yoy"] < 0:
        pts.append(f"{mr['ym']} 營收年減 {abs(mr['yoy'])}%，基本面沒有跟上股價")
    if mr.get("cum_yoy") is not None and mr["cum_yoy"] < 0:
        pts.append(f"今年累計營收年減 {abs(mr['cum_yoy'])}%")
    if f.get("eps_ytd") is not None and f["eps_ytd"] < 0:
        pts.append("今年累計 EPS 為負（虧損），本益比無法支撐股價")
    if f.get("debt_ratio") and f["debt_ratio"] > 60:
        pts.append(f"負債比 {f['debt_ratio']}% 偏高，景氣反轉時壓力較大")
    s = v.get("stats") or {}
    if v.get("self", {}).get("pe") and s.get("pe_p75") and v["self"]["pe"] > s["pe_p75"]:
        pts.append(f"本益比 {v['self']['pe']} 高於同業第 75 百分位 {s['pe_p75']}，估值已反映不少樂觀預期")
    negs = sum(1 for n in nw if n["tone"] == "偏空")
    poss = sum(1 for n in nw if n["tone"] == "偏多")
    if negs > poss:
        pts.append(f"近 7 天新聞標題偏空 {negs} 則、偏多 {poss} 則")
    spec = sum(1 for n in nw if n["kind"] == "推測／觀點")
    if nw and spec / len(nw) >= 0.5:
        pts.append(f"近期新聞有一半以上是推測或分析師觀點（{spec}/{len(nw)} 則），已確認的事實不多")
    if pick.get("reason") and "振幅" in pick["reason"]:
        pts.append("入選原因是單日振幅與量能，屬短線熱度，不代表基本面改變")
    for e in events:
        if e["type"] == "除權息" and e.get("days") is not None and 0 <= e["days"] <= 10:
            pts.append(f"{e['date']} 除權息，股價會依配發金額調整")
    if mr.get("ym"):
        watch.append("下一次月營收（每月 10 日前公布）年增率是否轉弱")
    watch.append("新聞中『推測』是否後續被公司公告證實")
    if not pts:
        pts.append("目前自動規則沒有找到明顯反對理由——但這只代表規則沒抓到，不代表沒有風險")
    return {"points": pts, "watch": watch,
            "note": "反方理由由固定規則自動產生（技術、營收、估值、新聞），用來檢查自己是否忽略風險；資料不足的項目不會硬寫。"}


def events_for(sym: str, f: dict, nw: list, m: dict) -> list[dict]:
    today = now().date(); ev = []
    for r in m["exd"]:
        if str(r.get("Code", "")).strip() == sym:
            d = roc(r.get("Date"))
            amt = num(r.get("CashDividend"))
            ev.append({"date": d, "type": "除權息", "what": f"{r.get('Exdividend', '')}，現金 {amt} 元" if amt else r.get("Exdividend", ""),
                       "source": "證交所除權除息預告表", "days": (dt.date.fromisoformat(d) - today).days if d else None})
    # 下次月營收
    y, mo = (today.year, today.month)
    nxt = dt.date(y, mo, 10) if today.day <= 10 else dt.date(y + (mo == 12), mo % 12 + 1, 10)
    ev.append({"date": nxt.isoformat(), "type": "月營收", "what": "上月營收公布期限（每月 10 日前）", "source": "法規期限", "days": (nxt - today).days})
    # 財報期限
    for md, what in (("03-31", "去年年報"), ("05-15", "第一季財報"), ("08-14", "第二季財報"), ("11-14", "第三季財報")):
        d = dt.date.fromisoformat(f"{today.year}-{md}")
        if d < today:
            d = dt.date.fromisoformat(f"{today.year + 1}-{md}")
        ev.append({"date": d.isoformat(), "type": "財報", "what": f"{what}公布期限", "source": "法規期限", "days": (d - today).days})
    for n in nw:
        if n["event"]:
            ev.append({"date": (n["time"] or "")[:10], "type": "新聞提到", "what": f"{'、'.join(n['event'])}：{n['title']}",
                       "source": "Yahoo 股市新聞（待公司公告確認）", "days": None, "link": n["link"]})
    ev.sort(key=lambda e: (e["date"] or "9999"))
    return [e for e in ev if e["type"] == "新聞提到" or (e["days"] is not None and -3 <= e["days"] <= 120)][:12]


def audit(sym: str, tech: dict, f: dict, v: dict, nw: list, m: dict) -> list[dict]:
    today = now().date(); out = []

    def add(item, value, source, date, status, note=""):
        out.append({"item": item, "value": value, "source": source, "date": date, "status": status, "note": note})

    if tech.get("ok"):
        age = (today - dt.date.fromisoformat(tech["date"])).days
        add("日 K 收盤價", tech["close"], "富果 historical candles", tech["date"],
            "已核實" if age <= 4 else "待核實", "" if age <= 4 else f"最後一根是 {age} 天前，可能停牌或資料未更新")
    else:
        add("日 K", None, "富果", None, "缺資料", tech.get("note", ""))
    vd = v.get("self", {}).get("date")
    if v.get("self", {}).get("pe") is not None or v.get("self", {}).get("pb") is not None:
        old = vd and (today - dt.date.fromisoformat(vd)).days > 5 if vd and len(vd) == 10 else False
        add("本益比／淨值比／殖利率", f"{v['self']['pe']}／{v['self']['pb']}／{v['self']['yield']}%", "證交所 BWIBBU／櫃買本益比表",
            vd, "待核實" if old else "已核實", "資料超過 5 天" if old else "")
    else:
        add("本益比／淨值比／殖利率", None, "證交所／櫃買", None, "缺資料", "可能是上櫃股票，或 OpenAPI 沒有這檔")
    if f.get("eps_ytd") is not None:
        add("今年累計 EPS", f["eps_ytd"], "證交所 t187ap14", f"{f['year']} Q{f['quarter']}", "已核實")
        # 交叉檢查：價格 ÷ 年化 EPS 與官方本益比差太多就提醒（官方用近四季，口徑不同）
        pe = v.get("self", {}).get("pe")
        if tech.get("ok") and f.get("eps_annualized") and f["eps_annualized"] > 0 and pe:
            mine = tech["close"] / f["eps_annualized"]
            diff = abs(mine / pe - 1)
            add("本益比交叉檢查", f"自算 {mine:.1f} vs 官方 {pe}", "收盤 ÷ 年化 EPS", None,
                "已核實" if diff < 0.3 else "待核實", "" if diff < 0.3 else "差距超過 30%：官方用近四季 EPS，自算用今年年化，季節性強或獲利變化大時會不同")
    else:
        add("EPS", None, "證交所／櫃買", None, "缺資料", "")
    mr = f.get("month_rev")
    if mr:
        y, mo = map(int, mr["ym"].split("-")) if "-" in mr["ym"] else (0, 0)
        exp = (today.replace(day=1) - dt.timedelta(days=1)) if today.day > 10 else ((today.replace(day=1) - dt.timedelta(days=1)).replace(day=1) - dt.timedelta(days=1))
        ok = (y, mo) >= (exp.year, exp.month)
        add("月營收", f"{mr['ym']} 年增 {mr['yoy']}%", "證交所 t187ap05", mr["ym"], "已核實" if ok else "待核實",
            "" if ok else f"應已公布 {exp.year}-{exp.month:02d}，這裡還是舊的")
    else:
        add("月營收", None, "證交所／櫃買", None, "缺資料", "")
    if nw:
        add("新聞", f"{len(nw)} 則", "Yahoo 股市 RSS", (nw[0]["time"] or "")[:16], "待核實",
            "標題分類用關鍵字，『推測／觀點』需要等公司公告確認")
    else:
        add("新聞", None, "Yahoo 股市 RSS", None, "缺資料", "近 7 天沒有或抓取失敗")
    return out


def main() -> None:
    pj = json.loads((DATA / "picks.json").read_text(encoding="utf-8"))
    picks = {p["symbol"]: p for p in pj.get("picks", [])}
    syms = pj.get("symbols") or list(picks)
    m = load_market()
    us = {code: us_series(code) for code, _ in US_IDX}
    out = []
    for sym in syms:
        pick = picks.get(sym, {})
        market = "上櫃" if (m["val"].get(sym) or {}).get("_mkt") == "上櫃" else "上市"
        rows = candles(sym)
        tech = technical(sym, rows)
        intl = intl_link(rows, us)
        f = fundamentals(sym, m)
        v = valuation(sym, f.get("industry"), m)
        nw = news(sym, market)
        ev = events_for(sym, f, nw, m)
        sc = scenarios(tech.get("close"), f, v)
        out.append({"symbol": sym, "name": pick.get("name") or (m["val"].get(sym) or {}).get("Name") or sym,
                    "market": market, "industry": f.get("industry"), "pick_reason": pick.get("reason"),
                    "technical": tech, "intl": intl, "news": nw, "fundamentals": f, "valuation": v, "scenarios": sc,
                    "counter": counter(sym, tech, f, v, nw, {**pick, "_intl": intl}, ev), "events": ev,
                    "audit": audit(sym, tech, f, v, nw, m)})
        print(f"{sym} {out[-1]['name']}：技術 {tech.get('daily_trend')}／新聞 {len(nw)}／EPS {f.get('eps_ytd')}／PE {v.get('self', {}).get('pe')}")
    (DATA / "research.json").write_text(json.dumps({
        "generated_at": now().isoformat(timespec="minutes"), "picks_based_on": pj.get("based_on"),
        "disclaimer": "研究輔助用途；數字皆附來源與日期，自動規則可能出錯；不構成投資建議、不保證獲利。",
        "symbols": out, "errors": errors,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    if errors:
        print("錯誤：", *errors, sep="\n  ")


if __name__ == "__main__":
    main()
