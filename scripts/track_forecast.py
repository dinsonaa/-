"""固定股票組的漲跌預測與準確率追蹤（docs/data/track/）。

每個交易日：
  盤後（約 15:50）：先對答案（之前的預測有收盤價了就算分），再對下一個交易日（1 日）與 5 個交易日後（5 日）做預測。
  盤前（約 08:15）：美股收盤後，把前一晚費城半導體和台指期夜盤的漲跌加進去，更新同一筆預測。09:00 開盤後就鎖定，不再修改。

預測怎麼來（全部公開、可重算）：
  1. 技術模型：用這組 5 檔過去一年的日 K，把「隔天（或 5 天後）漲跌」對 8 個數字做脊迴歸（ridge）：
     今天漲跌、5 日漲跌、離 20／60 日線多遠、RSI、量比、在 20 日高低區間的位置、前一晚費城半導體漲跌、
     前一晚台指期夜盤漲跌（夜盤收盤比前一天日盤結算價，12/24 起加入）。
     漲跌都先除以這檔最近 20 天的波動，5 檔可以共用一個模型。
     再乘上「樣本外校準倍數」（0～1）：用滾動歷史模擬的樣本外預測估出來；模型沒用時接近 0，預測退回「不變」。
  2. 新聞調整：Yahoo 股市新聞 RSS 近 3 天標題的偏多／偏空字詞，淨值每 1 則調 ±0.05 個波動單位（最多 ±3 則）。
  3. 財報調整（只用在 5 日）：最新月營收年增 ≥30% 且月增 ≥0 → +0.05；年增 <0 → −0.05。
  新聞與財報的調整沒有經過回測，所以權重刻意很小，成績單會分開記「只用技術模型」和「加上新聞財報」兩種分數。

隔天高低差（12/24 起加入，不是方向）：
  用「昨天、近 5 天、近 22 天的平均高低差」預測隔天（最高−最低）÷ 前一天收盤，5 檔共用一個模型（取對數做迴歸）。
  80% 範圍用訓練期誤差的 10%／90% 分位。對照組是「近 20 天平均高低差」（一樣先在訓練期校準），兩者都是樣本外比。
  每天的高低差預測另外記在 range_log.json，隔天收盤後對答案。

輸出：
  docs/data/track/range_log.json 高低差預測與對答案
  docs/data/track/log.json   每一筆預測與對答案結果（永久保留）
  docs/data/track/log.csv    同上，給試算表用
  docs/data/track/latest.json 網頁用：最新預測、成績單、歷史模擬
環境變數：FUGLE_API_KEY（日 K）、FINMIND_TOKEN（選用，美股）。
"""
from __future__ import annotations

import bisect
import csv
import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import research as R  # noqa: E402  共用資料抓取（富果日 K、證交所財報、Yahoo 新聞、FinMind 美股）
import tw_calendar as cal  # noqa: E402

OUT = R.DATA / "track"
HORIZONS = (1, 5)
FEATS = ["今天漲跌", "5 日漲跌", "離 20 日線", "離 60 日線", "RSI", "量比", "20 日區間位置", "費半前一晚", "夜盤前一晚"]
N_BASE = 7          # 前 7 個是收盤就知道的；後面 2 個（費半、夜盤）要等到隔天開盤前
LAM = 0.05          # 脊迴歸懲罰（乘上樣本數）
BT_DAYS = 120       # 歷史模擬：最近 120 個交易日
BT_STEP = 10        # 每 10 天重新訓練一次
NEWS_W = 0.05
FUND_W = 0.05
CHANGE_LOCK = dt.time(9, 0)


def now() -> dt.datetime:
    return R.now()


def next_weekday(d: dt.date) -> dt.date:
    """下一個交易日（跳過週末和證交所公布的休市日）。"""
    return cal.next_trading_day(d)


def add_weekdays(d: dt.date, n: int) -> dt.date:
    for _ in range(n):
        d = next_weekday(d)
    return d


# ---------- 資料 ----------
def load_rows(sym: str) -> list[dict]:
    rows = R.candles(sym)
    t = now()
    rows = [r for r in rows if r.get("close")]
    # 收盤資料要 14:30 後才算定案；盤中跑的話把今天那根拿掉
    if rows and rows[-1]["date"][:10] == t.date().isoformat() and t.time() < dt.time(14, 30):
        rows = rows[:-1]
    for r in rows:
        r["date"] = r["date"][:10]
    return rows


def us_overnight() -> dict[str, float]:
    """美股日期 → 費城半導體當天漲跌（%）。台股 D 日收盤後的那一晚 = 美股 D 日。"""
    ser = R.us_series("^SOX")
    ds = sorted(ser)
    return {ds[i]: (ser[ds[i]] / ser[ds[i - 1]] - 1) * 100 for i in range(1, len(ds))}


def night_after() -> dict[str, float]:
    """台股日期 D → D 收盤後那一晚的台指期夜盤漲跌（%，夜盤收盤比 D 日盤結算價，近月合約）。
    FinMind 把夜盤記在它接著的那個交易日（記為 12/24 的是 12/23 15:00～12/24 05:00），所以對到「前一個」日盤日期。"""
    import os
    params = {"dataset": "TaiwanFuturesDaily", "data_id": "TX", "start_date": str(now().date() - dt.timedelta(days=420))}
    if os.environ.get("FINMIND_TOKEN"):
        params["token"] = os.environ["FINMIND_TOKEN"]
    j = R.getj("https://api.finmindtrade.com/api/v4/data", params=params) or {}
    rows = [r for r in (j.get("data") or [])
            if str(r.get("contract_date", "")).strip().isdigit() and len(str(r["contract_date"]).strip()) == 6 and r.get("close")]
    if not rows:
        R.errors.append(f"FinMind 台指期夜盤：{j.get('msg', '沒有資料')}")
        return {}
    pos = {(r["date"], r["contract_date"]): float(r.get("settlement_price") or r["close"])
           for r in rows if r.get("trading_session") == "position"}
    pdates = sorted({d for d, _ in pos})
    nights: dict[str, list] = {}
    for r in rows:
        if r.get("trading_session") == "after_market":
            nights.setdefault(r["date"], []).append(r)
    out = {}
    for d, rs in nights.items():
        n = min(rs, key=lambda r: r["contract_date"])
        k = bisect.bisect_left(pdates, d) - 1
        if k < 0:
            continue
        settle = pos.get((pdates[k], n["contract_date"]))
        if settle:
            out[pdates[k]] = (float(n["close"]) / settle - 1) * 100
    return out


# ---------- 特徵 ----------
def feat(rows: list[dict], i: int, us: dict[str, float], night: dict[str, float] | None = None):
    """第 i 天收盤後可知的特徵（費半用 i 當晚，盤前版才有）。回傳 (特徵, 20 日波動%)。"""
    if i < 60:
        return None, None
    c = [r["close"] for r in rows[: i + 1]]
    rets = [(c[k] / c[k - 1] - 1) * 100 for k in range(len(c) - 20, len(c))]
    sig = float(np.std(rets, ddof=1))
    if not sig or not math.isfinite(sig):
        return None, None
    p = c[-1]
    ma20, ma60 = sum(c[-20:]) / 20, sum(c[-60:]) / 60
    rsi = R.rsi(c[-61:]) or 50
    vols = [r.get("volume") or 0 for r in rows[i - 19: i + 1]]
    v5, v20 = sum(vols[-5:]) / 5, sum(vols) / 20
    hi = max(r["high"] for r in rows[i - 19: i + 1]); lo = min(r["low"] for r in rows[i - 19: i + 1])
    x = [
        rets[-1] / sig,
        (p / c[-6] - 1) * 100 / (sig * math.sqrt(5)),
        (p / ma20 - 1) * 100 / sig,
        (p / ma60 - 1) * 100 / sig / 3,
        (rsi - 50) / 50,
        math.log(v5 / v20) if v5 > 0 and v20 > 0 else 0.0,
        ((p - lo) / (hi - lo) - 0.5) if hi > lo else 0.0,
        us.get(rows[i]["date"], 0.0) / sig,
        (night or {}).get(rows[i]["date"], 0.0) / sig,
    ]
    return x, sig


def samples(data: dict, us: dict, h: int, night: dict | None = None):
    X, Y, base, end, sym_of = [], [], [], [], []
    for sym, rows in data.items():
        c = [r["close"] for r in rows]
        for i in range(60, len(rows) - h):
            x, sig = feat(rows, i, us, night)
            if x is None:
                continue
            X.append(x); Y.append((c[i + h] / c[i] - 1) * 100 / sig)
            base.append(rows[i]["date"]); end.append(rows[i + h]["date"]); sym_of.append(sym)
    return np.array(X), np.array(Y), base, end, sym_of


def fit(X: np.ndarray, Y: np.ndarray):
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1
    Z = (X - mu) / sd
    n, k = Z.shape
    A = Z.T @ Z + LAM * n * np.eye(k)
    w = np.linalg.solve(A, Z.T @ (Y - Y.mean()))
    return {"mu": mu, "sd": sd, "w": w, "b": float(Y.mean())}


def predict(m, x):
    z = (np.asarray(x) - m["mu"]) / m["sd"]
    return float(m["b"] + z @ m["w"]), z * m["w"]


def metrics(p: np.ndarray, y: np.ndarray, r1: np.ndarray) -> dict:
    big = np.abs(p) >= np.quantile(np.abs(p), 0.7)
    called = p != 0
    return {
        "hit": round(float(np.mean(np.sign(p[called]) == np.sign(y[called]))) * 100, 1) if called.any() else None,
        "hit_always_up": round(float(np.mean(y > 0)) * 100, 1),
        "hit_follow_today": round(float(np.mean(np.sign(r1[r1 != 0]) == np.sign(y[r1 != 0]))) * 100, 1),
        "rmse_sigma": round(float(np.sqrt(np.mean((p - y) ** 2))), 3),
        "rmse_zero_sigma": round(float(np.sqrt(np.mean(y ** 2))), 3),
        "big_hit": round(float(np.mean(np.sign(p[big & called]) == np.sign(y[big & called]))) * 100, 1) if (big & called).any() else None,
    }


def shrink_of(p: np.ndarray, y: np.ndarray) -> float:
    """樣本外校準：預測乘上多少（0～1）平方誤差最小。0 = 模型沒有用，乾脆猜不變。"""
    pp = float(p @ p)
    return float(min(1.0, max(0.0, (p @ y) / pp))) if pp > 0 else 0.0


def backtest(X, Y, base, end, h: int, _inner: bool = False) -> dict:
    """滾動式歷史模擬：每次只用「答案已經揭曉」的資料訓練，預測下一段。
    另外做「樣本外校準」：每一段的預測，乘上用「更早那幾段」的樣本外預測估出來的倍數（0～1）。
    模型沒用時倍數會接近 0，預測自動退回「不變」，不會比猜不變還差。"""
    days = sorted(set(base))[-BT_DAYS:]
    pred = np.full(len(Y), np.nan)
    cal = np.full(len(Y), np.nan)
    for k in range(0, len(days), BT_STEP):
        block = days[k: k + BT_STEP]
        tr = np.array([e < block[0] for e in end])
        te = np.array([b in block for b in base])
        if tr.sum() < 200 or not te.any():
            continue
        m = fit(X[tr], Y[tr])
        pred[te] = [predict(m, x)[0] for x in X[te]]
        # 校準只能用「這段開始前已經對完答案」的樣本外預測
        seen = ~np.isnan(pred) & np.array([e < block[0] for e in end]) & ~te
        if seen.sum() >= 30:
            cal[te] = pred[te] * shrink_of(pred[seen], Y[seen])
    ok = ~np.isnan(pred) & (Y != 0)
    if ok.sum() < 30:
        return {"n": int(ok.sum()), "note": "樣本不足"}
    p, y, r1 = pred[ok], Y[ok], X[ok][:, 0]
    out = {"n": int(ok.sum()), "days": len(days), "from": days[0], "to": days[-1],
           "independent_days": len(set(np.array(base)[ok])),
           "n_note": "同一天 5 檔一起漲跌，真正獨立的樣本接近「天數」而不是筆數",
           **metrics(p, y, r1)}
    okc = ok & ~np.isnan(cal)
    if okc.sum() >= 30:
        out["calibrated"] = {"n": int(okc.sum()), **metrics(cal[okc], Y[okc], X[okc][:, 0])}
        out["raw_same_rows"] = {"n": int(okc.sum()), **metrics(pred[okc], Y[okc], X[okc][:, 0])}
    # 上線用的倍數：全部樣本外預測估一次
    out["shrink"] = round(shrink_of(p, y), 3)
    if not _inner:
        # 對照：拿掉「前一晚費半、夜盤」再做一次。它們在台股收盤後才發生，帶來的漲跌大多在隔天「開盤跳空」就反映了，
        # 收盤時買進的人吃不到。兩者的差距 ≈ 命中率裡「開盤前才知道、來不及用收盤價買」的部分。
        # （欄位名稱沿用 without_us；12/24 起拿掉的是費半＋夜盤兩個。）
        nu = backtest(X[:, :N_BASE], Y, base, end, h, _inner=True)
        out["without_us"] = {k: nu.get(k) for k in ("hit", "rmse_sigma", "rmse_zero_sigma", "big_hit")}
        out["without_us_note"] = "拿掉前一晚費半和台指期夜盤"
        nn = backtest(X[:, :N_BASE + 1], Y, base, end, h, _inner=True)
        out["without_night"] = {k: nu_k for k, nu_k in ((k, nn.get(k)) for k in ("hit", "rmse_sigma", "rmse_zero_sigma", "big_hit"))}
        nn_c = nn.get("calibrated") or {}
        out["without_night"]["calibrated_rmse_sigma"] = nn_c.get("rmse_sigma")
    return out


# ---------- 隔天高低差 ----------
RNG_STEP = 10
RNG_FLOOR = 0.1     # 高低差下限（%）


def ranges(rows: list[dict]) -> list[float | None]:
    out: list[float | None] = [None]
    for k in range(1, len(rows)):
        pc, h, lo = rows[k - 1]["close"], rows[k].get("high"), rows[k].get("low")
        # 漲跌停鎖死的那天最高＝最低，高低差是 0；取對數會壞掉，以前整整 22 天都算不出預測（12/24 聯茂就是）。
        # 改成至少 0.1%（約一兩檔的跳動），當成「非常小」而不是「沒有資料」。
        out.append(max((h - lo) / pc * 100, RNG_FLOOR) if pc and h and lo and h >= lo else None)
    return out


def rng_feat(rg: list, i: int):
    """第 i 天收盤後可知：昨天（第 i 天）、近 5 天、近 22 天平均高低差的對數；另外回傳近 20 天平均（對照組用）。"""
    w = rg[i - 21: i + 1]
    if i < 22 or any(x is None or x <= 0 for x in w):
        return None, None
    return [math.log(w[-1]), math.log(sum(w[-5:]) / 5), math.log(sum(w) / 22)], sum(w[-20:]) / 20


def rng_samples(data: dict):
    S = []
    for sym, rows in data.items():
        rg = ranges(rows)
        for i in range(22, len(rows) - 1):
            x, m20 = rng_feat(rg, i)
            y = rg[i + 1]
            if x is None or not y or y <= 0:
                continue
            S.append((rows[i + 1]["date"], sym, x, m20, y))
    return S


def ols_fit(X: np.ndarray, y: np.ndarray):
    A = np.c_[np.ones(len(X)), X]
    w, *_ = np.linalg.lstsq(A, y, rcond=None)
    res = y - A @ w
    return w, float(np.quantile(res, 0.1)), float(np.quantile(res, 0.9))


def rng_model(S: list):
    X = np.array([s[2] for s in S]); y = np.log([s[4] for s in S])
    return ols_fit(X, y)


def rng_backtest(S: list) -> dict:
    """走步式樣本外：最近 BT_DAYS 天，每 RNG_STEP 天只用之前的資料重新估一次。"""
    days = sorted({s[0] for s in S})[-BT_DAYS:]
    P, B, A, inb = [], [], [], []
    for k in range(0, len(days), RNG_STEP):
        block = set(days[k: k + RNG_STEP])
        tr = [s for s in S if s[0] < days[k]]
        te = [s for s in S if s[0] in block]
        if len(tr) < 200 or not te:
            continue
        w, q10, q90 = rng_model(tr)
        wb, *_ = ols_fit(np.array([[math.log(s[3])] for s in tr]), np.log([s[4] for s in tr]))
        for s in te:
            z = w[0] + np.dot(w[1:], s[2])
            P.append(math.exp(z)); A.append(s[4])
            B.append(math.exp(wb[0] + wb[1] * math.log(s[3])))
            inb.append(math.exp(z + q10) <= s[4] <= math.exp(z + q90))
    if len(A) < 30:
        return {"n": len(A), "note": "樣本不足"}
    P, B, A = np.array(P), np.array(B), np.array(A)
    mae, mb = float(np.abs(P - A).mean()), float(np.abs(B - A).mean())
    return {"n": len(A), "days": len(days), "from": days[0], "to": days[-1],
            "mae_pct": round(mae, 3), "base20_mae_pct": round(mb, 3), "improve_pct": round((1 - mae / mb) * 100, 1),
            "in_band_pct": round(float(np.mean(inb)) * 100, 1),
            "note": "誤差單位是高低差的百分點；對照組＝近 20 天平均高低差（先在訓練期校準）；in_band＝落在 80% 範圍內的比例"}


def load_range_log() -> list[dict]:
    p = OUT / "range_log.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def score_ranges(rlog: list[dict], data: dict) -> None:
    for r in rlog:
        if r.get("actual_pct") is not None:
            continue
        rows = data.get(r["symbol"]) or []
        idx = next((i for i, x in enumerate(rows) if x["date"] == r["base_date"]), None)
        if idx is None or idx + 1 >= len(rows):
            continue
        a = ranges(rows[idx: idx + 2])[1]
        if a is None:
            continue
        r.update(actual_date=rows[idx + 1]["date"], actual_pct=round(a, 2),
                 in_band=r["lo_pct"] <= a <= r["hi_pct"], err_pct=round(abs(a - r["pred_pct"]), 2),
                 err_base20_pct=round(abs(a - r["base20_pct"]), 2))


def range_live(rlog: list[dict]) -> dict:
    done = [r for r in rlog if r.get("actual_pct") is not None]
    if not done:
        return {"n": 0}
    mean = lambda xs: round(sum(xs) / len(xs), 2)  # noqa: E731
    return {"n": len(done), "days": len({r["base_date"] for r in done}), "mae_pct": mean([r["err_pct"] for r in done]),
            "base20_mae_pct": mean([r["err_base20_pct"] for r in done]),
            "in_band_pct": mean([100.0 * r["in_band"] for r in done])}


# ---------- 新聞、財報調整 ----------
def news_adj(items: list[dict]) -> tuple[float, list[dict]]:
    cut = now() - dt.timedelta(days=3)
    used, net = [], 0.0
    for it in items:
        try:
            t = dt.datetime.fromisoformat(it["time"]) if it.get("time") else None
        except ValueError:
            t = None
        if t and t < cut:
            continue
        s = 1 if it["tone"] == "偏多" else -1 if it["tone"] == "偏空" else 0
        wt = 0.5 if it.get("kind") == "推測／觀點" else 1.0
        net += s * wt
        used.append({"title": it["title"], "link": it.get("link"), "time": it.get("time"), "tone": it["tone"], "kind": it.get("kind")})
    return max(-3.0, min(3.0, net)), used


def fund_adj(f: dict) -> tuple[float, str]:
    mr = f.get("month_rev") or {}
    yoy, mom = mr.get("yoy"), mr.get("mom")
    if yoy is None:
        return 0.0, "沒有月營收資料"
    if yoy >= 30 and (mom or 0) >= 0:
        return 1.0, f"{mr.get('ym')} 營收年增 {yoy}%、月增 {mom}%（偏多）"
    if yoy < 0:
        return -1.0, f"{mr.get('ym')} 營收年減 {yoy}%（偏空）"
    return 0.0, f"{mr.get('ym')} 營收年增 {yoy}%、月增 {mom}%（中性）"


def phi(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


# ---------- 紀錄 ----------
def load_log() -> list[dict]:
    p = OUT / "log.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def can_write(base: str, existing: dict | None) -> bool:
    """D 日收盤後到下一個交易日 09:00 前可以寫；09:00 後鎖定。"""
    t = now(); b = dt.date.fromisoformat(base)
    nxt = next_weekday(b)
    if t.date() < b or (t.date() == b and t.time() < dt.time(13, 30)):
        return False
    if t.date() > nxt or (t.date() == nxt and t.time() >= CHANGE_LOCK):
        return False
    return True


def score(log: list[dict], data: dict) -> int:
    n = 0
    for r in log:
        if r.get("actual_close") is not None:
            continue
        rows = data.get(r["symbol"]) or []
        idx = next((i for i, x in enumerate(rows) if x["date"] == r["base_date"]), None)
        if idx is None or idx + r["h"] >= len(rows):
            continue
        a = rows[idx + r["h"]]
        pct = round((a["close"] / r["base_close"] - 1) * 100, 2)
        r.update(actual_date=a["date"], actual_close=a["close"], actual_pct=pct,
                 hit=None if pct == 0 or r["pred_pct"] == 0 else (pct > 0) == (r["pred_pct"] > 0),
                 hit_tech=None if pct == 0 or r["pred_tech_pct"] == 0 else (pct > 0) == (r["pred_tech_pct"] > 0),
                 in_range=r["lo_pct"] <= pct <= r["hi_pct"],
                 err_pct=round(abs(pct - r["pred_pct"]), 2), status="已對答案")
        n += 1
    return n


def summarize(rs: list[dict]) -> dict:
    done = [r for r in rs if r.get("actual_close") is not None]
    dirs = [r for r in done if r.get("hit") is not None]
    if not done:
        return {"n": 0}
    mean = lambda xs: round(sum(xs) / len(xs), 2) if xs else None  # noqa: E731
    tech = [r for r in done if r.get("hit_tech") is not None]
    return {
        "n": len(done),
        "days": len({r["base_date"] for r in done}),
        "hit": mean([100.0 * r["hit"] for r in dirs]),
        "hit_tech": mean([100.0 * r["hit_tech"] for r in tech]),
        "hit_always_up": mean([100.0 * (r["actual_pct"] > 0) for r in dirs]),
        "mae": mean([r["err_pct"] for r in done]),
        "mae_zero": mean([abs(r["actual_pct"]) for r in done]),
        "in_range": mean([100.0 * r["in_range"] for r in done]),
        "last20_hit": mean([100.0 * r["hit"] for r in dirs[-20:]]),
    }


def write_csv(log: list[dict]) -> None:
    cols = ["basket", "symbol", "name", "h", "base_date", "base_close", "made_at", "version", "pred_pct", "lo_pct", "hi_pct",
            "pred_close", "prob_up", "pred_tech_pct", "adj_news_pct", "adj_fund_pct", "target_est",
            "actual_date", "actual_close", "actual_pct", "hit", "hit_tech", "in_range", "err_pct"]
    with (OUT / "log.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh); w.writerow(cols)
        for r in log:
            w.writerow([r.get(c, "") if r.get(c) is not None else "" for c in cols])


# ---------- 主程式 ----------
def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = json.loads((OUT / "baskets.json").read_text(encoding="utf-8"))
    log = load_log()
    rlog = load_range_log()
    by_id = {r["id"]: r for r in log}
    us = us_overnight()
    night = night_after()
    m = R.load_market()
    report = {"generated_at": now().isoformat(timespec="minutes"), "horizons": list(HORIZONS), "feature_names": FEATS,
              "method": __doc__.split("預測怎麼來（全部公開、可重算）：")[1].split("輸出：")[0].strip(),
              "disclaimer": "預測只是統計傾向，單日漲跌大多是隨機的；長期穩定猜中方向 55～60% 已經算好。不構成投資建議。",
              "baskets": []}
    for bk in cfg["baskets"]:
        names = {s["symbol"]: s["name"] for s in bk["stocks"]}
        data = {s: load_rows(s) for s in names}
        data = {s: r for s, r in data.items() if len(r) >= 80}
        scored = score(log, data)
        out_b = {"id": bk["id"], "name": bk["name"], "since": bk.get("since"), "why": bk.get("why"),
                 "stocks": [], "backtest": {}, "weights": {}, "scored_now": scored}
        models = {}
        for h in HORIZONS:
            X, Y, base, end, _ = samples(data, us, h, night)
            if len(Y) < 200:
                R.errors.append(f"{bk['id']} {h} 日：訓練樣本只有 {len(Y)} 筆"); continue
            bt = backtest(X, Y, base, end, h)
            mdl = fit(X, Y)
            mdl["shrink"] = bt.get("shrink", 1.0)
            cal_rmse = (bt.get("calibrated") or {}).get("rmse_sigma")
            mdl["resid"] = cal_rmse or bt.get("rmse_sigma") or float(np.std(Y))
            models[h] = mdl
            out_b["backtest"][h] = bt
            out_b["weights"][h] = [{"name": n, "w": round(float(w), 3)} for n, w in zip(FEATS, mdl["w"])]
        for sym, rows in data.items():
            name = names[sym]
            market = "上櫃" if (m["val"].get(sym) or {}).get("_mkt") == "上櫃" else "上市"
            f = R.fundamentals(sym, m)
            net, used = news_adj(R.news(sym, market))
            fa, fa_note = fund_adj(f)
            i = len(rows) - 1
            x, sig = feat(rows, i, us, night)
            base, close = rows[i]["date"], rows[i]["close"]
            us_used = base in us
            night_used = base in night
            st = {"symbol": sym, "name": name, "market": market, "date": base, "close": close, "sigma_pct": round(sig, 2),
                  "news": used, "news_net": net, "fund_note": fa_note, "month_rev": f.get("month_rev"),
                  "us_sox_pct": round(us[base], 2) if us_used else None,
                  "night_pct": round(night[base], 2) if night_used else None, "preds": {}}
            for h, mdl in models.items():
                rid = f"{bk['id']}|{sym}|{base}|h{h}"
                old = by_id.get(rid)
                yt_raw, contrib = predict(mdl, x)
                yt = yt_raw * mdl["shrink"]          # 樣本外校準後的技術面預測
                contrib = contrib * mdl["shrink"]
                an = NEWS_W * net * (1 if h == 1 else 1.5)
                af = FUND_W * fa if h == 5 else 0.0
                y = yt + an + af
                sd = mdl["resid"]
                cap = ((1.1 ** h) - 1) * 100 / sig        # 漲跌停限制（每天 ±10%）
                floor_ = (1 - (0.9 ** h)) * 100 / sig
                lo_s, hi_s = max(y - sd, -floor_), min(y + sd, cap)
                rec = {
                    "id": rid, "basket": bk["id"], "symbol": sym, "name": name, "h": h,
                    "base_date": base, "base_close": close, "target_est": add_weekdays(dt.date.fromisoformat(base), h).isoformat(),
                    "made_at": now().isoformat(timespec="minutes"),
                    "version": ("盤前（含美股隔夜）" if us_used else "盤後") + ("＋夜盤" if night_used else ""),
                    "sigma_pct": round(sig, 2),
                    "pred_tech_pct": round(yt * sig, 2), "pred_tech_raw_pct": round(yt_raw * sig, 2), "shrink": mdl["shrink"], "adj_news_pct": round(an * sig, 2), "adj_fund_pct": round(af * sig, 2),
                    "pred_pct": round(y * sig, 2),
                    "lo_pct": round(lo_s * sig, 2), "hi_pct": round(hi_s * sig, 2),
                    "prob_up": round(phi(y / sd) * 100, 1),
                    "pred_close": round(close * (1 + y * sig / 100), 2),
                    "lo_close": round(close * (1 + lo_s * sig / 100), 2), "hi_close": round(close * (1 + hi_s * sig / 100), 2),
                    "factors": [{"name": "平均漂移", "pct": round(mdl["b"] * mdl["shrink"] * sig, 2)}]
                               + [{"name": n, "value": round(float(v), 2), "pct": round(float(c) * sig, 2)} for n, v, c in zip(FEATS, x, contrib)],
                    "news_used": [u["title"] for u in used][:5],
                    "status": "待對答案",
                }
                if old and old.get("actual_close") is None and can_write(base, old):
                    if old.get("version") != rec["version"] or old["pred_pct"] != rec["pred_pct"]:
                        rec["first_pred_pct"] = old.get("first_pred_pct", old["pred_pct"])
                        old.clear(); old.update(rec)
                    rec = old
                elif not old and can_write(base, None):
                    log.append(rec); by_id[rid] = rec
                else:
                    rec = old or {**rec, "status": "已過開盤，未列入成績"}
                st["preds"][h] = rec
            out_b["stocks"].append(st)
            print(f"{sym} {name} {base} 收 {close}（20 日波動 {sig:.2f}%，新聞 {len(used)} 則淨 {net:+.1f}，{fa_note}）：" + "；".join(
                f"{h}日 {p['pred_pct']:+.2f}%（{p['lo_pct']:+.1f}～{p['hi_pct']:+.1f}）" for h, p in st["preds"].items()))
        # 隔天高低差
        rlog_b = [r for r in rlog if r["basket"] == bk["id"]]
        score_ranges(rlog_b, data)
        RS = rng_samples(data)
        rng_now = {}
        if len(RS) >= 200:
            out_b["range_backtest"] = rng_backtest(RS)
            w, q10, q90 = rng_model(RS)
            for sym, rows in data.items():
                rg = ranges(rows)
                i = len(rows) - 1
                x, m20 = rng_feat(rg, i)
                if x is None:
                    continue
                z = w[0] + float(np.dot(w[1:], x))
                base = rows[i]["date"]
                rec = {"id": f"{bk['id']}|{sym}|{base}|rng", "basket": bk["id"], "symbol": sym, "base_date": base,
                       "target_est": next_weekday(dt.date.fromisoformat(base)).isoformat(),
                       "made_at": now().isoformat(timespec="minutes"),
                       "pred_pct": round(math.exp(z), 2), "lo_pct": round(math.exp(z + q10), 2),
                       "hi_pct": round(math.exp(z + q90), 2), "base20_pct": round(m20, 2), "today_pct": round(rg[i], 2)}
                rng_now[sym] = rec
                old = next((r for r in rlog if r["id"] == rec["id"]), None)
                if old is None and can_write(base, None):
                    rlog.append(rec)
                elif old is not None and old.get("actual_pct") is None and can_write(base, old):
                    old.update(rec)
        for st in out_b["stocks"]:
            st["range"] = rng_now.get(st["symbol"])
        out_b["range_live"] = range_live(rlog_b)
        mine = [r for r in log if r["basket"] == bk["id"]]
        out_b["live"] = {h: summarize([r for r in mine if r["h"] == h]) for h in HORIZONS}
        out_b["live_by_symbol"] = {s: {h: summarize([r for r in mine if r["h"] == h and r["symbol"] == s]) for h in HORIZONS} for s in names}
        # 網頁的「預測紀錄」只用到這些欄位；完整紀錄（含各因素）在 log.json / log.csv
        keep = ("symbol", "name", "h", "base_date", "target_est", "actual_date", "pred_pct", "lo_pct", "hi_pct",
                "actual_pct", "hit", "hit_tech", "in_range")
        out_b["history"] = [{k: r.get(k) for k in keep}
                            for r in sorted(mine, key=lambda r: (r["base_date"], r["symbol"], r["h"]), reverse=True)[:300]]
        report["baskets"].append(out_b)
    report["errors"] = R.errors
    log.sort(key=lambda r: (r["basket"], r["base_date"], r["symbol"], r["h"]))
    (OUT / "log.json").write_text(json.dumps(log, ensure_ascii=False, indent=0), encoding="utf-8")
    write_csv(log)
    rlog.sort(key=lambda r: (r["basket"], r["base_date"], r["symbol"]))
    (OUT / "range_log.json").write_text(json.dumps(rlog, ensure_ascii=False, indent=0), encoding="utf-8")
    (OUT / "latest.json").write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    for b in report["baskets"]:
        for h, bt in b["backtest"].items():
            c = bt.get("calibrated") or {}; r0 = bt.get("raw_same_rows") or {}
            print(f"[{b['id']}] 歷史模擬 {h} 日：方向命中 {bt.get('hit')}%（永遠猜漲 {bt.get('hit_always_up')}%），n={bt.get('n')}，"
                  f"獨立天數 {bt.get('independent_days')}；誤差（波動單位）未校準 {r0.get('rmse_sigma')}、校準後 {c.get('rmse_sigma')}、"
                  f"猜不變 {c.get('rmse_zero_sigma')}；上線倍數 {bt.get('shrink')}；不含前一晚美股 {bt.get('without_us')}")
        print(f"[{b['id']}] 權重（1 日）：", b["weights"].get(1))
        print(f"[{b['id']}] 隔天高低差 歷史模擬：", b.get("range_backtest"), "實盤：", b.get("range_live"))
    if R.errors:
        print("錯誤：", *R.errors, sep="\n  ")


if __name__ == "__main__":
    main()
