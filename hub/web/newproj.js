"use strict";
/* 新建项目、项目里开新会话、上传文件（2026-12-04 用户定，按助手方案）。
   新建：文件夹 + 简短 AGENTS.md + input/；远程只能选列出的位置，本机还能在访达里选。
   新会话：Mac 上新开 Terminal 跑官方 CLI（经别名就是 hub run）；在手机上开的，自动接上网页终端。
   上传：分块（512KB）经接口写进项目的 input/，同名不覆盖。 */
const NP_CHUNK = 512 * 1024, NP_MAX = 100 * 1024 * 1024;
const NP_UPLOADED = {};          // 项目编号 → 这次打开页面后上传的文件（开新会话时带上）

function npModal(title, inner) {
  const m = document.createElement("div");
  m.className = "np-mask";
  m.innerHTML = `<div class="np" role="dialog" aria-label="${esc(title)}"><div class="np-h"><b>${esc(title)}</b><span class="spacer"></span><button class="btn ghost np-x" aria-label="关闭">✕</button></div>${inner}</div>`;
  document.body.appendChild(m);
  const close = () => m.remove();
  m.querySelector(".np-x").onclick = close;
  /* 别把写了一半的内容关掉（2026-12-06 用户：Windows 上写了半天，弹窗两次莫名消失）：
     ① 在框里按下鼠标拖选、松手落在框外，click 落在遮罩上——只有按下和松开都在遮罩上才算「点框外」；
     ② 中文输入法按 Esc 是取消候选字，不是关窗；③ 已经写了字时，点框外、按 Esc 都不关，只认 ✕。 */
  const typed = () => [...m.querySelectorAll("textarea, input:not([type=checkbox])")].some(x => x.value.trim() && x.value !== x.defaultValue);
  let downOnMask = false;
  m.addEventListener("mousedown", e => { downOnMask = e.target === m; });
  m.addEventListener("click", e => {
    if (e.target !== m || !downOnMask) return;
    if (typed()) return toast("内容还在，要关掉请点右上角 ✕");
    close();
  });
  m.addEventListener("keydown", e => {
    if (e.key !== "Escape" || e.isComposing || e.keyCode === 229) return;
    if (typed()) return toast("内容还在，要关掉请点右上角 ✕");
    close();
  });
  return { m, close, $: s => m.querySelector(s) };
}

/* ---------- 新建项目 ---------- */
async function npNewProject() {
  let info;
  try { info = await api("/api/project/parents"); } catch (e) { return toast("取不到可选位置：" + e.message); }
  const last = localStorage.getItem("hub.np.parent");
  const opts = info.parents.map(p => `<option value="${esc(p.path)}"${p.path === last ? " selected" : ""}>${esc(p.label)}</option>`).join("")
    + (info.local ? `<option value="__pick">其他位置…（在访达里选）</option>` : "");
  const d = npModal("新建项目", `
    <label class="np-f"><span>项目名</span><input id="npName" maxlength="80" placeholder="比如：杭州某酒店方案" autocomplete="off"></label>
    <label class="np-f"><span>一句话背景 <i class="sub">（写进 AGENTS.md，可以以后再补）</i></span><textarea id="npDesc" rows="2" placeholder="做什么、给谁、什么时候要"></textarea></label>
    <label class="np-f"><span>建在</span><select id="npParent">${opts}</select></label>
    <div class="sub np-hint">会建：文件夹、AGENTS.md、input/（上传的文件默认放这里）${info.local ? "" : "。远程只能建在列出的位置里"}</div>
    <div class="np-b"><span class="sub" id="npWhere"></span><span class="spacer"></span><button class="btn primary" id="npGo">新建</button></div>`);
  const sel = d.$("#npParent"), name = d.$("#npName");
  let picked = null;
  const where = () => { const p = sel.value === "__pick" ? picked : sel.value; d.$("#npWhere").textContent = p && name.value.trim() ? `${p}/${name.value.trim()}` : ""; };
  sel.onchange = async () => {
    if (sel.value !== "__pick") return where();
    try {
      const r = await api("/api/project/pick", {});
      if (!r.path) { sel.selectedIndex = 0; return where(); }
      if (r.error) { toast(r.error); sel.selectedIndex = 0; return where(); }
      picked = r.path;
      const o = document.createElement("option"); o.value = r.path; o.textContent = r.path; o.selected = true;
      sel.insertBefore(o, sel.querySelector('[value="__pick"]'));
    } catch (e) { toast(e.message); sel.selectedIndex = 0; }
    where();
  };
  name.oninput = where; where(); name.focus();
  const go_ = async () => {
    const btn = d.$("#npGo"); if (btn.disabled) return;
    if (!name.value.trim()) return toast("写个项目名");
    btn.disabled = true;
    try {
      const r = await api("/api/project/new", { parent: sel.value, name: name.value.trim(), desc: d.$("#npDesc").value.trim() });
      localStorage.setItem("hub.np.parent", sel.value);
      d.close(); await loadOverview(); toast("项目已建好"); go(`#/p/${enc(r.id)}`);
    } catch (e) { toast("没建成：" + e.message); btn.disabled = false; }
  };
  d.$("#npGo").onclick = go_;
  name.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); go_(); } };
}

/* ---------- 上传 ---------- */
function npUpload(pid, after) {
  const inp = document.createElement("input");
  inp.type = "file"; inp.multiple = true;
  inp.onchange = async () => {
    const files = [...inp.files]; if (!files.length) return;
    const big = files.filter(f => f.size > NP_MAX);
    if (big.length) toast(`超过 100MB 的先不传：${big.map(f => f.name).join("、")}`);
    const todo = files.filter(f => f.size <= NP_MAX);
    if (!todo.length) return;
    const bar = npBar();
    const done = [];
    let sent = 0; const total = todo.reduce((a, f) => a + f.size, 0) || 1;
    for (const f of todo) {
      const up = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
      try {
        let off = 0, r = null;
        do {
          const blob = f.slice(off, off + NP_CHUNK), buf = await blob.arrayBuffer();
          const q = `pid=${enc(pid)}&name=${enc(f.name)}&up=${up}&off=${off}&total=${f.size}`;
          const res = await fetch(`/api/upload?${q}`, { method: "POST", headers: { "X-Hub": "1", "Content-Type": "application/octet-stream" }, body: buf });
          r = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(r.error || res.status);
          off += buf.byteLength; sent += buf.byteLength;
          bar.set(sent / total, `${f.name}（${done.length + 1}/${todo.length}）`);
        } while (!r.done);
        done.push(r.rel);
      } catch (e) { toast(`${f.name} 没传上：${e.message}`); }
    }
    bar.end();
    if (!done.length) return;
    (NP_UPLOADED[pid] ||= []).push(...done);
    toast(`已放进 ${done.length === 1 ? done[0] : `input/（${done.length} 个文件）`}`);
    if (after) after(done);
  };
  inp.click();
}
function npBar() {
  const b = document.createElement("div"); b.className = "np-bar";
  b.innerHTML = `<div class="np-bar-t">上传中…</div><div class="np-bar-p"><i></i></div>`;
  document.body.appendChild(b);
  return { set(p, t) { b.querySelector("i").style.width = Math.round(p * 100) + "%"; b.querySelector(".np-bar-t").textContent = "上传 " + t; }, end() { b.remove(); } };
}

/* ---------- 新会话 ---------- */
function npSession(p) {
  const files = NP_UPLOADED[p.id] || [];
  const lastAg = localStorage.getItem("hub.quick.agent") || "claude";
  const pre = files.length ? `我刚把这些文件放进了项目：${files.join("、")}。\n` : "";
  // 草稿：每个项目一份，边写边存；弹窗不管怎么关掉，再点「新会话」都还在，开成功才清
  const dkey = "hub.np.draft." + p.id, draft = localStorage.getItem(dkey) || "";
  const d = npModal(`在「${p.name}」开新会话`, `
    <textarea id="npText" rows="4" placeholder="第一句话（可以不写，开空白对话）">${esc(draft ? (pre && !draft.includes(pre.trim()) ? draft.replace(/\s*$/, "\n") + pre : draft) : pre)}</textarea>
    <div class="qk-bar" style="margin-top:10px">
      <div class="qk-seg">${QK_AGENTS.map(([k, n]) => `<button class="qk-ag${k === lastAg ? " on" : ""}" data-ag="${k}"><span class="dot ${QK_DOT[k]}"></span>${n}</button>`).join("")}</div>
      <span class="spacer"></span>
      <button class="btn" id="npUp" title="传到 input/，传完自动写进上面这句话">传文件</button>
      <button class="qk-send" id="npStart">开始</button>
    </div>
    <div class="sub np-hint">${REMOTE ? "会在 Mac 上新开 Terminal，开好后这里自动接上网页终端" : "会新开 Terminal 窗口，工作目录是项目文件夹"}</div>`);
  let agent = lastAg;
  const ta = d.$("#npText");
  ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
  const save = () => { if (ta.value.trim()) localStorage.setItem(dkey, ta.value); else localStorage.removeItem(dkey); };
  ta.addEventListener("input", save);
  if (draft) toast("接着上次没发出去的草稿写");
  d.m.querySelectorAll(".qk-ag").forEach(b => b.onclick = () => {
    agent = b.dataset.ag; localStorage.setItem("hub.quick.agent", agent);
    d.m.querySelectorAll(".qk-ag").forEach(x => x.classList.toggle("on", x === b));
  });
  d.$("#npUp").onclick = () => npUpload(p.id, rels => {
    ta.value = (ta.value.trim() ? ta.value.replace(/\s*$/, "\n") : "") + `我刚把这些文件放进了项目：${rels.join("、")}。\n`;
    ta.focus(); save();
  });
  const start = async () => {
    const btn = d.$("#npStart"); if (btn.disabled) return;
    btn.disabled = true;
    const before = new Set(((LIVE.data && LIVE.data.agents) || []).map(a => a.pid));
    try {
      const r = await api("/api/project/session", { pid: p.id, agent, text: ta.value.trim() });
      delete NP_UPLOADED[p.id]; localStorage.removeItem(dkey);
      d.close();
      if (!REMOTE) return toast("已新开 Terminal 窗口");
      toast("Mac 上已开 Terminal，等它启动…");
      npAttach(r.cwd, before);
    } catch (e) { toast("没开成：" + e.message); btn.disabled = false; }
  };
  d.$("#npStart").onclick = start;
  ta.onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); start(); } };
}
/* 远程：等新会话出现在在线面板（工作目录 = 项目、经 hub run 启动、之前没有），接上网页终端 */
async function npAttach(cwd, before) {
  const t0 = Date.now();
  while (Date.now() - t0 < 25000) {
    await new Promise(r => setTimeout(r, 1500));
    let data; try { data = await api("/api/live"); } catch { continue; }
    const a = (data.agents || []).find(x => x.remote && x.cwd === cwd && !before.has(x.pid));
    if (a) { LIVE.data = data; if (window.rcOpen) window.rcOpen(a.pid); return; }
  }
  toast("Mac 上的会话还没出现：稍后在首页在线面板里点它");
}


/* ---------- 移除项目（2026-12-05 用户定）：只动中台登记，会话不删、归「已删除的项目」可撤销；
   文件夹还在时可选「同时移到废纸篓」（只在本机，要输入项目名）。 */
const npSize = n => n >= 1 << 30 ? (n / (1 << 30)).toFixed(1) + " GB" : n >= 1 << 20 ? (n / (1 << 20)).toFixed(1) + " MB" : Math.ceil(n / 1024) + " KB";
async function npRemove(p) {
  let info;
  try { info = await api("/api/project/remove-info", { id: p.id }); } catch (e) { return toast(e.message); }
  const st = info.stats;
  const trashRow = info.exists ? (info.can_trash ? `
    <label class="np-chk"><input type="checkbox" id="rmTrash"> 同时把项目文件夹移到废纸篓
      <span class="sub">（${st.files}${st.more ? "+" : ""} 个文件，${npSize(st.bytes)}；能从废纸篓找回）</span></label>
    <label class="np-f" id="rmConfirmBox" hidden><span>输入项目名「${esc(info.name)}」确认</span><input id="rmConfirm" autocomplete="off"></label>`
    : `<div class="sub np-hint">文件夹还在${REMOTE ? "；删文件夹只能在 Mac 上操作" : info.why ? `；${esc(info.why)}` : ""}。</div>`)
    : `<div class="sub np-hint">项目文件夹已经不在了。</div>`;
  const d = npModal(`删除项目「${info.name}」`, `
    <p style="margin:4px 0 8px">从中台里删掉，列表里不再出现。各家 agent 的会话记录不会删（以后还能接着聊）；总览页最底下「已删除的项目」里可以恢复。</p>
    ${trashRow}
    <div class="np-b"><span class="spacer"></span><button class="btn" id="rmNo">取消</button><button class="btn danger" id="rmGo">删除</button></div>`);
  const tr = d.$("#rmTrash");
  if (tr) tr.onchange = () => { d.$("#rmConfirmBox").hidden = !tr.checked; d.$("#rmGo").textContent = tr.checked ? "删除（含文件夹）" : "删除"; if (tr.checked) d.$("#rmConfirm").focus(); };
  d.$("#rmNo").onclick = d.close;
  d.$("#rmGo").onclick = async () => {
    const btn = d.$("#rmGo"); if (btn.disabled) return;
    const trash = !!(tr && tr.checked), confirm = trash ? d.$("#rmConfirm").value.trim() : "";
    if (trash && confirm !== info.name) return toast("输入的项目名对不上");
    btn.disabled = true;
    try {
      await api("/api/project/remove", { id: p.id, trash, confirm });
      d.close(); await loadOverview(); toast(trash ? "已删除，文件夹在废纸篓里" : "已删除"); go("#/");
    } catch (e) { toast("没删成：" + e.message); btn.disabled = false; }
  };
}
