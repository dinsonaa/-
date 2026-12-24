// 每頁共用：比對資料時間和「最近一個交易日收盤後」，過期就清楚說出停在哪天；休市日說明為什麼沒新資料。
// 用法：freshNote(放提示的元素, 資料時間 ISO 字串（台北時間 +08:00）, {after: 幾點後開始要求當天的資料, min: 資料至少要是當天幾點以後})
(function () {
  const TZ = 8 * 3600e3;
  const tpe = (d) => new Date(d.getTime() + TZ);                       // 用 UTC 欄位讀台北時間
  const ymd = (d) => d.toISOString().slice(0, 10);
  const md = (s) => `${+s.slice(5, 7)}/${+s.slice(8, 10)}`;
  let hol = null;
  async function closed() {
    if (hol) return hol;
    try { hol = (await (await fetch(`data/holidays.json?t=${Date.now()}`)).json()).closed || {}; } catch (e) { hol = {}; }
    return hol;
  }
  const trading = (s, c) => { const w = new Date(s + "T00:00:00Z").getUTCDay(); return w !== 0 && w !== 6 && !c[s]; };
  const prev = (s, c) => { let d = new Date(s + "T00:00:00Z"); do { d = new Date(d.getTime() - 864e5); } while (!trading(ymd(d), c)); return ymd(d); };

  window.freshNote = async function (el, iso, opt = {}) {
    if (!el || !iso) return;
    const c = await closed();
    const after = opt.after || "15:40";
    const now = tpe(new Date());
    const today = ymd(now), hm = now.toISOString().slice(11, 16);
    // 這頁「應該」至少要有哪一天收盤後的資料
    const due = trading(today, c) && hm >= after ? today : prev(today, c);
    const got = String(iso).slice(0, 16).replace(" ", "T");          // 台北時間字串，直接比字串
    const box = document.createElement("div");
    box.className = "fresh";
    if (got < `${due}T${opt.min || "13:30"}`) {               // 要有 due 那天收盤後的資料
      box.style.cssText = "margin:8px 0;padding:8px 10px;border-radius:8px;background:#fff4d6;color:#6b4e00;border:1px solid #f0d58a";
      box.textContent = `⚠️ 資料停在 ${md(got)} ${got.slice(11, 16)}，${md(due)} 收盤後的更新還沒進來；以下內容可能是舊的。`;
    } else if (!trading(today, c)) {
      box.style.cssText = "margin:8px 0;padding:6px 10px;border-radius:8px;background:rgba(127,127,127,.12)";
      box.textContent = `今天 ${md(today)} ${c[today] ? "休市（" + c[today] + "）" : "週末休市"}，這是 ${md(due)} 收盤後的資料，下一次更新在下個交易日。`;
    } else return;
    el.querySelector?.(".fresh")?.remove();
    el.insertAdjacentElement("afterend", box);
  };
})();
