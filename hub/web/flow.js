"use strict";
/* Flow 控制台：看出片脚本跑到哪了（图片、视频）。只显示进度；要你动手时才出现按钮。中台不启动生成、不替你点。 */
const FB_STATE = { running: "进行中", needs_user: "需要你", stalled: "可能卡住了", stopped: "已停下", lost: "意外中断", done: "完成" };
const FB_ITEM = { wait: "排队", prep: "准备", gen: "生成中", save: "下载", done: "完成", failed: "没成" };
const FB_LIVE = ["running", "needs_user", "stalled"];
let fbTimer = null;

function flowBadge(f) {
  const a = document.querySelector('#side a[href="#/flow"]');
  if (!a) return;
  let b = a.querySelector(".lv-b");
  if (!f) { if (b) b.remove(); return; }
  if (!b) { b = document.createElement("span"); a.appendChild(b); }
  const need = f.state !== "running";
  b.className = "lv-b" + (need ? " w" : "");
  b.textContent = need ? "!" : `${f.done}/${f.total}`;
  b.title = FB_STATE[f.state] || "";
}

function fbCredits(c) {
  if (!c) return "";
  if (c.before != null && c.after != null) return `用了 ${c.before - c.after} 点，剩 ${c.after}`;
  return `预计 ${c.expected || 0} 点${c.before != null ? `，现有 ${c.before}` : ""}`;
}
const fbThumb = (r, i) => `/api/flow/thumb/${enc(r.id)}/${enc(i.id)}?v=${i.link.v}`;
/* 出好的 = 缩略图，点开在当前页全屏；没出的 = 占位格，写着排队 / 生成中 / 没成 */
function fbItem(r, i) {
  if (!i.link) return `<div class="fb-i s-${esc(i.state)}"${i.error ? ` title="${esc(i.error)}"` : ""}><span class="fb-ph">${i.state === "done" ? "文件不在了" : FB_ITEM[i.state] || esc(i.state)}</span><b>${esc(i.id)}</b></div>`;
  return `<button class="fb-i s-done" data-open="${esc(i.id)}" aria-label="${i.link.video ? "播放视频" : "看大图"} ${esc(i.id)}"><img loading="lazy" alt="" src="${fbThumb(r, i)}" data-gone="1">${i.link.video ? '<span class="fb-play" aria-hidden="true"></span>' : ""}<b>${esc(i.id)}</b></button>`;
}
function fbRun(r, now) {
  const done = r.items.filter(i => i.state === "done").length, live = FB_LIVE.includes(r.state);
  const took = (r.finished || (live ? now : r.updated)) - r.started;
  const tip = { lost: "脚本没有正常结束。回终端让 agent 重跑，已经出好的不会重出。", stalled: "脚本 5 分钟没有动静。可以看一眼专用 Chrome，或先停止。", stopped: "回终端让 agent 处理；重跑只补没出的。" }[r.state];
  return `<article class="fb s-${r.state}" data-id="${esc(r.id)}">
    <div class="fb-h"><span class="fb-k">${r.kind === "video" ? "视频" : "图片"}</span><b class="fb-t">${esc(r.title)}</b><span class="spacer"></span><span class="fb-s">${FB_STATE[r.state] || esc(r.state)}</span></div>
    ${r.reason ? `<div class="fb-r">${esc(r.reason)}</div>` : ""}
    ${live ? `<div class="fb-bar" role="progressbar" aria-valuemin="0" aria-valuemax="${r.items.length}" aria-valuenow="${done}"><i style="width:${(done / Math.max(1, r.items.length) * 100).toFixed(0)}%"></i></div>` : ""}
    <div class="sub">${live ? esc(r.step || "") + " · " : ""}${done}/${r.items.length} · ${lvDur(took)} · ${fbCredits(r.credits)}${live ? "" : " · " + fmt(new Date(r.started * 1000).toISOString())}</div>
    <div class="fb-is">${r.items.map(i => fbItem(r, i)).join("")}</div>
    ${tip ? `<div class="sub">${tip}</div>` : ""}
    ${live ? `<div class="row fb-b">${r.wait === "login" ? `<button class="btn primary" data-op="go">登录好了，继续</button>` : ""}${!REMOTE && r.wait !== "login" ? `<button class="btn${r.state === "needs_user" ? " primary" : ""}" data-op="show">打开 Flow 窗口</button>` : ""}<button class="btn ghost" data-op="stop">停止</button></div>` : ""}
  </article>`;
}

async function viewFlow() {
  clearTimeout(fbTimer);
  renderSide("flow");
  $("#main").innerHTML = `<h1>Flow 控制台</h1><div class="sub">用 Google Flow 出图、出视频的进度。要你动手或卡住时会发通知，完成不打扰。在终端里跟 agent 说要做什么就会开始。</div><div id="fb"></div>`;
  let last = "", runs = [];
  const draw = async () => {
    const box = $("#fb");
    if (!box) return;
    if (!document.hidden && !box.querySelector("[data-sure]")) {      // 正等你确认停止：先别重画，免得按钮变回去
      try {
        const [d] = await Promise.all([api("/api/flow"), fileBase()]);
        runs = d.runs;
        const on = d.runs.filter(r => FB_LIVE.includes(r.state)).sort((a, b) => (a.state === "running") - (b.state === "running")), old = d.runs.filter(r => !FB_LIVE.includes(r.state));
        const html = (on.length ? on.map(r => fbRun(r, d.now)).join("") : `<div class="empty fb-none">现在没有在跑的。</div>`) +
          (old.length ? `<h2>之前的</h2>${old.map(r => fbRun(r, d.now)).join("")}` : "");
        if (html !== last && $("#fb") === box) { box.innerHTML = last = html; }
      } catch (e) { box.innerHTML = last = `<div class="empty">读不到进度：${esc(e.message)}。中台刚更新过的话，要重启一次服务。</div>`; }
    }
    if ($("#fb") === box) fbTimer = setTimeout(draw, 3000);
  };
  $("#fb").addEventListener("click", async ev => {
    const o = ev.target.closest("[data-open]");
    if (o) {
      const r = runs.find(x => x.id === o.closest(".fb").dataset.id), ok = r ? r.items.filter(i => i.link) : [];
      const k = ok.findIndex(i => i.id === o.dataset.open);
      if (k >= 0) lightbox(ok.map(i => ({ url: picUrl(furl(i.link.pid, i.link.rel), null, 2048), video: i.link.video, thumb: fbThumb(r, i), name: `${r.title} · ${i.id}` })), k);
      return;
    }
    const b = ev.target.closest("button[data-op]");
    if (!b) return;
    const op = b.dataset.op;
    if (op === "stop" && !b.dataset.sure) {          // 再点一次才停，免得误触
      b.dataset.sure = "1"; b.textContent = "确定停止？"; b.classList.add("danger");
      setTimeout(() => { delete b.dataset.sure; b.textContent = "停止"; b.classList.remove("danger"); }, 5000); return;
    }
    b.disabled = true;
    try { await api(`/api/flow/${op}`, { id: b.closest(".fb").dataset.id }); toast({ go: "好，接着跑", show: "已打开 Flow 窗口", stop: "这一条出完就停" }[op]); }
    catch (e) { toast(e.message); }
    b.disabled = false;
  });
  await draw();
}
