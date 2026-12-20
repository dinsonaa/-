#!/usr/bin/env python3
"""台股交易規則的共用小工具（升降單位、漲跌停價），只用標準函式庫。

以前同一張升降單位表抄在 predict_live.py、research.py、live.html 三個地方；
現在 Python 都從這裡拿，live.html 的 JavaScript 版本由 tests/test_rules.py 檢查和這裡一致。
"""
from __future__ import annotations

import math

# (價格上限, 升降單位)：證交所股票；1000 元以上 5 元
STOCK_TICKS = ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0))
ETF_TICKS = ((50, 0.01),)   # ETF：50 元以下 0.01，以上 0.05


def is_etf(symbol: str) -> bool:
    return str(symbol).startswith("00")


def tick(price: float, etf: bool = False) -> float:
    """證交所升降單位。"""
    if etf:
        return 0.01 if price < 50 else 0.05
    for lim, t in STOCK_TICKS:
        if price < lim:
            return t
    return 5.0


def round_tick(x: float, t: float, mode: str = "nearest") -> float:
    """對齊升降單位：nearest 四捨五入、down 往下、up 往上。"""
    k = x / t
    k = math.floor(k + 1e-9) if mode == "down" else math.ceil(k - 1e-9) if mode == "up" else round(k)
    return round(k * t, 4)


def limit_prices(prev_close: float, etf: bool = False) -> tuple[float, float]:
    """漲停、跌停價（前一天收盤 ±10%，漲停往下、跌停往上對齊升降單位）。"""
    up, dn = prev_close * 1.1, prev_close * 0.9
    return round_tick(up, tick(up, etf), "down"), round_tick(dn, tick(dn, etf), "up")
