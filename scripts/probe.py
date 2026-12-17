import requests, json
UA={"User-Agent":"Mozilla/5.0"}
tests = {
 "cnyes_quote": "https://ws.api.cnyes.com/ws/api/v1/quote/quotes/USS:NVDA:STOCK,GI:SOX:INDEX,FX:USDTWD:FOREX,USS:TSM:STOCK,TWF:TXF:FUTURES",
 "cnyes_hist_sox": "https://ws.api.cnyes.com/ws/api/v1/charting/history?resolution=D&symbol=GI:SOX:INDEX&quote=1",
 "finmind_us": "https://api.finmindtrade.com/api/v4/data?dataset=USStockPrice&data_id=NVDA&start_date=2026-12-10",
 "finmind_sox": "https://api.finmindtrade.com/api/v4/data?dataset=USStockPrice&data_id=^SOX&start_date=2026-12-10",
 "finmind_fx": "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanExchangeRate&data_id=USD&start_date=2026-12-10",
 "finmind_tw": "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=3105&start_date=2026-12-14",
 "tpex_alt": "https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date=2026%2F12%2F16&type=EW&response=json",
 "twse_all": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
 "cnyes_tx": "https://ws.api.cnyes.com/ws/api/v1/charting/history?resolution=1&symbol=TWF:TXF:FUTURES&quote=1",
}
for k,u in tests.items():
    try:
        r=requests.get(u,headers=UA,timeout=15); t=r.text
        print("=====",k,r.status_code,len(t)); print(t[:1500] if k!="twse_all" else t[:400])
    except Exception as e: print("=====",k,"ERR",e)
