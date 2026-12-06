/* 端到端加密（设备 ↔ Mac），与 lib/hubcore/e2e.py 同一格式：AES-256-CTR + HMAC-SHA256，先加密后认证。
   中继只见密文。浏览器和 Node（测试）都能用：只依赖 globalThis.crypto.subtle。 */
const te = new TextEncoder(), td = new TextDecoder();
const VERSION = 1;

export function b64u(bytes) {
  let s = ""; for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
export function unb64u(s) {
  s = s.replace(/-/g, "+").replace(/_/g, "/"); s += "=".repeat((4 - s.length % 4) % 4);
  const bin = atob(s), out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}
function cat(...parts) {
  const n = parts.reduce((a, p) => a + p.length, 0), out = new Uint8Array(n);
  let o = 0; for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}

/* 由 32 字节主密钥推出加密、认证两把钥匙，导入成「不可导出」的 CryptoKey：存进 IndexedDB 后脚本也读不出原始字节 */
export async function deriveKeys(keyBytes) {
  const S = globalThis.crypto.subtle;
  const root = await S.importKey("raw", keyBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const ek = new Uint8Array(await S.sign("HMAC", root, te.encode("hub-e2e enc")));
  const mk = new Uint8Array(await S.sign("HMAC", root, te.encode("hub-e2e mac")));
  const aes = await S.importKey("raw", ek, { name: "AES-CTR" }, false, ["encrypt", "decrypt"]);
  const mac = await S.importKey("raw", mk, { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
  ek.fill(0); mk.fill(0);
  return { aes, mac };
}
export async function makeBox(keyBytes) { return boxFromKeys(await deriveKeys(keyBytes)); }

/* 应用锁：登录钥匙 = HMAC(半把钥匙 S, "hub-pw:" + PBKDF2(密码, 盐, 310000))，和 relay.py 的 kpw 一致。密码不出设备 */
export async function pwKey(sBytes, password, salt) {
  const S = globalThis.crypto.subtle;
  const base = await S.importKey("raw", te.encode(password), "PBKDF2", false, ["deriveBits"]);
  const p = new Uint8Array(await S.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt, iterations: 310000 }, base, 256));
  const k = await S.importKey("raw", sBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await S.sign("HMAC", k, cat(te.encode("hub-pw:"), p)));
}

export function boxFromKeys({ aes, mac }) {
  const S = globalThis.crypto.subtle;
  const tagInput = (aad, iv, ct) => cat(new Uint8Array([VERSION, aad.length >> 8, aad.length & 255]), aad, iv, ct);
  return {
    async seal(aadStr, pt) {
      const aad = te.encode(aadStr), iv = new Uint8Array(16);
      globalThis.crypto.getRandomValues(iv.subarray(0, 8));
      const ct = pt.length ? new Uint8Array(await S.encrypt({ name: "AES-CTR", counter: iv, length: 64 }, aes, pt)) : new Uint8Array(0);
      const tag = new Uint8Array(await S.sign("HMAC", mac, tagInput(aad, iv, ct)));
      return cat(new Uint8Array([VERSION]), iv, ct, tag);
    },
    async open(aadStr, env) {
      if (env.length < 49 || env[0] !== VERSION) throw new Error("格式不对");
      const aad = te.encode(aadStr), iv = env.slice(1, 17), ct = env.slice(17, env.length - 32), tag = env.slice(env.length - 32);
      if (iv.slice(8).some(b => b)) throw new Error("格式不对");
      if (!await S.verify("HMAC", mac, tag, tagInput(aad, iv, ct))) throw new Error("认证失败");
      return ct.length ? new Uint8Array(await S.decrypt({ name: "AES-CTR", counter: iv, length: 64 }, aes, ct)) : new Uint8Array(0);
    },
  };
}

export function pack(head, body = new Uint8Array(0)) {
  const h = te.encode(JSON.stringify(head)), n = h.length;
  return cat(new Uint8Array([n >>> 24, (n >>> 16) & 255, (n >>> 8) & 255, n & 255]), h, body);
}
export function unpack(pt) {
  if (pt.length < 4) throw new Error("太短");
  const n = ((pt[0] << 24) | (pt[1] << 16) | (pt[2] << 8) | pt[3]) >>> 0;
  if (n > pt.length - 4) throw new Error("头长度不对");
  return [JSON.parse(td.decode(pt.slice(4, 4 + n))), pt.slice(4 + n)];
}
