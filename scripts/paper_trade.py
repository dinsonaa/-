#!/usr/bin/env python3
"""每天的模擬交易紀錄（紙上交易，不會下任何單）。

早上（台指期 08:45 開盤前）：用回測同一套規則（paper_lib.py）決定今天每個策略的部位，
寫進 docs/data/paper/log.csv，狀態 pending。commit 的時間就是「開盤前就決定了」的證明；
決定的時間晚於開盤（台指期 08:45、0050 09:00）會標成 late，不算成績。
之後每次執行：把資料已經出來的 pending 補上實際開盤、收盤價和扣成本後的損益，狀態改成 done，
再把每個策略從第一天到現在的成績寫到 docs/data/paper/summary.json（只算 done）。

狀態：pending＝開盤前決定、還沒有成績；done＝開盤前決定、成績已補上；late＝決定晚於開盤，不算；
skip＝缺資料沒有決定，不算。

起點：每個策略都從第一天（2026-12-21）開盤用現金起算，所以第一天扣一次買進成本，
前一個交易日收盤到第一天開盤的跳空不算；之後拿著的日子跳空照算，只有換倉才再扣成本。
回測（paper_backtest.py、paper_port.py）進場也是這樣算，要比較請把回測也從同一天開盤起算。

  python scripts/paper_trade.py            # 自動：開盤前寫決定＋補成績；其他時間只補成績
  python scripts/paper_trade.py --dry-run  # 只印出現在會做的決定，不寫檔（分支測試用）
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402
import paper_port as PP  # noqa: E402
import tw_calendar as cal  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "paper"
LOG = OUT / "log.csv"
SUMMARY = OUT / "summary.json"
FIELDS = ["date", "strategy", "decided_at", "position", "inputs", "status", "entry", "exit", "gross_pct", "cost_pct", "net_pct"]
ETF_KEYS = ["hold", "ma20", "ma60", "ma200", "oi_gt_-85000", "oi_vs_ma60"]
FUT_KEYS = ["overnight", "night_follow", "sox_follow", "gap_fade"]
# 推薦標的（paper_picks.py 回測過）：每天只拿一檔或空手，position 記代號，空手記 cash
PORT_KEYS = ["bh_00713", "bh_00878", "bh_00631L", "lev_ma200", "dual_mom", "bh_2330",
             # 12/24 加入：你實際持有的三檔，各自從加入後第一個交易日開盤用現金起算（之前的日子不補）
             "bh_2353", "bh_00830", "bh_8462"]
ALL_KEYS = ETF_KEYS + FUT_KEYS + PORT_KEYS
LABELS = {"hold": "0050 買進持有（基準）", "ma20": "0050 站上月線才拿", "ma60": "0050 站上季線才拿", "ma200": "0050 站上 200 日線才拿",
          "oi_gt_-85000": "外資淨空單 < 8.5 萬口才拿 0050", "oi_vs_ma60": "外資淨部位比 60 日平均沒那麼空才拿 0050",
          "overnight": "台指期收盤買、隔天開盤賣", "night_follow": "跟夜盤方向做日盤", "sox_follow": "跟費半方向做日盤",
          "gap_fade": "反向操作開盤跳空", **{k: PP.STRATS[k][0] for k in PORT_KEYS}}
DEADLINE = {"etf": dt.time(9, 0), "fut": dt.time(8, 45)}
EARLIEST = dt.time(5, 10)   # 台指期夜盤 05:00 收、美股冬令 05:00 收：在這之前決定會用到盤中價，跟回測規則不一樣


def one_asset(t: dict[str, float] | None) -> str | None:
    if t is None:
        return None
    return max(t, key=t.get) if t else "cash"


MOM_POOL = {"dual_mom": ["0050", "0056"], "tsmc_mom": ["0050", "0056", "2330"]}


def mom_note(k: str, data: dict, dates: list[str], last_move: str | None) -> str:
    """輪動策略：寫下決定用的半年（126 個交易日、還原權息）報酬，讓紀錄自己說得清楚為什麼拿這檔。"""
    pool = MOM_POOL.get(k)
    if not pool:
        return ""

    def at(j: int) -> str:
        rs = {a: PP.ret_n(data[a], dates, j, 126) for a in pool}
        return "、".join(f"{a} {r * 100:+.1f}%" if r is not None else f"{a} 缺" for a, r in rs.items())

    parts = []
    if last_move and last_move in dates and dates.index(last_move) > 0:
        j = dates.index(last_move) - 1
        parts.append(f"{last_move} 換倉依 {dates[j]} 半年報酬 {at(j)}")
    ms = [i for i in range(1, len(dates)) if dates[i][:7] != dates[i - 1][:7]]
    if ms and dates[ms[-1]] != last_move:  # 最近一次月初檢查（沒換倉也寫下來）
        i = ms[-1]
        bond = "" if dates[i - 1] in data.get("00679B", {}) else "；美債缺資料"
        parts.append(f"{dates[i]} 檢查依 {dates[i - 1]} 半年報酬 {at(i - 1)}，沒換{bond}")
    parts.append(f"到 {dates[-1]} 半年報酬 {at(len(dates) - 1)}（每月第一個交易日才換）")
    return "；" + "；".join(parts)


def decide_port(today: dt.date, log: list[dict], t: dt.datetime) -> list[dict]:
    data = PP.load((today - dt.timedelta(days=420)).isoformat())
    dates = sorted(d for d in data["0050"] if d < today.isoformat())
    fresh = dates[-1] == cal.prev_trading_day(today).isoformat()
    last = {r["strategy"]: r["position"] for r in log if r["strategy"] in PORT_KEYS and r["position"]}
    out = []
    for k in PORT_KEYS:
        tgt = one_asset(PP.target(k, data, dates + [today.isoformat()], len(dates))) if fresh else None
        note = f"資料到 {dates[-1]}"
        moved = today.isoformat() if tgt is not None else None
        if tgt is None:
            if k in last:
                tgt, note = last[k], note + "；不換倉"
            else:  # 第一天：用回測跑到昨天的部位當起點
                _, moves = PP.run(k, data, dates, dates[min(len(dates) - 1, 210)])
                tgt = one_asset(moves[-1]["to"]) if moves else "cash"
                moved = moves[-1]["date"] if moves else None
                note += "；第一天，沿用規則目前的部位"
        if k in MOM_POOL and moved is None:  # 沒換倉：找出規則上一次換倉的日子，寫下當時的半年報酬
            _, moves = PP.run(k, data, dates, dates[min(len(dates) - 1, 210)])
            moved = moves[-1]["date"] if moves else None
        note += mom_note(k, data, dates, moved if moved != today.isoformat() else None)
        status = "late" if t.time() > DEADLINE["etf"] else "pending"
        out.append({"date": today.isoformat(), "strategy": k, "decided_at": t.isoformat(timespec="seconds"),
                    "position": tgt, "inputs": f"{PP.ASSETS.get(tgt, '空手')}；{note}", "status": status})
    return out


def fill_port(log: list[dict], pend: list[dict]) -> int:
    pp = [r for r in pend if r["strategy"] in PORT_KEYS]
    if not pp:
        return 0
    start = (dt.date.fromisoformat(min(r["date"] for r in pp)) - dt.timedelta(days=30)).isoformat()
    data = PP.load(start)
    n = 0
    prev: dict[str, str] = {}
    for r in sorted((x for x in log if x["strategy"] in PORT_KEYS), key=lambda x: x["date"]):
        k, h = r["strategy"], r["position"] or "cash"
        hp = prev.get(k, "cash")
        prev[k] = h
        if r not in pp:
            continue
        d = r["date"]
        need = [a for a in {h, hp} if a != "cash"]
        if any(d not in data[a] for a in need):
            continue
        if h != hp and PP.switch_blocked(data, hp, h, d):
            # 和回測同一個規則：要賣的開盤接近跌停、或要買的開盤接近漲停，整筆換倉當作沒成交，維持原本部位
            r["inputs"] = (r.get("inputs") or "") + "；開盤接近漲跌停，當作沒成交，維持原本部位"
            h = hp
            r["position"] = "" if hp == "cash" else hp
            prev[k] = hp
        over = 0.0
        if hp != "cash":
            b = data[hp][d]
            pc = [x for x in data[hp] if x < d]
            over = b["adj_open"] / data[hp][max(pc)]["adj_close"] - 1 if pc else 0.0
        cost = 0.0
        if h != hp:
            if hp != "cash":
                cost += PP.cost_pct(hp, data[hp][d]["raw_open"], "sell") / 100
            if h != "cash":
                cost += PP.cost_pct(h, data[h][d]["raw_open"], "buy") / 100
        intra = data[h][d]["adj_close"] / data[h][d]["adj_open"] - 1 if h != "cash" else 0.0
        m = (1 + over) * (1 - cost) * (1 + intra)
        r.update({"entry": f"{data[h][d]['raw_open']:g}" if h != "cash" else "",
                  "exit": f"{data[h][d]['raw_close']:g}" if h != "cash" else "",
                  "gross_pct": f"{((1 + over) * (1 + intra) - 1) * 100:.4f}", "cost_pct": f"{cost * 100:.4f}",
                  "net_pct": f"{(m - 1) * 100:.4f}"})
        n += 1
    return n


def now() -> dt.datetime:
    return dt.datetime.now(P.TZ)


def read_log() -> list[dict]:
    if not LOG.exists():
        return []
    with LOG.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_log(rows: list[dict]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows.sort(key=lambda r: (r["date"], ALL_KEYS.index(r["strategy"])))
    with LOG.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- 開盤前的決定
def us_session_expected(today: dt.date) -> dt.date:
    """台股 today 開盤前最後一個美股交易日（不管美國假日）。"""
    d = today - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def sox_pct(today: dt.date) -> tuple[float | None, str]:
    want = us_session_expected(today).isoformat()
    try:
        closes = P.us_closes("^SOX", (today - dt.timedelta(days=20)).isoformat())
        if closes and max(closes) >= want:
            ks = sorted(k for k in closes if k < today.isoformat())
            return (closes[ks[-1]] / closes[ks[-2]] - 1) * 100, f"FinMind {ks[-1]}"
    except Exception as e:  # noqa: BLE001
        print("費半 FinMind 失敗：", e)
    try:  # 鉅亨網報價（和看板的開盤前檢查表同一個來源）
        j = P.requests.get("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/GI:SOX:INDEX", timeout=20).json()
        x = (j.get("data") or [{}])[0]
        t = dt.datetime.fromtimestamp(int(x.get("200007") or 0), P.TZ)
        prev_close = dt.datetime.combine(cal.prev_trading_day(today), dt.time(13, 30), P.TZ)
        if x.get("56") is not None and t > prev_close:
            return float(x["56"]), f"鉅亨 {t:%m/%d %H:%M}"
    except Exception as e:  # noqa: BLE001
        print("費半 鉅亨 失敗：", e)
    return None, "費半資料還沒出來"


def tx_prev_and_night(today: dt.date) -> tuple[dict | None, str]:
    prev = cal.prev_trading_day(today).isoformat()
    day, night = P.tx_sessions((today - dt.timedelta(days=12)).isoformat())
    bars = [b for b in day.values() if b["date"] == prev]
    if not bars:
        return None, f"台指期 {prev} 日盤資料還沒出來"
    b = max(bars, key=lambda x: x["volume"])
    row = {"contract": b["contract"], "prev_close": b["close"], "night_close": None}
    n = night.get((today.isoformat(), b["contract"]))  # FinMind 把夜盤記在接著的交易日（回測已檢查）
    if n:
        row["night_close"], src = n["close"], f"FinMind 夜盤 {n['close']:.0f}"
    else:
        try:
            j = P.requests.get("https://ws.api.cnyes.com/ws/api/v1/charting/history",
                               params={"resolution": "1", "symbol": "TWF:TXF:FUTURES", "quote": "1"}, timeout=20).json()
            d = j.get("data") or {}
            k = max(range(len(d.get("t") or [])), key=lambda i: d["t"][i])
            t = dt.datetime.fromtimestamp(d["t"][k], P.TZ)
            if t.date() == today and t.time() <= dt.time(5, 1):
                row["night_close"], src = float(d["c"][k]), f"鉅亨夜盤 {t:%H:%M} {d['c'][k]}"
            else:
                src = f"鉅亨最新一筆在 {t:%m/%d %H:%M}，不是今天的夜盤收盤"
        except Exception as e:  # noqa: BLE001
            src = f"夜盤讀取失敗：{e}"
    return row, f"合約 {b['contract']} 前收 {b['close']:.0f}；{src}"


def decide(today: dt.date, log: list[dict]) -> list[dict]:
    t = now()
    out = []
    prev = cal.prev_trading_day(today).isoformat()
    bars = P.etf_bars("0050", (today - dt.timedelta(days=420)).isoformat())
    oi = P.foreign_oi((today - dt.timedelta(days=200)).isoformat())
    sigs = P.etf_signals(bars, oi)
    fresh = bars[-1]["date"] == prev
    last_pos = {}
    for r in log:
        if r["strategy"] in ETF_KEYS and r["position"] != "":
            last_pos[r["strategy"]] = r["position"]
    for k in ETF_KEYS:
        s = sigs[k][-1]
        note = f"0050 {bars[-1]['date']} 收 {bars[-1]['raw_close']}"
        if k.startswith("oi"):
            note += f"；外資淨部位 {oi.get(bars[-1]['date'], '缺')} 口"
        if k == "hold":
            s = 1
        elif not fresh or s is None:
            s = int(last_pos[k]) if k in last_pos else (s or 0)
            note += "；0050 資料還沒更新到前一個交易日，沿用前一天部位"
        status = "late" if t.time() > DEADLINE["etf"] else "pending"
        out.append({"date": today.isoformat(), "strategy": k, "decided_at": t.isoformat(timespec="seconds"),
                    "position": str(s), "inputs": note, "status": status})
    txr, txnote = tx_prev_and_night(today)
    sp, spnote = sox_pct(today)
    for k in FUT_KEYS:
        status = "late" if t.time() > DEADLINE["fut"] else "pending"
        if k == "overnight":
            pos, note = "1", "今天收盤買、下個交易日開盤賣"
        elif k == "gap_fade":
            pos, note = "", "規則：開盤比昨收高 ≥0.5% 做空、低 ≥0.5% 做多，收盤出場（部位開盤時才定）"
        elif k == "night_follow":
            if not txr or txr["night_close"] is None:
                pos, note, status = "0", txnote, "skip"
            else:
                pos = str(P.fut_signal(k, txr, None))
                note = f"{txnote}；夜盤 {(txr['night_close'] / txr['prev_close'] - 1) * 100:+.2f}%"
        else:
            pos = "0" if sp is None else str(P.fut_signal(k, {}, sp))
            note = f"費半 {sp:+.2f}%（{spnote}）" if sp is not None else spnote
            if sp is None:
                status = "skip"
        out.append({"date": today.isoformat(), "strategy": k, "decided_at": t.isoformat(timespec="seconds"),
                    "position": pos, "inputs": note, "status": status})
    try:
        out += decide_port(today, log, t)
    except Exception as e:  # noqa: BLE001
        print("推薦標的決定失敗：", e)
    return out


# ---------------------------------------------------------------- 收盤後補成績
def fill(log: list[dict]) -> int:
    pend = [r for r in log if r["status"] in ("pending", "late") and not r.get("net_pct")]
    if not pend:
        return 0
    start = (dt.date.fromisoformat(min(r["date"] for r in pend)) - dt.timedelta(days=30)).isoformat()
    bars = {b["date"]: b for b in P.etf_bars("0050", start)}
    bdates = sorted(bars)
    day, _ = P.tx_sessions(start)
    by_date: dict[str, list[dict]] = {}
    for b in day.values():
        by_date.setdefault(b["date"], []).append(b)
    prev_pos: dict[str, int] = {}
    n = fill_port(log, pend)
    for r in sorted(log, key=lambda x: x["date"]):
        k = r["strategy"]
        if k in PORT_KEYS:
            continue
        if k in ETF_KEYS:
            pos = int(r["position"] or 0)
            if r in pend and r["date"] in bars:
                b = bars[r["date"]]
                i = bdates.index(r["date"])
                p = bars[bdates[i - 1]] if i > 0 else None
                pp = prev_pos.get(k, 0)
                over = (b["raw_open"] / (p["raw_close"] * b["event_ratio"]) - 1) if p else 0.0
                cost = 0.0
                if pos != pp and P.open_blocked(P.gap_pct(b, p), "buy" if pos == 1 else "sell"):
                    # 和回測同一個規則：開盤就接近漲跌停，當作沒成交，維持原本部位，隔天再照規則試
                    r["inputs"] = (r.get("inputs") or "") + f"；開盤跳空 {P.gap_pct(b, p) * 100:+.1f}%，接近漲跌停，當作沒成交"
                    pos = pp
                    r["position"] = str(pp)
                if pos != pp:
                    cost = P.etf_cost_pct(b["raw_open"], "buy" if pos == 1 else "sell") / 100
                m = (1 + pp * over) * (1 - cost) * (1 + pos * (b["raw_close"] / b["raw_open"] - 1))
                r.update({"entry": f"{b['raw_open']:g}", "exit": f"{b['raw_close']:g}",
                          "gross_pct": f"{((1 + pp * over) * (1 + pos * (b['raw_close'] / b['raw_open'] - 1)) - 1) * 100:.4f}",
                          "cost_pct": f"{cost * 100:.4f}", "net_pct": f"{(m - 1) * 100:.4f}"})
                n += 1
            prev_pos[k] = pos
            continue
        if r not in pend:
            continue
        today_bars = by_date.get(r["date"])
        if not today_bars:
            continue
        if k == "overnight":
            b = max(today_bars, key=lambda x: x["volume"])
            nxt = cal.next_trading_day(dt.date.fromisoformat(r["date"])).isoformat()
            nb = day.get((nxt, b["contract"]))
            if not nb:
                continue
            c = P.fut_cost_pct(b["close"]) / 100
            g = nb["open"] / b["close"] - 1
            r.update({"entry": f"{b['close']:g}", "exit": f"{nb['open']:g}", "gross_pct": f"{g * 100:.4f}",
                      "cost_pct": f"{2 * c * 100:.4f}", "net_pct": f"{(g - 2 * c) * 100:.4f}"})
            n += 1
            continue
        b = max(today_bars, key=lambda x: x["volume"])
        pv = cal.prev_trading_day(dt.date.fromisoformat(r["date"])).isoformat()
        pb = day.get((pv, b["contract"]))
        if not pb:
            continue
        if k == "gap_fade":
            r["position"] = str(P.fut_signal(k, {"open": b["open"], "prev_close": pb["close"]}, None))
        s = int(r["position"] or 0)
        c = P.fut_cost_pct(b["open"]) / 100 if s else 0.0
        g = s * (b["close"] / b["open"] - 1)
        r.update({"entry": f"{b['open']:g}", "exit": f"{b['close']:g}", "gross_pct": f"{g * 100:.4f}",
                  "cost_pct": f"{2 * c * 100:.4f}", "net_pct": f"{(g - 2 * c) * 100:.4f}"})
        n += 1
    return n


def finalize(log: list[dict]) -> int:
    """成績補上的列：pending → done；空手又沒換倉的列把進出價清掉（免得看起來像有買）。舊的列也一起整理。"""
    n = 0
    for r in log:
        if r["status"] == "pending" and r.get("net_pct"):
            r["status"] = "done"
            n += 1
        for k in ("gross_pct", "cost_pct", "net_pct"):   # 空手時 0 × 負數會印成 -0.0000，改成 0.0000
            if r.get(k) == "-0.0000":
                r[k] = "0.0000"
        if (r["strategy"] in ETF_KEYS + FUT_KEYS and r["position"] == "0" and r.get("net_pct")
                and float(r.get("gross_pct") or 0) == 0 and float(r.get("cost_pct") or 0) == 0):
            r["entry"] = r["exit"] = ""
    return n


START_NOTE = ("每個策略從第一天開盤用現金起算：第一天扣一次買進成本，前一個交易日收盤到第一天開盤的跳空不算；"
              "之後拿著的日子跳空照算，只有換倉才再扣成本（回測進場也這樣算）。跟回測比時，回測要從同一天開盤起算。"
              "台指期隔夜策略今天收盤進、下個交易日開盤出，所以成績晚一天才出來。")


def summarize(log: list[dict]) -> dict:
    out = {"generated_at": now().isoformat(timespec="seconds"), "capital_ntd": P.PAPER_CAPITAL,
           "note": "紙上交易，沒有真的下單。只算開盤前就寫下決定、而且已經有收盤資料的日子（狀態 done；late 和 skip 不算）。",
           "start_note": START_NOTE, "strategies": {}}
    for k in ALL_KEYS:
        rows = [r for r in log if r["strategy"] == k and r["status"] == "done" and r.get("net_pct")]
        eq, peak, mdd, trades, wins = 1.0, 1.0, 0.0, 0, 0
        for r in sorted(rows, key=lambda x: x["date"]):
            x = float(r["net_pct"]) / 100
            eq *= 1 + x
            peak = max(peak, eq)
            mdd = min(mdd, eq / peak - 1)
            if k in FUT_KEYS and r["position"] not in ("", "0"):
                trades += 1
                wins += x > 0
        out["strategies"][k] = {"label": LABELS[k], "days": len(rows), "total_pct": round((eq - 1) * 100, 3),
                                "equity_ntd": round(P.PAPER_CAPITAL * eq), "max_dd_pct": round(mdd * 100, 3),
                                **({"trades": trades, "win_rate_pct": round(wins / trades * 100, 1) if trades else None}
                                   if k in FUT_KEYS else {}),
                                "first": rows[0]["date"] if rows else None, "last": rows[-1]["date"] if rows else None}
    return out


def main() -> int:
    dry = "--dry-run" in sys.argv
    t = now()
    today = t.date()
    log = read_log()
    if dry:
        d = today if cal.is_trading_day(today) else cal.next_trading_day(today)
        for r in decide(d, log):
            print(r["strategy"], r["position"], r["status"], r["inputs"])
        return 0
    mine = [r for r in log if r["date"] == today.isoformat()]
    early = bool(mine) and all(r.get("decided_at", "")[11:16] < EARLIEST.strftime("%H:%M") for r in mine)
    if early and EARLIEST <= t.time() < DEADLINE["fut"]:
        # 半夜被別的工作連帶叫醒時（例如 12/22 01:10）夜盤和美股都還沒收，用的是盤中價，跟回測的規則不一樣：
        # 開盤前重新決定一次（仍在 08:45 截止前，所以一樣算開盤前的決定）
        log = [r for r in log if r["date"] != today.isoformat()]
        mine = []
        print(f"{today} 的決定是 {EARLIEST:%H:%M} 前寫的（夜盤、美股還沒收），重新決定")
    if cal.is_trading_day(today) and EARLIEST <= t.time() < dt.time(9, 0) and not mine:
        new = decide(today, log)
        log += new
        print(f"{today} 開盤前決定：", [(r["strategy"], r["position"], r["status"]) for r in new])
    elif cal.is_trading_day(today) and t.time() < EARLIEST and not mine:
        print(f"現在 {t:%H:%M}，夜盤（05:00 收）和美股（冬令 05:00、夏令 04:00 收）還沒收完，{EARLIEST:%H:%M} 後才決定")
    try:
        print("補上成績", fill(log), "筆")
    except Exception as e:  # noqa: BLE001
        print("補成績失敗（下次再補）：", e)
    finalize(log)
    write_log(log)
    SUMMARY.write_text(json.dumps(summarize(log), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
