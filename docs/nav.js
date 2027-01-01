// 每一頁共用的選單：改頁面或名稱只改這裡。放在 <body> 最前面：<script src="nav.js"></script>
(function () {
  const GROUPS = [
    ["首頁", [["index.html", "首頁"]]],
    ["我的持股", [["holdings.html", "我的持股"]]],
    ["今日 5 檔", [["research.html", "研究報告"], ["report.html", "量化報告"], ["live.html", "即時 K 線"]]],
    ["預測成績", [["track.html", "固定五檔"], ["predict.html", "已停止的預測", "hide"]]],
    ["模擬成績", [["scorecard.html", "總成績單"], ["revenue.html", "月營收選股"]]],
  ];
  // 第三個值 "hide"：頁面還在，但平常不列在下排（從別頁的連結進去，在那一頁才會出現）
  const here = location.pathname.split("/").pop() || "index.html";
  const link = ([href, name], on) => `<a href="${href}"${on ? ' class="on" aria-current="page"' : ""}>${name}</a>`;
  const cur = GROUPS.find(([, ps]) => ps.some(([h]) => h === here));
  const shown = (cur ? cur[1] : []).filter((p) => !p[2] || p[0] === here);
  const nav = document.createElement("nav");
  nav.className = "site";
  nav.setAttribute("aria-label", "看板選單");
  nav.innerHTML = `<div class="main">${GROUPS.map((g) => link([g[1][0][0], g[0]], g === cur)).join("")}</div>`
    + (shown.length > 1 ? `<div class="sub">${shown.map((p) => link(p, p[0] === here)).join("")}</div>` : "");
  document.currentScript.before(nav);
})();
