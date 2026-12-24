"""第 9 輪研究（只在分支跑）：依預估波動調整部位（volatility-managed），0050 與 00631L。

做法：每天收盤後用 HAR（昨天／5 天／22 天高低差）預估隔天高低差 → 換算日波動 σ̂≈0.6×高低差，
目標部位 w = min(1, (τ/σ̂年化)^p)，隔天開盤調整；和現在部位差不到 band 就不動（限制換手）。
成本：買賣各收手續費 0.1425%＋1 檔滑價，賣出再收證交稅 0.1%（ETF）。不借錢，沒買的部分放現金（0 利息）。
對照：買進持有；固定持有「同樣平均部位」（每天都維持，不算成本，對對照組有利）。
挑選期 2015-01～2025-12，檢驗期 2026（這是 2026 第 2 次被拿來檢驗，第 1 次是第 8 輪）。
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402

HOLD = "2026-01-01"
SEL0 = "2015-01-01"
TAUS = {"0050": [0.10, 0.15, 0.20], "00631L": [0.25, 0.35, 0.45]}
BANDS = [0.05, 0.20]
POWS = [1, 2]
rng = np.random.default_rng(7)


def forecasts(bars):
    """回傳 sig[t]：第 t 天收盤後預估的隔天日波動（%）。HAR 用 t 以前的資料，每 20 天重估一次（擴張視窗）。"""
    n = len(bars)
    rg = [None] + [max((bars[i]["adj_high"] - bars[i]["adj_low"]) / bars[i - 1]["adj_close"] * 100, 0.1) for i in range(1, n)]
    X, Y, idx = [], [], []
    for t in range(23, n - 1):
        w = rg[t - 21: t + 1]
        X.append([math.log(w[-1]), math.log(np.mean(w[-5:])), math.log(np.mean(w))]); Y.append(math.log(rg[t + 1])); idx.append(t)
    X, Y = np.array(X), np.array(Y)
    sig = [None] * n
    for k in range(250, len(idx), 20):
        A = np.c_[np.ones(k), X[:k]]
        wv, *_ = np.linalg.lstsq(A, Y[:k], rcond=None)
        res = Y[:k] - A @ wv
        adj = float(np.mean(np.exp(res)))     # 從 log 換回平均
        for j in range(k, min(k + 20, len(idx))):
            sig[idx[j]] = 0.6 * math.exp(wv[0] + X[j] @ wv[1:]) * adj
    return sig


def simulate(bars, sig, tau, band, p):
    """回傳每天（持有日 = 開盤到下一個開盤）的 (日期, 淨報酬, 部位, 換手)。"""
    out, w = [], 0.0
    for t in range(len(bars) - 2):
        if sig[t] is None:
            continue
        s_ann = sig[t] / 100 * math.sqrt(252)
        tgt = min(1.0, (tau / s_ann) ** p)
        b = bars[t + 1]
        cost = 0.0
        dw = 0.0
        if abs(tgt - w) >= band or (tgt == 1.0 and w < 1.0 and tgt - w > 1e-9 and band == 0):
            dw = tgt - w
            side = "buy" if dw > 0 else "sell"
            cost = abs(dw) * P.etf_cost_pct(b["raw_open"], side) / 100
            w = tgt
        r = bars[t + 2]["adj_open"] / b["adj_open"] - 1
        out.append((b["date"], w * r - cost, w, abs(dw), r))
    return out


def stats(d, r):
    r = np.array(r)
    if len(r) < 20:
        return {}
    eq = np.cumprod(1 + r)
    yrs = len(r) / 252
    dd = float(np.min(eq / np.maximum.accumulate(eq) - 1))
    return {"cagr_pct": round((eq[-1] ** (1 / yrs) - 1) * 100, 2), "maxdd_pct": round(dd * 100, 1),
            "sharpe": round(float(r.mean() / r.std() * math.sqrt(252)), 2) if r.std() > 0 else None}


def diff_ci(a, b):
    """a−b 每天報酬差，年化平均與 95% 區塊自助法信賴區間（區塊 20 天）。"""
    d = np.array(a) - np.array(b)
    n = len(d)
    if n < 40:
        return {}
    L = 20; reps = []
    for _ in range(2000):
        st = rng.integers(0, n - L, size=n // L + 1)
        s = np.concatenate([d[i:i + L] for i in st])[:n]
        reps.append(s.mean())
    lo, hi = np.quantile(reps, [0.025, 0.975])
    return {"ann_pct": round(d.mean() * 252 * 100, 2), "ci95": [round(lo * 252 * 100, 2), round(hi * 252 * 100, 2)],
            "t": round(float(d.mean() / (d.std(ddof=1) / math.sqrt(n))), 2)}


def evaluate(rows, sel):
    rows = [x for x in rows if (x[0] < HOLD) == sel and x[0] >= SEL0]
    net = [x[1] for x in rows]; w = [x[2] for x in rows]; raw = [x[4] for x in rows]
    wbar = float(np.mean(w)) if w else 0
    const = [wbar * x for x in raw]
    return {"days": len(rows), "avg_w": round(wbar, 3), "turnover_per_yr": round(sum(x[3] for x in rows) / max(len(rows) / 252, 1e-9), 2),
            "strategy": stats(None, net), "buy_hold": stats(None, raw), "same_avg_const": stats(None, const),
            "vs_const": diff_ci(net, const), "vs_buyhold": diff_ci(net, raw)}


def main():
    rep = {"variants_per_asset": len(TAUS["0050"]) * len(BANDS) * len(POWS), "holdout_from": HOLD,
           "holdout_looks_including_this": 2, "assets": {}}
    for code in ("0050", "00631L"):
        bars = P.etf_bars(code, "2013-06-01")
        sig = forecasts(bars)
        res = {}
        for tau in TAUS[code]:
            for band in BANDS:
                for p in POWS:
                    name = f"τ={int(tau * 100)}% band={band} p={p}"
                    rows = simulate(bars, sig, tau, band, p)
                    res[name] = {"挑選期": evaluate(rows, True), "檢驗期": evaluate(rows, False)}
                    s = res[name]["挑選期"]
                    print(code, name, "挑選期 平均部位", s["avg_w"], "換手/年", s["turnover_per_yr"], s["strategy"], "固定", s["same_avg_const"],
                          "對固定", s["vs_const"], "| 檢驗期", res[name]["檢驗期"]["strategy"], res[name]["檢驗期"]["same_avg_const"], res[name]["檢驗期"]["vs_const"])
        best = max(res, key=lambda k: (res[k]["挑選期"]["vs_const"].get("ann_pct") or -99))
        rep["assets"][code] = {"variants": res, "best_by_selection": best}
        print(code, "挑選期最好：", best, "檢驗期：", res[best]["檢驗期"])
    Path("study_r9.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
