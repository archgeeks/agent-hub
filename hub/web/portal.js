"use strict";
/* 传送门（可选，装了才出现）：手机聊天应用 ↔ 这台电脑的收发台，例如 wechat-intake 技能的「AI传送门」。
   中台只做三件事：看状态和收发记录；你亲手点发送时投发送单（文件、文字、成果）；本机上复制收到的文字、在访达中显示。
   凭据和真正的收发都在传送门程序里，中台不碰。
   同一页还有「发到我的设备」（2026-12-18 用户定）：Mac → 自己配对过的某一台设备，走自建中继的加密通道，不经聊天应用，
   只留 1 小时。两条路各一张卡片，不做切换开关（忘了拨回来还是会发错）；发到聊天应用的先放进框里看一眼，再点一次才发。 */
let PT = null, DR = null, ptTimer = null;
const PT_ST = { duplicate: "重复，已跳过", downloading: "大文件，正在后台下载", failed: "没下成", unsupported: "不支持的类型，原始数据已存档" };
const PT_KIND = { text: "文字", image: "图片", file: "文件", voice: "语音", video: "视频", unsupported: "不支持", label: "标签" };
const ptSize = n => n == null ? "" : n >= 1 << 20 ? (n / (1 << 20)).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";

async function portalLoad() {
  // 没取到（断网、刚连上）不等于没装：留着上次的；从没取到过就记 unknown，成果页会再取（原来当成没装，「发到微信」按钮就没了，2026-12-21）
  const [p, d] = await Promise.all([api("/api/portal").catch(() => PT || { installed: false, unknown: true }), api("/api/drop").catch(() => DR || { on: false, items: [] })]);
  PT = p; DR = d;
  portalItemSync();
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
  if (!PT || !(PT.installed || DR && DR.on)) return "";
  const fresh = REMOTE ? DR.items.filter(x => !x.seen).length : 0;         // 手机、其他电脑上：Mac 发来还没看的
  const s = PT.status || {}, bad = PT.installed ? portalProblem(s) : "", t = (PT.triage || []).length, n = s.outbox_pending || 0;
  const b = fresh ? `<span class="lv-b w" title="Mac 发来 ${fresh} 条">${fresh}</span>` : bad ? `<span class="lv-b w" title="${esc(bad)}">!</span>` : t ? `<span class="lv-b" title="${t} 个批次待分拣">${t}</span>`
    : n ? `<span class="lv-b" title="出件箱排队 ${n} 件">${n}</span>` : "";
  return `<a href="#/portal" class="${cur === "portal" ? "on" : ""}">${typeof sideIco === "function" ? sideIco("portal") : ""}<span class="nm">${esc(PT.name || "传送门")}</span>${b}</a>`;
}
/* 现在发 need 条消息会不会卡着等用户开口（规则同 portal.py 的 held）：window 窗口关了 / quota 这一轮条数用完 / "" 马上发。
   传送门留 1 条给「还没发完」的提示，所以剩 1 条就已经发不动了。 */
function ptHold(need) {
  const s = (PT && PT.status) || {};
  if (!s.window_open) return "window";
  return s.reply_quota_left != null && s.reply_quota_left - 1 < need ? "quota" : "";
}
const ptNudge = () => `在手机${PT.channel}里给「${PT.name}」随便发个字`;
function ptSentMsg(r) {
  const h = r.held !== undefined ? r.held : r.window_open === false ? "window" : "";
  return h === "part" ? `已投递：这一轮剩的条数不够，没发完的等你${ptNudge()}后接着发` : h ? `已排队：${ptNudge()}，就自动发出` : `已投递到${PT.channel}，几秒后到手机`;
}
function ptWindow(s) {
  if (s.window_open && s.reply_quota_left != null && s.reply_quota_left <= 1) return `这一轮回复条数用完了（每次最多回 10 条）：在手机上给${esc(PT.name)}随便发个字就接着发`;
  if (s.window_open) return `回复窗口开着，到 ${fmt(s.window_until)}${s.reply_quota_left != null ? `，这一轮还能回 ${s.reply_quota_left} 条` : ""}`;
  return `回复窗口已关：发出的东西会排队，在手机上给${esc(PT.name)}随便发个字就补发`;
}
function ptStatus(s) {
  const bad = portalProblem(s);
  return `<div class="card pt-st${bad ? " bad" : ""}">
    <div class="row"><span class="pt-dot${bad ? "" : " on"}"></span><b>${bad ? esc(bad) : "在线"}</b><span class="sub">${ptWindow(s)}</span></div>
    <div class="sub">出件箱排队 ${s.outbox_pending || 0} 件${s.outbox_retrying ? `（${s.outbox_retrying} 件因为断网没传上去，会自动再试）` : ""} · ${s.downloads && s.downloads.n ? `正在下载 ${s.downloads.n} 个大文件 · ` : ""}最近收到 ${s.last_inbound_at ? fmt(s.last_inbound_at) : "—"} · 最近发出 ${s.last_outbound_at ? fmt(s.last_outbound_at) : "—"}${s.current_batch && s.current_batch.dir ? ` · 正在收：${esc(s.current_batch.label ? "#" + s.current_batch.label : "未归类")}` : ""}</div>
    ${bad === "登录失效，需要重新扫码" ? `<div class="sub">在终端运行 <code>wxintake.py login</code>，用手机微信扫 Mac 上弹出的二维码。</div>` : ""}
  </div>`;
}
function ptSendBox() {
  if (REMOTE) return `<div class="card pt-send" id="ptMac">
    <div class="row"><b>发到 Mac</b><span class="sub">放进 Mac 剪贴板，到电脑上 ⌘V 就能贴</span></div>
    <textarea id="ptMacText" rows="3" placeholder="一段文字；也可以直接粘贴截图"></textarea>
    <div class="row"><span class="sub" id="ptProg"></span><span class="spacer"></span><button class="btn ghost" id="ptMacImg">选图片</button><input type="file" id="ptMacFile" accept="image/*" hidden><button class="btn primary" id="ptMacSend">放进 Mac 剪贴板</button></div>
  </div>`;
  const devs = DR.devices || [], box = (id, head, body, go) => `<div class="card pt-send ${id}" id="${id}">${head}
    <textarea rows="3" placeholder="一段文字、链接；文件可以拖进来，截图可以直接粘贴"></textarea><div class="pt-chips"></div>
    <div class="row"><button class="btn ghost" data-c="pick">选文件</button><input type="file" multiple hidden><button class="btn ghost" data-c="clip" title="先放进这个框，不会直接发出去">放入剪贴板内容</button>
      <span class="sub pt-prog"></span><span class="spacer"></span>${go}</div>${body}</div>`;
  const own = !DR.on ? "" : !devs.length ? `<div class="card pt-send ptOwn"><b>发到我的设备</b><span class="sub">还没有配对过的设备：在左下「远程设备」里配对手机或另一台电脑。</span></div>`
    : box("ptOwn", `<div class="row"><b>发到我的设备</b><span class="sub">走自己的加密中继，不经过${esc(PT.channel || "聊天应用")} · 1 小时后自动删除</span></div>
    <label class="row"><span class="sub">发给</span><select class="pt-sel" id="drTo">${devs.map(d => `<option value="${esc(d.d)}">${esc(d.name || "（未命名）")} · ${d.online ? "在线" : "上次 " + dvAgo(d.seen)}</option>`).join("")}</select></label>`,
    `<div id="drList"></div>`, `<button class="btn primary" data-c="go"></button>`);
  return own + (!PT.installed ? "" : box("ptWx", `<div class="row"><b>发到${esc(PT.channel)}</b><span class="sub">经${esc(PT.channel)}服务器到「${esc(PT.name)}」，适合要转发给别人的；私密内容别走这里</span></div>`,
    "", `<button class="btn pt-wxgo" data-c="go">发到${esc(PT.channel)}</button>`));
}
/* 输入卡片：文字 + 文件先留在框里（看得见、能去掉），点发送才走。opt.send({text, files, prog}) 返回没发成的 {text, files}，留在框里 */
function ptCompose(box, opt) {
  const ta = box.querySelector("textarea"), chips = box.querySelector(".pt-chips"), pick = box.querySelector("input[type=file]"), go = box.querySelector("[data-c=go]"), prog = box.querySelector(".pt-prog");
  let files = [], busy = false, depth = 0;
  const draw = () => {
    chips.querySelectorAll("img").forEach(x => URL.revokeObjectURL(x.src));
    chips.innerHTML = files.map((f, i) => `<span class="pt-chip">${/^image\/(png|jpe?g|gif|webp)$/.test(f.type) ? `<img alt="" src="${URL.createObjectURL(f)}">` : ""}<span class="pt-n" title="${esc(f.name)}">${esc(f.name || "截图.png")}</span><span class="sub">${ptSize(f.size)}</span><button data-rm="${i}" aria-label="去掉">✕</button></span>`).join("");
  };
  const add = fs => {
    for (const f of fs) {
      if (f.size > (DR.max || 100 << 20)) toast(`${f.name} 超过 ${Math.round((DR.max || 100 << 20) / (1 << 20))} MB，发不了`);
      else if (files.length >= 30) { toast("一次最多 30 个文件"); break; } else files.push(f);
    }
    draw();
  };
  box.addEventListener("click", async ev => {
    const rm = ev.target.closest("[data-rm]"); if (rm && !busy) { files.splice(+rm.dataset.rm, 1); return draw(); }
    const c = (ev.target.closest("[data-c]") || {}).dataset; if (!c || busy) return;
    if (c.c === "pick") return pick.click();
    if (c.c === "clip") {
      try {
        let txt = "", img = [];
        for (const it of await navigator.clipboard.read()) {
          const t = it.types.find(x => x.startsWith("image/"));
          if (it.types.includes("text/plain")) txt += await (await it.getType("text/plain")).text();
          else if (t) img.push(new File([await it.getType(t)], "剪贴板图片." + t.split("/")[1].replace("jpeg", "jpg"), { type: t }));
        }
        if (!txt && !img.length) return toast("剪贴板里没有文字或图片");
        if (txt) ta.value = ta.value.trim() ? ta.value.replace(/\s*$/, "\n") + txt : txt;
        add(img); ta.focus();
      } catch { toast("读不到剪贴板（浏览器没给权限）：点进框里按 ⌘V"); }
      return;
    }
    const text = ta.value;
    if (!text.trim() && !files.length) return toast("是空的");
    busy = go.disabled = ta.readOnly = true;
    try { const left = await opt.send({ text, files, prog: t => { prog.textContent = t; } }); ta.value = left.text; files = left.files; }
    catch (e) { toast("没发出去：" + e.message); }
    busy = go.disabled = ta.readOnly = false; prog.textContent = ""; draw(); ptRefresh();
  });
  pick.onchange = () => { const fs = [...pick.files]; pick.value = ""; if (!busy) add(fs); };
  ta.addEventListener("paste", e => { const fs = [...((e.clipboardData && e.clipboardData.files) || [])]; if (fs.length) { e.preventDefault(); if (!busy) add(fs); } });
  const isFiles = e => e.dataTransfer && [...(e.dataTransfer.types || [])].includes("Files");
  box.addEventListener("dragenter", e => { if (isFiles(e)) { e.preventDefault(); if (depth++ === 0) box.classList.add("upl-drag"); } });
  box.addEventListener("dragover", e => { if (isFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
  box.addEventListener("dragleave", e => { if (isFiles(e) && --depth <= 0) { depth = 0; box.classList.remove("upl-drag"); } });
  box.addEventListener("drop", e => { if (!isFiles(e)) return; e.preventDefault(); depth = 0; box.classList.remove("upl-drag"); if (!busy) add([...e.dataTransfer.files]); });
}
/* 分块传一个文件到本机中台；qs = 各接口自己的参数 */
async function ptPut(url, f, qs, prog) {
  const CHUNK = 512 * 1024, up = ptRid(); let off = 0, last;
  do {
    const blob = f.slice(off, off + CHUNK);
    const r = await fetch(`${url}?name=${enc(f.name || "截图.png")}&up=${up}&off=${off}&total=${f.size}${qs || ""}`, { method: "POST", headers: { "X-Hub": "1" }, body: blob });
    last = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(last.error || r.status);
    off += blob.size;
    prog(`${f.name}：${Math.round(off / Math.max(1, f.size) * 100)}%`);
  } while (off < f.size);
  return last;
}
const ptRid = () => [...crypto.getRandomValues(new Uint8Array(12))].map(x => (x % 36).toString(36)).join("");
async function drSend({ text, files, prog }) {
  const to = $("#drTo").value, name = drName(to), draft = files.length ? ptRid() : null;
  for (const f of files) await ptPut("/api/drop/upload", f, `&draft=${draft}`, prog);
  const r = await api("/api/drop/send", { to, text, draft });
  toast(r.pushed ? `已发给 ${name}，它会收到通知` : r.online ? `已发给 ${name}：在它的「${PT.name || "传送门"}」里看（那台没开通知）` : `已备好：${name} 现在不在线、也没开通知，1 小时内在它上面打开中台就能看到`);
  return { text: "", files: [] };
}
async function wxSend({ text, files, prog }) {
  let last = null; const left = [];
  if (text.trim()) last = await api("/api/portal/send", { text });
  for (const f of files) {
    try { last = await ptPut("/api/portal/upload", f, "", prog); }
    catch (e) { left.push(f); toast(`${f.name} 没发出去：${e.message}`); }
  }
  if (!left.length && last) toast(ptSentMsg(last), 4000);
  return { text: "", files: left };
}
const drName = d => ((DR.devices || []).find(x => x.d === d) || {}).name || "已撤销的设备";
const drLeft = exp => { const m = Math.ceil((exp - Date.now() / 1000) / 60); return m > 0 ? `还剩 ${m} 分钟` : "已过期"; };
/* Mac 上：发过的，取没取 */
function drSent() {
  const st = { new: "未取", seen: "已看到，文件没取完", taken: "已取走" };
  return (DR.items || []).slice(0, 12).map(m => `<div class="dr-s${m.dead ? " dead" : ""}"><span class="pt-k${m.state === "taken" ? " ok" : ""}">${m.dead ? (m.state === "taken" ? "已取走 · 已删除" : "已过期") : st[m.state]}</span>
    <span class="pt-n">${esc(m.dead ? m.kind : [m.text.replace(/\s+/g, " "), ...m.files.map(f => f.name)].filter(Boolean).join(" · "))}</span><span class="spacer"></span>
    <span class="sub">→ ${esc(drName(m.to))} · ${m.dead ? fmt(new Date(m.at * 1000).toISOString()) : drLeft(m.exp)}</span><button class="btn ghost" data-drdel="${m.id}">${m.dead ? "清除" : "删除"}</button></div>`).join("");
}
/* 手机、其他电脑上：Mac 发来的。链接可点；图片先给小图；文件走「取原件」的分段下载 */
function drText(t) {
  return t.split(/(https?:\/\/[^\s<>"'“”‘’（）()，。；！？、《》【】]+)/).map((x, i) => i % 2 ? `<a href="${esc(x)}" target="_blank" rel="noopener noreferrer">${esc(x)}</a>` : esc(x)).join("");
}
const drUrl = (m, i) => `/api/drop/file/${m.id}/${i}/${enc(m.files[i].name)}`;
function drInbox() {
  const its = DR.items || []; if (!its.length) return "";
  return `<h2>Mac 发来的 <span class="sub">只有这台设备看得到，1 小时后自动删除</span></h2>` + its.map(m => `<div class="card dr-in" data-id="${m.id}">
    ${m.text ? `<div class="dr-t">${drText(m.text)}</div>` : ""}
    ${m.files.some(f => f.img) ? `<div class="dr-imgs">${m.files.map((f, i) => f.img ? `<img alt="${esc(f.name)}" data-drimg="${i}" src="${drUrl(m, i)}?w=480">` : "").join("")}</div>` : ""}
    ${m.files.length ? `<ul>${m.files.map((f, i) => `<li class="pt-i"><span class="pt-n">${esc(f.name)}</span><span class="sub">${ptSize(f.size)}</span><span class="spacer"></span><button class="btn" data-orig="${esc(drUrl(m, i))}">${f.img ? "保存图片" : "下载"}</button></li>`).join("")}</ul>` : ""}
    <div class="row dr-ft"><span class="sub">${fmt(new Date(m.at * 1000).toISOString(), false)} · <span class="dr-left"></span></span><span class="spacer"></span><button class="btn ghost" data-drdel="${m.id}">删除</button>${m.text ? `<button class="btn primary" data-drcopy="${m.id}">复制文字</button>` : ""}</div></div>`).join("");
}
let drShown = null;
function drDraw() {
  const el = $(REMOTE ? "#drIn" : "#drList"); if (!el) return;
  if (!REMOTE) { const h = drSent(); if (el.dataset.h !== h) { el.innerHTML = h; el.dataset.h = h; } return; }
  const key = JSON.stringify((DR.items || []).map(m => m.id));
  if (key !== drShown) { drShown = key; el.innerHTML = drInbox(); }              // 内容不会变，只有增减：不重画，免得打断选字
  for (const m of DR.items || []) {
    const x = el.querySelector(`[data-id="${m.id}"] .dr-left`); if (x) x.textContent = `还剩 ${Math.max(1, Math.ceil(m.left / 60))} 分钟`;
    if (!m.seen && !document.hidden) { m.seen = true; api("/api/drop/seen", { id: m.id }).catch(() => {}); }
  }
}
async function drClick(ev) {
  const t = ev.target, del = t.closest("[data-drdel]"), cp = t.closest("[data-drcopy]"), im = t.closest("[data-drimg]");
  const find = id => (DR.items || []).find(m => m.id === id);
  if (del) {
    const m = find(del.dataset.drdel);
    if (m && !m.dead && !confirm(REMOTE ? "删掉这一条？Mac 上的也一起删。" : "删掉这一条？对方没取的就取不到了。")) return;
    try { await api("/api/drop/del", { id: del.dataset.drdel }); } catch (e) { toast(e.message); }
    ptRefresh();
  } else if (cp) {
    try { await navigator.clipboard.writeText(find(cp.dataset.drcopy).text); toast("已复制"); } catch (e) { toast("复制失败：长按文字手动复制"); }
  } else if (im) {
    const m = find(im.closest("[data-id]").dataset.id), list = m.files.map((f, i) => f.img ? { i, name: f.name, url: drUrl(m, i) + "?w=2048", thumb: drUrl(m, i) + "?w=480" } : null).filter(Boolean);
    lightbox(list, list.findIndex(x => x.i === +im.dataset.drimg));
  }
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
  return `<li class="pt-i${it.status && !["ok", "downloading"].includes(it.status) ? " bad" : ""}"><span class="pt-k">${PT_KIND[it.kind] || esc(it.kind)}</span><span class="pt-n">${esc(name || (PT_ST[it.status] || it.status || ""))}</span><span class="sub">${ptSize(it.size)}</span><span class="spacer"></span>${ops}</li>`;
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

async function ptToMac(f) {                     // 手机 → Mac 剪贴板（一张图片）
  const prog = $("#ptProg");
  try { await ptPut("/api/portal/upload", f, "&to=mac", t => { if (prog) prog.textContent = t; }); toast("图片已放进 Mac 剪贴板"); }
  catch (e) { toast(`${f.name} 没发出去：${e.message}`); }
  if (prog) prog.textContent = "";
}

let ptLast = "", ptRefresh = () => {};
async function viewPortal() {
  clearTimeout(ptTimer);
  await portalLoad();
  renderSide("portal");
  if (!PT.installed && !DR.on) { $("#main").innerHTML = `<h1>传送门</h1><div class="empty">这台电脑没有装传送门，也没开远程。</div>`; return; }
  const ch = esc(PT.channel || "");
  $("#main").innerHTML = `<h1>${esc(PT.name || "传送门")}</h1>${REMOTE ? `<div id="drIn"></div>${ptSendBox()}` : ptSendBox()}
    ${PT.installed ? `<h2>${ch}收发台 <span class="sub">在${ch}里发给它的资料落到收件箱；这里和各个 agent 投的文件发到${ch}</span></h2>` : ""}
    <div id="ptSt"></div><div id="ptTri"></div>${PT.installed ? `<h2>${ch}收发记录</h2>` : ""}<div id="ptTl"></div>`;
  ptLast = ""; drShown = null;
  $("#main").querySelectorAll("#drIn, #ptOwn").forEach(x => x.addEventListener("click", drClick));
  const draw = async () => {
    if (!$("#ptTl")) return;
    if (!document.hidden) {
      await portalLoad();
      drDraw(); renderSide();
      if (!PT.installed) { ptTimer = setTimeout(draw, 5000); return; }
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
    pick.onchange = () => { const fs = [...pick.files]; pick.value = ""; if (fs.length) ptToMac(fs[0]); };
    ta.addEventListener("paste", e => {
      const fs = [...((e.clipboardData && e.clipboardData.files) || [])].filter(f => f.type.startsWith("image/"));
      if (fs.length) { e.preventDefault(); ptToMac(fs[0]); }
    });
    $("#ptMacSend").onclick = async () => {
      if (!ta.value.trim()) return toast("是空的");
      try { const r = await api("/api/portal/clip", { text: ta.value }); toast(`已放进 Mac 剪贴板（${r.chars} 字）`); ta.value = ""; }
      catch (e) { toast("没放进去：" + e.message); }
    };
  }
  if (!REMOTE) {
    if ($("#ptOwn")) {
      ptCompose($("#ptOwn"), { send: drSend });
      const lab = () => { $("#ptOwn [data-c=go]").textContent = "发到 " + drName($("#drTo").value); };      // 按钮上写明发给谁
      $("#drTo").onchange = lab; lab();
    }
    if ($("#ptWx")) ptCompose($("#ptWx"), { send: wxSend });
  }
  await draw();
}

/* 成果页的「发到微信」按钮（本机和手机都有）。发不动的时候（条数用完、窗口关了）按钮改成提示去续聊（2026-12-21 用户定）；
   这时点它也行：先排队，用户在微信里一开口就自动发出。状态一变（portalLoad）按钮跟着变。 */
const ptWait = new Set();                      // 已经排上队、等用户开口的成果
let ptSending = false, ptItemTimer = null;
function portalItemBtn(id) {
  if (!PT || !PT.installed) return "";
  const h = ptHold(2), to = esc(PT.name);      // 一个成果至少两条：说明行 + 文件
  if (!h) return `<button class="btn" id="toPortal" title="经${esc(PT.channel)}服务器发到「${to}」">发到${esc(PT.channel)}</button>`;
  if (ptWait.has(id)) return `<button class="btn pt-hold" id="toPortal" disabled>已排队：给「${to}」发个字就发出</button>`;
  return `<button class="btn pt-hold" id="toPortal" title="点一下先排队，你在手机${esc(PT.channel)}里发个字后自动发出">${h === "quota" ? `${esc(PT.channel)}条数用完` : `${esc(PT.channel)}窗口已关`}：给「${to}」发个字续聊</button>`;
}
function portalItemSync() {
  clearTimeout(ptItemTimer);
  const el = $("#ptSlot"); if (!el || ptSending) return;
  const { pid, iid } = el.dataset, id = pid + "/" + iid;
  if (PT && PT.installed && !ptHold(2)) ptWait.clear();
  const html = portalItemBtn(id);
  if (el.dataset.h !== html) { el.innerHTML = html; el.dataset.h = html; }
  // 等用户去微信发字、或还没取到状态：勤问着点，好了马上变回来
  if (!PT || PT.unknown || PT.installed && ptHold(2)) ptItemTimer = setTimeout(() => document.hidden ? portalItemSync() : portalLoad(), REMOTE ? 10000 : 5000);
  const b = $("#toPortal"); if (!b) return;
  b.onclick = async () => {
    b.disabled = ptSending = true;
    try { const r = await api("/api/portal/send-item", { pid, iid }); if (r.held === "window" || r.held === "quota") ptWait.add(id); toast(ptSentMsg(r), 4000); }
    catch (e) { toast("没发出去：" + e.message); }
    ptSending = false; el.dataset.h = ""; portalLoad();
  };
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && $("#ptSlot") && PT && PT.installed && ptHold(2)) portalLoad(); });      // 从微信切回来
// api() 在 app.js 里、本文件先加载；远程网页的脚本是登录后逐个动态加载的，所以等 api 出现再取
(function portalBoot() {
  if (typeof api !== "function") return setTimeout(portalBoot, 50);
  portalLoad().then(() => { if (typeof OV !== "undefined" && OV) renderSide(); });
})();
let ptAt = Date.now();
setInterval(() => { if (window.HUB_CACHE && HUB_CACHE.pushed() && Date.now() - ptAt < 300e3) return; ptAt = Date.now(); if (location.hash !== "#/portal") portalLoad().then(() => { if (typeof OV !== "undefined" && OV) renderSide(); }); }, 30000);
