"""在线 agent：此刻开在终端里的 Claude / Codex / agy 各自在干什么，一键跳回那个终端标签。

数据来源（都在本机，只读）：
- 进程表（ps）：哪些终端里开着 agent；lsof 只取新进程的工作目录。
- Claude：`~/.claude/sessions/<pid>.json` 的 status（busy/shell/idle/waiting；shell = 回合已结束、只是还有后台 shell 在跑）；会话记录只读尾部的
  时间戳、用量数字和工具名，不读正文。
- Codex / agy：它们的钩子（`hub hook <事件> --agent codex|agy`）报来的事件；没接钩子时按记录更新时间推断。
  agy 没有「等你批准」事件，按 Esc 打断也不报：转圈停了（终端不再连续刷新）时，看对话库有没有在等待的步骤，没有再看屏幕底栏。
- Terminal.app（AppleScript）：哪些标签开着、当前看的是哪个标签；跳转 = 选中标签并前置窗口。
- 经 `hub run` 包装启动的 agent（remote.py 的登记）：agent 在包装开的内层 pty 里，按登记对回外层 Terminal 标签；
  这些卡片可遥控——读屏（Terminal 标签内容）、送键（经包装的本机 socket）。只转发用户亲手输入、点选的内容。

不调模型、不往任何 agent 的上下文里写东西：不增加 token。
"""
import glob
import json
import os
import signal
import sqlite3
import subprocess
import threading
import time

from . import config, remote

COMM = {"claude": "claude", "codex": "codex", "agy": "antigravity"}   # 进程名 → agent
RANK = {"waiting": 0, "done": 1, "working": 2, "idle": 3}
DEFAULTS = {"live_notify": True, "live_sound": True, "live_cache_warn": True, "live_phone": True}
TTL_MIN = {"claude": 60, "codex": 60, "antigravity": 60}      # 提示缓存时长（分钟）；Codex、agy 未核实
CACHE_WARN_MIN = 12        # 缓存剩这么多分钟时提醒一次
WORK_RECENT = 20           # 没接钩子时：记录这么多秒内有更新算「干活中」
QUIET_GUESS = 15           # agy 报「干活中」、转圈停了这么多秒，又读不到对话库和屏幕 → 「可能在等你」
AGY_STILL = 4              # 转圈停了这么多秒才下结论（等于至少连着两轮都没在转）
AGY_BG = 60                # agy 说「答完了、但后台任务没完」后，这么久没自己接着干，就算这一轮完成
#   2026-12-20 实测 agy 1.6.1：干活时 0.1 秒刷一次终端；空闲时隔一两秒也会刷一下（原来只看「静止 15 秒」会来回跳、反复误报）。
#   停在批准框：对话库最后的步骤 status = 9（等待）。按 Esc 打断：不发 Stop，也没有等待的步骤，底栏从 esc to cancel 变回 ? for shortcuts。
#   Stop 带 fullyIdle=false：这一轮已经答完，只是后台任务还在跑；任务完了它会自己醒来接着说，再发一次 Stop。
WATCH_IDLE = 60           # 标签在最前且这么多秒内动过键盘鼠标，才算「正看着」
TERM_REFRESH = 60          # 没有需要盯的状态时，多久核对一次 Terminal 标签
SCREEN_LINES = 120         # 遥控面板最多显示屏幕末尾多少行
SOUNDS = {"waiting": "Funk", "done": "Glass", "cache": "Tink"}
TITLES = {"waiting": "等你确认", "done": "完成了", "cache": "缓存快过期"}

CODEX_EVENTS = {"SessionStart": "idle", "UserPromptSubmit": "working", "PreToolUse": "working",
                "PostToolUse": "working", "PreCompact": "working", "PostCompact": "working",
                "PermissionRequest": "waiting", "Stop": "end", "Interrupt": "end", "SessionEnd": "gone"}
AGY_EVENTS = {"SessionStart": "idle", "PreInvocation": "working", "PostInvocation": "working",
              "PostToolUse": "working", "Stop": "end"}


def _osa(script, timeout=5):
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    return r.stdout.strip() if r.returncode == 0 else None


class System:
    """和操作系统打交道的部分；测试时整体换成假的。"""

    def procs(self):
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,tty=,comm="], capture_output=True, text=True,
                             timeout=5).stdout
        rows = []
        for line in out.splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4 and parts[0].isdigit():
                rows.append({"pid": int(parts[0]), "ppid": int(parts[1]), "tty": parts[2],
                             "comm": os.path.basename(parts[3].strip())})
        return rows

    def cwds(self, pids):
        if not pids:
            return {}
        r = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpn", "-p", ",".join(map(str, pids))],
                           capture_output=True, text=True, timeout=5)
        res, cur = {}, None
        for line in r.stdout.splitlines():
            if line.startswith("p"):
                cur = int(line[1:])
            elif line.startswith("n") and cur:
                res[cur] = line[1:]
        return res

    def term(self):
        """(Terminal 在最前？, 当前标签 tty, {所有标签 tty})；Terminal 没开返回 None（不会把它启动起来）。"""
        out = _osa('''if application "Terminal" is running then
 tell application "Terminal"
  set f to frontmost
  set sel to ""
  try
   set sel to tty of selected tab of front window
  end try
  set all to {}
  repeat with w in windows
   repeat with t in tabs of w
    try
     set end of all to (tty of t)
    end try
   end repeat
  end repeat
  set AppleScript's text item delimiters to ","
  return (f as text) & "|" & sel & "|" & (all as text)
 end tell
end if
return ""''')
        if not out:
            return None
        f, sel, rest = (out.split("|", 2) + ["", ""])[:3]
        return f == "true", sel.replace("/dev/", ""), {t.replace("/dev/", "") for t in rest.split(",") if t}

    def jump(self, tty):
        q = "/dev/" + tty
        return _osa(f'''tell application "Terminal"
 repeat with w in windows
  repeat with t in tabs of w
   if tty of t is "{q}" then
    try
     set miniaturized of w to false
    end try
    set selected of t to true
    set index of w to 1
    activate
    return "ok"
   end if
  end repeat
 end repeat
end tell
return ""''') == "ok"

    def runs(self):
        return remote.runs()

    def alive(self, pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def signal(self, pid, sig):
        try:
            os.kill(pid, sig)
            return True
        except OSError:
            return False

    def close_tab(self, tty):
        """agent 退出后关掉它所在的 Terminal 标签。AppleScript 关不了单个标签、只能关窗口（2026-12-07 实测）：
        窗口里只有这一个标签、且标签里已没有程序在跑（busy = false）才关窗口，不会弹「要终止进程吗」；
        窗口里还有别的标签：让这个标签的 shell 退出（标签留着，显示进程已完成）。返回 closed / multi / busy / none。"""
        q = "/dev/" + tty
        try:
            return self._close_tab(q)
        except Exception:
            return "none"

    def _close_tab(self, q):
        out = _osa(f'''if application "Terminal" is not running then return "none"
tell application "Terminal"
 repeat with w in windows
  repeat with t in tabs of w
   if tty of t is "{q}" then
    repeat 30 times
     if not (busy of t) then exit repeat
     delay 0.1
    end repeat
    if busy of t then return "busy"
    if (count of tabs of w) > 1 then
     do script "exit" in t
     return "multi"
    end if
    close w
    return "closed"
   end if
  end repeat
 end repeat
end tell
return "none"''', timeout=15)
        return out or "none"

    def tty_busy(self, tty):
        """终端是不是在连续刷新（转圈）：隔 0.3 秒看一次，连着两次都有新输出才算。读不到返回 None。"""
        try:
            m = os.stat("/dev/" + tty).st_mtime
            for _ in range(2):
                time.sleep(0.3)
                n = os.stat("/dev/" + tty).st_mtime
                if n == m:
                    return False
                m = n
            return True
        except (OSError, TypeError):
            return None

    def screen(self, tty):
        """Terminal 标签此刻显示的文字（按 tty 找标签）；找不到返回 None。"""
        q = "/dev/" + tty
        out = _osa(f'''if application "Terminal" is running then
 tell application "Terminal"
  repeat with i from 1 to count windows
   repeat with j from 1 to count tabs of window i
    if tty of tab j of window i is "{q}" then return "OK" & linefeed & (contents of tab j of window i)
   end repeat
  end repeat
 end tell
end if
return ""''')
        return out[3:] if out and out.startswith("OK") else None

    def send(self, sock, req):
        return remote.call(sock, req)

    def notify(self, title, msg, sound, show, ident=None, pid=None):
        """通知和提示音分开发：通知被系统拦了，声音照样响。结果记进 logs/live.log 便于查。

        优先用自带的通知程序「数智中台」（持续样式、点了跳回终端、处理完自动撤掉）；没有就退回 osascript。
        """
        def run():
            rc, err, via = None, "", ""
            if show:
                app = notifier_bin()
                if app:
                    via = "app"
                    cmd = [app, "post", "--title", title, "--subtitle", BRAND, "--body", msg,
                           "--thread", str(pid or "hub"), "--port", str(config.PORT)]
                    if ident:
                        cmd += ["--id", ident]
                    if pid:
                        cmd += ["--pid", str(pid)]
                    try:
                        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
                        rc, err = r.returncode, (r.stdout + r.stderr).strip()[:200]
                    except Exception as e:
                        rc, err = -1, type(e).__name__
                if rc != 0:
                    via += "+osa" if via else "osa"
                    s = (f"display notification {json.dumps(msg, ensure_ascii=False)} "
                         f"with title {json.dumps(title, ensure_ascii=False)} subtitle {json.dumps(BRAND, ensure_ascii=False)}")
                    try:
                        r = subprocess.run(["osascript", "-e", s], capture_output=True, text=True, timeout=10)
                        rc, err = r.returncode, (err + " | " + r.stderr.strip())[:200]
                    except Exception as e:
                        rc, err = -1, type(e).__name__
            if sound:
                subprocess.run(["afplay", f"/System/Library/Sounds/{sound}.aiff"], capture_output=True, timeout=10)
            _log(f"notify via={via} show={show} sound={sound} rc={rc} err={err!r} id={ident} title={title!r}")
        threading.Thread(target=run, daemon=True).start()

    def presence(self):
        from . import presence as hp
        return hp.presence()

    def clear(self, idents):
        app = notifier_bin()
        if app and idents:
            subprocess.Popen([app, "clear", *idents], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


BRAND = "Agent Hub ｜ 数智中台"


def notifier_bin():
    f = config.HUB_HOME / "AgentHubNotifier.app" / "Contents" / "MacOS" / "AgentHubNotifier"
    return str(f) if f.exists() else None


def _log(line, name="live.log"):
    try:
        f = config.HUB_HOME / "logs" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def settings():
    from . import projects as hp
    s = hp.load_settings()
    return {k: bool(s.get(k, v)) for k, v in DEFAULTS.items()}


def save_settings(changes):
    from . import projects as hp
    s = hp.load_settings()
    for k in DEFAULTS:
        if k in changes:
            s[k] = bool(changes[k])
    hp.save_settings(s)
    return settings()


def db_lookup(db, key, cwd, agent):
    """会话编号 / 工作目录 → 项目名、会话标题（读索引库，不读正文）。"""
    row = None
    if key:
        row = db.execute("select s.key, s.title, s.project_id, json_extract(m.data, '$.title') stitle "
                         "from sessions s left join summaries m on m.key=s.key where s.key=?", (key,)).fetchone()
    if not row and not key and agent == "antigravity" and cwd:
        row = db.execute("select s.key, s.title, s.project_id, null stitle from sessions s where s.agent='antigravity' "
                         "and s.cwd=? order by s.updated desc limit 1", (cwd,)).fetchone()
    res = {"key": key, "title": None, "project_id": None, "project": None}
    if row:
        res.update(key=row["key"], title=row["stitle"] or row["title"], project_id=row["project_id"])
    if not res["project_id"] and cwd:
        best = None
        for p in db.execute("select id, root from projects where root is not null and kind in ('project','pending','quick')"):
            r = p["root"].rstrip("/")
            if (cwd == r or cwd.startswith(r + "/")) and (not best or len(r) > len(best[1])):
                best = (p["id"], r)
        if best:
            res["project_id"] = best[0]
    if res["project_id"]:
        p = db.execute("select name from projects where id=?", (res["project_id"],)).fetchone()
        res["project"] = p["name"] if p else None
    return res


class Live:
    def __init__(self, lookup=None, system=None, clock=time.time, notify_enabled=True):
        self.sys = system or System()
        self.lookup = lookup or (lambda key, cwd, agent: {"key": key})
        self.clock = clock
        self.sleep = time.sleep          # 关闭会话时等它退出；测试里换成假的
        self.notify_enabled = notify_enabled
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.recs = {}          # 钩子事件：pid 或 ("sid", 会话编号) → 记录
        self.cwd = {}           # pid → 工作目录
        self.prev = {}          # pid → 上一轮的显示状态
        self.seen = {}          # pid → 用户看过的最近一次「完成」时间
        self.warned = {}        # pid → 已提醒过缓存的那次回复时间
        self.posted = {}        # pid → 发出去、还挂在通知中心的通知编号
        self.work_from = {}     # pid → 这一轮开始干活的时间（算「干了多久」）
        self.c_last = {}        # pid → Claude 上一次的 (raw, 完成时间)
        self.agy_base = {}      # pid → 第一次看到时 (同目录最近那段 agy 对话, 里面你说过几句, 时间)：推断模式用
        self.agy_still = {}     # pid → {从什么时候起没在转圈, 看屏幕的结论}：只在 agy 报「干活中」时有
        self.usage = None       # 额度（usage.Usage）：跟着在线会话查 agy 额度；None = 没接
        self.flow = None        # Flow 控制台（flowboard.Board）：跟在每轮后面看出片进度；None = 没接
        self.web = None         # 网页推送（relay.Relay：push_ready() / push(...)）；None = 不推手机
        self.pending = {}       # pid → 手机推送关着、人在电脑前时压下的提醒：离开后还没看就补推
        self.pres = None        # 这一轮读到的 (键盘鼠标空闲秒数, 是否锁屏)
        self.tails = {}         # Claude 记录尾部缓存：path → (size, mtime, info)
        self.jsonl = {}         # Claude 会话编号 → 记录文件
        self.term = None
        self.term_at = 0
        self.runs = {}          # agent pid → hub run 包装的登记（可遥控）
        self.entries = []
        self.store = config.HUB_HOME / "live.json"      # 钩子记录落盘：服务重启后接着用
        try:
            for k, r in json.loads(self.store.read_text(encoding="utf-8")).items():
                self.recs[int(k) if k.isdigit() else ("sid", k[4:])] = r
        except (OSError, ValueError, AttributeError):
            pass

    def _save(self):
        try:
            data = {(str(k) if isinstance(k, int) else "sid:" + str(k[1])): r for k, r in self.recs.items()}
            tmp = self.store.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self.store)
        except OSError:
            pass

    # ---------- 钩子事件 ----------
    def event(self, d):
        agent = {"agy": "antigravity"}.get(d.get("agent"), d.get("agent"))
        table = CODEX_EVENTS if agent == "codex" else AGY_EVENTS if agent == "antigravity" else None
        ev = d.get("event") or ""
        if not table or ev not in table:
            return False
        kind, now, sid = table[ev], self.clock(), d.get("sid")
        pid = d.get("pid")
        slot = int(pid) if pid else ("sid", sid)
        with self.lock:
            old = self.recs.get(slot, {})
            if old.get("sid") not in (None, sid):
                old = {}
            if kind == "gone":
                self.recs.pop(slot, None)
                self._save()
                self.wake.set()
                return True
            bg = kind == "end" and agent == "antigravity" and d.get("fully_idle") is False
            if bg:                              # 答完了，后台任务还在跑：先当还在干活，过 AGY_BG 秒没自己接着干再算完成（见 _agy）
                kind = "working"
            raw = "idle" if kind == "end" else kind
            rec = {"agent": agent, "sid": sid, "cwd": d.get("cwd"), "raw": raw, "t": now,
                   "tool": d.get("tool") if raw == "working" else None,
                   "since": old.get("since") if old.get("raw") == raw else now,
                   "turn_end": now if kind == "end" else old.get("turn_end"), **({"bg": True} if bg else {})}
            if raw == "working" and not rec["tool"] and old.get("raw") == "working":
                rec["tool"] = old.get("tool")
            self.recs[slot] = rec
            self._save()
        self.wake.set()
        return True

    # ---------- 各家状态 ----------
    def _claude_tail(self, sid):
        path = self.jsonl.get(sid)
        if not path or not os.path.exists(path):
            hits = glob.glob(str(config.CLAUDE_PROJECTS / "*" / f"{sid}.jsonl"))
            path = self.jsonl[sid] = hits[0] if hits else None
        if not path:
            return {}
        st = os.stat(path)
        c = self.tails.get(path)
        if c and c[0] == st.st_size and c[1] == st.st_mtime:
            return c[2]
        info = {}
        with open(path, "rb") as f:
            f.seek(max(0, st.st_size - 262144))
            lines = f.read().split(b"\n")
        for line in reversed(lines):
            if b'"assistant"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("type") != "assistant" or r.get("isSidechain") or r.get("isApiErrorMessage"):
                continue
            msg = r.get("message") or {}
            u = msg.get("usage") or {}
            info["last_reply"] = _ts(r.get("timestamp"))
            ctx = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            info["ctx"] = ctx or None
            blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
            tools = [b.get("name") for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
            info["tool"] = tools[-1] if tools else None
            break
        self.tails[path] = (st.st_size, st.st_mtime, info)
        return info

    def _claude(self, p):
        f = config.CLAUDE_SESSIONS / f"{p['pid']}.json"
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"precise": False, "raw": "idle", "key": None}
        sid, status = d.get("sessionId"), d.get("status")
        at = (d.get("statusUpdatedAt") or d.get("updatedAt") or 0) / 1000 or None
        # shell = 主循环已空闲、只是还有后台 shell 任务在跑（Claude Code 2.1.337 源码：idle 且有后台任务时报 shell）。
        # 2026-12-05 用户报：起了个演示服务的会话回答完了仍一直显示「干活中」。按空闲 / 完成算，卡上标「后台任务」。
        raw = {"busy": "working", "waiting": "waiting"}.get(status, "idle")
        if raw == "waiting" and d.get("waitingFor") == "dialog open":
            raw = "idle"        # /usage、/config 这类你自己开的对话框：人就在终端前，不算「等你」（2026-12-02 实测）
        tail = self._claude_tail(sid) if sid else {}
        # 完成时间只在「干活 / 等你 → 空闲」时往前推：关掉对话框也会刷新 statusUpdatedAt，不能当成一轮新完成。
        # 不用会话记录里最后一条回复的时间：记录写入有延迟，一轮刚完时可能还没写进去。
        prev_raw, prev_end = self.c_last.get(p["pid"], (None, None))
        turn_end = None
        if raw == "idle":
            turn_end = prev_end if prev_raw == "idle" and prev_end else at
        self.c_last[p["pid"]] = (raw, turn_end)
        return {"precise": status is not None, "raw": raw, "key": f"claude:{sid}" if sid else None,
                "since": at, "turn_end": turn_end, "cwd": d.get("cwd"),
                "last_reply": tail.get("last_reply") or at, "ctx": tail.get("ctx"), "bg": status == "shell",
                "tool": tail.get("tool") if raw == "working" else None}

    def _rec_for(self, p, agent):
        r = self.recs.get(p["pid"])
        if r and r["agent"] == agent:
            return r
        cwd = self.cwd.get(p["pid"])
        best = None
        for k, r in self.recs.items():
            if isinstance(k, tuple) and r["agent"] == agent and r.get("cwd") == cwd and (not best or r["t"] > best["t"]):
                best = r
        return best

    def _codex_thread(self, sid, cwd):
        dbs = sorted(glob.glob(str(config.CODEX_HOME / "state_*.sqlite")))
        if not dbs:
            return None
        try:
            con = sqlite3.connect(f"file:{dbs[-1]}?mode=ro", uri=True, timeout=1)
            con.row_factory = sqlite3.Row
            try:
                if sid:
                    return con.execute("select id, updated_at_ms from threads where id=?", (sid,)).fetchone()
                return con.execute("select id, updated_at_ms from threads where cwd=? and coalesce(source,'') "
                                   "not like '%subagent%' order by updated_at_ms desc limit 1", (cwd,)).fetchone()
            finally:
                con.close()
        except sqlite3.Error:
            return None

    def _codex(self, p, now):
        rec = self._rec_for(p, "codex")
        th = self._codex_thread(rec and rec.get("sid"), self.cwd.get(p["pid"]))
        upd = (th["updated_at_ms"] / 1000) if th and th["updated_at_ms"] else None
        sid = (rec and rec.get("sid")) or (th and th["id"])
        info = {"key": f"codex:{sid}" if sid else None, "last_reply": upd}
        if rec:
            info.update(precise=True, raw=rec["raw"], since=rec["since"], turn_end=rec.get("turn_end"), tool=rec.get("tool"))
            if rec["raw"] == "waiting" and upd and upd > rec["t"] + 2:
                info.update(raw="working", since=upd)      # 批准后到工具跑完前没有事件：线程有更新就算回到干活
            info["last_reply"] = max([x for x in (upd, rec.get("turn_end")) if x] or [0]) or None
        else:
            working = bool(upd and now - upd < WORK_RECENT)
            info.update(precise=False, raw="working" if working else "idle", since=upd,
                        turn_end=None if working else upd)
        return info

    def _agy_activity(self, cid):
        best = None
        for d in config.ANTIGRAVITY_DIRS:
            for suf in ("", "-wal"):
                try:
                    m = os.path.getmtime(d / "conversations" / f"{cid}.db{suf}")
                    best = max(best or 0, m)
                except OSError:
                    pass
        return best

    def _agy_waiting(self, cid):
        """对话库最后几步里有没有在等你批准的（status = 9；只读状态数字，不读内容）。读不到返回 None。"""
        for d in config.ANTIGRAVITY_DIRS:
            f = d / "conversations" / f"{cid}.db"
            if not f.exists():
                continue
            try:
                con = sqlite3.connect(f"file:{f}?mode=ro", uri=True, timeout=1)
                try:
                    return any(r[0] == 9 for r in con.execute("select status from steps order by idx desc limit 12"))
                finally:
                    con.close()
            except sqlite3.Error:
                return None
        return None

    def _agy_probe(self, p, own_tty, now):
        """agy 报「干活中」时核实一下是不是真在干：返回 None（真在干，或看不出）、waiting（在等批准）、guess（多半在等你）、idle（已经停了，如按了 Esc）。
        要停 0.3–0.6 秒看终端、可能还要问 Terminal 屏幕上是什么，所以在锁外面做，不耽误钩子报事件。"""
        pid = p["pid"]
        with self.lock:
            rec = dict(self._rec_for(p, "antigravity") or {})
        if rec.get("raw") != "working" or rec.get("bg"):
            self.agy_still.pop(pid, None)
            return None
        busy = self.sys.tty_busy(own_tty)
        if busy is not False:
            self.agy_still.pop(pid, None)
            return None
        st = self.agy_still.setdefault(pid, {"at": now, "look": None})
        if now - max(st["at"], rec["t"]) < AGY_STILL:
            return None
        if self._agy_waiting(rec.get("sid")):
            st["look"] = None                        # 之后批准框没了（按了 Esc）要重新看屏幕
            return "waiting"
        if not st["look"]:
            try:
                text = self.sys.screen(p["tty"])
            except Exception:
                text = None
            tail = [x.strip() for x in (text or "").split("\n") if x.strip()][-3:]
            st["look"] = None if not tail else "guess" if any(x.startswith("esc to cancel") for x in tail) else "idle"
        return st["look"] or ("guess" if now - st["at"] > QUIET_GUESS else None)      # 屏幕读不到：照旧按静止猜

    def _agy(self, p, now, probe=None):
        rec = self._rec_for(p, "antigravity")
        cid = rec.get("sid") if rec else None
        info = {"key": f"antigravity:{cid}" if cid else None}
        if not cid:
            info["need_lookup"] = True     # 没接钩子：按工作目录到索引里找最近的对话
            return dict(info, precise=False, raw="idle", since=None, turn_end=None, last_reply=None)
        act = self._agy_activity(cid)
        last = max(x for x in (act, rec.get("t")) if x is not None)
        info.update(precise=True, raw=rec["raw"], since=rec["since"], turn_end=rec.get("turn_end"),
                    tool=rec.get("tool"), last_reply=rec.get("turn_end") or last)
        if rec.get("bg"):
            if now - rec["t"] >= AGY_BG:
                info.update(raw="idle", bg=True, turn_end=rec["t"], since=rec["t"], last_reply=rec["t"], tool=None)
            return info
        still = (self.agy_still.get(p["pid"]) or {}).get("at")
        if rec["raw"] == "working" and probe in ("waiting", "guess"):
            info.update(raw="waiting", guess=probe == "guess", since=still or now)
        elif rec["raw"] == "working" and probe == "idle":      # 打断了：不算完成，也不提醒
            info.update(raw="idle", since=still or now, turn_end=None, tool=None)
        return info

    @staticmethod
    def _agy_born(cid):
        """对话库文件的创建时间；读不到返回 None。"""
        for d in config.ANTIGRAVITY_DIRS:
            try:
                st = os.stat(d / "conversations" / f"{cid}.db")
                return getattr(st, "st_birthtime", st.st_mtime)
            except OSError:
                pass
        return None

    def _agy_user_steps(self, cid):
        """对话里你发过几句话（只数 step_type=14 的条数，不读内容）；读不到返回 None。"""
        for d in config.ANTIGRAVITY_DIRS:
            f = d / "conversations" / f"{cid}.db"
            if not f.exists():
                continue
            try:
                con = sqlite3.connect(f"file:{f}?mode=ro", uri=True, timeout=1)
                try:
                    return con.execute("select count(*) from steps where step_type=14").fetchone()[0]
                finally:
                    con.close()
            except sqlite3.Error:
                return None
        return None

    def _agy_fallback(self, info, now, pid=None):
        """没接上钩子（agy 发第一句话前不触发钩子）：按对话库的改动推断。
        2026-12-04 用户报：新开 agy 只设了信任文件夹、选了模型，没说话就弹「完成了」——那些设置也会写对话库。
        所以：这个进程开着期间你说的话变多了，才算开工；同目录里另一个已接上钩子的会话的动静也不算到这里。
        返回这段对话算不算这个进程的：新开、还没说话时，同目录最近那段是以前的对话，不能当成它的
        （2026-12-14 用户报：新开 agy 马上遥控，「回看」显示的是上一段对话）。"""
        cid = info["key"].split(":", 1)[1] if info.get("key") else None
        claimed = cid and any(isinstance(k, int) and k != pid and r.get("sid") == cid for k, r in self.recs.items())
        act = self._agy_activity(cid) if cid and not claimed else None
        n = self._agy_user_steps(cid) if act else None
        cid0, base, seen = self.agy_base.setdefault(pid, (cid, n, now)) if pid is not None else (cid, n, now)
        if cid != cid0:         # 换了一段：看到这个进程之后才建的算它新开的；更早就有的是别处在用，不算
            base = 0 if (self._agy_born(cid) or 0) >= seen - 60 else None
        if n is None or base is None or n <= base:
            info.update(raw="idle", since=act, turn_end=None, last_reply=None)
            return False
        working = bool(now - act < WORK_RECENT)
        info.update(raw="working" if working else "idle", since=act, turn_end=None if working else act, last_reply=act)
        return True

    # ---------- 一轮 ----------
    def tick(self):
        now = self.clock()
        procs = self.sys.procs()
        by_pid = {p["pid"]: p for p in procs}
        agents = [p for p in procs if p["comm"] in COMM and p["tty"] not in ("??", "-", "")]
        top = {}
        for p in agents:      # 同一终端只留最外层那个 agent 进程
            par = by_pid.get(p["ppid"])
            if par and par["comm"] in COMM and par["tty"] == p["tty"]:
                continue
            top.setdefault(p["tty"], p)
        live = {p["pid"]: p for p in top.values()}
        new = [pid for pid in live if pid not in self.cwd]
        if new:
            try:
                self.cwd.update(self.sys.cwds(new))
            except Exception:
                pass
            for pid in new:
                self.cwd.setdefault(pid, None)
        for pid in [k for k in self.posted if k not in live]:      # 进程没了：它的通知都撤掉
            self._clear(pid, None)
        for d in (self.cwd, self.prev, self.seen, self.warned, self.work_from, self.pending, self.c_last, self.agy_base, self.agy_still):
            for pid in [k for k in d if k not in live]:
                d.pop(pid, None)
        with self.lock:
            gone = [k for k in self.recs if (isinstance(k, int) and k not in live)
                    or (isinstance(k, tuple) and now - self.recs[k]["t"] > 86400)]
            for k in gone:
                self.recs.pop(k)
            if gone:
                self._save()
        cfg = settings()
        self.pres = None
        try:        # hub run 包装：内层 tty → 登记（含外层 Terminal 标签的 tty 和 socket）
            wraps = {r.get("inner"): r for r in getattr(self.sys, "runs", lambda: [])() if r.get("inner")}
        except Exception:
            wraps = {}
        runs, rows = {}, []          # runs 先在旁边凑齐再一次换上：这一轮要停下来看终端、问屏幕，先清空的话这段时间里所有终端都「不能遥控」（2026-12-20 用户报）
        for pid, p in live.items():
            agent = COMM[p["comm"]]
            run = wraps.get(p["tty"])
            own_tty = p["tty"]          # agent 自己的终端（经 hub run 时是包装开的内层 pty）
            if run:
                runs[pid] = run
                p = dict(p, tty=run.get("outer") or p["tty"])
            probe = None
            if agent == "antigravity":
                try:
                    probe = self._agy_probe(p, own_tty, now)
                except Exception:
                    probe = None
            try:
                with self.lock:
                    info = (self._claude(p) if agent == "claude" else
                            self._codex(p, now) if agent == "codex" else self._agy(p, now, probe))
            except Exception:
                info = {"precise": False, "raw": "idle", "key": None}
            cwd = info.get("cwd") or self.cwd.get(pid)
            try:
                meta = self.lookup(info.get("key"), cwd, agent) or {}
            except Exception:
                meta = {}
            if info.pop("need_lookup", False):
                info["key"] = meta.get("key")
                if not self._agy_fallback(info, now, pid):      # 不是它的对话：编号、标题都不给（项目照给）
                    info["key"] = None
                    meta = dict(meta, key=None, title=None)
            rows.append({"pid": pid, "tty": p["tty"], "agent": agent, "cwd": cwd, "info": info, "meta": meta,
                         "first": pid not in self.prev})
        self.runs = runs
        # 需要知道「你正看着哪个标签」时才问 Terminal：有「等你」，或有还没看过的「完成」
        need = any(r["info"].get("raw") == "waiting"
                   or (r["info"].get("turn_end") or 0) > self.seen.get(r["pid"], 0) for r in rows)
        if rows and (need or any(r["first"] for r in rows) or now - self.term_at > TERM_REFRESH):
            try:
                self.term = self.sys.term()
            except Exception:
                self.term = None
            self.term_at = now
        front, sel, ttys = self.term if self.term else (False, "", set())
        entries = []
        for r in rows:
            pid, info = r["pid"], r["info"]
            raw, turn_end = info.get("raw", "idle"), info.get("turn_end")
            # 「正看着」：标签在最前面还不够——锁屏不算；要最近 1 分钟动过键盘鼠标
            idle, locked = 1e9, True
            if front and sel == r["tty"]:
                idle, locked = self._presence()
            watching = not locked and idle < WATCH_IDLE
            if r["first"]:
                self.seen[pid] = turn_end or now        # 中台刚看到它：之前的完成不算「未看」
            # 完成之后你在这个标签上动过键盘鼠标，才算看过
            if turn_end and not locked and idle <= now - turn_end:
                self.seen[pid] = max(self.seen.get(pid, 0), turn_end)
            state = raw if raw in ("waiting", "working") else (
                "done" if turn_end and turn_end > self.seen.get(pid, 0) else "idle")
            ttl = TTL_MIN.get(r["agent"], 60)
            last = info.get("last_reply") or turn_end
            e = {"pid": pid, "tty": r["tty"], "agent": r["agent"], "cwd": r["cwd"],
                 "key": info.get("key") or r["meta"].get("key"), "title": r["meta"].get("title"),
                 "project_id": r["meta"].get("project_id"), "project": r["meta"].get("project"),
                 "state": state, "guess": bool(info.get("guess")), "precise": bool(info.get("precise")),
                 "since": info.get("since") if state != "done" else turn_end, "last_reply": last, "ttl_min": ttl,
                 "ctx": info.get("ctx"), "tool": info.get("tool") if state == "working" else None,
                 "bg": bool(info.get("bg")),
                 "jumpable": r["tty"] in ttys, "watching": watching, "remote": pid in self.runs}
            self._settle(pid, state)
            if state == "working" and self.prev.get(pid) != "working":
                self.work_from[pid] = e["since"] or now
            self._alerts(e, self.prev.get(pid), watching, now, cfg, r["first"])
            self.prev[pid] = state
            entries.append(e)
        self._catch_up(entries, now, cfg)
        entries.sort(key=lambda e: (RANK[e["state"]], self._order(e, now)))
        self.entries = entries
        if self.usage:
            try:
                self.usage.observe(entries, now)
            except Exception:
                pass
        return entries

    @staticmethod
    def _order(e, now):
        if e["state"] == "idle":
            if not e["last_reply"]:
                return 1e12
            left = e["last_reply"] + e["ttl_min"] * 60 - now
            return left if left > 0 else 1e9 - left       # 缓存快到期的排前面，已过期的放最后
        return e["since"] or 0

    def _alerts(self, e, prev, watching, now, cfg, first):
        if not self.notify_enabled or first:
            return
        where = " · ".join(x for x in (e["project"] or os.path.basename(e["cwd"] or ""), e["title"]) if x)
        name = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity"}[e["agent"]]
        group = e["project"] or os.path.basename(e["cwd"] or "") or "数智中台"
        kind = None
        if e["state"] == "waiting" and prev != "waiting":
            kind = "waiting"
        elif e["state"] == "done" and prev in ("working", "waiting"):
            kind = "done"
        if kind:
            _log(f"alert {kind} pid={e['pid']} agent={e['agent']} watching={watching}")
            title = f"{name} {TITLES[kind]}" + ("（推断）" if e["guess"] else "")
            if not watching:
                self._send(title, where or e["cwd"] or "", kind, cfg, e["pid"])
            extra = ""
            if kind == "done" and self.work_from.get(e["pid"]) and e["since"]:
                extra = f"这一轮干了 {_dur(e['since'] - self.work_from[e['pid']])}" + ("，后台还有任务在跑" if e["bg"] else "")
            elif kind == "waiting":
                extra = "回到电脑批准或回复" if not e["guess"] else "可能在等你批准（推断）"
            self._phone(e, kind, title, "\n".join(x for x in (where, extra) if x), group,
                        "timeSensitive" if kind == "waiting" else "active", cfg)
            return
        if (cfg["live_cache_warn"] and e["state"] in ("idle", "done") and e["last_reply"]
                and self.warned.get(e["pid"]) != e["last_reply"]):
            left = e["last_reply"] + e["ttl_min"] * 60 - now
            if 0 < left <= CACHE_WARN_MIN * 60:
                self.warned[e["pid"]] = e["last_reply"]
                title = f"{name} 缓存还剩 {max(1, int(left // 60))} 分钟"
                self._send(title, where, "cache", cfg, e["pid"])
                ctx = f"上下文 {_wan(e['ctx'])} token，过期后续上要重新读入" if e.get("ctx") else "过期后续上要重新读入上下文"
                self._phone(e, "cache", title, "\n".join(x for x in (where, ctx) if x), group, "active", cfg)

    def _presence(self):
        """这一轮的 (键盘鼠标空闲秒数, 是否锁屏)，一轮最多读一次。读不到当作锁屏（宁可多推）。"""
        if self.pres is None:
            try:
                self.pres = self.sys.presence()
            except Exception:
                self.pres = (1e9, True)
        return self.pres

    def _away(self):
        from . import presence as hp
        idle, locked = self._presence()
        return locked or idle >= hp.AWAY_IDLE

    def _web_ready(self):
        try:
            return bool(self.web and self.web.push_ready())
        except Exception:
            return False

    def phone_ready(self):
        return self._web_ready()

    def _phone(self, e, kind, title, body, group, level, cfg):
        """手机推送开着：全部推（不管你在不在电脑前）。
        关着：你已离开就推；还在电脑前就先压着，离开后这条还没看过再补推。
        推到哪：开了通知的远程设备（网页推送，端到端加密）。"""
        if not self.phone_ready():
            return
        pid = e["pid"]
        self.pending.pop(pid, None)
        url = f"/#/?rc={pid}" if e.get("remote") else "/#/"
        if not cfg.get("live_phone") and not self._away():
            self.pending[pid] = {"kind": kind, "title": title, "body": body, "group": group,
                                 "level": level, "last_reply": e.get("last_reply"), "url": url}
            return _log(f"phone hold (在电脑前，离开后补推) title={title!r}")
        self._push(title, body, group, level, "on" if cfg.get("live_phone") else "away", pid, kind, url)

    def _push(self, title, body, group, level, why, pid=None, kind=None, url=None):
        _log(f"phone push ({why}) title={title!r}")
        if self._web_ready():
            web = self.web

            def run():
                try:
                    web.push(title, body, pid=pid, kind=kind, level=level, url=url)
                except Exception as ex:
                    _log(f"webpush error {type(ex).__name__}: {ex}")
            self._spawn(run)

    @staticmethod
    def _spawn(fn):                 # 后台发，不拖慢一轮（测试里换成直接调用）
        threading.Thread(target=fn, daemon=True).start()

    def _catch_up(self, entries, now, cfg):
        """压着的提醒：已经看过 / 状态变了就作废；人离开了还没看就补推。开关打开时也立即补上。"""
        if not self.pending:
            return
        by = {e["pid"]: e for e in entries}
        for pid, p in list(self.pending.items()):
            e = by.get(pid)
            k = p["kind"]
            still = e and (e["state"] == k if k != "cache" else (
                e["state"] in ("idle", "done") and e["last_reply"] == p["last_reply"]
                and e["last_reply"] + e["ttl_min"] * 60 > now))
            if not still:
                self.pending.pop(pid)
                continue
            if cfg.get("live_phone") or self._away():
                self.pending.pop(pid)
                title = p["title"]
                if k == "cache":
                    left = e["last_reply"] + e["ttl_min"] * 60 - now
                    title = title.split(" 缓存")[0] + f" 缓存还剩 {max(1, int(left // 60))} 分钟"
                self._push(title, p["body"], p["group"], p["level"], "catch-up", pid, k, p.get("url"))

    def _settle(self, pid, state):
        """事情处理完就撤掉对应通知：不再等你 → 撤「等你」；完成已读 / 又开工 → 撤「完成」；开工 → 撤「缓存」。"""
        keep = {"waiting": {"waiting", "cache"}, "done": {"done", "cache"}, "idle": {"cache"}, "working": set()}[state]
        drop = [k for k in self.posted.get(pid, set()) if k not in keep]
        if drop:
            self._clear(pid, drop)

    def _clear(self, pid, kinds):
        ks = self.posted.get(pid, set())
        kinds = list(ks) if kinds is None else kinds
        try:
            self.sys.clear([f"hub-{pid}-{k}" for k in kinds])
        except Exception:
            pass
        rest = ks - set(kinds)
        if rest:
            self.posted[pid] = rest
        else:
            self.posted.pop(pid, None)

    def _send(self, title, msg, kind, cfg, pid=None):
        if not (cfg["live_notify"] or cfg["live_sound"]):
            return
        try:
            ident = f"hub-{pid}-{kind}" if pid else None
            self.sys.notify(title, msg, SOUNDS[kind] if cfg["live_sound"] else None, cfg["live_notify"],
                            ident=ident, pid=pid)
            if pid and cfg["live_notify"]:
                self.posted.setdefault(pid, set()).add(kind)
        except Exception:
            pass

    # ---------- 对外 ----------
    def snapshot(self):
        return {"agents": self.entries, "settings": settings(), "now": self.clock(), "interval": config.LIVE_INTERVAL,
                "phone_ready": self.phone_ready(), "flow": self.flow.brief() if self.flow else None,
                "usage": self.usage.brief() if self.usage else None}

    def _entry(self, pid):
        return next((x for x in self.entries if x["pid"] == pid), None)

    def run_of(self, pid):
        """这个 agent 的 hub run 登记；不可遥控返回 None。上一轮名单里没有就当场查一次：刚开的终端、中台刚重启还没跑完第一轮。"""
        run = self.runs.get(pid) if isinstance(pid, int) else None
        if run or not isinstance(pid, int):
            return run
        try:
            tty = next((p["tty"] for p in self.sys.procs() if p["pid"] == pid and p["comm"] in COMM), None)
            return next((r for r in self.sys.runs() if tty and r.get("inner") == tty), None)
        except Exception:
            return None

    def screen(self, pid):
        """那个终端此刻的屏幕文字（只给中台页面看，不入库、不记日志）。"""
        e = self._entry(pid)
        if not e:
            return None
        try:
            text = self.sys.screen(e["tty"])
        except Exception:
            text = None
        lines = [x.rstrip() for x in (text or "").split("\n")]
        while lines and not lines[-1]:
            lines.pop()
        return {"pid": pid, "ok": text is not None, "text": "\n".join(lines[-SCREEN_LINES:]),
                "remote": e["remote"], "state": e["state"], "at": self.clock()}

    def send(self, pid, keys=None, text=None, submit=False, via="web"):
        """把用户亲手点的按键 / 输入的文字送进那个终端（经 hub run 包装）。日志只记按键名和字数，不记内容。"""
        run = self.run_of(pid)
        if not run:
            _log(f"send via={via} pid={pid} ok=False 不在可遥控的名单里", "remote.log")
            return {"ok": False, "error": "这个终端不是经 hub run 启动的，或已经关了"}
        if keys:
            if not isinstance(keys, list) or len(keys) > remote.KEYS_MAX or any(k not in remote.KEYS for k in keys):
                return {"ok": False, "error": "不认识的按键"}
            req, what = {"op": "keys", "keys": keys}, "keys=" + ",".join(keys)
        elif isinstance(text, str) and remote.clean_text(text).strip():
            if len(text) > remote.TEXT_MAX:
                return {"ok": False, "error": f"太长了（最多 {remote.TEXT_MAX} 字）"}
            req, what = {"op": "text", "text": text, "submit": bool(submit)}, f"text={len(text)}字 submit={bool(submit)}"
        else:
            return {"ok": False, "error": "没有要送的内容"}
        try:
            res = self.sys.send(run["sock"], req)
        except Exception as ex:
            res = {"ok": False, "error": f"送不进去（{type(ex).__name__}），终端可能刚关了"}
        _log(f"send via={via} pid={pid} agent={run.get('agent')} {what} ok={res.get('ok')}", "remote.log")
        if res.get("ok"):
            self.seen[pid] = max(self.seen.get(pid, 0), self.clock())     # 你在操作它：之前的「完成」算看过
            self.wake.set()
        return res

    def close(self, pid, via="web"):
        """关闭会话（2026-12-07 用户定）：像在终端里连按两下 Ctrl+C 让 CLI 退出，再关掉它的 Terminal 标签。
        经 hub run 的从包装送 Ctrl+C；其他的给进程发中断信号（等同 Ctrl+C）。用户观察 3 秒内就退出：等 5 秒，
        中途没退再按一次；还没退发结束信号（各家 CLI 收到会照常保存会话再退出）再等 3 秒；仍没退就报告，不强杀。"""
        e, run = self._entry(pid), self.run_of(pid)
        if not e:
            return {"ok": False, "error": "这个 agent 已经不在了"}

        def ctrl_c():
            if run:
                try:
                    return bool(self.sys.send(run["sock"], {"op": "quit"}).get("ok"))
                except Exception:
                    pass
            ok = self.sys.signal(pid, signal.SIGINT)
            self.sleep(0.35)
            return self.sys.signal(pid, signal.SIGINT) or ok

        def gone(sec):
            end = self.clock() + sec
            while self.clock() < end:
                if not self.sys.alive(pid):
                    return True
                self.sleep(0.2)
            return not self.sys.alive(pid)

        ctrl_c()
        forced = False
        if not gone(2.5):
            ctrl_c()                      # 正在干活时第一下 Ctrl+C 只是打断，再按一次
            if not gone(2.5):
                forced = True
                self.sys.signal(pid, signal.SIGTERM)
                if not gone(3):
                    _log(f"close via={via} pid={pid} agent={e['agent']} 没退出", "remote.log")
                    return {"ok": False, "error": "按了 Ctrl+C、又发了结束信号，agent 还是没退出：到 Mac 上看看"}
        tab = self.sys.close_tab(e["tty"]) if e.get("tty") else "none"
        _log(f"close via={via} pid={pid} agent={e['agent']} forced={forced} tab={tab}", "remote.log")
        self.wake.set()
        return {"ok": True, "forced": forced, "tab": tab}

    def mark_seen(self, pid):
        """在网页终端（远程或本机）里打开、看快照、主动关掉这个终端：之前的「完成」算看过（2026-12-14 用户定：远程看了也是看了）。
        不做「开着就一直算在看」：手机锁屏后连接不会马上断，期间的完成会被误算成看过、完成提醒也发不出去。"""
        if isinstance(pid, int) and self._entry(pid):
            self.seen[pid] = max(self.seen.get(pid, 0), self.clock())
            self.wake.set()

    def jump(self, pid):
        e = self._entry(pid)
        if not e:
            return False
        ok = self.sys.jump(e["tty"])
        if ok:
            self.seen[pid] = max(self.seen.get(pid, 0), e["last_reply"] or 0, self.clock())
            self.wake.set()
        return ok

    def loop(self, interval):
        while interval > 0:
            try:
                self.tick()
            except Exception:
                pass
            try:
                if self.flow:
                    self.flow.tick()
            except Exception as ex:
                _log(f"flow tick error {type(ex).__name__}: {ex}")
            self.wake.wait(interval)
            self.wake.clear()


def _dur(sec):
    m = int(max(0, sec) // 60)
    return f"{int(sec)} 秒" if m == 0 else f"{m} 分钟" if m < 60 else f"{m // 60} 小时 {m % 60} 分"


def _wan(n):
    return f"{n / 10000:.0f} 万" if n >= 100000 else f"{n / 10000:.1f} 万" if n >= 10000 else str(n)


def _ts(s):
    if not s:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
