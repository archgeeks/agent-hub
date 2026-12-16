/* 网页终端（本机中台和远程网页 App 共用）：xterm 显示 hub run 包装转来的真实输出（带颜色），
   下面是快捷键和输入框。怎么和那个终端说话由调用方给（io）：
     io.send(头, 正文?)  头 t = attach / detach / input / resize / keys / text / screen
     io.ready()          现在能不能接（远程：连上 Mac 了没有）
     io.say(文字)        提示
   收到的消息交给 t.onMessage(头, 正文)：attached / out / size / closed / old / screen。
   只把你亲手打的字、点的键、手指滑动送过去；中台不替你回答或批准。 */
const te = new TextEncoder();
// 手机上两排各 5 个：上排数字 + Esc，下排方向键 + 回车（像键盘一样回车在右下）；⇧Tab（切模式，用得少）放顶栏右上
const KEYS = [["1", "1"], ["2", "2"], ["3", "3"], ["4", "4"], ["esc", "Esc"],
  ["left", "←"], ["up", "↑"], ["down", "↓"], ["right", "→"], ["enter", "回车"]];
const SB = 6;                    // 网页终端滚动条宽度（px）
const NAME = { claude: "Claude", codex: "Codex", antigravity: "Antigravity" };
const escH = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let cur = null;

export function current() { return cur; }
/* 回执到的时候那个终端已经关了 / 换成了别的终端：送到了就把「待确认」划掉，免得下次打开又放回输入框。
   没送到的留着，下次打开那个终端时放回。 */
const BK = "hub.term.box";
// 从输入框内容里拿掉放回的那一段（后面可能接着新打的字）；那段已经改过就返回 null
const strip = (box, text) => { const head = text.replace(/\s*$/, "\n"); return box === text ? "" : box.startsWith(head) ? box.slice(head.length) : null; };
export function settle(h) {
  if (!h.ok) return;
  try {
    const all = JSON.parse(localStorage.getItem(BK)) || {}, e = all[String(h.pid)]; if (!e || !e.p) return;
    e.p = e.p.filter(x => x.id !== h.tid);
    const r = (e.r || []).find(x => x.id === h.tid);
    if (r) { const left = strip(e.d || "", r.text); if (left != null) e.d = left; e.r = e.r.filter(x => x !== r); }
    if (!e.d && !e.p.length) delete all[String(h.pid)];
    localStorage.setItem(BK, JSON.stringify(all));
  } catch {}
}

// 回看：时钟加逆时针箭头（历史）
const ICON_REV = '<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 10a6.5 6.5 0 1 0 2-4.7"/><path d="M3 3.5v3.3h3.3"/><path d="M10 6.5V10l2.5 1.6"/></svg>';
export async function openTerm(a, io, { touch = false, extra = [] } = {}) {
  const { Terminal } = await import("/vendor/xterm.mjs");
  const { FitAddon } = await import("/vendor/addon-fit.mjs");
  if (!document.querySelector('link[href="/vendor/xterm.css"]')) {
    const l = document.createElement("link"); l.rel = "stylesheet"; l.href = "/vendor/xterm.css"; document.head.appendChild(l);
  }
  if (cur && cur.pid === a.pid && cur.min) { cur.restore(); return cur; }      // 缩着的同一个终端：直接放大
  closeTerm();
  const where = a.project || (a.cwd || "").split("/").filter(Boolean).pop() || "";
  // 成果去哪：正式项目 → 项目的成果页；随手问 → 随手问页（有「最近产出」）；其他没有
  const pidp = a.project_id || "";
  const outs = pidp === "quick" ? "#/quick" : pidp && !pidp.startsWith("bucket:") ? `#/p/${encodeURIComponent(pidp)}?tab=items` : "";
  const v = document.createElement("div"); v.className = "tv";
  v.innerHTML = `<header class="tbar"><button class="tb" id="tback" aria-label="返回">‹<span class="tlong"> 返回</span></button>
      <span class="tag2"><i class="tdot ${a.agent}"></i>${NAME[a.agent] || a.agent}</span><b class="tw">${escH(where)}</b>
      <span class="tsp"></span><button class="tb ticon" id="trevb" title="回看：这段会话说过的话，用原生滚动看（不用离开终端）；再点一下回到实时画面" aria-label="回看">${ICON_REV}</button>${extra.map((x, i) => `<button class="tb" data-x="${i}" title="${escH(x.title || "")}">${escH(x.label)}</button>`).join("")}
      <button class="tb ticon" id="tfull" title="全屏看终端（收起下面的按键和输入框）" aria-label="全屏"></button>
      <button class="tb" data-k="shift-tab" title="Shift+Tab：切换模式（如 Claude 的自动接受 / 计划模式）">⇧Tab</button>
      <button class="tb" id="tfit" title="按这块屏幕的宽度排版（这时 Mac 上的窗口会跟着变窄；离开这个页面、切到后台或回到 Mac 一动键盘就恢复）"></button>${outs ? `
      <button class="tb" id="touts" title="看这个项目的成果：终端缩成右下角的悬浮条（连接不断），点它回来">成果</button>` : ""}
      <button class="tb tdanger" id="tquit" title="关闭会话：像在终端里按两下 Ctrl+C 让它退出，再关掉 Mac 上的 Terminal 窗口（会先确认）">关闭会话</button>
      <button class="tb ticon" id="tmore" aria-label="更多" title="更多">⋯</button></header>
    <div class="tbox" id="tbox"><div id="term"></div></div>
    <div class="tkeys">${KEYS.map(([k, l]) => `<button data-k="${k}">${l}</button>`).join("")}</div>
    <div class="tinp"><textarea id="ttxt" rows="1" placeholder="要发给它的话${touch ? "" : "（⌘↩ / Ctrl↩ 发送）"}"></textarea><button class="btn primary" id="tgo">发送</button></div>`;
  document.body.appendChild(v);
  history.pushState({ term: a.pid }, "", location.hash || "#/");
  const term = new Terminal({ fontSize: touch ? 12 : 13, fontFamily: 'ui-monospace, "SF Mono", Menlo, Consolas, "Noto Sans Mono CJK SC", monospace',
    theme: { background: "#151514", foreground: "#e6e3dc", overviewRulerBorder: "#151514",   // 写 transparent 它不认、退回白色（2026-12-07 用户：右边一根白线）
      scrollbarSliderBackground: "rgba(230,227,220,.16)", scrollbarSliderHoverBackground: "rgba(230,227,220,.30)", scrollbarSliderActiveBackground: "rgba(230,227,220,.42)" },
    /* 右边滚动条：xterm 6 默认 14px 粗（2026-12-07 用户：Windows 上很难看）→ 6px、颜色调淡。宽度只能经 overviewRuler.width 设，
       网页终端没有标记，那层概览标尺是空的；排版（FitAddon）也按这个宽度扣 */
    overviewRuler: { width: SB },
    scrollback: 4000, disableStdin: touch, cursorBlink: false });
  const fitter = new FitAddon(); term.loadAddon(fitter);
  term.open(v.querySelector("#term"));
  // 「适配屏宽」：手机默认开（终端临时改成手机的宽度）；电脑默认关（不动 Mac 上终端的大小）
  const saved = localStorage.getItem("hub.fit");
  const t = cur = { pid: a.pid, term, v, io, fit: saved === null ? touch : saved === "1", width: 0, snap: false, q: [], raf: 0, onClose: null };
  const send = (h, b) => io.send({ ...h, pid: t.pid }, b);
  const measure = () => {          // 用网页终端自己量的字宽、行高（各平台字体不同，自己估会和它对不上）
    const d = fitter.proposeDimensions();
    return { cols: Math.max(20, d && d.cols || 80), rows: Math.max(8, d && d.rows || 24) };
  };
  // 「Mac 原宽」完全照 Mac 的大小，不向 Mac 要行数：行数每变一次（输入框多一行、发送、切窗口）agy 就清掉历史、
  // 整段对话从头重印一遍（2026-12-14 用户报、实测）。矮窗口由中台开窗时就摆成通高解决（server.terminal_script）
  const draw = b => {              // 一帧只画一次：一次重画分几段到，也不会被看到半成品
    t.q.push(b);
    if (!t.raf) t.raf = requestAnimationFrame(() => {
      t.raf = 0; const n = t.q.reduce((s, x) => s + x.length, 0), all = new Uint8Array(n);
      let o = 0; for (const x of t.q) { all.set(x, o); o += x.length; } t.q = []; term.write(all, () => t.upd && t.upd());
    });
  };
  /* Claude Code 每次改大小（宽或高）都「清屏 + 从头重印整段对话」，但只清屏不清历史（2026-12-05 实测：
     \x1b[2J 无 \x1b[3J）。网页终端的历史里就多一份重复。对 Claude：清屏时连历史一起清，只留新印的那份。 */
  t.claude = a.agent === "claude"; t.tail = new Uint8Array(0);
  const ED3 = te.encode("\x1b[3J");
  function clearWithScrollback(b) {
    const keep = t.tail.length, all = new Uint8Array(keep + b.length);     // 带上上一块末尾 3 字节：控制码被拆成两块也认得出
    all.set(t.tail); all.set(b, keep);
    const hits = [];
    for (let i = 0; i + 3 < all.length; i++)
      if (all[i] === 0x1b && all[i + 1] === 0x5b && all[i + 2] === 0x32 && all[i + 3] === 0x4a && i + 4 > keep) hits.push(i + 4);
    t.tail = all.slice(Math.max(0, all.length - 3));
    if (!hits.length || term.buffer.active.type !== "normal") return b;
    const out = new Uint8Array(b.length + hits.length * ED3.length);
    let o = 0, from = 0;
    for (const end of hits) { const e = end - keep; out.set(b.subarray(from, e), o); o += e - from; out.set(ED3, o); o += ED3.length; from = e; }
    out.set(b.subarray(from), o);
    return out;
  }
  const ta = v.querySelector("#ttxt");
  // 上传（2026-12-07）：「+」选文件、拖到终端页面任何地方、粘贴截图 → 项目的 input/<日期>/，传完在输入框写一句
  if (window.hubUpload) t.upl = window.hubUpload.attach({ host: v.querySelector(".tinp"), ta, zone: v, pid: () => a.project_id, cwd: () => a.cwd });
  /* 「Mac 原宽」时终端只有 Mac 那么多列：在宽屏上居中，下面的按键和输入框跟它同宽居中（2026-12-06 用户：电脑上靠左一窄条很怪）。
     宽度取网页终端实际画出来的宽度；屏幕比它窄时照旧靠左、左右滑。「适配屏宽」时铺满。 */
  const center = () => {
    const sc = v.querySelector(".xterm-screen"), need = sc ? sc.offsetWidth + SB + 8 : 0;   // 加上右边滚动条和框的内边距
    const on = !t.fit && sc && sc.offsetWidth > 0 && v.clientWidth > need + 40;                          // 放不下就完全照旧
    v.classList.toggle("tcenter", on);
    if (on) v.style.setProperty("--tw", need + "px");
  };
  term.onResize(() => { center(); requestAnimationFrame(center); });
  t.center = center;
  const fitLabel = () => { v.querySelector("#tfit").innerHTML = t.fit ? '<span class="tlong">适配屏宽</span><span class="tshort">适配</span>' : '<span class="tlong">Mac 原宽</span><span class="tshort">原宽</span>'; };   // 手机上用短的，把位置留给项目名
  fitLabel(); requestAnimationFrame(center);
  /* 断线回来、Mac 那边一直接着、也没漏输出：不用重新接（重新接会清屏重画），只把大小对一下——断着的时候切过前后台、转过屏 */
  t.resync = () => { if (!t.snap && !t.min) send({ t: "resize", size: t.fit && !document.hidden ? measure() : null }); };
  t.attach = () => { if (t.snap) return; t.width = v.querySelector("#tbox").clientWidth; send({ t: "attach", ...(t.fit ? { size: measure() } : {}) }); };
  t.onMessage = (h, b) => {
    if (h.pid !== t.pid) return;
    if (h.t === "old") {
      t.snap = true; io.say("这个会话是旧版包装启动的：先看快照（2 秒刷新），在 Mac 上重开一次就能用完整网页终端");
      const poll = () => { if (cur === t) { send({ t: "screen" }); t.snapTimer = setTimeout(poll, 2000); } };
      return poll();
    }
    if (h.t === "screen") {
      if (!h.ok) { term.reset(); term.write("读不到这个终端的屏幕（只支持 Mac 上 Terminal.app 里的标签）"); return; }
      const lines = h.text.split("\n");
      term.resize(Math.max(20, Math.min(300, Math.max(...lines.map(l => l.length)) + 1)), Math.max(8, lines.length));
      term.reset(); term.write(lines.join("\r\n")); return;
    }
    if (h.t === "attached") { t.q = []; term.reset(); if (h.cols && h.rows) term.resize(h.cols, h.rows); }
    else if (h.t === "out") { draw(t.claude ? clearWithScrollback(b) : b); if (t.wheelBusy) { t.wheelBusy = false; clearTimeout(t.wheelTimer); flushWheel(); } }
    else if (h.t === "size") term.resize(h.cols, h.rows);
    else if (h.t === "closed" && !t.closing) io.say("终端已断开");
    else if (h.t === "sent" && t.onSent) t.onSent(h);
  };
  if (!touch) term.onData(d => send({ t: "input" }, te.encode(d)));

  /* 手指上下滑 = 翻看。普通输出：翻网页终端自己的历史；agent 占着整屏（自己管滚动）时：
     像在 Mac 上滚鼠标滚轮一样，把滚轮发给它——所以 Mac 那边也会跟着滚（同一个程序、同一屏） */
  const box = v.querySelector("#tbox");
  // 「↓ 最新」：往回翻看时出现，点一下回到最底下（整屏程序自己管滚动，不出）
  const tl = document.createElement("button"); tl.className = "tolatest"; tl.textContent = "↓ 最新"; tl.hidden = true;
  box.appendChild(tl);
  t.upd = () => { const bf = term.buffer.active; tl.hidden = bf.type !== "normal" || bf.viewportY >= bf.baseY; };
  term.onScroll(t.upd);
  tl.addEventListener("touchstart", e => e.stopPropagation(), { passive: true });
  tl.onclick = e => { e.stopPropagation(); term.scrollToBottom(); t.upd(); };
  if (touch) {
    /* 手指滑：跟手；松手后按速度继续滑、慢慢停（惯性，2026-12-05 用户：手一停就停、不丝滑）；再碰一下立刻停 */
    let y0 = null, acc = 0, moved = false, vel = 0, lastT = 0, fling = 0, tot = 0;
    const lineH = () => (box.querySelector(".xterm-screen")?.clientHeight || 300) / term.rows;
    const push = dy => { acc += dy; const lh = lineH(), n = Math.trunc(acc / lh); if (n) { acc -= n * lh; scroll(n); } };
    const stopFling = () => { if (fling) cancelAnimationFrame(fling); fling = 0; };
    box.addEventListener("touchstart", e => {
      stopFling();
      if (e.touches.length === 1) { y0 = e.touches[0].clientY; acc = 0; tot = 0; moved = false; vel = 0; lastT = performance.now(); }
    }, { passive: true });
    box.addEventListener("touchmove", e => {
      if (y0 === null || e.touches.length !== 1) return;
      const y = e.touches[0].clientY, now = performance.now(), dy = y0 - y, dt = Math.max(1, now - lastT);
      y0 = y; lastT = now;
      vel = 0.75 * (dy / dt) + 0.25 * vel;                 // 像素 / 毫秒，平滑一下
      tot += Math.abs(dy); if (tot > 6) moved = true;
      if (moved) e.preventDefault();          // 竖着滑由这里接管，不让整页跟着动
      push(dy);
    }, { passive: false });
    box.addEventListener("touchend", () => {
      y0 = null;
      if (performance.now() - lastT > 80 || Math.abs(vel) < 0.15) return;   // 停住了再松手：不滑
      let v = Math.max(-6, Math.min(6, vel)), prev = performance.now();
      const step = now => {
        const dt = Math.min(48, now - prev); prev = now;
        push(v * dt); v *= Math.pow(0.0035, dt / 1000);   // 约 1 秒衰减到很慢
        fling = Math.abs(v) > 0.03 ? requestAnimationFrame(step) : 0;
      };
      fling = requestAnimationFrame(step);
    }, { passive: true });
    /* 点一下（没滑）：程序开了鼠标跟踪（Claude Code 就是）时 = 在那一格点一下鼠标，像电脑上用鼠标点一样
       （2026-12-06 用户：iPhone 上点 Claude Code 画的「Jump to bottom」没反应，Windows 用鼠标点有效）；
       没开鼠标跟踪时照旧 = 到下面输入框打字。 */
    box.addEventListener("click", e => {
      const was = moved; moved = false; if (was) return;
      if (tapClick(e.clientX, e.clientY)) return;
      if (!t.full) ta.focus();
    });
  }
  function tapClick(cx, cy) {
    const mode = term.modes && term.modes.mouseTrackingMode;
    if (!mode || mode === "none") return false;
    const sc = box.querySelector(".xterm-screen"); if (!sc) return false;
    const r = sc.getBoundingClientRect();
    if (cx < r.left || cx > r.right || cy < r.top || cy > r.bottom) return false;
    const x = Math.min(term.cols, Math.floor((cx - r.left) / (r.width / term.cols)) + 1);
    const y = Math.min(term.rows, Math.floor((cy - r.top) / (r.height / term.rows)) + 1);
    const enc = term._core?.coreMouseService?.activeEncoding || "SGR";
    const seq = enc === "DEFAULT"
      ? "\x1b[M" + String.fromCharCode(32, 32 + x, 32 + y) + (mode === "x10" ? "" : "\x1b[M" + String.fromCharCode(35, 32 + x, 32 + y))
      : `\x1b[<0;${x};${y}M` + (mode === "x10" ? "" : `\x1b[<0;${x};${y}m`);
    send({ t: "input" }, te.encode(seq));
    return true;
  }
  t.wheelAcc = 0;
  t.scroll = scroll;
  function scroll(n) {             // n > 0 往下（更新的），n < 0 往上（更早的）
    const mode = term.modes && term.modes.mouseTrackingMode;
    /* 程序开了鼠标跟踪（Claude Code 就是：把屏幕当画布、自己管滚动，2026-12-05 实测）：滑动 = 滚轮发给它，
       和在 Mac 上滚一样。不能翻网页终端自己的历史——那里是它重画时被顶上去的半截画面，重复、错位（用户截图）。 */
    if (term.buffer.active.type === "normal" && (!mode || mode === "none")) { term.scrollLines(n); return t.upd(); }
    if (term.buffer.active.type === "normal" && term.buffer.active.viewportY < term.buffer.active.baseY) term.scrollToBottom();
    if (!mode || mode === "none") {
      if (!t.warned) { t.warned = true; io.say("这个程序占着整屏、没开滚动：要看上面的内容得在它自己里翻"); }
      return;
    }
    t.wheelAcc += n;                         // 两行算一格滚轮（滚轮一格程序通常滚好几行）
    flushWheel();
  }
  /* 合并发送（2026-12-05）：同一时间只有一批滚轮在路上，等 Mac 回了新画面（或 0.4 秒）再把这期间攒下的一次发出去。
     原来每滑两行就发一次、不等回话，经中继慢的时候在路上越积越多，手停了画面还在追。 */
  function flushWheel() {
    if (t.wheelBusy) return;
    const k = Math.trunc(t.wheelAcc / 2); if (!k) return;
    t.wheelAcc -= k * 2;
    const enc = term._core?.coreMouseService?.activeEncoding || "SGR";
    const btn = k < 0 ? 64 : 65, x = Math.ceil(term.cols / 2), y = Math.ceil(term.rows / 2);
    const one = enc === "DEFAULT" ? "\x1b[M" + String.fromCharCode(32 + btn, 32 + x, 32 + y) : `\x1b[<${btn};${x};${y}M`;
    send({ t: "input" }, te.encode(one.repeat(Math.min(10, Math.abs(k)))));
    t.wheelBusy = true; clearTimeout(t.wheelTimer);
    t.wheelTimer = setTimeout(() => { t.wheelBusy = false; flushWheel(); }, 400);
  }

  /* 回看（2026-12-05）：不离开终端，在终端上叠一层这段会话的对话（中台会话页同样的显示），手机原生滚动；
     打开时和每 4 秒带 fresh=1 取一次（Mac 上先增量扫描，最多晚几秒）；停在底部就跟着新内容走。 */
  const revBtn = v.querySelector("#trevb");
  {
    let pane = null, timer = 0, lo = null, hi = -1, key = null;
    /* 会话编号每次现问，不用打开终端那一刻的（2026-12-14 用户报：回看里是别的对话）：agy 说第一句话之前没有编号，
       终端里 /clear、新开对话后编号也会换。 */
    const nowKey = async () => {
      const r = await fetch("/api/live"); if (!r.ok) throw new Error("取不到（" + r.status + "）");
      const e = ((await r.json()).agents || []).find(x => x.pid === a.pid);
      return e && e.key ? encodeURIComponent(e.key) : null;
    };
    const get = async q => { const r = await fetch(`/api/session/${key}?fresh=1&${q}`); if (!r.ok) throw new Error(r.status === 404 ? "会话还没进中台（刚开的会话要等它说过话）" : "取不到（" + r.status + "）"); return r.json(); };
    const render = ms => (window.renderMsgs ? window.renderMsgs(ms) : ms.map(m => `<div class="msg ${m.role}">${escH(m.text)}</div>`).join(""));
    const atBottom = () => pane.scrollHeight - pane.scrollTop - pane.clientHeight < 40;
    const more = async () => {                         // 加载更早
      if (lo === null || lo <= 0) return;
      const r = await get(`start=${Math.max(0, lo - 80)}&limit=${Math.min(80, lo)}`);
      const list = pane.querySelector(".msgs"), h0 = pane.scrollHeight;
      list.insertAdjacentHTML("afterbegin", render(r.messages)); lo = r.messages.length ? r.messages[0].seq : lo;
      pane.scrollTop += pane.scrollHeight - h0;
      pane.querySelector(".trev-more").hidden = lo <= (r.min_seq || 0);
    };
    const load = async () => {                         // 从头显示 key 这段会话的最后一屏
      lo = null; hi = -1;
      const p = pane, list = p.querySelector(".msgs"), btn = p.querySelector(".trev-more"); btn.hidden = true;
      if (!key) { list.innerHTML = `<div class="sub">这个会话还没说过话，说了第一句这里就有</div>`; return; }
      const k0 = key;
      try {
        const r = await get("start=-80&limit=80");
        if (pane !== p || key !== k0) return;
        if (r.messages.length) { lo = r.messages[0].seq; hi = r.messages[r.messages.length - 1].seq; }
        list.innerHTML = render(r.messages) || `<div class="sub">还没有内容</div>`;
        btn.hidden = !(lo > (r.min_seq || 0));
        p.scrollTop = p.scrollHeight;
      } catch (e) { if (pane === p) list.innerHTML = `<div class="sub">${escH(e.message)}</div>`; }
    };
    const poll = async () => {
      const p = pane; if (!p) return;
      try {
        const k = await nowKey(); if (pane !== p) return;
        if (k !== key || hi < 0) { key = k; await load(); }        // 换了一段对话，或上次还没取到
        else {
          const r = await get(`start=${hi + 1}&limit=200`);
          if (r.messages.length) {
            const stick = atBottom();
            pane.querySelector(".msgs").insertAdjacentHTML("beforeend", render(r.messages)); hi = r.messages[r.messages.length - 1].seq;
            if (stick) pane.scrollTop = pane.scrollHeight;
          }
        }
      } catch {}
      if (pane === p) timer = setTimeout(poll, 4000);
    };
    const open = async () => {
      pane = document.createElement("div"); pane.className = "trev";
      pane.innerHTML = `<div class="trev-top"><button class="btn ghost trev-more" hidden>加载更早的</button><span class="sub">回看 · 最新在最下面 · 再点顶栏的回看图标回到实时画面</span></div><div class="msgs"><div class="sub">加载中…</div></div>`;
      ["touchstart", "touchmove", "touchend"].forEach(ev => pane.addEventListener(ev, e => e.stopPropagation(), { passive: true }));   // 不让终端的滑动接管
      pane.addEventListener("click", e => { e.stopPropagation(); if (e.target.closest(".trev-more")) more(); });
      box.appendChild(pane); v.classList.add("trevon");
      const p = pane;
      try { key = await nowKey(); if (pane === p) await load(); }
      catch (e) { if (pane === p) p.querySelector(".msgs").innerHTML = `<div class="sub">${escH(e.message)}</div>`; }
      if (pane === p) timer = setTimeout(poll, 4000);
    };
    const shut = () => { clearTimeout(timer); timer = 0; if (pane) pane.remove(); pane = null; v.classList.remove("trevon"); };
    revBtn.onclick = e => { e.stopPropagation(); pane ? shut() : open(); };
    t.revShut = shut;
  }

  // 全屏：收起下面的按键和输入框，只留顶栏（恢复按钮在这里）；适配屏宽时按新高度改行数
  const ICON_OUT = '<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3h5v5M17 3l-6 6M8 17H3v-5M3 17l6-6"/></svg>';
  const ICON_IN = '<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M16 9h-5V4M11 9l6-6M4 11h5v5M9 11l-6 6"/></svg>';
  const fullBtn = v.querySelector("#tfull");
  const setFull = on => {
    t.full = on; v.classList.toggle("tfull", on);
    fullBtn.innerHTML = on ? ICON_IN : ICON_OUT; fullBtn.title = on ? "恢复（显示按键和输入框）" : "全屏看终端（收起下面的按键和输入框）";
    if (on) ta.blur();
    requestAnimationFrame(() => t.upd && t.upd());          // 行数变了由下面的 ResizeObserver 去要新大小
  };
  setFull(false);
  fullBtn.onclick = () => setFull(!t.full);
  v.querySelector("#tfit").onclick = () => { t.fit = !t.fit; localStorage.setItem("hub.fit", t.fit ? "1" : "0"); fitLabel(); center();   // 先改排版再量宽度
    if (!t.snap) send({ t: "resize", size: t.fit ? measure() : null }); };
  /* 看成果（2026-12-07 用户要）：不开新标签页（iPhone 主屏幕 App 开新标签会跳到 Safari、要重新配对；远程多一个标签就多一条加密连接），
     而是把终端缩成右下角的悬浮条：连接不断、输出照收、输入框里的字还在；页面转到成果，点悬浮条回到终端。 */
  t.min = false;
  t.minimize = () => {
    if (t.min || !outs) return;
    t.min = true; v.hidden = true; ta.blur();
    const pill = document.createElement("button"); pill.className = "tpill";
    pill.innerHTML = `<i class="tdot ${a.agent}"></i><span>回到终端</span><b>${escH(NAME[a.agent] || a.agent)} · ${escH(where)}</b>`;
    pill.title = "回到刚才的遥控终端";
    pill.onclick = () => t.restore();
    document.body.appendChild(pill); t.pill = pill;
    history.replaceState(null, "", location.hash || "#/");   // 打开终端时那条记录去掉「终端」标记：回来后按返回才关得掉
    location.hash = outs;                    // 下面的 popstate 看到 t.min 不会关终端
  };
  t.restore = () => {
    if (!t.min) return;
    t.min = false; v.hidden = false; if (t.pill) { t.pill.remove(); t.pill = null; }
    history.pushState({ term: a.pid }, "", location.hash || "#/");      // 返回键又是「关掉终端」
    if (!t.snap && t.fit) send({ t: "resize", size: measure() });     // 缩着时没量（量出来是 0）
    requestAnimationFrame(() => { center(); t.upd && t.upd(); });
  };
  const outsBtn = v.querySelector("#touts"); if (outsBtn) outsBtn.onclick = () => t.minimize();
  // 关闭会话（2026-12-07）：确认框和执行在 live.js 的 liveClose（首页卡片共用）；关掉后网页终端也退出
  const quit = () => window.liveClose ? window.liveClose(a.pid, () => { if (cur === t) history.back(); }) : io.say("这个页面关不了会话");
  v.querySelector("#tquit").onclick = quit;
  // 手机顶栏放不下：「成果」「适配 / 原宽」收进「⋯」（电脑上直接显示，没有「⋯」）
  v.querySelector("#tmore").onclick = ev => {
    ev.stopPropagation();
    let m = v.querySelector(".tmenu"); if (m) return m.remove();
    m = document.createElement("div"); m.className = "tmenu";
    m.innerHTML = (outs ? `<button data-m="outs"><b>成果</b><span>看这个项目交付的成果，终端缩成悬浮条，点它回来</span></button>` : "")
      + `<button data-m="fit"><b>${t.fit ? "改回 Mac 原宽" : "适配屏宽"}</b><span>${t.fit ? "现在按手机宽度排版；改回 Mac 窗口原来的宽度（要左右滑）" : "按手机宽度排版（Mac 上的窗口会跟着变窄，离开后恢复）"}</span></button>`
      + `<button data-m="quit" class="tm-danger"><b>关闭会话</b><span>像按两下 Ctrl+C 让它退出，再关掉 Mac 上的终端窗口（会先确认）</span></button>`;
    m.onclick = e => { const b = e.target.closest("[data-m]"); if (!b) return; m.remove();
      if (b.dataset.m === "outs") t.minimize(); else if (b.dataset.m === "quit") quit(); else v.querySelector("#tfit").click(); };
    v.appendChild(m);
    const off = e => { if (!m.contains(e.target)) { m.remove(); document.removeEventListener("click", off, true); } };
    setTimeout(() => document.addEventListener("click", off, true), 0);
  };
  v.querySelector(".tkeys").onclick = ev => { const k = ev.target.closest("button"); if (k) send({ t: "keys", keys: [k.dataset.k] }); };
  v.querySelector(".tbar").addEventListener("click", ev => {
    const k = ev.target.closest("[data-k]"); if (k) return send({ t: "keys", keys: [k.dataset.k] });
    const x = ev.target.closest("[data-x]"); if (x) extra[+x.dataset.x].onClick();
  });
  const grow = () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 140) + "px"; };
  /* 防丢字（2026-12-07 用户：网络一抖点了发送，字没了也没送到 Mac，只能重打）：
     ① 草稿：边打边存在这台设备（按终端分），返回、刷新、关页面再打开都在；
     ② 发送待确认：点发送后这段先记成「待确认」，等 Mac 的回执（带编号 tid）；送失败或 15 秒没回执 → 放回输入框
        （2026-12-16 用户：10 秒偏短，刚放回就看到终端里已经在干活）；放回后回执才到、这段又没改过 → 自动清掉，免得重发；
        没连上、根本没发出去 → 马上放回，不等；等回执时终端或页面被关掉，下次打开这个终端也放回去；
        断线重连后还没回执的自动补发一次（2026-12-16）：带原来的编号，Mac 认得出就不再执行、只补回执。放回输入框的没改过、
        又点发送，也沿用原编号，所以不会发两遍。只在一分钟内、Mac 上的中台没重启过时补发，否则放回让人自己看；
     ③ 历史：电脑上空输入框按 ↑ / ↓ 翻最近发过的话（所有终端共用，最多 30 条）。存 7 天。 */
  const HK = "hub.term.hist", k = String(a.pid), WAIT = 15000, RESEND = 60000;
  const back = new Map();                     // 放回过输入框的：编号 → 原文（回执迟到时认出来清掉、原样再发时沿用编号）；改过的记 null
  const reused = new Set(), timers = {};
  const rd = key => { try { return JSON.parse(localStorage.getItem(key)) || null; } catch { return null; } };
  const keep = fn => {
    const all = rd(BK) || {}, e = all[k] || { d: "", p: [] }; fn(e); e.ts = Date.now();
    e.r = [...back].filter(x => x[1] != null).map(([id, text]) => ({ id, text }));
    if (!e.d && !e.p.length) delete all[k]; else all[k] = e;
    for (const x in all) if (Date.now() - (all[x].ts || 0) > 7 * 864e5) delete all[x];
    try { localStorage.setItem(BK, JSON.stringify(all)); } catch {}
  };
  const take = tid => { let x = null; keep(e => { x = e.p.find(y => y.id === tid); e.p = e.p.filter(y => y.id !== tid); }); return x; };
  const putBack = text => { ta.value = ta.value.trim() ? text.replace(/\s*$/, "\n") + ta.value : text; grow(); keep(e => { e.d = ta.value; }); };
  const takeBack = text => {
    const left = strip(ta.value, text); if (left == null) return false;
    ta.value = left; grow(); keep(e => { e.d = left; }); return true;
  };
  const touched = () => { for (const [id, s] of back) if (s != null && strip(ta.value, s) == null) back.set(id, null); };
  { const e = (rd(BK) || {})[k];              // 打开时：上次没确认送到的 + 草稿
    if (e) {
      const lost = (e.p || []).map(x => x.text);
      for (const x of [...(e.r || []), ...(e.p || [])]) back.set(x.id, x.text);
      ta.value = [...lost, e.d].filter(x => x && x.trim()).join("\n");
      keep(x => { x.p = []; x.d = ta.value; });
      if (lost.length) io.say("上次发的话没确认送到 Mac，已放回输入框：先看看 agent 收到没有，再决定要不要重发");
      requestAnimationFrame(grow);
    } }
  t.onSent = h => {                           // Mac 的回执（远程经中继、本机经接口，都走 onMessage）
    if (!h.tid) return;
    clearTimeout(timers[h.tid]); delete timers[h.tid];
    const mine = take(h.tid);
    if (!h.ok) { if (mine) { putBack(mine.text); io.say(`没送到 Mac${h.error ? "（" + h.error + "）" : ""}，内容已放回输入框`); } return; }
    if (mine) { if (h.dup && reused.has(h.tid)) io.say("这段之前已经送到了，没有重复发"); return; }
    if (!back.has(h.tid)) return;
    const s = back.get(h.tid); back.delete(h.tid);
    io.say(s != null && takeBack(s) ? "刚才那段其实已经送到了，已从输入框清掉" : "刚才放回输入框的那段其实已经送到了，不用再发");
  };
  const restore = (tid, msg) => {
    clearTimeout(timers[tid]); delete timers[tid];
    if (cur !== t) return;                    // 终端已经关了：留在「待确认」里，下次打开时放回（原来这里直接丢了）
    const x = take(tid); if (x) { back.set(tid, x.text); putBack(x.text); io.say(msg); }
  };
  const epoch = () => (io.epoch && io.epoch()) || null;                       // Mac 认得重复的编号时才有；中台重启就变
  const arm = (tid, ms) => {
    clearTimeout(timers[tid]);
    timers[tid] = setTimeout(() => {
      const x = cur === t && ((rd(BK) || {})[k]?.p || []).find(y => y.id === tid), left = x ? RESEND - (Date.now() - x.at) : 0;
      if (x && x.ep && !io.ready() && left > 0) { io.say("连接断了，恢复后自动补发刚才那段"); return arm(tid, left); }
      restore(tid, io.ready() ? `${WAIT / 1000} 秒没收到 Mac 的回执，内容已放回输入框（可能没送到${x && x.ep ? "；原样再发也不会重复" : "；先看看终端里有没有，再决定重发"}）` : "还没连上 Mac，内容已放回输入框（可能没送到；先看看终端里有没有，再决定重发）");
    }, ms);
  };
  const post = (tid, text) => {
    arm(tid, WAIT);
    Promise.resolve(send({ t: "text", text, submit: true, tid })).then(ok => { if (ok === false) restore(tid, "正在重连 Mac，这段还没发出去，已放回输入框"); });   // 远程没连上时 send 回 false
  };
  t.resend = () => {                          // 重连好了：还没回执的补发
    for (const x of (rd(BK) || {})[k]?.p || []) {
      if (x.ep && x.ep === epoch() && Date.now() - x.at < RESEND) post(x.id, x.text);
      else restore(x.id, "断线前发的那段没确认送到，已放回输入框：先看看终端里有没有，再决定重发");
    }
  };
  const go = () => {
    const s = ta.value; if (!s.trim()) return;
    const old = [...back].find(x => x[1] === s);                              // 放回来的原样再发：沿用原编号，Mac 收到过就不会再执行
    const tid = old ? old[0] : Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    if (old) { reused.add(tid); back.delete(tid); }
    for (const id of back.keys()) back.set(id, null);
    ta.value = ""; grow();
    keep(e => { e.p.push({ id: tid, text: s, at: Date.now(), ep: epoch() }); e.d = ""; });
    const hist = (rd(HK) || []).filter(x => x !== s); hist.unshift(s); try { localStorage.setItem(HK, JSON.stringify(hist.slice(0, 30))); } catch {}
    hi = -1;
    post(tid, s);
  };
  let hi = -1;
  ta.oninput = () => { grow(); hi = -1; touched(); keep(e => { e.d = ta.value; }); };
  ta.onkeydown = ev => {
    if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); go(); return; }
    if (touch || ev.isComposing || (ev.key !== "ArrowUp" && ev.key !== "ArrowDown")) return;
    const hist = rd(HK) || [];
    if (!hist.length || (ta.value && (hi < 0 || ta.value !== hist[hi]))) return;     // 只在空框或正在翻历史时接管
    const n = ev.key === "ArrowUp" ? Math.min(hi + 1, hist.length - 1) : hi - 1;
    ev.preventDefault(); hi = n; ta.value = n < 0 ? "" : hist[n]; grow(); ta.setSelectionRange(ta.value.length, ta.value.length);
  };
  v.querySelector("#tgo").onclick = go;
  v.querySelector("#tback").onclick = () => history.back();
  t.onResize = () => { if (t.min) return; center(); const w = box.clientWidth; if (!t.snap && t.fit && Math.abs(w - t.width) > 20) { t.width = w; send({ t: "resize", size: measure() }); } };
  // 全屏 / 恢复、键盘弹起收起都会改高度（只看行数，宽度变化由 onResize 管）：按行数变化去要新大小（宽度没变时上面那条不会触发）
  if (window.ResizeObserver) { let rows = 0; new ResizeObserver(() => { if (t.snap || !t.fit || t.min) return; const m = measure(); if (rows && m.rows !== rows && cur === t) send({ t: "resize", size: m }); rows = m.rows; }).observe(box); }
  // 切到后台：把大小还给 Mac（手机锁屏、切走时 Mac 那边不再一直窄着）；回来再要
  t.onVis = () => { if (t.snap || !t.fit || t.min) return; send({ t: "resize", size: document.hidden ? null : measure() }); };
  addEventListener("resize", t.onResize);
  document.addEventListener("visibilitychange", t.onVis);
  t.close = closeTerm;
  if (io.ready()) t.attach();
  return t;
}

export function closeTerm() {
  const t = cur; if (!t) return;
  t.closing = true; clearTimeout(t.snapTimer); clearTimeout(t.wheelTimer); if (t.revShut) t.revShut();
  if (!t.snap) t.io.send({ t: "detach", pid: t.pid });
  removeEventListener("resize", t.onResize);
  document.removeEventListener("visibilitychange", t.onVis);
  if (t.pill) t.pill.remove();
  t.term.dispose(); t.v.remove(); cur = null;
  if (t.onClose) t.onClose();
}
addEventListener("popstate", ev => { if (cur && !cur.min && !(ev.state && ev.state.term === cur.pid)) closeTerm(); });
