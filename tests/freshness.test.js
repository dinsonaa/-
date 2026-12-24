const fs=require('fs');
const hol={closed:{"2026-12-25":"行憲紀念日"}};   // 固定的測試資料，不依賴每年更新的 holidays.json
function run(nowIso, iso, after){
  const RealDate=Date; global.Date=class extends RealDate{constructor(...a){if(a.length)super(...a);else super(nowIso);} static now(){return new RealDate(nowIso).getTime();}};
  global.fetch=async()=>({json:async()=>hol});
  let inserted=null; const el={querySelector:()=>null,insertAdjacentElement:(_,b)=>{inserted=b;}};
  global.document={createElement:()=>({style:{},textContent:"",className:""})};
  global.window={};
  eval(fs.readFileSync('docs/freshness.js','utf8'));
  return window.freshNote(el, iso, {after}).then(()=>{global.Date=RealDate; return inserted?inserted.textContent:"(無提示)";});
}
const assert=require("assert");
(async()=>{
  assert.match(await run("2026-12-25T04:00:00Z","2026-12-24T19:12+08:00","18:00"), /休市/);
  assert.equal(await run("2026-12-28T01:00:00Z","2026-12-24T19:12+08:00","18:00"), "(無提示)");
  assert.match(await run("2026-12-28T12:00:00Z","2026-12-24T19:12+08:00","18:00"), /資料停在 12\/24/);
  assert.equal(await run("2026-12-28T12:00:00Z","2026-12-28T15:52+08:00","18:00"), "(無提示)");
  assert.match(await run("2026-12-29T01:00:00Z","2026-12-24T19:12+08:00","18:00"), /12\/28 收盤後/);
  console.log("freshness OK");
})();
