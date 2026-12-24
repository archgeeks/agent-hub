"""本机中台服务：只监听 127.0.0.1；只接受 Host 为本机的请求；写操作要带 X-Hub 头（防跨站）。"""
import base64
import json
import mimetypes
import os
import queue
import secrets
import shlex
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import config, db as hdb, indexer, summarize
from . import items as hitems
from . import marks as hmarks
from . import thumbs as hthumbs
from . import projects as hp
from . import live as hlive
from . import relay as hrelay
from . import create as hcreate
from . import flowboard
from . import bigup as hbigup
from . import files as hfiles
from . import drop as hdrop
from . import pack as hpack
from . import portal as hportal
from . import htmlshot
from . import usage as husage


def _osa_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def terminal_script(line):
    """新开 Terminal 窗口运行 line，并把它摆到主屏右半边、通高（2026-12-14 作者：远程新建的会话是默认 24 行的矮窗口，
    远程遥控照 Mac 的行数显示，就只有上半屏）。一开始就定好大小，之后不用再改：行数一变，agy 就把整段对话重印一遍。
    摆不了（取不到屏幕、并进了别的窗口的标签）就保持系统默认，不影响启动。"""
    return f'''use framework "AppKit"
use scripting additions
tell application "Terminal"
 set t to do script {_osa_quote(line)}
 activate
end tell
try
 set s to item 1 of (current application's NSScreen's screens() as list)
 set {{{{fx, fy}}, {{fw, fh}}}} to s's frame()
 set {{{{vx, vy}}, {{vw, vh}}}} to s's visibleFrame()
 set box to {{(vx + vw / 2) as integer, (fh - vy - vh) as integer, (vx + vw) as integer, (fh - vy) as integer}}
 tell application "Terminal"
  set q to tty of t
  repeat with w in windows
   if (count of tabs of w) is 1 and (tty of tab 1 of w) is q then
    set bounds of w to box
    exit repeat
   end if
  end repeat
 end tell
end try'''


def open_terminal(cwd, cmd):
    line = f"cd {shlex.quote(cwd)} && {cmd}"
    subprocess.run(["osascript", "-e", terminal_script(line)], check=True, capture_output=True, timeout=15)


QUICK_CMD = {"claude": "claude", "codex": "codex", "agy": "agy"}


def quick_command(agent, text):
    """随手问：在终端里起官方 CLI。问题先写进文件再 "$(cat …)" 读入：多行、引号、长文本都不出错。"""
    if agent not in QUICK_CMD:
        return None
    cmd = QUICK_CMD[agent]
    if not text:
        return cmd
    d = config.HUB_HOME / "quick"
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("*.txt"):             # 只留一周
        if time.time() - old.stat().st_mtime > 7 * 86400:
            old.unlink(missing_ok=True)
    f = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{agent}.txt"
    f.write_text(text, encoding="utf-8")
    arg = f'"$(cat {shlex.quote(str(f))})"'
    return f"{cmd} -i {arg}" if agent == "agy" else f"{cmd} {arg}"


SUMMARY_BATCH = 6       # 每轮最多写几份摘要


def _project_root(db, pid):
    """正式项目、文件夹还在、不在受保护位置 → 根目录；否则 None。"""
    r = db.execute("select root, kind from projects where id=?", (pid,)).fetchone()
    if not r or r["kind"] != "project" or not r["root"] or hp.is_protected(r["root"]) or not os.path.isdir(r["root"]):
        return None
    return r["root"]


def _upload_root(db, pid):
    """上传能去的地方：正式项目，或随手问的文件夹（2026-12-07 用户：随手问新会话也要能传文件）。"""
    if pid == "quick":
        root = str(config.QUICK_DIR)
        os.makedirs(root, exist_ok=True)
        return root
    return _project_root(db, pid)


def cover_job(db, pid, iid):
    """封面要的 (项目根, 项目编号, 成果)；查库在锁里，生成在锁外。"""
    r = db.execute("select i.data, p.root from items i join projects p on p.id=i.pid where i.pid=? and i.id=?", (pid, iid)).fetchone()
    if not r or not r["root"] or hp.is_protected(r["root"]):
        return None
    return r["root"], pid, json.loads(r["data"])


def item_job(db, pid, iid):
    """成果「发到传送门」要的 (项目根, 项目名, 成果)；只给正式项目和随手问，不碰受保护位置。"""
    r = db.execute("select i.data, p.root, p.name, p.kind from items i join projects p on p.id=i.pid "
                   "where i.pid=? and i.id=?", (pid, iid)).fetchone()
    if not r or r["kind"] not in ("project", "quick") or not r["root"] or hp.is_protected(r["root"]):
        return None
    return r["root"], r["name"], json.loads(r["data"])


class Hub:
    def __init__(self, db_path=None, scan_interval=None, call=None):
        self.db = hdb.connect(db_path)
        self.lock = threading.Lock()
        self.interval = config.SCAN_INTERVAL if scan_interval is None else scan_interval
        self.wake = threading.Event()
        self.force = set()          # 会话结束钩子点名要马上摘要的
        self.call = call            # 测试时换成假模型
        self.live = hlive.Live(lookup=lambda key, cwd, agent: self.query(hlive.db_lookup, key, cwd, agent))
        self.relay = hrelay.Relay(self.live, resolve=self.resolve_file)       # 远程中继：serve() 里才真正连
        self.terms = {}                                                        # 本机中台页面开着的网页终端：编号 → Attach
        self.flow = self.live.flow = flowboard.Board(self.live)                 # Flow 出片进度：只读状态、只提醒
        self.relay.watch = {"overview": lambda: self.query(indexer.overview), "portal": self.portal, "drop": hdrop.sig}      # 变了就告诉远程开着的页面
        self.live.web = self.relay                                             # 手机提醒走网页推送

    def portal(self):
        snap = hportal.snapshot()
        if snap.get("triage"):      # 归入项目的下拉框：只给编号和名字，不给路径
            snap["projects"] = self.query(lambda db: [dict(id=r["id"], name=r["name"]) for r in db.execute(
                "select id, name from projects where kind='project' order by last_active desc")])
        return snap

    def drop(self):
        """Mac 本机的「发到我的设备」：能发给谁、发过的取没取。"""
        st = self.relay.status()
        devs = [{k: d.get(k) for k in ("d", "name", "online", "push", "seen")} | {"iphone": "iPhone" in (d.get("ua") or d.get("own") or "")}
                for d in st["devices"] if d["state"] == "paired"]
        devs.sort(key=lambda d: (not d["iphone"], -(d["seen"] or 0)))        # 默认第一个：最近用过的 iPhone
        return {"on": bool(st["configured"] and st["enabled"]), "online": st["state"] == "online", "devices": devs,
                "items": hdrop.for_mac(), "max": hcreate.UPLOAD_MAX}

    def drop_send(self, to, text, draft):
        if (self.relay.devices().get(to) or {}).get("state") != "paired":
            raise RuntimeError("先选一台配对过的设备")
        m = hdrop.send(to, text, draft)
        rid = None
        try:                                                        # 通知只说来了什么，不带正文和文件名
            rid = self.relay.push(f"Mac 发来{hdrop.kind(m)}", "1 小时内有效，点开查看", kind="drop", level="timeSensitive",
                                  url="/#/portal", only={to}, ttl=hdrop.TTL)
        except Exception:
            pass
        return {"ok": True, "id": m["id"], "pushed": bool(rid), "online": to in self.relay.online}

    def resolve_file(self, pid, rel, pack=False):
        """pack = 网页成果连同素材打成的 zip（pack.py；单文件网页就是它自己）。
        项目里的文件 → 本机路径；规则同 8766 文件服务：只给正式项目和随手问，不出项目根，不碰受保护位置。"""
        with self.lock:
            p = self.db.execute("select root, kind from projects where id=?", (pid,)).fetchone()
        if not p or p["kind"] not in ("project", "quick") or not p["root"] or hp.is_protected(p["root"]):
            return None
        root = os.path.realpath(p["root"])
        f = os.path.realpath(os.path.join(root, rel or "index.html"))
        if hfiles.private(f):                        # ~/.agents 本身是项目：里面中台的数据（设备钥匙、通行码）不能经远程取走
            return None
        if not f.startswith(root + "/") or not os.path.isfile(f):
            return None
        return hpack.bundle(root, rel) if pack else f

    def scan(self, full=False):
        with self.lock:
            return indexer.scan(self.db, full)

    def fresh(self, gap=3.0):
        """终端「回看」要最新内容（2026-12-05）：距上次按需扫描超过 gap 秒就先增量扫一次（全部约 0.6 秒）。"""
        now = time.time()
        if now - getattr(self, "_fresh_at", 0) >= gap:
            self._fresh_at = now
            self.scan()

    def query(self, fn, *a, **k):
        with self.lock:
            return fn(self.db, *a, **k)

    def summarize_due(self, limit=SUMMARY_BATCH, only_forced=False):
        """写到期的摘要。读写索引持锁，调模型不持锁，中台照常可用。"""
        with self.lock:
            forced = set(self.force)
            self.force.clear()
            keys = summarize.due(self.db, force_keys=forced)
            self.db.commit()
        if only_forced:
            keys = [k for k in keys if k in forced]
        done, errors = 0, []
        for key in keys[:limit]:
            try:
                if summarize.summarize_one(self.db, key, call=self.call, lock=self.lock):
                    done += 1
            except Exception as e:
                errors.append(type(e).__name__ + (f": {e}"[:80] if isinstance(e, RuntimeError) else ""))
        with self.lock:
            hdb.meta_set(self.db, "last_summary", {"at": hp.now_iso(), "done": done, "pending": max(0, len(keys) - done),
                                                    "errors": errors[:3]})
            self.db.commit()
        return {"done": done, "pending": max(0, len(keys) - done), "errors": errors}

    def poke(self, force_key=None):
        if force_key:
            self.force.add(force_key)
        self.wake.set()

    def loop(self):
        while self.interval > 0:
            self.wake.wait(self.interval)
            self.wake.clear()
            try:
                self.scan()
            except Exception:
                pass
            try:
                hthumbs.run(self.db, limit=8, lock=self.lock)
            except Exception:
                pass
            try:
                hdrop.prune()                                        # 发到我的设备：满 1 小时的内容删掉
            except Exception:
                pass
            if time.time() - getattr(self, "pruned", 0) > 3600:      # 每小时清一次：没了的成果的封面
                self.pruned = time.time()
                try:
                    hbigup.prune()                                   # 没传完的大文件：3 天没动就删
                except Exception:
                    pass
                try:
                    with self.lock:
                        hthumbs.prune(self.db)
                except Exception:
                    pass
            if time.time() - getattr(self, "pv_pruned", 0) > 300:   # 每 5 分钟：远程预览（原片没了/改了、30 天没看、超过容量上限）
                self.pv_pruned = time.time()
                try:
                    hrelay.prune_previews()
                except Exception:
                    pass
            try:
                auto = hp.load_settings().get("summaries_auto")
                if (auto or self.force) and (self.call or summarize.enabled()):   # 摘要没配置（关闭）：后台一次模型都不调
                    self.summarize_due(only_forced=not auto)
            except Exception:
                pass


def make_handler(hub, port, file_port=None):
    file_port = file_port or port + 1
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class H(BaseHTTPRequestHandler):
        server_version = "StudioHub/1"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8", cache="no-store"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _guard(self):
            if self.headers.get("Host") not in allowed_hosts:
                self._send(403, {"error": "host"})
                return False
            return True

        def do_GET(self):
            if not self._guard():
                return
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            path = unquote(u.path)
            try:
                if path == "/api/ping":
                    return self._send(200, {"ok": True})
                if path == "/api/overview":
                    return self._send(200, hub.query(indexer.overview))
                if path == "/api/project/parents":      # 新建项目可选的位置；本机还能在访达里选
                    return self._send(200, {"parents": hub.query(hcreate.parents),
                                            "local": self.headers.get("X-Hub-Remote") != "1"})
                if path.startswith("/api/project/"):
                    r = hub.query(indexer.project, path[len("/api/project/"):])
                    return self._send(200 if r else 404, r or {"error": "not found"})
                if path.startswith("/api/session/"):
                    if q.get("fresh"):
                        hub.fresh()
                    start = int(q["start"]) if q.get("start") not in (None, "") else None
                    r = hub.query(indexer.session, path[len("/api/session/"):], start, int(q.get("limit", 400)))
                    return self._send(200 if r else 404, r or {"error": "not found"})
                if path.startswith("/api/item/"):
                    pid, _, iid = path[len("/api/item/"):].partition("/")
                    r = hub.query(hitems.q_item, pid, iid)
                    return self._send(200 if r else 404, r or {"error": "not found"})
                if path.startswith("/api/thumb/"):
                    pid, _, iid = path[len("/api/thumb/"):].partition("/")
                    f = hthumbs.current(pid, iid) if pid.isalnum() and iid.isalnum() else None
                    if not f or os.path.getsize(f) == 0:
                        return self._send(404, b"", "text/plain")
                    with open(f, "rb") as fh:
                        return self._send(200, fh.read(), "image/png")
                if path.startswith("/api/cover/"):       # 卡片封面（小 JPEG）；地址带 v=版本 时可长期缓存
                    pid, _, iid = path[len("/api/cover/"):].partition("/")
                    r = hub.query(cover_job, pid, iid) if pid.isalnum() and iid.isalnum() else None
                    c = hthumbs.cover(*r) if r else None
                    if not c:
                        return self._send(404, b"", "text/plain")
                    return self._send(200, c[0], c[1], "public, max-age=31536000, immutable" if q.get("v") else "no-cache")
                if path == "/api/recent":
                    return self._send(200, hub.query(hitems.q_recent, q.get("project") or None,
                                                     int(q.get("limit", 60)), q.get("all") != "1"))
                if path == "/api/inbox":
                    return self._send(200, hub.query(hitems.q_inbox, q.get("project") or None))
                if path == "/api/files":
                    return self._send(200, {"base": f"http://127.0.0.1:{file_port}/"})
                if path == "/api/search":
                    return self._send(200, hub.query(indexer.search, q.get("q", ""), q.get("project") or None))
                if path == "/api/live":
                    return self._send(200, hub.live.snapshot())
                if path == "/api/flow":
                    return self._send(200, hub.query(hub.flow.snapshot))
                if path.startswith("/api/flow/thumb/"):  # 地址带 v=修改时间，可长期缓存
                    rid, _, iid = path[len("/api/flow/thumb/"):].partition("/")
                    j = hub.query(hub.flow.thumb_job, rid, iid)
                    b = j and hub.flow.thumb_make(*j)
                    return self._send(200, b, "image/jpeg", "public, max-age=31536000, immutable") if b else self._send(404, b"", "text/plain")
                if path.startswith("/api/fs/"):           # 「＋」里的文件管理器（files.py），只读
                    c, b = hfiles.api(hub.query, path, q, lambda pid: hub.query(_upload_root, pid))
                    if isinstance(b, bytes):
                        return self._send(c, b, "image/jpeg" if b else "text/plain", "public, max-age=31536000, immutable" if b and q.get("v") else "no-store")
                    return self._send(c, b)
                if path.startswith("/api/htmlshot/"):     # 网页成果整页截图（手机看）：只给项目里的 .html
                    f = hub.resolve_file(path[len("/api/htmlshot/"):], q.get("rel", ""))
                    if not f or not f.lower().endswith((".html", ".htm")):
                        return self._send(404, {"error": "not found"})
                    try:
                        img, _ = htmlshot.shot(f, q.get("m", "desktop"))
                    except Exception as e:  # noqa: BLE001
                        return self._send(500, {"error": f"截图失败：{e}"[:200]})
                    with open(img, "rb") as fh:
                        return self._send(200, fh.read(), "image/jpeg", "private, max-age=600")
                if path == "/api/relay":
                    return self._send(200, hub.relay.status())
                if path == "/api/drop":                  # 本机；远程的 /api/drop 在 relay.py 里按设备给，不到这里
                    if self.headers.get("X-Hub-Remote") == "1":
                        return self._send(403, {"error": "remote"})
                    return self._send(200, hub.drop())
                if path == "/api/portal":
                    return self._send(200, hub.portal())
                if path == "/api/portal/text":           # 本机：收到的一条文字（远程白名单里没有）
                    t = hportal.text_of(q.get("b", ""), q.get("f", ""))
                    return self._send(200 if t is not None else 404, {"text": t} if t is not None else {"error": "not found"})
                if path == "/api/live/screen":
                    r = hub.live.screen(int(q.get("pid") or 0))
                    hub.live.mark_seen(int(q.get("pid") or 0))
                    return self._send(200 if r else 404, r or {"error": "这个终端已经不在了"})
                if path == "/api/live/stream":
                    return self._stream(int(q.get("pid") or 0), q)
                return self._static(path)
            except Exception as e:
                return self._send(500, {"error": type(e).__name__})

        def do_POST(self):
            if not self._guard():
                return
            if self.headers.get("X-Hub") != "1":
                return self._send(403, {"error": "csrf"})
            n = int(self.headers.get("Content-Length") or 0)
            if urlparse(self.path).path == "/api/upload":       # 上传：正文是文件的一块原始字节，参数在地址里
                return self._upload(n)
            if urlparse(self.path).path in ("/api/upload/begin", "/api/upload/part", "/api/upload/end", "/api/upload/cancel"):
                return self._bigup(urlparse(self.path).path.rsplit("/", 1)[1], n)      # 大文件直传（bigup.py）
            if urlparse(self.path).path == "/api/portal/upload":  # 拖进传送门的文件：先暂存，传完投发送单
                return self._portal_upload(n)
            if urlparse(self.path).path.startswith("/api/drop/") and self.headers.get("X-Hub-Remote") == "1":
                return self._send(403, {"error": "remote"})
            if urlparse(self.path).path == "/api/drop/upload":
                return self._drop_upload(n)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, {"error": "json"})
            path = urlparse(self.path).path
            try:
                if path == "/api/scan":
                    return self._send(200, hub.scan(bool(body.get("full"))))
                if path == "/api/hook":
                    # 钩子只报事件，不等结果：唤醒后台扫描；会话结束时点名马上写摘要
                    sid, ev = body.get("session_id"), body.get("event")
                    hub.poke(f"claude:{sid}" if sid and ev == "SessionEnd" else None)
                    hub.live.wake.set()
                    return self._send(200, {"ok": True})
                if path == "/api/live/event":
                    return self._send(200, {"ok": hub.live.event(body)})
                if path in ("/api/flow/stop", "/api/flow/go"):       # 只放旗子，脚本自己看
                    ok = hub.flow.flag(body.get("id"), path.rsplit("/", 1)[1])
                    return self._send(200 if ok else 400, {"ok": True} if ok else {"error": "这一批已经不在跑了"})
                if path == "/api/flow/show":
                    d = hub.flow._get(body.get("id"))
                    ok = bool(d) and hub.flow._front(d.get("port"))
                    return self._send(200 if ok else 400, {"ok": True} if ok else {"error": "专用 Chrome 没开，或没开调试端口"})
                if path == "/api/drop/send":
                    try:
                        return self._send(200, hub.drop_send(str(body.get("to") or ""), body.get("text"), body.get("draft")))
                    except RuntimeError as e:
                        return self._send(400, {"error": str(e)})
                if path == "/api/drop/del":
                    return self._send(200, {"ok": hdrop.delete(body.get("id"))})
                if path in ("/api/portal/send", "/api/portal/send-item", "/api/portal/reveal",
                            "/api/portal/assign", "/api/portal/skip", "/api/portal/clip"):
                    try:
                        if path == "/api/portal/clip":
                            return self._send(200, hportal.clip_text(body.get("text")))
                        if path == "/api/portal/skip":
                            return self._send(200, hportal.skip(str(body.get("batch") or "")))
                        if path == "/api/portal/assign":
                            root = hub.query(_project_root, str(body.get("pid") or ""))
                            if not root:
                                return self._send(400, {"error": "找不到这个项目"})
                            return self._send(200, hportal.assign(str(body.get("batch") or ""), root))
                        if path == "/api/portal/reveal":
                            ok = hportal.reveal(str(body.get("b") or ""), str(body.get("f") or ""))
                            return self._send(200 if ok else 404, {"ok": ok})
                        if path == "/api/portal/send-item":
                            j = hub.query(item_job, str(body.get("pid") or ""), str(body.get("iid") or ""))
                            if not j:
                                return self._send(404, {"error": "找不到这个成果"})
                            root, pname, it = j
                            fs = hportal.item_paths(root, it)
                            if not fs:
                                return self._send(400, {"error": "这个成果没有可发的文件"})
                            return self._send(200, hportal.send(fs, note=it.get("title") or "", project=pname or "",
                                                                agent="中台"))
                        return self._send(200, hportal.send(text=str(body.get("text") or ""), agent="中台"))
                    except RuntimeError as e:
                        return self._send(400, {"error": str(e)})
                if path == "/api/live/jump":
                    d = hub.flow.owns(int(body.get("pid") or 0))         # 点的是 Flow 的通知
                    if d:
                        return self._send(200, {"ok": hub.flow.show(d)})
                    ok = hub.live.jump(int(body.get("pid") or 0))
                    return self._send(200 if ok else 400, {"ok": True} if ok else {"error": "找不到这个终端标签（只支持 Terminal.app）"})
                if path in ("/api/relay/pair", "/api/relay/rename", "/api/relay/revoke", "/api/relay/enable", "/api/relay/awake", "/api/relay/push-test", "/api/relay/preview-clear"):
                    try:
                        if path == "/api/relay/preview-clear":
                            return self._send(200, {"removed": hrelay.clear_previews(), **hrelay.preview_stats()})
                        if path == "/api/relay/push-test":
                            return self._send(200, hub.relay.push_test(str(body.get("d") or "") or None))
                        if path == "/api/relay/awake":
                            return self._send(200, hub.relay.set_awake(bool(body.get("on"))))
                        if path == "/api/relay/pair":
                            return self._send(200, hub.relay.pair())
                        if path == "/api/relay/rename":
                            return self._send(200, hub.relay.rename(str(body.get("d") or ""), body.get("name")))
                        if path == "/api/relay/revoke":
                            return self._send(200, hub.relay.revoke(str(body.get("d") or "")))
                        return self._send(200, hub.relay.set_enabled(bool(body.get("on"))))
                    except RuntimeError as e:
                        return self._send(400, {"error": str(e)})
                if path == "/api/live/term":                 # 本机网页终端的输入、改大小、断开
                    a = hub.terms.get(str(body.get("id") or ""))
                    if not a:
                        return self._send(404, {"error": "终端已断开"})
                    t = body.get("t")
                    if t == "input":
                        data = base64.b64decode(str(body.get("data") or ""))
                        if data and len(data) <= 64 * 1024:
                            a.input(data)
                    elif t == "resize":
                        a.resize(body.get("size"))
                    elif t == "detach":
                        a.stop()
                        hub.live.mark_seen(a.pid)
                    return self._send(200, {"ok": True})
                if path == "/api/live/close":         # 关闭会话：Ctrl+C 让 CLI 退出，再关它的 Terminal 标签（要页面上二次确认）
                    r = hub.live.close(int(body.get("pid") or 0), via=body.get("via") or "web")
                    return self._send(200 if r.get("ok") else 400, r)
                if path == "/api/live/send":
                    r = hub.live.send(int(body.get("pid") or 0), keys=body.get("keys"), text=body.get("text"),
                                      submit=bool(body.get("submit")))
                    return self._send(200 if r.get("ok") else 400, r)
                if path == "/api/live/test":
                    cfg = hlive.settings()
                    hub.live.sys.notify("测试通知", "看到这条说明系统通知正常；把它关掉试试叉号", "Glass" if cfg["live_sound"] else None,
                                        True, ident="hub-test")
                    return self._send(200, {"ok": True})
                if path == "/api/live/settings":
                    return self._send(200, hlive.save_settings(body))
                if path == "/api/summarize":
                    key = body.get("key", "")
                    with hub.lock:
                        ok = hub.db.execute("select 1 from sessions where key=?", (key,)).fetchone()
                    if not ok:
                        return self._send(404, {"error": "没有这个会话"})
                    r = summarize.summarize_one(hub.db, key, call=hub.call, lock=hub.lock)
                    return self._send(200, r or {"error": "这个项目关了摘要"})
                if path == "/api/project/summaries":
                    hub.query(summarize.set_switch, body.get("id", ""), bool(body.get("on")))
                    return self._send(200, {"ok": True})
                if path == "/api/item/review":            # 圈画审图：整批提交
                    root, it = hub.query(hitems.get_raw, body.get("pid", ""), body.get("iid", ""))
                    r = hitems.review(root, it, body.get("notes"), body.get("ok"), body.get("overall"))
                    threading.Thread(target=hmarks.shots, args=(root, it["id"]), daemon=True).start()      # 先把圈画画到图上存好：图以后换了，还看得到当时圈的是哪里
                    with hub.lock:
                        hitems.scan(hub.db)
                        hub.db.commit()
                    return self._send(200, r)
                if path in ("/api/item/status", "/api/item/comment", "/api/item/open", "/api/item/reveal"):
                    root, it = hub.query(hitems.get_raw, body.get("pid", ""), body.get("iid", ""))
                    if path == "/api/item/status":
                        hitems.set_status(root, it, body.get("status") or None)
                    elif path == "/api/item/comment":
                        text = (body.get("text") or "").strip()
                        if not text:
                            return self._send(400, {"error": "批注是空的"})
                        hitems.comment(root, it, text, body.get("anchor") or None)
                    else:
                        rel = body.get("rel") or (it.get("files") or [it.get("path")])[0]
                        f = os.path.realpath(os.path.join(root, rel))
                        if not f.startswith(os.path.realpath(root) + "/") or not os.path.exists(f):
                            return self._send(400, {"error": "文件不在项目里"})
                        subprocess.run(["open", "-R", f] if path == "/api/item/reveal" else ["open", f], timeout=10)
                        return self._send(200, {"ok": True})
                    with hub.lock:
                        hitems.scan(hub.db)
                        hub.db.commit()
                    return self._send(200, hub.query(hitems.q_item, body["pid"], body["iid"]))
                if path == "/api/resume":
                    s = hub.query(indexer.session, body.get("key", ""), None, 1)
                    if not s or not s["session"]["resume"]:
                        return self._send(400, {"error": "该会话不能继续"})
                    cwd = s["session"]["cwd"]
                    if not cwd or not os.path.isdir(cwd):
                        return self._send(400, {"error": "工作目录已不存在"})
                    open_terminal(cwd, s["session"]["resume"])
                    return self._send(200, {"ok": True})
                if path == "/api/quick":
                    cmd = quick_command(body.get("agent"), (body.get("text") or "").strip())
                    if not cmd:
                        return self._send(400, {"error": "不认识的 agent"})
                    config.QUICK_DIR.mkdir(parents=True, exist_ok=True)
                    open_terminal(str(config.QUICK_DIR), cmd)
                    hub.live.wake.set()
                    return self._send(200, {"ok": True})
                if path == "/api/project/new":
                    remote = self.headers.get("X-Hub-Remote") == "1"
                    try:
                        root, pid = hub.query(hcreate.new_project, body.get("parent"), body.get("name"), body.get("desc") or "", remote)
                    except hcreate.Refuse as e:
                        return self._send(400, {"error": str(e)})
                    hub.scan()
                    return self._send(200, {"id": pid, "root": root})
                if path in ("/api/project/remove", "/api/project/remove-info"):
                    pid = body.get("id", "")
                    p = hub.query(lambda db: db.execute("select id, name, root, kind from projects where id=?", (pid,)).fetchone())
                    if not p or p["kind"] != "project":
                        return self._send(400, {"error": "只有正式项目能移除"})
                    remote = self.headers.get("X-Hub-Remote") == "1"
                    exists = bool(p["root"] and os.path.isdir(p["root"]) and not hp.is_protected(p["root"]))
                    why = hcreate.trash_refuse(p["root"]) if exists else "文件夹已经不在"
                    if path == "/api/project/remove-info":
                        return self._send(200, {"name": p["name"], "root": p["root"], "exists": exists,
                                                "can_trash": not remote and not why, "why": why if exists else None,
                                                "stats": hcreate.folder_stats(p["root"]) if exists and not remote else None})
                    if body.get("trash"):
                        if remote:
                            return self._send(403, {"error": "删文件夹只能在 Mac 上操作"})
                        if (body.get("confirm") or "").strip() != p["name"]:
                            return self._send(400, {"error": "输入的项目名对不上"})
                        try:
                            hcreate.trash(p["root"])
                        except hcreate.Refuse as e:
                            return self._send(400, {"error": str(e)})
                    hp.remove_project(pid, p["name"], p["root"])
                    hub.scan()
                    return self._send(200, {"ok": True, "trashed": bool(body.get("trash"))})
                if path == "/api/project/restore":
                    if not hp.restore_project(body.get("id", "")):
                        return self._send(400, {"error": "没有这个已移除的项目"})
                    hub.scan()
                    return self._send(200, {"ok": True})
                if path == "/api/project/pick":         # 只在本机：Mac 屏幕上弹访达（不在远程白名单）
                    if self.headers.get("X-Hub-Remote") == "1":
                        return self._send(403, {"error": "远程不能弹访达"})
                    p = hcreate.pick_folder()
                    why = p and hcreate._blocked(os.path.join(p, "x"))
                    return self._send(200, {"path": p, "error": why or None})
                if path == "/api/project/session":      # 在项目里开新会话：Mac 上新开 Terminal（经别名 = hub run，手机能接上）
                    r = hub.query(_project_root, body.get("pid", ""))
                    if not r:
                        return self._send(400, {"error": "只有正式项目能开会话"})
                    cmd = quick_command(body.get("agent"), (body.get("text") or "").strip())
                    if not cmd:
                        return self._send(400, {"error": "不认识的 agent"})
                    open_terminal(r, cmd)
                    hub.live.wake.set()
                    return self._send(200, {"ok": True, "cwd": r, "at": time.time()})
                if path == "/api/reveal":
                    p = os.path.normpath(body.get("path", ""))
                    if not p.startswith(str(config.HOME) + "/") or not os.path.exists(p):
                        return self._send(400, {"error": "路径不可打开"})
                    subprocess.run(["open", p] if os.path.isdir(p) else ["open", "-R", p], timeout=10)
                    return self._send(200, {"ok": True})
                if path == "/api/project/confirm":
                    hp.confirm_pending(body.get("root", ""))
                    return self._send(200, hub.scan())
                if path == "/api/project/ignore":
                    hp.ignore_pending(body.get("root", ""))
                    return self._send(200, hub.scan())
                return self._send(404, {"error": "not found"})
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"[:200]})

        def _drop_upload(self, n):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if n > hcreate.CHUNK_MAX:
                return self._send(400, {"error": "分块太大"})
            data = self.rfile.read(n)
            try:
                r = hdrop.stage(q.get("draft"), q.get("name"), q.get("up"), int(q.get("off", "0")), int(q.get("total", "-1")), data)
            except (hcreate.Refuse, ValueError, RuntimeError) as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, {"done": r["done"], "got": r["got"]})

        def _portal_upload(self, n):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if n > hcreate.CHUNK_MAX:
                return self._send(400, {"error": "分块太大"})
            data = self.rfile.read(n)
            try:
                root = hportal.stage_dir()
                r = hcreate.upload(root, q.get("name"), q.get("up"), int(q.get("off", "0")),
                                   int(q.get("total", "-1")), data, sub=str(q.get("up")))
                if r["done"]:
                    hportal.clean_stage()
                    f = os.path.join(root, r["rel"])
                    if q.get("to") == "mac":              # 手机 → Mac 剪贴板（图片）
                        r.update(hportal.clip_image(f))
                    else:
                        r.update(hportal.send([f], note=str(q.get("note") or ""), agent="中台"))
            except (hcreate.Refuse, ValueError, RuntimeError) as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, r)

        def _upload(self, n):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if n > hcreate.CHUNK_MAX:
                return self._send(400, {"error": "分块太大"})
            data = self.rfile.read(n)
            root = hub.query(_upload_root, q.get("pid", ""))
            if not root:
                return self._send(400, {"error": "只能传到正式项目或随手问里"})
            try:
                r = hcreate.upload(root, q.get("name"), q.get("up"), int(q.get("off", "0")), int(q.get("total", "-1")), data,
                                   sub=hcreate.dated_input(q.get("day")))
            except (hcreate.Refuse, ValueError) as e:
                return self._send(400, {"error": str(e)})
            if r["done"]:
                hcreate.clean_parts(root)
                r["root"] = root
            return self._send(200, r)

        def _bigup(self, op, n):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if n > {"part": hbigup.BLOCK, "end": 32 * (hbigup.MAX // hbigup.BLOCK)}.get(op, 65536):
                return self._send(400, {"error": "太大"})
            data = self.rfile.read(n)
            if len(data) != n:                       # 传到一半断了：不写
                return self._send(400, {"error": "没收全"})
            try:
                if op == "part":
                    return self._send(200, hbigup.part(q.get("id"), int(q.get("i", "-1")), data))
                if op == "end":
                    return self._send(200, hbigup.end(q.get("id"), data))
                b = json.loads(data or b"{}")
                if op == "cancel":
                    return self._send(200, hbigup.cancel(b.get("id")))
                root = hub.query(_upload_root, str(b.get("pid") or ""))
                if not root:
                    return self._send(400, {"error": "只能传到正式项目或随手问里"})
                return self._send(200, hbigup.begin(root, str(b["pid"]), b.get("name"), b.get("size"), str(b.get("key") or "")[:200], b.get("day")))
            except hbigup.Gone as e:
                return self._send(410, {"error": str(e)})
            except (hcreate.Refuse, ValueError, TypeError, AttributeError) as e:
                return self._send(400, {"error": str(e)})
            except OSError as e:
                return self._send(500, {"error": f"Mac 写文件出错：{e.strerror}"})

        def _stream(self, pid, q):
            """本机中台页面的网页终端（彩色、实时）：接上 hub run 包装，输出按 Server-Sent Events 推给页面。
            输入、改大小走 POST /api/live/term（要 X-Hub）。只在本机：远程走加密通道，不在远程白名单里。"""
            run = hub.live.run_of(pid)
            if not run:
                return self._send(404, {"error": "这个终端不是经 hub run 启动的，或已经关了"})
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff")):
                self.send_header(k, v)
            self.end_headers()

            def out(h, b=b""):
                m = {"h": h}
                if b:
                    m["b"] = base64.b64encode(b).decode()
                self.wfile.write(b"data: " + json.dumps(m, ensure_ascii=False).encode() + b"\n\n")
                self.wfile.flush()
            if (run.get("proto") or 1) < 2:                 # 网页终端上线前启动的旧包装：页面退回快照
                return out({"t": "old", "pid": pid})
            size = None
            if q.get("rows") and q.get("cols"):
                size = {"rows": int(q["rows"]), "cols": int(q["cols"])}
            qq, tid = queue.Queue(), secrets.token_hex(8)
            a = hrelay.Attach(lambda h, b=b"": qq.put((h, b)), pid, run["sock"], size, done=lambda x: qq.put(None))
            hub.terms[tid] = a
            try:
                out({"t": "id", "id": tid})
                a.start()
                hub.live.mark_seen(pid)
                while True:
                    try:
                        item = qq.get(timeout=10)
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")        # 页面关了的话这里会写失败 → 断开
                        self.wfile.flush()
                        continue
                    if item is None:
                        break
                    out(*item)
            except OSError:
                pass
            finally:
                a.stop()
                hub.terms.pop(tid, None)

        def _static(self, path):
            if path in ("", "/"):
                path = "/index.html"
            f = os.path.normpath(os.path.join(str(config.WEB_DIR), path.lstrip("/")))
            if not f.startswith(str(config.WEB_DIR)) or not os.path.isfile(f):
                return self._send(404, {"error": "not found"})
            ctype = mimetypes.guess_type(f)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            with open(f, "rb") as fh:
                return self._send(200, fh.read(), ctype)

    return H


def make_file_handler(hub, port):
    """项目文件服务（独立端口 = 独立源）：旧页面嵌在中台里也调不到中台接口；只读、只给正式项目和随手问文件夹里的文件。"""
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class F(BaseHTTPRequestHandler):
        server_version = "StudioHubFiles/1"

        def log_message(self, *a):
            pass

        def _err(self, code):
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if self.headers.get("Host") not in allowed_hosts:
                return self._err(403)
            path = unquote(urlparse(self.path).path)
            pid, _, rel = path.lstrip("/").partition("/")
            with hub.lock:
                p = hub.db.execute("select root, kind from projects where id=?", (pid,)).fetchone()
            if not p or p["kind"] not in ("project", "quick") or not p["root"] or hp.is_protected(p["root"]):
                return self._err(404)
            root = os.path.realpath(p["root"])
            f = os.path.realpath(os.path.join(root, rel or "index.html"))
            if not f.startswith(root + "/") or not os.path.isfile(f):
                return self._err(404)
            ctype = mimetypes.guess_type(f)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith(("javascript", "json")):
                ctype += "; charset=utf-8"
            size = os.path.getsize(f)
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            m = rng and __import__("re").match(r"bytes=(\d*)-(\d*)", rng)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Access-Control-Allow-Origin", f"http://127.0.0.1:{port - 1}")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    left -= len(chunk)

    return F


class Web(ThreadingHTTPServer):
    """默认只让 5 个连接排队（request_queue_size）：浏览器一次要十几个脚本，忙的时候多出来的直接被拒，脚本缺了页面就卡在「加载中」
    （2026-12-16 压力测试：195 次打开 24 次中招）。"""
    request_queue_size = 128


def serve(port=None, db_path=None, scan_interval=None, initial_scan=True, live_interval=None):
    port = port or config.PORT
    hub = Hub(db_path, scan_interval)
    if initial_scan:
        hub.scan()
    srv = Web((config.HOST, port), make_handler(hub, port, port + 1))
    fsrv = Web((config.HOST, port + 1), make_file_handler(hub, port + 1))
    threading.Thread(target=fsrv.serve_forever, daemon=True).start()
    threading.Thread(target=hub.loop, daemon=True).start()
    if live_interval is None:
        live_interval = config.LIVE_INTERVAL
    threading.Thread(target=hub.live.loop, args=(live_interval,), daemon=True).start()
    if live_interval:
        hub.live.usage = husage.Usage()          # 额度圆环：只在真服务里接（测试不去跑 agy）
        hub.relay.start()
    return srv, hub
