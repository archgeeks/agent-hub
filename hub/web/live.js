"use strict";
/* 在线 agent：首页顶部一条，按「等你 > 完成 > 干活 > 空闲」排；点卡片跳到那个终端标签。 */
const LIVE = { data: null, skew: 0, timer: null, ticker: null, busy: false };
const LV_NAME = { claude: "Claude", codex: "Codex", antigravity: "Antigravity" };
const LV_STATE = { waiting: "等你确认", done: "完成 · 未看", working: "干活中", idle: "空闲" };

function lvDur(sec) {
  sec = Math.max(0, Math.floor(sec));
  if (sec < 60) return `${sec} 秒`;
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m} 分`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} 时 ${m % 60} 分` : `${h} 小时`;
}
function lvNow() { return Date.now() / 1000 + LIVE.skew; }
function lvCtx(n) { return n >= 10000 ? `${(n / 10000).toFixed(n >= 100000 ? 0 : 1)} 万` : String(n); }

/* 缓存倒计时环：剩余比例；> 15 分绿，≤ 15 黄，≤ 5 红，过期灰 */
function lvRing(e, now) {
  if (!e.last_reply) return "";
  const ttl = e.ttl_min * 60, left = e.last_reply + ttl - now;
  const r = 13, c = 2 * Math.PI * r, frac = Math.max(0, Math.min(1, left / ttl));
  const cls = left <= 0 ? "x" : left <= 300 ? "r" : left <= 900 ? "y" : "g";
  const label = left <= 0 ? "过期" : left < 3600 ? Math.ceil(left / 60) : "60";
  const tip = left <= 0 ? `缓存大概已过期（按 ${e.ttl_min} 分钟算）` : `缓存约剩 ${lvDur(left)}（按 ${e.ttl_min} 分钟算${e.agent === "claude" ? "" : "，未核实"}）`;
  return `<span class="ring ${cls}" title="${tip}"><svg viewBox="0 0 32 32" width="34" height="34">
    <circle cx="16" cy="16" r="${r}" class="bg"/>
    <circle cx="16" cy="16" r="${r}" class="fg" stroke-dasharray="${(c * frac).toFixed(1)} ${c.toFixed(1)}" transform="rotate(-90 16 16)"/>
    </svg><b>${label}</b></span>`;
}

function lvDetail(e, now) {
  const since = e.since ? now - e.since : null;
  const last = e.last_reply ? now - e.last_reply : null;
  if (e.state === "waiting") return e.guess ? `可能在等你批准 · 已静默 ${lvDur(since || 0)}` : `已等 ${lvDur(since || 0)}`;
  if (e.state === "working") return `已干 ${since != null ? lvDur(since) : "—"}${e.tool ? ` · 正在 <code>${esc(e.tool)}</code>` : ""}`;
  if (e.state === "done") return `完成于 ${lvDur(since || 0)}前`;
  if (last == null) return "还没有回复";
  const left = e.last_reply + e.ttl_min * 60 - now;
  return `上次回复 ${lvDur(last)}前 · ${left > 0 ? `缓存剩 ${lvDur(left)}` : "缓存已过期"}`;
}

function lvCard(e, now) {
  const where = e.project || (e.cwd || "").split("/").filter(Boolean).pop() || "未归属";
  const showRing = e.state === "idle" || e.state === "done";
  const tags = [
    e.watching ? `<span class="tag">你正在看</span>` : "",
    !e.precise ? `<span class="tag" title="${e.agent === "claude" ? "读不到状态文件" : "没接钩子：状态按记录更新时间推断"}">推断</span>` : "",
    e.bg ? `<span class="tag" title="这一轮已经答完，只是它起的后台命令（如预览服务）还在跑">后台任务</span>` : "",
    e.ctx ? `<span class="tag" title="上下文大小：缓存过期后续上要重新读入这么多 token">上下文 ${lvCtx(e.ctx)}</span>` : "",
    e.remote ? `<span class="tag rc-tag" title="经 hub run 启动：可以在中台看屏幕、送按键和文字">可遥控</span>` : "",
  ].join("");
  const cold = e.state === "idle" && e.last_reply && e.last_reply + e.ttl_min * 60 < now;
  return `<div class="lc s-${e.state} a-${e.agent}${cold ? " cold" : ""}${e.guess ? " guess" : ""}${e.jumpable ? "" : " nojump"}" data-pid="${e.pid}"
      role="button" tabindex="0" title="${e.jumpable ? "跳到这个终端标签" : "不在 Terminal.app 里，无法跳转"}">
    <div class="lc-top"><span class="pill"><i class="led"></i>${e.guess ? "可能在等你" : LV_STATE[e.state]}</span>
      <span class="badge"><span class="dot ${e.agent}"></span>${LV_NAME[e.agent] || e.agent}</span></div>
    <div class="lc-p">${esc(where)}</div>
    <div class="lc-t">${esc(e.title || "（新会话）")}</div>
    <div class="lc-b"><div class="lc-d"><div class="tx">${lvDetail(e, now)}</div>${tags ? `<div class="tags">${tags}</div>` : ""}</div>
      <span class="rg">${showRing ? lvRing(e, now) : ""}</span></div>
    <div class="lc-act">${e.project_id ? `<a href="#/p/${enc(e.project_id)}" class="lk" title="打开「${esc(where)}」的项目页：成果、会话都在那里">转到项目</a>` : ""}${e.key ? `<a href="#/s/${enc(e.key)}" class="lk">会话记录</a>` : ""}${e.remote ? `<button class="rc-open" data-pid="${e.pid}" title="看屏幕、送按键和文字">遥控</button>` : ""}<span class="go">${e.jumpable ? "跳过去 ↗" : "不在 Terminal"}</span></div>
    ${e.state === "working" ? `<i class="flow"></i>` : ""}
  </div>`;
}

function lvToggles(s, phone) {
  const t = (k, label, tip) => `<button class="tg${s[k] ? " on" : ""}" data-k="${k}" title="${tip}">${label}</button>`;
  return t("live_notify", "系统通知", "状态变成「等你确认」「完成」时弹 macOS 通知") +
    t("live_sound", "提示音", "同时播放提示音（关掉系统通知时也能单独响）") +
    t("live_cache_warn", "缓存提醒", "空闲会话的缓存剩 10 分钟时提醒一次") +
    (phone ? t("live_phone", "推到手机", "开：所有提醒都推到开了通知的远程设备（端到端加密）。关：坐在电脑前不推；锁屏或 2 分钟没动后，没看过的提醒补推") : "") +
    `<button class="tg dv-open${LIVE.relay ? " on" : ""}" title="手机、其他电脑经远程中继查看和遥控（端到端加密）">远程设备</button>`;
}

/* 结构没变（同样的卡片、状态、标签）就只改时间文字和环，不整块重画：不吞点击、不打断悬停 */
function lvSig(d) {
  return JSON.stringify([d.settings, d.phone_ready, d.agents.map(e => [e.pid, e.state, e.guess, e.title, e.project, e.project_id, e.tool, e.watching, e.precise, e.ctx, e.jumpable, e.key, e.remote, e.bg])]);
}
function liveTick() {
  const box = document.getElementById("live"), d = LIVE.data;
  if (!box || !d) return;
  const now = lvNow();
  for (const e of d.agents) {
    const c = box.querySelector(`.lc[data-pid="${e.pid}"]`);
    if (!c) continue;
    c.querySelector(".tx").innerHTML = lvDetail(e, now);
    c.querySelector(".rg").innerHTML = (e.state === "idle" || e.state === "done") ? lvRing(e, now) : "";
  }
}
function liveRender() {
  const box = document.getElementById("live");
  const d = LIVE.data;
  if (!box || !d) return;
  const sig = lvSig(d);
  if (box.dataset.sig === sig && box.querySelector(".live-h")) return liveTick();
  box.dataset.sig = sig;
  const now = lvNow(), list = d.agents;
  const n = k => list.filter(e => e.state === k).length;
  const sum = ["waiting", "done", "working", "idle"].filter(k => n(k))
    .map(k => `<span class="sm s-${k}"><i class="led"></i>${{ waiting: "等你", done: "完成", working: "干活", idle: "空闲" }[k]} ${n(k)}</span>`).join("");
  const focused = document.activeElement && box.contains(document.activeElement) ? document.activeElement.dataset.pid : null;
  box.innerHTML = `<div class="live-h"><h2>在线 agent</h2>${sum ? `<span class="sums">${sum}</span>` : ""}<span class="spacer"></span><span class="tgs">${lvToggles(d.settings, d.phone_ready)}</span></div>
    ${list.length ? `<div class="lgrid">${list.map(e => lvCard(e, now)).join("")}</div>`
      : `<div class="lempty">现在没有开着的 agent。在 Terminal 里开 Claude / Codex / Antigravity（claude / codex / agy），几秒内会出现在这里。</div>`}`;
  if (focused) { const el = box.querySelector(`.lc[data-pid="${focused}"]`); if (el) el.focus(); }
}

async function liveJump(pid) {
  try { await api("/api/live/jump", { pid: +pid }); liveFetch(); }
  catch (e) { toast(e.message); }
}

function liveBind() {
  const box = document.getElementById("live");
  if (!box || box.dataset.bound) return;
  box.dataset.bound = "1";
  box.addEventListener("click", async ev => {
    if (ev.target.closest(".dv-open")) return dvOpen();
    const tg = ev.target.closest(".tg");
    if (tg) {
      const k = tg.dataset.k, on = !tg.classList.contains("on");
      try { LIVE.data.settings = await api("/api/live/settings", { [k]: on }); liveRender(); toast(`${tg.textContent}：${on ? "开" : "关"}`); }
      catch (e) { toast("失败：" + e.message); }
      return;
    }
    if (ev.target.closest("a")) return;
    const rc = ev.target.closest(".rc-open");
    if (rc) { rcOpen(+rc.dataset.pid); return; }
    const c = ev.target.closest(".lc");
    if (c && !c.classList.contains("nojump")) liveJump(c.dataset.pid);
  });
  box.addEventListener("keydown", ev => {
    if (ev.target.closest(".rc-open, a")) return;
    const c = ev.target.closest(".lc");
    if (c && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); if (!c.classList.contains("nojump")) liveJump(c.dataset.pid); }
  });
}

function liveBadge() {
  const d = LIVE.data;
  const n = d ? d.agents.filter(e => e.state === "waiting" || e.state === "done").length : 0;
  const w = d ? d.agents.filter(e => e.state === "waiting").length : 0;
  document.title = (n ? `(${n}) ` : "") + "Agent Hub ｜ 数智中台";
  const a = document.querySelector('#side a[href="#/"]');
  if (a) {
    let b = a.querySelector(".lv-b");
    if (!n) { if (b) b.remove(); return; }
    if (!b) { b = document.createElement("span"); a.appendChild(b); }
    b.className = "lv-b" + (w ? " w" : "");
    b.textContent = n;
    b.title = `${w ? `${w} 个等你确认，` : ""}${n - w} 个完成未看`;
  }
}

async function liveFetch() {
  if (LIVE.busy) return;
  LIVE.busy = true;
  try {
    const d = await api("/api/live");
    LIVE.skew = d.now - Date.now() / 1000;
    LIVE.data = d;
    liveRender(); liveBadge(); rcHead(); rcFromHash();
  } catch (e) { /* 服务重启中，下一轮再试 */ }
  LIVE.busy = false;
}

/* 首页可见时 3 秒拉一次，其他页面 10 秒（只为标签页标题和侧栏角标）；时间文字每秒在本地走 */
function liveSchedule() {
  clearTimeout(LIVE.timer);
  if (document.hidden) return;
  const home = !!document.getElementById("live");
  LIVE.timer = setTimeout(async () => { await liveFetch(); liveSchedule(); }, home ? 3000 : 10000);
}
function liveMount() {
  liveBind();
  if (LIVE.data) liveRender();
  liveFetch();
  liveSchedule();
}
/* ---------- 遥控：经 hub run 启动的终端 = 网页终端（web/term.js，和远程共用：真实输出、带颜色、实时） ----------
   本机：输出走 /api/live/stream（Server-Sent Events），打字、改大小走 /api/live/term，快捷键和文字走 /api/live/send。
   只送你在这里亲手打的字、点的按键；中台不替你回答、不替你批准。 */
const RC = { pid: null };
function rcHead() {}

/* 直达链接 #/…?rc=<pid>：打开那个终端（手机推送点开就用它） */
function rcFromHash() {
  const m = location.hash.match(/[?&]rc=(\d+)/);
  if (!m || !LIVE.data) return;
  history.replaceState(null, "", location.hash.replace(/([?&])rc=\d+&?/, "$1").replace(/[?&]$/, "") || "#/");
  const e = LIVE.data.agents.find(x => x.pid === +m[1]);
  if (e && e.remote) rcOpen(e.pid); else toast("这个终端已经关了，或不是经 hub run 启动的");
}
window.addEventListener("hashchange", rcFromHash);

const b64e = u => { let s = ""; for (let i = 0; i < u.length; i += 8192) s += String.fromCharCode.apply(null, u.subarray(i, i + 8192)); return btoa(s); };
const b64d = s => { const b = atob(s), u = new Uint8Array(b.length); for (let i = 0; i < b.length; i++) u[i] = b.charCodeAt(i); return u; };
async function rcOpen(pid) {
  const e = LIVE.data && LIVE.data.agents.find(x => x.pid === +pid);
  if (!e || !e.remote) return toast("这个终端不是经 hub run 启动的，只能看状态");
  const T = await import("/term.js");
  let es = null, sid = null, t = null;
  const post = (h, extra) => sid && api("/api/live/term", { id: sid, t: h, ...extra }).catch(() => {});
  const io = {
    ready: () => true,
    say: toast,
    async send(h, b) {
      if (h.t === "attach") {
        if (es) es.close();
        sid = null;
        es = new EventSource(`/api/live/stream?pid=${h.pid}${h.size ? `&rows=${h.size.rows}&cols=${h.size.cols}` : ""}`);
        es.onmessage = ev => {
          const m = JSON.parse(ev.data);
          if (m.h.t === "id") { sid = m.h.id; return; }
          if (m.h.t === "closed" || m.h.t === "old") { es.close(); es = null; }
          if (t) t.onMessage(m.h, m.b ? b64d(m.b) : undefined);
        };
        es.onerror = () => { if (es && es.readyState === 2) es = null; };
      } else if (h.t === "detach") { post("detach"); if (es) { es.close(); es = null; } }
      else if (h.t === "input") post("input", { data: b64e(b) });
      else if (h.t === "resize") post("resize", { size: h.size });
      else if (h.t === "keys" || h.t === "text") {
        try { await api("/api/live/send", { pid: h.pid, ...(h.t === "keys" ? { keys: h.keys } : { text: h.text, submit: !!h.submit }) }); }
        catch (x) { toast("没送进去：" + x.message); }
      } else if (h.t === "screen") {
        try { const r = await api(`/api/live/screen?pid=${h.pid}`); t && t.onMessage({ t: "screen", pid: h.pid, ok: r.ok, text: r.text }); }
        catch { t && t.onMessage({ t: "screen", pid: h.pid, ok: false }); }
      }
    },
  };
  RC.pid = e.pid;
  t = await T.openTerm(e, io, { touch: matchMedia("(pointer: coarse)").matches,
    extra: e.jumpable ? [{ label: "跳到终端 ↗", title: "跳到 Mac 上这个终端标签", onClick: () => liveJump(e.pid) }] : [] });
  t.onClose = () => { RC.pid = null; };
}

document.addEventListener("visibilitychange", () => { if (!document.hidden) { liveFetch(); liveSchedule(); } });
LIVE.ticker = setInterval(() => { if (!document.hidden) liveTick(); }, 1000);
liveFetch(); liveSchedule();
