#!/usr/bin/env python3
"""月營收意外 5 檔的模擬交易（紙上交易，不會下任何單）。規則和研究分支第 13 輪 research/r13/small.py 一樣：

- 每月 10 日後第一個交易日收盤後（訊號日；2027 年 1 月起，10 日不是交易日的月份再晚一個交易日，見 formation_day）：在「過去 20 個交易日平均成交金額前 200 大、股價 10 元以上、
  過去 250 個交易日至少有 240 天有成交」的股票裡，算上個月營收的「意外程度」
  （上個月年增率，減掉之前 12 個月年增率的平均，再除以它們的標準差），取最高的 5 檔。
- 下一個交易日收盤：掉出前 5 名的賣掉，新進的用賣掉的錢加這個月的新錢平分買進（零股、整數股）；
  沒有新進的，新錢買在目前市值最小的那檔。當天收盤漲停（漲 9.5% 以上）的當作買不到、跌停的當作賣不掉。
- 錢：第一次 5 萬元，之後每次換股日再加 3,000 元。同樣的錢同一天買 0050 當對照。
- 成本：手續費 0.1425% 打 2.8 折、每筆最低 1 元；證交稅 0.3%（0050 0.1%，但對照組只買不賣）；買賣各 0.1% 滑價。

選股池的限制：免費資料只能一檔一檔抓，所以只看 candidates.json 裡的股票（研究資料裡 2026 年 7 月以後
曾經是成交金額前 300 大的，加上目前持有的）。新冒出來的大型股可能漏掉，頁面上有註明。

資料：FinMind（股價、月營收、股票名稱）。金鑰只放在請求裡，不印出來。
檔案：docs/data/paper/revenue/state.json（狀態和每天的資產）、summary.json（給頁面看）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import statistics as stx
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402
import tw_calendar as cal  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data" / "paper" / "revenue"
TZ = dt.timezone(dt.timedelta(hours=8))

N_PICK, TOP_UNIV, MIN_UNIV = 5, 200, 50
LIQ_MIN, PX_MIN, MIN_DAYS, WIN = 1e7, 10.0, 240, 250
START_CASH, MONTHLY = 50_000.0, 3_000.0
FEE, FEE_MIN, TAX, SLIP = 0.001425 * 0.28, 1.0, 0.003, 0.001
UP, DOWN = 0.095, -0.095
GAP = float(os.environ.get("REV_GAP", 18))   # 每次向 FinMind 要資料至少隔幾秒，留額度給看板自己的排程

BACKTEST = {
    "period": "2012/1～2023/12（2024 以後在研究裡已經看過，另列）",
    "rule_note": "研究分支 research/r14/results.json（r13_corrected）；成本、零股、最低手續費、漲停買不到、跌停賣不掉都算",
    "rule_change": ("2027 年 1 月起改規則：10 日不是交易日的月份（月營收公布期限順延到 10 日後第一個交易日），"
                    "訊號日改成再下一個交易日，例如 2027 年 1 月從 1/11 改成 1/12 收盤後決定、1/13 收盤成交。"
                    "原因：那天收盤時還有一成多的公司沒公布（第 19 輪）。2026 年 12 月以前的決定照舊。"),
    "cagr_dev_pct": 20.3, "cagr_dev_0050_pct": 11.7,
    "cagr_dev_note": ("新規則扣交易成本後的時間加權年化；舊規則（不延後）是 22.5%。"
                      "2012/1～2026/12 新規則 26.6%（舊 28.1%，0050 17.3%）。研究分支 research/r19/late.json"),
    "old_rule_note": "下面幾項是舊規則（不延後）算的，還沒用新規則重算",
    "cagr_dev_delay15_pct": 18.1, "cagr_dev_delay20_pct": 22.0,
    "cagr_all_without_best_pct": 22.7, "cagr_all_0050_pct": 17.3,
    "cagr_all_without_best_note": "2012/1～2026/12 拿掉最好的 2020 年",
    "max_drawdown_pct": -44.0, "max_drawdown_0050_pct": -30.4, "max_drawdown_note": "2012～2026，時間加權",
    "random5_beats_0050_pct": 77.0,
    "placebo": "同一套流程隨機選 5 檔 500 次：中位數年化 2.5%，最好的一次 20.5%，都比不上 22.5%",
    "cost_sensitivity": "成本是最大的弱點：買賣每邊再多 0.3% 年化剩 15.2%，多 0.5% 剩 10.7%（和 0050 差不多），多 1% 剩 0.1%",
    "since_2024": "2024/1～2026/12 時間加權年化 54.4%（0050 43.4%）",
    "checks_note": "已做：安慰劑、反向、舊訊號、晚幾天進場、漲跌停、拿掉最好的一年，都還贏 0050。"
                   "還沒辦法確認：FinMind 的月營收是不是第一次公布的數字；零股實際成交的成本。"
                   "照回測的波動，要很多年的模擬紀錄才能在統計上證明它比 0050 好；前幾個月主要是看成交和成本跟回測對不對得上。",
}

_last = [0.0]


def fee(x: float) -> float:
    return max(FEE_MIN, x * FEE) if x > 0 else 0.0


def fm(dataset: str, sid: str | None, start: str, end: str | None = None) -> list[dict]:
    wait = GAP - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    for i in range(6):
        try:
            _last[0] = time.time()
            return P.fm(dataset, sid, start, end)
        except Exception as e:  # noqa: BLE001
            if "限流" in str(e):
                print("  FinMind 每小時上限，等 10 分鐘", flush=True)
                time.sleep(600)
                continue
            raise
    raise RuntimeError(f"FinMind {dataset} {sid} 一直限流")


# ---------------------------------------------------------------- 訊號（和 research/r12/run.py sur_signal 同一算法）
def signal_month(fd: dt.date) -> int:
    """訊號日在 m 月 10 日之後：用 m-1 月的營收。回傳 年*12+月-1 的月份編號。"""
    return fd.year * 12 + fd.month - 1 - 1


def sur(rev_rows: list[dict], fd: dt.date) -> float | None:
    s: dict[int, float] = {}
    for r in rev_rows:
        try:
            ym = int(r["revenue_year"]) * 12 + int(r["revenue_month"]) - 1
            v = float(r["revenue"])
        except (KeyError, TypeError, ValueError):
            continue
        if v > 0 and ym not in s:
            s[ym] = v
    if not s:
        return None

    def yoy(m: int) -> float | None:
        a, b = s.get(m), s.get(m - 12)
        if a is None or b is None or b == 0:
            return None
        return a / b - 1

    ym = signal_month(fd)
    now = yoy(ym)
    if now is None:
        return None
    hist = [x for x in (yoy(m) for m in range(ym - 12, ym)) if x is not None]
    if len(hist) < 10:
        return None
    sd = stx.stdev(hist)
    if sd == 0:
        return None
    return (now - stx.fmean(hist)) / sd


# 2026-12-30 使用者選的改動（第 19 輪）：10 日不是交易日的月份，月營收公布期限順延到 10 日後第一個交易日，
# 那天收盤時還有一成多的公司沒公布，所以改成再下一個交易日收盤後才決定。2027 年 1 月起；之前的決定不改。
SHIFT_FROM = dt.date(2027, 1, 1)


def formation_day(year: int, month: int) -> dt.date:
    """訊號日：10 日後第一個交易日。2027 年 1 月起，10 日不是交易日的月份再往後一個交易日。"""
    d = dt.date(year, month, 11)
    while not cal.is_trading_day(d):
        d += dt.timedelta(days=1)
    if dt.date(year, month, 1) >= SHIFT_FROM and not cal.is_trading_day(dt.date(year, month, 10)):
        d = cal.next_trading_day(d)
    return d


def eligible(bars: list[dict], fd: dt.date, market_days: list[str]) -> float | None:
    """回傳過去 20 個交易日平均成交金額；不合格回傳 None。bars 是 FinMind TaiwanStockPrice 原始列。"""
    f = fd.isoformat()
    win = [d for d in market_days if d <= f][-WIN:]
    if len(win) < WIN:
        return None
    by = {r["date"]: r for r in bars if r.get("close") and float(r["close"]) > 0}
    have = [d for d in win if d in by]
    if len(have) < MIN_DAYS or f not in by or float(by[f]["close"]) < PX_MIN:
        return None
    last20 = win[-20:]
    liq = sum(float(by[d].get("Trading_money") or 0) for d in last20 if d in by) / 20
    # 研究版用 pandas mean（沒成交的日子不算在分母）；這裡照做
    n = sum(1 for d in last20 if d in by)
    liq = liq * 20 / n if n else 0.0
    return liq if liq >= LIQ_MIN else None


def rank(liq: dict[str, float], surs: dict[str, float | None]) -> list[tuple[str, float]]:
    big = sorted(liq, key=lambda s: -liq[s])[:TOP_UNIV]
    xs = [(s, surs[s]) for s in big if surs.get(s) is not None and not math.isnan(surs[s])]
    if len(xs) < MIN_UNIV:
        return []
    return sorted(xs, key=lambda kv: -kv[1])


# ---------------------------------------------------------------- 狀態
def new_state() -> dict:
    return {"version": 1, "cash": 0.0, "contributed": 0.0, "hold": {}, "etf": {"value": 0.0}, "last_mark": None,
            "decisions": [], "daily": []}


def read_state() -> dict:
    p = OUT / "state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else new_state()


def write_state(st: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "state.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def day_ret(bar: dict) -> float:
    sp = bar.get("spread")
    ref = bar["raw_close"] - sp if sp is not None else None
    return bar["raw_close"] / ref - 1 if ref else 0.0


def execute(st: dict, dec: dict, bars_today: dict[str, dict], etf_today: dict, day: str) -> dict:
    """在 day 收盤照 dec 換股。bars_today：{代號: 當天的 bar（paper_lib.etf_bars 格式）}。"""
    first = st["contributed"] == 0
    add = START_CASH if first else MONTHLY
    st["cash"] += add
    st["contributed"] += add
    st["etf"]["value"] += add - fee(add) - add * SLIP
    picks = [s for s, _ in dec["top"][:N_PICK]]
    trades, blocked = [], []
    for s in [s for s in st["hold"] if s not in picks]:
        b = bars_today.get(s)
        if b and day_ret(b) <= DOWN:
            blocked.append({"stock": s, "why": "跌停賣不掉，下個月再賣"})
            continue
        h = st["hold"].pop(s)
        v = h["value"]
        got = v * (1 - SLIP - TAX) - fee(v)
        st["cash"] += got
        trades.append({"side": "賣", "stock": s, "name": h.get("name", ""), "shares": h["shares"],
                       "price": b["raw_close"] if b else None, "ntd": round(got)})
    new = [s for s in picks if s not in st["hold"]]
    ok = []
    for s in new:
        b = bars_today.get(s)
        if not b:
            blocked.append({"stock": s, "why": "當天沒有成交資料，買不到"})
        elif day_ret(b) >= UP:
            blocked.append({"stock": s, "why": "漲停買不到"})
        else:
            ok.append(s)
    targets = ok if ok else ([min(st["hold"], key=lambda k: st["hold"][k]["value"])] if st["hold"] else [])
    names = dict((s, n) for s, _, n in dec.get("top_named", []))
    if targets:
        each = st["cash"] / len(targets)
        for s in targets:
            b = bars_today.get(s)
            if not b:
                continue
            p = b["raw_close"]
            sh = int(each / (p * (1 + SLIP) * (1 + FEE)))
            while sh > 0 and sh * p * (1 + SLIP) + fee(sh * p) > each:
                sh -= 1
            if sh <= 0:
                blocked.append({"stock": s, "why": "錢不夠買一股"})
                continue
            pay = sh * p * (1 + SLIP) + fee(sh * p)
            st["cash"] -= pay
            h = st["hold"].setdefault(s, {"shares": 0, "value": 0.0, "cost": 0.0, "bought": day,
                                          "name": names.get(s, "")})
            h["shares"] += sh
            h["value"] += sh * p
            h["cost"] += pay
            trades.append({"side": "買", "stock": s, "name": h["name"], "shares": sh, "price": p, "ntd": round(pay)})
    dec.update({"status": "done", "executed_on": day, "trades": trades, "blocked": blocked, "added_ntd": add})
    return st


def mark(st: dict, ratio: dict[str, float], etf_ratio: float) -> None:
    for s, h in st["hold"].items():
        h["value"] *= ratio.get(s, 1.0)
    st["etf"]["value"] *= etf_ratio


def equity(st: dict) -> float:
    return st["cash"] + sum(h["value"] for h in st["hold"].values())


# ---------------------------------------------------------------- 連網的部分
_bars_cache: dict[tuple[str, str], list[dict]] = {}


def bars_since(code: str, start: str) -> list[dict]:
    if (code, start) in _bars_cache:      # 同一次執行裡兩條模擬線共用，省 FinMind 次數
        return _bars_cache[(code, start)]
    wait = GAP - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()
    _bars_cache[(code, start)] = P.etf_bars(code, start)
    return _bars_cache[(code, start)]


def decide(fd: dt.date, entry_day: dt.date, held: list[str]) -> dict:
    cands = json.loads((OUT / "candidates.json").read_text(encoding="utf-8"))["ids"]   # 近 6 個月曾是前 300 大
    ids = sorted(set(cands) | set(held))
    start_px = (fd - dt.timedelta(days=400)).isoformat()
    m0 = signal_month(fd) - 27
    start_rev = dt.date(m0 // 12, m0 % 12 + 1, 1).isoformat()
    mk = [r["date"] for r in fm("TaiwanStockPrice", "0050", start_px, fd.isoformat()) if r.get("close")]
    liq, surs, fail = {}, {}, []
    print(f"訊號日 {fd}：候選 {len(ids)} 檔，股價加營收約 {(len(ids) + TOP_UNIV) * GAP / 3600:.1f} 小時", flush=True)
    for i, s in enumerate(ids):
        try:
            q = eligible(fm("TaiwanStockPrice", s, start_px, fd.isoformat()), fd, mk)
            if q is not None:
                liq[s] = q
        except Exception as e:  # noqa: BLE001
            fail.append(s)
            print("  股價失敗", s, type(e).__name__, flush=True)
        if (i + 1) % 50 == 0:
            print(f"  股價 {i + 1}/{len(ids)}", flush=True)
    big = sorted(liq, key=lambda s: -liq[s])[:TOP_UNIV]      # 只有前 200 大需要營收
    for i, s in enumerate(big):
        try:
            surs[s] = sur(fm("TaiwanStockMonthRevenue", s, start_rev, None), fd)
        except Exception as e:  # noqa: BLE001
            fail.append(s)
            print("  營收失敗", s, type(e).__name__, flush=True)
    if len(fail) > 0.05 * len(ids):
        raise RuntimeError(f"太多檔抓不到（{len(fail)} 檔），這次不做決定")
    top = rank(liq, surs)
    if not top:
        raise RuntimeError("合格股票不到 50 檔，這次不做決定")
    names = {}
    try:
        names = {str(x["stock_id"]): x.get("stock_name", "") for x in fm("TaiwanStockInfo", None, "2020-01-01")}
    except Exception:  # noqa: BLE001
        pass
    return {"month": f"{fd.year}-{fd.month:02d}", "formation_day": fd.isoformat(), "entry_day": entry_day.isoformat(),
            "revenue_month": f"{signal_month(fd) // 12}-{signal_month(fd) % 12 + 1:02d}",
            "decided_at": dt.datetime.now(TZ).isoformat(timespec="seconds"), "candidates": len(ids),
            "universe": min(len(liq), TOP_UNIV), "with_signal": len(top), "failed": fail,
            "top": [[s, round(v, 3)] for s, v in top[:10]],
            "rank": [[s, round(v, 3)] for s, v in top],          # 全部排名（第二條模擬線「前 40 名內不賣」要用）
            "top_named": [[s, round(v, 3), names.get(s, "")] for s, v in top[:10]], "status": "pending"}


def market_closed_data_ok(d: dt.date) -> bool:
    """FinMind 有沒有 d 這天 0050 的收盤。"""
    return any(r.get("date") == d.isoformat() for r in fm("TaiwanStockPrice", "0050", d.isoformat(), d.isoformat()))


def update_marks(st: dict, upto: dt.date) -> None:
    """把持股和 0050 的市值更新到 upto 收盤（還原權息）。"""
    if not st["last_mark"]:
        return
    start = (dt.date.fromisoformat(st["last_mark"]) - dt.timedelta(days=10)).isoformat()
    lm, u = st["last_mark"], upto.isoformat()

    def ratio(bars: list[dict]) -> tuple[float, str | None]:
        a = [b for b in bars if b["date"] <= lm]
        z = [b for b in bars if b["date"] <= u]
        if not a or not z:
            return 1.0, None
        return z[-1]["adj_close"] / a[-1]["adj_close"], z[-1]["date"]

    rs = {}
    last = lm
    for s in st["hold"]:
        r, d = ratio(bars_since(s, start))
        rs[s] = r
        last = max(last, d or last)
    er, d = ratio(bars_since("0050", start))
    last = max(last, d or last)
    mark(st, rs, er)
    st["last_mark"] = last


def twr_drawdown(daily: list[dict]) -> float:
    """最大跌幅用時間加權：每月存入的錢不算成賺的，不然跌幅會被新錢蓋掉。"""
    nav, peak, dd, prev = 1.0, 1.0, 0.0, None
    for x in daily:
        if prev is not None:
            base = prev["equity"] + (x["contributed"] - prev["contributed"])
            if base > 0:
                nav *= x["equity"] / base
                peak = max(peak, nav)
                dd = min(dd, nav / peak - 1)
        prev = x
    return dd


def summarize(st: dict) -> dict:
    eq, ev = equity(st), st["etf"]["value"]
    dd = twr_drawdown(st["daily"])
    return {"generated_at": dt.datetime.now(TZ).isoformat(timespec="seconds"),
            "label": "模擬交易：月營收意外最高的 5 檔（5 萬元起、每月加 3,000 元、零股）",
            "note": "紙上交易，沒有真的下單。決定在訊號日收盤後寫下（commit 時間就是證明），下一個交易日收盤成交。",
            "universe_note": "選股池只看研究資料裡 2026 年 7 月以後曾是成交金額前 300 大的股票和目前持股，新冒出來的大型股可能漏掉。",
            "cost_note": "手續費 0.1425% 打 2.8 折（國泰證券電子下單，文章數字，沒向券商確認）、每筆最低 1 元；證交稅 0.3%；買賣各 0.1% 滑價。",
            "last_mark": st["last_mark"], "contributed": round(st["contributed"]), "equity": round(eq),
            "equity_0050": round(ev), "cash": round(st["cash"]),
            "pnl_pct": round((eq / st["contributed"] - 1) * 100, 2) if st["contributed"] else None,
            "pnl_0050_pct": round((ev / st["contributed"] - 1) * 100, 2) if st["contributed"] else None,
            "max_drawdown_pct": round(dd * 100, 2),
            "holdings": [{"stock": s, "name": h.get("name", ""), "shares": h["shares"], "bought": h["bought"],
                          "cost": round(h["cost"]), "value": round(h["value"])} for s, h in st["hold"].items()],
            "decisions": st["decisions"][-6:], "decide_errors": st.get("decide_tries", {}), "backtest": BACKTEST}


# ---------------------------------------------------------------- 第二條線：前 40 名內不賣（2026-12-27 寫下，12/28 收盤和原本那條同一天開始）
KEEP_K = 40
KEEP_LABEL = "模擬交易第二條線：月營收意外 5 檔，持股只要還在前 40 名就不賣（換股比較少）"
KEEP_RULE = ("規則（2026-12-27 寫下、之後不改）：每月同一份排名、同一天收盤成交。持股掉出前 40 名才賣（跌停賣不掉）；"
             "空出來的位置從排名最前面、還沒持有的依序補到 5 檔，當天漲停或沒成交的跳過換下一名；"
             "沒有空位時，新錢買在市值最小的那檔。錢、成本、0050 對照都和原本那條一樣。")
KEEP_BACKTEST = ("回測（描述，不是事前登記的確認）：2012～2023 扣成本後年化 22.3%（0050 11.7%），"
                 "2027 年 1 月起的新規則（10 日不是交易日的月份晚一個交易日決定）是 22.2%；"
                 "買賣每邊多 0.5% 成本時 16.0%（舊規則）；每月平均賣 2.3 檔（原本 4.3 檔）。門檻 40 是看過舊資料後挑的，所以要看之後的實際紀錄。")


def read_keep() -> dict:
    p = OUT / "state_keep40.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    st = new_state()
    st.pop("decisions", None)
    st.update({"rule": KEEP_RULE, "done_months": [], "trades": []})
    return st


def execute_keep(st: dict, dec: dict, bar_of, day: str) -> dict:
    """bar_of(代號) 回傳當天的 bar 或 None（需要時才抓）。"""
    first = st["contributed"] == 0
    add = START_CASH if first else MONTHLY
    st["cash"] += add
    st["contributed"] += add
    st["etf"]["value"] += add - fee(add) - add * SLIP
    ranked = [s for s, _ in (dec.get("rank") or dec["top"])]
    keep = set(ranked[:KEEP_K])
    names = {x[0]: x[2] for x in dec.get("top_named", [])}
    trades, blocked = [], []
    for s in [s for s in st["hold"] if s not in keep]:
        b = bar_of(s)
        if b and day_ret(b) <= DOWN:
            blocked.append({"stock": s, "why": "跌停賣不掉，下個月再賣"})
            continue
        h = st["hold"].pop(s)
        got = h["value"] * (1 - SLIP - TAX) - fee(h["value"])
        st["cash"] += got
        trades.append({"day": day, "side": "賣", "stock": s, "name": h.get("name", ""), "shares": h["shares"],
                       "price": b["raw_close"] if b else None, "ntd": round(got)})
    need = N_PICK - len(st["hold"])
    new, bars = [], {}
    for s in ranked:
        if len(new) >= need:
            break
        if s in st["hold"]:
            continue
        b = bar_of(s)
        if not b:
            blocked.append({"stock": s, "why": "當天沒有成交資料，換下一名"})
            continue
        if day_ret(b) >= UP:
            blocked.append({"stock": s, "why": "漲停買不到，換下一名"})
            continue
        new.append(s)
        bars[s] = b
    targets = new if new else ([min(st["hold"], key=lambda k: st["hold"][k]["value"])] if st["hold"] else [])
    if targets:
        each = st["cash"] / len(targets)
        for s in targets:
            b = bars.get(s) or bar_of(s)
            if not b:
                continue
            p = b["raw_close"]
            sh = int(each / (p * (1 + SLIP) * (1 + FEE)))
            while sh > 0 and sh * p * (1 + SLIP) + fee(sh * p) > each:
                sh -= 1
            if sh <= 0:
                blocked.append({"stock": s, "why": "錢不夠買一股"})
                continue
            pay = sh * p * (1 + SLIP) + fee(sh * p)
            st["cash"] -= pay
            h = st["hold"].setdefault(s, {"shares": 0, "value": 0.0, "cost": 0.0, "bought": day, "name": names.get(s, "")})
            h["shares"] += sh
            h["value"] += sh * p
            h["cost"] += pay
            trades.append({"day": day, "side": "買", "stock": s, "name": h["name"], "shares": sh, "price": p, "ntd": round(pay)})
    st["done_months"].append(dec["month"])
    st["trades"] = (st["trades"] + trades)[-200:]
    st.setdefault("blocked", []).append({"month": dec["month"], "day": day, "items": blocked})
    return st


def summarize_keep(st: dict) -> dict:
    eq, ev = equity(st), st["etf"]["value"]
    dd = twr_drawdown(st["daily"])
    return {"generated_at": dt.datetime.now(TZ).isoformat(timespec="seconds"), "label": KEEP_LABEL, "rule": KEEP_RULE,
            "backtest": KEEP_BACKTEST, "last_mark": st["last_mark"], "contributed": round(st["contributed"]),
            "equity": round(eq), "equity_0050": round(ev), "cash": round(st["cash"]),
            "pnl_pct": round((eq / st["contributed"] - 1) * 100, 2) if st["contributed"] else None,
            "pnl_0050_pct": round((ev / st["contributed"] - 1) * 100, 2) if st["contributed"] else None,
            "max_drawdown_pct": round(dd * 100, 2),
            "holdings": [{"stock": s, "name": h.get("name", ""), "shares": h["shares"], "bought": h["bought"],
                          "cost": round(h["cost"]), "value": round(h["value"])} for s, h in st["hold"].items()],
            "trades": st["trades"][-30:], "blocked": st.get("blocked", [])[-6:]}


def run_keep(today: dt.date, main_st: dict, dry: bool) -> None:
    st = read_keep()
    if st["last_mark"]:
        update_marks(st, today)
    if cal.is_trading_day(today):
        start = (today - dt.timedelta(days=10)).isoformat()

        def bar_of(code: str) -> dict | None:
            bs = [b for b in bars_since(code, start) if b["date"] == today.isoformat()]
            return bs[0] if bs else None

        for dec in main_st["decisions"]:
            if dec["month"] in st["done_months"] or dec["entry_day"] > today.isoformat():
                continue
            if dec["month"] < "2026-12":
                continue
            if not bar_of("0050"):
                print("第二條線：今天還沒有收盤資料，晚點再試", flush=True)
                break
            execute_keep(st, dec, bar_of, today.isoformat())
            st["last_mark"] = today.isoformat()
    if st["last_mark"] and (not st["daily"] or st["daily"][-1]["date"] != st["last_mark"]):
        st["daily"].append({"date": st["last_mark"], "equity": round(equity(st), 1),
                            "equity_0050": round(st["etf"]["value"], 1), "contributed": st["contributed"]})
    if dry:
        print("第二條線：", json.dumps(summarize_keep(st), ensure_ascii=False)[:1500])
        return
    (OUT / "state_keep40.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "summary_keep40.json").write_text(json.dumps(summarize_keep(st), ensure_ascii=False, indent=1), encoding="utf-8")


def run(today: dt.date, dry: bool, no_decide: bool = False) -> int:
    st = read_state()
    held = list(st["hold"])
    # 1. 市值更新到今天收盤
    if cal.is_trading_day(today) or st["last_mark"]:
        update_marks(st, today)
    # 2. 到了換股日：今天收盤成交
    for dec in st["decisions"]:
        if dec["status"] == "pending" and dec["entry_day"] <= today.isoformat() and cal.is_trading_day(today):
            start = (today - dt.timedelta(days=10)).isoformat()
            want = set(st["hold"]) | {s for s, _ in dec["top"][:N_PICK]}
            bars = {}
            for s in want:
                bs = [b for b in bars_since(s, start) if b["date"] == today.isoformat()]
                if bs:
                    bars[s] = bs[0]
            e = [b for b in bars_since("0050", start) if b["date"] == today.isoformat()]
            if not e:
                print("今天還沒有收盤資料，晚點再試", flush=True)
                return 0
            if dec["entry_day"] < today.isoformat():
                dec["late_note"] = f"原訂 {dec['entry_day']} 成交，排程晚了，改在 {today} 收盤成交"
            execute(st, dec, bars, e[0], today.isoformat())
            st["last_mark"] = today.isoformat()
    # 3. 這個月的訊號日到了（或已經過了但還沒決定，例如第一次開始、排程失敗）：寫下決定，下一個交易日收盤成交
    fd = formation_day(today.year, today.month)
    have = any(d["month"] == f"{fd.year}-{fd.month:02d}" for d in st["decisions"])
    if not have and today >= fd and not no_decide:
        entry = cal.next_trading_day(today)
        if today == fd and not market_closed_data_ok(fd):
            print("訊號日的收盤資料還沒出來，晚點再試", flush=True)
        else:
            tries = st.setdefault("decide_tries", {}).setdefault(f"{fd.year}-{fd.month:02d}", [])
            if len(tries) >= 3 or (tries and tries[-1]["day"] == today.isoformat()):
                print("這個月的決定已經試過，今天不再試（要重試請手動跑）", flush=True)
            else:
                try:
                    dec = decide(fd, entry, held)
                    if today > fd:
                        dec["late_note"] = f"訊號日是 {fd}，到 {today} 才寫下決定（第一次開始或排程失敗），用的資料仍只到 {fd}"
                    print("決定：", json.dumps(dec["top_named"][:N_PICK], ensure_ascii=False), flush=True)
                    st["decisions"].append(dec)
                except Exception as e:  # noqa: BLE001
                    tries.append({"day": today.isoformat(), "error": str(e)[:200]})
                    print("這次沒做出決定：", e, flush=True)
    if st["last_mark"] and (not st["daily"] or st["daily"][-1]["date"] != st["last_mark"]):
        st["daily"].append({"date": st["last_mark"], "equity": round(equity(st), 1),
                            "equity_0050": round(st["etf"]["value"], 1), "contributed": st["contributed"]})
    try:
        run_keep(today, st, dry)
    except Exception as e:  # noqa: BLE001  第二條線出錯不影響原本那條
        print("第二條線這次失敗：", type(e).__name__, e, flush=True)
    if dry:
        print(json.dumps(summarize(st), ensure_ascii=False)[:3000])
        return 0
    write_state(st)
    (OUT / "summary.json").write_text(json.dumps(summarize(st), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-decide", action="store_true", help="不做每月決定（分支測試用，省 FinMind 額度）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--today")
    ap.add_argument("--retry", action="store_true", help="清掉這個月失敗的紀錄，再試一次決定")
    a = ap.parse_args()
    today = dt.date.fromisoformat(a.today) if a.today else dt.datetime.now(TZ).date()
    if a.retry:
        st = read_state()
        st.get("decide_tries", {}).pop(f"{today.year}-{today.month:02d}", None)
        write_state(st)
    return run(today, a.dry_run, a.no_decide)


if __name__ == "__main__":
    sys.exit(main())
