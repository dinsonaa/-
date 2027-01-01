#!/usr/bin/env python3
"""技術指標的共用小工具（均線、EMA、RSI、支撐壓力），只用標準函式庫。

以前研究報告（research.py）和我的持股（holdings.py）各抄一份一樣的算法；現在都從這裡拿，改一個地方就好。
"""
from __future__ import annotations


def sma(xs: list[float], n: int) -> float | None:
    """最近 n 個的平均；不足 n 個回傳 None。"""
    return sum(xs[-n:]) / n if len(xs) >= n else None


def ema_list(xs: list[float], n: int) -> list[float]:
    k, e, out = 2 / (n + 1), None, []
    for x in xs:
        e = x if e is None else e + k * (x - e)
        out.append(e)
    return out


def rsi(xs: list[float], n: int = 14) -> float | None:
    """Wilder 的 RSI。"""
    if len(xs) <= n:
        return None
    g = l_ = 0.0
    for i in range(1, n + 1):
        d = xs[i] - xs[i - 1]
        g += max(d, 0) / n
        l_ += max(-d, 0) / n
    for i in range(n + 1, len(xs)):
        d = xs[i] - xs[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l_ = (l_ * (n - 1) + max(-d, 0)) / n
    return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


def levels(rows: list[dict], price: float) -> tuple[list[tuple[float, int]], list[tuple[float, int]]]:
    """近 120 天的轉折高低點，相近的（1.5% 內）合併，取現價上下最近各 2 個。
    回傳（支撐, 壓力），每個是（平均價位, 碰過幾次），還沒對齊升降單位。"""
    w = rows[-120:]
    piv = []
    for i in range(3, len(w) - 3):
        near = w[i - 3:i + 4]
        if w[i]["high"] == max(x["high"] for x in near):
            piv.append(w[i]["high"])
        if w[i]["low"] == min(x["low"] for x in near):
            piv.append(w[i]["low"])
    piv.sort()
    groups: list[list[float]] = []
    for p in piv:
        if groups and p <= groups[-1][0] * 1.015:
            groups[-1].append(p)
        else:
            groups.append([p])
    lv = [(sum(g) / len(g), len(g)) for g in groups]
    sup = sorted([x for x in lv if x[0] < price * 0.995], key=lambda x: -x[0])[:2]
    res = sorted([x for x in lv if x[0] > price * 1.005], key=lambda x: x[0])[:2]
    return sup, res
