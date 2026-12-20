// 故障注入代理（整链路测试用，只用 Node 标准库）：把 TCP 原样转给目标，另开一个本机 HTTP 控制口注入故障。
//   node faultproxy.mjs <监听端口> <目标端口> <控制端口>
// 控制口（POST 或 GET 都行）：
//   /freeze        把「此刻已有」的连接静默断流：两头都不再转发、也不关（模拟睡眠、基站切换的半开连接）；之后的新连接照常
//   /kill-frozen   把冻住的连接直接断开（相当于中继终于判定它死了）
//   /reset         断开所有连接
//   /rate?kbps=N&up=M&upall=K   upall = 所有连接的上行合起来不超过 K
//                    下行（目标 → 客户端）、上行限速；0 / 不写 = 不限
//   /delay?ms=N    单向加延迟（往返 = 2N）；0 = 不加
//   /stats         当前连接数、冻住数
import net from "node:net";
import http from "node:http";

const [listen, target, ctl] = process.argv.slice(2).map(Number);
if (!listen || !target || !ctl) { console.error("用法：node faultproxy.mjs <监听端口> <目标端口> <控制端口>"); process.exit(2); }

const conns = new Set();
let kbps = 0, upk = 0, upall = 0, freeAll = 0, delay = 0;

function pipe(from, to, c, down) {
  let chain = Promise.resolve();
  from.on("data", buf => {
    if (c.frozen) return;                         // 静默吞掉：不转发、不关
    const due = Date.now() + delay;               // 整体平移：连着来的几块不重复等
    chain = chain.then(async () => {
      const w = due - Date.now(); if (w > 0) await new Promise(r => setTimeout(r, w));
      const lim = down ? kbps : upk;              // 按「线路什么时候空出来」算，不逐包 setTimeout：包小的时候 1 毫秒的粒度会把快网拖慢
      let until = 0;
      if (lim) { const k = down ? "fd" : "fu"; until = c[k] = Math.max(c[k] || 0, Date.now() - 5) + buf.length * 8 / lim; }
      if (!down && upall) { freeAll = Math.max(freeAll, Date.now() - 5) + buf.length * 8 / upall; until = Math.max(until, freeAll); }      // 单条、合计两个上限同时起作用，取慢的；分开各等一遍会把合计压低三成
      const g = until - Date.now(); if (g >= 1) await new Promise(r => setTimeout(r, g));
      if (!c.frozen && !to.destroyed) to.write(buf);
    });
  });
}

net.createServer(client => {
  const up = net.connect(target, "127.0.0.1");
  const c = { client, up, frozen: false };
  conns.add(c);
  client.setNoDelay(true); up.setNoDelay(true);
  pipe(client, up, c, false);
  pipe(up, client, c, true);
  const end = () => { if (!conns.has(c)) return; conns.delete(c); client.destroy(); up.destroy(); };
  for (const s of [client, up]) { s.on("close", () => { if (!c.frozen) end(); }); s.on("error", () => {}); }
}).listen(listen, "127.0.0.1");

http.createServer((req, res) => {
  const u = new URL(req.url, "http://x");
  let n = 0;
  if (u.pathname === "/freeze") for (const c of conns) { if (!c.frozen) { c.frozen = true; n++; } }
  else if (u.pathname === "/kill-frozen") for (const c of [...conns]) { if (c.frozen) { conns.delete(c); c.client.destroy(); c.up.destroy(); n++; } }
  else if (u.pathname === "/reset") for (const c of [...conns]) { conns.delete(c); c.client.destroy(); c.up.destroy(); n++; }
  else if (u.pathname === "/rate") { kbps = Number(u.searchParams.get("kbps")) || 0; upk = Number(u.searchParams.get("up")) || 0; upall = Number(u.searchParams.get("upall")) || 0; }
  else if (u.pathname === "/delay") delay = Number(u.searchParams.get("ms")) || 0;
  else if (u.pathname !== "/stats") { res.writeHead(404); return res.end(); }
  res.writeHead(200, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ n, conns: conns.size, frozen: [...conns].filter(c => c.frozen).length, kbps, delay }));
}).listen(ctl, "127.0.0.1", () => console.log(`faultproxy ${listen} -> ${target}, ctl ${ctl}`));
