"""第 15 輪：0050 單獨 vs 0050＋美股或全球（見 PREREG.md）。結果寫到 research/r15/results.json。
資料：FinMind（0050、加權指數、00646、SPY、VT）、FRED DEXTAUS（美元兌台幣）。金鑰只放在請求標頭。"""
import io, json, os, sys, time
import numpy as np
import pandas as pd
import requests

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
os.environ.setdefault("R12_GAP", "3")
import run as r12  # noqa: E402

FEE, FEE_MIN, SLIP, ETF_TAX = 0.001425 * 0.28, 1.0, 0.001, 0.001
START_CASH, MONTHLY = 50000.0, 3000.0
DRAG = {"us": 0.007, "world": 0.009}


def fee(x):
    return max(FEE_MIN, x * FEE) if x > 0 else 0.0


def tw_bars(code, start):
    rows = [r for r in r12.fm("TaiwanStockPrice", data_id=code, start_date=start, end_date=r12.END) if r.get("close")]
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    df = df.drop_duplicates("date").set_index("date").sort_index()
    c = df["close"].astype(float)
    sp = pd.to_numeric(df.get("spread"), errors="coerce")
    ref = c - sp
    r = (c / ref - 1).where(ref > 0, c.pct_change())       # 用參考價算：除息、分割那天不會變成假漲跌
    return c, r.fillna(0)


def us_adj(sym, start):
    rows = r12.fm("USStockPrice", data_id=sym, start_date=start, end_date=r12.END)
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    return df.drop_duplicates("date").set_index("date").sort_index()["Adj_Close"].astype(float)


def fx():
    t = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXTAUS", timeout=60).text
    df = pd.read_csv(io.StringIO(t))
    df.columns = ["date", "v"]
    df["date"] = pd.to_datetime(df["date"])
    df["v"] = pd.to_numeric(df["v"], errors="coerce")
    return df.dropna().set_index("date")["v"]


_cache = {}


def sim(rets, weights, start, months):
    """rets：DataFrame（每天每個資產的台幣報酬，已扣費用差）。每月第一個交易日放錢，每年 1 月調回比例。"""
    key = id(rets)
    if key not in _cache:
        idx = rets.index
        mf = pd.Series(np.arange(len(idx)), index=idx).groupby([idx.year, idx.month]).head(1)
        _cache[key] = (idx, rets.to_numpy(), list(rets.columns), mf.values, mf.index)
    idx, arr, cols, mpos, mdates = _cache[key]
    i0 = np.searchsorted(mdates, start)
    if i0 + months > len(mpos):
        return None
    firsts = mpos[i0:i0 + months]
    end = mpos[i0 + months] if i0 + months < len(mpos) else len(idx)
    ci = {a: cols.index(a) for a in weights}
    val = {a: 0.0 for a in weights}
    put, k, twr, peak, mdd = 0.0, 0, 1.0, 1.0, 0.0
    fs = set(int(x) for x in firsts)
    for p in range(int(firsts[0]), int(end)):
        if p in fs:
            add = START_CASH if k == 0 else MONTHLY
            put += add
            if k > 0 and idx[p].month == 1:          # 每年 1 月調回比例（賣多的、買少的，只扣成本）
                tot = sum(val.values())
                for a, w in weights.items():
                    diff = tot * w - val[a]
                    if diff < 0:
                        val[a] += diff - (-diff) * (SLIP + ETF_TAX) - fee(-diff)
                    elif diff > 0:
                        val[a] += diff - diff * SLIP - fee(diff)
            for a, w in weights.items():
                x = add * w
                if x > 0:
                    val[a] += x - x * SLIP - fee(x)
            k += 1
        before = sum(val.values())
        for a in weights:
            val[a] *= 1 + arr[p, ci[a]]
        after = sum(val.values())
        if before > 0:
            twr *= after / before
            peak = max(peak, twr)
            mdd = min(mdd, twr / peak - 1)
    return {"final": sum(val.values()), "put": put, "mdd": mdd}


def main():
    _, r50 = tw_bars("0050", "2003-01-01")
    taiex, _ = tw_bars("TAIEX", "1999-01-01")
    rtx = taiex.pct_change().fillna(0)
    tw = pd.concat([rtx[rtx.index < r50.index[0]], r50[r50.index >= r50.index[0]]])
    tw = tw[~tw.index.duplicated()]
    tw[tw.abs() > 0.11] = 0.0
    spy, vt = us_adj("SPY", "1999-01-01"), us_adj("VT", "2008-01-01")
    f = fx()
    idx = tw.index[tw.index >= "1999-06-01"]
    out = {"made": time.strftime("%Y-%m-%d %H:%M"),
           "data": {"tw_first": str(tw.index[0].date()), "0050_first": str(r50.index[0].date()),
                    "spy_first": str(spy.index[0].date()), "vt_first": str(vt.index[0].date()),
                    "fx_first": str(f.index[0].date()), "last": str(idx[-1].date())}}
    print("資料", out["data"], flush=True)

    def twd(px):
        s = (px.reindex(idx, method="ffill") * f.reindex(idx, method="ffill")).dropna()
        return s.pct_change().fillna(0)

    rets = pd.DataFrame({"tw": tw.reindex(idx).fillna(0), "us": twd(spy), "world": twd(vt)}).fillna(0)
    rets["us"] = rets["us"] - (1 - (1 - DRAG["us"]) ** (1 / 252))
    rets["world"] = rets["world"] - (1 - (1 - DRAG["world"]) ** (1 / 252))
    have_world = pd.Timestamp(vt.index[0])

    # 00646 檢查：實際 vs SPY 換台幣扣 0.7%
    try:
        _, r646 = tw_bars("00646", "2014-12-01")
        a = r646[r646.index >= "2015-01-01"]
        b = rets["us"].reindex(a.index).fillna(0)
        yrs = len(a) / 252
        out["check_00646"] = {"from": str(a.index[0].date()), "actual_cagr": round(100 * (float((1 + a).prod()) ** (1 / yrs) - 1), 2),
                              "proxy_cagr": round(100 * (float((1 + b).prod()) ** (1 / yrs) - 1), 2)}
        print("00646 檢查", out["check_00646"], flush=True)
    except Exception as e:  # noqa: BLE001
        out["check_00646"] = {"error": type(e).__name__}

    mixes = {"100% 0050": {"tw": 1.0}, "0050 七成＋美股三成": {"tw": 0.7, "us": 0.3}, "0050 五成＋美股五成": {"tw": 0.5, "us": 0.5},
             "0050 七成＋全球三成": {"tw": 0.7, "world": 0.3}, "0050 五成＋全球五成": {"tw": 0.5, "world": 0.5}, "100% 美股（參考）": {"us": 1.0}}
    starts_all = pd.Series(idx, index=idx).groupby([idx.year, idx.month]).head(1)
    starts_all = [d for d in starts_all if d >= pd.Timestamp("2000-01-01")]
    res = {}
    for horizon in (60, 120):
        for name, w in mixes.items():
            st = [d for d in starts_all if ("world" not in w or d >= have_world + pd.Timedelta(days=30))]
            base_st = st
            rows = {}
            for d in base_st:
                o = sim(rets, w, d, horizon)
                b = sim(rets, {"tw": 1.0}, d, horizon)
                if o and b:
                    rows[str(d.date())] = (o["final"], b["final"], o["mdd"])
            if not rows:
                continue
            fin = np.array([v[0] for v in rows.values()]); bas = np.array([v[1] for v in rows.values()])
            res.setdefault(f"{horizon // 12} 年", {})[name] = {
                "starts": len(rows), "first_start": next(iter(rows)), "put": START_CASH + MONTHLY * (horizon - 1),
                "median_final": round(float(np.median(fin))), "worst_final": round(float(fin.min())),
                "worst_start": min(rows, key=lambda k: rows[k][0]),
                "loses_to_0050_pct": round(100 * float((fin < bas - 1).mean()), 1),
                "median_vs_0050_pct": round(100 * float(np.median(fin / bas - 1)), 1),
                "worst_window_mdd_pct": round(100 * min(v[2] for v in rows.values()), 1),
                "start_2000_01": rows.get(next((k for k in rows if k.startswith("2000-01")), ""), [None])[0],
                "start_2007_10": rows.get(next((k for k in rows if k.startswith("2007-10")), ""), [None])[0],
                "base_same_starts_median": round(float(np.median(bas))), "base_same_starts_worst": round(float(bas.min()))}
            print(horizon, name, json.dumps(res[f"{horizon // 12} 年"][name], ensure_ascii=False), flush=True)
    out["results"] = res
    # 全期間最大跌幅（時間加權）
    out["full_period_mdd"] = {}
    for name, w in mixes.items():
        s0 = pd.Timestamp("2000-01-03") if "world" not in w else have_world + pd.Timedelta(days=30)
        n = sum(1 for d in starts_all if d >= s0)
        o = sim(rets, w, s0, n)
        b = sim(rets, {"tw": 1.0}, s0, n)
        out["full_period_mdd"][name] = {"from": str(s0.date()), "mdd_pct": round(100 * o["mdd"], 1) if o else None,
                                        "mdd_0050_same_period_pct": round(100 * b["mdd"], 1) if b else None,
                                        "final": round(o["final"]) if o else None, "final_0050": round(b["final"]) if b else None,
                                        "put": o["put"] if o else None}
    print("全期間", json.dumps(out["full_period_mdd"], ensure_ascii=False), flush=True)
    os.makedirs("research/r15", exist_ok=True)
    json.dump(out, open("research/r15/results.json", "w"), ensure_ascii=False, indent=1)
    print("R15_DONE", flush=True)


if __name__ == "__main__":
    main()
