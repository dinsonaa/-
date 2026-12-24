"""第 8 輪研究（只在分支跑、不上看板）：隔天高低差的預測和 80% 範圍，對照現在看板上的做法。

防止「試很多次總會碰巧找到」：
  - 挑選期：2019-09 ～ 2025-12 的樣本外預測，只用這段決定哪個做法比較好。
  - 檢驗期：2026-01-01 以後，挑選時不看；只拿挑中的做法和現行做法來比一次。
  - 列出一共試了幾種做法。
資料：FinMind 台股日 K（固定五檔＋0050＋大盤），期貨夜盤、費半。
"""
from __future__ import annotations

import bisect
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402

START = "2017-06-01"
FIVE = ["6213", "6285", "3037", "1303", "6669"]
HOLD = "2026-01-01"
FLOOR = 0.1
STEP = 20


def bars(sym):
    rows = sorted((r for r in P.fm_years("TaiwanStockPrice", sym, START) if r.get("close") and r.get("max")), key=lambda r: r["date"])
    out, prev = [], None
    for r in rows:
        c, sp = float(r["close"]), float(r.get("spread") or 0)
        ref = (c - sp) if sym != "TAIEX" else (prev or c - sp)
        prev = c
        if not ref or ref <= 0:
            continue
        out.append({"d": r["date"], "o": float(r["open"]), "h": float(r["max"]), "l": float(r["min"]), "c": c, "ref": ref})
    return out


def us(sym):
    rows = sorted((r for r in P.fm_years("USStockPrice", sym, START) if r.get("Close")), key=lambda r: r["date"])
    ds = [r["date"] for r in rows]; cl = [float(r["Close"]) for r in rows]
    return ds, {ds[i]: cl[i] / cl[i - 1] - 1 for i in range(1, len(ds))}


def night():
    rows = [r for r in P.fm_years("TaiwanFuturesDaily", "TX", START)
            if str(r.get("contract_date", "")).strip().isdigit() and len(str(r["contract_date"]).strip()) == 6 and r.get("close")]
    pos = {(r["date"], r["contract_date"]): float(r.get("settlement_price") or r["close"]) for r in rows if r.get("trading_session") == "position"}
    pd_ = sorted({d for d, _ in pos}); ns = {}
    for r in rows:
        if r.get("trading_session") == "after_market":
            ns.setdefault(r["date"], []).append(r)
    out = {}
    for d, rs in ns.items():
        n = min(rs, key=lambda r: r["contract_date"]); k = bisect.bisect_left(pd_, d) - 1
        if k >= 0 and pos.get((pd_[k], n["contract_date"])):
            out[d] = float(n["close"]) / pos[(pd_[k], n["contract_date"])] - 1   # 記在接著的那個交易日
    return out


def samples(sym, B, sox, nt):
    """每筆：target 日的高低差，用 target 前一天收盤後（＋target 早上開盤前）可知的資料。"""
    rg = [max((b["h"] - b["l"]) / b["ref"] * 100, FLOOR) for b in B]
    gk = []
    for b in B:
        hl, co = math.log(b["h"] / b["l"]) if b["l"] > 0 else 0, math.log(b["c"] / b["o"]) if b["o"] > 0 else 0
        gk.append(max(math.sqrt(max(0.5 * hl * hl - (2 * math.log(2) - 1) * co * co, 0)) * 100, FLOOR / 2))
    ret = [(b["c"] / b["ref"] - 1) * 100 for b in B]
    S = []
    for t in range(23, len(B)):
        i = t - 1                      # 決策時最後一根完整日 K
        d = B[t]["d"]
        k = bisect.bisect_left(sox[0], d) - 1
        if k < 0 or sox[0][k] not in sox[1] or d not in nt:
            continue
        L = math.log
        S.append({"d": d, "sym": sym, "y": rg[t],
                  "har": [L(rg[i]), L(np.mean(rg[i - 4:i + 1])), L(np.mean(rg[i - 21:i + 1]))],
                  "m20": float(np.mean(rg[i - 19:i + 1])),
                  "gk": [L(gk[i]), L(np.mean(gk[i - 4:i + 1]))],
                  "lev": [abs(ret[i]), min(ret[i], 0.0)],
                  "pre": [abs(nt[d]) * 100, abs(sox[1][sox[0][k]]) * 100]})
    return S


def fit(X, y):
    A = np.c_[np.ones(len(X)), X]
    w, *_ = np.linalg.lstsq(A, y, rcond=None)
    return w, y - A @ w


VARIANTS = {
    "V0 現行：HAR，只用近 230 天訓練": (lambda s: s["har"], 230),
    "V1 HAR，用全部歷史訓練": (lambda s: s["har"], None),
    "V2 V1＋Garman-Klass 波動": (lambda s: s["har"] + s["gk"], None),
    "V3 V1＋昨天漲跌（下跌加大波動）": (lambda s: s["har"] + s["lev"], None),
    "V4 V1＋夜盤、費半大小（開盤前）": (lambda s: s["har"] + s["pre"], None),
    "V5 V1＋每檔自己的水準": ("fe", None),
    "V6 V2＋V3＋V4 合起來": (lambda s: s["har"] + s["gk"] + s["lev"] + s["pre"], None),
}


def run_variant(S, name, syms):
    ff, win = VARIANTS[name]
    if ff == "fe":
        ff = lambda s: s["har"] + [1.0 if s["sym"] == x else 0.0 for x in syms[1:]]  # noqa: E731
    days = sorted({s["d"] for s in S})
    by = {}
    for s in S:
        by.setdefault(s["d"], []).append(s)
    out = []
    start = days.index(next(d for d in days if d >= "2019-09-01"))
    for k in range(start, len(days), STEP):
        tr_days = days[:k] if win is None else days[max(0, k - win):k]
        tr = [s for d in tr_days for s in by[d]]
        X = np.array([ff(s) for s in tr]); y = np.log([s["y"] for s in tr])
        w, res = fit(X, y)
        # 現行 80% 範圍：訓練期誤差的 10/90 分位
        q10, q90 = np.quantile(res, 0.1), np.quantile(res, 0.9)
        wb, _ = fit(np.array([[math.log(s["m20"])] for s in tr]), y)
        for d in days[k:k + STEP]:
            for s in by[d]:
                z = w[0] + float(np.dot(w[1:], ff(s)))
                out.append({"d": d, "sym": s["sym"], "y": s["y"], "z": z, "p": math.exp(z),
                            "lo0": math.exp(z + q10), "hi0": math.exp(z + q90),
                            "b20": math.exp(wb[0] + wb[1] * math.log(s["m20"]))})
    return out


def score(o, sel):
    o = [x for x in o if (x["d"] < HOLD) == sel]
    p = np.array([x["p"] for x in o]); a = np.array([x["y"] for x in o]); b = np.array([x["b20"] for x in o])
    return o, float(np.abs(p - a).mean()), float(np.abs(b - a).mean())


def daily_t(o, ref):
    """每天的「誤差差」平均後做 t 檢定（同一天多檔只算一筆）。ref: 同順序的對照預測。"""
    by = {}
    for x, r in zip(o, ref):
        by.setdefault(x["d"], []).append(abs(r - x["y"]) - abs(x["p"] - x["y"]))
    v = np.array([np.mean(z) for z in by.values()])
    return round(float(v.mean() / (v.std(ddof=1) / math.sqrt(len(v)))), 2), len(v)


def intervals(o):
    """三種 80% 範圍：I0 現行（訓練期誤差分位）、I1 近 120 天樣本外誤差分位（滾動 conformal）、I2 I1＋ACI 自動調整。"""
    o = sorted(o, key=lambda x: (x["d"], x["sym"]))
    days = sorted({x["d"] for x in o}); by = {}
    for x in o:
        by.setdefault(x["d"], []).append(x)
    hist = []                         # (日期, log 誤差)
    alpha, gamma, target = 0.2, 0.005, 0.2
    res = {"I0": [], "I1": [], "I2": []}
    for d in days:
        past = [e for dd, e in hist if dd < d][-600:]   # 約 120 天 × 5 檔
        for x in by[d]:
            ly = math.log(x["y"])
            res["I0"].append((d, x["lo0"], x["hi0"], x["y"]))
            if len(past) >= 200:
                lo1, hi1 = np.quantile(past, 0.1), np.quantile(past, 0.9)
                res["I1"].append((d, math.exp(x["z"] + lo1), math.exp(x["z"] + hi1), x["y"]))
                a2 = min(max(alpha, 0.01), 0.6)
                lo2, hi2 = np.quantile(past, a2 / 2), np.quantile(past, 1 - a2 / 2)
                lo, hi = math.exp(x["z"] + lo2), math.exp(x["z"] + hi2)
                res["I2"].append((d, lo, hi, x["y"]))
                miss = not (lo <= x["y"] <= hi)
                alpha += gamma * (target - miss)
        for x in by[d]:
            hist.append((d, math.log(x["y"]) - x["z"]))
    out = {}
    for k, rows in res.items():
        for part, sel in (("挑選期", True), ("檢驗期", False)):
            r = [z for z in rows if (z[0] < HOLD) == sel]
            if not r:
                continue
            cov = np.mean([lo <= y <= hi for _, lo, hi, y in r])
            width = np.mean([hi - lo for _, lo, hi, y in r])
            wink = np.mean([(hi - lo) + (2 / 0.2) * (max(lo - y, 0) + max(y - hi, 0)) for _, lo, hi, y in r])
            out.setdefault(k, {})[part] = {"n": len(r), "cover_pct": round(float(cov) * 100, 1),
                                           "width_pct": round(float(width), 2), "winkler": round(float(wink), 3)}
    return out


def main():
    sox, nt = us("^SOX"), night()
    allS = {}
    for grp, syms in (("固定五檔", FIVE), ("0050", ["0050"]), ("大盤", ["TAIEX"])):
        S = []
        for s in syms:
            S += samples(s, bars(s), sox, nt)
        allS[grp] = (S, syms)
        print(grp, "樣本", len(S), "最早", min(x["d"] for x in S))
    report = {"variants_tried": len(VARIANTS) + 3, "holdout_from": HOLD, "groups": {}}
    for grp, (S, syms) in allS.items():
        g = {"point": {}, "interval": {}}
        outs = {}
        for name in VARIANTS:
            o = run_variant(S, name, syms)
            outs[name] = o
        v0 = {(x["d"], x["sym"]): x["p"] for x in outs["V0 現行：HAR，只用近 230 天訓練"]}
        for name, o in outs.items():
            row = {}
            for part, sel in (("挑選期", True), ("檢驗期", False)):
                oo, mae, mb = score(o, sel)
                ref0 = [v0.get((x["d"], x["sym"]), x["p"]) for x in oo]
                m0 = float(np.mean([abs(r - x["y"]) for x, r in zip(oo, ref0)]))
                t0, nd = daily_t(oo, ref0)
                row[part] = {"n": len(oo), "days": nd, "mae": round(mae, 3), "vs_20d_pct": round((1 - mae / mb) * 100, 1),
                             "vs_V0_pct": round((1 - mae / m0) * 100, 2), "t_vs_V0": t0}
            g["point"][name] = row
            print(grp, name, row)
        # 範圍：用 V0 和挑選期最好的那個
        best = max((n for n in outs if n != "V0 現行：HAR，只用近 230 天訓練"),
                   key=lambda n: g["point"][n]["挑選期"]["vs_V0_pct"])
        g["best_by_selection"] = best
        for n in ("V0 現行：HAR，只用近 230 天訓練", best):
            g["interval"][n] = intervals(outs[n])
            print(grp, "範圍", n, g["interval"][n])
        report["groups"][grp] = g
    Path("study_r8.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
