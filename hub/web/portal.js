"use strict";
/* 传送门（可选，装了才出现）：手机聊天应用 ↔ 这台电脑的收发台，例如 wechat-intake 技能的「AI传送门」。
   中台只做三件事：看状态和收发记录；你亲手点发送时投发送单（文件、文字、成果）；本机上复制收到的文字、在访达中显示。
   凭据和真正的收发都在传送门程序里，中台不碰。 */
let PT = null, ptTimer = null;
const PT_KIND = { text: "文字", image: "图片", file: "文件", voice: "语音", video: "视频", unsupported: "不支持", label: "标签" };
const ptSize = n => n == null ? "" : n >= 1 << 20 ? (n / (1 << 20)).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";

async function portalLoad() {
  try { PT = await api("/api/portal"); } catch (e) { PT = { installed: false }; }
  return PT;
}
function portalProblem(s) {
  if (!s) return "";
  if (!s.online) return "传送门没在运行";
  if (s.login_state && s.login_state !== "ok") return "登录失效，需要重新扫码";
  if (s.credential_state && s.credential_state !== "ok") return "取不到凭据";
  return "";
}
/* 侧栏入口：装了才有；有问题标红 !，出件箱有排队标数字 */
function portalSide(cur) {
  if (!PT || !PT.installed) return "";
  const s = PT.status || {}, bad = portalProblem(s), t = (PT.triage || []).length, n = s.outbox_pending || 0;
  const b = bad ? `<span class="lv-b w" title="${esc(bad)}">!</span>` : t ? `<span class="lv-b" title="${t} 个批次待分拣">${t}</span>`
    : n ? `<span class="lv-b" title="出件箱排队 ${n} 件">${n}</span>` : "";
  return `<a href="#/portal" class="${cur === "portal" ? "on" : ""}">${typeof sideIco === "function" ? sideIco("portal") : ""}<span class="nm">${esc(PT.name)}</span>${b}</a>`;
}
function ptWindow(s) {
  if (s.window_open && s.reply_quota_left === 0) return `这一轮回复条数用完了（每次最多回 10 条）：在手机上给${esc(PT.name)}随便发个字就接着发`;
  if (s.window_open) return `回复窗口开着，到 ${fmt(s.window_until)}${s.reply_quota_left != null ? `，这一轮还能回 ${s.reply_quota_left} 条` : ""}`;
  return `回复窗口已关：发出的东西会排队，在手机上给${esc(PT.name)}随便发个字就补发`;
}
function ptStatus(s) {
  const bad = portalProblem(s);
  return `<div class="card pt-st${bad ? " bad" : ""}">
    <div class="row"><span class="pt-dot${bad ? "" : " on"}"></span><b>${bad ? esc(bad) : "在线"}</b><span class="sub">${ptWindow(s)}</span></div>
    <div class="sub">出件箱排队 ${s.outbox_pending || 0} 件 · 最近收到 ${s.last_inbound_at ? fmt(s.last_inbound_at) : "—"} · 最近发出 ${s.last_outbound_at ? fmt(s.last_outbound_at) : "—"}${s.current_batch && s.current_batch.dir ? ` · 正在收：${esc(s.current_batch.label ? "#" + s.current_batch.label : "未归类")}` : ""}</div>
    ${bad === "登录失效，需要重新扫码" ? `<div class="sub">在终端运行 <code>wxintake.py login</code>，用手机微信扫 Mac 上弹出的二维码。</div>` : ""}
  </div>`;
}
function ptSendBox() {
  if (REMOTE) return `<div class="card pt-send" id="ptMac">
    <div class="row"><b>发到 Mac</b><span class="sub">放进 Mac 剪贴板，到电脑上 ⌘V 就能贴</span></div>
    <textarea id="ptMacText" rows="3" placeholder="一段文字；也可以直接粘贴截图"></textarea>
    <div class="row"><span class="sub" id="ptProg"></span><span class="spacer"></span><button class="btn ghost" id="ptMacImg">选图片</button><input type="file" id="ptMacFile" accept="image/*" hidden><button class="btn primary" id="ptMacSend">放进 Mac 剪贴板</button></div>
  </div>`;
  return `<div class="card pt-send" id="ptDrop">
    <div class="row"><b>发到手机</b><span class="sub">把文件或照片拖到这里，或</span><button class="btn" id="ptPick">选文件</button><input type="file" id="ptFile" multiple hidden></div>
    <textarea id="ptText" rows="3" placeholder="一段文字，发到${esc(PT.name)}"></textarea>
    <div class="row"><span class="sub" id="ptProg"></span><span class="spacer"></span><button class="btn ghost" id="ptClip">发送剪贴板</button><button class="btn primary" id="ptSendT">发送文字</button></div>
  </div>`;
}
/* 待分拣：没对上项目的批次，归入某个项目（之后那个项目的 agent 拉取时复制）或忽略。手机上也能点。 */
function ptTriage() {
  const ts = PT.triage || [];
  if (!ts.length) return "";
  const opts = (PT.projects || []).map(p => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
  return `<h2>待分拣 <span class="sub">${ts.length} 个批次没对上项目</span></h2>
    <div class="sub">归给某个项目后，那个项目的 agent 下次「拉微信资料」时会拿到；测试和无关的点忽略，不会再出现在任何地方（文件保留）。</div>
    ${ts.map(b => `<div class="card pt-tri" data-batch="${esc(b.batch_id)}"><div class="row"><b>${b.label ? "#" + esc(b.label) : "未归类"}</b><span class="sub">批次 ${esc(b.batch_id)} · ${fmt(b.opened_at)} · ${b.item_count} 条</span>${!REMOTE ? `<span class="spacer"></span><button class="btn ghost" data-tri-open="${esc(b.dir)}">打开文件夹</button>` : ""}</div>
      <div class="row"><select class="pt-sel"><option value="">归入项目…</option>${opts}</select><button class="btn primary" data-tri="assign">归入</button><span class="spacer"></span><button class="btn ghost" data-tri="skip">忽略</button></div></div>`).join("")}`;
}
function ptItem(e, it) {
  const name = it.file || "", local = !REMOTE && name;
  const ops = local ? `${it.kind === "text" ? `<button class="btn ghost" data-copy="${esc(name)}">复制</button>` : ""}<button class="btn ghost" data-reveal="${esc(name)}">在访达中显示</button>` : "";
  return `<li class="pt-i${it.status && it.status !== "ok" ? " bad" : ""}"><span class="pt-k">${PT_KIND[it.kind] || esc(it.kind)}</span><span class="pt-n">${esc(name || (it.status === "duplicate" ? "重复，已跳过" : it.status || ""))}</span><span class="sub">${ptSize(it.size)}</span><span class="spacer"></span>${ops}</li>`;
}
function ptEvent(e) {
  const t = `<span class="sub pt-t">${fmt(e.at, false)}</span>`;
  if (e.dir === "in") {
    const its = (e.items || []).filter(i => i.kind !== "label");
    return `<article class="pt-e in" data-b="${esc(e.batch_dir || "")}">${t}<div class="pt-b"><div class="row"><span class="pt-arrow">⬇ 收到</span><b>${e.label ? "#" + esc(e.label) : "未归类"}</b><span class="sub">批次 ${esc(e.batch || "")}</span>${!REMOTE && e.batch_dir ? `<span class="spacer"></span><button class="btn ghost" data-reveal="">打开批次文件夹</button>` : ""}</div><ul>${its.map(i => ptItem(e, i)).join("")}</ul></div></article>`;
  }
  if (e.dir === "out") {
    const fs = e.files || [], bad = e.status && e.status !== "sent";
    return `<article class="pt-e out${bad ? " bad" : ""}">${t}<div class="pt-b"><div class="row"><span class="pt-arrow">⬆ 发出</span><b>${esc(e.note || fs.map(f => f.name).join("、") || "文字")}</b><span class="sub">${esc([e.agent, e.project].filter(Boolean).join(" · "))}</span>${bad ? `<span class="tag">有失败</span>` : ""}</div>
      ${fs.length ? `<ul>${fs.map(f => `<li class="pt-i${f.status !== "sent" ? " bad" : ""}"><span class="pt-k">${f.status === "sent" ? "已送达" : "失败"}</span><span class="pt-n">${esc(f.name)}</span><span class="sub">${ptSize(f.size)}${f.error ? " · " + esc(f.error) : ""}</span></li>`).join("")}</ul>` : ""}</div></article>`;
  }
  const txt = { wake: "唤醒：回复窗口续上 24 小时", clip: `#贴 → Mac 剪贴板（${e.chars || 0} 字）`, pull: `归入项目 ${esc((e.project || "").split("/").pop())}（复制 ${e.copied || 0} 件）`, done: "批次标记为已处理" }[e.dir] || esc(e.dir);
  return `<article class="pt-e minor">${t}<div class="pt-b sub">${txt}</div></article>`;
}
function ptTimeline(evs) {
  if (!evs.length) return `<div class="empty">还没有收发记录。</div>`;
  let day = "", html = "";
  for (const e of evs) {
    const d = dayKey(e.at);
    if (d !== day) { day = d; html += `<h3 class="pt-day">${d}</h3>`; }
    html += ptEvent(e);
  }
  return html;
}

async function ptUpload(files, toMac) {
  const CHUNK = 512 * 1024, prog = $("#ptProg");
  for (const f of files) {
    const up = [...crypto.getRandomValues(new Uint8Array(10))].map(x => (x % 36).toString(36)).join("");
    let off = 0, last = null;
    try {
      do {
        const blob = f.slice(off, off + CHUNK);
        const r = await fetch(`/api/portal/upload?name=${enc(f.name || "截图.png")}&up=${up}&off=${off}&total=${f.size}${toMac ? "&to=mac" : ""}`, { method: "POST", headers: { "X-Hub": "1" }, body: blob });
        last = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(last.error || r.status);
        off += blob.size;
        if (prog) prog.textContent = `${f.name}：${Math.round(off / Math.max(1, f.size) * 100)}%`;
      } while (off < f.size);
      toast(toMac ? "图片已放进 Mac 剪贴板" : last && last.window_open === false ? `${f.name} 已排队：回复窗口关着，在手机上随便发个字就补发` : `${f.name} 已投递，几秒后到手机`);
    } catch (e) { toast(`${f.name} 没发出去：${e.message}`); }
  }
  if (prog) prog.textContent = "";
  ptRefresh();
}
async function ptSendText(text) {
  if (!text.trim()) return toast("是空的");
  try { const r = await api("/api/portal/send", { text }); toast(r.window_open === false ? "已排队：回复窗口关着，在手机上随便发个字就补发" : "已投递，几秒后到手机"); return true; }
  catch (e) { toast("没发出去：" + e.message); return false; }
}

let ptLast = "", ptRefresh = () => {};
async function viewPortal() {
  clearTimeout(ptTimer);
  await portalLoad();
  renderSide("portal");
  if (!PT.installed) { $("#main").innerHTML = `<h1>传送门</h1><div class="empty">这台电脑没有装传送门。</div>`; return; }
  $("#main").innerHTML = `<h1>${esc(PT.name)}</h1><div class="sub">手机聊天应用和这台电脑之间的收发台：手机上发给它的资料落到收件箱，这里和各个 agent 投的文件发到手机。</div>
    <div id="ptSt"></div><div id="ptTri"></div>${ptSendBox()}<h2>收发记录</h2><div id="ptTl"></div>`;
  ptLast = "";
  const draw = async () => {
    if (!$("#ptTl")) return;
    if (!document.hidden) {
      await portalLoad();
      if (!PT.installed) return;
      const html = ptTimeline(PT.events || []), st = ptStatus(PT.status || {});
      if ($("#ptSt")) $("#ptSt").innerHTML = st;
      const tri = ptTriage(), tb = $("#ptTri");
      if (tb && tb.dataset.h !== tri && !tb.contains(document.activeElement)) { tb.innerHTML = tri; tb.dataset.h = tri; }
      if (html !== ptLast && $("#ptTl")) { $("#ptTl").innerHTML = ptLast = html; }
      renderSide();
    }
    if ($("#ptTl")) ptTimer = setTimeout(draw, 5000);
  };
  ptRefresh = () => { clearTimeout(ptTimer); draw(); };
  $("#ptTri").addEventListener("click", async ev => {
    const b = ev.target.closest("button"); if (!b) return;
    const card = b.closest(".pt-tri"), batch = card && card.dataset.batch;
    if (b.dataset.triOpen) return api("/api/portal/reveal", { b: b.dataset.triOpen, f: "" }).catch(e => toast(e.message));
    const op = b.dataset.tri; if (!op) return;
    if (op === "assign" && !card.querySelector(".pt-sel").value) return toast("先选项目");
    if (op === "skip" && !b.dataset.sure) {                  // 再点一次才忽略，免得误触
      b.dataset.sure = "1"; b.textContent = "确定忽略？"; b.classList.add("danger");
      setTimeout(() => { delete b.dataset.sure; b.textContent = "忽略"; b.classList.remove("danger"); }, 5000); return;
    }
    b.disabled = true;
    try {
      const body = op === "assign" ? { batch, pid: card.querySelector(".pt-sel").value } : { batch };
      await api(`/api/portal/${op}`, body);
      toast(op === "assign" ? "已归入：那个项目下次拉取时会拿到" : "已忽略");
      ptRefresh();
    } catch (e) { toast(e.message); b.disabled = false; }
  });
  $("#ptTl").addEventListener("click", async ev => {
    const b = ev.target.closest("button"); if (!b) return;
    const batch = b.closest(".pt-e") && b.closest(".pt-e").dataset.b;
    if (b.dataset.copy) {
      try { const r = await api(`/api/portal/text?b=${enc(batch)}&f=${enc(b.dataset.copy)}`); await navigator.clipboard.writeText(r.text.replace(/\n$/, "")); toast("已复制"); }
      catch (e) { toast("复制失败：" + e.message); }
    } else if (b.dataset.reveal !== undefined) {
      api("/api/portal/reveal", { b: batch, f: b.dataset.reveal }).catch(e => toast(e.message));
    }
  });
  if (REMOTE) {
    const ta = $("#ptMacText"), pick = $("#ptMacFile");
    $("#ptMacImg").onclick = () => pick.click();
    pick.onchange = () => { const fs = [...pick.files]; pick.value = ""; if (fs.length) ptUpload(fs.slice(0, 1), true); };
    ta.addEventListener("paste", e => {
      const fs = [...((e.clipboardData && e.clipboardData.files) || [])].filter(f => f.type.startsWith("image/"));
      if (fs.length) { e.preventDefault(); ptUpload(fs.slice(0, 1), true); }
    });
    $("#ptMacSend").onclick = async () => {
      if (!ta.value.trim()) return toast("是空的");
      try { const r = await api("/api/portal/clip", { text: ta.value }); toast(`已放进 Mac 剪贴板（${r.chars} 字）`); ta.value = ""; }
      catch (e) { toast("没放进去：" + e.message); }
    };
  }
  if (!REMOTE) {
    const drop = $("#ptDrop"), pick = $("#ptFile");
    $("#ptPick").onclick = () => pick.click();
    pick.onchange = () => { const fs = [...pick.files]; pick.value = ""; if (fs.length) ptUpload(fs); };
    let depth = 0;
    const isFiles = e => e.dataTransfer && [...(e.dataTransfer.types || [])].includes("Files");
    drop.addEventListener("dragenter", e => { if (isFiles(e)) { e.preventDefault(); if (depth++ === 0) drop.classList.add("upl-drag"); } });
    drop.addEventListener("dragover", e => { if (isFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
    drop.addEventListener("dragleave", e => { if (isFiles(e) && --depth <= 0) { depth = 0; drop.classList.remove("upl-drag"); } });
    drop.addEventListener("drop", e => { if (!isFiles(e)) return; e.preventDefault(); depth = 0; drop.classList.remove("upl-drag"); ptUpload([...e.dataTransfer.files]); });
    $("#ptText").addEventListener("paste", e => {
      const fs = [...((e.clipboardData && e.clipboardData.files) || [])];
      if (fs.length) { e.preventDefault(); ptUpload(fs); }
    });
    $("#ptSendT").onclick = async () => { if (await ptSendText($("#ptText").value)) { $("#ptText").value = ""; ptRefresh(); } };
    $("#ptClip").onclick = async () => {
      try { const t = await navigator.clipboard.readText(); if (await ptSendText(t)) ptRefresh(); }
      catch (e) { toast("读不到剪贴板（浏览器没给权限）：可以粘贴到上面的框里再发"); }
    };
  }
  await draw();
}

/* 成果页的「发到传送门」按钮（本机和手机都有） */
function portalItemBtn() {
  return PT && PT.installed ? `<button class="btn" id="toPortal" title="把这个成果的文件发到手机">发到${esc(PT.name)}</button>` : "";
}
function portalItemWire(pid, iid) {
  const b = $("#toPortal"); if (!b) return;
  b.onclick = async () => {
    b.disabled = true;
    try { const r = await api("/api/portal/send-item", { pid, iid }); toast(r.window_open === false ? "已排队：回复窗口关着，在手机上随便发个字就补发" : "已投递，几秒后到手机"); }
    catch (e) { toast("没发出去：" + e.message); }
    b.disabled = false;
  };
}
// api() 在 app.js 里、本文件先加载；远程网页的脚本是登录后逐个动态加载的，所以等 api 出现再取
(function portalBoot() {
  if (typeof api !== "function") return setTimeout(portalBoot, 50);
  portalLoad().then(() => { if (typeof OV !== "undefined" && OV) renderSide(); });
})();
let ptAt = Date.now();
setInterval(() => { if (window.HUB_CACHE && HUB_CACHE.pushed() && Date.now() - ptAt < 300e3) return; ptAt = Date.now(); if (location.hash !== "#/portal") portalLoad().then(() => { if (typeof OV !== "undefined" && OV) renderSide(); }); }, 30000);
