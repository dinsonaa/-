#!/usr/bin/env python3
"""模擬交易對回測：每天用回測的程式重算一次，看實盤紀錄（docs/data/paper/log.csv）和回測對不對得上。

為什麼要做：模擬交易和回測各用一份程式算部位和損益，兩邊只要有一邊寫錯（日期對錯一天、
夜盤用錯合約、成本算錯），模擬成績就不能拿來跟回測比，「實盤跟回測差多少」也就沒有意義。
這支程式等資料都出來後（FinMind 的收盤、夜盤、費半），用回測那一份程式
（paper_backtest.run_etf、paper_lib.tx_daily／fut_signal、paper_port.run）重算每一天：

  部位：模擬當天開盤前寫下的部位，回測規則算出來是不是一樣。
  損益：同樣的部位，扣成本後的當天損益差多少（容許 0.02 個百分點，四捨五入和成本算法的小差別）。

每個策略的第一天只比部位：模擬從現金起算、第一天扣一次買進成本，回測是一路拿著過來的，損益本來就不一樣。
台指期隔夜策略今天收盤進、下個交易日開盤出，跟回測下一個交易日那一筆比。
資料還沒出來的日子記成「等資料」，不算對不上。

輸出 docs/data/paper/replay.json；health.py 有任何一筆對不上就標紅。
  python scripts/paper_replay.py            # 重算並寫檔
  python scripts/paper_replay.py --dry-run  # 只印出結果（分支測試用）
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_backtest as PB  # noqa: E402
import paper_lib as P  # noqa: E402
import paper_port as PP  # noqa: E402
import paper_trade as PT  # noqa: E402
import tw_calendar as cal  # noqa: E402

OUT = PT.OUT / "replay.json"
TOL = 0.02   # 損益容許差（百分點），再加上當天漲跌的 0.5%：
# 推薦標的的回測（paper_port.run）把買進成本記成負的現金，之後每天的漲跌會被放大約（1＋成本）倍，
# 00631L 跌 5% 的日子兩邊就差 0.013 個百分點，這不是算錯。
TOL_REL = 0.005


def compare(r: dict, pos_bt, net_bt: float | None, first: bool) -> dict:
    """回傳一筆比對結果。ok：True 對得上、False 對不上、None 等資料。"""
    out = {"date": r["date"], "strategy": r["strategy"], "label": PT.LABELS.get(r["strategy"], r["strategy"]),
           "paper_position": r["position"], "backtest_position": None if pos_bt is None else str(pos_bt),
           "paper_net_pct": float(r["net_pct"]) if r.get("net_pct") else None,
           "backtest_net_pct": None if net_bt is None else round(net_bt, 4), "ok": None, "note": ""}
    if pos_bt is None:
        out["note"] = "回測資料還沒出來"
        return out
    if str(pos_bt) != str(r["position"]):
        out.update(ok=False, note="部位不一樣")
        return out
    if first:
        out.update(ok=True, note="第一天只比部位（模擬從現金起算）")
        return out
    if out["paper_net_pct"] is None or net_bt is None:
        out.update(ok=True, note="部位一樣，損益還沒出來")
        return out
    diff = out["paper_net_pct"] - net_bt
    out["diff_pct"] = round(diff, 4)
    out["ok"] = abs(diff) <= TOL + TOL_REL * abs(net_bt)
    out["note"] = "部位、損益都一樣" if out["ok"] else f"損益差 {diff:+.4f} 個百分點"
    return out


def replay_etf(rows: list[dict], start: str) -> list[dict]:
    bars = P.etf_bars("0050", start)
    oi = P.foreign_oi(start)
    sigs = P.etf_signals(bars, oi)
    idx = {b["date"]: i for i, b in enumerate(bars)}
    runs = {k: PB.run_etf(bars, sigs[k])[0] for k in {r["strategy"] for r in rows}}
    out = []
    firsts: dict[str, str] = {}
    for r in sorted(rows, key=lambda x: x["date"]):
        k = r["strategy"]
        firsts.setdefault(k, r["date"])
        rets = runs[k]
        prev = cal.prev_trading_day(dt.date.fromisoformat(r["date"])).isoformat()
        if prev not in idx:
            out.append(compare(r, None, None, False))
            continue
        s = sigs[k][idx[prev]]
        pos = 1 if k == "hold" else (0 if s is None else s)
        net = rets[r["date"]] * 100 if r["date"] in rets else None
        out.append(compare(r, pos, net, r["date"] == firsts[k]))
    return out


def replay_fut(rows: list[dict], start: str) -> list[dict]:
    day, night = P.tx_sessions(start)
    tx = {x["date"]: x for x in P.tx_daily(day, night, "next_day")}
    sox = P.us_closes("^SOX", start)
    out = []
    for r in sorted(rows, key=lambda x: x["date"]):
        k, d = r["strategy"], r["date"]
        if k == "overnight":   # 今天收盤進、下個交易日開盤出 → 回測記在下個交易日
            row = tx.get(cal.next_trading_day(dt.date.fromisoformat(d)).isoformat())
            if not row:
                out.append(compare(r, None, None, False))
                continue
            c = P.fut_cost_pct(row["open"]) / 100
            out.append(compare(r, 1, (row["open"] / row["prev_close"] - 1 - 2 * c) * 100, False))
            continue
        row = tx.get(d)
        if not row or (k == "night_follow" and row["night_close"] is None):
            out.append(compare(r, None, None, False))
            continue
        s = P.fut_signal(k, row, P.us_last_pct_before(sox, d))
        c = P.fut_cost_pct(row["open"]) / 100
        net = (s * (row["close"] / row["open"] - 1) - 2 * c) * 100 if s else 0.0
        if k == "gap_fade" and not r["position"]:   # 開盤時才定、還沒補成績
            out.append(compare(r, None, None, False))
            continue
        out.append(compare(r, s, net, False))
    return out


def replay_port(rows: list[dict], start: str) -> list[dict]:
    data = PP.load(start)
    dates = sorted(data["0050"])
    out = []
    firsts: dict[str, str] = {}
    for k in sorted({r["strategy"] for r in rows}):
        rets, moves = PP.run(k, data, dates, dates[min(len(dates) - 1, 210)])
        held = {}
        cur = "cash"
        mv = {m["date"]: PT.one_asset(m["to"]) for m in moves}
        for d in dates:
            cur = mv.get(d, cur)
            held[d] = cur
        for r in sorted((x for x in rows if x["strategy"] == k), key=lambda x: x["date"]):
            firsts.setdefault(k, r["date"])
            d = r["date"]
            if d not in held:   # 今天的開盤價還沒進回測資料：用規則算今天開盤要換成什麼
                prev = [x for x in dates if x < d]
                if not prev or prev[-1] != cal.prev_trading_day(dt.date.fromisoformat(d)).isoformat():
                    out.append(compare(r, None, None, False))
                    continue
                tgt = PP.target(k, data, prev + [d], len(prev))
                pos = held[prev[-1]] if tgt is None else PT.one_asset(tgt)
                out.append(compare(r, pos, None, d == firsts[k]))
                continue
            out.append(compare(r, held[d], rets[d] * 100 if d in rets else None, d == firsts[k]))
    return out


def run() -> dict:
    log = [r for r in PT.read_log() if r["status"] in ("done", "pending")]
    t = PT.now()
    res: list[dict] = []
    errors: list[str] = []
    if log:
        first = min(r["date"] for r in log)
        start = (dt.date.fromisoformat(first) - dt.timedelta(days=420)).isoformat()
        for name, keys, fn in (("0050 策略", PT.ETF_KEYS, replay_etf), ("台指期策略", PT.FUT_KEYS, replay_fut),
                               ("推薦標的", PT.PORT_KEYS, replay_port)):
            rows = [r for r in log if r["strategy"] in keys]
            if not rows:
                continue
            try:
                res += fn(rows, start)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{name}重算失敗：{e}")
    bad = [x for x in res if x["ok"] is False]
    wait = [x for x in res if x["ok"] is None]
    good = [x for x in res if x["ok"] is True]
    return {"generated_at": t.isoformat(timespec="seconds"),
            "note": ("用回測那一份程式重算模擬交易的每一天：部位要一樣，扣成本後的損益差不超過 "
                     f"{TOL} 個百分點（再加當天漲跌的 {TOL_REL * 100:g}%）。每個策略第一天只比部位。等資料的不算對不上。"),
            "checked": len(res), "matched": len(good), "mismatched": len(bad), "waiting": len(wait),
            "errors": errors, "mismatches": bad,
            "latest": sorted(res, key=lambda x: (x["date"], x["strategy"]))[-len(PT.ALL_KEYS):]}


def main() -> int:
    out = run()
    print(f"比對 {out['checked']} 筆：對得上 {out['matched']}、對不上 {out['mismatched']}、等資料 {out['waiting']}")
    for e in out["errors"]:
        print("  !", e)
    for x in out["mismatches"]:
        print(f"  ✗ {x['date']} {x['strategy']}：模擬 {x['paper_position']} / {x['paper_net_pct']}，"
              f"回測 {x['backtest_position']} / {x['backtest_net_pct']}（{x['note']}）")
    if "--dry-run" in sys.argv:
        for x in out["latest"]:
            print(f"  {'✓' if x['ok'] else '…' if x['ok'] is None else '✗'} {x['date']} {x['strategy']}："
                  f"模擬 {x['paper_position']} / {x['paper_net_pct']}，回測 {x['backtest_position']} / {x['backtest_net_pct']}（{x['note']}）")
        return 0
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
