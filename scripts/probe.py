import requests, json
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
FM="https://api.finmindtrade.com/api/v4/data"
T={
 "fm_margin_total": (FM,{"dataset":"TaiwanStockTotalMarginPurchaseShortSale","start_date":"2026-12-15"}),
 "fm_pcr": (FM,{"dataset":"TaiwanOptionPutCallRatio","start_date":"2026-12-15"}),
 "fm_opt_daily": (FM,{"dataset":"TaiwanOptionDaily","data_id":"TXO","start_date":"2026-12-18"}),
 "fm_opt_inst": (FM,{"dataset":"TaiwanOptionInstitutionalInvestors","data_id":"TXO","start_date":"2026-12-17"}),
 "fm_fut_inst": (FM,{"dataset":"TaiwanFuturesInstitutionalInvestors","data_id":"TX","start_date":"2026-12-18"}),
 "fm_bond": (FM,{"dataset":"GovernmentBondsYield","data_id":"United States 10-Year","start_date":"2026-12-10"}),
 "fm_rate": (FM,{"dataset":"InterestRate","data_id":"FED","start_date":"2026-01-01"}),
 "fm_rev": (FM,{"dataset":"TaiwanStockMonthRevenue","data_id":"2330","start_date":"2026-09-01"}),
 "fm_sbl": (FM,{"dataset":"TaiwanDailyShortSaleBalances","data_id":"2330","start_date":"2026-12-17"}),
 "fm_cpi": (FM,{"dataset":"CPI","start_date":"2026-01-01"}),
 "twse_margin": ("https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN",{"date":"20261218","selectType":"MS","response":"json"}),
 "twse_sbl": ("https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U",{"date":"20261218","response":"json"}),
 "twse_news": ("https://openapi.twse.com.tw/v1/opendata/t187ap04_L",None),
 "tpex_index": ("https://www.tpex.org.tw/www/zh-tw/indexInfo/inx",{"date":"2026/12/18","response":"json"}),
 "tpex_insti": ("https://www.tpex.org.tw/www/zh-tw/insti/summary",{"date":"2026/12/18","type":"Daily","response":"json"}),
 "tpex_hist": ("https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingIndex",{"date":"2026/12/18","response":"json"}),
 "cnyes_q": ("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/GI:NDX:INDEX,GI:US10Y:BOND,BOND:US10Y:BOND,GI:TWO:INDEX,TWS:OTC01:INDEX",None),
 "cnyes_cal": ("https://api.cnyes.com/media/api/v1/financialCalendar",{"startAt":"1797800000","endAt":"1798400000"}),
 "fed_cal": ("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",None),
 "ndc_light": ("https://index.ndc.gov.tw/n/json/data/eco/indicators",None),
 "fred": ("https://fred.stlouisfed.org/graph/fredgraph.csv",{"id":"DGS10"}),
}
for k,(u,p) in T.items():
    try:
        r=requests.get(u,params=p,headers=UA,timeout=20); t=r.text
        print("=====",k,r.status_code,len(t)); print(t[:700].replace("\n"," "))
    except Exception as e: print("=====",k,"ERR",e)
