"""第 12 輪附帶：證交所網站的替代來源。只讀官方 OpenAPI（開放資料授權）的目錄與 12/15～12/24 的值，
加上 FinMind 免費版的同期值，拿來和看板存過的數字比。不碰證交所一般網頁（使用條款第 6 條禁止自動下載）。
FinMind 金鑰只放標頭，不印出來。"""
import json, os, re, time
import requests

S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (research; dinsonaa dashboard)"
_T = os.environ.get("FINMIND_TOKEN", "")


def get(url, **kw):
    time.sleep(2)
    try:
        r = S.get(url, timeout=40, **kw)
        return r
    except Exception as e:
        print("ERR", url.split("?")[0], type(e).__name__)
        return None


def short(x, n=300):
    return json.dumps(x, ensure_ascii=False)[:n]


print("=== 證交所 OpenAPI 目錄 ===")
r = get("https://openapi.twse.com.tw/v1/swagger.json")
if r is not None and r.ok:
    j = r.json()
    print("info:", short(j.get("info"), 600))
    for p, v in j.get("paths", {}).items():
        print(" ", p, "|", list(v.values())[0].get("summary", ""))
print("=== 櫃買 OpenAPI 目錄 ===")
r = get("https://www.tpex.org.tw/openapi/swagger.json")
if r is not None and r.ok:
    j = r.json()
    print("info:", short(j.get("info"), 600))
    for p, v in j.get("paths", {}).items():
        print(" ", p, "|", list(v.values())[0].get("summary", ""))

print("=== 櫃買網站使用條款（只讀一次） ===")
for u in ("https://www.tpex.org.tw/zh-tw/gtsm_disclaimer.html", "https://www.tpex.org.tw/web/inc/gtsm_disclaimer.php?l=zh-tw"):
    r = get(u)
    if r is None or not r.ok:
        print(u, r.status_code if r is not None else "ERR")
        continue
    r.encoding = r.apparent_encoding or "utf-8"
    txt = re.sub(r"<[^>]+>", " ", r.text)
    txt = re.sub(r"\s+", " ", txt)
    for kw in ("自動", "爬蟲", "程式", "轉載", "重製", "開放", "授權"):
        for m in re.finditer(kw, txt):
            print(f"[{kw}]", txt[max(0, m.start() - 120): m.start() + 160])
    break

print("=== 證交所 OpenAPI 今日值 ===")
for p in ("exchangeReport/FMTQIK", "exchangeReport/MI_INDEX", "fund/BFI82U", "fund/T86", "exchangeReport/MI_MARGN",
          "exchangeReport/TWT93U", "holidaySchedule/holidaySchedule", "exchangeReport/STOCK_DAY_ALL",
          "exchangeReport/MI_5MINS_HIST", "indicesReport/MI_5MINS_HIST"):
    r = get(f"https://openapi.twse.com.tw/v1/{p}")
    if r is None:
        continue
    try:
        j = r.json()
        rows = j if isinstance(j, list) else [j]
        pick = [x for x in rows if isinstance(x, dict) and any(str(v).strip() in ("2330", "發行量加權股價指數", "融資(交易單位)", "外資及陸資(不含外資自營商)", "合計") for v in x.values())]
        print(p, r.status_code, "rows", len(rows), "first", short(rows[0] if rows else None, 250), "| pick", short(pick[:3], 600))
    except Exception:
        print(p, r.status_code, "not json", r.text[:100])

print("=== 櫃買 OpenAPI 今日值 ===")
for p in ("tpex_mainboard_daily_close_quotes", "tpex_3insti_daily_trading", "tpex_3insti_summary", "tpex_index",
          "tpex_mainborad_highlight", "tpex_mainboard_margin_balance"):
    r = get(f"https://www.tpex.org.tw/openapi/v1/{p}")
    if r is None:
        continue
    try:
        j = r.json()
        rows = j if isinstance(j, list) else [j]
        print(p, r.status_code, "rows", len(rows), "first", short(rows[0] if rows else None, 400))
    except Exception:
        print(p, r.status_code, "not json", r.text[:100])

print("=== FinMind 免費版 12/15～12/24 ===")
fm = "https://api.finmindtrade.com/api/v4/data"
H = {"Authorization": f"Bearer {_T}"} if _T else {}
for ds, extra in [("TaiwanStockPrice", {"data_id": "TAIEX"}),
                  ("TaiwanStockTotalInstitutionalInvestors", {}),
                  ("TaiwanStockTotalMarginPurchaseShortSale", {}),
                  ("TaiwanStockInstitutionalInvestorsBuySell", {"data_id": "2330"}),
                  ("TaiwanStockPrice", {"data_id": "2330"}),
                  ("TaiwanFuturesInstitutionalInvestors", {"data_id": "TX"}),
                  ("TaiwanStockTradingDate", {})]:
    r = get(fm, params={"dataset": ds, "start_date": "2026-12-15", "end_date": "2026-12-24", **extra}, headers=H)
    if r is None:
        continue
    j = r.json()
    d = j.get("data") or []
    print(ds, extra.get("data_id", ""), r.status_code, j.get("msg"), "rows", len(d))
    for x in d[-12:]:
        print("   ", short(x, 260))
