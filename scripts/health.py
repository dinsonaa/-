#!/usr/bin/env python3
"""資料健康檢查：每份資料多久沒更新、是不是該更新了卻沒更新 → docs/data/health.json

很多步驟設成「失敗也繼續」（停利停損回測、量化報告、開盤前檢查），壞了只會悄悄沿用舊資料。
這支程式不抓任何網路資料，只看各檔案裡的時間，和交易日曆比對「現在應該要有哪一天的資料」。
排程守門員（scheduler.py）每次跑完都會執行它：早上 08:4x、下午收盤更新後、18:50 晚報前檢查。
看板最上方和早報、晚報都可以讀 health.json。

用法：python scripts/health.py（印出結果並寫檔）
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tw_calendar as cal  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "docs" / "data"
TPE = dt.timezone(dt.timedelta(hours=8))


def now() -> dt.datetime:
    return dt.datetime.now(TPE)


def read(name: str) -> dict:
    try:
        return json.loads((DATA / name).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def ts(x) -> dt.datetime | None:
    if not x:
        return None
    try:
        t = dt.datetime.fromisoformat(str(x))
        return t if t.tzinfo else t.replace(tzinfo=TPE)
    except ValueError:
        return None


def expected_trade_date(t: dt.datetime) -> dt.date:
    """現在應該要有哪一個交易日的收盤：交易日 16:00 後是今天，否則是前一個交易日。"""
    d = t.date()
    if cal.is_trading_day(d) and t.time() >= dt.time(16, 0):
        return d
    return cal.prev_trading_day(d)


def read_csv(name: str) -> list[dict]:
    import csv
    try:
        with open(DATA / name, encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except Exception:  # noqa: BLE001
        return []


def md_date(text: str, t: dt.datetime) -> dt.date | None:
    """備註裡第一個「M/D」→ 日期（年份取離 t 最近的那一年）。"""
    import re
    m = re.search(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])", text or "")
    if not m:
        return None
    try:
        d = dt.date(t.year, int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None
    return d.replace(year=t.year - 1) if d > t.date() + dt.timedelta(days=7) else d


def iso(x) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None


def us_date(note: str, t: dt.datetime) -> dt.date | None:
    """market.csv 美股備註的美股日期：「12/28 美股收盤」是紐約日期；「美股盤中（台北 12/25 03:15…」換算成紐約日期。"""
    import re
    m = re.search(r"台北 (\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2})", note or "")
    if m:
        import us_calendar as usc
        d = md_date(f"{m.group(1)}/{m.group(2)}", t)
        if d is None:
            return None
        tp = dt.datetime(d.year, d.month, d.day, int(m.group(3)), int(m.group(4)), tzinfo=TPE)
        return tp.astimezone(usc.ET).date()
    return md_date(note, t)


def date_items(t: dt.datetime, exp: dt.date, main_ok: bool = True, td: dt.date | None = None,
               inst_pending: bool = False) -> list[tuple]:
    """各份資料自己寫的日期，和「現在應該要有哪一天」比（只看日期欄位，不看檔案時間）。
    每項各有自己的公布時間：融資融券、借券 21:00 後才有當天；台銀匯率隔天早上才有；美股看最近一次收盤。
    main_ok=False（整份收盤資料都還沒更新，上面那項已經標出來）時，跟著收盤更新的幾項就不重複列。
    td＝status.json 的交易日：盤後更新已經跑完（td 是今天）就算還不到 16:00，跟著它一起更新的幾項也要有今天的；
    inst_pending＝三大法人還沒公布（排程 10 分鐘重試中，上面 status 那項已經列出），這時三大法人那幾列先不要求今天。
    回傳 (名稱, 對不對, 要有什麼, 說明)。"""
    import us_calendar as usc
    out = []

    def one(name, got, want, what):
        bad = [f"{k} 停在 {md(v) if v else '沒有日期'}" for k, v in got if not v or (want and v < want)]
        days = sorted({v for _, v in got if v})
        actual = (f"都到 {md(days[0])}" if len(days) == 1 else
                  "、".join(f"{k} {md(v)}" for k, v in got if v)) if days else "沒有日期"
        out.append((name, not bad, f"{what}要有 {md(want)}", "；".join(bad) or actual))

    exp2 = td if td and exp < td <= t.date() else exp
    inst = ("外資現貨買賣超", "投信買賣超", "自營商買賣超")

    tx = read_csv("taiex.csv")
    fo = read_csv("fut_oi.csv")
    mk = {r["metric"]: r for r in read_csv("market.csv")}
    got = [("加權指數日線", iso(tx[-1]["date"]) if tx else None), ("外資台指期未平倉", iso(fo[-1]["date"]) if fo else None)]
    for k in inst + ("外資台指期淨空單",):
        if k in mk:
            got.append((k, md_date(mk[k]["note"], t)))
    if main_ok:
        if inst_pending and exp2 > exp:
            one("收盤、期貨未平倉的日期（taiex、fut_oi、market.csv）", [x for x in got if x[0] not in inst], exp2, "")
            one("三大法人的日期（market.csv，還在等公布）", [x for x in got if x[0] in inst], exp, "")
        else:
            one("收盤、三大法人、期貨未平倉的日期（taiex、fut_oi、market.csv）", got, exp2, "")

    us_exp = usc.last_closed_session(t)
    got = [(k, us_date(mk[k]["note"], t)) for k in ("費城半導體指數", "輝達 NVDA", "台積電 ADR", "美光 MU") if k in mk]
    if got:
        one("美股報價的日期（market.csv）", got, us_exp, "美股最近一次收盤")

    # 台銀匯率：FinMind 隔天早上才有前一天的（12/17～12/29 每天盤後 15:37 都還是前一天）
    fx_exp = cal.prev_trading_day(t.date()) if t.time() >= dt.time(8, 30) else cal.prev_trading_day(cal.prev_trading_day(t.date()))
    sig = {r["signal"]: r for r in read_csv("signals.csv")}
    if "新台幣止貶" in sig:
        r = sig["新台幣止貶"]
        d = md_date(r["current"], t)
        out.append(("台幣匯率訊號（signals.csv）", bool(d and d >= fx_exp) and not (d < exp and r["status"] in ("已達成", "未達成")),
                    f"要有 {md(fx_exp)} 的台銀匯率；不是 {md(exp)} 的匯率就不判斷達成",
                    f"匯率 {md(d) if d else '沒有日期'}，狀態「{r['status']}」"))

    ex = read("extra.json")
    # 融資融券、借券 21:00 後才公布，隔天 08:23 那次更新才抓得到 → 當天晚上都還是前一個交易日，不算過期
    margin_exp = exp if t.date() > exp else cal.prev_trading_day(exp)
    got = [(k, iso((ex.get(k) or {}).get("date"))) for k in ("futures_inst", "options", "tpex") if ex.get(k)]
    if ex.get("tpex"):   # 櫃買指數抓到但櫃買法人沒抓到時，法人日期會停在前一天
        got.append(("櫃買法人", iso(ex["tpex"].get("inst_date"))))
    if got and main_ok:
        one("期貨法人、選擇權、櫃買法人的日期（extra.json）", got, exp2, "")
    got = [(k, iso((ex.get(k) or {}).get("date"))) for k in ("margin", "sbl") if ex.get(k)]
    if got:
        one("融資融券、借券的日期（extra.json）", got, margin_exp, "晚上 9 點後公布，")

    pk = read("picks.json")
    if pk and main_ok:
        one("今日 5 檔依據的收盤（picks.json）", [("今日 5 檔", iso(pk.get("based_on")))], exp2, "")
    hd = read("holdings.json")
    got = [(x.get("symbol"), iso((x.get("tech") or {}).get("date"))) for x in hd.get("holdings") or []]
    if got and main_ok:
        one("持股收盤的日期（holdings.json）", got, exp, "每檔")
    mark_exp = t.date() if cal.is_trading_day(t.date()) and t.time() >= dt.time(18, 0) else cal.prev_trading_day(t.date())
    got = [(n, iso(read(f).get("last_mark"))) for n, f in (("月營收 5 檔", "paper/revenue/summary.json"),
                                                         ("月營收 前 40 名續抱", "paper/revenue/summary_keep40.json"))
           if read(f).get("last_mark")]   # 還沒有第一次成交（沒有 last_mark）就不檢查
    if got:
        one("月營收模擬的估值日期（paper/revenue）", got, mark_exp, "17:50 更新，")
    # 月營收修正紀錄（revenue_log.py，12/29 起和模擬交易一起跑，失敗不會讓模擬交易失敗，所以在這裡檢查）
    lm = iso(read("paper/revenue/summary.json").get("last_mark"))
    if lm and lm >= dt.date(2026, 12, 29):
        rc = read("paper/revenue/revenue_check.json")
        g = ts(rc.get("generated_at"))
        one("月營收修正紀錄（paper/revenue/revenue_check.json）", [("修正紀錄", g.date() if g else None)],
            min(mark_exp, lm), "17:50、21:30 模擬交易後寫，")
    return out


def md(d: dt.date) -> str:
    return f"{d.month}/{d.day}"


def check(t: dt.datetime | None = None) -> dict:
    t = t or now()
    today = t.date()
    trading = cal.is_trading_day(today)
    items: list[dict] = []

    def add(name, when, ok, need, note=""):
        age = round((t - when).total_seconds() / 3600, 1) if when else None
        items.append({"name": name, "updated_at": when.isoformat(timespec="minutes") if when else None,
                      "age_hours": age, "ok": bool(ok), "need": need, "note": note})

    st = read("status.json")
    exp = expected_trade_date(t)
    td = st.get("trade_date")
    add("大盤、個股、當沖候選（status.json）", ts(st.get("updated_at")), td and td >= exp.isoformat(),
        f"要有 {exp} 收盤", f"目前是 {td} 收盤" + (f"；{len(st.get('errors') or [])} 項沒抓到" if st.get("errors") else ""))

    om = st.get("otc_missing") or {}
    otc_err = [e for e in st.get("errors") or [] if e.startswith("上櫃行情")]
    add("上櫃行情（status.json）", ts(st.get("updated_at")), not om and not otc_err, "上櫃股票的收盤行情要抓到",
        ("上櫃行情這次沒抓到，當沖候選和今日 5 檔只從上市股票挑"
         + ("（原因：櫃買中心逾時，排程會再試）" if om.get("reason") == "timeout" else
            "（原因：櫃買中心拒絕或限流，這次不再試）" if om.get("reason") == "refused" else ""))
        if (om or otc_err) else "有抓到")

    cc = st.get("crosscheck")
    if cc is not None:
        bad_cc = [x for x in cc if x.get("ok") is False]
        add("兩個來源互相核對（status.json）", ts(st.get("updated_at")), not bad_cc, "同一個數字兩個來源要一致",
            "；".join(f"{x['name']}：{x['a_source']} {x['a']}、{x['b_source']} {x['b']}" for x in bad_cc)
            or f"{sum(x.get('ok') is True for x in cc)} 項對得上，{sum(x.get('ok') is None for x in cc)} 項其中一邊還沒有資料")

    inst_pending = any(e.startswith("三大法人") for e in st.get("errors") or [])
    for name, ok, need, note in date_items(t, exp, bool(td and td >= exp.isoformat()), iso(td) if td else None,
                                           inst_pending):
        add(name, ts(st.get("updated_at")), ok, need, note)

    morning_done = trading and t.time() >= dt.time(8, 50)
    last_open = today if morning_done else cal.prev_trading_day(today)
    for name, file, key in (("開盤前檢查表（preopen.json）", "preopen.json", "generated_at"),
                            ("今日 5 檔停利停損回測（backtest.json）", "backtest.json", "generated_at")):
        w = ts(read(file).get(key))
        add(name, w, w and w.date() >= last_open, f"要有 {last_open} 開盤前的")

    rep, rs = ts(read("report/latest.json").get("generated_at")), ts(read("research.json").get("generated_at"))
    stt = ts(st.get("updated_at"))
    add("每日量化報告（report/latest.json）", rep, rep and stt and rep >= stt - dt.timedelta(hours=1), "要在最新資料更新之後產生")
    add("今日 5 檔研究報告（research.json）", rs, rs and stt and rs >= stt - dt.timedelta(hours=1), "要在最新資料更新之後產生")

    # 買賣價差每天 13:25 收盤後寫一次（盤中預測 2027-01-01 停掉，predict/latest.json 不再更新，不檢查）
    last_session = today if trading and t.time() > dt.time(13, 45) else cal.prev_trading_day(today)
    got = [(f, max((iso(r.get("date")) or dt.date.min for r in read_csv(f"predict/{f}")), default=None))
           for f in ("spreads.csv", "cost_spreads.csv")]
    add("買賣價差紀錄（predict/spreads.csv、cost_spreads.csv）",
        dt.datetime.combine(min(d for _, d in got), dt.time(13, 25), TPE) if all(d for _, d in got) else None,
        all(d and d >= last_session for _, d in got),
        f"要有 {last_session} 的取樣", "、".join(f"{f} 到 {md(d) if d else '沒有日期'}" for f, d in got))

    tr = ts(read("track/latest.json").get("generated_at"))
    add("固定五檔預測（track/latest.json）", tr, tr and tr.date() >= cal.prev_trading_day(today), "每個交易日更新")
    ex = ts(read("extra.json").get("generated_at"))
    add("籌碼補充、行事曆（extra.json）", ex, ex and stt and ex >= stt - dt.timedelta(hours=1), "和資料更新一起")
    if (DATA / "validation.json").exists():
        va = ts(read("validation.json").get("generated_at"))
        add("規則驗證（validation.json）", va, va and (t - va) < dt.timedelta(days=9), "每週六更新")
    if (DATA / "holdings.json").exists():
        hd = read("holdings.json")
        hw = ts(hd.get("generated_at"))
        errs = [f"{x.get('symbol')}：{'；'.join(x['errors'])}" for x in hd.get("holdings") or [] if x.get("errors")]
        add("我的持股（holdings.json）", hw, hw and stt and hw >= stt - dt.timedelta(hours=1) and not errs, "和資料更新一起",
            "；".join(errs))
    ho = read("holidays.json")
    add("休市日曆（holidays.json）", ts(ho.get("updated_at")), str(today.year) in (ho.get("years") or []),
        f"要有 {today.year} 年的休市日")
    if (DATA / "paper" / "replay.json").exists():
        rp = read("paper/replay.json")
        mm = rp.get("mismatches") or []
        add("模擬交易對回測（paper/replay.json）", ts(rp.get("generated_at")), not mm and not rp.get("errors"),
            "模擬每天的部位、損益要和回測一樣",
            "；".join(f"{x['date']} {x['label']}：{x['note']}" for x in mm[:5]) or "；".join(rp.get("errors") or [])
            or f"{rp.get('matched', 0)} 筆對得上，{rp.get('waiting', 0)} 筆等資料")

    bad = [x for x in items if not x["ok"]]
    return {"generated_at": t.isoformat(timespec="minutes"), "ok": not bad, "bad": len(bad),
            "summary": "全部資料都是最新的" if not bad else "這些資料沒有照時間更新或數字對不上：" + "、".join(x["name"].split("（")[0] for x in bad),
            "items": items}


def main() -> int:
    h = check()
    (DATA / "health.json").write_text(json.dumps(h, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(h["summary"])
    for x in h["items"]:
        print(f"  {'✓' if x['ok'] else '✗'} {x['name']}：{x['updated_at']}（{x['need']}）{x['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
