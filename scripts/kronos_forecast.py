"""Kronos（開源 K 線基礎模型）預測：日 K 未來 5 天、5 分 K 未來 30 分鐘，並自動對答案評分。

模式：
  python scripts/kronos_forecast.py daily      # 開盤前：用到昨天為止的日 K 預測未來 5 個交易日
  python scripts/kronos_forecast.py intraday   # 盤中：09:30～12:30 每 30 分鐘預測接下來 6 根 5 分 K（到 13:25 結束）
  python scripts/kronos_forecast.py score      # 只重算成績

每次預測抽樣多條路徑，取中位數當預測值，10%～90% 分位當區間。
成績和「猜價格不變」比，誤差小才算有用。

12/24 起：
- 原版模型停用（docs/data/kronos/config.json enabled=false）：12/18～12/24 隔天預測比「不變」差 36%、盤中差 17%～41%。
  舊紀錄和成績保留。
- 區間校準：模型抽 16～20 條路徑算出來的 10%～90% 區間太窄，實際只包住約一半（應該八成）。
  現在把區間依「過去實際誤差」放寬：每種（日 K／盤中、第幾步）各自算「實際落點離中位數的距離 ÷ 原本半個區間」的 80% 分位，
  當作放寬倍數（至少 1、最多 5，至少要 20 筆才放寬），存在 score.json 的 band_scale。新的預測用它放寬，
  原本的區間另外存成 p10_raw、p90_raw。成績單另外算「每天只用前幾天的資料定倍數」的樣本外包住比例（band_oos）。

環境變數：FUGLE_API_KEY（必填）、KRONOS_DIR（Kronos 原始碼位置，預設 ./Kronos）、
          FORCE=1（測試用：不管時間直接跑一輪盤中）
模型設定：docs/data/kronos/config.json（微調好的台股模型會加在這裡）
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

TPE = ZoneInfo("Asia/Taipei")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data" / "kronos"
FUGLE = "https://api.fugle.tw/marketdata/v1.0/stock"
KEY = os.environ.get("FUGLE_API_KEY", "").strip()
sys.path.insert(0, os.environ.get("KRONOS_DIR", str(ROOT / "Kronos")))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tw_calendar as cal  # noqa: E402

DAILY_H, INTRA_H = 5, 6
DAILY_N, INTRA_N = 20, 16
INTRA_LOOKBACK = 400
DEFAULT_CFG = {"models": [{
    "id": "base", "name": "Kronos-small 原版", "tokenizer": "NeoQuasar/Kronos-Tokenizer-base",
    "model": "NeoQuasar/Kronos-small", "lookback_daily": 230, "enabled": True}]}


def now() -> dt.datetime:
    return dt.datetime.now(TPE)


def log(msg: str) -> None:
    print(f"[{now():%H:%M:%S}] {msg}", flush=True)


def fugle(path: str, **params):
    for i in range(4):
        try:
            r = requests.get(f"{FUGLE}{path}", headers={"X-API-KEY": KEY}, params=params, timeout=20)
            if r.status_code == 429:
                time.sleep(20); continue
            if r.status_code in (400, 404):
                log(f"富果 {path}：{r.status_code} {r.text[:120]}"); return None
            r.raise_for_status()
            time.sleep(1.1)
            return r.json()
        except Exception as e:  # noqa: BLE001
            log(f"富果 {path} 失敗：{e}"); time.sleep(3)
    return None


def symbols() -> list[tuple[str, str]]:
    out = []
    try:
        pj = json.loads((ROOT / "docs" / "data" / "picks.json").read_text(encoding="utf-8"))
        names = {p["symbol"]: p.get("name", "") for p in pj.get("picks", [])}
        out = [(s, names.get(s, "")) for s in pj.get("symbols", [])]
    except Exception:  # noqa: BLE001
        pass
    if "0050" not in [s for s, _ in out]:
        out.append(("0050", "元大台灣50"))   # 固定放大盤 ETF 當基準
    return out


def load_cfg() -> dict:
    p = OUT / "config.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(DEFAULT_CFG, ensure_ascii=False, indent=1), encoding="utf-8")
    return DEFAULT_CFG


_models: dict = {}


def predictor(m: dict):
    if m["id"] not in _models:
        from model import Kronos, KronosPredictor, KronosTokenizer  # Kronos 原始碼
        tok = KronosTokenizer.from_pretrained(m["tokenizer"])
        mdl = Kronos.from_pretrained(m["model"])
        tok.eval(); mdl.eval()
        _models[m["id"]] = KronosPredictor(mdl, tok, device="cpu", max_context=512)
        log(f"載入模型 {m['name']}")
    return _models[m["id"]]


def sample_paths(pred, dfs: list[pd.DataFrame], futs: list[pd.Series], h: int, n: int) -> list[np.ndarray]:
    """每檔重複 n 次一起丟進 predict_batch，得到 n 條收盤價路徑（各自抽樣）。"""
    import torch
    df_list, xt, yt = [], [], []
    for df, fut in zip(dfs, futs):
        for _ in range(n):
            df_list.append(df[["open", "high", "low", "close", "volume", "amount"]].reset_index(drop=True))
            xt.append(df["ts"].reset_index(drop=True)); yt.append(fut.reset_index(drop=True))
    with torch.no_grad():
        res = pred.predict_batch(df_list, xt, yt, pred_len=h, T=1.0, top_p=0.9, sample_count=1, verbose=False)
    out = []
    for i in range(len(dfs)):
        out.append(np.array([r["close"].values for r in res[i * n:(i + 1) * n]]))   # (n, h)
    return out


BAND_MIN_N, BAND_MAX = 20, 5.0
CALIB_SINCE = "2026-12-24"


def band_scales(kind: str, mid: str) -> dict[int, float]:
    """score.json 裡這個模型每一步的放寬倍數（沒有就是 1）。"""
    try:
        sc = json.loads((OUT / "score.json").read_text(encoding="utf-8")).get("band_scale", {})
        return {int(h): float(v["k"]) for h, v in sc.get(kind, {}).get(mid, {}).items()}
    except Exception:  # noqa: BLE001
        return {}


def summarize(paths: np.ndarray, last: float, scale: dict[int, float] | None = None) -> dict:
    q = lambda p: [round(float(x), 3) for x in np.percentile(paths, p, axis=0)]  # noqa: E731
    p10, p50, p90 = q(10), q(50), q(90)
    out = {"p10": p10, "p50": p50, "p90": p90,
           "prob_up": [round(float((paths[:, j] > last).mean()), 3) for j in range(paths.shape[1])]}
    if scale:
        ks = [scale.get(j + 1, 1.0) for j in range(len(p50))]
        out.update(p10_raw=p10, p90_raw=p90, band_scale=[round(k, 2) for k in ks],
                   p10=[round(m - k * (m - lo), 3) for m, lo, k in zip(p50, p10, ks)],
                   p90=[round(m + k * (hi - m), 3) for m, hi, k in zip(p50, p90, ks)])
    return out


def ratio(pred: float, lo: float, hi: float, act: float) -> float | None:
    """實際落點離中位數的距離 ÷ 原本那一邊的半個區間（> 1 代表落在區間外）。"""
    half = (hi - pred) if act >= pred else (pred - lo)
    return abs(act - pred) / half if half > 0 else None


def calibrate(recs: list[tuple]) -> tuple[dict, dict]:
    """recs：(日期, 第幾步, 中位數, 原 p10, 原 p90, 實際)。回傳（全部資料算的倍數, 樣本外包住比例）。
    樣本外：每一天只用之前的日子定倍數，再看那一天包住幾成；前面不到 20 筆的日子不算。"""
    by_h: dict[int, list] = {}
    for r in recs:
        by_h.setdefault(r[1], []).append(r)
    scale, oos = {}, {"n": 0, "before": 0, "after": 0}
    for h, rs in by_h.items():
        rat = [x for x in (ratio(r[2], r[3], r[4], r[5]) for r in rs) if x is not None]
        if len(rat) >= BAND_MIN_N:
            scale[h] = {"k": round(min(BAND_MAX, max(1.0, float(np.quantile(rat, 0.8)))), 3), "n": len(rat)}
        for d in sorted({r[0] for r in rs}):
            prior = [x for x in (ratio(r[2], r[3], r[4], r[5]) for r in rs if r[0] < d) if x is not None]
            if len(prior) < BAND_MIN_N:
                continue
            k = min(BAND_MAX, max(1.0, float(np.quantile(prior, 0.8))))
            for r in rs:
                if r[0] == d and (x := ratio(r[2], r[3], r[4], r[5])) is not None:
                    oos["n"] += 1; oos["before"] += x <= 1; oos["after"] += x <= k
    oos = ({"n": oos["n"], "before": round(oos["before"] / oos["n"], 3), "after": round(oos["after"] / oos["n"], 3)}
           if oos["n"] else {"n": 0, "before": None, "after": None})   # 前面的日子還不到 20 筆，算不出樣本外
    return scale, oos


def to_df(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["date"].str[:19])   # 去掉時區，模型只用分、時、星期、日、月
    df["volume"] = df["volume"].astype(float)
    df["amount"] = df["volume"] * (df["open"] + df["high"] + df["low"] + df["close"]) / 4
    return df


# ---------------- 日 K ----------------
def daily_candles(sym: str, days: int = 364) -> list[dict]:   # 富果一次最多一年
    to = now().date(); frm = to - dt.timedelta(days=days)
    j = fugle(f"/historical/candles/{sym}", timeframe="D", **{"from": frm.isoformat(), "to": to.isoformat()},
              fields="open,high,low,close,volume")
    rows = sorted((j or {}).get("data") or [], key=lambda r: r["date"])
    # 盤中只用到昨天（今天那根還沒收完）；14:00 收盤後可以用到今天
    cutoff = now().date() + dt.timedelta(days=1) if now().hour >= 14 else now().date()
    return [r for r in rows if r["date"][:10] < cutoff.isoformat()]


def next_bdays(d: dt.date, n: int) -> list[dt.date]:
    out = []
    while len(out) < n:
        d += dt.timedelta(days=1)
        if cal.is_trading_day(d):
            out.append(d)
    return out


def run_daily(cfg: dict) -> None:
    today = now().date().isoformat()
    data = {}
    for s, name in symbols():
        rows = daily_candles(s)
        if len(rows) >= 120:
            data[s] = (name, rows)
        else:
            log(f"{s} 日 K 只有 {len(rows)} 根，略過")
    rep = {"date": today, "made_at": now().isoformat(timespec="minutes"), "horizon": DAILY_H, "samples": DAILY_N, "models": {}}
    for m in [m for m in cfg["models"] if m.get("enabled", True)]:
        lb = int(m.get("lookback_daily", 240))
        syms = [s for s in data if len(data[s][1]) >= lb] or list(data)
        lb = min(lb, min(len(data[s][1]) for s in syms))
        dfs, futs = [], []
        for s in syms:
            df = to_df(data[s][1][-lb:])
            dfs.append(df)
            futs.append(pd.Series(pd.to_datetime([d.isoformat() for d in next_bdays(df["ts"].iloc[-1].date(), DAILY_H)])))
        t0 = time.time()
        paths = sample_paths(predictor(m), dfs, futs, DAILY_H, DAILY_N)
        log(f"{m['name']}：{len(syms)} 檔 × {DAILY_N} 條路徑，{time.time() - t0:.0f} 秒")
        rep["models"][m["id"]] = {"name": m["name"], "lookback": lb, "symbols": {}}
        sc = band_scales("daily", m["id"])
        for s, df, p in zip(syms, dfs, paths):
            last = float(df["close"].iloc[-1])
            rep["models"][m["id"]]["symbols"][s] = {
                "name": data[s][0], "last_date": data[s][1][-1]["date"][:10], "last_close": last,
                "history": [[r["date"][:10], r["close"]] for r in data[s][1][-30:]], **summarize(p, last, sc)}
    (OUT / "daily").mkdir(parents=True, exist_ok=True)
    (OUT / "daily" / f"{today}.json").write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
    (OUT / "daily_latest.json").write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")


# ---------------- 5 分 K ----------------
def bars5(sym: str) -> list[dict]:
    to = now().date(); frm = to - dt.timedelta(days=14)
    j = fugle(f"/historical/candles/{sym}", timeframe="5", **{"from": frm.isoformat(), "to": to.isoformat()},
              fields="open,high,low,close,volume")
    rows = {r["date"]: r for r in (j or {}).get("data") or []}
    k = fugle(f"/intraday/candles/{sym}", timeframe="5")
    for r in (k or {}).get("data") or []:
        rows[r["date"]] = {x: r.get(x) for x in ("date", "open", "high", "low", "close", "volume")}
    out = sorted(rows.values(), key=lambda r: r["date"])
    return [r for r in out if None not in (r["open"], r["high"], r["low"], r["close"])]


def slots_after(ts: pd.Timestamp, n: int) -> list[pd.Timestamp]:
    out, t = [], ts
    while len(out) < n:
        t = t + pd.Timedelta(minutes=5)
        if t.hour * 60 + t.minute > 13 * 60 + 25:
            return out
        out.append(t)
    return out


def intraday_round(cfg: dict, state: dict, syms: list[tuple[str, str]]) -> None:
    cut = now().replace(second=0, microsecond=0)
    data = {}
    for s, name in syms:
        rows = bars5(s)
        # 只用已經收完的 K 棒（開始時間早於現在 5 分鐘）
        rows = [r for r in rows if pd.Timestamp(r["date"][:19]) <= pd.Timestamp(cut.replace(tzinfo=None)) - pd.Timedelta(minutes=5)]
        if len(rows) >= 120:
            data[s] = (name, rows)
    if not data:
        log("沒有足夠的 5 分 K"); return
    lb = min(INTRA_LOOKBACK, min(len(v[1]) for v in data.values()))
    for m in [m for m in cfg["models"] if m.get("enabled", True)]:
        dfs, futs, keep = [], [], []
        for s in data:
            df = to_df(data[s][1][-lb:])
            fut = slots_after(df["ts"].iloc[-1], INTRA_H)
            if len(fut) < INTRA_H or df["ts"].iloc[-1].date() != cut.date():
                continue
            dfs.append(df); futs.append(pd.Series(fut)); keep.append(s)
        if not keep:
            log("今天還沒有足夠的盤中 K 棒或已接近收盤"); break
        t0 = time.time()
        paths = sample_paths(predictor(m), dfs, futs, INTRA_H, INTRA_N)
        log(f"{m['name']} 盤中：{len(keep)} 檔，{time.time() - t0:.0f} 秒")
        sc = band_scales("intraday", m["id"])
        for s, df, fut, p in zip(keep, dfs, futs, paths):
            last = float(df["close"].iloc[-1])
            state["rounds"].append({"model": m["id"], "symbol": s, "name": data[s][0], "made_at": cut.strftime("%H:%M"),
                                    "last_bar": str(df["ts"].iloc[-1])[11:16], "last_close": last,
                                    "times": [str(t)[11:16] for t in fut], **summarize(p, last, sc)})
    # 用最新 K 棒對答案
    for r in state["rounds"]:
        if r.get("actual") or r["symbol"] not in data:
            continue
        got = {x["date"][11:16]: x["close"] for x in data[r["symbol"]][1] if x["date"][:10] == cut.date().isoformat()}
        if all(t in got for t in r["times"]):
            r["actual"] = [got[t] for t in r["times"]]


# ---------------- 對答案 ----------------
def score() -> None:
    cfg = load_cfg()
    names = {m["id"]: m["name"] for m in cfg["models"]}
    agg: dict = {}
    raw: dict = {}   # (kind, 模型) → [(日期, 第幾步, 中位數, 原 p10, 原 p90, 實際)]，校準區間用

    def add(key, h, pred, lo, hi, last, act):
        a = agg.setdefault(key, {})
        b = a.setdefault(h, {"n": 0, "err": 0.0, "naive": 0.0, "calls": 0, "hits": 0, "cover": 0})
        b["n"] += 1; b["err"] += abs(pred - act) / last * 100; b["naive"] += abs(last - act) / last * 100
        b["cover"] += lo <= act <= hi
        if act != last and pred != last:
            b["calls"] += 1; b["hits"] += (pred > last) == (act > last)

    # 日 K：拿現在的日 K 當答案
    files = sorted((OUT / "daily").glob("*.json"))[-60:]
    actual: dict = {}
    days = []
    for f in files:
        rep = json.loads(f.read_text(encoding="utf-8"))
        day = {"date": rep["date"], "models": {}}
        for mid, mm in rep["models"].items():
            for s, x in mm["symbols"].items():
                if s not in actual:
                    actual[s] = {r["date"][:10]: r["close"] for r in daily_candles(s, 120)}
                after = sorted(d for d in actual[s] if d > x["last_date"])
                for h in range(min(len(after), len(x["p50"]))):
                    act = actual[s][after[h]]
                    add(("daily", mid), h + 1, x["p50"][h], x["p10"][h], x["p90"][h], x["last_close"], act)
                    raw.setdefault(("daily", mid), []).append((rep["date"], h + 1, x["p50"][h], (x.get("p10_raw") or x["p10"])[h],
                                                               (x.get("p90_raw") or x["p90"])[h], act))
                    dm = day["models"].setdefault(mid, {"n": 0, "err": 0.0, "naive": 0.0})
                    if h == 0:
                        dm["n"] += 1; dm["err"] += abs(x["p50"][0] - act) / x["last_close"] * 100
                        dm["naive"] += abs(x["last_close"] - act) / x["last_close"] * 100
        days.append(day)
    # 5 分 K
    for f in sorted((OUT / "intraday").glob("*.json"))[-60:]:
        st = json.loads(f.read_text(encoding="utf-8"))
        for r in st["rounds"]:
            if r.get("actual"):
                for h, act in enumerate(r["actual"]):
                    add(("intraday", r["model"]), h + 1, r["p50"][h], r["p10"][h], r["p90"][h], r["last_close"], act)
                    raw.setdefault(("intraday", r["model"]), []).append((st["date"], h + 1, r["p50"][h], (r.get("p10_raw") or r["p10"])[h],
                                                                         (r.get("p90_raw") or r["p90"])[h], act))

    def fin(b):
        return {"n": b["n"], "mae_pct": round(b["err"] / b["n"], 3), "naive_mae_pct": round(b["naive"] / b["n"], 3),
                "improve_pct": round((1 - b["err"] / b["naive"]) * 100, 1) if b["naive"] else None,
                "dir_hit": round(b["hits"] / b["calls"], 3) if b["calls"] else None, "calls": b["calls"],
                "band_cover": round(b["cover"] / b["n"], 3)}

    out = {"updated_at": now().isoformat(timespec="minutes"), "models": names, "daily": {}, "intraday": {}, "daily_by_day": [],
           "enabled": {m["id"]: m.get("enabled", True) for m in cfg["models"]},
           "band_note": (f"{CALIB_SINCE} 起新的預測區間依過去實際誤差放寬（band_scale），目標包住八成；"
                         "band_oos 是每天只用前幾天定倍數的樣本外包住比例（before＝原本的區間，after＝放寬後）。"),
           "band_scale": {"daily": {}, "intraday": {}}, "band_oos": {"daily": {}, "intraday": {}}}
    for (kind, mid), rs in raw.items():
        sc, oos = calibrate(rs)
        out["band_scale"][kind][mid] = {str(h): v for h, v in sorted(sc.items())}
        out["band_oos"][kind][mid] = oos
        log(f"區間校準 {kind} {mid}：倍數 {{{', '.join(f'{h}:{v['k']}' for h, v in sorted(sc.items()))}}}；樣本外包住 {oos}")
    for (kind, mid), hs in agg.items():
        out[kind][mid] = {str(h): fin(b) for h, b in sorted(hs.items())}
    for d in days:
        row = {"date": d["date"]}
        for mid, b in d["models"].items():
            if b["n"]:
                row[mid] = {"n": b["n"], "improve_pct": round((1 - b["err"] / b["naive"]) * 100, 1) if b["naive"] else None}
        if len(row) > 1:
            out["daily_by_day"].append(row)
    (OUT / "score.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    log("成績已更新")


def main() -> None:
    mode = (sys.argv[1:] or ["daily"])[0]
    if not KEY:
        sys.exit("缺少 FUGLE_API_KEY")
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = load_cfg()
    force = os.environ.get("FORCE") == "1"
    if not cal.is_trading_day(now().date()) and not force:
        log(f"今天休市（{cal.holiday_name(now().date()) or '週末'}）"); return
    if mode == "daily":
        run_daily(cfg); score()
    elif mode == "intraday":
        syms = symbols()
        p = OUT / "intraday" / f"{now():%Y-%m-%d}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        state = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"date": f"{now():%Y-%m-%d}", "rounds": []}
        end = now().replace(hour=13, minute=26, second=0, microsecond=0)
        while True:
            t = now()
            if not force:
                if t >= end:
                    break
                # 09:30 起每 30 分鐘一輪（09:30、10:00…12:30），之後只對答案到 13:25
                nxt = t.replace(minute=0 if t.minute < 30 else 30, second=20, microsecond=0)
                nxt += dt.timedelta(minutes=30) if nxt <= t else dt.timedelta(0)
                if nxt.hour < 9 or (nxt.hour == 9 and nxt.minute < 30):
                    nxt = t.replace(hour=9, minute=30, second=20, microsecond=0)
                time.sleep(max(0, (min(nxt, end) - now()).total_seconds()))
                if now() >= end:
                    break
            cfg_now = load_cfg()
            if now().hour < 13 or force:
                intraday_round(cfg_now, state, syms)
            else:   # 13:00 之後不再預測，只補答案
                intraday_round({"models": []}, state, syms)
            p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            score()
            if force:
                break
        # 收盤後最後補一次答案
        intraday_round({"models": []}, state, syms)
        p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        score()
    else:
        score()


if __name__ == "__main__":
    main()
