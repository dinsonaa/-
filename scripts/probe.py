import requests, json, re
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36","Accept-Language":"en-US,en;q=0.9","Accept":"text/html,application/json"}
FM="https://api.finmindtrade.com/api/v4/data"
r=requests.get(FM,params={"dataset":"x"},headers=UA,timeout=20)
try: print("ENUM", re.findall(r"'([A-Za-z]+)'", r.json()["detail"][0]["msg"]))
except Exception as e: print("enum err",e, r.text[:300])
T={
 "fm_bi": (FM,{"dataset":"TaiwanBusinessIndicator","start_date":"2026-06-01"}),
 "fm_fg": (FM,{"dataset":"CnnFearGreedIndex","start_date":"2026-12-10"}),
 "fm_ndx": (FM,{"dataset":"USStockPrice","data_id":"^NDX","start_date":"2026-12-14"}),
 "cnyes_ndx": ("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/GI:NDX:INDEX",None),
 "bls_cpi": ("https://www.bls.gov/schedule/news_release/cpi.htm",None),
 "bls_emp": ("https://www.bls.gov/schedule/news_release/empsit.htm",None),
 "mof": ("https://web02.mof.gov.tw/njswww/WebMain.aspx?sys=100&funid=defjsptgl",None),
 "dgbas_cal": ("https://www.stat.gov.tw/cp.aspx?n=2665",None),
}
for k,(u,p) in T.items():
    try:
        r=requests.get(u,params=p,headers=UA,timeout=20); t=r.text
        print("=====",k,r.status_code,len(t)); 
        if k.startswith("bls"):
            print(re.findall(r"<td>([A-Z][a-z]{2}\.? \d{2}, \d{4})</td>", t)[:20]); print(t[:300].replace("\n"," "))
        else: print(t[:900].replace("\n"," "))
    except Exception as e: print("=====",k,"ERR",e)
fed=requests.get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",headers=UA,timeout=20).text
i=fed.find("2027 FOMC Meetings"); print("FED2027 at",i); print(re.sub(r"\s+"," ",fed[i:i+2500]))
