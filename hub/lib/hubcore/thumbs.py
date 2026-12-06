"""成果封面：PDF、Office 文档、视频用系统快速查看（qlmanage）出首页缩略图；网页用无头浏览器截首屏，
没有无头浏览器时也退回 qlmanage。缓存在 ~/.agents/hub/thumbs/<项目>/<成果>-<文件修改时间>.png，可删可重建。"""
import glob
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config
from . import projects as hp

THUMB_DIR = config.HUB_HOME / "thumbs"
SIZE = 640
QL_EXT = {".pdf", ".docx", ".pptx", ".xlsx", ".key", ".pages", ".numbers", ".mp4", ".mov", ".dwg", ".dxf"}


def chrome():
    pats = [os.path.expanduser("~/Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell"),
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    for p in pats:
        hits = sorted(glob.glob(p))
        if hits:
            return hits[-1]
    return None


def current(pid, iid):
    hits = sorted(glob.glob(str(THUMB_DIR / pid / f"{iid}-*.png")))
    return hits[-1] if hits else None


# ---------- 卡片封面（小 JPEG）：总览、成果列表、最近交付都用它，远程也不再拿原图当封面 ----------
# 地址带版本（源文件修改时间），浏览器 / 手机 Service Worker 可以放心长期缓存；源文件一改版本就变。
COVER_PX, COVER_Q = 640, "75"


def _cover_src(root, pid, it):
    """(源文件, 版本, 输出路径)；没有封面返回 None。图片类用第一张图，其他用已生成的封面 PNG。"""
    from .items import first_image
    rel = first_image(it)
    iid = it["id"]
    if rel:
        f = os.path.join(root, rel)
        if not root or not os.path.isfile(f):
            return None
        v = f"c{int(os.path.getmtime(f))}"
    else:
        f = current(pid, iid)
        if not f or os.path.getsize(f) == 0:
            return None
        v = os.path.basename(f)[len(iid) + 1:-4]
    return f, v, THUMB_DIR / pid / f"{iid}-{v}.jpg"


def cover_v(root, pid, it):
    try:
        c = _cover_src(root, pid, it)
    except OSError:
        return None
    return c[1] if c else None


def cover(root, pid, it):
    """返回 (字节, 类型)；第一次要时用 sips 缩成长边 640 的 JPEG（透明底变白），缓存在 thumbs/ 里。"""
    c = _cover_src(root, pid, it)
    if not c:
        return None
    src, v, out = c
    if src.lower().endswith(".svg"):
        return (open(src, "rb").read(), "image/svg+xml") if os.path.getsize(src) < 2_000_000 else None
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".part")       # 不以 .jpg 结尾：下面清旧版本时不会误删它
        subprocess.run(["sips", "-Z", str(COVER_PX), "-s", "format", "jpeg", "-s", "formatOptions", COVER_Q, src, "--out", str(tmp)],
                       capture_output=True, timeout=60)
        if not tmp.exists() or tmp.stat().st_size == 0:
            return None
        for old in glob.glob(str(out.parent / f"{it['id']}-*.jpg")):     # 旧版本的封面顺手删
            os.remove(old)
        os.replace(tmp, out)
    return out.read_bytes(), "image/jpeg"


def prune(db):
    """删掉已不在索引里的成果的封面（项目或成果没了），免得 thumbs/ 越积越多。"""
    keep = {(r[0], r[1]) for r in db.execute("select pid, id from items")}
    n = 0
    if not keep:                # 索引正在重建之类：什么都不删
        return 0
    for f in glob.glob(str(THUMB_DIR / "*" / "*")):
        pid, name = os.path.basename(os.path.dirname(f)), os.path.basename(f)
        iid = name.split("-", 1)[0]
        if (pid, iid) not in keep:
            os.remove(f)
            n += 1
    return n


def _target(root, it):
    files = it.get("files") or []
    if not files or it.get("kind") in ("image", "gallery", "doc", "table", "folder", "audio"):
        return None
    f = os.path.join(root, files[0])
    ext = os.path.splitext(f)[1].lower()
    if it.get("kind") != "html" and ext not in QL_EXT:
        return None
    return f if os.path.isfile(f) else None


def todo(db, limit=None):
    out = []
    for r in db.execute("select i.pid, i.id, i.data, p.root from items i join projects p on p.id=i.pid "
                        "where i.kind not in ('image','gallery','doc','table','folder','audio')"):
        if not r["root"] or hp.is_protected(r["root"]):
            continue
        it = json.loads(r["data"])
        f = _target(r["root"], it)
        if not f:
            continue
        out_path = THUMB_DIR / r["pid"] / f"{r['id']}-{int(os.path.getmtime(f))}.png"
        if not out_path.exists():
            out.append((r["pid"], r["id"], it.get("kind"), f, out_path))
        if limit and len(out) >= limit:
            break
    return out


def make(kind, src, out):
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        made = None
        ch = chrome() if kind == "html" else None
        if ch:
            shot = os.path.join(td, "shot.png")
            try:
                subprocess.run([ch, "--headless", "--hide-scrollbars", "--window-size=1280,800",
                                "--virtual-time-budget=8000", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                "--disable-extensions", "--no-first-run", f"--screenshot={shot}", Path(src).as_uri()],
                               capture_output=True, timeout=60)
            except subprocess.TimeoutExpired:
                pass
            if os.path.exists(shot) and os.path.getsize(shot) > 0:
                subprocess.run(["sips", "-Z", str(SIZE), shot], capture_output=True, timeout=30)
                made = shot
        if not made:
            try:
                subprocess.run(["qlmanage", "-t", "-s", str(SIZE), "-o", td, src], capture_output=True, timeout=60)
            except subprocess.TimeoutExpired:
                pass
            pngs = [p for p in glob.glob(os.path.join(td, "*.png")) if not p.endswith("shot.png")]
            made = pngs[0] if pngs else None
        if not made:
            return False
        for old in glob.glob(str(out.parent / (out.name.rsplit("-", 1)[0] + "-*.png"))):
            os.remove(old)
        shutil.move(made, out)
        return True


def run(db, limit=8, lock=None):
    """生成缺的封面。查库时持锁，截图时不持锁。返回 (成功, 失败)。"""
    if lock:
        with lock:
            jobs = todo(db, limit)
    else:
        jobs = todo(db, limit)
    ok = bad = 0
    for pid, iid, kind, src, out in jobs:
        try:
            if make(kind, src, out):
                ok += 1
            else:
                bad += 1
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"")        # 记一笔，避免每轮重试；文件改动后会换名重试
        except OSError:
            bad += 1
    return ok, bad
