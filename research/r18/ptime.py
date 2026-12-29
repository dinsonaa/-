"""第 18 輪：FinMind 月營收的 create_time 能不能說明研究用的是不是「當時看得到」的數字。
只讀第 12 輪快取的原始資料，不再抓 FinMind。結果（只有統計）寫到 research/r18/ptime.json。

1. 全部月營收紀錄：create_time 和法定期限（次月 10 日）差幾天，依營收年份分組。
2. 研究的 5 檔（2012 起每月 10 日後第一個交易日、大型股前 200 大裡意外最高的 5 檔）：
   用到的那筆營收，create_time 是不是在形成日之後（＝形成日當時可能還看不到，或之後被改過重建）。
3. 同樣看形成日當天前 200 大裡所有有訊號的股票。"""
import collections, json, os, sys, time
import pandas as pd

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "r12"))
os.environ.setdefault("R12_STOP_UTC", "2099-01-01 00:00")
import run as r12  # noqa: E402
import importlib.util  # noqa: E402
_s = importlib.util.spec_from_file_location("r14", os.path.join(HERE, "..", "r14", "run.py"))
r14 = importlib.util.module_from_spec(_s); _s.loader.exec_module(r14)
bk, r13 = r14.bk, r14.r13


def deadline(y, m):
    y2, m2 = (y + 1, 1) if m == 12 else (y, m + 1)
    return pd.Timestamp(y2, m2, 10)


def main():
    out = {"made": time.strftime("%Y-%m-%d %H:%M")}
    u = r12.universe()
    ct = {}          # (sid, ym) -> create_time
    lag_by_year = collections.defaultdict(list)
    ct_counts = collections.Counter()
    missing = 0
    for sid in u["ids"]:
        for x in r12.load("rev", sid) or []:
            try:
                y, m = int(x["revenue_year"]), int(x["revenue_month"])
            except (KeyError, TypeError, ValueError):
                continue
            c = x.get("create_time")
            if not c:
                missing += 1
                continue
            t = pd.Timestamp(str(c)[:10])
            ct[(sid, y * 12 + m - 1)] = t
            ct_counts[str(t.date())] += 1
            lag_by_year[y].append((t - deadline(y, m)).days)
    yr = {}
    for y in sorted(lag_by_year):
        s = pd.Series(lag_by_year[y])
        yr[str(y)] = {"n": int(len(s)), "by_deadline_pct": round(100 * (s <= 0).mean(), 1),
                      "within_5d_after_pct": round(100 * ((s > 0) & (s <= 5)).mean(), 1),
                      "over_30d_after_pct": round(100 * (s > 30).mean(), 1), "median_days": float(s.median())}
    out["records"] = len(ct)
    out["missing_create_time"] = missing
    out["lag_vs_deadline_by_revenue_year"] = yr
    out["most_common_create_dates"] = ct_counts.most_common(8)

    R, C, M = r12.build_panels(u)
    R = R.where(~(R.abs() > r13.LIMIT), 0.0)
    fd = bk.fdates_after(R.index[R.index >= "2012-01-01"], 10)
    steps = bk.prep2(R, C, M, r12.sur_signal(u, fd), fd)
    for name, k in (("top5", 5), ("all_with_signal_top200", None)):
        n = late = nod = 0
        late_by_year = collections.Counter()
        n_by_year = collections.Counter()
        days_late = []
        for j, st in enumerate(steps):
            if st is None:
                continue
            f = fd[j]
            ym = f.year * 12 + f.month - 1 - 1
            for sid in (st["rank"][:k] if k else st["rank"]):
                t = ct.get((sid, ym))
                n += 1
                n_by_year[f.year] += 1
                if t is None:
                    nod += 1
                elif t > f:
                    late += 1
                    late_by_year[f.year] += 1
                    days_late.append((t - f).days)
        out[name] = {"used": n, "no_create_time": nod, "created_after_formation": late,
                     "created_after_formation_pct": round(100 * late / n, 2) if n else None,
                     "median_days_after_if_late": float(pd.Series(days_late).median()) if days_late else None,
                     "late_pct_by_year": {str(y): round(100 * late_by_year[y] / n_by_year[y], 1) for y in sorted(n_by_year)}}
        print(name, out[name], flush=True)
    json.dump(out, open(os.path.join(HERE, "ptime.json"), "w"), ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in out.items() if k != "lag_vs_deadline_by_revenue_year"}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
