#!/usr/bin/env python3
"""推薦組合的模擬：多檔標的、權重、每月或訊號換倉。回測（paper_picks.py）和每日紀錄（paper_trade.py）共用。

規則都只用「前一天收盤以前」的資料決定「今天開盤」的目標權重。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_lib as P  # noqa: E402
import tw_rules  # noqa: E402

ASSETS = {"0050": "元大台灣50", "0056": "元大高股息", "00878": "國泰永續高股息", "00713": "元大台灣高息低波",
          "00631L": "元大台灣50正2", "2330": "台積電", "00679B": "元大美債20年",
          # 你實際持有的三檔（12/24 加入）：拿來看自己的持股跟 0050 買進持有比起來怎樣
          "2353": "宏碁", "00830": "國泰費城半導體", "8462": "柏文"}
BOND = {"00679B"}

# 名稱 → 說明。hindsight＝挑標的時已經知道它過去表現很好，成績會偏好看。
STRATS = {
    "bh_0050": ("0050 買進持有（基準）", False),
    "bh_0056": ("0056 買進持有", False),
    "bh_00878": ("00878 買進持有", False),
    "bh_00713": ("00713 買進持有", False),
    "bh_00631L": ("00631L（正 2）買進持有", False),
    "bh_2330": ("台積電買進持有", True),
    "bh_00679B": ("00679B（美債 20 年）買進持有", False),
    "lev_ma200": ("0050 站上 200 日線時拿 00631L，跌破就空手", False),
    "tsmc_ma200": ("台積電站上 200 日線才拿", True),
    "6040": ("0050 六成＋美債 20 年四成，每月調回", False),
    "dual_mom": ("每月拿 0050、0056 中半年漲最多的；兩檔半年都跌就換美債", False),
    "tsmc_mom": ("每月拿 0050、0056、台積電中半年漲最多的；都跌就換美債", True),
    # 你實際持有的三檔：hindsight 標 False，因為不是照過去成績挑的，是你本來就買了
    "bh_2353": ("宏碁買進持有（你的持股）", False),
    "bh_00830": ("國泰費城半導體買進持有（你的持股）", False),
    "bh_8462": ("柏文買進持有（你的持股）", False),
}
MINE = ["bh_2353", "bh_00830", "bh_8462"]


def cost_pct(asset: str, raw_price: float, side: str) -> float:
    etf = asset.startswith("00")
    c = P.STOCK_FEE + tw_rules.tick(raw_price, etf) / raw_price * 100
    if side == "sell" and asset not in BOND:
        c += P.ETF_TAX if etf else 0.3
    return c


def load(start: str) -> dict[str, dict[str, dict]]:
    """{代號: {日期: bar}}"""
    return {a: {b["date"]: b for b in P.etf_bars(a, start)} for a in ASSETS}


def ret_n(series: dict[str, dict], dates: list[str], i: int, n: int) -> float | None:
    """到 dates[i] 收盤為止的 n 個交易日報酬（還原）。"""
    if i - n < 0:
        return None
    a, b = series.get(dates[i - n]), series.get(dates[i])
    if not a or not b:
        return None
    return b["adj_close"] / a["adj_close"] - 1


def above_ma(series: dict[str, dict], dates: list[str], i: int, n: int = 200) -> bool | None:
    if i + 1 < n:
        return None
    xs = [series.get(d) for d in dates[i + 1 - n:i + 1]]
    if any(x is None for x in xs):
        return None
    return xs[-1]["adj_close"] > sum(x["adj_close"] for x in xs) / n


def target(name: str, data: dict[str, dict[str, dict]], dates: list[str], i: int) -> dict[str, float] | None:
    """dates[i] 開盤要換成的權重；None＝不換（維持現有部位、讓權重自然漂移）。只用到 dates[i-1] 收盤。"""
    j = i - 1
    if j < 0:
        return None
    d = dates[i]
    month_start = dates[j][:7] != d[:7]
    have = lambda a: dates[j] in data[a]  # noqa: E731  前一天收盤有資料（今天開盤價成交時再檢查）
    if name.startswith("bh_"):
        a = name[3:]
        return {a: 1.0} if have(a) else {}
    if name == "lev_ma200":
        up = above_ma(data["0050"], dates, j)
        return None if up is None or not have("00631L") else ({"00631L": 1.0} if up else {})
    if name == "tsmc_ma200":
        up = above_ma(data["2330"], dates, j)
        return None if up is None else ({"2330": 1.0} if up else {})
    if name == "6040":
        if not month_start or not have("00679B"):
            return None
        return {"0050": 0.6, "00679B": 0.4}
    if name in ("dual_mom", "tsmc_mom"):
        if not month_start or not have("00679B"):
            return None
        pool = ["0050", "0056"] + (["2330"] if name == "tsmc_mom" else [])
        rs = {a: ret_n(data[a], dates, j, 126) for a in pool}
        rs = {a: r for a, r in rs.items() if r is not None}
        if not rs:
            return None
        best = max(rs, key=rs.get)
        return {best: 1.0} if rs[best] > 0 else {"00679B": 1.0}
    raise ValueError(name)


def switch_blocked(data: dict[str, dict[str, dict]], frm: str, to: str, d: str) -> bool:
    """單一標的換倉（frm → to，"cash" 表示空手）：賣的那檔開盤接近跌停、或買的那檔開盤接近漲停，就整筆不換。"""
    def blocked(a: str, side: str) -> bool:
        if a == "cash" or d not in data.get(a, {}):
            return False
        prev = [x for x in data[a] if x < d]
        return P.open_blocked(P.gap_pct(data[a][d], data[a][max(prev)] if prev else None), side)
    return blocked(frm, "sell") or blocked(to, "buy")


def run(name: str, data: dict[str, dict[str, dict]], dates: list[str], start: str) -> tuple[dict[str, float], list[dict]]:
    """從 start 開始用 100 萬模擬。回傳 {日期: 報酬} 與換倉紀錄。"""
    vals: dict[str, float] = {}
    cash = float(P.PAPER_CAPITAL)
    rets, moves = {}, []
    prev_total = cash
    last_close: dict[str, float] = {}   # 每檔最後一次有成交的收盤（停牌、分割暫停交易的日子跳空才不會漏算）
    for i in range(1, len(dates)):
        d, p = dates[i], dates[i - 1]
        for a in data:
            pb = data[a].get(p)
            if pb:
                last_close[a] = pb["adj_close"]
        if d < start:
            continue
        for a in list(vals):
            b = data[a].get(d)
            if b and a in last_close:
                vals[a] *= b["adj_open"] / last_close[a]
        tgt = target(name, data, dates, i)
        if tgt is not None:
            total = cash + sum(vals.values())
            cur = {a: v / total for a, v in vals.items()} if total else {}
            frm = max(cur, key=cur.get) if cur else "cash"
            to = max(tgt, key=tgt.get) if tgt else "cash"
            if (len(tgt) <= 1 and len(cur) <= 1 and frm != to and switch_blocked(data, frm, to, d)):
                pass   # 開盤接近漲跌停：今天不換，隔天再試（每天的模擬交易用同一個規則）
            elif any(abs(tgt.get(a, 0) - cur.get(a, 0)) > 0.02 for a in set(tgt) | set(cur)):
                cost = 0.0
                for a in set(tgt) | set(vals):
                    want = total * tgt.get(a, 0.0)
                    diff = want - vals.get(a, 0.0)
                    b = data[a].get(d)
                    if not b or abs(diff) < 1:
                        continue
                    cost += abs(diff) * cost_pct(a, b["raw_open"], "buy" if diff > 0 else "sell") / 100
                    vals[a] = want
                vals = {a: v for a, v in vals.items() if v > 0}
                cash = total - sum(vals.values()) - cost
                moves.append({"date": d, "to": {a: round(w, 2) for a, w in tgt.items()}, "cost_ntd": round(cost)})
        for a in list(vals):
            b = data[a].get(d)
            if b:
                vals[a] *= b["adj_close"] / b["adj_open"]
                last_close[a] = b["adj_close"]
        total = cash + sum(vals.values())
        rets[d] = total / prev_total - 1
        prev_total = total
    return rets, moves
