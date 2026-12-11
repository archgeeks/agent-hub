"""Flow 控制台：显示 omni 技能出片脚本（scripts/flow.py）的进度，只在要用户动手或卡住时提醒。

脚本把状态写进 ~/.agents/hub/flow/<编号>.json；这里只读它。中台不调模型、不启动生成、不替用户点任何东西；
能写的只有两个旗子：<编号>.stop（请脚本停下）、<编号>.go（用户说登录好了）。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.request

from . import config, projects as hp

DIR = config.HUB_HOME / "flow"
KEEP = 30              # 最多留多少批记录
QUIET = 300            # 脚本还活着、但这么多秒没更新状态 → 卡住
ACTIVE = ("running", "needs_user", "stalled")
ALERT = {"needs_user": "Flow 需要你", "stopped": "Flow 停下了", "lost": "Flow 意外中断", "stalled": "Flow 可能卡住了"}
ID = re.compile(r"^\d{8}-\d{6}$")
VIDEO = (".mp4", ".mov", ".webm")


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def derive(d, now, is_alive=alive):
    """脚本自己写的状态 + 进程在不在、多久没动 → 显示用的状态。"""
    s = d.get("state")
    if s in ("running", "needs_user"):
        if not is_alive(d.get("pid")):
            return "lost"
        if s == "running" and now - (d.get("updated") or 0) > QUIET:
            return "stalled"
    return s


class Board:
    def __init__(self, live, is_alive=alive, folder=None):
        self.live, self.alive, self.dir = live, is_alive, folder or DIR
        self.prev = None         # 编号 → 上一轮状态；None = 服务刚启动，第一轮不提醒
        self.hold = {}           # 编号 → 压着的手机提醒（人在电脑前、手机推送关着）
        self.posted = set()      # 还挂在通知中心的编号

    def runs(self):
        out = []
        try:
            fs = sorted((f for f in self.dir.glob("*.json") if ID.match(f.stem)), reverse=True)
        except OSError:
            return out
        for f in fs[:KEEP]:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                d["state"] = derive(d, self.live.clock(), self.alive)
                out.append(d)
            except (OSError, ValueError):
                continue
        for f in fs[KEEP:]:
            f.unlink(missing_ok=True)
        return out

    def brief(self):
        """侧栏角标用：有没有在跑、要不要人。"""
        r = min((d for d in self.runs() if d["state"] in ACTIVE), key=lambda d: d["state"] == "running", default=None)      # 要人的排前面
        return r and {"id": r["id"], "state": r["state"], "done": sum(i["state"] == "done" for i in r["items"]), "total": len(r["items"])}

    def snapshot(self, db):
        """给页面：本机路径换成（项目编号，相对路径），不在可看范围里的文件不给链接。"""
        ps = [(os.path.realpath(p["root"]) + "/", p["id"]) for p in db.execute("select id, root, kind from projects where kind in ('project','quick')")
              if p["root"] and not hp.is_protected(p["root"])]
        ps.sort(key=lambda x: -len(x[0]))

        def link(f):
            f = os.path.realpath(f) if f else ""
            r = next(((pid, f[len(root):]) for root, pid in ps if f.startswith(root)), None)
            return {"pid": r[0], "rel": r[1], "v": int(os.path.getmtime(f)), "video": f.lower().endswith(VIDEO)} if r and os.path.isfile(f) else None
        rs = []
        for d in self.runs():
            rs.append({k: d.get(k) for k in ("id", "title", "kind", "state", "step", "reason", "wait", "started", "updated", "finished", "credits")} | {
                "items": [{"id": i.get("id"), "state": i.get("state"), "cost": i.get("cost"), "error": i.get("error"), "link": link(i.get("file"))} for i in d.get("items", [])]})
        return {"runs": rs, "now": self.live.clock()}

    def thumb(self, db, rid, iid):
        j = self.thumb_job(db, rid, iid)
        return j and self.thumb_make(*j)

    def thumb_job(self, db, rid, iid):
        """要查库的部分（在锁里）：只给页面上本来就能点开的那些文件 → (源文件, 缓存位置, 是不是视频)。"""
        d = self._get(rid)
        it = next((i for i in d.get("items", []) if i.get("id") == iid), None) if d else None
        if not it or not it.get("file"):
            return None
        ln = next((i["link"] for r in self.snapshot(db)["runs"] if r["id"] == rid for i in r["items"] if i["id"] == iid), None)
        if not ln:
            return None
        src = os.path.realpath(it["file"])
        return src, self.dir / "thumbs" / f"{hashlib.sha1(src.encode()).hexdigest()[:16]}-{ln['v']}.jpg", ln["video"]

    @staticmethod
    def thumb_make(src, out, video):
        """缩略图（长边 640 的 JPEG，视频取第 0.5 秒），缓存在 flow/thumbs/。不碰库，在锁外跑。"""
        if not out.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_name(f"{out.stem}.{os.getpid()}-{threading.get_ident()}.part.jpg")
            path = f"{os.environ.get('PATH', '')}:/opt/homebrew/bin:/usr/local/bin"
            ff = shutil.which("ffmpeg", path=path) if video else None
            if ff:
                cmd = [ff, "-v", "error", "-y", "-ss", "0.5", "-i", src, "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", str(tmp)]
            elif video:
                return None                                  # 没有 ffmpeg：页面显示占位，照样能点开播放
            else:
                cmd = ["sips", "-Z", "640", "-s", "format", "jpeg", "-s", "formatOptions", "75", src, "--out", str(tmp)]
            subprocess.run(cmd, capture_output=True, timeout=60)
            if not tmp.exists() or tmp.stat().st_size == 0:
                tmp.unlink(missing_ok=True)
                return None
            os.replace(tmp, out)
            for old in sorted(out.parent.glob("*.jpg"), key=lambda f: f.stat().st_mtime)[:-400]:     # 只留最近 400 张
                old.unlink(missing_ok=True)
        return out.read_bytes()

    def _get(self, rid):
        return next((d for d in self.runs() if d["id"] == rid), None) if ID.match(str(rid or "")) else None

    def flag(self, rid, kind):
        d = self._get(rid)
        if not d or d["state"] not in ACTIVE or (kind == "go" and d.get("wait") != "login"):
            return False
        (self.dir / f"{rid}.{kind}").write_text("")
        return True

    def owns(self, pid):
        return next((d for d in self.runs() if d.get("pid") == pid), None)

    def show(self, d):
        """点了通知：要动手的把专用 Chrome 带到前面，其余打开控制台页面。只在 Mac 本机。"""
        if d["state"] == "needs_user" and not d.get("wait") and self._front(d.get("port")):
            return True
        return subprocess.run(["open", f"http://127.0.0.1:{config.PORT}/#/flow"], capture_output=True, timeout=10).returncode == 0

    @staticmethod
    def _front(port):
        try:
            base = f"http://127.0.0.1:{int(port)}/json"
            with urllib.request.urlopen(base + "/list", timeout=2) as r:
                t = next(x for x in json.loads(r.read()) if x.get("type") == "page" and "flow.google.com" in x.get("url", ""))
            with urllib.request.urlopen(f"{base}/activate/{t['id']}", timeout=2) as r:
                return r.status == 200
        except Exception:
            return False

    def tick(self):
        """跟在在线面板的每一轮后面跑。完成不提醒（用户定 2026-12-10），只提醒要动手和卡住。"""
        from . import live as hl
        runs, cfg = self.runs(), hl.settings()
        cur, prev = {d["id"]: d["state"] for d in runs}, self.prev
        self.prev = cur
        for d in runs:
            rid, s = d["id"], d["state"]
            changed = prev is not None and prev.get(rid) != s
            ident = f"hub-flow-{rid}"
            if changed and rid in self.posted:               # 状态走开：撤掉旧通知、作废压着的
                self.posted.discard(rid)
                self.live.sys.clear([ident])
            if changed:
                self.hold.pop(rid, None)
            if not changed or s not in ALERT or (s == "stopped" and "你在中台点了停止" in (d.get("reason") or "")):
                continue
            body = "\n".join(x for x in (d.get("title"), d.get("reason") or d.get("step")) if x)
            if cfg["live_notify"] or cfg["live_sound"]:
                self.live.sys.notify(ALERT[s], body, hl.SOUNDS["waiting"] if cfg["live_sound"] else None, cfg["live_notify"], ident=ident, pid=d.get("pid"))
                self.posted.add(rid)
            self.hold[rid] = (ALERT[s], body, d.get("title") or "Flow")
        for rid in list(self.hold):
            if rid not in cur:
                self.hold.pop(rid)
            elif not self.live.phone_ready():
                continue
            elif cfg.get("live_phone") or self.live._away():
                t, b, g = self.hold.pop(rid)
                self.live._push(t, b, g, "timeSensitive", "on" if cfg.get("live_phone") else "away", None, "flow", "/#/flow")
