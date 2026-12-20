"""今日 5 檔的停利停損回測：用過去 60 個交易日的 1 分 K，重演「進場後先碰到停利還是停損」。

做法（只做多，先買後賣的當沖）：
- 每天 09:05～12:30，每 5 分鐘在那根 1 分 K 的開盤價進場一次（60 天約 2,500 次，全是真實走勢，不是亂數模擬）
- 往後逐根 1 分 K 看先碰停利還是停損；同一根同時碰到兩邊時，保守算停損
- 13:24 還沒碰到就用那根收盤價出場（當沖要在收盤前了結）
- 成本：手續費 0.1425% × 2（未打折）+ 當沖證交稅 0.15% + 滑價每邊「0.1% 和半個跳動單位取大的」
  （市價買在賣價、賣在買價，一來一回至少多付 1 跳；低價股 1 跳就可能 0.2～0.5%，固定 0.1% 會太樂觀；
  SLIPPAGE_PCT 可調 0.1% 這個下限）
- 成交價：停損、停利價對齊跳動單位；開盤直接跳過停損價時用開盤價出場（不是停損價）；
  跌停鎖死（那一分鐘最高價就是跌停價）時賣不掉，等到下一根還有成交的再出場
- 停損依各檔波動設定：10 日平均真實振幅（ATR）的 0.3 倍，限制在 0.5%～3%；停利測「等於停損」和「停損的 2 倍」兩種
- 部位：每筆最多虧 MAX_LOSS 元（預設 2,000），反推可買股數

樣本外檢查（避免「用同一段資料挑又驗」）：60 天切成前 40 天（挑設定）和後 20 天（驗證）。
  用前 40 天挑出較好的停利設定，再看它在後 20 天的表現。拿來選股的期望值取「60 天最好的」和「後 20 天驗證」兩者較低的，
  只在兩段都賺錢時才算正。全部候選股合起來，也會檢查「前 40 天賺的，後 20 天是不是也比較好」（backtest.json 的 validation）。

依回測剔除：候選名單依分數往下測（最多 12 檔），期望值（上面那個較保守的數字）為負的剔除、由下一檔遞補；
  找不到 5 檔為正時，用最不差的補滿並在網頁標示警告。結果改寫 picks.json／picks.csv，並記在 backtest_cache.json
  （7 天內有效，盤後選股也會參考）。

輸出：docs/data/backtest.csv、docs/data/backtest.json、docs/data/backtest_cache.json、docs/data/picks.json
環境變數：FUGLE_API_KEY（必填）、MAX_LOSS（預設 2000）
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_data import BT_CACHE, BT_MAX_AGE, PICK_COLS, select_by_backtest, write_csv  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
API = "https://api.fugle.tw/marketdata/v1.0/stock"
TPE = dt.timezone(dt.timedelta(hours=8))
DAYS = 60
IS_DAYS = 40        # 前 40 天挑設定，後 20 天驗證
SLIP = float(os.environ.get("SLIPPAGE_PCT") or 0.1) / 100   # 每邊滑價（市價進出常多付 1 檔左右）
FEE_TAX = 0.001425 * 2 + 0.0015          # 手續費 ×2 + 當沖證交稅
COST = FEE_TAX + SLIP * 2                 # 以 0.1% 滑價計的「最低」來回成本；每檔實際用 cost_for(價格)


def tick(price: float, etf: bool = False) -> float:
    """證交所升降單位。"""
    if etf:
        return 0.01 if price < 50 else 0.05
    for lim, t in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < lim:
            return t
    return 5.0


def slip_for(price: float, etf: bool = False) -> float:
    """每邊滑價：0.1%（或 SLIPPAGE_PCT）和「半個跳動單位 ÷ 價格」取大的（一來一回至少 1 跳的買賣價差）。"""
    return max(SLIP, 0.5 * tick(price, etf) / price) if price else SLIP


def cost_for(price: float, etf: bool = False) -> float:
    return FEE_TAX + 2 * slip_for(price, etf)


def to_tick(x: float, t: float, up: bool) -> float:
    k = x / t
    return round((math.ceil(k - 1e-9) if up else math.floor(k + 1e-9)) * t, 4)
MAX_LOSS = float(os.environ.get("MAX_LOSS") or 2000)
FIRST, LAST_ENTRY, EXIT = "09:05", "12:30", "13:24"

S = requests.Session()
S.headers["X-API-KEY"] = os.environ.get("FUGLE_API_KEY") or "dummy"


def candles(sym: str) -> list[dict]:
    to = dt.datetime.now(TPE).date()
    frm = to - dt.timedelta(days=100)
    r = S.get(f"{API}/historical/candles/{sym}", params={"timeframe": "1", "from": str(frm), "to": str(to)}, timeout=60)
    if r.status_code == 401:
        sys.exit("401：FUGLE_API_KEY 無效或未設定")
    r.raise_for_status()
    rows = sorted(r.json().get("data", []), key=lambda x: x["date"])
    return rows


def by_day(rows: list[dict], keep: int = DAYS) -> dict[str, list[dict]]:
    days: dict[str, list[dict]] = {}
    for x in rows:
        d, hm = x["date"][:10], x["date"][11:16]
        days.setdefault(d, []).append({**x, "hm": hm})
    keep = sorted(days)[-keep:]
    return {d: days[d] for d in keep}


def simulate(days: dict, sl: float, tp: float, etf: bool = False, prev_close: dict | None = None) -> dict:
    """prev_close：{日期: 前一天收盤}，用來算跌停價（沒有就不檢查跌停鎖死）。"""
    n = n_tp = n_sl = n_to = 0
    net = []
    prev_close = prev_close or {}
    for day, bars in days.items():
        pc = prev_close.get(day)
        lim_dn = to_tick(pc * 0.9, tick(pc * 0.9, etf), up=True) if pc else None
        for i, b in enumerate(bars):
            if b["hm"] < FIRST or b["hm"] > LAST_ENTRY or int(b["hm"][3:]) % 5:
                continue
            entry = b["open"]
            t = tick(entry, etf)
            # 停損往下、停利往上對齊跳動單位（掛單只能掛在跳動單位上）
            up, dn = to_tick(entry * (1 + tp), t, up=True), to_tick(entry * (1 - sl), t, up=False)
            result, exit_px, pending_sl = None, None, False
            for k, c in enumerate(bars[i:]):
                if c["hm"] > EXIT:
                    break
                locked = lim_dn is not None and c["high"] <= lim_dn + 1e-9   # 整分鐘都在跌停價：賣不掉
                if pending_sl and not locked:
                    result, exit_px = "sl", c["open"]; break
                if c["low"] <= dn:              # 同一根兩邊都碰到也算停損（保守）
                    if locked:
                        pending_sl = True; exit_px = c["close"]; continue
                    # 進場那根之後，開盤就跳過停損價 → 只能用開盤價賣
                    result, exit_px = "sl", (min(c["open"], dn) if k else dn); break
                if c["high"] >= up:
                    result, exit_px = "tp", up; break
                exit_px = c["close"]
            if exit_px is None:
                continue
            if pending_sl and result is None:
                result = "sl"
            n += 1
            n_tp += result == "tp"; n_sl += result == "sl"; n_to += result is None
            net.append((exit_px / entry - 1) - cost_for(entry, etf))
    if not n:
        return {}
    avg = sum(net) / n
    # 獲利因子 = 賺的總和 ÷ 賠的總和；最大回撤 = 依時間順序累加每筆報酬時，從高點回落最多的幅度
    gain, loss = sum(x for x in net if x > 0), -sum(x for x in net if x < 0)
    cum = peak = mdd = 0.0
    for x in net:
        cum += x; peak = max(peak, cum); mdd = max(mdd, peak - cum)
    return {"trades": n, "tp_rate": n_tp / n, "sl_rate": n_sl / n, "timeout_rate": n_to / n, "avg_net": avg,
            "win_rate": sum(1 for x in net if x > 0) / n, "pf": gain / loss if loss else None, "mdd": mdd}


def atr_pct(sym: str, days: dict) -> float:
    try:
        for r in csv.DictReader(open(DATA / "daytrade.csv", encoding="utf-8")):
            if r["symbol"] == sym and r.get("atr10_pct"):
                return float(r["atr10_pct"])
    except FileNotFoundError:
        pass
    # 備援：用 1 分 K 自己算日線 ATR
    daily = [(max(x["high"] for x in b), min(x["low"] for x in b), b[-1]["close"]) for b in days.values()]
    trs = [max(h - l, abs(h - daily[i - 1][2]), abs(l - daily[i - 1][2])) / daily[i - 1][2] * 100
           for i, (h, l, _) in enumerate(daily) if i]
    return sum(trs[-10:]) / len(trs[-10:]) if trs else 3.0


def backtest_one(sym: str, name: str) -> list[dict]:
    """一檔股票兩種停利設定的回測結果（列）。每列另外附前 40 天、後 20 天的期望值。"""
    all_days = by_day(candles(sym), keep=DAYS + 1)
    ks = list(all_days)
    prev_close = {ks[i]: all_days[ks[i - 1]][-1]["close"] for i in range(1, len(ks))}
    days = {d: all_days[d] for d in ks[-DAYS:]}
    etf = sym.startswith("00")
    keys = list(days)
    d_is = {d: days[d] for d in keys[:IS_DAYS]} if len(keys) > IS_DAYS + 5 else {}
    d_oos = {d: days[d] for d in keys[IS_DAYS:]} if d_is else {}
    if len(days) < 10:
        print(f"{sym} 歷史資料不足（{len(days)} 天）")
        return []
    atr = atr_pct(sym, days)
    sl = min(0.03, max(0.005, round(atr * 0.3, 1) / 100))
    last = list(days.values())[-1][-1]["close"]
    cost = cost_for(last, etf)
    risk_per_share = last * sl + last * cost
    shares = int(MAX_LOSS // risk_per_share) if risk_per_share else 0
    out = []
    for label, mult in (("停利 = 停損", 1), ("停利 = 2 倍停損", 2)):
        r = simulate(days, sl, sl * mult, etf, prev_close)
        if not r:
            continue
        r_is, r_oos = ((simulate(d_is, sl, sl * mult, etf, prev_close), simulate(d_oos, sl, sl * mult, etf, prev_close))
                       if d_is else ({}, {}))
        # 打平所需的停利機率（不計時間到出場）：p·TP − (1−p)·SL − 成本 = 0
        need = (sl + cost) / (sl * mult + sl)
        ev = r["avg_net"] * 100
        verdict = "期望值為正" if ev > 0 else "期望值為負，跟擲硬幣差不多或更差" if ev > -0.2 else "期望值明顯為負"
        out.append({
            "symbol": sym, "name": name, "setup": label,
            "stop_pct": round(sl * 100, 2), "take_pct": round(sl * mult * 100, 2),
            "days": len(days), "trades": r["trades"],
            "tp_rate": round(r["tp_rate"] * 100, 1), "sl_rate": round(r["sl_rate"] * 100, 1),
            "timeout_rate": round(r["timeout_rate"] * 100, 1),
            "tp_share": round(r["tp_rate"] / (r["tp_rate"] + r["sl_rate"]) * 100, 1) if r["tp_rate"] + r["sl_rate"] else None,
            "need_tp_rate": round(need * 100, 1),
            "avg_net_pct": round(ev, 3), "verdict": verdict,
            "win_rate": round(r["win_rate"] * 100, 1), "profit_factor": round(r["pf"], 2) if r["pf"] is not None else None,
            "max_dd_pct": round(r["mdd"] * 100, 2),
            "shares": shares, "max_loss": int(MAX_LOSS), "ref_price": last,
            # 新增：扣成本前每筆平均（看「方法本身有沒有賺」，還是只是成本吃掉）、前 40／後 20 天
            "gross_pct": round((r["avg_net"] + cost) * 100, 3),
            "cost_pct": round(cost * 100, 3), "tick": tick(last, etf),
            "is_ev_pct": round(r_is["avg_net"] * 100, 3) if r_is else None,
            "oos_ev_pct": round(r_oos["avg_net"] * 100, 3) if r_oos else None,
            "oos_trades": r_oos.get("trades") if r_oos else None,
        })
        print(f"{sym} {name} {label}：停損 {sl:.1%}，{r['trades']} 次，停利 {r['tp_rate']:.0%}／停損 {r['sl_rate']:.0%}"
              f"／時間到 {r['timeout_rate']:.0%}，每筆平均 {ev:+.3f}%（含成本）")
    return out


def main() -> None:
    pj = json.loads((DATA / "picks.json").read_text(encoding="utf-8"))
    picks = pj.get("picks") or [{"symbol": s} for s in pj.get("symbols", [])]
    # 候選名單（依分數排序，最多 12 檔）：先測原本的 5 檔，期望值為負就往下找替補，直到湊滿 5 檔期望值為正
    by_sym = {str(p["symbol"]): p for p in picks}
    for c in pj.get("candidates") or []:
        by_sym.setdefault(str(c["symbol"]), c)
    ranked = sorted(by_sym.values(), key=lambda x: -(x.get("score") or 0))
    today = dt.datetime.now(TPE).date().isoformat()
    try:
        cache = json.loads(BT_CACHE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        cache = {}
    rows_by: dict[str, list[dict]] = {}
    order = [p for p in ranked if str(p["symbol"]) in {str(x["symbol"]) for x in picks}] + \
            [p for p in ranked if str(p["symbol"]) not in {str(x["symbol"]) for x in picks}]
    positives = 0
    for p in order:
        if positives >= 5:
            break
        sym = str(p["symbol"])
        try:
            rows = backtest_one(sym, p.get("name", ""))
        except requests.RequestException as e:
            print(f"{sym} 讀取失敗：{e}"); continue
        if not rows:
            continue
        rows_by[sym] = rows
        full_best = max(r["avg_net_pct"] for r in rows)
        pick = max((r for r in rows if r["is_ev_pct"] is not None), key=lambda r: r["is_ev_pct"], default=None)
        is_ev, oos_ev = (pick["is_ev_pct"], pick["oos_ev_pct"]) if pick else (None, None)
        # 選股用的期望值：60 天最好的 和 樣本外驗證 取較低的（兩段都賺才算正）
        best = min(full_best, oos_ev) if oos_ev is not None else full_best
        cache[sym] = {"date": today, "best_ev": best, "name": p.get("name", ""),
                      "full_best_ev": full_best, "is_ev": is_ev, "oos_ev": oos_ev}
        positives += best > 0
    BT_CACHE.write_text(json.dumps(dict(sorted(cache.items())), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    # 依回測結果重選 5 檔，改寫 picks.json / picks.csv（即時當沖頁和盤中預測 08:59 會讀到新名單）
    excluded = []
    changed = False
    if len(ranked) >= 5 and "score" in ranked[0]:
        fresh = {k: v for k, v in cache.items() if v.get("date") and
                 (dt.date.fromisoformat(today) - dt.date.fromisoformat(v["date"])).days <= BT_MAX_AGE}
        top, excluded = select_by_backtest(ranked, fresh)
        changed = [t["symbol"] for t in top] != [x["symbol"] for x in picks] or any("bt_ev" not in x for x in picks)
        for i, t in enumerate(top, 1):
            t["rank"] = i
        for x in excluded:
            print(f"剔除 {x['symbol']} {x.get('name', '')}：回測期望值 {x['bt_ev']:+.3f}%")
        pj.update({"symbols": [t["symbol"] for t in top], "picks": top, "backtest_checked_at": dt.datetime.now(TPE).isoformat(timespec="minutes"),
                   "excluded": [{k: x.get(k) for k in ("symbol", "name", "score", "bt_ev")} for x in excluded]})
        (DATA / "picks.json").write_text(json.dumps(pj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        write_csv("picks.csv", PICK_COLS, top)
        picks = top
    out = [r for p in picks for r in rows_by.get(str(p["symbol"]), [])]
    cols = ["symbol", "name", "setup", "stop_pct", "take_pct", "days", "trades", "tp_rate", "sl_rate", "timeout_rate",
            "tp_share", "need_tp_rate", "avg_net_pct", "win_rate", "profit_factor", "max_dd_pct", "verdict", "shares", "max_loss", "ref_price",
            "gross_pct", "is_ev_pct", "oos_ev_pct", "oos_trades", "cost_pct", "tick"]
    with open(DATA / "backtest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols); w.writeheader(); w.writerows(out)
    n_neg = sum(1 for p in picks if (p.get("bt_ev") is not None and p["bt_ev"] <= 0))
    # 樣本外驗證（全部測過的股票合起來）：前 40 天賺的，後 20 天有沒有比較好？
    pairs = [(c["is_ev"], c["oos_ev"]) for s, c in cache.items() if s in rows_by and c.get("is_ev") is not None and c.get("oos_ev") is not None]
    mean = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
    pos = [o for i, o in pairs if i > 0]; neg = [o for i, o in pairs if i <= 0]
    validation = {
        "stocks": len(pairs), "is_days": IS_DAYS, "oos_days": DAYS - IS_DAYS,
        "mean_is_ev": mean([i for i, _ in pairs]), "mean_oos_ev": mean([o for _, o in pairs]),
        "is_positive": len(pos), "oos_ev_if_is_positive": mean(pos), "oos_ev_if_is_negative": mean(neg),
        "oos_positive": sum(1 for _, o in pairs if o > 0),
        "note": "前 40 天挑設定、後 20 天驗證。若「前 40 天賺的」在後 20 天沒有比較好，代表回測選股主要是在挑雜訊。",
    }
    gross = [r["gross_pct"] for rs in rows_by.values() for r in rs]
    all_neg = bool(rows_by) and all(max(r["avg_net_pct"] for r in rs) <= 0 for rs in rows_by.values())
    (DATA / "backtest.json").write_text(json.dumps({
        "generated_at": dt.datetime.now(TPE).isoformat(timespec="minutes"), "picks_based_on": pj.get("based_on"),
        "method": (f"過去 60 個交易日的 1 分 K；09:05～12:30 每 5 分鐘進場一次做多；同根同時碰到算停損；13:24 未碰到以收盤出場；"
                   f"停損停利對齊跳動單位，跳空跳過停損用開盤價、跌停鎖死賣不掉要等；"
                   f"成本來回至少 {COST * 100:.3f}%（滑價每邊 {SLIP * 100:.2f}% 和半個跳動單位取大的，來回至少 1 跳，每檔不同）"),
        "max_loss": MAX_LOSS, "rows": out, "tested": len(rows_by), "picks_changed": bool(changed),
        "excluded": [{k: x.get(k) for k in ("symbol", "name", "bt_ev")} for x in excluded],
        "negative_picks": n_neg,
        "validation": validation,
        "all_negative": all_neg,
        "mean_gross_pct": mean(gross), "cost_pct": mean([r["cost_pct"] for rs in rows_by.values() for r in rs]),
        "summary": (f"測了 {len(rows_by)} 檔，全部扣成本後每筆都虧（扣成本前平均 {mean(gross)}%，"
                    f"來回成本平均 {mean([r['cost_pct'] for rs in rows_by.values() for r in rs])}%）："
                    "這套「隨時進場、固定停利停損」的當沖方法本身沒有優勢，今天不建議照這份名單當沖。") if all_neg else "",
        "caveats": ["只測過去 60 天；選股用的期望值已改成「60 天」和「後 20 天樣本外」較低的那個，但樣本外只有 20 天，仍可能是運氣",
                    "滑價用「每邊 0.1% 和半個跳動單位取大的」估計；沒有計入排隊成交不到（停利掛單可能排不到）", "同一天多次進場彼此相關，實際獨立樣本比次數少",
                    "進場時間是每 5 分鐘固定一次，沒有進場訊號；回測量的是「這檔股票適不適合這種當沖」，不是某個買點準不準"],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"測了 {len(rows_by)} 檔；剔除 {len(excluded)} 檔；入選中仍為負的 {n_neg} 檔")
    print("樣本外驗證：", json.dumps(validation, ensure_ascii=False))
    for s_, c in cache.items():
        if s_ in rows_by:
            print(f"  {s_} {c.get('name', '')}：60 天最好 {c['full_best_ev']:+.3f}%，前 40 天挑的設定 {c['is_ev']}% → 後 20 天 {c['oos_ev']}%，選股用 {c['best_ev']:+.3f}%")
    if all_neg:
        print("全部為負：", f"扣成本前平均 {mean(gross)}%")


if __name__ == "__main__":
    main()
