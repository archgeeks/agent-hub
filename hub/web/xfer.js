"use strict";
/* 大文件直传（2026-12-20 用户定）：把文件切成小块，几块同时在路上，Mac 按位置写进硬盘；传完逐块校验，全对才算到。
   - 在途量按网速自动调（和 Mac 往外发文件时的窗口同一个办法）：线路用满，又不把终端按键堵在后面。
   - 断线不放弃：连上接着传。刷新了页面、Mac 中台重启过，重新选同一个文件就只补没到的部分。
   - 几个文件一起传：小的先走，传大文件时贴张截图不用等。
   - 大文件（≥ ROW_MIN）在顶部有一条进度：速度、剩余时间、取消；传完写明放在哪，点 ✕ 才收起。
   用法：const j = hubSend(file, { pid, day, on(状态) })；await j.done → { rel, root, size }；j.cancel()。
   接口见 lib/hubcore/bigup.py。旧 Mac 没有这些接口时退回原来的一块接一块（100MB 以内）。 */
(() => {
  const ROW_MIN = 8 * 1024 * 1024, OLD_MAX = 100 * 1024 * 1024, OLD_CHUNK = 512 * 1024;
  const now = () => performance.now(), nap = ms => new Promise(r => setTimeout(r, ms));
  const mbs = n => (n / 1048576).toFixed(n >= 10 * 1048576 ? 0 : 1);
  const span = s => s >= 3600 ? `${Math.floor(s / 3600)} 小时 ${Math.round(s % 3600 / 60)} 分` : s >= 60 ? `${Math.floor(s / 60)} 分 ${Math.round(s % 60)} 秒` : `${Math.max(1, Math.round(s))} 秒`;
  const err = (msg, status) => Object.assign(new Error(msg), { status });

  async function post(path, body, raw) {
    let r;
    try { r = await fetch(path, { method: "POST", headers: { "X-Hub": "1", "Content-Type": raw ? "application/octet-stream" : "application/json" }, body: raw ? body : JSON.stringify(body) }); }
    catch { throw err("连不上 Mac", 0); }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw err(j.error || "HTTP " + r.status, r.status);
    return j;
  }
  const transient = e => !e.status || e.status === 408 || e.status === 429 || e.status >= 502;        // 断线、超时：等一会儿再来

  /* ---- 在途窗口：已经发出、Mac 还没说收到的，不超过 size。size = 2 × 最近 5 秒最快的送达速度 × 往返时间 ---- */
  const WIN_MIN = 256 * 1024, WIN_START = 512 * 1024, WIN_MAX = 8 * 1024 * 1024;
  const W = { size: WIN_START, out: 0, acked: 0, rtt: Infinity, first: Infinity, rates: [] };
  function wTake(n) { const m = { n, at: now(), acked: W.acked, idle: W.out <= 0 }; W.out += n; return m; }
  function wAck(m) {
    const t = now(), took = Math.max(1, t - m.at);
    W.out -= m.n; W.acked += m.n;
    if (m.idle) W.first = Math.min(W.first, took);                  // 路上空着时单独一块的用时：没有排队，只多了传输时间
    W.rates.push([t, (W.acked - m.acked) / took]);
    while (t - W.rates[0][0] > 5000) W.rates.shift();
    let best = 0; for (const r of W.rates) if (r[1] > best) best = r[1];
    W.size = Math.min(WIN_MAX, Math.max(WIN_MIN, 2 * best * Math.max(Math.min(W.rtt, took), Math.min(W.first, took) / 1.5)));
  }
  function wLost(m) { W.out -= m.n; W.size = WIN_MIN; W.rates = []; W.first = Infinity; }

  /* ---- 调度：所有文件共用一个窗口，小文件先走 ---- */
  const jobs = new Set(), gets = new Set(), te = new TextEncoder();
  const ask = e => { e.preventDefault(); e.returnValue = ""; };       // 还在传：关页面前问一声。只在有文件在传时挂着——一直挂着会拖累平时的页面跳转（2026-12-20，整链路 push 场景测出来的）
  const guard = () => jobs.size + gets.size ? addEventListener("beforeunload", ask) : removeEventListener("beforeunload", ask);
  let holdUntil = 0, tries = 0, holdT = 0;
  function pump() {
    const wait = holdUntil - now();
    if (wait > 0) { clearTimeout(holdT); holdT = setTimeout(pump, wait + 5); return; }
    const list = [...jobs].filter(j => j.ready).sort((a, b) => a.file.size - b.file.size);
    while (W.out < W.size || W.out <= 0) {
      const j = list.find(x => x.queue.length);
      if (!j) return;
      one(j, j.queue.pop());
    }
  }
  async function one(j, i) {
    const a = i * j.block, n = Math.min(j.block, j.file.size - a), gen = j.gen, m = wTake(n);
    j.flying++;
    try {
      let buf;
      try { buf = await j.file.slice(a, a + n).arrayBuffer(); } catch { throw err("文件读不出来：可能被改过、移走了，重新选一次", 400); }
      j.hash.set(new Uint8Array(await crypto.subtle.digest("SHA-256", buf)), i * 32); j.hashed[i] = 1;
      if (j.over) { W.out -= n; return; }
      m.at = now();
      await post(`/api/upload/part?id=${j.id}&i=${i}`, buf, true);
      wAck(m); holdUntil = 0; tries = 0;
      if (gen === j.gen) { j.got += n; j.marks.push([now(), j.got]); j.wait = ""; }
    } catch (e) {
      wLost(m);
      if (j.over) return;
      if (gen === j.gen) j.queue.push(i);
      if (e.status === 410) { j.ready = false; j.lost = true; }                  // Mac 上没有这次上传了：重新登记
      else if (!transient(e)) return j.fail(e);
      else if (holdUntil <= now()) {                                             // 同一批断的只算一次；1、2、4、8、15 秒，通了就归零
        holdUntil = now() + Math.min(15000, 1000 * 2 ** Math.min(tries++, 4)); j.wait = "网络断了，连上后接着传";
      } else j.wait = "网络断了，连上后接着传";
    } finally { j.flying--; j.tell(); if (!j.over) j.wake(); pump(); }
  }
  const keep = async (j, f) => {                  // 登记、收尾：断线就一直重试，直到通了或取消
    for (let k = 0; ; k++) {
      try { return await f(); } catch (e) {
        if (j.over) throw err("已取消", -1);
        if (!transient(e)) throw e;
        j.wait = "网络断了，连上后接着传"; j.tell(); await nap(Math.min(15000, 1000 * 2 ** Math.min(k, 4)));
        if (j.over) throw err("已取消", -1);
      }
    }
  };
  const expand = ranges => { const q = []; for (let k = ranges.length - 1; k >= 0; k--) for (let i = ranges[k][1] - 1; i >= ranges[k][0]; i--) q.push(i); return q; };     // 倒着放，pop 出来从头开始

  async function run(j, { pid, day }) {
    const f = j.file, key = `${f.size}-${f.lastModified}`;
    const open = async () => {
      const t = now(), r = await keep(j, () => post("/api/upload/begin", { pid, name: f.name, size: f.size, key, day }));
      W.rtt = Math.min(W.rtt, now() - t);
      if (!j.hash || j.block !== r.block) { j.block = r.block; j.n = Math.ceil(f.size / r.block); j.hash = new Uint8Array(32 * j.n); j.hashed = new Uint8Array(j.n); }
      j.id = r.id; j.gen++; j.queue = expand(r.missing); j.got = r.got; j.resumed = r.resumed ? r.got : 0; j.marks = [[now(), j.got]]; j.wait = ""; j.lost = false; j.ready = true;
      if (j.over) { post("/api/upload/cancel", { id: j.id }).catch(() => {}); throw err("已取消", -1); }
    };
    await open();
    for (let round = 0; ; round++) {
      j.phase = "send"; j.tell(); pump();
      while (!j.over && (j.lost || j.queue.length || j.flying)) { if (j.lost && !j.flying) { await open(); pump(); continue; } await new Promise(r => { j.wake = r; }); }
      if (j.over) throw j.error || err("已取消", -1);
      j.phase = "check"; j.tell();
      for (let i = 0; i < j.n; i++) {              // 接着传的文件：以前传过的块这次没读过，补算
        if (j.hashed[i]) continue;
        let buf; try { buf = await f.slice(i * j.block, Math.min(f.size, (i + 1) * j.block)).arrayBuffer(); } catch { throw err("文件读不出来：可能被改过、移走了，重新选一次", 400); }
        j.hash.set(new Uint8Array(await crypto.subtle.digest("SHA-256", buf)), i * 32); j.hashed[i] = 1;
        if (j.over) throw err("已取消", -1);
      }
      let r;
      try { r = await keep(j, () => post(`/api/upload/end?id=${j.id}`, j.hash, true)); }
      catch (e) { if (e.status !== 410 || round > 5) throw e; await open(); continue; }
      if (r.done) return r;
      if (round > 5) throw err("反复校验不过，没有写成正式文件", 400);
      j.bad = (j.bad || 0) + (r.bad || 0); j.gen++; j.queue = expand(r.missing); j.got = r.got; j.marks = [[now(), j.got]];
    }
  }
  async function oldWay(j, { pid, day }) {         // 旧 Mac：一块接一块，到 100MB 为止
    const f = j.file, up = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
    if (f.size > OLD_MAX) throw err("Mac 上的中台还是旧版，超过 100MB 的传不了", 400);
    let off = 0, r; j.phase = "send";
    do {
      const buf = await f.slice(off, off + OLD_CHUNK).arrayBuffer();
      r = await post(`/api/upload?pid=${encodeURIComponent(pid)}&name=${encodeURIComponent(f.name)}&up=${up}&off=${off}&total=${f.size}${day ? "&day=" + day : ""}`, buf, true);
      if (j.over) throw err("已取消", -1);
      off += buf.byteLength; j.got = off; j.marks.push([now(), off]); j.tell();
    } while (!r.done);
    return { ...r, size: f.size };
  }

  function speed(j) {                              // 最近 6 秒的平均；刚开始不报，免得乱跳
    const t = now(); while (j.marks.length > 2 && t - j.marks[0][0] > 6000) j.marks.shift();
    const a = j.marks[0] || [t, 0], dt = t - a[0];
    return dt > 1500 ? (j.got - a[1]) / dt * 1000 : 0;
  }
  function line(j) {
    if (j.phase === "start") return j.wait || (j.queued ? "排队中，前面的下完就开始" : "正在和 Mac 对接…");
    if (j.phase === "check") return j.wait || "到齐了，正在校验…";
    const size = j.file.size, p = size ? Math.floor(j.got * 100 / size) : 100, v = speed(j);
    const s = `${p}% · ${mbs(j.got)}/${mbs(size)} MB`;
    if (j.wait) return `${j.wait} · ${j.down ? "已下" : "已传"} ${s}`;
    return s + (v > 0 ? ` · ${mbs(v)} MB/s · 还要 ${span((size - j.got) / v)}` : j.resumed ? ` · 接着上次的${j.down ? "下" : "传"}` : "");
  }
  function rowFor(j) {
    const el = document.createElement("div"); el.className = "dlj upj";
    el.innerHTML = `<div class="dlj-h"><b></b><span class="dlj-s"></span><button class="dlj-x" title="取消" aria-label="取消">✕</button></div><div class="dlj-p"><i></i></div>`;
    const name = el.querySelector("b"), st = el.querySelector(".dlj-s"), bar = el.querySelector(".dlj-p i");
    name.textContent = name.title = j.file.name;
    const gone = () => { el.remove(); const q = document.querySelector(".dlq"); if (q && !q.children.length) q.remove(); };
    el.querySelector(".dlj-x").onclick = () => {
      if (j.over) return gone();
      if (confirm(j.down ? `不下「${j.file.name}」了？已下的 ${mbs(j.got)} MB 会删掉` : `不传「${j.file.name}」了？已传的 ${mbs(j.got)} MB 会删掉`)) { j.cancel(); gone(); }
    };
    dlBox().appendChild(el);
    return {
      tell() { st.textContent = line(j); bar.style.width = (j.file.size ? j.got / j.file.size * 100 : 100) + "%"; el.classList.toggle("retry", !!j.wait); },
      ok(r, sec) {
        el.classList.remove("retry"); el.classList.add("ok"); bar.style.width = "100%"; st.textContent = `已到 Mac，校验通过 · 用时 ${span(sec)}`;
        const d = document.createElement("div"); d.className = "upj-to"; d.textContent = r.rel; d.title = r.root ? r.root + "/" + r.rel : r.rel; el.appendChild(d);
        el.querySelector(".dlj-x").title = "收起";
      },
      got(f, sec) {
        el.classList.remove("retry"); el.classList.add("ok"); bar.style.width = "100%"; el.querySelector(".dlj-x").title = "收起";
        const done = `校验通过 · 用时 ${span(sec)}`;
        if (!matchMedia("(pointer: coarse)").matches) { st.textContent = `已存到这台电脑的「下载」，${done}`; return origSave(f); }
        st.innerHTML = `<span>取到了，${done}</span><button class="btn primary dlj-save">保存</button>`;       // 手机的分享面板要「手指刚点过」，给按钮
        st.querySelector(".dlj-save").onclick = async () => { if (await origSave(f) && !(DL_IOS && DL_STANDALONE)) toast("已保存到下载"); };
      },
      name(n) { name.textContent = name.title = n; },
      bad(m) { el.classList.remove("retry"); el.classList.add("bad"); st.textContent = (j.down ? "没下成：" : "没传成：") + m; el.querySelector(".dlj-x").title = "收起"; },
      gone,
    };
  }

  window.hubSend = (file, opt) => {
    const j = { file, phase: "start", got: 0, gen: 0, queue: [], marks: [], flying: 0, hashed: null, hash: null, ready: false, over: false, lost: false, wait: "", resumed: 0, wake() {} };
    const row = file.size >= ROW_MIN ? rowFor(j) : null, t0 = now();
    let told = 0, tt = 0;
    const paint = () => { told = now(); if (j.over) return; row && row.tell(); opt.on && opt.on({ got: j.got, size: file.size, phase: j.phase, wait: j.wait, text: line(j) }); };
    j.tell = () => { clearTimeout(tt); if (now() - told > 200) paint(); else tt = setTimeout(paint, 200); };
    const tick = setInterval(() => j.tell(), 1000);                 // 断着、卡着的时候速度和剩余时间也要跟着变
    j.fail = e => { if (j.over) return; j.over = true; j.error = e; j.wake(); };
    j.cancel = () => { if (j.over) return; const id = j.id; j.fail(err("已取消", -1)); if (id) post("/api/upload/cancel", { id }).catch(() => {}); };
    jobs.add(j); guard(); j.tell();
    j.done = run(j, opt).catch(e => {
      if (j.phase === "start" && (e.status === 403 || e.status === 404)) return oldWay(j, opt);       // Mac 上的中台还没更新
      throw e;
    }).then(r => { j.over = true; row && row.ok(r, (now() - t0) / 1000); return r; },
      e => { j.over = true; if (row) { if (e.status === -1) row.gone(); else row.bad(e.message); } throw e; })
      .finally(() => { clearInterval(tick); clearTimeout(tt); jobs.delete(j); guard(); pump(); });
    return j;
  };

  /* ---- 下载：Mac → 这台设备（2026-12-20 用户定） ----
     文件按 4MB 一段、每段 8 小块取，SLOTS 块同时要；Mac 那边几条连接一起发。收齐一段就写进浏览器自己的磁盘空间（OPFS），不堆在内存里；
     断线接着取，刷新页面后再点下载，已有的段不重取。收完和 Mac 上逐段对 SHA-256，对了才交给浏览器保存。
     浏览器不能写磁盘空间的（旧 iPhone）放内存，最多 MEM_MAX。 */
  const GB = 512 * 1024, SLOTS = 6, MEM_MAX = 300 * 1024 * 1024, DL_KEEP = 3 * 86400e3, DL_AFTER = 10 * 60e3;
  let getQ = Promise.resolve();
  const hex = b => [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");
  const sha = async b => hex(await crypto.subtle.digest("SHA-256", b));
  async function getJson(path) {
    let r; try { r = await fetch(path, { cache: "no-store" }); } catch { throw err("连不上 Mac", 0); }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw err(j.error || "HTTP " + r.status, r.status);
    return j;
  }
  async function dlRoot() {
    try { const d = await (await navigator.storage.getDirectory()).getDirectoryHandle("hub-dl", { create: true }); return "createWritable" in FileSystemFileHandle.prototype ? d : null; } catch { return null; }
  }
  async function put(dir, name, data) { const w = await (await dir.getFileHandle(name, { create: true })).createWritable(); await w.write(data); await w.close(); }
  async function sweep(root, keepName) {            // 存好的过 10 分钟删（浏览器还在往「下载」里拷），没下完的留 3 天
    for await (const [name, d] of root.entries()) {
      if (name === keepName || d.kind !== "directory") continue;
      let at = 0, done = 0;
      try { [at, done] = JSON.parse(await (await (await d.getFileHandle("at")).getFile()).text()); } catch {}
      if (Date.now() - at > (done ? DL_AFTER : DL_KEEP)) await root.removeEntry(name, { recursive: true }).catch(() => {});
    }
  }
  async function block(j, url, a, n) {              // 取一小块；25 秒没有新数据就当断了
    const ac = new AbortController(); let t = 0, got = 0;
    const kick = () => { clearTimeout(t); t = setTimeout(() => ac.abort(), 25000); };
    j.acs.add(ac); kick();
    try {
      const r = await fetch(url, { headers: { Range: `bytes=${a}-${a + n - 1}` }, cache: "no-store", signal: ac.signal });
      if (r.status !== 206) { const x = await r.json().catch(() => ({})); throw err(x.error || "HTTP " + r.status, r.status); }
      if (+((r.headers.get("Content-Range") || "").split("/")[1]) !== j.size) throw err("Mac 上这个文件刚改过，重新下一次", 409);
      const out = new Uint8Array(n), rd = r.body.getReader();
      for (;;) { const { done, value } = await rd.read(); if (done) break; if (got + value.length > n) throw err("多了", 0); out.set(value, got); got += value.length; j.got += value.length; kick(); j.marks.push([now(), j.got]); j.wait = ""; j.tell(); }
      if (got !== n) throw err("没收全", 0);
      return out;
    } catch (e) { j.got -= got; throw e.status === undefined ? err("断了", 0) : e; } finally { clearTimeout(t); j.acs.delete(ac); }
  }
  async function pull(j, { pid, rel, pack }) {        // pack：网页成果，Mac 连同用到的素材打成 zip（单文件网页就是它自己）
    const q = `pid=${encodeURIComponent(pid)}&f=${encodeURIComponent(rel)}${pack ? "&pack=1" : ""}`, st = await keep(j, () => getJson("/api/fs/stat?" + q));
    if (j.over) throw err("已取消", -1);
    if (pack) j.rename(st.name);
    const size = j.size = st.size, SEG = st.seg, n = Math.ceil(size / SEG), root = await dlRoot(), url = `/f/${encodeURIComponent(pid)}/${rel.split("/").map(encodeURIComponent).join("/")}?orig=1${pack ? "&pack=1" : ""}`;
    if (!root && size > MEM_MAX) throw err(`这个浏览器一次最多下 ${MEM_MAX / 1048576}MB`, 400);
    const id = (await sha(te.encode(`${pid}\n${rel}\n${st.v}`))).slice(0, 24), mem = [], hs = [];
    let dir = null;
    if (root) {
      await sweep(root, id).catch(() => {});
      const est = await navigator.storage.estimate().catch(() => null);
      if (est && est.quota - est.usage < size * 1.05) throw err("这台设备的浏览器空间不够放这个文件", 400);
      dir = j.dir = await root.getDirectoryHandle(id, { create: true }); j.dirs = [root, id];
    }
    const len = i => Math.min(SEG, size - i * SEG), todo = [];
    for (let i = 0; i < n; i++) {
      let ok = false;
      if (dir) try { const f = await (await dir.getFileHandle("s" + i)).getFile(); if (f.size === len(i)) { hs[i] = await sha(await f.arrayBuffer()); j.got += f.size; ok = true; } } catch {}
      if (!ok) todo.push(i);
      if (j.over) throw err("已取消", -1);
    }
    if (dir) await put(dir, "at", JSON.stringify([Date.now(), 0]));
    j.resumed = j.got; j.marks = [[now(), j.got]];
    for (let round = 0; ; round++) {
      j.phase = "send"; j.tell();
      const jobs_ = []; for (const i of todo.splice(0)) { const s = { i, buf: null, left: Math.ceil(len(i) / GB) }; for (let a = 0; a < len(i); a += GB) jobs_.push([s, a, Math.min(GB, len(i) - a)]); }
      let hold = 0, k = 0;
      const worker = async () => {
        while (jobs_.length && !j.over) {
          const wait = hold - now(); if (wait > 0) { await nap(wait); continue; }
          const job = jobs_.shift(), [s, a, m] = job;
          let b;
          try { b = await block(j, url, s.i * SEG + a, m); k = 0; hold = 0; } catch (e) {
            if (j.over) return;
            if (!transient(e)) { j.fail(e); return; }
            jobs_.unshift(job); j.wait = "网络断了，连上后接着下"; j.tell();
            if (hold <= now()) hold = now() + Math.min(15000, 1000 * 2 ** Math.min(k++, 4));
            continue;
          }
          (s.buf ||= new Uint8Array(len(s.i))).set(b, a);
          if (--s.left) continue;
          hs[s.i] = await sha(s.buf);
          try { if (dir) await put(dir, "s" + s.i, s.buf); else mem[s.i] = new Blob([s.buf]); } catch { return j.fail(err("写不进这台设备的浏览器空间，可能满了", 400)); }
          s.buf = null;
        }
      };
      await Promise.all(Array.from({ length: SLOTS }, worker));
      if (j.over) throw j.error || err("已取消", -1);
      j.phase = "check"; j.tell();
      for (let i = 0; i < n; i += 128) {
        const r = await keep(j, () => getJson(`/api/fs/hash?${q}&i=${i}&n=128`));
        if (r.v !== st.v) throw err("Mac 上这个文件刚改过，重新下一次", 409);
        r.h.forEach((x, m) => { if (x !== hs[i + m]) { todo.push(i + m); j.got -= len(i + m); } });
      }
      if (!todo.length) break;
      if (round >= 3) throw err("反复校验不过", 400);
    }
    const parts = [];
    for (let i = 0; i < n; i++) parts.push(dir ? await (await dir.getFileHandle("s" + i)).getFile() : mem[i]);      // 文件由盘上的段拼起来，不读进内存
    if (dir) await put(dir, "at", JSON.stringify([Date.now(), 1]));
    return { file: new File(parts, st.name, { type: "application/octet-stream" }), size, rel };
  }
  window.hubGet = ({ pid, rel, name, size, pack }) => {
    const id = pid + "/" + rel + (pack ? "?pack" : ""); if ([...gets].some(x => x.id === id)) { toast("已经在下了，看顶部的进度"); return null; }
    const j = { id, down: true, file: { name: name || rel.split("/").pop(), size: size || 0 }, size: size || 0, phase: "start", got: 0, marks: [], wait: "", over: false, resumed: 0, acs: new Set(), wake() {} };
    const row = rowFor(j); let told = 0, tt = 0;
    j.rename = n => { j.file.name = n; row.name(n); };
    const paint = () => { told = now(); if (!j.over) { j.file.size = j.size; row.tell(); } };
    j.tell = () => { clearTimeout(tt); if (now() - told > 200) paint(); else tt = setTimeout(paint, 200); };
    const tick = setInterval(() => j.tell(), 1000), stop = () => { for (const a of j.acs) a.abort(); };
    j.fail = e => { if (j.over) return; j.over = true; j.error = e; stop(); };
    j.cancel = () => { j.fail(err("已取消", -1)); if (j.dirs) setTimeout(() => j.dirs[0].removeEntry(j.dirs[1], { recursive: true }).catch(() => {}), 500); };
    gets.add(j); guard(); j.tell();
    const before = getQ; let t0 = 0;
    j.done = (async () => { await before; if (j.over) throw err("已取消", -1); j.queued = false; t0 = now(); return pull(j, { pid, rel, pack }); })().then(async r => {
      j.over = true; row.got(r.file, (now() - t0) / 1000);
      if (j.dirs) setTimeout(() => j.dirs[0].removeEntry(j.dirs[1], { recursive: true }).catch(() => {}), DL_AFTER);
      return r;
    }, e => {
      j.over = true; stop();
      if (e.status === -1) row.gone(); else row.bad(e.status === 403 ? "Mac 上的中台还是旧版，先重启中台" : e.message);
      throw e;
    }).finally(() => { clearInterval(tick); clearTimeout(tt); gets.delete(j); guard(); });
    j.queued = gets.size > 1; getQ = j.done.catch(() => {});
    return j;
  };
  hubSend.busy = () => jobs.size;
  hubSend.win = W;
})();
