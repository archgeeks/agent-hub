"use strict";
/* 成果：最近交付、成果列表、成果查看。依赖 app.js 的 $ api esc enc md fmt ago toast renderSide loadOverview。 */
const KIND = { image: "图片", gallery: "图集", pdf: "PDF", html: "网页", doc: "文档", table: "表格", video: "视频", audio: "音频", folder: "文件夹", file: "文件" };
const EXT_LABEL = { xlsx: "Excel", xls: "Excel", docx: "Word", doc: "Word", pptx: "PPT", ppt: "PPT", key: "Keynote", pages: "Pages",
  numbers: "Numbers", dxf: "DXF", dwg: "DWG", ifc: "IFC", glb: "GLB", gltf: "glTF", "3dm": "Rhino", skp: "SketchUp", zip: "ZIP",
  mp4: "MP4", mov: "MOV", webm: "WebM", md: "Markdown", txt: "TXT", csv: "CSV", pdf: "PDF" };
function typeLabel(it) {
  if (["image", "gallery", "html", "folder"].includes(it.kind)) return KIND[it.kind];
  return extLabel((it.files || [])[0] || it.path || "") || KIND[it.kind] || "文件";
}
/* 按文件名的扩展名给标签；没有扩展名返回空串 */
function extLabel(path) {
  const name = String(path).split("/").pop();
  const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
  return EXT_LABEL[ext] || (ext && ext.length <= 5 ? ext.toUpperCase() : "");
}
const STATUS = { approved: "已通过", changes: "需修改", rejected: "否决" };
let FILES = null;
/* 远程（经中继域名、加密通道打开）：PDF 逐页看（手机浏览器多半不直接显示 PDF），文件能「取原件」，
   网页成果要隔离运行、暂不在远程打开，在 Mac 屏幕上弹窗的按钮不给 */
const REMOTE = !!window.HUB_REMOTE;
/* 网页成果在远程不直接运行：它的脚本会跑在中台的源里，能经加密通道调中台接口。隔离运行之前先给封面。
   （2026-12-07 重构时这个函数被误删，手机打开网页成果报 Can't find variable: remoteHtml；2026-12-13 补回） */
/* 2026-12-13 作者定方案 A：手机上看 Mac 渲染的整页长图（脚本不到手机上），电脑宽度 / 手机宽度两种，点图全屏放大。
   要交互：成果页「发到AI传送门」，在微信里打开（微信浏览器和中台隔开）。 */
const hsUrl = (pid, rel, m) => `/api/htmlshot/${enc(pid)}?rel=${enc(rel)}&m=${m}`;
const remoteHtml = (pid, rel) => `<div class="panel hshot" data-pid="${esc(pid)}" data-rel="${esc(rel)}">
  <div class="row"><span class="sub">Mac 渲染的整页截图，网页里的交互用不了（要交互就取原件，或发到微信里打开）；第一次截要几秒。</span><span class="spacer"></span>
  <button class="btn primary" data-hs="desktop">电脑宽度</button><button class="btn" data-hs="phone">手机宽度</button></div>
  <img class="hs-img" alt="整页截图" src="${hsUrl(pid, rel, "desktop")}"><div class="sub hs-err" hidden>截图没成功，回 Mac 上打开看。</div></div>`;
document.addEventListener("click", e => {
  const b = e.target.closest("[data-hs]");
  if (b) {
    const box = b.closest(".hshot"), img = box.querySelector(".hs-img");
    box.querySelectorAll("[data-hs]").forEach(x => x.classList.toggle("primary", x === b));
    img.hidden = false; box.querySelector(".hs-err").hidden = true;
    img.src = hsUrl(box.dataset.pid, box.dataset.rel, b.dataset.hs);
    return;
  }
  const im = e.target.closest(".hs-img");
  if (im && typeof lightbox === "function") lightbox([{ url: im.src, name: "整页截图" }], 0);
});
document.addEventListener("error", e => {
  const t = e.target;
  if (t.classList && t.classList.contains("hs-img")) { t.hidden = true; t.parentElement.querySelector(".hs-err").hidden = false; }
}, true);
/* 不用写在标签里的事件代码（远程页面的安全策略不允许）：点图切换适应 / 放大，加载失败的图拿掉 */
document.addEventListener("click", e => {
  const el = e.target.closest("[data-tog]"); if (!el) return;
  el.classList.toggle(el.dataset.tog);
  if (el.dataset.orig && !el.classList.contains("fit")) {          // 远程：要看原尺寸了才取原图
    const u = el.dataset.orig, big = new Image(); delete el.dataset.orig; toast("正在取原图…");
    big.onload = () => { if (el.isConnected) el.src = u; }; big.onerror = () => { el.dataset.orig = u; toast("原图没取到，再点两下重试"); }; big.src = u;
  }
});
/* 远程看图先小后大（2026-12-16）：格子里 480 宽，大图按屏幕宽度取（几档，好缓存）；先铺手边已有的小图，到了再换；原尺寸才取原图。
   v = 版本：带上它 Service Worker 就把这张存在设备上，再看不走网络。本机直接用原图。 */
const PIC_W = [1200, 1600, 2048].find(w => w >= innerWidth * devicePixelRatio) || 2048;
const picUrl = (u, v, w) => REMOTE && /\.(png|jpe?g|webp)$/i.test(u) ? `${u}?w=${w}${v ? "&v=" + encodeURIComponent(v) : ""}` : u;
function picBig(u, v, under, title) {
  const big = picUrl(u, v, PIC_W), t = title ? ` title="${title}"` : "";
  return big === u ? `<img src="${u}" class="fit" data-tog="fit"${t}>`
    : `<img src="${under || big}" class="fit${under ? " lowq" : ""}" data-tog="fit" data-orig="${u}"${under ? ` data-big="${big}"` : ""}${t}>`;
}
function picWire(root) {
  root.querySelectorAll("img[data-big]").forEach(img => {
    const u = img.dataset.big, big = new Image(); delete img.dataset.big;
    const swap = () => { if (img.isConnected && img.dataset.orig) img.src = u; img.classList.remove("lowq"); };
    big.onload = swap; big.onerror = () => { img.classList.remove("lowq"); toast("大图没取到，先看小图"); }; big.src = u;
  });
}
document.addEventListener("error", e => { if (e.target && e.target.dataset && e.target.dataset.gone) e.target.remove(); }, true);
/* pack = 网页：它用到的图片、脚本、视频一起打成 zip（单文件网页就给那一个 html） */
const origBtn = (u, pack) => REMOTE ? `<button class="btn" data-orig="${esc(u + (u.includes("?") ? "&" : "?") + "orig=1" + (pack ? "&pack=1" : ""))}"${pack ? ` title="网页带着图片、脚本等素材的，会一起打成 zip"` : ""}>取原件</button>` : "";
/* 取原件（2026-12-07 改为分块续传）：页面自己经加密通道按 1MB 一块（Range）取，取完再交给浏览器保存。
   - 原来整份一次传：40MB 经烂网络传到一半连接一断就前功尽弃（用户反馈：总在 50% 左右失败）；
     整份一口气塞进中继还会把心跳堵在后面，反倒触发断线重连。
   - 现在：一块失败只重取这一块，等连上了接着取；不设总时限、不放弃，直到取完或你点「取消」。
   - 进度在悬浮圆圈里（见下面 dlBox；离开这一页也接着取）；电脑取完直接下载，手机点「保存」弹分享面板（存储到文件）。
   - 原来的 <a download> 在 Windows Chrome 上不经 Service Worker、下到中继的 404（2026-12-06）。 */
const DL = new Map();                        // 地址 → 正在取 / 取完待保存的任务
const DL_CHUNK = 1 << 20;
const mb = n => (n / 1048576).toFixed(n >= 10 * 1048576 ? 0 : 1);
const sleep = ms => new Promise(r => setTimeout(r, ms));
/* 手机取完给「保存」：直接下载。iPhone 主屏幕 App 里网页下不了文件（硬下会卡在预览里退不出来），走分享面板、选「存储到文件」。
   曾加过单独的「分享」按钮（2026-12-07），实测 iPhone 网页分享 PDF 时面板里没有微信（系统按 App 的分享扩展声明筛掉了），
   而先存到「文件」再分享就有；分享按钮和保存弹的是同一个面板，用户定去掉。 */
const DL_IOS = /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const DL_STANDALONE = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
async function origShare(f) {
  if (!(navigator.canShare && navigator.canShare({ files: [f] }))) { toast("这个浏览器不能直接分享文件：先「保存」，再从文件里分享"); return false; }
  try { await navigator.share({ files: [f] }); return true; }
  catch (e) { if (e.name === "AbortError") return false; toast(e.name === "NotAllowedError" ? "再点一下分享" : "分享没成：" + e.message); return false; }
}
async function origSave(f) {
  if (DL_IOS && DL_STANDALONE) return origShare(f);
  const a = document.createElement("a"), url = URL.createObjectURL(f);
  a.href = url; a.download = f.name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
  return true;
}
/* 传输悬浮圈（2026-12-23 用户嫌顶部的进度条挡内容，手机上更挡；✕ 又是取消，关不掉）：
   - 平时只是一个小圆圈（总进度），按住可拖到任意位置，位置记在这台设备上；点开看每个文件，「收起」不影响传输，「取消」才停。
   - 位置按比例存（0 = 最左 / 最上，1 = 最右 / 最下），由样式换算：转屏、改窗口大小、展开收起都不会跑出屏幕。
   - 手机取完要点一下才能存（分享面板要「手指刚点过」）：圆圈变成「保存」，点它直接存。
   - 收起时清掉已经结束的；下载已存好的，圆圈停 8 秒自己消失。每行挂 row.dl = { got, size }，圆圈盯着行的变化自己重画。 */
const DOCK_KEY = "hub.dock";
function dlBox() {
  const old = document.querySelector(".dlq-l"); if (old) return old;
  let pos = { x: 1, y: .6 }, t = 0, moved = false;
  try { const p = JSON.parse(localStorage.getItem(DOCK_KEY)); if (p && p.x >= 0 && p.x <= 1 && p.y >= 0 && p.y <= 1) pos = p; else toast("进度在小圆圈里：点开看详情，按住可以拖走", 4000); } catch { /* 存不了就用默认位置 */ }
  const q = document.createElement("div"); q.className = "dlq";
  q.innerHTML = `<button class="dlq-o"><svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="20"/><circle class="v" cx="24" cy="24" r="20" pathLength="100"/></svg><span></span><i hidden></i></button>
    <div class="dlq-p"><div class="dlq-h"><b></b><button class="dlq-f">收起</button></div><div class="dlq-l"></div></div>`;
  const o = q.querySelector(".dlq-o"), head = q.querySelector(".dlq-h"), list = q.querySelector(".dlq-l");
  const rows = () => [...list.children], has = (r, c) => r.classList.contains(c), over = r => has(r, "ok") || has(r, "bad");
  const unsaved = r => has(r, "ok") && !!r.querySelector(".dlj-save") && !has(r, "saved");
  const place = () => { q.style.setProperty("--x", pos.x); q.style.setProperty("--y", pos.y); };
  const keep = () => { try { localStorage.setItem(DOCK_KEY, JSON.stringify(pos)); } catch { /* 下次用默认位置 */ } };
  const sweep = () => rows().forEach(r => { if (over(r) && !unsaved(r)) r.querySelector(".dlj-x").click(); });
  const fold = () => { q.classList.remove("open"); sweep(); };
  q.open = () => { q.classList.add("open"); paint(); };
  function paint() {
    const all = rows(); if (!all.length) { ob.disconnect(); clearTimeout(t); q.remove(); return; }
    const run = all.filter(r => !over(r)), save = all.filter(unsaved), bad = all.some(r => has(r, "bad"));
    let got = 0, size = 0; for (const r of run) if (r.dl) { got += r.dl.got; size += r.dl.size; }
    const p = size ? Math.min(99, Math.floor(got * 100 / size)) : 0, wait = run.some(r => has(r, "retry"));
    const s = run.length ? (wait ? "wait" : "run") : save.length ? "save" : bad ? "bad" : "ok";
    o.className = "dlq-o " + s;
    o.querySelector(".v").style.strokeDasharray = `${run.length ? p : 100} 100`;
    o.querySelector("span").textContent = { save: "保存", bad: "!", ok: "✓" }[s] || p + "%";
    const n = o.querySelector("i"); n.hidden = all.length < 2; n.textContent = all.length; n.className = run.length && save.length ? "g" : run.length && bad ? "r" : "";
    head.querySelector("b").textContent = run.length ? `正在传 ${run.length} 个文件` : save.length ? "取到了，点「保存」" : bad ? "有文件没传成" : "传完了";
    o.title = (s === "save" ? "取到了，点一下保存" : (wait ? "网络断了，连上后接着传" : head.textContent.replace("收起", "")) + "，点开看详情") + "；按住可拖动"; o.setAttribute("aria-label", o.title);
    clearTimeout(t); t = 0;
    if (!q.classList.contains("open") && all.every(r => has(r, "ok") && !unsaved(r) && r.dl && r.dl.down)) t = setTimeout(sweep, 8000);
  }
  /* 拖动：量出比例 0 和 1 时各在哪，手指走多远就换算成比例 */
  const drag = el => {
    let a = null;
    el.addEventListener("pointerdown", e => { moved = false; if (e.button || !e.isPrimary || e.target.closest(".dlq-f")) return; a = { id: e.pointerId, x: e.clientX, y: e.clientY }; el.setPointerCapture(a.id); });      // 按下就捕获：甩得快，第一下移动已经在圆圈外面了
    el.addEventListener("pointermove", e => {
      if (!a || e.pointerId !== a.id) return;
      const dx = e.clientX - a.x, dy = e.clientY - a.y;
      if (!a.r) {
        if (Math.hypot(dx, dy) < 6) return;                 // 手抖不算拖
        const at = q.getBoundingClientRect(), was = pos;
        pos = { x: 0, y: 0 }; place(); const r0 = q.getBoundingClientRect(); pos = { x: 1, y: 1 }; place(); const r1 = q.getBoundingClientRect(); pos = was; place();
        a.r = [at, r0, r1]; moved = true; q.classList.add("drag");
      }
      const [at, r0, r1] = a.r, f = (v, lo, hi) => hi - lo < 1 ? 0 : Math.min(1, Math.max(0, (v - lo) / (hi - lo)));
      pos = { x: f(at.left + dx, r0.left, r1.left), y: f(at.top + dy, r0.top, r1.top) }; place();
    });
    const end = () => { if (a && a.r) { keep(); q.classList.remove("drag"); } a = null; };
    el.addEventListener("pointerup", end); el.addEventListener("pointercancel", end); el.addEventListener("lostpointercapture", e => { if (e.target === el) end(); });      // 触摸先被里面的字捕获，转给圆圈时它会冒泡上来一次，不算
  };
  drag(o); drag(head);
  o.onclick = e => {
    if (moved && e.detail) { moved = false; return; }        // 拖完松手带出来的那一下点击；键盘按的（detail 为 0）照常
    keep();
    const all = rows(); if (all.length === 1 && unsaved(all[0])) all[0].querySelector(".dlj-save").click(); else q.open();
  };
  q.querySelector(".dlq-f").onclick = fold;
  const ob = new MutationObserver(paint); ob.observe(list, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "style"] });
  place(); document.body.appendChild(q);
  return list;
}
const dlOpen = () => { const q = document.querySelector(".dlq"); if (q) q.open(); };
/* 手机取完的「保存」：存好了这一行就算完；没存成（分享面板点了取消）就展开，让你再点或不要了 */
function dlSaveBtn(row, st, file, text) {
  st.innerHTML = `<span>${esc(text)}</span><button class="btn primary dlj-save">保存</button>`;
  st.querySelector(".dlj-save").onclick = async () => {
    if (!await origSave(file)) return dlOpen();
    row.classList.add("saved"); if (!(DL_IOS && DL_STANDALONE)) toast("已保存到下载");
  };
}
function dlStart(url) {
  const name = decodeURIComponent(new URL(url, location.href).pathname.split("/").pop() || "file");
  const job = { url, name, got: 0, total: 0, parts: [], stop: false, file: null };
  DL.set(url, job);
  const row = document.createElement("div"); row.className = "dlj";
  row.innerHTML = `<div class="dlj-h"><b title="${esc(name)}">${esc(name)}</b><span class="dlj-s">准备取原件…</span><button class="dlj-x">取消</button></div><div class="dlj-p"><i></i></div>`;
  row.dl = { got: 0, size: 0, down: true }; dlBox().appendChild(row);
  const st = row.querySelector(".dlj-s"), bar = row.querySelector(".dlj-p i");
  const done = () => { row.remove(); DL.delete(url); }, x = row.querySelector(".dlj-x");
  x.onclick = () => { if (!job.file && !job.stop && !confirm(`不取「${name}」了？已取的 ${mb(job.got)} MB 会丢掉`)) return; job.stop = true; done(); };
  (async () => {
    let tries = 0, type = "application/octet-stream", t0 = performance.now(), g0 = 0;
    while (!job.stop && (!job.total || job.got < job.total)) {
      try {
        const r = await fetch(url, { headers: { Range: `bytes=${job.got}-${job.got + DL_CHUNK - 1}` }, cache: "no-store" });
        if (r.status === 404 || r.status === 400) { const j = await r.json().catch(() => ({})); throw Object.assign(new Error(j.error || "文件不在了"), { fatal: true }); }
        if (r.status !== 206 && r.status !== 200) throw new Error("HTTP " + r.status);
        const b = new Uint8Array(await r.arrayBuffer());
        type = (r.headers.get("Content-Type") || type).split(";")[0];
        if (r.status === 200) { job.parts = [b]; job.got = job.total = b.length; break; }     // 没按片段给：就是整份
        const m = (r.headers.get("Content-Range") || "").match(/\/(\d+)$/);
        job.total = m ? +m[1] : job.total;
        if (!b.length && job.got < job.total) throw new Error("空的一块");
        job.parts.push(b); job.got += b.length; tries = 0;
        const now = performance.now(), sp = now - t0 > 1500 ? (job.got - g0) / ((now - t0) / 1000) : 0;
        if (now - t0 > 6000) { t0 = now; g0 = job.got; }
        row.dl.got = job.got; row.dl.size = job.total;
        bar.style.width = (job.total ? job.got / job.total * 100 : 0) + "%";
        st.textContent = `${job.total ? Math.floor(job.got * 100 / job.total) : 0}% · ${mb(job.got)}/${mb(job.total)} MB${sp ? ` · ${mb(sp)} MB/s` : ""}`;
        if (!job.total) break;
      } catch (e) {
        if (job.stop) return;
        if (e.fatal) { st.textContent = "取不了：" + e.message; row.classList.add("bad"); x.textContent = "✕"; job.stop = true; return; }
        tries++;
        const wait = Math.min(15000, 1000 * 2 ** Math.min(tries - 1, 4));     // 1、2、4、8、15 秒；取到一块就归零
        st.textContent = `网络不好，${Math.round(wait / 1000)} 秒后重试 · 已取 ${mb(job.got)}/${job.total ? mb(job.total) : "?"} MB`;
        row.classList.add("retry"); await sleep(wait); row.classList.remove("retry");
      }
    }
    if (job.stop) return;
    job.file = new File(job.parts, job.name, { type }); job.parts = [];
    bar.style.width = "100%"; x.textContent = "✕"; row.classList.add("ok");
    if (matchMedia("(pointer: coarse)").matches) {        // 手机：分享面板要「手指刚点过」，给按钮；保存、分享都能点，点 ✕ 才收起
      dlSaveBtn(row, st, job.file, `取到了 ${mb(job.file.size)} MB`);
    } else { st.textContent = "取到了，正在保存…"; if (await origSave(job.file)) done(); }
  })();
}
document.addEventListener("click", e => {
  const btn = e.target.closest("[data-orig]"); if (!btn) return;
  e.preventDefault();
  const u = btn.dataset.orig, m = /^\/f\/([^/]+)\/([^?]+)\?/.exec(u);
  if (REMOTE && m && btn.tagName === "BUTTON") return hubGet({ pid: decodeURIComponent(m[1]), rel: m[2].split("/").map(decodeURIComponent).join("/"), pack: /[?&]pack=1(&|$)/.test(u) });      // 项目文件走新的下载（xfer.js）；发到设备的文件照旧
  if (DL.has(u)) return (dlOpen(), toast("已经在取了"));
  dlStart(u);
});
/* PDF 逐页看（2026-12-07 改）：烂网络下浏览器一次发一堆页图请求、PNG 又大，取到十几页后面全空白（用户反馈）。
   现在：页图是 JPEG（Mac 那边出、Mac 也缓存着免得重转）；看过的页存在本设备（Service Worker，带版本），再开不走网络；最多同时取 2 页，先取屏幕上看得到的，再按页码往下；
   取不到的页显示「重试中」、过几秒自动再取，不放弃；占位按第一页的长宽比，页面不跳。 */
async function pdfPages(el) {
  const u = el.dataset.u;
  let n = 0, size = 0, err = "", ver = "";
  for (let k = 0; ; k++) {           // 页数也要能等：网络不好时多试几次
    try { const r = await fetch(u + "?pages=1", { cache: "no-store" }), j = await r.json(); n = r.ok ? j.pages : 0; size = j.size || 0; err = j.error || ""; ver = j.v || ""; if (r.ok || r.status < 500) break; }
    catch (e) { err = e.message; }
    if (k >= 5 || !el.isConnected) break;
    el.innerHTML = `<div class="panel sub">网络不好，正在重试取页数（第 ${k + 1} 次）…</div>`; await sleep(2000 * (k + 1));
  }
  if (!n) {          // 出不了页图：小的直接显示原 PDF，大的给取原件
    el.innerHTML = size && size <= 10 * 1024 * 1024 ? `<iframe class="vframe" src="${u}"></iframe>`
      : `<div class="panel">逐页预览出不来（${esc(err || "原因不明")}），可以点上面「取原件」。</div>`;
    return;
  }
  /* 页图宽度只取三档（2026-12-07 用户定：预览 1536 够了）：屏幕要多少取最近的一档，档位少，浏览器缓存才容易命中 */
  const need = (el.clientWidth || 900) * (window.devicePixelRatio || 1), w = need <= 800 ? 768 : need <= 1200 ? 1152 : 1536;
  const N = Math.min(n, 800);
  el.innerHTML = `<div class="sub" style="margin-bottom:6px">共 ${n} 页（看到哪页取哪页，点页面放大）</div>` +
    Array.from({ length: N }, (_, i) => `<div class="pg" data-p="${i + 1}"><div class="pg-ph">第 ${i + 1} 页</div><span>${i + 1}</span></div>`).join("");
  const want = new Set(), vis = new Set(); let active = 0;
  const near = new IntersectionObserver(es => { for (const e of es) if (e.isIntersecting) { want.add(+e.target.dataset.p); near.unobserve(e.target); } pump(); }, { rootMargin: "1500px 0px" });
  const seen = new IntersectionObserver(es => { for (const e of es) (e.isIntersecting ? vis.add : vis.delete).call(vis, +e.target.dataset.p); pump(); });
  el.querySelectorAll(".pg").forEach(p => { near.observe(p); seen.observe(p); });
  function pump() {
    if (!el.isConnected) { near.disconnect(); seen.disconnect(); return; }
    while (active < 2 && want.size) {
      const v = [...want].filter(p => vis.has(p)), p = Math.min(...(v.length ? v : [...want]));
      want.delete(p); active++;
      load(p).finally(() => { active--; pump(); });
    }
  }
  async function load(p) {
    const pg = el.querySelector(`.pg[data-p="${p}"]`), ph = pg.querySelector(".pg-ph");
    ph.textContent = `第 ${p} 页 · 取中…`;
    for (let k = 1; el.isConnected; k++) {
      try {
        const r = await fetch(`${u}?page=${p}&w=${w}${ver ? "&v=" + encodeURIComponent(ver) : ""}`);   // 带版本：远程的 Service Worker 按它缓存在本设备
        if (!r.ok) throw new Error("HTTP " + r.status);
        const b = await r.blob(); if (!b.size) throw new Error("空的");
        const img = new Image(); img.alt = `第 ${p} 页`; img.dataset.tog = "zoom";
        img.src = URL.createObjectURL(b); await img.decode().catch(() => {});
        if (img.naturalWidth && !el.style.getPropertyValue("--ar")) el.style.setProperty("--ar", `${img.naturalWidth} / ${img.naturalHeight}`);
        ph.replaceWith(img); return;
      } catch (e) {
        const wait = Math.min(15000, 1500 * 2 ** Math.min(k - 1, 3));
        ph.textContent = `第 ${p} 页 · 网络不好，${Math.round(wait / 1000)} 秒后重试（第 ${k} 次）`; ph.classList.add("retry");
        await sleep(wait); ph.classList.remove("retry"); ph.textContent = `第 ${p} 页 · 取中…`;
      }
    }
  }
}
/* 远程看视频（2026-12-05）：大视频先问 Mac 要 720p 预览版（没有就在 Mac 上现转，这里显示进度）；也可以直接看原片（按片段边收边播） */
const mbs = n => n >= 1048576 ? (n / 1048576).toFixed(n >= 104857600 ? 0 : 1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
async function remoteVideo(el) {
  const u = el.dataset.u;
  const play = (src, note) => { el.dataset.done = 1; el.innerHTML = `<video class="vvideo" src="${src}" controls playsinline preload="metadata"></video>${note ? `<div class="sub" style="margin-top:6px">${note}</div>` : ""}`; };
  let j = {};
  el.onclick = ev => { if (ev.target.closest("[data-vorig]")) { ev.preventDefault(); play(u, `原片 ${mbs(j.size || 0)}（按片段边收边播，网慢时会缓冲）`); } };
  const tick = async () => {
    if (!el.isConnected || el.dataset.done) return;
    try { j = await (await fetch(u + "?vprep=1")).json(); } catch (e) { j = { err: e.message }; }
    if (el.dataset.done) return;
    if (j.small || (!j.ready && j.size == null && !j.err)) return play(u);
    if (j.ready) return play(u + "?pv=1", `远程预览版 720p（${mbs(j.psize)}，原片 ${mbs(j.size)}）· <a href="#" data-vorig="1">看原片</a>`);
    el.innerHTML = `<div class="panel">${j.err ? "预览版转不出来：" + esc(j.err) : j.queued ? "排队等着转预览版…" : `正在 Mac 上为远程转一份 720p 预览版… ${Math.round((j.p || 0) * 100)}%`}
      <p class="sub">原片 ${mbs(j.size || 0)}，经中继直接看可能很慢。转好会自动播放（转好的会留着，下次直接看）。</p>
      <div class="row"><button class="btn ghost" data-vorig="1">先看原片</button></div></div>`;
    if (!j.err) setTimeout(tick, 2000);
  };
  el.innerHTML = `<div class="panel sub">加载中…</div>`;
  tick();
}
async function fileBase() { if (!FILES) FILES = (await apiView("/api/files")).base; return FILES; }
const furl = (pid, rel) => FILES + pid + "/" + rel.split("/").map(enc).join("/");
const isImg = f => /\.(png|jpe?g|webp|gif|svg)$/i.test(f || "");

function statusTag(s) { return s && STATUS[s] ? `<span class="st st-${s}">${STATUS[s]}</span>` : ""; }
const baseName = f => String(f || "").split("/").pop();
// 卡片封面：服务端给的小 JPEG（带版本，可长期缓存）；老数据没有 cov 时退回原来的取法
const covUrl = (pid, id, v) => `/api/cover/${enc(pid)}/${enc(id)}?v=${enc(v)}`;
function thumb(it, pid) {
  if (it.cov && (it.kind === "folder" || (it.files || []).some(isImg)))
    return `<div class="th" style="background-image:url('${covUrl(pid, it.id, it.cov)}')"></div>`;
  if (it.cov && ["pdf", "html", "file", "video"].includes(it.kind))
    return `<div class="th th-k"><span>${typeLabel(it)}</span><img class="cov" loading="lazy" src="${covUrl(pid, it.id, it.cov)}" data-gone="1"></div>`;
  if (it.kind === "folder") {
    const es = it.entries || [], im = es.find(e => e.kind === "image");
    if (im) return `<div class="th" style="background-image:url('${picUrl(furl(pid, im.rel), im.mtime && `${Math.floor(im.mtime)}-${im.size}`, 480)}')"></div>`;
    return es.length ? `<div class="th th-doc">${esc(es.slice(0, 7).map(e => baseName(e.rel)).join("\n"))}</div>`
      : `<div class="th th-k"><span>文件夹</span></div>`;
  }
  const img = (it.files || []).find(isImg);
  if (img) return `<div class="th" style="background-image:url('${picUrl(furl(pid, img), null, 480)}')"></div>`;
  if (it.excerpt) return `<div class="th th-doc">${esc(it.excerpt.replace(/^#+\s*/gm, "").split("\n").filter(l => l.trim()).slice(0, 7).join("\n"))}</div>`;
  const cov = ["pdf", "html", "file", "video"].includes(it.kind)
    ? `<img class="cov" loading="lazy" src="/api/thumb/${enc(pid)}/${enc(it.id)}" data-gone="1">` : "";
  return `<div class="th th-k"><span>${typeLabel(it)}</span>${cov}</div>`;
}
function card(it, pid, showProject) {
  return `<a class="icard${it.missing ? " gone" : ""}" href="#/i/${enc(pid)}/${enc(it.id)}">${thumb(it, pid)}
    <div class="ib"><div class="t" title="${esc(it.title)}">${esc(it.title)}</div>
    <div class="m"><span>${typeLabel(it)}${it.kind === "gallery" ? " " + it.files.length + " 张" : ""}${it.kind === "folder" && it.n_files != null ? " · " + it.n_files + " 个文件" : ""}</span>${it.deliveries > 1 ? `<span title="同一成果交付过 ${it.deliveries} 次">第 ${it.deliveries} 版</span>` : ""}
      ${showProject ? `<span>${esc(it.project || "")}</span>` : ""}<span>${ago(it.when || it.created || it.updated)}</span>${statusTag(it.status)}
      ${it.n_open ? `<span class="st st-open">批注 ${it.n_open}</span>` : ""}${it.missing ? "<span>文件已不在</span>" : ""}</div>
    ${it.note || it.dir ? `<div class="nt1" title="${esc(it.note || it.dir)}">${esc((it.note || it.dir).split("\n")[0])}</div>` : ""}</div></a>`;
}
/* 按交付日期分组（2026-12-14 用户定）：最新的在最上面，同一天交付的都在一起。日期按看的这台设备的时区。 */
function byDay(list, one) {
  const key = off => { const d = new Date(); d.setDate(d.getDate() - off); return dayKey(d); }, near = { [key(0)]: "今天", [key(1)]: "昨天" };
  const days = new Map();
  for (const it of list) { const k = dayKey(it.when); if (!days.has(k)) days.set(k, []); days.get(k).push(it); }
  return [...days].map(([k, its]) => `<h3 class="grp">${near[k] ? near[k] + " · " : ""}${k}</h3><div class="icards">${its.map(one).join("")}</div>`).join("");
}

/* ---------- 最近交付（全局） ---------- */
async function viewRecent() {
  const nav = VIEW.nav;
  await fileBase();
  renderSide("recent");
  const r = await apiView("/api/recent?limit=80");
  if (nav !== VIEW.nav) return;
  $("#main").innerHTML = `<h1>最近交付</h1><div class="sub" style="margin-bottom:16px">agent 在终端里用 <code>hub add</code> 登记的阶段性成果，以及随手问里生成的图和文件，按交付日期排，最新的在最上面。</div>` +
    (r.length ? byDay(r, it => card(it, it.pid, true)) : `<div class="empty">还没有交付。agent 交付成果时会给出链接，点开就到这里。</div>`);
}

/* ---------- 项目里的成果 ---------- */
let itemFilter = "all";
async function renderItems(pid, items, box) {
  await fileBase();
  const f = { all: () => true, noted: i => i.n_notes > 0 };
  const n = k => items.filter(f[k]).length;
  const list = items.filter(f[itemFilter]);
  box.innerHTML = `<div class="filters">${[["all", "全部"], ["noted", "有批注"]].map(([k, l]) =>
      `<button class="chip${itemFilter === k ? " on" : ""}" data-f="${k}">${l} ${n(k)}</button>`).join("")}</div>` +
    (byDay(list, it => card(it, pid)) || `<div class="empty">没有成果。</div>`);
  box.querySelectorAll(".chip").forEach(c => c.onclick = () => { itemFilter = c.dataset.f; renderItems(pid, items, box); });
}

/* ---------- 成果查看 ---------- */
let anchorNow = null;
function viewer(it, pid) {
  const f0 = (it.files || [])[0];
  switch (it.kind) {
    case "image": return `<div class="row" style="margin-bottom:8px"><span class="spacer"></span><button class="btn primary" id="rvimg">圈画审图</button></div><div class="vimg">${picBig(furl(pid, f0), (it.vs || {})[f0], it.cov && covUrl(pid, it.id, it.cov), "点击切换适应窗口 / 原尺寸")}</div>`;
    case "gallery": return `<div id="gal"></div>`;
    case "pdf": if (REMOTE) return `<div class="pdfp" id="pdfp" data-u="${furl(pid, f0)}">加载中…</div>`;
    // fallthrough
    case "html": if (REMOTE) return remoteHtml(pid, f0);
      return `<iframe class="vframe" src="${furl(pid, f0)}"></iframe>`;
    case "video": return REMOTE ? `<div class="rvid" data-u="${furl(pid, f0)}"></div>` : `<video class="vvideo" src="${furl(pid, f0)}" controls playsinline></video>`;
    case "audio": return `<div class="panel"><audio class="vaudio" src="${furl(pid, f0)}" controls></audio></div>`;
    case "folder": return `<div id="fold"></div>`;
    case "doc": case "table": return `<div id="vtext" class="panel md">加载中…</div>`;
    default: return `<div class="panel"><p>${esc(f0 || it.path || "")}</p><p class="sub">这种文件在数智中台里看不了，点上面「${REMOTE ? "取原件" : "用本机程序打开"}」。</p></div>`;
  }
}
function gallery(it, pid) {
  const files = it.files, ver = f => (it.vs || {})[f], small = f => picUrl(furl(pid, f), ver(f), 480); let cur = -1, pick = [];
  const box = $("#gal");
  const grid = () => {
    cur = -1; anchorNow = null; setAnchor();
    box.innerHTML = `<div class="row" style="margin-bottom:8px"><span class="sub">点图放大，左右键翻页；勾两张可以对比</span><span class="spacer"></span>
      <button class="btn primary" id="rvgo">圈画审图</button>
      <button class="btn" id="cmp" ${pick.length === 2 ? "" : "disabled"}>对比所选 ${pick.length}/2</button></div>
      <div class="ggrid">${files.map((f, i) => `<div class="gi${pick.includes(i) ? " pk" : ""}"><img loading="lazy" src="${small(f)}" data-i="${i}">
        <label><input type="checkbox" data-i="${i}" ${pick.includes(i) ? "checked" : ""}> ${esc(f.split("/").pop())}</label></div>`).join("")}</div>`;
    box.querySelectorAll("img").forEach(im => im.onclick = () => one(+im.dataset.i));
    box.querySelectorAll("input").forEach(cb => cb.onchange = () => {
      const i = +cb.dataset.i; pick = cb.checked ? [...pick.filter(x => x !== i), i].slice(-2) : pick.filter(x => x !== i); grid();
    });
    $("#cmp").onclick = () => compare();
    $("#rvgo").onclick = () => reviewer(it, pid, 0);
  };
  const one = i => {
    cur = i; anchorNow = files[i].split("/").pop(); setAnchor();
    box.innerHTML = `<div class="row" style="margin-bottom:8px"><button class="btn" id="back">← 全部</button>
      <button class="btn" id="prev">上一张</button><button class="btn" id="next">下一张</button><button class="btn primary" id="rvone">圈画这张</button>
      <span class="sub">${i + 1} / ${files.length} · ${esc(files[i])}</span></div>
      <div class="vimg">${picBig(furl(pid, files[i]), ver(files[i]), small(files[i]))}</div>`;
    picWire(box);
    $("#rvone").onclick = () => reviewer(it, pid, i);
    $("#back").onclick = grid; $("#prev").onclick = () => one((i - 1 + files.length) % files.length); $("#next").onclick = () => one((i + 1) % files.length);
  };
  const compare = () => {
    const [a, b] = pick; anchorNow = `${files[a].split("/").pop()} ↔ ${files[b].split("/").pop()}`; setAnchor();
    box.innerHTML = `<div class="row" style="margin-bottom:8px"><button class="btn" id="back">← 全部</button>
      <span class="sub">左：${esc(files[a].split("/").pop())}　右：${esc(files[b].split("/").pop())}　拖动滑杆</span></div>
      <div class="cmp"><img src="${picUrl(furl(pid, files[b]), ver(files[b]), PIC_W)}"><div class="top" id="ctop"><img src="${picUrl(furl(pid, files[a]), ver(files[a]), PIC_W)}"></div></div>
      <input type="range" id="crng" min="0" max="100" value="50" style="width:100%">`;
    const set = v => { $("#ctop").style.clipPath = `inset(0 ${100 - v}% 0 0)`; };
    set(50); $("#crng").oninput = e => set(+e.target.value); $("#back").onclick = grid;
  };
  document.onkeydown = e => {
    if (cur < 0 || /input|textarea/i.test(document.activeElement.tagName)) return;
    if (e.key === "ArrowLeft") $("#prev").click(); if (e.key === "ArrowRight") $("#next").click(); if (e.key === "Escape") $("#back").click();
  };
  grid();
}
/* 文件夹：左边文件清单，右边预览；看不了的给「用本机程序打开 / 在访达中显示」 */
const PREVIEW = ["image", "pdf", "html", "doc", "table", "video", "audio"];
function sizeText(n) { return n < 1024 ? n + " B" : n < 1 << 20 ? (n / 1024).toFixed(0) + " KB" : (n / (1 << 20)).toFixed(1) + " MB"; }
function folderView(it, pid, iid) {
  const box = $("#fold"), es = it.entries || [], base = (it.path || "") + "/";
  if (!es.length) { box.innerHTML = `<div class="panel sub">${it.missing ? "文件夹已不在原处。" : "文件夹是空的。"}</div>`; return; }
  const short = rel => rel.startsWith(base) ? rel.slice(base.length) : rel;
  box.innerHTML = `<div class="fold"><div class="flist">${es.map((e, i) => `<a href="#" data-i="${i}" title="${esc(short(e.rel))}">
      <span class="fn">${esc(short(e.rel))}</span><span class="fm">${esc(extLabel(e.rel) || "文件")} · ${sizeText(e.size)}</span></a>`).join("")}
      ${it.n_files > es.length ? `<div class="sub" style="padding:8px 10px">只列出前 ${es.length} 个，共 ${it.n_files} 个</div>` : ""}</div>
    <div class="fprev" id="fprev"></div></div>`;
  const show = i => {
    const e = es[i], u = furl(pid, e.rel), el = $("#fprev");
    box.querySelectorAll(".flist a").forEach(a => a.classList.toggle("on", +a.dataset.i === i));
    anchorNow = short(e.rel); setAnchor();
    const bar = `<div class="row" style="margin-bottom:8px"><b class="fname">${esc(short(e.rel))}</b><span class="spacer"></span>
      ${["pdf", "html"].includes(e.kind) && !REMOTE ? `<a class="btn ghost" target="_blank" href="${u}">新窗口打开</a>` : ""}
      ${REMOTE ? origBtn(u, e.kind === "html") : `<button class="btn" data-op="open">用本机程序打开</button><button class="btn ghost" data-op="reveal">在访达中显示</button>`}</div>`;
    let body;
    switch (e.kind) {
      case "image": body = `<div class="vimg">${picBig(u, e.mtime && `${Math.floor(e.mtime)}-${e.size}`)}</div>`; break;
      case "pdf": body = REMOTE ? `<div class="pdfp" id="pdfp" data-u="${u}">加载中…</div>` : `<iframe class="vframe" src="${u}"></iframe>`; break;
      case "html": body = REMOTE ? remoteHtml(pid, e.rel) : `<iframe class="vframe" src="${u}"></iframe>`; break;
      case "video": body = REMOTE ? `<div class="rvid" data-u="${u}"></div>` : `<video class="vvideo" src="${u}" controls playsinline></video>`; break;
      case "audio": body = `<div class="panel"><audio class="vaudio" src="${u}" controls></audio></div>`; break;
      case "doc": case "table": body = `<div id="ftext" class="panel md">加载中…</div>`; break;
      default: body = `<div class="panel sub">这种文件在数智中台里看不了，点上面「${REMOTE ? "取原件" : "用本机程序打开"}」。</div>`;
    }
    el.innerHTML = bar + body;
    if ($("#pdfp")) pdfPages($("#pdfp"));
  if ($(".rvid")) remoteVideo($(".rvid"));
    el.querySelectorAll("[data-op]").forEach(b => b.onclick = () =>
      api(`/api/item/${b.dataset.op}`, { pid, iid, rel: e.rel }).then(() => b.dataset.op === "open" && toast("已用本机程序打开")).catch(x => toast(x.message)));
    if (e.kind === "doc" || e.kind === "table") fetch(u).then(x => x.text()).then(t => {
      const ft = $("#ftext"); if (!ft) return;
      ft.innerHTML = e.kind === "table" ? csvTable(t) : e.rel.endsWith(".md") ? md(t) : `<pre>${esc(t)}</pre>`;
    }).catch(() => { const ft = $("#ftext"); if (ft) ft.textContent = "读不了这个文件"; });
  };
  let cur = Math.max(0, es.findIndex(e => PREVIEW.includes(e.kind)));
  box.querySelectorAll(".flist a").forEach(a => a.onclick = ev => { ev.preventDefault(); show(cur = +a.dataset.i); });
  document.onkeydown = ev => {
    if (/input|textarea/i.test(document.activeElement.tagName)) return;
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") { ev.preventDefault(); cur = (cur + (ev.key === "ArrowDown" ? 1 : es.length - 1)) % es.length; show(cur); }
  };
  show(cur);
}
function csvTable(t) {
  const rows = t.trim().split(/\r?\n/).slice(0, 2000).map(l => { const out = []; let cur = "", q = false;
    for (const ch of l) { if (ch === '"') q = !q; else if (ch === "," && !q) { out.push(cur); cur = ""; } else cur += ch; }
    out.push(cur); return out; });
  return `<table><tr>${rows[0].map(c => `<th>${esc(c)}</th>`).join("")}</tr>${rows.slice(1).map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</table>`;
}
function setAnchor() { const el = $("#anchor"); if (el) el.value = anchorNow || ""; }
function notesHtml(notes) {
  return notes.map(n => `<div class="note${n.done ? " done" : ""}">
    <div class="nh"><b>${esc(n.by)}</b><span class="sub">${fmt(n.at)}</span>${n.anchor ? `<span class="tag">${esc(n.anchor)}${n.no ? " #" + n.no : ""}</span>` : ""}<span class="spacer"></span>${n.done ? `<span class="st st-approved">已处理</span>` : ""}</div>
    ${n.text ? `<div class="nt">${esc(n.text)}</div>` : ""}
    ${n.replies.map(r => `<div class="reply"><b>${esc(r.by)}</b> <span class="sub">${fmt(r.at)}</span><div class="nt">${esc(r.text)}</div></div>`).join("")}</div>`).join("");
}

async function viewItem(pid, iid) {
  const nav = VIEW.nav;
  await fileBase();
  if (typeof portalLoad === "function" && (!PT || PT.unknown)) { const p = portalLoad(); if (!window.HUB_CACHE) await p; }      // 直接打开成果页时，传送门状态可能还没取到；远程不等它，到了 portalItemSync 会补上按钮
  const r = await apiView(`/api/item/${enc(pid)}/${enc(iid)}`, false);
  if (nav !== VIEW.nav) return;
  const it = r.item;
  renderSide(pid);
  anchorNow = null;
  const hasFile = (it.files || []).length;
  $("#main").innerHTML = `<div class="row"><a class="back" href="#/p/${enc(pid)}?tab=items" data-back>← 返回</a><a class="badge" href="#/p/${enc(pid)}">${esc(r.project.name)}</a><span class="badge">· ${typeLabel(it)}</span>${it.stage ? `<span class="badge">· ${esc(it.stage)}</span>` : ""}</div>
    <div class="row" style="margin-top:4px"><h1>${esc(it.title)}</h1>${statusTag(it.status)}<span class="spacer"></span>
      ${REMOTE ? (hasFile && !["folder", "gallery"].includes(it.kind) ? origBtn(furl(pid, it.files[0]), it.kind === "html") : "")
        : (hasFile ? (it.kind === "folder" ? `<button class="btn" id="openf">在访达中打开</button>` : `<button class="btn" id="openf">用本机程序打开</button><button class="btn ghost" id="revealf">在访达中显示</button>`) : "")}
      ${(it.kind === "html" || it.kind === "pdf") && !REMOTE ? `<a class="btn ghost" target="_blank" href="${furl(pid, it.files[0])}">新窗口打开</a>` : ""}
      ${hasFile ? `<span id="ptSlot" data-pid="${esc(pid)}" data-iid="${esc(iid)}"></span>` : ""}</div>
    <div class="sub">${esc(it.path || "")}${it.source && it.source !== "自动发现" ? ` · ${esc(it.source)} 交付于 ${fmt(it.created)}` : ""}</div>
    ${it.note ? `<div class="panel note-from md">${md(it.note)}</div>` : ""}
    <section class="vwrap" style="margin-top:14px">${viewer(it, pid)}</section>
    <details class="aside-d"${r.notes.length ? " open" : ""}><summary>标记与批注（可选）${r.notes.length ? ` · ${r.notes.length} 条` : ""}</summary>
      <div class="row sbtns" style="margin:8px 0">${Object.entries(STATUS).map(([s, l]) => `<button class="btn${it.status === s ? " primary" : ""}" data-s="${s}">${l}</button>`).join("")}
        ${it.status ? `<button class="btn ghost" data-s="">清除</button>` : ""}</div>
      <div id="notes">${notesHtml(r.notes)}</div>
      <div class="addnote"><input id="anchor" placeholder="位置（可空，如图名、页码、房间）"><textarea id="ntext" placeholder="随手记一笔；需要 agent 改的，直接在终端里说更快"></textarea>
      <div class="row"><span class="spacer"></span><button class="btn" id="nsend">记下</button></div></div></details>`;
  picWire($("#main"));
  if ($("#pdfp")) pdfPages($("#pdfp"));
  if ($(".rvid")) remoteVideo($(".rvid"));
  if (it.kind === "gallery") gallery(it, pid);
  if (["gallery", "image"].includes(it.kind) && hashParts()[1].has("mark")) reviewer(it, pid, 0);      // 链接带 ?mark=1：直接进圈画审图
  if ($("#rvimg")) $("#rvimg").onclick = () => reviewer(it, pid, 0);
  if (it.kind === "folder") folderView(it, pid, iid);
  if (it.kind === "doc" || it.kind === "table") {
    fetch(furl(pid, it.files[0])).then(x => x.text()).then(t => { $("#vtext").innerHTML = it.kind === "table" ? csvTable(t) : (it.files[0].endsWith(".md") ? md(t) : `<pre>${esc(t)}</pre>`); })
      .catch(() => { $("#vtext").textContent = "读不了这个文件"; });
  }
  const post = async (path, body, msg) => {
    try { await api(path, { pid, iid, ...body }); toast(msg); await loadOverview(); viewItem(pid, iid); }
    catch (e) { toast("失败：" + e.message); }
  };
  $("#main").querySelectorAll(".sbtns .btn").forEach(b => b.onclick = () => post("/api/item/status", { status: b.dataset.s || null }, b.dataset.s ? "已标记：" + STATUS[b.dataset.s] : "已清除"));
  if ($("#openf")) $("#openf").onclick = () => api("/api/item/open", { pid, iid }).then(() => toast(it.kind === "folder" ? "已在访达中打开" : "已用本机程序打开")).catch(e => toast(e.message));
  if (typeof portalItemSync === "function") portalItemSync();
  if ($("#revealf")) $("#revealf").onclick = () => api("/api/item/reveal", { pid, iid }).catch(e => toast(e.message));
  $("#nsend").onclick = () => { const text = $("#ntext").value.trim(); if (!text) return toast("是空的"); post("/api/item/comment", { text, anchor: $("#anchor").value.trim() }, "已记下"); };
}
