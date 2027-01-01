"""盤中買賣價差紀錄：09:00～13:25 記下真實的買賣價差，拿來檢查回測和模擬假設的成本夠不夠。

2027-01-01 以前這支叫 predict_live.py，還會預測 15 分鐘後的價格。上線 8 天平均比「猜價格不變」還差，
使用者決定停掉；預測的紀錄留在 docs/data/predict/（summary.json、latest.json、每天一個檔），不再更新。
價差的取樣方法（間隔、時段、欄位）和以前完全一樣，前後的紀錄可以直接比。

- 今日 5 檔（docs/data/picks.json）：每 6 秒輪一次報價 → predict/spreads.csv
- 月營收模擬持有的股票、0050、00646：整股和盤中零股輪流抓 → predict/cost_spreads.csv
- 兩個檔都是收盤後（13:25）寫一次，每天附加在後面

環境變數：FUGLE_API_KEY（必填）、STOP_AT（預設 13:25）、FORCE_MINUTES（測試用：不等開盤、只跑幾分鐘，不存檔）
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import statistics as st
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tw_rules  # noqa: E402
import tw_calendar as cal  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "docs" / "data"
OUT = DATA / "predict"

TPE = dt.timezone(dt.timedelta(hours=8))
API = "https://api.fugle.tw/marketdata/v1.0/stock"
KEY = os.environ.get("FUGLE_API_KEY") or "dummy"   # 雲端環境若已設 Network secret，代理會換成真金鑰
FALLBACK = ["0050", "2330", "2454", "2317", "3661"]
CYCLE = 6.0       # 每輪抓 5 檔的間隔（秒）

S = requests.Session()
S.headers["X-API-KEY"] = KEY


def now() -> dt.datetime:
    return dt.datetime.now(TPE)


def log(msg: str) -> None:
    print(f"{now():%H:%M:%S} {msg}", flush=True)


def get(path: str):
    try:
        r = S.get(API + path, timeout=10)
        if r.status_code == 429:
            log(f"429 限流 {path}，暫停 15 秒"); time.sleep(15); return None
        if r.status_code == 401:
            log("401：FUGLE_API_KEY 無效或未設定"); sys.exit(1)
        if r.ok:
            return r.json()
        log(f"HTTP {r.status_code} {path}")
    except requests.RequestException as e:
        log(f"連線錯誤 {type(e).__name__} {path}")
    return None


def load_symbols() -> list[tuple[str, str]]:
    try:
        pj = json.loads((DATA / "picks.json").read_text())
        names = {x["symbol"]: x.get("name", "") for x in pj.get("picks", [])}
        syms = [str(s) for s in pj.get("symbols", [])][:5]
        if syms:
            log(f"今日 5 檔取自 picks.json（{pj.get('based_on')}）：{', '.join(syms)}")
            return [(s, names.get(s, "")) for s in syms]
    except Exception as e:
        log(f"讀 picks.json 失敗（{e}），改用預設 5 檔")
    return [(s, "") for s in FALLBACK]


SPREADS = OUT / "spreads.csv"
SPREAD_FIELDS = ["date", "symbol", "name", "window", "samples", "median_half_spread_pct", "mean_half_spread_pct",
                 "assumed_slip_pct", "tick_half_pct"]
ASSUMED_SLIP = 0.1   # backtest_picks.py 的每邊滑價下限（%），實際用「0.1% 和半個跳動單位取大的」


def half_spread(q: dict | None) -> float | None:
    """最佳一檔買賣價差的一半（%）。沒有掛單、或買賣價交叉就不算。"""
    if not q:
        return None
    bids, asks = q.get("bids") or [], q.get("asks") or []
    if not bids or not asks:
        return None
    b, a = bids[0].get("price"), asks[0].get("price")
    if not b or not a or a <= b:
        return None
    return (a - b) / 2 / ((a + b) / 2) * 100


class Pick:
    """今日 5 檔其中一檔：最後價格和每次取樣的半個買賣價差（%）。"""

    def __init__(self, code: str, name: str):
        self.code, self.name = code, name
        self.price: float | None = None
        self.spreads: list[tuple[str, float]] = []   # (HH:MM, 半個買賣價差 %)

    def add(self, q: dict) -> None:
        self.name = self.name or q.get("name", "")
        self.price = q.get("lastPrice") or self.price
        x = half_spread(q)
        if x is not None:   # 市價買在賣價、賣在買價，每邊大約多付這麼多
            self.spreads.append((now().strftime("%H:%M"), x))


def append_csv(p: Path, fields: list[str], rows: list[dict]) -> None:
    if not rows:
        return
    new = not p.exists()
    with p.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)
    log(f"真實買賣價差已存 {len(rows)} 列（{p.name}）")


# ---------- 月營收模擬 5 檔、0050、00646 的真實價差（整股和盤中零股） ----------
# 模擬交易用零股買賣，回測假設每邊多付 0.1%。盤中每 3 輪（約 18 秒）多抓一次報價、輪流抓這幾檔的整股和零股，
# 每檔每種大約 4 分鐘一筆，免費方案每分鐘 60 次的額度內（5 檔預測每 6 秒一輪約 50 次，加這個約 53 次）。
COST_SPREADS = OUT / "cost_spreads.csv"
COST_FIELDS = ["date", "symbol", "name", "lot", "window", "samples", "median_half_spread_pct", "mean_half_spread_pct",
               "assumed_slip_pct"]
COST_EVERY = 3


def cost_symbols() -> list[tuple[str, str]]:
    """兩條月營收模擬線目前持有的股票，加上 0050、00646（實際下單會用到的）。"""
    out: dict[str, str] = {}
    for f in ("summary.json", "summary_keep40.json"):
        try:
            j = json.loads((OUT.parent / "paper" / "revenue" / f).read_text(encoding="utf-8"))
            for h in j.get("holdings") or []:
                out[str(h["stock"])] = h.get("name", "")
        except Exception:  # noqa: BLE001
            pass
    out.setdefault("0050", "元大台灣50")
    out.setdefault("00646", "元大S&P500")
    return list(out.items())


class CostSampler:
    def __init__(self, syms: list[tuple[str, str]]):
        self.names = dict(syms)
        self.todo = [(c, lot) for c, _ in syms for lot in ("整股", "零股")]
        self.i = 0
        self.cycle = 0
        self.samples: dict[tuple[str, str], list[tuple[str, float]]] = {}

    def tick(self) -> None:
        self.cycle += 1
        if not self.todo or self.cycle % COST_EVERY:
            return
        code, lot = self.todo[self.i % len(self.todo)]
        self.i += 1
        q = get(f"/intraday/quote/{code}" + ("?type=oddlot" if lot == "零股" else ""))
        x = half_spread(q)
        if x is not None:
            self.samples.setdefault((code, lot), []).append((now().strftime("%H:%M"), x))

    def rows(self, day: str) -> list[dict]:
        out = []
        for (code, lot), xs0 in self.samples.items():
            for win, lo, hi in (("全天", "00:00", "99:99"), ("13:00-13:30", "13:00", "13:31")):
                xs = [x for hm, x in xs0 if lo <= hm < hi]
                if not xs:
                    continue
                out.append({"date": day, "symbol": code, "name": self.names.get(code, ""), "lot": lot, "window": win,
                            "samples": len(xs), "median_half_spread_pct": round(st.median(xs), 4),
                            "mean_half_spread_pct": round(sum(xs) / len(xs), 4), "assumed_slip_pct": ASSUMED_SLIP})
        return out


def pick_rows(picks: list[Pick], day: str) -> list[dict]:
    """今日 5 檔每檔三個時段：開盤後 5 分鐘、開盤後 30 分鐘、整天。"""
    rows = []
    for s in picks:
        if not s.price:
            continue
        th = tw_rules.tick(s.price, tw_rules.is_etf(s.code)) / 2 / s.price * 100
        for win, lo, hi in (("09:00-09:05", "09:00", "09:05"), ("09:00-09:30", "09:00", "09:30"), ("全天", "00:00", "99:99")):
            xs = [x for hm, x in s.spreads if lo <= hm < hi]
            if not xs:
                continue
            rows.append({"date": day, "symbol": s.code, "name": s.name, "window": win, "samples": len(xs),
                         "median_half_spread_pct": round(st.median(xs), 4), "mean_half_spread_pct": round(sum(xs) / len(xs), 4),
                         "assumed_slip_pct": round(max(ASSUMED_SLIP, th), 4), "tick_half_pct": round(th, 4)})
    return rows


def main() -> None:
    force = int(os.environ.get("FORCE_MINUTES") or 0)
    hh, mm = (os.environ.get("STOP_AT") or "13:25").split(":")
    stop = now().replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    start = now().replace(hour=9, minute=0, second=5, microsecond=0)
    if force:
        stop, start = now() + dt.timedelta(minutes=force), now()
    if now() >= stop:
        log("已過收盤時間，不執行"); return
    if not cal.is_trading_day(now().date()) and not force:
        log(f"今天休市（{cal.holiday_name(now().date()) or '週末'}）"); return
    picks = [Pick(c, n) for c, n in load_symbols()]
    if now() < start:
        log(f"等待開盤（{start:%H:%M:%S}）"); time.sleep((start - now()).total_seconds())
    # 休市判斷：報價日期不是今天就結束
    q0 = get(f"/intraday/quote/{picks[0].code}")
    if not force and (not q0 or q0.get("date") != f"{now():%Y-%m-%d}"):
        log(f"今天沒有交易資料（報價日期 {q0 and q0.get('date')}），視為休市"); return
    log(f"開始記錄買賣價差，{stop:%H:%M} 停止")
    cost = CostSampler(cost_symbols())
    last_log = time.time()
    while now() < stop:
        t0 = time.time()
        try:
            for s in picks:
                q = get(f"/intraday/quote/{s.code}")
                if q:
                    s.add(q)
            cost.tick()
        except Exception as e:  # noqa: BLE001  # 偶爾一次壞資料不要讓整天的取樣白費
            log(f"這一輪失敗：{type(e).__name__} {e}")
        if t0 - last_log > 1800:
            log("取樣次數：" + "、".join(f"{s.code} {len(s.spreads)}" for s in picks)); last_log = t0
        time.sleep(max(0.0, CYCLE - (time.time() - t0)))
    day = f"{now():%Y-%m-%d}"
    a, b = pick_rows(picks, day), cost.rows(day)
    if force:
        log(f"測試：今日 5 檔 {len(a)} 列、模擬股票 {len(b)} 列，不存檔"); return
    append_csv(SPREADS, SPREAD_FIELDS, a)
    append_csv(COST_SPREADS, COST_FIELDS, b)


if __name__ == "__main__":
    main()
