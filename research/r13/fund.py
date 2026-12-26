"""第 13 輪之四：投資大師方法（PREREG_investors.md）。
先從 FinMind 抓財報（損益表、資產負債表），存在 Actions 快取，不進 repo；抓完才分析。
只抓「2012 年以後曾經是成交金額前 200 大」的股票（含下市），剛好涵蓋每月前 200 大的選股池。"""
import json, os, sys, time
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "r12"))
import run as r12  # noqa: E402
import importlib.util  # noqa: E402
_s = importlib.util.spec_from_file_location("r13", os.path.join(os.path.dirname(__file__), "run.py"))
r13 = importlib.util.module_from_spec(_s); _s.loader.exec_module(r13)

FDATA = os.environ.get("FUND_DATA", "funddata")
DS = [("inc", "TaiwanStockFinancialStatements"), ("bal", "TaiwanStockBalanceSheet")]
KEEP_INC = {"Revenue", "GrossProfit", "OperatingIncome", "IncomeAfterTaxes", "IncomeFromContinuingOperations"}


def fpath(kind, sid):
    return os.path.join(FDATA, kind, f"{sid}.json.gz")


def fsave(kind, sid, rows):
    import gzip
    os.makedirs(os.path.join(FDATA, kind), exist_ok=True)
    with gzip.open(fpath(kind, sid), "wt", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)


def fload(kind, sid):
    import gzip
    p = fpath(kind, sid)
    if not os.path.exists(p):
        return None
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def candidates(u, R, C, M):
    p = os.path.join(FDATA, "candidates200.json")
    if os.path.exists(p):
        return json.load(open(p))
    fdates = r12.formation_dates(R.index[R.index >= "2012-01-01"])
    pos = {d: i for i, d in enumerate(R.index)}
    fin = {s for s, v in u["ids"].items() if "金融" in str(v.get("industry", ""))}
    ever = set()
    for fd in fdates:
        i0 = pos[fd]
        liq = M.iloc[max(0, i0 - 19): i0 + 1].mean()
        ok = (liq >= 1e7) & (C.iloc[i0] >= 10)
        ever |= set(liq[ok[ok].index].sort_values(ascending=False).index[:200])   # 選股池就是每月前 200 大
    out = sorted(ever - fin)
    os.makedirs(FDATA, exist_ok=True)
    json.dump(out, open(p, "w"))
    return out


def download(ids):
    todo = [(k, ds, s) for k, ds in DS for s in ids if not os.path.exists(fpath(k, s))]
    print(f"財報要抓的股票 {len(ids)} 檔，還要抓 {len(todo)} 次（約每小時 290 次）", flush=True)
    n = 0
    for k, ds, s in todo:
        if time.time() > r12.STOP_AT:
            print("到了截止時間，停止抓取，不再排下一次", flush=True)
            open("fund_status.txt", "w").write("stopped")
            return False
        if time.time() - r12.T0 > r12.TIME_BUDGET:
            print(f"這次時間到，抓了 {n} 次，剩 {len(todo) - n} 次", flush=True)
            open("fund_status.txt", "w").write("more")
            return False
        try:
            rows = r12.fm(ds, data_id=s, start_date="2009-01-01", end_date=r12.END)
        except RuntimeError:
            print(f"FinMind 一直到上限，這次先停，抓了 {n} 次，下一次接著抓", flush=True)
            open("fund_status.txt", "w").write("more")
            return False
        if n == 0:
            print(f"  {ds} 的項目名稱：{sorted({x.get('type') for x in rows})[:80]}", flush=True)
        if k == "inc":
            rows = [x for x in rows if x.get("type") in KEEP_INC]
        fsave(k, s, [{"date": x.get("date"), "type": x.get("type"), "value": x.get("value")} for x in rows])
        n += 1
        if n % 200 == 0:
            print(f"  已抓 {n}/{len(todo)}", flush=True)
    open("fund_status.txt", "w").write("done")
    return True


def avail_date(q_end):
    q = pd.Timestamp(q_end)
    if q.month == 3:
        return pd.Timestamp(q.year, 5, 16)
    if q.month == 6:
        return pd.Timestamp(q.year, 8, 15)
    if q.month == 9:
        return pd.Timestamp(q.year, 11, 15)
    return pd.Timestamp(q.year + 1, 4, 1)


def pick(tbl, names):
    """依序取第一個有值的欄位（舊年度和新年度的項目名稱可能不同，逐列補）。"""
    out = None
    for n in names:
        if n in tbl.columns:
            out = tbl[n] if out is None else out.combine_first(tbl[n])
    return out


def fund_table(sid):
    inc, bal = fload("inc", sid), fload("bal", sid)
    if not inc or not bal:
        return None
    ti = pd.DataFrame(inc).pivot_table(index="date", columns="type", values="value", aggfunc="last")
    tb = pd.DataFrame(bal).pivot_table(index="date", columns="type", values="value", aggfunc="last")
    ti.index = pd.to_datetime(ti.index); tb.index = pd.to_datetime(tb.index)
    ttm = ti.sort_index().rolling(4, min_periods=4).sum()
    # 四季要連續：最早和最晚差 9 個月左右
    span = pd.Series(ti.index, index=ti.index).diff(3).dt.days
    ttm = ttm[(span >= 250) & (span <= 300)]
    t = pd.DataFrame(index=tb.index.union(ttm.index))
    # 已確認：FinMind 損益表是單季數字（含第四季；2330 2024 Q4 營收 8,684.6 億＝台積電公布的單季營收），四季相加＝近四季。
    # 資產負債表 2012 年第一季才開始有（2012/5/16 起可用），所以訊號從 2012 年 6 月左右才有。
    t["gp"] = pick(ttm, ["GrossProfit"])
    t["oi"] = pick(ttm, ["OperatingIncome"])
    t["assets"] = pick(tb, ["TotalAssets"])
    t["liab"] = pick(tb, ["Liabilities", "TotalLiabilities"])
    t["equity"] = pick(tb, ["EquityAttributableToOwnersOfParent", "Equity", "TotalEquity"])
    t["cash"] = pick(tb, ["CashAndCashEquivalents"])
    t["capital"] = pick(tb, ["OrdinaryShare", "CapitalStock", "Capital"])
    if t["liab"].isna().all() and t["assets"].notna().any() and t["equity"].notna().any():
        t["liab"] = t["assets"] - t["equity"]          # 沒有總負債欄位時，用總資產減權益
    t["avail"] = [avail_date(d) for d in t.index]
    return t.sort_index()


def signals(ids, C, fdates):
    bm, gp, mf_ey, mf_roc = {}, {}, {}, {}
    miss = 0
    for s in ids:
        t = fund_table(s)
        if t is None or s not in C.columns:
            miss += 1
            continue
        a, b, c, d = {}, {}, {}, {}
        for fd in fdates:
            ok = t[t["avail"] <= fd]
            if ok.empty:
                continue
            last = ok.iloc[-1]
            px = C[s].loc[:fd].dropna()
            if px.empty or not (last["capital"] > 0) or (fd - ok.index[-1]).days > 400:
                continue
            mcap = px.iloc[-1] * last["capital"] / 10
            if last["equity"] > 0:
                a[fd] = last["equity"] / mcap
            if last["assets"] > 0 and pd.notna(last["gp"]):
                b[fd] = last["gp"] / last["assets"]
            ev = mcap + (last["liab"] if pd.notna(last["liab"]) else 0) - (last["cash"] if pd.notna(last["cash"]) else 0)
            if ev > 0 and pd.notna(last["oi"]) and last["assets"] > 0:
                c[fd] = last["oi"] / ev
                d[fd] = last["oi"] / last["assets"]
        bm[s], gp[s], mf_ey[s], mf_roc[s] = a, b, c, d
    print(f"沒有財報的股票：{miss}", flush=True)
    df = lambda x: pd.DataFrame(x).reindex(fdates)  # noqa: E731
    ey, roc = df(mf_ey), df(mf_roc)
    mf = ey.rank(axis=1, pct=True) + roc.rank(axis=1, pct=True)
    return {"葛拉漢・便宜（淨值÷市值）": df(bm), "巴菲特・品質（毛利÷總資產）": df(gp), "葛林布雷・神奇公式": mf}


def analyze(u, ids, R, C, M):
    fdates = r12.formation_dates(R.index[R.index >= "2012-01-01"])
    etf_r = r13.etf_returns(R.index)
    sig = signals(ids, C, fdates)
    # 選股池：每月成交金額前 200 大（含金融一起排），金融股和沒有財報的沒有訊號，自動排除
    R2, C2, M2 = R, C, M
    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "stocks_with_statements": len(ids), "runs": {}}
    for name, s in sig.items():
        try:
            o = r13.stats(r13.run_bt(s, R2, C2, M2, fdates, etf_r, univ="large"), 12)
            ch = o.get("checks", {})
            o["checks_investors"] = {"1_boot": o["dev_p_boot"] < 0.05 / 3, "2_t3": o["dev_ls_t"] >= 3,
                                     "3_years": int(str(o["dev_years_positive"]).split("/")[0]) >= 8,
                                     "4_beats_0050": o["dev_cagr_long"] > o["dev_cagr_0050"]}
            o["pass_investors"] = all(o["checks_investors"].values()) and o["dev_excess_pct_per_period"] > 0
            o["coverage_median"] = int(s.notna().sum(axis=1).median())
            del ch
        except Exception as e:  # noqa: BLE001
            import traceback; traceback.print_exc()
            o = {"error": type(e).__name__}
        out["runs"][name] = o
        print(name, json.dumps(o, ensure_ascii=False), flush=True)
    json.dump(out, open("research/r13/investors.json", "w"), ensure_ascii=False, indent=1)
    print("INVESTORS_DONE", flush=True)


def main():
    u = r12.universe()
    R, C, M = r12.build_panels(u)
    R = R.where(~(R.abs() > r13.LIMIT), 0.0)
    ids = candidates(u, R, C, M)
    if download(ids):
        analyze(u, ids, R, C, M)


if __name__ == "__main__":
    main()
