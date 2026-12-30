"""第 19 輪：月營收晚公布的敏感度測試（見 PREREG.md）。結果（只有統計）寫到 research/r19/late.json。"""
import json, os, sys, time
import numpy as np
import pandas as pd

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
os.environ.setdefault("R12_GAP", "12")
import run as r12  # noqa: E402
import importlib.util  # noqa: E402


def _load(name, path):
    s = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
    return m


r14 = _load("r14", os.path.join(HERE, "..", "r14", "run.py"))
tv = _load("tv", os.path.join(HERE, "..", "r14", "turnover.py"))
bk, sm, r13 = r14.bk, r14.sm, r14.r13
DEV_END = r13.DEV_END
SEEDS = 200


def holiday_month(fd, idx_set):
    """這個決定日所在月份的 10 日不是交易日（期限順延到決定日當天）。"""
    return pd.Timestamp(fd.year, fd.month, 10) not in idx_set


def fdates_b(idx):
    """B：10 日是交易日 → 10 日後第一個交易日（不變）；10 日不是交易日 → 順延期限（10 日後第一個交易日）的下一個交易日。"""
    out = []
    for _, g in pd.Series(idx, index=idx).groupby([idx.year, idx.month]):
        after = g[g.dt.day >= 10]
        if len(after) < 2:
            continue
        d0 = after.iloc[0]
        if d0.day == 10:                       # 10 日是交易日：期限當天，決定日是下一個交易日
            out.append(after.iloc[1])
        else:                                  # 10 日假日：期限順延到 d0，決定日改成再下一個交易日
            out.append(after.iloc[1])
    return pd.DatetimeIndex(out)


def drop(steps, fn):
    return [None if s is None else {**s, "rank": fn(j, s["rank"])} for j, s in enumerate(steps)]


def run_both(steps, er, dev_len):
    a = r14.sim_path(steps, er, length=dev_len)
    b = r14.sim_path(steps, er)
    c = tv.sim_keep(steps, er, 40, length=dev_len)
    d = tv.sim_keep(steps, er, 40)
    return {"five_dev": bk.cagr(x[1] for x in a["ret"]), "five_all": bk.cagr(x[1] for x in b["ret"]),
            "keep40_dev": bk.cagr(x[1] for x in c["ret"]), "keep40_all": bk.cagr(x[1] for x in d["ret"]),
            "etf_dev": bk.cagr(x[2] for x in a["ret"]), "etf_all": bk.cagr(x[2] for x in b["ret"])}


def dist(vals):
    v = np.array(vals, float)
    return {"median": round(float(np.median(v)), 2), "p5": round(float(np.percentile(v, 5)), 2),
            "p95": round(float(np.percentile(v, 95)), 2)}


def missing_revenue(u, R, C, M, sig, fd):
    """每月前 200 大（流動性）裡沒有營收訊號的股票：是不是多半是之後下市的。"""
    idx = R.index
    pos = {d: i for i, d in enumerate(idx)}
    last_day = C.apply(lambda s: s.last_valid_index())
    rows, ids = [], set()
    for f in fd:
        i0 = pos[f]
        hist = C.iloc[max(0, i0 - 249): i0 + 1]
        liq = M.iloc[max(0, i0 - 19): i0 + 1].mean()
        ok = (liq >= 1e7) & (C.iloc[i0] >= 10) & (hist.notna().sum() >= 240)
        big = liq[ok[ok].index].sort_values(ascending=False).index[:200]
        miss = [s for s in big if pd.isna(sig.loc[f].get(s, np.nan))]
        norev = [s for s in miss if not r12.load("rev", s)]
        ids.update(norev)
        rows.append((f.year, len(big), len(miss), len(norev)))
    df = pd.DataFrame(rows, columns=["y", "n", "miss", "norev"]).groupby("y").sum()
    delisted = [s for s in ids if last_day.get(s) is not None and last_day[s] < idx[-1] - pd.Timedelta(days=30)]
    return {"by_year": {str(y): {"top200_slots": int(r.n), "no_signal": int(r.miss), "no_revenue_file": int(r.norev)}
                        for y, r in df.iterrows()},
            "ids_without_revenue": len(ids), "of_which_delisted": len(delisted)}, sorted(ids)


def main():
    out = {"made": time.strftime("%Y-%m-%d %H:%M")}
    u = r12.universe()
    R, C, M = r12.build_panels(u)
    R = R.where(~(R.abs() > r13.LIMIT), 0.0)
    etf_r = r13.etf_returns(R.index)
    idx = R.index[R.index >= "2012-01-01"]
    idx_set = set(R.index)
    fd = bk.fdates_after(idx, 10)
    sig = r12.sur_signal(u, fd)
    steps = bk.prep2(R, C, M, sig, fd)
    er = bk.er_for(steps, R, etf_r)
    dev_len = sum(1 for s in steps if s is not None and str(s["ent"].date()) <= DEV_END)
    hol = [holiday_month(f, idx_set) for f in fd[:len(steps)]]
    out["months"] = {"all": sum(s is not None for s in steps), "holiday_10th": int(sum(h for h, s in zip(hol, steps) if s))}
    out["base"] = run_both(steps, er, dev_len)
    print("原本", out["base"], flush=True)

    # B：10 日假日的月份延後一天決定
    fdb = fdates_b(idx)
    stb = bk.prep2(R, C, M, r12.sur_signal(u, fdb), fdb)
    erb = bk.er_for(stb, R, etf_r)
    dlb = sum(1 for s in stb if s is not None and str(s["ent"].date()) <= DEV_END)
    out["B_shift_holiday_months"] = run_both(stb, erb, dlb)
    out["B_changed_months"] = int(sum(1 for a, b in zip(fd, fdb) if a != b))
    print("B", out["B_shift_holiday_months"], flush=True)

    # A、C1：隨機晚到
    for name, p_hol, p_oth, picks_only in (("A_random", 0.13, 0.036, False), ("C1_picks_3x", 0.39, 0.11, True)):
        res = {k: [] for k in ("five_dev", "five_all", "keep40_dev", "keep40_all")}
        for seed in range(SEEDS):
            rng = np.random.default_rng(1900 + seed)

            def fn(j, rank, rng=rng):
                p = p_hol if hol[j] else p_oth
                if picks_only:   # 只在排名前 45（5 檔和前 40 名續抱會用到的）裡面晚到，但機率是 3 倍
                    head = [s for s in rank[:45] if rng.random() >= p]
                    return head + rank[45:]
                return [s for s in rank if rng.random() >= p]
            r = run_both(drop(steps, fn), er, dev_len)
            for k in res:
                res[k].append(r[k])
        out[name] = {k: dist(v) for k, v in res.items()}
        print(name, out[name], flush=True)

    # C2：假日月份前 5 名全部晚到，其他月份第 1 名晚到
    c2 = drop(steps, lambda j, rank: rank[5:] if hol[j] else rank[1:])
    out["C2_worst"] = run_both(c2, er, dev_len)
    print("C2", out["C2_worst"], flush=True)

    # 下市公司的月營收（FinMind 12/28 才補）：補抓後重跑
    miss, ids = missing_revenue(u, R, C, M, sig, fd)
    out["missing_revenue_before"] = miss
    print("沒有營收", miss, flush=True)
    fetched, nonempty = 0, 0
    for sid in ids[:250]:
        try:
            v = r12.fm("TaiwanStockMonthRevenue", data_id=sid, start_date=r12.START, end_date=r12.END)
        except Exception as e:  # noqa: BLE001
            print("補抓停止", type(e).__name__, flush=True)
            break
        fetched += 1
        if v:
            nonempty += 1
            r12.save("rev", sid, v)
    out["refetch"] = {"tried": fetched, "got_revenue": nonempty, "wanted": len(ids)}
    if nonempty:
        sig2 = r12.sur_signal(u, fd)
        st2 = bk.prep2(R, C, M, sig2, fd)
        out["after_refetch"] = run_both(st2, er, dev_len)
        out["missing_revenue_after"], _ = missing_revenue(u, R, C, M, sig2, fd)
        print("補資料後", out["after_refetch"], flush=True)

    b = out["base"]
    out["checks"] = {
        "1_B_drop_ge_3pp": b["five_dev"] - out["B_shift_holiday_months"]["five_dev"] >= 3,
        "2_A_median_drop_ge_3pp": b["five_dev"] - out["A_random"]["five_dev"]["median"] >= 3,
        "3_C2_below_0050": out["C2_worst"]["five_dev"] < b["etf_dev"],
        "4_refetch_drop_ge_3pp": bool(out.get("after_refetch")) and b["five_dev"] - out["after_refetch"]["five_dev"] >= 3,
    }
    out["problem"] = any(out["checks"].values())
    json.dump(out, open(os.path.join(HERE, "late.json"), "w"), ensure_ascii=False, indent=1)
    print("DONE", json.dumps(out["checks"]), flush=True)


if __name__ == "__main__":
    main()
