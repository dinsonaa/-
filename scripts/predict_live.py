"""盤中預測：每天開盤對「今日 5 檔」（docs/data/picks.json）預測 15 分鐘後價格，邊跑邊評估、邊改良。

12/20 起從「60 秒後」改成「15 分鐘後」：60 秒的移動通常只有 1 跳，就算猜對也賺不到當沖成本。
15 分鐘的移動才可能大於成本，所以另外記「可交易訊號」：預測移動超過來回成本才算喊進場，
到期後用實際移動扣成本算賺賠，看這個預測能不能真的拿來交易。

- 資料：富果 REST 報價（每 6 秒輪一次 5 檔，約每分鐘 50 次，低於 60 次上限；不占 WebSocket 即時連線）
- 模型：7 個訊號（動能、回歸 VWAP、均線趨勢、盤口、微價格、成交流、五檔深度），用脊回歸疊加，
  再乘上依「樣本外誤差」挑的折扣；訊號失靈時自動退回「價格不變」
- 12/24 起：模型先在背後算（影子預測），看板顯示的預測一律是「價格不變」＋波動區間，
  除非模型在最近 5 個交易日都證明比「不變」準（見 gate_open）。12/18～12/24 每天都輸給「不變」
  （−0.59%、−2.38%、−0.59%，12/24 盤中 −3.09%），用學習樣本前後切開、中間隔 15 分鐘的樣本外測試也輸（−1.2%）：
  15 分鐘的價格大致是隨機漫步，這 7 個訊號沒有可靠的預測力。可交易訊號也只在模型證明有用後才喊。
- 跨股票、跨天共用一個模型：價格一律換算成「幾個跳動單位」，學到的東西存在 docs/data/predict/state.json，隔天接著用
- 輸出：docs/data/predict/latest.json（盤中每 5 分鐘）、docs/data/predict/<日期>.json（收盤總結）

環境變數：FUGLE_API_KEY（必填）、STOP_AT（預設 13:25；13:25 後是收盤集合競價，不適合預測）、FORCE_MINUTES（測試用：不等開盤、只跑幾分鐘）
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
import time
from collections import deque
from pathlib import Path

import numpy as np
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tw_rules  # noqa: E402
import tw_calendar as cal  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
OUT = DATA / "predict"
OUT.mkdir(parents=True, exist_ok=True)
STATE = OUT / "state.json"

TPE = dt.timezone(dt.timedelta(hours=8))
API = "https://api.fugle.tw/marketdata/v1.0/stock"
KEY = os.environ.get("FUGLE_API_KEY") or "dummy"   # 雲端環境若已設 Network secret，代理會換成真金鑰
FALLBACK = ["0050", "2330", "2454", "2317", "3661"]
H = 900           # 預測距離（秒）：15 分鐘
FEE_TAX = (0.001425 * 2 + 0.0015) * 100   # 當沖來回手續費＋證交稅（%）
CYCLE = 6.0       # 每輪抓 5 檔的間隔（秒）
WIN = 3000        # 回歸用最近幾筆樣本
SIGNALS = ["動能", "回歸VWAP", "均線趨勢", "盤口", "微價格", "成交流", "五檔深度"]
SHR = (0.0, 0.25, 0.5, 1.0)
# 不動區：預測移動小於這麼多跳就直接猜「不變」。短時間內價格常常完全不動，
# 成績單用「平均絕對誤差」比，這時最好的猜法是中位數（多半是 0），只會把小訊號放大成誤差。
ZONES = (0.0, 0.5, 1.0, 2.0, 3.0)   # 15 分鐘的移動比 60 秒大，不動區也放寬
STOP_TS = float("inf")              # 收盤前 15 分鐘起不再喊可交易訊號（到期前就收盤了，沒辦法對答案）
CANDS = [(k, z) for k in SHR for z in ZONES]
LAMS = (0.1, 0.5, 2.0, 8.0, 32.0)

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


def tick_size(price: float, etf: bool) -> float:
    """證交所升降單位（共用 tw_rules.py）。"""
    return tw_rules.tick(price, etf)


def rnd(x: float, tick: float) -> float:
    return round(round(x / tick) * tick, 4)


# ---------- 跨天共用的學習狀態 ----------
XY: deque = deque(maxlen=WIN)
beta = np.zeros(len(SIGNALS))
lam_k = 2.0
band_k = 1.28
shrink = 1.0
zone = 0.0
# 以前用「平方誤差」挑保守係數，但成績單比的是「絕對誤差」，兩者最好的答案不同（12/18 平方誤差贏、絕對誤差輸）。
# 現在保守係數和不動區一起用最近 600 筆的「絕對誤差」挑，跟成績單用同一把尺。
shr_err = {c: deque(maxlen=600) for c in CANDS}
GATE_DAYS = 5        # 看最近幾個交易日
GATE_MIN_IMPROVE = 1.0   # 這幾天影子預測平均要比「不變」準 1% 以上
GATE_MIN_POS = 4     # 而且至少 4 天是準的
GATE = False
GATE_NOTE = ""


def gate_open(hist: list) -> tuple[bool, str]:
    """影子預測（模型自己的預測）最近 GATE_DAYS 天都比「價格不變」準，才拿來顯示和喊可交易訊號。
    12/24 以前的紀錄只有一種預測，就用它當影子成績。"""
    days = [h for h in hist if h.get("horizon_sec") == H]
    xs = [h.get("shadow_improve_pct", h.get("improve_pct")) for h in days[-GATE_DAYS:]]
    xs = [x for x in xs if x is not None]
    if len(xs) < GATE_DAYS:
        return False, f"模型的紀錄只有 {len(xs)} 天，至少要 {GATE_DAYS} 天都比「不變」準才採用"
    avg, pos = sum(xs) / len(xs), sum(x > 0 for x in xs)
    ok = avg >= GATE_MIN_IMPROVE and pos >= GATE_MIN_POS
    return ok, (f"最近 {GATE_DAYS} 天模型平均比「不變」{'準' if avg > 0 else '差'} {abs(avg):.2f}%、{pos} 天比較準："
                + ("採用模型的預測" if ok else f"不採用（要平均準 {GATE_MIN_IMPROVE}% 以上、至少 {GATE_MIN_POS} 天準），顯示「價格不變」和波動區間"))


def shaped(raw: float, c=None) -> float:
    k, z = c if c else (shrink, zone)
    v = k * raw
    return 0.0 if abs(v) < z else v
history: list = []      # 每天的總結（只留最近 30 天）


def load_state() -> int:
    global lam_k, band_k, shrink, zone, history
    if not STATE.exists():
        return 0
    st = json.loads(STATE.read_text())
    history = st.get("history", [])
    if st.get("horizon_sec", 60) != H:
        # 以前學的是 60 秒後的移動，和 15 分鐘的關係不同，樣本不能沿用；從頭學（每天成績保留）
        log(f"預測距離從 {st.get('horizon_sec', 60)} 秒改成 {H} 秒，學習樣本重新開始")
        return 0
    idx = {m: i for i, m in enumerate(st.get("signals", []))}
    for a, b in st.get("XY", []):
        XY.append((np.array([a[idx[m]] if m in idx else 0.0 for m in SIGNALS]), b))
    lam_k, band_k, shrink = st.get("lam_k", lam_k), st.get("band_k", band_k), st.get("shrink", shrink)
    zone = st.get("zone", zone)
    return len(XY)


def save_summary() -> None:
    """給成績頁用的精簡檔（state.json 含幾千筆樣本，太大）。"""
    (OUT / "summary.json").write_text(json.dumps({
        "updated_at": now().isoformat(timespec="seconds"), "signals": SIGNALS,
        "model": {"beta": {m: round(float(b), 3) for m, b in zip(SIGNALS, beta)}, "lam_k": lam_k,
                  "shrink": shrink, "zone": zone, "band_k": round(band_k, 3), "samples": len(XY)},
        "history": history[-60:],
    }, ensure_ascii=False, indent=1))


def save_state() -> None:
    STATE.write_text(json.dumps({
        "horizon_sec": H, "signals": SIGNALS, "lam_k": lam_k, "band_k": round(band_k, 4), "shrink": shrink, "zone": zone,
        "beta": {m: round(float(b), 4) for m, b in zip(SIGNALS, beta)},
        "XY": [[[round(float(v), 4) for v in a], round(float(b), 4)] for a, b in XY],
        "history": history[-60:],
    }, ensure_ascii=False))
    save_summary()


def refit(tune: bool) -> None:
    global beta, lam_k
    if len(XY) < 60:
        return
    X = np.array([a for a, _ in XY]); y = np.array([b for _, b in XY])

    def fit(X_, y_, k):
        lam = k * np.trace(X_.T @ X_) / X_.shape[1] + 1e-9
        return np.linalg.solve(X_.T @ X_ + lam * np.eye(X_.shape[1]), X_.T @ y_)

    if tune and len(XY) >= 300:   # 時間序驗證：前 2/3 訓練、後 1/3 驗證，挑懲罰強度
        cut = len(y) * 2 // 3
        errs = {k: float(np.mean((X[cut:] @ fit(X[:cut], y[:cut], k) - y[cut:]) ** 2)) for k in LAMS}
        lam_k = min(errs, key=errs.get)
    beta = fit(X, y, lam_k)


# ---------- 每檔股票的盤中狀態 ----------
class Sym:
    def __init__(self, code: str, name: str):
        self.code, self.name = code, name
        self.etf = code.startswith("00")
        self.tick = None
        self.ticks: deque = deque()     # (秒, 價)
        self.flow: deque = deque()      # (秒, 累計外盤, 累計內盤)
        self.pending: deque = deque()
        self.fast = self.slow = None
        self.stat = {"n": 0, "ens_abs": 0.0, "naive_abs": 0.0, "calls": 0, "hits": 0, "moves": 0, "cover": 0,
                     "trades": 0, "trade_net": 0.0, "trade_win": 0}
        self.last = None
        self.bars: list = []
        self.quote = None
        self.spreads: list[tuple[str, float]] = []   # (HH:MM, 半個買賣價差 %)：拿來檢查回測假設的滑價夠不夠

    def price_ago(self, sec: float, t: float):
        for ts, p in reversed(self.ticks):
            if ts <= t - sec:
                return p
        return self.ticks[0][1] if self.ticks else None

    def sigma(self, t: float) -> float:
        """每 √秒 的波動（以跳動單位計）。"""
        pts = [p for ts, p in self.ticks if ts >= t - 600]
        if len(pts) < 15:
            return 0.3
        d = [(pts[i] - pts[i - 1]) / self.tick for i in range(1, len(pts))]
        return max(math.sqrt(sum(x * x for x in d) / len(d) / CYCLE), 0.05)

    def features(self, q: dict, t: float):
        p = q["lastPrice"]; tk = self.tick
        vwap = q.get("avgPrice") or p
        a_f, a_s = 1 - math.exp(-CYCLE / 30), 1 - math.exp(-CYCLE / 180)
        self.fast = p if self.fast is None else self.fast + a_f * (p - self.fast)
        self.slow = p if self.slow is None else self.slow + a_s * (p - self.slow)
        mom = p - (self.price_ago(H, t) or p)
        bids, asks = q.get("bids") or [], q.get("asks") or []
        b3 = sum(x["size"] for x in bids[:3]); a3 = sum(x["size"] for x in asks[:3])
        imb = (b3 - a3) / (b3 + a3) if b3 + a3 else 0
        if bids and asks and bids[0]["size"] + asks[0]["size"]:
            b1, a1 = bids[0], asks[0]
            micro = (b1["price"] * a1["size"] + a1["price"] * b1["size"]) / (b1["size"] + a1["size"]) - p
        else:
            micro = 0.0
        tot = q.get("total") or {}
        self.flow.append((t, tot.get("tradeVolumeAtAsk", 0), tot.get("tradeVolumeAtBid", 0)))
        while self.flow and self.flow[0][0] < t - 60:
            self.flow.popleft()
        da, db = self.flow[-1][1] - self.flow[0][1], self.flow[-1][2] - self.flow[0][2]
        ofi = (da - db) / (da + db) if da + db else 0
        wb = sum(x["size"] / (i + 1) for i, x in enumerate(bids[:5]))
        wa = sum(x["size"] / (i + 1) for i, x in enumerate(asks[:5]))
        depth = (wb - wa) / (wb + wa) if wb + wa else 0
        # 全部換算成「跳動單位」，不同價位的股票才能共用一個模型
        x = np.array([0.3 * mom / tk, 0.05 * (vwap - p) / tk, 0.5 * (self.fast - self.slow) / tk,
                      0.5 * imb, micro / tk, ofi, depth])
        return np.clip(x, -10, 10), vwap

    def step(self, q: dict, t: float) -> None:
        global band_k, shrink, zone
        p = q.get("lastPrice")
        if p is None:
            return
        if self.tick is None:
            self.tick = tick_size(q.get("referencePrice") or p, self.etf)
        self.quote = q
        self.ticks.append((t, p))
        while self.ticks and self.ticks[0][0] < t - H - 300:
            self.ticks.popleft()
        # 評估到期的預測
        while self.pending and self.pending[0]["t"] + H <= t:
            it = self.pending.popleft()
            y = (p - it["p0"]) / self.tick
            XY.append((it["x"], y))
            for c in CANDS:
                shr_err[c].append(abs(shaped(it["raw"], c) - y))
            if len(shr_err[CANDS[0]]) >= 120:
                shrink, zone = min(CANDS, key=lambda c: sum(shr_err[c]))
            e = it["pred"] - y
            st = self.stat
            st["n"] += 1; st["ens_abs"] += abs(e) * self.tick; st["naive_abs"] += abs(y) * self.tick
            st["shadow_abs"] = st.get("shadow_abs", 0.0) + abs(it["model"] - y) * self.tick
            st["ens_sq"] = st.get("ens_sq", 0.0) + e * e; st["naive_sq"] = st.get("naive_sq", 0.0) + y * y
            inside = abs(e) <= it["half"]
            st["cover"] += inside
            band_k = max(0.5, min(3.0, band_k * (0.995 if inside else 1.02)))   # 目標約 80% 落在區間內
            call = (it["model"] > 0.2) - (it["model"] < -0.2)   # 方向命中看模型自己的預測（參考用）
            real = (y > 0.5) - (y < -0.5)
            if call:
                st["calls"] += 1
                if real:
                    st["moves"] += 1; st["hits"] += call == real
            if it.get("shadow_trade"):   # 模型自己會喊的可交易訊號（沒有採用時只記錄、不算進成績）
                net = it["shadow_trade"] * y * self.tick / it["p0"] * 100 - it["cost"]
                st["shadow_trades"] = st.get("shadow_trades", 0) + 1
                st["shadow_trade_net"] = st.get("shadow_trade_net", 0.0) + net
            if it.get("trade"):
                # 可交易訊號：照預測方向進場，15 分鐘後出場，扣手續費、證交稅和來回各 1 跳的價差
                move_pct = it["trade"] * y * self.tick / it["p0"] * 100
                net = move_pct - it["cost"]
                st["trades"] += 1; st["trade_net"] += net; st["trade_win"] += net > 0
        # 新預測
        x, vwap = self.features(q, t)
        raw = float(x @ beta)
        model = shaped(raw)
        pred = model if GATE else 0.0
        half = band_k * self.sigma(t) * math.sqrt(H)
        # 預測移動（%）超過來回成本（手續費＋稅＋1 跳價差）才算可交易訊號；同一檔 15 分鐘內只算一次，免得重複計
        cost = FEE_TAX + self.tick / p * 100
        pred_pct = pred * self.tick / p * 100
        model_pct = model * self.tick / p * 100
        trade = shadow_trade = 0
        if abs(model_pct) > cost and t - getattr(self, "last_trade_t", -1e9) >= H and t + H <= STOP_TS:
            shadow_trade = 1 if model > 0 else -1
            self.last_trade_t = t
            if GATE:
                trade = shadow_trade
        self.pending.append({"t": t, "p0": p, "x": x, "raw": raw, "pred": pred, "model": model, "half": half,
                             "trade": trade, "shadow_trade": shadow_trade, "cost": cost})
        self.last = {"price": p, "pred": rnd(p + pred * self.tick, self.tick),
                     "band": [rnd(p + (pred - half) * self.tick, self.tick), rnd(p + (pred + half) * self.tick, self.tick)],
                     "vwap": round(vwap, 3)}

    def summary(self) -> dict:
        st = self.stat; n = st["n"] or 1
        ens, naive = st["ens_abs"] / n, st["naive_abs"] / n
        q = self.quote or {}
        return {
            "symbol": self.code, "name": self.name, "tick": self.tick, "evals": st["n"],
            "mae": round(ens, 4), "naive_mae": round(naive, 4),
            "improve_pct": round((1 - ens / naive) * 100, 2) if naive else None,
            # 平方誤差版（跳）：會放大大誤差；兩種都比「猜不變」才完整
            "rmse_ticks": round(math.sqrt(st.get("ens_sq", 0) / n), 4),
            "naive_rmse_ticks": round(math.sqrt(st.get("naive_sq", 0) / n), 4),
            "calls": st["calls"], "dir_hit": round(st["hits"] / st["moves"], 3) if st["moves"] else None,
            "band_cover": round(st["cover"] / n, 3),
            "trades": st["trades"], "trade_avg_pct": round(st["trade_net"] / st["trades"], 3) if st["trades"] else None,
            "trade_win": round(st["trade_win"] / st["trades"], 3) if st["trades"] else None,
            "shadow_mae": round(st.get("shadow_abs", 0.0) / n, 4),
            "shadow_improve_pct": round((1 - st.get("shadow_abs", 0.0) / n / naive) * 100, 2) if naive and st["n"] else None,
            "shadow_trades": st.get("shadow_trades", 0),
            "shadow_trade_avg_pct": round(st["shadow_trade_net"] / st["shadow_trades"], 3) if st.get("shadow_trades") else None,
            "open": q.get("openPrice"), "high": q.get("highPrice"), "low": q.get("lowPrice"),
            "close": q.get("closePrice") or q.get("lastPrice"), "prev_close": q.get("previousClose"),
            "vwap": q.get("avgPrice"), "now": self.last, "advice": advice(self),
        }


def ema(xs, n):
    k, e = 2 / (n + 1), None
    for x in xs:
        e = x if e is None else e + k * (x - e)
    return e


def advice(s: Sym) -> str | None:
    c = [b["close"] for b in s.bars]
    if len(c) < 20 or not s.quote or s.tick is None:
        return None
    p, v, tk = s.quote.get("lastPrice"), s.quote.get("avgPrice") or c[-1], s.tick
    e5, e20 = ema(c, 5), ema(c, 20)
    w = c[-20:]; m = sum(w) / 20; sd = (sum((x - m) ** 2 for x in w) / 20) ** .5
    up, lo = m + 2 * sd, m - 2 * sd
    trend = "向上" if e5 > e20 + tk / 2 else "向下" if e5 < e20 - tk / 2 else "走平"
    if p > v and trend == "向上":
        t = f"偏多：價格在 VWAP {rnd(v, tk)} 之上、均線{trend}；回測 VWAP 守住可視為支撐，跌破 {rnd(min(v, lo), tk)} 轉弱"
    elif p < v and trend == "向下":
        t = f"偏空：價格在 VWAP {rnd(v, tk)} 之下、均線{trend}；反彈到 VWAP 易遇壓，站回 {rnd(max(v, up), tk)} 才轉強"
    else:
        t = f"盤整：價格在 VWAP {rnd(v, tk)} {'上方' if p > v else '下方' if p < v else '附近'}、均線{trend}；布林 {rnd(lo, tk)}～{rnd(up, tk)}，等突破"
    if p >= up: t += "；碰布林上緣，偏熱"
    if p <= lo: t += "；碰布林下緣，偏冷"
    return t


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


def sample_spread(s: "Sym", q: dict) -> None:
    """每次報價記下最佳一檔買賣價差的一半（%）：市價買在賣價、賣在買價，每邊大約多付這麼多。"""
    bids, asks = q.get("bids") or [], q.get("asks") or []
    if not bids or not asks:
        return
    b, a = bids[0].get("price"), asks[0].get("price")
    if not b or not a or a <= b:
        return
    mid = (a + b) / 2
    s.spreads.append((now().strftime("%H:%M"), (a - b) / 2 / mid * 100))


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
        import statistics as st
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

    def save(self, day: str) -> None:
        import csv
        rows = self.rows(day)
        if not rows:
            return
        new = not COST_SPREADS.exists()
        with COST_SPREADS.open("a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COST_FIELDS)
            if new:
                w.writeheader()
            w.writerows(rows)
        log(f"模擬股票的真實價差已存 {len(rows)} 列（cost_spreads.csv）")


def save_spreads(symbols: list["Sym"]) -> None:
    """收盤後把今天每檔的真實價差附加到 predict/spreads.csv（開盤後 5 分鐘、開盤後 30 分鐘、整天）。"""
    import csv
    import statistics as st
    rows = []
    for s in symbols:
        price = (s.quote or {}).get("lastPrice") or (s.ticks[-1][1] if s.ticks else None)
        if not price:
            continue
        th = tw_rules.tick(price, tw_rules.is_etf(s.code)) / 2 / price * 100
        for win, lo, hi in (("09:00-09:05", "09:00", "09:05"), ("09:00-09:30", "09:00", "09:30"), ("全天", "00:00", "99:99")):
            xs = [x for hm, x in s.spreads if lo <= hm < hi]
            if not xs:
                continue
            rows.append({"date": f"{now():%Y-%m-%d}", "symbol": s.code, "name": s.name, "window": win, "samples": len(xs),
                         "median_half_spread_pct": round(st.median(xs), 4), "mean_half_spread_pct": round(sum(xs) / len(xs), 4),
                         "assumed_slip_pct": round(max(ASSUMED_SLIP, th), 4), "tick_half_pct": round(th, 4)})
    if not rows:
        return
    new = not SPREADS.exists()
    with SPREADS.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SPREAD_FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)
    log(f"真實買賣價差已存 {len(rows)} 列（spreads.csv）")


def write(symbols: list[Sym], final: bool) -> dict:
    per = [s.summary() for s in symbols]
    tot_n = sum(x["evals"] for x in per) or 1
    ens = sum(x["mae"] / (x["tick"] or 1) * x["evals"] for x in per) / tot_n
    naive = sum(x["naive_mae"] / (x["tick"] or 1) * x["evals"] for x in per) / tot_n
    rmse = round(math.sqrt(sum(x["rmse_ticks"] ** 2 * x["evals"] for x in per) / tot_n), 4)
    shadow = sum(x["shadow_mae"] / (x["tick"] or 1) * x["evals"] for x in per) / tot_n
    sh_n = sum(x["shadow_trades"] for x in per)
    naive_rmse = round(math.sqrt(sum(x["naive_rmse_ticks"] ** 2 * x["evals"] for x in per) / tot_n), 4)
    rep = {
        "date": f"{now():%Y-%m-%d}", "updated_at": now().isoformat(timespec="seconds"), "final": final,
        "horizon_sec": H, "sample_sec": CYCLE,
        "overall": {"evals": sum(x["evals"] for x in per), "mae_ticks": round(ens, 4), "naive_mae_ticks": round(naive, 4),
                    "improve_pct": round((1 - ens / naive) * 100, 2) if naive else None,
                    "rmse_ticks": rmse, "naive_rmse_ticks": naive_rmse,
                    "rmse_improve_pct": round((1 - rmse / naive_rmse) * 100, 2) if naive_rmse else None,
                    "trades": sum(x["trades"] for x in per),
                    "trade_avg_pct": (round(sum((x["trade_avg_pct"] or 0) * x["trades"] for x in per) / sum(x["trades"] for x in per), 3)
                                      if sum(x["trades"] for x in per) else None),
                    "gate": GATE, "shadow_improve_pct": round((1 - shadow / naive) * 100, 2) if naive else None,
                    "shadow_trades": sh_n,
                    "shadow_trade_avg_pct": (round(sum((x["shadow_trade_avg_pct"] or 0) * x["shadow_trades"] for x in per) / sh_n, 3)
                                             if sh_n else None)},
        "gate_note": GATE_NOTE,
        "cost_note": f"當沖來回成本約 {FEE_TAX:.3f}%（手續費 ×2＋當沖稅）再加 1 跳價差。只有預測 15 分鐘移動超過成本時才算"
                     "「可交易訊號」，到期後用實際移動扣成本算賺賠；沒有可交易訊號代表模型認為這段時間的移動不夠付成本。",
        "model": {"beta": {m: round(float(b), 3) for m, b in zip(SIGNALS, beta)}, "lam_k": lam_k,
                  "shrink": shrink, "zone": zone, "band_k": round(band_k, 3), "samples": len(XY)},
        "symbols": per,
    }
    # 先寫暫存檔再換名：盤中每 30 分鐘會把 latest.json 存回 GitHub，不能存到寫一半的檔案
    tmp = OUT / "latest.json.tmp"
    tmp.write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    os.replace(tmp, OUT / "latest.json")
    if final:
        (OUT / f"{rep['date']}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    return rep


def main() -> None:
    global history, STOP_TS, GATE, GATE_NOTE
    force = int(os.environ.get("FORCE_MINUTES") or 0)
    hh, mm = (os.environ.get("STOP_AT") or "13:25").split(":")
    stop = now().replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    start = now().replace(hour=9, minute=0, second=5, microsecond=0)
    if force:
        stop, start = now() + dt.timedelta(minutes=force), now()
    if now() >= stop:
        log("已過收盤時間，不執行"); return
    STOP_TS = stop.timestamp()
    if not cal.is_trading_day(now().date()) and not force:
        log(f"今天休市（{cal.holiday_name(now().date()) or '週末'}）"); return
    symbols = [Sym(c, n) for c, n in load_symbols()]
    if now() < start:
        log(f"等待開盤（{start:%H:%M:%S}）"); time.sleep((start - now()).total_seconds())
    # 休市判斷：報價日期不是今天就結束
    q0 = get(f"/intraday/quote/{symbols[0].code}")
    if not force and (not q0 or q0.get("date") != f"{now():%Y-%m-%d}"):
        log(f"今天沒有交易資料（報價日期 {q0 and q0.get('date')}），視為休市"); return
    log(f"載入先前學習樣本 {load_state()} 筆；{stop:%H:%M} 停止")
    GATE, GATE_NOTE = gate_open(history)
    log(GATE_NOTE)
    refit(tune=True)
    cost = CostSampler([] if force else cost_symbols())
    last_report = last_bars = 0.0
    while now() < stop:
        t0 = time.time()
        for s in symbols:
            q = get(f"/intraday/quote/{s.code}")
            if q:
                if not s.name:
                    s.name = q.get("name", "")
                s.step(q, time.time())
                sample_spread(s, q)
        try:
            cost.tick()
        except Exception as e:  # noqa: BLE001  # 量價差失敗不影響預測
            log(f"量價差失敗：{e}")
        refit(tune=int(t0) % 60 < CYCLE)          # 約每分鐘重挑一次懲罰強度
        if time.time() - last_bars > 300:          # 每 5 分鐘更新 1 分 K（給盤中提示用）
            for s in symbols:
                c = get(f"/intraday/candles/{s.code}?timeframe=1")
                if c:
                    s.bars = c.get("data", [])
            last_bars = time.time()
        if time.time() - last_report > 300:
            rep = write(symbols, final=False); save_state(); last_report = time.time()
            o = rep["overall"]
            log(f"累計 {o['evals']} 次：誤差 {o['mae_ticks']} 跳 vs 不變 {o['naive_mae_ticks']} 跳（{o['improve_pct']}%）"
                f"｜折扣 {shrink}｜不動區 {zone} 跳｜懲罰 {lam_k}")
        time.sleep(max(0.0, CYCLE - (time.time() - t0)))
    rep = write(symbols, final=True)
    if not force:
        save_spreads(symbols)
        try:
            cost.save(f"{now():%Y-%m-%d}")
        except Exception as e:  # noqa: BLE001
            log(f"存模擬股票價差失敗：{e}")
        history.append({"date": rep["date"], "horizon_sec": H, **rep["overall"], "symbols": [s.code for s in symbols]})
    save_state()
    log("收盤總結：" + json.dumps(rep["overall"], ensure_ascii=False))
    for x in rep["symbols"]:
        log(f"  {x['symbol']} {x['name']}：{x['evals']} 次，誤差 {x['mae']} vs 不變 {x['naive_mae']}（{x['improve_pct']}%），"
            f"方向命中 {x['dir_hit']}，區間命中 {x['band_cover']}")


if __name__ == "__main__":
    main()
