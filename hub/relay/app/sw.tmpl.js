/* 数智中台远程外壳的 Service Worker：
   - /api/、/f/ 的请求（中台网页的接口、项目文件，包括 <img>、<video> 的）一律截下，交给页面经端到端加密通道问 Mac；
   - 其余是网页本身（外壳）：先用本机缓存，马上显示（2026-12-16 用户：每次打开都从零加载）。缓存名带内容哈希，每次部署都变；
     新版由浏览器在后台检查 sw.js 发现，整套下载齐了才换（缺一个就不换，继续用旧的一整套），不会新旧混用。 */
const V = "hub-__VERSION__";
/* 卡片封面（/api/cover/…?v=版本，长边 640 的小 JPEG）：版本在地址里，内容不会变 → 先用本机缓存，没有再经加密通道取。
   只存最近 COV_MAX 张（约 50–100KB 一张，封顶几十 MB），多了先删最早放进去的；网页更新换版本时不清它。 */
const COV = "hub-cov", COV_MAX = 400;
/* PDF 页图（/f/…?page=N&w=…&v=版本，JPEG 一页约 0.15MB）：同理先用本机缓存（2026-12-07 用户定：烂网络下看过的页别再走网络）。
   版本是 PDF 的修改时间 + 大小，改过的 PDF 地址就变了，旧页不会被拿来用；只存最近 PDF_MAX 页（约 45MB），多了先删最早的。
   Mac 那边也缓存着转好的页（省重转），两边各管一件事。 */
/* 按屏幕大小取的图片（/f/…?w=宽&v=版本）同理，和页图放一起。 */
const PDFC = "hub-pdf", PDF_MAX = 300;
/* 文件管理器的缩略图（/api/fs/thumb/…?v=版本，一张约 10–20KB） */
const FST = "hub-fs", FST_MAX = 800;
const SHELL = __SHELL__;
/* 每个文件的哈希（打包时算好）：刚部署完的几十秒里，Cloudflare 各节点新旧文件混着给（2026-12-16 实测），光凭「都下载到了」会把新旧混存到下次部署。
   对不上就等几秒重取，还不对就不换、继续用旧的一整套，下次再试。首页（/）不核对：平台可能往 HTML 里加东西。 */
const HASH = __HASH__;
async function grab(c, u) {
  for (let i = 0; ; i++) {
    const r = await fetch(new Request(u, { cache: "reload" }));
    if (!r.ok) throw new Error(u + " " + r.status);
    const b = await r.clone().arrayBuffer(), h = [...new Uint8Array(await crypto.subtle.digest("SHA-256", b))].map(x => x.toString(16).padStart(2, "0")).join("");
    if (!HASH[u] || h.startsWith(HASH[u])) return c.put(u, r);
    if (i >= 3) { if (self.registration.active) throw new Error(u + " 还是旧的"); return c.put(u, r); }      // 第一次装、没有旧的可用：先用着
    await new Promise(ok => setTimeout(ok, 1000 * (i + 1)));
  }
}
self.addEventListener("install", e => {
  e.waitUntil(caches.open(V).then(c => Promise.all(SHELL.map(u => grab(c, u)))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== V && k !== COV && k !== PDFC && k !== FST).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (u.origin !== location.origin || u.pathname.startsWith("/ws/")) return;
  if ((u.pathname.startsWith("/api/cover/") || u.pathname.startsWith("/api/flow/thumb/")) && u.searchParams.get("v") && e.request.method === "GET") return e.respondWith(cached(e, COV, COV_MAX, "image/jpeg"));
  if (u.pathname.startsWith("/api/fs/thumb/") && u.searchParams.get("v") && e.request.method === "GET") return e.respondWith(cached(e, FST, FST_MAX, "image/jpeg"));
  if (u.pathname.startsWith("/f/") && (u.searchParams.get("page") || u.searchParams.get("w")) && u.searchParams.get("v") && e.request.method === "GET") return e.respondWith(cached(e, PDFC, PDF_MAX, "image/jpeg"));
  if (u.pathname.startsWith("/api/") || u.pathname.startsWith("/f/")) return e.respondWith(viaPage(e));
  if (e.request.method !== "GET") return;
  const path = u.pathname === "/index.html" ? "/" : u.pathname;           // /index.html 会被跳转到 /，存的是 /
  const shell = SHELL.includes(path) && (e.request.mode === "navigate" || !u.search);
  if (shell) return e.respondWith(caches.open(V).then(c => c.match(path)).then(r => r || fetch(e.request)));
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok) { const c = r.clone(); caches.open(V).then(x => x.put(e.request, c)); }
    return r;
  }).catch(() => caches.match(e.request).then(r => r || Response.error())));
});
async function cached(e, name, max, type) {      // 地址里带版本、内容不会变的东西：本机有就用，没有经加密通道取了存下
  const c = await caches.open(name), key = new Request(e.request.url);
  const hit = await c.match(key);
  if (hit) return hit;
  const r = await viaPage(e);
  if (r.status === 200) {
    const b = await r.arrayBuffer(), h = { "Content-Type": r.headers.get("Content-Type") || type };
    e.waitUntil(c.put(key, new Response(b, { headers: h })).then(() => trim(c, max)).catch(() => {}));
    return new Response(b, { status: 200, headers: h });
  }
  return r;
}
async function trim(c, max) {
  const ks = await c.keys();                       // 按放进去的先后排
  if (ks.length > max) await Promise.all(ks.slice(0, ks.length - max).map(k => c.delete(k)));
}
async function viaPage(e) {
  const req = e.request;
  const wins = await self.clients.matchAll({ type: "window" });
  const top = wins.find(w => w.id === e.clientId && w.frameType === "top-level") || wins.find(w => w.frameType === "top-level" && w.focused)
    || wins.find(w => w.frameType === "top-level");
  if (!top) return new Response('{"error":"页面没打开"}', { status: 503, headers: { "Content-Type": "application/json" } });
  const body = ["GET", "HEAD"].includes(req.method) ? null : await req.arrayBuffer();
  const ch = new MessageChannel();
  // 边收边播（2026-12-05）：页面先送响应头，再一块块送正文，这里拼成流式 Response 交给 <video> / <img>，不等整段收齐。
  // 旧页面（还没更新）一次送整块 {status, headers, body}，照旧处理。
  return new Promise(res => {
    let ctl = null;
    ch.port1.onmessage = ev => {
      const m = ev.data || {};
      if (m.head) {
        const st = new ReadableStream({ start(c) { ctl = c; }, cancel() { try { ch.port1.postMessage({ cancel: 1 }); } catch {} } });
        res(new Response(st, { status: m.status, headers: m.headers }));
      } else if (m.chunk) { try { ctl && ctl.enqueue(new Uint8Array(m.chunk)); } catch {} }
      else if (m.end) { try { ctl && ctl.close(); } catch {} }
      else if (m.fail) { try { ctl && ctl.error(new Error(m.fail)); } catch {} }
      else res(new Response(m.body, { status: m.status, headers: m.headers }));
    };
    top.postMessage({ type: "fetch", stream: 1, method: req.method, url: req.url, headers: { range: req.headers.get("range") }, body }, [ch.port2].concat(body ? [body] : []));
  });
}

/* ---------- 网页推送：Mac 加密的通知，在这里用本机的推送钥匙解开再显示（中继、推送服务都看不到内容） ---------- */
function unb64u(s) {                  // 推送正文是 base64url 文本（Mac 加密好的信封）
  s = s.replace(/-/g, "+").replace(/_/g, "/"); s += "=".repeat((4 - s.length % 4) % 4);
  const b = atob(s), out = new Uint8Array(b.length); for (let i = 0; i < b.length; i++) out[i] = b.charCodeAt(i); return out;
}
function kv(key) {
  return new Promise((ok, bad) => {
    const r = indexedDB.open("hub", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("kv");
    r.onerror = () => bad(r.error);
    r.onsuccess = () => { const g = r.result.transaction("kv").objectStore("kv").get(key); g.onsuccess = () => ok(g.result); g.onerror = () => bad(g.error); };
  });
}
/* 推送钥匙在 IndexedDB 里存的是原始 32 字节（root），在这里推出两把钥匙。
   不存 CryptoKey：iPhone 的 Safari 在 Service Worker 里读不出页面存的 CryptoKey（2026-12-04 真机：通知全成「有新提醒」） */
async function noteKeys(k) {
  if (k.aes && k.mac && !k.root) return k;
  const S = crypto.subtle, te = new TextEncoder();
  const r = await S.importKey("raw", k.root, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const ek = await S.sign("HMAC", r, te.encode("hub-e2e enc")), mk = await S.sign("HMAC", r, te.encode("hub-e2e mac"));
  return { aes: await S.importKey("raw", ek, { name: "AES-CTR" }, false, ["decrypt"]), mac: await S.importKey("raw", mk, { name: "HMAC", hash: "SHA-256" }, false, ["verify"]) };
}
async function openNote(env) {        // 与 e2e.js / e2e.py 同一信封：版本 | iv | 密文 | HMAC 标签；aad = "push:<设备号>"
  let k;
  try { k = await kv("push"); } catch { throw new Error("读不到钥匙"); }
  if (!k) throw new Error("这台设备没有推送钥匙");
  if (env.length < 49 || env[0] !== 1) throw new Error("格式不对");
  const { aes, mac } = await noteKeys(k).catch(() => { throw new Error("钥匙用不了"); });
  const aad = new TextEncoder().encode("push:" + k.d), iv = env.slice(1, 17), ct = env.slice(17, env.length - 32), tag = env.slice(env.length - 32);
  const inp = new Uint8Array(3 + aad.length + 16 + ct.length);
  inp.set([1, aad.length >> 8, aad.length & 255]); inp.set(aad, 3); inp.set(iv, 3 + aad.length); inp.set(ct, 19 + aad.length);
  if (!await crypto.subtle.verify("HMAC", mac, tag, inp)) throw new Error("校验没过");
  const pt = await crypto.subtle.decrypt({ name: "AES-CTR", counter: iv, length: 64 }, aes, ct);
  return JSON.parse(new TextDecoder().decode(pt));
}
self.addEventListener("push", e => e.waitUntil((async () => {
  let n = null, why = "没有内容";
  try { if (e.data) n = await openNote(unb64u(e.data.text().trim())); } catch (x) { why = (x && x.message) || String(x); }
  if (!n || !n.title) n = { title: "数智中台", body: `有新提醒，打开看看（内容没解开：${why}）`, tag: "hub-note", url: "/" };     // 解不开也得显示（iPhone 规定）
  return self.registration.showNotification(n.title, { body: n.body || "", tag: n.tag || "hub-note", renotify: true,
    icon: "/icon-192.png", badge: "/icon-192.png", timestamp: n.ts ? n.ts * 1000 : Date.now(), data: { url: n.url || "/" } });
})()));
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || "/", location.origin);
  if (url.origin !== location.origin) return;
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const w = wins.find(x => new URL(x.url).origin === location.origin);
    if (w) { try { await w.focus(); } catch {} w.postMessage({ type: "nav", url: url.href }); return; }
    return self.clients.openWindow(url.href);
  })());
});
