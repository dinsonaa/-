#!/usr/bin/env python3
"""補充資料：籌碼、櫃買、國際總經、經濟行事曆、月營收與重大訊息 → docs/data/extra.json

來源（都從 GitHub 的電腦直接讀得到，不花 token）：
  融資融券        證交所 MI_MARGN（當日晚間公布，所以晚報時常是前一天）
  借券賣出        證交所 TWT93U（全部上市股票加總）
  期貨三大法人    FinMind（轉載期交所）台指期 TX 多空未平倉
  選擇權          FinMind 台指選擇權 TXO：Put/Call 比、外資買權／賣權未平倉
  櫃買指數、法人  櫃買中心
  美國 10 年債    FinMind GovernmentBondsYield
  Fed 利率        FinMind InterestRate（FED）；FOMC 會議日期來自聯準會官網
  那斯達克 100    鉅亨網
  月營收          FinMind TaiwanStockMonthRevenue（重點個股＋今日 5 檔，盤後才更新）
  重大訊息        證交所 OpenAPI（公開資訊觀測站同一份資料）

抓不到、改用規則推估的：美國 CPI／非農（美國勞工統計局擋自動程式）、台灣出口（財政部）、
景氣燈號（國發會網站擋自動程式；FinMind 需付費）。這些只列「通常公布時間」，標明是推估。
FedWatch（CME）會擋自動程式，所以沒有。

任何一項失敗，那一項沿用上一次的資料。
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_data as fd  # noqa: E402
import tw_calendar as cal  # noqa: E402

DATA = fd.DATA
OUT = DATA / "extra.json"
NOW = fd.NOW
ERRORS: list[str] = []
TPEX_ERR: list[Exception] = []   # 櫃買指數或櫃買法人這次沒抓到的原因（排程守門員看要不要晚點重抓）


def tpex_missing(e: Exception) -> dict:
    """逾時或連線中斷（timeout，可以晚點再試）、被拒絕或限流（refused，不再試）、其他（other）。"""
    reason = "refused" if "www.tpex.org.tw" in fd.BLOCKED else ("timeout" if fd.transient(e) else "other")
    return {"reason": reason, "error": f"{type(e).__name__}: {e}"[:300], "at": NOW.isoformat(timespec="minutes")}
FM = "https://api.finmindtrade.com/api/v4/data"


def fail(section: str, e: Exception) -> None:
    ERRORS.append(f"{section}: {type(e).__name__}: {e}")
    fd.log(f"⚠ {section}: {e}")


def trade_days() -> list[dt.date]:
    return [dt.date.fromisoformat(r["date"]) for r in fd.read_csv("taiex.csv")]


def fm(dataset: str, **params) -> list[dict]:
    p = {"dataset": dataset, **{k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in params.items()}}
    if fd.FINMIND_TOKEN:
        p["token"] = fd.FINMIND_TOKEN
    j = fd.get_json(FM, p)
    if j.get("status") not in (200, "200"):
        raise RuntimeError(f"FinMind {dataset}: {j.get('msg')}")
    return j.get("data", [])


def yi(x) -> float | None:
    return None if x is None else round(x / 1e8, 2)


# ---------------------------------------------------------------- 籌碼
def margin(days: list[dt.date]) -> dict:
    for d in reversed(days[-3:]):
        j = fd.get_json("https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN",
                        {"date": d.strftime("%Y%m%d"), "selectType": "MS", "response": "json"}, pause=2)
        if j.get("stat") != "OK" or not j.get("tables"):
            continue
        rows = {r[0].strip(): r for r in j["tables"][0].get("data", [])}
        fin, sht, money = rows.get("融資(交易單位)"), rows.get("融券(交易單位)"), rows.get("融資金額(仟元)")
        if not fin or not sht:
            continue
        # 欄位：項目、買進、賣出、現金(券)償還、前日餘額、今日餘額
        fb, ft = fd.num(fin[4]), fd.num(fin[5])
        sb, st = fd.num(sht[4]), fd.num(sht[5])
        out = {"date": d.isoformat(), "margin_lots": ft, "margin_chg": ft - fb, "short_lots": st, "short_chg": st - sb,
               "short_margin_ratio": round(st / ft * 100, 2) if ft else None}
        if money:
            mb, mt = fd.num(money[4]), fd.num(money[5])
            out.update(margin_amount_yi=round(mt / 1e5, 1), margin_amount_chg_yi=round((mt - mb) / 1e5, 1))
        return out
    raise RuntimeError("最近 3 個交易日都還沒有融資融券資料")


def sbl(days: list[dt.date]) -> dict:
    for d in reversed(days[-3:]):
        j = fd.get_json("https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U",
                        {"date": d.strftime("%Y%m%d"), "response": "json"}, pause=2)
        if j.get("stat") != "OK" or not j.get("data"):
            continue
        f = [x.strip() for x in j["fields"]]
        i_sell = f.index("當日賣出")
        i_bal = f.index("當日餘額", i_sell)
        i_prev = i_sell - 1
        j["data"] = [r for r in j["data"] if r[0].strip() and "合計" not in r[1]]  # 去掉最後的合計列
        sold = sum(fd.num(r[i_sell]) or 0 for r in j["data"])
        bal = sum(fd.num(r[i_bal]) or 0 for r in j["data"])
        prev = sum(fd.num(r[i_prev]) or 0 for r in j["data"])
        top = sorted(j["data"], key=lambda r: fd.num(r[i_sell]) or 0, reverse=True)[:5]
        return {"date": d.isoformat(), "sold_lots": round(sold / 1000), "balance_lots": round(bal / 1000),
                "balance_chg_lots": round((bal - prev) / 1000),
                "top": [{"symbol": r[0].strip(), "name": r[1].strip(), "sold_lots": round((fd.num(r[i_sell]) or 0) / 1000)}
                        for r in top]}
    raise RuntimeError("最近 3 個交易日都還沒有借券賣出資料")


def futures_inst(day: dt.date) -> dict:
    rows = fm("TaiwanFuturesInstitutionalInvestors", data_id="TX", start_date=day - dt.timedelta(days=10))
    if not rows:
        raise RuntimeError("沒有期貨法人資料")
    last = max(r["date"] for r in rows)
    out = []
    for r in rows:
        if r["date"] != last:
            continue
        lo, so = int(r["long_open_interest_balance_volume"]), int(r["short_open_interest_balance_volume"])
        out.append({"who": r["institutional_investors"], "long_oi": lo, "short_oi": so, "net_oi": lo - so,
                    "net_deal": int(r["long_deal_volume"]) - int(r["short_deal_volume"])})
    order = {"外資": 0, "投信": 1, "自營商": 2}
    out.sort(key=lambda x: next((v for k, v in order.items() if k in x["who"]), 9))
    return {"date": last, "rows": out}


def options(day: dt.date) -> dict:
    out: dict = {}
    rows = fm("TaiwanOptionDaily", data_id="TXO", start_date=day, end_date=day)
    rows = [r for r in rows if r.get("trading_session") == "position"]
    if rows:
        cv = sum(r["volume"] for r in rows if r["call_put"] == "call")
        pv = sum(r["volume"] for r in rows if r["call_put"] == "put")
        co = sum(r["open_interest"] for r in rows if r["call_put"] == "call")
        po = sum(r["open_interest"] for r in rows if r["call_put"] == "put")
        out.update(date=day.isoformat(), pc_volume=round(pv / cv * 100, 1) if cv else None,
                   pc_oi=round(po / co * 100, 1) if co else None, call_oi=co, put_oi=po)
    inst = fm("TaiwanOptionInstitutionalInvestors", data_id="TXO", start_date=day - dt.timedelta(days=7))
    if inst:
        last = max(r["date"] for r in inst)
        for r in inst:
            if r["date"] == last and "外資" in r["institutional_investors"]:
                net = int(r["long_open_interest_balance_volume"]) - int(r["short_open_interest_balance_volume"])
                out["foreign_call_net" if r["call_put"] == "買權" else "foreign_put_net"] = net
        out["inst_date"] = last
    if not out:
        raise RuntimeError("沒有選擇權資料")
    return out


def tpex(day: dt.date) -> dict:
    j = fd.get_json("https://www.tpex.org.tw/www/zh-tw/indexInfo/inx",
                    {"date": f"{day.year}/{day.month:02d}/{day.day:02d}", "response": "json"})
    data = (j.get("tables") or [{}])[0].get("data") or []
    if not data:
        raise RuntimeError("櫃買指數沒有資料")
    last = data[-1]
    close, chg = fd.num(last[4]), fd.num(last[5])
    out = {"date": last[0].replace("/", "-"), "close": close, "chg": chg,
           "pct": round(chg / (close - chg) * 100, 2) if close and chg is not None else None}
    try:
        j = fd.get_json("https://www.tpex.org.tw/www/zh-tw/insti/summary",
                        {"date": f"{day.year}/{day.month:02d}/{day.day:02d}", "type": "Daily", "response": "json"})
        rows = {r[0].strip().replace("\u3000", ""): fd.num(r[3]) for r in (j.get("tables") or [{}])[0].get("data", [])}
        out.update(foreign_yi=yi(rows.get("外資及陸資合計")), trust_yi=yi(rows.get("投信")),
                   dealer_yi=yi(rows.get("自營商合計")), inst_date=day.isoformat())
    except Exception as e:  # noqa: BLE001
        fail("櫃買法人", e)
        TPEX_ERR.append(e)
    return out


# ---------------------------------------------------------------- 國際與總經
def macro() -> dict:
    out: dict = {}
    try:
        b = fm("GovernmentBondsYield", data_id="United States 10-Year", start_date=NOW.date() - dt.timedelta(days=14))
        if len(b) >= 2:
            out["us10y"] = {"date": b[-1]["date"], "value": b[-1]["value"],
                            "chg_bp": round((b[-1]["value"] - b[-2]["value"]) * 100)}
    except Exception as e:  # noqa: BLE001
        fail("美國 10 年債殖利率", e)
    try:
        r = fm("InterestRate", data_id="FED", start_date=NOW.date() - dt.timedelta(days=500))
        if r:
            out["fed"] = {"rate": r[-1]["interest_rate"], "since": r[-1]["date"],
                          "prev": r[-2]["interest_rate"] if len(r) > 1 else None}
    except Exception as e:  # noqa: BLE001
        fail("Fed 利率", e)
    try:
        q = fd.cnyes_quotes(["GI:NDX:INDEX"]).get("GI:NDX:INDEX")
        if q:
            out["ndx"] = {"price": round(q["price"], 2), "pct": q["pct"], "time": f"{q['time']:%m/%d %H:%M}"}
    except Exception as e:  # noqa: BLE001
        fail("那斯達克 100", e)
    return out


MONTHS = {m: i for i, m in enumerate(calendar.month_name) if m}


def fomc_dates() -> list[dt.date]:
    """聯準會官網的 FOMC 會議日（回傳每次會議的第二天，也就是公布利率決策那天，美東時間）。"""
    r = fd.requests.get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", headers=fd.UA, timeout=20)
    r.raise_for_status()
    html = r.text
    heads = [(m.start(), int(m.group(1))) for m in re.finditer(r"(\d{4}) FOMC Meetings", html)]
    out = []
    for m in re.finditer(r"fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<", html, re.S):
        year = next((y for pos, y in reversed(heads) if pos < m.start()), None)
        mon = m.group(1).strip().split("/")[-1]
        dd = re.findall(r"\d+", m.group(2))
        if year and mon in MONTHS and dd:
            try:
                out.append(dt.date(year, MONTHS[mon], int(dd[-1])))
            except ValueError:
                pass
    return sorted(set(out))


def first_friday(y: int, m: int) -> dt.date:
    d = dt.date(y, m, 1)
    return d + dt.timedelta(days=(4 - d.weekday()) % 7)


def econ_calendar() -> list[dict]:
    today = NOW.date()
    ev: list[dict] = []
    try:
        for d in fomc_dates():
            if today <= d <= today + dt.timedelta(days=60):
                ev.append({"date": (d + dt.timedelta(days=1)).isoformat(), "time": "凌晨 3:00 前後",
                           "event": "美國聯準會（FOMC）利率決策", "source": "聯準會官網", "estimated": False,
                           "why": "影響全球資金與科技股估值，公布後台指期夜盤常大幅波動"})
    except Exception as e:  # noqa: BLE001
        fail("FOMC 日期", e)
    for k in range(0, 3):
        y, m = (today.year + (today.month - 1 + k) // 12), (today.month - 1 + k) % 12 + 1
        nfp = first_friday(y, m)
        if nfp.day == 1 and m == 1:  # 元旦遇到第一個星期五時，通常延到下週五
            nfp += dt.timedelta(days=7)
        if today <= nfp <= today + dt.timedelta(days=60):
            ev.append({"date": nfp.isoformat(), "time": "晚上 9:30（夏令 8:30）", "event": "美國非農就業",
                       "source": "推估：通常是每月第一個星期五，以美國勞工統計局公布為準", "estimated": True,
                       "why": "就業強弱影響 Fed 降息或升息預期"})
        ev.append({"date": f"{y}-{m:02d}-10～15", "time": "晚上 9:30（夏令 8:30）", "event": "美國 CPI 通膨",
                   "source": "推估：通常在每月 10～15 日，以美國勞工統計局公布為準", "estimated": True,
                   "why": "通膨高 → 利率難降 → 科技股估值壓力"})
        ev.append({"date": f"{y}-{m:02d}-07～09", "time": "下午 4:00", "event": "台灣出口統計（上月）",
                   "source": "推估：財政部通常每月 7～9 日公布", "estimated": True,
                   "why": "電子與半導體出口景氣"})
        ev.append({"date": f"{y}-{m:02d}-27 前後", "time": "下午 4:00", "event": "台灣景氣燈號（上月）",
                   "source": "推估：國發會通常每月 27 日前後公布", "estimated": True,
                   "why": "景氣循環位置：藍燈低迷、紅燈過熱"})
    keep = []
    for e in ev:
        start = e["date"][:10]
        try:
            d = dt.date.fromisoformat(start)
        except ValueError:
            continue
        end = d.replace(day=min(int(re.findall(r"\d+", e["date"][8:])[-1]), 28)) if "～" in e["date"] else d
        if end >= today and d <= today + dt.timedelta(days=45):
            keep.append(e)
    keep.sort(key=lambda e: e["date"])
    return keep


# ---------------------------------------------------------------- 休市日與重要事件
HOLIDAYS = DATA / "holidays.json"


def update_holidays() -> None:
    """證交所「市場開休市日期」（今年＋明年）→ docs/data/holidays.json。抓不到的那一年沿用舊資料。"""
    try:
        old = json.loads(HOLIDAYS.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        old = {}
    closed = dict(old.get("closed") or {})
    years = set(old.get("years") or [])
    rows_out = dict(old.get("rows") or {})
    for y in (NOW.year, NOW.year + 1):
        try:
            j = fd.get_json("https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule",
                            {"date": f"{y}0101", "response": "json"}, pause=2.5)
            data = j.get("data") or []
            if str(j.get("stat", "")).upper() != "OK" or not data:
                raise RuntimeError(f"{y} 年還沒有資料：{j.get('stat')} {list(j)} {str(j)[:200]}")
            c, parsed = cal.parse_schedule(data, y)
            # 證交所這個查詢有時會回傳別年的表：只收真的是這一年的日期
            c = {k: v for k, v in c.items() if k.startswith(f"{y}-")}
            if not c:
                raise RuntimeError(f"{y} 年解析不到休市日：{data[:3]}")
            closed = {k: v for k, v in closed.items() if not k.startswith(f"{y}-")} | c
            years.add(str(y))
            rows_out[str(y)] = parsed
            fd.log(f"休市日 {y}：{len(c)} 天（平日）")
        except Exception as e:  # noqa: BLE001
            fail(f"休市日 {y}", e)
    if not years:
        return
    HOLIDAYS.write_text(json.dumps({"updated_at": NOW.isoformat(timespec="minutes"),
                                    "source": "證交所 市場開休市日期",
                                    "years": sorted(years), "closed": dict(sorted(closed.items())),
                                    "rows": rows_out}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    cal._cache = None


def build_events(calendar_rows: list[dict]) -> None:
    """近期重要事件 events.csv（早報、晚報會讀）＝ 你手寫的 events_manual.csv（只留還沒過的）
    ＋ 經濟行事曆 ＋ 台指期結算日 ＋ 休市日。過去的事件自動拿掉。欄位維持 date,event,why，另加 source。"""
    today = NOW.date()
    horizon = today + dt.timedelta(days=45)
    rows: list[dict] = []

    def first_date(s: str) -> dt.date | None:
        try:
            return dt.date.fromisoformat(str(s)[:10])
        except ValueError:
            return None

    def still_on(s: str) -> bool:
        d = first_date(s)
        if d is None:
            return True
        m = re.search(r"～(\d{1,2})", str(s))
        end = d.replace(day=int(m.group(1))) if m and int(m.group(1)) >= d.day else d
        return end >= today

    for r in fd.read_csv("events_manual.csv"):
        if r.get("date") and still_on(r["date"]):
            rows.append({"date": r["date"], "event": r.get("event", ""), "why": r.get("why", ""), "source": "人工"})
    for e in calendar_rows or []:
        if still_on(e["date"]):
            rows.append({"date": e["date"], "event": e["event"] + ("（推估）" if e.get("estimated") else ""),
                         "why": e.get("why", ""), "source": e.get("source", "")})
    for k in range(3):
        y, m = today.year + (today.month - 1 + k) // 12, (today.month - 1 + k) % 12 + 1
        d = cal.settlement_day(y, m)
        if today <= d <= horizon:
            rows.append({"date": d.isoformat(), "event": f"台指期 {m} 月合約結算",
                         "why": "結算前後大戶調整部位，指數波動常變大", "source": "規則：每月第三個星期三，遇休市順延"})
    for d, name in cal.closed_days().items():
        dd = dt.date.fromisoformat(d)
        if today <= dd <= horizon:
            rows.append({"date": d, "event": f"台股休市（{name}）", "why": "當天不開盤，前一個交易日留意持股過節風險",
                         "source": "證交所市場開休市日期"})
    rows.sort(key=lambda r: (first_date(r["date"]) or dt.date.max, r["event"]))
    if rows:
        fd.write_csv("events.csv", ["date", "event", "why", "source"], rows)


def recs_meta() -> None:
    """推薦清單（人工）最後一次修改的日期：內容一變就記下今天。看板用它顯示「幾月幾日整理」。"""
    import hashlib

    p, mp = DATA / "recs.csv", DATA / "recs_meta.json"
    if not p.exists():
        return
    h = hashlib.sha1(p.read_bytes()).hexdigest()
    try:
        m = json.loads(mp.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        m = {}
    if m.get("sha1") != h:
        m = {"sha1": h, "updated": NOW.date().isoformat()}
        mp.write_text(json.dumps(m, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- 個股基本面
def watch_symbols() -> list[tuple[str, str]]:
    syms = [(r["symbol"], r["name"]) for r in fd.read_csv("stocks.csv")]
    try:
        p = json.loads((DATA / "picks.json").read_text(encoding="utf-8"))
        syms += [(x["symbol"], x["name"]) for x in p.get("picks", [])]
    except Exception:  # noqa: BLE001
        pass
    seen, out = set(), []
    for s, n in syms:
        if s not in seen and re.fullmatch(r"[1-9]\d{3}", s):
            seen.add(s)
            out.append((s, n))
    return out


def revenues(old: list[dict]) -> list[dict]:
    old_by = {r["symbol"]: r for r in old}
    out = []
    for sym, name in watch_symbols():
        try:
            rows = fm("TaiwanStockMonthRevenue", data_id=sym, start_date=NOW.date() - dt.timedelta(days=430))
            if not rows:
                continue
            by = {(r["revenue_year"], r["revenue_month"]): r["revenue"] for r in rows}
            last = rows[-1]
            y, m, rev = last["revenue_year"], last["revenue_month"], last["revenue"]
            prev = by.get((y, m - 1) if m > 1 else (y - 1, 12))
            ly = by.get((y - 1, m))
            out.append({"symbol": sym, "name": name, "month": f"{y}-{m:02d}", "revenue_yi": round(rev / 1e8, 1),
                        "mom": round((rev / prev - 1) * 100, 1) if prev else None,
                        "yoy": round((rev / ly - 1) * 100, 1) if ly else None,
                        "published": last.get("create_time")})
        except Exception as e:  # noqa: BLE001
            fail(f"月營收 {sym}", e)
            if sym in old_by:
                out.append(old_by[sym])
    return out


def material_news() -> dict:
    rows = fd.get_json("https://openapi.twse.com.tw/v1/opendata/t187ap04_L")
    watch = dict(watch_symbols())
    items = []
    for r in rows:
        r = {k.strip(): v for k, v in r.items()}
        try:
            d = fd.roc_date(str(r.get("發言日期", "")))
        except Exception:  # noqa: BLE001
            continue
        items.append({"date": d.isoformat(), "symbol": str(r.get("公司代號", "")).strip(),
                      "name": str(r.get("公司名稱", "")).strip(), "title": str(r.get("主旨", "")).strip()[:120],
                      "watch": str(r.get("公司代號", "")).strip() in watch})
    items.sort(key=lambda x: (not x["watch"], x["date"]), reverse=False)
    mine = [x for x in items if x["watch"]]
    return {"count": len(items), "watch": mine[:20],
            "latest": sorted(items, key=lambda x: x["date"], reverse=True)[:15]}


# ---------------------------------------------------------------- 主程式
def main() -> int:
    old = {}
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            old = {}
    update_holidays()
    days = trade_days()
    if not days:
        fd.log("沒有 taiex.csv，略過補充資料")
        return 0
    day = days[-1]
    out = {"generated_at": NOW.isoformat(timespec="minutes"), "trade_date": day.isoformat()}

    def run(key, fn, *a):
        try:
            out[key] = fn(*a)
        except Exception as e:  # noqa: BLE001
            fail(key, e)
            if key == "tpex":
                TPEX_ERR.append(e)
            if key in old:
                out[key] = old[key]

    run("margin", margin, days)
    run("sbl", sbl, days)
    run("futures_inst", futures_inst, day)
    run("options", options, day)
    run("tpex", tpex, day)
    if TPEX_ERR:
        # 櫃買指數或櫃買法人缺：排程守門員看 reason，逾時就晚點只重抓補充資料（不重算今日 5 檔）
        out["tpex_missing"] = tpex_missing(TPEX_ERR[-1])
    run("macro", macro)
    run("calendar", econ_calendar)
    run("news", material_news)
    # 月營收一天抓一次就夠（盤後時段），其他時候沿用
    if NOW.hour >= 14 or "revenue" not in old:
        run("revenue", revenues, old.get("revenue", []))
    else:
        out["revenue"] = old.get("revenue", [])
    try:
        build_events(out.get("calendar") or [])
    except Exception as e:  # noqa: BLE001
        fail("近期重要事件", e)
    try:
        recs_meta()
    except Exception as e:  # noqa: BLE001
        fail("推薦清單日期", e)
    out["errors"] = ERRORS
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    fd.log(f"寫入 extra.json，{len(ERRORS)} 個錯誤")
    return 0


if __name__ == "__main__":
    sys.exit(main())
