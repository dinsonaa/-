#!/usr/bin/env python3
"""台股交易日曆：哪幾天休市、下一個交易日、台指期結算日。

休市日期來自證交所「市場開休市日期」，由 fetch_extra.py 每天抓一次存到 docs/data/holidays.json
（抓不到就沿用上一次）。這個檔案只讀檔、只用標準函式庫，排程接力（keeper.py）也能直接用。

某一年還沒有休市資料時，那一年只把週末當休市（和以前一樣），不會亂猜。
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

HOLIDAYS = Path(__file__).resolve().parent.parent / "docs" / "data" / "holidays.json"
_cache: dict | None = None


def _load() -> dict:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(HOLIDAYS.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            _cache = {}
    return _cache


def closed_days() -> dict[str, str]:
    """休市日 → 名稱（只有平日的休市日；週末本來就不開）。"""
    return dict(_load().get("closed") or {})


def known_year(year: int) -> bool:
    return str(year) in (_load().get("years") or [])


def is_trading_day(d: dt.date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in closed_days()


def holiday_name(d: dt.date) -> str | None:
    return closed_days().get(d.isoformat())


def next_trading_day(d: dt.date) -> dt.date:
    d += dt.timedelta(days=1)
    while not is_trading_day(d):
        d += dt.timedelta(days=1)
    return d


def prev_trading_day(d: dt.date) -> dt.date:
    d -= dt.timedelta(days=1)
    while not is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d


def add_trading_days(d: dt.date, n: int) -> dt.date:
    for _ in range(n):
        d = next_trading_day(d)
    return d


def next_trading_days(d: dt.date, n: int) -> list[dt.date]:
    out = []
    for _ in range(n):
        d = next_trading_day(d)
        out.append(d)
    return out


def settlement_day(year: int, month: int) -> dt.date:
    """台指期（TX）月結算日：每月第三個星期三，遇休市順延到下一個交易日。"""
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(2 - d.weekday()) % 7 + 14)
    return d if is_trading_day(d) else next_trading_day(d)


def parse_schedule(rows: list[list], year: int) -> tuple[dict[str, str], list[dict]]:
    """把證交所「市場開休市日期」的資料列轉成 {休市日: 名稱}。

    證交所的每一列是 [日期, 名稱, 說明]（舊格式是 [名稱, 日期, 星期, 說明]，兩種都吃）。
    名稱寫「開始交易」「最後交易」的是會開盤的日子，其他（放假、市場無交易僅辦理結算交割）都算休市。
    說明裡另外寫「2月2日及2月3日市場無交易」這種的，那幾天也算休市。
    回傳 (休市日, 解析過的每一列，給人檢查用)。"""
    import re

    closed: dict[str, str] = {}
    parsed: list[dict] = []
    for r in rows:
        cells = [re.sub(r"<[^>]+>", "", str(c)).strip() for c in r]
        if len(cells) < 2:
            continue
        di = next((i for i, c in enumerate(cells) if _parse_dates(c, year) and re.match(r"^\s*\d", c)), None)
        if di is None:
            continue
        date_s = cells[di]
        rest = [c for i, c in enumerate(cells) if i != di and not re.fullmatch(r"[一二三四五六日]", c)]
        name = rest[0] if rest else ""
        desc = " ".join(rest[1:])
        days = _parse_dates(date_s, year)
        trading = any(k in name for k in ("開始交易", "最後交易", "開市", "照常交易"))
        extra: list[dt.date] = []
        for sent in re.split(r"[。\n\r；;]", desc):
            if any(k in sent for k in ("無交易", "休市", "停止交易")):   # 「放假」的日子本來就各有一列
                for m, d in re.findall(r"(\d{1,2})月(\d{1,2})日", sent):
                    try:
                        extra.append(dt.date(year, int(m), int(d)))
                    except ValueError:
                        pass
        parsed.append({"name": name, "date": date_s, "days": [d.isoformat() for d in days],
                       "trading": trading, "also_closed": [d.isoformat() for d in extra], "desc": desc[:80]})
        for d in ([] if trading else days) + extra:
            if d.weekday() < 5:
                closed.setdefault(d.isoformat(), name if d in days else "市場無交易，僅辦理結算交割")
    return closed, parsed


def _parse_dates(s: str, year: int) -> list[dt.date]:
    """'116/01/01'、'2027/01/01'、'2027-01-01'、'1月1日'、'116/02/04～02/12' 都可以。"""
    import re

    s = s.replace("~", "～").replace("至", "～").replace("－", "～")
    parts = [p.strip() for p in s.split("～") if p.strip()]
    out: list[dt.date] = []
    y0 = year
    for p in parts:
        nums = [int(x) for x in re.findall(r"\d+", p)]
        if len(nums) >= 3:
            y, m, d = nums[0], nums[1], nums[2]
            if y < 1000:
                y += 1911
            y0 = y
        elif len(nums) == 2:
            y, m, d = y0, nums[0], nums[1]
        else:
            continue
        try:
            out.append(dt.date(y, m, d))
        except ValueError:
            continue
    if len(out) == 2 and out[1] > out[0]:
        a, b = out
        out = [a + dt.timedelta(days=i) for i in range((b - a).days + 1)]
    return out


if __name__ == "__main__":
    today = dt.date.today()
    print("今天開盤" if is_trading_day(today) else f"今天休市（{holiday_name(today) or '週末'}）")
    print("下一個交易日", next_trading_day(today))
    for k, v in sorted(closed_days().items()):
        print(k, v)
