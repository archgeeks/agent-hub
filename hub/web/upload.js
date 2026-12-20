"use strict";
/* 输入框上传（2026-12-07 用户定）：网页终端（含回看）、项目里开新会话、随手问，三处共用。
   - 点「+」二选一：从这台设备上传（手机上是相册 / 文件）、从 Mac 上选已有的文件（files.js，2026-12-20）；也可以把文件拖到输入区、直接粘贴截图；
   - 经 hubSend（xfer.js：几块同时传、断线续传、传完校验）传到这个项目的 input/<日期>/（如 input/20261207），同名不覆盖；
   - 传完在输入框里写一句「我上传了文件到 input/20261207/：a.png、b.pdf」，不替你发送——agent 收到后自己去那个文件夹看。
   远程（手机、别的电脑）一样：请求经 Service Worker 走加密通道。 */
(() => {
  const day = () => { const d = new Date(); return `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, "0")}${String(d.getDate()).padStart(2, "0")}`; };
  const size = n => n >= 1 << 20 ? (n / (1 << 20)).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
  const say = m => (window.toast ? window.toast(m) : alert(m));
  const h = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const PLUS = '<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M10 4v12M4 10h12"/></svg>';
  const FILE = '<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M5 2.5h6.5L15.5 6.5v11h-10.5z"/><path d="M11.5 2.5v4h4"/></svg>';
  const UP = '<svg viewBox="0 0 20 20" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13V4M6.2 7.6 10 3.8l3.8 3.8M4 16.5h12"/></svg>';
  const MAC = '<svg viewBox="0 0 20 20" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><path d="M2.5 5.500A1.5 1.5 0 0 1 4 4h3.600l1.8 2H16a1.5 1.5 0 0 1 1.5 1.500v7A1.5 1.5 0 0 1 16 16H4a1.5 1.5 0 0 1-1.5-1.500z"/></svg>';
  const usable = pid => !!pid && (pid === "quick" || !String(pid).startsWith("bucket:"));

  /* 挂到一个输入区上。
     host：放「+」和进度条的那一行（flex），ta：输入框，zone：能把文件拖进来的区域（默认 host），
     pid()：项目编号（没有 / 不是项目就不给传），cwd()：agent 的工作目录（和项目根不同时写绝对路径） */
  function attach({ host, ta, zone, pid, cwd }) {
    zone = zone || host;
    const plus = document.createElement("button");
    plus.type = "button"; plus.className = "upl-plus"; plus.innerHTML = PLUS;
    const tray = document.createElement("div"); tray.className = "upl-tray"; tray.hidden = true;
    host.classList.add("upl-host");
    host.prepend(plus); host.prepend(tray);
    const refresh = () => {
      const ok = usable(pid());
      plus.title = ok ? "上传文件，或从 Mac 上选已有的文件" : "从 Mac 上选已有的文件（这个会话不在项目里，不能上传）";
      plus.setAttribute("aria-label", plus.title);
    };
    refresh();
    const pickEl = document.createElement("input");
    pickEl.type = "file"; pickEl.multiple = true; pickEl.hidden = true;
    host.appendChild(pickEl);
    // 「+」= 小菜单。会话不在项目里时不能上传，但仍可以从 Mac 上选别的项目的文件
    const put = line => {
      ta.value = ta.value.trim() ? ta.value.replace(/\s*$/, "\n") + line : line;
      ta.dispatchEvent(new Event("input", { bubbles: true }));       // 让输入框长高、存草稿
      ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
    };
    let menu = null;
    const shut = e => { if (menu && !(e && (menu.contains(e.target) || plus.contains(e.target)))) { menu.remove(); menu = null; plus.setAttribute("aria-expanded", "false"); document.removeEventListener("pointerdown", shut, true); document.removeEventListener("keydown", esc_, true); } };
    const esc_ = e => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); shut(); plus.focus(); } };
    plus.setAttribute("aria-haspopup", "menu");
    plus.onclick = e => {
      e.preventDefault(); refresh();
      if (menu) return shut();
      const far = !!window.HUB_REMOTE, ok = usable(pid());
      menu = document.createElement("div"); menu.className = "upl-menu"; menu.setAttribute("role", "menu");
      menu.innerHTML = `<button role="menuitem" data-a="up"${ok ? "" : " disabled"}>${UP}<span><b>${far ? "从这台设备上传" : "上传文件"}</b><i>${ok ? `放进 input/${day()}/，也可以直接拖进来、粘贴截图` : "这个会话不在项目里，传不了"}</i></span></button>
        <button role="menuitem" data-a="mac">${MAC}<span><b>${far ? "从 Mac 上选" : "从项目里选"}</b><i>看缩略图找文件，放进对话${far ? "或下载过来" : ""}</i></span></button>`;
      host.appendChild(menu); menu.style.left = Math.max(0, Math.min(plus.offsetLeft, host.clientWidth - menu.offsetWidth)) + "px";      // 对齐「+」，窄屏不出界
      plus.setAttribute("aria-expanded", "true");
      document.addEventListener("pointerdown", shut, true); document.addEventListener("keydown", esc_, true);
      menu.onclick = ev => {
        const b = ev.target.closest("button"); if (!b) return;
        ev.preventDefault(); shut();
        if (b.dataset.a === "up") return pickEl.click();
        window.hubFiles.open({ pid: pid(), onPick: rs => put(window.hubFiles.say(rs, { pid: pid(), cwd: cwd && cwd() })) });
      };
      menu.querySelector("button:not(:disabled)").focus({ preventScroll: true });
    };
    pickEl.onchange = () => { const fs = [...pickEl.files]; pickEl.value = ""; send(fs); };

    // 拖进来：只认文件；进出子元素会连发 enter / leave，用计数
    let depth = 0;
    const isFiles = e => e.dataTransfer && [...(e.dataTransfer.types || [])].includes("Files");
    zone.addEventListener("dragenter", e => { if (!isFiles(e)) return; e.preventDefault(); if (depth++ === 0) { refresh(); zone.classList.add("upl-drag"); zone.dataset.uplHint = usable(pid()) ? `松手上传到 input/${day()}/` : "这个会话不在项目里，传不了文件"; } });
    zone.addEventListener("dragover", e => { if (isFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = usable(pid()) ? "copy" : "none"; } });
    zone.addEventListener("dragleave", e => { if (isFiles(e) && --depth <= 0) { depth = 0; zone.classList.remove("upl-drag"); } });
    zone.addEventListener("drop", e => {
      if (!isFiles(e)) return;
      e.preventDefault(); depth = 0; zone.classList.remove("upl-drag");
      send([...e.dataTransfer.files]);
    });
    // 粘贴截图（剪贴板里有文件时才接管；普通文字照常粘贴）
    ta.addEventListener("paste", e => {
      const fs = [...((e.clipboardData && e.clipboardData.files) || [])];
      if (!fs.length) return;
      e.preventDefault();
      const t = new Date(), stamp = `${String(t.getHours()).padStart(2, "0")}${String(t.getMinutes()).padStart(2, "0")}${String(t.getSeconds()).padStart(2, "0")}`;
      send(fs.map((f, i) => /^image\.\w+$/i.test(f.name) ? new File([f], `截图-${stamp}${fs.length > 1 ? "-" + (i + 1) : ""}${f.name.slice(5)}`, { type: f.type }) : f));
    });

    let busy = 0, fadeT = 0;
    function chip(f) {
      const c = document.createElement("div"); c.className = "upl-chip";
      const img = /^image\//.test(f.type) && f.size < 30 * 1024 * 1024 ? URL.createObjectURL(f) : "";
      c.innerHTML = `${img ? `<img src="${img}" alt="">` : `<i class="upl-ic">${FILE}</i>`}<span class="upl-n" title="${h(f.name)}">${h(f.name)}</span><span class="upl-s">${size(f.size)}</span><b class="upl-p"><i></i></b>`;
      if (img) {                       // 浏览器显示不了的图（如 HEIC）换成文件图标
        const el = c.querySelector("img");
        el.onload = () => URL.revokeObjectURL(img);
        el.onerror = () => { URL.revokeObjectURL(img); el.outerHTML = `<i class="upl-ic">${FILE}</i>`; };
      }
      clearTimeout(fadeT); tray.classList.remove("upl-fade"); tray.hidden = false; tray.appendChild(c);
      return {
        set: (p, x) => {
          c.querySelector(".upl-p i").style.width = Math.round(p * 100) + "%";
          c.querySelector(".upl-s").textContent = x && x.wait ? "等网络…" : x && x.phase === "check" ? "校验中" : p > 0 && p < 1 ? Math.floor(p * 100) + "%" : size(f.size);
        },
        gone: () => { c.remove(); if (!tray.children.length) tray.hidden = true; },
        ok: () => { c.classList.add("ok"); c.querySelector(".upl-s").textContent = "已传"; },
        bad: m => { c.classList.add("bad"); c.querySelector(".upl-s").textContent = m; c.title = m; c.onclick = () => { c.remove(); if (!tray.children.length) tray.hidden = true; }; },
      };
    }
    async function send(files) {
      if (!files.length) return;
      refresh();
      if (!usable(pid())) return say("这个会话不在项目里，传不了文件（只能传到正式项目或随手问）");
      const d = day(), id = pid(); let root = "";
      busy++; host.classList.add("upl-busy");
      const uis = files.map(chip);
      const done = (await Promise.all(files.map(async (f, i) => {
        try {
          const r = await window.hubSend(f, { pid: id, day: d, on: x => uis[i].set(f.size ? x.got / f.size : 1, x) }).done;
          uis[i].ok(); root = r.root || root; return r.rel.split("/").pop();
        } catch (e) { if (e.status === -1) uis[i].gone(); else uis[i].bad(e.message || "没传上"); }
      }))).filter(Boolean);
      busy--; if (!busy) host.classList.remove("upl-busy");
      if (done.length) {
        const rel = `input/${d}/`, c = cwd && cwd();
        const dir = c && root && c.replace(/\/+$/, "") !== root.replace(/\/+$/, "") ? `${root.replace(/\/+$/, "")}/${rel}` : rel;
        const line = `我上传了文件到 ${dir}：${done.join("、")}`;
        put(line);
      }
      if (!tray.querySelector(".bad") && !busy) fadeT = setTimeout(() => { tray.classList.add("upl-fade"); fadeT = setTimeout(() => { tray.innerHTML = ""; tray.hidden = true; tray.classList.remove("upl-fade"); }, 400); }, 2500);
    }
    return { refresh, send };
  }
  window.hubUpload = { attach };
})();
