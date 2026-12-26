"""對照：研究版程式在 2026-12-11 訊號日選出的前 10 名（給模擬交易對答案用）。"""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
import run as r12  # noqa: E402
import importlib.util  # noqa: E402
_s = importlib.util.spec_from_file_location("small", os.path.join(os.path.dirname(__file__), "small.py"))
sm = importlib.util.module_from_spec(_s); _s.loader.exec_module(sm)
u = r12.universe()
R, C, M = r12.build_panels(u)
fd = r12.formation_dates(R.index[R.index >= "2026-10-01"])
sig = r12.sur_signal(u, fd)
pos = {d: i for i, d in enumerate(R.index)}
d = fd[-1]
i0 = pos[d]
hist = C.iloc[max(0, i0 - 249): i0 + 1]
liq = M.iloc[max(0, i0 - 19): i0 + 1].mean()
ok = (liq >= 1e7) & (C.iloc[i0] >= 10) & (hist.notna().sum() >= 240)
big = liq[ok[ok].index].sort_values(ascending=False).index[:200]
s = sig.loc[d].reindex(big).dropna().sort_values(ascending=False)
out = {"formation_day": str(d.date()), "eligible": int(ok.sum()), "with_signal": int(len(s)),
       "top10": [[k, round(float(v), 3)] for k, v in s.head(10).items()]}
json.dump(out, open("research/r13/parity.json", "w"), ensure_ascii=False, indent=0)
print("PARITY", json.dumps(out, ensure_ascii=False))
