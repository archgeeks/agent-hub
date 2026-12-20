/* Agent Hub ｜ 数智中台 · 远程外壳（部署在你的中继域名上，如 hub.example.com）。
   打开的是和 Mac 本机一样的中台网页；它的接口请求、项目文件由 Service Worker 截下，交给这里经端到端加密通道
   转给 Mac 上的中台（Cloudflare 只见密文）。外壳只管：配对、远程密码（应用锁）、连接、加密通道、网页终端。
   只把你亲手输入、点的内容送过去；中台不会替你回答或批准。 */
import { deriveKeys, boxFromKeys, makeBox, pwKey, pack, unpack, unb64u } from "/e2e.js";

const te = new TextEncoder(), td = new TextDecoder();
const HUB_SCRIPTS = JSON.parse(document.querySelector('meta[name="hub-scripts"]').content);
const TOUCH = matchMedia("(pointer: coarse)").matches;
window.HUB_REMOTE = true;
document.body.classList.add("remote", "gated");
const q = s => document.querySelector(s);
const escH = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
function say(msg) { if (typeof toast === "function") toast(msg); else { const t = q("#toast"); t.textContent = msg; t.hidden = false; setTimeout(() => (t.hidden = true), 2600); } }

/* ---------- 本机存储：配对信息（localStorage）、会话钥匙（IndexedDB，不可导出） ---------- */
const STORE = "hub.dev";
const creds = () => { try { return JSON.parse(localStorage.getItem(STORE)); } catch { return null; } };
function defaultName() {
  const ua = navigator.userAgent;
  return /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android 手机"
    : /Windows/.test(ua) ? "Windows 电脑" : /Mac/.test(ua) ? "Mac 浏览器" : "设备";
}
function savePair(link) {
  const m = String(link).match(/#pair=([0-9a-f]{16})\.([\w-]{20,})\.([\w-]{40,})\.([\w-]{16,})/);
  if (!m) return false;
  localStorage.setItem(STORE, JSON.stringify({ d: m[1], k: m[2], s: m[3], salt: m[4], name: creds()?.name || defaultName(), at: Date.now() }));
  idb.del("ks"); idb.del("push"); keepWipe();   // 新配对 = 新的半把钥匙：推送钥匙连上中继时重算
  return true;
}
const idb = {
  db: null,
  open() { return this.db ||= new Promise((ok, bad) => { const r = indexedDB.open("hub", 1); r.onupgradeneeded = () => r.result.createObjectStore("kv"); r.onsuccess = () => ok(r.result); r.onerror = () => bad(r.error); }); },
  async run(mode, fn) { const db = await this.open(); return new Promise((ok, bad) => { const tx = db.transaction("kv", mode), r = fn(tx.objectStore("kv")); tx.oncomplete = () => ok(r && r.result); tx.onerror = () => bad(tx.error); }); },
  get(k) { return this.run("readonly", s => s.get(k)); },
  put(k, v) { return this.run("readwrite", s => s.put(v, k)); },
  del(k) { return this.run("readwrite", s => s.delete(k)); },
};

/* ---------- 上次的内容（2026-12-16 用户定）：打开先显示它，再取新的 ----------
   只存列表类：总览、在线卡片、项目页、成果信息、最近交付；不存会话全文、搜索结果、文件、终端画面。
   用会话钥匙推出的另一把钥匙加密后放 IndexedDB：没登录（钥匙作废）就解不开，也不显示。锁定、撤销、登录过期、重新配对时整个清掉；
   自己超过 3 天（和会话钥匙「3 天没用作废」一致）也清掉——设备连不上网、收不到「已撤销」时，最多只能看到 3 天内存下的。 */
const KEEP_MS = 3 * 864e5, KEEP_MAX = 60, KEEP_SIZE = 2e6;
const KEEP_OK = /^\/api\/(overview|files|live|recent(\?[\w=&]*)?|project\/[^/?]+|item\/[^/?]+\/[^/?]+)$/;
const K = { box: null, d: null, mem: new Map(), wrote: 0 };          // mem：路径 → {t 取的时间, got 到手时间, text, disk 落盘时间}
const keepRange = () => IDBKeyRange.bound("c:", "c:\uffff");
async function keepOpen(ks) {
  const r = new Uint8Array(await crypto.subtle.sign("HMAC", ks.mac, te.encode("hub-cache"))), keys = await deriveKeys(r); r.fill(0);
  K.mem.clear(); K.d = creds().d; K.box = boxFromKeys(keys);
}
async function dlWipe() { try { await (await navigator.storage.getDirectory()).removeEntry("hub-dl", { recursive: true }); } catch {} }      // 没下完、刚下完的文件（xfer.js）
async function keepWipe() { dlWipe(); K.box = null; K.mem.clear(); await idb.run("readwrite", s => s.delete(keepRange())).catch(() => {}); }
async function keepPrune() {                     // 过期的、太多的（先删最旧的）
  const [ks, vs] = await Promise.all([idb.run("readonly", s => s.getAllKeys(keepRange())), idb.run("readonly", s => s.getAll(keepRange()))]);
  const a = ks.map((k, i) => ({ k, t: vs[i].t })).sort((x, y) => y.t - x.t), now = Date.now();
  for (const [i, x] of a.entries()) if (i >= KEEP_MAX || !(now - x.t < KEEP_MS) || x.t > now + 6e5) await idb.del(x.k);
}
window.HUB_CACHE = {
  async get(path) {
    if (!K.box || !KEEP_OK.test(path)) return null;
    let m = K.mem.get(path);
    if (!m) {
      const box = K.box;
      try {
        const v = await idb.get("c:" + path); if (!v) return null;
        m = { t: v.t, got: 0, disk: v.t, text: td.decode(await box.open(`cache:${K.d}:${v.t}:${path}`, v.env)) };
      } catch { idb.del("c:" + path).catch(() => {}); return null; }         // 解不开：换过钥匙的旧东西
      if (K.box !== box) return null;
      if (K.mem.has(path)) m = K.mem.get(path); else K.mem.set(path, m);
    }
    if (m.t < K.wrote || Date.now() - m.t > KEEP_MS) return null;            // 刚改过东西：存的不算数
    try { return { t: m.t, fresh: Date.now() - m.got < 4000, data: JSON.parse(m.text) }; } catch { return null; }
  },
  put(path, text, t) {                           // 返回：和上次的不一样吗
    const old = K.mem.get(path), box = K.box, plain = s => path === "/api/overview" ? s.replace(/"last_scan": ?\{[^{}]*(\{[^{}]*\}[^{}]*)*\}/, "") : s;
    const changed = !old || plain(old.text) !== plain(text);
    if (!box || !KEEP_OK.test(path) || text.length > KEEP_SIZE) return changed;
    const m = { t, got: Date.now(), disk: old ? old.disk : 0, text }; K.mem.set(path, m);
    if (path === "/api/live" && Date.now() - m.disk < 30000) return changed;       // 在线卡片 3 秒一次，半分钟落一次盘
    m.disk = Date.now();
    box.seal(`cache:${K.d}:${t}:${path}`, te.encode(text)).then(env => { if (K.box === box) return idb.put("c:" + path, { t, env }); }).catch(() => {});
    return changed;
  },
  drop(path) { K.mem.delete(path); idb.del("c:" + path).catch(() => {}); },
  wrote() { K.wrote = Date.now(); },
  async clear() { K.mem.clear(); await idb.run("readwrite", s => s.delete(keepRange())).catch(() => {}); },
  pushed() { return !!(C.sn && C.sub && C.caps.includes("push")); },      // 有推送：页面不用几秒问一次
  state(busy = "正在更新") { const x = linkState(); return x ? x.text : busy + "…"; },
  alert() {                                      // 断了 1.5 秒以上才值得说（一闪而过的不打扰）；还没进过中台时由门那一页说
    const x = linkState(); if (!x || !C.loaded) { C.badAt = 0; return null; }
    C.badAt ||= Date.now(); return Date.now() - C.badAt > 1500 ? x.text : null;
  },
  tap() { const x = linkState(); if (!x || !x.retry) return false; clearTimeout(C.timer); C.backoff = 1000; connect(); status(); return true; },
};

/* ---------- 门（配对、密码、连接状态）：没登录好之前中台界面不出来 ---------- */
function gate(html) {
  let g = q("#gate");
  if (!g) { g = document.createElement("div"); g.id = "gate"; document.body.appendChild(g); }
  g.innerHTML = `<div class="gbox"><div class="gbrand"><b>Agent Hub</b><span>数智中台</span></div>${html}</div>`;
  return g;
}
function ungate() { document.body.classList.remove("gated"); q("#gate")?.remove(); }

function showPair(msg) {
  const g = gate(`${msg ? `<p class="gmsg">${escH(msg)}</p>` : ""}<h2>配对这台设备</h2>
    <p class="sub">在 Mac 的中台首页点「远程设备 → 配对新设备」，会出现二维码（10 分钟有效、只能用一次）。</p>
    <button class="primary wide" id="gscan">扫描二维码</button><video id="gcam" playsinline muted hidden></video>
    <details><summary>扫不了？粘贴配对链接</summary><textarea id="glink" rows="3" placeholder="https://…/#pair=…"></textarea>
      <button class="ghostb" id="guse">使用这个链接</button></details>
    <p class="sub">只有配对过的设备能连。配对信息只存在这台设备上；和 Mac 之间的内容端到端加密，中转服务器看不到。</p>`);
  g.querySelector("#gscan").onclick = scan;
  g.querySelector("#guse").onclick = () => paired(g.querySelector("#glink").value);
}
function paired(link) {
  if (!savePair(link)) return say("这不是有效的配对链接");
  stopCam(); C.box = null; showPassword(); connect();
}
let camStream = null;
function stopCam() { if (camStream) { camStream.getTracks().forEach(t => t.stop()); camStream = null; } }
async function scan() {
  try {
    if (!window.jsQR) await new Promise((ok, bad) => { const s = document.createElement("script"); s.src = "/vendor/jsQR.js"; s.onload = ok; s.onerror = bad; document.head.appendChild(s); });
    camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
  } catch { return say("打不开摄像头：可以用「粘贴配对链接」"); }
  const v = q("#gcam"); v.hidden = false; v.srcObject = camStream; await v.play();
  const cv = document.createElement("canvas"), cx = cv.getContext("2d", { willReadFrequently: true });
  const tick = () => {
    if (!camStream) return;
    if (v.videoWidth) {
      cv.width = v.videoWidth; cv.height = v.videoHeight; cx.drawImage(v, 0, 0);
      const r = window.jsQR(cx.getImageData(0, 0, cv.width, cv.height).data, cv.width, cv.height);
      if (r && r.data.includes("#pair=")) return paired(r.data);
    }
    setTimeout(tick, 200);
  };
  tick();
}

function showPassword(msg) {
  const c = creds();
  const g = gate(`<h2>输入远程密码</h2>${msg ? `<p class="gmsg">${escH(msg)}</p>` : ""}
    <form id="gpw" autocomplete="on"><input type="text" name="username" autocomplete="username" value="数智中台 · ${escH(c.name)}" hidden readonly>
      <input type="password" id="gpass" name="password" autocomplete="current-password" placeholder="远程密码" required>
      <button class="primary wide" id="gok">进入中台</button></form>
    <p class="sub">密码在 Mac 上设（终端里 <code>hub relay password</code>）。它只在这台设备上参与加密，不会发出去；连续输错 5 次这台设备会被锁、要回 Mac 重新配对。这台设备连续 3 天没用、或满 30 天，要重新输。</p>
    <p class="sub">这台设备：${escH(c.name)} · <a href="#" id="gforget">清除配对</a></p>`);
  const f = g.querySelector("#gpw");
  setTimeout(() => g.querySelector("#gpass").focus(), 50);
  f.onsubmit = async ev => {
    ev.preventDefault();
    const pw = g.querySelector("#gpass").value; if (!pw) return;
    const b = g.querySelector("#gok"); b.disabled = true; b.textContent = "验证中…";
    try {
      const raw = await pwKey(unb64u(c.s), pw, unb64u(c.salt));
      C.login = { box: await makeBox(raw), dn: crypto.randomUUID() }; raw.fill(0);
      clearTimeout(C.loginTimer);
      C.loginTimer = setTimeout(() => { if (C.login) { C.login = null; showPassword("没有回应：Mac 可能不在线（睡了或没联网），稍后再试"); } }, 20000);
      if (C.macOnline) sendLogin(); else connect();
    } catch (e) { showPassword("出错了：" + e.message); }
  };
  g.querySelector("#gforget").onclick = ev => { ev.preventDefault(); if (confirm("清除这台设备的配对？要重新扫码才能再用。")) forget("已清除配对"); };
}
async function forget(msg) {
  const off = pushOff(true).catch(() => {});
  localStorage.removeItem(STORE); idb.del("ks"); C.box = null; if (C.ws) C.ws.close();
  if (C.term) { try { C.term.close(); } catch {} }            // 关终端会把没发的字存下，所以先关再清
  for (const k of Object.keys(localStorage)) if (/^hub\.(term\.|quick\.draft)/.test(k)) localStorage.removeItem(k);      // 没发的、发过的终端文字，随手问草稿
  const wiped = [keepWipe(), ...["hub-cov", "hub-pdf", "hub-fs"].map(n => caches.delete(n).catch(() => {}))];      // 存着的内容、封面、PDF 页图一起清
  if (!C.loaded) return showPair(msg);
  document.body.classList.add("gated"); showWait(msg);
  await Promise.race([Promise.all([off, ...wiped]), new Promise(r => setTimeout(r, 3000))]);
  relogin(msg);
}
/* 已经进了中台又被踢出来（撤销、过期）：整页重来，页面上、内存里都不留内容 */
function relogin(msg) { sessionStorage.setItem("hub.msg", msg); location.reload(); }
function showWait(msg) { if (document.body.classList.contains("gated")) gate(`<p class="gwait">${escH(msg)}</p>`); }

/* ---------- 连接诊断（2026-12-14）：本机事件环，只记类别、时长、大小，不记路径和内容 ---------- */
const DIAG_KEY = "hub.diag", DIAG_MAX = 3000, DIAG_DAYS = 7, T0 = Date.now();
const DG = { ev: null, dirty: false, timer: null, downAt: null, macOffAt: null, wsAt: 0, colo: null, term: new Map(), poll: null };
function dgLoad() { if (!DG.ev) { try { DG.ev = JSON.parse(localStorage.getItem(DIAG_KEY)) || []; } catch { DG.ev = []; } } return DG.ev; }
function dgFlush() {
  clearTimeout(DG.timer); DG.timer = null; if (!DG.dirty) return; DG.dirty = false;
  const cut = Date.now() - DIAG_DAYS * 864e5, ev = dgLoad().filter(e => e.t >= cut).slice(-DIAG_MAX); DG.ev = ev;
  try { localStorage.setItem(DIAG_KEY, JSON.stringify(ev)); } catch {}
}
function diag(k, o) {
  dgLoad().push({ t: Date.now(), k, ...o }); DG.dirty = true;
  if (!DG.timer) DG.timer = setTimeout(dgFlush, 2000);
}
/* 定时轮询（在线列表、传送门状态）几秒一次，逐条记会把真正的操作挤掉（2026-12-16：3000 条里 2600 多条是它）→ 每 10 分钟合成一条 */
function dgPoll(ms, ok) {
  const p = DG.poll ||= { at: Date.now(), ms: [], fail: 0 }; p.ms.push(ms); if (!ok) p.fail++;
  if (Date.now() - p.at > 600e3) dgPollFlush();
}
function dgPollFlush() {
  const p = DG.poll; DG.poll = null;
  if (p && p.ms.length) diag("poll", { n: p.ms.length, p50: pct(p.ms, .5), p90: pct(p.ms, .9), max: Math.max(...p.ms), fail: p.fail });
}
function dgRtt(ms) { (DG.rtt ||= []).push(ms); if (DG.rtt.length >= 60) dgRttFlush(); }        // 到 Mac 的往返，攒着一起记
function dgRttFlush() { const a = DG.rtt; DG.rtt = null; if (a && a.length) diag("rtt", { n: a.length, p50: pct(a, .5), p90: pct(a, .9) }); }
addEventListener("pagehide", () => { dgPollFlush(); dgRttFlush(); dgFlush(); });
function dgDown(why) { if (DG.downAt == null) DG.downAt = Date.now(); diag("drop", { why: String(why).slice(0, 40), lived: DG.wsAt ? Date.now() - DG.wsAt : null }); }
function dgReady(src) {
  const since = DG.downAt != null ? DG.downAt : (src === "boot" ? T0 : null);
  diag("ready", { src, ms: since != null ? Date.now() - since : null }); DG.downAt = null;
}
function reqCat(path, ct) {
  const p = path.split("?")[0];
  if (/^\/api\/(overview|recent|inbox|project\/)/.test(p)) return "list";
  if (p.startsWith("/api/session/")) return "session";
  if (/^\/api\/(cover|thumb)\//.test(p) || (p.startsWith("/f/") && /^image\//.test(ct || ""))) return "image";
  if (p.startsWith("/f/")) return "file";
  return "other";
}
function dgReq(p, status, bytes, ct) {
  if (!p.at) return;
  if (p.req && p.req.m === "GET" && /^\/api\/(live|portal)$/.test(p.req.p.split("?")[0])) { dgPoll(Date.now() - p.at, status >= 200 && status < 400); p.at = 0; return; }
  diag("req", { c: reqCat(p.req ? p.req.p : "", ct), ms: Date.now() - p.at, b: bytes || 0, s: status, ...(p.first ? { first: p.first - p.at } : {}) });
  p.at = 0;
}
const pct = (a, q) => { if (!a.length) return null; const s = [...a].sort((x, y) => x - y); return Math.round(s[Math.max(0, Math.ceil(q * s.length) - 1)]); };
function dgSummary(from, to) {
  const ev = dgLoad().filter(e => e.t >= from && e.t <= (to || Infinity));
  const rec = ev.filter(e => e.k === "ready" && e.src !== "boot" && e.ms != null).map(e => e.ms);
  const off = ev.filter(e => e.k === "mac-on" && e.ms != null).map(e => e.ms);
  const ops = {};
  for (const e of ev) if (e.k === "req") (ops[e.c] ||= []).push(e);
  const opSum = Object.fromEntries(Object.entries(ops).map(([c, a]) => { const ms = a.map(e => e.ms); return [c, { n: a.length, p50: pct(ms, .5), p90: pct(ms, .9), max: Math.max(...ms), kb: Math.round(pct(a.map(e => e.b || 0), .5) / 102.4) / 10, fail: a.filter(e => !(e.s >= 200 && e.s < 400)).length }]; }));
  const why = {}; for (const e of ev) if (e.k === "drop") why[e.why] = (why[e.why] || 0) + 1;
  const po = ev.filter(e => e.k === "poll"), boots = ev.filter(e => e.k === "usable").map(e => e.ms), shown = ev.filter(e => e.k === "shown").map(e => e.ms);
  return {
    events: ev.length, drops: ev.filter(e => e.k === "drop").length, why,
    open: { n: boots.length, p50: pct(boots, .5), p90: pct(boots, .9) },                         // 打开到能用
    shown: { n: shown.length, p50: pct(shown, .5), p90: pct(shown, .9) },                       // 打开到看见上次的内容
    poll: { n: po.reduce((a, e) => a + e.n, 0), p50: pct(po.map(e => e.p50), .5), p90: pct(po.map(e => e.p90), .5), max: po.length ? Math.max(...po.map(e => e.max)) : null, fail: po.reduce((a, e) => a + e.fail, 0) },
    recover: { n: rec.length, p50: pct(rec, .5), p90: pct(rec, .9), max: rec.length ? Math.max(...rec) : null },
    rehello: ev.filter(e => e.k === "rehello").length, mute: ev.filter(e => e.k === "mute").length,      // mute：中继通、Mac 没回应
    rtt: (a => ({ n: a.reduce((s, e) => s + e.n, 0), p50: pct(a.map(e => e.p50), .5), p90: pct(a.map(e => e.p90), .5) }))(ev.filter(e => e.k === "rtt")),
    macOff: { n: ev.filter(e => e.k === "mac-off").length, totalMs: off.reduce((a, x) => a + x, 0) },
    term: { sent: ev.filter(e => e.k === "term-send").length, acked: (ops.term || []).length,      // 发出 − 有回执 = 回执丢了的
      over10s: (ops.term || []).filter(e => e.ms > 1e4).length, over15s: (ops.term || []).filter(e => e.ms > 15e3).length, max: ops.term ? Math.max(...ops.term.map(e => e.ms)) : null },
    ops: opSum, colo: [...new Set(ev.filter(e => e.k === "colo").map(e => e.v))], net: [...new Set(ev.filter(e => e.net).map(e => e.net))],
  };
}
function dgReport() {
  dgPollFlush(); dgRttFlush();
  const now = Date.now(), ev = dgLoad(), marks = ev.filter(e => e.k === "mark");
  const segs = marks.map((m, i) => ({ mark: m.name, from: new Date(m.t).toISOString(), to: marks[i + 1] ? new Date(marks[i + 1].t).toISOString() : null, ...dgSummary(m.t, marks[i + 1] ? marks[i + 1].t : now) }));
  return { generated: new Date(now).toISOString(), device: creds()?.name || "", ua: navigator.userAgent.slice(0, 120), standalone: STANDALONE,
    ranges: { "2h": dgSummary(now - 2 * 3600e3), "24h": dgSummary(now - 864e5), all: dgSummary(0) }, segments: segs,
    note: "只含类别、时长、大小；不含路径和内容" };
}
function diagPanel() {
  let m = q("#rdiag"); if (m) m.remove();
  m = document.createElement("div"); m.id = "rdiag"; m.className = "rmenu rspeed";
  const fmt = ms => ms == null ? "—" : ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(ms < 1e4 ? 1 : 0) + " 秒";
  const block = (title, x) => `<p class="rd-h">${title}</p>断线 ${x.drops} 次 · 恢复 p50 ${fmt(x.recover.p50)} / p90 ${fmt(x.recover.p90)} / 最长 ${fmt(x.recover.max)}<br>
    Mac 离线 ${x.macOff.n} 次，共 ${fmt(x.macOff.totalMs)} · 重新握手 ${x.rehello} 次<br>` +
    (x.mute ? `Mac 没回应 ${x.mute} 次<br>` : "") + (x.rtt.n ? `到 Mac 往返 p50 ${fmt(x.rtt.p50)} / p90 ${fmt(x.rtt.p90)}<br>` : "") +
    (x.shown.n ? `打开到看见上次的内容 ${x.shown.n} 次 p50 ${fmt(x.shown.p50)} / p90 ${fmt(x.shown.p90)}<br>` : "") +
    (x.open.n ? `打开到能用 ${x.open.n} 次 p50 ${fmt(x.open.p50)} / p90 ${fmt(x.open.p90)}<br>` : "") +
    (x.poll.n ? `后台刷新 ${x.poll.n} 次 p50 ${fmt(x.poll.p50)} / p90 ${fmt(x.poll.p90)}<br>` : "") +
    (Object.entries(x.ops).map(([c, o]) => `${{ list: "列表", session: "会话", image: "图片", file: "文件", term: "终端文字", other: "其他" }[c] || c} ${o.n} 次 p50 ${fmt(o.p50)} / p90 ${fmt(o.p90)}${o.fail ? `，失败 ${o.fail}` : ""}`).join("<br>") || "还没有操作记录") +
    (x.colo.length ? `<br>节点 ${escH(x.colo.join(" "))}` : "");
  const draw = () => {
    dgPollFlush(); dgRttFlush();
    const now = Date.now();
    m.innerHTML = `<div class="rm-st">连接诊断 · 只记类别、时长和大小</div><div class="rs-b rdiag">
      ${block("最近 2 小时", dgSummary(now - 2 * 3600e3))}${block("最近 24 小时", dgSummary(now - 864e5))}${block("全部（最多 7 天）", dgSummary(0))}</div>
      <button data-a="mark"><b>打标记</b><span>给之后的记录分段，例如「基线-CF-移动数据」，报告里按段对比</span></button>
      <button data-a="copy"><b>复制报告（JSON）</b><span>汇总和分段，不含路径、内容</span></button>
      <button data-a="clear"><b>清空</b></button><button data-a="x"><b>关闭</b></button>`;
  };
  m.onclick = async ev => {
    const b = ev.target.closest("button"); if (!b) return;
    const a = b.dataset.a;
    if (a === "x") return m.remove();
    if (a === "mark") { const n = prompt("标记名（例如 基线-CF-移动数据）"); if (n) { diag("mark", { name: n.slice(0, 40) }); dgFlush(); say("已打标记"); } }
    if (a === "copy") { dgFlush(); try { await navigator.clipboard.writeText(JSON.stringify(dgReport(), null, 1)); say("报告已复制"); } catch { say("复制失败：浏览器不让写剪贴板"); } }
    if (a === "clear" && confirm("清空这台设备上的连接诊断记录？")) { DG.ev = []; DG.dirty = true; dgFlush(); }
    draw();
  };
  draw(); document.body.appendChild(m);
}

/* ---------- 连接 ---------- */
// 页面编号：中继据此关掉这个页面半开着的旧连接；Mac 据此替换这个页面自己的旧会话（2026-12-14）
const PAGE = crypto.randomUUID().replace(/-/g, "").slice(0, 16);
const C = { ws: null, box: null, login: null, sn: null, dn: null, seq: 0, inSeq: 0, mac: null, macOnline: false,
  backoff: 1000, timer: null, hb: null, rid: 0, pending: new Map(), waiters: [], loaded: false, term: null,
  macOff: false, usable: false, entering: null,      // 中继明说 Mac 不在线；连上过、脚本也装好了；正在装脚本
  caps: [], rx: 0, mrx: 0, ping: null, rtt: 0, rttLow: 0, mute: 0, helloAt: 0, helloTry: 0,     // 最后收到中继 / Mac 消息的时间；发出去还没回的 ping；往返毫秒；Mac 从什么时候起没回应
  offAt: 0, since: null, downAt: 0, tries: 0, nextAt: 0, conAt: 0,                  // Mac 离线（听到的时间、从几点起）；断线时间、第几次重试、下次什么时候试；这次开始连的时间
  rb: 0, rbSaid: 0, rbT: null,          // 这个会话收到的文件字节：累计、已经报过的
  keep: null,           // 断线前的会话 {sn, boot, at}：两分钟内连回来接着用（序号也接着走），不用重新握手
  epoch: null };                        // Mac 这次启动的编号；Mac 会按编号去重文字时才有（旧 Mac 没有 → 不自动补发）

let rxQ = Promise.resolve();
function connect() {
  const c = creds();
  if (!c) return;
  clearTimeout(C.timer);
  if (C.ws && C.ws.readyState <= 1) return;
  C.conAt = Date.now(); C.nextAt = 0;
  const ws = C.ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/dev?d=${c.d}&k=${encodeURIComponent(c.k)}&p=${PAGE}`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => {
    DG.wsAt = Date.now(); diag("ws-open", { net: navigator.connection?.effectiveType || null });
    C.backoff = 1000; C.rx = Date.now(); C.tries = 0; C.rttLow = 0; clearInterval(C.hb);
    // 兜底心跳（后台也走）：有一次 ping 25 秒还没等到中继任何消息 = 断了。按「没回的那次」算，后台定时器被放慢也不会误判
    let out = 0;
    C.hb = setInterval(() => {
      if (C.rx >= out) out = 0;
      if (out && Date.now() - out > 25000) return reconnect("心跳没回");
      try { ws.send("ping"); out ||= Date.now(); } catch {}
    }, 15000);
    status(); pushSync();
  };
  ws.onmessage = ev => {
    if (C.ws !== ws) return;
    C.rx = Date.now(); clearTimeout(C.probeT);              // 收到什么都算：大块内容在路上时 pong 会排在后面
    if (typeof ev.data === "string") return;
    const u = new Uint8Array(ev.data);            // 排着队解密、处理：解密是异步的，后到的小消息会抢先，先到的大块就被当成重放丢了（2026-12-16）
    rxQ = rxQ.then(() => C.ws === ws && onFrame(u)).catch(e => console.warn(e));
  };
  ws.onclose = ev => {
    clearInterval(C.hb);
    if (C.ws !== ws) return;
    diag("ws-close", { code: ev.code, lived: DG.wsAt ? Date.now() - DG.wsAt : null }); dgDown("close " + ev.code);
    holdPending(); C.downAt ||= Date.now();
    lose(); C.ws = null; C.macOnline = false; C.macOff = false;
    if (ev.code === 4003) return forget("这台设备的配对已被撤销（在 Mac 上撤销了，或密码连续输错）。要用得重新配对。");
    showWait("连不上中继，重试中…");
    C.tries++; C.nextAt = Date.now() + C.backoff; status();
    C.timer = setTimeout(connect, C.backoff); C.backoff = Math.min(C.backoff * 2, 15000);
  };
}
/* ---------- Mac 还在吗（2026-12-16） ----------
   中继自己会回心跳，测不到 Mac 那一段：Mac 睡着、换网时页面还显示在线，请求一直转圈。所以页面在前台、Mac 8 秒没来消息时，
   同时问两边：Mac（加密的 ping）和中继（文本 ping）。中继也没回 = 这台设备的网断了，重连；中继回了、Mac 没回 = Mac 没回应，
   显示出来、继续等，不重连。Mac 来任何消息都算在。旧 Mac 不认识 ping（hello 里没有这个能力）就不问。 */
function gotRtt(ms) { C.rtt = C.rtt ? C.rtt * .7 + ms * .3 : ms; C.rttLow = C.rttLow ? Math.min(ms, C.rttLow * 1.2) : ms; }      // rttLow：不排队时的往返，慢慢放宽（换了网会变）
const wait = () => Math.max(5000, 4 * C.rtt);
function askMac() {
  if (!C.sn || !C.caps.includes("ping") || C.ping) return;
  C.ping = { n: ++C.rid, at: Date.now() };
  send({ t: "ping", n: C.ping.n }); try { C.ws.send("ping"); } catch {}
}
function tick() {
  if (document.hidden || !creds()) return;
  const now = Date.now();
  if (C.sn) {
    if (C.ping && C.mrx >= C.ping.at) C.ping = null;                       // 回的是别的消息也算
    if (C.ping && now - C.ping.at > wait()) {
      const at = C.ping.at; C.ping = null;
      if (C.rx < at) return reconnect("中继没回应");
      if (!C.mute) { C.mute = at; diag("mute", {}); }
      askMac();
    } else if (!C.ping && now - C.mrx > 8000) askMac();
  } else if (C.box && C.macOnline && C.helloAt && now - C.helloAt > Math.max(8000, 4 * C.rtt) * 2 ** C.helloTry) {      // 握手没回音：再握一次，间隔翻倍
    if (!C.mute) { C.mute = C.helloAt; diag("mute", {}); }
    C.helloTry++; hello();
  } else if (C.ws && C.ws.readyState === 0 && now - C.conAt > 20000) reconnect("连不上");      // 换网后卡在「连接中」
  if (knownOff() && C.pending.size) failPending();                      // 已经知道不在线：挂着的请求别再等
  if (!C.sn || C.mute) status();                                        // 倒计时、「多久没回应」跟着走
}
setInterval(tick, 1000);
/* 明知不在线：Mac 离线 5 秒以上（刚断的多半马上回来，先等等）、连不上中继 20 秒以上 */
function knownOff() {
  if (C.sn) return false;
  const now = Date.now();
  return !!(C.macOff && now - C.offAt > 5000) || !!(C.downAt && now - C.downAt > 20000 && !(C.ws && C.ws.readyState === 1));
}
const hm = t => { const d = new Date(t), p = n => String(n).padStart(2, "0"); return (d.toDateString() === new Date().toDateString() ? "" : `${p(d.getMonth() + 1)}-${p(d.getDate())} `) + `${p(d.getHours())}:${p(d.getMinutes())}`; };
/* 现在什么状态：null = 正常；否则 {s 顶栏短语, text 横幅, retry 点一下立即重试} */
function linkState() {
  const now = Date.now();
  if (C.mute) return now - C.mute < 20000 ? { s: "Mac 没回应", text: "Mac 没回应，等它回来…" } : { s: "Mac 没回应", text: "Mac 没回应，可能睡了或断网" };
  if (C.sn) return null;
  if (C.macOff) return now - C.offAt < 3000 ? { s: "恢复中", text: "恢复中…" } : { s: "Mac 离线", text: `Mac 离线${C.since ? `（${hm(C.since)} 起）` : ""}，回来会自动接上` };
  if (C.downAt && now - C.downAt > 20000 && !(C.ws && C.ws.readyState === 1)) {
    const left = Math.ceil((C.nextAt - now) / 1000);
    return { s: "连不上中继", text: `连不上中继，第 ${Math.max(1, C.tries)} 次重试${left > 0 ? `（${left} 秒后）· 点这里马上试` : "…"}`, retry: left > 0 };
  }
  return C.usable ? { s: "恢复中", text: "恢复中…" } : { s: "连接中", text: C.macOnline ? "正在连 Mac…" : "正在连接…" };
}
/* 回到前台、网络切换时先问一声：3 秒（慢网按往返放宽）没收到任何消息就当连接已死，立刻重连（不用关掉 App 重开） */
function probe() {
  if (!creds()) return;
  if (!C.ws || C.ws.readyState > 1) { C.ws = null; C.backoff = 1000; return connect(); }
  if (C.ws.readyState !== 1) { if (Date.now() - C.conAt > 8000) reconnect("连不上"); return; }
  try { C.ws.send("ping"); } catch { return reconnect("发不出去"); }
  clearTimeout(C.probeT); C.probeT = setTimeout(() => reconnect("回前台没回应"), Math.max(3000, 3 * C.rtt));
  C.ping = null; askMac();                     // Mac 那一段也问一下
}
function reconnect(why) {
  dgDown(why);
  const w = C.ws; lose(); C.ws = null; C.macOnline = false; C.macOff = false; C.downAt ||= Date.now(); C.tries++;
  clearInterval(C.hb); clearTimeout(C.probeT);
  if (w) { try { w.close(); } catch {} }
  holdPending(); C.backoff = 1000; connect(); status();
}
/* 断线：记下会话，回来接着用。Mac 那边留 120 秒，这边按 110 秒算 */
function lose() {
  if (C.sn && C.caps.includes("resume")) C.keep = { sn: C.sn, at: Date.now() };
  C.sn = null; C.mute = 0; C.ping = null;
}
/* 断线时：没开始回的先挂着，连上后重发（各自的超时照走）。GET 随便重发；写操作带着操作编号，Mac 认得出就不会做两遍
   （Mac 中台重启过、编号记录没了就不重发）。回了一半的、旧 Mac 的写操作立刻失败。 */
const canAgain = p => !!p.req && !p.started && (p.req.m === "GET" || (!!p.req.h.idem && C.caps.includes("idem") && p.boot === C.boot));
function holdPending() { for (const [id, p] of [...C.pending]) if (!canAgain(p)) failOne(id, p); }
const offBody = () => te.encode(JSON.stringify(knownOff() ? { error: C.macOff ? "Mac 离线" : "连不上中继", offline: true } : { error: "连接断了，请重试" })).buffer;
function failOne(id, p) {
  clearTimeout(p.t); C.pending.delete(id); dgReq(p, 503, p.got || 0, p.ct);
  const r = { status: 503, headers: { "Content-Type": "application/json" }, body: offBody() };
  if (p.req && p.req.m !== "GET") r.body = te.encode(JSON.stringify({ error: "连接断了，没等到 Mac 确认，可能已经做了：先看一眼再决定要不要重来", offline: knownOff() })).buffer;
  if (!p.port) p.res(r); else if (p.started) p.port.postMessage({ fail: "连接断了" }); else p.port.postMessage(r);
}
function failPending() { for (const [id, p] of [...C.pending]) failOne(id, p); }
/* 换了新会话（断线重连、会话被 Mac 丢了）：已发出、没回的 GET 在新会话里原样重发；写操作不重发（没有幂等保证），按「连接断了」失败 */
function resendPending() {
  for (const [id, p] of [...C.pending]) {
    if (!canAgain(p)) { failOne(id, p); continue; }
    p.zs = null; if (p.parts) p.parts = [];
    C.pending.delete(id); p.id = ++C.rid; C.pending.set(p.id, p);         // 换个编号：原来那次的回答要是还在路上，不会和这次的混在一起
    send({ t: "http", id: p.id, ...p.req }, p.body);
  }
}
function wsSend(mode, env) {
  if (!C.ws || C.ws.readyState !== 1) return false;
  const out = new Uint8Array(4 + 1 + env.length);
  out.set([0, 2, 123, 125]); out[4] = mode.charCodeAt(0); out.set(env, 5);       // 头 "{}"（中继补上 from）
  C.ws.send(out); return true;
}
function ctlSend(head) {                 // 给中继本身的话（不加密，也不含内容）：目前只有推送订阅
  if (!C.ws || C.ws.readyState !== 1) return false;
  const h = te.encode(JSON.stringify(head)), out = new Uint8Array(2 + h.length);
  out[0] = h.length >> 8; out[1] = h.length & 255; out.set(h, 2); C.ws.send(out); return true;
}
async function sendLogin() {
  const c = creds(), L = C.login; if (!L) return;
  wsSend("P", await L.box.seal("d2m:" + c.d, pack({ t: "login", dn: L.dn, name: c.name, ua: navigator.userAgent.slice(0, 150) })));
}
/* 接着用断线前的会话：马上就能发（省一趟往返）。Mac 那边要是已经没有它了，会回 rehello，再重新握手 */
function resume() {
  C.sn = C.keep.sn; C.keep = null; C.helloAt = 0; C.helloTry = 0; C.mrx = Date.now();
  C.ping = { n: ++C.rid, at: Date.now() };                  // 也当一次「Mac 在吗」
  send({ t: "resume", n: C.ping.n, got: C.inSeq, rb: C.rb }); C.rbSaid = C.rb;
  dgReady("resumed"); C.downAt = 0; C.tries = 0; C.macOff = false;
  status(); resendPending(); online(true);
}
/* 能解压才声明（iOS 16.4 起有；deflate-raw 比 gzip 晚，试一下才知道） */
const CAPS = (() => { try { new DecompressionStream("deflate-raw"); return ["ack", "lane", "z"]; } catch { return ["ack", "lane"]; } })();
/* 文件、图片（带 q 的）收到多少报给 Mac：它据此控制路上排着多少，免得大文件把按键、列表堵在后面 */
function gotBulk(n) {
  C.rb += n;
  if (C.rb - C.rbSaid >= 128 * 1024) return sayBulk();
  C.rbT ||= setTimeout(sayBulk, 100);
}
function sayBulk() { clearTimeout(C.rbT); C.rbT = null; if (C.sn && C.rb > C.rbSaid) { C.rbSaid = C.rb; send({ t: "ack", got: C.rb, rt: Math.round(C.rttLow) || undefined }); } }
const inflate = async b => new Uint8Array(await new Response(new Blob([b]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).arrayBuffer());
/* 在线列表、「总览变了」由 Mac 推：页面在前台才订 */
function subLive() { if (C.sn && C.caps.includes("push")) { send({ t: "live", sub: !document.hidden, full: 1 }); C.sub = !document.hidden; } }
async function hello() {
  C.keep = null;
  C.dn = crypto.randomUUID(); C.sn = null; C.seq = 0; C.inSeq = 0; C.lane = {}; C.rb = C.rbSaid = 0; C.helloAt = Date.now(); C.ping = null;
  wsSend("S", await C.box.seal("d2m:" + creds().d, pack({ t: "hello", dn: C.dn, p: PAGE, caps: CAPS })));
}
/* 排着队加密、发出：加密是异步的，大请求后面紧跟的小消息会抢先发出去，Mac 看到序号倒退就把大的丢了（2026-12-16） */
let sendQ = Promise.resolve();
function send(head, body) {
  const sn = C.sn; if (!sn) return Promise.resolve(false);
  return sendQ = sendQ.then(() => C.sn === sn && sendNow(head, body)).catch(() => false);
}
async function sendNow(head, body) {
  const ok = wsSend("S", await C.box.seal("d2m:" + creds().d, pack({ ...head, sn: C.sn, seq: ++C.seq }, body)));
  if (ok && head.t === "text" && head.tid) { DG.term.set(String(head.tid), Date.now()); diag("term-send", {}); }
  return ok;
}

async function onFrame(u) {
  const n = (u[0] << 8) | u[1], head = JSON.parse(td.decode(u.subarray(2, 2 + n))), payload = u.subarray(2 + n);
  if (head.colo && head.colo !== DG.colo) { DG.colo = head.colo; diag("colo", { v: String(head.colo).slice(0, 8) }); }
  if (head.ctl === "mac-online") {
    if (DG.macOffAt != null) { diag("mac-on", { ms: Date.now() - DG.macOffAt }); DG.macOffAt = null; }
    C.macOnline = true; C.macOff = false; C.since = null; C.offAt = 0; C.mute = 0; C.helloTry = 0; status();
    if (C.login) return sendLogin();
    if (C.sn) lose();                                  // Mac 重连过，中继没来得及说它离线
    if (C.box && C.keep && Date.now() - C.keep.at < 110e3) return resume();
    if (C.box) { showWait("正在连 Mac…"); return hello(); }
    return;
  }
  if (head.ctl === "mac-offline") { if (DG.macOffAt == null) { DG.macOffAt = Date.now(); diag("mac-off", {}); } 
    if (!C.macOff && !(head.since && head.since === C.since)) C.offAt = Date.now();
    C.macOnline = false; C.macOff = true; C.since = head.since || C.since; lose(); holdPending(); status();
    return showWait(`Mac 离线${C.since ? `（${hm(C.since)} 起）` : ""}：睡了或没联网。它回来会自动连上。`);
  }
  if (head.ctl === "push-ok") { if (head.error) say("通知没开成：" + head.error); return pushBtn(); }
  if (head.from !== "mac" || !payload.length) return;
  const mode = String.fromCharCode(payload[0]), body = payload.subarray(1), c = creds();
  if (mode === "X") C.mrx = Date.now();
  if (mode === "X") {                                  // 明文提示：只当提示看
    const x = JSON.parse(td.decode(body));
    if (x.t === "badpw") { C.login = null; clearTimeout(C.loginTimer); return showPassword(`密码不对，还能试 ${x.left} 次`); }
    if (x.t === "locked") return forget("连续输错 5 次，这台设备已被锁。要用得回 Mac 重新配对。");
    if (x.t === "nopw") { C.login = null; return showPassword("Mac 上还没设远程密码：在 Mac 终端里运行 hub relay password"); }
    if (x.t === "rehello") {                           // Mac 那边没有这个会话了（它重连过、或被挤掉）：重新握手，没回的请求重发
      if (C.box && C.sn && (!x.sn || x.sn === C.sn)) { diag("rehello", {}); dgDown("rehello"); C.resend = true; hello(); }
      return;
    }
    if (x.t === "expired") {
      await idb.del("ks"); await keepWipe(); C.box = null; C.sn = null; C.keep = null; if (C.login) return;
      const msg = "这台设备的登录过期了（3 天没用或满 30 天），请重新输入密码";
      return C.loaded ? relogin(msg) : showPassword(msg);
    }
    return;
  }
  if (mode === "P" && C.login) {
    let h; try { [h] = unpack(await C.login.box.open("m2d:" + c.d, body)); } catch { return; }
    if (h.t !== "login" || h.dn !== C.login.dn) return;
    const raw = unb64u(h.ks), keys = await deriveKeys(raw); raw.fill(0);
    await keepWipe(); await idb.put("ks", keys); await keepOpen(keys);
    C.box = boxFromKeys(keys); C.login = null; clearTimeout(C.loginTimer);
    showWait("正在连 Mac…"); return hello();
  }
  if (mode !== "S" || !C.box) return;
  let h, b;
  try { [h, b] = unpack(await C.box.open("m2d:" + c.d, body)); } catch { return; }
  if (h.dn !== C.dn || !(h.seq > (h.ln ? C.lane[h.ln] || 0 : C.inSeq))) return;          // 别的会话的、重放的：丢掉。下载的旁路连接（ln）各有各的序号
  if (h.ln) { if (h.t !== "http") return; C.lane[h.ln] = h.seq; } else C.inSeq = h.seq;
  C.mrx = Date.now();
  if (C.mute) { C.mute = 0; status(); }
  if (h.t === "resumed" && C.term) { if (h.attached.includes(C.term.pid)) C.term.resync(); else C.term.attach(); }      // 漏了输出的才重新接
  if (h.t === "pong" || h.t === "resumed") { if (C.ping && C.ping.n === h.n) { const ms = Date.now() - C.ping.at; gotRtt(ms); C.ping = null; dgRtt(ms); } return; }
  if (h.t === "hello") {
    dgReady(C.resend ? "rehello" : C.usable ? "fresh" : "boot");
    C.sn = h.sn; C.mac = h.mac; C.caps = h.caps || []; C.boot = h.boot; C.epoch = C.caps.includes("tid") ? h.boot : null;
    if (!C.helloTry) gotRtt(Date.now() - C.helloAt);       // 握手也是一次往返
    C.helloTry = 0; C.helloAt = 0; C.downAt = 0; C.tries = 0; C.macOff = false; C.resend = false;
    status(); resendPending(); online(); return;
  }
  if (h.t === "sent" && h.tid && DG.term.has(String(h.tid))) { diag("req", { c: "term", ms: Date.now() - DG.term.get(String(h.tid)), b: 0, s: h.ok ? 200 : 500 }); DG.term.delete(String(h.tid)); }
  if (h.t === "http") { if (h.q) gotBulk(b.length); return onHttp(h, b); }
  if (h.t === "live") { if (h.full) { const t = td.decode(h.z ? await inflate(b) : b); HUB_CACHE.put("/api/live", t, Date.now()); C.entering?.then(() => livePush(JSON.parse(t))); } return; }
  if (h.t === "changed") { C.entering?.then(() => hubChanged(h.what || [])); return; }
  if (h.t === "sent" && !h.ok && !h.tid) say("没送进去：" + (h.error || ""));   // 带 tid 的是文字：网页终端自己提示并放回输入框
  if (h.t === "error") say(h.msg || "出错了");
  if (h.t === "sent" && h.tid && TM && !(C.term && C.term.pid === h.pid)) {      // 发完就关了终端、换了终端：回执照样记账
    TM.settle(h); if (!h.ok) say("刚才发的那段没送到 Mac，下次打开那个终端会放回输入框");
    return;
  }
  if (C.term) C.term.onMessage(h, b);
}

/* ---------- 加密通道：Service Worker 截下的 /api、/f 请求在这里发给 Mac ---------- */
/* 等连上；明知不在线就不等，马上告诉页面（它连上后自己会再取） */
function waitOnline(ms) {
  if (C.sn) return Promise.resolve(true);
  return new Promise(res => {
    const t0 = Date.now(), iv = setInterval(() => { if (knownOff() || Date.now() - t0 > ms) fin(false); }, 250), fin = ok => { clearInterval(iv); res(ok); };
    if (knownOff()) return fin(false);
    C.waiters.push(() => fin(true));
  });
}
async function tunnel(method, url, hdrs, body) {
  if (!(await waitOnline(30000))) return { status: 503, headers: { "Content-Type": "application/json" }, body: offBody() };
  const id = ++C.rid, u = new URL(url), h = {};
  if (hdrs && hdrs.range) h.range = hdrs.range;
  if (method !== "GET") h.idem = crypto.randomUUID();            // 操作编号：断线重发时 Mac 据此不做第二遍
  return new Promise(res => {
    const p = { id, parts: [], res, at: Date.now(), boot: C.boot, body: body ? new Uint8Array(body) : undefined, req: { m: method, p: u.pathname + u.search, h }, t: setTimeout(() => { C.pending.delete(p.id); dgReq(p, 504, 0); res({ status: 504, headers: {}, body: null }); }, u.pathname.startsWith("/api/") ? 30000 : 180000) };
    C.pending.set(id, p);
    send({ t: "http", id, ...p.req }, p.body);
  });
}
function httpHeaders(hh, withLen) {
  const headers = { "Content-Type": hh.ct || "application/octet-stream", "Cache-Control": "no-store" };
  if (hh.range) { headers["Content-Range"] = hh.range; headers["Accept-Ranges"] = "bytes"; }
  if (hh.dl) headers["Content-Disposition"] = `attachment; filename*=UTF-8''${encodeURIComponent(hh.dl)}`;
  if (withLen && hh.len != null) headers["Content-Length"] = String(hh.len);
  return headers;
}
async function onHttp(h, b) {
  const p = C.pending.get(h.id); if (!p) return;
  if ((h.h || {}).z) {                           // 压缩过的接口内容：收齐、解开，一次交出去（没收齐前断了可以重新要）
    (p.zs ||= []).push(b); clearTimeout(p.t); p.t = setTimeout(() => failOne(p.id, p), IDLE_MS);
    if (!h.end) return;
    clearTimeout(p.t); C.pending.delete(h.id);
    const n = p.zs.reduce((a, x) => a + x.length, 0); dgReq(p, h.s, n, h.h.ct);
    const raw = await inflate(new Blob(p.zs)), r = { status: h.s, headers: httpHeaders(h.h), body: raw.buffer };
    if (p.port) p.port.postMessage(r, [r.body]); else p.res(r);
    return;
  }
  if (h.cut) {                                   // Mac 那边发到一半断了：这一段作废，页面自己再要
    clearTimeout(p.t); C.pending.delete(h.id); dgReq(p, 503, p.got || 0, p.ct);
    const r = { status: 503, headers: { "Content-Type": "application/json" }, body: te.encode('{"error": "这一段断了"}').buffer };
    if (!p.port) p.res(r); else if (p.started) p.port.postMessage({ fail: "这一段断了" }); else p.port.postMessage(r);
    return;
  }
  if (p.port) {                                  // 边收边播：收到一块转一块给 Service Worker
    clearTimeout(p.t); p.t = setTimeout(p.idle, IDLE_MS);
    if (!p.started) { p.started = true; p.first = Date.now(); p.st = h.s; p.ct = (h.h || {}).ct; p.port.postMessage({ head: 1, status: h.s, headers: httpHeaders(h.h || {}, true) }); }
    if (b && b.length) { p.got += b.length; const c = b.slice(); p.port.postMessage({ chunk: c.buffer }, [c.buffer]); }
    if (h.end) { clearTimeout(p.t); C.pending.delete(h.id); dgReq(p, p.st, p.got, p.ct); p.port.postMessage({ end: 1 }); }
    return;
  }
  p.parts.push(b);
  if (!h.end) return;
  clearTimeout(p.t); C.pending.delete(h.id);
  const n = p.parts.reduce((a, x) => a + x.length, 0), all = new Uint8Array(n);
  let o = 0; for (const x of p.parts) { all.set(x, o); o += x.length; }
  dgReq(p, h.s, n, (h.h || {}).ct);
  p.res({ status: h.s, headers: httpHeaders(h.h || {}), body: all.buffer });
}
/* 流式请求：超时按「多久没收到新数据」算（IDLE_MS），大文件只要在动就不会被判超时 */
const IDLE_MS = 60000;
async function tunnelStream(m, port) {
  const fail = (status, msg) => port.postMessage({ status, headers: { "Content-Type": "application/json" }, body: te.encode(JSON.stringify({ error: msg })).buffer });
  if (!(await waitOnline(30000))) return port.postMessage({ status: 503, headers: { "Content-Type": "application/json" }, body: offBody() });
  const id = ++C.rid, u = new URL(m.url), h = {};
  if (m.headers && m.headers.range) h.range = m.headers.range;
  if (m.method !== "GET") h.idem = crypto.randomUUID();          // 操作编号：断线重发时 Mac 据此不做第二遍
  const p = { id, port, started: false, at: Date.now(), got: 0, boot: C.boot, body: m.body ? new Uint8Array(m.body) : undefined, req: { m: m.method, p: u.pathname + u.search, h } };
  p.idle = () => { C.pending.delete(p.id); dgReq(p, 504, p.got, p.ct); if (p.started) port.postMessage({ fail: "超时" }); else fail(504, "超时"); };
  p.t = setTimeout(p.idle, u.pathname.startsWith("/api/") ? 30000 : IDLE_MS);
  port.onmessage = ev => { if (ev.data && ev.data.cancel) { clearTimeout(p.t); if (C.pending.delete(p.id)) send({ t: "cancel", id: p.id }); } };   // 播放器不要这段了
  C.pending.set(id, p);
  send({ t: "http", id, ...p.req }, p.body);
}
navigator.serviceWorker?.addEventListener("message", async ev => {
  if (ev.data && ev.data.type === "nav") {              // 点了通知：到对应的终端
    const h = new URL(ev.data.url, location.href).hash || "#/";
    if (C.term) closeTerm();
    if (location.hash !== h) location.hash = h; return;
  }
  if (!ev.data || ev.data.type !== "fetch" || !ev.ports[0]) return;
  if (ev.data.stream) return tunnelStream(ev.data, ev.ports[0]);
  const r = await tunnel(ev.data.method, ev.data.url, ev.data.headers, ev.data.body);
  ev.ports[0].postMessage(r, r.body ? [r.body] : []);
});

/* ---------- 进中台 ---------- */
async function online(same) {
  subLive();
  return onlineNow(same);
}
async function onlineNow(same) {                // same：接着用原来的会话，终端等 Mac 说漏没漏再决定要不要重新接
  C.waiters.splice(0).forEach(f => f());
  if (C.loaded) {                          // 重连回来（或刚才先显示了上次的内容）：终端重新接上，在线面板马上刷新，旧内容换成新的
    if (C.term) { if (!same) C.term.attach(); C.term.resend(); }
    await C.entering;
    try { if (!HUB_CACHE.pushed()) liveFetch(); viewRetry(); if (!same && C.usable) hubChanged(["overview", "portal", "drop"]); } catch {}      // 换了会话：断着的时候变没变不知道，取一次
  } else await enter();
  if (!C.usable) { C.usable = true; diag("usable", { ms: Date.now() - T0 }); }
}
function enter() { C.loaded = true; return C.entering = enterHub(); }
async function enterHub() {
  ungate();
  let ready; window.HUB_READY = new Promise(r => { ready = r; });        // 装齐了 app.js 才开始画
  // 同时下载、按清单顺序执行（async = false）。原来一个等一个，9 个脚本就是 9 趟往返
  await Promise.all(HUB_SCRIPTS.map(src => new Promise((ok, bad) => {
    const s = document.createElement("script"); s.async = false; s.src = src; s.onload = ok; s.onerror = bad; document.body.appendChild(s);
  }))).catch(() => say("有脚本没装上，刷新一下再试"));
  // 在线面板：点卡片 / 「遥控」= 打开网页终端（远程跳不了 Mac 上的 Terminal）
  const pick = pid => { try { return LIVE.data.agents.find(x => x.pid === +pid); } catch { return null; } };   // LIVE 是 live.js 里的全局 const
  window.liveJump = pid => { const a = pick(pid); if (a && a.remote && LIVE.stale) return liveWait(pid); if (a && a.remote) openTerm(a); else say("这个终端不是经 hub run 启动的，只能看状态"); };
  window.rcOpen = pid => { const a = pick(pid); if (a && LIVE.stale) return liveWait(pid); if (a) openTerm(a); };
  addStatus(); ready(); status();
}
function addStatus() {
  const box = q(".scan"); if (!box || q("#rstat")) return;
  const el = document.createElement("span"); el.id = "rstat"; el.className = "rstat"; box.prepend(el);
  const more = document.createElement("button"); more.id = "rmore"; more.className = "btn ghost"; more.textContent = "⋯";
  more.title = "通知、锁定"; more.onclick = ev => { ev.stopPropagation(); menu(); };
  box.appendChild(more);
  pushBtn();
  pushKey().catch(() => {});                 // 先取好，点按钮时少等一步（iPhone 要求「点了」就立刻请求权限）
}
/* 顶栏「⋯」：这台设备的通知开关、锁定（退出登录）。手机顶栏放不下几个按钮，收在这里 */
function menu() {
  let m = q("#rmenu"); if (m) return m.close();            // 再点一次「⋯」= 收起
  m = document.createElement("div"); m.id = "rmenu"; m.className = "rmenu";
  const ls = linkState();
  m.innerHTML = `<div class="rm-st"><i class="${ls ? "" : "ok"}"></i>${escH(ls ? ls.text : `${C.mac || "Mac"} 在线`)} · 这台：${escH(creds()?.name || "")}</div>
    ${NEWVER ? `<button data-a="newver"><b>立即更新</b><span>有新版本，点一下刷新页面换上（没发出去的字会留着）</span></button>` : ""}
    <button data-a="push"><b>${PUSH_ON ? "关闭通知" : "开启通知"}</b><span>${PUSH_ON ? "已开：agent 等你确认、完成时推到这台设备" : "agent 等你确认、完成时推到这台设备" + (IOS && !STANDALONE ? "（iPhone 要先添加到主屏幕、从主屏幕打开）" : "")}</span></button>
    <button data-a="theme"><b>外观：${{ auto: "跟随系统", light: "白天", dark: "夜晚" }[window.hubTheme ? hubTheme.get() : "auto"]}</b><span>点一下换：跟随系统 → 白天 → 夜晚（只改这台设备）</span></button>
    <button data-a="diag"><b>连接诊断</b><span>断线次数、恢复耗时、各类操作的耗时；可打标记分段、复制报告</span></button>
    <button data-a="speed"><b>测速</b><span>测这台设备经中继连 Mac 的往返时间和上下行速度，看大视频卡不卡心里有数</span></button>
    <button data-a="lock"><b>锁定</b><span>退出登录：这台设备下次打开要重新输远程密码。手机借给别人、或不想让它一直登录时用；配对还在，不用重新扫码</span></button>`;
  document.body.appendChild(m);
  const off = ev => { if (!m.contains(ev.target) && !ev.target.closest("#rmore")) m.close(); };   // 点菜单外面也收起
  m.close = () => { m.remove(); document.removeEventListener("click", off, true); };
  setTimeout(() => document.addEventListener("click", off, true), 0);
  m.onclick = async ev => {
    const b = ev.target.closest("button"); if (!b) return;
    m.close();
    if (b.dataset.a === "newver") return location.reload();
    if (b.dataset.a === "push") return pushClick();
    if (b.dataset.a === "speed") return speedtest();
    if (b.dataset.a === "diag") return diagPanel();
    if (b.dataset.a === "theme") return document.getElementById("themeBtn")?.click();     // 同一个开关（theme.js），手机顶栏放不下它
    if (confirm("锁定这台设备？下次打开要重新输远程密码。")) { await idb.del("ks"); await keepWipe(); location.reload(); }
  };
}
/* ---------- 测速（2026-12-05）：经加密通道问 Mac 要随机字节 / 送随机字节，量往返和上下行 ---------- */
async function speedtest() {
  let m = q("#rspeed"); if (m) m.remove();
  m = document.createElement("div"); m.id = "rspeed"; m.className = "rmenu rspeed";
  const show = html => { m.innerHTML = `<div class="rm-st">测速 · 经中继连 ${escH(C.mac || "Mac")}</div><div class="rs-b">${html}</div><button data-a="x"><b>关闭</b></button>`; };
  m.onclick = ev => { if (ev.target.closest("[data-a=x]")) m.remove(); };
  document.body.appendChild(m);
  if (!C.sn) return show("Mac 不在线，测不了。");
  const url = n => location.origin + "/api/speedtest?n=" + n, now = () => performance.now();
  try {
    show("测往返…");
    const rt = [];
    for (let i = 0; i < 5; i++) { const t = now(); const r = await tunnel("GET", url(0)); if (r.status !== 200) throw new Error("Mac 没回（" + r.status + "）"); rt.push(now() - t); }
    rt.sort((a, b) => a - b); const rtt = rt[2];
    const down = async n => { const t = now(); const r = await tunnel("GET", url(n)); if (r.status !== 200 || !r.body || r.body.byteLength !== n) throw new Error("下行没收全"); return n * 8 / Math.max(1, now() - t - rtt) / 1000; };
    show(`往返 ${rtt.toFixed(0)} ms<br>测下行…`);
    await down(256 * 1024);                                   // 热身
    let dn = await down(1024 * 1024);                        // 网慢时 1MB 就够看出结果，快的再用 4MB 测准一点
    if (dn > 16) dn = Math.max(dn, await down(4 * 1024 * 1024));
    show(`往返 ${rtt.toFixed(0)} ms<br>下行 ${dn.toFixed(1)} Mbps<br>测上行…`);
    const up = new Uint8Array(1024 * 1024); crypto.getRandomValues(up.subarray(0, 65536)); for (let o = 65536; o < up.length; o += 65536) up.set(up.subarray(0, 65536), o);
    const t = now(); const r = await tunnel("POST", url(0), {}, up.buffer); const upm = up.length * 8 / Math.max(1, now() - t - rtt) / 1000;
    if (r.status !== 200) throw new Error("上行没送到");
    const sec4 = 32 / dn;
    show(`往返 <b>${rtt.toFixed(0)} ms</b><br>下行 <b>${dn.toFixed(1)} Mbps</b> · 上行 <b>${upm.toFixed(1)} Mbps</b>
      <p class="sub">视频按 4MB 一段取，这样的速度一段约 ${sec4.toFixed(1)} 秒。<br>
      ${dn >= 2.5 ? "远程预览版（约 1.6 Mbps）能流畅播放" : dn >= 1.2 ? "远程预览版大概能播，可能偶尔缓冲" : "网速偏慢，大视频建议回到电脑前看，或「取原件」下载后看"}；
      原片要流畅，码率得低于约 ${(dn * 0.8).toFixed(1)} Mbps。</p>`);
  } catch (e) { show("没测完：" + escH(e.message || String(e))); }
}
function status() {
  try { viewBar(); } catch {}
  const el = q("#rstat"); if (!el) return;
  const x = linkState();
  el.className = "rstat " + (x ? "bad" : "ok");
  el.textContent = x ? x.s : `${C.mac || "Mac"} 在线`;
  el.title = x ? x.text : el.textContent + (C.rtt ? `，往返约 ${Math.round(C.rtt)} 毫秒` : "");
}

/* ---------- 网页推送（通知） ----------
   开：这台设备向自己的推送服务（苹果 / Google / 微软）要一个订阅，交给中继存着；推送钥匙由配对时的半把钥匙推出，
   存进 IndexedDB（不可导出），Service Worker 收到 Mac 加密的通知用它解开。和 Bark 并行，推不推由 Mac 定。 */
const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const STANDALONE = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const pushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
let VAPID = null;
async function pushKey() { return VAPID ||= (await (await fetch("/push/key", { cache: "no-store" })).json()).key; }
async function pushSub() { try { return await (await navigator.serviceWorker.ready).pushManager.getSubscription(); } catch { return null; } }
let PUSH_ON = false;
async function pushBtn() {
  PUSH_ON = pushSupported() && Notification.permission === "granted" && localStorage.getItem("hub.push") === "1" && !!(await pushSub());
  const b = q("#rmore"); if (b) b.title = PUSH_ON ? "通知已开 · 锁定" : "开启通知 · 锁定";
}
async function pushClick() {
  if (!pushSupported()) {
    return say(IOS && !STANDALONE ? "iPhone 要先「分享 → 添加到主屏幕」，从主屏幕打开数智中台，再点这里开通知（iOS 16.4 以上）"
      : "这个浏览器不支持网页通知");
  }
  if (localStorage.getItem("hub.push") === "1" && Notification.permission === "granted" && await pushSub()) {
    if (confirm("关掉这台设备的通知？")) { await pushOff(); say("已关闭通知"); }
    return pushBtn();
  }
  const perm = await Notification.requestPermission();          // 必须是点击后的第一步
  if (perm !== "granted") return say(perm === "denied" ? "通知被拒绝了：要到系统设置（或浏览器网站设置）里允许数智中台的通知" : "没有开通知");
  try {
    const key = unb64u(await pushKey()), reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    const same = sub && sub.options && sub.options.applicationServerKey
      && new Uint8Array(sub.options.applicationServerKey).every((x, i) => x === key[i]);
    if (sub && !same) { await sub.unsubscribe(); sub = null; }
    sub = sub || await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    await pushKeys();
    localStorage.setItem("hub.push", "1");
    if (!sendSub(sub)) say("已开通知，连上中继后登记");
    else say("通知已开启。可以在 Mac 的「远程设备」里点「测试通知」试一下");
  } catch (e) {
    say(/push service|AbortError|NotAllowed/i.test(String(e && (e.name + e.message)))
      ? "这个浏览器的推送服务连不上（Chrome 要能连 Google；Windows 上可以改用 Edge）" : "开通知出错：" + (e && e.message || e));
  }
  pushBtn();
}
async function pushKeys() {                   // 推送钥匙 = HMAC(S, "hub-push")，和 Mac 上 relay.push_box 一致
  const c = creds(), S = crypto.subtle;
  const k = await S.importKey("raw", unb64u(c.s), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const root = new Uint8Array(await S.sign("HMAC", k, te.encode("hub-push")));
  await idb.put("push", { d: c.d, root });     // 存原始字节，Service Worker 自己推钥匙（iPhone 的 SW 读不出页面存的 CryptoKey）
}
function sendSub(sub) {
  const j = sub.toJSON();
  return ctlSend({ ctl: "push-sub", sub: { endpoint: j.endpoint, p256dh: j.keys.p256dh, auth: j.keys.auth } });
}
async function pushSync() {                   // 每次连上中继都把订阅再交一次（推送服务会换地址；中继那边丢了也能补上）
  if (!pushSupported() || localStorage.getItem("hub.push") !== "1") return;
  const sub = Notification.permission === "granted" ? await pushSub() : null;
  if (sub) { const k = await idb.get("push").catch(() => null); if (!k || !k.root || k.d !== creds().d) await pushKeys(); sendSub(sub); }
  else { localStorage.removeItem("hub.push"); ctlSend({ ctl: "push-sub", sub: null }); }
  pushBtn();
}
async function pushOff(quiet) {
  localStorage.removeItem("hub.push");
  ctlSend({ ctl: "push-sub", sub: null });
  idb.del("push");
  const sub = await pushSub(); if (sub) await sub.unsubscribe();
}

/* ---------- 网页终端（经 hub run 启动的终端）：界面在 /hub/term.js（和本机中台共用），这里给它加密通道 ---------- */
let TM = null;
async function openTerm(a) {
  TM ||= await import("/hub/term.js");
  const t = await TM.openTerm(a, { ready: () => !!C.sn, send: (h, b) => send(h, b), say, epoch: () => C.epoch }, { touch: TOUCH });
  C.term = t; t.onClose = () => { if (C.term === t) C.term = null; };
}
function closeTerm() { if (C.term) C.term.close(); }

/* ---------- 新版本 ----------
   外壳先用缓存，所以部署后第一次打开还是旧版；新版在后台下载齐了就接管（controllerchange）。还在门口就直接刷新；
   已经在用就不打断，提示一句，「⋯」里多一项「立即更新」。长期开着不关的（手机主屏幕 App）回到前台时查一次，最多一小时一次。 */
let NEWVER = false, verAt = Date.now(), hadSW = !!navigator.serviceWorker?.controller;
navigator.serviceWorker?.addEventListener("controllerchange", () => {
  if (!hadSW) { hadSW = true; return; }             // 第一次打开、刚被接管，不是换版
  NEWVER = true;
  if (!C.loaded && !C.login && !q("#gpass")?.value && !q("#glink")?.value) return location.reload();
  say("中台有新版本：下次打开自动用上，也可以点「⋯ → 立即更新」");
});
function checkVer() {
  if (NEWVER || Date.now() - verAt < 3600e3) return;
  verAt = Date.now(); navigator.serviceWorker?.getRegistration().then(r => r && r.update()).catch(() => {});
}

/* ---------- 启动 ---------- */
async function boot() {
  if (location.hash.includes("#pair=")) { savePair(location.hash); history.replaceState(null, "", "/"); }
  if (!("serviceWorker" in navigator)) return gate(`<p class="gmsg">这个浏览器不支持 Service Worker，打不开远程中台。请用 Safari / Chrome / Edge 的较新版本。</p>`);
  await navigator.serviceWorker.register("/sw.js");
  if (!navigator.serviceWorker.controller) {          // 第一次打开：等 Service Worker 接管这一页
    await new Promise(r => { navigator.serviceWorker.addEventListener("controllerchange", r, { once: true }); setTimeout(r, 4000); });
    if (!navigator.serviceWorker.controller) { if (!sessionStorage.getItem("hub.reload")) { sessionStorage.setItem("hub.reload", "1"); return location.reload(); } }
  }
  sessionStorage.removeItem("hub.reload");
  const c0 = creds();
  if (c0 && !(c0.s && c0.salt)) { localStorage.removeItem(STORE); return showPair("配对方式升级了（加了远程密码），请在 Mac 上出一个新码重新配对"); }
  const msg = sessionStorage.getItem("hub.msg") || undefined; sessionStorage.removeItem("hub.msg");
  if (!c0) return showPair(msg);
  const ks = await idb.get("ks").catch(() => null);
  if (ks && ks.aes && ks.mac) {
    C.box = boxFromKeys(ks); connect();             // 先去连；同时有上次的内容就先进中台
    const hit = await keepPrune().then(() => keepOpen(ks)).then(() => HUB_CACHE.get("/api/overview")).catch(() => null);
    if (C.loaded || !C.box) return;
    if (hit) { await enter(); diag("shown", { ms: Date.now() - T0 }); }
    else if (!C.macOnline) showWait("正在连 Mac…");
    return;
  }
  await keepWipe(); showPassword(msg);
  connect();
}
document.addEventListener("visibilitychange", () => { subLive(); if (!document.hidden) { probe(); checkVer(); } });
addEventListener("pageshow", () => probe());
addEventListener("online", () => probe());
boot().catch(e => gate(`<p class="gmsg">启动出错：${escH(e.message)}</p>`));
