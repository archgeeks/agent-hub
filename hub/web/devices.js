"use strict";
/* 远程设备：手机、其他电脑经远程中继（Cloudflare）查看和遥控这台 Mac 上的 agent。
   配对 = 在这里出二维码（10 分钟有效），设备扫码；密钥只在二维码网址的 # 后面，中继拿不到。可随时撤销。 */
const DV = { timer: null, pair: null };

function dvAgo(t) {
  if (!t) return "—";
  const s = Date.now() / 1000 - t;
  return s < 90 ? "刚刚" : s < 3600 ? `${Math.round(s / 60)} 分钟前` : s < 86400 ? `${Math.round(s / 3600)} 小时前` : `${Math.round(s / 86400)} 天前`;
}
function dvQR(text) {
  const q = qrcode(0, "M"); q.addData(text); q.make();
  return q.createSvgTag({ cellSize: 5, margin: 2, scalable: true });
}
/* full=false（每 2 秒的刷新）：只改状态、倒计时、设备列表，不整块重画——不然展开的链接、选中的文字会被收回 */
async function dvRender(full = true) {
  const box = document.querySelector(".dv"); if (!box) return;
  let s;
  try { s = await api("/api/relay"); } catch (e) { box.querySelector(".dv-body").textContent = "读不到：" + e.message; return; }
  const st = { online: ["已连上中继", "ok"], connecting: ["连接中…", "w"], error: [`连不上：${s.error || ""}`, "bad"], off: ["没开", "off"] }[s.state] || [s.state, ""];
  // 待配对（2026-12-18）：没人用过的链接关了面板再开照样显示（可再复制、可作废）；已被打开、等输密码的列进设备表，可撤销
  const devs = s.devices.filter(d => d.state === "paired" || (d.state === "pending" && d.linked));
  const pending = DV.pair && s.devices.find(d => d.d === DV.pair.d);
  if (DV.pair && pending && pending.state === "paired") { toast(`已配对：${pending.name || "新设备"}`); DV.pair = null; full = true; }
  else if (DV.pair && pending && pending.linked) { toast("有设备打开了配对链接，等它输远程密码"); DV.pair = null; full = true; }
  else if (DV.pair && !pending) { DV.pair = null; full = true; }
  const open = !DV.pair && s.devices.find(d => d.state === "pending" && !d.linked && d.url);
  if (open) { DV.pair = { d: open.d, url: open.url, exp: open.exp }; full = true; }
  const listHtml = devs.length ? devs.map(d => d.state === "pending" ? `<div class="dv-row"><span class="dv-dot ${d.online ? "on" : ""}"></span>
          <div class="dv-n"><b>等它输远程密码</b><span class="sub">${dvAgo(d.linked)}有设备打开了配对链接 · ${Math.max(1, Math.round((d.exp - Date.now() / 1000) / 60))} 分钟内没输对就自动作废 · 不是你的设备就撤销</span></div>
          <button class="btn ghost dv-rv" data-d="${d.d}">撤销</button></div>` : `<div class="dv-row"><span class="dv-dot ${d.online ? "on" : ""}"></span>
          <div class="dv-n"><b>${esc(d.name || "（未命名）")}</b><span class="sub">${d.online ? "在线" : "上次 " + dvAgo(d.seen)} · 配对于 ${dvAgo(d.paired)} · ${d.push ? "通知已开" : "通知没开"}</span></div>
          ${d.push ? `<button class="btn ghost dv-pt" data-d="${d.d}" title="给这台设备发一条测试通知">测试通知</button>` : ""}
          <button class="btn ghost dv-nm" data-d="${d.d}" data-n="${esc(d.name || "")}" data-own="${esc(d.own || "")}" title="起个好认的名字，例如 公司 Windows">改名</button>
          <button class="btn ghost dv-rv" data-d="${d.d}">撤销</button></div>`).join("") : `<p class="sub">还没有。</p>`;
  const stHtml = `<i></i>${st[0]} · <a href="${esc(s.url || "")}" target="_blank" rel="noopener">${esc(s.url || "")}</a>
        <span class="spacer"></span><button class="btn ghost dv-tg">${s.enabled ? "关闭远程" : "打开远程"}</button>`;
  // 远程预览缓存（2026-12-05）：用量 / 上限，可清空（只在本机）
  const pv = s.preview || { bytes: 0, n: 0, cap: 0 }, gb = x => x >= 1024 ** 3 ? (x / 1024 ** 3).toFixed(1) + " GB" : Math.round(x / 1024 ** 2) + " MB";
  const pvHtml = `远程预览缓存：${gb(pv.bytes)} / 上限 ${gb(pv.cap)}（${pv.n} 个）<button class="btn ghost dv-pvc" ${pv.n ? "" : "disabled"}>清空</button>
    <br>手机等远程设备看大图、PDF、视频时在这台 Mac 上生成的预览。最近看过的会留着；原片删了或改了马上清，30 天没看的清，超过上限先清最久没看的。`;
  // 接电源合盖不睡（2026-12-16）：远程要这台 Mac 醒着；只在接电源时生效
  const aw = s.awake || {}, awHtml = aw.can ? `<label class="switch"><input type="checkbox" class="dv-aw" ${aw.set ? "checked" : ""}> 接电源时合盖不睡</label>
    <br>开着远程、接着电源时，合上盖子屏幕关掉、Mac 照常干活，手机能一直连着。用电池时照系统设定睡。` : "";
  if (!full && box.querySelector(".dv-list")) {
    const pe = box.querySelector(".dv-pv"); if (pe) pe.innerHTML = pvHtml;
    box.querySelector(".dv-list").innerHTML = listHtml;
    box.querySelector(".dv-n-count").textContent = devs.length;
    const se = box.querySelector(".dv-st"); if (se) { se.className = "dv-st " + st[1]; se.innerHTML = stHtml; }
    return dvCountdown(box);
  }
  box.querySelector(".dv-body").innerHTML = !s.configured
    ? `<p class="sub">还没设置远程中继。在终端里运行 <code>hub relay setup https://你的域名</code>，按提示把哈希放进 Cloudflare Worker。</p>`
    : `<div class="dv-st ${st[1]}">${stHtml}</div>
      ${DV.pair ? `<div class="dv-pair">${dvQR(DV.pair.url)}<div><b>用手机相机或网页 App 扫这个码</b>
          <p class="sub">10 分钟内有效，只能用一次。iPhone：扫码在 Safari 打开 → 分享 → 添加到主屏幕；从主屏幕打开后若要求配对，在 App 里再扫一次（再出一个新码）。Android：用 Chrome 打开，按提示安装。</p>
          <p><button class="btn dv-copy">复制配对链接</button> <button class="btn ghost dv-void">作废此链接</button> <span class="sub">发到自己另一台电脑或手机，在那边的浏览器打开。关掉这个面板链接仍有效；发错了点「作废」，再出新链接旧的也自动作废</span></p>
          <p class="sub dv-cd"></p></div></div>`
        : `<button class="btn primary dv-new" ${s.state === "online" ? "" : "disabled"}>配对新设备</button>`}
      <h3>已配对的设备 <span class="sub dv-n-count">${devs.length}</span></h3>
      <div class="dv-list">${listHtml}</div>
      <p class="sub">设备和这台 Mac 之间端到端加密，中继（Cloudflare）只转发密文。设备能看在线 agent、打开经 <code>hub run</code> 启动的终端打字和按键——等于远程用这台 Mac，丢了手机就在这里撤销。</p>
      ${awHtml ? `<p class="sub">${awHtml}</p>` : ""}
      <p class="sub dv-pv">${pvHtml}</p>
      <p class="sub">通知：在设备上点顶栏的「通知」开启（iPhone 要先添加到主屏幕、从主屏幕打开）。什么时候推看在线面板的「推到手机」开关（关着 = 离开电脑才补推）。</p>`;
  dvCountdown(box);
}
function dvCountdown(box) {
  if (!DV.pair) return;
  const left = Math.max(0, Math.round(DV.pair.exp - Date.now() / 1000));
  const cd = box.querySelector(".dv-cd"); if (cd) cd.textContent = left ? `还剩 ${Math.floor(left / 60)} 分 ${left % 60} 秒` : "已过期，再点一次配对";
  if (!left) { DV.pair = null; setTimeout(() => dvRender(true), 1500); }      // 稍等一下再读：服务端已清掉这条，不会又被恢复显示
}
function dvOpen() {
  dvClose();
  const m = document.createElement("div");
  m.className = "rc-mask";
  m.innerHTML = `<div class="rc dv" role="dialog" aria-label="远程设备"><div class="rc-h"><b style="font-size:16px">远程设备</b><span class="spacer"></span>
    <button class="btn ghost dv-x">关闭</button></div><div class="dv-body">读取中…</div></div>`;
  document.body.appendChild(m);
  m.addEventListener("click", async ev => {
    if (ev.target === m || ev.target.closest(".dv-x")) return dvClose();
    try {
      if (ev.target.closest(".dv-new")) { DV.pair = await api("/api/relay/pair", {}); return dvRender(); }
      if (ev.target.closest(".dv-void") && DV.pair) {
        await api("/api/relay/revoke", { d: DV.pair.d }); DV.pair = null; toast("配对链接已作废"); return dvRender();
      }
      if (ev.target.closest(".dv-copy")) {
        try { await navigator.clipboard.writeText(DV.pair.url); toast("已复制配对链接（10 分钟内有效、只能用一次）"); }
        catch { prompt("复制这个链接：", DV.pair.url); }
        return;
      }
      const pt = ev.target.closest(".dv-pt");
      if (pt) {
        pt.disabled = true; pt.textContent = "发送中…";
        try {
          const r = await api("/api/relay/push-test", { d: pt.dataset.d }), x = (r.results || [])[0];
          toast(!r.ok ? "中继没有回应" : x && x.status >= 200 && x.status < 300 ? "推送服务已收下，看看设备上有没有弹出来"
            : `没发出去：${x ? (x.status || "") + " " + (x.detail || "") : "没结果"}`);
        } finally { pt.disabled = false; pt.textContent = "测试通知"; }
        return;
      }
      const nm = ev.target.closest(".dv-nm");
      if (nm) {
        const v = prompt(`给这台设备起个名字（留空 = 用回「${nm.dataset.own || "原来的名字"}」）：`, nm.dataset.n);
        if (v === null) return;
        await api("/api/relay/rename", { d: nm.dataset.d, name: v }); toast("已改名"); return dvRender(false);
      }
      const rv = ev.target.closest(".dv-rv");
      if (rv && confirm("撤销这台设备？它会立刻断开，要用得重新配对。")) { await api("/api/relay/revoke", { d: rv.dataset.d }); toast("已撤销"); return dvRender(); }
      if (ev.target.closest(".dv-pvc") && confirm("清空远程预览缓存？下次远程看大图、PDF、视频时会重新生成。")) {
        const r = await api("/api/relay/preview-clear", {}); toast(`已清空 ${r.removed} 个预览`); return dvRender(false);
      }
      const tg = ev.target.closest(".dv-tg");
      if (tg) { await api("/api/relay/enable", { on: tg.textContent.includes("打开") }); setTimeout(dvRender, 800); }
    } catch (e) { toast(e.message); }
  });
  m.addEventListener("change", async ev => {
    const c = ev.target.closest(".dv-aw"); if (!c) return;
    try { await api("/api/relay/awake", { on: c.checked }); toast(c.checked ? "接电源时合盖不睡：开" : "接电源时合盖不睡：关，照系统设定"); }
    catch (e) { toast("没改成：" + e.message); c.checked = !c.checked; }
  });
  m.addEventListener("keydown", ev => { if (ev.key === "Escape") dvClose(); });
  dvRender();
  DV.timer = setInterval(() => dvRender(false), 2000);
}
function dvClose() {
  clearInterval(DV.timer); DV.timer = null; DV.pair = null;
  document.querySelectorAll(".dv").forEach(x => x.closest(".rc-mask").remove());
}
