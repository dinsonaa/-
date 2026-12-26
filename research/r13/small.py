"""第 13 輪之三：5 萬元＋每月 3,000 元、零股、少數幾檔的月營收意外版本。規則見 PREREG_small.md。"""
import json, os, sys, time
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
import run as r12  # noqa: E402  (r12/run.py)
import importlib.util  # noqa: E402
_s = importlib.util.spec_from_file_location("r13", os.path.join(os.path.dirname(__file__), "run.py"))
r13 = importlib.util.module_from_spec(_s); _s.loader.exec_module(r13)

FEE, FEE_MIN, TAX, SLIP = 0.001425 * 0.28, 1.0, 0.003, 0.001
START_CASH, MONTHLY = 50000.0, 3000.0


def fee(x):
    return max(FEE_MIN, x * FEE) if x > 0 else 0.0


def prep(R, C, M, signal, fdates, top_n=200):
    """每個換股日：進場日、下個進場日、選股池裡的訊號排序、各股這段的報酬。"""
    idx = R.index
    pos = {d: i for i, d in enumerate(idx)}
    steps = []
    for j in range(len(fdates) - 1):
        fd, nfd = fdates[j], fdates[j + 1]
        i0, i1 = pos[fd], pos[nfd]
        if i1 + 1 >= len(idx):
            break
        ent, ext = idx[i0 + 1], idx[i1 + 1]
        hist = C.iloc[max(0, i0 - 249): i0 + 1]
        liq = M.iloc[max(0, i0 - 19): i0 + 1].mean()
        ok = (liq >= 1e7) & (C.iloc[i0] >= 10) & (hist.notna().sum() >= 240)
        elig = ok[ok].index
        big = liq[elig].sort_values(ascending=False).index[:top_n]
        sig = signal.loc[fd].reindex(big).dropna().sort_values(ascending=False)
        if len(sig) < 50:
            steps.append(None)
            continue
        steps.append({"ent": ent, "rank": list(sig.index), "px": C.loc[ent],
                      "hr": (1 + R.iloc[pos[ent] + 1: pos[ext] + 1].fillna(0)).prod() - 1})
    return steps


def simulate(steps, etf_r_by_step, n=5, every=1, rng=None, start=0, length=None, diag=None):
    hold, cash, e_val = {}, 0.0, 0.0
    end = len(steps) if length is None else min(len(steps), start + length)
    k = 0
    for j in range(start, end):
        st = steps[j]
        if st is None:
            continue
        cash += START_CASH if k == 0 else MONTHLY
        e_add = START_CASH if k == 0 else MONTHLY
        e_val += e_add - fee(e_add) - e_add * SLIP
        if k % every == 0:
            if rng is None:
                picks = st["rank"][:n]
            else:
                top = st["rank"][: max(n, len(st["rank"]) // 5)]
                picks = list(rng.choice(top, n, replace=False))
            for s in [s for s in hold if s not in picks]:
                v = hold.pop(s)
                cash += v * (1 - SLIP - TAX) - fee(v)
            new = [s for s in picks if s not in hold]
            targets = new if new else ([min(hold, key=hold.get)] if hold else [])
            if targets:
                each = cash / len(targets)
                for s in targets:
                    p = float(st["px"].get(s, np.nan))
                    if not p > 0:
                        continue
                    sh = int(each / (p * (1 + SLIP) * (1 + FEE)))
                    while sh > 0 and sh * p * (1 + SLIP) + fee(sh * p) > each:
                        sh -= 1
                    if sh <= 0:
                        continue
                    cash -= sh * p * (1 + SLIP) + fee(sh * p)
                    hold[s] = hold.get(s, 0.0) + sh * p
        v0 = sum(hold.values()) + cash
        if diag is not None:
            diag.setdefault("gain", {})
            for s in hold:
                diag["gain"][s] = diag["gain"].get(s, 0.0) + hold[s] * float(st["hr"].get(s, 0.0))
            diag.setdefault("names", []).append(len([x for x in hold]))
        for s in hold:
            hold[s] *= 1 + float(st["hr"].get(s, 0.0))
        if diag is not None and v0 > 0:
            diag.setdefault("ret", []).append((str(st["ent"].date()), (sum(hold.values()) + cash) / v0 - 1, etf_r_by_step[j]))
        e_val *= 1 + etf_r_by_step[j]
        k += 1
    final = sum(hold.values()) + cash
    return {"final": final, "etf": e_val, "put": START_CASH + MONTHLY * (k - 1), "months": k}


def max_under(r):
    w = (1 + r).cumprod(); peak, n, best = 0.0, 0, 0
    for x in w:
        if x >= peak:
            peak, n = x, 0
        else:
            n += 1; best = max(best, n)
    return best


def main():
    u = r12.universe()
    R, C, M = r12.build_panels(u)
    R = R.where(~(R.abs() > r13.LIMIT), 0.0)
    fdates = r12.formation_dates(R.index[R.index >= "2012-01-01"])
    sur = r12.sur_signal(u, fdates)
    etf_r = r13.etf_returns(R.index)
    steps = prep(R, C, M, sur, fdates)
    pos = {d: i for i, d in enumerate(R.index)}
    er = []
    for j, st in enumerate(steps):
        if st is None:
            er.append(0.0); continue
        nxt = next((s for s in steps[j + 1:] if s is not None), None)
        a = pos[st["ent"]]
        b = pos[nxt["ent"]] if nxt else len(R.index) - 1
        er.append(float((1 + etf_r.iloc[a + 1: b + 1]).prod() - 1))
    dates = [str(s["ent"].date()) if s else None for s in steps]
    dev_len = sum(1 for d in dates if d and d <= r13.DEV_END)
    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "dev_months": dev_len, "versions": {}}
    vers = [("前 5 名・每月換", 5, 1), ("前 5 名・每 3 個月換", 5, 3), ("前 10 名・每月換", 10, 1)]
    for name, n, ev in vers:
        dev = simulate(steps, er, n, ev, length=dev_len)
        hold = simulate(steps, er, n, ev, start=dev_len)
        roll = [simulate(steps, er, n, ev, start=s, length=60) for s in range(0, dev_len - 60 + 1)]
        ratio = [x["final"] / x["etf"] for x in roll]
        out["versions"][name] = {
            "dev_final": round(dev["final"]), "dev_0050": round(dev["etf"]), "dev_put": dev["put"],
            "roll5_starts": len(roll), "roll5_beats_0050_pct": round(100 * float(np.mean([r > 1 for r in ratio])), 1),
            "roll5_median_vs_0050_pct": round(100 * (float(np.median(ratio)) - 1), 1),
            "roll5_worst_vs_0050_pct": round(100 * (min(ratio) - 1), 1),
            "roll5_best_vs_0050_pct": round(100 * (max(ratio) - 1), 1),
            "roll5_worst_final": round(min(x["final"] for x in roll)),
            "hold_final": round(hold["final"]), "hold_0050": round(hold["etf"]), "hold_put": hold["put"]}
        print(name, json.dumps(out["versions"][name], ensure_ascii=False), flush=True)
    dg = {}
    simulate(steps, er, 5, 1, diag=dg)
    rs = pd.DataFrame(dg["ret"], columns=["d", "p", "e"]); rs["y"] = rs["d"].str[:4]
    yr = rs.groupby("y").apply(lambda g: [round(100 * ((1 + g["p"]).prod() - 1), 1), round(100 * ((1 + g["e"]).prod() - 1), 1)])
    tot = sum(v for v in dg["gain"].values() if v > 0)
    top = sorted(dg["gain"].items(), key=lambda kv: -kv[1])[:5]
    out["diag_top5_monthly"] = {"per_year_pct_strategy_vs_0050": {k: v for k, v in yr.items()},
                                "cagr_time_weighted_pct": round(100 * (float((1 + rs["p"]).prod()) ** (12 / len(rs)) - 1), 1),
                                "share_of_gains_from_top5_stocks_pct": round(100 * sum(v for _, v in top) / tot, 1) if tot else None,
                                "top5_stocks_gain_ntd": [[k, round(v)] for k, v in top],
                                "months": len(rs), "worst_month_pct": round(100 * float(rs["p"].min()), 1),
                                "max_drawdown_pct": round(100 * float(((1 + rs["p"]).cumprod() / (1 + rs["p"]).cumprod().cummax() - 1).min()), 1),
                                "max_drawdown_0050_pct": round(100 * float(((1 + rs["e"]).cumprod() / (1 + rs["e"]).cumprod().cummax() - 1).min()), 1),
                                "months_below_peak_max": int(max_under(rs["p"]))}
    print("診斷", json.dumps(out["diag_top5_monthly"], ensure_ascii=False), flush=True)
    rng = np.random.default_rng(13)
    draws = [simulate(steps, er, 5, 1, rng=rng, length=dev_len) for _ in range(300)]
    f = np.array([d["final"] for d in draws]); e = draws[0]["etf"]
    out["random5"] = {"draws": 300, "dev_0050": round(e), "p10": round(float(np.percentile(f, 10))),
                      "median": round(float(np.median(f))), "p90": round(float(np.percentile(f, 90))),
                      "worst": round(float(f.min())), "best": round(float(f.max())),
                      "beats_0050_pct": round(100 * float((f > e).mean()), 1)}
    print("隨機 5 檔", json.dumps(out["random5"], ensure_ascii=False), flush=True)
    v1 = out["versions"]["前 5 名・每月換"]
    out["checks"] = {"1_dev_beats_0050": v1["dev_final"] > v1["dev_0050"],
                     "2_random_75pct": out["random5"]["beats_0050_pct"] >= 75,
                     "3_roll5_majority": v1["roll5_beats_0050_pct"] > 50}
    out["pass"] = all(out["checks"].values())
    json.dump(out, open("research/r13/small.json", "w"), ensure_ascii=False, indent=1)
    print("SMALL_DONE", out["checks"], flush=True)


if __name__ == "__main__":
    main()
