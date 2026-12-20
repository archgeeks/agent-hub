/* Agent Hub ｜ 数智中台 · 远程中继。
   中继看到的只有：谁连上了（Mac / 哪台设备）、往哪转。消息内容是端到端密文（Mac 和设备之间的密钥中继拿不到）。
   帧：头长度 2 字节 | 头 JSON | 正文（密文）。头里只有 to / from / ctl。
   设备记录只存「通行码哈希」：配对时 Mac 发来 {d, th, exp}；设备第一次连上即转为已配对。
   网页推送：设备把推送订阅（推送服务地址 + 它的公钥）交给中继存着；Mac 发来已加密的通知，中继再按 Web Push 标准
   套一层加密发给推送服务（webpush.js）。中继解不开里面那层。 */
import { DurableObject } from "cloudflare:workers";
import * as WP from "./webpush.js";

const te = new TextEncoder(), td = new TextDecoder();
const MAC_STALE = 45e3;           // Mac 这么久没有任何动静就当失联
function frame(head, payload) {
  const h = te.encode(JSON.stringify(head)), p = payload ? new Uint8Array(payload) : new Uint8Array(0);
  const out = new Uint8Array(2 + h.length + p.length);
  out[0] = h.length >> 8; out[1] = h.length & 255; out.set(h, 2); out.set(p, 2 + h.length);
  return out;
}
function parse(buf) {
  const u = new Uint8Array(buf), n = (u[0] << 8) | u[1];
  return [JSON.parse(td.decode(u.subarray(2, 2 + n))), u.subarray(2 + n)];
}
async function sha256hex(s) {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", te.encode(s)));
  return [...d].map(b => b.toString(16).padStart(2, "0")).join("");
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === "/ws/mac" || url.pathname === "/ws/mac-lane" || url.pathname === "/ws/dev" || url.pathname === "/push/key") {
      const r = new Request(req);                         // 连到的 Cloudflare 节点：给诊断用（只是机场代码）
      r.headers.set("X-Hub-Colo", String(req.cf?.colo || "").slice(0, 8));
      return env.HUB.get(env.HUB.idFromName("main")).fetch(r);
    }
    return env.ASSETS.fetch(req);
  },
};

export class Hub extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));     // 心跳不唤醒
  }

  async fetch(req) {
    const url = new URL(req.url), colo = req.headers.get("X-Hub-Colo") || undefined;
    if (url.pathname === "/push/key") {           // 推送服务要的「发送方公钥」：公开的，谁拿到都只能用来订阅
      return new Response(JSON.stringify({ key: (await this.vapid()).pub }), { headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
    }
    if (req.headers.get("Upgrade") !== "websocket") return new Response("需要 WebSocket", { status: 426 });
    if (url.pathname === "/ws/mac" || url.pathname === "/ws/mac-lane") {
      const tok = (req.headers.get("Authorization") || "").replace(/^Bearer\s+/, "");
      if (!tok || !this.env.MAC_TOKEN_HASH || (await sha256hex(tok)) !== this.env.MAC_TOKEN_HASH) return new Response("forbidden", { status: 403 });
      if (url.pathname === "/ws/mac-lane") {        // Mac 下载大文件时另开的几条连接：只往设备转密文，不算「Mac 在线」，也不收设备的话
        if (this.open("lane").length >= 12) return new Response("too many", { status: 429 });
        const [client, server] = Object.values(new WebSocketPair());
        this.ctx.acceptWebSocket(server, ["lane"]);
        server.serializeAttachment({ role: "lane", id: crypto.randomUUID(), at: Date.now() });
        return new Response(null, { status: 101, webSocket: client });
      }
      await this.ctx.storage.delete("macLeft");
      for (const ws of this.ctx.getWebSockets("mac")) { try { ws.close(4000, "replaced"); } catch {} }
      const [client, server] = Object.values(new WebSocketPair());
      this.ctx.acceptWebSocket(server, ["mac"]);
      server.serializeAttachment({ role: "mac", id: crypto.randomUUID(), at: Date.now() });
      server.send(frame({ ctl: "hello", colo, online: this.onlineDevs(), devices: await this.devices(), push: await this.pushDevs() }));
      this.toDevs({ ctl: "mac-online" });
      return new Response(null, { status: 101, webSocket: client });
    }
    if (url.pathname === "/ws/dev") {
      const d = url.searchParams.get("d") || "", k = url.searchParams.get("k") || "";
      if (!/^[0-9a-f]{16}$/.test(d) || !k) return new Response("forbidden", { status: 403 });
      const rec = await this.ctx.storage.get("dev:" + d);
      if (!rec || (await sha256hex(k)) !== rec.th) return new Response("forbidden", { status: 403 });
      if (rec.state === "pending") {
        if (Date.now() > rec.exp) { await this.ctx.storage.delete("dev:" + d); return new Response("配对码过期", { status: 403 }); }
        rec.state = "paired"; rec.paired = Date.now();
      }
      rec.seen = Date.now();
      await this.ctx.storage.put("dev:" + d, rec);
      // 页面编号（p）：同一页面重连时旧连接常常半开着关不掉，这里主动关掉它，免得它十几分钟后才被判定关闭
      const p = /^[\w-]{6,40}$/.test(url.searchParams.get("p") || "") ? url.searchParams.get("p") : null;
      if (p) for (const w of this.ctx.getWebSockets("dev:" + d)) { if ((w.deserializeAttachment() || {}).p === p) { try { w.close(4000, "replaced"); } catch {} } }
      const [client, server] = Object.values(new WebSocketPair());
      this.ctx.acceptWebSocket(server, ["dev:" + d]);
      server.serializeAttachment({ role: "dev", d, p, id: crypto.randomUUID(), at: Date.now() });
      const mac = await this.liveMac();
      server.send(frame(mac ? { ctl: "mac-online", colo } : { ctl: "mac-offline", colo, since: await this.ctx.storage.get("macLeft") }));
      if (mac) { try { mac.send(frame({ ctl: "dev-online", d })); } catch {} }
      return new Response(null, { status: 101, webSocket: client });
    }
    return new Response("not found", { status: 404 });
  }

  /* 连接身份：每条连接带 id 和连上时间。旧连接 close() 之后、真正关掉之前仍会出现在 getWebSockets 里，
     所以「当前的 Mac」取最新的一条开着的；上下线通知只在这一方（这台设备）已经没有别的开着的连接时才发。 */
  open(tag, except) {
    return this.ctx.getWebSockets(tag).filter(w => w.readyState === 1 && (!except || (w.deserializeAttachment() || {}).id !== except));
  }
  mac() {
    let best = null, at = -1;
    for (const w of this.open("mac")) { const a = w.deserializeAttachment() || {}; if ((a.at || 0) > at) { best = w; at = a.at || 0; } }
    return best;
  }
  /* Mac 睡着、换网时，它的连接常常半开着：中继以为它还在，设备发来的请求没人接。Mac 每 15 秒（旧版 25 秒）一次心跳，
     由自动回复处理、不唤醒这里，但能查到最后一次的时间；设备连上、发消息时顺便看一眼，太久没动静就关掉它、告诉设备。
     不用定时器，没人用的时候不额外唤醒。 */
  macSeen(w) {
    const t = this.ctx.getWebSocketAutoResponseTimestamp(w);            // 第一次心跳之前是 null → 用连上的时间
    return Math.max(t ? t.getTime() : 0, (w.deserializeAttachment() || {}).at || 0, this.macRx || 0);
  }
  async liveMac() {
    const w = this.mac(); if (!w) return null;
    const seen = this.macSeen(w); if (Date.now() - seen < MAC_STALE) return w;
    try { w.close(4001, "stale"); } catch {}
    await this.macGone(seen);
    return null;
  }
  async macGone(since) {                       // 记下离开的时间（休眠会丢内存，所以存着）；重复的通知不改时间
    const left = await this.ctx.storage.get("macLeft") || since;
    await this.ctx.storage.put("macLeft", left);
    if (!this.mac()) this.toDevs({ ctl: "mac-offline", since: left });       // 存的时候新连接可能已经上来了
  }
  onlineDevs() {
    return [...new Set(this.open().map(w => w.deserializeAttachment()).filter(a => a && a.role === "dev").map(a => a.d))];
  }
  toDevs(head) {
    for (const ws of this.open()) {
      const a = ws.deserializeAttachment();
      if (a && a.role === "dev") { try { ws.send(frame(head)); } catch {} }
    }
  }
  async vapid() {
    if (!this._vapid) {
      this._vapid = await this.ctx.storage.get("vapid");
      if (!this._vapid) { this._vapid = await WP.newVapid(); await this.ctx.storage.put("vapid", this._vapid); }
    }
    return this._vapid;
  }
  async pushDevs() { return [...(await this.ctx.storage.list({ prefix: "push:" })).keys()].map(k => k.slice(5)); }
  async pushDevsToMac() { const m = this.mac(); if (m) { try { m.send(frame({ ctl: "push-devs", push: await this.pushDevs() })); } catch {} } }
  async pushSend(head) {
    const vapid = await this.vapid(), dev = this.env.PUSH_DEV === "1";
    const msgs = (Array.isArray(head.msgs) ? head.msgs : []).slice(0, 20);
    const results = await Promise.all(msgs.map(async m => {
      const d = String(m.d || ""), sub = await this.ctx.storage.get("push:" + d);
      if (!sub) return { d, status: 0, detail: "没开通知" };
      if (!WP.okEndpoint(sub.endpoint, dev)) return { d, status: 0, detail: "推送地址不对" };
      try {
        const r = await WP.send(sub, new TextEncoder().encode(String(m.data || "")), vapid, { ttl: Math.min(86400, Number(head.ttl) || 14400),
          urgency: ["very-low", "low", "normal", "high"].includes(head.urgency) ? head.urgency : "normal", topic: m.topic, vsub: head.sub });
        if (r.status === 404 || r.status === 410) await this.ctx.storage.delete("push:" + d);     // 订阅失效（设备关了通知、换了浏览器）
        return { d, ...r };
      } catch (e) { return { d, status: -1, detail: String(e && e.message || e).slice(0, 160) }; }
    }));
    const m = this.mac();
    if (m) { try { m.send(frame({ ctl: "push-result", id: head.id || null, results })); } catch {} }
    if (results.some(r => r.status === 404 || r.status === 410)) await this.pushDevsToMac();
  }
  async devices() {
    const m = await this.ctx.storage.list({ prefix: "dev:" });
    return [...m.values()].map(r => ({ d: r.d, state: r.state, paired: r.paired || null, seen: r.seen || null }));
  }

  async webSocketMessage(ws, msg) {
    if (typeof msg === "string") return;
    const a = ws.deserializeAttachment() || {};
    let head, payload;
    try { [head, payload] = parse(msg); } catch { return; }
    if (a.role === "lane") {
      if (head.to) for (const w of this.ctx.getWebSockets("dev:" + head.to)) { try { w.send(frame({ from: "mac" }, payload)); } catch {} }
      return;
    }
    if (a.role === "mac") {
      this.macRx = Date.now();                  // 正发大块内容时心跳会排队：有消息来就算在
      if (head.ctl === "pair-offer") {
        if (!/^[0-9a-f]{16}$/.test(head.d || "") || !/^[0-9a-f]{64}$/.test(head.th || "")) return;
        const exp = Math.min(Number(head.exp) || 0, Date.now() + 15 * 60e3);
        await this.ctx.storage.put("dev:" + head.d, { d: head.d, th: head.th, state: "pending", exp, created: Date.now() });
        return ws.send(frame({ ctl: "pair-ready", d: head.d }));
      }
      if (head.ctl === "revoke") {
        await this.ctx.storage.delete("dev:" + head.d);
        await this.ctx.storage.delete("push:" + head.d);
        for (const w of this.ctx.getWebSockets("dev:" + head.d)) { try { w.close(4003, "revoked"); } catch {} }
        return ws.send(frame({ ctl: "devices", devices: await this.devices() }));
      }
      if (head.ctl === "push") return this.pushSend(head);
      if (head.ctl === "devices") return ws.send(frame({ ctl: "devices", devices: await this.devices(), online: this.onlineDevs() }));
      if (head.to) {
        for (const w of this.ctx.getWebSockets("dev:" + head.to)) { try { w.send(frame({ from: "mac" }, payload)); } catch {} }
      }
      return;
    }
    if (a.role === "dev") {
      if (head.ctl === "push-sub") {                // 设备开 / 关通知：存它的推送订阅（只存地址和它的公钥）
        const s = head.sub;
        if (s && typeof s.endpoint === "string" && s.endpoint.length < 1024 && WP.okEndpoint(s.endpoint, this.env.PUSH_DEV === "1")
            && /^[\w-]{80,100}$/.test(s.p256dh || "") && /^[\w-]{16,32}$/.test(s.auth || "")) {
          await this.ctx.storage.put("push:" + a.d, { endpoint: s.endpoint, p256dh: s.p256dh, auth: s.auth, at: Date.now() });
          ws.send(frame({ ctl: "push-ok", on: true }));
        } else if (s === null) {
          await this.ctx.storage.delete("push:" + a.d);
          ws.send(frame({ ctl: "push-ok", on: false }));
        } else return ws.send(frame({ ctl: "push-ok", on: false, error: "推送地址不认识" }));
        return this.pushDevsToMac();
      }
      const mac = await this.liveMac();
      if (!mac) { try { ws.send(frame({ ctl: "mac-offline", since: await this.ctx.storage.get("macLeft") })); } catch {} return; }
      try { mac.send(frame({ from: a.d }, payload)); } catch {}
    }
  }

  async webSocketClose(ws, code, reason) {
    const a = ws.deserializeAttachment() || {};
    try { ws.close(code, reason); } catch {}
    if (a.role === "mac" && !this.open("mac", a.id).length) await this.macGone(Date.now());
    if (a.role === "dev" && !this.open("dev:" + a.d, a.id).length) {      // 这台设备还有别的连接（重连上来的新连接）就不算下线
      const m = this.mac();
      if (m) { try { m.send(frame({ ctl: "dev-offline", d: a.d })); } catch {} }
    }
  }

  async webSocketError(ws) { return this.webSocketClose(ws, 1011, "error"); }
}
