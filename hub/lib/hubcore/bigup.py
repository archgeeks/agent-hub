"""大文件直传：浏览器 → 这台 Mac（2026-12-20 用户定）。

- 文件切成 BLOCK 大的块，几块同时在路上、先后到达都行：每块按位置写进项目 input/ 下的隐藏文件 `.<编号>.upload`，
  写完就记账。断线、页面刷新、中台重启后，同一个文件再传只补缺的块。
- 到齐后把整个文件从硬盘重新读一遍，和浏览器逐块算的 SHA-256 对；对不上的块退回去重传，全对才改成正式文件名。
- 记账在 ~/.agents/hub/uploads/（编号.json、编号.got），项目里只有那一个隐藏文件。没传完的留 KEEP 天。
- 传完的结果留一天：「传完了」的回执丢了、页面再问一次，答同样的结果，不会多出一份。
"""
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import struct
import threading
import time

from . import config
from .create import INPUT_DIR, Refuse, _free_name, clean_name, dated_input

BLOCK = 128 * 1024
MAX = 20 * 1024 ** 3                 # 单个文件上限
RESERVE = 5 * 1024 ** 3              # 硬盘至少留这么多
KEEP, KEEP_DONE = 3 * 86400, 86400   # 没传完的、传完的结果各留多久（秒）
_ID = re.compile(r"[0-9a-f]{16}")
_lock, _naming, _ups = threading.Lock(), threading.Lock(), {}       # 先拿 Up.lock 再拿 _naming；拿着 _lock 时不等 Up.lock


class Gone(Refuse):
    """Mac 上没有这次上传（取消了、过期清掉了）：页面重新开始。"""


def _dir():
    return config.HUB_HOME / "uploads"


def _gb(n):
    return f"{n / 1024 ** 3:.1f}GB"


class Up:
    """一次上传：info 落盘（编号.json），收到哪些块追加在 编号.got（每块 4 字节）。"""

    def __init__(self, info):
        self.info, self.lock = info, threading.Lock()
        self.n = -(-info["size"] // BLOCK)
        self.have = set()

    id = property(lambda s: s.info["id"])
    part = property(lambda s: os.path.join(s.info["root"], INPUT_DIR, f".{s.info['id']}.upload"))
    got_file = property(lambda s: _dir() / f"{s.info['id']}.got")

    def length(self, i):
        return min(BLOCK, self.info["size"] - i * BLOCK)

    def got(self):
        return len(self.have) * BLOCK - (BLOCK - self.length(self.n - 1) if self.n and self.n - 1 in self.have else 0)

    def missing(self):
        """缺的块，写成 [起, 止) 的区间。"""
        out, a = [], None
        for i in range(self.n + 1):
            lack = i < self.n and i not in self.have
            if lack and a is None:
                a = i
            elif not lack and a is not None:
                out.append([a, i])
                a = None
        return out

    def save(self):
        _dir().mkdir(parents=True, exist_ok=True)
        tmp = _dir() / f"{self.id}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.info, f, ensure_ascii=False)
        os.replace(tmp, _dir() / f"{self.id}.json")

    def save_got(self):
        self.got_file.write_bytes(b"".join(struct.pack(">I", i) for i in sorted(self.have)))

    def drop(self):
        for p in (self.part, self.got_file, _dir() / f"{self.id}.json"):
            try:
                os.remove(p)
            except OSError:
                pass
        _ups.pop(self.id, None)


def _load(uid):
    """按编号找；内存里没有（中台重启过）就从盘上接回来。在 _lock 里调。"""
    u = _ups.get(uid)
    if u:
        return u
    try:
        info = json.loads((_dir() / f"{uid}.json").read_text(encoding="utf-8"))
        u = Up(info)
        if not info.get("rel"):
            if not os.path.isfile(u.part):
                u.drop()
                return None
            raw = u.got_file.read_bytes() if u.got_file.exists() else b""
            u.have = {i for (i,) in struct.iter_unpack(">I", raw[:len(raw) // 4 * 4]) if i < u.n}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    _ups[uid] = u
    return u


def _all():
    try:
        ids = [f[:-5] for f in os.listdir(_dir()) if f.endswith(".json") and _ID.fullmatch(f[:-5])]
    except OSError:
        ids = []
    return [u for u in map(_load, ids) if u]


def _get(uid):
    with _lock:
        u = _load(uid) if _ID.fullmatch(str(uid or "")) else None
    if not u:
        raise Gone("Mac 上没有这次上传了，要重新开始")
    return u


def begin(root, pid, name, size, key, day=None):
    """开始或接着传。key 由页面按「文件名、大小、修改时间」算：同一个项目里对得上、没传完的就接着传。"""
    name = clean_name(os.path.basename(str(name or "")), "文件名")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise Refuse("文件大小不对")
    if size > MAX:
        raise Refuse(f"单个文件最多 {MAX // 1024 ** 3}GB")
    key = hashlib.sha256(f"{pid}\n{name}\n{size}\n{key}".encode()).hexdigest()
    with _lock:
        mine = _all()
        u = next((x for x in mine if x.info["key"] == key and x.info["root"] == root and not x.info.get("rel")), None)
        rest = sum(x.info["size"] - x.got() for x in mine if x is not u and not x.info.get("rel"))     # 别的没传完的也要占地方
        need = size - (u.got() if u else 0)
        free = shutil.disk_usage(root).free
        if need and free - rest - need < RESERVE:
            raise Refuse(f"Mac 硬盘不够：还剩 {_gb(free)}，这个文件还要 {_gb(need)}（另外留 {_gb(RESERVE)} 余量）")
        resumed = u is not None
        if not u:
            u = Up({"id": secrets.token_hex(8), "key": key, "pid": pid, "root": root, "name": name, "size": size, "at": time.time()})
            os.makedirs(os.path.join(root, INPUT_DIR), exist_ok=True)
            open(u.part, "xb").close()
            _ups[u.id] = u
        u.info.update(sub=dated_input(day), seen=time.time())           # 放哪天的文件夹，按最后一次接着传的那天
        u.save()
    return {"id": u.id, "block": BLOCK, "got": u.got(), "missing": u.missing(), "resumed": resumed and u.got() > 0}


def part(uid, i, data):
    """收一块。重复的、已经传完的都照样回成功。"""
    u = _get(uid)
    if u.info.get("rel"):
        return {"got": u.info["size"], "done": True}
    if not 0 <= i < u.n or len(data) != u.length(i):
        raise Refuse("分块不对")
    try:
        fd = os.open(u.part, os.O_WRONLY)
    except FileNotFoundError:                       # 刚好传完改了名，或项目文件夹被移走
        if u.info.get("rel"):
            return {"got": u.info["size"], "done": True}
        raise Gone("Mac 上没有这次上传了，要重新开始") from None
    try:
        mv, off = memoryview(data), i * BLOCK
        while mv:
            n = os.pwrite(fd, mv, off)
            mv, off = mv[n:], off + n
    except OSError as e:
        raise Refuse("Mac 硬盘满了" if e.errno == errno.ENOSPC else f"写不进去：{e.strerror}") from None
    finally:
        os.close(fd)
    with u.lock:
        if i not in u.have and not u.info.get("rel"):
            u.have.add(i)
            with open(u.got_file, "ab") as f:
                f.write(struct.pack(">I", i))
        return {"got": u.got()}


def end(uid, hashes):
    """到齐了：从硬盘重读，逐块对 SHA-256（hashes = 每块 32 字节，按顺序接起来）。全对才改名。"""
    u = _get(uid)
    with u.lock:
        if u.info.get("rel"):
            return _done(u)
        if len(hashes) != 32 * u.n:
            raise Refuse("校验数据不对")
        miss = u.missing()
        if miss:
            return {"done": False, "missing": miss, "got": u.got()}
        bad = []
        try:
            with open(u.part, "rb") as f:
                for i in range(u.n):
                    if hashlib.sha256(f.read(u.length(i))).digest() != hashes[32 * i:32 * i + 32]:
                        bad.append(i)
                size = os.fstat(f.fileno()).st_size
                os.fsync(f.fileno())
        except FileNotFoundError:
            raise Gone("Mac 上没有这次上传了，要重新开始") from None
        if bad:
            u.have.difference_update(bad)
            u.save_got()
            return {"done": False, "missing": u.missing(), "bad": len(bad), "got": u.got()}
        if size != u.info["size"]:
            raise Refuse("文件大小对不上")
        root, sub = u.info["root"], u.info["sub"]
        with _naming:                                # 取名和改名之间不能插进另一个同名的
            d = os.path.join(root, sub)
            os.makedirs(d, exist_ok=True)
            final = _free_name(d, u.info["name"])
            os.replace(u.part, os.path.join(d, final))
        u.info.update(rel=f"{sub}/{final}", seen=time.time())
        u.save()
        u.have = set()
        try:
            os.remove(u.got_file)
        except OSError:
            pass
        return _done(u)


def _done(u):
    return {"done": True, "rel": u.info["rel"], "root": u.info["root"], "size": u.info["size"], "got": u.info["size"]}


def cancel(uid):
    """不传了：收到的部分删掉。已经传完的不动。"""
    with _lock:
        u = _load(uid) if _ID.fullmatch(str(uid or "")) else None
    if u:
        with u.lock:
            if not u.info.get("rel"):
                u.drop()
    return {"ok": True}


def prune(now=None):
    """太久没动的清掉：没传完的 KEEP，传完的只剩一条结果、留 KEEP_DONE（正式文件不碰）。"""
    now, n = now or time.time(), 0
    with _lock:
        for u in _all():
            try:
                last = max(u.info.get("seen") or 0, os.path.getmtime(u.got_file) if u.got_file.exists() else 0)
            except OSError:
                last = u.info.get("seen") or 0
            if now - last > (KEEP_DONE if u.info.get("rel") else KEEP):
                u.drop()
                n += 1
    return n
