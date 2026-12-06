// 测试用：Python 封的信封交给浏览器那套实现（relay/public/e2e.js，用 Node 的 WebCrypto 跑）解开，再反过来封几条给 Python 解。
// 输入（stdin）：{key, items:[{aad, env}]}（十六进制）；输出：{opened:[明文十六进制], sealed:[{aad, pt, env}]}
import { makeBox, pack, unpack } from "../relay/app/e2e.js";
const hex = b => Buffer.from(b).toString("hex"), unhex = s => new Uint8Array(Buffer.from(s, "hex"));
let raw = ""; for await (const c of process.stdin) raw += c;
const req = JSON.parse(raw), box = await makeBox(unhex(req.key));
const opened = [];
for (const it of req.items) opened.push(hex(await box.open(it.aad, unhex(it.env))));
const sealed = [];
for (const [aad, pt] of [["d2m:dev1", pack({ t: "hello", n: 1 }, new Uint8Array([0, 1, 2, 255]))],
                         ["d2m:dev1", new Uint8Array(0)], ["d2m:dev1", new Uint8Array(70000).fill(7)]]) {
  sealed.push({ aad, pt: hex(pt), env: hex(await box.seal(aad, pt)) });
}
const [h, body] = unpack(pack({ t: "x", 中: "文" }, new Uint8Array([9])));
process.stdout.write(JSON.stringify({ opened, sealed, roundtrip: [h, hex(body)] }));
