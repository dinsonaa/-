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

    pr = read("predict/latest.json")
    pw = ts(pr.get("updated_at"))
    if trading and dt.time(9, 20) <= t.time() <= dt.time(13, 30):
        add("盤中預測（predict/latest.json）", pw, pw and (t - pw) < dt.timedelta(minutes=20), "盤中每 5 分鐘更新")
    else:
        last_session = today if trading and t.time() > dt.time(13, 30) else cal.prev_trading_day(today)
        add("盤中預測（predict/latest.json）", pw, pw and pw.date() >= last_session, f"要有 {last_session} 收盤總結")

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
