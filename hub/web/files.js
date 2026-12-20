"use strict";
/* 「＋」里的文件管理器（2026-12-20 用户定）：浏览 Mac 上的项目文件夹、找最近传过去的文件，缩略图 + 文件夹；
   选中放进对话（只写进输入框，不替你发送），或下载到手边这台设备（下载见 xfer.js 的 hubGet）。接口见 lib/hubcore/files.py，只读。
   hubFiles.open({ pid, onPick(items) })：items = [{ rel, n, dir, pid, root }]；
   hubFiles.say(items, { pid, cwd })：选中的文件 → 写进输入框的那几句话。
   返回键 / 返回手势和顶上的后退一样：先退回刚才看的那层，退到头了才关。 */
(() => {
  const e_ = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])), en = encodeURIComponent;
  const real = p => !!p && (p === "quick" || !String(p).startsWith("bucket:"));
  const size = n => n >= 1 << 30 ? (n / (1 << 30)).toFixed(1) + " GB" : n >= 1 << 20 ? (n / (1 << 20)).toFixed(n >= 10 << 20 ? 0 : 1) + " MB" : Math.max(1, Math.round((n || 0) / 1024)) + " KB";
  const p2 = n => String(n).padStart(2, "0");
  const dayOf = t => { const d = new Date(t * 1000), k = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime(), n = Math.round((k(new Date()) - k(d)) / 864e5); return (n === 0 ? "今天 · " : n === 1 ? "昨天 · " : "") + `${d.getFullYear() === new Date().getFullYear() ? "" : d.getFullYear() + "年"}${d.getMonth() + 1}月${d.getDate()}日`; };
  const when = t => { const d = new Date(t * 1000), same = new Date().toDateString() === d.toDateString(); return same ? `${p2(d.getHours())}:${p2(d.getMinutes())}` : `${d.getFullYear() === new Date().getFullYear() ? "" : d.getFullYear() + "/"}${d.getMonth() + 1}/${d.getDate()} ${p2(d.getHours())}:${p2(d.getMinutes())}`; };
  const FOLDER = '<svg viewBox="0 0 64 52" class="fm-folder" aria-hidden="true"><path d="M4 9a5 5 0 0 1 5-5h14.2a5 5 0 0 1 3.7 1.7L30.6 10H55a5 5 0 0 1 5 5v5H4z" class="b"/><path d="M4 17h56v26a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5z" class="f"/></svg>';
  const ar = d => `<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg>`;
  const I = { x: "✕", back: ar("M12 4.5 6.5 10l5.5 5.5"), fwd: ar("M8 4.5 13.5 10 8 15.5"), up: ar("M10 16V4.5M5 9.5l5-5 5 5"), look: '<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="8.5" cy="8.5" r="5"/><path d="M12.3 12.3 17 17"/></svg>',
    down: '<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3v9M6.2 8.6 10 12.400l3.8-3.800M4 16.500h12"/></svg>',
    tick: '<svg viewBox="0 0 12 12" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 6.3 5 8.700l4.5-5.2"/></svg>' };
  const PAGE = 150;
  let F = null;

  function open({ pid, onPick, pickLabel }) {
    if (F) return;
    const m = document.createElement("div"), back = document.activeElement;
    m.className = "fm-mask";
    m.innerHTML = `<div class="fm" role="dialog" aria-modal="true" aria-label="Mac 上的文件">
      <div class="fm-h"><div class="fm-tabs"><button data-tab="proj">项目文件夹</button><button data-tab="recent">最近传到 Mac 的</button></div><span class="spacer"></span><button class="fm-x" aria-label="关闭">${I.x}</button></div>
      <div class="fm-bar"><div class="fm-nav"><button data-nav="back" aria-label="后退" title="后退">${I.back}</button><button data-nav="fwd" aria-label="前进" title="前进">${I.fwd}</button><button data-nav="up" aria-label="上一层" title="上一层文件夹">${I.up}</button></div><div class="fm-crumb"></div><input class="fm-q" type="search" enterkeyhint="search" autocomplete="off"><button class="fm-sort" title="换排序"></button></div>
      <div class="fm-body" tabindex="-1"></div>
      <div class="fm-foot"><span class="fm-sum"></span><span class="spacer"></span><button class="btn ghost fm-clear">清除</button><button class="btn fm-down">${REMOTE ? "下载到这台设备" : "在访达中显示"}</button>${onPick ? `<button class="btn primary fm-ok">${e_(pickLabel || "放进对话")}</button>` : ""}</div></div>`;
    document.body.appendChild(m);
    const q = s => m.querySelector(s), body = q(".fm-body"), inp = q(".fm-q");
    const S = F = { pid: real(pid) ? pid : "", tab: real(pid) ? "proj" : "recent", dir: "", find: "", rows: [], more: 0, shown: PAGE, sel: new Map(), projs: null, root: "", seq: 0, depth: 0, top: 1, sort: localStorage.getItem("hub.fm.sort") || "new", pos: {} };
    const key = r => (r.pid || S.pid) + "/" + r.rel, full = r => ({ ...r, pid: r.pid || S.pid, root: r.root || S.root });

    /* ---- 取内容 ---- */
    async function load(keepPos) {
      const n = ++S.seq, find = S.find.trim();
      let path;
      if (S.tab === "recent") path = "/api/fs/recent" + (find ? "?q=" + en(find) : "");
      else if (!S.pid) { S.rows = []; S.err = "先在上面选一个项目"; return draw(); }
      else path = find ? `/api/fs/find?pid=${en(S.pid)}&q=${en(find)}` : `/api/fs/list?pid=${en(S.pid)}&dir=${en(S.dir)}`;
      const slow = setTimeout(() => { if (n === S.seq) { body.innerHTML = '<div class="fm-none">正在问 Mac…</div>'; } }, 250);
      try {
        const r = await api(path);
        if (n !== S.seq || F !== S) return;
        S.rows = r.items; S.more = r.more; S.root = r.root || S.root; S.err = "";
      } catch (x) { if (n !== S.seq || F !== S) return; S.rows = []; S.more = 0; S.err = x.status === 403 || x.status === 404 && /not found/.test(x.message) ? "Mac 上的中台还是旧版，重启后就能用" : "没取到：" + x.message; }
      finally { clearTimeout(slow); }
      S.shown = PAGE; draw(); body.scrollTop = keepPos && S.pos[S.dir] || 0;
    }
    function crumbs() {
      const c = q(".fm-crumb");
      if (S.tab === "recent") { c.innerHTML = '<span class="fm-here">所有项目的 input 文件夹</span>'; return; }
      const ps = S.dir.split("/").filter(Boolean);
      c.innerHTML = `<select class="fm-proj" aria-label="项目">${S.projs ? (S.pid ? "" : '<option value="">选一个项目…</option>') + S.projs.map(p => `<option value="${e_(p.id)}"${p.id === S.pid ? " selected" : ""}>${e_(p.name)}</option>`).join("") : "<option>…</option>"}</select>`
        + (S.dir ? '<button data-go="">最上层</button>' : "") + ps.map((x, i) => `<i>›</i>${i === ps.length - 1 ? `<span class="fm-here">${e_(x)}</span>` : `<button data-go="${e_(ps.slice(0, i + 1).join("/"))}">${e_(x)}</button>`}`).join("");
      c.scrollLeft = 1e6;
    }
    function nav() {
      const b = k => q(`[data-nav=${k}]`);
      b("back").disabled = S.depth <= 1; b("fwd").disabled = S.depth >= S.top; b("up").disabled = S.tab !== "proj" || !S.dir;
    }
    const sorted = () => S.sort === "name" && S.tab === "proj" ? [...S.rows].sort((a, b) => (b.dir ? 1 : 0) - (a.dir ? 1 : 0) || a.n.localeCompare(b.n, "zh-CN", { numeric: true })) : S.rows;
    function card(r, i) {
      const on = S.sel.has(key(r)), p = r.pid || S.pid, look = !r.dir && (r.k === "image" || r.k === "video");
      const pic = r.dir ? FOLDER : `<span class="fm-ext x-${e_(r.k)}">${e_((r.n.includes(".") ? r.n.split(".").pop() : "文件").slice(0, 5).toUpperCase())}</span>${r.th ? `<img loading="lazy" alt="" class="${r.k === "image" ? "c" : "d"}" src="/api/fs/thumb/${en(p)}/${r.rel.split("/").map(en).join("/")}?v=${en(r.v)}">${r.k === "video" ? '<span class="fm-play"></span>' : ""}` : ""}`;
      const sub = r.dir ? (r.c === undefined ? "文件夹" : `${r.c} 项`) : S.tab === "recent" ? `${r.project} · ${size(r.s)}` : `${size(r.s)} · ${when(r.t)}`;
      const where = S.find && S.tab === "proj" && r.rel.includes("/") ? r.rel.slice(0, r.rel.lastIndexOf("/")) : "";
      return `<div class="fm-c${on ? " on" : ""}${r.dir ? " dir" : ""}" data-i="${i}" role="button" tabindex="0" aria-pressed="${on}" title="${e_(r.n)}${where ? "\n" + e_(where) : ""}">
        <div class="fm-t">${pic}<button class="fm-ck" aria-label="${on ? "取消选中" : "选中"}" tabindex="-1">${I.tick}</button>${look ? `<button class="fm-look" aria-label="放大看" title="放大看" tabindex="-1">${I.look}</button>` : ""}</div>
        <div class="fm-n">${e_(r.n)}</div><div class="fm-s">${e_(where || sub)}</div></div>`;
    }
    function draw() {
      m.querySelectorAll("[data-tab]").forEach(b => b.classList.toggle("on", b.dataset.tab === S.tab));
      inp.placeholder = S.tab === "recent" ? "按文件名、项目名找" : "在这个项目里找"; q(".fm-sort").textContent = S.sort === "name" ? "按名称" : "最新在前"; q(".fm-sort").hidden = S.tab === "recent";
      crumbs(); nav();
      const rows = S.view = sorted(), cut = rows.slice(0, S.shown); let h = "", day = "";
      if (!rows.length) h = `<div class="fm-none">${e_(S.err || (S.find ? "没找到，换个词试试" : S.tab === "recent" ? "还没有传过文件" : "空文件夹"))}</div>`;
      else {
        cut.forEach((r, i) => {
          const d = S.tab === "recent" ? dayOf(r.t) : "one";
          if (d !== day) { h += (day ? "</div>" : "") + (S.tab === "recent" ? `<div class="fm-day">${e_(d)}</div>` : "") + '<div class="fm-grid">'; day = d; }
          h += card(r, i);
        });
        h += "</div>";
        if (rows.length > cut.length) h += `<button class="btn fm-more">再显示 ${Math.min(PAGE, rows.length - cut.length)} 个（共 ${rows.length}）</button>`;
        else if (S.more) h += `<div class="fm-none sm">还有 ${S.more} 个没列出，搜名字能更快找到</div>`;
      }
      body.innerHTML = h; foot();
    }
    function foot() {
      const n = S.sel.size, files = [...S.sel.values()].filter(r => !r.dir), b = files.reduce((a, r) => a + r.s, 0);
      m.classList.toggle("some", n > 0);
      q(".fm-sum").textContent = n ? `已选 ${n} 个${b ? " · " + size(b) : ""}` : "点一下选中，可以选多个";
      q(".fm-down").disabled = !(REMOTE ? files.length && files.length === n : n === 1);
      if (q(".fm-ok")) q(".fm-ok").disabled = !n;
      q(".fm-clear").hidden = !n;
    }
    function toggle(el, r) {
      const k = key(r); if (S.sel.has(k)) S.sel.delete(k); else S.sel.set(k, full(r));
      const on = S.sel.has(k); el.classList.toggle("on", on); el.setAttribute("aria-pressed", on); foot();
    }
    async function look(r) {
      const ls = S.view.filter(x => !x.dir && (x.k === "image" || x.k === "video")), base = REMOTE ? "/f/" : await fileBase();
      lightbox(ls.map(x => { const p = `${en(x.pid || S.pid)}/${x.rel.split("/").map(en).join("/")}`;
        return { name: x.n, video: x.k === "video", thumb: x.th ? `/api/fs/thumb/${p}?v=${en(x.v)}` : "", url: base + p + (REMOTE && x.k === "image" ? `?w=1600&v=${en(x.v)}` : "") }; }), ls.indexOf(r));
    }

    /* ---- 走动：进文件夹、换栏目都进历史，返回键一层层退。每一步都带着打开前的状态（base）：网页终端看到没有自己的标记会以为该关了 ---- */
    const base = history.state || {}, st = () => ({ ...base, fm: S.depth, tab: S.tab, pid: S.pid, dir: S.dir });
    function go(x) { S.pos[S.dir] = body.scrollTop; S.seq++; clearTimeout(S.ft); Object.assign(S, x, { find: "" }); inp.value = ""; S.top = ++S.depth; history.pushState(st(), "", location.hash || "#/"); load(); }
    const pop = ev => {
      if (typeof LB !== "undefined" && LB) return;         // 在关放大看的那一层，不是我的
      const s = ev.state;
      if (!s || !s.fm) return gone();
      S.seq++; clearTimeout(S.ft); Object.assign(S, { depth: s.fm, tab: s.tab, pid: s.pid, dir: s.dir, find: "" }); inp.value = ""; load(true);
    };
    function gone() {
      if (F !== S) return; F = null; S.seq++; clearTimeout(S.ft); m.remove();
      removeEventListener("popstate", pop); document.removeEventListener("keydown", keys, true);
      if (back && back.isConnected) back.focus({ preventScroll: true });
    }
    const close = then => { const n = S.depth; gone(); if (then) addEventListener("popstate", () => setTimeout(then, 0), { once: true }); history.go(-n); };      // 历史里不留多余的步子；选完的动作等退回去了再做
    const keys = ev => {
      if (typeof LB !== "undefined" && LB) return;
      if (ev.key === "Escape" && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); ev.stopPropagation(); if (S.find) { inp.value = S.find = ""; load(); } else close(); }
      else if ((ev.key === "Enter" || ev.key === " ") && ev.target.classList && ev.target.classList.contains("fm-c")) { ev.preventDefault(); ev.target.click(); }
    };
    S.depth = 1; history.pushState(st(), "", location.hash || "#/");
    addEventListener("popstate", pop); document.addEventListener("keydown", keys, true);

    body.addEventListener("error", ev => { if (ev.target.tagName === "IMG") ev.target.remove(); }, true);      // 出不了缩略图：露出下面的类型标
    body.addEventListener("load", ev => { if (ev.target.tagName === "IMG") ev.target.classList.add("in"); }, true);
    body.onclick = ev => {
      if (ev.target.closest(".fm-more")) { const t = body.scrollTop; S.shown += PAGE; draw(); body.scrollTop = t; return; }
      const el = ev.target.closest(".fm-c"); if (!el) return;
      const r = S.view[+el.dataset.i];
      if (ev.target.closest(".fm-look")) return look(r);
      if (r.dir && !ev.target.closest(".fm-ck")) return go({ dir: r.rel, tab: "proj" });
      toggle(el, r);
    };
    q(".fm-tabs").onclick = ev => { const b = ev.target.closest("[data-tab]"); if (b && b.dataset.tab !== S.tab) go({ tab: b.dataset.tab }); };
    q(".fm-crumb").onclick = ev => { const b = ev.target.closest("[data-go]"); if (b) go({ dir: b.dataset.go }); };
    q(".fm-nav").onclick = ev => {
      const b = ev.target.closest("button"); if (!b || b.disabled) return;
      if (b.dataset.nav === "up") go({ dir: S.dir.includes("/") ? S.dir.slice(0, S.dir.lastIndexOf("/")) : "" });
      else { q(".fm-nav").querySelectorAll("button").forEach(x => { x.disabled = true; }); history.go(b.dataset.nav === "back" ? -1 : 1); }      // 等 popstate 到了再放开，连点不会退过头
    };
    q(".fm-crumb").onchange = ev => { if (ev.target.value) go({ pid: ev.target.value, dir: "" }); };
    q(".fm-sort").onclick = () => { S.sort = S.sort === "name" ? "new" : "name"; localStorage.setItem("hub.fm.sort", S.sort); draw(); };
    inp.oninput = () => { clearTimeout(S.ft); S.ft = setTimeout(() => { S.find = inp.value; load(); }, REMOTE ? 450 : 200); };
    q(".fm-x").onclick = () => close();
    m.onmousedown = ev => { S.out = ev.target === m; };
    m.onclick = ev => { if (ev.target === m && S.out && !S.sel.size) close(); };       // 选了东西时点外面不关，免得白选
    q(".fm-clear").onclick = () => { S.sel.clear(); draw(); };
    q(".fm-down").onclick = () => {
      const rs = [...S.sel.values()];
      if (!REMOTE) return api("/api/reveal", { path: rs[0].root + "/" + rs[0].rel }).catch(x => toast(x.message));
      if (rs.length > 5 && !confirm(`一次下载 ${rs.length} 个文件？`)) return;
      close(() => rs.forEach(r => { const j = hubGet({ pid: r.pid, rel: r.rel, name: r.n, size: r.s }); if (j) j.done.catch(() => {}); }));
    };
    if (q(".fm-ok")) q(".fm-ok").onclick = () => { const rs = [...S.sel.values()]; close(() => onPick(rs)); };
    draw(); body.innerHTML = ""; load();
    api("/api/fs/projects").then(r => { if (F === S) { S.projs = r.items; crumbs(); } }, () => {});
    if (matchMedia("(pointer: fine)").matches) inp.focus({ preventScroll: true }); else body.focus({ preventScroll: true });
  }

  /* 同一个文件夹的写在一起；agent 就在这个项目根上干活时用相对路径，其他写完整路径 */
  function say(items, { pid, cwd } = {}) {
    const by = new Map(), c = (cwd || "").replace(/\/+$/, "");
    for (const r of items) {
      const near = r.pid === pid && (!c || c === (r.root || "").replace(/\/+$/, "")), i = r.rel.lastIndexOf("/");
      const d = (near ? "" : r.root.replace(/\/+$/, "") + "/") + (i < 0 ? "" : r.rel.slice(0, i + 1)), n = r.rel.slice(i + 1) + (r.dir ? "/" : "");
      if (!by.has(d)) by.set(d, []); by.get(d).push(n);
    }
    return [...by].map(([d, ns]) => `请看 ${d || "项目根目录"} 里的${ns.every(n => n.endsWith("/")) ? "文件夹" : "文件"}：${ns.join("、")}`).join("\n");
  }
  window.hubFiles = { open, say };
})();
