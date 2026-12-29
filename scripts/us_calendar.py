#!/usr/bin/env python3
"""美股（紐約證交所）交易日曆：休市日、提早收盤日、最近一次已收盤的交易日。

日期照 NYSE 官方公告（2025-12-23 公布 2026～2028、2026-12-22 公布 2027～2029）：
https://www.businesswire.com/news/home/20251223981478/en/
2028 年以後還沒放進來的年份只把週末當休市。只用標準函式庫。
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CLOSED = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
    "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
    "2027-09-06", "2027-11-25", "2027-12-24",
}
EARLY = {"2026-11-27", "2026-12-24", "2027-11-26"}   # 13:00 收盤


def is_session(d: dt.date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in CLOSED


def close_time(d: dt.date) -> dt.time:
    return dt.time(13, 0) if d.isoformat() in EARLY else dt.time(16, 0)


def last_closed_session(t: dt.datetime) -> dt.date:
    """t 這個時間點，最近一個已經收盤的美股交易日（紐約日期）。"""
    et = t.astimezone(ET)
    d = et.date()
    if not (is_session(d) and et.time() >= close_time(d)):
        d -= dt.timedelta(days=1)
        while not is_session(d):
            d -= dt.timedelta(days=1)
    return d


def is_open(t: dt.datetime) -> bool:
    et = t.astimezone(ET)
    return is_session(et.date()) and dt.time(9, 30) <= et.time() < close_time(et.date())
