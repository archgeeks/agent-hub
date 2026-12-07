"use strict";
/* 外观：跟随系统 / 白天 / 夜晚（2026-12-06 用户要：白天用演示视频里那套亮色，夜晚是现在的暗色）。
   在 <head> 里同步加载，页面画出来之前就把 <html data-theme="light|dark"> 定好，不会先闪一下另一种颜色。
   选择存在本设备（localStorage hub.theme），各设备各自记。 */
(() => {
  const KEY = "hub.theme", MODES = ["auto", "light", "dark"];
  const NAME = { auto: "跟随系统", light: "白天", dark: "夜晚" };
  const ICON = {
    auto: '<svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="10" cy="10" r="6.5"/><path d="M10 3.5a6.5 6.5 0 0 1 0 13z" fill="currentColor"/></svg>',
    light: '<svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="10" cy="10" r="3.6"/><path d="M10 1.8v2.2M10 16v2.2M1.8 10h2.2M16 10h2.2M4.2 4.2l1.6 1.6M14.2 14.2l1.6 1.6M4.2 15.8l1.6-1.6M14.2 5.8l1.6-1.6"/></svg>',
    dark: '<svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><path d="M16.5 12.4A7 7 0 0 1 7.6 3.5a7 7 0 1 0 8.9 8.9z"/></svg>',
  };
  const mq = matchMedia("(prefers-color-scheme: dark)");
  const get = () => { const m = localStorage.getItem(KEY); return MODES.includes(m) ? m : "auto"; };
  const resolved = m => m === "auto" ? (mq.matches ? "dark" : "light") : m;
  function apply() {
    const m = get(), r = resolved(m);
    document.documentElement.dataset.theme = r;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = r === "dark" ? "#171716" : "#f6f5f2";
    const b = document.getElementById("themeBtn");
    if (b) {
      const next = MODES[(MODES.indexOf(m) + 1) % MODES.length];
      b.innerHTML = ICON[m];
      b.title = `外观：${NAME[m]}${m === "auto" ? `（现在是${NAME[r]}）` : ""}，点一下换成「${NAME[next]}」`;
      b.setAttribute("aria-label", b.title);
    }
  }
  function set(m) { localStorage.setItem(KEY, m); apply(); }
  mq.addEventListener ? mq.addEventListener("change", apply) : mq.addListener(apply);
  addEventListener("storage", e => { if (e.key === KEY) apply(); });     // 同一设备别的标签页改了，跟着变
  apply();
  document.addEventListener("DOMContentLoaded", () => {
    apply();
    const b = document.getElementById("themeBtn"); if (!b) return;
    b.addEventListener("click", () => {
      const m = MODES[(MODES.indexOf(get()) + 1) % MODES.length];
      set(m);
      if (window.toast) window.toast(`外观：${NAME[m]}${m === "auto" ? `（现在是${NAME[resolved(m)]}）` : ""}`);
    });
  });
  window.hubTheme = { get, set };
})();
