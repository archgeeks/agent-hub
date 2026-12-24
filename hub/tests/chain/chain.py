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
from hubcore import bigup as hbig, e2e, files as hfiles, relay, relay_build, thumbs, wsclient  # noqa: E402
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
    delay, lose, texts = 0, False, []           # 测试用：回执晚多少秒、丢回执（执行了但回执没到）、收到过的文字

    def send(self, pid, keys=None, text=None, **k):
        if text is not None:
            self.texts.append(text)
        time.sleep(self.delay)
        return {"ok": True}

    def mark_seen(self, pid):
        pass

    def run_of(self, pid):
        return self.runs.get(pid)


class FakeHub:
    """假的中台接口：两个编造的项目、一个在线 agent；测试里改 names / title 就相当于 Mac 上有了新内容。"""
    def __init__(self):
        self.names, self.title, self.status, self.hits, self.slow = {"p1": "示例项目甲", "p2": "示例项目乙"}, "会话标题一", "状态一", [], 0
        self.item = None
        self.portal, self.sent = {"installed": False}, 0      # 传送门状态；"fail" = 取不到
        self.posts, self.post_delay, self.t0 = 0, 0, time.time()
        self.fs = {}                          # 文件管理器：项目编号 → 文件夹
        self.up_root, self.old_up, self.up_log = None, False, []        # 大文件直传：收到哪个文件夹；old_up = 装成没有直传接口的旧 Mac

    def __call__(self, m, p, b):
        path = p.split("?")[0]
        self.hits.append((m, path))
        if path.startswith("/api/upload") and self.up_root:
            return self.upload(path, p, b)
        if m == "POST":
            self.posts += 1
            time.sleep(self.post_delay)
        if path.startswith("/api/project/") and self.slow:
            time.sleep(self.slow)
        if path.startswith("/api/fs/") and self.fs:
            from urllib.parse import parse_qs, unquote, urlparse
            c, j = hfiles.api(lambda fn: [(k, self.names[k], r) for k, r in self.fs.items()], unquote(path), {k: v[0] for k, v in parse_qs(urlparse(p).query).items()}, self.fs.get)
            return (c, "image/jpeg", j) if isinstance(j, bytes) else (c, "application/json", json.dumps(j, ensure_ascii=False).encode())
        j = {"ok": True, "p": p}
        if path == "/api/overview":
            j = {"projects": [{"id": k, "name": n, "kind": "project", "root": "/示例/" + k, "total": 1, "sessions": {"claude": 1}, "exists": True, "thumbs": [],
                               "latest": "最近在做的事", "last_active": "2026-01-02T03:04:05Z", "items": {"delivered": 0}} for k, n in self.names.items()],
                 "totals": {"claude": 2}, "last_scan": {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "stats": {"n": len(self.hits)}},
                 "summaries": {"done": 0, "auto": False, "last": None}}
        elif path == "/api/live":
            j = {"now": time.time(), "settings": {}, "phone_ready": True, "usage": {}, "agents": [
                {"pid": 501, "agent": "codex", "state": "working", "title": self.title, "project": "示例项目甲", "project_id": "p1", "cwd": "/示例/p1", "key": "codex:k1",
                 "remote": True, "since": self.t0 - 60, "last_reply": None, "ttl_min": 60, "jumpable": False}]}
        elif path.startswith("/api/project/"):
            pid = path.split("/")[-1]
            if pid not in self.names and pid != "quick":
                return 404, "application/json", '{"error": "没有这个项目"}'.encode()
            j = {"project": {"id": pid, "name": self.names.get(pid, "随手问"), "kind": "project", "root": "/示例/" + pid}, "sessions": [], "items": [], "recent": [],
                 "status": "## 当前状态\n" + self.status, "summaries_on": False, "exists": True}
        elif path in ("/api/recent", "/api/search"):
            j = []
        elif path.startswith("/api/item/"):
            j = {"item": self.item, "project": {"id": "p1", "name": self.names["p1"]}, "notes": [], "history": []}
        elif path == "/api/portal":
            if self.portal == "fail":
                return 502, "application/json", b'{"error": "x"}'
            j = self.portal
        elif path == "/api/portal/send-item":
            from hubcore import portal as hportal
            self.sent += 1
            j = {"ok": True, "held": hportal.held(self.portal["status"], 2), "window_open": self.portal["status"]["window_open"]}
        return 200, "application/json", json.dumps(j, ensure_ascii=False).encode()


    def upload(self, path, p, b):
        """真的 bigup / create.upload，只是项目根换成临时文件夹（同 server.py 的 _bigup、_upload）。"""
        from urllib.parse import parse_qs, urlparse
        from hubcore import create
        q = {k: v[0] for k, v in parse_qs(urlparse(p).query).items()}
        ok = lambda j, s=200: (s, "application/json", json.dumps(j, ensure_ascii=False).encode())      # noqa: E731
        try:
            if path == "/api/upload":
                r = create.upload(self.up_root, q["name"], q["up"], int(q["off"]), int(q["total"]), b or b"", sub=create.dated_input(q.get("day")))
                return ok({**r, "root": self.up_root} if r["done"] else r)
            if self.old_up:
                return ok({"error": "not found"}, 404)
            op = path.rsplit("/", 1)[1]
            if op == "part":
                self.up_log.append((time.time(), q["id"], int(q["i"])))
                return ok(hbig.part(q["id"], int(q["i"]), b or b""))
            if op == "end":
                return ok(hbig.end(q["id"], b or b""))
            j = json.loads(b)
            return ok(hbig.cancel(j["id"]) if op == "cancel" else hbig.begin(self.up_root, j["pid"], j["name"], j["size"], j["key"], j.get("day")))
        except hbig.Gone as e:
            return ok({"error": str(e)}, 410)
        except create.Refuse as e:
            return ok({"error": str(e)}, 400)


class FakeTerm:
    """假的 hub run 包装（照 remote.py 的接续协议）：记下接了几次、要过什么大小；say() 出一段输出，接上时回放全部。"""
    def __init__(self, pid):
        from hubcore import remote
        self.M, self.pid, self.buf, self.conns, self.attaches, self.sizes, self.inputs = remote, pid, b"", [], 0, [], b""
        self.path = f"/tmp/hubct-{os.getpid()}-{pid}.sock"
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(self.path)
        self.srv.listen(8)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        line = b""
        while not line.endswith(b"\n"):
            line += c.recv(1)
        size = json.loads(line).get("size") or {"rows": 24, "cols": 80}
        self.attaches += 1
        c.sendall(json.dumps({"ok": True, "agent": "codex", **size}).encode() + b"\n")
        if self.buf:
            self.M.send_frame(c, b"O", self.buf)
        self.conns.append(c)
        try:
            while True:
                typ, p = self.M.recv_frame(c)
                if typ == b"R":
                    self.sizes.append(json.loads(p))
                elif typ == b"I":
                    self.inputs += p
                elif typ == b"D":
                    break
        except Exception:
            pass
        if c in self.conns:
            self.conns.remove(c)
        c.close()

    def say(self, text):
        p = text.encode() + b"\r\n"
        self.buf += p
        for c in list(self.conns):
            self.M.send_frame(c, b"O", p)

    def close(self):
        self.srv.close()
        os.unlink(self.path)


class Mac:
    """真实的 Relay（Mac 端），接口换成假的（FakeHub）。"""

    def __init__(self, token):
        relay._save(relay.CFG, {"url": f"http://127.0.0.1:{P_MPROXY}", "mac_token": token, "enabled": True})
        relay._save(relay.DEVS, {})
        relay.set_password(PW)
        self.hub = FakeHub()
        self.R = relay.Relay(FakeLive(), api=self.hub)
        self.R.live.snapshot = lambda: json.loads(self.hub("PUSH", "/api/live", None)[2])
        self.R.watch = {"overview": lambda: json.loads(self.hub("WATCH", "/api/overview", None)[2])}
        relay.WATCH_GAP = 3
        send = self.R.send
        self.R.send = lambda s, h, b=b"": None if h.get("t") == "sent" and self.R.live.lose else send(s, h, b)
        self.R.start()
        end = time.time() + 20
        while self.R.state != "online" and time.time() < end:
            time.sleep(0.1)
        assert self.R.state == "online", f"Mac 没连上中继：{self.R.err}"

    def cut(self):
        """Mac 与中继断线（约 2 秒后自己重连）。直接 close() 叫不醒正在读的线程，要 shutdown。"""
        try:
            self.R.ws.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def restart(self):
        """相当于中台重启：会话、去重记录都没了，启动编号换了，连接断开重连。"""
        R = self.R
        for d in {s.d for s in R.sess.values()}:
            R._drop_sessions(d)
        R.boot, R.tids, R.idem, R.rehello_at = uuid.uuid4().hex[:12], {}, {}, {}
        self.cut()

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

    def __init__(self, profile="chrome", size=(390, 844)):
        ch = thumbs.chrome()
        assert ch, "没有无头浏览器"
        port = _free_port()
        self.proc = subprocess.Popen([ch, "--headless", f"--remote-debugging-port={port}", f"--user-data-dir={TMP / profile}",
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
        self.cdp.call("Emulation.setDeviceMetricsOverride", {"width": size[0], "height": size[1], "deviceScaleFactor": 2, "mobile": size[0] < 500})

    def js(self, expr, timeout=30):
        r = self.cdp.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, timeout=timeout)
        if r.get("exceptionDetails") and os.environ.get("CHAIN_DEBUG"):
            log("页面报错", (r["exceptionDetails"].get("exception") or {}).get("description", "")[:300], "←", expr[:120])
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


def login_page(b, mac):
    """浏览器里配对并登录，等到显示在线。返回设备编号。"""
    url = mac.R.pair()["url"].split("#pair=")[1]
    time.sleep(0.3)
    b.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{P_PROXY}/#pair={url}"})
    assert b.until("!!document.querySelector('#gpass')", 30), "没出现密码框"
    b.js(f"document.querySelector('#gpass').value = {json.dumps(PW)}; document.querySelector('#gpw').requestSubmit(); 1")
    assert b.until(f"({ONLINE}).includes('在线') && !({ONLINE}).includes('不在线')", 40), "登录后没显示在线"
    return url.split(".")[0]


ONLINE = "(document.querySelector('#rstat')||{}).textContent||''"


def boot(mac):
    """S9 冷启动（登录过的设备再打开）：往返 300 毫秒时，多久看到外壳、多久能用；中继 3 秒延迟时外壳照样 1 秒内出来。"""
    b = Browser()
    info = {}

    def open_once(ms):
        b.cdp.call("Page.navigate", {"url": "about:blank"})
        time.sleep(0.5)
        ctl(f"delay?ms={ms}")
        t = time.time()
        b.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{P_PROXY}/"})
        shell = content = ready = None
        while time.time() - t < 60 and (ready is None or content is None):
            r = b.js(f"[location.pathname === '/' && !!document.querySelector('.gwait, #rstat'), ({ONLINE}).includes('在线') && !({ONLINE}).includes('不在线'), !!document.querySelector('#main .card')]") or [0, 0, 0]
            shell = shell or (round(time.time() - t, 2) if r[0] else None)
            content = content or (round(time.time() - t, 2) if r[2] else None)
            ready = ready or (round(time.time() - t, 2) if r[1] else None)
            time.sleep(0.02)
        return shell, ready, content
    try:
        login_page(b, mac)
        time.sleep(2)
        runs = [open_once(150) for _ in range(3)]
        info["往返300ms 外壳秒"] = sorted(r[0] for r in runs)[1]
        info["往返300ms 能用秒"] = sorted(r[1] for r in runs)[1]
        info["往返300ms 看到内容秒"] = sorted(r[2] for r in runs)[1]
        info["往返6s 外壳秒"], _, info["往返6s 看到内容秒"] = open_once(3000)
    finally:
        ctl("delay?ms=0")
        b.close()
    return info["往返300ms 外壳秒"] <= 1 and (info["往返6s 外壳秒"] or 99) <= 1 and (info["往返6s 看到内容秒"] or 99) <= 1.5, info


def cache(mac):
    """上次的内容（2026-12-16）：打开先显示、连上换新；在设备上是密文；锁定、撤销、过期、超过 3 天都清掉；正在打字不重画。"""
    b, hub, info = Browser(), mac.hub, {}
    main = "document.querySelector('#main').innerText"
    bar = "(document.querySelector('#oldbar') || {}).textContent || ''"
    rows = """(async () => { const db = await new Promise(ok => { const r = indexedDB.open('hub', 1); r.onsuccess = () => ok(r.result); });
      const s = db.transaction('kv').objectStore('kv'), g = r => new Promise(ok => { r.onsuccess = () => ok(r.result); });
      const ks = (await g(s.getAllKeys())).filter(k => k.startsWith('c:')), out = [];
      for (const k of ks) { const v = await g(db.transaction('kv').objectStore('kv').get(k)); out.push([k, new TextDecoder().decode(v.env).includes('示例')]); } return out; })()"""
    online = f"({ONLINE}).includes('在线') && !({ONLINE}).includes('不在线')"

    def reopen(ms=0, hash_=""):
        b.cdp.call("Page.navigate", {"url": "about:blank"})
        time.sleep(0.4)
        ctl(f"delay?ms={ms}")
        b.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{P_PROXY}/{hash_}"})
        assert b.until("location.host && !!document.querySelector('#gate, #main .card, #main h1')", 10), "没打开"
    nav = lambda h: b.js(f"location.hash = {json.dumps(h)}; 1")
    try:
        d = login_page(b, mac)
        assert b.until(f"({main}).includes('示例项目甲')", 10), "总览没出来"
        nav("#/p/p1")
        assert b.until(f"({main}).includes('状态一')", 10), "项目页没出来"
        nav("#/recent")
        time.sleep(1)
        r = b.js(rows)
        info["存了哪些"] = sorted(x[0][2:] for x in r)
        info["存的是密文"] = not any(x[1] for x in r)
        # ① 很慢的网络（往返 3 秒）重开：先看到旧的（标灰、写明时间），点卡片先记着；连上换成新的、终端自动打开
        hub.names["p1"], hub.title = "改名后的项目", "会话标题二"
        t = time.time()
        reopen(1500, "#/")
        assert b.until(f"({main}).includes('示例项目甲')", 5), "没先显示上次的内容"
        info["看到旧内容秒"] = round(time.time() - t - 0.4, 1)
        time.sleep(0.5)
        info["旧内容提示"] = "的内容 · " in (b.js(bar) or "")
        info["卡片标灰"] = b.js("document.querySelector('#live').classList.contains('stale') && document.querySelector('#live').innerText.includes('会话标题一')")
        time.sleep(0.6)
        b.shot(Path(os.environ.get("CHAIN_SHOTS", TMP)) / "cache-stale.png")
        b.js("document.querySelector('#live .rc-open').click(); 1")
        info["没连上时不开终端"] = b.js("!document.querySelector('#ttxt')")
        assert b.until(f"({main}).includes('改名后的项目')", 40), "连上后没换成新的：" + str(b.js(bar))
        assert b.until("!document.querySelector('#live').classList.contains('stale')", 15), "卡片还是旧的"
        info["连上后自动打开终端"] = b.until("!!document.querySelector('#ttxt')", 15)
        info["提示条收起"] = b.until("!document.querySelector('#oldbar')", 10)
        # ② 内容没变：不重画
        reopen(300)
        b.js("document.querySelector('#main .card').dataset.same = 1; 1")
        assert b.until(online, 20), "没连上"
        time.sleep(4)
        info["没变就不重画"] = b.js("!!document.querySelector('#main .card[data-same]') && !document.querySelector('#oldbar')")
        # ③ 慢的时候连着点：先点没存过的项目乙，马上回总览，项目乙晚到不能盖过来
        hub.slow = 2
        nav("#/p/p2")
        time.sleep(0.3)
        nav("#/")
        time.sleep(4)
        info["晚到的不盖过来"] = b.js(f"({main}).includes('总览')")
        hub.slow = 0
        # ④ 正在打字：有新内容不重画，给提示，点了才换
        nav("#/quick")
        time.sleep(1.5)
        hub.names["quick"] = "随手问二"
        time.sleep(4.5)
        ctl("delay?ms=700")
        nav("#/")
        time.sleep(0.3)
        nav("#/quick")
        assert b.until("!!document.querySelector('#qkText')", 1), "随手问没立刻出来"
        b.js("const t = document.querySelector('#qkText'); t.focus(); t.value = '打了一半'; t.dataset.same = 1; t.oninput(); 1")
        info["打字时给提示"] = b.until(f"({bar}).includes('有新内容')", 10)
        info["打字没被打断"] = b.js("!!document.querySelector('#qkText[data-same]') && document.querySelector('#qkText').value")
        b.js("document.querySelector('#oldbar').click(); 1")
        time.sleep(0.5)
        info["点了才换、字还在"] = b.js("!document.querySelector('#qkText[data-same]') && document.querySelector('#qkText').value")
        ctl("delay?ms=0")
        b.js("localStorage.removeItem('hub.quick.draft'); 1")
        # ⑤ 项目没了：存着的不能一直糊弄人
        del hub.names["p1"]
        time.sleep(4.5)
        nav("#/p/p1")
        info["项目没了照实说"] = b.until(f"({main}).includes('没有这个项目')", 8)
        # ⑥ Mac 不在线：照样能看上次的，写明不在线
        mac.R.set_enabled(False)
        time.sleep(1)
        reopen(0, "#/")
        info["Mac 不在线能看"] = b.until(f"({main}).includes('示例项目乙') && ({bar}).includes('Mac 离线')", 8)
        mac.R.set_enabled(True)
        assert b.until(online, 30), "Mac 回来后没连上"
        info["回来后收起提示"] = b.until("!document.querySelector('#oldbar')", 15)
        # ⑦ 存了超过 3 天：不显示，清掉
        b.js("""(async () => { const db = await new Promise(ok => { const r = indexedDB.open('hub', 1); r.onsuccess = () => ok(r.result); });
          clearTimeout(LIVE.timer); const s = db.transaction('kv', 'readwrite').objectStore('kv');
          await new Promise(ok => { const r = s.openCursor(); r.onsuccess = () => { const c = r.result; if (!c) return ok(); if (String(c.key).startsWith('c:')) c.update({ ...c.value, t: c.value.t - 3.1 * 864e5 }); c.continue(); }; }); return 1; })()""")
        ctl("freeze")                               # 连不上，看它自己清不清
        mac.R.set_enabled(False)
        reopen(0)
        time.sleep(1)
        info["超过3天"] = [b.js("!!document.querySelector('#gate')"), b.js(rows)]
        ctl("kill-frozen")
        mac.R.set_enabled(True)
        assert b.until(online, 40), "没连上"
        assert b.until(f"({main}).includes('示例项目乙')", 10), "总览没回来"
        # ⑧ 登录过期：整页退回密码页，存的清掉；重新登录能用
        devs = relay._load(relay.DEVS, {})
        devs[d]["ks_issued"] = 0
        relay._save(relay.DEVS, devs)
        b.js("fetch('/api/ping').catch(() => 0); 1")
        assert b.until("!!document.querySelector('#gpass')", 20), "过期后没回密码页"
        info["过期后"] = [b.js("document.querySelector('.gmsg').textContent.includes('过期')"), b.js("!document.querySelector('#main .card')"), b.js(rows)]
        b.js(f"document.querySelector('#gpass').value = {json.dumps(PW)}; document.querySelector('#gpw').requestSubmit(); 1")
        assert b.until(online, 40), "重新登录没进去"
        assert b.until(f"({main}).includes('示例项目乙')", 10), "重新登录后总览没出来"
        time.sleep(1)
        info["重新登录后又存上"] = len(b.js(rows)) >= 2
        # ⑨ 锁定：清掉，回密码页
        b.js("window.confirm = () => true; document.querySelector('#rmore').click(); document.querySelector('#rmenu [data-a=lock]').click(); 1")
        assert b.until("!!document.querySelector('#gpass')", 15), "锁定后没回密码页"
        info["锁定后"] = b.js(rows)
        b.js(f"document.querySelector('#gpass').value = {json.dumps(PW)}; document.querySelector('#gpw').requestSubmit(); 1")
        assert b.until(online, 40), "锁定后没登录上"
        time.sleep(2)
        # ⑩ 在 Mac 上撤销：回配对页，存的清掉（连同终端文字）
        b.js("localStorage.setItem('hub.term.hist', '[\"发过的\"]'); localStorage.setItem('hub.term.box', '{\"1\":{}}'); 1")
        mac.R.revoke(d)
        assert b.until("!!document.querySelector('#gscan')", 20), "撤销后没回配对页"
        info["撤销后"] = [b.js("document.querySelector('.gmsg').textContent.includes('撤销')"), b.js("!document.querySelector('#main .card')"), b.js(rows), b.js("Object.keys(localStorage).filter(k => k.startsWith('hub.term.')).length")]
    finally:
        ctl("delay?ms=0")
        hub.__init__()
        b.close()
    want = {"存了哪些": ["/api/files", "/api/live", "/api/overview", "/api/project/p1", "/api/recent?limit=80"], "存的是密文": True, "旧内容提示": True, "卡片标灰": True,
            "没连上时不开终端": True, "连上后自动打开终端": True, "提示条收起": True, "没变就不重画": True, "晚到的不盖过来": True, "打字时给提示": True,
            "打字没被打断": "打了一半", "点了才换、字还在": "打了一半", "项目没了照实说": True, "Mac 不在线能看": True, "回来后收起提示": True, "超过3天": [True, []],
            "过期后": [True, True, []], "重新登录后又存上": True, "锁定后": [], "撤销后": [True, True, [], 0]}
    bad = {k: info.get(k) for k, v in want.items() if info.get(k) != v}
    if bad:
        info["不对的"] = bad
    return not bad and info["看到旧内容秒"] < 2, info


def link(mac):
    """1b（2026-12-16）：断在哪一段要说得清、恢复要快。手机段断流、Mac 段断流、Mac 失联后中继判定离线、Mac 离线时点页面马上有说法。"""
    b, info = Browser(), {}
    bar = "(document.querySelector('#oldbar') || {}).textContent || ''"
    online = f"({ONLINE}).includes('在线') && !({ONLINE}).includes('不在线')"
    main = "document.querySelector('#main').innerText"
    diag = "JSON.parse(localStorage.getItem('hub.diag') || '[]')"

    def took(expr, timeout):
        t = time.time()
        assert b.until(expr, timeout), f"{timeout} 秒没等到：{expr}；顶栏 {b.js(ONLINE)}；横幅 {b.js(bar)}"
        return round(time.time() - t, 1)
    try:
        login_page(b, mac)
        b.js("location.hash = '#/recent'; 1")        # 不在首页：没有 3 秒一次的轮询，全靠自己问
        time.sleep(10)
        info["平时在问 Mac"] = b.js("(document.querySelector('#rstat').title || '').includes('往返')")
        # S1 手机段静默断流（半开）：不靠任何事件，自己发现、重连；断流时点的页面最后能打开
        ctl("freeze")
        b.js("location.hash = '#/p/p2'; 1")
        info["S1 断流时点的页面多久打开"] = took(f"({main}).includes('状态一')", 30)
        info["S1 又在线"] = b.until(online, 10)
        ctl("kill-frozen")
        # S2 Mac 段静默断流：手机显示 Mac 没回应（不重连自己）；Mac 35 秒内自己发现、重连，手机接上
        time.sleep(2.5)                              # 诊断 2 秒落盘一次，等 S1 的记完
        n0 = b.js(f"{diag}.filter(e => e.k === 'ws-open').length")
        ctl("freeze", P_MCTL)
        info["S2 多久显示没回应"] = took(f"({ONLINE}).includes('没回应') && ({bar}).includes('没回应')", 25)
        b.shot(Path(os.environ.get("CHAIN_SHOTS", TMP)) / "link-mute.png")
        info["S2 多久恢复"] = took(online, 45)
        info["S2 横幅收起"] = b.until("!document.querySelector('#oldbar')", 5)
        time.sleep(2.5)
        info["S2 手机没跟着重连"] = b.js(f"{diag}.filter(e => e.k === 'ws-open').length") == n0
        info["事件"] = b.js(f"(() => {{ const e = {diag}, t0 = e[0].t; return e.filter(x => !['req', 'poll'].includes(x.k)).map(x => [Math.round((x.t - t0) / 100) / 10, x.k, x.why || x.src || '', x.ms ?? ''].join(' ')); }})()")
        ctl("kill-frozen", P_MCTL)
        # Mac 睡着（它自己什么都发现不了）：中继 45 秒没动静就判定离线，手机写明从几点起；点没存过的页面马上有说法
        relay.IDLE_DEAD = 999
        mac.cut()
        time.sleep(1)
        assert b.until(online, 15), "没重连上"
        ctl("freeze", P_MCTL)
        info["Mac 睡着 多久显示离线"] = took(f"({ONLINE}).includes('离线') && /离线（\\d\\d:\\d\\d 起）/.test({bar})", 75)
        b.shot(Path(os.environ.get("CHAIN_SHOTS", TMP)) / "link-off.png")
        time.sleep(5)
        b.js("location.hash = '#/search?q=abc'; 1")
        info["离线时点页面多久有说法"] = took(f"({main}).includes('Mac 离线') && ({main}).includes('自动打开')", 5)
        # 睡醒：心跳线程发现墙上时钟跳了 → 断开重连；刚才点的页面自己打开
        relay.IDLE_DEAD = 35
        mac.R.wake.set()
        mac.R.ws.cut()
        info["睡醒后多久恢复"] = took(online, 15)
        info["刚才的页面自己打开"] = b.until(f"({main}).includes('搜索「abc」')", 5)
        ctl("kill-frozen", P_MCTL)
        time.sleep(2)
        info["旧连接判定关闭后还在线"] = b.js(online)
        # 中继重启（hub relay deploy）：两边的连接同时断
        ctl("reset")
        ctl("reset", P_MCTL)
        time.sleep(0.2)
        info["全断后多久恢复"] = took(f"!({online})", 3) * 0 + took(online, 15)
        info["没有残留横幅"] = b.until("!document.querySelector('#oldbar')", 6)
        # 旧 Mac（hello 里没有 ping 能力）：新页面不问，不会误报没回应
        send, asked = mac.R.send, []
        mac.R.send = lambda s_, h, b_=b"": (asked.append(1) if h.get("t") == "pong" else None, send(s_, {**h, "caps": ["tid"]} if h.get("t") == "hello" else h, b_))[1]
        mac.restart()
        time.sleep(1)
        assert b.until(online, 15), "旧 Mac 没连上"
        b.js("clearTimeout(LIVE.timer); location.hash = '#/recent'; 1")
        asked.clear()
        time.sleep(22)
        info["旧 Mac 不问也不误报"] = not asked and b.js(online) and b.js("!document.querySelector('#oldbar')")
        mac.R.send = send
    finally:
        relay.IDLE_DEAD = 35
        mac.hub.__init__()
        b.close()
    ok = (info["平时在问 Mac"] and info["S1 断流时点的页面多久打开"] <= 20 and info["S1 又在线"] and info["S2 多久显示没回应"] <= 18 and info["S2 多久恢复"] <= 40
          and info["S2 横幅收起"] and info["S2 手机没跟着重连"] and info["Mac 睡着 多久显示离线"] <= 65 and info["离线时点页面多久有说法"] <= 1.5
          and info["睡醒后多久恢复"] <= 5 and info["刚才的页面自己打开"] and info["旧连接判定关闭后还在线"] and info["全断后多久恢复"] <= 5 and info["没有残留横幅"] and info["旧 Mac 不问也不误报"])
    return bool(ok), info


def resume(mac):
    """阶段 2：断线两分钟内接着用原会话——没漏输出的终端不重新接，漏了的才接；写操作断线重发只做一次；Mac 重启过、断太久就重新握手。"""
    from hubcore import remote
    b, hub, info = Browser(), mac.hub, {}
    term = FakeTerm(501)
    mac.R.live.runs = {501: {"sock": term.path, "proto": remote.PROTO}}
    online = f"({ONLINE}).includes('在线') && !({ONLINE}).includes('不在线')"
    screen = "(document.querySelector('.xterm-rows') || {}).innerText || ''"
    log_n = lambda w: sum(1 for x in mac.log_lines() if w in x)
    off = f"!({online})"

    def drop(side=None):
        """断一下、等它回来。"""
        n = log_n("resume d=") + log_n("hello d=")
        ctl("reset", side) if side else ctl("reset")
        assert wait(lambda: log_n("resume d=") + log_n("hello d=") > n, 20), "没回来"
        assert b.until(online, 10), "没回到在线"
        time.sleep(1)
    try:
        login_page(b, mac)
        b.js("LIVE.data = { agents: [{ pid: 501, remote: true, agent: 'codex', project: '测试' }] }; rcOpen(501); 1")
        assert b.until("!!document.querySelector('#ttxt')", 10), "终端没打开"
        term.say("screen-one")
        assert b.until(f"({screen}).includes('screen-one')", 5), "终端没出字"
        hellos = log_n("hello d=")
        # ① 手机断一下，期间终端没动静：接着用，不重新接
        drop()
        info["没漏输出不重新接"] = [term.attaches, log_n("hello d=") - hellos]
        term.say("after-resume")
        info["接着出字"] = b.until(f"({screen}).includes('after-resume') && ({screen}).includes('screen-one')", 5)
        # ② 断着的时候有输出：重新接、补全；终端大小不来回变（没有还给 Mac 再要一遍）
        n = len(term.sizes)
        ctl("freeze")
        term.say("while-offline")
        b.js("dispatchEvent(new Event('online')); 1")
        info["漏了输出会补上"] = b.until(f"({screen}).includes('while-offline')", 12)
        info["漏了才重新接"] = [term.attaches, log_n("hello d=") - hellos]
        info["大小没还回去"] = None not in term.sizes[n:]
        ctl("kill-frozen")
        time.sleep(1)
        info["旧的接续断开了"] = len(term.conns)
        # ③ Mac 那段断一下
        a = term.attaches
        drop(P_MCTL)
        term.say("mac-back")
        info["Mac 断线也接着用"] = [b.until(f"({screen}).includes('mac-back')", 5), term.attaches - a, log_n("hello d=") - hellos]
        # ④ 写操作做到一半断线：自动重发、只做一次，页面拿到结果
        hub.post_delay = 3
        b.js("window.__r = null; fetch('/api/quick', { method: 'POST', headers: { 'X-Hub': '1' }, body: '{}' }).then(async r => { window.__r = [r.status, await r.text()]; }); 1")
        time.sleep(1)
        drop()
        assert b.until("!!window.__r", 10), "写操作没有结果"
        info["写操作断线"] = [b.js("window.__r[0]"), hub.posts]
        hub.post_delay = 0
        # ⑤ 大请求后面紧跟小消息：都送到，不因为序号倒退被丢
        drops = log_n("序号不对")
        info["大小混发"] = b.js("Promise.all([3e6, 10, 2e6, 10, 10].map(n => fetch('/api/speedtest?n=0', { method: 'POST', body: new Uint8Array(n) }).then(r => r.json()).then(j => j.got === n))).then(a => a.every(Boolean))", timeout=40)
        info["序号没乱"] = log_n("序号不对") - drops
        # ⑥ Mac 中台重启过（会话没了）：自动重新握手、重新接终端
        hellos, a = log_n("hello d="), term.attaches
        n = hellos
        mac.restart()
        assert wait(lambda: log_n("hello d=") > n, 20) and b.until(online, 10), "没回来"
        assert wait(lambda: term.attaches > a, 10), "终端没重新接"
        info["Mac 重启过"] = [log_n("hello d=") - hellos, b.until(f"({screen}).includes('mac-back')", 5), b.js(online)]
        # ⑦ 断得太久：收掉会话，回来重新握手
        hellos = log_n("hello d=")
        relay.RESUME_KEEP, keep = 1, relay.RESUME_KEEP
        ctl("delay?ms=2500")
        ctl("reset")
        assert wait(lambda: not mac.R.sess, 10), "断太久没收掉"
        relay.RESUME_KEEP = keep
        assert wait(lambda: log_n("hello d=") > hellos, 40), "没重新握手"
        ctl("delay?ms=0")
        info["断太久"] = b.until(online, 30)
        time.sleep(2.5)
        e = b.js("JSON.parse(localStorage.getItem('hub.diag')).filter(x => x.k === 'ready').map(x => x.src)")
        info["恢复来源"] = {k: e.count(k) for k in dict.fromkeys(e)}
    finally:
        ctl("delay?ms=0")
        relay.RESUME_KEEP = 120
        mac.R.live.runs = {}
        term.close()
        hub.__init__()
        b.close()
    want = {"没漏输出不重新接": [1, 0], "接着出字": True, "漏了输出会补上": True, "漏了才重新接": [2, 0], "大小没还回去": True, "旧的接续断开了": 1,
            "Mac 断线也接着用": [True, 0, 0], "写操作断线": [200, 1], "大小混发": True, "序号没乱": 0, "Mac 重启过": [1, True, True], "断太久": True}
    bad = {k: info.get(k) for k, v in want.items() if info.get(k) != v}
    if bad:
        info["不对的"] = bad
    return not bad, info


def push(mac):
    """阶段 4 ①：在线列表、总览由 Mac 变了才推，页面不再几秒问一次；接口内容压缩；旧 Mac 照旧轮询。"""
    b, hub, info = Browser(), mac.hub, {}
    online = f"({ONLINE}).includes('在线') && !({ONLINE}).includes('不在线')"
    main = "document.querySelector('#main').innerText"
    asked = lambda p: sum(1 for m, x in hub.hits if m == "GET" and x == p)
    old_send = mac.R.send
    try:
        login_page(b, mac)
        assert b.until(f"({main}).includes('会话标题一')", 10), "首页没出来"
        time.sleep(3)
        hub.hits.clear()
        time.sleep(20)
        info["20 秒没变化问了几次"] = [asked("/api/live"), asked("/api/overview")]
        t = time.time()
        hub.title = "新的会话标题"
        assert b.until(f"({main}).includes('新的会话标题')", 8), "卡片没更新"
        info["卡片多久更新"] = round(time.time() - t, 1)
        hub.names["p3"] = "新来的项目"
        info["侧栏自己更新"] = b.until("document.querySelector('#side').innerText.includes('新来的项目')", 10)
        # 断着的时候变的，回来马上补上
        ctl("freeze")
        hub.title, hub.names["p4"] = "断线时的标题", "断线时的项目"
        time.sleep(5)
        b.js("dispatchEvent(new Event('online')); 1")
        assert b.until(f"({main}).includes('断线时的标题')", 10), "断线期间的变化没补上"
        info["断线时的变化补上"] = b.until("document.querySelector('#side').innerText.includes('断线时的项目')", 10)
        ctl("kill-frozen")
        # 压缩：大的项目页内容完整，路上的字节少得多
        hub.status = "状态很长，" * 20000
        time.sleep(0.5)
        b.js("location.hash = '#/p/p2'; 1")
        assert b.until(f"({main}).length > 90000", 10), "大页面没出来"
        info["内容完整"] = b.js(f"({main}).split('状态很长，').length - 1")
        time.sleep(2.5)
        wire = b.js("Math.max(...JSON.parse(localStorage.getItem('hub.diag')).filter(e => e.k === 'req' && e.c === 'list').slice(-5).map(e => e.b))")
        info["路上字节/原文字节"] = [wire, len(hub("GET", "/api/project/p2", None)[2])]
        # 大块后面紧跟小块（都要解密）：一条不丢
        info["大小混收"] = b.js("Promise.all([3e6, 10, 2e6, 10, 10, 1e6, 5].map(n => fetch('/api/speedtest?n=' + n).then(r => r.arrayBuffer()).then(a => a.byteLength === n))).then(a => a.every(Boolean))", timeout=40)
        # 旧 Mac：没有推送能力，照旧自己问
        mac.R.send = lambda s_, h, b_=b"": old_send(s_, {**h, "caps": ["tid"]} if h.get("t") == "hello" else h, b_)
        mac.restart()
        time.sleep(1)
        assert b.until(online, 15), "旧 Mac 没连上"
        b.cdp.call("Page.navigate", {"url": "about:blank"})
        b.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{P_PROXY}/"})
        assert b.until(online, 15), "旧 Mac 没连上"
        time.sleep(2)
        hub.hits.clear()
        time.sleep(10)
        info["旧 Mac 10 秒问了几次"] = asked("/api/live")
    finally:
        mac.R.send = old_send
        hub.__init__()
        b.close()
    w, raw = info["路上字节/原文字节"]
    ok = (info["20 秒没变化问了几次"] == [0, 0] and info["卡片多久更新"] <= 4 and info["侧栏自己更新"] and info["断线时的变化补上"] and info["内容完整"] == 20000
          and w < raw / 4 and info["大小混收"] and info["旧 Mac 10 秒问了几次"] >= 2)
    return ok, info


def bulk(mac):
    """S7 大文件不堵交互：手机下行 2 Mbps、往返 0.2 秒，下载 5MB 原件时每半秒问一次 Mac；对照不限窗口（旧页面）。快网上不拖慢下载。"""
    b, info = Browser(), {}
    big = TMP / "big.bin"
    data = os.urandom(5 * 1024 * 1024)
    big.write_bytes(data)
    mac.R.resolve = lambda pid, rel: str(big) if rel.startswith("big") else None
    sha = hashlib.sha256(data).hexdigest()
    get = """(async u => { const t = Date.now(), r = await fetch(u), a = await r.arrayBuffer(), h = await crypto.subtle.digest('SHA-256', a);
      return [Date.now() - t, [...new Uint8Array(h)].map(x => x.toString(16).padStart(2, '0')).join('')]; })"""
    run = """(async () => { const get = %s; let done = false; const pings = [];
      const f = get('/f/p1/big.bin?orig=1&x=' + Math.random()).then(x => { done = true; return x; });
      await new Promise(r => setTimeout(r, 1500));
      while (!done) { const t = Date.now(); await fetch('/api/ping'); pings.push(Date.now() - t); await new Promise(r => setTimeout(r, 500)); }
      pings.sort((a, b) => a - b);
      return { n: pings.length, p50: pings[Math.floor(pings.length / 2)], p90: pings[Math.max(0, Math.ceil(pings.length * .9) - 1)], file: await f }; })()""" % get

    def slow(tag, on):
        win = [s.win for s in mac.R.sess.values()]
        for s in mac.R.sess.values():
            s.win = s.win if on else None
        ctl("rate?kbps=2000")
        ctl("delay?ms=100")
        try:
            r = b.js(run, timeout=90)
        finally:
            ctl("rate?kbps=0")
            ctl("delay?ms=0")
        for s, w in zip(mac.R.sess.values(), win):
            s.win = w
        info[tag] = {"问到 Mac p50/p90 毫秒": [r["p50"], r["p90"]], "次数": r["n"], "文件秒": round(r["file"][0] / 1000, 1), "完整": r["file"][1] == sha}
        return r
    try:
        login_page(b, mac)
        time.sleep(2)
        b.js("location.hash = '#/recent'; 1")
        time.sleep(1)
        old = slow("不限（对照）", False)
        new = slow("限在途", True)
        # 快网、往返 0.2 秒：窗口会自己涨，不拖慢下载
        ctl("delay?ms=100")
        fast = [b.js(f"{get}('/f/p1/big.bin?orig=1&y={i}')", timeout=60) for i in range(2)]
        info["快网下载毫秒"] = [x[0] for x in fast]
        info["窗口涨到 KB"] = max(s.win.size for s in mac.R.sess.values()) // 1024
        # 不要了就停：取消后 Mac 不再往外发
        sent = lambda: max(s.win.sent for s in mac.R.sess.values())
        ctl("rate?kbps=2000")
        b.js("(async () => { const c = new AbortController(); fetch('/f/p1/big.bin?orig=1&z=1', { signal: c.signal }).then(r => r.arrayBuffer()).catch(() => 0); await new Promise(r => setTimeout(r, 2500)); c.abort(); })()")
        time.sleep(2)
        n = sent()
        time.sleep(2)
        info["取消后还发了 KB"] = (sent() - n) // 1024
        # 传到一半断线：文件报失败（页面自己分块重试），别的照常，窗口不卡死
        b.js("window.__f = null; fetch('/f/p1/big.bin?orig=1&w=1').then(r => r.arrayBuffer()).then(() => { window.__f = 'ok'; }, () => { window.__f = 'fail'; }); 1")
        time.sleep(2)
        ctl("rate?kbps=0")
        ctl("reset")
        assert b.until("!!window.__f", 10), "断线后文件请求没有结果"
        t = b.js(f"{get}('/f/p1/big.bin?orig=1&v=1')", timeout=40)
        info["断线后再下"] = [t[1] == sha, t[0]]
    finally:
        ctl("rate?kbps=0")
        ctl("delay?ms=0")
        mac.R.resolve = None
        b.close()
    ok = (info["限在途"]["完整"] and new["p90"] <= 1500 and new["p90"] < old["p90"] / 3 and new["file"][0] < old["file"][0] * 1.25
          and all(x[1] == sha for x in fast) and fast[1][0] < 5000 and info["取消后还发了 KB"] == 0 and info["断线后再下"][0] and t[0] < 10000)
    return ok, info


def pics(mac):
    """③ 图片先小后大：格子取 480 宽、大图取屏幕宽度、点原尺寸才取原图；看过的存在设备上不再问 Mac。"""
    import struct
    import zlib
    b, hub, info = Browser(), mac.hub, {}
    rnd = os.urandom(9000)
    ck = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))      # noqa: E731
    rows = b"".join(b"\0" + (rnd[y % 900:] + rnd)[:2400 * 3] for y in range(1200))
    pic = TMP / "pic.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\n" + ck(b"IHDR", struct.pack(">IIBBBBB", 2400, 1200, 8, 2, 0, 0, 0)) + ck(b"IDAT", zlib.compress(rows, 0)) + ck(b"IEND", b""))
    asked = []
    file_ = mac.R._file
    mac.R._file = lambda path, hin: (asked.append(path.split("?")[-1] if "?" in path else "原图"), file_(path, hin))[1]
    mac.R.resolve = lambda pid, rel: str(pic)
    hub.item = {"id": "g1", "pid": "p1", "kind": "gallery", "title": "示例图集", "files": ["a.png", "b.png"], "vs": {"a.png": "1-1", "b.png": "2-2"}, "path": "图"}
    width = "(document.querySelector('.vimg img') || {}).naturalWidth"
    try:
        login_page(b, mac)
        b.js("location.hash = '#/i/p1/g1'; 1")
        assert b.until("[...document.querySelectorAll('.ggrid img')].filter(i => i.naturalWidth).length === 2", 15), "格子没出图"
        info["格子"] = [b.js("document.querySelector('.ggrid img').naturalWidth"), sorted(asked)]
        asked.clear()
        ctl("delay?ms=300")
        b.js("document.querySelector('.ggrid img').click(); 1")
        time.sleep(0.2)
        info["点开先有小图"] = [b.js(width), b.js("document.querySelector('.vimg img').classList.contains('lowq')")]
        assert b.until(f"{width} === 1200", 10), "大图没换上"
        info["大图到了"] = [b.js("document.querySelector('.vimg img').classList.contains('lowq')"), list(asked)]
        ctl("delay?ms=0")
        asked.clear()
        b.js("document.querySelector('.vimg img').click(); 1")
        assert b.until(f"{width} === 2400", 10), "原图没换上"
        info["原尺寸"] = list(asked)
        asked.clear()
        time.sleep(0.5)
        b.cdp.call("Page.reload")
        assert b.until("[...document.querySelectorAll('.ggrid img')].filter(i => i.naturalWidth).length === 2", 15), "重开没出图"
        b.js("document.querySelector('.ggrid img').click(); 1")
        assert b.until(f"{width} === 1200", 10), "重开后大图没出"
        info["再看不问 Mac"] = list(asked)
    finally:
        ctl("delay?ms=0")
        mac.R._file, mac.R.resolve = file_, None
        hub.__init__()
        b.close()
    want = {"格子": [480, ["w=480&v=1-1", "w=480&v=2-2"]], "点开先有小图": [480, True], "大图到了": [False, ["w=1200&v=1-1"]], "原尺寸": ["原图"], "再看不问 Mac": []}
    return info == want, info


def update(mac):
    """外壳缓存优先之后的换版：正在用时不打断、提示并给「立即更新」；刷新后整套换新；新版缺一个文件就整套不换，继续用旧的。"""
    b = Browser()
    info = {}
    dist = TMP / "dist"
    css = "fetch('/remote.css').then(r => r.text()).then(t => (t.match(/ver-\\w+/) || ['原版'])[0])"
    vers = "caches.keys().then(k => k.filter(x => /^hub-[0-9a-z]{12}$/.test(x)).length)"

    def publish(tag, drop=None, lag=None):
        """相当于 hub relay deploy 一版：外壳内容变了，sw.js 里的版本跟着变。"""
        f = dist / "remote.css"
        f.write_text(f.read_text(encoding="utf-8") + f"\n/* ver-{tag} */\n", encoding="utf-8")
        sw = dist / "sw.js"
        import re
        if drop:
            (dist / drop).unlink()
        s = re.sub(r'"hub-[0-9a-z]{12}"', f'"hub-{tag:0>12}"', sw.read_text(encoding="utf-8"))
        s = re.sub(r'("/remote\.css": ")[0-9a-f]{16}', r"\g<1>" + hashlib.sha256(f.read_bytes()).hexdigest()[:16], s)
        if lag:                                     # 这个文件节点上还是旧的：清单里的哈希是新版的，拿到的对不上
            s = re.sub(r'("%s": ")[0-9a-f]{16}' % re.escape(lag), r"\g<1>" + "0" * 16, s)
        sw.write_text(s, encoding="utf-8")
        ok = wait(lambda: f"{tag:0>12}" in urllib.request.urlopen(f"http://127.0.0.1:{P_RELAY}/sw.js", timeout=5).read().decode(), 30)
        assert ok, "wrangler dev 没换上新文件"
        time.sleep(3)                               # wrangler dev 换文件要一会儿，等它整套换完
    try:
        login_page(b, mac)
        info["起始"] = b.js(css)
        publish("two")
        b.js("window.__same = 1; navigator.serviceWorker.getRegistration().then(r => r.update()).then(() => 1)")
        has_btn = "(() => { document.querySelector('#rmore').click(); const r = !!document.querySelector('#rmenu [data-a=newver]'); document.querySelector('#rmore').click(); return r; })()"
        info["提示立即更新"] = b.until(has_btn, 15)
        info["没被打断"] = b.js("window.__same") == 1
        b.js("document.querySelector('#rmore').click(); document.querySelector('#rmenu [data-a=newver]').click(); 1")
        time.sleep(1)
        assert b.until(f"({ONLINE}).includes('在线')", 30), "更新后没连上"
        info["更新后"] = b.js(css)
        info["缓存份数"] = b.js(vers)
        publish("lag", lag="/hub/live.js")
        b.js("navigator.serviceWorker.getRegistration().then(r => r.update()).then(() => 1).catch(() => 0)")
        time.sleep(9)
        info["新旧混着时"] = [b.js(css), b.js("fetch('/hub/live.js').then(r => r.status)")]
        publish("three", drop="hub/flow.js")
        b.js("navigator.serviceWorker.getRegistration().then(r => r.update()).then(() => 1).catch(() => 0)")
        time.sleep(4)
        b.cdp.call("Page.reload")
        time.sleep(1)
        assert b.until(f"({ONLINE}).includes('在线')", 30), "坏版本发布后打不开"
        info["新版不完整"] = b.js(css)
        info["旧文件还在"] = b.js("fetch('/hub/flow.js').then(r => r.status)")
    finally:
        b.close()
        relay_build.build(dist)
        time.sleep(2)
    want = {"起始": "原版", "提示立即更新": True, "没被打断": True, "更新后": "ver-two", "缓存份数": 1, "新旧混着时": ["ver-two", 200], "新版不完整": "ver-two", "旧文件还在": 200}
    return info == want, info


def text(mac):
    """终端文字的回执（2026-12-16）：15 秒才放回；放回后回执迟到 → 自动清掉（改过的不动、后面新打的字留着）；
    没连上立刻放回；发完就关终端：有回执不再放回，没回执下次打开放回。"""
    live = mac.R.live
    b = Browser()
    info = {}
    box = "document.querySelector('#ttxt').value"
    setbox = lambda v: b.js(f"(() => {{ const t = document.querySelector('#ttxt'); t.value = {json.dumps(v)}; t.oninput(); return 1; }})()")
    go = lambda: b.js("document.querySelector('#tgo').click(); 1")

    def open_term(pid=501):
        b.js("LIVE.data = { agents: [501, 502].map(pid => ({ pid, remote: true, agent: 'codex', project: '测试' })) }; rcOpen(%d); 1" % pid)
        assert b.until("!!document.querySelector('#ttxt')", 10), "终端没打开"
        time.sleep(0.5)

    def close_term():
        b.js("document.querySelector('#tback').click(); 1")
        assert b.until("!document.querySelector('#ttxt')", 5), "终端没关掉"
    try:
        login_page(b, mac)
        st = ONLINE
        back_online = lambda: b.until(f"({st}).includes('在线') && !({st}).includes('不在线')", 20)
        open_term()
        # ① 回执晚 17 秒：12 秒时还没放回，16 秒时放回，回执到了自动清掉，后面新打的字留着
        live.delay = 17
        setbox("第一段")
        go()
        setbox("后面的")
        time.sleep(12)
        info["12 秒"] = b.js(box)
        time.sleep(4)
        info["16 秒"] = b.js(box)
        time.sleep(3)
        info["回执到后"] = b.js(box)
        # ② 放回后改过：回执到了不动它
        setbox("第二段")
        go()
        time.sleep(16)
        setbox(b.js(box) + "，改过")
        time.sleep(3)
        info["改过的"] = b.js(box)
        setbox("")
        # ③ 发完马上关终端，回执 2 秒后到：再打开是空的
        live.delay = 2
        setbox("第三段")
        go()
        time.sleep(0.3)
        close_term()
        time.sleep(3)
        open_term()
        info["关掉后有回执"] = b.js(box)
        # ④ 发完马上关终端，回执丢了：过了 15 秒再打开，放回输入框
        live.delay, live.lose = 0, True
        setbox("第四段")
        go()
        time.sleep(0.3)
        close_term()
        time.sleep(17)
        open_term()
        info["关掉后没回执"] = b.js(box)
        live.lose = False
        # ⑤ Mac 断开中：点发送立刻放回，Mac 没收到
        setbox("第五段")
        mac.cut()
        assert b.until(f"!({st}).includes('在线') || ({st}).includes('不在线')", 5), "没显示离线"
        go()
        time.sleep(0.3)
        info["离线时"] = b.js(box)
        assert back_online(), "没重连上"
        setbox("")
        # ⑥ 回执随断线丢了：重连后自动补发，Mac 认出重复、只补回执（输入框一直是空的，只执行一次）
        live.lose = True
        setbox("第六段")
        go()
        time.sleep(0.5)
        live.lose = False
        mac.cut()
        time.sleep(0.5)
        assert back_online(), "没重连上"
        time.sleep(1)
        info["自动补发后"] = [b.js(box), b.js("localStorage.getItem('hub.term.box')")]
        # ⑦ 等不到回执放回来，原样再点发送：不重复执行
        live.lose = True
        setbox("第七段")
        go()
        time.sleep(16)
        live.lose = False
        info["第七段放回"] = b.js(box)
        go()
        time.sleep(1)
        info["原样再发"] = [b.js(box), live.texts.count("第七段")]
        # ⑧ 放回后清空、又亲手打了同样的字：是新的一遍，照常执行
        live.lose = True
        setbox("第八段")
        go()
        time.sleep(16)
        live.lose = False
        setbox("")
        setbox("第八段")
        go()
        time.sleep(1)
        info["重新打的"] = live.texts.count("第八段")
        # ⑨ 断线期间中台重启过（去重记录没了）：不自动补发，放回让人看
        live.lose = True
        setbox("第九段")
        go()
        time.sleep(0.5)
        live.lose = False
        mac.restart()
        time.sleep(0.5)
        assert back_online(), "没重连上"
        time.sleep(1)
        info["中台重启过"] = b.js(box)
        info["Mac 收到"] = list(live.texts)
    finally:
        live.delay, live.lose = 0, False
        b.close()
    want = {"12 秒": "后面的", "16 秒": "第一段\n后面的", "回执到后": "后面的", "改过的": "第二段，改过",
            "关掉后有回执": "", "关掉后没回执": "第四段", "离线时": "第五段", "自动补发后": ["", "{}"], "第七段放回": "第七段", "原样再发": ["", 1],
            "重新打的": 2, "中台重启过": "第九段",
            "Mac 收到": ["第一段", "第二段", "第三段", "第四段", "第六段", "第七段", "第八段", "第八段", "第九段"]}
    return info == want, info


def drop(mac):
    """发到我的设备：真实中台服务 + 本机页面 → 加密通道 → 设备页面。只有选中的设备看得到；微信那张卡片要点了才发（假的发送命令）。"""
    from hubcore import drop as hdrop, portal, server
    shots = Path(os.environ.get("CHAIN_SHOTS", TMP))
    wx, fake = TMP / "wx.jsonl", TMP / "fake_wechat_send.py"
    fake.write_text(f"import json,sys\nopen({str(wx)!r},'a').write(json.dumps(sys.argv[1:], ensure_ascii=False)+'\\n')\n")
    st = TMP / "portal-status.json"
    st.write_text(json.dumps({"name": "AI传送门", "pid": os.getpid(), "login_state": "ok", "window_open": True, "outbox_pending": 0,
                              "send_cmd": [sys.executable, str(fake)]}))
    portal.STATUS = str(st)                        # 绝不碰真的传送门
    port = _free_port()
    hub = server.Hub(TMP / "hub.db", 0)
    hub.relay = mac.R
    srv = server.Web(("127.0.0.1", port), server.make_handler(hub, port))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dev, pc, other = Browser(), Browser("chrome-mac", (1280, 900)), None
    info = {}
    try:
        d = login_page(dev, mac)
        other = Browser("chrome-other")
        d2 = login_page(other, mac)
        mac.R.rename(d, "我的 iPhone")
        mac.R.rename(d2, "公司 Windows")
        for b in (dev, other):
            b.js("location.hash = '#/portal'; 1")
        pc.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/#/portal"})
        assert pc.until("!!document.querySelector('#ptOwn [data-c=go]')", 20), "Mac 页面没出卡片：" + str(pc.js("document.body.innerText.slice(0, 300)"))
        info["可选设备"] = pc.js("[...document.querySelectorAll('#drTo option')].map(o => o.textContent.split(' · ')[0]).sort()")
        pick = "(() => { const s = document.querySelector('#drTo'); s.value = %s; s.onchange(); return document.querySelector('#ptOwn [data-c=go]').textContent; })()"
        info["按钮"] = pc.js(pick % json.dumps(d))
        put = """(async () => { const b = document.querySelector('%s'); b.querySelector('textarea').value = %s;
          const dt = new DataTransfer(), c = document.createElement('canvas'); c.width = 1200; c.height = 800; const g = c.getContext('2d'); g.fillStyle = '#c96'; g.fillRect(0, 0, 1200, 800);
          const img = await new Promise(r => c.toBlob(r, 'image/png'));
          dt.items.add(new File([img], '立面 图.png', { type: 'image/png' })); dt.items.add(new File([new Uint8Array(3 << 20).fill(7)], '说明<b>.txt', { type: 'text/plain' }));
          const i = b.querySelector('input[type=file]'); i.files = dt.files; i.onchange(); return b.querySelectorAll('.pt-chip').length; })()"""
        text = "看这个 https://example.com/a?b=1，“好房子”\n<img src=x onerror=window.XSS=1>"
        info["框里文件数"] = pc.js(put % ("#ptOwn", json.dumps(text)))
        pc.shot(shots / "drop-mac-before.png")
        pc.js("document.querySelector('#ptOwn [data-c=go]').click(); 1")
        assert dev.until("!!document.querySelector('.dr-in')", 25), "设备没收到：" + str(pc.js("(document.querySelector('.toast')||{}).textContent"))
        info["原文一致"] = dev.js("document.querySelector('.dr-t').textContent") == text
        info["链接"] = dev.js("[...document.querySelectorAll('.dr-t a')].map(a => a.href)")
        info["注入"] = dev.js("!!window.XSS || !!document.querySelector('.dr-t img')")
        info["小图"] = bool(dev.until("(() => { const i = document.querySelector('.dr-imgs img'); return i && i.naturalWidth; })()", 15))
        dev.shot(shots / "drop-phone.png")
        assert pc.until("(document.querySelector('.dr-s .pt-k')||{}).textContent === '已看到，文件没取完'", 12), "Mac 上没变成已看到"
        # 下载：走页面自己的分段下载，截下要保存的文件核对
        dev.js("window.SAVED = []; URL.createObjectURL = (o => f => { SAVED.push([f.name, f.size]); return o.call(URL, f); })(URL.createObjectURL); document.querySelectorAll('.dr-in [data-orig]').forEach(x => x.click()); 1")
        assert dev.until("document.querySelectorAll('.dlj.ok').length === 2 || SAVED.length === 2", 40), "没下载完：" + str(dev.js("(document.querySelector('.dlq')||{}).innerText"))
        assert pc.until("(document.querySelector('.dr-s .pt-k')||{}).textContent === '已取走'", 12), "Mac 上没变成已取走"
        pc.shot(shots / "drop-mac-after.png")
        info["另一台看到"] = other.js("[document.querySelectorAll('.dr-in').length, document.querySelector('#drIn') ? 1 : 0]")
        iid = hdrop.for_mac()[0]["id"]
        info["另一台硬取"] = other.js(f"fetch('/api/drop/file/{iid}/0/x').then(r => r.status)")
        info["远程发送"] = other.js("fetch('/api/drop/send', { method: 'POST', headers: { 'X-Hub': '1' }, body: '{}' }).then(r => r.status)")
        info["没走微信"] = not wx.exists()
        # 微信卡片：放进框里不发，点了才发
        pc.js(put % ("#ptWx", json.dumps("给甲方")))
        time.sleep(1)
        info["放进框没发"] = not wx.exists()
        pc.js("document.querySelector('#ptWx [data-c=go]').click(); 1")
        wait(lambda: wx.exists() and len(wx.read_text().splitlines()) == 3, 10)
        info["点了才发"] = len(wx.read_text().splitlines()) if wx.exists() else 0
        # 到期：两边都没了内容
        m = json.loads((hdrop.ROOT / iid / "meta.json").read_text())
        m["exp"] = time.time() - 1
        hdrop._save(m)
        info["到期后设备"] = bool(dev.until("!document.querySelector('.dr-in')", 12))
        info["到期后硬取"] = dev.js(f"fetch('/api/drop/file/{iid}/0/x').then(r => r.status)")
        info["到期后文件"] = [p.name for p in (hdrop.ROOT / iid).iterdir()]
    finally:
        for b in (dev, pc, other):
            if b:
                b.close()
        srv.shutdown()
        srv.server_close()
    want = {"可选设备": ["公司 Windows", "我的 iPhone"], "按钮": "发到 我的 iPhone", "框里文件数": 2, "原文一致": True, "链接": ["https://example.com/a?b=1"],
            "注入": False, "小图": True, "另一台看到": [0, 1], "另一台硬取": 404, "远程发送": 403, "没走微信": True, "放进框没发": True, "点了才发": 3,
            "到期后设备": True, "到期后硬取": 404, "到期后文件": ["meta.json"]}
    return info == want, {**info, "不符": {k: info.get(k) for k in want if info.get(k) != want[k]}}


MKFILE = """window.mkFile = (name, mb, seed) => {            // 由种子定内容：刷新页面后能造出一模一样的文件
  const n = Math.round(mb * 1048576 / 4), a = new Uint32Array(n); let x = seed >>> 0 || 1;
  for (let i = 0; i < n; i++) { x ^= x << 13; x >>>= 0; x ^= x >>> 17; x ^= x << 5; x >>>= 0; a[i] = x; }
  return new File([a], name, { lastModified: 1700000000000 + seed });
}; window.sha = async f => [...new Uint8Array(await crypto.subtle.digest('SHA-256', await f.arrayBuffer()))].map(b => b.toString(16).padStart(2, '0')).join(''); 1"""
# 传一个文件，同时每半秒问一次 Mac（相当于按键）：返回用时、问一次多久
PUSHUP = """(async (f, how) => { let done = false; const pings = [], t0 = Date.now();
  const p = (how === 'old' ? (async () => { const up = 'old' + Date.now() + 'x'; let off = 0, r; do { const b = await f.slice(off, off + 524288).arrayBuffer();
      r = await (await fetch(`/api/upload?pid=p1&name=${f.name}&up=${up}&off=${off}&total=${f.size}&day=20261220`, { method: 'POST', headers: { 'X-Hub': '1' }, body: b })).json(); off += b.byteLength; } while (!r.done); return r; })()
    : hubSend(f, { pid: 'p1', day: '20261220' }).done).then(r => { done = true; return r; });
  await new Promise(r => setTimeout(r, 1500));
  while (!done) { const t = Date.now(); await fetch('/api/ping'); pings.push(Date.now() - t); await new Promise(r => setTimeout(r, 500)); }
  const r = await p, ms = Date.now() - t0; pings.sort((a, b) => a - b);
  return { rel: r.rel, ms, mbps: +(f.size * 8 / ms / 1000).toFixed(1), n: pings.length, p50: pings[pings.length >> 1], p90: pings[Math.max(0, Math.ceil(pings.length * .9) - 1)], win: Math.round(hubSend.win.size / 1024), sha: await sha(f) }; })"""


def _line(up=0, mac_down=0, ms=0):
    """设备上行、Mac 下行限速（kbps），两段各加单向延迟 ms。都写 0 = 还原。"""
    ctl(f"rate?kbps=0&up={up}")
    ctl(f"delay?ms={ms}")
    ctl(f"rate?kbps={mac_down}", P_MCTL)
    ctl(f"delay?ms={ms}", P_MCTL)


def _up_begin(mac):
    root = TMP / "up"
    (root / "input").mkdir(parents=True, exist_ok=True)
    mac.hub.up_root, mac.hub.old_up = str(root), False
    mac.hub.up_log.clear()
    good = lambda r: hashlib.sha256((root / r["rel"]).read_bytes()).hexdigest() == r["sha"]      # noqa: E731
    return root, good


def upspeed(mac):
    """大文件直传的速度：按 2026-12-20 实测的线路（往返约 0.36 秒，Windows 上行 32 Mbps，Mac 下行 20 Mbps），和原来一块等一块比；慢网下按键不被堵。"""
    b, info = Browser(size=(1280, 800)), {}
    root, good = _up_begin(mac)
    try:
        login_page(b, mac)
        b.js(MKFILE)
        _line(32000, 20000, 90)
        for i in range(2):
            old = b.js(f"{PUSHUP}(mkFile('old{i}.bin', 8, {10 + i}), 'old')", timeout=180)
            new = b.js(f"{PUSHUP}(mkFile('new{i}.bin', 40, {20 + i}))", timeout=180)
            assert good(old) and good(new), "内容不一致"
            info[f"第{i + 1}轮"] = {"原来 Mbps": old["mbps"], "直传 Mbps": new["mbps"], "直传时问一次 Mac p50/p90 毫秒": [new["p50"], new["p90"]], "原来 p50/p90": [old["p50"], old["p90"]], "窗口 KB": new["win"]}
        _line(2000, 0, 90)
        slow = b.js(f"{PUSHUP}(mkFile('slow.bin', 5, 30))", timeout=120)
        info["慢网 2 Mbps"] = {"Mbps": slow["mbps"], "问一次 Mac p50/p90 毫秒": [slow["p50"], slow["p90"]], "窗口 KB": slow["win"], "完整": good(slow)}
    finally:
        _line()
        mac.hub.up_root = None
        b.close()
    rs = [info["第1轮"], info["第2轮"]]
    ok = all(r["直传 Mbps"] >= 12 and r["直传 Mbps"] > r["原来 Mbps"] * 2 for r in rs) and info["慢网 2 Mbps"]["完整"] and slow["mbps"] > 1.4 and slow["p90"] < 3500
    return ok, info


def bigup(mac):
    """大文件直传的可靠性：断线、半开、Mac 重启、刷新页面后重选都只补缺的；坏块退回；小文件先走；取消；旧 Mac 退回老办法；进度条。"""
    b, info = Browser(size=(1280, 800)), {}
    root, good = _up_begin(mac)
    log_, shots = mac.hub.up_log, Path(os.environ.get("CHAIN_SHOTS", TMP))
    row = "(document.querySelector('.upj') || {}).innerText || ''"
    parts = lambda: len(log_)      # noqa: E731
    start = lambda name, mb, seed: b.js(f"window.F = mkFile('{name}', {mb}, {seed}); window.R = null; window.E = null; window.J = hubSend(F, {{ pid: 'p1', day: '20261220' }}); J.done.then(async r => {{ window.R = {{ ...r, sha: await sha(F) }}; }}, e => {{ window.E = e.message; }}); 1")      # noqa: E731

    def began():
        return "没开始传：" + str(b.js("JSON.stringify({ hubSend: typeof hubSend, mk: typeof mkFile, J: typeof J, E: window.E, row: " + row + " })")) + f" 已收 {parts()} 块"

    def finish(tag, t=60):
        assert b.until("!!window.R || !!window.E", t), f"{tag}：没传完 " + str(b.js(row))
        r = b.js("window.R")
        assert r and good(r), f"{tag}：没成或内容不对 {b.js('window.E')}"
        return r
    try:
        login_page(b, mac)
        b.js(MKFILE)
        _line(16000, 0, 50)
        # 断开再连
        start("a.zip", 20, 1)
        assert wait(lambda: parts() > 40, 20), began()
        ctl("reset")
        time.sleep(1.5)
        ctl("reset")
        finish("断线")
        info["断线：160 块共收到"] = parts()
        info["传完的样子"] = b.js(row)
        b.shot(shots / "up-done.png")
        # 半开（睡眠、换基站）
        log_.clear()
        start("b.zip", 20, 2)
        assert wait(lambda: parts() > 40, 20), began()
        ctl("freeze")
        time.sleep(4)
        info["半开时的样子"] = b.js("[...document.querySelectorAll('.upj')].pop().innerText")
        finish("半开", 90)
        info["半开：160 块共收到"] = parts()
        # Mac 中台重启：会话没了、内存里的账也没了
        log_.clear()
        start("c.zip", 20, 3)
        assert wait(lambda: parts() > 40, 20), began()
        hbig._ups.clear()
        mac.restart()
        finish("Mac 重启", 90)
        info["Mac 重启：160 块共收到"] = parts()
        # 刷新页面，重新选同一个文件
        log_.clear()
        start("d.zip", 20, 4)
        assert wait(lambda: parts() > 60, 20), began()
        b.shot(shots / "up-going.png")
        b.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{P_PROXY}/?r=1"})
        time.sleep(1)
        assert b.until("typeof hubSend === 'function' && " + f"({ONLINE}).includes('在线')", 40), "刷新后没回到在线"
        before = parts()
        b.js(MKFILE)
        start("d.zip", 20, 4)
        finish("刷新后重选")
        info["刷新：前后各收到"] = [before, parts() - before]
        # 硬盘上有一块坏了：退回重传
        log_.clear()
        real, hit = hbig.part, []

        def corrupt(uid, i, data):
            if i == 7 and not hit:
                hit.append(1)
                data = b"\0" * len(data)
            return real(uid, i, data)
        hbig.part = corrupt
        start("e.zip", 10, 5)
        finish("坏块")
        hbig.part = real
        info["坏块：80 块共收到"] = parts()
        # 传大文件时贴一张截图：小的先到
        log_.clear()
        _line(4000, 0, 50)
        start("f.zip", 10, 6)
        assert wait(lambda: parts() > 5, 20), began()
        small = b.js(f"(async () => {{ const t = Date.now(), r = await hubSend(mkFile('截图.png', .3, 7), {{ pid: 'p1' }}).done; return [Date.now() - t, r.rel, !!window.R]; }})()")
        info["大文件途中传 0.3MB 毫秒"] = small[0]
        assert not small[2], "小文件没有先到"
        # 取消
        b.js("J.cancel(); 1")
        time.sleep(1.5)
        n = parts()
        time.sleep(1.5)
        info["取消后"] = [b.js("window.E"), parts() - n, len([x for x in os.listdir(root / "input") if x.endswith(".upload")])]
        # 传着大文件换到 Mac 的中台是旧版：退回一块等一块
        _line()
        mac.hub.old_up = True
        start("g.zip", 3, 8)
        finish("旧 Mac")
        start("h.zip", 101, 9)
        assert b.until("!!window.E", 20)
        info["旧 Mac 超过 100MB"] = b.js("window.E")
        mac.hub.old_up = False
        info["离开页面会问"] = b.js("(() => { const j = hubSend(mkFile('i.zip', 9, 10), { pid: 'p1' }); j.done.catch(() => 0); const e = new Event('beforeunload', { cancelable: true }); dispatchEvent(e); j.cancel(); return e.defaultPrevented; })()")
        names = sorted(str(x.relative_to(root)) for x in (root / "input").rglob("?.zip"))        # 只数自己传的（单字母名），别的场景也往这里传
        info["日志里逐块记了"] = sum("/api/upload/part" in x for x in mac.log_lines())
    finally:
        _line()
        mac.hub.up_root = None
        b.close()
    ok = (max(info["断线：160 块共收到"], info["Mac 重启：160 块共收到"], info["半开：160 块共收到"]) <= 160 + 130 and sum(info["刷新：前后各收到"]) <= 160 + 30
          and info["坏块：80 块共收到"] == 81 and info["取消后"] == ["已取消", 0, 0] and "旧版" in info["旧 Mac 超过 100MB"] and info["离开页面会问"]
          and info["大文件途中传 0.3MB 毫秒"] < 6000 and names == [f"input/20261220/{c}.zip" for c in "abcdeg"])
    return ok, info


def _png(w, h, rgb):
    import struct
    import zlib
    ck = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))      # noqa: E731
    row = lambda y: b"\0" + b"".join(bytes((min(255, rgb[0] + x * 90 // w), rgb[1], min(255, rgb[2] + y * 90 // h))) for x in range(w))      # noqa: E731
    return b"\x89PNG\r\n\x1a\n" + ck(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ck(b"IDAT", zlib.compress(b"".join(map(row, range(h))), 1)) + ck(b"IEND", b"")


def _fs_begin(mac):
    """两个假项目：有图、PDF、表格、文件夹。"""
    import subprocess as sp
    A, B = TMP / "fs" / "甲", TMP / "fs" / "乙"
    if not A.exists():
        for d in (A / "input/20261220", A / "input/20261218", A / "成果/效果图", B / "input/20261219"):
            d.mkdir(parents=True)
        for i, c in enumerate([(200, 120, 80), (60, 120, 170), (80, 150, 100), (150, 90, 160)]):
            (A / f"成果/效果图/立面方案{i + 1}.png").write_bytes(_png(640, 420, c))
        (A / "input/20261220/总平面图.png").write_bytes(_png(600, 600, (90, 140, 90)))
        (A / "input/20261218/面积表.csv").write_text("名称,面积\n甲,100\n")
        (B / "input/20261219/示例园区资料.rar").write_bytes(os.urandom(3000))
        (A / "AGENTS.md").write_text("# 示例项目甲\n")
        sp.run(["/usr/sbin/cupsfilter", "-i", "text/plain", "-m", "application/pdf", str(A / "AGENTS.md")], stdout=open(A / "input/20261220/设计任务书.pdf", "wb"), stderr=sp.DEVNULL)
    mac.hub.fs = {"p1": str(A), "p2": str(B)}
    mac.R.resolve = lambda pid, rel: hfiles.real(mac.hub.fs[pid], rel) if pid in mac.hub.fs else None
    return A, B


def files(mac):
    """「＋」里的文件管理器：菜单、缩略图、进出文件夹、返回键、多选进输入框、跨项目写完整路径、找文件、放大看、项目页开新会话；电脑和手机尺寸。"""
    info, ok, shots = {}, True, Path(os.environ.get("CHAIN_SHOTS", TMP))
    A, B = _fs_begin(mac)
    names = "[...document.querySelectorAll('.fm-n')].map(x => x.innerText)"
    on = lambda n: f"[...document.querySelectorAll('.fm-c')].find(x => x.title.startsWith('{n}'))"      # noqa: E731
    box = "document.querySelector('#ttxt').value"
    try:
        for tag, size in (("电脑", (1280, 800)), ("手机", (390, 844))):
            b, r = Browser(profile="fs-" + tag, size=size), {}
            hit = lambda sel: b.js(f"(() => {{ const x = {sel}; if (!x) return 'none'; const r = x.getBoundingClientRect(), e = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return !!e && (x.contains(e) || e.contains(x)) && r.right <= innerWidth + 1 && r.bottom <= innerHeight + 1; }})()")      # noqa: E731
            see = lambda expr, what, t=15: (_ for _ in ()).throw(AssertionError(f"{tag}：{what} {b.js(names)} {b.js('(document.querySelector(`.fm-none`)||{}).innerText')}")) if not b.until(expr, t) else None      # noqa: E731
            try:
                if size[0] < 500:                        # 手机没有鼠标悬停：走触屏那套样式
                    b.cdp.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})      # setEmulatedMedia 改不了 hover
                login_page(b, mac)
                b.js("LIVE.data = { agents: [{ pid: 501, remote: true, agent: 'codex', project: '示例项目甲', project_id: 'p1', cwd: %s }] }; rcOpen(501); 1" % json.dumps(str(A)))
                see("!!document.querySelector('#ttxt')", "终端没打开")
                b.js("document.querySelector('.tinp .upl-plus').click(); 1")
                r["菜单对齐"] = b.js("Math.abs(document.querySelector('.upl-menu').getBoundingClientRect().left - document.querySelector('.tinp .upl-plus').getBoundingClientRect().left) < 2")
                r["菜单"] = [b.js("[...document.querySelectorAll('.upl-menu b')].map(x => x.innerText)"), hit("document.querySelector('.upl-menu [data-a=mac]')")]
                b.shot(shots / f"fm-menu-{size[0]}.png")
                b.js("document.querySelector('.upl-menu [data-a=mac]').click(); 1")
                see(f"{names}.includes('input') && {names}.includes('成果')", "没列出文件夹")
                time.sleep(0.3)
                b.shot(shots / f"fm-top-{size[0]}.png")
                b.js(on("成果") + ".click(); 1")
                see(f"{names}.includes('效果图')", "没进文件夹")
                b.js(on("效果图") + ".click(); 1")
                see("document.querySelectorAll('.fm-t img.in').length === 4", "缩略图没出来")
                r["面包屑"] = b.js("document.querySelector('.fm-crumb').innerText.replace(/\\s+/g, ' ')")
                # 顶上的 后退 / 前进 / 上一层
                nav = lambda k: b.js(f"document.querySelector('[data-nav={k}]').click(); 1")      # noqa: E731
                able = lambda: b.js("[...document.querySelectorAll('.fm-nav button')].map(x => !x.disabled)")      # noqa: E731
                r["导航"] = [able(), hit("document.querySelector('[data-nav=up]')")]
                nav("up")
                see(f"{names}.includes('效果图') && !{names}.includes('input')", "上一层没到")
                nav("back")
                see(f"{names}.includes('立面方案1.png')", "后退没回到效果图")
                nav("back")
                see(f"{names}.includes('效果图') && !{names}.includes('input')", "第二次后退没到成果")
                r["导航"].append(able())
                nav("fwd")
                see(f"{names}.includes('立面方案1.png')", "前进没回到效果图")
                b.js("history.back(); 1")
                see(f"{names}.includes('效果图')", "系统返回没退一层")
                b.js(on("效果图") + ".click(); 1")
                see(f"{names}.includes('立面方案1.png')", "没再进去")
                r["导航"].append(able())
                r["名字居中"] = b.js("[...document.querySelectorAll('.fm-n, .fm-s')].every(x => getComputedStyle(x).textAlign === 'center')")
                time.sleep(0.3)
                # 选择圆圈：画得小，但圆圈外面一点也点得中
                r["圆圈"] = b.js("(() => { const c = document.querySelector('.fm-c .fm-ck'), r = c.getBoundingClientRect(), e = document.elementFromPoint(r.right + 5, r.bottom + 4); return [Math.round(r.width), c.contains(e)]; })()")
                for n in ("立面方案1", "立面方案3"):
                    b.js(on(n) + ".click(); 1")
                r["按钮点得到"] = [hit("document.querySelector('.fm-ok')"), hit("document.querySelector('.fm-down')"), hit("document.querySelector('.fm-x')")]
                r["底栏"] = b.js("document.querySelector('.fm-sum').innerText")
                b.shot(shots / f"fm-sel-{size[0]}.png")
                b.js(on("立面方案2") + ".querySelector('.fm-look').click(); 1")
                see("(document.querySelector('.lb img') || {}).naturalWidth > 300", "放大看没出来")
                r["放大在最上层"] = hit("document.querySelector('.lb-x')")
                b.js("document.querySelector('.lb-x').click(); 1")
                see("!document.querySelector('.lb')", "放大没关掉")
                r["关了放大还在原处"] = b.js(names).count("立面方案2.png")
                b.js("history.back(); 1")
                see(f"{names}.includes('效果图')", "返回键没回上一层")
                r["选中的还在"] = b.js("document.querySelector('.fm-sum').innerText")
                b.js(on("效果图") + ".querySelector('.fm-ck').click(); 1")
                b.js("document.querySelector('.fm-ok').click(); 1")
                see(f"({box}).includes('请看')", "没写进输入框")
                time.sleep(0.5)
                r["写进去的"] = b.js(box)
                r["终端还在"] = b.js("!!document.querySelector('.tv') && !document.querySelector('.fm')")
                # 忘了传到哪个项目：最近的里找，跨项目写完整路径
                b.js("document.querySelector('#ttxt').value = ''; document.querySelector('.tinp .upl-plus').click(); document.querySelector('.upl-menu [data-a=mac]').click(); 1")
                see(f"{names}.length > 0", "第二次没打开")
                b.js("document.querySelector('[data-tab=recent]').click(); 1")
                see(f"{names}.includes('示例园区资料.rar')", "最近里没有")
                r["PDF 缩略图"] = b.until("!!(" + on("设计任务书") + ".querySelector('img.in'))", 30)
                time.sleep(0.4)
                b.shot(shots / f"fm-recent-{size[0]}.png")
                b.js("(() => { const q = document.querySelector('.fm-q'); q.value = '园区'; q.dispatchEvent(new Event('input')); return 1; })()")
                see(f"{names}.length === 1", "没找到")
                b.js(on("示例园区") + ".click(); document.querySelector('.fm-ok').click(); 1")
                see(f"({box}).includes('示例园区')", "第二次没写进去")
                r["跨项目"] = b.js(box)
                # 关掉：✕、Esc；历史不乱，终端不会跟着关
                for how in ("document.querySelector('.fm-x').click()", "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))"):
                    b.js("document.querySelector('.tinp .upl-plus').click(); document.querySelector('.upl-menu [data-a=mac]').click(); 1")
                    see(f"{names}.includes('成果')", "再打开没内容")
                    b.js(on("成果") + ".click(); 1")
                    see(f"{names}.includes('效果图')", "没进去")
                    b.js(how + "; 1")
                    see("!document.querySelector('.fm')", "没关掉")
                    time.sleep(0.4)
                    ok = ok and b.js("!!document.querySelector('.tv')")
                b.js("history.back(); 1")
                see("!document.querySelector('.tv')", "返回键没关终端")
                # 项目页：选了带上开新会话
                b.js("location.hash = '#/p/p1'; 1")
                see("!!document.querySelector('#npFiles')", "项目页没有「文件」")
                b.js("document.querySelector('#npFiles').click(); 1")
                see(f"{names}.includes('input')", "项目页没列出")
                b.js(on("AGENTS") + ".click(); document.querySelector('.fm-ok').click(); 1")
                see("(document.querySelector('#npText') || { value: '' }).value.includes('AGENTS.md')", "没带进新会话")
                r["新会话"] = b.js("document.querySelector('#npText').value")
                # 弹窗里再开：在弹窗上面
                b.js("document.querySelector('.np .upl-plus').click(); document.querySelector('.upl-menu [data-a=mac]').click(); 1")
                see(f"{names}.includes('input')", "弹窗里没打开")
                r["在弹窗之上"] = hit("document.querySelector('.fm-x')")
                info[tag] = r
                ok = (ok and all(x is True for x in r["按钮点得到"]) and r["菜单"][1] is True and r["菜单对齐"] and r["名字居中"] and r["圆圈"] == [18 if size[0] < 500 else 16, True] and r["导航"] == [[True, False, True], True, [True, True, True], [True, False, True]] and r["放大在最上层"] is True and r["关了放大还在原处"] == 1 and r["选中的还在"].startswith("已选 2 个")
                      and r["写进去的"].splitlines() == ["请看 成果/效果图/ 里的文件：立面方案1.png、立面方案3.png", "请看 成果/ 里的文件夹：效果图/"] and r["终端还在"]
                      and r["跨项目"] == f"请看 {B}/input/20261219/ 里的文件：示例园区资料.rar" and r["PDF 缩略图"] and r["在弹窗之上"] is True and "AGENTS.md" in r["新会话"])
            finally:
                b.close()
    finally:
        mac.hub.fs, mac.R.resolve = {}, None
    return ok, info


SAVE = "window.origSave = async f => { window.SAVED = f; return true; }; 1"
GETF = """window.getF = rel => { window.R = window.E = null; const t = Date.now(); window.J = hubGet({ pid: 'p1', rel }); J.done.then(async r => { const s = await sha(r.file); window.R = { sha: s, n: r.file.name, size: r.file.size, ms: Date.now() - t }; }, e => { window.E = e.message; }); return 1; }; 1"""


def download(mac):
    """下载的可靠性：断线、半开、旁路断了、Mac 重启、刷新后接着下、坏段重取、文件中途改了、取消、开不了旁路、锁定时清掉。"""
    b, info = Browser(size=(1280, 800)), {}
    A, _ = _fs_begin(mac)
    data = os.urandom(24 * 1024 * 1024 + 333)
    (A / "大文件.zip").write_bytes(data)
    want, asked = hashlib.sha256(data).hexdigest(), []
    file_ = mac.R._file
    mac.R._file = lambda p, h: (asked.append(h.get("range")), file_(p, h))[1]
    row = "([...document.querySelectorAll('.upj')].pop() || {}).innerText || ''"
    got = "(window.J || {}).got || 0"
    dirs = "(async () => { const r = [], d = await (await navigator.storage.getDirectory()).getDirectoryHandle('hub-dl', { create: true }); for await (const [n] of d.entries()) r.push(n); return r.length; })()"

    def begin(rel="大文件.zip", mb=5):
        asked.clear()
        b.js(f"getF({json.dumps(rel)})")
        assert b.until(f"({got}) > {mb * 1048576}", 40), f"没开始下：{b.js(row)} {b.js('window.E')}"

    def finish(tag, t=90):
        assert b.until("!!window.R || !!window.E", t), f"{tag}：没下完 {b.js(row)}"
        r = b.js("window.R")
        assert r and r["sha"] == want, f"{tag}：{b.js('window.E')} {r}"
        info[tag + "：48 块多取了"] = len(asked) - 49

    def clean():
        b.js("(async () => { for (const x of document.querySelectorAll('.upj .dlj-x')) x.click(); await (await navigator.storage.getDirectory()).removeEntry('hub-dl', { recursive: true }).catch(() => 0); })()")
    try:
        login_page(b, mac)
        prep = lambda: [b.js(x) for x in (MKFILE, SAVE, GETF)]      # noqa: E731
        prep()
        slow = lambda: (ctl("rate?kbps=0&upall=20000", P_MCTL), ctl("delay?ms=40", P_MCTL))      # noqa: E731
        slow()
        begin()
        ctl("reset")
        finish("手机断线")
        info["样子"] = b.js(row)
        b.shot(Path(os.environ.get("CHAIN_SHOTS", TMP)) / "down-done.png")
        info["旁路"] = [x.no for x in mac.R.lanes.all.values() if x.alive]
        clean()
        begin()
        for x in list(mac.R.lanes.all.values())[:2]:
            x.ws.cut()
        finish("旁路断两条")
        clean()
        begin()
        ctl("freeze", P_MCTL)                        # Mac 所有连接半开（换网）
        finish("Mac 半开", 120)
        clean()
        begin()
        mac.restart()
        finish("Mac 重启")
        clean()
        begin(mb=10)
        b.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{P_PROXY}/?r=2"})
        time.sleep(1)
        assert b.until("typeof hubGet === 'function' && " + f"({ONLINE}).includes('在线')", 40), "刷新后没回到在线"
        prep()
        asked.clear()
        b.js("getF('大文件.zip')")
        finish("刷新后接着下")
        resumed = info.pop("刷新后接着下：48 块多取了")
        info["刷新后只取了"] = resumed + 49
        clean()
        # 传坏了一段：核对出来只重取那一段
        hit = []

        def bad(p, h):
            asked.append(h.get("range"))
            st, hd, d = file_(p, h)
            if h.get("range", "").startswith(f"bytes={5 * 1048576}-") and not hit:
                hit.append(1)
                d = b"\0" * len(d)
            return st, hd, d
        keep, mac.R._file = mac.R._file, bad
        asked.clear()
        b.js("getF('大文件.zip')")
        finish("坏了一段")
        mac.R._file = keep
        clean()
        # 中途 Mac 上改了文件：说清楚，不给拼起来的坏文件
        (A / "会改.zip").write_bytes(data)
        begin("会改.zip")
        (A / "会改.zip").write_bytes(data[:-1] + b"z")
        assert b.until("!!window.R || !!window.E", 60), "改了文件后没结果"
        info["中途改了"] = [b.js("window.R"), b.js("window.E")]
        clean()
        begin()
        b.js("J.cancel(); 1")
        time.sleep(2)
        n = len(asked)
        time.sleep(1.5)
        info["取消后"] = [b.js("window.E"), len(asked) - n, b.js(dirs)]
        # 旧中继开不了旁路：走主连接
        mac.R.lanes = relay.Lanes(lambda: (_ for _ in ()).throw(OSError("旧中继")))
        asked.clear()
        b.js("getF('大文件.zip')")
        finish("没有旁路")
        info["空文件"] = None
        (A / "空.txt").write_bytes(b"")
        b.js("getF('空.txt')")
        assert b.until("!!window.R || !!window.E", 20)
        info["空文件"] = b.js("window.R && window.R.size")
        info["锁定前后"] = [b.js(dirs)]
        b.js("window.confirm = () => true; document.querySelector('#rmore').click(); document.querySelector('#rmenu [data-a=lock]').click(); 1")
        assert b.until("!!document.querySelector('#gpass')", 20), "没锁定"
        info["锁定前后"].append(b.js(dirs))
    finally:
        ctl("rate?kbps=0", P_MCTL)
        ctl("delay?ms=0", P_MCTL)
        mac.R._file, mac.R.lanes = file_, relay.Lanes(mac.R._dial_lane, mac.R._lane_dead)
        mac.hub.fs, mac.R.resolve = {}, None
        b.close()
    extra = [v for k, v in info.items() if k.endswith("多取了")]
    ok = (max(extra) <= 14 and info["坏了一段：48 块多取了"] == 8 and info["刷新后只取了"] <= 41 and len(info["旁路"]) == relay.LANES and info["中途改了"][0] is None and "改过" in info["中途改了"][1]
          and info["取消后"] == ["已取消", 0, 0] and info["空文件"] == 0 and info["锁定前后"][0] > 0 and info["锁定前后"][1] == 0)
    return ok, info


def page(mac):
    """网页成果：取原件（带素材的给 zip、单文件的给 html）；「发到微信」按钮：状态没取到会补上、条数用完改成提示续聊、点了排队、用户开口后变回来。"""
    import zipfile
    from hubcore import pack
    b, info, shots = Browser(size=(390, 780)), {}, Path(os.environ.get("CHAIN_SHOTS", TMP))
    A, _ = _fs_begin(mac)
    (A / "课件" / "img").mkdir(parents=True, exist_ok=True)
    (A / "课件/index.html").write_text("<h1>示例课件</h1><img src='img/图一.png'>", encoding="utf-8")
    (A / "课件/img/图一.png").write_bytes(_png(900, 700, (90, 140, 190)))
    (A / "课件/不相干.pdf").write_bytes(b"%PDF")
    (A / "小工具.html").write_text("<h1>单文件</h1>" + "x" * 700000, encoding="utf-8")
    mac.R.resolve = lambda pid, rel, pack=False: (_bundle(mac.hub.fs[pid], rel) if pack else hfiles.real(mac.hub.fs[pid], rel))
    _bundle = pack.bundle
    st = lambda left, win=True: {"installed": True, "name": "AI 传送门", "channel": "微信", "events": [], "triage": [],      # noqa: E731
                                 "status": {"online": True, "login_state": "ok", "credential_state": "ok", "window_open": win, "reply_quota_left": left}}
    btn = "(document.querySelector('#toPortal') || {}).innerText || ''"
    item = lambda rel, i: {"id": i, "kind": "html", "title": "示例网页成果", "path": rel, "files": [rel], "status": None, "source": "Claude", "created": "2026-01-02T03:04:05Z"}      # noqa: E731

    def get(tag):
        b.js("window.SAVED = null; document.querySelector('#main [data-orig]').click(); 1")
        assert b.until("(document.querySelector('.upj.ok, .upj.bad') || {}).innerText", 40), f"{tag}：没下完"
        info[tag + " 下载条"] = b.js("document.querySelector('.upj').innerText")
        b.js("(document.querySelector('.dlj-save') || {click() {}}).click(); 1")
        assert b.until("!!window.SAVED", 10), f"{tag}：没保存 {info}"
        r = b.js("(async () => ({ n: SAVED.name, sha: [...new Uint8Array(await crypto.subtle.digest('SHA-256', await SAVED.arrayBuffer()))].map(x => x.toString(16).padStart(2, '0')).join('') }))()")
        b.js("document.querySelectorAll('.upj .dlj-x').forEach(x => x.click()); 1")
        return r
    try:
        mac.hub.portal = "fail"
        login_page(b, mac)
        b.js(SAVE)
        mac.hub.item = item("课件/index.html", "i1")
        b.js("location.hash = '#/i/p1/i1'; 1")
        assert b.until("!!document.querySelector('#main [data-orig]')", 20), "网页成果没有取原件"
        info["状态没取到时的按钮"] = b.js(btn)
        mac.hub.portal = st(9)
        assert b.until(f"({btn}) === '发到微信'", 20), "状态取到后按钮没补上：" + str(b.js(btn))
        z = get("带素材")
        f = pack.bundle(str(A), "课件/index.html")
        info["zip"] = [z["n"], z["sha"] == hashlib.sha256(Path(f).read_bytes()).hexdigest(), sorted(zipfile.ZipFile(f).namelist())]
        mac.hub.portal = "fail"
        b.js("portalLoad(); 1")
        time.sleep(1)
        info["取过又断了"] = b.js(btn)
        mac.hub.portal = st(1)
        b.js("portalLoad(); 1")
        assert b.until(f"({btn}).includes('续聊')", 10), "条数用完按钮没变"
        info["条数用完"] = b.js(btn)
        b.shot(shots / "page-quota-phone.png")
        b.js("document.querySelector('#toPortal').click(); 1")
        assert b.until(f"({btn}).includes('已排队')", 10), "点了没排队"
        info["点了以后"] = [b.js(btn), b.js("document.querySelector('#toast').textContent"), mac.hub.sent]
        b.shot(shots / "page-queued-phone.png")
        mac.hub.portal = st(10)
        assert b.until(f"({btn}) === '发到微信'", 25), "用户开口后没变回来"
        mac.hub.portal = st(8, False)
        b.js("portalLoad(); 1")
        assert b.until(f"({btn}).includes('窗口已关')", 10), "窗口关了按钮没变"
        info["窗口关了"] = b.js(btn)
        info["横向溢出"] = b.js("document.documentElement.scrollWidth - innerWidth")
        mac.hub.item = item("小工具.html", "i2")
        b.js("location.hash = '#/i/p1/i2'; 1")
        assert b.until("(document.querySelector('#main [data-orig]') || { dataset: {} }).dataset.orig?.includes('.html') && document.querySelector('#main').innerText.includes('小工具')", 20), "第二个成果没打开"
        one = get("单文件")
        info["单文件"] = [one["n"], one["sha"] == hashlib.sha256((A / "小工具.html").read_bytes()).hexdigest()]
    finally:
        mac.hub.fs, mac.R.resolve, mac.hub.item, mac.hub.portal = {}, None, None, {"installed": False}
        b.close()
    ok = (info["状态没取到时的按钮"] == "" and info["取过又断了"] == "发到微信" and info["zip"] == ["课件.zip", True, ["课件/img/图一.png", "课件/index.html"]]
          and info["单文件"] == ["小工具.html", True] and info["点了以后"][2] == 1 and "自动发出" in info["点了以后"][1] and info["横向溢出"] <= 0)
    return ok, info


def downspeed(mac):
    """下载速度：照 2026-12-19 实测（Mac 上行 1 条约 0.4 MB/s，合起来约 1 MB/s，往返约 0.36 秒），和原来一块等一块比；同时问 Mac 要多久。单独跑。"""
    b, info = Browser(size=(1280, 800)), {}
    A, _ = _fs_begin(mac)
    data = os.urandom(12 * 1024 * 1024)
    (A / "测.bin").write_bytes(data)
    want = hashlib.sha256(data).hexdigest()
    run = """(async how => { let done = false; const pings = [], t0 = Date.now();
      const p = (how === 'old' ? (async () => { const out = []; let off = 0; const n = %d; while (off < n) { const r = await fetch('/f/p1/%%E6%%B5%%8B.bin?orig=1', { headers: { Range: `bytes=${off}-${Math.min(n, off + 1048576) - 1}` } }); const x = await r.arrayBuffer(); out.push(x); off += x.byteLength; } return new File(out, 'x'); })()
        : hubGet({ pid: 'p1', rel: '测.bin' }).done.then(r => r.file)).then(f => { done = true; return f; });
      await new Promise(r => setTimeout(r, 1500));
      while (!done) { const t = Date.now(); await fetch('/api/ping'); pings.push(Date.now() - t); await new Promise(r => setTimeout(r, 500)); }
      const f = await p, ms = Date.now() - t0; pings.sort((a, b) => a - b);
      return { mbs: +(f.size / 1048576 / ms * 1000).toFixed(2), p50: pings[pings.length >> 1], p90: pings[Math.max(0, Math.ceil(pings.length * .9) - 1)], sha: await sha(f) }; })""" % len(data)
    try:
        login_page(b, mac)
        for x in (MKFILE, SAVE):
            b.js(x)
        ctl("rate?kbps=0&up=3400&upall=8400", P_MCTL)
        ctl("delay?ms=90", P_MCTL)
        ctl("delay?ms=90")
        for i in range(2):
            old, new = b.js(run + "('old')", timeout=200), b.js(run + "('new')", timeout=200)
            assert old["sha"] == want == new["sha"], "内容不一致"
            info[f"第{i + 1}轮"] = {"原来 MB/s": old["mbs"], "现在 MB/s": new["mbs"], "原来问一次 p50/p90": [old["p50"], old["p90"]], "现在问一次 p50/p90": [new["p50"], new["p90"]]}
            b.js("(async () => { await (await navigator.storage.getDirectory()).removeEntry('hub-dl', { recursive: true }); })()")
    finally:
        ctl("rate?kbps=0", P_MCTL)
        ctl("delay?ms=0", P_MCTL)
        ctl("delay?ms=0")
        mac.hub.fs, mac.R.resolve = {}, None
        b.close()
    return all(r["现在 MB/s"] >= 0.75 and r["现在 MB/s"] > 1.8 * r["原来 MB/s"] and r["现在问一次 p50/p90"][1] < 3000 for r in info.values()), info


TOP = "(() => { const x = %s, r = x.getBoundingClientRect(), e = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return !!e && x.contains(e) && r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight; })()"


def dock(mac):
    """传输悬浮圈：默认只有小圆圈；鼠标、手指拖得动，松手不误点开；位置刷新后还在、转屏不出界；收起不停下载；「取消」才停；手机取完点「保存」。"""
    info, ok = {}, True
    A, _ = _fs_begin(mac)
    data = os.urandom(16 * 1024 * 1024 + 77)
    (A / "大文件.zip").write_bytes(data)
    (A / "另一个.zip").write_bytes(data[::-1])
    want, shots = hashlib.sha256(data).hexdigest(), Path(os.environ.get("CHAIN_SHOTS", TMP))
    ring, got = "document.querySelector('.dlq-o')", "(window.J || {}).got || 0"
    try:
        for tag, size in (("电脑", (1280, 800)), ("手机", (390, 844))):
            b, r, phone = Browser(profile="dock-" + tag, size=size), {}, size[0] < 500
            mid = lambda q: b.js(f"(() => {{ const x = document.querySelector('{q}').getBoundingClientRect(); return [x.x + x.width / 2, x.y + x.height / 2]; }})()")      # noqa: E731,B023

            def ev(kind, x, y):
                if phone:                                                                             # noqa: B023
                    b.cdp.call("Input.dispatchTouchEvent", {"type": {"down": "touchStart", "move": "touchMove", "up": "touchEnd"}[kind], "touchPoints": [] if kind == "up" else [{"x": x, "y": y}]})      # noqa: B023
                else:
                    b.cdp.call("Input.dispatchMouseEvent", {"type": {"down": "mousePressed", "move": "mouseMoved", "up": "mouseReleased"}[kind], "x": x, "y": y, "button": "left", "buttons": 0 if kind == "up" else 1, "clickCount": 1})      # noqa: B023

            def drag(q, x, y):
                a = mid(q)                                                                            # noqa: B023
                ev("down", *a)
                for i in range(1, 9):
                    ev("move", a[0] + (x - a[0]) * i / 8, a[1] + (y - a[1]) * i / 8)
                ev("up", x, y)
                time.sleep(0.3)

            def tap(q):
                x = mid(q)                                                                            # noqa: B023
                ev("down", *x)
                ev("up", *x)
                time.sleep(0.3)
            is_open = "document.querySelector('.dlq').classList.contains('open')"
            try:
                if phone:
                    b.cdp.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
                login_page(b, mac)
                b.js(MKFILE), b.js(SAVE), b.js(GETF)
                b.js("window.confirm = () => (window.ASKED = 1, true); 1")
                ctl("rate?kbps=0&upall=12000", P_MCTL)
                b.js("getF('大文件.zip')")
                assert b.until(f"({got}) > 1e6 && /^[1-9]\\d*%/.test({ring}.innerText)", 40), "圆圈里没有百分比：" + str(b.js(f"({ring}||{{}}).innerText"))
                time.sleep(0.4)
                r["默认只有圆圈"] = not b.js(is_open) and b.js("document.querySelector('.dlq').offsetWidth") == 48 and b.js(TOP % ring)
                b.shot(shots / f"dock-ring-{size[0]}.png")
                drag(".dlq-o", 120, 300)
                r["拖到哪在哪"] = all(abs(p - q) < 3 for p, q in zip(mid(".dlq-o"), (120, 300)))
                r["拖完没点开"] = not b.js(is_open)
                drag(".dlq-o", size[0] + 300, -200)
                r["拖不出屏幕"] = b.js(TOP % ring)
                drag(".dlq-o", size[0] * 0.7, size[1] * 0.75)
                at = mid(".dlq-o")
                tap(".dlq-o")
                r["点开"] = b.js(is_open) and b.js(TOP % "document.querySelector('.dlq-p')")
                b.shot(shots / f"dock-open-{size[0]}.png")
                n = b.js(got)
                tap(".dlq-f")
                assert b.until(f"({got}) > {n}", 20), "收起后不动了"
                r["收起不停"] = not b.js(is_open) and not b.js("!!window.ASKED") and all(abs(p - q) < 2 for p, q in zip(mid(".dlq-o"), at))
                b.js("window.J2 = hubGet({ pid: 'p1', rel: '另一个.zip' }); J2.done.catch(() => 0); 1")
                r["两个文件的角标"] = b.until("(document.querySelector('.dlq-o > i:not([hidden])') || {}).textContent === '2'", 5)
                b.js("document.querySelectorAll('.dlj-x')[1].click(); 1")
                r["取消只停那一个"] = b.until("J2.over && !J.over && document.querySelectorAll('.dlj').length === 1", 5) and b.js("window.ASKED === 1")
                w, h = size[::-1]
                b.cdp.call("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 2, "mobile": phone})
                time.sleep(0.4)
                r["转屏不出界"] = b.js(TOP % ring)
                b.cdp.call("Emulation.setDeviceMetricsOverride", {"width": size[0], "height": size[1], "deviceScaleFactor": 2, "mobile": phone})
                ctl("rate?kbps=0", P_MCTL)
                assert b.until("!!window.R || !!window.E", 60), "没下完"
                r["内容一致"] = (b.js("window.R") or {}).get("sha") == want
                if phone:
                    assert b.until(f"{ring}.innerText === '保存'", 5), "没变成「保存」"
                    time.sleep(0.4)
                    b.shot(shots / f"dock-save-{size[0]}.png")
                    b.js("window.SAVED = null; window.origSave = async f => { window.SAVED = f; return false; }; 1")
                    tap(".dlq-o")
                    r["没存成就展开"] = b.js("!!window.SAVED") and b.js(is_open)
                    tap(".dlq-f")
                    r["没存的不清"] = b.js(f"{ring}.innerText === '保存'")
                    b.js(SAVE), b.js("window.SAVED = null; 1")
                    tap(".dlq-o")
                    r["点一下就存"] = b.js("!!window.SAVED") and not b.js(is_open)
                else:
                    r["自动保存"] = b.js("!!window.SAVED")
                r["存好显示对勾"] = b.until(f"({ring} || {{}}).innerText === '✓'", 3)
                r["自己消失"] = b.until("!document.querySelector('.dlq')", 11)
                login = "document.querySelector('#rstat')"
                b.cdp.call("Page.reload", {})
                assert b.until(f"!!{login} && ({ONLINE}).includes('在线')", 40), "刷新后没连上"
                b.js(MKFILE), b.js(SAVE), b.js(GETF)
                b.js("getF('没有这个.zip')")
                assert b.until(f"({ring} || {{}}).innerText === '!'", 20), "失败没标出来"
                time.sleep(0.4)
                r["刷新后还在原处"] = all(abs(p - q) < 2 for p, q in zip(mid(".dlq-o"), at))
                tap(".dlq-o"), tap(".dlq-f")
                r["失败的看过就清"] = b.until("!document.querySelector('.dlq')", 3)
            finally:
                info[tag] = r
                b.close()
            ok = ok and all(v is True for v in r.values())
    finally:
        ctl("rate?kbps=0", P_MCTL)
        mac.hub.fs, mac.R.resolve = {}, None
    return ok, info


def upui(mac):
    """上传的入口：网页终端里拖进一大一小、项目页「上传文件」；电脑和手机尺寸；传完写进输入框；进度条在最上层、✕ 点得到、收得掉。"""
    info, ok = {}, True
    root, _ = _up_begin(mac)
    shots = Path(os.environ.get("CHAIN_SHOTS", TMP))
    drop_ = "(() => { const d = new DataTransfer(); d.items.add(mkFile('%s.zip', 12, %d)); d.items.add(mkFile('%s.png', .2, %d)); document.querySelector('.tv').dispatchEvent(new DragEvent('drop', { dataTransfer: d, bubbles: true, cancelable: true })); return 1; })()"
    try:
        for tag, size in (("电脑", (1280, 800)), ("手机", (390, 844))):
            b = Browser(profile="chrome-" + tag, size=size)
            try:
                login_page(b, mac)
                b.js(MKFILE)
                _line(16000, 0, 50)
                b.js("LIVE.data = { agents: [{ pid: 501, remote: true, agent: 'codex', project: '测试', project_id: 'p1', cwd: '/别处' }] }; rcOpen(501); 1")
                assert b.until("!!document.querySelector('#ttxt')", 10), "终端没打开"
                b.js(drop_ % (tag + "大", 40 + size[0], tag + "小", 41 + size[0]))
                assert b.until("/%.*MB\\/s/.test((document.querySelector('.upj .dlj-s') || {}).innerText || '')", 20), "没看到速度"
                ring = b.js(TOP % "document.querySelector('.dlq-o')")          # 平时是小圆圈，点开才有明细
                b.js("document.querySelector('.dlq-o').click(); 1")
                top = b.js("(() => { const x = document.querySelector('.upj .dlj-x').getBoundingClientRect(), e = document.elementFromPoint(x.x + x.width / 2, x.y + x.height / 2); return !!e && !!e.closest('.upj') && x.right <= innerWidth; })()")
                chips = b.js("[...document.querySelectorAll('.upl-chip .upl-s')].map(x => x.innerText)")
                b.shot(shots / f"up-term-{size[0]}.png")
                assert b.until("document.querySelector('#ttxt').value.includes('我上传了文件到')", 40), "输入框没写上"
                said = b.js("document.querySelector('#ttxt').value")
                b.js("document.querySelector('.upj .dlj-x').click(); 1")
                gone = b.js("!document.querySelector('.dlq')")
                top = top and ring
                info[tag] = {"在最上层": top, "小条": chips, "输入框": said, "收得掉": gone}
                ok = ok and top and gone and f"{tag}大.zip、{tag}小.png" in said and str(root) in said
                # 项目页的「上传文件」：拦下选文件的框，直接给它文件
                b.js("document.querySelector('#tback').click(); 1")          # 返回是 history.back()：等终端真关了再跳，不然会被它冲掉
                assert b.until("!document.querySelector('#ttxt')", 10), "终端没关掉"
                b.js("location.hash = '#/p/p1'; 1")
                assert b.until("!!document.querySelector('#npUpBtn')", 15), "项目页没有上传按钮"
                b.js("""(() => { const c = HTMLInputElement.prototype.click; HTMLInputElement.prototype.click = function () { if (this.type !== 'file') return c.call(this);
                  const d = new DataTransfer(); for (const x of window.PICK) d.items.add(x); this.files = d.files; this.onchange(); }; window.PICK = [mkFile('页面大.zip', 9, 91), mkFile('页面小一.txt', .1, 92), mkFile('页面小二.txt', .1, 93)];
                  document.querySelector('#npUpBtn').click(); return 1; })()""")
                assert b.until("(document.querySelector('.upj') || {innerText: ''}).innerText.includes('校验通过')", 40), "项目页没传完"
                info[tag]["项目页"] = [b.until("!document.querySelector('.np-bar')", 5), sorted(x.name for x in (root / "input").rglob("页面*"))]
                ok = ok and info[tag]["项目页"][0]
            finally:
                _line()
                b.close()
    finally:
        mac.hub.up_root = None
    return ok and len(info["手机"]["项目页"][1]) == 6, info


SCENARIOS = {"page": page, "files": files, "download": download, "downspeed": downspeed, "dock": dock, "upui": upui, "bigup": bigup, "upspeed": upspeed, "drop": drop, "s12": s12, "s12old": lambda mac: s12(mac, None), "s12m": s12m, "web": web, "text": text, "boot": boot, "cache": cache, "link": link, "resume": resume, "push": push, "bulk": bulk, "pics": pics, "update": update}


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
