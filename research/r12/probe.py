"""第 12 輪：先試哪些免費全市場資料在 GitHub 機器上抓得到、抓一次要多久。
FinMind 金鑰只放在請求標頭，不寫進網址、不印出來（公開 repo 的執行紀錄任何人都看得到）。"""
import os, time, json, requests

S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0"
_TOK = os.environ.get("FINMIND_TOKEN", "")
FM_H = {"Authorization": f"Bearer {_TOK}"} if _TOK else {}


def t(name, url, params=None, show=None):
    t0 = time.time()
    try:
        r = S.get(url, params=params, timeout=40, headers=FM_H if "finmind" in url else None)
        dt = time.time() - t0
        info = f"status {r.status_code} bytes {len(r.text)} {dt:.1f}s"
        try:
            j = r.json()
            if isinstance(j, dict) and show:
                info += " | " + show(j)
            elif isinstance(j, list):
                info += f" list n {len(j)}"
        except Exception:
            info += " (not json) " + r.text[:120].replace("\n", " ")
        print(name, "->", info, flush=True)
    except Exception as e:
        print(name, "-> ERROR", type(e).__name__, flush=True)
    time.sleep(3)


def tbls(j):
    out = [f"stat {j.get('stat')}"]
    for tb in j.get("tables", []) or []:
        out.append(f"{str(tb.get('title',''))[:30]}:{len(tb.get('data') or [])} fields {tb.get('fields', [])[:6]}")
    if isinstance(j.get("data"), list):
        out.append("data rows %d fields %s" % (len(j["data"]), j.get("fields", [])[:8]))
    return " ; ".join(out)[:900]


tw = "https://www.twse.com.tw/rwd/zh"
for d in ("20100104", "20150105", "20240105"):
    t(f"MI_INDEX {d}", f"{tw}/afterTrading/MI_INDEX", {"date": d, "type": "ALLBUT0999", "response": "json"}, tbls)
    t(f"T86 {d}", f"{tw}/fund/T86", {"date": d, "selectType": "ALLBUT0999", "response": "json"}, tbls)
    t(f"MI_MARGN {d}", f"{tw}/marginTrading/MI_MARGN", {"date": d, "selectType": "ALL", "response": "json"}, tbls)
t("TWT49U 2015", f"{tw}/exRight/TWT49U", {"startDate": "20150101", "endDate": "20151231", "response": "json"}, tbls)
t("TWT49U 2015 old path", "https://www.twse.com.tw/exchangeReport/TWT49U",
  {"strDate": "20150101", "endDate": "20151231", "response": "json"}, tbls)
t("MOPS t21sc03 104/1 sii", "https://mopsov.twse.com.tw/nas/t21/sii/t21sc03_104_1_0.html")
t("MOPS t21sc03 113/1 sii", "https://mopsov.twse.com.tw/nas/t21/sii/t21sc03_113_1_0.html")
t("TPEx otc 2015/01/05", "https://www.tpex.org.tw/www/zh-tw/afterTrading/otc",
  {"date": "2015/01/05", "type": "EW", "response": "json"}, tbls)

fm = "https://api.finmindtrade.com/api/v4/data"


def fmshow(j):
    d = j.get("data") or []
    return f"msg {j.get('msg')} n {len(d)} ids {len({x.get('stock_id') for x in d})} cols {list(d[0].keys())[:10] if d else ''}"


for ds, p in [("TaiwanStockPrice", {"start_date": "2015-01-05", "end_date": "2015-01-05"}),
              ("TaiwanStockInfo", {}),
              ("TaiwanStockDelisting", {}),
              ("TaiwanStockMonthRevenue", {"start_date": "2015-02-01", "end_date": "2015-02-28"}),
              ("TaiwanStockInstitutionalInvestorsBuySell", {"start_date": "2015-01-05", "end_date": "2015-01-05"}),
              ("TaiwanStockPrice", {"data_id": "2330", "start_date": "2005-01-01", "end_date": "2026-12-24"}),
              ("TaiwanStockDividendResult", {"data_id": "2330", "start_date": "2005-01-01"})]:
    t(f"FinMind {ds} {p.get('data_id', 'all')}", fm, {"dataset": ds, **p}, fmshow)
