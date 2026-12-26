"""資產負債表從哪一年開始有。只印日期和筆數。"""
import os, requests
T = os.environ.get("FINMIND_TOKEN", "")
H = {"Authorization": f"Bearer {T}"} if T else {}
for sid in ("2330", "2317", "1101"):
    r = requests.get("https://api.finmindtrade.com/api/v4/data", headers=H, timeout=60,
                     params={"dataset": "TaiwanStockBalanceSheet", "data_id": sid, "start_date": "2005-01-01", "end_date": "2014-12-31"})
    d = r.json().get("data") or []
    dates = sorted({x["date"] for x in d})
    has = sorted({x["date"] for x in d if x["type"] in ("TotalAssets",)})
    eq = sorted({x["date"] for x in d if x["type"] in ("EquityAttributableToOwnersOfParent", "Equity")})
    sh = sorted({x["date"] for x in d if x["type"] in ("OrdinaryShare",)})
    print(sid, r.status_code, "dates", dates[:3], "...", len(dates), "TotalAssets", has[:2], "Equity", eq[:2], "OrdinaryShare", sh[:2], flush=True)
