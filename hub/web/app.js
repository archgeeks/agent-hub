"use strict";
const AG = { claude: "Claude", codex: "Codex", antigravity: "Antigravity", "antigravity-cli": "Antigravity CLI" };
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const enc = encodeURIComponent;
let OV = null;

async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-Hub": "1" }, body: JSON.stringify(body) };
  if (body !== undefined && window.HUB_CACHE && /^\/api\/(project|item|quick|summarize|scan|portal\/assign)/.test(path)) HUB_CACHE.wrote();
  const r = await fetch(path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw apiErr(j.error || r.status, r.status, j.offline);
  return j;
}
function apiErr(msg, status, offline) { const e = new Error(msg); e.status = status; e.offline = !!offline; return e; }

/* ---------- 远程：先显示上次的内容，再取新的（2026-12-16 用户定） ----------
   window.HUB_CACHE 由远程外壳（relay/app/remote.js）提供：在这台设备上加密存着上次的列表、项目页。本机中台没有它，照旧每次现取。
   取到新的、和旧的不一样才重画，停在原来的位置；正在打字、点着、开着弹窗时先不动，给一条「有新内容，点这里更新」。 */
const OVP = "/api/overview";
const VIEW = { nav: 0, old: new Map(), run: new Set(), wait: 0, dirty: false, manual: false, fail: false, touch: 0, timer: null };   // old：正显示着的旧内容 路径 → {t, auto}
async function apiKeep(path) {                    // 现取一份并存下
  const t = Date.now(), r = await fetch(path), text = await r.text();
  let j; try { j = JSON.parse(text); } catch { j = {}; }
  if (!r.ok) throw apiErr(j.error || r.status, r.status, j.offline);
  return { data: j, changed: HUB_CACHE.put(path, text, t) };
}
async function apiView(path, auto = true) {       // 页面主要内容用它取；auto = false：有新的也不自动重画（正在看的文件、视频）
  if (!window.HUB_CACHE) return api(path);
  const hit = await HUB_CACHE.get(path);
  if (hit && hit.fresh) return hit.data;
  if (hit) { VIEW.old.set(path, { t: hit.t, auto }); viewRefresh(path); viewBar(); return hit.data; }
  VIEW.wait++; viewBar();
  try { return (await apiKeep(path)).data; } finally { VIEW.wait--; viewBar(); }
}
function viewRefresh(path) {
  if (VIEW.run.has(path)) return;
  VIEW.run.add(path);
  const done = changed => {
    const o = VIEW.old.get(path);
    if (path === OVP) renderSide();
    if (o) { VIEW.old.delete(path); if (changed && (path !== OVP || CUR === "home")) { VIEW.dirty = true; if (!o.auto) VIEW.manual = true; } }
    if (VIEW.dirty && ![...VIEW.old.keys()].some(p => VIEW.run.has(p))) viewFreshen(); else viewBar();
  };
  apiKeep(path).then(r => { VIEW.run.delete(path); if (path === OVP) OV = r.data; done(r.changed); }, e => {
    VIEW.run.delete(path);
    if (e.status >= 400 && e.status < 500) { HUB_CACHE.drop(path); return done(true); }      // 已经没有了（项目删了）：重画一次，照实报
    viewBar();                                     // 没连上：留着旧的，连上后 viewRetry 再取
  });
}
/* 外壳：Mac 说总览 / 传送门变了 */
function hubChanged(what) {
  if (what.includes("overview")) { ovAt = Date.now(); viewRefresh(OVP); }
  if ((what.includes("portal") || what.includes("drop")) && typeof portalLoad === "function" && location.hash !== "#/portal") portalLoad().then(() => { if (OV) renderSide(); });
}
function viewBusy() {
  const a = document.activeElement;
  return Date.now() - VIEW.touch < 1200 || !!$(".np-mask, .lb") || !!(a && /^(INPUT|TEXTAREA)$/.test(a.tagName) && a.type !== "checkbox" && a.value) || !!String(getSelection());
}
async function viewFreshen(force) {
  clearTimeout(VIEW.timer);
  if (!VIEW.dirty) return viewBar();
  if (!force && (VIEW.manual || viewBusy())) { if (!VIEW.manual) VIEW.timer = setTimeout(viewFreshen, 1000); return viewBar(); }
  VIEW.dirty = VIEW.manual = false;
  const nav = VIEW.nav, main = $("#main"), top = main.scrollTop, [path, params] = hashParts();
  try { await renderRoute(path, params); if (nav === VIEW.nav) main.scrollTop = top; }
  catch (e) { if (nav === VIEW.nav) main.innerHTML = `<div class="empty">出错了：${esc(e.message)}</div>`; }
  viewBar();
}
function viewRetry() {                             // 外壳：连上 Mac 后叫一声
  if (VIEW.fail) { VIEW.fail = false; return route(true); }
  for (const p of VIEW.old.keys()) viewRefresh(p);
  viewBar();
}
function viewBar() {                               // 底部一条：这是几点的内容、在等什么
  if (!window.HUB_CACHE) return;
  let el = $("#oldbar");
  const ts = [...VIEW.old.values()].map(o => o.t), bad = HUB_CACHE.alert();
  if (!ts.length && !VIEW.dirty && !VIEW.wait && !bad) { if (el) el.remove(); return; }
  if (!el) { el = document.createElement("button"); el.id = "oldbar"; el.onclick = () => { if (!HUB_CACHE.tap()) viewFreshen(true); }; document.body.appendChild(el); }
  el.classList.toggle("new", VIEW.dirty && !bad); el.classList.toggle("bad", !!bad);
  el.textContent = bad && !ts.length ? bad : VIEW.dirty && !bad ? "有新内容，点这里更新" : ts.length ? `${viewWhen(Math.min(...ts))} 的内容 · ${HUB_CACHE.state()}` : HUB_CACHE.state("加载中");
}
function viewWhen(t) { const iso = new Date(t).toISOString(); return dayKey(iso) === dayKey(new Date().toISOString()) ? fmt(iso, false) : fmt(iso).slice(5); }
["pointerdown", "touchmove", "wheel", "keydown"].forEach(k => document.addEventListener(k, () => { VIEW.touch = Date.now(); }, { passive: true, capture: true }));
function toast(msg, ms = 2600) {
  const t = $("#toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toast.h); toast.h = setTimeout(() => (t.hidden = true), ms);
}

/* ---------- 时间 ---------- */
const pad = n => String(n).padStart(2, "0");
function fmt(iso, withDate = true) {
  if (!iso) return "";
  const d = new Date(iso);
  const t = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return withDate ? `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${t}` : t;
}
function dayKey(iso) { if (!iso) return "时间不详"; const d = new Date(iso); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function ago(iso) {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 60) return "刚刚";
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  if (s < 86400 * 30) return `${Math.floor(s / 86400)} 天前`;
  return dayKey(iso);
}

/* ---------- 极简 Markdown ---------- */
function inline(s) {
  return s.replace(/`([^`]+)`/g, (_, c) => `<code>${c}</code>`)
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
}
function md(src) {
  const lines = esc(src).split("\n");
  let out = [], i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^```/.test(l)) {
      const buf = []; i++;
      while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
      i++; out.push(`<pre><code>${buf.join("\n")}</code></pre>`); continue;
    }
    const h = l.match(/^(#{1,4})\s+(.*)/);
    if (h) { out.push(`<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`); i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const cells = r => r.trim().replace(/^\||\|$/g, "").split("|").map(c => inline(c.trim()));
      let t = `<table><tr>${cells(l).map(c => `<th>${c}</th>`).join("")}</tr>`; i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) t += `<tr>${cells(lines[i++]).map(c => `<td>${c}</td>`).join("")}</tr>`;
      out.push(t + "</table>"); continue;
    }
    if (/^\s*([-*]|\d+\.)\s+/.test(l)) {
      const ordered = /^\s*\d+\./.test(l); const items = [];
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
        let it = lines[i++].replace(/^\s*([-*]|\d+\.)\s+/, "");
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*]|\d+\.)\s+/.test(lines[i])) it += " " + lines[i++].trim();
        items.push(`<li>${inline(it)}</li>`);
      }
      out.push(ordered ? `<ol>${items.join("")}</ol>` : `<ul>${items.join("")}</ul>`); continue;
    }
    if (/^&gt;\s?/.test(l)) {
      const buf = [];
      while (i < lines.length && /^&gt;\s?/.test(lines[i])) buf.push(lines[i++].replace(/^&gt;\s?/, ""));
      out.push(`<blockquote>${inline(buf.join("<br>"))}</blockquote>`); continue;
    }
    if (!l.trim()) { i++; continue; }
    const buf = [];
    while (i < lines.length && lines[i].trim() && !/^(```|#{1,4}\s|\s*([-*]|\d+\.)\s+|&gt;)/.test(lines[i]) && !/^\s*\|.*\|\s*$/.test(lines[i])) buf.push(lines[i++]);
    if (!buf.length) { out.push(`<p>${inline(l)}</p>`); i++; continue; }
    out.push(`<p>${inline(buf.join("<br>"))}</p>`);
  }
  return out.join("");
}

/* ---------- 侧栏 ---------- */
function sideItem(p, cur) {
  const on = cur === p.id ? " on" : "";
  return `<a class="${on.trim()}" href="#/p/${enc(p.id)}" title="${esc(p.root || p.name)}"><span class="nm">${esc(p.name)}</span><span class="ct">${p.total}</span></a>`;
}
let CUR = null;
function secOpen(k) { const v = localStorage.getItem("hub.sec." + k); return v === null ? k === "project" : v === "1"; }
function renderSide(cur) {
  if (cur !== undefined) CUR = cur; else cur = CUR;
  if (!OV) return;
  const g = k => OV.projects.filter(p => p.kind === k && p.id !== "bucket:removed" && (p.total > 0 || k === "project"));
  const sec = (key, title, list) => list.length ? `<div class="sec${secOpen(key) ? "" : " shut"}" data-sec="${key}">
      <h4><span class="chev">▾</span>${title}<span class="ct">${list.length}</span></h4>
      <div class="sb"><div>${list.map(p => sideItem(p, cur)).join("")}</div></div></div>` : "";

  $("#side").innerHTML = `<a href="#" class="newp" id="sideNew" title="新建项目文件夹">${sideIco("new")}<span class="nm">新建项目</span></a>` +
    `<a href="#/" class="${cur === "home" ? "on" : ""}">${sideIco("home")}<span class="nm">总览</span></a>` +
    `<a href="#/recent" class="${cur === "recent" ? "on" : ""}">${sideIco("recent")}<span class="nm">最近交付</span></a>` +
    `<a href="#/quick" class="${cur === "quick" ? "on" : ""}">${sideIco("quick")}<span class="nm">随手问</span><span class="ct">${(OV.projects.find(p => p.id === "quick") || {}).total || ""}</span></a>` +
    `<a href="#/flow" class="${cur === "flow" ? "on" : ""}">${sideIco("flow")}<span class="nm">Flow 控制台</span></a>` +
    (typeof portalSide === "function" ? portalSide(cur) : "") +
    sec("project", "项目", g("project")) + sec("pending", "待确认", g("pending")) + sec("bucket", "其他", g("bucket"));
  $("#sideNew").onclick = ev => { ev.preventDefault(); npNewProject(); };
  $("#side").querySelectorAll(".sec h4").forEach(h => h.onclick = () => {
    const box = h.parentElement, k = box.dataset.sec, open = box.classList.toggle("shut") === false;
    localStorage.setItem("hub.sec." + k, open ? "1" : "0");
  });
  if (typeof liveBadge === "function") { liveBadge(); flowBadge(LIVE.data && LIVE.data.flow); }
  const ls = OV.last_scan;
  $("#scanInfo").textContent = ls ? `上次扫描 ${ago(ls.at)}` : "";
}
async function loadOverview() { if (window.HUB_CACHE) { OV = (await apiKeep(OVP)).data; VIEW.old.delete(OVP); } else OV = await api(OVP); }

/* 侧栏图标：线条、单色（跟文字颜色），自绘 */
const SIDE_ICO = {
  new: '<path d="M12 5v14M5 12h14"/>',
  home: '<rect x="4" y="4" width="6.5" height="6.5" rx="1.6"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.6"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.6"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.6"/>',
  recent: '<path d="M4 13.5 6.4 6.4A2 2 0 0 1 8.3 5h7.4a2 2 0 0 1 1.9 1.4L20 13.5V18a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 18z"/><path d="M4 13.5h4.5l1.2 2.2h4.6l1.2-2.2H20"/>',
  quick: '<path d="M12 4.5c4.4 0 8 3 8 6.8s-3.6 6.8-8 6.8c-1 0-2-.2-2.9-.5L5 19l1.1-3.4C4.8 14.4 4 12.9 4 11.3 4 7.5 7.6 4.5 12 4.5z"/>',
  flow: '<path d="M11 4c.7 4.2 2.8 6.3 7 7-4.2.7-6.3 2.8-7 7-.7-4.2-2.8-6.3-7-7 4.2-.7 6.3-2.8 7-7z"/><path d="M18.5 3.5v3.5M16.75 5.25h3.5"/>',
  portal: '<path d="M4.5 8.5h14M15 5l3.5 3.5L15 12"/><path d="M19.5 15.5h-14M9 12l-3.5 3.5L9 19"/>',
};
function sideIco(k) {
  return `<svg class="si" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${SIDE_ICO[k]}</svg>`;
}

/* ---------- 总览 ---------- */
function agentCounts(sessions) {
  return Object.entries(sessions || {}).sort().map(([a, n]) => `<span class="badge"><span class="dot ${a}"></span>${AG[a] || a} ${n}</span>`).join("");
}
const agOrder = a => ({ claude: 0, antigravity: 1, codex: 2 }[a] ?? 9);     // 总览卡片：Claude / Antigravity / Codex
function viewHome() {
  renderSide("home");
  const t = OV.totals, total = Object.values(t).reduce((a, b) => a + b, 0);
  const projects = OV.projects.filter(p => p.kind === "project");
  const pend = OV.projects.filter(p => p.kind === "pending");
  const others = OV.projects.filter(p => p.kind === "bucket" && p.total && p.id !== "bucket:removed");
  $("#main").innerHTML = `
    <section class="live" id="live"></section>
    <h1>总览</h1>
    <div class="stats">
      <div class="stat"><b>${projects.length}</b><span>项目</span></div>
      <div class="stat"><b>${total}</b><span>会话</span></div>
      <div class="stat"><b>${OV.summaries.done}</b><span>摘要 · 自动${OV.summaries.auto ? "开" : "关"}${OV.summaries.last && OV.summaries.last.pending ? ` · 待写 ${OV.summaries.last.pending}` : ""}</span></div>
      ${Object.entries(t).sort(([a], [b]) => agOrder(a) - agOrder(b) || a.localeCompare(b)).map(([a, n]) => `<div class="stat" data-ag="${a}"><b>${n}</b><span><span class="dot ${a}"></span> ${AG[a] || a}</span></div>`).join("")}
    </div>
    <div class="row h2row"><h2>最近的项目</h2><span class="spacer"></span><button class="btn" id="npNew" title="新建项目文件夹">＋ 新建项目</button></div>
    <div class="cards">${projects.map(p => `
      <a class="card" href="#/p/${enc(p.id)}">
        ${p.thumbs && p.thumbs.length && FILES ? `<div class="pthumbs">${p.thumbs.map(t => `<div style="background-image:url('${t.v ? `/api/cover/${enc(p.id)}/${enc(t.id)}?v=${enc(t.v)}` : t.rel ? furl(p.id, t.rel) : "/api/thumb/" + p.id + "/" + t.id}')"></div>`).join("")}</div>` : ""}
        <div class="t">${esc(p.name)}</div>
        ${p.latest ? `<div class="latest">${esc(p.latest)}</div>` : ""}
        <div class="m">${agentCounts(p.sessions) || "<span>还没有会话</span>"}</div>
        <div class="m"><span>${p.last_active ? "最近活跃 " + ago(p.last_active) : ""}</span>${p.exists ? "" : "<span>文件夹已不在原处</span>"}
          ${p.items && p.items.delivered ? `<span>交付 ${p.items.delivered}</span>` : ""}</div>
      </a>`).join("") || `<div class="empty">还没有项目。在任何有 AGENTS.md 的文件夹里开一次会话，就会自动登记。</div>`}</div>
    ${pend.length ? `<h2>待确认（${pend.length}）<span class="sub" style="font-weight:400"> · 这些文件夹里有会话，但还没有 AGENTS.md</span></h2>
    <div class="pending">${pend.map(p => `
      <div class="it" data-root="${esc(p.root)}">
        <div class="p"><a href="#/p/${enc(p.id)}"><b>${esc(p.name)}</b></a> <span class="row" style="display:inline-flex">${agentCounts(p.sessions)}</span><div class="sub">${esc(p.root)}</div></div>
        <button class="btn" data-act="confirm">收入</button><button class="btn ghost" data-act="ignore">忽略</button>
      </div>`).join("")}</div>` : ""}
    ${others.length ? `<h2>其他</h2><div class="cards">${others.map(p => `
      <a class="card" href="#/p/${enc(p.id)}"><div class="t">${esc(p.name)}</div><div class="m">${agentCounts(p.sessions)}</div></a>`).join("")}</div>` : ""}
    ${OV.projects.some(p => p.id === "bucket:removed") ? `<div class="rm-foot"><a href="#/p/bucket:removed">已删除的项目（可恢复）</a></div>` : ""}`;
  liveMount();
  if ($("#npNew")) $("#npNew").onclick = () => npNewProject();
  $("#main").querySelectorAll(".pending button").forEach(b => b.onclick = async () => {
    const root = b.closest(".it").dataset.root;
    b.disabled = true;
    try {
      await api(`/api/project/${b.dataset.act}`, { root });
      toast(b.dataset.act === "confirm" ? "已收入，写入了 .hub/project.json" : "已忽略");
      await loadOverview(); viewHome();
    } catch (e) { toast("失败：" + e.message); b.disabled = false; }
  });
}

/* ---------- 项目 ---------- */
let projFilter = "all";
function statusPanel(r) {
  const p = r.project;
  return r.status ? `<div class="panel"><h3>当前状态（AGENTS.md）</h3><div class="md status">${md(r.status.replace(/^##.*\n?/, ""))}</div></div>` :
    p.kind === "project" ? `<div class="panel sub">AGENTS.md 里没有「当前状态」一节。</div>` : "";
}
function projOverview(id, r) {
  const rec = r.recent.slice(0, 8);
  const ss = r.sessions.slice(0, 8);
  return `<div class="cols" style="margin-top:16px"><section>
    <h2 style="margin-top:0">最近的成果 <a class="sub" href="#/p/${enc(id)}?tab=items">全部 ${r.items.length} →</a></h2>
    ${rec.length ? `<div class="icards">${rec.map(it => card(it, id)).join("")}</div>` : `<div class="sub">还没有成果。</div>`}
    <h2>最近的会话 <a class="sub" href="#/p/${enc(id)}?tab=sessions">全部 ${r.sessions.length} →</a></h2>
    <div class="list">${ss.map(s => `<a class="sess" href="#/s/${enc(s.key)}"><span class="badge"><span class="dot ${s.agent}"></span></span>
      <span class="t">${esc(s.stitle || s.title)}${s.topic ? `<small>${esc(s.topic)}</small>` : ""}</span><span class="m">${ago(s.updated)}</span></a>`).join("") || `<div class="empty" style="padding:16px">没有会话</div>`}</div>
  </section><aside>${statusPanel(r)}</aside></div>`;
}
async function viewProject(id, tab) {
  const nav = VIEW.nav, r = await apiView(`/api/project/${enc(id)}`);
  tab = tab || "overview";
  await fileBase();
  if (nav !== VIEW.nav) return;                    // 等的时候已经去了别的页面：不要盖过去
  renderSide(id);
  const p = r.project;
  const agents = [...new Set(r.sessions.map(s => s.agent))];
  const list = r.sessions.filter(s => projFilter === "all" || s.agent === projFilter);
  let html = "", last = null;
  for (const s of list) {
    const d = dayKey(s.updated);
    if (d !== last) { html += `<div class="day">${d}</div>`; last = d; }
    html += `<a class="sess${s.archived ? " arch" : ""}" href="#/s/${enc(s.key)}">
      <span class="badge"><span class="dot ${s.agent}"></span></span>
      <span class="t">${esc(s.stitle || s.title)}${s.topic ? `<small>${esc(s.topic)}</small>` : ""}</span>
      <span class="m">${s.n_user != null ? s.n_user + " 轮 · " : ""}${fmt(s.updated, false)}</span></a>`;
  }
  $("#main").innerHTML = `
    <div class="row"><div><h1>${esc(p.name)}</h1><div class="sub">${esc(p.root || "")}${p.kind === "project" && r.exists === false ? ` <span class="gone-tag">文件夹已不在</span>` : ""}</div></div><span class="spacer"></span>
      ${p.kind === "project" && r.exists === false ? `<button class="btn" id="rmNow">删除项目</button>` : ""}
      <label class="switch" title="会话闲置 2 小时后自动写摘要（每个会话一次）（发往 Vertex gemini-3.1-flash-lite）"><input type="checkbox" id="sumSw" ${r.summaries_on ? "checked" : ""}> 会话摘要</label>
      ${p.kind === "project" ? `<button class="btn" id="npUpBtn" title="传到项目的 input/">上传文件</button><button class="btn" id="npFiles" title="看这个项目的文件夹，选文件开新会话或下载">文件</button><button class="btn primary" id="npSess">新会话</button>` : ""}
      ${p.root && !REMOTE && r.exists !== false ? `<button class="btn" id="reveal">打开文件夹</button>` : ""}
      ${p.kind === "project" ? `<button class="btn" id="pMore">删除项目</button>` : ""}
      ${p.kind === "pending" ? `<button class="btn primary" id="confirm">收入为项目</button>` : ""}</div>
    ${r.removed ? `<div class="panel rmlist"><h3>已删除的项目 <span class="sub">会话记录还在下面；恢复后项目回到列表</span></h3>${r.removed.length ? r.removed.map(x => `
      <div class="rmrow"><div><b>${esc(x.name)}</b><div class="sub">${esc(x.root || "")} · ${ago(x.at)}删除</div></div><span class="spacer"></span><button class="btn" data-restore="${esc(x.id)}">恢复</button></div>`).join("") : `<div class="sub">没有</div>`}</div>` : ""}
    <div class="tabs"><a class="${tab === "overview" ? "on" : ""}" href="#/p/${enc(id)}">概览</a>
      <a class="${tab === "sessions" ? "on" : ""}" href="#/p/${enc(id)}?tab=sessions">会话 ${r.sessions.length}</a>
      <a class="${tab === "items" ? "on" : ""}" href="#/p/${enc(id)}?tab=items">成果 ${r.items.length}</a></div>
    ${tab === "overview" ? projOverview(id, r) : tab === "items" ? `<div id="itemsBox"></div>` : `<div class="cols" style="margin-top:12px">
      <section>
        <div class="filters">${["all", ...agents].map(a => `<button class="chip${projFilter === a ? " on" : ""}" data-a="${a}">${a === "all" ? "全部 " + r.sessions.length : `<span class="dot ${a}"></span> ${AG[a] || a} ${r.sessions.filter(s => s.agent === a).length}`}</button>`).join("")}</div>
        <div class="list">${html || `<div class="empty" style="padding:20px">没有会话</div>`}</div>
      </section>
      <aside>${r.status ? `<div class="panel"><h3>当前状态（AGENTS.md）</h3><div class="md status">${md(r.status.replace(/^##.*\n?/, ""))}</div></div>` :
        p.kind === "project" ? `<div class="panel sub">AGENTS.md 里没有「当前状态」一节。</div>` : ""}</aside>
    </div>`}`;
  if (tab === "items") await renderItems(id, r.items, $("#itemsBox"));
  if (tab === "sessions") $("#main").querySelectorAll(".chip").forEach(c => c.onclick = () => { projFilter = c.dataset.a; viewProject(id, "sessions"); });
  if ($("#npSess")) $("#npSess").onclick = () => npSession(p);
  if ($("#pMore")) $("#pMore").onclick = () => npRemove(p);
  if ($("#rmNow")) $("#rmNow").onclick = () => npRemove(p);
  $("#main").querySelectorAll("[data-restore]").forEach(b => b.onclick = async () => {
    try { await api("/api/project/restore", { id: b.dataset.restore }); await loadOverview(); toast("已恢复"); viewProject(id, tab); }
    catch (e) { toast("没恢复成：" + e.message); }
  });
  if ($("#npUpBtn")) $("#npUpBtn").onclick = () => npUpload(p.id, () => viewProject(id, tab));
  if ($("#npFiles")) $("#npFiles").onclick = () => hubFiles.open({ pid: p.id, pickLabel: "带上开新会话", onPick: rs => npSession(p, hubFiles.say(rs, { pid: p.id })) });
  if ($("#reveal")) $("#reveal").onclick = () => api("/api/reveal", { path: p.root }).catch(e => toast(e.message));
  $("#sumSw").onchange = async e => {
    try { await api("/api/project/summaries", { id, on: e.target.checked }); toast(e.target.checked ? "已开启这个项目的会话摘要" : "已关闭这个项目的会话摘要"); }
    catch (x) { toast("失败：" + x.message); e.target.checked = !e.target.checked; }
  };
  if ($("#confirm")) $("#confirm").onclick = async () => {
    try { await api("/api/project/confirm", { root: p.root }); await loadOverview(); toast("已收入"); go("#/"); }
    catch (e) { toast("失败：" + e.message); }
  };
}

/* ---------- 会话 ---------- */
function renderMsgs(rows, hitSeq) {
  let out = "", tools = [];
  const flush = () => {
    if (!tools.length) return;
    out += `<details class="tools"><summary>⚙ ${tools.length} 次工具调用</summary><ol>${tools.map(t => `<li title="${esc(t)}">${esc(t)}</li>`).join("")}</ol></details>`;
    tools = [];
  };
  for (const m of rows) {
    if (m.role === "tool") { tools.push(m.text); continue; }
    flush();
    const hit = m.seq === hitSeq ? " hit" : "";
    const ts = m.ts ? `<span class="ts">${fmt(m.ts)}</span>` : "";
    if (m.role === "user") out += `<div class="msg user${hit}" id="m${m.seq}">${ts}${esc(m.text)}</div>`;
    else if (m.role === "note") out += `<div class="msg note${hit}" id="m${m.seq}">${esc(m.text)}</div>`;
    else out += `<div class="msg ${m.role} md${hit}" id="m${m.seq}">${ts}${md(m.text)}</div>`;
  }
  flush();
  return out;
}
function summaryCard(sm) {
  if (!sm) return `<div class="summary empty-s"><span class="sub">还没有摘要（会话闲置 2 小时后自动生成，或者</span><button class="btn ghost" id="resum">现在生成</button><span class="sub">）</span></div>`;
  const sec = (k, h) => (sm[k] || []).length ? `<div><h4>${h}</h4><ul>${sm[k].map(x => `<li>${esc(x)}</li>`).join("")}</ul></div>` : "";
  return `<div class="summary">
    <div class="row"><b>${esc(sm.title || "")}</b><span class="spacer"></span>
      <span class="sub">${sm.stale ? "会话之后有更新 · " : ""}${esc(sm.model)} · ${ago(sm.at)}</span>
      <a href="#" id="sumfile" class="sub">摘要文件</a><button class="btn ghost" id="resum">重写摘要</button></div>
    ${sm.topic ? `<div class="topic">${esc(sm.topic)}</div>` : ""}
    <div class="sgrid">${sec("points", "要点")}${sec("decisions", "决定")}${sec("outputs", "产出")}${sec("todo", "待办")}</div>
  </div>`;
}
/* 手机上打开会话直接看最新（往上滑再接着加载更早的）；电脑上从头看（摘要在最上面）。离底部远了出「↓ 最新」 */
const SESS_TOUCH = matchMedia("(pointer: coarse)").matches;
const SESS_PAGE = 120;
async function viewSession(key, seq, latest) {
  latest = latest ?? (seq == null && SESS_TOUCH);
  const start = seq != null ? Math.max(0, seq - 30) : latest ? -SESS_PAGE : undefined;
  const nav = VIEW.nav, r = await api(`/api/session/${enc(key)}${start != null ? "?start=" + start : ""}`);
  if (nav !== VIEW.nav) return;
  const s = r.session;
  renderSide(s.project_id);
  const files = r.files.filter(f => f.path);
  $("#main").innerHTML = `<div class="reader">
    <div class="row"><a class="back" href="#/p/${enc(s.project_id)}?tab=sessions" data-back>← 返回</a><span class="badge"><span class="dot ${s.agent}"></span>${AG[s.agent] || s.agent}</span>
      ${r.project ? `<a class="badge" href="#/p/${enc(r.project.id)}">· ${esc(r.project.name)}</a>` : ""}</div>
    <h1 style="margin-top:6px">${esc(s.title)}</h1>
    <div class="sub">${fmt(s.started)}${s.started ? " → " : ""}${fmt(s.updated)}${s.n_user != null ? ` · ${s.n_user} 轮` : ""} · ${esc(s.cwd || "")}</div>
    <div class="row" style="margin-top:12px">
      ${s.resume ? `<button class="btn primary" id="resume">在终端继续这个会话</button><button class="btn" id="copy">复制命令</button>` : `<span class="sub">这个会话只能在 Antigravity 里继续</span>`}
      ${s.cwd ? `<button class="btn ghost" id="reveal">打开工作目录</button>` : ""}
    </div>
    ${summaryCard(r.summary)}
    ${files.length ? `<details class="files"><summary>这次会话改过的文件（${files.length}）</summary><ul>${files.map(f => `<li>${esc(f.action)} · <a href="#" data-p="${esc(f.path)}">${esc(f.path)}</a></li>`).join("")}</ul></details>` : ""}
    <div class="more" id="earlierBox"></div>
    <div class="msgs" id="msgs">${renderMsgs(r.messages, seq)}</div>
    <div class="more" id="moreBox"></div>
    <button class="tolatest" id="toLatest" hidden title="回到最新">↓ 最新</button></div>`;
  let firstSeq = r.messages.length ? r.messages[0].seq : null;
  const main = $("#main");
  const setEarlier = () => {
    const box = $("#earlierBox"); if (!box) return;
    box.innerHTML = r.min_seq != null && firstSeq != null && firstSeq > r.min_seq ? `<button class="btn" id="earlier">加载更早的消息</button>` : "";
    if ($("#earlier")) $("#earlier").onclick = loadEarlier;
  };
  let loadingEarlier = false;
  async function loadEarlier() {          // 往前接着加载，停在原来看的位置（不跳回开头）
    if (loadingEarlier || firstSeq == null || firstSeq <= r.min_seq) return;
    loadingEarlier = true;
    try {
      const from = Math.max(r.min_seq, firstSeq - SESS_PAGE);
      const n = await api(`/api/session/${enc(key)}?start=${from}&limit=${firstSeq - from}`);
      const keep = main.scrollHeight - main.scrollTop;
      $("#msgs").insertAdjacentHTML("afterbegin", renderMsgs(n.messages));
      firstSeq = n.messages.length ? n.messages[0].seq : r.min_seq;
      setEarlier();
      main.scrollTop = main.scrollHeight - keep;
    } finally { loadingEarlier = false; }
  }
  setEarlier();
  let lastSeq = r.messages.length ? r.messages[r.messages.length - 1].seq : -1;
  const setMore = () => {
    $("#moreBox").innerHTML = lastSeq < r.max_seq ? `<button class="btn" id="more">加载更多</button>` : (r.messages.length ? `<span class="sub">— 完 —</span>` : `<span class="sub">没有可显示的消息</span>`);
    if ($("#more")) $("#more").onclick = async () => {
      const n = await api(`/api/session/${enc(key)}?start=${lastSeq + 1}`);
      $("#msgs").insertAdjacentHTML("beforeend", renderMsgs(n.messages));
      if (n.messages.length) lastSeq = n.messages[n.messages.length - 1].seq; else lastSeq = r.max_seq;
      setMore();
    };
  };
  setMore();
  // 「↓ 最新」：离底部超过一屏才出现；没加载到最后的话直接换成最后一页
  const tl = $("#toLatest");
  const onScroll = () => {
    if (!document.body.contains(tl)) return main.removeEventListener("scroll", onScroll);
    tl.hidden = main.scrollHeight - main.scrollTop - main.clientHeight < Math.max(400, main.clientHeight);
    if (latest && main.scrollTop < 300 && $("#earlier")) loadEarlier();      // 看最新模式：滑到顶自动接着往前加载
  };
  main.addEventListener("scroll", onScroll, { passive: true });
  tl.onclick = async () => {
    if (lastSeq < r.max_seq) { await viewSession(key, null, true); return; }
    main.scrollTo({ top: main.scrollHeight, behavior: "smooth" });
  };
  if ($("#resum")) $("#resum").onclick = async () => {
    const b = $("#resum"); b.disabled = true; b.textContent = "生成中…";
    try { const x = await api("/api/summarize", { key }); if (x.error) throw new Error(x.error); toast("摘要已更新"); viewSession(key, seq); }
    catch (e) { toast("没生成：" + e.message); b.disabled = false; b.textContent = "重写摘要"; }
  };
  if ($("#sumfile")) $("#sumfile").onclick = e => { e.preventDefault(); api("/api/reveal", { path: r.summary.path }).catch(x => toast(x.message)); };
  if ($("#resume")) $("#resume").onclick = async () => {
    try { await api("/api/resume", { key }); toast("已在终端打开"); } catch (e) { toast("没打开：" + e.message); }
  };
  if ($("#copy")) $("#copy").onclick = async () => {
    const cmd = `cd '${(s.cwd || "").replace(/'/g, "'\\''")}' && ${s.resume}`;
    await navigator.clipboard.writeText(cmd).then(() => toast("已复制"), () => prompt("复制这条命令", cmd));
  };
  if ($("#npSess")) $("#npSess").onclick = () => npSession(p);
  if ($("#pMore")) $("#pMore").onclick = () => npRemove(p);
  if ($("#rmNow")) $("#rmNow").onclick = () => npRemove(p);
  $("#main").querySelectorAll("[data-restore]").forEach(b => b.onclick = async () => {
    try { await api("/api/project/restore", { id: b.dataset.restore }); await loadOverview(); toast("已恢复"); viewProject(id, tab); }
    catch (e) { toast("没恢复成：" + e.message); }
  });
  if ($("#npUpBtn")) $("#npUpBtn").onclick = () => npUpload(p.id, () => viewProject(id, tab));
  if ($("#reveal")) $("#reveal").onclick = () => api("/api/reveal", { path: s.cwd }).catch(e => toast(e.message));
  $("#main").querySelectorAll(".files a").forEach(a => a.onclick = e => { e.preventDefault(); api("/api/reveal", { path: a.dataset.p }).catch(x => toast(x.message)); });
  if (seq != null) { const el = document.getElementById("m" + seq); if (el) el.scrollIntoView({ block: "center" }); }
  else if (latest) { window.KEEP_SCROLL = true; main.scrollTop = main.scrollHeight; setTimeout(() => { main.scrollTop = main.scrollHeight; }, 150); }
  onScroll();
}

/* ---------- 搜索 ---------- */
async function viewSearch(q) {
  renderSide(null);
  $("#q").value = q;
  $("#main").innerHTML = `<div class="empty">搜索中…</div>`;
  const nav = VIEW.nav, r = await api(`/api/search?q=${enc(q)}`);
  if (nav !== VIEW.nav) return;
  const snip = s => esc(s).replace(/\x02/g, "<mark>").replace(/\x03/g, "</mark>");
  $("#main").innerHTML = `<h1>搜索「${esc(q)}」</h1><div class="sub" style="margin-bottom:16px">${r.length} 个会话</div>` +
    (r.map(h => `<div class="hit-s">
      <div class="row"><span class="badge"><span class="dot ${h.agent}"></span>${AG[h.agent] || h.agent}</span><a class="t" href="#/s/${enc(h.key)}">${esc(h.title)}</a>
        <span class="spacer"></span><span class="sub">${esc(h.project_name || "")} · ${fmt(h.updated)}</span></div>
      ${h.hits.filter(x => x.seq !== -1).map(x => x.seq >= 0 ? `<a class="snip" href="#/s/${enc(h.key)}?seq=${x.seq}">${snip(x.snippet)}</a>` : `<a class="snip" href="#/s/${enc(h.key)}"><span class="tag">摘要</span>${snip(x.snippet)}</a>`).join("")}
      ${h.count > 3 ? `<div class="sub" style="padding:2px 6px">共 ${h.count} 处</div>` : ""}</div>`).join("") || `<div class="empty">没有找到。两个字的词也能搜；可以用空格分开多个词。</div>`);
}

/* ---------- 路由 ---------- */
/* 后退回到原来的位置：记下每个页面离开时的滚动位置；浏览器后退/前进时恢复，点链接进入的新页面从顶部开始。 */
const SCROLL = {};
let navByLink = false, navDepth = 0;
document.addEventListener("click", e => {
  const a = e.target.closest("a[href^='#']");
  if (!a) return;
  if (a.hasAttribute("data-back") && navDepth > 0) { e.preventDefault(); history.back(); return; }
  navByLink = true;
}, true);
function go(hash) { navByLink = true; location.hash = hash; }
function hashParts() { const [path, qs] = (location.hash.slice(1) || "/").split("?"); return [path, new URLSearchParams(qs || "")]; }
async function route(restore) {
  const [path, params] = hashParts(), nav = ++VIEW.nav;
  for (const p of VIEW.old.keys()) if (p !== OVP) VIEW.old.delete(p);       // 换了页面：上一页的旧内容不用管了（总览侧栏还用着）
  VIEW.dirty = VIEW.manual = VIEW.fail = false; viewBar();
  if (path !== "/search") { const qi = $("#q"); if (qi.value) qi.value = ""; }     // 离开搜索页，搜索词跟着清掉
  try {
    if (!OV) OV = await apiView(OVP);
    await renderRoute(path, params);
    if (nav !== VIEW.nav) return;
    const saved = SCROLL[location.hash || "#/"];
    if (restore && saved != null) { $("#main").scrollTop = saved; setTimeout(() => { $("#main").scrollTop = saved; }, 120); }
    else if (!params.has("seq") && !window.KEEP_SCROLL) $("#main").scrollTop = 0;      // 会话「看最新」自己定了位置
    window.KEEP_SCROLL = false;
  } catch (e) {
    if (nav !== VIEW.nav) return;
    if (!e.status && VIEW.old.size) {              // 存着的旧内容画不出来（换过版本、格式变了）：清掉，重新取
      await HUB_CACHE.clear(); VIEW.old.clear(); OV = null; return route(restore);
    }
    VIEW.fail = e.status >= 500;                   // 没连上：连上后自动再来一次
    $("#main").innerHTML = `<div class="empty">${e.offline ? `${esc(e.message)}，这一页这台设备上没有存过。连上后自动打开。` : `出错了：${esc(e.message)}`}</div>`;
  }
}
async function renderRoute(path, params) {
  {
    document.onkeydown = null;
    if (path === "/quick" || path === "/p/quick") return await viewQuick();
    if (path === "/flow") return await viewFlow();
    if (path === "/portal") return await viewPortal();
    if (path.startsWith("/p/")) return await viewProject(decodeURIComponent(path.slice(3)), params.get("tab"));
    if (path.startsWith("/i/")) { const [pid, iid] = path.slice(3).split("/").map(decodeURIComponent); return await viewItem(pid, iid); }
    if (path === "/recent" || path === "/inbox") return await viewRecent();
    if (path.startsWith("/s/")) return await viewSession(decodeURIComponent(path.slice(3)), params.has("seq") ? +params.get("seq") : null);
    if (path === "/search") return await viewSearch(params.get("q") || "");
    await fileBase();
    return viewHome();
  }
}
$("#searchForm").onsubmit = e => { e.preventDefault(); const q = $("#q").value.trim(); if (q) go(`#/search?q=${enc(q)}`); };
$("#scanBtn").onclick = async () => {
  const b = $("#scanBtn"); b.disabled = true; b.textContent = "扫描中…";
  try { const r = await api("/api/scan", {}); toast(`扫描完成：更新 ${r.stats.indexed || 0} 个会话`); await loadOverview(); route(); }
  catch (e) { toast("扫描失败：" + e.message); }
  b.disabled = false; b.textContent = "扫描";
};
window.addEventListener("hashchange", e => {
  SCROLL[new URL(e.oldURL).hash || "#/"] = $("#main").scrollTop;
  const back = !navByLink;
  navByLink = false;
  navDepth = back ? Math.max(0, navDepth - 1) : navDepth + 1;
  route(back);
});
/* 侧栏整体收起 */
document.body.classList.toggle("side-off", localStorage.getItem("hub.side") === "0");
/* 窄屏（手机）：侧栏是抽屉，点按钮拉出，选了就收回 */
const NARROW = matchMedia("(max-width: 760px)");
$("#sideBtn").onclick = () => {
  if (NARROW.matches) return document.body.classList.toggle("side-open");
  const off = document.body.classList.toggle("side-off"); localStorage.setItem("hub.side", off ? "0" : "1");
};
$("#side").addEventListener("click", e => { if (NARROW.matches && e.target.closest("a")) document.body.classList.remove("side-open"); });
$(".layout").addEventListener("click", e => { if (document.body.classList.contains("side-open") && !e.target.closest("#side")) document.body.classList.remove("side-open"); }, true);
let ovAt = Date.now();
setInterval(async () => {
  if (window.HUB_CACHE) { if (HUB_CACHE.pushed() && Date.now() - ovAt < 300e3) return; ovAt = Date.now(); return viewRefresh(OVP); }      // 有推送：变了才取，五分钟兜底
  try { await loadOverview(); renderSide(); } catch (e) {}
}, 60000);
if (window.HUB_READY) HUB_READY.then(() => route()); else route();       // 远程：脚本是陆续装上的，内容又可能马上就有 → 等装齐再画
