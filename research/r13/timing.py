"""第 13 輪之二：5 萬元起始＋每月 3,000 元買 0050，哪種進場方式比較好（規則跑之前就固定，見 PREREG_timing.md）。
只用 0050 日線＋除息（FinMind 2 次）。2025-06-18 分割那天的報酬當 0。結果寫到 research/r13/timing.json。"""
import json, os, sys, time
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
import run as r12  # noqa: E402

FEE = 0.001425 * 0.28   # 電子下單 2.8 折（使用者的券商，文章數字，未向券商確認）
FEE_MIN = 1.0           # 最低 1 元
SLIP = 0.001            # 滑價 0.1%
START_CASH, MONTHLY = 50000.0, 3000.0


def load_0050():
    p = r12.fm("TaiwanStockPrice", data_id="0050", start_date="2003-01-01", end_date=r12.END)
    d = r12.fm("TaiwanStockDividendResult", data_id="0050", start_date="2003-01-01", end_date=r12.END)
    df = pd.DataFrame(p)
    df["date"] = pd.to_datetime(df["date"])
    c = df.drop_duplicates("date").set_index("date")["close"].astype(float).sort_index()
    c = c[c > 0]
    r = c.pct_change().fillna(0)
    for x in d:
        try:
            dt = pd.Timestamp(x["date"]); bp = float(x["before_price"]); ap = float(x["after_price"])
        except Exception:
            continue
        if dt in c.index and bp > 0 and ap > 0:
            i = c.index.get_loc(dt)
            if i > 0:
                r.iloc[i] = c.iloc[i] / c.iloc[i - 1] * (bp / ap) - 1
    bad = r.abs() > 0.11
    print("0050 超過 11% 的日子（分割）：", [str(x.date()) for x in r.index[bad]], flush=True)
    r[bad] = 0.0
    tr = (1 + r).cumprod()          # 含息還原的「總報酬價格」，一股的價值變化
    # 交易用的價格：用還原後價格換算回最後一天的實際股價尺度（只影響零股能買幾股，不影響報酬）
    px = tr / tr.iloc[-1] * c.iloc[-1]
    return px


def simulate(px, start_i, months, rule, rate):
    idx = px.index
    end_day = idx[start_i] + pd.DateOffset(months=months)
    days = idx[(idx >= idx[start_i]) & (idx < end_day)]
    if days[-1] < end_day - pd.Timedelta(days=10):
        return None
    month_first = set(pd.Series(days, index=days).groupby([days.year, days.month]).head(1))
    hi252 = px.rolling(252, min_periods=60).max()
    ma200 = px.rolling(200, min_periods=120).mean()
    cash, shares, pending = 0.0, 0.0, []
    last_buy, longest_wait, waited_from = None, 0, None
    k = 0
    for d in days:
        p = px[d]
        cash *= (1 + rate) ** (1 / 252)
        if d in month_first:
            k += 1
            if k == 1:
                if rule == "split3":
                    pending = [START_CASH / 3] * 3
                else:
                    cash += START_CASH
            else:
                cash += MONTHLY
            if rule == "split3" and pending:
                cash += pending.pop(0)
        buy = False
        if rule in ("now", "split3"):
            buy = cash > 0
        elif rule.startswith("dip"):
            x = int(rule[3:]) / 100
            buy = cash > 0 and pd.notna(hi252[d]) and p <= hi252[d] * (1 - x)
        elif rule == "ma200":
            buy = cash > 0 and pd.notna(ma200[d]) and p > ma200[d]
        if cash > 0 and waited_from is None:
            waited_from = d
        if buy:
            cost_px = p * (1 + SLIP)
            n = int(cash / (cost_px * (1 + FEE)))
            while n > 0 and n * cost_px + max(FEE_MIN, n * cost_px * FEE) > cash:
                n -= 1
            if n > 0:
                spend = n * cost_px + max(FEE_MIN, n * cost_px * FEE)
                cash -= spend
                shares += n
                if waited_from is not None:
                    longest_wait = max(longest_wait, (d - waited_from).days)
                waited_from = None if cash < px[d] else d
                last_buy = d
    if waited_from is not None:
        longest_wait = max(longest_wait, (days[-1] - waited_from).days)
    return {"final": shares * px[days[-1]] + cash, "cash_left": cash, "longest_wait_days": longest_wait,
            "contributed": START_CASH + MONTHLY * (k - 1)}


def main():
    px = load_0050()
    print(f"0050：{px.index[0].date()}～{px.index[-1].date()}，{len(px)} 天", flush=True)
    rules = ["now", "split3", "dip5", "dip10", "dip20", "ma200"]
    names = {"now": "一次買（每月 3,000 也馬上買）", "split3": "5 萬分 3 個月買", "dip5": "等比一年高點跌 5% 才買",
             "dip10": "等跌 10% 才買", "dip20": "等跌 20% 才買", "ma200": "股價在 200 日均線之上才買"}
    idx = px.index
    starts = [i for i, d in enumerate(idx) if i == 0 or idx[i - 1].month != d.month]
    starts = [i for i in starts if i >= 252]   # 前一年留給高點和均線
    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "first": str(idx[0].date()), "last": str(idx[-1].date()),
           "fee": "0.1425%×2.8 折，最低 1 元；滑價 0.1%；只買不賣，期末照市價算", "results": []}
    for months in (60, 120):
        for rate in (0.0, 0.015):
            res = {r: {} for r in rules}
            for si in starts:
                row = {r: simulate(px, si, months, r, rate) for r in rules}
                if row["now"] is None:
                    continue
                for r in rules:
                    res[r][str(idx[si].date())] = row[r]
            n = len(res["now"])
            base = np.array([res["now"][k]["final"] for k in res["now"]])
            for r in rules:
                v = np.array([res[r][k]["final"] for k in res["now"]])
                waits = [res[r][k]["longest_wait_days"] for k in res["now"]]
                out["results"].append({
                    "horizon_years": months // 12, "cash_rate": rate, "rule": r, "name": names[r], "start_months": n,
                    "independent_windows": round(len(idx) / 252 / (months / 12), 1),
                    "contributed": res["now"][next(iter(res["now"]))]["contributed"],
                    "median_final": round(float(np.median(v))), "p10_final": round(float(np.percentile(v, 10))),
                    "worst_final": round(float(v.min())), "best_final": round(float(v.max())),
                    "beats_now_pct": round(float((v > base + 1).mean() * 100), 1) if r != "now" else None,
                    "median_vs_now_pct": round(float(np.median(v / base - 1) * 100), 2) if r != "now" else None,
                    "longest_wait_days_max": int(max(waits)), "longest_wait_days_median": int(np.median(waits)),
                    "cash_left_median": round(float(np.median([res[r][k]["cash_left"] for k in res["now"]])))})
                print(json.dumps(out["results"][-1], ensure_ascii=False), flush=True)
    json.dump(out, open("research/r13/timing.json", "w"), ensure_ascii=False, indent=1)
    print("TIMING_DONE", flush=True)


if __name__ == "__main__":
    main()
