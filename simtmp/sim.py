"""新舊成績算法的比較。R：真實（或合成）每日資料，列＝日、欄＝股票，cc＝收盤對收盤 %, oc＝開盤對收盤 %。全部先扣掉平均，所以沒有任何一條真的有本事。"""
import json, math, sys
import numpy as np
T95={1:12.71,2:4.30,3:3.18,4:2.78,5:2.57,6:2.45,7:2.36,8:2.31,9:2.26,10:2.23,12:2.18,15:2.13,20:2.09,25:2.06,30:2.04,40:2.02,60:2.0,120:1.98}
ks=sorted(T95)
def t95(df): return 1.96 if df<1 else T95[max(k for k in ks if k<=df)]
TT=np.array([t95(i-1) for i in range(0,40000)])
TAU2=1/30.; 
def newcrit(N,alpha,tau2=TAU2):
    n=np.arange(1,N+1.); c2=1/tau2
    a=(alpha*alpha*c2/(n+c2))**(1/n); den=a*(n+c2)-c2
    with np.errstate(all='ignore'):
        r2=np.where(den>0,(n+c2)*(1-a)/den,np.inf)   # radius^2 / (pop var)
    return np.sqrt(r2)
def first(mask):  # mask reps x T -> first day idx or big
    return np.where(mask.any(1),mask.argmax(1)+1,10**9)
def cum(x):
    n=np.arange(1,x.shape[1]+1); m=np.cumsum(x,1)/n; v=np.maximum(np.cumsum(x*x,1)/n-m*m,0); return n,m,v
def mean_old(x,per=1):   # x reps x T x per (pooled)
    R=x.shape[0]; y=x.reshape(R,-1); n,m,v=cum(y); idx=np.arange(per-1,y.shape[1],per); n,m,v=n[idx],m[:,idx],v[:,idx]
    h=TT[n]*np.sqrt(v*n/np.maximum(n-1,1))/np.sqrt(n); return (np.abs(m)>h)&(v>1e-14)&(n>=10), m
def mean_new(x,alpha,mn=20):
    n,m,v=cum(x); rad=newcrit(x.shape[1],alpha)*np.sqrt(v); return (np.abs(m)>rad)&(v>1e-14)&(n>=mn), m
def w_old(k,n):
    with np.errstate(all='ignore'):
        p=k/n; z=1.96; c=(p+z*z/(2*n))/(1+z*z/n); h=z*np.sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
        return (n>=10)&((c-h>.5)|(c+h<.5))
LG=np.array([math.lgamma(i/60) if i else np.inf for i in range(60*6000)])
def hit_new(s,n,alpha,mn=20,a=7):   # s=每天猜對比例加總
    i=lambda x:np.rint(x*60).astype(int)
    lb=LG[i(s+a)]+LG[i(n-s+a)]-LG[i(n+2*a)]-(2*math.lgamma(a)-math.lgamma(2*a))+n*math.log(2)
    return (n>=mn)&(lb>=math.log(1/alpha))
def boot(rng,D,reps,T,L=10):
    st=rng.integers(0,D,(reps,T//L+1)); return ((st[:,:,None]+np.arange(L))%D).reshape(reps,-1)[:,:T]
def pos(rng,reps,T,p,vals):   # 黏著的部位
    sw=rng.random((reps,T))<p; sw[:,0]=True; v=rng.choice(vals,(reps,T)); idx=np.maximum.accumulate(np.where(sw,np.arange(T),0),1); return np.take_along_axis(v,idx,1)
def page(rng,cc,oc,reps,T,alpha):
    """回傳 {名稱: (舊首次看得出, 新首次看得出)}"""
    D,S=cc.shape; ix=boot(rng,D,reps,T+5); C=cc[ix]; O=oc[ix][:,:T]; r=C[:,:T]; out={}
    def add(nm,x): out[nm]=(first(mean_old(x[:,:,None])[0]),first(mean_new(x,alpha)[0]))
    hold=r[:,:,0]; add('hold',hold); lines={}
    for j in range(1,8): lines[f'bh{j}']=r[:,:,j]
    for j,(p) in enumerate((.1,.05,.02,.03,.05)): lines[f'time{j}']=hold*pos(rng,reps,T,p,[0,1])
    w=pos(rng,reps,T,.03,[0,1]); lines['dual']=hold*w+r[:,:,1]*(1-w); lines['lev']=r[:,:,3]*pos(rng,reps,T,.02,[0,1]); lines['mine']=(r[:,:,5]+r[:,:,6]+r[:,:,7])/3
    for k,x in lines.items(): add(k,x); add(k+'_vs',x-hold)
    for j,z in enumerate(([0,1],[-1,1],[-1,0,1],[-1,0,0,1])):
        q=pos(rng,reps,T,.6,z); src=(r if j<2 else O)[:,:,0]; add(f'fut{j}',src*q)
        # 有進場的日子：只在有部位的日子往前走
        x=src*q; n=np.cumsum(q!=0,1); m=np.cumsum(x,1)/np.maximum(n,1); v=np.maximum(np.cumsum(x*x,1)/np.maximum(n,1)-m*m,0)
        cr=np.concatenate([[np.inf],newcrit(T,alpha)]); ho=TT[n]*np.sqrt(v/np.maximum(n-1,1))
        out[f'fut{j}_pt']=(first((np.abs(m)>ho)&(n>=10)),first((np.abs(m)>cr[n]*np.sqrt(v))&(n>=20)))
    sel=np.argsort(rng.random((reps,T,S-8)),2)[:,:,:5]+8; pk=np.take_along_axis(O,sel,2)
    out['picks']=(first(mean_old(pk,5)[0]),first(mean_new(pk.mean(2),alpha)[0]))
    f5=[8,9,10,11,12]; r5=np.cumsum(C[:,:,f5],1); r5=np.concatenate([r5[:,4:5],r5[:,5:]-r5[:,:-5]],1)[:,:T]
    for h,y in (('h1',C[:,1:T+1][:,:,f5]),('h5',r5)):
        com=pos(rng,reps,T,.5 if h=='h1' else .2,[-1,1])[:,:,None]; own=rng.choice([-1,1],(reps,T,5)); mix=rng.random((reps,T,5))
        for tag,thr in (('',.7),('_tech',.75)):
            g=np.where(mix<thr,com,own); hit=(y*g>0).astype(float)
            k=np.cumsum(hit.sum(2),1); n=5*np.arange(1,T+1); o=first(w_old(k,n)); dd=hit.mean(2)
            if h=='h5':
                d2=dd[:,::5]; nn=np.arange(1,d2.shape[1]+1); q=first(hit_new(np.cumsum(d2,1),nn,alpha)); q=np.where(q<10**9,(q-1)*5+1,q)
            else: q=first(hit_new(np.cumsum(dd,1),np.arange(1,T+1),alpha))
            out[h+tag]=(o,q)
    act=rng.random((reps,T))<.6; hit=(rng.random((reps,T))<.5)&act; n=np.cumsum(act,1); k=np.cumsum(hit,1)
    out['gap']=(first(w_old(k,np.maximum(n,1))&(n>=10)),first(hit_new(k.astype(float),n,alpha)))
    for j in range(3):
        d=rng.standard_normal((reps,T,1)); x=d*.55+rng.standard_normal((reps,T,5))*.84
        out[f'spr{j}']=(first(mean_old(x,5)[0]),first(mean_new(x.mean(2),alpha)[0]))
    return out
def synth(rng,D=2200,S=23):
    v=np.ones(D); e=rng.standard_t(5,D)/math.sqrt(5/3)
    f=np.zeros(D)
    for i in range(D):
        if i: v[i]=.03+.09*f[i-1]**2+.88*v[i-1]
        f[i]=e[i]*math.sqrt(v[i])
    b=np.linspace(.5,1.3,S); b[0]=1; cc=1.2*b*f[:,None]+rng.standard_t(4,(D,S))*1.1*np.r_[.1,.4*np.ones(4),np.ones(S-5)]*np.sqrt(v)[:,None]
    oc=.6*cc+rng.standard_t(4,(D,S))*.7; return cc,oc
def prep(cc,oc): return cc-cc.mean(0),oc-oc.mean(0)
def edge(rng,base,shifts,alpha,reps,T,hits=()):
    """base: 一條平均 0 的每日報酬；加上年化夏普 s 的真本事，幾天後看得出是正的"""
    res={}
    for s in shifts:
        o=[];q=[]
        for _ in range(max(1,reps//250)):
            x=base[boot(rng,len(base),250,T)]/base.std()+s/math.sqrt(245)
            a,m=mean_old(x[:,:,None]); o.append(first(a&(m>0))); a,m=mean_new(x,alpha); q.append(first(a&(m>0)))
        res[s]=[np.concatenate(o),np.concatenate(q)]
    return res
def report(cc,oc,reps=2000,T=1225,out=print,seed=1):
    rng=np.random.default_rng(seed); cc,oc=prep(cc,oc); acc=[]; M=None
    for _ in range(reps//100):
        if M is None:
            M=len(page(np.random.default_rng(0),cc,oc,2,60,.01))
        acc.append(page(rng,cc,oc,100,T,.05/M))
    names=list(acc[0]); out(f'判斷數 {M}')
    F={k:[np.concatenate([a[k][i] for a in acc]) for i in (0,1)] for k in names}
    for d in (60,245,735,1225):
        o=np.stack([F[k][0]<=d for k in names]); q=np.stack([F[k][1]<=d for k in names])
        out(f'{d} 天內：整頁至少一個誤判 舊 {o.any(0).mean():.1%} 新 {q.any(0).mean():.1%}｜平均誤判個數 舊 {o.sum(0).mean():.2f} 新 {q.sum(0).mean():.3f}｜單條 舊 {o.mean():.1%} 新 {q.mean():.2%}')
    for g in ('picks','h1','h5','gap','bh5_vs','fut3','spr0'): out(f'  {g}: 245 天內誤判 舊 {(F[g][0]<=245).mean():.1%} 新 {(F[g][1]<=245).mean():.2%}；1225 天 舊 {(F[g][0]<=1225).mean():.1%} 新 {(F[g][1]<=1225).mean():.2%}')
    for nm,base in (('個股減 0050',cc[:,5]-cc[:,0]),):
        for s,(o,q) in edge(rng,base,(0.5,1,2,3),.05/M,1000,4900).items():
            md=lambda z:(str(int(np.median(z))) if np.median(z)<10**8 else '>4900')
            out(f'  真本事 年夏普 {s}（{nm}）：中位數 舊 {md(o)} 天 新 {md(q)} 天；1/3/5/10 年內看得出 舊 '+'/'.join(f'{(o<=y*245).mean():.0%}' for y in (1,3,5,10))+' 新 '+'/'.join(f'{(q<=y*245).mean():.0%}' for y in (1,3,5,10)))
    for p in (.55,.6,.7,.94):
        h=(rng.random((1000,2450))<p).astype(float); n=np.arange(1,2451); k=np.cumsum(h,1); o=first(w_old(k,n)&(k/n>.5)); q=first(hit_new(k,n,.05/M)&(k/n>.5))
        out(f'  真的猜對 {p:.0%}（一天一次）：中位數 舊 {np.median(o):.0f} 新 {np.median(q):.0f} 天')
if __name__=='__main__':
    rng=np.random.default_rng(5)
    if len(sys.argv)>1:
        d=json.load(open(sys.argv[1])); cc,oc=np.array(d['cc']),np.array(d['oc'])
    else: cc,oc=synth(rng)
    report(cc,oc)
