"""第 14 輪之二（描述，不是確認）：換股少一點的 5 檔版本，比較不怕交易成本嗎？
持股只要還在前 K 名就不賣（K = 5 是原本），掉出去才換成排名最前面、還沒持有的。結果寫到 research/r14/turnover.json。
2012–2026 已經看過很多次，這裡選 K 是事後看的，只能當描述。"""
import json, os, sys, time
import numpy as np

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
import importlib.util  # noqa: E402
_s = importlib.util.spec_from_file_location("r14", os.path.join(HERE, "run.py"))
r14 = importlib.util.module_from_spec(_s); _s.loader.exec_module(r14)
bk, sm, r12, r13 = r14.bk, r14.sm, r14.r12, r14.r13


def sim_keep(steps, er, keep_k, n=5, length=None):
    hold, cash, e_val, k = {}, 0.0, 0.0, 0
    ret, sells, months = [], 0, 0
    end = len(steps) if length is None else min(len(steps), length)
    for j in range(0, end):
        st = steps[j]
        if st is None:
            continue
        add = sm.START_CASH if k == 0 else sm.MONTHLY
        cash += add
        e_pre = e_val
        e_val += add - sm.fee(add) - add * sm.SLIP
        e_pre2 = e_val
        v_pre = sum(hold.values()) + cash
        ok_keep = set(st["rank"][:keep_k])
        dr = st["day_r"]
        for s in [s for s in hold if s not in ok_keep]:
            if float(dr.get(s, 0) or 0) <= bk.DOWN:
                continue
            v = hold.pop(s)
            cash += v * (1 - sm.SLIP - sm.TAX) - sm.fee(v)
            sells += 1
        need = n - len(hold)
        new = [s for s in st["rank"] if s not in hold and float(dr.get(s, 0) or 0) < bk.UP][:max(need, 0)]
        targets = new if new else ([min(hold, key=hold.get)] if hold else [])
        if targets:
            each = cash / len(targets)
            for s in targets:
                p = float(st["px"].get(s, np.nan))
                if not p > 0:
                    continue
                sh = int(each / (p * (1 + sm.SLIP) * (1 + sm.FEE)))
                while sh > 0 and sh * p * (1 + sm.SLIP) + sm.fee(sh * p) > each:
                    sh -= 1
                if sh <= 0:
                    continue
                cash -= sh * p * (1 + sm.SLIP) + sm.fee(sh * p)
                hold[s] = hold.get(s, 0.0) + sh * p
        for s in hold:
            hold[s] *= 1 + float(st["hr"].get(s, 0.0))
        e_val *= 1 + er[j]
        if v_pre > 0:
            ret.append((str(st["ent"].date()), (sum(hold.values()) + cash) / v_pre - 1, e_val / e_pre2 - 1))
        months += 1
        k += 1
    return {"final": sum(hold.values()) + cash, "etf": e_val, "ret": ret, "sells_per_month": sells / max(months, 1)}


def main():
    u = r12.universe()
    R, C, M = r12.build_panels(u)
    R = R.where(~(R.abs() > r13.LIMIT), 0.0)
    etf_r = r13.etf_returns(R.index)
    fd = bk.fdates_after(R.index[R.index >= "2012-01-01"], 10)
    steps = bk.prep2(R, C, M, r12.sur_signal(u, fd), fd)
    er = bk.er_for(steps, R, etf_r)
    dev_len = sum(1 for s in steps if s is not None and str(s["ent"].date()) <= r13.DEV_END)
    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "note": "描述：K 是事後比較的，不是事前登記的確認", "cases": {}}
    base = sm.SLIP
    for K in (5, 10, 20, 40):
        row = {}
        for extra in (0.0, 0.005):
            sm.SLIP = base + extra
            o = sim_keep(steps, er, K, length=dev_len)
            oa = sim_keep(steps, er, K)
            row[f"+{extra * 100:.1f}%"] = {"dev_cagr": bk.cagr(x[1] for x in o["ret"]), "dev_0050": bk.cagr(x[2] for x in o["ret"]),
                                           "dev_final": round(o["final"]), "dev_final_0050": round(o["etf"]),
                                           "hold_cagr": bk.cagr(x[1] for x in oa["ret"] if x[0] > r13.DEV_END),
                                           "sells_per_month": round(o["sells_per_month"], 2)}
        sm.SLIP = base
        out["cases"][f"前 {K} 名內不賣"] = row
        print(K, json.dumps(row, ensure_ascii=False), flush=True)
    json.dump(out, open("research/r14/turnover.json", "w"), ensure_ascii=False, indent=1)
    print("TURN_DONE", flush=True)


if __name__ == "__main__":
    main()
