"""消息传送门（可选）：手机聊天应用与本机之间的收发台在中台里的栏目。

传送门是独立程序（例如 wechat-intake 技能的「AI传送门」），自己持有凭据、自己收发。
它写一份公开状态文件（不含凭据），里面声明台账位置和「投发送单」的命令；中台只做三件事：
  ① 读状态和台账，显示在线、回复窗口、收发时间线；
  ② 用户亲手点「发送」时，调用它声明的 send 命令投发送单（文件、文字、某个成果）；
  ③ 本机上：把收到的文字给页面复制、在 Finder 里显示收到的文件。
没有状态文件 = 没装传送门，栏目不出现。中台不读凭据、不直接联网发消息。
"""
import json
import os
import subprocess
import time

from . import config

STATUS = os.environ.get("HUB_PORTAL_STATUS") or os.path.expanduser(
    "~/Library/Application Support/WeChatIntake/status.json")
STAGE = config.HUB_HOME / "portal-up"        # 页面上传、待投递的文件（投递后删除）
FRESH = 150                                  # 状态文件多少秒没更新算离线（传送门每 ~35 秒写一次）
LEDGER_TAIL = 400                            # 时间线读台账最后多少行
MAX_FILES = 30                               # 一次最多投多少个文件


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def status():
    s = _load(STATUS)
    if not s:
        return None
    alive = False
    try:
        os.kill(int(s.get("pid") or 0), 0)
        alive = True
    except (OSError, ValueError, TypeError):
        pass
    try:
        age = time.time() - os.path.getmtime(STATUS)
    except OSError:
        age = 1e9
    s["online"] = alive and age < FRESH
    return s


def _ledger(s, n=LEDGER_TAIL):
    p = s.get("ledger")
    if not p or not os.path.isfile(p):
        return []
    with open(p, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 400_000))
        lines = f.read().decode("utf-8", "replace").splitlines()[-n:]
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def _inbox_root(s):
    p = s.get("inbox")
    return os.path.realpath(p) if p and os.path.isdir(p) else None


def snapshot():
    """栏目数据：状态 + 时间线（只有元数据，不含消息正文）。"""
    s = status()
    if not s:
        return {"installed": False}
    keep = ("name", "version", "online", "login_state", "credential_state", "window_open", "window_until", "reply_quota_left",
            "outbox_pending", "last_inbound_at", "last_outbound_at", "last_poll_ok_at", "current_batch")
    st = {k: s.get(k) for k in keep}
    events = []
    for e in reversed(_ledger(s)):
        d = e.get("dir")
        if d == "in":
            events.append({"at": e.get("at"), "dir": "in", "batch": e.get("batch"), "batch_dir": e.get("batch_dir"),
                           "label": e.get("label"),
                           "items": [{k: i.get(k) for k in ("seq", "kind", "status", "file", "size")}
                                     for i in e.get("items") or []]})
        elif d == "out":
            events.append({"at": e.get("at"), "dir": "out", "agent": e.get("agent"), "project": e.get("project"),
                           "note": e.get("note"), "status": e.get("status"),
                           "files": [{k: f.get(k) for k in ("name", "size", "status", "error")}
                                     for f in e.get("files") or []]})
        elif d in ("wake", "clip", "pull", "done"):
            ev = {k: e.get(k) for k in ("at", "dir", "batch", "chars", "copied")}
            if e.get("project"):
                ev["project"] = os.path.basename(str(e["project"]).rstrip("/"))   # 页面不拿本机绝对路径
            events.append(ev)
    return {"installed": True, "status": st, "events": events[:200], "name": s.get("name") or "传送门"}


def _send_cmd(s):
    cmd = s.get("send_cmd")
    if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)):
        raise RuntimeError("传送门没有声明发送命令")
    if not os.path.isfile(cmd[0]) or (len(cmd) > 1 and cmd[1].endswith(".py") and not os.path.isfile(cmd[1])):
        raise RuntimeError("传送门的发送命令不存在")
    return cmd


def send(paths=(), text="", note="", project="", agent="中台"):
    """投一张发送单。只在用户亲手点发送时调用。"""
    s = status()
    if not s:
        raise RuntimeError("没有装传送门")
    paths = [p for p in paths if p]
    if not paths and not text:
        raise RuntimeError("没有要发的内容")
    if len(paths) > MAX_FILES:
        raise RuntimeError(f"一次最多 {MAX_FILES} 个文件")
    args = _send_cmd(s) + list(paths) + ["--agent", agent or "中台"]
    if note:
        args += ["--note", note[:200]]
    if project:
        args += ["--project", project[:100]]
    if text:
        args += ["--text", text[:20000]]
    r = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "投递失败").strip()[:300])
    return {"ok": True, "msg": (r.stdout or "").strip()[:300], "window_open": bool(s.get("window_open"))}


def item_paths(root, it):
    """成果 → 要发的文件：单文件、图集里的图、文件夹里的文件（最多 MAX_FILES 个，不出项目根）。"""
    root = os.path.realpath(root)
    rels = list(it.get("files") or [])
    if it.get("kind") == "folder" and it.get("path"):
        d = os.path.realpath(os.path.join(root, it["path"]))
        rels = []
        for dp, dns, fns in os.walk(d):
            dns[:] = [x for x in dns if not x.startswith(".")]
            rels += [os.path.relpath(os.path.join(dp, f), root) for f in sorted(fns) if not f.startswith(".")]
    out = []
    for rel in rels:
        f = os.path.realpath(os.path.join(root, rel))
        if f.startswith(root + "/") and os.path.isfile(f):
            out.append(f)
    return out[:MAX_FILES]


def stage_dir():
    os.makedirs(STAGE, exist_ok=True)
    return str(STAGE)


def clean_stage(older=3600):
    """投递后发送命令已把文件快照进传送门的出件箱；这里的暂存只留一小时。"""
    try:
        for root, _, fs in os.walk(STAGE):
            for f in fs:
                p = os.path.join(root, f)
                if time.time() - os.path.getmtime(p) > older:
                    os.remove(p)
    except OSError:
        pass


def _inbox_file(s, batch_dir, name):
    root = _inbox_root(s)
    if not root or not batch_dir or not name or "/" in name or name.startswith("."):
        return None
    f = os.path.realpath(os.path.join(root, batch_dir, name))
    return f if f.startswith(root + "/") and os.path.isfile(f) else None


def text_of(batch_dir, name):
    """收到的一条文字（本机页面「复制」用）。只给收件箱里的 .md，20KB 以内。"""
    s = status()
    f = s and _inbox_file(s, batch_dir, name)
    if not f or not f.endswith(".md") or os.path.getsize(f) > 20_000:
        return None
    with open(f, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def reveal(batch_dir, name):
    """本机：在 Finder 里显示收到的文件。"""
    s = status()
    f = s and (_inbox_file(s, batch_dir, name) if name else None)
    if not f and s and batch_dir:
        root = _inbox_root(s)
        d = root and os.path.realpath(os.path.join(root, batch_dir))
        f = d if d and d.startswith(root + "/") and os.path.isdir(d) else None
    if not f:
        return False
    subprocess.run(["/usr/bin/open", "-R", f], capture_output=True)
    return True
