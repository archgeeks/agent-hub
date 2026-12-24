"""用假数据测：登记、归属、入库范围、增量、搜索、收入、改名、服务安全。

运行：python3 tests/test_hub.py
"""
import datetime
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lib"))

import fixtures  # noqa: E402

BASE = Path(tempfile.mkdtemp(prefix="hubtest_"))
ENV, P = fixtures.build(BASE)
os.environ.update(ENV)

from hubcore import db as hdb, indexer, server  # noqa: E402


def sessions(db):
    return {r["key"]: dict(r) for r in db.execute("select * from sessions where title is not null")}


def proj_of(db, key):
    return db.execute("select p.* from sessions s join projects p on p.id=s.project_id where s.key=?", (key,)).fetchone()


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = hdb.connect()
        cls.r = indexer.scan(cls.db)

    def test_1_counts_and_projects(self):
        self.assertEqual(self.r["errors"], [])
        s = sessions(self.db)
        self.assertEqual(sorted(s), sorted(["claude:c1", "claude:c2", "codex:t1", "codex:t2", "antigravity:g1"]))
        a = json.loads((P["a"] / ".hub" / "project.json").read_text())
        self.assertEqual(proj_of(self.db, "claude:c1")["id"], a["id"])      # 子目录启动也归到项目根
        self.assertEqual(proj_of(self.db, "codex:t2")["id"], a["id"])
        self.assertEqual(proj_of(self.db, "antigravity:g1")["id"], a["id"])  # URL 编码的路径
        self.assertEqual(proj_of(self.db, "codex:t1")["kind"], "pending")
        self.assertFalse((P["b"] / ".hub").exists())                         # 待确认的不写文件
        self.assertEqual(proj_of(self.db, "claude:c2")["id"], "bucket:tmp")

    def test_2_content_scope(self):
        rows = self.db.execute("select role, text from messages where key='claude:c1' order by seq").fetchall()
        texts = " ".join(r["text"] for r in rows)
        for bad in ("不该入库的思考", "不该入库的工具输出", "子 agent 的话", "系统注入的内容"):
            self.assertNotIn(bad, texts)
        self.assertEqual([r["role"] for r in rows], ["note", "user", "assistant", "tool"])
        self.assertEqual(rows[0]["text"], "/effort high")
        s = sessions(self.db)
        self.assertEqual(s["claude:c1"]["title"], "庭院日照分析")
        self.assertEqual(s["claude:c1"]["n_user"], 1)
        files = self.db.execute("select path, action from files where key='claude:c1'").fetchall()
        self.assertEqual([(Path(f["path"]).name, f["action"]) for f in files], [("a.py", "写入")])
        cx = " ".join(r["text"] for r in self.db.execute("select text from messages where key='codex:t1'"))
        self.assertNotIn("不入库", cx)
        self.assertIn("命令 · python3 build.py", cx)
        self.assertEqual(s["codex:t2"]["title"], "甲项目面积统计")
        t2 = [r["text"] for r in self.db.execute("select text from messages where key='codex:t2' order by seq")]
        self.assertEqual(t2, ["统计甲项目的面积", "合计 2599 平方米"])          # 环境说明被跳过
        g = self.db.execute("select role, text from messages where key='antigravity:g1' order by seq").fetchall()
        self.assertEqual([(r["role"], r["text"]) for r in g][:3], [
            ("user", "做一个景观方案的任务拆解"), ("assistant", "好的，先定景观轴线。\n\n轴线定了。"), ("user", "加上婚宴草坪")])
        self.assertEqual([r["role"] for r in g][3:], ["assistant", "doc"])
        self.assertEqual(s["antigravity:g1"]["n_user"], 2)
        self.assertNotIn("不读", " ".join(r["text"] for r in g))
        self.assertIsNone(s["antigravity:g1"]["resume"])

    def test_3_search(self):
        hits = indexer.search(self.db, "日照分析")
        self.assertEqual([h["key"] for h in hits], ["claude:c1"])
        self.assertTrue(any("\x02日照分析\x03" in x["snippet"] for x in hits[0]["hits"]))
        self.assertEqual({h["key"] for h in indexer.search(self.db, "日照")}, {"claude:c1"})   # 两个字
        self.assertEqual({h["key"] for h in indexer.search(self.db, "炭木深檐 立面")}, {"codex:t1"})
        self.assertEqual({h["key"] for h in indexer.search(self.db, "婚宴草坪")}, {"antigravity:g1"})
        self.assertEqual(indexer.search(self.db, "不该入库"), [])

    def test_4_incremental(self):
        before = self.db.execute("select count(*) from messages where key='claude:c1'").fetchone()[0]
        fixtures._jl(P["claude_c1"], [fixtures.claude_user("再加一个夏至的对比", str(P["a"]), "2026-11-20T05:00:00Z")])
        r = indexer.scan(self.db)
        self.assertEqual(r["stats"].get("indexed"), 1)
        after = self.db.execute("select count(*) from messages where key='claude:c1'").fetchone()[0]
        self.assertEqual(after, before + 1)
        self.assertEqual(sessions(self.db)["claude:c1"]["n_user"], 2)
        self.assertEqual(indexer.scan(self.db)["stats"].get("indexed", 0), 0)       # 没变化就不重读
        full = indexer.scan(self.db, full=True)
        self.assertEqual(full["stats"]["indexed"], 5)
        self.assertEqual(self.db.execute("select count(*) from messages where key='claude:c1'").fetchone()[0], after)

    def test_5_confirm_pending(self):
        from hubcore import projects
        projects.confirm_pending(str(P["b"]))
        indexer.scan(self.db)
        p = proj_of(self.db, "codex:t1")
        self.assertEqual(p["kind"], "project")
        self.assertEqual(p["id"], json.loads((P["b"] / ".hub" / "project.json").read_text())["id"])

    def test_6_moved_project(self):
        pid = proj_of(self.db, "claude:c1")["id"]
        new = P["a"].with_name("甲项目改名")
        P["a"].rename(new)
        try:
            indexer.scan(self.db, full=True)
            self.assertEqual(proj_of(self.db, "claude:c1")["id"], pid)     # 旧路径按历史表找回
            self.assertEqual(proj_of(self.db, "codex:t2")["id"], pid)
        finally:
            new.rename(P["a"])
            indexer.scan(self.db)


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        hub = server.Hub(Path(ENV["HUB_HOME"]) / "server.db", scan_interval=0)
        hub.scan()
        cls.srv = server.Web(("127.0.0.1", 0), None)
        cls.port = cls.srv.server_address[1]
        cls.srv.RequestHandlerClass = server.make_handler(hub, cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def req(self, path, body=None, headers=None, host=None):
        h = {"Host": host or f"127.0.0.1:{self.port}", **(headers or {})}
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_burst(self):
        """浏览器一次开十几个连接：服务正忙、还没来得及接时也要能排上队，不能拒绝（脚本缺一个页面就卡住）。"""
        import socket
        srv, socks = server.Web(("127.0.0.1", 0), None), []          # 故意不开始接
        try:
            for _ in range(40):
                socks.append(socket.create_connection(srv.server_address, timeout=2))
            for s in socks:                                           # 被拒的连接一读就报错
                s.setblocking(False)
                with self.assertRaises(BlockingIOError):
                    s.recv(1)
        finally:
            for s in socks:
                s.close()
            srv.server_close()

    def test_api(self):
        code, body = self.req("/api/overview")
        self.assertEqual(code, 200)
        self.assertEqual(sum(json.loads(body)["totals"].values()), 5)
        code, body = self.req("/api/search?q=" + urllib.parse.quote("日照"))
        self.assertEqual([h["key"] for h in json.loads(body)], ["claude:c1"])
        code, body = self.req("/api/session/claude:c1")
        self.assertEqual(json.loads(body)["session"]["title"], "庭院日照分析")
        code, body = self.req("/")
        self.assertIn("中台", body.decode())

    def test_guards(self):
        self.assertEqual(self.req("/api/overview", host="evil.example:80")[0], 403)    # 防 DNS 重绑定
        self.assertEqual(self.req("/api/scan", body={})[0], 403)                       # 缺 X-Hub 头
        self.assertEqual(self.req("/api/scan", body={}, headers={"X-Hub": "1", "Content-Type": "application/json"})[0], 200)
        self.assertEqual(self.req("/../lib/hub_cli.py")[0], 404)
        self.assertEqual(self.req("/api/reveal", body={"path": "/etc"}, headers={"X-Hub": "1"})[0], 400)

    def test_remote_routes(self):
        self.assertEqual(self.req("/api/live/send", body={"pid": 1, "keys": ["1"]})[0], 403)          # 缺 X-Hub 头
        self.assertEqual(self.req("/api/live/send", body={"pid": 1, "keys": ["1"]}, headers={"X-Hub": "1"})[0], 400)
        self.assertEqual(self.req("/api/live/screen?pid=1")[0], 404)
        self.assertEqual(self.req("/api/live/screen?pid=1", host="evil.example:80")[0], 403)


FAKE_AGENT = r'''#!/usr/bin/env python3
import fcntl, os, struct, sys, termios, tty
log = open(os.environ["FAKE_LOG"], "a", buffering=1)
if not os.isatty(0):
    print("DIRECT", sys.argv[1:])
    sys.exit(0)
log.write("ARGV %r HUBRUN %s\n" % (sys.argv[1:], os.environ.get("HUB_RUN", "")))
tty.setraw(0)
os.write(1, b"\x1b[?2004hREADY\r\n")
while True:
    b = os.read(0, 4096)
    if not b:
        break
    log.write("IN %r\n" % b)
    if b == b"s":
        r, c = struct.unpack("hh", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8)[:4])
        log.write("SIZE %d %d\n" % (r, c))
    if b == b"q":
        break
sys.exit(3)
'''


class Remote(unittest.TestCase):
    """遥控：hub run 透明包装（送键、多行粘贴、窗口缩放、退出码、不挡路）+ 在线面板对回标签、送键校验。"""

    @classmethod
    def setUpClass(cls):
        from hubcore import remote
        cls.remote = remote
        cls.bin = BASE / "fakebin"
        cls.bin.mkdir(exist_ok=True)
        f = cls.bin / "claude"
        f.write_text(FAKE_AGENT)
        f.chmod(0o755)
        cls.hub_run = HERE.parent / "lib" / "hub_run.py"

    def setUp(self):
        self.log = BASE / f"fake-{self._testMethodName}.log"
        self.log.unlink(missing_ok=True)

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items() if k != "HUB_RUN"}      # 跑测试的终端本身可能就在包装里
        e.update(PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_LOG=str(self.log), **extra)
        return e

    def spawn(self, env, *args):
        import pty
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.execve(sys.executable, [sys.executable, "-s", str(self.hub_run), *args], env)
            finally:
                os._exit(99)
        out = bytearray()

        def drain():
            while True:
                try:
                    b = os.read(fd, 4096)
                except OSError:
                    break
                if not b:
                    break
                out.extend(b)
        threading.Thread(target=drain, daemon=True).start()
        return pid, fd, out

    def wait_for(self, fn, timeout=8):
        import time
        end = time.time() + timeout
        while time.time() < end:
            v = fn()
            if v:
                return v
            time.sleep(0.05)
        self.fail("等不到")

    def logtext(self):
        return self.log.read_text() if self.log.exists() else ""

    def got(self):
        import ast
        return b"".join(ast.literal_eval(x[3:]) for x in self.logtext().splitlines() if x.startswith("IN "))

    def finish(self, pid, fd):
        import time
        time.sleep(0.2)
        os.write(fd, b"q")
        for _ in range(100):
            p, st = os.waitpid(pid, os.WNOHANG)
            if p:
                os.close(fd)
                return os.waitstatus_to_exitcode(st)
            time.sleep(0.1)
        os.kill(pid, 9)
        self.fail("包装没有跟着 agent 退出")

    def test_1_wrapper(self):
        import fcntl, struct, termios, time
        call = self.remote.call
        pid, fd, out = self.spawn(self.env(), "claude", "--plugin-dir", "x y")
        reg = self.remote.RUN_DIR / f"{pid}.json"
        d = json.loads(self.wait_for(lambda: reg.exists() and reg.read_text()))
        self.assertEqual((d["agent"], d["pid"]), ("claude", pid))
        self.assertNotEqual(d["outer"], d["inner"])
        self.assertEqual(os.stat(d["sock"]).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.remote.RUN_DIR).st_mode & 0o777, 0o700)
        self.wait_for(lambda: b"READY" in out)                                   # 输出原样转给外层终端
        self.assertTrue(self.wait_for(lambda: call(d["sock"], {"op": "ping"})["paste"]))   # 认出 agent 开了括号粘贴
        self.assertIn(f"ARGV ['--plugin-dir', 'x y'] HUBRUN {pid}", self.logtext())
        os.write(fd, "你好".encode())                                             # 键盘照常
        time.sleep(0.2)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))   # 窗口缩放跟随
        time.sleep(0.3)
        os.write(fd, b"s")
        self.wait_for(lambda: "SIZE 40 120" in self.logtext())
        self.assertEqual(call(d["sock"], {"op": "keys", "keys": ["down", "2", "esc", "shift-tab"]}), {"ok": True})
        r = call(d["sock"], {"op": "text", "text": "第一行\n第二行\x1b[201~坏", "submit": True})
        self.assertEqual(r, {"ok": True, "paste": True})
        self.assertTrue(call(d["sock"], {"op": "text", "text": "继续", "submit": True})["ok"])
        for bad in ({"op": "keys", "keys": ["ctrl-c"]}, {"op": "keys", "keys": []}, {"op": "text", "text": "\x1b\x1b "},
                    {"op": "text", "text": "x" * 20001}, {"op": "rm"}):
            self.assertFalse(call(d["sock"], bad)["ok"], bad)
        self.wait_for(lambda: self.got().endswith("继续\r".encode()))
        g = self.got()
        self.assertIn("你好".encode(), g)
        self.assertIn(b"\x1b[B2\x1b\x1b[Z", g)
        self.assertIn(b"\x1b[200~" + "第一行\n第二行[201~坏".encode() + b"\x1b[201~\r", g)   # 夹带的 Esc 被滤掉
        self.assertEqual(self.finish(pid, fd), 3)                                 # 退出码原样带出
        self.assertFalse(reg.exists())
        self.assertFalse(os.path.exists(d["sock"]))

    def test_2_not_in_way(self):
        import subprocess
        r = subprocess.run([sys.executable, "-s", str(self.hub_run), "claude", "-p", "hi"], env=self.env(),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        self.assertIn("DIRECT ['-p', 'hi']", r.stdout)                           # 不是终端：直接运行
        self.assertEqual(list(self.remote.RUN_DIR.glob("*.json")), [])
        r = subprocess.run([sys.executable, "-s", str(self.hub_run), "no-such-agent-x"], env=self.env(),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 127)
        pid, fd, out = self.spawn(self.env(HUB_RUN="1"), "claude")              # 已经在包装里：不再套一层
        self.wait_for(lambda: "ARGV" in self.logtext())
        self.assertIn("HUBRUN 1", self.logtext())
        self.assertFalse((self.remote.RUN_DIR / f"{pid}.json").exists())
        self.assertEqual(self.finish(pid, fd), 3)

    @unittest.skipUnless(sys.platform == "darwin", "要 macOS 的 osacompile")
    def test_1a_terminal_script_compiles(self):
        """新开 Terminal 的脚本能编译（只编译不运行，不开窗口）；命令里的引号、反斜杠不破坏脚本。"""
        import subprocess, tempfile
        from hubcore import server
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run(["osacompile", "-o", d + "/x.scpt", "-e", server.terminal_script('cd \'/a "b"\' && echo "\\x"')],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_1b_attach_stream(self):
        """网页终端：回放 + 实时输出、键盘输入、手机改窄、本机一动就让回、agent 退出时通知。"""
        import fcntl, socket as so, struct, termios, time
        rf = self.remote.recv_frame
        pid, fd, out = self.spawn(self.env(), "claude")
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        reg = self.remote.RUN_DIR / f"{pid}.json"
        d = json.loads(self.wait_for(lambda: reg.exists() and reg.read_text()))
        self.wait_for(lambda: b"READY" in out)
        c = so.socket(so.AF_UNIX, so.SOCK_STREAM)
        c.connect(d["sock"])
        c.sendall(json.dumps({"op": "attach", "size": {"rows": 30, "cols": 50}}).encode() + b"\n")
        line = b""
        while not line.endswith(b"\n"):
            line += c.recv(1)
        head = json.loads(line)
        self.assertEqual((head["ok"], head["rows"], head["cols"]), (True, 30, 50))  # 回话报的就是生效的（手机的）大小
        c.settimeout(0.6)                                                            # 手机按新宽度接上：旧宽度下的输出不回放
        got = []                                                                     # （按 120 列画的回放到 50 列会错位，2026-12-05）
        try:
            while True:
                got.append(rf(c))
        except (OSError, EOFError):
            pass
        c.settimeout(None)
        self.assertFalse(any(t == b"O" and b"READY" in p for t, p in got))
        self.remote.send_frame(c, b"I", b"s")                                       # 网页终端的键盘输入
        self.wait_for(lambda: "SIZE 30 50" in self.logtext())                       # agent 看到的是手机的大小
        time.sleep(0.2)
        os.write(fd, b"s")                                                          # 本机一动：让回本机大小
        self.wait_for(lambda: "SIZE 40 120" in self.logtext())
        self.remote.send_frame(c, b"R", json.dumps({"rows": 25, "cols": 60}).encode())
        time.sleep(0.2)
        self.remote.send_frame(c, b"D")                                             # 断开：也让回本机
        c.close()
        time.sleep(0.3)
        os.write(fd, b"s")
        self.wait_for(lambda: self.logtext().rstrip().endswith("SIZE 40 120"))
        c = so.socket(so.AF_UNIX, so.SOCK_STREAM)                                   # 再接一个，等 agent 退出
        c.connect(d["sock"])
        c.sendall(b'{"op": "attach"}\n')
        c.settimeout(10)
        while not c.recv(1) == b"\n":
            pass
        seen = []
        self.assertEqual(self.finish(pid, fd), 3)
        try:
            while True:
                seen.append(rf(c)[0])
        except (EOFError, OSError):
            pass
        self.assertIn(b"X", seen)

    def test_1c_local_stream(self):
        """本机中台页面的网页终端：/api/live/stream（SSE）出彩色原样输出，/api/live/term 送输入（要 X-Hub）、断开。"""
        import base64, http.client, time
        from hubcore import server
        pid, fd, out = self.spawn(self.env(), "claude")
        reg = self.remote.RUN_DIR / f"{pid}.json"
        d = json.loads(self.wait_for(lambda: reg.exists() and reg.read_text()))
        self.wait_for(lambda: b"READY" in out)
        srv = None
        try:
            srv, hub = server.serve(port=8782, initial_scan=False, live_interval=0)        # 8782/8783：别和其他测试的端口撞（8790 有用户自己的服务）
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            hub.live.runs = {4242: {"sock": d["sock"], "proto": 2}}
            c = http.client.HTTPConnection("127.0.0.1", 8782, timeout=10)
            c.request("GET", "/api/live/stream?pid=1")
            self.assertEqual(c.getresponse().status, 404)                          # 不是 hub run 的
            c = http.client.HTTPConnection("127.0.0.1", 8782, timeout=10)
            c.request("GET", "/api/live/stream?pid=4242")                          # Mac 原宽：同宽，照常回放
            r = c.getresponse()
            self.assertTrue(r.getheader("Content-Type").startswith("text/event-stream"))

            def msg():
                while True:
                    line = r.fp.readline()
                    if not line:
                        return None
                    if line.startswith(b"data: "):
                        return json.loads(line[6:])
            sid = msg()["h"]["id"]
            m = msg()
            self.assertEqual(m["h"]["t"], "attached")
            m = msg()
            self.assertEqual(m["h"]["t"], "out")
            self.assertIn(b"READY", base64.b64decode(m["b"]))
            post = lambda b, hdr={"X-Hub": "1"}: urllib.request.urlopen(urllib.request.Request(
                "http://127.0.0.1:8782/api/live/term", data=json.dumps(b).encode(), method="POST",
                headers={"Content-Type": "application/json", **hdr}), timeout=5)
            with self.assertRaises(urllib.error.HTTPError):
                post({"id": sid, "t": "input", "data": base64.b64encode(b"x").decode()}, {})   # 没有 X-Hub
            post({"id": sid, "t": "input", "data": base64.b64encode(b"s").decode()})
            self.wait_for(lambda: "SIZE " in self.logtext())                        # 输入到了
            post({"id": sid, "t": "detach"})
            end = time.time() + 5
            while time.time() < end and msg() is not None:
                pass
            self.wait_for(lambda: not hub.terms)                                    # 断开后登记清掉
        finally:
            if srv:
                srv.shutdown(); srv.server_close()
            self.finish(pid, fd)

    def test_3_text_encoding(self):
        enc = self.remote.encode_text
        self.assertEqual(enc("继续", True), "继续".encode())                      # 一行照打字送
        self.assertEqual(enc("a\r\nb", True), b"\x1b[200~a\nb\x1b[201~")
        self.assertEqual(enc("a\nb", False), b"a b")                              # 没开括号粘贴：不让换行提前提交
        self.assertEqual(enc("a\x1b[31mb\x07", True), b"a[31mb")

    def test_3b_agy_option_chars(self):
        """agy 不许把中文左引号当成 Option+[；用户自己设过就不改；别家不加。"""
        from unittest import mock
        K = "AGY_CLI_MAC_OPTION_AS_ALT"
        for cmd, preset, want in (("agy", None, "0"), ("/x/agy", None, "0"), ("agy", "1", "1"), ("claude", None, None)):
            env = {"HUB_RUN": "1", **({K: preset} if preset else {})}
            with mock.patch.dict(os.environ, env), mock.patch.object(self.remote, "_direct", side_effect=SystemExit):
                if not preset:
                    os.environ.pop(K, None)
                with self.assertRaises(SystemExit):
                    self.remote.run([cmd])
                self.assertEqual(os.environ.get(K), want)

    def test_4_live_mapping_and_send(self):
        from hubcore import live, config
        fs = FakeSys()
        fs.ps = [{"pid": 500, "ppid": 1, "tty": "ttys010", "comm": "Python"},
                 {"pid": 501, "ppid": 500, "tty": "ttys020", "comm": "claude"},
                 {"pid": 600, "ppid": 1, "tty": "ttys011", "comm": "codex"}]
        fs.tabs = {"ttys010", "ttys011"}
        fs.wraps = [{"pid": 500, "child": 501, "agent": "claude", "outer": "ttys010", "inner": "ttys020", "sock": "/x.sock"}]
        fs.screens = {"ttys010": "第一行\n❯ 1. Yes   \n\n\n"}
        L = live.Live(system=fs, clock=lambda: 1_800_000_000.0, notify_enabled=False)
        es = {e["pid"]: e for e in L.tick()}
        self.assertEqual((es[501]["tty"], es[501]["remote"], es[501]["jumpable"]), ("ttys010", True, True))
        self.assertFalse(es[600]["remote"])
        s = L.screen(501)
        self.assertEqual((s["ok"], s["text"]), (True, "第一行\n❯ 1. Yes"))
        self.assertFalse(L.screen(600)["ok"])
        self.assertIsNone(L.screen(999))
        self.assertFalse(L.send(600, keys=["1"])["ok"])                          # 不是经 hub run 启动的
        self.assertFalse(L.send(501, keys=["rm"])["ok"])
        self.assertFalse(L.send(501)["ok"])
        self.assertFalse(L.send(501, text="x" * 20001)["ok"])
        self.assertFalse(getattr(fs, "sends", []))
        self.assertTrue(L.send(501, keys=["2"])["ok"])
        self.assertTrue(L.send(501, text="继续干", submit=True)["ok"])
        self.assertEqual(fs.sends, [("/x.sock", {"op": "keys", "keys": ["2"]}),
                                    ("/x.sock", {"op": "text", "text": "继续干", "submit": True})])
        log = (Path(config.HUB_HOME) / "logs" / "remote.log").read_text()
        self.assertIn("keys=2", log)
        self.assertNotIn("继续干", log)                                           # 日志只记字数，不记内容
        # 关闭会话（2026-12-07）：经包装送两下 Ctrl+C → 退出 → 关它的 Terminal 窗口；不是经包装的发中断信号；不退出就报告
        t = [0.0]
        L.clock, L.sleep = (lambda: t[0]), (lambda d: t.__setitem__(0, t[0] + d))
        fs.dead, fs.sigs, fs.closed = set(), [], []
        fs.alive = lambda pid: pid not in fs.dead
        fs.signal = lambda pid, sig: fs.sigs.append((pid, sig)) or True
        fs.close_tab = lambda tty: fs.closed.append(tty) or "closed"
        fs.sends = []
        real_send = fs.send
        fs.send = lambda sock, req: (fs.dead.add(501) if req.get("op") == "quit" else None) or real_send(sock, req)
        r = L.close(501)
        self.assertEqual((r["ok"], r["forced"], r["tab"]), (True, False, "closed"))
        self.assertEqual((fs.sends, fs.closed, fs.sigs), ([("/x.sock", {"op": "quit"})], ["ttys010"], []))
        import signal as S
        r = L.close(600)                                                         # 不退：两轮 Ctrl+C（中断信号）+ 结束信号，仍不退 → 报告
        self.assertFalse(r["ok"])
        self.assertEqual([g for _, g in fs.sigs], [S.SIGINT, S.SIGINT, S.SIGINT, S.SIGINT, S.SIGTERM])
        self.assertEqual(fs.closed, ["ttys010"])                                 # 没退就不关窗口
        fs.sigs.clear()
        fs.signal = lambda pid, sig: (fs.dead.add(pid) if sig == S.SIGTERM else None) or fs.sigs.append((pid, sig)) or True
        r = L.close(600)                                                         # 结束信号后退出：算关掉了，标「强制」
        self.assertEqual((r["ok"], r["forced"]), (True, True))
        self.assertFalse(L.close(999)["ok"])
        self.assertIn("close via=web pid=501", (Path(config.HUB_HOME) / "logs" / "remote.log").read_text())


class RelayLink(unittest.TestCase):
    """远程中继（Mac 一侧）：配对只交哈希、应用锁（密码登录、连错锁死、会话钥匙过期）、端到端加密、防重放、
    加密通道白名单和 10MB 文件规则、只接经 hub run 启动的终端。"""
    PW = "测试密码12345"

    def setUp(self):
        import time
        from hubcore import live, relay, e2e
        self.relay_mod, self.e2e, self.time = relay, e2e, time
        relay._save(relay.CFG, {"url": "https://hub.example.com", "mac_token": "t", "enabled": True})
        relay._save(relay.DEVS, {})
        relay.set_password(self.PW)
        fs = self.fs = FakeSys()
        fs.ps = [{"pid": 501, "ppid": 500, "tty": "ttys020", "comm": "claude"}, {"pid": 600, "ppid": 1, "tty": "ttys011", "comm": "codex"}]
        fs.tabs = {"ttys010", "ttys011"}
        fs.wraps = [{"pid": 500, "child": 501, "agent": "claude", "outer": "ttys010", "inner": "ttys020", "sock": "/x.sock"}]
        self.L = live.Live(system=fs, clock=lambda: 1_800_000_000.0, notify_enabled=False)
        self.L.tick()
        self.sent, self.api_calls = [], []
        self.files = Path(tempfile.mkdtemp(dir=BASE))

        def api(m, p, body):
            self.api_calls.append((m, p))
            return 200, "application/json", b'{"ok": true, "base": "http://127.0.0.1:8766/"}'
        self.R = relay.Relay(self.L, transport=self.sent.append, api=api,
                             resolve=lambda pid, rel: str(self.files / rel) if (self.files / rel).is_file() else None)
        self.R.state = "online"

    def pair(self):
        d, tok, s, salt = self.R.pair()["url"].split("#pair=")[1].split(".")
        return d, tok, self.e2e.unb64u(s), self.e2e.unb64u(salt)

    def to_dev(self, d):
        """发给设备 d 的各条：(模式, 内容)。"""
        out = []
        for head, payload in (self.relay_mod.parse(x) for x in self.sent):
            if head.get("to") == d:
                out.append((payload[:1], payload[1:]))
        return out

    def login(self, d, s, salt, pw=None):
        p = self.relay_mod.pw_derive(pw or self.PW, salt)
        box = self.e2e.Box(self.relay_mod.kpw(s, p))
        n = len(self.to_dev(d))
        env = box.seal(b"d2m:" + d.encode(), self.e2e.pack({"t": "login", "dn": "n0", "name": "测试手机"}))
        self.R._on_frame(self.relay_mod.frame({"from": d}, b"P" + env))
        for mode, body in self.to_dev(d)[n:]:
            if mode == b"P":
                h, _ = self.e2e.unpack(box.open(b"m2d:" + d.encode(), body))
                return self.e2e.Box(self.e2e.unb64u(h["ks"]))
            if mode == b"X":
                return json.loads(body)

    def dev_send(self, d, box, head, body=b""):
        env = box.seal(b"d2m:" + d.encode(), self.e2e.pack(head, body))
        self.R._on_frame(self.relay_mod.frame({"from": d}, b"S" + env))

    def mac_msgs(self, d, box):
        return [self.e2e.unpack(box.open(b"m2d:" + d.encode(), b)) for m, b in self.to_dev(d) if m == b"S"]

    def session(self):
        d, tok, s, salt = self.pair()
        ks = self.login(d, s, salt)
        self.dev_send(d, ks, {"t": "hello", "dn": "n1"})
        sn = self.mac_msgs(d, ks)[-1][0]["sn"]
        self.sent.clear()
        return d, ks, sn

    def test_pair_login_session(self):
        import hashlib
        d, tok, s, salt = self.pair()
        offer = self.relay_mod.parse(self.sent[-1])[0]
        self.assertEqual((offer["ctl"], offer["d"]), ("pair-offer", d))
        self.assertEqual(offer["th"], hashlib.sha256(tok.encode()).hexdigest())     # 中继只拿到通行码的哈希
        self.assertNotIn(self.e2e.b64u(s), json.dumps(offer))                        # 半把钥匙不经中继
        cfg = self.relay_mod._load(self.relay_mod.CFG, {})
        self.assertNotIn(self.PW, json.dumps(cfg))                                   # Mac 上不存密码原文
        ks = self.login(d, s, salt)
        self.assertIsInstance(ks, self.e2e.Box)
        self.dev_send(d, ks, {"t": "hello", "dn": "n1"})
        h, _ = self.mac_msgs(d, ks)[-1]
        self.assertEqual((h["t"], h["dn"]), ("hello", "n1"))
        sn = h["sn"]
        self.sent.clear()
        self.dev_send(d, ks, {"t": "live", "sn": sn, "seq": 1})
        (h, _), = self.mac_msgs(d, ks)
        self.assertEqual([a["pid"] for a in h["agents"] if a["remote"]], [501])
        self.sent.clear()
        self.dev_send(d, ks, {"t": "live", "sn": sn, "seq": 1})                     # 重放：序号没增
        self.dev_send(d, ks, {"t": "live", "sn": "别的会话", "seq": 9})              # 会话编号不对
        self.R._on_frame(self.relay_mod.frame({"from": "0123456789abcdef"}, b"S" + b"x" * 60))   # 不认识的设备
        self.assertEqual(self.mac_msgs(d, ks), [])
        self.dev_send(d, ks, {"t": "attach", "sn": sn, "seq": 2, "pid": 600})        # 不是经 hub run 启动的
        self.assertEqual(self.mac_msgs(d, ks)[-1][0]["t"], "error")
        self.sent.clear()
        self.dev_send(d, ks, {"t": "keys", "sn": sn, "seq": 3, "pid": 501, "keys": ["rm"]})
        self.dev_send(d, ks, {"t": "keys", "sn": sn, "seq": 4, "pid": 501, "keys": ["2"]})
        self.assertEqual([h["ok"] for h, _ in self.mac_msgs(d, ks)], [False, True])
        self.assertEqual(self.fs.sends, [("/x.sock", {"op": "keys", "keys": ["2"]})])
        self.sent.clear()                                                             # 文字带 tid：回执原样带回（页面靠它放回没送到的字）
        self.dev_send(d, ks, {"t": "text", "sn": sn, "seq": 5, "pid": 501, "text": "你好", "submit": True, "tid": "abc123"})
        h, _ = self.mac_msgs(d, ks)[-1]
        self.assertEqual((h["t"], h.get("tid")), ("sent", "abc123"))
        self.R.revoke(d)
        self.assertNotIn(d, self.relay_mod._load(self.relay_mod.DEVS, {}))
        self.assertEqual(self.relay_mod.parse(self.sent[-1])[0], {"ctl": "revoke", "d": d})

    def test_rehello_and_multi_page(self):
        """2026-12-14：会话按 sn 存（每台设备最多 SESS_MAX 个，同一页面重新握手替换自己的旧会话）；
        Mac 没有这个会话时回 X 模式 rehello（带页面用的 sn，同一台设备 REHELLO_GAP 秒最多一次）；
        dev-offline（中继只在设备没有任何连接时才发）清掉这台设备的全部会话。"""
        d, tok, s, salt = self.pair()
        ks = self.login(d, s, salt)
        R, M = self.R, self.relay_mod

        def hello(dn, p=None):
            self.dev_send(d, ks, {"t": "hello", "dn": dn, **({"p": p} if p else {})})
            return [h for h, _ in self.mac_msgs(d, ks) if h.get("t") == "hello" and h["dn"] == dn][-1]["sn"]

        def ask(sn, seq):
            self.sent.clear()
            self.dev_send(d, ks, {"t": "http", "sn": sn, "seq": seq, "id": seq, "m": "GET", "p": "/api/ping"})
            R.pool.shutdown(wait=True)
            R.pool = __import__("concurrent.futures").futures.ThreadPoolExecutor(max_workers=6)
            return [h for h, _ in self.mac_msgs(d, ks) if h.get("t") == "http"]

        def notices():
            return [json.loads(b) for m, b in self.to_dev(d) if m == b"X"]

        a1 = hello("A1", "pageA")
        b1 = hello("B1", "pageB")
        self.assertEqual(len(R.sessions(d)), 2)                     # 两个页面各一个会话，互不顶掉
        self.assertEqual(ask(a1, 1)[0]["dn"], "A1")
        self.assertEqual(ask(b1, 1)[0]["dn"], "B1")
        a2 = hello("A2", "pageA")                                  # 页面 A 重新握手：只替换它自己的
        self.assertEqual({x.sn for x in R.sessions(d)}, {b1, a2})
        hello("C1"), hello("D1")                                   # 没带页面编号的旧页面：超过上限淘汰最旧的
        self.assertEqual(len(R.sessions(d)), M.SESS_MAX)
        self.assertNotIn(b1, R.sess)
        self.assertEqual(ask(b1, 2), [])                           # 被淘汰的会话：不执行，回 rehello（带它用的 sn）
        self.assertEqual(notices(), [{"t": "rehello", "sn": b1}])
        self.assertEqual(ask(b1, 3), [])                           # 限频：10 秒内不再提示
        self.assertEqual(notices(), [])
        R.rehello_at[d] -= M.REHELLO_GAP
        ask("不存在", 4)
        self.assertEqual(notices(), [{"t": "rehello", "sn": "不存在"}])
        seq_ok = ask(a2, 1)
        self.assertEqual(len(seq_ok), 1)
        self.sent.clear()
        self.assertEqual(ask(a2, 1), [])                            # 重放（序号没增）：丢掉，不提示 rehello
        self.assertEqual(notices(), [])
        old = R.sessions(d)[0]
        self.sent.clear()
        R.send(old, {"t": "x"})                                    # 发给已经不在的会话：不发
        R._on_frame(M.frame({"ctl": "dev-offline", "d": d}))         # 断线：会话先留着，不往外发，序号照走
        self.sent.clear()
        n = old.seq_out
        self.assertEqual((len(R.sessions(d)), R.send(old, {"t": "x"}), self.sent), (M.SESS_MAX, n + 1, []))
        R._sweep(self.time.time() + M.RESUME_KEEP - 5)
        self.assertEqual(len(R.sessions(d)), M.SESS_MAX)
        R._sweep(self.time.time() + M.RESUME_KEEP + 5)               # 太久没回来：收掉
        self.assertEqual((R.sessions(d), R.send(old, {"t": "x"}), self.sent), ([], None, []))

    def test_resume_and_idem(self):
        """阶段 2：断线后接着用原会话（序号接着走、漏了输出的终端点名）；会话没了马上回 rehello；写操作同一编号只做一次；换钥匙后旧会话作废。"""
        M, R = self.relay_mod, self.R
        d, tok, s, salt = self.pair()
        ks = self.login(d, s, salt)
        self.dev_send(d, ks, {"t": "hello", "dn": "n1", "p": "pageA"})
        sn = self.mac_msgs(d, ks)[-1][0]["sn"]
        sess = R.sess[sn]

        class A:
            alive, stopped = True, False

            def __init__(self, seq):
                self.last_seq = seq

            def stop(self):
                self.stopped = True
        R.send(sess, {"t": "out", "pid": 1})                         # seq 2：手机收到了
        got = sess.seq_out
        sess.attaches = {1: A(got), 2: A(got)}
        R._on_frame(M.frame({"ctl": "dev-offline", "d": d}))
        sess.attaches[2].last_seq = R.send(sess, {"t": "out", "pid": 2})          # 断着的时候有输出
        self.sent.clear()
        self.dev_send(d, ks, {"t": "resume", "sn": sn, "seq": 1, "n": 9, "got": got})
        h = self.mac_msgs(d, ks)[-1][0]
        self.assertEqual((h["t"], h["n"], h["attached"], h["dn"], sess.offline), ("resumed", 9, [1], "n1", None))
        self.assertGreater(h["seq"], got)
        self.sent.clear()
        self.dev_send(d, ks, {"t": "resume", "sn": sn, "seq": 1, "n": 9, "got": got})          # 重放：丢掉
        self.assertEqual(self.sent, [])
        # 会话没了：不受 10 秒限频，每次都说
        for _ in range(2):
            self.sent.clear()
            self.dev_send(d, ks, {"t": "resume", "sn": "没有", "seq": 1})
            self.assertEqual([json.loads(b) for m, b in self.to_dev(d) if m == b"X"], [{"t": "rehello", "sn": "没有"}])

        def post(seq, idem):
            self.sent.clear()
            self.dev_send(d, ks, {"t": "http", "sn": sn, "seq": seq, "id": seq, "m": "POST", "p": "/api/quick", "h": {"idem": idem} if idem else {}}, b"{}")
            R.pool.shutdown(wait=True)
            R.pool = __import__("concurrent.futures").futures.ThreadPoolExecutor(max_workers=6)
            return [(x["s"], b) for x, b in self.mac_msgs(d, ks) if x.get("t") == "http"]
        self.api_calls.clear()
        r1, r2 = post(2, "k1"), post(3, "k1")
        self.assertEqual((r1, len(self.api_calls)), (r2, 1))
        post(4, "k2"), post(5, None), post(6, None)
        self.assertEqual(len(self.api_calls), 4)
        self.login(d, s, salt)                                       # 重新登录换了钥匙：旧会话、它接着的终端都收掉
        self.assertEqual((R.sessions(d), sess.attaches[1].stopped), ([], True))

    def test_squeeze_and_push(self):
        """压缩只对声明了 z 的设备、只压接口内容，解开一字不差；在线列表变了才推；总览变了告诉订阅的页面，断着错过的回来补。"""
        import zlib
        M, R = self.relay_mod, self.R
        d, tok, s, salt = self.pair()
        ks = self.login(d, s, salt)
        big = json.dumps({"x": "重复的内容" * 3000}, ensure_ascii=False).encode()
        R.api = lambda m, p, b: (200, "application/json; charset=utf-8", big)

        def page(dn, caps):
            self.dev_send(d, ks, {"t": "hello", "dn": dn, "p": "page" + dn, **({"caps": caps} if caps is not None else {})})
            return [h for h, _ in self.mac_msgs(d, ks) if h["t"] == "hello"][-1]["sn"]

        def ask(sn, seq, p):
            self.sent.clear()
            self.dev_send(d, ks, {"t": "http", "sn": sn, "seq": seq, "id": 1, "m": "GET", "p": p})
            R.pool.shutdown(wait=True)
            R.pool = __import__("concurrent.futures").futures.ThreadPoolExecutor(max_workers=6)
            R.bulk.shutdown(wait=True)
            R.bulk = __import__("concurrent.futures").futures.ThreadPoolExecutor(max_workers=6)
            ms = [(h, b) for h, b in self.mac_msgs(d, ks) if h["t"] == "http"]
            return ms[0][0]["h"], b"".join(b for _, b in ms)
        new, old = page("N", ["z"]), page("O", None)
        h, b = ask(new, 1, "/api/overview")
        self.assertEqual((h["z"], h["rawlen"], h["len"]), (1, len(big), len(b)))
        self.assertLess(len(b), len(big) / 10)
        self.assertEqual(zlib.decompress(b, -15), big)
        h, b = ask(old, 1, "/api/overview")                         # 旧页面：不压
        self.assertEqual(("z" in h, b), (False, big))
        (self.files / "a.json").write_bytes(big)
        h, b = ask(new, 2, "/f/p/a.json")                            # 文件不压
        self.assertEqual(("z" in h, b), (False, big))
        page("O", "坏的")                                             # 能力写得不对：当没有
        # 在线列表：订阅时推一份，没变不再推，变了才推
        snap = {"now": 1, "agents": [{"pid": 1, "title": "甲"}], "usage": {"claude": {"used": 3, "at": 5}}}
        self.L.snapshot = lambda: json.loads(json.dumps(snap))
        lives = lambda: [json.loads(b) for h, b in self.mac_msgs(d, ks) if h["t"] == "live"]      # noqa: E731
        self.sent.clear()
        self.dev_send(d, ks, {"t": "live", "sn": new, "seq": 3, "sub": True, "full": 1})
        self.assertEqual(lives(), [snap])
        snap["now"], snap["usage"]["claude"]["at"] = 2, 6
        R._push_live(R.sess[new])
        self.assertEqual(len(lives()), 1)
        snap["agents"][0]["title"] = "乙"
        R._push_live(R.sess[new])
        self.assertEqual(lives()[-1], snap)
        # 总览变了：只告诉订阅的；断着的回来补
        ov = {"projects": [1], "last_scan": {"at": 1}}
        R.watch = {"overview": lambda: ov}
        changed = lambda: [h["what"] for h, _ in self.mac_msgs(d, ks) if h["t"] == "changed"]      # noqa: E731
        self.assertEqual((R.check_changed(), changed()), ([], []))
        ov["last_scan"]["at"] = 2
        self.assertEqual(R.check_changed(), [])
        ov["projects"].append(2)
        self.sent.clear()
        self.assertEqual((R.check_changed(), changed()), (["overview"], [["overview"]]))
        other = page("Q", ["z"])
        self.dev_send(d, ks, {"t": "live", "sn": other, "seq": 1, "sub": True, "full": 1})
        R.sess[new].offline = self.time.time()
        ov["projects"].append(3)
        R.check_changed()
        self.sent.clear()
        self.dev_send(d, ks, {"t": "resume", "sn": new, "seq": 4, "n": 1, "got": 0})
        R.pool.shutdown(wait=True)
        self.assertEqual(changed(), [["overview"]])

    def test_img_fit(self):
        """远程看图按屏幕宽度给小的：不透明转 JPEG、透明留 PNG、本来就小给原图；只在带 w 时；原片一改就重转。"""
        import os
        import shutil
        import struct
        import subprocess
        import zlib
        if not shutil.which("sips"):
            self.skipTest("没有 sips")
        rnd = os.urandom(1200 * 4)

        def png(name, w, h, ch):
            rows = b"".join(b"\0" + bytes((rnd[(x * 7 + y * 13) % len(rnd)]) for x in range(w * ch)) for y in range(h))
            ck = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))      # noqa: E731
            (self.files / name).write_bytes(b"\x89PNG\r\n\x1a\n" + ck(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6 if ch == 4 else 2, 0, 0, 0))
                                            + ck(b"IDAT", zlib.compress(rows, 0)) + ck(b"IEND", b""))
        png("a.png", 1200, 300, 3), png("b.png", 1200, 300, 4), png("c.png", 60, 40, 3)
        get = lambda p: self.R._file("/f/p/" + p, {})      # noqa: E731
        wide = lambda b, ext: (lambda f: (f.write_bytes(b), subprocess.run(["sips", "-g", "pixelWidth", str(f)], capture_output=True, text=True).stdout.split()[-1])[1])(self.files / ("o." + ext))      # noqa: E731
        st, h, b = get("a.png?w=480&v=1")
        self.assertEqual((st, h["ct"], wide(b, "jpg")), (200, "image/jpeg", "480"))
        self.assertLess(len(b), (self.files / "a.png").stat().st_size / 2)
        self.assertEqual(get("a.png?w=480")[2], b)
        st, h, b = get("b.png?w=480")
        self.assertEqual((h["ct"], wide(b, "png")), ("image/png", "480"))
        self.assertEqual(get("c.png?w=480")[2], (self.files / "c.png").read_bytes())
        self.assertEqual(get("a.png")[2], (self.files / "a.png").read_bytes())
        png("a.png", 900, 300, 3)
        self.assertEqual(wide(get("a.png?w=1200")[2], "jpg"), "900")

    def test_bulk_window(self):
        """文件的流量窗口：慢网上路上排得少（别的消息等得短），快网上涨够、不拖慢；确认丢了不会卡死；取消、断线就停。"""
        M = self.relay_mod

        def link(bps, rtt, total, told=None):
            """模拟一条线路：返回 (用时, 排队最久多少秒, 最后窗口)。"""
            now = [0.0]
            w = M.Window(clock=lambda: now[0])
            free, acks, sent, got, worst = 0.0, [], 0, 0, 0.0
            while got < total:
                while sent < total and w.sent - w.acked < w.size:
                    self.assertTrue(w.take(M.BULK_PART, lambda: True))
                    sent += M.BULK_PART
                    free = max(free, now[0] + rtt / 2) + M.BULK_PART / bps
                    worst = max(worst, free - now[0] - rtt / 2)
                    acks.append((free + rtt / 2, sent))
                now[0], got = acks.pop(0)
                w.ack(got, rtt if told is None else told)
            return now[0], worst, w.size
        mb = 1024 * 1024
        t, worst, size = link(250_000, 0.3, 5 * mb)                  # 2 Mbps：起步那一下之后排队很短，总时间几乎不变
        self.assertLess(t, 5 * mb / 250_000 * 1.1)
        self.assertLess(worst, 1.2)
        self.assertLess(size, 300 * 1024)
        t, _, size = link(5_000_000, 0.5, 20 * mb)                   # 40 Mbps、往返半秒：涨得上去
        self.assertLess(t, 20 * mb / 5_000_000 + 4)
        self.assertGreater(size, 2 * mb)
        t, _, size = link(5_000_000, 0.5, 20 * mb, told=0.003)       # 设备报的往返是换线路前的旧值：照样涨得上去
        self.assertLess(t, 20 * mb / 5_000_000 + 8)
        self.assertLess(link(250_000, 0.3, 20 * mb, told=0.003)[2], 400 * 1024)      # 慢网上不会越涨越大
        # 确认丢了：等一阵当它丢了，接着发；断线、取消：不等
        now = [0.0]
        w = M.Window(clock=lambda: now[0])
        w.take(M.WIN0, lambda: True)
        w.cond.wait = lambda t: now.__setitem__(0, now[0] + t)
        self.assertTrue(w.take(1000, lambda: True))
        self.assertGreater(now[0], M.WIN_STUCK)
        w.take(M.WIN0, lambda: True)
        self.assertFalse(w.take(1000, lambda: False))
        w.restart(123)
        self.assertEqual((w.sent, w.acked), (123, 123))

    def test_awake_on_ac(self):
        """接电源合盖不睡：远程开着才挡；关了远程、关了开关就放开；进程没了会补上。"""
        from hubcore import awake
        R, n = self.R, []

        class P:
            dead = False

            def poll(self):
                return 0 if self.dead else None

            def terminate(self):
                self.dead = True

            def wait(self, t):
                return 0
        R.awake = awake.Awake(R.want_awake, spawn=lambda: n.append(P()) or n[-1])
        R.awake.exe = "/usr/bin/caffeinate"
        self.assertTrue(R.awake.check() and R.awake.check() and len(n) == 1)
        n[0].dead = True
        self.assertTrue(R.awake.check() and len(n) == 2)
        self.assertFalse(R.set_awake(False)["awake"]["on"] or not n[1].dead)
        self.assertTrue(R.set_awake(True)["awake"]["on"])
        R.set_enabled(False)
        self.assertFalse(R.awake.check())
        R.set_enabled(True)

    def test_ping_wake_backoff(self):
        """1b：页面问 Mac 还在吗，马上答；心跳线程醒晚了（电脑睡过）就断开旧连接重连；重连间隔有上限、带随机。"""
        import threading
        d, ks, sn = self.session()
        self.dev_send(d, ks, {"t": "ping", "n": 7, "sn": sn, "seq": 1})
        h = self.mac_msgs(d, ks)[-1][0]
        self.assertEqual((h["t"], h["n"]), ("pong", 7))
        relay, R = self.relay_mod, self.R

        class WS:
            def __init__(self):
                self.pings, self.cuts = 0, 0

            def send(self, x):
                self.pings += 1

            def cut(self):
                self.cuts += 1
        # 正常：每 HEARTBEAT 秒一次，不断开
        now = [1000.0]
        ws = R.ws = WS()
        n = [0]

        def sleep(s):
            now[0] += s
            n[0] += 1
            if n[0] >= 12:                              # 60 秒
                R.ws = None
        R._heartbeat(ws, sleep, lambda: now[0])
        self.assertEqual((ws.pings, ws.cuts), (60 // relay.HEARTBEAT, 0))
        # 睡了 10 分钟：醒来马上断开、叫醒重连
        ws = R.ws = WS()
        R.wake = threading.Event()
        R._heartbeat(ws, lambda s: now.__setitem__(0, now[0] + 600), lambda: now[0])
        self.assertEqual((ws.cuts, R.wake.is_set()), (1, True))
        R.ws = None
        for i in range(12):
            b = relay.BACKOFF[min(i, len(relay.BACKOFF) - 1)]
            self.assertTrue(b * 0.69 <= relay.retry_wait(i) <= b * 1.31 and relay.retry_wait(i) <= 20)

    def test_text_dedupe_by_device(self):
        """2026-12-16：同一段文字（同 tid）再发来不再执行、只补回执；按设备记，换了会话也认；没送成的可以再送；超出上限淘汰最旧的。"""
        d, ks, sn = self.session()
        R, M, fs = self.R, self.relay_mod, self.fs

        def text(sn, seq, tid, s="你好", pid=501):
            self.sent.clear()
            self.dev_send(d, ks, {"t": "text", "sn": sn, "seq": seq, "pid": pid, "text": s, "submit": True, "tid": tid})
            h = self.mac_msgs(d, ks)[-1][0]
            return h["ok"], bool(h.get("dup")), h["tid"]
        self.assertEqual(text(sn, 1, "a1"), (True, False, "a1"))
        self.assertEqual(text(sn, 2, "a1"), (True, True, "a1"))
        self.dev_send(d, ks, {"t": "hello", "dn": "n2"})                     # 断线重连：新会话
        h = [h for h, _ in self.mac_msgs(d, ks) if h["t"] == "hello"][-1]
        self.assertEqual(("tid" in h["caps"], h["boot"]), (True, R.boot))
        self.assertEqual(text(h["sn"], 1, "a1"), (True, True, "a1"))
        self.assertEqual(len(fs.sends), 1)                                    # 一共只执行了一次
        self.assertEqual(text(h["sn"], 2, "a2"), (True, False, "a2"))         # 内容一样、编号不同 = 用户真的又发了一遍
        self.assertEqual(len(fs.sends), 2)
        self.assertFalse(text(h["sn"], 3, "a3", pid=999)[0])                  # 没送成：不记，可以再送
        self.assertEqual(text(h["sn"], 4, "a3", pid=999)[:2], (False, False))
        for i in range(M.TID_MAX):
            R.tids[d][(501, f"x{i}")] = True
        text(h["sn"], 5, "a4")
        self.assertEqual(len(R.tids[d]), M.TID_MAX)
        R.revoke(d)
        self.assertNotIn(d, R.tids)

    def test_wrong_password_locks(self):
        d, tok, s, salt = self.pair()
        for left in (4, 3, 2, 1):
            self.assertEqual(self.login(d, s, salt, "不对的密码"), {"t": "badpw", "left": left})
        self.assertIsInstance(self.login(d, s, salt), self.e2e.Box)                  # 中途输对：清零
        for left in (4, 3, 2, 1):
            self.login(d, s, salt, "不对的密码")
        self.assertEqual(self.login(d, s, salt, "不对的密码"), {"t": "locked"})
        self.assertNotIn(d, self.relay_mod._load(self.relay_mod.DEVS, {}))           # 锁死 = 撤销
        self.assertIn({"ctl": "revoke", "d": d}, [self.relay_mod.parse(x)[0] for x in self.sent])

    def test_session_expiry_and_password_change(self):
        d, ks, sn = self.session()
        devs = self.relay_mod._load(self.relay_mod.DEVS, {})
        devs[d]["ks_used"] = self.time.time() - self.relay_mod.KS_IDLE - 5           # 3 天没用
        self.relay_mod._save(self.relay_mod.DEVS, devs)
        self.dev_send(d, ks, {"t": "hello", "dn": "n2"})
        self.assertEqual(json.loads(self.to_dev(d)[-1][1]), {"t": "expired"})
        self.assertNotIn("ks", self.relay_mod._load(self.relay_mod.DEVS, {})[d])
        d2, ks2, _ = self.session()
        self.relay_mod.set_password("新的密码67890")                                 # 改密码：会话全作废，不用重新配对
        self.dev_send(d2, ks2, {"t": "hello", "dn": "n3"})
        self.assertEqual(json.loads(self.to_dev(d2)[-1][1]), {"t": "expired"})
        self.assertIn(d2, self.relay_mod._load(self.relay_mod.DEVS, {}))

    def http(self, d, ks, sn, seq, m, p, h=None):
        self.sent.clear()
        self.dev_send(d, ks, {"t": "http", "sn": sn, "seq": seq, "id": seq, "m": m, "p": p, "h": h or {}})
        for _ in range(200):
            msgs = [x for x in self.mac_msgs(d, ks) if x[0]["t"] == "http"]
            if msgs and msgs[-1][0]["end"]:
                return msgs[0][0]["s"], msgs[0][0]["h"], b"".join(b for _, b in msgs)
            self.time.sleep(0.02)
        self.fail("等不到回话")

    def test_tunnel_allowlist_and_files(self):
        d, ks, sn = self.session()
        self.assertEqual(self.http(d, ks, sn, 1, "POST", "/api/relay/pair")[0], 403)   # 配对只能在本机
        self.assertEqual(self.http(d, ks, sn, 2, "POST", "/api/reveal")[0], 403)       # 在 Mac 屏幕上弹窗的不给
        self.assertEqual(self.http(d, ks, sn, 3, "POST", "/api/item/open")[0], 403)
        self.assertEqual(self.http(d, ks, sn, 4, "GET", "/api/relay")[0], 403)
        self.assertEqual(self.http(d, ks, sn, 5, "GET", "/api/overview")[0], 200)
        self.assertEqual(json.loads(self.http(d, ks, sn, 6, "GET", "/api/files")[2]), {"base": "/f/"})
        self.assertEqual(self.api_calls, [("GET", "/api/overview"), ("GET", "/api/files")])
        (self.files / "小.txt").write_bytes(b"x" * 1000)
        (self.files / "大.bin").write_bytes(b"y" * (self.relay_mod.SMALL + 1))
        s, h, b = self.http(d, ks, sn, 7, "GET", "/f/p1/" + urllib.parse.quote("小.txt"))
        self.assertEqual((s, len(b)), (200, 1000))
        s, h, b = self.http(d, ks, sn, 8, "GET", "/f/p1/" + urllib.parse.quote("大.bin"))
        self.assertEqual((s, json.loads(b)["big"]), (413, True))                    # 超过 10MB：不直接给
        s, h, b = self.http(d, ks, sn, 9, "GET", "/f/p1/" + urllib.parse.quote("大.bin") + "?orig=1")
        self.assertEqual((s, len(b), h["dl"]), (200, self.relay_mod.SMALL + 1, "大.bin"))   # 取原件：分块送完
        s, h, b = self.http(d, ks, sn, 10, "GET", "/f/p1/" + urllib.parse.quote("大.bin"), {"range": "bytes=100-"})
        self.assertEqual((s, len(b)), (206, self.relay_mod.RANGE_CAP))              # 按片段：一次最多 4MB
        self.assertEqual(self.http(d, ks, sn, 11, "GET", "/f/p1/没有.txt")[0], 404)

    def test_speedtest_and_video_preview(self):
        """测速：下行回指定字节数、每段带总长；视频预览版：大视频先报进度，转好后按片段给 720p 预览版（2026-12-05）。"""
        import shutil, subprocess
        d, ks, sn = self.session()
        s, h, b = self.http(d, ks, sn, 1, "GET", "/api/speedtest?n=2000000")
        self.assertEqual((s, len(b), h["len"]), (200, 2000000, 2000000))
        s, h, b = self.http(d, ks, sn, 2, "GET", "/api/speedtest?n=999999999")
        self.assertEqual(len(b), self.relay_mod.SPEED_MAX)                           # 有上限
        if not shutil.which("ffmpeg", path=self.relay_mod.TOOL_PATH):
            self.skipTest("没有 ffmpeg")
        v = self.files / "片.mp4"
        subprocess.run([shutil.which("ffmpeg", path=self.relay_mod.TOOL_PATH), "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=1920x1080:rate=30",
                        "-f", "lavfi", "-i", "sine=duration=2", "-vf", "noise=alls=60:allf=t", "-c:v", "libx264", "-qp", "8", "-c:a", "aac", "-shortest", str(v)], check=True)   # 加噪点：彩条太好压，不加的话文件太小
        old = self.relay_mod.VIDEO_PV_MIN
        self.relay_mod.VIDEO_PV_MIN = 1000                                           # 当它是大视频
        try:
            u = "/f/p1/" + urllib.parse.quote("片.mp4")
            s, h, b = self.http(d, ks, sn, 3, "GET", u + "?pv=1", {"range": "bytes=0-"})
            self.assertEqual(s, 409)                                                 # 还没转：不给
            seq, st = 4, {}
            for _ in range(300):
                st = json.loads(self.http(d, ks, sn, seq, "GET", u + "?vprep=1")[2]); seq += 1
                if st.get("ready") or st.get("err"):
                    break
                self.time.sleep(0.1)
            self.assertTrue(st.get("ready"), st)
            self.assertLess(st["psize"], st["size"])
            s, h, b = self.http(d, ks, sn, seq, "GET", u + "?pv=1", {"range": "bytes=0-"})
            self.assertEqual((s, h["ct"]), (206, "video/mp4"))
            self.assertTrue(h["range"].startswith("bytes 0-") and h["range"].endswith(f"/{st['psize']}"))
            self.assertEqual(len(b), h["len"])
            self.assertIn(b"moov", b[:4096])                                         # faststart：开头就有索引，边收边播能起播
            s, h, b = self.http(d, ks, sn, seq + 1, "GET", u, {"range": "bytes=0-"})
            self.assertEqual((s, h["ct"]), (206, "video/mp4"))                       # 原片照样能按片段看
        finally:
            self.relay_mod.VIDEO_PV_MIN = old

    def test_preview_cache_rules(self):
        """远程预览缓存（2026-12-05）：原片改了预览马上清；超上限先删最久没看的；视频按大小（>30MB）决定转不转预览版。"""
        import shutil, subprocess
        R = self.relay_mod
        R.clear_previews()
        srcs = []
        for i in range(3):
            f = self.files / f"源{i}.png"; f.write_bytes(b"s" * (100 + i)); srcs.append(f)
        outs = [R._cache(str(f), "t", "jpg") for f in srcs]
        now = self.time.time()
        for i, o in enumerate(outs):
            o.write_bytes(b"p" * 1000); os.utime(o, (now - 300 + i * 100, now - 300 + i * 100))   # 0 最久没看，2 最近看
        srcs[0].write_bytes(b"changed!")                                              # 原片改了
        R.prune_previews(cap=10 ** 9)
        self.assertEqual([o.exists() for o in outs], [False, True, True])
        R.prune_previews(cap=1500)                                                    # 超上限：先删最久没看的（1）
        self.assertEqual([o.exists() for o in outs], [False, False, True])
        srcs[2].unlink(); R.prune_previews(cap=10 ** 9)                               # 原片删了
        self.assertFalse(outs[2].exists())
        self.assertEqual(R.preview_stats()["n"], 0)
        if not shutil.which("ffmpeg", path=R.TOOL_PATH):
            self.skipTest("没有 ffmpeg")
        d, ks, sn = self.session()
        v = self.files / "小视频.mp4"
        subprocess.run([shutil.which("ffmpeg", path=R.TOOL_PATH), "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=3:size=640x360:rate=25",
                        "-c:v", "libx264", "-b:v", "400k", str(v)], check=True)
        old = R.VIDEO_PV_MIN; R.VIDEO_PV_MIN = v.stat().st_size + 1                 # 不超过门槛：直接播原片，不转
        try:
            st = json.loads(self.http(d, ks, sn, 1, "GET", "/f/p1/" + urllib.parse.quote("小视频.mp4") + "?vprep=1")[2])
            self.assertTrue(st.get("small"), st)
            self.assertEqual(R.preview_stats()["n"], 0)
            R.VIDEO_PV_MIN = 1000                                                    # 超过门槛：不管码率多低都转（用户实测低码率边播也卡）
            st = json.loads(self.http(d, ks, sn, 2, "GET", "/f/p1/" + urllib.parse.quote("小视频.mp4") + "?vprep=1")[2])
            self.assertFalse(st.get("small"), st)
        finally:
            R.VIDEO_PV_MIN = old

    def test_old_wrapper_snapshot(self):
        """网页终端上线前启动的旧包装（登记里没有 proto）：接终端改回快照。"""
        d, ks, sn = self.session()
        self.fs.screens = {"ttys010": "旧终端的字\n"}
        self.dev_send(d, ks, {"t": "attach", "sn": sn, "seq": 1, "pid": 501})
        self.dev_send(d, ks, {"t": "screen", "sn": sn, "seq": 2, "pid": 501})
        (h1, _), (h2, _) = self.mac_msgs(d, ks)
        self.assertEqual(h1["t"], "old")
        self.assertEqual((h2["t"], h2["ok"], h2["text"]), ("screen", True, "旧终端的字"))

    def test_web_push(self):
        """网页推送：只发给开了通知的已配对设备；内容用设备的推送钥匙加密（中继帧里没有明文）；测试通知等中继回话；
        在线面板的提醒（没设 Bark 也）会走网页推送。"""
        import threading
        d, ks, sn = self.session()
        s = self.e2e.unb64u(self.R.devices()[d]["key"])
        self.assertIsNone(self.R.push("x", "y", pid=1))                                 # 没有设备开通知
        self.assertFalse(self.R.push_ready())
        self.R._on_frame(self.relay_mod.frame({"ctl": "push-devs", "push": [d, "ffffffffffffffff"]}))
        self.assertTrue(self.R.push_ready())
        self.assertTrue(next(x for x in self.R.status()["devices"] if x["d"] == d)["push"])
        self.sent.clear()
        rid = self.R.push("Claude 等你确认", "甲项目 · 庭院日照", pid=501, kind="waiting", level="timeSensitive", url="/#/?rc=501")
        head, _ = self.relay_mod.parse(self.sent[-1])
        self.assertEqual((head["ctl"], head["id"], head["urgency"], len(head["msgs"])), ("push", rid, "high", 1))   # 没配对的设备不发
        m = head["msgs"][0]
        self.assertEqual((m["d"], m["topic"]), (d, "hub501"))
        self.assertNotIn("甲项目", json.dumps(head, ensure_ascii=False))
        env = self.e2e.unb64u(m["data"])
        note = json.loads(self.relay_mod.push_box(s).open(b"push:" + d.encode(), env))
        self.assertEqual((note["title"], note["tag"], note["url"]), ("Claude 等你确认", "hub-501", "/#/?rc=501"))
        with self.assertRaises(self.e2e.BadMessage):
            self.e2e.Box(s).open(b"push:" + d.encode(), env)                           # 不是会话 / 主密钥那把
        # 测试通知：中继报回推送服务的状态
        def transport(x):
            self.sent.append(x)
            h, _ = self.relay_mod.parse(x)
            if h.get("ctl") == "push":
                self.R._on_frame(self.relay_mod.frame({"ctl": "push-result", "id": h["id"],
                                                       "results": [{"d": d, "status": 201, "detail": ""}]}))
        self.R.transport = transport
        r = self.R.push_test(d)
        self.assertTrue(r["ok"])
        self.assertEqual((r["results"][0]["status"], r["results"][0]["name"]), (201, "测试手机"))
        # 在线面板的提醒 → 网页推送（这里没设 Bark）
        self.L.web = self.R
        self.assertTrue(self.L.phone_ready() and self.L.snapshot()["phone_ready"])
        n = len(self.sent)
        self.L._push("Codex 完成了", "乙项目", "乙项目", "active", "on", 600, "done", "/#/")
        for t in threading.enumerate():
            if t is not threading.current_thread() and t.daemon:
                t.join(2)
        pushes = [self.relay_mod.parse(x)[0] for x in self.sent[n:]]
        self.assertEqual([(p["ctl"], p["urgency"]) for p in pushes], [("push", "normal")])
        self.R._on_frame(self.relay_mod.frame({"ctl": "push-devs", "push": []}))      # 设备关了通知
        self.assertFalse(self.L.phone_ready())

    def test_pair_needs_online_and_password(self):
        self.R.state = "error"
        with self.assertRaises(RuntimeError):
            self.R.pair()
        self.R.state = "online"
        self.relay_mod._save(self.relay_mod.CFG, {"url": "https://hub.example.com", "mac_token": "t", "enabled": True})
        with self.assertRaises(RuntimeError):
            self.R.pair()

    def test_pair_link_lifecycle(self):
        """配对链接（2026-12-18）：关面板再开能拿回同一条；出新链接作废没人用的旧链接（两边都删）；
        被打开后不再给链接、列进设备表、不被新链接顶掉；打开后太久没输对密码、或链接过期，登录作废。"""
        R, rm = self.R, self.relay_mod
        url1 = R.pair()["url"]
        d1 = url1.split("#pair=")[1].split(".")[0]
        row = {x["d"]: x for x in R.status()["devices"]}[d1]
        self.assertEqual((row["state"], row["url"]), ("pending", url1))          # 再开面板拿回同一条
        self.sent.clear()
        d2, tok2, s2, salt2 = self.pair()
        ctls = [rm.parse(x)[0] for x in self.sent]
        self.assertIn({"ctl": "revoke", "d": d1}, ctls)                          # 中继那边也删
        self.assertNotIn(d1, R.devices())
        R._on_frame(rm.frame({"ctl": "dev-online", "d": d2}))                    # 有设备用链接连上了中继
        row = {x["d"]: x for x in R.status()["devices"]}[d2]
        self.assertTrue(row["linked"])
        self.assertNotIn("url", row)
        self.assertNotIn("tok", R.devices()[d2])
        d3, *_ = self.pair()                                                     # 新链接不顶掉等输密码的
        self.assertIn(d2, R.devices())
        devs = R.devices()                                                       # 打开后超过 PAIR_LOGIN 才来登录
        devs[d2]["linked"] = self.time.time() - rm.PAIR_LOGIN - 5
        rm._save(rm.DEVS, devs)
        self.assertIsNone(self.login(d2, s2, salt2))
        self.assertNotIn(d2, R.devices())
        devs = R.devices()                                                       # 没人打开、过了 10 分钟：状态里就清掉
        devs[d3]["exp"] = self.time.time() - 1
        rm._save(rm.DEVS, devs)
        self.assertNotIn(d3, {x["d"] for x in R.status()["devices"]})
        self.assertNotIn(d3, R.devices())
        d4, tok4, s4, salt4 = self.pair()                                        # Mac 离线时被打开：重连按中继设备表补记
        R._on_frame(rm.frame({"ctl": "hello", "devices": [{"d": d4, "state": "paired", "paired": int(self.time.time() * 1000)}]}))
        self.assertTrue(R.devices()[d4].get("linked"))
        self.assertIsInstance(self.login(d4, s4, salt4), self.e2e.Box)          # 及时输对：正常配对
        rec = R.devices()[d4]
        self.assertEqual(rec["state"], "paired")
        self.assertFalse({"tok", "linked", "exp"} & set(rec))


class RelayBuild(unittest.TestCase):
    def test_build(self):
        """远程网页打包：中台网页原样带上（不带配对面板），index 只加载外壳，sw 有版本号，没有写在标签里的事件代码。"""
        import re
        from hubcore import relay_build
        out = Path(tempfile.mkdtemp(dir=BASE)) / "dist"
        r = relay_build.build(out)
        html = (out / "index.html").read_text()
        self.assertIn('src="/remote.js"', html)
        self.assertNotIn('src="/app.js"', html)
        self.assertIn("/hub/live.js", html)
        self.assertTrue((out / "hub" / "items.js").exists() and not (out / "hub" / "devices.js").exists())
        sw = (out / "sw.js").read_text()
        self.assertIn(r["version"], sw)
        self.assertNotIn("__SHELL__", sw)
        self.assertNotIn("__HASH__", sw)
        import hashlib
        hashes = json.loads(re.search(r"const HASH = (\{.*?\});", sw).group(1))          # 外壳每个文件都有哈希，装的时候核对，不会新旧混存
        self.assertIn("/hub/live.js", hashes)
        for u, h in hashes.items():
            self.assertTrue(hashlib.sha256((out / u[1:]).read_bytes()).hexdigest().startswith(h), u)
        for f in (out / "hub").glob("*.js"):
            self.assertIsNone(re.search(r'\son(click|error|load)="', f.read_text()), f.name)
        self.assertIn('addEventListener("push"', sw)

    def test_webpush_crypto(self):
        """中继的网页推送加密：和 RFC 8291 的例子逐字节一致、收方解得开、VAPID 签名验得过、只发给几家推送服务。"""
        import shutil
        import subprocess
        if not shutil.which("node"):
            self.skipTest("本机没有 node")
        r = subprocess.run(["node", str(HERE / "webpush_check.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1]), {"rfc": True, "roundtrip": True, "vapid": True, "hosts": True},
                         r.stderr)


def fake_call(prompt):
    assert "不该入库" not in prompt and "不入库" not in prompt     # 工具输出、思考不外发
    return ({"title": "假摘要标题", "topic": "假主题", "points": ["独特摘要词甲乙丙"], "decisions": ["定了假决定"],
             "outputs": [], "todo": ["待办一"]}, {"promptTokenCount": len(prompt), "candidatesTokenCount": 10})


class SummaryProvider(unittest.TestCase):
    """摘要提供方（开源版，2026-12-06）：没配置 = 关闭；插件；openai 兼容接口必须写模型名。不碰任何订阅。"""
    def setUp(self):
        from hubcore import config, summarize
        self.cfg, self.S = config.HUB_HOME / "config.json", summarize
        self.cfg.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        if self.cfg.exists():
            self.cfg.unlink()

    def test_off_by_default(self):
        if self.cfg.exists():
            self.cfg.unlink()
        self.assertFalse(self.S.enabled())
        with self.assertRaisesRegex(RuntimeError, "关闭"):
            self.S.provider_call("x")

    def test_plugin_and_openai_model(self):
        plug = Path(tempfile.mkdtemp(dir=BASE)) / "p.py"
        plug.write_text("def call(prompt, system, schema):\n    return {'title': prompt[:5], 'topic': '', 'points': [], 'decisions': [], 'outputs': [], 'todo': []}, {'n': 1}\n")
        self.cfg.write_text(json.dumps({"summary": {"provider": "plugin", "plugin": str(plug)}}))
        self.assertTrue(self.S.enabled())
        data, usage = self.S.provider_call("你好世界，测试")
        self.assertEqual((data["title"], usage), ("你好世界，", {"n": 1}))
        self.cfg.write_text(json.dumps({"summary": {"provider": "openai", "api_key_env": "NOPE"}}))
        with self.assertRaisesRegex(RuntimeError, "model"):
            self.S.provider_call("x")


class Summ(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from hubcore import summarize
        cls.sm = summarize
        cls.db = hdb.connect()
        indexer.scan(cls.db)

    def test_1_due_and_write(self):
        due = self.sm.due(self.db)
        self.assertIn("claude:c1", due)
        r = self.sm.summarize_one(self.db, "claude:c1", call=fake_call)
        self.assertEqual(r["output_tokens"], 10)
        f = P["a"] / ".hub" / "sessions" / "claude-c1.md"
        self.assertTrue(f.exists())
        self.assertEqual(self.sm.read_front(f)["key"], "claude:c1")
        self.assertIn("## 决定", f.read_text())
        self.assertNotIn("claude:c1", self.sm.due(self.db))                 # 写过、没变化就不重写
        self.assertEqual({h["key"] for h in indexer.search(self.db, "独特摘要词")}, {"claude:c1"})
        self.assertEqual({h["key"] for h in indexer.search(self.db, "甲乙")}, {"claude:c1"})
        s = indexer.session(self.db, "claude:c1")
        self.assertEqual(s["summary"]["title"], "假摘要标题")
        self.assertFalse(s["summary"]["stale"])
        # 手机「看最新」：start 为负数 = 最后这么多条
        full = indexer.session(self.db, "claude:c1")["messages"]
        tail = indexer.session(self.db, "claude:c1", -2)["messages"]
        self.assertEqual([m["seq"] for m in tail], [m["seq"] for m in full[-2:]])
        self.assertEqual(len(indexer.session(self.db, "claude:c1", -999)["messages"]), len(full))   # 比总数多：从头给

    def test_2_non_project_goes_to_hub_home(self):
        self.sm.summarize_one(self.db, "claude:c2", call=fake_call)          # 临时目录里的会话
        path, ok = self.sm.target(self.db, "claude:c2")
        self.assertTrue(ok and str(path).startswith(ENV["HUB_HOME"]) and path.exists())

    def test_3_rebuild_recovers_from_file(self):
        self.db.execute("delete from summaries")
        indexer.scan(self.db, full=True)
        self.assertNotIn("claude:c1", self.sm.due(self.db))                  # 从项目里的摘要文件认回来
        self.assertEqual({h["key"] for h in indexer.search(self.db, "独特摘要词")} >= {"claude:c1"}, True)

    def test_4_summarize_only_once(self):
        fixtures._jl(P["claude_c1"], [fixtures.claude_user(f"补充第{i}条", str(P["a"]), f"2026-11-20T06:0{i}:00Z") for i in range(4)])
        indexer.scan(self.db)
        self.assertNotIn("claude:c1", self.sm.due(self.db))                  # 会话又长了也不自动重写
        self.assertNotIn("claude:c1", self.sm.due(self.db, force_keys={"claude:c1"}))   # 结束钩子点名也不重写
        self.assertTrue(indexer.session(self.db, "claude:c1")["summary"]["stale"])      # 只标「会话之后有更新」
        fixtures._jl(P["claude_c1"], [fixtures.claude_user(f"续聊第{i}条", str(P["a"]), f"2026-11-20T07:0{i}:00Z") for i in range(2)])
        indexer.scan(self.db)                                                # 续聊满 6 条
        later = datetime.datetime(2026, 11, 20, 7, 30, tzinfo=datetime.timezone.utc)
        self.assertNotIn("claude:c1", self.sm.due(self.db, now=later))       # 还没闲置满 2 小时
        self.assertNotIn("claude:c1", self.sm.due(self.db, now=later, force_keys={"claude:c1"}))
        self.assertIn("claude:c1", self.sm.due(self.db))                     # 闲下来了：重写一次
        self.sm.summarize_one(self.db, "claude:c1", call=fake_call)
        self.assertNotIn("claude:c1", self.sm.due(self.db))                  # 重写后不再重复
        self.db.execute("delete from summaries where key='claude:c1'")
        self.assertNotIn("claude:c1", self.sm.due(self.db))                  # 索引重建：文件里有摘要就认回

    def test_5_switch_off(self):
        pid = proj_of(self.db, "claude:c1")["id"]
        self.sm.set_switch(self.db, pid, False)
        self.assertFalse(self.sm.switch_state(self.db, pid))
        self.assertFalse(set(self.sm.due(self.db)) & {"claude:c1", "codex:t2", "antigravity:g1"})
        self.assertIsNone(self.sm.summarize_one(self.db, "codex:t2", call=fake_call))
        self.sm.set_switch(self.db, pid, True)
        self.sm.set_switch(self.db, "bucket:tmp", False)
        self.assertFalse(self.sm.switch_state(self.db, "bucket:tmp"))
        self.sm.set_switch(self.db, "bucket:tmp", True)

    def test_6_hook_registers_silently(self):
        import subprocess
        c = P["home"] / "Projects" / "丙项目" / "deep"
        c.mkdir(parents=True)
        (c.parent / "AGENTS.md").write_text("# 丙\n", encoding="utf-8")
        env = dict(os.environ, HUB_PORT="9")                                  # 服务没开也要静默成功
        r = subprocess.run([sys.executable, str(HERE.parent / "lib" / "hub_cli.py"), "hook"],
                           input=json.dumps({"session_id": "zz", "cwd": str(c), "hook_event_name": "SessionStart"}),
                           capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertTrue((c.parent / ".hub" / "project.json").exists())
        r = subprocess.run([sys.executable, str(HERE.parent / "lib" / "hub_cli.py"), "hook"], input="不是 json",
                           capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(r.returncode, 0)

    def test_7_server_summarize(self):
        from http.server import ThreadingHTTPServer
        hub = server.Hub(Path(ENV["HUB_HOME"]) / "server2.db", scan_interval=0, call=fake_call)
        hub.scan()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(hub, 0))
        port = srv.server_address[1]
        srv.RequestHandlerClass = server.make_handler(hub, port)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/summarize", data=json.dumps({"key": "codex:t2"}).encode(),
                                         headers={"X-Hub": "1", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertIn("prompt_tokens", json.loads(r.read()))
            hub.poke("claude:c1")                                            # 已有摘要：点名也不重写
            self.assertEqual(hub.summarize_due(only_forced=True)["done"], 0)
            hub.poke("antigravity:g1")                                       # 还没摘要：结束即写，不等闲置
            self.assertEqual(hub.summarize_due(only_forced=True)["done"], 1)
        finally:
            srv.shutdown()


class Items(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from hubcore import items as hi
        cls.hi = hi
        cls.db = hdb.connect()
        indexer.scan(cls.db)
        cls.pid = proj_of(cls.db, "claude:c1")["id"]

    def cli(self, *args, cwd=None):
        import subprocess
        return subprocess.run([sys.executable, str(HERE.parent / "lib" / "hub_cli.py"), *args], cwd=cwd or str(P["a"]),
                              capture_output=True, text=True, env=dict(os.environ, HUB_PORT="9", CLAUDECODE="1"), timeout=20)

    def items(self):
        indexer.scan(self.db)
        return {i["path"]: i for i in self.hi.q_project(self.db, self.pid)}

    def test_1_discover(self):
        its = self.items()
        self.assertEqual(its["deliverables/S5_造型"]["kind"], "gallery")
        self.assertEqual(len(its["deliverables/S5_造型"]["files"]), 2)
        self.assertEqual(its["deliverables/S8_图册.pdf"]["kind"], "pdf")
        self.assertEqual(its["massing/审阅/生图台/index.html"]["kind"], "html")
        self.assertFalse(any("node_modules" in k for k in its))
        self.assertIsNone(its["deliverables/S8_图册.pdf"]["status"])            # 自动发现的不算待审
        self.assertFalse((P["a"] / ".hub" / "items").exists())                    # 不落文件

    def test_1b_dates_pairs_dups(self):
        """按交付日期（2026-12-14 用户报）：登记了 PDF，同名 PPTX 算一起交付；同一个 PDF 不列两遍；有批注的不藏；又改过的按改动时间。"""
        import tempfile, time
        with tempfile.TemporaryDirectory() as root:
            d = Path(root) / "成果" / "甲"
            d.mkdir(parents=True)
            t = time.time() - 5 * 86400
            for n in ("图册.pdf", "图册.pptx", "别的.pptx"):
                (d / n).write_text("x")
                os.utime(d / n, (t, t))
            it = self.hi.add_item(root, [str(d / "图册.pdf")], title="图册", source="Antigravity")
            it = it[0] if isinstance(it, tuple) else it
            got = lambda: {(x["path"].rsplit("/", 1)[1], x["source"] == self.hi.AUTO): x for x in self.hi.collect(root)}
            g = got()
            reg, auto, ppt, other = g["图册.pdf", False], g["图册.pdf", True], g["图册.pptx", True], g["别的.pptx", True]
            self.assertTrue(auto["dup"])
            self.assertEqual((ppt["ts"], ppt["with"], ppt["title"], ppt["dir"]), (reg["ts"], reg["id"], "图册", "成果/甲"))
            self.assertNotIn("dup", ppt)
            self.assertAlmostEqual(other["ts"], t, delta=2)                # 没登记的：按文件时间
            self.assertLess(abs(reg["ts"] - time.time()), 60)
            rows = sorted((x for x in g.values() if not x.get("dup")), key=self.hi._newest)
            self.assertEqual([x["path"].rsplit("/", 1)[1] for x in rows], ["图册.pdf", "图册.pptx", "别的.pptx"])
            self.hi.comment(root, auto, "改一下")                           # 批注过的照常出；批注不算改动、不换日期
            self.hi.comment(root, other, "看看")
            g = got()
            self.assertNotIn("dup", g["图册.pdf", True])
            self.assertAlmostEqual(g["别的.pptx", True]["ts"], t, delta=2)
            later = time.time() + 2 * 86400
            os.utime(d / "图册.pptx", (later, later))
            self.assertNotIn("with", got()["图册.pptx", True])

    def test_2_add_comment_reply(self):
        r = self.cli("add", "deliverables/S8_图册.pdf", "--title", "报批图册第一版", "--note", "请看消防")
        self.assertEqual(r.returncode, 0, r.stderr)
        iid = r.stdout.split()[1]
        indexer.scan(self.db)
        rec = self.hi.q_recent(self.db)
        self.assertEqual(rec[0]["id"], iid)                                      # 最近交付排第一
        self.assertEqual(rec[0]["note"], "请看消防")
        self.assertTrue(all(x["delivered"] for x in rec))
        root, raw = self.hi.get_raw(self.db, self.pid, iid)
        self.assertEqual(raw["source"], "Claude")
        self.hi.comment(root, raw, "疏散距离再核一下", anchor="第 3 页")
        indexer.scan(self.db)
        notes = self.hi.q_inbox(self.db, self.pid)["notes"]
        self.assertEqual([n["text"] for n in notes], ["疏散距离再核一下"])
        out = self.cli("inbox").stdout
        self.assertIn("疏散距离再核一下", out)
        self.assertIn("第 3 页", out)
        r = self.cli("reply", iid, notes[0]["id"], "已核，加了一部楼梯")
        self.assertEqual(r.returncode, 0, r.stderr)
        indexer.scan(self.db)
        self.assertEqual(self.hi.q_inbox(self.db, self.pid)["notes"], [])
        q = self.hi.q_item(self.db, self.pid, iid)
        self.assertTrue(q["notes"][0]["done"])
        self.assertEqual(q["notes"][0]["replies"][0]["by"], "Claude")

    def test_2b_review_marks(self):
        """圈画审图：一次提交整批意见，坐标是比例；收件命令给出编号和圈画图；乱填的图名、坐标不收。"""
        g = self.items()["deliverables/S5_造型"]
        root, raw = self.hi.get_raw(self.db, self.pid, g["id"])
        a, b = raw["files"][:2]
        fb = self.hi.fb_path(root, g["id"])
        n0 = len(self.hi.read_feedback(root, g["id"]))
        for bad in ([{"img": "../别处.png", "text": "x"}], [{"img": a, "text": " ", "marks": [{"t": "未知", "p": [[0, 0]]}]}], []):
            with self.assertRaises(ValueError):
                self.hi.review(root, raw, bad)
        self.assertEqual(len(self.hi.read_feedback(root, g["id"])), n0)                    # 不合规的整批不写
        r = self.hi.review(root, raw, [
            {"img": a, "text": "这里不要文化石", "marks": [{"t": "pen", "p": [[.1, .1], [.2, 1.7], ["x", 1]]}, {"t": "pin", "p": [[.5, .5]]}]},
            {"img": a, "text": "", "marks": [{"t": "rect", "p": [[.3, .3], [.6, .6]]}]},
            {"img": b, "text": "整张偏暗"}], ok=[b, "别的.png"], overall="屋顶都改平")
        self.assertEqual((r["n"], r["ok"]), (4, 1))
        indexer.scan(self.db)
        ns = [n for n in self.hi.q_inbox(self.db, self.pid)["notes"] if n.get("batch") == r["batch"]]
        self.assertEqual([(n["anchor"], n["no"]) for n in ns],
                         [(a.rsplit("/", 1)[-1], 1), (a.rsplit("/", 1)[-1], 2), (b.rsplit("/", 1)[-1], 1), ("整体意见", None)])
        self.assertEqual(ns[0]["marks"][0]["p"], [[.1, .1], [.2, 1.0]])                    # 越界的收到边上，不是数的丢掉
        out = self.cli("inbox").stdout
        self.assertIn(a.rsplit("/", 1)[-1] + " #2", out)
        self.assertIn("屋顶都改平", out)
        from hubcore import marks
        if marks.shots(root, g["id"]):                                                      # 有 PIL 的机器：两张图各一张圈画图
            self.assertEqual(len(marks.shots(root, g["id"])), 2)
            self.assertIn("圈画图", out)
        for n in ns:                                                                         # 收尾，不影响后面的测试
            self.hi.reply(root, g["id"], n["id"], "已改")
        fb.write_text("".join(fb.read_text(encoding="utf-8").splitlines(True)[:n0]), encoding="utf-8")
        indexer.scan(self.db)

    def test_3_status_on_watched(self):
        its = self.items()
        g = its["deliverables/S5_造型"]
        root, raw = self.hi.get_raw(self.db, self.pid, g["id"])
        self.hi.set_status(root, raw, "approved")
        self.assertTrue((P["a"] / ".hub" / "items" / (g["id"] + ".json")).exists())
        self.assertEqual(self.items()["deliverables/S5_造型"]["status"], "approved")
        self.assertEqual(len(self.items()["deliverables/S5_造型"]["files"]), 2)    # 合并后图还在

    def test_4_recent_and_overview(self):
        self.assertTrue(all(x["delivered"] for x in self.hi.q_recent(self.db)))
        mixed = self.hi.q_recent(self.db, self.pid, 20, delivered_only=False)
        self.assertGreater(len(mixed), len(self.hi.q_recent(self.db, self.pid)))  # 不够时用自动发现的补
        ov = indexer.overview(self.db)
        pa = [p for p in ov["projects"] if p["id"] == self.pid][0]
        self.assertTrue(pa["thumbs"] and pa["thumbs"][0]["rel"].endswith(".png"))
        self.assertTrue(pa["latest"])
        self.assertEqual(pa["items"]["delivered"], 1)
        self.assertIn("recent", indexer.project(self.db, self.pid))

    def test_5_add_outside_project_rejected(self):
        r = self.cli("add", str(P["tmp"]))
        self.assertNotEqual(r.returncode, 0)
        # 配置目录（~/.agents 等）里即使有 AGENTS.md、旧的 .hub/project.json，也不当项目：拒绝，不给死链接
        from hubcore import config
        cfg = config.CONFIG_DIRS[0] / "skills" / "x"
        cfg.mkdir(parents=True, exist_ok=True)
        (config.CONFIG_DIRS[0] / "AGENTS.md").write_text("# 全局规则")
        (cfg / "icon.png").write_bytes(b"\x89PNG")
        r = self.cli("add", str(cfg / "icon.png"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("技能与配置", r.stderr)
        self.assertFalse((config.CONFIG_DIRS[0] / ".hub" / "items").exists())

    def test_6_file_server(self):
        from http.server import ThreadingHTTPServer
        hub = server.Hub(Path(ENV["HUB_HOME"]) / "index.db", scan_interval=0)
        hub.scan()
        fs = ThreadingHTTPServer(("127.0.0.1", 0), None)
        port = fs.server_address[1]
        fs.RequestHandlerClass = server.make_file_handler(hub, port)
        threading.Thread(target=fs.serve_forever, daemon=True).start()

        def get(path, host=None, headers=None):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": host or f"127.0.0.1:{port}", **(headers or {})})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, r.read(), dict(r.headers)
            except urllib.error.HTTPError as e:
                return e.code, b"", {}
        try:
            q = urllib.parse.quote
            code, body, h = get(f"/{self.pid}/{q('massing/审阅/生图台/index.html')}")
            self.assertEqual(code, 200)
            self.assertIn("生图台", body.decode())
            self.assertEqual(h["Access-Control-Allow-Origin"], f"http://127.0.0.1:{port - 1}")
            self.assertEqual(get(f"/{self.pid}/../{q('乙文件夹')}/x")[0], 404)
            self.assertEqual(get(f"/{self.pid}/%2E%2E/%2E%2E/x")[0], 404)
            self.assertEqual(get(f"/pending:{q(str(P['b']))}/x")[0], 404)
            self.assertEqual(get(f"/{self.pid}/secret.txt", host="evil:1")[0], 403)
            code, body, h = get(f"/{self.pid}/{q('deliverables/S8_图册.pdf')}", headers={"Range": "bytes=0-3"})
            self.assertEqual((code, body), (206, b"%PDF"))
        finally:
            fs.shutdown()

    def test_7_folder_audio_redeliver(self):
        d = P["a"] / "4-决赛" / "现场物料"
        (d / "计时").mkdir(parents=True)
        (d / "议程.docx").write_bytes(b"x")
        (d / "海报.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        (d / "计时" / "铃声.wav").write_bytes(b"RIFF")
        (d / ".DS_Store").write_bytes(b"")
        r = self.cli("add", str(d))                                               # 混合内容的文件夹 → 文件夹成果
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("已登记"), r.stdout)
        iid = r.stdout.split()[1]
        it = self.items()["4-决赛/现场物料"]
        self.assertEqual((it["id"], it["kind"], it["title"], it["n_files"]), (iid, "folder", "现场物料", 3))
        self.assertEqual({e["rel"].split("/")[-1]: e["kind"] for e in it["entries"]},
                         {"议程.docx": "file", "海报.pdf": "pdf", "铃声.wav": "audio"})
        r = self.cli("add", str(d), "--note", "补了铃声")                         # 再交付：更新原来那条
        self.assertTrue(r.stdout.startswith("已更新（第2次交付）"), r.stdout)
        self.assertEqual(r.stdout.split()[1], iid)
        it = self.items()["4-决赛/现场物料"]
        self.assertEqual((it["deliveries"], it["note"], it["title"]), (2, "补了铃声", "现场物料"))
        self.assertEqual(sum(1 for x in self.hi.q_project(self.db, self.pid) if x.get("path") == "4-决赛/现场物料"), 1)

        r = self.cli("add", str(d / "计时" / "铃声.wav"))                          # 单个音频
        self.assertIn("· audio ·", r.stdout)
        self.assertNotEqual(self.cli("add", str(P["a"])).returncode, 0)          # 整个项目不能当成果

        g = P["a"] / "4-决赛" / "只有图"                                          # 全是图 → 图集
        g.mkdir()
        for n in ("1.png", "2.png"):
            (g / n).write_bytes(b"\x89PNG")
        self.assertIn("· gallery ·", self.cli("add", str(g)).stdout)

        # 旧版数据：文件夹被记成 file、同一个文件夹登记了三次 → 认成文件夹，只显示最新一条
        old = P["a"] / "4-决赛" / "旧物料"
        old.mkdir()
        (old / "清单.xlsx").write_bytes(b"x")
        for n, t in enumerate(("2026-12-01T06:00:00+00:00", "2026-12-01T07:00:00+00:00", "2026-12-01T08:00:00+00:00")):
            self.hi.write_item(P["a"], {"id": f"old{n}", "kind": "file", "title": "旧物料", "path": "4-决赛/旧物料",
                                        "files": ["4-决赛/旧物料"], "source": "Claude", "status": None, "created": t, "updated": t})
        indexer.scan(self.db)
        olds = [x for x in self.hi.q_project(self.db, self.pid) if x.get("path") == "4-决赛/旧物料"]
        self.assertEqual([(x["id"], x["kind"], x["n_files"]) for x in olds], [("old2", "folder", 1)])
        self.assertEqual(self.hi.first_image({"kind": "folder", "entries": [{"rel": "a.pdf", "kind": "pdf"}, {"rel": "b.png", "kind": "image"}]}), "b.png")
        r = self.cli("add", str(old))                                             # 再交付时顺手清掉旧的重复登记
        self.assertEqual(r.stdout.split()[1], "old2")
        self.assertEqual(sorted(p.stem for p in (P["a"] / ".hub" / "items").glob("old*.json")), ["old2"])


def fixture_png(w, h):
    import struct
    import zlib
    ck = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))      # noqa: E731
    rows = b"".join(b"\0" + b"".join(bytes((x * 255 // w, y * 255 // h, 150)) for x in range(w)) for y in range(h))
    return b"\x89PNG\r\n\x1a\n" + ck(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ck(b"IDAT", zlib.compress(rows)) + ck(b"IEND", b"")


class TlsDuplex(unittest.TestCase):
    """一条 TLS 连接上一边大量发、一边收：不冒假错误、两个方向一个字节不差（2026-12-20：原来 12 秒冒 86 次 BlockingIOError）。"""

    @unittest.skipUnless(os.path.exists("/usr/bin/openssl"), "要 openssl 造临时证书")
    def test_both_ways(self):
        import hashlib
        import socket
        import ssl
        import subprocess
        from unittest import mock
        from hubcore import wsclient
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", td + "/k", "-out", td + "/c", "-days", "2", "-subj", "/CN=localhost"],
                           check=True, capture_output=True)
            sc = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            sc.load_cert_chain(td + "/c", td + "/k")
        cc = ssl.create_default_context()
        cc.check_hostname, cc.verify_mode = False, ssl.CERT_NONE
        ls = socket.create_server(("127.0.0.1", 0))
        errs, res = [], {}
        chunk = os.urandom(65536)
        N, M = 1500, 20000                                  # 客户端发 N 块大的，服务端发 M 条小的

        def serve():
            x = None
            try:
                c, _ = ls.accept()
                x = wsclient.WS.__new__(wsclient.WS)         # 服务端也借它的收发：两头都同时读写
                s = sc.wrap_socket(c, server_side=True)
                x.sock, x.buf, x.io, x.timeout, x.tx_at = s, bytearray(), threading.Lock(), 20, 0
                s.settimeout(0)
                head = b""
                while b"\r\n\r\n" not in head:
                    head += x._rx(4096)
                key = [l.split(b": ")[1] for l in head.split(b"\r\n") if l.startswith(b"Sec-WebSocket-Key")][0]
                import base64
                acc = base64.b64encode(hashlib.sha1(key + wsclient.GUID.encode()).digest())
                x._tx(b"HTTP/1.1 101 x\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n")

                def tx():
                    try:
                        for i in range(M):
                            x._tx(b"\x82\x04" + i.to_bytes(4, "big"))
                    except Exception as e:
                        errs.append(("服务端发", repr(e)))
                t = threading.Thread(target=tx)
                t.start()
                h, n = hashlib.sha256(), 0
                while n < N * len(chunk):
                    b1, b2 = x._exact(2)
                    ln = int.from_bytes(x._exact(8), "big") if b2 & 127 == 127 else 0
                    mask = x._exact(4)
                    d = wsclient._mask(x._exact(ln), mask)
                    h.update(d)
                    n += len(d)
                t.join()
                res["up"], res["keep"] = h.hexdigest(), x            # 留着连接不关：后面要测「没数据」时的超时
            except Exception as e:
                errs.append(("服务端", repr(e)))
        st = threading.Thread(target=serve)
        st.start()
        with mock.patch.object(wsclient.ssl, "create_default_context", lambda: cc):
            w = wsclient.WS(f"wss://127.0.0.1:{ls.getsockname()[1]}/x", timeout=20)

        def up():
            try:
                for _ in range(N):
                    w.send(chunk)
            except Exception as e:
                errs.append(("发", repr(e)))
        t = threading.Thread(target=up)
        t.start()
        got = []
        try:
            while len(got) < M:
                got.append(int.from_bytes(w.recv()[1], "big"))
        except Exception as e:
            errs.append(("收", repr(e)))
        t.join(60)
        st.join(60)
        self.assertEqual(errs, [])
        self.assertEqual(got, list(range(M)))
        self.assertEqual(res.get("up"), hashlib.sha256(chunk * N).hexdigest())
        w.settimeout(0.3)                                    # 没数据时照旧按时报超时
        with self.assertRaises(socket.timeout):
            w._rx(1)
        w.close()
        ls.close()


class Lanes(unittest.TestCase):
    """下载的旁路连接：各自递增序号；断了发 cut；开不成就退回主连接、过一阵才再试；闲了关。"""

    def setUp(self):
        from hubcore import relay
        self.M = relay

        class WS:
            def __init__(s):
                s.out, s.fail, s.ev = [], False, threading.Event()

            def send(s, b):
                if s.fail:
                    raise OSError("x")
                s.out.append(b)

            def recv(s):
                s.ev.wait(20)
                raise OSError("关了")

            def cut(s):
                s.ev.set()
            close = cut
        self.WS = WS

    def ready(self, ln):
        x = ln.pick()                                       # 第一次要等它开好，不排到主连接上
        if x:
            ln.done(x)
        end = time.time() + 5
        while ln.opening and time.time() < end:
            time.sleep(0.01)

    def test_pick(self):
        made = []
        ln = self.M.Lanes(lambda: made.append(self.WS()) or made[-1])
        self.ready(ln)
        got = [ln.pick() for _ in range(self.M.LANES)]
        self.assertEqual(sorted(x.no for x in got), list(range(1, self.M.LANES + 1)))      # 分给不同的几条
        ln.done(got[2])
        self.assertIs(ln.pick(), got[2])
        [x.close() for x in got]
        tries = []

        def bad():
            tries.append(1)
            raise OSError("旧中继")
        ln = self.M.Lanes(bad)
        self.ready(ln)
        n = len(tries)
        t = time.time()
        self.assertIsNone(ln.pick())                         # 开不成：马上退回主连接，不干等
        self.assertLess(time.time() - t, 0.5)
        time.sleep(0.05)
        self.assertEqual((n, len(tries)), (self.M.LANES, n))                                # 一阵子内不再试

    def test_send(self):
        from hubcore import e2e
        M, main = self.M, []
        R = M.Relay(None, transport=main.append, resolve=lambda p, r: str(f))
        key = os.urandom(32)
        box = e2e.Box(key)
        sess = M.Session("d" * 16, "dn1", box, caps=["ack", "lane"])
        R.sess[sess.sn] = sess
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "a.bin"
            data = os.urandom(200000)
            f.write_bytes(data)
            wss = []
            R.lanes = M.Lanes(lambda: wss.append(self.WS()) or wss[-1])
            self.ready(R.lanes)
            un = lambda b: e2e.unpack(e2e.Box(key).open(b"m2d:" + b"d" * 16, M.parse(b)[1][1:]))      # noqa: E731
            R._http(sess, "x", 7, "GET", "/f/p/a.bin?orig=1", {"range": "bytes=0-199999"}, None)
            out = [un(b) for w in wss for b in w.out if not isinstance(b, str)]
            self.assertEqual((b"".join(b for _, b in out), main), (data, []))
            self.assertEqual([h["seq"] for h, _ in out], list(range(1, len(out) + 1)))
            self.assertEqual(len({h["ln"] for h, _ in out}), 1)
            for w in wss:
                w.fail = True
            R._http(sess, "x", 8, "GET", "/f/p/a.bin?orig=1", {"range": "bytes=0-199999"}, None)
            h, _ = un(main[-1])
            self.assertEqual((h["id"], h.get("cut"), h["end"], "ln" in h), (8, 1, True, False))
            sess2 = M.Session("d" * 16, "dn2", box, caps=["ack"])                            # 旧页面：照旧走主连接
            R.sess[sess2.sn] = sess2
            main.clear()
            R._http(sess2, "x", 9, "GET", "/f/p/a.bin?orig=1", {"range": "bytes=0-99"}, None)
            self.assertEqual(un(main[0])[1], data[:100])
            [w.cut() for w in wss]


class NewProject(unittest.TestCase):
    """新建项目、上传、开会话的接口：位置限制、远程只能选列出的位置、没会话也列出、分块上传、同名不覆盖。"""

    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        cls.hub = server.Hub(Path(ENV["HUB_HOME"]) / "np.db", scan_interval=0)
        cls.hub.scan()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), None)
        cls.port = cls.srv.server_address[1]
        cls.srv.RequestHandlerClass = server.make_handler(cls.hub, cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def req(self, path, body=None, remote=False, raw=None):
        h = {"Host": f"127.0.0.1:{self.port}", "X-Hub": "1", **({"X-Hub-Remote": "1"} if remote else {})}
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_files(self):
        """文件管理器：列文件夹、最近上传、按名找、缩略图、核对哈希；不出项目根，隐藏的、中台数据、链接到外面的不给。"""
        import hashlib
        from unittest import mock
        from hubcore import config, files, relay
        pr = str(config.PROJECTS_ROOT)
        made = [self.req("/api/project/new", {"parent": pr, "name": n})[1] for n in ("文件甲", "文件乙")]
        (ra, pa), (rb, pb) = [(m["root"], m["id"]) for m in made]
        enc = urllib.parse.quote
        ls = lambda pid, d="": self.req(f"/api/fs/list?pid={pid}&dir={enc(d)}", remote=True)      # noqa: E731

        def raw(path):
            try:
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers={"Host": f"127.0.0.1:{self.port}"}), timeout=60) as r:
                    return r.status, r.headers.get("Content-Type"), r.read()
            except urllib.error.HTTPError as e:
                return e.code, "", e.read()
        w = lambda root, rel, b=b"x": (os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True), open(os.path.join(root, rel), "wb").write(b))      # noqa: E731
        try:
            png = fixture_png(1200, 800)
            w(ra, "input/20261220/立面 图.png", png)
            w(ra, "input/20261220/说明.txt")
            w(ra, "input/20261220/.abc.upload")
            w(ra, "node_modules/x.js")
            w(ra, ".env", b"secret")
            w(ra, "成果/方案/终版.pdf", b"not a pdf")
            w(rb, "input/20261219/示例园区.rar", b"r" * 100)
            os.symlink("/etc", os.path.join(ra, "外面"))
            c, r = ls(pa)
            self.assertEqual((c, {x["n"] for x in r["items"]}, r["root"]), (200, {"AGENTS.md", "input", "成果"}, ra))
            self.assertTrue(r["items"][0].get("dir"))                              # 文件夹在前
            c, r = ls(pa, "input/20261220")
            self.assertEqual({x["n"]: x["th"] for x in r["items"]}, {"立面 图.png": True, "说明.txt": False})
            pic = next(x for x in r["items"] if x["th"])
            self.assertEqual((pic["rel"], pic["k"], pic["s"]), ("input/20261220/立面 图.png", "image", len(png)))
            for bad in ("../文件乙", "input/../..", "外面", ".hub", "node_modules", "没有"):
                self.assertEqual(ls(pa, bad)[0], 404, bad)
            self.assertEqual(ls("bucket:misc")[0], 404)
            # 缩略图：小 JPEG；第二次用缓存；出不了的 404 且不反复试
            u = f"/api/fs/thumb/{pa}/{enc(pic['rel'])}?v={pic['v']}"
            c, ct, b = raw(u)
            self.assertEqual((c, ct, b[:2]), (200, "image/jpeg", b"\xff\xd8"))
            self.assertLess(len(b), 60000)
            with mock.patch.object(files, "_make", side_effect=AssertionError("该用缓存")):
                self.assertEqual(raw(u)[2], b)
            self.assertEqual(raw(f"/api/fs/thumb/{pa}/{enc('input/20261220/说明.txt')}")[0], 404)
            self.assertEqual(raw(f"/api/fs/thumb/{pa}/.env")[0], 404)
            # 最近上传：各项目合起来，新的在前；词可以是项目名
            rec = lambda q="": [(x["project"], x["n"]) for x in self.req(f"/api/fs/recent?q={enc(q)}", remote=True)[1]["items"] if x["project"].startswith("文件")]      # noqa: E731
            self.assertEqual(set(rec()), {("文件甲", "立面 图.png"), ("文件甲", "说明.txt"), ("文件乙", "示例园区.rar")})
            self.assertEqual(rec()[0], ("文件乙", "示例园区.rar"))
            self.assertEqual(rec("文件乙 园区"), [("文件乙", "示例园区.rar")])
            f = self.req(f"/api/fs/find?pid={pa}&q={enc('终版')}")[1]["items"]
            self.assertEqual([x["rel"] for x in f], ["成果/方案/终版.pdf"])
            self.assertIn(pa, [x["id"] for x in self.req("/api/fs/projects")[1]["items"]])
            # 下载核对
            big = os.urandom(files.SEG + 5)
            w(ra, "大.bin", big)
            s = self.req(f"/api/fs/stat?pid={pa}&f={enc('大.bin')}")[1]
            h = self.req(f"/api/fs/hash?pid={pa}&f={enc('大.bin')}&i=0&n=9")[1]
            self.assertEqual((s["size"], h["h"], h["v"]), (len(big), [hashlib.sha256(x).hexdigest() for x in (big[:files.SEG], big[files.SEG:])], s["v"]))
            self.assertEqual(self.req(f"/api/fs/stat?pid={pa}&f=.env")[0], 404)
            self.assertEqual(self.req(f"/api/fs/hash?pid={pa}&f=x&i=-1&n=1")[0], 400)
            # 中台自己的数据：项目根包着它时也不列、不给
            os.makedirs(os.path.join(ra, "hub"))
            w(ra, "hub/devices.json", b"{}")
            with mock.patch.object(config, "HUB_HOME", Path(ra) / "hub"):
                self.assertNotIn("hub", [x["n"] for x in files.listing(ra)["items"]])
                self.assertIsNone(files.real(ra, "hub/devices.json"))
                self.assertIsNone(self.hub.resolve_file(pa, "hub/devices.json"))
            self.assertTrue(self.hub.resolve_file(pa, "大.bin"))
            for p in ("list?pid=1", "recent", "projects", "find?q=1", "stat?f=1", "hash?f=1", "thumb/p/a.png"):
                self.assertTrue(relay.allowed("GET", "/api/fs/" + p), p)
            self.assertFalse(relay.allowed("GET", "/api/fs/other") or relay.allowed("POST", "/api/fs/list"))
        finally:
            for r in (ra, rb):
                shutil.rmtree(r, ignore_errors=True)

    def test_bigup(self):
        """大文件直传：乱序、重复、断了接着传、中台重启、坏块退回、同名不覆盖、取消、过期清理、硬盘余量、白名单。"""
        import hashlib
        from unittest import mock
        from hubcore import bigup, config, relay
        pr = str(config.PROJECTS_ROOT)
        code, r = self.req("/api/project/new", {"parent": pr, "name": "大文件项目"})
        self.assertEqual(code, 200, r)
        root, pid = r["root"], r["id"]
        B = bigup.BLOCK
        data = os.urandom(B * 5 + 777)
        blk = lambda i: data[i * B:(i + 1) * B]      # noqa: E731
        hs = b"".join(hashlib.sha256(blk(i)).digest() for i in range(6))
        beg = lambda **k: self.req("/api/upload/begin", {"pid": pid, "name": "大.zip", "size": len(data), "key": "k1", "day": "20261220", **k}, remote=True)      # noqa: E731
        part = lambda u, i, d=None: self.req(f"/api/upload/part?id={u}&i={i}", raw=blk(i) if d is None else d, remote=True)      # noqa: E731
        end = lambda u, h=hs: self.req(f"/api/upload/end?id={u}", raw=h, remote=True)      # noqa: E731
        hidden = lambda: [f for f in os.listdir(os.path.join(root, "input")) if f.endswith(".upload")]      # noqa: E731
        try:
            c, a = beg()
            self.assertEqual((c, a["missing"], a["got"], a["resumed"]), (200, [[0, 6]], 0, False))
            u = a["id"]
            for i in (5, 0, 3, 3):                                     # 乱序、重复
                self.assertEqual(part(u, i)[0], 200)
            self.assertEqual(part(u, 1, b"short")[0], 400)
            self.assertEqual(part(u, 6, b"")[0], 400)
            self.assertEqual(part(u, -1, b"")[0], 400)
            c, e = end(u)
            self.assertEqual((c, e["done"], e["missing"]), (200, False, [[1, 3], [4, 5]]))
            self.assertFalse(os.path.exists(os.path.join(root, "input", "20261220")))          # 没传完不出现正式文件
            bigup._ups.clear()                                         # 相当于中台重启：从盘上接回来
            self.assertEqual(part(u, 1)[0], 200)
            bigup._ups.clear()
            c, a = beg(day="20261221")                                  # 重新选同一个文件：接着传，放最后这天
            self.assertEqual((a["id"], a["missing"], a["got"], a["resumed"]), (u, [[2, 3], [4, 5]], 3 * B + 777, True))
            self.assertNotEqual(beg(key="k2")[1]["id"], u)              # 改过的文件（修改时间不同）：另算一次
            part(u, 2, b"\0" * B)                                       # 内容坏了：退回这一块
            part(u, 4)
            c, e = end(u)
            self.assertEqual((e["done"], e["missing"], e["bad"]), (False, [[2, 3]], 1))
            bigup._ups.clear()
            part(u, 2)
            c, e = end(u)
            self.assertEqual((c, e["done"], e["rel"], e["root"]), (200, True, "input/20261221/大.zip", root))
            self.assertEqual(open(os.path.join(root, e["rel"]), "rb").read(), data)
            bigup._ups.clear()
            self.assertEqual(end(u)[1]["rel"], e["rel"])                # 回执丢了再问：同样的结果，不多出一份
            self.assertTrue(part(u, 0)[1]["done"])
            self.assertEqual(os.listdir(os.path.join(root, "input", "20261221")), ["大.zip"])
            # 再传同一个文件：是新的一次，同名不覆盖；空文件也行；文件名里的路径去掉
            v = beg(day="20261221")[1]["id"]
            self.assertNotEqual(v, u)
            [part(v, i) for i in range(6)]
            self.assertEqual(end(v)[1]["rel"], "input/20261221/大 (2).zip")
            z = beg(name="../../空.txt", size=0)[1]
            self.assertEqual(end(z["id"], b"")[1]["rel"], "input/20261220/空.txt")
            # 取消：收到的部分删掉，之后的块回 410；传完的取消不动
            x = beg(key="k3")[1]["id"]
            part(x, 0)
            n = len(hidden())
            self.req("/api/upload/cancel", {"id": x}, remote=True)
            self.assertEqual((len(hidden()), part(x, 1)[0], end(x)[0]), (n - 1, 410, 410))
            self.req("/api/upload/cancel", {"id": u})
            self.assertTrue(os.path.exists(os.path.join(root, e["rel"])))
            self.assertEqual(part("../../etc", 0)[0], 410)
            # 拒绝：太大、大小不对、桶、硬盘不够（连别的没传完的一起算）
            self.assertEqual(beg(size=bigup.MAX + 1)[0], 400)
            self.assertEqual(beg(size="9")[0], 400)
            self.assertEqual(beg(size=-1)[0], 400)
            self.assertEqual(beg(pid="bucket:misc")[0], 400)
            self.assertEqual(self.req("/api/upload/begin", [1])[0], 400)
            du = lambda p: mock.Mock(free=bigup.RESERVE + len(data) + 10)      # noqa: E731
            with mock.patch.object(bigup.shutil, "disk_usage", du):
                c, e = beg(key="k4")                                    # k2 那份没传完，也要占地方
                self.assertEqual(c, 400)
                self.assertIn("硬盘不够", e["error"])
            # 清理：没传完的 3 天、传完的结果 1 天；正式文件不碰
            self.assertEqual(len(hidden()), 1)
            bigup.prune(time.time() + 2 * 86400)
            self.assertEqual(len(hidden()), 1)
            bigup.prune(time.time() + 4 * 86400)
            self.assertEqual((hidden(), os.listdir(bigup._dir())), ([], []))
            self.assertEqual(len(os.listdir(os.path.join(root, "input", "20261221"))), 2)
            # 几块同时到
            w = beg(key="k5")[1]["id"]
            ts = [threading.Thread(target=part, args=(w, i)) for i in range(6)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertTrue(end(w)[1]["done"])
            for op in ("begin", "part", "end", "cancel"):
                self.assertTrue(relay.allowed("POST", f"/api/upload/{op}?id=1"))
            self.assertFalse(relay.allowed("POST", "/api/upload/other") or relay.allowed("GET", "/api/upload/begin"))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_new_upload(self):
        from hubcore import config, relay, projects as hpj
        pr = str(config.PROJECTS_ROOT)
        code, r = self.req("/api/project/parents", remote=True)
        self.assertEqual(code, 200)
        self.assertEqual(r["parents"][0]["path"], pr)
        self.assertFalse(r["local"])
        self.assertTrue(self.req("/api/project/parents")[1]["local"])
        # 拒绝：受保护位置、套在项目里、远程选没列出的位置、名字带斜杠后为空、已存在
        self.assertEqual(self.req("/api/project/new", {"parent": str(config.HOME / "Documents"), "name": "x"})[0], 400)
        self.assertEqual(self.req("/api/project/new", {"parent": str(P["a"]), "name": "x"})[0], 400)
        odd = config.HOME / "别处"
        odd.mkdir(exist_ok=True)
        self.assertEqual(self.req("/api/project/new", {"parent": str(odd), "name": "x"}, remote=True)[0], 400)
        self.assertEqual(self.req("/api/project/new", {"parent": pr, "name": "//"})[0], 400)
        code, r = self.req("/api/project/new", {"parent": pr, "name": "新项目甲", "desc": "测试用"}, remote=True)
        self.assertEqual(code, 200, r)
        root, pid = r["root"], r["id"]
        try:
            self.assertTrue(os.path.isdir(os.path.join(root, "input")))
            self.assertIn("测试用", open(os.path.join(root, "AGENTS.md"), encoding="utf-8").read())
            self.assertEqual(self.req("/api/project/new", {"parent": pr, "name": "新项目甲"})[0], 400)      # 已存在
            ov = self.hub.query(indexer.overview)
            self.assertIn(pid, [p["id"] for p in ov["projects"] if p["kind"] == "project"])            # 没会话也列出
            # 本机可以建在别处（访达选的），远程不行
            code, r2 = self.req("/api/project/new", {"parent": str(odd), "name": "乙"})
            self.assertEqual(code, 200, r2)
            # 分块上传：两块拼成一个文件，同名再传一次变「 (2)」；顺序错了拒绝；超大拒绝
            body = b"x" * 700 + b"y" * 300
            # 放 input/<日期>/（页面给 day，一批跨午夜也同一个文件夹；格式不对用今天）
            for up in ("upAAAA01", "upAAAA02"):
                c1, a = self.req(f"/api/upload?pid={pid}&name=a.txt&up={up}&off=0&total=1000&day=20261207", raw=body[:700], remote=True)
                self.assertEqual((c1, a["done"]), (200, False))
                c2, b = self.req(f"/api/upload?pid={pid}&name=a.txt&up={up}&off=700&total=1000&day=20261207", raw=body[700:], remote=True)
                self.assertTrue(b["done"])
            self.assertEqual(b["rel"], "input/20261207/a (2).txt")
            self.assertEqual(b["root"], root)
            self.assertEqual(open(os.path.join(root, "input", "20261207", "a.txt"), "rb").read(), body)
            today = time.strftime("%Y%m%d")
            self.assertEqual(self.req(f"/api/upload?pid={pid}&name=d.txt&up=upFFFF01&off=0&total=1&day=..%2Fx", raw=b"1")[1].get("rel"), f"input/{today}/d.txt")
            self.assertEqual(self.req(f"/api/upload?pid={pid}&name=b.txt&up=upBBBB01&off=5&total=10", raw=b"12345")[0], 400)
            self.assertEqual(self.req(f"/api/upload?pid={pid}&name=c.txt&up=upCCCC01&off=0&total={300 << 20}", raw=b"1")[0], 400)
            self.assertEqual(self.req(f"/api/upload?pid={pid}&name=..%2F..%2Fx.txt&up=upDDDD01&off=0&total=1", raw=b"1")[1].get("rel"), f"input/{today}/x.txt")
            c, q = self.req("/api/upload?pid=quick&name=a.txt&up=upEEEE01&off=0&total=1&day=20261207", raw=b"1", remote=True)   # 随手问也收（2026-12-07）
            self.assertEqual((c, q.get("rel")), (200, "input/20261207/a.txt"))
            self.assertEqual(self.req("/api/upload?pid=bucket:misc&name=a&up=upEEEE02&off=0&total=1", raw=b"1")[0], 400)
            self.assertEqual(self.req("/api/project/pick", {}, remote=True)[0], 403)
            self.assertTrue(relay.allowed("POST", "/api/upload?pid=x&off=0"))
            self.assertTrue(relay.allowed("POST", "/api/live/close"))
            self.assertTrue(relay.allowed("POST", "/api/project/new"))
            self.assertFalse(relay.allowed("POST", "/api/project/pick"))
            self.assertEqual(self.req("/api/project/session", {"pid": "quick", "agent": "claude"})[0], 400)
        finally:
            s = hpj.load_settings()
            s["made_projects"] = []
            hpj.save_settings(s)
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(odd, ignore_errors=True)
            self.hub.scan()


class RemoveProject(unittest.TestCase):
    """从中台移除：会话不删、归「已移除项目」、可撤销；移到废纸篓只在本机、要输对项目名、不删要紧位置。"""

    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        cls.hub = server.Hub(Path(ENV["HUB_HOME"]) / "rm.db", scan_interval=0)
        cls.hub.scan()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), None)
        cls.port = cls.srv.server_address[1]
        cls.srv.RequestHandlerClass = server.make_handler(cls.hub, cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    req = NewProject.req

    def test_remove_restore_trash(self):
        from hubcore import config, create, projects as hpj
        ov = lambda: {p["id"]: p for p in self.hub.query(indexer.overview)["projects"]}
        pa = proj_of(self.hub.db, "claude:c1")
        self.assertEqual(self.req("/api/project/remove", {"id": "quick"})[0], 400)          # 只有正式项目
        # 移除（不删文件夹）：项目没了，会话归「已移除项目」，文件夹还在
        code, info = self.req("/api/project/remove-info", {"id": pa["id"]}, remote=True)
        self.assertEqual((code, info["exists"], info["can_trash"]), (200, True, False))       # 远程不给删文件夹
        self.assertEqual(self.req("/api/project/remove", {"id": pa["id"], "trash": True, "confirm": pa["name"]}, remote=True)[0], 403)
        self.assertEqual(self.req("/api/project/remove", {"id": pa["id"]}, remote=True)[0], 200)
        o = ov()
        self.assertNotIn(pa["id"], o)
        self.assertTrue(o["bucket:removed"]["total"] >= 1)
        self.assertTrue(os.path.isdir(pa["root"]))
        r = self.hub.query(indexer.project, "bucket:removed")
        self.assertEqual([x["id"] for x in r["removed"]], [pa["id"]])
        self.assertEqual(self.req("/api/project/restore", {"id": pa["id"]})[0], 200)          # 撤销：回来了
        self.assertIn(pa["id"], ov())
        # 移到废纸篓：要输对名字；测试里换成直接删，免得进真的废纸篓
        code, r = self.req("/api/project/new", {"parent": str(config.PROJECTS_ROOT), "name": "要删的试验"})
        root, pid = r["root"], r["id"]
        real = create.trash
        create.trash = lambda path: (create.trash_refuse(path) and (_ for _ in ()).throw(create.Refuse("x"))) or shutil.rmtree(path)
        try:
            self.assertTrue(self.req("/api/project/remove-info", {"id": pid})[1]["can_trash"])
            self.assertEqual(self.req("/api/project/remove", {"id": pid, "trash": True, "confirm": "不对"})[0], 400)
            self.assertTrue(os.path.isdir(root))
            self.assertEqual(self.req("/api/project/remove", {"id": pid, "trash": True, "confirm": "要删的试验"})[0], 200)
            self.assertFalse(os.path.exists(root))
            self.assertNotIn(pid, ov())
        finally:
            create.trash = real
            s = hpj.load_settings(); s["removed_projects"] = {}; s["made_projects"] = []; hpj.save_settings(s)
            self.hub.scan()
        # 要紧位置不给整个删
        for p in (config.PROJECTS_ROOT, config.HOME, config.HOME / ".agents", config.QUICK_DIR):
            p.mkdir(parents=True, exist_ok=True)
            self.assertTrue(create.trash_refuse(str(p)), p)
        self.assertTrue(relay_allowed("POST", "/api/project/remove"))


def relay_allowed(m, p):
    from hubcore import relay
    return relay.allowed(m, p)


class Covers(unittest.TestCase):
    """卡片封面：小 JPEG、地址带版本（源文件一改就换）、没了的成果封面会被清掉、远程白名单放行。"""

    def test_cover_versions_and_prune(self):
        from hubcore import items as hi, thumbs, relay
        db = hdb.connect()
        indexer.scan(db)
        pid = proj_of(db, "claude:c1")["id"]
        its = {i["path"]: i for i in hi.q_project(db, pid)}
        g = its["deliverables/S5_造型"]
        self.assertTrue(g["cov"] and g["cov"].startswith("c"))
        root = proj_of(db, "claude:c1")["root"]
        data, ct = thumbs.cover(root, pid, g)
        self.assertEqual((ct, data[:2]), ("image/jpeg", b"\xff\xd8"))
        first = os.path.join(root, hi.first_image(g))
        os.utime(first, (time.time() + 5, time.time() + 5))
        g2 = {i["path"]: i for i in hi.q_project(db, pid)}["deliverables/S5_造型"]
        self.assertNotEqual(g2["cov"], g["cov"])                                  # 源文件改了，地址跟着变
        thumbs.cover(root, pid, g2)
        self.assertEqual(len(list((thumbs.THUMB_DIR / pid).glob(g["id"] + "-*.jpg"))), 1)   # 旧版本删掉
        self.assertIsNone(its["deliverables/S8_图册.pdf"]["cov"])                  # 还没出封面的 PDF 不给地址
        ov = [p for p in indexer.overview(db)["projects"] if p["id"] == pid][0]
        self.assertTrue(any(t.get("v") for t in ov["thumbs"]))
        orphan = thumbs.THUMB_DIR / pid / "gone123-c1.jpg"
        orphan.write_bytes(b"x")
        thumbs.prune(db)
        self.assertFalse(orphan.exists())
        self.assertTrue(list((thumbs.THUMB_DIR / pid).glob(g["id"] + "-*.jpg")))
        self.assertTrue(relay.allowed("GET", f"/api/cover/{pid}/{g['id']}?v=c1"))
        self.assertFalse(relay.allowed("POST", f"/api/cover/{pid}/{g['id']}"))
        old = relay.PREVIEW_DIR / "old.jpg"
        relay.PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        old.write_bytes(b"x")
        os.utime(old, (time.time() - 40 * 86400,) * 2)
        relay.prune_previews()
        self.assertFalse(old.exists())


class AgConversationDb(unittest.TestCase):
    """Antigravity 新版对话库 conversations/<编号>.db：搜索索引缺失时也能读出正文。全是假数据。"""

    @staticmethod
    def _pb(*fields):
        def vint(n):
            out = bytearray()
            while True:
                b, n = n & 0x7f, n >> 7
                out.append(b | (0x80 if n else 0))
                if not n:
                    return bytes(out)
        out = b""
        for f, v in fields:
            if isinstance(v, int):
                out += vint(f << 3) + vint(v)
            else:
                v = v.encode() if isinstance(v, str) else v
                out += vint(f << 3 | 2) + vint(len(v)) + v
        return out

    def test_reads_steps_without_fts(self):
        import sqlite3
        from hubcore.sources import antigravity
        pb = self._pb
        d = BASE / "agdb"
        (d / "conversations").mkdir(parents=True)
        meta = lambda sec: (5, pb((1, pb((1, sec)))))
        steps = [
            (14, pb((1, 14), meta(1764316630), (19, pb((3, pb((1, "画一个停车场布置"))))))),
            (15, pb((1, 15), meta(1764316640), (20, pb((3, "不该入库的思考"), (1, "先排车位。"))))),
            (132, pb((1, 132), (20, pb((1, "工具步骤不入库"))))),
            (15, pb((1, 15), (20, pb((7, pb((1, "run"), (3, "{}"))), (1, "共 120 个车位。"))))),
            (14, pb((1, 14), (19, pb((3, pb((1, "加无障碍车位"))))))),
        ]
        db = sqlite3.connect(d / "conversations" / "g9.db")
        db.execute("create table steps(idx integer primary key, step_type int, step_payload blob)")
        db.executemany("insert into steps values(?,?,?)", [(i, t, p) for i, (t, p) in enumerate(steps)])
        db.commit()
        db.close()
        rows = antigravity.conversation_db_rows([d], "g9", "T")
        self.assertEqual([(r[0], r[2]) for r in rows], [
            ("user", "画一个停车场布置"), ("assistant", "先排车位。\n\n共 120 个车位。"), ("user", "加无障碍车位")])
        self.assertTrue(rows[0][1].startswith("2025-11-28T"))
        self.assertEqual(rows[2][1], "T")
        self.assertEqual(antigravity.conversation_db_rows([d], "没有", "T"), [])


class EmptySummaryRetry(unittest.TestCase):
    """内容太少时记的空摘要不算写过：正文后来读出来（消息数变了）就重新排队。"""

    def test_retry_after_content_appears(self):
        from hubcore import summarize as sm
        db = hdb.connect()
        key = "antigravity:retry1"
        hdb.upsert_session(db, {
            "key": key, "agent": "antigravity", "sid": "retry1", "cwd": None, "project_id": "bucket:retry-test",
            "title": "空摘要重试", "started": None, "updated": "2026-01-01T00:00:00Z", "n_user": 1, "n_msgs": 2,
            "resume": None, "archived": 0, "sig": "x", "state": None})
        db.commit()
        s = db.execute("select updated, n_msgs from sessions where key=?", (key,)).fetchone()
        sm._store(db, key, {"updated": s["updated"], "n_msgs": s["n_msgs"]}, BASE / "x.md", None)
        db.commit()
        self.assertNotIn(key, sm.due(db))                       # 消息数没变：不重排
        sm._store(db, key, {"updated": s["updated"], "n_msgs": (s["n_msgs"] or 0) + 100}, BASE / "x.md", None)
        db.commit()
        self.assertIn(key, sm.due(db))                          # 空记录 + 消息数变了：重排
        sm._store(db, key, {"updated": s["updated"], "n_msgs": 1}, BASE / "x.md", {"title": "t"})
        db.commit()
        self.assertNotIn(key, sm.due(db))                       # 写过真摘要：消息数再变也不重写
        db.execute("delete from summaries where key=?", (key,))
        db.execute("delete from sessions where key=?", (key,))
        db.commit()


class FakeSys:
    """假的进程表 / Terminal / 通知。"""
    def __init__(self):
        self.ps, self.cwd, self.tabs, self.front, self.sel = [], {}, set(), False, ""
        self.sent, self.jumped, self.ids, self.cleared, self.phoned = [], [], [], [], []
        self.idle, self.locked = 0.0, False

    def procs(self):
        return list(self.ps)

    def cwds(self, pids):
        return {p: self.cwd.get(p) for p in pids}

    def term(self):
        return (self.front, self.sel, set(self.tabs))

    def jump(self, tty):
        self.jumped.append(tty)
        return tty in self.tabs

    def notify(self, title, msg, sound, show, ident=None, pid=None):
        self.sent.append((title, msg, sound, show))
        self.ids.append(ident)

    def clear(self, idents):
        self.cleared.extend(idents)

    def presence(self):
        return (self.idle, self.locked)

    # hub run 包装（遥控）
    wraps, screens = (), {}

    def runs(self):
        return list(self.wraps)

    busy, looked = {}, 0     # tty → 在不在转圈（True / False / None 读不到）；问过几次屏幕

    def tty_busy(self, tty):
        return self.busy.get(tty)

    def screen(self, tty):
        self.looked += 1
        return self.screens.get(tty)

    def send(self, sock, req):
        self.sends = getattr(self, "sends", []) + [(sock, req)]
        return {"ok": True}


class LiveAgents(unittest.TestCase):
    """在线 agent：状态判定、排序、只在变化时提醒、看过算已读、缓存提醒、跳转、钩子输出。"""

    def setUp(self):
        from hubcore import live, config
        self.live_mod, self.config = live, config
        self.t = [1_800_000_000.0]
        self.sys = FakeSys()
        (Path(config.HUB_HOME) / "live.json").unlink(missing_ok=True)
        self.L = live.Live(system=self.sys, clock=lambda: self.t[0])
        self.sdir = Path(config.CLAUDE_SESSIONS)
        self.sdir.mkdir(parents=True, exist_ok=True)
        (Path(config.SETTINGS_PATH)).parent.mkdir(parents=True, exist_ok=True)
        live.save_settings({"live_notify": True, "live_sound": True, "live_cache_warn": True})
        self.sys.ps = [
            {"pid": 100, "ppid": 1, "tty": "ttys001", "comm": "zsh"},
            {"pid": 101, "ppid": 100, "tty": "ttys001", "comm": "claude"},
            {"pid": 102, "ppid": 101, "tty": "ttys001", "comm": "caffeinate"},
            {"pid": 200, "ppid": 1, "tty": "ttys002", "comm": "codex"},
            {"pid": 300, "ppid": 1, "tty": "ttys003", "comm": "agy"},
            {"pid": 400, "ppid": 1, "tty": "??", "comm": "codex"},          # 后台守护进程：不算
        ]
        self.sys.cwd = {101: "/x/a", 200: "/x/b", 300: "/x/c"}
        self.sys.tabs = {"ttys001", "ttys002", "ttys003"}

    def tearDown(self):
        for f in self.sdir.glob("*.json"):
            f.unlink()
        (Path(self.config.HUB_HOME) / "live.json").unlink(missing_ok=True)

    def claude(self, status, at, waiting_for=None):
        d = {"pid": 101, "sessionId": "c-live", "cwd": "/x/a", "status": status, "statusUpdatedAt": int(at * 1000)}
        if waiting_for:
            d["waitingFor"] = waiting_for
        (self.sdir / "101.json").write_text(json.dumps(d))

    def st(self):
        return {e["pid"]: e for e in self.L.tick()}

    def test_1_states_and_order(self):
        now = self.t[0]
        self.claude("waiting", now - 30)
        self.L.event({"agent": "codex", "event": "UserPromptSubmit", "sid": "x1", "pid": 200, "cwd": "/x/b"})
        self.L.event({"agent": "agy", "event": "Stop", "sid": "g1", "pid": 300, "fully_idle": True})
        es = self.L.tick()
        self.assertEqual([e["pid"] for e in es], [101, 200, 300])         # 等你 > 干活 > 空闲
        self.assertEqual([e["state"] for e in es], ["waiting", "working", "idle"])
        self.assertNotIn(400, [e["pid"] for e in es])
        self.assertEqual(es[0]["key"], "claude:c-live")
        self.assertEqual(es[1]["key"], "codex:x1")
        self.assertTrue(all(e["jumpable"] for e in es))
        self.assertEqual(self.sys.sent, [])                              # 第一次看到不提醒

    def test_2_alert_only_on_change_and_not_when_watching(self):
        now = self.t[0]
        self.claude("busy", now)
        self.st()
        self.t[0] += 60
        self.claude("idle", self.t[0])
        self.assertEqual(self.st()[101]["state"], "done")
        self.assertEqual(len(self.sys.sent), 1)
        self.assertIn("完成", self.sys.sent[0][0])
        self.t[0] += 5
        self.st()
        self.assertEqual(len(self.sys.sent), 1)                          # 状态没变不再提醒
        # 你正看着那个标签：完成直接算已读，也不提醒
        self.claude("busy", self.t[0]); self.st()
        self.sys.front, self.sys.sel = True, "ttys001"
        self.t[0] += 30
        self.claude("idle", self.t[0])
        self.assertEqual(self.st()[101]["state"], "idle")
        self.assertEqual(len(self.sys.sent), 1)

    def test_2a_own_dialog_is_not_waiting(self):
        """/usage 这类自己开的对话框（waitingFor=dialog open）：不报「等你」，关掉后也不报「完成」。"""
        jl = Path(self.config.CLAUDE_PROJECTS) / "-x-a" / "c-live.jsonl"
        jl.parent.mkdir(parents=True, exist_ok=True)
        last = self.t[0] - 600
        jl.write_text(json.dumps({"type": "assistant", "timestamp": datetime.datetime.fromtimestamp(last, datetime.timezone.utc).isoformat(),
                                  "message": {"content": [{"type": "text", "text": "x"}]}}) + "\n")
        try:
            self.claude("idle", last); self.st()
            self.t[0] += 10
            self.claude("waiting", self.t[0], "dialog open")
            self.assertEqual(self.st()[101]["state"], "idle")
            self.t[0] += 10
            self.claude("idle", self.t[0])                                   # Esc 关掉
            self.assertEqual(self.st()[101]["state"], "idle")
            self.assertEqual(self.sys.sent, [])
            self.t[0] += 10
            self.claude("waiting", self.t[0], "input needed")                # 真等你回复：照常提醒
            self.assertEqual(self.st()[101]["state"], "waiting")
            self.assertEqual(len(self.sys.sent), 1)
        finally:
            jl.unlink()

    def test_2b_notifications_withdrawn_when_handled(self):
        self.claude("busy", self.t[0]); self.st()
        self.t[0] += 10
        self.claude("waiting", self.t[0]); self.st()
        self.assertEqual(self.sys.ids[-1], "hub-101-waiting")
        self.t[0] += 10
        self.claude("busy", self.t[0]); self.st()                         # 你批准了：「等你」通知撤掉
        self.assertIn("hub-101-waiting", self.sys.cleared)
        self.t[0] += 10
        self.claude("idle", self.t[0]); self.st()
        self.assertEqual(self.sys.ids[-1], "hub-101-done")
        self.L.jump(101); self.st()                                       # 跳过去看了：「完成」通知撤掉
        self.assertIn("hub-101-done", self.sys.cleared)
        self.sys.ps = [p for p in self.sys.ps if p["pid"] != 101]
        self.st()
        self.assertEqual(self.L.posted, {})

    def test_2c_locked_screen_is_not_watching(self):
        """标签在最前，但锁屏了 / 人走开了：照样提醒，完成不算已读。"""
        self.sys.front, self.sys.sel = True, "ttys001"
        self.claude("busy", self.t[0]); self.st()
        self.sys.locked = True
        self.t[0] += 60
        self.claude("idle", self.t[0])
        self.assertEqual(self.st()[101]["state"], "done")
        self.assertIn("完成", self.sys.sent[-1][0])
        self.sys.locked, self.sys.idle = False, 600.0                     # 解锁了但一直没碰：仍未读
        self.t[0] += 5
        self.assertEqual(self.st()[101]["state"], "done")
        self.sys.idle = 1.0                                               # 回来动了鼠标：算看过
        self.t[0] += 5
        self.assertEqual(self.st()[101]["state"], "idle")
        self.assertIn("hub-101-done", self.sys.cleared)                   # 通知也撤了

    def test_3_jump_marks_seen(self):
        self.claude("busy", self.t[0]); self.st()
        self.t[0] += 10
        self.claude("idle", self.t[0])
        self.assertEqual(self.st()[101]["state"], "done")
        self.assertTrue(self.L.jump(101))
        self.assertEqual(self.sys.jumped, ["ttys001"])
        self.assertEqual(self.st()[101]["state"], "idle")
        self.assertFalse(self.L.jump(999))

    def test_3b_web_terminal_marks_seen(self):
        """2026-12-14 用户定：在网页终端（远程或本机）里打开、看快照、主动关掉，完成就算看过；开着不算一直在看。"""
        self.claude("busy", self.t[0]); self.st()
        self.t[0] += 10
        self.claude("idle", self.t[0])
        self.assertEqual(self.st()[101]["state"], "done")
        self.t[0] += 1
        self.L.mark_seen(101)                                             # 打开终端
        self.assertEqual(self.st()[101]["state"], "idle")
        self.claude("busy", self.t[0] + 1); self.st()                     # 开着终端时它又干完一轮：先显示未看
        self.t[0] += 10
        self.claude("idle", self.t[0])
        self.assertEqual(self.st()[101]["state"], "done")
        self.t[0] += 1
        self.L.mark_seen(101)                                             # 主动关掉终端
        self.assertEqual(self.st()[101]["state"], "idle")
        self.L.mark_seen(999)                                             # 不存在的：不出错
        self.L.mark_seen(None)

    def test_4_switches(self):
        self.live_mod.save_settings({"live_notify": False})
        self.L.event({"agent": "codex", "event": "UserPromptSubmit", "sid": "x2", "pid": 200}); self.st()
        self.L.event({"agent": "codex", "event": "PermissionRequest", "sid": "x2", "pid": 200})
        self.assertEqual(self.st()[200]["state"], "waiting")
        self.assertEqual(self.sys.sent[-1][2:], ("Funk", False))         # 只响提示音，不弹通知
        self.live_mod.save_settings({"live_sound": False})
        self.L.event({"agent": "codex", "event": "PostToolUse", "sid": "x2", "pid": 200, "tool": "shell"})
        e = self.st()[200]
        self.assertEqual((e["state"], e["tool"]), ("working", "shell"))
        n = len(self.sys.sent)
        self.L.event({"agent": "codex", "event": "Stop", "sid": "x2", "pid": 200}); self.st()
        self.assertEqual(len(self.sys.sent), n)                          # 两个开关都关：什么都不发
        self.live_mod.save_settings({"live_notify": True, "live_sound": True})

    def test_5_cache_warning_once(self):
        self.L.event({"agent": "agy", "event": "PreInvocation", "sid": "g2", "pid": 300}); self.st()
        self.t[0] += 5
        self.L.event({"agent": "agy", "event": "Stop", "sid": "g2", "pid": 300, "fully_idle": True}); self.st()
        n = len(self.sys.sent)
        self.t[0] += 52 * 60                                             # 60 分钟缓存还剩 8 分钟
        e = self.st()[300]
        self.assertEqual(len(self.sys.sent), n + 1)
        self.assertIn("缓存", self.sys.sent[-1][0])
        self.t[0] += 60
        self.st()
        self.assertEqual(len(self.sys.sent), n + 1)                      # 同一次回复只提醒一次
        self.t[0] += 3600
        self.assertEqual(self.st()[300]["state"], "done")

    def agy_db(self, cid, *status):
        import sqlite3
        d = self.config.ANTIGRAVITY_DIRS[0] / "conversations"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{cid}.db"
        f.unlink(missing_ok=True)
        with sqlite3.connect(f) as db:
            db.execute("create table steps(idx integer, step_type integer, status integer)")
            db.executemany("insert into steps values(?, 132, ?)", list(enumerate(status)))
        db.close()

    def agy(self, ev, sid, **k):
        self.L.event({"agent": "agy", "event": ev, "sid": sid, "pid": 300, **k})

    def go(self, sec=5):
        self.t[0] += sec
        return self.st()[300]

    IDLE = "⎿  Interrupted · What should Antigravity CLI do inste\n──\n>\n──\n? for shortcuts      auto · high\n\n"
    WAIT = "Run this command?\n> 1. Yes\n  2. No, cancel\n\nesc to cancel      auto · high\n"

    def test_6_agy_esc_is_not_waiting(self):
        """按 Esc 打断 agy：它不报 Stop。转圈停了、没有等批准的步骤、底栏回到空闲 → 空闲，不提醒，终端再刷几下也不跳。
        2026-12-20 用户报：打断之后中台一直说「可能在等你」，8 分钟报了 7 次。"""
        self.agy_db("g3", 3, 3)
        self.sys.busy, self.sys.screens = {"ttys003": True}, {"ttys003": self.IDLE}
        self.agy("PreInvocation", "g3"); self.st()
        for _ in range(12):                                               # 长时间思考 / 跑命令：没有钩子，但一直在转圈
            self.assertEqual(self.go(60)["state"], "working")
        self.assertEqual(self.sys.looked, 0)                              # 在转就不去读屏幕
        n = len(self.sys.sent)
        self.sys.busy = {"ttys003": False}                                # Esc
        self.assertEqual(self.go()["state"], "working")                   # 只看到一轮：先不下结论
        for i in range(30):
            e = self.go()
            self.assertEqual((e["state"], e["guess"]), ("idle", False), i)
        self.assertEqual((self.sys.looked, len(self.sys.sent)), (1, n))   # 屏幕只读一次；一条提醒都没有
        self.sys.busy = {"ttys003": True}                                 # 又说了一句，接着干
        self.agy("PreInvocation", "g3")
        self.assertEqual(self.go()["state"], "working")
        self.agy("Stop", "g3", fully_idle=True)
        self.assertEqual(self.go()["state"], "done")

    def test_6d_agy_approval_is_exact(self):
        """停在批准框：对话库里有等待的步骤（status=9）→「等你确认」，不带「推断」，只报一次；批准后回到干活；按 Esc 拒绝 → 空闲。"""
        self.agy_db("g5", 3, 9)
        self.sys.busy, self.sys.screens = {"ttys003": False}, {"ttys003": self.WAIT}
        self.agy("PostToolUse", "g5"); self.st()
        n = len(self.sys.sent)
        for _ in range(10):
            e = self.go()
            self.assertEqual((e["state"], e["guess"]), ("waiting", False))
        self.assertEqual(len(self.sys.sent), n + 1)
        self.assertNotIn("推断", self.sys.sent[-1][0])
        self.agy_db("g5", 3, 2); self.sys.busy = {"ttys003": True}
        self.assertEqual(self.go()["state"], "working")
        self.agy_db("g5", 3, 9); self.sys.busy = {"ttys003": False}; self.go()
        self.assertEqual(self.go()["state"], "waiting")
        self.agy_db("g5", 3, 6); self.sys.screens = {"ttys003": self.IDLE}
        self.assertEqual(self.go()["state"], "idle")
        # 别的等你的画面（对话库里看不出）：看底栏，标推断；什么都读不到：静止久了才猜；连终端都读不到：不猜
        for scr, after, want in ((self.WAIT, 5, ("waiting", True)), (None, 5, ("working", False)), (None, 20, ("waiting", True))):
            self.L.agy_still.clear(); self.sys.screens = {"ttys003": scr}
            self.agy("PreInvocation", "g5"); self.go()
            e = self.go(after)
            self.assertEqual((e["state"], e["guess"]), want, (scr, after))
        self.sys.busy = {}
        self.agy("PreInvocation", "g5"); self.go()
        self.assertEqual(self.go(600)["state"], "working")

    def test_6e_agy_background_task(self):
        """答完了但后台任务还在跑（Stop 带 fullyIdle=false）：先当在干活；过一会儿没自己接着干 → 完成、标「后台任务」，不再报「可能在等你」。
        一条条做清单时它很快会自己醒来接着干，中间不报。"""
        self.sys.busy, self.sys.screens = {"ttys003": False}, {"ttys003": self.IDLE}
        self.agy("PreInvocation", "g6"); self.st()
        n = len(self.sys.sent)
        for _ in range(3):                                                # 清单：每条之间歇 40 秒
            self.agy("Stop", "g6", fully_idle=False)
            for _ in range(8):
                self.assertEqual(self.go()["state"], "working")
            self.sys.busy = {"ttys003": True}
            self.agy("PreInvocation", "g6")
            self.assertEqual(self.go()["state"], "working")
            self.sys.busy = {"ttys003": False}
        self.assertEqual(len(self.sys.sent), n)
        self.agy("Stop", "g6", fully_idle=False)
        t = self.t[0]
        self.go(self.live_mod.AGY_BG - 5)
        e = self.go()
        self.assertEqual((e["state"], e["bg"], e["since"]), ("done", True, t))
        self.assertEqual(len(self.sys.sent), n + 1)
        self.assertIn("完成", self.sys.sent[-1][0])
        for _ in range(20):
            self.assertEqual(self.go()["state"], "done")
        self.assertEqual(len(self.sys.sent), n + 1)
        self.agy("PreInvocation", "g6"); self.sys.busy = {"ttys003": True}   # 后台任务完了，自己醒来
        self.assertEqual((self.go()["state"], self.st()[300]["bg"]), ("working", False))
        self.agy("Stop", "g6", fully_idle=True)
        e = self.go()
        self.assertEqual((e["state"], e["bg"]), ("done", False))

    def test_6f_remote_works_while_checking_agy(self):
        """中台核实 agy 在不在转要停半秒：这期间点开终端、发送都照常（2026-12-20 用户报：常出现「不是经 hub run 启动的」，再试一次又好）。
        中台刚重启、第一轮还没跑完时也一样。"""
        self.sys.wraps = [{"inner": "ttys003", "outer": "ttys013", "pid": 9, "sock": "/agy", "agent": "agy"},
                          {"inner": "ttys002", "outer": "ttys012", "pid": 8, "sock": "/codex", "agent": "codex"}]
        seen = []

        def busy(tty):                                                    # 正停下来看终端的当口
            seen.append((sorted(self.L.runs), self.L.send(300, text="继续").get("ok"), self.L.send(200, keys=["esc"]).get("ok")))
            return True
        try:
            self.sys.ps.sort(key=lambda p: p["pid"] != 300)               # agy 排最前：出问题的是排在它后面、还没轮到的终端
            self.agy("PreInvocation", "g7"); self.st()
            self.sys.tty_busy = busy
            for _ in range(3):
                self.go()
            self.assertEqual(seen, [([200, 300], True, True)] * 3)
            del self.sys.tty_busy
            fresh = self.live_mod.Live(system=self.sys, clock=lambda: self.t[0])
            self.assertEqual((fresh.runs, fresh.run_of(300)["sock"], fresh.send(300, text="继续")["ok"]), ({}, "/agy", True))
            self.assertIsNone(fresh.run_of(101))                          # 没经包装启动的：照实说不能遥控
            self.assertFalse(fresh.send(101, text="x")["ok"] or fresh.send(99999, text="x")["ok"] or fresh.send(None, text="x")["ok"])
        finally:
            self.sys.wraps = ()

    def test_6c_agy_uses_inner_tty_when_wrapped(self):
        """经 hub run 启动：看 agy 自己的内层 pty 转不转，不看外层 Terminal 标签；读屏幕才问外层。"""
        self.sys.wraps = [{"inner": "ttys003", "outer": "ttys013", "pid": 9, "sock": "/x"}]
        self.sys.busy, self.sys.screens = {"ttys003": True, "ttys013": False}, {"ttys013": self.IDLE}
        try:
            self.agy("PreInvocation", "g4"); self.st()
            e = self.go(60)
            self.assertEqual((e["state"], e["tty"]), ("working", "ttys013"))
            self.sys.busy["ttys003"] = False
            self.go()
            self.assertEqual(self.go()["state"], "idle")
        finally:
            self.sys.wraps = ()

    def test_2d_claude_background_shell_is_done(self):
        """status=shell：回合已答完、只是还有后台命令在跑（如预览服务）。算完成，不再一直「干活中」。"""
        self.claude("busy", self.t[0]); self.st()
        self.t[0] += 60
        self.claude("shell", self.t[0])
        e = self.st()[101]
        self.assertEqual((e["state"], e["bg"]), ("done", True))
        self.assertIn("完成", self.sys.sent[-1][0])
        self.t[0] += 3600
        self.claude("shell", self.t[0] - 3600)
        self.L.jump(101)
        e = self.st()[101]
        self.assertEqual((e["state"], e["bg"]), ("idle", True))           # 看过之后：空闲，标「后台任务」
        self.t[0] += 10
        self.claude("idle", self.t[0])                                    # 后台命令结束：不算新的一轮完成
        self.assertEqual(self.st()[101]["state"], "idle")

    def test_6b_agy_no_hook_settings_are_not_a_turn(self):
        """agy 发第一句话前不触发钩子：只设信任文件夹、选模型（也会写对话库）不算干活、不弹「完成」；说了话才算。"""
        import sqlite3
        d = self.config.ANTIGRAVITY_DIRS[0] / "conversations"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "gnew.db"
        f.unlink(missing_ok=True)
        db = sqlite3.connect(f)
        db.execute("create table steps(idx integer, step_type integer, step_payload blob)")
        db.execute("insert into steps values(0, 7, x'00')")
        db.commit()
        self.L.lookup = lambda key, cwd, agent: {"key": "antigravity:gnew"} if agent == "antigravity" else {}
        touch = lambda: os.utime(f, (self.t[0], self.t[0]))
        touch(); self.st()
        n = len(self.sys.sent)
        for _ in range(3):                                                # 设置期间对话库一直在改
            self.t[0] += 10; touch()
            self.assertEqual(self.st()[300]["state"], "idle")
        self.t[0] += 60
        self.assertEqual(self.st()[300]["state"], "idle")
        self.assertEqual(len(self.sys.sent), n)                           # 没有「完成了」
        db.execute("insert into steps values(1, 14, x'00')"); db.commit()  # 你发了第一句话
        touch()
        self.assertEqual(self.st()[300]["state"], "working")
        self.t[0] += 60
        self.assertEqual(self.st()[300]["state"], "done")
        self.assertIn("完成", self.sys.sent[-1][0])
        db.close()

    def test_6c_agy_new_session_is_not_previous_conversation(self):
        """2026-12-14 用户报：项目里新开 agy、马上遥控，回看是同目录上一段对话。没说话前不给编号和标题，说了话换成它自己的。"""
        import sqlite3
        d = self.config.ANTIGRAVITY_DIRS[0] / "conversations"
        d.mkdir(parents=True, exist_ok=True)
        def conv(cid, n):
            f = d / f"{cid}.db"
            f.unlink(missing_ok=True)
            with sqlite3.connect(f) as db:
                db.execute("create table steps(idx integer, step_type integer, step_payload blob)")
                db.executemany("insert into steps values(?, 14, x'00')", [(i,) for i in range(n)])
            db.close()
            os.utime(f, (self.t[0], self.t[0]))
        born = {"gold": 0, "gother": 0, "gmine": self.t[0] + 20}
        self.L._agy_born = born.get
        cur = ["gold"]
        self.L.lookup = lambda key, cwd, agent: (
            {"key": key or f"antigravity:{cur[0]}", "title": "旧标题", "project": "甲", "project_id": "p"} if agent == "antigravity" else {})
        conv("gold", 3)
        e = self.st()[300]
        self.assertEqual((e["key"], e["title"], e["project"], e["state"]), (None, None, "甲", "idle"))
        self.t[0] += 10
        conv("gother", 5); cur[0] = "gother"                              # 同目录另一段早就有的对话在别处动了：也不是它的
        self.assertIsNone(self.st()[300]["key"])
        self.t[0] += 20
        conv("gmine", 1); cur[0] = "gmine"                                # 它自己新建的（没接钩子也认得出）
        e = self.st()[300]
        self.assertEqual((e["key"], e["state"]), ("antigravity:gmine", "working"))
        self.L.event({"agent": "agy", "event": "PreInvocation", "sid": "ghook", "pid": 300, "cwd": "/x/c"})
        self.assertEqual(self.st()[300]["key"], "antigravity:ghook")      # 接了钩子：以钩子为准

    def test_7_process_gone_and_hook_without_pid(self):
        self.L.event({"agent": "codex", "event": "PermissionRequest", "sid": "x9", "cwd": "/x/b"})   # 钩子没找到 pid
        self.assertEqual(self.st()[200]["state"], "waiting")              # 按工作目录对上
        self.sys.ps = [p for p in self.sys.ps if p["pid"] != 200]
        self.assertNotIn(200, self.st())
        self.assertFalse(self.L.event({"agent": "agy", "event": "PreToolUse", "sid": "g"}))  # 不接 agy 的 PreToolUse

    def test_7b_records_survive_restart(self):
        self.L.event({"agent": "codex", "event": "PermissionRequest", "sid": "x7", "pid": 200}); self.st()
        L2 = self.live_mod.Live(system=self.sys, clock=lambda: self.t[0])
        self.assertEqual({e["pid"]: e for e in L2.tick()}[200]["state"], "waiting")   # 服务重启：钩子记录还在
        self.sys.ps = [p for p in self.sys.ps if p["pid"] != 200]
        L2.tick()
        self.assertNotIn(200, self.live_mod.Live(system=self.sys).recs)              # 进程没了：记录清掉

    def test_8_hook_output_never_reaches_context(self):
        import subprocess
        cli = str(HERE.parent / "lib" / "hub_cli.py")
        run = lambda args, data: subprocess.run([sys.executable, cli, "hook", *args], input=json.dumps(data),
                                                capture_output=True, text=True, timeout=20, env=dict(os.environ, HUB_PORT="9"))      # 别把假事件报给正在用的中台
        for args, want in ((["UserPromptSubmit"], ""), (["Stop"], ""),
                           (["UserPromptSubmit", "--agent", "codex"], ""), (["PermissionRequest", "--agent", "codex"], ""),
                           (["Stop", "--agent", "codex"], "{}"), (["PreInvocation", "--agent", "agy"], "{}"),
                           (["Stop", "--agent", "agy"], "{}")):
            r = run(args, {"session_id": "s", "conversationId": "c", "cwd": "/nonexistent"})
            self.assertEqual((r.returncode, r.stdout.strip()), (0, want), args)

    def test_9_api(self):
        srv, hub = server.serve(port=8796, initial_scan=False, live_interval=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            hub.live.sys = self.sys
            hub.live.tick()
            g = lambda p: json.loads(urllib.request.urlopen(f"http://127.0.0.1:8796{p}", timeout=5).read())
            post = lambda p, b: urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:8796{p}", data=json.dumps(b).encode(), method="POST",
                headers={"Content-Type": "application/json", "X-Hub": "1"}), timeout=5)
            d = g("/api/live")
            self.assertEqual(len(d["agents"]), 3)
            self.assertIn("live_notify", d["settings"])
            self.assertEqual(json.loads(post("/api/live/settings", {"live_sound": False}).read())["live_sound"], False)
            post("/api/live/event", {"agent": "codex", "event": "PermissionRequest", "sid": "z", "pid": 200})
            hub.live.tick()
            self.assertEqual(g("/api/live")["agents"][0]["state"], "waiting")
            self.assertEqual(post("/api/live/jump", {"pid": 200}).status, 200)
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8796/api/live/jump", data=b'{"pid":200}',
                                                              method="POST"), timeout=5)            # 没有 X-Hub 头
        finally:
            srv.shutdown(); srv.server_close()
            self.live_mod.save_settings({"live_sound": True})


class Quick(unittest.TestCase):
    """随手问：归类、不当项目、开对话的命令、接口防护。"""

    def test_1_resolve_and_not_project(self):
        from hubcore import config, projects as hp, items as hi
        q = Path(config.QUICK_DIR) / "2026-11-30"
        q.mkdir(parents=True, exist_ok=True)
        (Path(config.QUICK_DIR) / "AGENTS.md").write_text("# 随手问\n", encoding="utf-8")
        db = hdb.connect()
        res = hp.Resolver(db)
        self.assertEqual(res.resolve(str(q)), "quick")                    # 有 AGENTS.md 也不当项目
        self.assertEqual(res.seen["quick"]["name"], "随手问")
        self.assertIsNone(hi.find_root_for(str(q)))                         # hub add 找不到项目根
        self.assertFalse((Path(config.QUICK_DIR) / ".hub").exists())
        indexer.scan(db)
        self.assertTrue(db.execute("select 1 from projects where id='quick' and kind='quick'").fetchone())

    def test_1b_outputs_discovered(self):
        """随手问里生成的图等：当天子文件夹和根目录的自动收进「随手问」，算交付（进最近交付），每个文件一条。"""
        from hubcore import config, items as hi
        q = Path(config.QUICK_DIR)
        (q / "2026-11-30").mkdir(parents=True, exist_ok=True)
        (q / "assets").mkdir(parents=True, exist_ok=True)
        for rel in ("2026-11-30/logo-a.png", "2026-11-30/logo-b.png", "说明.pdf", "assets/旧图.png"):
            (q / rel).write_bytes(b"x")
        (q / "AGENTS.md").write_text("# 随手问\n", encoding="utf-8")
        db = hdb.connect()
        indexer.scan(db)
        mine = [it for it in hi.q_recent(db, "quick", 50, True)]
        self.assertEqual(sorted(it["path"] for it in mine), ["2026-11-30/logo-a.png", "2026-11-30/logo-b.png", "说明.pdf"])
        self.assertTrue(all(it["project"] == "随手问" and it["delivered"] for it in mine))
        self.assertEqual(sorted(it["title"] for it in mine), ["logo-a", "logo-b", "说明"])
        self.assertIn("2026-11-30/logo-a.png", [it["path"] for it in hi.q_recent(db, None, 200, True)])   # 全局最近交付里也有
        it = next(x for x in mine if x["path"] == "说明.pdf")
        self.assertEqual(hi.q_item(db, "quick", it["id"])["item"]["path"], "说明.pdf")
        self.assertFalse((q / ".hub").exists())                             # 照旧不当项目、不写 .hub/
        for rel in ("2026-11-30/logo-a.png", "2026-11-30/logo-b.png", "说明.pdf", "assets/旧图.png"):
            (q / rel).unlink()

    def test_2_command(self):
        from hubcore import config
        self.assertEqual(server.quick_command("claude", ""), "claude")
        self.assertEqual(server.quick_command("agy", ""), "agy")
        self.assertIsNone(server.quick_command("rm -rf /", "x"))
        c = server.quick_command("agy", "第一行\n'引号' \"双引号\" $(echo 不该执行)")
        self.assertTrue(c.startswith('agy -i "$(cat '))
        f = Path(c.split("cat ", 1)[1].rsplit(")", 1)[0].strip("'"))
        self.assertTrue(str(f).startswith(str(config.HUB_HOME)))          # 问题写在中台自己的目录，不进 temp
        self.assertIn("$(echo 不该执行)", f.read_text(encoding="utf-8"))   # 原样当文字传，不在 shell 里展开
        self.assertTrue(server.quick_command("codex", "你好").startswith('codex "$(cat '))

    def test_3_api_rejects_unknown_agent(self):
        srv, hub = server.serve(port=8795, initial_scan=False, live_interval=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request("http://127.0.0.1:8795/api/quick", data=b'{"agent":"bash","text":"x"}', method="POST",
                                         headers={"Content-Type": "application/json", "X-Hub": "1"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 400)
            req = urllib.request.Request("http://127.0.0.1:8795/api/quick", data=b'{"agent":"claude"}', method="POST",
                                         headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(req, timeout=5)                      # 没有 X-Hub 头：拒绝（防网页偷开终端）
        finally:
            srv.shutdown(); srv.server_close()


class FakeWeb:
    """假网页推送（代替 relay.Relay）：记下推了什么。"""
    def __init__(self):
        self.phoned, self.ready = [], True

    def push_ready(self):
        return self.ready

    def push(self, title, body, pid=None, kind=None, level="active", url=None):
        self.phoned.append((title, body, kind, level))


class Phone(unittest.TestCase):
    """推到手机（网页推送）：何时推、推什么；没有开通知的设备就不推；人在不在电脑前能读出来。"""

    def test_1_presence(self):
        from hubcore import presence
        idle, locked = presence.presence()
        self.assertIsInstance(idle, float)
        self.assertIsInstance(presence.away(), bool)

    def test_2_no_device_no_push(self):
        from hubcore import live
        L = live.Live(system=FakeSys(), clock=lambda: 1_800_000_000.0)
        self.assertFalse(L.phone_ready())                                       # 没接网页推送
        w = L.web = FakeWeb(); w.ready = False
        self.assertFalse(L.phone_ready())                                       # 没有设备开通知
        w.ready = True
        self.assertTrue(L.phone_ready() and L.snapshot()["phone_ready"])

    def test_3_live_pushes_what_and_when(self):
        from hubcore import live, config
        live.save_settings({"live_phone": True})
        t = [1_800_000_000.0]
        fs = FakeSys()
        fs.ps = [{"pid": 101, "ppid": 1, "tty": "ttys001", "comm": "claude"}]
        fs.tabs = {"ttys001"}
        sd = Path(config.CLAUDE_SESSIONS); sd.mkdir(parents=True, exist_ok=True)
        f = sd / "101.json"
        st = lambda status: f.write_text(json.dumps({"sessionId": "c1", "status": status, "statusUpdatedAt": int(t[0] * 1000)}))
        L = live.Live(system=fs, clock=lambda: t[0])
        web = L.web = FakeWeb()
        L._spawn = lambda fn: fn()
        fs.phoned = web.phoned
        try:
            st("busy"); L.tick()
            t[0] += 720; st("idle"); L.tick()
            title, body, kind, level = fs.phoned[-1]
            self.assertEqual((title, level), ("Claude 完成了", "active"))
            self.assertIn("这一轮干了 12 分钟", body)
            t[0] += 5; st("busy"); L.tick()
            t[0] += 5; st("waiting"); L.tick()
            self.assertEqual(fs.phoned[-1][0], "Claude 等你确认")
            self.assertEqual(fs.phoned[-1][3], "timeSensitive")
            n = len(fs.phoned)
            fs.front, fs.sel, fs.idle = True, "ttys001", 30                    # 开着：标签在最前（Mac 不弹）手机也推
            k = len(fs.sent)
            t[0] += 5; st("busy"); L.tick(); t[0] += 5; st("idle"); L.tick()
            self.assertEqual((len(fs.phoned), len(fs.sent)), (n + 1, k))
            n = len(fs.phoned)
            fs.front, fs.idle = False, 0
            live.save_settings({"live_phone": False})                         # 关着、人在电脑前：先压着
            t[0] += 5; st("busy"); L.tick(); t[0] += 5; st("idle"); L.tick()
            self.assertEqual(len(fs.phoned), n)
            self.assertTrue(fs.sent)                                          # Mac 通知照常
            fs.idle = 130; t[0] += 5; L.tick()                                # 2 分钟没动：还没看 → 补推
            self.assertEqual(len(fs.phoned), n + 1)
            self.assertEqual(fs.phoned[-1][0], "Claude 完成了")
            t[0] += 5; L.tick()                                               # 只补一次
            self.assertEqual(len(fs.phoned), n + 1)
            n = len(fs.phoned)
            fs.idle = 0
            t[0] += 5; st("busy"); L.tick(); t[0] += 5; st("waiting"); L.tick()   # 压着
            t[0] += 5; st("busy"); L.tick()                                   # 你回复了：作废
            fs.locked = True; t[0] += 5; L.tick()
            self.assertEqual(len(fs.phoned), n)
            t[0] += 5; st("idle"); L.tick()                                   # 已锁屏时完成：直接推
            self.assertEqual(len(fs.phoned), n + 1)
            fs.locked = False
            n = len(fs.phoned)
            t[0] += 5; st("busy"); L.tick(); t[0] += 5; st("idle"); L.tick()   # 压着
            live.save_settings({"live_phone": True}); t[0] += 5; L.tick()     # 打开开关：立即补上
            self.assertEqual(len(fs.phoned), n + 1)
            self.assertTrue(fs.sent)                                          # Mac 通知照常
        finally:
            f.unlink(missing_ok=True)
            live.save_settings({"live_phone": True})


class FlowBoard(unittest.TestCase):
    """Flow 控制台：状态推导、只提醒要动手和卡住、完成不提醒、手机何时推、旗子、链接不越界、接口。"""

    def setUp(self):
        from hubcore import flowboard, live, config
        self.fb, self.config = flowboard, config
        live.save_settings({"live_notify": True, "live_sound": True, "live_phone": True})
        self.dir = Path(tempfile.mkdtemp(dir=BASE))
        self.t = [1_800_000_000.0]
        self.sys = FakeSys()
        self.L = live.Live(system=self.sys, clock=lambda: self.t[0])
        self.L._spawn = lambda fn: fn()
        self.web = self.L.web = FakeWeb()
        self.dead = set()
        self.B = flowboard.Board(self.L, is_alive=lambda pid: pid not in self.dead, folder=self.dir)

    def put(self, state, rid="20270115-080000", pid=901, **k):
        d = {"id": rid, "title": "测试片", "kind": "video", "state": state, "step": "v01：生成中", "reason": None, "pid": pid, "port": 1,
             "started": self.t[0] - 60, "updated": self.t[0], "credits": {"before": 100, "after": None, "expected": 24},
             "items": [{"id": "v01", "state": "done", "cost": 12, "file": None, "error": None}, {"id": "v02", "state": "gen", "cost": 12, "file": None, "error": None}], **k}
        (self.dir / f"{rid}.json").write_text(json.dumps(d))

    def test_1_derive_and_brief(self):
        self.assertIsNone(self.B.brief())
        self.put("running")
        self.assertEqual(self.B.brief(), {"id": "20270115-080000", "state": "running", "done": 1, "total": 2})
        self.t[0] += self.fb.QUIET + 1
        self.assertEqual(self.B.runs()[0]["state"], "stalled")               # 活着但很久没动
        self.dead.add(901)
        self.assertEqual(self.B.runs()[0]["state"], "lost")                  # 进程没了
        self.assertIsNone(self.B.brief())
        self.put("done")
        self.assertEqual(self.B.runs()[0]["state"], "done")                  # 正常结束后进程没了不算中断
        (self.dir / "20270115-080001.json").write_text("{坏的")
        (self.dir / "别的.json").write_text("{}")
        self.assertEqual(len(self.B.runs()), 1)

    def test_2_alerts(self):
        self.put("needs_user", reason="旧的"); self.B.tick()
        self.assertEqual(self.sys.sent, [])                                  # 服务刚启动的第一轮不提醒
        self.put("running"); self.B.tick()
        self.put("needs_user", reason="要登录"); self.B.tick(); self.B.tick()
        self.assertEqual(len(self.sys.sent), 1)                              # 同一状态只提醒一次
        self.assertEqual(self.sys.sent[0][0], "Flow 需要你")
        self.assertIn("要登录", self.sys.sent[0][1])
        self.assertEqual(self.web.phoned, [("Flow 需要你", "测试片\n要登录", "flow", "timeSensitive")])
        self.put("running"); self.B.tick()
        self.assertEqual(self.sys.cleared, ["hub-flow-20270115-080000"])     # 处理完撤掉
        self.put("done"); self.B.tick()
        self.assertEqual((len(self.sys.sent), len(self.web.phoned)), (1, 1)) # 完成不打扰
        self.put("running", rid="20270115-090000", pid=902); self.B.tick()
        self.put("stopped", rid="20270115-090000", pid=902, reason="你在中台点了停止"); self.B.tick()
        self.assertEqual(len(self.sys.sent), 1)                              # 自己点的停止不用再告诉自己
        self.put("running", rid="20270115-100000", pid=903); self.B.tick()
        self.dead.add(903); self.B.tick()
        self.assertEqual(self.sys.sent[-1][0], "Flow 意外中断")

    def test_3_phone_hold_until_away(self):
        from hubcore import live
        live.save_settings({"live_phone": False})
        self.put("running"); self.B.tick()
        self.put("needs_user", reason="要登录"); self.B.tick()
        self.assertEqual(self.web.phoned, [])                                # 关着、人在电脑前：压着
        self.sys.locked, self.L.pres = True, None; self.B.tick(); self.B.tick()
        self.assertEqual(len(self.web.phoned), 1)                            # 离开后补推一次
        self.sys.locked, self.L.pres = False, None
        self.put("running"); self.B.tick()
        self.put("needs_user", reason="要登录"); self.B.tick()
        self.put("running"); self.B.tick()
        self.sys.locked, self.L.pres = True, None; self.B.tick()
        self.assertEqual(len(self.web.phoned), 1)                            # 已处理：作废

    def test_4_flags(self):
        rid = "20270115-080000"
        self.put("running")
        self.assertFalse(self.B.flag(rid, "go"))                             # 没在等登录，不能「继续」
        self.assertTrue(self.B.flag(rid, "stop") and (self.dir / f"{rid}.stop").exists())
        self.put("needs_user", wait="login")
        self.assertTrue(self.B.flag(rid, "go") and (self.dir / f"{rid}.go").exists())
        self.put("done")
        self.assertFalse(self.B.flag(rid, "stop"))
        for bad in ("../../x", "", None, "20270115-080000/../x"):
            self.assertFalse(self.B.flag(bad, "stop"))

    def test_5_links_stay_inside_projects(self):
        import sqlite3
        root = self.dir / "项目"; root.mkdir(); (root / "a.mp4").write_bytes(b"x"); (self.dir / "外面.mp4").write_bytes(b"x")
        db = sqlite3.connect(":memory:"); db.row_factory = sqlite3.Row
        db.execute("create table projects(id, root, kind)"); db.execute("insert into projects values('p1', ?, 'project')", (str(root),))
        mk = lambda f: [{"id": "v", "state": "done", "cost": 1, "file": str(f), "error": None}]
        self.put("done", items=mk(root / "a.mp4"))
        ln = self.B.snapshot(db)["runs"][0]["items"][0]["link"]
        self.assertEqual((ln["pid"], ln["rel"], ln["video"]), ("p1", "a.mp4", True))
        shutil.copy2(Path(__file__).resolve().parents[1] / "notifier" / "icon-1024.png", root / "图.png")
        self.put("done", items=mk(root / "图.png"))
        self.assertEqual(self.B.thumb(db, "20270115-080000", "v")[:2], b"\xff\xd8")     # 缩略图是 JPEG
        self.assertIsNone(self.B.thumb(db, "20270115-080000", "没有"))
        self.assertIsNone(self.B.thumb(db, "../x", "v"))
        for f in (self.dir / "外面.mp4", root / ".." / "外面.mp4", root / "没有.mp4"):
            self.put("done", items=mk(f))
            self.assertIsNone(self.B.snapshot(db)["runs"][0]["items"][0]["link"])
            self.assertIsNone(self.B.thumb(db, "20270115-080000", "v"))      # 项目外的文件也不给缩略图
        s = json.dumps(self.B.snapshot(db), ensure_ascii=False)
        self.assertNotIn(str(self.dir), s)                                   # 页面拿不到本机绝对路径

    def test_6_remote_allowlist(self):
        from hubcore.relay import allowed
        self.assertTrue(allowed("GET", "/api/flow") and allowed("GET", "/api/flow/thumb/20270115-080000/v") and allowed("POST", "/api/flow/stop") and allowed("POST", "/api/flow/go"))
        self.assertFalse(allowed("POST", "/api/flow/show") or allowed("GET", "/api/flow/stop") or allowed("POST", "/api/flow"))


class Portal(unittest.TestCase):
    """传送门栏目：可选、只读状态与台账、经声明的命令投发送单、不出项目根、远程白名单最小。"""

    def setUp(self):
        from hubcore import portal
        self.P = portal
        self.dir = Path(tempfile.mkdtemp(prefix="portal_"))
        self.inbox = self.dir / "inbox"
        (self.inbox / "2027-01-15_0900_示例").mkdir(parents=True)
        (self.inbox / "2027-01-15_0900_示例" / "001_文字.md").write_text("甲方说红线退 3 米\n", encoding="utf-8")
        self.log = self.dir / "argv.json"
        fake = self.dir / "fake_send.py"
        fake.write_text("import json,sys\njson.dump(sys.argv[1:], open(%r,'w'), ensure_ascii=False)\nprint('已投入出件箱 X')\n" % str(self.log))
        led = self.inbox / "ledger.jsonl"
        led.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in [
            {"at": "2027-01-15T09:00:00+08:00", "dir": "in", "batch": "0115-01", "batch_dir": "2027-01-15_0900_示例",
             "label": "示例", "items": [{"seq": 1, "kind": "text", "status": "ok", "file": "001_文字.md", "size": 20, "sha256": "x"}]},
            {"at": "2027-01-15T09:05:00+08:00", "dir": "out", "agent": "Claude Code", "project": "示例项目",
             "note": "方案", "status": "sent", "files": [{"name": "a.pdf", "size": 10, "status": "sent", "sha256": "y"}]},
            {"at": "2027-01-15T09:06:00+08:00", "dir": "pull", "batch": "0115-01", "project": str(self.dir / "示例项目"), "copied": 1},
        ]) + "\n", encoding="utf-8")
        (self.inbox / "index.json").write_text(json.dumps({"batches": [
            {"batch_id": "0115-02", "dir": "2027-01-15_未归类", "label": None, "status": "sealed", "item_count": 2,
             "opened_at": "2027-01-15T10:00:00+08:00"},
            {"batch_id": "0115-03", "dir": "2027-01-15_1100_示例", "label": "示例", "status": "sealed", "item_count": 1,
             "opened_at": "2027-01-15T11:00:00+08:00", "project_root": "/x/示例"},
            {"batch_id": "0115-04", "dir": "2027-01-15_未归类_2", "label": None, "status": "sealed", "item_count": 1,
             "opened_at": "2027-01-15T12:00:00+08:00", "ignored": True},
            {"batch_id": "0115-05", "dir": "2027-01-15_1300_开着", "label": "开着", "status": "open", "item_count": 1,
             "opened_at": "2027-01-15T13:00:00+08:00"}]}, ensure_ascii=False), encoding="utf-8")
        fake_cli = self.dir / "fake_cli.py"
        fake_cli.write_text("import json,sys\njson.dump(sys.argv[1:], open(%r,'w'), ensure_ascii=False)\nprint('ok')\n" % str(self.dir / "cli.json"))
        self.status = self.dir / "status.json"
        self.status.write_text(json.dumps({"name": "示例传送门", "pid": os.getpid(), "login_state": "ok",
                                           "window_open": True, "outbox_pending": 0, "inbox": str(self.inbox),
                                           "ledger": str(led), "send_cmd": [sys.executable, str(fake)],
                                           "cli": [sys.executable, str(fake_cli)]}), encoding="utf-8")
        self.old = portal.STATUS
        portal.STATUS = str(self.status)

    def tearDown(self):
        self.P.STATUS = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_1_optional(self):
        self.P.STATUS = str(self.dir / "nope.json")
        self.assertEqual(self.P.snapshot(), {"installed": False})

    def test_2_snapshot_no_content_no_paths(self):
        s = self.P.snapshot()
        self.assertTrue(s["installed"] and s["status"]["online"])
        self.assertEqual([e["dir"] for e in s["events"]], ["pull", "out", "in"])
        j = json.dumps(s, ensure_ascii=False)
        self.assertNotIn("红线", j)                      # 时间线只有元数据，不含消息正文
        self.assertNotIn(str(self.dir), j)               # 页面拿不到本机绝对路径
        self.assertNotIn("send_cmd", j)

    def test_3_send_uses_declared_cmd(self):
        f = self.dir / "x.pdf"; f.write_bytes(b"%PDF")
        r = self.P.send([str(f)], note="立面", project="示例项目")
        self.assertTrue(r["ok"])
        argv = json.loads(self.log.read_text())
        self.assertEqual(argv[0], str(f))
        self.assertIn("--note", argv); self.assertIn("中台", argv)
        with self.assertRaises(RuntimeError):
            self.P.send([])

    def test_4_item_paths_stay_in_root(self):
        root = self.dir / "proj"; (root / "out").mkdir(parents=True)
        (root / "out" / "a.png").write_bytes(b"1"); (root / "out" / ".hidden").write_bytes(b"1")
        (self.dir / "secret.txt").write_text("s")
        got = self.P.item_paths(str(root), {"kind": "gallery", "files": ["out/a.png", "../secret.txt"]})
        self.assertEqual(got, [str((root / "out" / "a.png").resolve())])
        got = self.P.item_paths(str(root), {"kind": "folder", "path": "out", "files": ["out"]})
        self.assertEqual([os.path.basename(x) for x in got], ["a.png"])

    def test_4b_page_goes_with_its_assets(self):
        """网页成果：用到旁边素材的打成一个 zip，单文件的原样；没用到的邻居、隐藏文件、项目外的不带。"""
        import zipfile
        from hubcore import files, pack
        old, pack.ROOT = pack.ROOT, self.dir / "packs"
        try:
            root = self.dir / "proj"; d = root / "课件"; (d / "img").mkdir(parents=True); (d / "js").mkdir()
            (self.dir / "secret.txt").write_text("s"); (root / "共用.css").write_text("body{background:url(课件/img/bg.png)}")
            (d / "index.html").write_text("""<link href="../共用.css?v=2"><script src='js/a.js'></script><img src="img/%E4%B8%80.png">
              <a href="../../secret.txt">x</a><a href="https://hub.example.com/z.png">y</a>""", encoding="utf-8")
            (d / "js" / "a.js").write_text("const f = i => `img/${i}.png`; load('data.json')")
            for n in ("img/一.png", "img/2.png", "img/bg.png", "img/.藏", "data.json", "别的成果.pdf"):
                (d / n).write_bytes(b"1")
            f = pack.bundle(str(root), "课件/index.html")
            self.assertEqual(os.path.basename(f), "课件.zip")
            with zipfile.ZipFile(f) as z:
                got = sorted(z.namelist())
            self.assertEqual(got, sorted(["课件/共用.css"] + ["课件/课件/" + x for x in ("index.html", "js/a.js", "data.json", "img/一.png", "img/2.png", "img/bg.png")]))
            self.assertEqual(self.P.item_paths(str(root), {"kind": "html", "files": ["课件/index.html"]}), [f])
            st = files.stat(str(root), "课件/index.html", True)
            self.assertEqual((st["name"], st["size"]), ("课件.zip", os.path.getsize(f)))
            self.assertEqual(files.hashes(str(root), "课件/index.html", 0, 9, True)["h"], [hashlib.sha256(Path(f).read_bytes()).hexdigest()])
            one = root / "工具.html"; one.write_text("<p>自己就够</p><img src='data:image/png;base64,AAAA'>", encoding="utf-8")
            self.assertEqual(pack.bundle(str(root), "工具.html"), str(one.resolve()))
            self.assertIsNone(pack.bundle(str(root), "../secret.html"))
            pack._memo.clear(); cap, pack.MAX_BYTES = pack.MAX_BYTES, 1
            try:
                with self.assertRaises(RuntimeError):
                    pack.bundle(str(root), "课件/index.html")
            finally:
                pack.MAX_BYTES = cap
        finally:
            pack.ROOT = old; pack._memo.clear()

    def test_4c_held(self):
        """发不动的时候照实说：窗口关了、条数用完、只够发一部分。传送门自己留 1 条。"""
        h = lambda left, need, win=True: self.P.held({"window_open": win, "reply_quota_left": left}, need)      # noqa: E731
        self.assertEqual([h(10, 2), h(3, 2), h(2, 2), h(1, 2), h(0, 1), h(2, 1)], ["", "", "quota", "quota", "quota", ""])
        self.assertEqual((h(5, 9), h(9, 2, False), h(None, 2)), ("part", "window", ""))
        f = self.dir / "x.pdf"; f.write_bytes(b"%PDF")
        self.assertEqual(self.P.send([str(f)])["held"], "")
        s = json.loads(self.status.read_text()); s["reply_quota_left"] = 1; self.status.write_text(json.dumps(s))
        self.assertEqual(self.P.send([str(f)])["held"], "quota")

    def test_5_text_only_inside_inbox(self):
        self.assertEqual(self.P.text_of("2027-01-15_0900_示例", "001_文字.md"), "甲方说红线退 3 米\n")
        self.assertIsNone(self.P.text_of("2027-01-15_0900_示例", "../ledger.jsonl"))
        self.assertIsNone(self.P.text_of("..", "status.json"))

    def test_9_htmlshot_allowlist(self):
        from hubcore.relay import allowed
        self.assertTrue(allowed("GET", "/api/htmlshot/abc?rel=x/index.html&m=phone"))
        self.assertFalse(allowed("POST", "/api/htmlshot/abc"))

    def test_8_clip_to_mac(self):
        calls = []

        class FakeSub:
            @staticmethod
            def run(args, **kw):
                calls.append((args, kw.get("input")))
                return type("R", (), {"returncode": 0})()
        real = self.P.subprocess
        self.P.subprocess = FakeSub
        try:
            self.assertEqual(self.P.clip_text("一段话")["chars"], 3)
            self.assertEqual(calls[-1], (["/usr/bin/pbcopy"], "一段话".encode()))
            with self.assertRaises(RuntimeError):
                self.P.clip_text("  ")
            img = self.dir / "a.png"; img.write_bytes(b"\x89PNG")
            self.assertTrue(self.P.clip_image(str(img))["image"])
            self.assertIn("PNGf", calls[-1][0][2])
            self.assertFalse(img.exists())                     # 暂存图用完即删
        finally:
            self.P.subprocess = real

    def test_7_triage_assign_skip(self):
        t = self.P.triage()
        self.assertEqual([b["batch_id"] for b in t], ["0115-02"])      # 已对上项目、已忽略、还开着的都不算
        self.assertEqual(self.P.snapshot()["triage"][0]["batch_id"], "0115-02")
        self.P.assign("0115-02", "/x/项目")
        self.assertEqual(json.loads((self.dir / "cli.json").read_text()), ["assign", "0115-02", "--project", "/x/项目"])
        self.P.skip("0115-02")
        self.assertEqual(json.loads((self.dir / "cli.json").read_text()), ["skip", "0115-02"])
        with self.assertRaises(RuntimeError):
            self.P.skip("0115-03")                                       # 不在待分拣里的不让动

    def test_6_remote_allowlist(self):
        from hubcore.relay import allowed
        self.assertTrue(allowed("GET", "/api/portal") and allowed("POST", "/api/portal/send-item"))
        self.assertTrue(allowed("POST", "/api/portal/assign") and allowed("POST", "/api/portal/skip"))
        self.assertTrue(allowed("POST", "/api/portal/clip") and allowed("POST", "/api/portal/upload?up=x&to=mac"))  # 手机 → Mac 剪贴板
        for m, p in (("POST", "/api/portal/send"), ("GET", "/api/portal/text?b=x&f=y"),
                     ("POST", "/api/portal/reveal"), ("POST", "/api/portal")):
            self.assertFalse(allowed(m, p), p)


class Drop(unittest.TestCase):
    """发到我的设备：只给选中的设备、满 1 小时删内容、按片段取、到期记录不含内容。"""
    A, B = "a" * 16, "b" * 16

    def setUp(self):
        from hubcore import drop, relay
        self.D, self.relay = drop, relay
        self.old, drop.ROOT = drop.ROOT, Path(tempfile.mkdtemp(prefix="drop_")) / "drops"

    def tearDown(self):
        shutil.rmtree(self.D.ROOT.parent, ignore_errors=True)
        self.D.ROOT = self.old

    def put(self, name, data, draft="draft0001"):
        half = len(data) // 2
        self.D.stage(draft, name, "upload" + str(abs(hash(name)) % 1000), 0, len(data), data[:half])
        self.D.stage(draft, name, "upload" + str(abs(hash(name)) % 1000), half, len(data), data[half:])

    def get(self, d, path, rng=None, method="GET", body=None):
        return self.relay.Relay._drop(d, method, path, {"range": rng} if rng else {}, body)

    def test_1_only_target_device(self):
        self.put("方案 a.bin", b"0123456789")
        m = self.D.send(self.A, "看 https://x.cn/a", "draft0001")
        self.assertEqual(self.D.for_device(self.B), [])
        it = self.D.for_device(self.A)[0]
        self.assertEqual((it["text"], it["files"][0]["name"]), ("看 https://x.cn/a", "方案 a.bin"))
        u = f"/api/drop/file/{m['id']}/0/x"
        self.assertEqual(self.get(self.B, u)[0], 404)
        self.assertFalse(self.D.seen(self.B, m["id"]) or self.D.delete(m["id"], self.B))
        st, h, data = self.get(self.A, u, "bytes=0-3")
        self.assertEqual((st, h["range"], data), (206, "bytes 0-3/10", b"0123"))
        self.assertEqual(self.D.for_mac()[0]["state"], "new")
        self.assertEqual(self.get(self.A, "/api/drop/seen", method="POST", body=json.dumps({"id": m["id"]}).encode())[0], 200)
        self.assertEqual(self.D.for_mac()[0]["state"], "seen")
        self.assertEqual(self.get(self.A, u, "bytes=4-99")[2], b"456789")
        self.assertEqual(self.D.for_mac()[0]["state"], "taken")
        for bad in ("../../x", m["id"] + "/9/x", m["id"] + "/0x"):
            self.assertEqual(self.get(self.A, "/api/drop/file/" + bad)[0], 404)
        self.assertEqual(os.stat(self.D.ROOT).st_mode & 0o777, 0o700)

    def test_2_expire(self):
        self.put("机密.txt", b"secret")
        m = self.D.send(self.A, "口令 123", "draft0001")
        self.assertEqual(round(m["exp"] - m["at"]), 3600)
        m["exp"] = m["at"] - 1; self.D._save(m)                       # 到点：清理之前也取不到
        self.assertIsNone(self.D.file(self.A, m["id"], 0))
        self.assertEqual(self.D.for_device(self.A), [])
        left = "".join(p.read_text() for p in self.D.ROOT.rglob("*") if p.is_file())
        self.assertNotIn("口令", left); self.assertNotIn("secret", left); self.assertNotIn("机密", left)
        r = self.D.for_mac()[0]
        self.assertTrue(r["dead"]); self.assertEqual((r["state"], r["kind"]), ("new", "文字、1 个文件"))
        self.D.prune(m["exp"] + 86401)
        self.assertEqual(self.D.for_mac(), [])
        self.put("没发.txt", b"xx")
        self.D.prune(__import__("time").time() + 3700)                 # 没发出去的草稿也清
        self.assertEqual(list(self.D.ROOT.iterdir()), [])

    def test_3_refuse_and_revoke(self):
        for a in ((self.A, " ", None), (self.A, "x" * 100001, None), (self.A, "x", "../etc")):
            with self.assertRaises(RuntimeError):
                self.D.send(*a)
        self.D.stage("draft0002", "a.bin", "upload9", 0, 10, b"123")
        with self.assertRaises(RuntimeError):
            self.D.send(self.A, "x", "draft0002")                      # 文件没传完不让发
        self.D.send(self.A, "x"); self.D.send(self.B, "y")
        self.D.drop_device(self.A)
        self.assertEqual([m["to"] for m in self.D.for_mac()], [self.B])

    def test_4_allowlist(self):
        al = self.relay.allowed
        self.assertTrue(al("GET", "/api/drop") and al("GET", "/api/drop/file/x/0/a") and al("POST", "/api/drop/seen") and al("POST", "/api/drop/del"))
        self.assertFalse(al("POST", "/api/drop/send") or al("POST", "/api/drop/upload") or al("POST", "/api/relay/rename") or al("GET", "/api/dropx"))

    def test_5_alias_survives_login(self):
        relay = self.relay
        old = relay._load(relay.DEVS, {})
        try:
            relay._save(relay.DEVS, {self.A: {"state": "paired", "name": "Windows 电脑", "key": "x"}})
            R = relay.Relay.__new__(relay.Relay)
            R.status = lambda: None
            R.rename(self.A, " 公司\n Windows ")
            rec = relay.Relay.devices()[self.A]
            rec["name"] = "Windows 电脑"                               # 登录会重写 name，不动 alias
            self.assertEqual(relay.dname(rec), "公司 Windows")
            R.rename(self.A, "")
            self.assertEqual(relay.dname(relay.Relay.devices()[self.A]), "Windows 电脑")
        finally:
            relay._save(relay.DEVS, old)


class Usage(unittest.TestCase):
    """额度环：零成本数据源；agy 只在干活中每 5 分钟、干完那一刻查（用户定 2026-12-13）。"""
    AGY = {"usage": {"total_tokens": 0}, "command": {"data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.99, "reset_time": "2026-12-20T00:49:22Z"},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.58, "reset_time": "2026-12-13T19:14:59Z"}]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-5h", "window": "5h", "remaining_fraction": 0.1}]}]}}}

    def setUp(self):
        from hubcore import usage
        self.U = usage
        self.t = [datetime.datetime(2026, 12, 13, 12, tzinfo=datetime.timezone.utc).timestamp()]   # 早于 5h 重置时间
        self.calls = []
        self.u = usage.Usage(clock=lambda: self.t[0], runner=lambda: self.calls.append(1) or self.AGY, spawn=lambda fn: fn())

    def test_1_parse(self):
        v = self.U.parse_agy(self.AGY)
        self.assertEqual((v["used"], v["window"], v["week"]), (42.0, "5h", 1.0))   # 只取 Gemini 组，不看第三方模型组
        c = self.U.parse_claude({"at": 1, "rate_limits": {"five_hour": {"used_percentage": 37, "resets_at": 2e9},
                                                          "seven_day": {"used_percentage": 12, "resets_at": 3e9}}}, 1.9e9)
        self.assertEqual((c["used"], c["resets_at"], c["week"]), (37.0, 2e9, 12.0))   # 重置时间是 5h 的
        c = self.U.parse_claude({"rate_limits": {"five_hour": {"used_percentage": 37, "resets_at": 1e9}}}, 1.9e9)
        self.assertEqual((c["used"], c["stale"]), (0.0, True))              # 已过重置时间
        self.assertIsNone(self.U.parse_claude({"rate_limits": {}}, 1))
        x = self.U.parse_codex({"primary": {"used_percent": 1.0, "window_minutes": 43200, "resets_at": 5}, "secondary": None})
        self.assertEqual((x["used"], x["window"]), (1.0, "30 天"))
        x = self.U.parse_codex({"primary": {"used_percent": 9, "window_minutes": 10080},
                                "secondary": {"used_percent": 30, "window_minutes": 300}})
        self.assertEqual((x["used"], x["window"], x["week"]), (30.0, "5h", 9.0))   # 有 5h 窗口优先

    def test_2_agy_follows_work(self):
        work = [{"agent": "antigravity", "state": "working"}]
        idle = [{"agent": "antigravity", "state": "idle"}, {"agent": "claude", "state": "working"}]
        self.u.observe(idle)
        self.assertEqual(len(self.calls), 1)                                 # 还没有数：开机查一次
        for _ in range(10):
            self.t[0] += 60; self.u.observe(idle)
        self.assertEqual(len(self.calls), 1)                                 # agy 没干活：不查
        self.t[0] += 3; self.u.observe(work)
        self.assertEqual(len(self.calls), 2)                                 # 开始干活（距上次 ≥ 5 分钟）
        for _ in range(4):
            self.t[0] += 60; self.u.observe(work)
        self.assertEqual(len(self.calls), 2)
        self.t[0] += 60; self.u.observe(work)
        self.assertEqual(len(self.calls), 3)                                 # 干活中满 5 分钟再查
        self.t[0] += 30; self.u.observe(idle)
        self.assertEqual(len(self.calls), 4)                                 # 干完那一刻查一次
        self.t[0] += 600; self.u.observe(idle)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.u.brief()["antigravity"]["used"], 42.0)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        shutil.rmtree(BASE, ignore_errors=True)
