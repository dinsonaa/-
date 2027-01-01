#!/usr/bin/env python3
"""實盤成績單：每個策略和訊號開始實際記錄以後的成績、可信範圍、還要幾天才分得出來。

回測說好不等於真的好，要看「之後才發生的日子」。這支程式把看板上每一種預測或策略的
實際紀錄集中算一次，寫到 docs/data/scorecard/scorecard.json（看板 scorecard.html 顯示）：

  1. 模擬交易（paper/log.csv）：每個策略平均每天賺賠、95% 可信範圍；0050 以外的再比「比 0050 買進持有多賺多少」。
  2. 開盤前方向（preopen.json）：每天 09:00 前寫下的方向，之後用台指期日盤開盤對前一天日盤收盤
     （跟規則驗證算 94.5% 的方法一樣）算猜對幾成。紀錄在 scorecard/preopen_log.csv。
  3. 今日 5 檔（picks.json）：收盤後選的 5 檔，下一個交易日開盤買、收盤賣，扣手續費和當沖稅後賺賠。
     紀錄在 scorecard/picks_log.csv。
  4. 盤中 15 分鐘預測（predict/summary.json）：2027-01-01 已停掉，只留最後成績（stopped 欄位）。
  5. 固定五檔隔天／5 天預測（track/log.csv）：方向猜對幾成。
  6. 真實買賣價差（predict/spreads.csv，有的話）：開盤附近實際價差跟回測假設的滑價比。

可信範圍：平均 ± t × 標準差 ÷ √天數（95%）。範圍整個在 0 以上才算「看得出有賺」，整個在 0 以下才算「看得出在虧」，
其他都是「還看不出來」。「還要幾天」是照目前的平均和起伏粗估：(1.96 × 標準差 ÷ 平均)² − 已有天數，
平均很接近 0 時會很大，代表這個策略可能根本沒有優勢。猜方向用 Wilson 範圍；要分出 55% 和 50% 大約要 385 次。

  python scripts/scorecard.py            # 記錄今天的開盤前方向和 5 檔、補成績、寫成績單
  python scripts/scorecard.py --dry-run  # 只印出成績單，不寫檔（分支測試用）
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import statistics as stx
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402
import paper_port as PP  # noqa: E402
import paper_trade as PT  # noqa: E402
import tw_calendar as cal  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "docs" / "data"
OUT = DATA / "scorecard"
PRE_LOG = OUT / "preopen_log.csv"
PICK_LOG = OUT / "picks_log.csv"
PRE_FIELDS = ["date", "generated_at", "summary", "score", "direction", "contract", "prev_close", "open", "gap_pct", "hit"]
PICK_FIELDS = ["pick_date", "trade_date", "rank", "symbol", "name", "pick_close", "open", "close", "oc_pct", "cost_pct", "net_pct"]
DAYTRADE_COST = (0.001425 * 2 + 0.0015) * 100   # 手續費兩邊＋當沖稅（跟 validate_rules.py 一樣，沒有折扣、沒有滑價）
MIN_N = 10   # 少於 10 筆：範圍照算，但不下判斷、不估還要幾天（起伏本身都還估不準）
T95 = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23,
       12: 2.18, 15: 2.13, 20: 2.09, 25: 2.06, 30: 2.04, 40: 2.02, 60: 2.00, 120: 1.98}


def now() -> dt.datetime:
    return dt.datetime.now(P.TZ)


def t95(df: int) -> float:
    ks = [k for k in T95 if k <= df]
    return T95[max(ks)] if ks else T95[1] if df < 120 else 1.96


def mean_ci(xs: list[float], unit: str = "%") -> dict:
    """平均、95% 可信範圍、判斷、還要幾天。xs 是每天（或每筆）的數字。"""
    n = len(xs)
    out = {"n": n, "unit": unit, "mean": None, "lo": None, "hi": None, "sd": None, "days_needed": None}
    if not n:
        out["verdict"] = "還沒有紀錄"
        return out
    m = stx.fmean(xs)
    out["mean"] = round(m, 4)
    if n < 2:
        out["verdict"] = "才 1 筆，還不能算"
        return out
    sd = stx.stdev(xs)
    half = t95(n - 1) * sd / math.sqrt(n)
    out.update(sd=round(sd, 4), lo=round(m - half, 4), hi=round(m + half, 4))
    if sd == 0:
        out["verdict"] = "每天都一樣（沒有部位或還沒換過）"
        return out
    if n < MIN_N:
        out["verdict"] = f"才 {n} 筆，結果主要是運氣，還不能判斷"
    elif m - half > 0:
        out["verdict"] = "看得出是正的"
    elif m + half < 0:
        out["verdict"] = "看得出是負的"
    else:
        out["verdict"] = "還看不出來（範圍包含 0）"
        if m:
            out["days_needed"] = max(0, math.ceil((1.96 * sd / abs(m)) ** 2 - n))
    return out


def wilson(k: int, n: int) -> dict:
    out = {"n": n, "unit": "%", "mean": None, "lo": None, "hi": None, "days_needed": None}
    if not n:
        out["verdict"] = "還沒有紀錄"
        return out
    p, z = k / n, 1.96
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    out.update(mean=round(p * 100, 1), lo=round((c - h) * 100, 1), hi=round((c + h) * 100, 1))
    if n < MIN_N:
        out["verdict"] = f"才 {n} 次，結果主要是運氣，還不能判斷"
    elif c - h > 0.5:
        out["verdict"] = "看得出比一半好"
    elif c + h < 0.5:
        out["verdict"] = "看得出比一半差"
    else:
        out["verdict"] = "還看不出來（範圍包含 50%）"
        if p != 0.5:
            out["days_needed"] = max(0, math.ceil((1.96 * 0.5 / abs(p - 0.5)) ** 2 - n))
    return out


def read_csv(p: Path) -> list[dict]:
    try:
        return list(csv.DictReader(open(p, encoding="utf-8-sig")))
    except FileNotFoundError:
        return []


def write_csv(p: Path, rows: list[dict], fields: list[str]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def ts(x) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(x))
        return t if t.tzinfo else t.replace(tzinfo=P.TZ)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 1. 模擬交易
def bt_daily(key: str) -> float | None:
    """回測（2015 起或 2018 起）平均每天（幾何）報酬 %，給實盤當參考。"""
    for f in ("paper/backtest.json", "paper/picks.json"):
        for r in read_json(DATA / f).get("results") or []:
            if r.get("key") == key and (r.get("full") or {}).get("days"):
                x = r["full"]
                return round(((1 + x["total_pct"] / 100) ** (1 / x["days"]) - 1) * 100, 4)
    return None


def paper_section() -> dict:
    log = [r for r in read_csv(DATA / "paper" / "log.csv") if r["status"] == "done" and r.get("net_pct")]
    by: dict[str, dict[str, float]] = {}
    for r in log:
        by.setdefault(r["strategy"], {})[r["date"]] = float(r["net_pct"])
    hold = by.get("hold", {})
    rows = []
    for k in PT.ALL_KEYS:
        d = by.get(k, {})
        xs = [d[x] for x in sorted(d)]
        row = {"key": k, "label": PT.LABELS[k], **mean_ci(xs), "first": min(d) if d else None, "last": max(d) if d else None,
               "total_pct": round((math.prod(1 + x / 100 for x in xs) - 1) * 100, 3) if xs else None,
               "backtest_daily_pct": bt_daily(k)}
        if k in PT.ETF_KEYS + PT.PORT_KEYS and k != "hold":
            same = sorted(set(d) & set(hold))
            row["vs_hold"] = mean_ci([d[x] - hold[x] for x in same])
        if k in PT.FUT_KEYS:
            pos = {r["date"]: r["position"] for r in log if r["strategy"] == k}
            row["per_trade"] = mean_ci([d[x] for x in sorted(d) if pos.get(x) not in ("", "0")])
        rows.append(row)
    # 你的三檔等權：三檔都有成績的日子取平均（等於每天調回各三分之一），跟 0050 買進持有比
    mine = [by.get(k, {}) for k in PP.MINE]
    days = sorted(set.intersection(*(set(m) for m in mine))) if all(mine) else []
    if days:
        xs = [sum(m[x] for m in mine) / len(mine) for x in days]
        row = {"key": "mine_equal", "label": "你的三檔等權（宏碁、國泰費半、柏文各三分之一）", **mean_ci(xs),
               "first": days[0], "last": days[-1], "total_pct": round((math.prod(1 + x / 100 for x in xs) - 1) * 100, 3),
               "backtest_daily_pct": None}
        same = [x for x in days if x in hold]
        row["vs_hold"] = mean_ci([sum(m[x] for m in mine) / len(mine) - hold[x] for x in same])
        rows.append(row)
    return {"key": "paper", "title": "模擬交易（每天開盤前寫下部位）",
            "question": "每個策略實際每天賺賠多少？有沒有比 0050 買進持有好？",
            "unit_note": "數字是每天扣成本後的報酬（%），範圍是 95% 可信範圍。回測欄是 2015 年（推薦標的 2018 年）起平均每天的報酬，給你對照。",
            "rows": rows}


# ---------------------------------------------------------------- 2. 開盤前方向
def direction(score) -> int:
    try:
        s = int(score)
    except (TypeError, ValueError):
        return 0
    return 1 if s >= 2 else -1 if s <= -2 else 0


def record_preopen(t: dt.datetime, log: list[dict]) -> bool:
    """今天 09:00 前產生的開盤前方向記一筆（09:00 以後重跑的不算，避免看到開盤才寫）。"""
    p = read_json(DATA / "preopen.json")
    g = ts(p.get("generated_at"))
    if not g or not cal.is_trading_day(g.date()) or g.time() >= dt.time(9, 0) or g > t:
        return False
    d = g.date().isoformat()
    if any(r["date"] == d for r in log):
        return False
    log.append({"date": d, "generated_at": g.isoformat(timespec="minutes"), "summary": p.get("summary", ""),
                "score": p.get("score", ""), "direction": direction(p.get("score"))})
    return True


def fill_preopen(log: list[dict]) -> int:
    todo = [r for r in log if r.get("hit", "") == "" and r.get("open", "") == ""]
    if not todo:
        return 0
    start = (dt.date.fromisoformat(min(r["date"] for r in todo)) - dt.timedelta(days=12)).isoformat()
    day, _ = P.tx_sessions(start)
    tx = {x["date"]: x for x in P.tx_daily(day, {}, "next_day")}
    n = 0
    for r in todo:
        x = tx.get(r["date"])
        if not x:
            continue
        gap = (x["open"] / x["prev_close"] - 1) * 100
        dirn = int(r["direction"] or 0)
        r.update(contract=x["contract"], prev_close=f"{x['prev_close']:g}", open=f"{x['open']:g}", gap_pct=f"{gap:.3f}",
                 hit="" if dirn == 0 or gap == 0 else str(int((gap > 0) == (dirn > 0))))
        n += 1
    return n


def preopen_section(log: list[dict]) -> dict:
    done = [r for r in log if r.get("open")]
    calls = [r for r in done if r.get("hit") in ("0", "1")]
    v = (read_json(DATA / "validation.json").get("sections") or {}).get("preopen") or {}
    return {"key": "preopen", "title": "開盤前方向（開盤前檢查表）",
            "question": "分數 ≥2 說偏高、≤−2 說偏低的日子，台指期日盤開盤真的開高或開低嗎？",
            "unit_note": "跟規則驗證同一個算法：台指期日盤開盤對同一個合約前一天日盤收盤。分數 −1～+1（方向不明）不算。",
            "rows": [{"key": "gap_hit", "label": "有方向的日子開盤方向猜對", **wilson(sum(r["hit"] == "1" for r in calls), len(calls)),
                      "backtest": v.get("hit_gap_pct"),
                      "backtest_note": "回測過去一年" + (f"；只看夜盤漲跌也有 {((v.get('baselines') or {}).get('night_sign_gap_same_days') or {}).get('hit')}%"
                                                  if (v.get("baselines") or {}).get("night_sign_gap_same_days") else ""),
                      "days_recorded": len(done), "days_with_call": len(calls)}]}


# ---------------------------------------------------------------- 3. 今日 5 檔
def record_picks(t: dt.datetime, log: list[dict]) -> bool:
    """收盤後選的 5 檔：下一個交易日 09:00 前最後一版才算（早報看到的那一版）。"""
    p = read_json(DATA / "picks.json")
    based = p.get("based_on")
    g = ts(p.get("generated_at"))
    if not based or not g or not p.get("picks"):
        return False
    nxt = cal.next_trading_day(dt.date.fromisoformat(based))
    if t >= dt.datetime.combine(nxt, dt.time(9, 0), P.TZ):
        return False
    old = [r for r in log if r["pick_date"] == based]
    new = [{"pick_date": based, "trade_date": nxt.isoformat(), "rank": x.get("rank", i + 1), "symbol": x["symbol"],
            "name": x.get("name", ""), "pick_close": x.get("close", "")} for i, x in enumerate(p["picks"][:5])]
    if [r["symbol"] for r in old] == [r["symbol"] for r in new]:
        return False
    log[:] = [r for r in log if r["pick_date"] != based] + new
    return True


def fill_picks(log: list[dict], t: dt.datetime) -> int:
    todo = [r for r in log if not r.get("net_pct") and r["trade_date"] <= t.date().isoformat()]
    n = 0
    for s in sorted({r["symbol"] for r in todo}):
        mine = [r for r in todo if r["symbol"] == s]
        try:
            bars = {b["date"]: b for b in P.fm("TaiwanStockPrice", s, min(r["trade_date"] for r in mine)) if b.get("close")}
        except Exception as e:  # noqa: BLE001
            print(f"{s} 日線讀取失敗：{e}")
            continue
        for r in mine:
            b = bars.get(r["trade_date"])
            if not b or not float(b.get("open") or 0):
                continue
            oc = (float(b["close"]) / float(b["open"]) - 1) * 100
            r.update(open=f"{float(b['open']):g}", close=f"{float(b['close']):g}", oc_pct=f"{oc:.3f}",
                     cost_pct=f"{DAYTRADE_COST:.3f}", net_pct=f"{oc - DAYTRADE_COST:.3f}")
            n += 1
    return n


def picks_section(log: list[dict]) -> dict:
    done = [r for r in log if r.get("net_pct")]
    v = (read_json(DATA / "validation.json").get("sections") or {}).get("picks") or {}
    return {"key": "picks", "title": "今日 5 檔（收盤後選、下一個交易日開盤買收盤賣）",
            "question": "照選出來的 5 檔隔天開盤買、收盤賣，扣成本後每筆平均賺賠多少？",
            "unit_note": f"每筆扣手續費兩邊和當沖稅共 {DAYTRADE_COST:.3f}%（沒有折扣、沒有算滑價）。",
            "rows": [{"key": "picks_oc", "label": "每筆開盤買收盤賣（扣成本）", **mean_ci([float(r["net_pct"]) for r in done]),
                      "days": len({r["trade_date"] for r in done}), "backtest": v.get("top5_net"),
                      "backtest_note": "規則驗證回測（現在的股票池，有倖存者偏差）"}]}


# ---------------------------------------------------------------- 4. 盤中預測、5. 固定五檔、6. 價差
def predict_section() -> dict:
    h = [x for x in (read_json(DATA / "predict" / "summary.json").get("history") or []) if x.get("horizon_sec") == 900]
    trades = [(x.get("shadow_trades", x.get("trades")) or 0, x.get("shadow_trade_avg_pct", x.get("trade_avg_pct"))) for x in h]
    nt = sum(k for k, a in trades if a is not None)
    avg = round(sum(k * a for k, a in trades if a is not None) / nt, 3) if nt else None
    return {"key": "predict", "title": "盤中 15 分鐘預測（今日 5 檔）", "stopped": "2027-01-01",
            "question": "預測 15 分鐘後的價格，有沒有比「價格不變」準？模型說夠付成本的訊號，扣成本後賺不賺？",
            "unit_note": "準多少＝每天平均誤差比「價格不變」少幾 %（負的代表更差）。訊號是扣當沖成本和 1 跳價差後的平均。",
            "rows": [{"key": "mae_improve", "label": "模型每天比「價格不變」準多少",
                      **mean_ci([x.get("shadow_improve_pct", x["improve_pct"]) for x in h]),
                      "dates": [x["date"] for x in h]},
                     {"key": "trades", "label": "可交易訊號扣成本後平均", "n": nt, "unit": "%", "mean": avg, "lo": None, "hi": None,
                      "days_needed": None, "days": sum(1 for k, a in trades if k),
                      "verdict": "還沒有訊號" if not nt else "只有每天的平均，算不出可信範圍；筆數太少前不要當真"}]}


def track_section() -> dict:
    rows = [r for r in read_csv(DATA / "track" / "log.csv") if r.get("hit") in ("True", "False")]
    out = []
    for h, name in (("1", "隔天"), ("5", "5 個交易日後")):
        rs = [r for r in rows if r["h"] == h]
        out.append({"key": f"h{h}", "label": f"{name}方向猜對（技術＋新聞財報）",
                    **wilson(sum(r["hit"] == "True" for r in rs), len(rs))})
        rt = [r for r in rs if r.get("hit_tech") in ("True", "False")]
        out.append({"key": f"h{h}_tech", "label": f"{name}方向猜對（只用技術模型）",
                    **wilson(sum(r["hit_tech"] == "True" for r in rt), len(rt))})
    return {"key": "track", "title": "固定五檔隔天和 5 天後預測", "question": "預測漲跌方向猜對幾成？",
            "unit_note": "每檔每天算一次。預測「不變」（50%）的不算。要分出 55% 和 50% 大約要 385 次。", "rows": out}


def spread_section() -> dict | None:
    rows = read_csv(DATA / "predict" / "spreads.csv")
    if not rows:
        return None
    out = []
    for w in ("09:00-09:05", "09:00-09:30", "全天"):
        rs = [r for r in rows if r.get("window") == w and r.get("median_half_spread_pct")]
        if not rs:
            continue
        real = [float(r["median_half_spread_pct"]) for r in rs]
        assumed = [float(r["assumed_slip_pct"]) for r in rs]
        m = mean_ci([a - b for a, b in zip(real, assumed)])
        m["verdict"] = ("實際比假設高，回測成本算少了" if (m["lo"] or 0) > 0 else "實際比假設低" if (m["hi"] or 0) < 0
                        else m["verdict"])
        out.append({"key": f"spread_{w}", "label": f"{w} 實際半個價差減回測假設滑價", **m,
                    "real_median": round(stx.median(real), 4), "assumed_median": round(stx.median(assumed), 4)})
    return {"key": "spread", "title": "今日 5 檔真實買賣價差", "question": "開盤附近實際買賣價差，比回測假設的滑價大還小？",
            "unit_note": "每檔每天一筆。正的代表實際成本比回測假設高。", "rows": out}


# ---------------------------------------------------------------- 主程式
def build(pre_log: list[dict], pick_log: list[dict]) -> dict:
    secs = []
    for fn in (paper_section, lambda: preopen_section(pre_log), lambda: picks_section(pick_log), predict_section,
               track_section, spread_section):
        try:
            s = fn()
            if s:
                secs.append(s)
        except Exception as e:  # noqa: BLE001
            secs.append({"key": "error", "title": "這一段算不出來", "question": str(e), "rows": []})
    return {"generated_at": now().isoformat(timespec="minutes"),
            "note": ("這裡只算開始實際記錄以後的日子（不是回測）。範圍是 95% 可信範圍：整個在 0 以上才算看得出有賺，"
                     "包含 0 就是還看不出來。「還要幾天」是照目前的平均和起伏粗估，平均很接近 0 時會很大，代表可能根本沒有優勢。"
                     "天數少的時候結果主要是運氣，不要拿來加碼。"),
            "sections": secs}


def main() -> int:
    dry = "--dry-run" in sys.argv
    t = now()
    pre_log, pick_log = read_csv(PRE_LOG), read_csv(PICK_LOG)
    for name, fn in (("開盤前方向", lambda: record_preopen(t, pre_log)), ("今日 5 檔", lambda: record_picks(t, pick_log)),
                     ("開盤前方向成績", lambda: fill_preopen(pre_log)), ("今日 5 檔成績", lambda: fill_picks(pick_log, t))):
        try:
            print(name, fn())
        except Exception as e:  # noqa: BLE001
            print(f"{name}失敗（下次再補）：{e}")
    out = build(pre_log, pick_log)
    for s in out["sections"]:
        print(f"== {s['title']}")
        for r in s["rows"]:
            print(f"  {r['label']}：{r.get('n')} 筆，平均 {r.get('mean')}，範圍 {r.get('lo')}～{r.get('hi')}，"
                  f"{r.get('verdict')}" + (f"，約還要 {r['days_needed']} 筆" if r.get("days_needed") else ""))
    if dry:
        return 0
    write_csv(PRE_LOG, pre_log, PRE_FIELDS)
    write_csv(PICK_LOG, pick_log, PICK_FIELDS)
    (OUT / "scorecard.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
