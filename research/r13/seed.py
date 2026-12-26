"""給模擬交易用的候選名單：2025 年以後任何一個訊號日，曾經是成交金額前 300 大（價格 10 元以上）的股票代號。
只存代號，不存原始資料。"""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
import run as r12  # noqa: E402
import pandas as pd  # noqa: E402

u = r12.universe()
R, C, M = r12.build_panels(u)
fd = r12.formation_dates(R.index[R.index >= "2025-01-01"])
pos = {d: i for i, d in enumerate(R.index)}
ever = set()
recent = set()
last = None
for d in fd:
    i0 = pos[d]
    liq = M.iloc[max(0, i0 - 19): i0 + 1].mean()
    ok = (liq >= 1e7) & (C.iloc[i0] >= 10)
    top = liq[ok[ok].index].sort_values(ascending=False).index[:300]
    ever |= set(top)
    if d >= pd.Timestamp("2026-07-01"):
        recent |= set(top)
    last = (str(d.date()), list(liq[ok[ok].index].sort_values(ascending=False).index[:200]))
alive = [s for s in sorted(ever) if C[s].last_valid_index() is not None and C[s].last_valid_index() >= R.index[-5]]
json.dump({"made_from": f"research r13 seed，2025/1～{R.index[-1].date()} 每個訊號日前 300 大，排除已停止交易",
           "ids": alive, "ids_recent_6m": [s for s in sorted(recent) if s in set(alive)], "last_top200_day": last[0], "last_top200": last[1]},
          open("research/r13/candidates.json", "w"), ensure_ascii=False, indent=0)
print("SEED", len(ever), len(alive), len(recent))
