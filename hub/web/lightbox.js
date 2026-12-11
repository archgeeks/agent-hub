"use strict";
/* 全屏看图、看视频：盖在当前页上，不开新标签页（手机主屏幕 App 里一开新页就回不来，2026-12-11 用户）。
   关：右上角 ✕、Esc、返回键 / 返回手势、点空白处。多个时 ← → 或左右滑（视频只用按钮，免得和进度条打架）。
   list = [{ url, video, thumb, name }]；i = 先看第几个。 */
let LB = null;
function lightbox(list, i) {
  if (LB || !list.length) return;
  const v = document.createElement("div"), back = document.activeElement;
  v.className = "lb"; v.setAttribute("role", "dialog"); v.setAttribute("aria-modal", "true");
  v.innerHTML = `<div class="lb-top"><span class="lb-n"></span><button class="lb-x" aria-label="关闭">✕</button></div><div class="lb-box"></div>
    ${list.length > 1 ? '<button class="lb-a l" aria-label="上一个">‹</button><button class="lb-a r" aria-label="下一个">›</button>' : ""}`;
  document.body.appendChild(v);
  const box = v.querySelector(".lb-box");
  const show = k => {
    i = (k + list.length) % list.length;
    const m = list[i];
    v.setAttribute("aria-label", m.name);
    v.querySelector(".lb-n").textContent = m.name + (list.length > 1 ? `  ${i + 1} / ${list.length}` : "");
    box.querySelectorAll("video").forEach(x => x.pause());
    if (m.video) {
      box.innerHTML = REMOTE ? `<div class="rvid" data-u="${esc(m.url)}"></div>` : `<video class="vvideo" src="${esc(m.url)}" poster="${esc(m.thumb || "")}" controls autoplay playsinline></video>`;
      if (REMOTE) remoteVideo(box.firstElementChild);
    } else {                                          // 先铺缩略图，原图到了再换，手机上不干等黑屏
      box.innerHTML = `<img alt="${esc(m.name)}" src="${esc(m.thumb || m.url)}">`;
      const img = box.firstElementChild, big = new Image();
      big.onload = () => { if (img.isConnected) img.src = m.url; };
      big.onerror = () => { if (img.isConnected) toast("原图没取到，先看缩略图"); };
      big.src = m.url;
    }
  };
  const gone = () => {
    if (!LB) return;
    LB = null;
    box.querySelectorAll("video").forEach(x => { x.pause(); x.removeAttribute("src"); x.load(); });
    v.remove();
    document.removeEventListener("keydown", key, true); removeEventListener("popstate", gone); removeEventListener("hashchange", gone);
    if (back && back.isConnected) back.focus({ preventScroll: true });
  };
  const close = () => history.back();                 // 走返回 → popstate → gone：✕ 和返回手势是同一条路，历史里不留多余的一步
  const key = e => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === "ArrowLeft" && list.length > 1) { e.preventDefault(); show(i - 1); }
    else if (e.key === "ArrowRight" && list.length > 1) { e.preventDefault(); show(i + 1); }
    else if (e.key === "Tab") {                       // 焦点留在查看器里
      const f = [...v.querySelectorAll("button, video")], a = f.indexOf(document.activeElement);
      e.preventDefault(); f[(a + (e.shiftKey ? -1 : 1) + f.length) % f.length].focus();
    }
  };
  v.addEventListener("click", e => {
    if (e.target.closest(".lb-x")) return close();
    const a = e.target.closest(".lb-a");
    if (a) return show(i + (a.classList.contains("r") ? 1 : -1));
    if (e.target === box) close();
  });
  let x0 = null, y0 = 0;
  box.addEventListener("touchstart", e => { x0 = e.touches.length === 1 && e.target.tagName === "IMG" ? e.touches[0].clientX : null; y0 = e.touches[0].clientY; }, { passive: true });
  box.addEventListener("touchend", e => {
    if (x0 === null || list.length < 2 || (window.visualViewport && visualViewport.scale > 1.05)) return;      // 双指放大后拖动是看细节，不翻页
    const dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0;
    if (Math.abs(dx) > 50 && Math.abs(dx) > 1.5 * Math.abs(dy)) show(i + (dx < 0 ? 1 : -1));
  }, { passive: true });
  LB = { close };
  history.pushState({ lb: 1 }, "", location.hash || "#/");
  addEventListener("popstate", gone); addEventListener("hashchange", gone); document.addEventListener("keydown", key, true);
  show(i);
  v.querySelector(".lb-x").focus({ preventScroll: true });
}
