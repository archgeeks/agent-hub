/* 网页推送（Web Push）：中继替 Mac 把一条「已经端到端加密过的」通知发给设备的推送服务（苹果 / Google / 微软）。
   - 外层加密按 RFC 8291（aes128gcm）：推送服务也看不到内容；里面装的仍是 Mac 用这台设备的推送钥匙加密的密文，
     中继和推送服务都解不开，只有设备上的 Service Worker 解得开。
   - 发送凭据按 RFC 8292（VAPID，ES256）：钥匙对由中继第一次用时自己生成，存在 Durable Object 里。
   只依赖 WebCrypto：Worker 和 Node（测试）都能跑。 */
const te = new TextEncoder();
const S = () => globalThis.crypto.subtle;

export function b64u(bytes) {
  let s = ""; for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
export function unb64u(s) {
  s = String(s).replace(/-/g, "+").replace(/_/g, "/"); s += "=".repeat((4 - s.length % 4) % 4);
  const bin = atob(s), out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}
export function cat(...parts) {
  const n = parts.reduce((a, p) => a + p.length, 0), out = new Uint8Array(n);
  let o = 0; for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}
async function hkdf(salt, ikm, info, bytes) {
  const k = await S().importKey("raw", ikm, "HKDF", false, ["deriveBits"]);
  return new Uint8Array(await S().deriveBits({ name: "HKDF", hash: "SHA-256", salt, info }, k, bytes * 8));
}
/* 未压缩的 P-256 公钥（65 字节）→ JWK（带 d 就是私钥） */
export function pubJwk(raw, d) {
  const j = { kty: "EC", crv: "P-256", x: b64u(raw.slice(1, 33)), y: b64u(raw.slice(33, 65)), ext: true };
  if (d) j.d = d;
  return j;
}

/* RFC 8291：把 plaintext 加密成推送正文。salt、发送方钥匙对只在测试里传（对 RFC 附录的例子） */
export async function encrypt(p256dh, auth, plaintext, { salt, asPub, asPriv } = {}) {
  const ua = unb64u(p256dh), authSecret = unb64u(auth);
  if (ua.length !== 65 || ua[0] !== 4 || authSecret.length < 16) throw new Error("bad subscription keys");
  salt = salt || globalThis.crypto.getRandomValues(new Uint8Array(16));
  let priv = asPriv, pub = asPub;
  if (!priv) {
    const kp = await S().generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
    priv = kp.privateKey; pub = new Uint8Array(await S().exportKey("raw", kp.publicKey));
  }
  const uaKey = await S().importKey("raw", ua, { name: "ECDH", namedCurve: "P-256" }, false, []);
  const ecdh = new Uint8Array(await S().deriveBits({ name: "ECDH", public: uaKey }, priv, 256));
  const ikm = await hkdf(authSecret, ecdh, cat(te.encode("WebPush: info\0"), ua, pub), 32);
  const cek = await hkdf(salt, ikm, te.encode("Content-Encoding: aes128gcm\0"), 16);
  const nonce = await hkdf(salt, ikm, te.encode("Content-Encoding: nonce\0"), 12);
  const key = await S().importKey("raw", cek, "AES-GCM", false, ["encrypt"]);
  const ct = new Uint8Array(await S().encrypt({ name: "AES-GCM", iv: nonce }, key, cat(plaintext, new Uint8Array([2]))));
  const head = new Uint8Array(21); head.set(salt); new DataView(head.buffer).setUint32(16, 4096); head[20] = 65;
  return cat(head, pub, ct);
}

/* VAPID：Authorization 头。aud = 推送服务的源，12 小时有效 */
export async function vapidAuth(endpoint, vapid, sub) {
  const aud = new URL(endpoint).origin, exp = Math.floor(Date.now() / 1000) + 12 * 3600;
  const enc = o => b64u(te.encode(JSON.stringify(o)));
  const unsigned = `${enc({ typ: "JWT", alg: "ES256" })}.${enc({ aud, exp, sub })}`;
  const key = await S().importKey("jwk", vapid.jwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["sign"]);
  const sig = new Uint8Array(await S().sign({ name: "ECDSA", hash: "SHA-256" }, key, te.encode(unsigned)));
  return `vapid t=${unsigned}.${b64u(sig)}, k=${vapid.pub}`;
}

export async function newVapid() {
  const kp = await S().generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
  const jwk = await S().exportKey("jwk", kp.privateKey);
  return { jwk: { kty: jwk.kty, crv: jwk.crv, x: jwk.x, y: jwk.y, d: jwk.d }, pub: b64u(new Uint8Array(await S().exportKey("raw", kp.publicKey))) };
}

/* 只往这几家推送服务发（设备报来的地址不对就不存）；开发时可放行本机 */
const HOSTS = /(^|\.)(fcm\.googleapis\.com|push\.apple\.com|notify\.windows\.com|push\.services\.mozilla\.com)$/;
export function okEndpoint(endpoint, dev) {
  try {
    const u = new URL(endpoint);
    if (u.protocol === "https:" && HOSTS.test(u.hostname)) return true;
    return !!dev && u.protocol === "http:" && u.hostname === "127.0.0.1";
  } catch { return false; }
}

/* 发一条：返回推送服务的状态码（201 收下；404 / 410 = 订阅失效，调用方删掉） */
export async function send(sub, data, vapid, { ttl = 14400, urgency = "normal", topic, vsub } = {}) {
  const body = await encrypt(sub.p256dh, sub.auth, data);
  const headers = { "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", TTL: String(ttl),
    Urgency: urgency, Authorization: await vapidAuth(sub.endpoint, vapid, vsub || "mailto:admin@example.com") };
  if (topic && /^[A-Za-z0-9_-]{1,32}$/.test(topic)) headers.Topic = topic;
  const r = await fetch(sub.endpoint, { method: "POST", headers, body });
  let detail = "";
  if (r.status >= 400) { try { detail = (await r.text()).slice(0, 160); } catch {} }
  return { status: r.status, detail };
}
