"use strict";
/* 圈画审图（2026-12-21 用户要的）：在图上涂画、拉框、画箭头或点一下，旁边写一句，逐张翻，最后一次提交整批意见。
   - 坐标存成占图宽、高的比例；提交到 /api/item/review，agent 用 hub inbox 读（带编号的圈画图由 Mac 画好）。
   - 没提交的草稿按成果存在这台设备（localStorage），关掉、刷新都在。
   - 手机、平板：一根手指画，两根手指缩放和移动。电脑：滚轮缩放，按住空格或鼠标中键拖动。
   - 打开、关闭走浏览器历史，和 lightbox.js 同一套做法。 */
let RV = null;
function reviewer(it, pid, start) {
  if (RV || !(it.files || []).length) return;
  const files = it.files.filter(isImg), KEY = `rv:${pid}:${it.id}`, back = document.activeElement, NS = "http://www.w3.org/2000/svg";
  if (!files.length) return toast("这个成果里没有图片");
  let D = { notes: [], ok: [], overall: "" };
  try { D = { ...D, ...JSON.parse(localStorage.getItem(KEY) || "{}") }; } catch (e) { /* 草稿坏了就当没有 */ }
  D.notes = D.notes.filter(n => files.includes(n.img)); D.ok = D.ok.filter(f => files.includes(f));
  let past = [], i = Math.min(start, files.length - 1), tool = "pen", cur = null, more = null, view = { s: 1, x: 0, y: 0 }, W = 0, H = 0, sending = false;
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(D)); } catch (e) { toast("草稿存不下了，请先提交"); } };
  const name = f => f.split("/").pop().replace(/\.\w+$/, ""), mine = () => D.notes.filter(n => n.img === files[i]);
  const uid = () => Math.random().toString(36).slice(2, 9);
  const ic = d => `<svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
  const TOOLS = [["pen", "圈画", "1", ic('<path d="M4 11c0-4 3-6.5 6.5-6.5S16 6.5 16 10s-3 5.5-6.5 5.5C6 15.5 4.5 13 6 10.5"/>')], ["rect", "框", "2", ic('<rect x="3.5" y="5" width="13" height="10" rx="1"/>')], ["arrow", "箭头", "3", ic('<path d="M4 16 15.5 4.5M9 4.5h6.5V11"/>')]];
  const v = document.createElement("div");
  v.className = "rv"; v.setAttribute("role", "dialog"); v.setAttribute("aria-modal", "true"); v.setAttribute("aria-label", "圈画审图");
  v.innerHTML = `<div class="rv-top"><button class="rv-b" data-a="close" aria-label="关闭" title="关闭（草稿会留着）">✕</button><b class="rv-n"></b>
      <div class="rv-tools">${TOOLS.map(([k, l, n, s]) => `<button class="rv-b" data-t="${k}" title="${l}（按 ${n}）">${s}<span>${l}</span></button>`).join("")}<i></i>
      <button class="rv-b" data-a="undo" title="撤销上一笔（⌘Z）">${ic('<path d="M7 5 3.5 8.5 7 12M4 8.5h7.5a4 4 0 0 1 0 8H9"/>')}<span>撤销</span></button>
      <button class="rv-b" data-a="fit" title="适应窗口（按 0）">适应</button></div>
      <button class="rv-b rv-go" data-a="sum"></button></div>
    <div class="rv-mid"><div class="rv-stage"><div class="rv-pic"><img alt="" draggable="false"><svg preserveAspectRatio="none"></svg><div class="rv-pins"></div></div>
      <button class="rv-a l" data-a="prev" aria-label="上一张">‹</button><button class="rv-a r" data-a="next" aria-label="下一张">›</button></div>
      <aside class="rv-side"></aside></div>
    <div class="rv-strip">${files.map((f, k) => `<button data-i="${k}" title="${esc(name(f))}"><img loading="lazy" alt="${esc(name(f))}" src="${picUrl(furl(pid, f), (it.vs || {})[f], 480)}"><em></em></button>`).join("")}</div>
    <div class="rv-sum" hidden></div>`;
  document.body.appendChild(v);
  const q = s => v.querySelector(s), stage = q(".rv-stage"), pic = q(".rv-pic"), img = q(".rv-pic img"), svg = q("svg[preserveAspectRatio]"), pins = q(".rv-pins"), side = q(".rv-side"), sum = q(".rv-sum");

  /* ---- 画面：缩放与移动 ---- */
  const place = () => { pic.style.transform = `translate(${view.x}px,${view.y}px) scale(${view.s})`; pic.style.setProperty("--k", 1 / view.s); };
  const fit = () => {
    if (!W) return;
    const r = stage.getBoundingClientRect(), s = Math.min((r.width - 24) / W, (r.height - 24) / H);
    view = { s, x: (r.width - W * s) / 2, y: (r.height - H * s) / 2, s0: s }; place();
  };
  const zoom = (k, cx, cy) => {
    const r = stage.getBoundingClientRect(), x = cx - r.left, y = cy - r.top, s = Math.min(6, Math.max((view.s0 || .1) * .7, view.s * k));
    view.x = x - (x - view.x) * s / view.s; view.y = y - (y - view.y) * s / view.s; view.s = s; place();
  };
  const at = e => { const r = pic.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))]; };

  /* ---- 画标记 ---- */
  const path = m => {
    const p = m.p.map(([x, y]) => [x * W, y * H]), a = p[0], b = p[p.length - 1], f = c => c[0].toFixed(1) + " " + c[1].toFixed(1);
    if (m.t === "rect") return `M${f(a)}L${f([b[0], a[1]])}L${f(b)}L${f([a[0], b[1]])}Z`;
    if (m.t === "arrow") { const t = Math.atan2(b[1] - a[1], b[0] - a[0]), h = 16 / view.s, w = d => [b[0] - h * Math.cos(t + d), b[1] - h * Math.sin(t + d)]; return `M${f(a)}L${f(b)}M${f(w(.45))}L${f(b)}L${f(w(-.45))}`; }
    return "M" + p.map(f).join("L");
  };
  const add = (m, cls) => { for (const k of ["h", "c"]) { const e = document.createElementNS(NS, "path"); e.setAttribute("d", path(m)); e.setAttribute("class", `${k} ${cls}`); svg.appendChild(e); } };
  const draw = live => {
    svg.innerHTML = ""; pins.innerHTML = "";
    const pin = (n, no, cls) => { for (const m of n.marks) pins.insertAdjacentHTML("beforeend", `<button class="rv-pin ${cls}" data-id="${esc(n.id)}" style="left:${m.p[0][0] * 100}%;top:${m.p[0][1] * 100}%">${no}</button>`); };
    past.filter(n => n.img === files[i] && !n.done && (n.marks || []).length).forEach(n => { n.marks.forEach(m => m.t !== "pin" && add(m, "old")); pin(n, n.no, "old"); });
    mine().forEach((n, k) => { n.marks.forEach(m => m.t !== "pin" && add(m, n.id === cur ? "on" : "")); pin(n, k + 1, n.id === cur ? "on" : ""); });
    if (live) add(live, "on");
  };

  /* ---- 右边的意见 ---- */
  const list = focus => {
    const ns = mine(), old = past.filter(n => n.img === files[i]), okd = D.ok.includes(files[i]);
    side.innerHTML = `<div class="rv-h"><b>这张图的意见</b><button class="rv-ok${okd ? " on" : ""}" data-a="ok">${okd ? "✓ 这张通过" : "这张通过"}</button></div>
      ${ns.map((n, k) => `<div class="rv-note${n.id === cur ? " on" : ""}" data-id="${n.id}"><span class="rv-no">${k + 1}</span><textarea rows="2" placeholder="${n.marks.length ? "圈的这里要怎么改？" : "对整张图的意见"}">${esc(n.text)}</textarea>
        <div class="rv-nb"><button data-a="more"${more === n.id ? ' class="on"' : ""}>${more === n.id ? "在图上继续圈…" : "再圈一处"}</button><button data-a="del">删除</button></div></div>`).join("")
        || `<p class="rv-tip">直接在图上圈，圈完在这里写一句。<br>点一下图也行，会放一个编号。</p>`}
      <button class="rv-add" data-a="whole">＋ 对整张图写一条</button>
      ${old.length ? `<div class="rv-h old"><b>以前提的</b></div>${old.map(n => `<div class="rv-past${n.done ? " done" : ""}"><span class="rv-no">${n.no || "·"}</span><div>${esc(n.text)}${n.replies.map(r => `<p><b>${esc(r.by)}</b> ${esc(r.text)}</p>`).join("")}<em>${n.done ? "已处理" : "待处理"}</em></div></div>`).join("")}` : ""}`;
    side.querySelectorAll("textarea").forEach(grow);
    if (focus) { const t = side.querySelector(`[data-id="${focus}"] textarea`); if (t) { t.focus({ preventScroll: true }); t.closest(".rv-note").scrollIntoView({ block: "nearest" }); } }
  };
  const grow = t => { t.style.height = "auto"; t.style.height = Math.min(220, t.scrollHeight + 2) + "px"; };
  const count = () => {
    const n = D.notes.length, g = q(".rv-go"); g.textContent = n || D.ok.length ? `提交意见（${n} 条）` : "提交意见"; g.disabled = !n && !D.ok.length && !D.overall;
    v.querySelectorAll(".rv-strip button").forEach((b, k) => { const c = D.notes.filter(x => x.img === files[k]).length, e = b.querySelector("em"); e.textContent = c || (D.ok.includes(files[k]) ? "✓" : ""); e.className = c ? "n" : "k"; b.classList.toggle("on", k === i); });
  };
  const all = focus => { draw(); list(focus); count(); };
  const show = k => {
    i = (k + files.length) % files.length; cur = more = null; W = 0; svg.innerHTML = pins.innerHTML = "";
    q(".rv-n").textContent = `${name(files[i])}　${i + 1} / ${files.length}`;
    const u = picUrl(furl(pid, files[i]), (it.vs || {})[files[i]], PIC_W), me = i;
    img.style.opacity = 0;
    img.onload = () => { if (me !== i) return; W = img.naturalWidth; H = img.naturalHeight; pic.style.width = W + "px"; pic.style.height = H + "px"; svg.setAttribute("viewBox", `0 0 ${W} ${H}`); img.style.opacity = 1; fit(); draw(); };
    img.onerror = () => toast("这张图没取到");
    img.src = u + (u.includes("?") || !(it.vs || {})[files[i]] ? "" : "?v=" + enc(it.vs[files[i]]));
    list(); count(); v.querySelectorAll(".rv-strip button")[i].scrollIntoView({ block: "nearest", inline: "center" });
  };

  /* ---- 手势 ---- */
  const P = new Map(); let live = null, pan = null, pinch = null, space = false;
  stage.addEventListener("pointerdown", e => {
    if (e.target.closest(".rv-a")) return;
    const pb = e.target.closest(".rv-pin");
    if (pb && !pb.classList.contains("old")) { cur = pb.dataset.id; return all(cur); }
    if (!W) return;
    e.preventDefault(); if (document.activeElement && document.activeElement.tagName === "TEXTAREA") document.activeElement.blur();
    stage.setPointerCapture(e.pointerId); P.set(e.pointerId, [e.clientX, e.clientY]);
    if (P.size === 2) { live = null; draw(); const [a, b] = [...P.values()]; pinch = { d: Math.hypot(a[0] - b[0], a[1] - b[1]), x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2 }; return; }
    if (P.size > 2 || pinch) return;
    if (e.button === 1 || space) { pan = [e.clientX - view.x, e.clientY - view.y]; return; }
    if (e.button) return;
    live = { t: tool, p: [at(e)], x: e.clientX, y: e.clientY, far: 0 };
  });
  stage.addEventListener("pointermove", e => {
    if (!P.has(e.pointerId)) return;
    P.set(e.pointerId, [e.clientX, e.clientY]);
    if (pinch && P.size >= 2) { const [a, b] = [...P.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]), x = (a[0] + b[0]) / 2, y = (a[1] + b[1]) / 2; view.x += x - pinch.x; view.y += y - pinch.y; zoom(d / (pinch.d || d), x, y); pinch = { d, x, y }; return; }
    if (pan) { view.x = e.clientX - pan[0]; view.y = e.clientY - pan[1]; return place(); }
    if (!live) return;
    live.far = Math.max(live.far, Math.hypot(e.clientX - live.x, e.clientY - live.y));
    if (live.t === "pen") { const l = live.p[live.p.length - 1], n = at(e); if (Math.hypot((n[0] - l[0]) * W, (n[1] - l[1]) * H) * view.s > 2.5) live.p.push(n); } else live.p[1] = at(e);
    draw(live);
  });
  const up = e => {
    if (!P.delete(e.pointerId)) return;
    if (pinch) { if (!P.size) pinch = null; return; }
    if (pan) { pan = null; return; }
    if (!live) return;
    const l = live; live = null;
    if (e.type === "pointercancel") return draw();
    let p = l.p.map(c => c.map(n => +n.toFixed(4)));
    if (p.length > 600) { const k = p.length / 600; p = Array.from({ length: 600 }, (_, j) => p[Math.floor(j * k)]); }
    const m = l.far < 6 ? { t: "pin", p: [p[0]] } : { t: l.t, p };
    /* 归到哪一条：点了「再圈一处」的归那条；当前这条还没写字，接着圈的归它；否则新开一条 */
    let n = D.notes.find(x => x.id === more) || D.notes.find(x => x.id === cur && x.img === files[i] && x.marks.length && !x.text.trim());
    if (!n) { n = { id: uid(), img: files[i], text: "", marks: [] }; D.notes.push(n); D.ok = D.ok.filter(f => f !== files[i]); }
    n.marks.push(m); cur = n.id; more = null; save();
    all(matchMedia("(pointer: fine)").matches ? n.id : null);      // 触屏不自动弹键盘，免得挡住图
  };
  stage.addEventListener("pointerup", up); stage.addEventListener("pointercancel", up);
  stage.addEventListener("wheel", e => { e.preventDefault(); if (!W) return; zoom(Math.exp(-e.deltaY * (e.ctrlKey ? .01 : .0016)), e.clientX, e.clientY); draw(); }, { passive: false });

  /* ---- 操作 ---- */
  const undo = () => {
    const n = D.notes.find(x => x.id === cur && x.img === files[i]) || mine().filter(x => x.marks.length).pop();
    if (!n || !n.marks.length) return toast("没有可撤销的");
    n.marks.pop(); if (!n.marks.length && !n.text.trim()) D.notes = D.notes.filter(x => x !== n);
    save(); all();
  };
  const text = () => {      // 文字版，方便贴到别处
    const out = [`【${it.title}】审图意见`];
    files.forEach(f => { const ns = D.notes.filter(n => n.img === f); if (ns.length) out.push("", name(f), ...ns.map((n, k) => `${k + 1}. ${n.text.trim() || "（只圈了位置，没写字）"}`)); });
    if (D.ok.length) out.push("", "通过：" + D.ok.map(name).join("、")); if (D.overall.trim()) out.push("", "整体意见：" + D.overall.trim());
    return out.join("\n");
  };
  const summary = () => {
    const bare = D.notes.filter(n => !n.text.trim()).length, g = files.map((f, k) => [f, k, D.notes.filter(n => n.img === f)]).filter(x => x[2].length);
    sum.hidden = false;
    sum.innerHTML = `<div class="rv-box"><div class="rv-h"><b>提交前看一遍</b><span>${D.notes.length} 条意见，${g.length} 张图${D.ok.length ? `，${D.ok.length} 张通过` : ""}</span></div><div class="rv-list">
      ${bare ? `<p class="rv-warn">有 ${bare} 处只圈了、没写字。</p>` : ""}
      ${g.map(([f, k, ns]) => `<div class="rv-g"><a href="#" data-go="${k}">${esc(name(f))}</a>${ns.map((n, j) => `<p><span class="rv-no">${j + 1}</span>${esc(n.text.trim()) || "<i>没写字</i>"}</p>`).join("")}</div>`).join("")}
      ${D.ok.length ? `<div class="rv-g"><b>通过</b><p>${D.ok.map(f => esc(name(f))).join("、")}</p></div>` : ""}</div>
      <textarea class="rv-all" rows="3" placeholder="整体意见（可不写），比如：所有图的石材、屋顶都按上面说的统一改">${esc(D.overall)}</textarea>
      <div class="rv-f"><button class="rv-b" data-a="copy">复制文字版</button><span></span><button class="rv-b" data-a="unsum">继续看图</button><button class="rv-b rv-go" data-a="send">提交</button></div></div>`;
  };
  const send = async b => {
    if (sending) return; sending = true; b.disabled = true; b.textContent = "提交中…";
    try {
      const r = await api("/api/item/review", { pid, iid: it.id, ok: D.ok, overall: D.overall, notes: files.flatMap(f => D.notes.filter(n => n.img === f)).map(({ img, text, marks }) => ({ img, text, marks })) });
      D = { notes: [], ok: [], overall: "" }; localStorage.removeItem(KEY); await old(); all();
      sum.innerHTML = `<div class="rv-box rv-done"><b>已提交 ${r.n} 条意见</b><p>回到终端跟 agent 说一声「看批注」，它就能看到带编号的圈画图和文字。</p><div class="rv-f"><span></span><button class="rv-b" data-a="unsum">继续看图</button><button class="rv-b rv-go" data-a="close">完成</button></div></div>`;
    } catch (e) { toast("没提交成功，草稿还在：" + e.message, 5000); b.disabled = false; b.textContent = "提交"; }
    sending = false;
  };
  const old = async () => { try { past = (await api(`/api/item/${enc(pid)}/${enc(it.id)}`)).notes.filter(n => n.img); } catch (e) { past = []; } };
  v.addEventListener("click", e => {
    const t = e.target.closest("button, a"); if (!t) return;
    if (t.dataset.go) { e.preventDefault(); sum.hidden = true; return show(+t.dataset.go); }
    if (t.dataset.t) { tool = t.dataset.t; return tools(); }
    if (t.dataset.i) return show(+t.dataset.i);
    const box = t.closest(".rv-note"), id = box && box.dataset.id;
    switch (t.dataset.a) {
      case "close": return history.back();
      case "prev": return show(i - 1); case "next": return show(i + 1);
      case "fit": fit(); return draw(); case "undo": return undo();
      case "sum": return summary(); case "unsum": sum.hidden = true; return;
      case "send": return send(t);
      case "copy": return navigator.clipboard.writeText(text()).then(() => toast("已复制"), () => toast("这里不能复制"));
      case "del": D.notes = D.notes.filter(n => n.id !== id); if (more === id) more = null; save(); return all();
      case "more": more = more === id ? null : id; cur = id; return all();
      case "whole": { const n = { id: uid(), img: files[i], text: "", marks: [] }; D.notes.push(n); cur = n.id; save(); return all(n.id); }
      case "ok": D.ok = D.ok.includes(files[i]) ? D.ok.filter(f => f !== files[i]) : [...D.ok, files[i]]; save(); return all();
    }
  });
  v.addEventListener("input", e => {
    if (e.target.matches(".rv-all")) { D.overall = e.target.value; save(); return count(); }
    const b = e.target.closest(".rv-note"); if (!b) return;
    const n = D.notes.find(x => x.id === b.dataset.id); if (n) { n.text = e.target.value; save(); } grow(e.target);
  });
  side.addEventListener("focusin", e => { const b = e.target.closest(".rv-note"); if (b && e.target.tagName === "TEXTAREA" && cur !== b.dataset.id) { cur = b.dataset.id; side.querySelectorAll(".rv-note").forEach(x => x.classList.toggle("on", x === b)); draw(); } });
  const tools = () => v.querySelectorAll("[data-t]").forEach(b => b.classList.toggle("on", b.dataset.t === tool));
  const key = e => {
    const typing = /^(TEXTAREA|INPUT)$/.test(document.activeElement.tagName), z = (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z";
    e.stopPropagation();
    if (e.key === "Escape") { e.preventDefault(); if (typing) return document.activeElement.blur(); if (!sum.hidden) { sum.hidden = true; return; } return history.back(); }
    if (typing || !sum.hidden) return;
    if (z) { e.preventDefault(); return undo(); }
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === " ") { e.preventDefault(); space = true; stage.classList.add("pan"); }
    else if (e.key === "ArrowLeft") show(i - 1); else if (e.key === "ArrowRight") show(i + 1);
    else if (e.key === "0") { fit(); draw(); }
    else { const k = TOOLS.find(x => x[2] === e.key); if (k) { tool = k[0]; tools(); } }
  };
  const keyup = e => { if (e.key === " ") { space = false; stage.classList.remove("pan"); } };
  const size = () => { fit(); draw(); };
  const gone = () => {
    if (!RV) return; RV = null; v.remove();
    document.removeEventListener("keydown", key, true); document.removeEventListener("keyup", keyup, true); removeEventListener("resize", size); removeEventListener("popstate", gone); removeEventListener("hashchange", gone);
    if (back && back.isConnected) back.focus({ preventScroll: true });
    const h = location.hash.replace(/[?&]mark=1$/, ""); if (h !== location.hash) history.replaceState(history.state, "", h);      // 从 ?mark=1 直接进来的：关掉后去掉，刷新不再自己弹
  };
  RV = { close: () => history.back() };
  history.pushState({ rv: 1 }, "", location.hash || "#/");
  document.addEventListener("keydown", key, true); document.addEventListener("keyup", keyup, true); addEventListener("resize", size); addEventListener("popstate", gone); addEventListener("hashchange", gone);
  tools(); show(i); old().then(() => { if (RV) { draw(); if (document.activeElement.tagName !== "TEXTAREA") list(); } });
}
