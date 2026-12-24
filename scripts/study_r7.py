"""第 7 輪研究（只在分支跑、不上看板）：
  A. 波動大小：隔天日內高低幅度（(最高−最低)/參考價）能不能比「最近 20 天平均幅度」預測得準。
     另測「開盤後」版本：加上當天開盤跳空大小（09:00 就知道）。
  B. 隔天漲跌：在 08:45 決策時，加入費半、台積電 ADR、台指期夜盤、法人買賣超，能不能贏過「價格不變」。
     目標兩種：收盤對昨收（看板固定五檔預測的那種）、開盤到收盤（開盤後真的能交易的那段）。
全部是走步式樣本外：每 20 個交易日只用之前的資料重新訓練一次，前 500 天只拿來訓練。
資料：FinMind（台股日 K、法人、期貨日盤／夜盤、美股 ^SOX / TSM / ^VIX）。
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
SYMS = ["TAIEX", "0050", "6213", "6285", "3037", "1303", "6669"]
WARM, STEP = 500, 20


def bars(sym):
    rows = sorted((r for r in P.fm_years("TaiwanStockPrice", sym, START) if r.get("close") and r.get("max")), key=lambda r: r["date"])
    out, prev = {}, None
    for r in rows:
        c, sp = float(r["close"]), float(r.get("spread") or 0)
        ref = c - sp if sym != "TAIEX" else (prev if prev else c - sp)
        if not ref or ref <= 0:
            prev = c
            continue
        out[r["date"]] = {"o": float(r["open"]), "h": float(r["max"]), "l": float(r["min"]), "c": c, "ref": ref,
                          "v": float(r.get("Trading_Volume") or 0)}
        prev = c
    return out


def us(sym):
    rows = sorted(P.fm_years("USStockPrice", sym, START), key=lambda r: r["date"])
    ds = [r["date"] for r in rows if r.get("Close")]
    cl = [float(r["Close"]) for r in rows if r.get("Close")]
    return ds, {ds[i]: cl[i] / cl[i - 1] - 1 for i in range(1, len(ds))}, dict(zip(ds, cl))


def night():
    rows = [r for r in P.fm_years("TaiwanFuturesDaily", "TX", START)
            if str(r.get("contract_date", "")).strip().isdigit() and len(str(r["contract_date"]).strip()) == 6 and r.get("close")]
    pos = {}
    for r in rows:
        if r.get("trading_session") == "position":
            pos[(r["date"], r["contract_date"])] = float(r.get("settlement_price") or r["close"])
    pdates = sorted({d for d, _ in pos})
    out = {}
    nights = {}
    for r in rows:
        if r.get("trading_session") == "after_market":
            nights.setdefault(r["date"], []).append(r)
    for d, rs in nights.items():
        n = min(rs, key=lambda r: r["contract_date"])
        i = bisect.bisect_left(pdates, d) - 1
        if i < 0:
            continue
        s = pos.get((pdates[i], n["contract_date"]))
        if s:
            out[d] = float(n["close"]) / s - 1
    return out


def flows(sym):
    if sym == "TAIEX":
        rows = P.fm_years("TaiwanStockTotalInstitutionalInvestors", None, START)
        f = {}
        for r in rows:
            if "Foreign" in r.get("name", "") and "Dealer" not in r.get("name", ""):
                f[r["date"]] = f.get(r["date"], 0) + float(r["buy"]) - float(r["sell"])
        return f
    if sym == "0050":
        return {}
    f = {}
    for r in P.fm_years("TaiwanStockInstitutionalInvestorsBuySell", sym, START):
        if "Foreign" in r.get("name", "") and "Dealer" not in r.get("name", ""):
            f[r["date"]] = f.get(r["date"], 0) + float(r["buy"]) - float(r["sell"])
    return f


def prev_us(ds, d):
    i = bisect.bisect_left(ds, d) - 1   # 美股日期 < 台股日期 → 台股開盤前最後一個美股收盤
    return ds[i] if i >= 0 else None


def build(sym, B, sox, tsm, vix, nt, fl, b2330):
    dates = sorted(B)
    rows = []
    rng = [(B[d]["h"] - B[d]["l"]) / B[d]["ref"] for d in dates]
    ret = [B[d]["c"] / B[d]["ref"] - 1 for d in dates]
    for i in range(62, len(dates)):
        d, y = dates[i], dates[i - 1]
        pu_s, pu_t, pu_v = prev_us(sox[0], d), prev_us(tsm[0], d), prev_us(vix[0], d)
        if not (pu_s and pu_t and pu_v) or pu_s not in sox[1] or pu_t not in tsm[1]:
            continue
        n_r = nt.get(d)
        if n_r is None:
            continue
        vol20 = float(np.std(ret[i - 20:i])) or 1e-4
        r20 = rng[i - 20:i]
        fz = 0.0
        if fl:
            hist = [fl.get(x, 0.0) for x in dates[i - 61:i - 1]]
            sd = float(np.std(hist)) or 1.0
            fz = (fl.get(y, 0.0) - float(np.mean(hist))) / sd
        r2330_y = (b2330[y]["c"] / b2330[y]["ref"] - 1) if y in b2330 else 0.0
        b = B[d]
        rows.append({
            "date": d, "vol20": vol20,
            "rng": rng[i], "absr": abs(ret[i]), "gap": b["o"] / b["ref"] - 1,
            "cc": ret[i], "oc": b["c"] / b["o"] - 1,
            "rng1": rng[i - 1], "rng5": float(np.mean(rng[i - 5:i])), "rng22": float(np.mean(rng[i - 22:i])),
            "rng20": float(np.mean(r20)), "ewm": float(sum(r * 0.94 ** k for k, r in enumerate(reversed(rng[i - 60:i]))) /
                                                  sum(0.94 ** k for k in range(60))),
            "r1": ret[i - 1], "r5": float(np.sum(ret[i - 5:i])),
            "sox": sox[1][pu_s], "tsm": tsm[1][pu_t] - r2330_y, "tsm_raw": tsm[1][pu_t], "vix": vix[2][pu_v],
            "night": n_r, "flow": fz,
        })
    return rows


def ridge_fit(X, y, lam):
    mu, sd = X.mean(0), X.std(0)
    sd = np.where(sd < 1e-9, 1.0, sd)
    Z = (X - mu) / sd
    A = Z.T @ Z + lam * len(y) * np.eye(Z.shape[1])
    w = np.linalg.solve(A, Z.T @ (y - y.mean()))
    return lambda Xn: y.mean() + ((Xn - mu) / sd) @ w


def walk(days, feats_fn, target_fn, lam=0.05):
    """days: 依日期排好的 [(date, [rows of that date])]，多檔共用一個模型。回傳每筆 (date, pred, actual, row)。"""
    out = []
    for k in range(WARM, len(days), STEP):
        tr = [r for _, rs in days[:k] for r in rs]
        X = np.array([feats_fn(r) for r in tr]); y = np.array([target_fn(r) for r in tr])
        f = ridge_fit(X, y, lam)
        for d, rs in days[k:k + STEP]:
            for r in rs:
                out.append((d, float(f(np.array([feats_fn(r)]))[0]), target_fn(r), r))
    return out


def daily_t(pairs):
    """pairs: [(date, loss_diff)] → 每天平均後的 t 值（同一天多檔算一筆，避免高估）。"""
    by = {}
    for d, x in pairs:
        by.setdefault(d, []).append(x)
    v = np.array([np.mean(x) for x in by.values()])
    return float(v.mean() / (v.std(ddof=1) / math.sqrt(len(v)))) if len(v) > 2 else 0.0, len(v)


def group(rows_by_sym, syms):
    by = {}
    for s in syms:
        for r in rows_by_sym[s]:
            by.setdefault(r["date"], []).append(r)
    return sorted(by.items())


def vol_study(rows_by_sym, syms, label):
    days = group(rows_by_sym, syms)
    L = math.log
    base_f = lambda r: [L(r["rng1"] + 1e-5), L(r["rng5"] + 1e-5), L(r["rng22"] + 1e-5)]
    vars_ = {
        "HAR（昨天／5 天／22 天幅度）": base_f,
        "HAR＋費半、ADR、夜盤、VIX": lambda r: base_f(r) + [abs(r["sox"]), abs(r["tsm_raw"]), abs(r["night"]), L(r["vix"])],
        "開盤後：上面再加開盤跳空": lambda r: base_f(r) + [abs(r["sox"]), abs(r["tsm_raw"]), abs(r["night"]), L(r["vix"]), abs(r["gap"])],
    }
    tgt = lambda r: L(r["rng"] + 1e-5)
    res = {}
    first = None
    # 公平的對照組：只用「20 天平均幅度」一個數字，但一樣在訓練期校準（取 log 後的中位數會比平均小，不校準的話任何模型都會白白贏一點）
    ob = walk(days, lambda r: [L(r["rng20"] + 1e-5)], tgt, lam=0.0)
    cal20 = {(d, id(r)): math.exp(p) for d, p, _, r in ob}
    for name, ff in vars_.items():
        o = walk(days, ff, tgt, lam=0.01)
        first = first or o
        act = np.array([r["rng"] for _, _, _, r in o])
        pred = np.exp([p for _, p, _, _ in o])
        b20 = np.array([r["rng20"] for _, _, _, r in o]); bew = np.array([r["ewm"] for _, _, _, r in o])
        bc = np.array([cal20[(d, id(r))] for d, _, _, r in o])
        mae, m20, mew, mc = np.abs(pred - act).mean(), np.abs(b20 - act).mean(), np.abs(bew - act).mean(), np.abs(bc - act).mean()
        t, nd = daily_t([(d, abs(b - a) - abs(p - a)) for (d, _, _, r), p, b, a in zip(o, pred, bc, act)])
        # 80% 區間：用訓練期 log 殘差的 10/90 分位（這裡簡化用全期前段 500 天估，只當參考）
        res[name] = {"n": len(o), "days": nd, "mae_pct": round(mae * 100, 3), "base20_mae_pct": round(m20 * 100, 3),
                     "ewma_mae_pct": round(mew * 100, 3), "improve_vs_20d_pct": round((1 - mae / m20) * 100, 1),
                     "improve_vs_ewma_pct": round((1 - mae / mew) * 100, 1),
                     "cal20_mae_pct": round(mc * 100, 3), "improve_vs_cal20_pct": round((1 - mae / mc) * 100, 1),
                     "t_vs_cal20": round(t, 2),
                     "corr": round(float(np.corrcoef(pred, act)[0, 1]), 3),
                     "corr_20d": round(float(np.corrcoef(b20, act)[0, 1]), 3)}
    # 大波動日抓得到嗎：預測最大的 20% 天，實際幅度是不是真的比較大
    o = walk(days, vars_["HAR＋費半、ADR、夜盤、VIX"], tgt, lam=0.01)
    pr = np.array([p for _, p, _, _ in o]); act = np.array([r["rng"] for _, _, _, r in o])
    q = np.quantile(pr, 0.8)
    res["top20pct_days_actual_vs_rest"] = [round(float(act[pr >= q].mean() * 100), 2), round(float(act[pr < q].mean() * 100), 2)]
    res["since"] = o[0][0] if o else None
    print(f"\n=== A 波動大小：{label} ===")
    for k, v in res.items():
        print(k, v)
    return res


def dir_study(rows_by_sym, syms, label):
    days = group(rows_by_sym, syms)
    sc = lambda r, k: r[k] / r["vol20"]
    sets = {
        "看板現有：昨天、5 天、費半": ["r1", "r5", "sox"],
        "＋台積電 ADR": ["r1", "r5", "sox", "tsm"],
        "＋夜盤": ["r1", "r5", "sox", "night"],
        "＋法人": ["r1", "r5", "sox", "flow"],
        "全部": ["r1", "r5", "sox", "tsm", "night", "flow"],
        "只用夜盤": ["night"],
    }
    res = {}
    for tname in ("cc", "oc"):
        res[tname] = {}
        for name, ks in sets.items():
            ff = lambda r, ks=ks: [sc(r, k) if k not in ("flow",) else r[k] for k in ks]
            o = walk(days, ff, lambda r: r[tname] / r["vol20"], lam=0.05)
            p = np.array([x[1] * x[3]["vol20"] for x in o]); a = np.array([x[3][tname] for x in o])
            mae, mae0 = np.abs(p - a).mean(), np.abs(a).mean()
            rmse, rmse0 = math.sqrt(((p - a) ** 2).mean()), math.sqrt((a ** 2).mean())
            nz = a != 0
            hit = float((np.sign(p[nz]) == np.sign(a[nz])).mean())
            t, nd = daily_t([(x[0], abs(aa) - abs(pp - aa)) for x, pp, aa in zip(o, p, a)])
            # 照預測方向做 1 天（不含成本）的平均報酬，和扣成本（股票 0.585%、指數期貨約 0.02% 不算）
            gross = float((np.sign(p) * a).mean())
            res[tname][name] = {"n": len(o), "days": nd, "mae_improve_pct": round((1 - mae / mae0) * 100, 2),
                                "rmse_improve_pct": round((1 - rmse / rmse0) * 100, 2), "t": round(t, 2),
                                "hit": round(hit * 100, 1), "base_up": round(float((a[nz] > 0).mean()) * 100, 1),
                                "sign_trade_gross_pct": round(gross * 100, 3)}
    print(f"\n=== B 隔天漲跌：{label} ===（cc＝收盤對昨收，oc＝開盤到收盤）")
    for t, d in res.items():
        for k, v in d.items():
            print(t, k, v)
    return res


def main():
    sox, tsm, vix = us("^SOX"), us("TSM"), us("^VIX")
    nt = night()
    print("夜盤筆數", len(nt), "費半", len(sox[1]), "TSM", len(tsm[1]))
    B = {s: bars(s) for s in SYMS}
    b2330 = bars("2330")
    rows = {}
    for s in SYMS:
        rows[s] = build(s, B[s], sox, tsm, vix, nt, flows(s), b2330)
        print(s, "可用天數", len(rows[s]), rows[s][0]["date"] if rows[s] else None)
    out = {
        "vol": {"大盤": vol_study(rows, ["TAIEX"], "加權指數"), "0050": vol_study(rows, ["0050"], "0050"),
                "固定五檔": vol_study(rows, SYMS[2:], "固定五檔（合併）")},
        "dir": {"大盤": dir_study(rows, ["TAIEX"], "加權指數"), "0050": dir_study(rows, ["0050"], "0050"),
                "固定五檔": dir_study(rows, SYMS[2:], "固定五檔（合併）")},
    }
    Path("study_r7.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
