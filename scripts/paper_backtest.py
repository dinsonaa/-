#!/usr/bin/env python3
"""模擬交易回測：幾個可以測的策略，扣掉真實成本後，跟「買進持有 0050」和「什麼都不做」比。

事先定好的規則（看到結果之前就寫好，避免事後挑）：
- 資料 2015-01 起到最近一個交易日。前半段 2015–2020 當「開發期」，後半段 2021 以後當「保留期」。
- 一個策略要算「有用」：扣成本後兩段都賺錢，而且保留期的表現贏過同期間的基準（0050 策略比買進持有，
  期貨策略比空手 0）。
- 0050 策略：當天收盤後決定，隔天開盤成交（不能用收盤價當成交價）。成本：手續費 0.1425%（兩邊）、
  ETF 證交稅 0.1%（賣出）、每邊滑價 1 個升降單位；開盤就漲停買不到、跌停賣不掉。
- 台指期策略：用開盤前就知道的資料決定，08:45 開盤進、13:45 收盤出（隔夜策略是收盤進、隔天開盤出）。
  成本每邊 0.01%（手續費＋期交稅）＋1 點滑價。報酬以 1 倍名目本金計（例如 100 萬本金配 2–3 口微台）。
- 參數有好幾個可選的（均線天數）時，另做「往前走」：每年只用前 3 年的成績挑參數，用在下一年。

結果寫到 docs/data/paper/backtest.json 和 backtest.md。只在分支上跑，不動 main 的任何資料。
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "paper"
FETCH_START = "2014-01-01"
EVAL_START = "2015-01-01"
SPLIT = "2021-01-01"


def run_etf(bars: list[dict], sig: list[int | None]) -> tuple[dict[str, float], list[dict]]:
    """回傳 {日期: 當天報酬} 與每筆交易。pos＝前一天收盤時手上有沒有 0050。"""
    rets, trades = {}, []
    pos, entry = 0, None
    eq = 1.0
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]
        want = sig[i - 1] if sig[i - 1] is not None else 0
        m = 1 + pos * (b["adj_open"] / p["adj_close"] - 1)
        if want != pos:
            gap = b["raw_open"] / (p["raw_close"] * b["event_ratio"]) - 1
            blocked = (want == 1 and gap >= 0.095) or (want == 0 and gap <= -0.095)
            if not blocked:
                side = "buy" if want == 1 else "sell"
                m *= 1 - P.etf_cost_pct(b["raw_open"], side) / 100
                if want == 1:
                    entry = {"in": b["date"], "eq": eq}  # 買進前的淨值，買進成本算在這筆交易裡
                pos = want
                if want == 0 and entry:
                    trades.append({"in": entry["in"], "out": b["date"], "net_pct": round((eq * m / entry["eq"] - 1) * 100, 3)})
                    entry = None
        m *= 1 + pos * (b["adj_close"] / b["adj_open"] - 1)
        eq *= m
        rets[b["date"]] = m - 1
    if entry:
        trades.append({"in": entry["in"], "out": None, "net_pct": round((eq / entry["eq"] - 1) * 100, 3)})
    return rets, trades


def slice_rets(rets: dict[str, float], a: str, b: str = "9999") -> list[float]:
    return [rets[d] for d in sorted(rets) if a <= d < b]


def trade_stats(trades: list[dict], a: str, b: str = "9999") -> dict:
    t = [x for x in trades if a <= x["in"] < b]
    if not t:
        return {"trades": 0}
    w = [x["net_pct"] for x in t]
    return {"trades": len(t), "win_rate_pct": round(sum(x > 0 for x in w) / len(w) * 100, 1),
            "avg_net_pct": round(sum(w) / len(w), 3)}


def summarize(name: str, label: str, rets: dict[str, float], base: dict[str, float], trades: list[dict],
              start: str, kind: str) -> dict:
    out = {"key": name, "label": label, "kind": kind, "start": start}
    for tag, a, b in (("full", start, "9999"), ("dev", start, SPLIT), ("holdout", max(start, SPLIT), "9999")):
        r = slice_rets(rets, a, b)
        bs = slice_rets(base, a, b) if base else [0.0] * len(r)
        s = P.stats(r)
        s["base"] = P.stats(bs) if base else {"total_pct": 0.0, "cagr_pct": 0.0, "sharpe": None, "max_dd_pct": 0.0}
        s["t_vs_base"] = P.tstat_diff(r, bs)
        s.update(trade_stats(trades, a, b))
        out[tag] = s
    d, h = out["dev"], out["holdout"]
    beats = (h.get("cagr_pct") or -99) > (h["base"].get("cagr_pct") or 0) if kind == "etf" else (h.get("total_pct") or -99) > 0
    out["passes"] = bool((d.get("total_pct") or -1) > 0 and (h.get("total_pct") or -1) > 0 and beats)
    years = {}
    for dte, r in sorted(rets.items()):
        if dte < start:
            continue
        years.setdefault(dte[:4], 1.0)
        years[dte[:4]] *= 1 + r
    out["by_year_pct"] = {y: round((v - 1) * 100, 2) for y, v in years.items()}
    return out


def walk_forward(series: dict[str, dict[str, float]], first_year: int, last_year: int) -> tuple[dict[str, float], dict]:
    picks, out = {}, {}
    for y in range(first_year, last_year + 1):
        best, best_s = None, None
        for k, rets in series.items():
            s = P.stats(slice_rets(rets, f"{y - 3}-01-01", f"{y}-01-01")).get("sharpe")
            if s is not None and (best_s is None or s > best_s):
                best, best_s = k, s
        picks[str(y)] = best
        for d, r in series[best].items():
            if d.startswith(str(y)):
                out[d] = r
    return out, picks


def main() -> int:
    log = lambda m: print(m, flush=True)  # noqa: E731
    # ---------- 資料
    bars = P.etf_bars("0050", FETCH_START)
    log(f"0050 {len(bars)} 天 {bars[0]['date']}–{bars[-1]['date']}；除息／分割 {sum(b['event_ratio'] < 1 for b in bars)} 次")
    oi = P.foreign_oi(FETCH_START)
    log(f"外資台指期淨部位 {len(oi)} 天 {min(oi) if oi else '-'}–{max(oi) if oi else '-'}")
    day, night = P.tx_sessions(FETCH_START)
    conv = P.night_convention(day, night)
    log(f"夜盤日期檢查：{conv}")
    tx = [r for r in P.tx_daily(day, night, conv["night_belongs_to"] or "next_day") if r["date"] >= EVAL_START]
    log(f"台指期 {len(tx)} 天，有夜盤的 {sum(r['night_close'] is not None for r in tx)} 天")
    sox = P.us_closes("^SOX", FETCH_START)
    log(f"費半 {len(sox)} 天")
    taiex = {r["date"]: r for r in P.fm("TaiwanStockPrice", "TAIEX", FETCH_START) if r.get("close")}

    results = []
    # ---------- 0050 策略
    sigs = P.etf_signals(bars, oi)
    runs = {k: run_etf(bars, v) for k, v in sigs.items()}
    base = runs["hold"][0]
    labels = {"hold": "買進持有 0050（基準）", "ma20": "0050 站上月線（20 日均線）才拿", "ma60": "0050 站上季線（60 日均線）才拿",
              "ma120": "0050 站上半年線才拿", "ma200": "0050 站上 200 日均線才拿",
              "oi_vs_ma60": "外資台指期淨部位比 60 日平均沒那麼空才拿 0050",
              "oi_gt_-85000": "外資台指期淨空單少於 8.5 萬口才拿 0050（看板規則）"}
    for k in ("hold", "ma20", "ma60", "ma120", "ma200", "oi_vs_ma60", "oi_gt_-85000"):
        start = EVAL_START
        if k.startswith("oi"):
            first = next((bars[i]["date"] for i, s in enumerate(sigs[k]) if s is not None), None)
            if not first:
                continue
            start = max(EVAL_START, first)
        results.append(summarize(k, labels[k], runs[k][0], None if k == "hold" else base, runs[k][1], start, "etf"))
    wf, picks = walk_forward({k: runs[k][0] for k in ("ma20", "ma60", "ma120", "ma200")}, 2018, int(bars[-1]["date"][:4]))
    r = summarize("ma_walkforward", "0050 均線天數每年用前 3 年挑（往前走）", wf, base, [], "2018-01-01", "etf")
    r["picks"] = picks
    results.append(r)

    # ---------- 台指期策略
    sox_by_day = {r["date"]: P.us_last_pct_before(sox, r["date"]) for r in tx}
    fut = {"overnight": {}, "intraday_long": {}, "night_follow": {}, "sox_follow": {}, "gap_fade": {}}
    ftrades = {k: [] for k in fut}
    for row in tx:
        c = P.fut_cost_pct(row["open"]) / 100
        on = row["open"] / row["prev_close"] - 1 - 2 * c
        fut["overnight"][row["date"]] = on
        ftrades["overnight"].append({"in": row["date"], "net_pct": on * 100})
        il = row["close"] / row["open"] - 1 - 2 * c
        fut["intraday_long"][row["date"]] = il
        ftrades["intraday_long"].append({"in": row["date"], "net_pct": il * 100})
        for k in ("night_follow", "sox_follow", "gap_fade"):
            s = P.fut_signal(k, row, sox_by_day[row["date"]])
            r_ = s * (row["close"] / row["open"] - 1) - 2 * c if s else 0.0
            fut[k][row["date"]] = r_
            if s:
                ftrades[k].append({"in": row["date"], "net_pct": r_ * 100})
    flabels = {"overnight": "台指期只抱夜間：收盤買、隔天開盤賣", "intraday_long": "台指期只做日盤多單：開盤買、收盤賣（對照）",
               "night_follow": "跟夜盤方向（夜盤漲跌 ≥0.5%）開盤進、收盤出＝94.5% 那個訊號實際拿來交易",
               "sox_follow": "跟費半方向（漲跌 ≥1%）開盤進、收盤出", "gap_fade": "反向操作開盤跳空（≥0.5%）開盤進、收盤出"}
    for k, rets in fut.items():
        results.append(summarize(k, flabels[k], rets, None, ftrades[k], tx[0]["date"], "fut"))

    # ---------- 94.5% 重算：夜盤方向猜加權指數開盤跳空 vs 開盤後走勢
    hit = {"gap": [], "open_to_close": [], "tx_open_to_close": []}
    ds = sorted(taiex)
    pos_of = {d: i for i, d in enumerate(ds)}
    for row in tx:
        if row["night_close"] is None:
            continue
        x = (row["night_close"] / row["prev_close"] - 1) * 100
        if abs(x) < 0.5:
            continue
        t = taiex.get(row["date"])
        i = pos_of.get(row["date"], -1)
        if t and i > 0:
            pc = float(taiex[ds[i - 1]]["close"])
            o, cl = float(t["open"]), float(t["close"])
            hit["gap"].append((o > pc) == (x > 0))
            hit["open_to_close"].append((cl > o) == (x > 0))
        hit["tx_open_to_close"].append((row["close"] > row["open"]) == (x > 0))
    replicate = {k: {"days": len(v), "hit_pct": round(sum(v) / len(v) * 100, 1) if v else None} for k, v in hit.items()}
    log(f"夜盤方向命中：{replicate}")

    OUT.mkdir(parents=True, exist_ok=True)
    payload = {"generated_at": dt.datetime.now(P.TZ).isoformat(timespec="seconds"), "eval_start": EVAL_START, "split": SPLIT,
               "data_end": bars[-1]["date"], "night_convention": conv, "night_signal_hits": replicate,
               "costs": {"etf_fee_pct": P.STOCK_FEE, "etf_tax_pct": P.ETF_TAX, "etf_slip": "1 tick/side",
                         "fut_fee_tax_pct_per_side": P.FUT_FEE_TAX, "fut_slip_pts_per_side": P.FUT_SLIP_PTS},
               "paper_capital": P.PAPER_CAPITAL, "results": results}
    (OUT / "backtest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = [f"# 模擬交易回測（{EVAL_START[:4]}–{bars[-1]['date']}，扣成本）", "",
             f"開發期 {EVAL_START[:4]}–2020、保留期 2021–{bars[-1]['date'][:4]}。本金 {P.PAPER_CAPITAL:,} 元。", "",
             "| 策略 | 全期年化% | 最大回落% | 交易次數 | 勝率% | 每筆淨% | 開發期總% | 保留期總% | 保留期基準總% | 對基準 t | 通過 |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        f, d, h = r["full"], r["dev"], r["holdout"]
        lines.append(f"| {r['label']} | {f.get('cagr_pct')} | {f.get('max_dd_pct')} | {f.get('trades', '-')} | {f.get('win_rate_pct', '-')} | "
                     f"{f.get('avg_net_pct', '-')} | {d.get('total_pct')} | {h.get('total_pct')} | {h['base'].get('total_pct')} | "
                     f"{f.get('t_vs_base')} | {'✓' if r['passes'] else '✗'} |")
    lines += ["", f"夜盤日期：{conv}", "", f"夜盤方向（≥0.5%）命中：{replicate}"]
    (OUT / "backtest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
