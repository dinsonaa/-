"""只印狀態碼和訊息，看免費版能不能拿財報資料。不印金鑰或帳號資料。"""
import os, requests
T = os.environ.get("FINMIND_TOKEN", "")
H = {"Authorization": f"Bearer {T}"} if T else {}
for ds, start in [("TaiwanStockPrice", "2026-12-20"), ("TaiwanStockFinancialStatements", "2025-01-01"),
                  ("TaiwanStockBalanceSheet", "2026-01-01")]:
    r = requests.get("https://api.finmindtrade.com/api/v4/data", headers=H,
                     params={"dataset": ds, "data_id": "2330", "start_date": start}, timeout=60)
    try:
        j = r.json(); msg = str(j.get("msg"))[:200]; n = len(j.get("data") or [])
    except Exception:
        msg, n = r.text[:200], 0
    print(ds, r.status_code, msg, "rows", n, flush=True)
