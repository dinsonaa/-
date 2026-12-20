#!/usr/bin/env python3
"""規則驗證：把看板上「沒有驗證過的規則」放回過去一年，看它們到底有沒有用。

驗證三套規則（都和「什麼都不做／每天都一樣」比）：
  1. 開盤前檢查表的方向分數與部位建議（preopen.py）
     用每天開盤前就知道的資料重建：美股三大指數、美國科技供應鏈 7 檔、VIX、台指期夜盤。
     （試撮漲跌家數、亞洲早盤沒有歷史資料，所以不含；分數範圍比實際少 2 分。）
     看：分數偏多／偏空的日子，加權指數開盤跳空、全天漲跌的方向猜對幾成；「觀望」的日子是不是真的震盪比較大。
  2. 加碼與停損訊號（signals.csv 的 4 個條件；停損線是固定價位，不能拿來回測）
     看：訊號「已達成」的日子，之後 5、20 個交易日加權指數的漲跌，和全部日子比。
  3. 今日 5 檔的選股分數（fetch_data.build_picks 的振幅 × 量能 × 趨勢）
     看：分數高的股票隔天振幅是不是真的比較大（當沖要有振幅），分數前 5 名隔天開盤買、收盤賣有沒有賺（扣成本）。
     股票池是現在的重點個股＋當沖候選（有倖存者偏差，只能當參考）。法人買賣超和美股連動沒有歷史資料，不含。

資料：FinMind（TAIEX、美股、VIX、台指期、外資期貨、三大法人、匯率、個股日線）。
輸出：docs/data/validation.json。每週六自動跑一次（.github/workflows/validate.yml）。
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import statistics as stx
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
OUT = DATA / "validation.json"
TPE = dt.timezone(dt.timedelta(hours=8))
FM = "https://api.finmindtrade.com/api/v4/data"
TOKEN = os.environ.get("FINMIND_TOKEN", "").strip()
DAYS = 400
ERRORS: list[str] = []
S = requests.Session()


def now() -> dt.datetime:
    return dt.datetime.now(TPE)


def log(msg: str) -> None:
    print(f"[{now():%H:%M:%S}] {msg}", flush=True)


def fm(dataset: str, data_id: str | None = None, days: int = DAYS) -> list[dict]:
    p = {"dataset": dataset, "start_date": str(now().date() - dt.timedelta(days=days))}
    if data_id:
        p["data_id"] = data_id
    if TOKEN:
        p["token"] = TOKEN
    for i in range(3):
        try:
            r = S.get(FM, params=p, timeout=60)
            j = r.json()
            if j.get("status") in (200, "200"):
                time.sleep(0.3)
                return j.get("data") or []
            raise RuntimeError(j.get("msg"))
        except Exception as e:  # noqa: BLE001
            if i == 2:
                ERRORS.append(f"{dataset} {data_id or ''}：{str(e)[:120]}")
                log(f"⚠ {dataset} {data_id}: {e}")
            time.sleep(5 * (i + 1))
    return []


def mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 3) if xs else None


def rate(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(1 for x in xs if x) / len(xs) * 100, 1) if xs else None


def spearman(a: list[float], b: list[float]) -> float | None:
    if len(a) < 5:
        return None

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        for k, i in enumerate(order):
            r[i] = k
        return r
    ra, rb = ranks(a), ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = math.sqrt(sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb))
    return num / den if den else None


# ---------------------------------------------------------------- 共用資料
def taiex() -> list[dict]:
    rows = fm("TaiwanStockPrice", "TAIEX")
    out = [{"date": r["date"], "open": float(r["open"]), "high": float(r["max"]), "low": float(r["min"]),
            "close": float(r["close"])} for r in rows if r.get("close")]
    out.sort(key=lambda r: r["date"])
    if len(out) < 100:
        raise RuntimeError(f"加權指數資料太少（{len(out)} 天）")
    return out


def us_pct(sym: str) -> dict[str, float]:
    """美股每天漲跌 %（key 是美國日期）。"""
    rows = sorted((r for r in fm("USStockPrice", sym) if r.get("Close")), key=lambda r: r["date"])
    out = {}
    for i in range(1, len(rows)):
        a, b = float(rows[i - 1]["Close"]), float(rows[i]["Close"])
        if a:
            out[rows[i]["date"]] = (b / a - 1) * 100
    return out


def us_close(sym: str) -> dict[str, float]:
    return {r["date"]: float(r["Close"]) for r in fm("USStockPrice", sym) if r.get("Close")}


def last_before(d: dict, day: str):
    ks = [k for k in d if k < day]
    return d[max(ks)] if ks else None


# ---------------------------------------------------------------- 1. 開盤前檢查表
def fut_oc(b: dict | None) -> float | None:
    """台指期日盤 8:45 開盤到 13:45 收盤的點數（真的能在開盤時下單的價格）。"""
    try:
        return float(b["close"]) - float(b["open"]) if b else None
    except (KeyError, TypeError, ValueError):
        return None


def night_convention(bars: dict, days: list[str]) -> dict:
    """檢查 FinMind 的夜盤日期是「接著的交易日」還是「開始那天」。
    夜盤記在 d、且在日盤 d 之前 → 夜盤收盤 ≈ 日盤 d 開盤；夜盤在日盤 d 之後 → 夜盤開盤 ≈ 日盤 d 收盤。"""
    before, after = [], []
    for d in days:
        n, p = bars.get(("after_market", d)), bars.get(("position", d))
        if not n or not p or n.get("contract_date") != p.get("contract_date"):
            continue
        try:
            nc, no, po, pc = float(n["close"]), float(n["open"]), float(p["open"]), float(p["close"])
        except (KeyError, TypeError, ValueError):
            continue
        before.append(abs(nc - po))
        after.append(abs(no - pc))
    if len(before) < 20:
        return {"checked": len(before)}
    mb, ma = stx.median(before), stx.median(after)
    return {"checked": len(before), "median_night_close_vs_day_open": mb, "median_night_open_vs_day_close": ma,
            "night_is_after_day": ma < mb}


def validate_preopen(tx: list[dict]) -> dict:
    idx = {s: us_pct(s) for s in ("^IXIC", "^GSPC", "^SOX")}
    sup = {s: us_pct(s) for s in ("NVDA", "AAPL", "AMD", "AVGO", "MU", "QCOM", "ASML")}
    vix = us_close("^VIX")
    fut = [r for r in fm("TaiwanFuturesDaily", "TX") if str(r.get("contract_date", "")).strip().isdigit()
           and len(str(r.get("contract_date")).strip()) == 6 and r.get("close")]
    # 每天近月合約：夜盤（記在接著的交易日）與日盤
    near: dict[tuple[str, str], float] = {}
    bars: dict[tuple[str, str], dict] = {}
    for sess in ("after_market", "position"):
        by_day: dict[str, list[dict]] = {}
        for r in fut:
            if r.get("trading_session") == sess:
                by_day.setdefault(r["date"], []).append(r)
        for d, rs in by_day.items():
            b = min(rs, key=lambda r: r["contract_date"])
            near[(sess, d)] = float(b["close"])
            bars[(sess, d)] = b
    conv = night_convention(bars, [t["date"] for t in tx])
    log(f"夜盤日期檢查：{conv}")
    if conv.get("night_is_after_day"):
        # FinMind 把夜盤記在開始那天（日盤之後）→ 改記到下一個交易日，避免用到當天收盤後才有的資料
        days = [t["date"] for t in tx]
        shifted = {}
        for i in range(len(days) - 1):
            if ("after_market", days[i]) in near:
                shifted[("after_market", days[i + 1])] = near[("after_market", days[i])]
        near = {k: v for k, v in near.items() if k[0] != "after_market"}
        near.update(shifted)
    rows = []
    for i in range(1, len(tx)):
        d, prev = tx[i]["date"], tx[i - 1]
        score, parts = 0, {}
        key = [last_before(idx[s], d) for s in idx]
        key = [x for x in key if x is not None]
        if key:
            a = sum(key) / len(key)
            parts["us"] = 1 if a >= 1 else -1 if a <= -1 else 0
        sp = [last_before(sup[s], d) for s in sup]
        sp = [x for x in sp if x is not None]
        if sp:
            a, ups = sum(sp) / len(sp), sum(x > 0 for x in sp)
            parts["supply"] = 1 if a >= 1.5 and ups >= 5 else -1 if a <= -1.5 and ups <= 2 else 0
        v = last_before(vix, d)
        if v is not None:
            parts["vix"] = -1 if v >= 30 else 0
        n, dc = near.get(("after_market", d)), near.get(("position", prev["date"]))
        night_pct = None
        if n and dc:
            pct = night_pct = (n / dc - 1) * 100
            parts["night"] = 1 if pct >= 0.5 else -1 if pct <= -0.5 else 0
        us_avg = (sum(key) / len(key)) if key else None
        if len(parts) < 3:
            continue
        score = sum(parts.values())
        level = 2 if (v or 0) >= 30 else 1 if (v or 0) >= 20 else 0
        if -1 <= score <= 1:
            level = 2 if level >= 1 else 1
        t = tx[i]
        rows.append({"date": d, "score": score, "level": level, "night_pct": night_pct, "us_avg": us_avg,
                     "gap": (t["open"] / prev["close"] - 1) * 100, "day": (t["close"] / prev["close"] - 1) * 100,
                     "oc": (t["close"] / t["open"] - 1) * 100,
                     "fut_oc": fut_oc(bars.get(("position", d))),
                     "range": (t["high"] - t["low"]) / prev["close"] * 100})
    if len(rows) < 60:
        raise RuntimeError(f"能重建的日子太少（{len(rows)} 天）")

    def grp(sel, name):
        g = [r for r in rows if sel(r)]
        return {"name": name, "days": len(g), "gap_up": rate([r["gap"] > 0 for r in g]), "day_up": rate([r["day"] > 0 for r in g]),
                "mean_gap": mean([r["gap"] for r in g]), "mean_day": mean([r["day"] for r in g]), "mean_range": mean([r["range"] for r in g])}
    groups = [grp(lambda r: r["score"] >= 2, "偏多（分數 ≥ +2）"), grp(lambda r: r["score"] <= -2, "偏空（分數 ≤ −2）"),
              grp(lambda r: -1 <= r["score"] <= 1, "方向不明"), grp(lambda r: True, "全部日子")]
    bull, bear, base = groups[0], groups[1], groups[3]
    hit_gap = None
    if bull["days"] + bear["days"]:
        hit_gap = round(((bull["gap_up"] or 0) * bull["days"] + (100 - (bear["gap_up"] or 0)) * bear["days"]) / (bull["days"] + bear["days"]), 1)
    hit_day = None
    if bull["days"] + bear["days"]:
        hit_day = round(((bull["day_up"] or 0) * bull["days"] + (100 - (bear["day_up"] or 0)) * bear["days"]) / (bull["days"] + bear["days"]), 1)
    def naive(field, out_key, sel=lambda r: True):
        g = [r for r in rows if r.get(field) is not None and r[field] != 0 and sel(r)]
        return {"days": len(g), "hit": rate([(r[field] > 0) == (r[out_key] > 0) for r in g])}
    directional = lambda r: abs(r["score"]) >= 2  # noqa: E731
    baselines = {
        "night_sign_gap": naive("night_pct", "gap"), "night_sign_day": naive("night_pct", "day"),
        "us_sign_gap": naive("us_avg", "gap"), "us_sign_day": naive("us_avg", "day"),
        "night_sign_gap_same_days": naive("night_pct", "gap", directional),
        "night_sign_day_same_days": naive("night_pct", "day", directional),
        "always_up_gap": rate([r["gap"] > 0 for r in rows]), "always_up_day": rate([r["day"] > 0 for r in rows]),
        "night_convention": conv,
    }
    log(f"對照組：{baselines}")
    dirs = [r for r in rows if directional(r)]
    hit_oc = rate([(r["score"] > 0) == (r["oc"] > 0) for r in dirs])
    baselines["night_sign_oc_same_days"] = naive("night_pct", "oc", directional)
    baselines["always_up_oc"] = rate([r["oc"] > 0 for r in rows])
    fd = [r for r in dirs if r["fut_oc"] is not None]
    hit_fut = rate([(r["score"] > 0) == (r["fut_oc"] > 0) for r in fd])
    pts = [(1 if r["score"] > 0 else -1) * r["fut_oc"] for r in fd]
    paper = {"days": len(fd), "hit": hit_fut, "avg_pts": mean(pts), "total_pts": round(sum(pts), 1) if pts else None,
             "cost_pts_per_trade": 4, "net_total_pts": round(sum(pts) - 4 * len(pts), 1) if pts else None,
             "night_sign_hit": naive("night_pct", "fut_oc", lambda r: directional(r) and r["fut_oc"] is not None)["hit"]}
    baselines["tx_open_to_close"] = paper
    log(f"台指期 8:45 開盤照分數方向進場、收盤出場：{paper}")
    log(f"開盤後到收盤：分數方向猜對 {hit_oc}%，對照 {baselines['night_sign_oc_same_days']}，每天都猜漲 {baselines['always_up_oc']}%")
    levels = [grp(lambda r, k=k: r["level"] == k, n) for k, n in ((0, "建議照平常部位"), (1, "建議縮小部位"), (2, "建議觀望"))]
    vol_ok = None
    if levels[0]["days"] and levels[2]["days"]:
        vol_ok = (levels[2]["mean_range"] or 0) > (levels[0]["mean_range"] or 0)
    ns = baselines["night_sign_gap_same_days"]["hit"]
    verdict = (f"有方向的日子（{bull['days'] + bear['days']} 天）開盤跳空方向猜對 {hit_gap}%，"
               f"但只看夜盤漲跌也能猜對 {ns}%：跳空在開盤前大多已經反映在夜盤，這個數字沒有偷看資料，只是不難猜。"
               f"真正能下單的 8:45 台指期開盤到收盤，方向猜對 {hit_fut}%（只看夜盤 {paper['night_sign_hit']}%）"
               + ("，跟擲硬幣差不多，開盤後照這個分數做方向沒有優勢。" if (hit_fut or 0) < 55 else "，有些參考價值。")
               + (f"「建議觀望」的日子平均振幅 {levels[2]['mean_range']}%，比「照平常部位」的 {levels[0]['mean_range']}% "
                  + ("大，部位建議方向正確。" if vol_ok else "沒有比較大，部位建議沒有幫助。") if vol_ok is not None else ""))
    return {"days": len(rows), "from": rows[0]["date"], "to": rows[-1]["date"], "groups": groups, "levels": levels,
            "hit_gap_pct": hit_gap, "hit_day_pct": hit_day, "hit_oc_pct": hit_oc, "hit_tx_open_close_pct": hit_fut, "baselines": baselines, "verdict": verdict,
            "note": ("用開盤前就知道的資料重建：美股三大指數、7 檔美國科技股、VIX、台指期夜盤（已確認夜盤在當天日盤之前）；"
                     "試撮與亞洲早盤沒有歷史資料不含。「全天漲跌」從前一天收盤算，包含開盤跳空；"
                     "加權指數 9:00 的開盤價有很多股票還沒成交，所以開盤後的方向改用台指期 8:45 開盤價來算。")}


# ---------------------------------------------------------------- 2. 加碼與停損訊號
def validate_signals(tx: list[dict]) -> dict:
    cfg = {}
    try:
        cfg = json.loads((DATA / "signals_config.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    oi_max = float(cfg.get("foreign_short_max") or 85000)
    closes = [r["close"] for r in tx]
    dates = [r["date"] for r in tx]
    pos = {d: i for i, d in enumerate(dates)}

    def fwd(i, n):
        return (closes[i + n] / closes[i] - 1) * 100 if i + n < len(closes) else None

    inst: dict[str, float] = {}
    for r in fm("TaiwanStockTotalInstitutionalInvestors"):
        if "Foreign" in str(r.get("name", "")) and "Dealer" not in str(r.get("name", "")):
            inst[r["date"]] = inst.get(r["date"], 0.0) + float(r.get("buy") or 0) - float(r.get("sell") or 0)
    oi: dict[str, float] = {}
    for r in fm("TaiwanFuturesInstitutionalInvestors", "TX"):
        if "外資" in str(r.get("institutional_investors", "")):
            oi[r["date"]] = -(float(r["long_open_interest_balance_volume"]) - float(r["short_open_interest_balance_volume"]))
    fxr = sorted(((r["date"], (float(r["spot_buy"]) + float(r["spot_sell"])) / 2) for r in fm("TaiwanExchangeRate", "USD")
                  if r.get("spot_buy") and r.get("spot_sell") and float(r["spot_buy"]) > 0), key=lambda x: x[0])
    fx_ok = {fxr[i][0]: fxr[i][1] < sum(x for _, x in fxr[i - 5:i]) / 5 for i in range(5, len(fxr))}
    rules = [
        ("外資現貨轉為買超", lambda d, i: inst.get(d, None) and inst[d] > 0 if d in inst else None),
        (f"外資台指期淨空單低於 {oi_max / 10000:g} 萬口", lambda d, i: (oi[d] < oi_max) if d in oi else None),
        ("新台幣止貶（低於前 5 日平均）", lambda d, i: fx_ok.get(d)),
        ("加權指數站回月線", lambda d, i: closes[i] > sum(closes[i - 19:i + 1]) / 20 if i >= 19 else None),
    ]
    base5 = [fwd(i, 5) for i in range(len(closes))]
    base20 = [fwd(i, 20) for i in range(len(closes))]
    out = []
    for name, fn in rules:
        on, off = [], []
        for d in dates:
            i = pos[d]
            s = fn(d, i)
            if s is None:
                continue
            (on if s else off).append(i)
        r5_on, r5_off = [fwd(i, 5) for i in on], [fwd(i, 5) for i in off]
        r20_on, r20_off = [fwd(i, 20) for i in on], [fwd(i, 20) for i in off]
        m_on, m_off = mean(r5_on), mean(r5_off)
        useful = m_on is not None and m_off is not None and m_on - m_off > 0.3 and (rate([x > 0 for x in r5_on if x is not None]) or 0) >= 55
        out.append({"signal": name, "days_on": len(on), "days_off": len(off),
                    "fwd5_on": m_on, "fwd5_off": m_off, "up5_on": rate([x > 0 for x in r5_on if x is not None]),
                    "fwd20_on": mean(r20_on), "fwd20_off": mean(r20_off),
                    "verdict": ("達成後 5 天表現比沒達成好" if useful else "達成與否，之後 5 天表現差不多或更差")})
    return {"rules": out, "base_fwd5": mean(base5), "base_up5": rate([x > 0 for x in base5 if x is not None]),
            "base_fwd20": mean(base20),
            "note": "「停損線」是固定價位（你自己設的），不能拿來回測，所以不在這裡。訊號只看加權指數之後的漲跌，不代表個股。",
            "verdict": f"{sum(1 for r in out if r['verdict'].startswith('達成後'))}/{len(out)} 個訊號在過去一年看得出用處。"}


# ---------------------------------------------------------------- 3. 今日 5 檔的選股分數
def validate_picks() -> dict:
    syms = []
    for name in ("stocks.csv", "daytrade.csv"):
        try:
            for r in csv.DictReader(open(DATA / name, encoding="utf-8")):
                s = r["symbol"]
                if s not in syms and not s.startswith("00"):
                    syms.append(s)
        except FileNotFoundError:
            pass
    bars: dict[str, list[dict]] = {}
    for s in syms:
        rows = sorted((r for r in fm("TaiwanStockPrice", s, days=260) if r.get("close")), key=lambda r: r["date"])
        if len(rows) >= 60:
            bars[s] = [{"date": r["date"], "open": float(r["open"]), "high": float(r["max"]), "low": float(r["min"]),
                        "close": float(r["close"]), "vol": float(r["Trading_Volume"] or 0)} for r in rows]
    if len(bars) < 10:
        raise RuntimeError(f"個股日線太少（{len(bars)} 檔）")
    days = sorted({b["date"] for bs in bars.values() for b in bs})
    idx = {s: {b["date"]: i for i, b in enumerate(bs)} for s, bs in bars.items()}
    corr_score, corr_atr, top_range, all_range, top_ret = [], [], [], [], []
    for d in days[30:-1]:
        pts = []
        for s, bs in bars.items():
            i = idx[s].get(d)
            if i is None or i < 25 or i + 1 >= len(bs):
                continue
            c = [b["close"] for b in bs[:i + 1]]
            trs = [max(bs[k]["high"] - bs[k]["low"], abs(bs[k]["high"] - c[k - 1]), abs(bs[k]["low"] - c[k - 1])) for k in range(i - 9, i + 1)]
            atr = sum(trs) / 10 / c[-1] * 100
            v5 = sum(b["vol"] for b in bs[i - 5:i]) / 5
            if not v5:
                continue
            vr = bs[i]["vol"] / v5
            ma5, ma20 = sum(c[-5:]) / 5, sum(c[-20:]) / 20
            trend = (c[-1] > ma5) + (ma5 > ma20) + 0.5 * (c[-1] > c[-2])
            score = min(atr, 12) * (0.5 + 0.5 * min(vr, 3)) * (1 + 0.15 * trend)
            n = bs[i + 1]
            rng = (n["high"] - n["low"]) / c[-1] * 100
            ret = (n["close"] / n["open"] - 1) * 100
            pts.append((score, atr, rng, ret))
        if len(pts) < 10:
            continue
        cs, ca = spearman([p[0] for p in pts], [p[2] for p in pts]), spearman([p[1] for p in pts], [p[2] for p in pts])
        if cs is not None:
            corr_score.append(cs)
        if ca is not None:
            corr_atr.append(ca)
        top = sorted(pts, key=lambda p: -p[0])[:5]
        top_range += [p[2] for p in top]
        all_range += [p[2] for p in pts]
        top_ret += [p[3] for p in top]
    cost = (0.001425 * 2 + 0.0015) * 100
    out = {"stocks": len(bars), "days": len(corr_score),
           "corr_score_range": mean(corr_score), "corr_atr_range": mean(corr_atr),
           "top5_next_range": mean(top_range), "all_next_range": mean(all_range),
           "top5_open_to_close": mean(top_ret), "cost_pct": round(cost, 3),
           "top5_net": round((mean(top_ret) or 0) - cost, 3), "top5_up": rate([x > 0 for x in top_ret])}
    better = (out["corr_score_range"] or 0) > (out["corr_atr_range"] or 0) + 0.02
    out["verdict"] = (f"分數和隔天振幅的相關 {out['corr_score_range']}，只看過去振幅 {out['corr_atr_range']}："
                      + ("量能與趨勢有加分；" if better else "量能與趨勢沒有比只看振幅更好；")
                      + f"分數前 5 名隔天振幅平均 {out['top5_next_range']}%（全部 {out['all_next_range']}%），"
                      + f"開盤買收盤賣平均 {out['top5_open_to_close']}%，扣掉手續費與當沖稅 {out['cost_pct']}% 後 {out['top5_net']}%。")
    out["note"] = ("股票池是現在的重點個股＋當沖候選（有倖存者偏差）；法人買賣超與美股連動沒有歷史資料，不含；"
                   "相關係數是每天橫向比較後取平均，0 表示沒關係、1 表示完全一致。")
    return out


def main() -> int:
    out = {"generated_at": now().isoformat(timespec="minutes"), "sections": {}}
    try:
        tx = taiex()
    except Exception as e:  # noqa: BLE001
        ERRORS.append(f"加權指數：{e}")
        tx = []
    for key, fn, args in (("preopen", validate_preopen, (tx,)), ("signals", validate_signals, (tx,)), ("picks", validate_picks, ())):
        if args and not args[0]:
            continue
        try:
            out["sections"][key] = fn(*args)
            log(f"{key}：{out['sections'][key].get('verdict')}")
        except Exception as e:  # noqa: BLE001
            ERRORS.append(f"{key}：{type(e).__name__} {e}")
            log(f"⚠ {key}: {e}")
            try:
                old = json.loads(OUT.read_text(encoding="utf-8"))
                if key in old.get("sections", {}):
                    out["sections"][key] = {**old["sections"][key], "stale": True}
            except Exception:  # noqa: BLE001
                pass
    out["errors"] = ERRORS
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("VALIDATION_JSON_BEGIN")
    print(json.dumps(out, ensure_ascii=False))
    print("VALIDATION_JSON_END")
    return 0 if out["sections"] else 1


if __name__ == "__main__":
    sys.exit(main())
