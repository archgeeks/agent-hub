"""发到我的设备（2026-12-18 用户定）：Mac → 自己配对过的某一台设备，走自建中继的端到端加密通道，不经聊天应用。

- 内容（文字、图片、文件）只暂存在这台 Mac：`~/.agents/hub/drops/<编号>/`（目录 700）；对方打开中台时经加密通道来取，中继不存。
- 只有选中的那台设备能看到、能取：设备编号由加密会话给（relay.py），不信页面自己报的。
- 只留 1 小时（从发出算起，没取的也删），也可以提前删。到期后只剩一条不含文字、文件名的记录，让 Mac 这边看得到「已过期」，一天后清掉。
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time

from . import config
from . import create

ROOT = config.HUB_HOME / "drops"
TTL = 3600                   # 用户定：1 小时
TOMB = 86400                 # 「已过期」记录再留多久
TEXT_MAX, FILES_MAX = 100_000, 30
IMG = re.compile(r"\.(png|jpe?g|gif|webp|heic|heif)$", re.I)
_lock = threading.RLock()


def _draft(draft):
    if not re.fullmatch(r"[a-z0-9]{8,40}", str(draft or "")):
        raise RuntimeError("草稿编号不对")
    return f".draft-{draft}"


def _ready():
    ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(ROOT, 0o700)


def _save(m):
    p = ROOT / m["id"] / "meta.json"
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False)
    os.replace(tmp, p)


def _all():
    out = []
    for p in ROOT.glob("[0-9a-f]*/meta.json") if ROOT.is_dir() else []:
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda m: m["at"], reverse=True)


def stage(draft, name, up, off, total, data):
    """收文件的一块（分块规则同上传到项目）。点「发送」前都在草稿文件夹里，谁也取不到。"""
    _ready()
    return create.upload(str(ROOT), name, up, off, total, data, sub=_draft(draft))


def send(to, text="", draft=None):
    text = str(text or "")
    if len(text) > TEXT_MAX:
        raise RuntimeError("文字太长了（最多 10 万字）")
    _ready()
    src = ROOT / _draft(draft) if draft else None
    files = sorted((p for p in src.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime_ns) if src and src.is_dir() else []
    if any(p.name.startswith(".") for p in files):
        raise RuntimeError("还有文件没传完")
    if len(files) > FILES_MAX:
        raise RuntimeError(f"一次最多 {FILES_MAX} 个文件")
    if not text.strip() and not files:
        raise RuntimeError("没有要发的内容")
    now = time.time()
    m = {"id": secrets.token_hex(8), "to": to, "at": now, "exp": now + TTL, "text": text if text.strip() else "", "seen": None,
         "files": [{"name": p.name, "size": p.stat().st_size, "got": None} for p in files]}
    with _lock:
        d = ROOT / m["id"]
        d.mkdir(mode=0o700)
        if files:
            os.replace(src, d / "f")
        elif src and src.is_dir():
            shutil.rmtree(src, ignore_errors=True)
        _save(m)
    return m


def kind(m):
    """给通知和列表用的说法：不含正文、文件名。"""
    n, imgs = len(m["files"]), sum(1 for f in m["files"] if IMG.search(f["name"]))
    what = "" if not n else (f"{n} 张图片" if imgs == n else f"{n} 个文件")
    return "、".join(x for x in ("文字" if m["text"] else "", what) if x)


def _state(m):
    if m.get("dead"):
        return m["state"]
    if m["files"] and all(f["got"] for f in m["files"]) or (m["seen"] and not m["files"]):
        return "taken"
    return "seen" if m["seen"] else "new"


def prune(now=None):
    """到期的：内容删掉，只留一条不含内容的记录；记录一天后也删。没发出去的草稿一小时后删。"""
    now = now or time.time()
    if not ROOT.is_dir():
        return
    with _lock:
        for m in _all():
            if m.get("dead"):
                if now - m["exp"] > TOMB:
                    shutil.rmtree(ROOT / m["id"], ignore_errors=True)
            elif now >= m["exp"]:
                _save({"id": m["id"], "to": m["to"], "at": m["at"], "exp": m["exp"], "dead": True, "kind": kind(m), "state": _state(m)})
                for p in (ROOT / m["id"]).iterdir():
                    if p.name != "meta.json":
                        shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
        for p in ROOT.glob(".draft-*"):
            try:
                if now - p.stat().st_mtime > TTL:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass


def for_mac():
    """Mac 本机页面看的：发过的每一条和取没取。"""
    prune()
    return [{"id": m["id"], "to": m["to"], "at": m["at"], "exp": m["exp"], "state": _state(m), "dead": bool(m.get("dead")),
             "kind": m["kind"] if m.get("dead") else kind(m), "text": (m.get("text") or "")[:120],
             "files": [{"name": f["name"], "size": f["size"], "got": bool(f["got"])} for f in m.get("files", [])]} for m in _all()]


def _mine(d, iid):
    """这台设备的、没过期的一条；不是它的和没有的一样说「没有」。"""
    if not re.fullmatch(r"[0-9a-f]{16}", str(iid or "")):
        return None
    try:
        m = json.loads((ROOT / iid / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if m["to"] == d and not m.get("dead") and time.time() < m["exp"] else None


def for_device(d):
    prune()
    return [{"id": m["id"], "at": m["at"], "left": max(0, round(m["exp"] - time.time())), "text": m["text"], "seen": bool(m["seen"]),
             "files": [{"name": f["name"], "size": f["size"], "img": bool(IMG.search(f["name"]))} for f in m["files"]]}
            for m in _all() if m["to"] == d and not m.get("dead")]


def seen(d, iid):
    with _lock:
        m = _mine(d, iid)
        if m and not m["seen"]:
            m["seen"] = time.time()
            _save(m)
    return bool(m)


def got(d, iid, n):
    with _lock:
        m = _mine(d, iid)
        if m and not m["files"][n]["got"]:
            m["files"][n]["got"] = time.time()
            _save(m)


def file(d, iid, n):
    m = _mine(d, iid)
    if not m or not 0 <= n < len(m["files"]):
        return None
    p = ROOT / iid / "f" / m["files"][n]["name"]
    return str(p) if p.is_file() else None


def preview(path, width):
    """图片的小图 (类型, 内容)：放在同一条的文件夹里，到期一起删，不进远程预览缓存。本来就小的给原图；转不了返回 None。"""
    ext = path.rsplit(".", 1)[-1].lower()
    if ext in ("png", "jpg", "jpeg", "gif", "webp") and os.path.getsize(path) <= 200 * 1024:
        with open(path, "rb") as f:
            return "image/" + ext.replace("jpg", "jpeg"), f.read()
    i = os.path.dirname(os.path.dirname(path))
    out = os.path.join(i, f"w{width}-{os.path.basename(path)}.jpg")
    if not os.path.isfile(out):
        tmp = f"{out}.{threading.get_ident()}.jpg"
        try:
            subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "82", "--resampleHeightWidthMax", str(width),
                            path, "--out", tmp], capture_output=True, timeout=60)
            os.replace(tmp, out)
        except (OSError, subprocess.SubprocessError):
            return None
    with open(out, "rb") as f:
        return "image/jpeg", f.read()


def delete(iid, d=None):
    """提前删：Mac 上删任何一条；设备只能删发给自己的。"""
    if not re.fullmatch(r"[0-9a-f]{16}", str(iid or "")):
        return False
    with _lock:
        if d is not None and not _mine(d, iid):
            return False
        ok = (ROOT / iid).is_dir()
        shutil.rmtree(ROOT / iid, ignore_errors=True)
    return ok


def drop_device(d):
    """设备撤销：发给它的马上删。"""
    for m in _all():
        if m["to"] == d:
            delete(m["id"])


def sig():
    """变没变（告诉开着的页面来取），不含内容。"""
    return [[m["id"], _state(m)] for m in _all()]
