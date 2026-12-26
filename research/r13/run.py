"""第 13 輪：月營收意外分大型股／小型股，比 0050，加穩健性（見 PREREG.md）。
沿用第 12 輪快取的全市場資料，只多抓 0050 的日線和除息（FinMind，2 次）。結果寫到 research/r13/results.json。"""
import json, os, sys, time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
import run as r12  # noqa: E402

DEV_END = "2023-12-31"
# 台股每天漲跌最多 10%（2015 年 6 月前是 7%）。原始收盤價單日變動超過 11% 幾乎都是減資、分割、面額變更造成的
# 價格跳動（除權息已經用參考價處理）。這些日子的報酬當 0，不然會被當成真的賺賠。
LIMIT = 0.11


def etf_returns(index):
    p = r12.fm("TaiwanStockPrice", data_id="0050", start_date="2010-06-01", end_date=r12.END)
    d = r12.fm("TaiwanStockDividendResult", data_id="0050", start_date="2005-01-01", end_date=r12.END)
    df = pd.DataFrame(p)
    df["date"] = pd.to_datetime(df["date"])
    c = df.drop_duplicates("date").set_index("date")["close"].astype(float).sort_index()
    r = c.pct_change()
    for x in d:
        try:
            dt = pd.Timestamp(x["date"]); bp = float(x["before_price"]); ap = float(x["after_price"])
        except Exception:
            continue
        if dt in c.index and bp > 0 and ap > 0:
            i = c.index.get_loc(dt)
            if i > 0:
                r.iloc[i] = c.iloc[i] / c.iloc[i - 1] * (bp / ap) - 1
    r = r.reindex(index).fillna(0)
    bad = r.abs() > LIMIT
    print(f"0050 單日漲跌超過 {LIMIT:.0%} 的日子（多半是分割）：{[str(d.date()) for d in r.index[bad]]}", flush=True)
    return r.where(~bad, 0.0)


def run_bt(signal, R, C, M, fdates, etf_r, univ="large", top_n=200, cost_mult=1.0, every=1, delist_pen=0.0, buffer=False):
    idx = R.index
    pos = {d: i for i, d in enumerate(idx)}
    last_valid = C.apply(lambda s: s.last_valid_index())
    end_cut = idx[-25]
    res, prev_w, prev_long = [], {"long": pd.Series(dtype=float), "bench": pd.Series(dtype=float)}, []
    cb, cs = r12.COST_BUY * cost_mult, r12.COST_SELL * cost_mult
    for j in range(0, len(fdates) - every, every):
        fd, nfd = fdates[j], fdates[j + every]
        i0, i1 = pos[fd], pos[nfd]
        if i1 + 1 >= len(idx):
            break
        ent, ext = idx[i0 + 1], idx[i1 + 1]
        hist = C.iloc[max(0, i0 - 249): i0 + 1]
        liq = M.iloc[max(0, i0 - 19): i0 + 1].mean()
        ok = (liq >= 1e7) & (C.iloc[i0] >= 10) & (hist.notna().sum() >= 240)
        elig = ok[ok].index
        big = liq[elig].sort_values(ascending=False).index[:top_n]
        uni = big if univ == "large" else (elig.difference(big) if univ == "small" else elig)
        sig = signal.loc[fd].reindex(uni).dropna()
        if len(sig) < 50:
            continue
        period = R.iloc[pos[ent] + 1: pos[ext] + 1][sig.index].fillna(0)
        hr = (1 + period).prod() - 1
        if delist_pen:
            lv = last_valid.reindex(sig.index)
            dead = lv[(lv > ent) & (lv <= ext) & (lv < end_cut)].index
            hr[dead] = (1 + hr[dead]) * (1 - delist_pen) - 1
        q = pd.qcut(sig.rank(method="first"), 5, labels=False)
        groups = [hr[q[q == g].index].mean() for g in range(5)]
        top = list(q[q == 4].index)
        if buffer and prev_long:
            keep = [s for s in prev_long if s in q.index and q[s] >= 3]
            need = len(top) - len(keep)
            add = [s for s in sig.sort_values(ascending=False).index if s not in keep][:max(need, 0)]
            top = keep + add
        prev_long = top
        out = {"date": str(ent.date()), "n": int(len(sig)), "q": groups,
               "etf": float((1 + etf_r.iloc[pos[ent] + 1: pos[ext] + 1]).prod() - 1)}
        for k, ids in (("long", pd.Index(top)), ("bench", sig.index)):
            w = pd.Series(1.0 / len(ids), index=ids)
            pw = prev_w[k]
            allk = w.index.union(pw.index)
            dlt = w.reindex(allk, fill_value=0) - pw.reindex(allk, fill_value=0)
            cost = dlt.clip(lower=0).sum() * cb + (-dlt.clip(upper=0)).sum() * cs
            out[k] = float(hr[ids].mean() - cost)
            out[k + "_turn"] = float(dlt.abs().sum() / 2)
            grown = w * (1 + hr[ids])
            prev_w[k] = grown / grown.sum()
        res.append(out)
    return pd.DataFrame(res)


def stats(bt, per_year):
    bt = bt.copy()
    bt["date"] = pd.to_datetime(bt["date"])
    bt["ex"] = bt["long"] - bt["bench"]
    q = np.vstack(bt["q"].values)
    bt["ls"] = q[:, 4] - q[:, 0]
    dev, hold = bt[bt["date"] <= DEV_END], bt[bt["date"] > DEV_END]

    def cagr(x):
        return float((1 + x).prod() ** (per_year / len(x)) - 1) if len(x) else None

    def mdd(x):
        eq = (1 + x).cumprod()
        return float((eq / eq.cummax() - 1).min()) if len(x) else None

    t_ls = dev["ls"].mean() / (dev["ls"].std(ddof=1) / np.sqrt(len(dev)))
    yrs = dev.groupby(dev["date"].dt.year)["ex"].sum()
    p = r12.block_boot_p(dev["ex"].values, block=max(1, round(3 * per_year / 12)))
    o = {"periods_dev": int(len(dev)), "periods_hold": int(len(hold)), "avg_universe": round(float(bt["n"].mean()), 1),
         "dev_excess_pct_per_period": round(dev["ex"].mean() * 100, 3), "dev_p_boot": round(p, 4), "dev_ls_t": round(float(t_ls), 2),
         "dev_quintiles_pct": [round(float(v) * 100, 3) for v in q[bt["date"] <= DEV_END].mean(axis=0)],
         "dev_years_positive": f"{int((yrs > 0).sum())}/{len(yrs)}",
         "dev_cagr_long": round(cagr(dev["long"]) * 100, 2), "dev_cagr_bench": round(cagr(dev["bench"]) * 100, 2),
         "dev_cagr_0050": round(cagr(dev["etf"]) * 100, 2),
         "dev_mdd_long": round(mdd(dev["long"]) * 100, 1), "dev_mdd_0050": round(mdd(dev["etf"]) * 100, 1),
         "dev_turnover": round(float(dev["long_turn"].mean()), 2),
         "hold_excess_pct_per_period": round(hold["ex"].mean() * 100, 3) if len(hold) else None,
         "hold_periods_positive": f"{int((hold['ex'] > 0).sum())}/{len(hold)}" if len(hold) else None,
         "hold_cagr_long": round(cagr(hold["long"]) * 100, 2) if len(hold) else None,
         "hold_cagr_0050": round(cagr(hold["etf"]) * 100, 2) if len(hold) else None}
    o["checks"] = {"1_excess_p_lt_0.05": bool(dev["ex"].mean() > 0 and p < 0.05), "2_ls_t_ge_2": bool(t_ls >= 2),
                   "3_years_ge_8": int((yrs > 0).sum()) >= 8, "4_beats_0050": bool(cagr(dev["long"]) > cagr(dev["etf"]))}
    o["pass"] = all(o["checks"].values())
    return o


def main():
    u = r12.universe()
    R, C, M = r12.build_panels(u)
    print(f"價格面板：{R.shape[1]} 檔、{R.shape[0]} 天", flush=True)
    raw = R.copy()
    bad = R.abs() > LIMIT
    nbad = int(bad.sum().sum())
    print(f"單日漲跌超過 {LIMIT:.0%}（多半是減資、分割）：{nbad} 筆、{int(bad.any().sum())} 檔", flush=True)
    R = R.where(~bad, 0.0)
    fdates = r12.formation_dates(R.index[R.index >= "2012-01-01"])
    sur = r12.sur_signal(u, fdates)
    etf_r = etf_returns(R.index)
    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "stocks": int(R.shape[1]), "first": str(R.index[0].date()),
           "last": str(R.index[-1].date()), "runs": {}}
    out["limit_moves_zeroed"] = nbad
    cases = [("大型股（主要）", {"univ": "large"}, 12),
             ("小型股（對照）", {"univ": "small"}, 12),
             ("大型股・成本加倍", {"univ": "large", "cost_mult": 2.0}, 12),
             ("大型股・每 3 個月換一次", {"univ": "large", "every": 3}, 4),
             ("大型股・緩衝（前四成不賣）", {"univ": "large", "buffer": True}, 12),
             ("大型股・下市再扣 30%", {"univ": "large", "delist_pen": 0.3}, 12),
             ("小型股・下市再扣 30%", {"univ": "small", "delist_pen": 0.3}, 12),
             ("全市場・下市再扣 30%", {"univ": "all", "delist_pen": 0.3}, 12)]
    cases.append(("大型股・沒修正減資分割（原始，對照）", {"univ": "large", "_raw": True}, 12))
    cases.append(("全市場・沒修正減資分割（第 12 輪原樣）", {"univ": "all", "_raw": True}, 12))
    for name, kw, py in cases:
        try:
            kw = dict(kw)
            RR = raw if kw.pop("_raw", False) else R
            o = stats(run_bt(sur, RR, C, M, fdates, etf_r, **kw), py)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            o = {"error": type(e).__name__}
        out["runs"][name] = o
        print(name, json.dumps(o, ensure_ascii=False), flush=True)
    os.makedirs("research/r13", exist_ok=True)
    json.dump(out, open("research/r13/results.json", "w"), ensure_ascii=False, indent=1)
    print("RESULTS_DONE", flush=True)


if __name__ == "__main__":
    main()
