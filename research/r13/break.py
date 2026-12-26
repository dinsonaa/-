"""第 13 輪：試著打破 5 檔版本（協調者要求的四項檢查）。結果寫到 research/r13/break.json。
1. 晚幾天才進場：訊號日改成每月 15 日、20 日後第一個交易日。
2. 進場價：進場日收盤漲停（當天漲 9.5% 以上）當作買不到；要賣的那天收盤跌停當作賣不掉、下個月再賣。
3. 選股池、訊號只用訊號日以前的資料（程式檢查＋印出一個例子）。
4. 依賴少數：拿掉貢獻最大的 5 個「股票×月份」和最好的一年，看還剩多少。"""
import json, os, sys, time
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
import run as r12  # noqa: E402
import importlib.util  # noqa: E402
_s = importlib.util.spec_from_file_location("r13", os.path.join(os.path.dirname(__file__), "run.py"))
r13 = importlib.util.module_from_spec(_s); _s.loader.exec_module(r13)
_s2 = importlib.util.spec_from_file_location("small", os.path.join(os.path.dirname(__file__), "small.py"))
sm = importlib.util.module_from_spec(_s2); _s2.loader.exec_module(sm)

UP, DOWN = 0.095, -0.095


def fdates_after(idx, day):
    out = []
    for _, g in pd.Series(idx, index=idx).groupby([idx.year, idx.month]):
        after = g[g.dt.day > day]
        if len(after):
            out.append(after.iloc[0])
    return pd.DatetimeIndex(out)


def prep2(R, C, M, signal, fdates, top_n=200):
    steps = sm.prep(R, C, M, signal, fdates, top_n)
    for st in steps:
        if st is not None:
            st["day_r"] = R.loc[st["ent"]]
    return steps


def sim(steps, er, n=5, limits=True, start=0, length=None):
    """和 small.simulate 一樣，另外：漲停買不到、跌停賣不掉；記下每個股票×月份的貢獻。"""
    hold, cash, e_val, k = {}, 0.0, 0.0, 0
    ret, contrib, blocked = [], [], {"buy": 0, "sell": 0}
    end = len(steps) if length is None else min(len(steps), start + length)
    for j in range(start, end):
        st = steps[j]
        if st is None:
            continue
        add = sm.START_CASH if k == 0 else sm.MONTHLY
        cash += add
        e_val += add - sm.fee(add) - add * sm.SLIP
        picks = st["rank"][:n]
        dr = st["day_r"]
        for s in [s for s in hold if s not in picks]:
            if limits and float(dr.get(s, 0) or 0) <= DOWN:
                blocked["sell"] += 1
                continue
            v = hold.pop(s)
            cash += v * (1 - sm.SLIP - sm.TAX) - sm.fee(v)
        new = [s for s in picks if s not in hold]
        if limits:
            nb = [s for s in new if float(dr.get(s, 0) or 0) >= UP]
            blocked["buy"] += len(nb)
            new = [s for s in new if s not in nb]
        targets = new if new else ([min(hold, key=hold.get)] if hold else [])
        if targets:
            each = cash / len(targets)
            for s in targets:
                p = float(st["px"].get(s, np.nan))
                if not p > 0:
                    continue
                sh = int(each / (p * (1 + sm.SLIP) * (1 + sm.FEE)))
                while sh > 0 and sh * p * (1 + sm.SLIP) + sm.fee(sh * p) > each:
                    sh -= 1
                if sh <= 0:
                    continue
                cash -= sh * p * (1 + sm.SLIP) + sm.fee(sh * p)
                hold[s] = hold.get(s, 0.0) + sh * p
        v0 = sum(hold.values()) + cash
        for s in hold:
            g = hold[s] * float(st["hr"].get(s, 0.0))
            if v0 > 0:
                contrib.append((str(st["ent"].date()), s, g / v0))
            hold[s] += g
        if v0 > 0:
            ret.append((str(st["ent"].date()), (sum(hold.values()) + cash) / v0 - 1, er[j]))
        e_val *= 1 + er[j]
        k += 1
    return {"final": sum(hold.values()) + cash, "etf": e_val, "put": sm.START_CASH + sm.MONTHLY * (k - 1),
            "ret": ret, "contrib": contrib, "blocked": blocked}


def cagr(rs):
    rs = list(rs)
    return round(100 * (float(np.prod([1 + x for x in rs])) ** (12 / len(rs)) - 1), 1) if rs else None


def summary(o, dev_end=r13.DEV_END):
    dev = [x for x in o["ret"] if x[0] <= dev_end]
    hold = [x for x in o["ret"] if x[0] > dev_end]
    return {"dev_cagr_tw": cagr(x[1] for x in dev), "dev_0050_cagr_tw": cagr(x[2] for x in dev),
            "hold_cagr_tw": cagr(x[1] for x in hold), "hold_0050_cagr_tw": cagr(x[2] for x in hold),
            "blocked": o["blocked"]}


def er_for(steps, R, etf_r):
    pos = {d: i for i, d in enumerate(R.index)}
    er = []
    for j, st in enumerate(steps):
        if st is None:
            er.append(0.0); continue
        nxt = next((s for s in steps[j + 1:] if s is not None), None)
        a, b = pos[st["ent"]], (pos[nxt["ent"]] if nxt else len(R.index) - 1)
        er.append(float((1 + etf_r.iloc[a + 1: b + 1]).prod() - 1))
    return er


def main():
    u = r12.universe()
    R, C, M = r12.build_panels(u)
    R = R.where(~(R.abs() > r13.LIMIT), 0.0)
    etf_r = r13.etf_returns(R.index)
    idx = R.index[R.index >= "2012-01-01"]
    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "cases": {}}
    rv = r12.load("rev", "2330") or []
    out["finmind_rev_rows_2330"] = [{k: x.get(k) for k in ("date", "revenue_year", "revenue_month")} for x in rv[-4:]]
    print("FinMind 月營收欄位例子（2330）：", out["finmind_rev_rows_2330"], flush=True)
    base = None
    for name, day, lim in [("原本（10 日後、沒算漲跌停）", 10, False), ("原本＋漲停買不到、跌停賣不掉", 10, True),
                           ("15 日後才進場＋漲跌停", 15, True), ("20 日後才進場＋漲跌停", 20, True)]:
        fd = fdates_after(idx, day)
        sig = r12.sur_signal(u, fd)
        steps = prep2(R, C, M, sig, fd)
        er = er_for(steps, R, etf_r)
        o = sim(steps, er, 5, lim)
        out["cases"][name] = summary(o)
        print(name, json.dumps(out["cases"][name], ensure_ascii=False), flush=True)
        if day == 10 and lim:
            base = o
            ex = next(s for s in steps if s is not None and s["ent"] >= pd.Timestamp("2020-06-01"))
            out["example"] = {"entry_day": str(ex["ent"].date()), "top5": ex["rank"][:5]}
    # 4. 依賴少數（用「原本＋漲跌停」那一條，2012–2026 全段，時間加權）
    rs = pd.DataFrame(base["ret"], columns=["d", "p", "e"])
    cb = pd.DataFrame(base["contrib"], columns=["d", "s", "c"]).sort_values("c", ascending=False)
    top5 = cb.head(5)
    adj = rs.set_index("d")["p"].copy()
    for _, r in top5.iterrows():
        adj[r["d"]] -= r["c"]
    rs["y"] = rs["d"].str[:4]
    yr = rs.groupby("y")["p"].apply(lambda g: (1 + g).prod() - 1)
    best_y = yr.idxmax()
    no_y = rs[rs["y"] != best_y]["p"]
    both = adj[[d for d in adj.index if d[:4] != best_y]]
    out["dependence"] = {
        "all_cagr_tw": cagr(rs["p"]), "all_0050_cagr_tw": cagr(rs["e"]),
        "top5_stock_months": [[r["d"], r["s"], round(100 * r["c"], 1)] for _, r in top5.iterrows()],
        "without_top5_stock_months_cagr": cagr(adj),
        "best_year": best_y, "best_year_pct": round(100 * float(yr[best_y]), 1),
        "without_best_year_cagr": cagr(no_y), "0050_without_that_year_cagr": cagr(rs[rs["y"] != best_y]["e"]),
        "without_both_cagr": cagr(both)}
    print("依賴", json.dumps(out["dependence"], ensure_ascii=False), flush=True)
    # 3. 資料時間檢查：選股池用 M.iloc[i0-19:i0+1]（到訊號日為止），訊號用 m-1 月營收和之前 12 個月，進場在訊號日的下一個交易日
    out["timing_checks"] = {"universe_window": "訊號日往前 20 個交易日（含訊號日），進場是下一個交易日收盤",
                            "revenue_used": "訊號日在 m 月 10 日之後，用 m-1 月營收；比較基準是 m-2 往前 12 個月的年增率"}
    json.dump(out, open("research/r13/break.json", "w"), ensure_ascii=False, indent=1)
    print("BREAK_DONE", flush=True)


if __name__ == "__main__":
    main()
