"""远程整链路测试（本机）：wrangler dev 跑真实中继 + 进程内真实的 Mac 端 Relay + Python 按设备协议扮演手机页面，
手机一侧经故障注入代理（faultproxy.mjs）连中继。只用假数据目录，不碰真实中台。

    python3 hub/tests/chain/chain.py            # 跑全部场景
    python3 hub/tests/chain/chain.py s12        # 只跑 S12

需要：node、npx（wrangler@4 首次会下载）。端口：中继 18787、手机代理 18790（控制口 18791）、Mac 代理 18792（控制口 18793）；可用 CHAIN_PORT 改起点。
"""
import hashlib
import json
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
HUB = HERE.parent.parent
TMP = Path(tempfile.mkdtemp(prefix="hub-chain-"))
os.environ["HUB_HOME"] = str(TMP / "home")
os.environ["HUB_USER_HOME"] = str(TMP / "user")
sys.path.insert(0, str(HUB / "lib"))
from hubcore import e2e, relay, relay_build, thumbs, wsclient  # noqa: E402
from hubcore.htmlshot import _CDP, _free_port  # noqa: E402

BASE = int(os.environ.get("CHAIN_PORT", "18787"))
P_RELAY, P_PROXY, P_CTL, P_MPROXY, P_MCTL = BASE, BASE + 3, BASE + 4, BASE + 5, BASE + 6
PW = "链路测试密码123"
procs = []


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def wait_port(port, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return True
        except OSError:
            time.sleep(0.3)
    return False


def ctl(op, port=None):
    with urllib.request.urlopen(f"http://127.0.0.1:{port or P_CTL}/{op}", timeout=5) as r:
        return json.loads(r.read())


def start_infra():
    token = "chain-" + uuid.uuid4().hex
    th = hashlib.sha256(token.encode()).hexdigest()
    env = {**os.environ, "WRANGLER_SEND_METRICS": "false", "CI": "1"}
    relay_build.build(TMP / "dist")                # 远程网页打包到临时目录（不动 relay/dist）；没配 https 中继 → 安全策略只许同源
    wl = open(TMP / "wrangler.log", "w")
    procs.append(subprocess.Popen(
        ["npx", "-y", "wrangler@4", "dev", "-c", str(HERE / "wrangler.chain.toml"), "--ip", "127.0.0.1", "--port", str(P_RELAY),
         "--assets", str(TMP / "dist"),
         "--var", f"MAC_TOKEN_HASH:{th}", "--persist-to", str(TMP / "wrangler-state")],
        cwd=HERE, env=env, stdout=wl, stderr=subprocess.STDOUT, start_new_session=True))
    procs.append(subprocess.Popen(["node", str(HERE / "faultproxy.mjs"), str(P_PROXY), str(P_RELAY), str(P_CTL)],
                                  stdout=open(TMP / "proxy.log", "w"), stderr=subprocess.STDOUT, start_new_session=True))
    procs.append(subprocess.Popen(["node", str(HERE / "faultproxy.mjs"), str(P_MPROXY), str(P_RELAY), str(P_MCTL)],
                                  stdout=open(TMP / "mproxy.log", "w"), stderr=subprocess.STDOUT, start_new_session=True))
    if not wait_port(P_RELAY, 120):
        raise SystemExit("wrangler dev 没起来，见 " + str(TMP / "wrangler.log"))
    wait_port(P_CTL, 10)
    wait_port(P_MCTL, 10)
    end = time.time() + 60                       # 等 Worker 真正能处理请求
    while time.time() < end:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{P_RELAY}/push/key", timeout=3).read()
            break
        except Exception:
            time.sleep(0.5)
    return token


def stop_infra():
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except Exception:
            pass


class FakeLive:
    entries, runs = [], {}

    def send(self, *a, **k):
        return {"ok": True}

    def mark_seen(self, pid):
        pass


class Mac:
    """真实的 Relay（Mac 端），接口换成假的：/api/* 回 {"ok": true, "p": 路径}。"""

    def __init__(self, token):
        relay._save(relay.CFG, {"url": f"http://127.0.0.1:{P_MPROXY}", "mac_token": token, "enabled": True})
        relay._save(relay.DEVS, {})
        relay.set_password(PW)
        self.R = relay.Relay(FakeLive(), api=lambda m, p, b: (200, "application/json", json.dumps({"ok": True, "p": p}).encode()))
        self.R.start()
        end = time.time() + 20
        while self.R.state != "online" and time.time() < end:
            time.sleep(0.1)
        assert self.R.state == "online", f"Mac 没连上中继：{self.R.err}"

    def log_lines(self):
        p = Path(os.environ["HUB_HOME"]) / "logs" / "remote.log"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


class Page:
    """一个手机页面的一条连接（照 remote.js 的协议）：收到 mac-online 就 hello；X 模式 rehello 也重新 hello。"""

    def __init__(self, dev, port=None, page_id=None, auto=True, reader=True):
        self.dev, self.auto, self.page_id = dev, auto, page_id
        q = f"d={dev.d}&k={dev.tok}" + (f"&p={page_id}" if page_id else "")
        self.ws = wsclient.WS(f"ws://127.0.0.1:{port or P_PROXY}/ws/dev?{q}")
        self.sn = self.dn = None
        self.seq = self.in_seq = 0
        self.rid = self.resent = 0
        self.ctl, self.notices, self.msgs = [], [], queue.Queue()
        self.ready = threading.Event()
        self.closed = None
        if reader:
            threading.Thread(target=self._reader, daemon=True).start()

    def _raw(self, mode, env):
        self.ws.send(b"\x00\x02{}" + mode + env)

    def hello(self):
        self.dn, self.sn, self.seq, self.in_seq = uuid.uuid4().hex, None, 0, 0
        self.ready.clear()
        self._raw(b"S", self.dev.ks.seal(b"d2m:" + self.dev.d.encode(), e2e.pack({"t": "hello", "dn": self.dn, **({"p": self.page_id} if self.page_id else {})})))

    def send(self, head, body=b""):
        self.seq += 1
        self._raw(b"S", self.dev.ks.seal(b"d2m:" + self.dev.d.encode(), e2e.pack({**head, "sn": self.sn, "seq": self.seq}, body)))

    def http(self, path, timeout=5):
        """发一个隧道 GET，等完整响应。返回状态码；超时返回 None。"""
        self.rid += 1
        rid, sent_on = self.rid, self.sn
        self.send({"t": "http", "id": rid, "m": "GET", "p": path, "h": {}})
        end = time.time() + timeout
        while time.time() < end:
            if self.ready.is_set() and self.sn != sent_on:       # 同 remote.js：rehello 后重新握手，没回的 GET 在新会话里重发
                sent_on = self.sn
                self.resent += 1
                self.send({"t": "http", "id": rid, "m": "GET", "p": path, "h": {}})
            try:
                h, _ = self.msgs.get(timeout=0.1)
            except queue.Empty:
                continue
            if h.get("t") == "http" and h.get("id") == rid and h.get("end"):
                return h.get("s")
        return None

    def _reader(self):
        try:
            while True:
                op, data = self.ws.recv()
                if op != 2:
                    continue
                head, payload = relay.parse(data)
                if head.get("ctl"):
                    self.ctl.append(head["ctl"])
                    if head["ctl"] == "mac-online" and self.auto:
                        self.hello()
                    continue
                if not payload:
                    continue
                mode, body = payload[:1], payload[1:]
                if mode == b"X":
                    x = json.loads(body)
                    self.notices.append(x)
                    if x.get("t") == "rehello" and self.auto:
                        self.hello()
                    continue
                if mode != b"S":
                    continue
                try:
                    h, b = e2e.unpack(self.dev.ks.open(b"m2d:" + self.dev.d.encode(), body))
                except e2e.BadMessage:
                    continue
                if h.get("dn") != self.dn or not h.get("seq", 0) > self.in_seq:
                    continue
                self.in_seq = h["seq"]
                if h.get("t") == "hello":
                    self.sn = h["sn"]
                    self.ready.set()
                    continue
                self.msgs.put((h, b))
        except Exception as e:
            self.closed = f"{type(e).__name__}: {e}"

    def close(self):
        self.ws.close()


class Device:
    """一台配对过、登录过的设备（持有会话钥匙）。"""

    def __init__(self, mac):
        d, tok, s, salt = mac.R.pair()["url"].split("#pair=")[1].split(".")
        self.d, self.tok = d, tok
        time.sleep(0.3)                              # 等中继登记好待配对记录
        p = Page(self, port=P_RELAY, auto=False, reader=False)      # 登录直连中继，不经代理
        box = e2e.Box(relay.kpw(e2e.unb64u(s), relay.pw_derive(PW, e2e.unb64u(salt))))
        got = queue.Queue()

        def login_reader():
            try:
                while True:
                    op, data = p.ws.recv()
                    head, payload = relay.parse(data)
                    if payload[:1] == b"P":
                        h, _ = e2e.unpack(box.open(b"m2d:" + d.encode(), payload[1:]))
                        got.put(h["ks"])
                        return
            except Exception:
                pass
        threading.Thread(target=login_reader, daemon=True).start()
        time.sleep(0.2)
        p._raw(b"P", box.seal(b"d2m:" + d.encode(), e2e.pack({"t": "login", "dn": "L", "name": "链路测试"})))
        self.ks = e2e.Box(e2e.unb64u(got.get(timeout=10)))
        p.close()
        time.sleep(0.5)


def wait(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


# ---------------- 场景 ----------------
def s12(mac, pid="new"):
    """S12：旧连接半开（静默断流、不关），页面同时建新连接；之后中继才判定旧连接关闭。新连接上的会话必须还能用。
    pid=None 模拟没带页面编号的旧页面（只靠中继「还有别的连接就不发 dev-offline」）。"""
    dev = Device(mac)
    pid = uuid.uuid4().hex[:12] if pid == "new" else pid
    a = Page(dev, page_id=pid)
    assert a.ready.wait(10), "连接 A 没握上手"
    assert a.http("/api/ping") == 200, "连接 A 请求不通"
    log("A 正常；冻住 A（半开）", ctl("freeze"))
    b = Page(dev, page_id=pid)                  # 同一页面重连（remote.js 的 reconnect：旧连接关不掉，直接建新的）
    assert b.ready.wait(10), "连接 B 没握上手"
    ok1 = b.http("/api/ping")
    log("B 握手后请求：", ok1)
    log("中继判定 A 关闭", ctl("kill-frozen"))
    time.sleep(2)
    ok2 = b.http("/api/ping", timeout=8)
    drops = [x for x in mac.log_lines() if " drop d=" + dev.d in x]
    rehello = [n for n in b.notices if n.get("t") == "rehello"]
    log(f"A 关闭后 B 请求：{ok2}；Mac 丢弃 {len(drops)} 条；B 收到 rehello {len(rehello)} 次、重发 {b.resent} 次；B 收到中继控制帧 {b.ctl}")
    ok3 = None
    if ok2 != 200 and rehello:
        ok3 = b.http("/api/ping", timeout=8) if wait(lambda: b.ready.is_set(), 5) else None
        log("rehello 重新握手后 B 请求：", ok3)
    b.close()
    passed = ok1 == 200 and ok2 == 200
    return passed, {"B握手后": ok1, "A关闭后": ok2, "Mac丢弃": len(drops), "rehello": len(rehello), "重发": b.resent, "重握后": ok3}


def s12m(mac):
    """S12m：Mac 的旧连接半开；Mac 重连上来以后中继才判定旧连接关闭。手机不能收到假的 mac-offline，会话照常可用。"""
    dev = Device(mac)
    a = Page(dev, page_id=uuid.uuid4().hex[:12])
    assert a.ready.wait(10), "没握上手"
    assert a.http("/api/ping") == 200, "请求不通"
    sn0 = a.sn
    log("冻住 Mac 的连接（半开）", ctl("freeze", P_MCTL))
    since = time.time()
    try:
        mac.R.ws.sock.shutdown(socket.SHUT_RDWR)      # 让 Mac 这边认定断了、去重连（中继那边被冻住，什么也看不到）
    except OSError:
        pass
    assert wait(lambda: mac.R.state == "online" and (mac.R.since or 0) > since, 30), "Mac 没重连上"
    assert wait(lambda: a.ready.is_set() and a.sn and a.sn != sn0, 10), "Mac 重连后页面没重新握手"
    n = len(a.ctl)
    log("Mac 已重连；中继判定旧 Mac 连接关闭", ctl("kill-frozen", P_MCTL))
    time.sleep(2)
    after = a.ctl[n:]
    ok = a.http("/api/ping", timeout=8)
    log(f"之后页面收到中继控制帧 {after}；请求：{ok}")
    a.close()
    return ok == 200 and "mac-offline" not in after, {"之后控制帧": after, "请求": ok}


class Browser:
    """无头 Chrome 扮演手机（手机尺寸），经手机代理打开远程网页。"""

    def __init__(self):
        ch = thumbs.chrome()
        assert ch, "没有无头浏览器"
        port = _free_port()
        self.proc = subprocess.Popen([ch, "--headless", f"--remote-debugging-port={port}", f"--user-data-dir={TMP / 'chrome'}",
                                      "--no-first-run", "--disable-extensions", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        page = None
        for _ in range(150):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1) as r:
                    page = next((x for x in json.load(r) if x.get("type") == "page"), None)
                if page:
                    break
            except OSError:
                pass
            time.sleep(0.1)
        self.cdp = _CDP(wsclient.WS(page["webSocketDebuggerUrl"], timeout=10))
        self.cdp.call("Page.enable")
        self.cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})

    def js(self, expr, timeout=30):
        r = self.cdp.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, timeout=timeout)
        return (r.get("result") or {}).get("value")

    def until(self, expr, timeout):
        return wait(lambda: self.js(expr), timeout)

    def shot(self, path):
        import base64
        r = self.cdp.call("Page.captureScreenshot", {"format": "png"})
        Path(path).write_bytes(base64.b64decode(r["data"]))

    def close(self):
        self.proc.terminate()


def web(mac):
    """真实 remote.js：配对、登录；S12（旧连接半开 → 页面探测重连 → 中继判定旧连接关闭）；Mac 丢会话 → rehello 自愈；诊断面板。"""
    url = mac.R.pair()["url"].split("#pair=")[1]
    time.sleep(0.3)
    b = Browser()
    info = {}
    try:
        b.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{P_PROXY}/#pair={url}"})
        assert b.until("!!document.querySelector('#gpass')", 30), "没出现密码框"
        b.js(f"document.querySelector('#gpass').value = {json.dumps(PW)}; document.querySelector('#gpw').requestSubmit(); 1")
        st = "(document.querySelector('#rstat')||{}).textContent||''"
        assert b.until(f"({st}).includes('在线')", 40), "登录后没显示在线：" + str(b.js(st))
        ping = "fetch('/api/ping').then(r => r.status).catch(e => 'ERR ' + e)"
        info["登录后"] = b.js(ping)
        # S12：冻住当前连接（半开），页面「网络变了」探测 → 3 秒没回 pong → 重连（同一页面编号）
        ctl("freeze")
        b.js("dispatchEvent(new Event('online')); 1")
        time.sleep(5)
        assert b.until(f"({st}).includes('在线')", 20), "探测重连后没回到在线"
        ctl("kill-frozen")
        time.sleep(2)
        info["S12 旧连接判定关闭后"] = b.js(ping)
        # rehello：Mac 这边把这台设备的会话丢掉（相当于 Mac 重启 / 被挤掉），页面下一次请求应自愈
        d = url.split(".")[0]
        mac.R._drop_sessions(d)
        t = time.time()
        info["Mac 丢会话后"] = b.js(ping, timeout=40)
        info["自愈耗时秒"] = round(time.time() - t, 2)
        info["rehello 日志"] = sum(1 for x in mac.log_lines() if "rehello" in x and d in x)
        time.sleep(2.5)                                 # 诊断 2 秒落盘一次
        info["诊断事件"] = b.js("(() => { const e = JSON.parse(localStorage.getItem('hub.diag') || '[]'); const c = {}; for (const x of e) c[x.k] = (c[x.k] || 0) + 1; return c; })()")
        info["诊断里有路径"] = b.js("(localStorage.getItem('hub.diag') || '').includes('/api/')")
        b.js("document.querySelector('#rmore').click(); 1")
        time.sleep(0.3)
        b.js("document.querySelector('#rmenu button[data-a=diag]').click(); 1")
        time.sleep(0.5)
        info["面板"] = (b.js("(document.querySelector('#rdiag .rdiag')||{}).innerText||''") or "")[:300]
        out = Path(os.environ.get("CHAIN_SHOTS", TMP)) / "diag-panel.png"
        b.shot(out)
        info["截图"] = str(out)
    finally:
        b.close()
    ok = (info.get("登录后") == 200 and info.get("S12 旧连接判定关闭后") == 200 and info.get("Mac 丢会话后") == 200
          and info.get("rehello 日志", 0) >= 1 and not info.get("诊断里有路径") and "断线" in info.get("面板", ""))
    return ok, info


SCENARIOS = {"s12": s12, "s12old": lambda mac: s12(mac, None), "s12m": s12m, "web": web}


def main():
    want = sys.argv[1:] or list(SCENARIOS)
    token = start_infra()
    results = {}
    try:
        mac = Mac(token)
        for name in want:
            log(f"== {name} ==")
            try:
                ok, info = SCENARIOS[name](mac)
            except AssertionError as e:
                ok, info = False, {"error": str(e)}
            results[name] = (ok, info)
            log(name, "通过" if ok else "不通过", json.dumps(info, ensure_ascii=False))
    finally:
        stop_infra()
    print(json.dumps({k: {"pass": v[0], **v[1]} for k, v in results.items()}, ensure_ascii=False, indent=1))
    if all(v[0] for v in results.values()):
        shutil.rmtree(TMP, ignore_errors=True)
    else:
        print("留着现场：", TMP)
    sys.exit(0 if all(v[0] for v in results.values()) else 1)


if __name__ == "__main__":
    main()
