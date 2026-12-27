"""第 14 輪：安慰劑、反向、舊訊號、零股滑價、0050 搭配比例、模擬交易要幾個月（見 PREREG.md）。
只用 Actions 快取裡第 12 輪的資料和 0050（FinMind 2 次）。結果寫到 research/r14/results.json。"""
import json, os, sys, time
import numpy as np
import pandas as pd

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
import run as r12  # noqa: E402
import importlib.util  # noqa: E402


def _load(name, path):
    s = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
    return m


sys.path.insert(0, os.path.join(HERE, "..", "r13"))
r13 = _load("r13", os.path.join(HERE, "..", "r13", "run.py"))
bk = _load("bk", os.path.join(HERE, "..", "r13", "break.py"))
sm = bk.sm
DEV_END = r13.DEV_END


def sim_path(steps, er, n=5, start=0, length=None, cash0=None, monthly=None):
    """和 break.sim 同一套（漲停買不到、跌停賣不掉），另外記每月底的市值（5 檔、0050）。"""
    c0 = sm.START_CASH if cash0 is None else cash0
    mo = sm.MONTHLY if monthly is None else monthly
    hold, cash, e_val, k = {}, 0.0, 0.0, 0
    ret, path = [], []
    end = len(steps) if length is None else min(len(steps), start + length)
    for j in range(start, end):
        st = steps[j]
        if st is None:
            continue
        add = c0 if k == 0 else mo
        cash += add
        e_val += add - sm.fee(add) - add * sm.SLIP
        picks = st["rank"][:n]
        dr = st["day_r"]
        for s in [s for s in hold if s not in picks]:
            if float(dr.get(s, 0) or 0) <= bk.DOWN:
                continue
            v = hold.pop(s)
            cash += v * (1 - sm.SLIP - sm.TAX) - sm.fee(v)
        new = [s for s in picks if s not in hold and float(dr.get(s, 0) or 0) < bk.UP]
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
            hold[s] *= 1 + float(st["hr"].get(s, 0.0))
        e_val *= 1 + er[j]
        if v0 > 0:
            ret.append((str(st["ent"].date()), (sum(hold.values()) + cash) / v0 - 1, er[j]))
        path.append((str(st["ent"].date()), sum(hold.values()) + cash, e_val))
        k += 1
    return {"final": sum(hold.values()) + cash, "etf": e_val, "ret": ret, "path": path}


def dev_cagr(o):
    return bk.cagr(x[1] for x in o["ret"] if x[0] <= DEV_END)


def mdd(vals):
    v = np.asarray(vals, float)
    return round(100 * float((v / np.maximum.accumulate(v) - 1).min()), 1)


def main():
    u = r12.universe()
    R, C, M = r12.build_panels(u)
    R = R.where(~(R.abs() > r13.LIMIT), 0.0)
    etf_r = r13.etf_returns(R.index)
    fd = bk.fdates_after(R.index[R.index >= "2012-01-01"], 10)
    sig = r12.sur_signal(u, fd)
    steps = bk.prep2(R, C, M, sig, fd)
    er = bk.er_for(steps, R, etf_r)
    dates = [str(s["ent"].date()) if s else None for s in steps]
    dev_len = sum(1 for d in dates if d and d <= DEV_END)
    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "dev_months": dev_len}

    # 一、安慰劑、反向、舊訊號（只看 2012–2023）
    real = dev_cagr(sim_path(steps, er, length=dev_len))
    rng = np.random.default_rng(14)
    plc = []
    for _ in range(500):
        sh = [None if s is None else {**s, "rank": list(rng.permutation(s["rank"]))} for s in steps]
        plc.append(dev_cagr(sim_path(sh, er, length=dev_len)))
    plc = np.array(plc)
    rev = [None if s is None else {**s, "rank": s["rank"][::-1]} for s in steps]
    rev_c = dev_cagr(sim_path(rev, er, length=dev_len))
    stale_steps = bk.prep2(R, C, M, sig.shift(12), fd)
    stale_c = dev_cagr(sim_path(stale_steps, er, length=dev_len))
    p95, p75, p50 = (float(np.percentile(plc, q)) for q in (95, 75, 50))
    out["placebo"] = {"real_cagr": real, "placebo_p5": round(float(np.percentile(plc, 5)), 1), "placebo_median": round(p50, 1),
                      "placebo_p75": round(p75, 1), "placebo_p95": round(p95, 1), "placebo_max": round(float(plc.max()), 1),
                      "share_of_placebo_at_or_above_real": round(float((plc >= real).mean()), 4),
                      "reverse_cagr": rev_c, "stale_12m_cagr": stale_c,
                      "dev_0050_cagr": bk.cagr(x[2] for x in sim_path(steps, er, length=dev_len)["ret"]),
                      "checks": {"1_real_above_p95": real > p95, "2_reverse_below_median": rev_c < p50,
                                 "3_stale_not_above_p75": stale_c <= p75}}
    print("安慰劑", json.dumps(out["placebo"], ensure_ascii=False), flush=True)

    # 零股滑價（描述）
    base_slip = sm.SLIP
    out["odd_lot_slippage"] = {}
    for extra in (0.0, 0.003, 0.005, 0.01):
        sm.SLIP = base_slip + extra
        o = sim_path(steps, er, length=dev_len)
        out["odd_lot_slippage"][f"+{extra * 100:.1f}%"] = {"dev_cagr": dev_cagr(o), "final": round(o["final"]),
                                                           "final_0050": round(o["etf"])}
    sm.SLIP = base_slip
    print("零股滑價", json.dumps(out["odd_lot_slippage"], ensure_ascii=False), flush=True)

    # 二、0050 為主、一部分放 5 檔
    full = sim_path(steps, er, length=dev_len)
    out["core_satellite"] = {}
    rolls = {}
    for s0 in range(0, dev_len - 60 + 1):
        rolls[s0] = sim_path(steps, er, start=s0, length=60)
    for w in (0.0, 0.1, 0.2, 0.3, 0.5):
        sat = sim_path(steps, er, length=dev_len, cash0=sm.START_CASH * w, monthly=sm.MONTHLY * w) if w else None
        vals = [(sat["path"][i][1] if sat else 0.0) + (1 - w) * full["path"][i][2] for i in range(len(full["path"]))]
        final = vals[-1]
        loses, diffs = 0, []
        for s0, o in rolls.items():
            if w:
                so = sim_path(steps, er, start=s0, length=60, cash0=sm.START_CASH * w, monthly=sm.MONTHLY * w)
                comb = so["final"] + (1 - w) * o["etf"]
            else:
                comb = o["etf"]
            diffs.append(comb / o["etf"] - 1)
            loses += comb < o["etf"]
        out["core_satellite"][f"{int(w * 100)}%"] = {
            "dev_final": round(final), "dev_put": sm.START_CASH + sm.MONTHLY * (len(full["path"]) - 1),
            "dev_mdd_pct": mdd(vals), "roll5_loses_to_0050_pct": round(100 * loses / len(rolls), 1),
            "roll5_worst_vs_0050_pct": round(100 * min(diffs), 1), "roll5_median_vs_0050_pct": round(100 * float(np.median(diffs)), 1)}
        print(w, json.dumps(out["core_satellite"][f"{int(w * 100)}%"], ensure_ascii=False), flush=True)

    # 三、模擬交易要幾個月（每月 5 檔減 0050，時間加權）
    d = np.array([x[1] - x[2] for x in full["ret"]])
    mu, sd = float(d.mean()), float(d.std(ddof=1))
    out["months_needed"] = {"monthly_diff_mean_pct": round(100 * mu, 2), "monthly_diff_sd_pct": round(100 * sd, 2),
                            "months_for_t2_if_backtest_true": int(np.ceil((2 * sd / mu) ** 2)) if mu > 0 else None,
                            "months_for_t2_if_half": int(np.ceil((2 * sd / (mu / 2)) ** 2)) if mu > 0 else None}
    print("幾個月", json.dumps(out["months_needed"], ensure_ascii=False), flush=True)
    json.dump(out, open("research/r14/results.json", "w"), ensure_ascii=False, indent=1)
    print("R14_DONE", flush=True)


if __name__ == "__main__":
    main()
