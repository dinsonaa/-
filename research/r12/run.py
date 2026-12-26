"""第 12 輪：全市場資料抓取＋事前登記的三個測試（見 PREREG.md）。

每次執行最多跑 TIME_BUDGET 秒抓資料（FinMind 免費版每小時 600 次，這裡壓在約 480 次，
留給看板自己的排程用）。資料放在 DATA 目錄，由 workflow 的快取帶到下一次執行。
全部抓完才做分析，結果寫到 research/r12/results.json（只有統計結果，沒有原始資料）。
金鑰只放在請求標頭，不印出來。
"""
import gzip, io, json, os, sys, time
from datetime import date

import numpy as np
import pandas as pd
import requests

DATA = os.environ.get("R12_DATA", "r12data")
TIME_BUDGET = float(os.environ.get("R12_BUDGET", 5.2 * 3600))
GAP = float(os.environ.get("R12_GAP", 7.5))          # 每次請求至少間隔幾秒
START = "2011-01-01"
END = date.today().isoformat()
FM = "https://api.finmindtrade.com/api/v4/data"
_T = os.environ.get("FINMIND_TOKEN", "")
S = requests.Session()
if _T:
    S.headers["Authorization"] = f"Bearer {_T}"
T0 = time.time()
# 看板自己的排程週一 08:00 前後要用同一把 FinMind 金鑰：台北 12/27（日）20:00 以後一律不再抓、不再排下一次
STOP_AT = time.mktime(time.strptime(os.environ.get("R12_STOP_UTC", "2026-12-27 12:00"), "%Y-%m-%d %H:%M")) - time.timezone
DATASETS = [("price", "TaiwanStockPrice", True), ("div", "TaiwanStockDividendResult", True),
            ("rev", "TaiwanStockMonthRevenue", True), ("margin", "TaiwanStockMarginPurchaseShortSale", True)]
_last = [0.0]


def fm(dataset, **params):
    """回傳 list；遇到每小時上限就等 10 分鐘再試。"""
    for attempt in range(8):
        wait = GAP - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            r = S.get(FM, params={"dataset": dataset, **params}, timeout=60)
        except Exception as e:
            print("  連線錯誤", type(e).__name__, flush=True)
            time.sleep(20 * (attempt + 1))
            continue
        if r.status_code == 402:
            print("  到每小時上限，等 10 分鐘", flush=True)
            time.sleep(600)
            continue
        if r.status_code != 200:
            print("  狀態", r.status_code, r.text[:120], flush=True)
            time.sleep(20 * (attempt + 1))
            continue
        return r.json().get("data") or []
    raise RuntimeError("FinMind 一直失敗")


def path(kind, sid):
    return os.path.join(DATA, kind, f"{sid}.json.gz")


def save(kind, sid, rows):
    os.makedirs(os.path.join(DATA, kind), exist_ok=True)
    with gzip.open(path(kind, sid), "wt", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)


def load(kind, sid):
    p = path(kind, sid)
    if not os.path.exists(p):
        return None
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def universe():
    p = os.path.join(DATA, "universe.json")
    if os.path.exists(p):
        return json.load(open(p))
    info = fm("TaiwanStockInfo")
    dl = fm("TaiwanStockDelisting")
    ids = {}
    for x in info:
        sid = str(x.get("stock_id", ""))
        if len(sid) == 4 and sid.isdigit() and not sid.startswith("0") and x.get("type") in ("twse", "tpex") \
                and "ETF" not in str(x.get("industry_category", "")) and "受益證券" not in str(x.get("industry_category", "")):
            ids[sid] = {"name": x.get("stock_name"), "market": x.get("type"), "industry": x.get("industry_category")}
    n_alive = len(ids)
    for x in dl:
        sid = str(x.get("stock_id", ""))
        if len(sid) == 4 and sid.isdigit() and not sid.startswith("0") and str(x.get("date", "")) >= "2012-01-01":
            ids.setdefault(sid, {"name": x.get("stock_name"), "market": "delisted", "industry": ""})
            ids[sid]["delisted"] = x.get("date")
    u = {"ids": ids, "n_alive": n_alive, "n_delisted": len(ids) - n_alive}
    os.makedirs(DATA, exist_ok=True)
    json.dump(u, open(p, "w"), ensure_ascii=False)
    return u


def fetch_all(u):
    ids = sorted(u["ids"])
    todo = [(k, ds, sid) for k, ds, _ in DATASETS for sid in ids if not os.path.exists(path(k, sid))]
    print(f"股票 {len(ids)} 檔（現存 {u['n_alive']}、2012 後下市 {u['n_delisted']}），還要抓 {len(todo)} 次", flush=True)
    n = 0
    for k, ds, sid in todo:
        if time.time() > STOP_AT:
            print("到了截止時間（台北 12/27 20:00），停止抓取，不再排下一次", flush=True)
            open("r12_status.txt", "w").write("stopped")
            sys.exit(0)
        if time.time() - T0 > TIME_BUDGET:
            print(f"這次時間到，抓了 {n} 次，剩 {len(todo) - n} 次", flush=True)
            return False
        params = {"data_id": sid, "start_date": START if k != "div" else "2005-01-01", "end_date": END}
        if k == "rev":
            params["start_date"] = "2009-01-01"
        rows = fm(ds, **params)
        keep = {"price": ["date", "open", "max", "min", "close", "Trading_Volume", "Trading_money"],
                "div": ["date", "before_price", "after_price"],
                "rev": ["date", "revenue", "revenue_year", "revenue_month"],
                "margin": ["date", "MarginPurchaseTodayBalance"]}[k]
        save(k, sid, [{c: r.get(c) for c in keep} for r in rows])
        n += 1
        if n % 200 == 0:
            print(f"  已抓 {n}/{len(todo)}，經過 {(time.time() - T0) / 60:.0f} 分", flush=True)
    return True


# ---------------- 分析 ----------------
DEV_END = "2023-12-31"
COST_BUY = 0.000855 + 0.001
COST_SELL = 0.000855 + 0.003 + 0.001


def build_panels(u):
    closes, money, ret_open = {}, {}, {}
    maxret = {}
    for sid in u["ids"]:
        p = load("price", sid)
        if not p:
            continue
        df = pd.DataFrame(p)
        df = df[df["close"].astype(float) > 0].copy()
        if df.empty:
            continue
        df["date"] = pd.to_datetime(df["date"])
        df = df.drop_duplicates("date").set_index("date").sort_index()
        c = df["close"].astype(float)
        # 除權息還原：除權息日的報酬用 (當日收盤 / 參考價) 計，而不是 / 前一日收盤
        r = c.pct_change()
        d = load("div", sid) or []
        for x in d:
            try:
                dt = pd.Timestamp(x["date"]); bp = float(x["before_price"]); ap = float(x["after_price"])
            except Exception:
                continue
            if dt in c.index and bp > 0 and ap > 0:
                i = c.index.get_loc(dt)
                if i > 0:
                    prev = c.iloc[i - 1]
                    r.iloc[i] = c.iloc[i] / prev * (bp / ap) - 1
        closes[sid] = c
        ret_open[sid] = r
        money[sid] = df["Trading_money"].astype(float)
    R = pd.DataFrame(ret_open).sort_index()
    C = pd.DataFrame(closes).reindex(R.index)
    M = pd.DataFrame(money).reindex(R.index)
    return R, C, M


def formation_dates(idx):
    out = []
    for (y, m), g in pd.Series(idx, index=idx).groupby([idx.year, idx.month]):
        after = g[g.dt.day > 10]
        if len(after):
            out.append(after.iloc[0])
    return pd.DatetimeIndex(out)


def sur_signal(u, fdates):
    rows = {}
    for sid in u["ids"]:
        v = load("rev", sid)
        if not v:
            continue
        df = pd.DataFrame(v)
        df = df.dropna(subset=["revenue_year", "revenue_month", "revenue"])
        try:
            df["ym"] = df["revenue_year"].astype(int) * 12 + df["revenue_month"].astype(int) - 1
        except Exception:
            continue
        s = df.drop_duplicates("ym").set_index("ym")["revenue"].astype(float).sort_index()
        s = s[s > 0]
        if s.empty:
            continue
        s = s.reindex(range(int(s.index.min()), int(s.index.max()) + 1))   # 補齊月份，shift(12) 才是去年同月
        yoy = (s / s.shift(12) - 1).replace([np.inf, -np.inf], np.nan)
        out = {}
        for fd in fdates:
            # 形成日在 m 月 10 日之後：最新可用是 m-1 月的營收
            ym = fd.year * 12 + fd.month - 1 - 1
            if ym not in yoy.index or pd.isna(yoy.get(ym)):
                continue
            hist = yoy.loc[ym - 12: ym - 1].dropna()
            if len(hist) < 10 or hist.std() == 0:
                continue
            out[fd] = (yoy[ym] - hist.mean()) / hist.std()
        rows[sid] = out
    return pd.DataFrame(rows).reindex(fdates)


def margin_signal(u, fdates, idx, M_shares):
    rows = {}
    for sid in u["ids"]:
        v = load("margin", sid)
        if not v:
            continue
        df = pd.DataFrame(v)
        df["date"] = pd.to_datetime(df["date"])
        b = df.drop_duplicates("date").set_index("date")["MarginPurchaseTodayBalance"].astype(float).reindex(idx).ffill(limit=3)
        vol = M_shares.get(sid)
        if vol is None:
            continue
        chg = b - b.shift(21)
        avgv = vol.rolling(21, min_periods=15).mean()
        rows[sid] = (chg / avgv.replace(0, np.nan)).reindex(fdates)
    return pd.DataFrame(rows).reindex(fdates)


def backtest(signal, R, C, M, fdates, pick="high"):
    """回傳每月：五組等權（扣成本前）、做多組扣成本、基準扣成本。"""
    idx = R.index
    pos = {d: i for i, d in enumerate(idx)}
    res = []
    prev_w = {k: pd.Series(dtype=float) for k in ("long", "bench")}
    for j in range(len(fdates) - 1):
        fd, nfd = fdates[j], fdates[j + 1]
        i0, i1 = pos[fd], pos[nfd]
        if i0 + 1 >= len(idx) or i1 + 1 >= len(idx):
            break
        ent, ext = idx[i0 + 1], idx[i1 + 1]          # 隔一天收盤進場，下次進場日出場
        hist = C.iloc[max(0, i0 - 249): i0 + 1]
        ok = (M.iloc[max(0, i0 - 19): i0 + 1].mean() >= 1e7) & (C.iloc[i0] >= 10) & (hist.notna().sum() >= 240)
        sig = signal.loc[fd].reindex(ok.index)
        elig = ok[ok].index
        sig = sig[elig].dropna()
        if len(sig) < 100:
            continue
        # 持有期報酬（含下市：沒價格的日子報酬當 0）
        period = R.iloc[pos[ent] + 1: pos[ext] + 1][elig].fillna(0)
        hr = (1 + period).prod() - 1
        q = pd.qcut(sig.rank(method="first"), 5, labels=False)
        groups = [hr[q[q == g].index].mean() for g in range(5)]
        long_ids = q[q == (4 if pick == "high" else 0)].index
        out = {"date": str(ent.date()), "n": int(len(sig)), "q": groups}
        for k, ids in (("long", long_ids), ("bench", sig.index)):
            w = pd.Series(1.0 / len(ids), index=ids)
            pw = prev_w[k]
            allk = w.index.union(pw.index)
            d = w.reindex(allk, fill_value=0) - pw.reindex(allk, fill_value=0)
            cost = d.clip(lower=0).sum() * COST_BUY + (-d.clip(upper=0)).sum() * COST_SELL
            gross = hr[ids].mean()
            out[k] = gross - cost
            out[k + "_turn"] = float(d.abs().sum() / 2)
            # 期末權重隨價格漂移
            grown = w * (1 + hr[ids])
            prev_w[k] = grown / grown.sum()
        res.append(out)
    return pd.DataFrame(res)


def block_boot_p(x, block=3, n=10000, seed=0):
    x = np.asarray(x, float)
    rng = np.random.default_rng(seed)
    T = len(x)
    nb = int(np.ceil(T / block))
    xc = x - x.mean()
    starts = rng.integers(0, T - block + 1, size=(n, nb))
    means = np.array([np.concatenate([xc[s:s + block] for s in row])[:T].mean() for row in starts])
    return float((means >= x.mean()).mean())


def evaluate(name, bt, direction, M_or_none=None):
    bt = bt.copy()
    bt["date"] = pd.to_datetime(bt["date"])
    bt["ex"] = bt["long"] - bt["bench"]
    q = np.vstack(bt["q"].values)
    bt["ls"] = (q[:, 4] - q[:, 0]) * (1 if direction == "high" else -1)
    dev = bt[bt["date"] <= DEV_END]
    hold = bt[bt["date"] > DEV_END]
    p = block_boot_p(dev["ex"].values)
    t_ls = dev["ls"].mean() / (dev["ls"].std(ddof=1) / np.sqrt(len(dev)))
    yrs = dev.groupby(dev["date"].dt.year)["ex"].sum()
    c1 = dev["ex"].mean() > 0 and p < 0.05 / 3
    c2 = t_ls >= 3
    c3 = int((yrs > 0).sum()) >= 8
    c4 = len(hold) > 0 and hold["ex"].mean() > 0
    verdict = "站得住" if (c1 and c2 and c3 and c4) else ("可能已經被市場吃掉" if (c1 and c2 and c3) else "不成立")
    return {
        "idea": name, "months_dev": int(len(dev)), "months_hold": int(len(hold)),
        "avg_stocks": float(bt["n"].mean()),
        "dev_excess_pct_per_month": round(dev["ex"].mean() * 100, 3),
        "dev_excess_pct_per_year": round(((1 + dev["long"]).prod() ** (12 / len(dev)) - (1 + dev["bench"]).prod() ** (12 / len(dev))) * 100, 2),
        "dev_p_boot": round(p, 4), "dev_ls_t": round(float(t_ls), 2),
        "dev_quintiles_pct": [round(float(v) * 100, 3) for v in q[bt["date"] <= DEV_END].mean(axis=0)],
        "dev_years_positive": f"{int((yrs > 0).sum())}/{len(yrs)}",
        "dev_long_turnover": round(float(dev["long_turn"].mean()), 2),
        "hold_excess_pct_per_month": round(hold["ex"].mean() * 100, 3) if len(hold) else None,
        "hold_months_positive": f"{int((hold['ex'] > 0).sum())}/{len(hold)}" if len(hold) else None,
        "checks": {"1_dev_mean_boot": bool(c1), "2_ls_t_ge_3": bool(c2), "3_years_ge_8": bool(c3), "4_holdout_pos": bool(c4)},
        "verdict": verdict,
    }


def analyze(u):
    R, C, M = build_panels(u)
    print(f"價格面板：{R.shape[1]} 檔、{R.shape[0]} 天（{R.index[0].date()}～{R.index[-1].date()}）", flush=True)
    vol_shares = {}
    for sid in u["ids"]:
        p = load("price", sid)
        if p:
            df = pd.DataFrame(p)
            df["date"] = pd.to_datetime(df["date"])
            vol_shares[sid] = df.drop_duplicates("date").set_index("date")["Trading_Volume"].astype(float).reindex(R.index) / 1000
    fdates = formation_dates(R.index[R.index >= "2012-01-01"])
    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "stocks": int(R.shape[1]),
           "days": int(R.shape[0]), "first": str(R.index[0].date()), "last": str(R.index[-1].date()),
           "n_alive": u["n_alive"], "n_delisted_since_2012": u["n_delisted"], "results": []}
    import traceback
    ideas = [("H1 營收意外（做多最高組）", lambda: sur_signal(u, fdates), "high"),
             ("H2 低 MAX（做多最低組）", lambda: R.rolling(21, min_periods=15).max().reindex(fdates), "low"),
             ("H3 融資減少（做多最低組）", lambda: margin_signal(u, fdates, R.index, vol_shares), "low")]
    for name, make, d in ideas:
        try:
            sig = make()
            out["results"].append(evaluate(name, backtest(sig, R, C, M, fdates, d), d))
        except Exception:
            traceback.print_exc()
            out["results"].append({"idea": name, "verdict": "程式出錯，沒算出來"})
        print(json.dumps(out["results"][-1], ensure_ascii=False), flush=True)
    json.dump(out, open("research/r12/results.json", "w"), ensure_ascii=False, indent=1)
    print("RESULTS_DONE", flush=True)


if __name__ == "__main__":
    if time.time() > STOP_AT:
        print("已過截止時間，不抓", flush=True)
        open("r12_status.txt", "w").write("stopped")
        sys.exit(0)
    u = universe()
    done = fetch_all(u)
    if not os.path.exists("r12_status.txt"):
        open("r12_status.txt", "w").write("done" if done else "more")
    if done:
        analyze(u)
