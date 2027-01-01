import sys,time
sys.path[:0]=['scripts','simtmp']
import numpy as np, paper_lib as P, sim
ids="0050 0056 00713 00631L 2330 2353 2317 8462 1303 2049 2308 6669 1802 2454 2603 2382 3037 2345 2379 3231 3008 2303 2412".split()
px={}
for s in ids:
    for k in range(3):
        try: px[s]={b['date']:(float(b['open']),float(b['close'])) for b in P.fm('TaiwanStockPrice',s,'2018-01-01') if b.get('close') and b.get('open')}; break
        except Exception as e: print(s,type(e).__name__); time.sleep(5)
days=sorted(set.intersection(*(set(v) for v in px.values())))
c=np.array([[px[s][d][1] for s in ids] for d in days]); o=np.array([[px[s][d][0] for s in ids] for d in days])
cc=(c[1:]/c[:-1]-1)*100; oc=((c/o-1)*100)[1:]
ok=(np.abs(cc)<22).all(1); cc,oc=cc[ok],oc[ok]     # 分割、合併那幾天拿掉
L=[f'{len(cc)} 天 {days[0]}～{days[-1]}，{len(ids)} 檔']
sim.report(cc,oc,reps=4000,out=lambda s:(print(s,flush=True),L.append(s)))
open('simtmp/result.txt','w').write('\n'.join(L)+'\n')
