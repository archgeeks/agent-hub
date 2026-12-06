/* 网页推送加密核对（test_hub.py 调用）：
   1. 用 RFC 8291 第 5 节的例子（固定钥匙和 salt）加密，必须和 RFC 给的正文逐字节一致；
   2. 随机钥匙加密，再按 RFC 收方算法解开；
   3. VAPID 签名能用公钥验过，aud / sub / exp 对。
   输出一行 JSON。 */
import { encrypt, vapidAuth, newVapid, pubJwk, b64u, unb64u, cat, okEndpoint } from "../relay/src/webpush.js";

const S = crypto.subtle, te = new TextEncoder(), td = new TextDecoder();
const out = {};

// 1. RFC 8291 例子
const asPub = unb64u("BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8");
const asPriv = await S.importKey("jwk", pubJwk(asPub, "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), { name: "ECDH", namedCurve: "P-256" }, false, ["deriveBits"]);
const body = await encrypt("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
  "BTBZMqHH6r4Tts7J_aSIgg", te.encode("When I grow up, I want to be a watermelon"),
  { salt: unb64u("DGv6ra1nlYgDCS1FRnbzlw"), asPub, asPriv });
out.rfc = b64u(body) === "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN";

// 2. 收方解密（RFC 8291 第 3 节，收方一侧）
async function hkdf(salt, ikm, info, n) {
  const k = await S.importKey("raw", ikm, "HKDF", false, ["deriveBits"]);
  return new Uint8Array(await S.deriveBits({ name: "HKDF", hash: "SHA-256", salt, info }, k, n * 8));
}
export async function decrypt(body, uaKeys, uaPub, auth) {
  const salt = body.slice(0, 16), idlen = body[20], asP = body.slice(21, 21 + idlen), ct = body.slice(21 + idlen);
  const asKey = await S.importKey("raw", asP, { name: "ECDH", namedCurve: "P-256" }, false, []);
  const ecdh = new Uint8Array(await S.deriveBits({ name: "ECDH", public: asKey }, uaKeys.privateKey, 256));
  const ikm = await hkdf(auth, ecdh, cat(te.encode("WebPush: info\0"), uaPub, asP), 32);
  const cek = await hkdf(salt, ikm, te.encode("Content-Encoding: aes128gcm\0"), 16);
  const nonce = await hkdf(salt, ikm, te.encode("Content-Encoding: nonce\0"), 12);
  const k = await S.importKey("raw", cek, "AES-GCM", false, ["decrypt"]);
  const pt = new Uint8Array(await S.decrypt({ name: "AES-GCM", iv: nonce }, k, ct));
  if (pt[pt.length - 1] !== 2) throw new Error("padding");
  return pt.slice(0, -1);
}
const ua = await S.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
const uaPub = new Uint8Array(await S.exportKey("raw", ua.publicKey)), auth = crypto.getRandomValues(new Uint8Array(16));
const msg = crypto.getRandomValues(new Uint8Array(900));
const back = await decrypt(await encrypt(b64u(uaPub), b64u(auth), msg), ua, uaPub, auth);
out.roundtrip = back.length === msg.length && back.every((b, i) => b === msg[i]);

// 3. VAPID
const v = await newVapid();
const h = await vapidAuth("https://web.push.apple.com/QGuQyavXutnMHi?x=1", v, "https://hub.example.com");
const m = h.match(/^vapid t=([\w-]+)\.([\w-]+)\.([\w-]+), k=([\w-]+)$/);
const pk = await S.importKey("raw", unb64u(m[4]), { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
const claims = JSON.parse(td.decode(unb64u(m[2])));
out.vapid = await S.verify({ name: "ECDSA", hash: "SHA-256" }, pk, unb64u(m[3]), te.encode(m[1] + "." + m[2]))
  && claims.aud === "https://web.push.apple.com" && claims.sub === "https://hub.example.com"
  && claims.exp > Date.now() / 1000 && claims.exp < Date.now() / 1000 + 86400 && m[4] === v.pub;
out.hosts = okEndpoint("https://fcm.googleapis.com/fcm/send/x") && okEndpoint("https://web.push.apple.com/x")
  && okEndpoint("https://wns2-sg2p.notify.windows.com/w/?token=x") && !okEndpoint("https://evil.com/x")
  && !okEndpoint("http://127.0.0.1:9/x") && okEndpoint("http://127.0.0.1:9/x", true) && !okEndpoint("https://fcm.googleapis.com.evil.com/x");
console.log(JSON.stringify(out));
