"""网页成果的「原件」：单个文件就给它自己；还要用到旁边的图片、脚本、视频的，连同这些打成一个 zip（2026-12-21）。

取原件（手机、其他电脑）和发到传送门共用。只拿一个 html 走，打开是缺图少样式的。
- 找法：网页、样式、脚本里引号括号中的文字，能对上真实文件的就算用到；用到的文件在网页下面的子文件夹里时，那个文件夹整层带上
  （脚本里拼出来的文件名扫不到）。同一层没提到的文件不带，免得把旁边不相干的成果发出去。
- 范围同文件管理器：不出项目根，隐藏文件、中台数据不带。
- zip 放 ~/.agents/hub/packs/，名字由内容版本定（内容没变就是同一个，断点续传才接得上），一天没用就删。
"""
import hashlib
import html
import os
import re
import shutil
import threading
import time
import urllib.parse
import zipfile

from . import config
from . import files as hfiles

ROOT = config.HUB_HOME / "packs"
MAX_BYTES, MAX_FILES, SCAN_MAX = 1 << 30, 3000, 20 * 1024 * 1024
KEEP = 86400
MEMO = 600                                   # 下载时一小块一小块来要，不每块都重新找一遍
FOLLOW = {".html", ".htm", ".css", ".js", ".mjs", ".json"}
STORED = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".webm", ".m4v", ".mp3", ".m4a", ".pdf", ".zip", ".woff2", ".glb"}
REF = re.compile(r"""["'(`]\s*([^"'`()<>\n\r\t]{1,300}?\.[A-Za-z0-9]{1,5})(?:[?#][^"'`()<>\n\r]{0,300})?\s*["')`]""")
_memo, _lock = {}, threading.Lock()


def is_page(rel):
    return str(rel or "").lower().endswith((".html", ".htm"))


def _refs(root, rel, base):
    """一个文件里提到的、真实存在的文件（相对项目根）。样式里的路径从样式文件算起；脚本里的从网页算起（base），两边都试。"""
    p = hfiles.real(root, rel)
    if not p or os.path.getsize(p) > SCAN_MAX:
        return set()
    with open(p, encoding="utf-8", errors="replace") as f:
        text = f.read()
    out, ds = set(), {os.path.dirname(rel), base}
    for m in set(REF.findall(text)):
        if "://" in m or m.startswith(("/", "data:", "#")):
            continue
        for s in {m, urllib.parse.unquote(html.unescape(m))}:
            for d in ds:
                r = os.path.normpath(os.path.join(d, s))
                q = None if r.startswith("..") else hfiles.real(root, r)
                if q and os.path.isfile(q):
                    out.add(r)
    return out


def files_of(root, rel):
    """网页要用到的全部文件（含它自己），排好序。"""
    rel = os.path.normpath(rel)
    base = os.path.dirname(rel)
    got, todo, dirs = {rel}, [rel], set()
    while todo and len(got) <= MAX_FILES:
        for r in _refs(root, todo.pop(), base) - got:
            got.add(r)
            d = os.path.dirname(r)
            inside = d != base and (not base or d.startswith(base + "/"))
            if os.path.splitext(r)[1].lower() in FOLLOW and (inside or d == base):
                todo.append(r)
            if inside and d not in dirs:
                dirs.add(d)
                for e in hfiles._scan(os.path.join(root, d)):
                    x = f"{d}/{e.name}"
                    if e.is_file() and hfiles.real(root, x):
                        got.add(x)
    return sorted(got)


def _clean():
    try:
        for d in ROOT.iterdir():
            if time.time() - d.stat().st_mtime > KEEP:
                shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


def bundle(root, rel):
    """网页成果 → 要给出去的那个文件的真实路径；文件不在了返回 None，太大抛 RuntimeError。"""
    root = os.path.realpath(root)
    page = hfiles.real(root, rel)
    if not page or not os.path.isfile(page) or not is_page(rel):
        return None
    with _lock:
        hit = _memo.get(page)
        if hit and time.time() - hit[0] < MEMO and os.path.isfile(hit[1]) and hit[2] == os.path.getmtime(page):
            return hit[1]
        fs = files_of(root, rel)
        out = page if len(fs) == 1 else _zip(root, rel, fs)
        _memo[page] = (time.time(), out, os.path.getmtime(page))
        return out


def _zip(root, rel, fs):
    real = {r: hfiles.real(root, r) for r in fs}
    st = {r: os.stat(p) for r, p in real.items()}
    total = sum(s.st_size for s in st.values())
    if total > MAX_BYTES or len(fs) > MAX_FILES:
        raise RuntimeError(f"这个网页连同素材有 {total / (1 << 30):.1f}GB、{len(fs)} 个文件，太大了，请在电脑上打开文件夹取")
    key = hashlib.sha256("\n".join([root, rel, *(f"{r}|{s.st_mtime_ns}|{s.st_size}" for r, s in st.items())]).encode()).hexdigest()[:20]
    stem = os.path.splitext(os.path.basename(rel))[0]
    if stem.lower() == "index":              # 叫 index 的看不出是什么，用文件夹名
        stem = os.path.basename(os.path.dirname(os.path.join(root, rel))) or stem
    d = ROOT / key
    out = d / f"{stem}.zip"
    _clean()
    if out.exists():
        os.utime(d)
        return str(out)
    os.makedirs(d, mode=0o700, exist_ok=True)
    top, tmp = os.path.commonpath([os.path.dirname(r) or "." for r in fs]) if all(os.path.dirname(r) for r in fs) else "", d / ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        for r in fs:
            z.write(real[r], os.path.join(stem, os.path.relpath(r, top) if top else r),
                    zipfile.ZIP_STORED if os.path.splitext(r)[1].lower() in STORED else zipfile.ZIP_DEFLATED)
    os.replace(tmp, out)
    return str(out)
