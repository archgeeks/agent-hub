"use strict";
/* 随手问：项目以外的零碎问题。写下问题 → 选一家 agent → 新开 Terminal 窗口带着问题开聊；下面是历史。 */
const QK_AGENTS = [["claude", "Claude"], ["codex", "Codex"], ["agy", "Antigravity"]];
const QK_DOT = { claude: "claude", codex: "codex", agy: "antigravity" };
let qkFilter = "all", qkFind = "";

function qkList(sessions) {
  const kw = qkFind.trim().toLowerCase();
  const list = sessions.filter(s => (qkFilter === "all" || s.agent === qkFilter) &&
    (!kw || `${s.stitle || ""} ${s.title || ""} ${s.topic || ""}`.toLowerCase().includes(kw)));
  let html = "", last = null;
  for (const s of list) {
    const d = dayKey(s.updated);
    if (d !== last) { html += `<div class="day">${d}</div>`; last = d; }
    html += `<a class="sess" href="#/s/${enc(s.key)}"><span class="badge"><span class="dot ${s.agent}"></span></span>
      <span class="t">${esc(s.stitle || s.title)}${s.topic ? `<small>${esc(s.topic)}</small>` : ""}</span>
      <span class="m">${s.n_user != null ? s.n_user + " 轮 · " : ""}${fmt(s.updated, false)}</span></a>`;
  }
  return html || `<div class="empty" style="padding:20px">${kw || qkFilter !== "all" ? "没有符合的" : "还没有随手问。上面写个问题试试。"}</div>`;
}

async function viewQuick() {
  const nav = VIEW.nav, [r, outs] = await Promise.all([apiView("/api/project/quick"), apiView("/api/recent?project=quick&all=1&limit=12"), fileBase()]);
  if (nav !== VIEW.nav) return;
  renderSide("quick");
  const ss = r.sessions, agents = [...new Set(ss.map(s => s.agent))];
  const lastAg = localStorage.getItem("hub.quick.agent") || "claude";
  $("#main").innerHTML = `
    <div class="row"><div><h1>随手问</h1><div class="sub">项目以外的零碎问题：排查电脑手机、查个资料、写个小脚本。对话在 ${esc(r.project.root || "")}</div></div>
      <span class="spacer"></span><button class="btn" id="qkReveal">打开文件夹</button></div>
    <div class="qk">
      <textarea id="qkText" rows="3" placeholder="想问什么？比如：iPhone 的文件老是隔空投送不过来，帮我排查一下。&#10;先选好 agent，按 ⌘↩ 或右下角按钮开始；不写问题就开一个空白对话。"></textarea>
      <div class="qk-bar">
        <div class="qk-seg" role="radiogroup" aria-label="选用哪家 agent">${QK_AGENTS.map(([k, n]) => `<button class="qk-ag${k === lastAg ? " on" : ""}" role="radio" aria-checked="${k === lastAg}" data-ag="${k}"><span class="dot ${QK_DOT[k]}"></span>${n}</button>`).join("")}</div>
        <span class="spacer"></span>
        <span class="sub qk-hint">新开 Terminal 窗口</span>
        <button class="qk-send" id="qkSend" title="⌘↩"><span id="qkSendTx">开空白对话</span><kbd>⌘</kbd><kbd>↩</kbd></button>
      </div>
    </div>
    ${outs.length ? `<div class="row" style="margin-top:22px"><h2 style="margin:0">最近产出</h2><span class="sub">随手问里生成的图、PDF、网页等（当天子文件夹里的自动收进来）</span></div>
      <div class="icards" style="margin-top:10px">${outs.map(it => card(it, it.pid, false)).join("")}</div>` : ""}
    <div class="row" style="margin-top:22px"><h2 style="margin:0">历史 <span class="sub" style="font-weight:400">${ss.length}</span></h2><span class="spacer"></span>
      <input id="qkFind" class="qk-find" type="search" placeholder="在随手问里找…" value="${esc(qkFind)}"></div>
    <div class="filters" style="margin-top:10px">${["all", ...agents].map(a => `<button class="chip${qkFilter === a ? " on" : ""}" data-a="${a}">${a === "all" ? "全部 " + ss.length : `<span class="dot ${a}"></span> ${AG[a] || a} ${ss.filter(s => s.agent === a).length}`}</button>`).join("")}</div>
    <div class="list" id="qkList">${qkList(ss)}</div>`;

  const ta = $("#qkText");
  let agent = lastAg;
  const draft = localStorage.getItem("hub.quick.draft");
  if (draft) ta.value = draft;
  const sync = () => { $("#qkSendTx").textContent = ta.value.trim() ? "发送" : "开空白对话"; };
  const grow = () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight + 2, 320) + "px"; };
  ta.oninput = () => { localStorage.setItem("hub.quick.draft", ta.value); grow(); sync(); };
  grow(); sync(); ta.focus();
  // 三个按钮只是选 agent；开窗口靠右下角按钮或 ⌘↩
  $("#main").querySelectorAll(".qk-ag").forEach(b => b.onclick = () => {
    agent = b.dataset.ag;
    localStorage.setItem("hub.quick.agent", agent);
    $("#main").querySelectorAll(".qk-ag").forEach(x => { const on = x === b; x.classList.toggle("on", on); x.setAttribute("aria-checked", on); });
    ta.focus();
  });
  const launch = async () => {
    const text = ta.value.trim(), btn = $("#qkSend");
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      await api("/api/quick", { agent, text });
      localStorage.removeItem("hub.quick.draft");
      toast(`已在新窗口打开 ${QK_AGENTS.find(a => a[0] === agent)[1]}${text ? "，问题已带上" : ""}`);
      ta.value = ""; grow(); sync();
    } catch (e) { toast("没打开：" + e.message); }
    btn.disabled = false;
  };
  $("#qkSend").onclick = launch;
  // 上传（2026-12-07）：放随手问文件夹的 input/<日期>/，传完写进问题里
  if (window.hubUpload) window.hubUpload.attach({ host: $("#main").querySelector(".qk-bar"), ta, zone: $("#main").querySelector(".qk"), pid: () => "quick" });
  ta.onkeydown = e => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); launch(); }
  };
  $("#qkReveal").onclick = () => api("/api/reveal", { path: r.project.root }).catch(e => toast(e.message));
  $("#qkFind").oninput = e => { qkFind = e.target.value; $("#qkList").innerHTML = qkList(ss); };
  $("#main").querySelectorAll(".chip").forEach(c => c.onclick = () => { qkFilter = c.dataset.a; viewQuick(); });
}
