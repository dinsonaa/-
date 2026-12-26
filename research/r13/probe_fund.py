"""只印狀態碼、項目名稱和幾個數字，檢查財報欄位。不印金鑰或帳號資料。"""
import os, requests
T = os.environ.get("FINMIND_TOKEN", "")
H = {"Authorization": f"Bearer {T}"} if T else {}


def get(ds, sid, start, end):
    r = requests.get("https://api.finmindtrade.com/api/v4/data", headers=H,
                     params={"dataset": ds, "data_id": sid, "start_date": start, "end_date": end}, timeout=60)
    return r.status_code, (r.json().get("data") or []) if r.status_code == 200 else []


for sid in ("2330", "8462"):
    for y in ("2010", "2024"):
        code, inc = get("TaiwanStockFinancialStatements", sid, f"{y}-01-01", f"{y}-12-31")
        print(sid, y, "income", code, "types:", sorted({x["type"] for x in inc}), flush=True)
        for x in inc:
            if x["type"] in ("Revenue", "GrossProfit", "OperatingIncome", "IncomeAfterTaxes"):
                print("  ", x["date"], x["type"], x["value"], flush=True)
        code, bal = get("TaiwanStockBalanceSheet", sid, f"{y}-01-01", f"{y}-12-31")
        print(sid, y, "balance", code, "types:", sorted({x["type"] for x in bal if not x["type"].endswith("_per")}), flush=True)
        for x in bal:
            if x["type"] in ("TotalAssets", "Liabilities", "TotalLiabilities", "Equity", "EquityAttributableToOwnersOfParent",
                             "TotalEquity", "CashAndCashEquivalents", "OrdinaryShare", "CapitalStock") and x["date"].endswith("12-31"):
                print("  ", x["date"], x["type"], x["value"], flush=True)
