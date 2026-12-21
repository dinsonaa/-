"""每日量化分析報告（A～I）：docs/data/report/latest.json，網頁 docs/report.html。

照使用者 2026-12-18 的規格整合成一份：
  A 國際市場總結        ← preopen.json（鉅亨報價）、extra.json（美債、Fed、經濟日曆）、鉅亨國際新聞標題
  B 台股大盤多空判斷    ← taiex.csv、market.csv、fut_oi.csv（證交所、FinMind/期交所）
  C 今日值得關注 10 檔  ← picks.json（今日 5 檔＋候選名單依分數補滿 10 檔）
  D 個股預測方向及理由  ← 富果日 K 算 MA5/10/20/60、RSI、MACD、KD、布林通道、價量關係 → 訊號分數
  E 支撐與壓力          ← 近 120 天轉折點（research.levels）
  F 模擬進場、停損、停利 ← ATR 與支撐壓力；只做模擬多單，不下單、不放空
  G 風險報酬比          ← 扣掉手續費、證交稅、滑價後計算
  H 昨日預測與實際比較  ← docs/data/report/log.json（每筆預測都存下來，收盤後對答案）
  I 模型準確率及歷史績效 ← 上面的紀錄＋每檔一年日 K 的歷史回測（同一套規則、含成本與滑價）

重要原則（寫進輸出）：
  - 實際數據與模型預測分開標示，每個數字附日期與來源；抓不到就寫「資料不足」，不補猜測值。
  - 命中率是過去的統計，不是獲利保證。
  - 沒有一檔同時符合「方向偏多、回測期望值為正、風險報酬比 ≥ 1.5、大盤不偏空」時，報告最上方寫「今日建議觀望」。
  - 只做模擬交易紀錄，程式不會下單。

環境變數：FUGLE_API_KEY（日 K）、SLIPPAGE_PCT（每邊滑價 %，預設 0.1）。
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import research as R  # noqa: E402  共用：富果日 K、tick、支撐壓力、RSI
import tw_calendar as cal  # noqa: E402

DATA = R.DATA
OUT = DATA / "report"
N_WATCH = 10
FEE = 0.001425                      # 手續費（每邊，未打折）
TAX = 0.003                         # 現股賣出證交稅
SLIP = float(os.environ.get("SLIPPAGE_PCT") or 0.1) / 100   # 每邊滑價
HOLD = 5                            # 模擬持有最多 5 個交易日
MIN_RR = 1.5
MIN_TRADES = 20                     # 歷史回測至少要幾筆模擬交易才拿來判斷（13 筆平均 +8% 多半是運氣）
SE_K = 2            # 回測每筆平均要扣掉幾個標準誤後仍為正，才算有賺（測很多檔時避免靠運氣過關）
BT_DAYS = 220                       # 歷史回測用最近約 220 個交易日
LOCK = dt.time(9, 0)
SRC_FUGLE = "富果 Fugle 日 K"
errors: list[str] = []


def now() -> dt.datetime:
    return R.now()


def rjson(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def next_weekday(d: dt.date) -> dt.date:
    """下一個交易日（跳過週末和證交所公布的休市日）。"""
    return cal.next_trading_day(d)


def round_trip_cost() -> float:
    """手續費 ×2 + 證交稅 + 滑價 ×2（以進場價的比例）。"""
    return FEE * 2 + TAX + SLIP * 2


def net_return(entry: float, exit_: float) -> float:
    buy = entry * (1 + SLIP) * (1 + FEE)
    sell = exit_ * (1 - SLIP) * (1 - FEE - TAX)
    return sell / buy - 1


# ---------------------------------------------------------------- 指標
def sma(xs, n, i=None):
    i = len(xs) if i is None else i + 1
    return sum(xs[i - n:i]) / n if i >= n else None


def series_indicators(rows: list[dict]) -> list[dict]:
    """每一天的指標（只用當天以前的資料）。"""
    c = [r["close"] for r in rows]
    h = [r["high"] for r in rows]
    lo = [r["low"] for r in rows]
    v = [r["volume"] for r in rows]
    e12, e26 = R.ema_list(c, 12), R.ema_list(c, 26)
    macd = [a - b for a, b in zip(e12, e26)]
    sig = R.ema_list(macd, 9)
    out = []
    k = d = 50.0
    # RSI（Wilder）逐日
    g = l_ = None
    for i in range(len(rows)):
        x = {"date": rows[i]["date"][:10], "close": c[i]}
        for n in (5, 10, 20, 60):
            x[f"ma{n}"] = sma(c, n, i)
        # KD(9,3,3)
        if i >= 8:
            hh, ll = max(h[i - 8:i + 1]), min(lo[i - 8:i + 1])
            rsv = (c[i] - ll) / (hh - ll) * 100 if hh > ll else 50
            k = k * 2 / 3 + rsv / 3
            d = d * 2 / 3 + k / 3
            x["k"], x["d"] = k, d
        # 布林 (20, 2)
        if i >= 19:
            w = c[i - 19:i + 1]
            m = sum(w) / 20
            sd = math.sqrt(sum((y - m) ** 2 for y in w) / 20)
            x["bb_mid"], x["bb_up"], x["bb_dn"] = m, m + 2 * sd, m - 2 * sd
            x["bb_pctb"] = (c[i] - (m - 2 * sd)) / (4 * sd) if sd else 0.5
        # RSI 14
        if i >= 1:
            ch = c[i] - c[i - 1]
            if i <= 14:
                g = (g or 0) + max(ch, 0) / 14
                l_ = (l_ or 0) + max(-ch, 0) / 14
            else:
                g = (g * 13 + max(ch, 0)) / 14
                l_ = (l_ * 13 + max(-ch, 0)) / 14
            if i >= 14:
                x["rsi"] = 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)
        x["macd_hist"] = macd[i] - sig[i] if i >= 34 else None
        # ATR 14
        if i >= 14:
            trs = [max(h[j] - lo[j], abs(h[j] - c[j - 1]), abs(lo[j] - c[j - 1])) for j in range(i - 13, i + 1)]
            x["atr"] = sum(trs) / 14
        if i >= 20:
            rets = [c[j] / c[j - 1] - 1 for j in range(i - 19, i + 1)]
            x["vol20"] = math.sqrt(sum(r * r for r in rets) / 20)
        x["vma20"] = sma(v, 20, i)
        x["chg"] = c[i] / c[i - 1] - 1 if i else 0
        x["volume"] = v[i]
        out.append(x)
    return out


def signal(x: dict) -> tuple[int, list[str]]:
    """固定規則的訊號分數（−7～+7）與理由。缺資料的項目不計分。"""
    s, why = 0, []

    def add(pts, txt):
        nonlocal s
        s += pts
        why.append(("＋" if pts > 0 else "－") + txt)

    p = x["close"]
    if x.get("ma20"):
        add(1, "站上 20 日線") if p > x["ma20"] else add(-1, "跌破 20 日線")
    if x.get("ma5") and x.get("ma10"):
        add(1, "5 日線在 10 日線上") if x["ma5"] > x["ma10"] else add(-1, "5 日線在 10 日線下")
    if x.get("macd_hist") is not None:
        add(1, "MACD 柱狀體為正") if x["macd_hist"] > 0 else add(-1, "MACD 柱狀體為負")
    if x.get("k") is not None:
        add(1, f"K {x['k']:.0f} > D {x['d']:.0f}") if x["k"] > x["d"] else add(-1, f"K {x['k']:.0f} < D {x['d']:.0f}")
    if x.get("rsi") is not None:
        if x["rsi"] >= 75:
            add(-1, f"RSI {x['rsi']:.0f} 過熱")
        elif x["rsi"] <= 25:
            add(1, f"RSI {x['rsi']:.0f} 超賣")
    if x.get("bb_pctb") is not None:
        if x["bb_pctb"] > 1:
            add(-1, "收在布林上軌之外（乖離大）")
        elif x["bb_pctb"] < 0:
            add(1, "收在布林下軌之外（跌深）")
    if x.get("vma20"):
        big = x["volume"] > x["vma20"] * 1.2
        if big and x["chg"] > 0:
            add(1, "價漲量增")
        elif big and x["chg"] < 0:
            add(-1, "價跌量增")
    return s, why


def direction(score: int) -> str:
    return "偏多" if score >= 3 else "偏空" if score <= -3 else "中性"


# ---------------------------------------------------------------- 進出場規劃與模擬
def plan_levels(rows: list[dict], x: dict, t: float) -> dict | None:
    if not x.get("atr"):
        return None
    p, a = x["close"], x["atr"]
    sup, res = R.levels(rows, p, t)
    stop = p - 1.5 * a
    if sup and p - 2.0 * a <= sup[0]["price"] <= p - 0.5 * a:
        stop = sup[0]["price"] - t            # 支撐下方 1 檔
    take = p + 3.0 * a
    if res and p + 1.0 * a <= res[0]["price"] <= p + 3.0 * a:
        take = res[0]["price"] - t            # 壓力前 1 檔
    stop, take = R.rp(stop, t), R.rp(take, t)
    max_entry = R.rp(p + 0.5 * a, t)          # 跳空超過半個 ATR 就不追
    cost = p * round_trip_cost()
    rr = (take - p - cost) / (p - stop + cost) if p > stop else None
    return {"entry_ref": p, "max_entry": max_entry, "stop": stop, "take": take,
            "rr": round(rr, 2) if rr is not None else None,
            "stop_pct": round((stop / p - 1) * 100, 2), "take_pct": round((take / p - 1) * 100, 2),
            "support": sup, "resistance": res}


def simulate(plan: dict, after: list[dict]) -> dict | None:
    """隔天開盤進場；之後最多 HOLD 天，先碰停損還是停利。同一天兩邊都碰到算停損（保守）。
    after 不足 HOLD 天且都還沒出場 → None（還沒結束）。"""
    if not after:
        return None
    o = after[0]["open"]
    if o > plan["max_entry"]:
        return {"status": "未成交", "why": f"開盤 {o} 高於最高進場價 {plan['max_entry']}，不追價"}
    if o <= plan["stop"]:
        return {"status": "未成交", "why": f"開盤 {o} 已低於停損 {plan['stop']}"}
    entry = o
    for i, b in enumerate(after[:HOLD]):
        if b["low"] <= plan["stop"]:
            ex = min(b["open"], plan["stop"]) if i else plan["stop"]
            return {"status": "停損", "entry": entry, "exit": ex, "exit_date": b["date"][:10], "days": i + 1,
                    "net_pct": round(net_return(entry, ex) * 100, 2)}
        if b["high"] >= plan["take"]:
            ex = max(b["open"], plan["take"]) if i else plan["take"]
            return {"status": "停利", "entry": entry, "exit": ex, "exit_date": b["date"][:10], "days": i + 1,
                    "net_pct": round(net_return(entry, ex) * 100, 2)}
    if len(after) < HOLD:
        return None
    ex = after[HOLD - 1]["close"]
    return {"status": "到期出場", "entry": entry, "exit": ex, "exit_date": after[HOLD - 1]["date"][:10], "days": HOLD,
            "net_pct": round(net_return(entry, ex) * 100, 2)}


def backtest(rows: list[dict], ind: list[dict], t: float) -> dict:
    """同一套規則在這檔過去一年的表現：方向命中率＋偏多時模擬交易（含成本與滑價）。"""
    start = max(60, len(rows) - BT_DAYS)
    up_hit = up_n = dn_hit = dn_n = base_up = base_n = 0
    trades = []
    i = start
    while i < len(rows) - 1:
        x = ind[i]
        sc, _ = signal(x)
        dr = direction(sc)
        nxt = rows[i + 1]["close"] / rows[i]["close"] - 1
        base_n += 1; base_up += nxt > 0
        if dr == "偏多":
            up_n += 1; up_hit += nxt > 0
        elif dr == "偏空":
            dn_n += 1; dn_hit += nxt < 0
        i += 1
    # 模擬交易：偏多且 RR ≥ 門檻才進場；持倉期間不重複進場
    i = start
    while i < len(rows) - 1:
        sc, _ = signal(ind[i])
        if direction(sc) == "偏多":
            pl = plan_levels(rows[:i + 1], ind[i], t)
            if pl and pl["rr"] and pl["rr"] >= MIN_RR:
                r = simulate(pl, rows[i + 1:i + 1 + HOLD])
                if r and r["status"] != "未成交":
                    trades.append(r["net_pct"])
                    i += r["days"]
        i += 1
    out = {"days": base_n, "from": rows[start]["date"][:10] if len(rows) > start else None, "to": rows[-1]["date"][:10],
           "base_up_rate": round(base_up / base_n * 100, 1) if base_n else None,
           "long_signals": up_n, "long_hit": round(up_hit / up_n * 100, 1) if up_n else None,
           "short_signals": dn_n, "short_hit": round(dn_hit / dn_n * 100, 1) if dn_n else None,
           "trades": len(trades)}
    if up_n and base_n:
        # 偏多訊號比「每天都買」多猜對幾個百分點；接近 0 代表訊號沒有用
        out["long_edge_pts"] = round(up_hit / up_n * 100 - base_up / base_n * 100, 1)
    if trades:
        gain, loss = sum(x for x in trades if x > 0), -sum(x for x in trades if x < 0)
        n = len(trades); m = sum(trades) / n
        sd = math.sqrt(sum((x - m) ** 2 for x in trades) / (n - 1)) if n > 1 else None
        se = sd / math.sqrt(n) if sd else None
        out.update({"win_rate": round(sum(x > 0 for x in trades) / n * 100, 1),
                    "avg_net_pct": round(m, 2),
                    "total_net_pct": round(sum(trades), 1),
                    "profit_factor": round(gain / loss, 2) if loss else None,
                    # 每筆平均扣掉 2 個標準誤（約 97.5% 單邊信心）還大於 0、而且筆數夠，才算「看得出有賺」。
                    # 以前用 1 個標準誤：一次測 10 檔，光靠運氣就很容易有一檔過關。
                    "se_pct": round(se, 2) if se is not None else None,
                    "avg_low_pct": round(m - SE_K * se, 2) if se is not None else None,
                    "se_k": SE_K,
                    "enough": n >= MIN_TRADES and se is not None and m - SE_K * se > 0})
    return out


# ---------------------------------------------------------------- A 國際市場
def cnyes_world_news() -> list[dict]:
    try:
        j = R.getj("https://api.cnyes.com/media/api/v1/newslist/category/wd_stock", params={"limit": 8}) or {}
        items = ((j.get("items") or {}).get("data")) or []
        out = []
        for n in items[:8]:
            ts = n.get("publishAt")
            out.append({"title": n.get("title"), "time": dt.datetime.fromtimestamp(ts, R.TPE).strftime("%Y-%m-%d %H:%M") if ts else None,
                        "link": f"https://news.cnyes.com/news/id/{n.get('newsId')}" if n.get("newsId") else None})
        return [x for x in out if x["title"]]
    except Exception as e:  # noqa: BLE001
        errors.append(f"國際新聞：{type(e).__name__} {e}"[:160])
        return []


def section_a() -> dict:
    pre = rjson(DATA / "preopen.json", {}) or {}
    ex = rjson(DATA / "extra.json", {}) or {}
    gen = pre.get("generated_at")
    age_h = None
    if gen:
        try:
            age_h = (now() - dt.datetime.fromisoformat(gen)).total_seconds() / 3600
        except ValueError:
            pass
    rows = []
    for c in pre.get("checks", []):
        if c["title"] in ("美股收盤", "美股科技供應鏈", "VIX 恐慌指數", "亞洲早盤與匯率", "台指期夜盤"):
            rows.append({"title": c["title"], "verdict": c.get("verdict"), "level": c.get("level"),
                         "items": c.get("rows", []), "stale": bool(c.get("stale")),
                         "source": "鉅亨網報價" if c["title"] != "台指期夜盤" else "鉅亨網／FinMind（期交所）"})
    mac = ex.get("macro") or {}
    macro = []
    if mac.get("us10y"):
        u = mac["us10y"]
        macro.append({"name": "美國 10 年債殖利率", "value": f"{u['value']}%", "chg": f"{u['chg_bp']:+d} bp", "date": u["date"], "source": "FinMind GovernmentBondsYield"})
    if mac.get("fed"):
        f = mac["fed"]
        macro.append({"name": "Fed 利率", "value": f"{f['rate']}%", "chg": f"前次 {f['prev']}%" if f.get("prev") is not None else "", "date": f["since"], "source": "FinMind InterestRate"})
    cal = [c for c in (ex.get("calendar") or [])][:5]
    news = cnyes_world_news()
    lv = [c["level"] for c in pre.get("checks", []) if c["title"] in ("美股收盤", "美股科技供應鏈", "台指期夜盤")]
    sc = sum({"up": 1, "down": -1}.get(x, 0) for x in lv)
    vix_warn = any(c["title"].startswith("VIX") and c.get("level") in ("warn", "down") for c in pre.get("checks", []))
    tone = "偏多" if sc >= 2 else "偏空" if sc <= -2 else "中性"
    summary = f"國際環境{tone}（美股、科技股、台指期夜盤分數 {sc:+d}）" + ("；VIX 偏高，波動風險大" if vix_warn else "")
    if not rows:
        summary = "資料不足：開盤前檢查表（preopen.json）沒有資料"
    return {"summary": summary, "tone": tone if rows else "資料不足", "vix_warn": vix_warn,
            "as_of": gen, "stale": age_h is not None and age_h > 20, "checks": rows, "macro": macro,
            "calendar": cal, "news": news, "news_source": "鉅亨網國際股市新聞（只列標題，未經查證）" if news else "資料不足：國際新聞抓取失敗"}


# ---------------------------------------------------------------- B 台股大盤
def read_csv(name: str) -> list[dict]:
    try:
        return list(csv.DictReader(open(DATA / name, encoding="utf-8")))
    except FileNotFoundError:
        return []


def section_b() -> dict:
    tx = [(r["date"], float(r["close"])) for r in read_csv("taiex.csv") if r.get("close")]
    if len(tx) < 60:
        return {"ok": False, "verdict": "資料不足", "note": f"加權指數只有 {len(tx)} 天（需要 60 天）"}
    c = [x[1] for x in tx]
    ma = {n: sum(c[-n:]) / n for n in (5, 10, 20, 60)}
    p = c[-1]
    pts, why = 0, []

    def add(v, txt):
        nonlocal pts
        pts += v; why.append(("＋" if v > 0 else "－") + txt)

    add(1, f"收盤 {p:,.0f} 在 20 日線 {ma[20]:,.0f} 之上") if p > ma[20] else add(-1, f"收盤 {p:,.0f} 在 20 日線 {ma[20]:,.0f} 之下")
    add(1, "5 日線在 20 日線上") if ma[5] > ma[20] else add(-1, "5 日線在 20 日線下")
    add(1, "20 日線在 60 日線上（中期多頭）") if ma[20] > ma[60] else add(-1, "20 日線在 60 日線下（中期空頭）")
    mk = {r["metric"]: r for r in read_csv("market.csv")}
    facts = []
    fx = mk.get("外資現貨買賣超")
    if fx and fx.get("value"):
        v = float(fx["value"])
        add(1, f"外資現貨買超 {v:,.0f} 億") if v > 0 else add(-1, f"外資現貨賣超 {abs(v):,.0f} 億")
        facts.append({"name": "外資現貨", "value": f"{v:+,.1f} 億元", "date": fx.get("note", ""), "source": "證交所 BFI82U"})
    oi = [(r["date"], int(float(r["net_oi"]))) for r in read_csv("fut_oi.csv") if r.get("net_oi")]
    if len(oi) >= 6:
        d5 = oi[-1][1] - oi[-6][1]
        add(1, f"外資台指期淨部位 5 日增加 {d5:+,} 口（空單減少）") if d5 > 0 else add(-1, f"外資台指期淨部位 5 日 {d5:+,} 口（空單增加）")
        facts.append({"name": "外資台指期淨部位", "value": f"{oi[-1][1]:+,} 口", "date": oi[-1][0], "source": "FinMind（期交所）"})
    verdict = "偏多" if pts >= 2 else "偏空" if pts <= -2 else "盤整"
    return {"ok": True, "verdict": verdict, "score": pts, "why": why, "date": tx[-1][0], "close": p,
            "ma": {k: round(v, 2) for k, v in ma.items()}, "facts": facts,
            "source": "證交所加權指數（taiex.csv）、三大法人、FinMind 期貨", "kind": "實際數據＋固定規則判斷"}


# ---------------------------------------------------------------- C～G 個股
def watchlist() -> list[dict]:
    pj = rjson(DATA / "picks.json", {}) or {}
    out, seen = [], set()
    for p in pj.get("picks", []):
        out.append({**p, "group": "今日 5 檔"}); seen.add(str(p["symbol"]))
    for c in pj.get("candidates", []):
        if len(out) >= N_WATCH:
            break
        if str(c["symbol"]) not in seen:
            out.append({**c, "group": "候選補位"}); seen.add(str(c["symbol"]))
    return out[:N_WATCH]


def trim_today(rows: list[dict]) -> list[dict]:
    """盤中跑的時候，富果可能已有今天還沒收完的 K 棒 → 拿掉。"""
    n = now()
    if rows and rows[-1]["date"][:10] == n.date().isoformat() and dt.time(8, 30) <= n.time() < dt.time(13, 40):
        return rows[:-1]
    return rows


def analyze(p: dict, a_tone: str, b_verdict: str) -> tuple[dict, list[dict]]:
    sym = str(p["symbol"])
    rows = trim_today(R.candles(sym))
    base = {"symbol": sym, "name": p.get("name") or sym, "group": p["group"], "pick_reason": p.get("reason"),
            "bt_intraday": {"ev": p.get("bt_ev"), "flag": p.get("bt_flag")}}
    if len(rows) < 70:
        return {**base, "ok": False, "decision": "觀望", "decision_why": [f"資料不足：日 K 只有 {len(rows)} 根（需要 70 根）"]}, rows
    ind = series_indicators(rows)
    x = ind[-1]
    t = R.tick(x["close"], sym.startswith("00"))
    sc, why = signal(x)
    dr = direction(sc)
    pl = plan_levels(rows, x, t)
    bt = backtest(rows, ind, t)
    vol = x.get("vol20") or 0.02
    rng = {"low": R.rp(x["close"] * (1 - vol), t), "high": R.rp(x["close"] * (1 + vol), t),
           "note": "收盤價 ± 1 個 20 日波動（過去約 68% 的日子落在這個寬度內）"}
    # 決策
    dec_why, ok = [], True
    if dr != "偏多":
        ok = False; dec_why.append(f"訊號{dr}（分數 {sc:+d}，需要 ≥ +3）" + ("；只做模擬多單，不放空" if dr == "偏空" else ""))
    if not pl or pl["rr"] is None or pl["rr"] < MIN_RR:
        ok = False; dec_why.append(f"風險報酬比 {pl['rr'] if pl else '—'} 低於 {MIN_RR}")
    if bt.get("trades", 0) < MIN_TRADES:
        ok = False; dec_why.append(f"歷史回測只有 {bt.get('trades', 0)} 筆模擬交易（需要 {MIN_TRADES} 筆），不足以判斷")
    elif (bt.get("avg_net_pct") or 0) <= 0:
        ok = False; dec_why.append(f"歷史回測每筆平均 {bt.get('avg_net_pct')}%（含成本滑價）不為正")
    elif not bt.get("enough"):
        ok = False; dec_why.append(f"歷史回測每筆平均 {bt.get('avg_net_pct')}% 但起伏太大（扣掉 {SE_K} 個標準誤是 {bt.get('avg_low_pct')}%），看不出真的有賺")
    if b_verdict == "偏空":
        ok = False; dec_why.append("大盤偏空")
    if a_tone == "偏空":
        dec_why.append("國際環境偏空（提醒，不單獨否決）")
    if ok:
        dec_why.append("方向偏多、回測期望值為正、風險報酬比達標")
    d = {**base, "ok": True, "data_date": x["date"], "close": x["close"], "tick": t,
         "indicators": {k: (round(x[k], 2) if isinstance(x.get(k), float) else x.get(k))
                        for k in ("ma5", "ma10", "ma20", "ma60", "rsi", "k", "d", "macd_hist", "bb_up", "bb_mid", "bb_dn", "bb_pctb", "atr", "vol20")},
         "vol_ratio": round(x["volume"] / x["vma20"], 2) if x.get("vma20") else None,
         "score": sc, "direction": dr, "why": why, "range": rng, "plan": pl, "backtest": bt,
         "decision": "模擬進場" if ok else "觀望", "decision_why": dec_why,
         "target_date": next_weekday(dt.date.fromisoformat(x["date"])).isoformat()}
    return d, rows


# ---------------------------------------------------------------- H、I 紀錄與對答案
def update_log(stocks: list[dict], candles: dict[str, list[dict]]) -> list[dict]:
    p = OUT / "log.json"
    log = rjson(p, []) or []
    n = now()
    key = {(e["data_date"], e["symbol"]): e for e in log}
    for s in stocks:
        if not s.get("ok"):
            continue
        k = (s["data_date"], s["symbol"])
        tgt = dt.date.fromisoformat(s["target_date"])
        if k in key and n >= dt.datetime.combine(tgt, LOCK, R.TPE):
            continue                                    # 目標日開盤後就鎖定
        e = {"data_date": s["data_date"], "target_date": s["target_date"], "symbol": s["symbol"], "name": s["name"],
             "made_at": n.isoformat(timespec="minutes"), "close": s["close"], "score": s["score"],
             "direction": s["direction"], "range_low": s["range"]["low"], "range_high": s["range"]["high"],
             "decision": s["decision"], "plan": {k2: s["plan"][k2] for k2 in ("max_entry", "stop", "take", "rr")} if s.get("plan") else None}
        if k in key:
            key[k].update(e)
        else:
            log.append(e); key[k] = e
    # 對答案：用今天抓到的日 K；不在今天 10 檔的舊紀錄就補抓（每次最多 8 檔）
    need = sorted({e["symbol"] for e in log if ("actual_close" not in e or (e.get("plan") and e["decision"] == "模擬進場" and "trade" not in e))
                   and e["target_date"] <= n.date().isoformat() and e["symbol"] not in candles
                   and e["data_date"] >= (n.date() - dt.timedelta(days=20)).isoformat()})
    for sym in need[:8]:
        candles[sym] = trim_today(R.candles(sym))
    for e in log:
        rows = candles.get(e["symbol"])
        if not rows:
            continue
        idx = {r["date"][:10]: i for i, r in enumerate(rows)}
        i0 = idx.get(e["data_date"])
        if i0 is None:
            continue
        after = rows[i0 + 1:]
        if after and "actual_close" not in e:
            a = after[0]
            e["actual_date"] = a["date"][:10]
            e["actual_close"] = a["close"]
            e["actual_pct"] = round((a["close"] / e["close"] - 1) * 100, 2)
            e["hit"] = None if e["direction"] == "中性" else (a["close"] > e["close"]) == (e["direction"] == "偏多")
            e["in_range"] = e["range_low"] <= a["close"] <= e["range_high"]
        if e.get("decision") == "模擬進場" and e.get("plan") and "trade" not in e:
            r = simulate(e["plan"], after)
            if r:
                e["trade"] = r
    log.sort(key=lambda e: (e["data_date"], e["symbol"]))
    OUT.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(OUT / "log.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["資料日", "目標日", "代號", "名稱", "收盤", "分數", "預測方向", "區間低", "區間高", "決策",
                    "最高進場", "停損", "停利", "風險報酬比", "實際收盤", "實際漲跌%", "方向命中", "落在區間", "模擬結果", "模擬淨報酬%"])
        for e in log:
            pl, tr = e.get("plan") or {}, e.get("trade") or {}
            w.writerow([e["data_date"], e["target_date"], e["symbol"], e["name"], e["close"], e["score"], e["direction"],
                        e["range_low"], e["range_high"], e["decision"], pl.get("max_entry"), pl.get("stop"), pl.get("take"), pl.get("rr"),
                        e.get("actual_close"), e.get("actual_pct"), e.get("hit"), e.get("in_range"), tr.get("status"), tr.get("net_pct")])
    return log


def section_h(log: list[dict]) -> dict:
    done = [e for e in log if "actual_close" in e]
    if not done:
        return {"ok": False, "note": "資料不足：還沒有已經收盤可以對答案的預測（第一筆預測要等下一個交易日收盤）"}
    last = max(e["actual_date"] for e in done)
    rows = [e for e in done if e["actual_date"] == last]
    return {"ok": True, "date": last, "rows": rows}


def section_i(log: list[dict], stocks: list[dict]) -> dict:
    done = [e for e in log if "actual_close" in e]
    dir_ = [e for e in done if e.get("hit") is not None]
    trades = [e["trade"] for e in log if (e.get("trade") or {}).get("status") in ("停利", "停損", "到期出場")]
    live = {"predictions": len(done), "direction_n": len(dir_),
            "direction_hit": round(sum(e["hit"] for e in dir_) / len(dir_) * 100, 1) if dir_ else None,
            "range_cover": round(sum(e["in_range"] for e in done) / len(done) * 100, 1) if done else None,
            "since": min((e["data_date"] for e in log), default=None),
            "trades": len(trades),
            "trade_win": round(sum(t["net_pct"] > 0 for t in trades) / len(trades) * 100, 1) if trades else None,
            "trade_avg": round(sum(t["net_pct"] for t in trades) / len(trades), 2) if trades else None,
            "trade_total": round(sum(t["net_pct"] for t in trades), 1) if trades else None}
    bts = [s["backtest"] for s in stocks if s.get("ok")]
    agg_n = sum(b.get("long_signals", 0) for b in bts)
    agg_hit = sum((b.get("long_hit") or 0) * b.get("long_signals", 0) / 100 for b in bts)
    base = [b["base_up_rate"] for b in bts if b.get("base_up_rate") is not None]
    tr_n = sum(b.get("trades", 0) for b in bts)
    tr_sum = sum((b.get("avg_net_pct") or 0) * b.get("trades", 0) for b in bts)
    hist = {"stocks": len(bts), "long_signals": agg_n,
            "long_hit": round(agg_hit / agg_n * 100, 1) if agg_n else None,
            "base_up_rate": round(sum(base) / len(base), 1) if base else None,
            "trades": tr_n, "avg_net_pct": round(tr_sum / tr_n, 2) if tr_n else None}
    if hist["long_hit"] is not None and hist["base_up_rate"] is not None:
        hist["long_edge_pts"] = round(hist["long_hit"] - hist["base_up_rate"], 1)
        hist["verdict"] = ("偏多訊號和「每天都買」差不多，看不出預測能力" if abs(hist["long_edge_pts"]) < 3
                           else "偏多訊號比「每天都買」好" if hist["long_edge_pts"] > 0 else "偏多訊號比「每天都買」還差")
    others = [{"name": "固定五檔脊迴歸（1 日與 5 日漲跌）", "page": "track.html", "note": "固定股票組，收盤後自動對答案"}]
    others.append({"name": "Kronos 時序模型", "page": "predict.html", "note": "成績在預測成績單的 Kronos 區塊"})
    others.append({"name": "盤中預測", "page": "predict.html", "note": "盤中預測成績單"})
    return {"live": live, "history": hist, "others": others,
            "note": "實盤紀錄＝每天存下的預測收盤後對答案；歷史回測＝同一套規則套在今天 10 檔過去一年（有倖存者偏差：這 10 檔是今天才選出來的）。命中率不是獲利保證。"}


# ---------------------------------------------------------------- 主程式
def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    a = section_a()
    b = section_b()
    stocks, candles = [], {}
    for p in watchlist():
        try:
            s, rows = analyze(p, a.get("tone", ""), b.get("verdict", ""))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{p.get('symbol')}：{type(e).__name__} {e}"[:160])
            s, rows = {"symbol": str(p["symbol"]), "name": p.get("name"), "group": p.get("group"), "ok": False,
                       "decision": "觀望", "decision_why": ["資料不足：分析失敗"]}, []
        stocks.append(s)
        if rows:
            candles[s["symbol"]] = rows
        print(f"{s['symbol']} {s.get('name')}：{s.get('direction', '—')} {s.get('score', '')}／{s['decision']}")
    log = update_log(stocks, candles)
    go = [s for s in stocks if s.get("decision") == "模擬進場"]
    if go:
        overall = {"level": "go", "text": f"有 {len(go)} 檔符合模擬進場條件：" + "、".join(f"{s['symbol']} {s['name']}" for s in go),
                   "note": "仍是模擬交易，請先記錄驗證，不是下單建議。"}
    else:
        overall = {"level": "wait", "text": "今日建議觀望：10 檔都沒有同時符合「方向偏多、回測期望值為正、風險報酬比 ≥ 1.5、大盤不偏空」",
                   "note": "沒有好機會時不交易，也是策略的一部分。"}
    out = {
        "generated_at": now().isoformat(timespec="minutes"),
        "overall": overall,
        "A": a, "B": b, "stocks": stocks, "H": section_h(log), "I": section_i(log, stocks),
        "costs": {"fee_pct": FEE * 100, "tax_pct": TAX * 100, "slippage_pct": SLIP * 100,
                  "round_trip_pct": round(round_trip_cost() * 100, 3), "hold_days": HOLD, "min_rr": MIN_RR,
                  "note": "手續費 0.1425% ×2（未打折）、現股證交稅 0.3%、滑價每邊 {:.2f}%；回測與風險報酬比都已扣除。".format(SLIP * 100)},
        "rules": [
            "實際數據（收盤、法人、報價）與模型預測（方向、區間、進出場）分開標示，皆附日期與來源",
            "命中率與回測報酬是過去統計，不代表未來獲利，也不是獲利機率",
            "資料不足的項目直接寫「資料不足」，不補猜測值",
            "所有進出場都是模擬，程式不會下單",
        ],
        "errors": errors + R.errors + ([f"這幾檔拿不到還原除權息的日 K，改用未還原的（除息跳空會被當成下跌）：{'、'.join(sorted(R.CANDLES_UNADJUSTED))}"]
                                       if R.CANDLES_UNADJUSTED else []),
    }
    (OUT / "latest.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(overall["text"])
    for e in out["errors"]:
        print("!", e)


if __name__ == "__main__":
    main()
