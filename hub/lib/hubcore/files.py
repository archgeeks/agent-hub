"""「＋」里的文件管理器（2026-12-20 用户定）：浏览项目文件夹、看所有项目最近传进 input/ 的、按名字找、出缩略图、下载前后核对。

- 只读。范围同项目文件服务：正式项目和随手问，不出项目根、不碰受保护位置；隐藏文件、依赖目录不列；中台自己的数据目录（设备钥匙在里面）不给。
- 缩略图放远程预览缓存 preview/，和其他预览一起按「原件没了 / 30 天没看 / 超过上限」清；出不了的记一笔，不反复试。
"""
import hashlib
import os
import re
import subprocess
import tempfile
import threading
import time

from . import config
from . import items as hitems
from . import projects as hp

SKIP = {"node_modules", "__pycache__", "venv", "site-packages"}
LIST_MAX, RECENT_MAX, FIND_MAX = 3000, 120, 200
WALK_MAX, WALK_SEC = 60000, 3.0
IMG = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif", ".tif", ".tiff", ".bmp"}
QL = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".key", ".pages", ".numbers", ".mp4", ".mov", ".m4v", ".svg", ".psd", ".ai", ".rtf"}
SEG = 4 * 1024 * 1024               # 下载核对：每段多大（页面按同样大小存盘、算哈希）
_sem = threading.Semaphore(3)       # 同时最多出几张缩略图
_making, _mlock = {}, threading.Lock()


def _ext(n):
    return os.path.splitext(n)[1].lower()


def hidden(name):
    return name.startswith(".") or name in SKIP or name.startswith("~$")


def private(p):
    """中台自己的数据、各家 agent 的配置：不列、不给。p 是解析过链接的真实路径。"""
    return any(hp._under(p, os.path.realpath(d)) for d in [config.HUB_HOME, *config.CONFIG_DIRS]) or hp.is_protected(p)


def real(root, rel):
    """相对路径 → 真实路径；出了项目根、是隐藏的、是中台数据 → None。"""
    root = os.path.realpath(root)
    parts = [x for x in str(rel or "").split("/") if x]
    if any(x == ".." or "\0" in x or hidden(x) for x in parts):
        return None
    p = os.path.realpath(os.path.join(root, *parts))
    if p != root and not p.startswith(root + "/"):
        return None
    return None if private(p) else p


def _row(e, rel):
    """一项：名字、相对路径、大小、时间。时间取「放进来」和「改过」里晚的：拷进来的旧文件也排在前面。"""
    st = e.stat()
    t = max(st.st_mtime, getattr(st, "st_birthtime", 0))
    if e.is_dir():
        return {"n": e.name, "rel": rel, "dir": True, "t": t}
    x = _ext(e.name)
    return {"n": e.name, "rel": rel, "s": st.st_size, "t": t, "k": hitems.kind_of(e.name) or ("image" if x in IMG else "file"),
            "v": f"{int(st.st_mtime)}-{st.st_size}", "th": (x in IMG or x in QL) and st.st_size > 0}


def _scan(d):
    try:
        with os.scandir(d) as it:
            return [e for e in it if not hidden(e.name)]
    except OSError:
        return []


def listing(root, rel=""):
    d = real(root, rel)
    if not d or not os.path.isdir(d):
        return None
    rel, rows = "/".join(x for x in str(rel or "").split("/") if x), []
    es = _scan(d)
    for e in es[:LIST_MAX]:
        r = f"{rel}/{e.name}" if rel else e.name
        try:
            if e.is_symlink() and not real(root, r):           # 指到项目外面的链接不列
                continue
            if private(os.path.realpath(e.path)):
                continue
            row = _row(e, r)
            if row.get("dir"):
                row["c"] = len(_scan(e.path))
            rows.append(row)
        except OSError:
            continue
    rows.sort(key=lambda x: (not x.get("dir"), -x["t"]))
    return {"dir": rel, "items": rows, "more": max(0, len(es) - LIST_MAX)}


def _walk(root, base, end, budget):
    """从 base 往下逐个给 (条目, 相对路径)；不跟链接；超过时间或数量就停。"""
    stack = [base]
    while stack and budget[0] > 0 and time.time() < end:
        rel = stack.pop()
        for e in _scan(os.path.join(root, rel) if rel else root):
            budget[0] -= 1
            r = f"{rel}/{e.name}" if rel else e.name
            try:
                if e.is_symlink():
                    continue
                if e.is_dir():
                    if not private(os.path.realpath(e.path)):
                        stack.append(r)
                        yield e, r
                else:
                    yield e, r
            except OSError:
                continue


def recent(projects, q=""):
    """所有项目 input/ 里最近放进来的文件，新的在前。projects = [(编号, 名字, 根)]。"""
    end, budget, out, ws = time.time() + WALK_SEC, [WALK_MAX], [], q.lower().split()
    for pid, name, root in projects:
        rr = os.path.realpath(root)
        if private(rr) or not os.path.isdir(os.path.join(rr, "input")):
            continue
        for e, r in _walk(rr, "input", end, budget):
            if e.is_dir() or not all(w in r.lower() or w in (name or "").lower() for w in ws):
                continue
            try:
                out.append({**_row(e, r), "pid": pid, "project": name, "root": root})
            except OSError:
                pass
    out.sort(key=lambda x: -x["t"])
    return {"items": out[:RECENT_MAX], "more": max(0, len(out) - RECENT_MAX)}


def find(root, q):
    """在一个项目里按名字找（几个词都要有，文件夹名也算）。"""
    ws, out, rr = str(q or "").lower().split(), [], os.path.realpath(root)
    if not ws or private(rr):
        return {"items": [], "more": 0}
    for e, r in _walk(rr, "", time.time() + WALK_SEC, [WALK_MAX]):
        if all(w in r.lower() for w in ws) and ws[-1] in e.name.lower():
            try:
                out.append(_row(e, r))
            except OSError:
                pass
    out.sort(key=lambda x: (not x.get("dir"), -x["t"]))
    return {"items": out[:FIND_MAX], "more": max(0, len(out) - FIND_MAX)}


def _target(root, rel, pack=False):
    """要下载的那个文件；pack = 网页连同它用到的素材（pack.py）。"""
    if pack:
        from . import pack as hpack
        return hpack.bundle(root, rel)
    return real(root, rel)


def stat(root, rel, pack=False):
    p = _target(root, rel, pack)
    if not p or not os.path.isfile(p):
        return None
    st = os.stat(p)
    return {"name": os.path.basename(p), "size": st.st_size, "v": f"{st.st_mtime_ns}-{st.st_size}", "seg": SEG}


def hashes(root, rel, start, n, pack=False):
    """第 start 段起 n 段的 SHA-256（每段 SEG）：下载完核对用。一次最多 256 段（1GB）。"""
    p = _target(root, rel, pack)
    if not p or not os.path.isfile(p):
        return None
    out = []
    with open(p, "rb") as f:
        f.seek(max(0, start) * SEG)
        for _ in range(min(256, max(0, n))):
            b = f.read(SEG)
            if not b:
                break
            out.append(hashlib.sha256(b).hexdigest())
    return {"h": out, "v": stat(root, rel, pack)["v"]}


def thumb(path, px=360):
    """小 JPEG（长边 px，透明底变白）；出不了返回 None。图片用 sips，PDF、Office、视频用系统快速查看。"""
    from . import relay
    out = relay._cache(path, f"fs{px}", "jpg")
    with _mlock:                                    # 同一张同时只出一次
        lk = _making.setdefault(str(out), threading.Lock())
    with lk:
        if not out.exists():
            with _sem:
                _make(path, px, out)
    with _mlock:
        _making.pop(str(out), None)
    b = out.read_bytes() if out.exists() else b""
    return b or None


def _make(path, px, out):
    ok = False
    with tempfile.TemporaryDirectory() as td:
        src, jpg = path, os.path.join(td, "t.jpg")
        try:
            if _ext(path) not in IMG:
                subprocess.run(["/usr/bin/qlmanage", "-t", "-s", str(px * 2), "-o", td, path], capture_output=True, timeout=25)
                src = next((os.path.join(td, f) for f in os.listdir(td) if f.endswith(".png")), None)
            if src:
                subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "72", "--resampleHeightWidthMax", str(px), src, "--out", jpg],
                               capture_output=True, timeout=40)
            if os.path.exists(jpg) and os.path.getsize(jpg):
                tmp = out.with_name(f"{out.stem}.part.{threading.get_ident()}.jpg")
                with open(jpg, "rb") as a, open(tmp, "wb") as b:
                    b.write(a.read())
                os.replace(tmp, out)
                ok = True
        except (OSError, subprocess.SubprocessError):
            pass
    if not ok:
        out.write_bytes(b"")                        # 出不了：记一笔，文件改了会换名重试


def project_rows(db):
    """能浏览的项目（含随手问），最近活跃的在前。"""
    rs = db.execute("select id, name, root, kind from projects where kind in ('project','quick') and root is not null order by last_active desc").fetchall()
    return [(r["id"], "随手问" if r["kind"] == "quick" else r["name"], r["root"]) for r in rs if not hp.is_protected(r["root"]) and os.path.isdir(r["root"])]


def api(db_query, path, q, resolve_root):
    """GET /api/fs/…：返回 (状态, 内容或字节)。"""
    op, _, rest = path[len("/api/fs/"):].partition("/")
    if op == "recent":
        return 200, recent(db_query(project_rows), q.get("q", ""))
    if op == "projects":
        return 200, {"items": [{"id": a, "name": b} for a, b, _ in db_query(project_rows)]}
    pid, rel = (rest.partition("/")[0], rest.partition("/")[2]) if op == "thumb" else (q.get("pid", ""), q.get("f", ""))
    root = resolve_root(pid)
    if not root:
        return 404, {"error": "找不到这个项目"}
    if op == "thumb":
        p = real(root, rel)
        b = thumb(p) if p and os.path.isfile(p) and (_ext(p) in IMG or _ext(p) in QL) else None
        return (200, b) if b else (404, b"")
    if op == "list":
        r = listing(root, q.get("dir", ""))
        return (200, {**r, "root": root}) if r else (404, {"error": "文件夹不在了"})
    if op == "find":
        return 200, {**find(root, q.get("q", "")), "root": root}
    pack = q.get("pack") == "1"
    if op == "stat":
        try:
            r = stat(root, rel, pack)
        except RuntimeError as e:                   # 打包太大
            return 400, {"error": str(e)}
    elif op == "hash":
        if not re.fullmatch(r"\d{1,7}", q.get("i", "")) or not re.fullmatch(r"\d{1,4}", q.get("n", "")):
            return 400, {"error": "参数不对"}
        r = hashes(root, rel, int(q["i"]), int(q["n"]), pack)
    else:
        return 404, {"error": "not found"}
    return (200, r) if r else (404, {"error": "文件不在了"})
