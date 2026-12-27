"""第 16 輪檢查：用另一種方法重算幾個關鍵數字。結果寫到 research/r16/audit.json。
1. 0050 2012–2023 含息年化：用 FinMind 的股利公告（TaiwanStockDividend 現金股利）在除息日用收盤價再投入，和研究用的參考價還原法比。
2. 0050＋5 檔搭配的最大跌幅：第 14 輪用的是含存入的錢的市值路徑（會低估跌幅），這裡改用時間加權。"""
import json, os, sys, time
import numpy as np
import pandas as pd

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
os.environ.setdefault("R12_GAP", "3")
import run as r12  # noqa: E402
import importlib.util  # noqa: E402
_s = importlib.util.spec_from_file_location("r14", os.path.join(HERE, "..", "r14", "run.py"))
r14 = importlib.util.module_from_spec(_s); _s.loader.exec_module(r14)
bk, sm, r13 = r14.bk, r14.sm, r14.r13


def tr_0050_by_dividends(a="2012-01-01", b="2023-12-31"):
    p = pd.DataFrame(r12.fm("TaiwanStockPrice", data_id="0050", start_date="2011-12-01", end_date="2024-02-29"))
    p["date"] = pd.to_datetime(p["date"]); c = p.drop_duplicates("date").set_index("date")["close"].astype(float).sort_index()
    dv = r12.fm("TaiwanStockDividend", data_id="0050", start_date="2011-01-01", end_date="2024-12-31")
    cash = {}
    for x in dv:
        d = x.get("CashExDividendTradingDate") or ""
        amt = float(x.get("CashEarningsDistribution") or 0) + float(x.get("CashStatutorySurplus") or 0)
        if d and amt > 0:
            cash[pd.Timestamp(d)] = cash.get(pd.Timestamp(d), 0) + amt
    c = c[(c.index >= a) & (c.index <= b)]
    sh = 1.0
    for d, px in c.items():
        if d in cash:
            sh += sh * cash[d] / px          # 除息日用收盤價把股利買回 0050
    yrs = (c.index[-1] - c.index[0]).days / 365.25
    return {"from": str(c.index[0].date()), "to": str(c.index[-1].date()), "dividends_found": len(cash),
            "cagr_pct": round(100 * ((sh * c.iloc[-1] / c.iloc[0]) ** (1 / yrs) - 1), 2)}


def main():
    out = {"made": time.strftime("%Y-%m-%d %H:%M")}
    try:
        out["0050_tr_by_dividends"] = tr_0050_by_dividends()
        out["0050_tr_by_dividends_same_window_as_research"] = tr_0050_by_dividends("2012-01-13", "2024-01-12")
    except Exception as e:  # noqa: BLE001
        out["0050_tr_by_dividends"] = {"error": f"{type(e).__name__} {e}"[:200]}
    print("0050", out["0050_tr_by_dividends"], flush=True)
    u = r12.universe()
    R, C, M = r12.build_panels(u)
    R = R.where(~(R.abs() > r13.LIMIT), 0.0)
    etf_r = r13.etf_returns(R.index)
    fd = bk.fdates_after(R.index[R.index >= "2012-01-01"], 10)
    steps = bk.prep2(R, C, M, r12.sur_signal(u, fd), fd)
    er = bk.er_for(steps, R, etf_r)
    dev_len = sum(1 for s in steps if s is not None and str(s["ent"].date()) <= r13.DEV_END)
    full = r14.sim_path(steps, er, length=dev_len)
    out["0050_twr_research_2012_2023"] = bk.cagr(x[2] for x in full["ret"])
    res = {}
    for w in (0.0, 0.1, 0.2, 0.3, 0.5):
        sat = r14.sim_path(steps, er, length=dev_len, cash0=sm.START_CASH * w, monthly=sm.MONTHLY * w) if w else None
        twr, peak, mdd, prevS, prevE = 1.0, 1.0, 0.0, 0.0, 0.0
        rs = []
        for i, (d, E, _) in enumerate([(p[0], p[2], None) for p in full["path"]]):
            add = sm.START_CASH if i == 0 else sm.MONTHLY
            S = sat["path"][i][1] if sat else 0.0
            pre = prevS + w * add + (1 - w) * (prevE + add)
            now = S + (1 - w) * E
            r = now / pre - 1 if pre > 0 else 0.0
            rs.append(r)
            twr *= 1 + r; peak = max(peak, twr); mdd = min(mdd, twr / peak - 1)
            prevS, prevE = S, E
        res[f"{int(w * 100)}%"] = {"twr_mdd_monthly_pct": round(100 * mdd, 1), "twr_cagr": bk.cagr(rs)}
        print(w, res[f"{int(w * 100)}%"], flush=True)
    out["core_satellite_twr"] = res
    os.makedirs("research/r16", exist_ok=True)
    json.dump(out, open("research/r16/audit.json", "w"), ensure_ascii=False, indent=1)
    print("AUDIT_DONE", flush=True)


if __name__ == "__main__":
    main()
