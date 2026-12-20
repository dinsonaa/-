#!/usr/bin/env python3
"""推薦標的回測：0050 以外的候選（高股息、正 2、台積電、美債）和幾個組合，扣成本後和 0050 比。

事先定好的規則（看到結果之前寫好）：
- 2018-01 起（美債 ETF 00679B 2017 年上市，要先有半年資料）。開發期 2018–2021，保留期 2022 以後。
- 前一天收盤決定，今天開盤成交。手續費 0.1425%（兩邊）＋每邊 1 個升降單位；
  賣出稅：股票 0.3%、股票 ETF 0.1%、債券 ETF 免稅。
- 台積電相關的策略標成「事後挑的」：我們本來就知道台積電這幾年大漲，成績會偏好看，不能當推薦依據。
- 推薦組合：開發期和保留期都贏過 0050（或回落明顯比較小、報酬差不多），而且不是事後挑的。

結果寫到 docs/data/paper/picks.json、picks.md。
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402
import paper_port as PP  # noqa: E402
import tw_calendar as cal  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "paper"
START, SPLIT = "2018-01-02", "2022-01-01"


def part(rets: dict[str, float], a: str, b: str = "9999") -> list[float]:
    return [rets[d] for d in sorted(rets) if a <= d < b]


def main() -> int:
    data = PP.load("2014-01-01")
    for a, s in data.items():
        ev = [(d, round(b["event_ratio"], 4)) for d, b in s.items() if b["event_ratio"] < 1]
        big = [(d, round(b["raw_open"] / s[p]["raw_close"], 3)) for p, d, b in
               ((p, d, s[d]) for p, d in zip(sorted(s), sorted(s)[1:])) if abs(b["raw_open"] / s[p]["raw_close"] / b["event_ratio"] - 1) > 0.15]
        print(a, PP.ASSETS[a], len(s), min(s) if s else "-", "除權息/分割", len(ev), [e for e in ev if e[1] < 0.8], "異常跳空", big[:5], flush=True)
    dates = sorted(data["0050"])
    out = []
    runs = {}
    for k, (label, hind) in PP.STRATS.items():
        start = START
        if k.startswith("bh_"):
            a = k[3:]
            first = min((d for d in data[a] if d >= START), default=None)
            if not first:
                continue
            start = first
        rets, moves = PP.run(k, data, dates, start)
        runs[k] = (rets, moves, start)
    base = runs["bh_0050"][0]
    for k, (rets, moves, start) in runs.items():
        label, hind = PP.STRATS[k]
        row = {"key": k, "label": label, "hindsight": hind, "start": start, "switches": len(moves)}
        for tag, a, b in (("full", start, "9999"), ("dev", start, SPLIT), ("holdout", max(start, SPLIT), "9999")):
            r, bs = part(rets, a, b), part(base, a, b)
            s = P.stats(r)
            s["base"] = P.stats(bs)
            s["t_vs_0050"] = P.tstat_diff(r, bs)
            row[tag] = s
        yrs = {}
        for d, r in sorted(rets.items()):
            yrs.setdefault(d[:4], 1.0)
            yrs[d[:4]] *= 1 + r
        row["by_year_pct"] = {y: round((v - 1) * 100, 1) for y, v in yrs.items()}
        nxt = cal.next_trading_day(dt.date.fromisoformat(dates[-1])).isoformat()
        t = PP.target(k, data, dates + [nxt], len(dates))
        row["next_open_target"] = t
        row["holding_now"] = moves[-1]["to"] if moves else None
        out.append(row)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "picks.json").write_text(json.dumps({"generated_at": dt.datetime.now(P.TZ).isoformat(timespec="seconds"),
                                                "start": START, "split": SPLIT, "data_end": dates[-1], "results": out},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [f"# 推薦標的回測（{START[:4]}–{dates[-1]}，扣成本）", "",
             "| 策略 | 起 | 年化% | 波動% | 夏普 | 最大回落% | 換倉次 | 開發期年化% | 同期0050 | 保留期年化% | 同期0050 | 對0050 t | 事後挑 |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in out:
        f, d, h = r["full"], r["dev"], r["holdout"]
        lines.append(f"| {r['label']} | {r['start'][:7]} | {f.get('cagr_pct')} | {f.get('vol_pct')} | {f.get('sharpe')} | {f.get('max_dd_pct')} | "
                     f"{r['switches']} | {d.get('cagr_pct')} | {d['base'].get('cagr_pct')} | {h.get('cagr_pct')} | {h['base'].get('cagr_pct')} | "
                     f"{f.get('t_vs_0050')} | {'是' if r['hindsight'] else ''} |")
    lines += ["", "## 每年報酬%"]
    for r in out:
        lines.append(f"- {r['key']}: {r['by_year_pct']}；現在拿 {r['holding_now']}；下個開盤目標 {r['next_open_target']}")
    (OUT / "picks.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
